//! The palette model (React `lib/commandPalette.ts`): the curated commands, the sessions, the
//! workspace files and the pilot models, ranked for one query. Pure, so the ranking tests run fast.

use serde_json::Value;

/// One curated command (`COMMAND_PALETTE_ACTIONS`).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Command {
    pub id: &'static str,
    pub label: &'static str,
    /// Extra terms for the filter (space-separated).
    pub keywords: &'static str,
    /// Key caps: `"mod"` is Cmd on macOS and Ctrl elsewhere.
    pub shortcut: &'static [&'static str],
}

const fn cmd(id: &'static str, label: &'static str, keywords: &'static str, shortcut: &'static [&'static str]) -> Command {
    Command { id, label, keywords, shortcut }
}

/// `COMMAND_PALETTE_ACTIONS`, in the React order.
pub const COMMANDS: &[Command] = &[
    cmd("new-session", "New session", "chat create /new", &["mod", "N"]),
    cmd("clear-transcript", "Clear transcript", "reset visible /clear", &[]),
    cmd("focus-composer", "Focus composer", "input chat prompt", &["mod", "L"]),
    cmd("switch-model", "Switch model", "pilot model picker change llm", &[]),
    cmd("open-swarm", "Open Jobs", "swarm tracker jobs workers puppetmaster", &[]),
    cmd("open-settings", "Open Settings", "preferences config", &["mod", "shift", "J"]),
    cmd("open-terminal", "Open Terminal", "shell console", &["mod", "`"]),
    cmd("open-state", "Open State", "files pane status", &[]),
    cmd("open-files", "Open Files", "tree workspace", &[]),
    cmd("compact-now", "Compact Now", "context summarize /compact", &[]),
    cmd("toggle-right-dock", "Toggle right dock", "panel side", &["mod", "J"]),
    cmd("toggle-left-rail", "Toggle left rail", "sessions sidebar", &["mod", "B"]),
    cmd("open-memory", "Open Memory", "agent facts preferences advanced", &[]),
    cmd("open-mcp", "Open MCP", "servers tools state", &[]),
];

/// One row of the palette (`PaletteItem`).
#[derive(Clone, Debug, PartialEq)]
pub enum Item {
    Command(Command),
    Session { id: String, label: String, detail: String },
    File { path: String, label: String, detail: String },
    Model { model: String, label: String, detail: String, current: bool },
}

impl Item {
    /// `itemLabel`.
    pub fn label(&self) -> &str {
        match self {
            Item::Command(c) => c.label,
            Item::Session { label, .. } | Item::File { label, .. } | Item::Model { label, .. } => label,
        }
    }

    /// The faint text after the label (none for a command).
    pub fn detail(&self) -> &str {
        match self {
            Item::Command(_) => "",
            Item::Session { detail, .. } | Item::File { detail, .. } | Item::Model { detail, .. } => detail,
        }
    }
}

/// One section (`PaletteSection`).
#[derive(Clone, Debug, PartialEq)]
pub struct Section {
    pub id: &'static str,
    pub title: &'static str,
    pub items: Vec<Item>,
}

/// One full text hit of `GET /api/sessions/search` (`normalizeSessionSearchHits`).
#[derive(Clone, Debug, PartialEq)]
pub struct Hit {
    pub session_id: String,
    pub snippet: String,
    /// The session of the hit: the bank is cut at a limit, so it can lack an old one.
    pub row: Option<SessionRow>,
}

/// One row of the session bank (`Session`).
#[derive(Clone, Debug, PartialEq)]
pub struct SessionRow {
    pub id: String,
    pub title: String,
    pub workspace_root: String,
    pub archived: bool,
    /// `updated ?? created`, epoch seconds (0: none).
    pub last_active: f64,
}

/// `PaletteSources`.
#[derive(Clone, Debug, Default)]
pub struct Sources {
    pub sessions: Vec<SessionRow>,
    pub hits: Vec<Hit>,
    pub current_session: Option<String>,
    pub files: Vec<String>,
    pub models: Vec<String>,
    pub model_labels: serde_json::Map<String, Value>,
    pub current_model: String,
    pub models_enabled: bool,
    /// Epoch seconds.
    pub now: f64,
}

const SECTION_LIMIT: usize = 6;
const RECENT_SESSIONS: usize = 5;

/// The char index of `needle` in `hay` (JS `indexOf`).
fn index_of(hay: &str, needle: &str) -> Option<usize> {
    hay.find(needle).map(|b| hay[..b].chars().count())
}

/// `scoreText`: substring, all tokens, then word prefix; higher is better.
pub fn score_text(text: &str, query: &str) -> Option<f64> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return Some(0.0);
    }
    let hay = text.to_lowercase();
    if let Some(at) = index_of(&hay, &q) {
        return Some(200.0 - at.min(100) as f64);
    }
    let tokens: Vec<&str> = q.split_whitespace().collect();
    if tokens.len() > 1 && tokens.iter().all(|t| hay.contains(t)) {
        return Some(120.0);
    }
    let words: Vec<&str> = hay.split(|c: char| c.is_whitespace() || c == '/' || c == '_' || c == '-').filter(|w| !w.is_empty()).collect();
    words.iter().position(|w| w.starts_with(&q)).map(|at| 150.0 - at.min(50) as f64)
}

/// `scoreFilePath`: the file name first (exact, prefix, substring), then the path.
pub fn score_file_path(path: &str, query: &str) -> Option<f64> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return None;
    }
    let lower = path.to_lowercase();
    let base = lower.rsplit('/').next().unwrap_or(&lower);
    if base == q {
        return Some(300.0);
    }
    if base.starts_with(&q) {
        return Some(260.0);
    }
    if let Some(at) = index_of(base, &q) {
        return Some(220.0 - at.min(20) as f64);
    }
    if let Some(at) = index_of(&lower, &q) {
        return Some(180.0 - at.min(60) as f64);
    }
    let tokens: Vec<&str> = q.split_whitespace().collect();
    (tokens.len() > 1 && tokens.iter().all(|t| lower.contains(t))).then_some(120.0)
}

/// `sessionAge`: "Just now", "2 min ago", "3 h ago", "Yesterday", "4 d ago".
pub fn session_age(at: f64, now: f64) -> String {
    let seconds = (now.floor() - at).max(0.0).floor() as i64;
    if seconds < 60 {
        return "Just now".into();
    }
    let minutes = seconds / 60;
    if minutes < 60 {
        return format!("{minutes} min ago");
    }
    let hours = minutes / 60;
    if hours < 24 {
        return format!("{hours} h ago");
    }
    let days = hours / 24;
    if days == 1 { "Yesterday".into() } else { format!("{days} d ago") }
}

/// `workspaceName`: the folder name of a root. The Home workspace and an empty root are "Home".
pub fn workspace_name(root: &str) -> String {
    let trimmed = root.trim_end_matches(['/', '\\']);
    let lower = trimmed.to_lowercase();
    if trimmed.is_empty() || lower.ends_with("/.pmharness/home") || lower.ends_with("\\.pmharness\\home") {
        return "Home".into();
    }
    match trimmed.rsplit(['/', '\\']).next() {
        Some(last) if !last.is_empty() => last.into(),
        _ => "Home".into(),
    }
}

fn is_word(c: Option<char>) -> bool {
    c.is_some_and(|c| c.is_ascii_alphanumeric() || c == '_')
}

/// One line of an activity headline (`lineRe` of `isActivityHeadlineText`): a known prefix, then a
/// word boundary.
fn headline_line(line: &str) -> bool {
    let lower = line.to_lowercase();
    let at_boundary = |n: usize| {
        let last = lower[..n].chars().last();
        is_word(last) != is_word(lower[n..].chars().next())
    };
    const WORDS: &[&str] =
        &["investigating", "explored", "diagnosing", "inspecting", "planning", "assessing", "still working", "looking", "thinking", "thought", "worked for"];
    if WORDS.iter().any(|w| lower.starts_with(w) && at_boundary(w.len())) {
        return true;
    }
    // `Working\.\.\.?`: the regex tries three dots, then two.
    for w in ["working...", "working.."] {
        if lower.starts_with(w) && at_boundary(w.len()) {
            return true;
        }
    }
    // `Ran\s+\d+\s+commands?`.
    if let Some(rest) = lower.strip_prefix("ran") {
        let rest1 = rest.trim_start();
        if rest1.len() < rest.len() {
            let digits = rest1.chars().take_while(char::is_ascii_digit).count();
            if digits > 0 {
                let rest2 = &rest1[digits..];
                let rest3 = rest2.trim_start();
                if rest3.len() < rest2.len() && rest3.starts_with("command") {
                    let n = lower.len() - rest3.len();
                    let end = if rest3.starts_with("commands") { n + 8 } else { n + 7 };
                    if at_boundary(end) || (end == n + 8 && at_boundary(n + 7)) {
                        return true;
                    }
                }
            }
        }
    }
    false
}

/// `isActivityHeadlineText`.
pub fn is_activity_headline(text: &str) -> bool {
    let raw = text.trim();
    if raw.is_empty() {
        return false;
    }
    let low = raw.to_lowercase();
    if low == "stopped" || low == "stopped." {
        return true;
    }
    let lines: Vec<&str> = raw.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
    if lines.len() == 1 {
        return headline_line(lines[0]);
    }
    let hits = lines.iter().filter(|l| headline_line(l)).count();
    hits >= 2 || (hits == 1 && hits == lines.len())
}

/// `displaySessionListTitle`.
pub fn display_title(title: &str) -> String {
    let t = title.trim();
    if t.is_empty() || is_activity_headline(t) { "Untitled".into() } else { t.into() }
}

/// `isDefaultSessionTitle`.
fn is_default_title(title: &str) -> bool {
    let t = title.trim();
    t.is_empty() || t == "New session"
}

/// `providerOf`.
pub fn provider_of(spec: &str) -> &str {
    if spec.is_empty() {
        return "other";
    }
    match spec.find(':') {
        Some(i) if i > 0 => &spec[..i],
        _ => spec,
    }
}

/// `providerLabelOf`.
pub fn provider_label(provider: &str) -> String {
    let key = provider.trim().to_lowercase();
    if key.is_empty() {
        return "Other".into();
    }
    let known = match key.as_str() {
        "opencode-go" => "OpenCode Go",
        "opencode-zen" => "OpenCode Zen",
        "openai-codex" => "Codex",
        "openrouter" => "OpenRouter",
        "cursor-cli" | "cursor" => "Cursor",
        "claude-code" | "claude-cli" | "claude-max" => "Claude Code",
        "local" => "Local",
        "anthropic" => "Anthropic",
        "openai" => "OpenAI",
        "nous" => "Nous Portal",
        "gemini" => "Google Gemini",
        "deepseek" => "DeepSeek",
        "zai" => "Z.AI",
        "minimax" => "MiniMax",
        "xai" => "xAI",
        "nvidia" => "NVIDIA NIM",
        "bedrock" => "AWS Bedrock",
        _ => {
            let words = key.replace('-', " ");
            let mut rest = words.chars();
            return rest.next().into_iter().flat_map(char::to_uppercase).chain(rest).collect();
        }
    };
    known.into()
}

/// `modelIdOf`.
fn model_id(spec: &str) -> &str {
    match spec.find(':') {
        Some(i) if i > 0 => &spec[i + 1..],
        _ => spec,
    }
}

/// `modelLabelOf`.
pub fn model_label(spec: &str, labels: &serde_json::Map<String, Value>) -> String {
    let id = model_id(spec);
    let known = match id {
        "ox-alpha-free" | "x-preview-f-free" => Some("Ox Alpha Free"),
        _ => None,
    };
    let mapped = [labels.get(spec), labels.get(id)].into_iter().flatten().filter_map(Value::as_str).find(|s| !s.is_empty()).or(known);
    if let Some(l) = mapped {
        return l.trim().into();
    }
    if provider_of(spec) == "local" && id.contains('/') {
        return id.rsplit('/').next().unwrap_or(id).trim().into();
    }
    if id.is_empty() { spec.trim().into() } else { id.trim().into() }
}

fn session_item(row: &SessionRow, now: f64) -> Item {
    let mut parts: Vec<String> = Vec::new();
    if row.archived {
        parts.push("Archived".into());
    }
    parts.push(workspace_name(&row.workspace_root));
    if row.last_active != 0.0 {
        parts.push(session_age(row.last_active, now));
    }
    Item::Session { id: row.id.clone(), label: display_title(&row.title), detail: parts.join(" \u{00b7} ") }
}

type Ranked = Vec<(Item, f64)>;

fn rank_commands(q: &str) -> Ranked {
    if q.trim().is_empty() {
        return COMMANDS.iter().map(|c| (Item::Command(*c), 0.0)).collect();
    }
    let mut out: Ranked = COMMANDS
        .iter()
        .filter_map(|c| score_text(&format!("{} {} {}", c.label, c.keywords, c.id), q).map(|s| (Item::Command(*c), s)))
        .collect();
    out.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.label().to_lowercase().cmp(&b.0.label().to_lowercase())));
    out
}

/// The snippet without its speaker (`^(?:user|assistant|pilot):\s*`, any case).
fn strip_speaker(s: &str) -> &str {
    for p in ["user:", "assistant:", "pilot:"] {
        if s.len() >= p.len() && s.is_char_boundary(p.len()) && s[..p.len()].eq_ignore_ascii_case(p) {
            return s[p.len()..].trim_start();
        }
    }
    s
}

fn rank_sessions(q: &str, src: &Sources) -> Ranked {
    let others: Vec<&SessionRow> = src.sessions.iter().filter(|r| Some(&r.id) != src.current_session.as_ref()).collect();
    if q.trim().is_empty() {
        let mut recent: Vec<&SessionRow> = others.into_iter().filter(|r| !r.archived && !is_default_title(&r.title)).collect();
        recent.sort_by(|a, b| b.last_active.total_cmp(&a.last_active));
        return recent.into_iter().take(RECENT_SESSIONS).map(|r| (session_item(r, src.now), 0.0)).collect();
    }
    let mut out: Ranked = Vec::new();
    for r in &others {
        if let Some(s) = score_text(&format!("{} {}", r.title, workspace_name(&r.workspace_root)), q) {
            out.push((session_item(r, src.now), if r.archived { s - 0.5 } else { s }));
        }
    }
    let mut seen: Vec<String> = out.iter().filter_map(|(i, _)| if let Item::Session { id, .. } = i { Some(id.clone()) } else { None }).collect();
    for hit in &src.hits {
        if Some(&hit.session_id) == src.current_session.as_ref() {
            continue;
        }
        let Some(r) = others.iter().copied().find(|r| r.id == hit.session_id).or(hit.row.as_ref()) else { continue };
        if seen.contains(&r.id) {
            continue;
        }
        seen.push(r.id.clone());
        let mut item = session_item(r, src.now);
        let snippet = strip_speaker(&hit.snippet);
        if !snippet.is_empty() {
            if let Item::Session { detail, .. } = &mut item {
                *detail = if r.archived { format!("Archived \u{00b7} {snippet}") } else { snippet.into() };
            }
        }
        // A match in the title goes before a match in the messages.
        let score = score_text(&r.title, q).map_or(90.0, |s| if r.archived { s - 0.5 } else { s });
        out.push((item, score));
    }
    out
}

fn rank_files(q: &str, src: &Sources) -> Ranked {
    if q.trim().is_empty() {
        return Vec::new();
    }
    src.files
        .iter()
        .filter_map(|path| {
            let score = score_file_path(path, q)?;
            let (detail, label) = match path.rfind('/') {
                Some(cut) => (path[..cut].to_owned(), path[cut + 1..].to_owned()),
                None => (String::new(), path.clone()),
            };
            Some((Item::File { path: path.clone(), label, detail }, score - (path.chars().count().min(200) as f64) / 1000.0))
        })
        .collect()
}

fn rank_models(q: &str, src: &Sources) -> Ranked {
    if q.trim().is_empty() || !src.models_enabled {
        return Vec::new();
    }
    src.models
        .iter()
        .filter_map(|m| {
            let label = Some(model_label(m, &src.model_labels)).filter(|l| !l.is_empty()).unwrap_or_else(|| m.clone());
            let provider = provider_label(provider_of(m));
            let score = score_text(&format!("{label} {provider} {m}"), q)?;
            Some((Item::Model { model: m.clone(), label, detail: provider, current: *m == src.current_model }, score))
        })
        .collect()
}

/// `buildPaletteSections`. With no query: recent sessions, then commands. With a query: each kind
/// keeps its best matches, and the section with the best match comes first (ties keep commands,
/// sessions, files, models).
pub fn sections(q: &str, src: &Sources) -> Vec<Section> {
    let empty = q.trim().is_empty();
    let ranked = [
        ("commands", "Commands", rank_commands(q)),
        ("sessions", if empty { "Recent sessions" } else { "Sessions" }, rank_sessions(q, src)),
        ("files", "Files", rank_files(q, src)),
        ("models", "Models", rank_models(q, src)),
    ];
    let mut out: Vec<(Section, f64)> = ranked
        .into_iter()
        .map(|(id, title, mut rows)| {
            if !empty {
                rows.sort_by(|a, b| b.1.total_cmp(&a.1));
            }
            let best = rows.iter().map(|r| r.1).fold(f64::NEG_INFINITY, f64::max);
            let take = if id == "commands" { rows.len() } else { SECTION_LIMIT };
            (Section { id, title, items: rows.into_iter().take(take).map(|r| r.0).collect() }, best)
        })
        .filter(|(s, _)| !s.items.is_empty())
        .collect();
    if empty {
        out.sort_by_key(|(s, _)| s.id != "sessions");
    } else {
        out.sort_by(|a, b| b.1.total_cmp(&a.1));
    }
    out.into_iter().map(|(s, _)| s).collect()
}

/// `shortcutCaps`: `["⌘", "⇧", "J"]` on macOS, `["Ctrl", "Shift", "J"]` elsewhere.
pub fn shortcut_caps(keys: &[&str], mac: bool) -> Vec<String> {
    keys.iter()
        .map(|k| match *k {
            "mod" => (if mac { "\u{2318}" } else { "Ctrl" }).into(),
            "shift" => (if mac { "\u{21e7}" } else { "Shift" }).into(),
            other => other.into(),
        })
        .collect()
}

/// `shortcutText`: "Command+Shift+J" or "Ctrl+Shift+J".
pub fn shortcut_text(keys: &[&str], mac: bool) -> String {
    keys.iter()
        .map(|k| match *k {
            "mod" => if mac { "Command" } else { "Ctrl" },
            "shift" => "Shift",
            other => other,
        })
        .collect::<Vec<_>>()
        .join("+")
}

/// The rows of the session bank (`api.sessionsBank`). A reply that is not a list gives none.
pub fn bank_rows(v: Option<&Value>) -> Vec<SessionRow> {
    let Some(rows) = v.and_then(Value::as_array) else { return Vec::new() };
    rows.iter().filter_map(session_row).collect()
}

fn session_row(r: &Value) -> Option<SessionRow> {
    let id = r.get("id")?.as_str()?.to_owned();
    let s = |k: &str| r.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
    let f = |k: &str| r.get(k).and_then(Value::as_f64);
    Some(SessionRow {
        id,
        title: s("title"),
        workspace_root: s("workspace_root"),
        archived: r.get("archived").and_then(Value::as_bool).unwrap_or(false),
        last_active: f("updated").or_else(|| f("created")).unwrap_or(0.0),
    })
}

/// `normalizeSessionSearchHits`.
pub fn hit_rows(v: Option<&Value>) -> Vec<Hit> {
    let Some(rows) = v.and_then(Value::as_array) else { return Vec::new() };
    rows.iter()
        .filter_map(|r| {
            let id = r.get("session_id").map(|v| v.as_str().map(str::to_owned).unwrap_or_else(|| v.to_string())).unwrap_or_default();
            let id = id.trim();
            if id.is_empty() || id == "null" {
                return None;
            }
            let snippet = r.get("snippet").and_then(Value::as_str).unwrap_or_default().trim().to_owned();
            Some(Hit { session_id: id.to_owned(), snippet, row: r.get("session").and_then(session_row) })
        })
        .collect()
}

/// The workspace files (`getWorkspaceFiles().files`).
pub fn file_rows(v: Option<&Value>) -> Vec<String> {
    v.and_then(|v| v.get("files")).and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default()
}

/// The `URLSearchParams` form encoding.
pub fn form_encode(s: &str) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'*' | b'-' | b'.' | b'_' => out.push(b as char),
            b' ' => out.push('+'),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// `api.searchSessions(query, 8)`: the full text route, or none for an empty query.
pub fn search_path(q: &str) -> Option<String> {
    let q = q.trim();
    (!q.is_empty()).then(|| format!("/api/sessions/search?q={}&limit=8", form_encode(q)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn labels(v: &[Section]) -> Vec<(&str, Vec<String>)> {
        v.iter().map(|s| (s.title, s.items.iter().map(|i| i.label().to_owned()).collect())).collect()
    }

    fn src() -> Sources {
        let row = |id: &str, title: &str, ws: &str, at: f64, archived: bool| SessionRow {
            id: id.into(),
            title: title.into(),
            workspace_root: ws.into(),
            archived,
            last_active: at,
        };
        Sources {
            sessions: vec![
                row("cur", "Current", "/w", 100.0, false),
                row("a", "Fix the terminal resize race", "/Users/dev/lab", 90.0, false),
                row("b", "New session", "/w", 99.0, false),
                row("c", "Archived audit notes", "/w", 98.0, true),
                row("d", "Investigating the build", "", 80.0, false),
            ],
            current_session: Some("cur".into()),
            files: vec!["src/terminal/resize.rs".into(), "README.md".into()],
            models: vec!["local:x/stub-1".into(), "openrouter:deepseek/v4".into()],
            current_model: "local:x/stub-1".into(),
            models_enabled: true,
            now: 100.0,
            ..Default::default()
        }
    }

    #[test]
    fn score_text_follows_react() {
        assert_eq!(score_text("Clear transcript reset", "clea"), Some(200.0));
        assert_eq!(score_text("Open Terminal shell", "term"), Some(195.0));
        assert_eq!(score_text("Toggle left rail", "rail left"), Some(120.0));
        assert_eq!(score_text("a b-cde", "cd"), Some(196.0));
        assert_eq!(score_text("xx", "zz"), None);
        assert_eq!(score_text("anything", "  "), Some(0.0));
    }

    #[test]
    fn empty_query_puts_recent_sessions_first() {
        let s = sections("", &src());
        assert_eq!(s[0].title, "Recent sessions");
        // Current, default title and archived are out; an activity headline is "Untitled".
        assert_eq!(labels(&s)[0].1, vec!["Fix the terminal resize race", "Untitled"]);
        assert_eq!(s[1].items.len(), COMMANDS.len());
        let Item::Session { detail, .. } = &s[0].items[1] else { panic!() };
        assert_eq!(detail, "Home \u{00b7} Just now");
    }

    #[test]
    fn query_orders_sections_by_best_match() {
        let mut src = src();
        // The bank has no row for "old", so its hit brings the row.
        src.hits = hit_rows(Some(&json!([
            {"session_id": "c", "snippet": "user: the resize test"},
            {"session_id": "old", "snippet": "resize", "session": {"id": "old", "title": "Old chat"}},
            {"session_id": "cur", "snippet": "resize", "session": {"id": "cur", "title": "Current"}},
        ])));
        let s = sections("resize", &src);
        assert_eq!(labels(&s)[1].1, vec!["Fix the terminal resize race", "Archived audit notes", "Old chat"]);
        assert_eq!(s.iter().map(|x| x.id).collect::<Vec<_>>(), vec!["files", "sessions"]);
        let Item::File { label, detail, .. } = &s[0].items[0] else { panic!() };
        assert_eq!((label.as_str(), detail.as_str()), ("resize.rs", "src/terminal"));
        let Item::Session { detail, .. } = &s[1].items[1] else { panic!() };
        assert_eq!(detail, "Archived \u{00b7} the resize test");
    }

    #[test]
    fn models_mark_the_current_one() {
        let s = sections("stub", &src());
        assert_eq!(s[0].id, "models");
        assert_eq!(s[0].items[0], Item::Model { model: "local:x/stub-1".into(), label: "stub-1".into(), detail: "Local".into(), current: true });
        assert!(sections("stub", &Sources { models_enabled: false, ..src() }).is_empty());
    }

    #[test]
    fn helpers() {
        assert_eq!(workspace_name("/Users/dev/.pmharness/home/"), "Home");
        assert_eq!(workspace_name("/Users/dev/work"), "work");
        assert_eq!(session_age(0.0, 7200.0), "2 h ago");
        assert_eq!(session_age(0.0, 86400.0 * 1.5), "Yesterday");
        assert!(is_activity_headline("Ran 3 commands"));
        assert!(is_activity_headline("Stopped."));
        assert!(!is_activity_headline("Planner notes"));
        assert!(!is_activity_headline("Working..."));
        assert_eq!(search_path(" a b&c ").as_deref(), Some("/api/sessions/search?q=a+b%26c&limit=8"));
        assert_eq!(shortcut_caps(&["mod", "shift", "J"], true), vec!["\u{2318}", "\u{21e7}", "J"]);
        assert_eq!(hit_rows(Some(&json!([{"session_id": " x ", "snippet": " s "}, {"snippet": "y"}]))), vec![Hit { session_id: "x".into(), snippet: "s".into(), row: None }]);
    }
}
