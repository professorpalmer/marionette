//! Transcript links to files, as the React chat makes them.
//!
//! React source: `webapp/src/lib/agentLinks.ts` (`looksLikeFilePath`, `looksLikePathInlineCode`,
//! `parseFileHref`, `classifyTranscriptTarget`, `autolinkAgentText`) and the `MarkdownLink` and
//! `MarkdownCode` parts of `components/TranscriptList.tsx`.
//!
//! - [`autolink`] makes each bare path in reply prose a Markdown link `` [`path`](path) ``, as
//!   `autolinkAgentText` does before `ReactMarkdown` reads the text.
//! - [`looks_like_path_inline_code`] is the rule for inline code that is a file link.
//! - [`file_target`] gives the file of a link press (`classifyTranscriptTarget`, kind `file`),
//!   and [`open_request`] the `shell::OPEN_FILE` value of that press (`openAgentFile`).
//!
//! The editor resolves the path on the press (`/api/file/resolve`). A path that does not resolve
//! gives a notice and opens no tab, as `chooseResolvedFilePath` does for an untrusted request.

use std::ops::Range;

use pulldown_cmark::{Event, LinkType, Options, Parser, Tag, TagEnd};
use serde_json::{Value, json};

/// A file link target: the path as written, and the line and column of a `:line[:col]` tail.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FileHref {
    pub path: String,
    pub line: Option<u64>,
    pub col: Option<u64>,
}

/// JS `\w` without the `u` flag: ASCII letters, digits and `_`.
fn w(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}

/// `SHELL_LAUNCHERS`.
const SHELL_LAUNCHERS: &[&str] = &[
    "npm", "npx", "pnpm", "yarn", "pip", "pip3", "pytest", "python", "python3", "node", "git", "curl", "wget", "make",
    "cargo", "go", "docker", "kubectl", "rg", "find", "ls", "cd", "echo", "cmd", "powershell", "pwsh", "bash", "sh", "zsh",
    "brew", "poetry", "uv", "ruby", "perl", "php", "java", "mvn", "gradle", "cmake", "terraform", "ssh", "scp", "rsync",
    "sudo", "env", "cat", "head", "tail", "grep", "sed", "awk", "which", "where", "dir", "type",
];

/// `BARE_EXEC_EXT`: `.cmd`, `.exe`, `.bat`, `.ps1` or `.sh` at the end, any case.
fn strip_exec_ext(t: &str) -> Option<&str> {
    let lower = t.to_ascii_lowercase();
    [".cmd", ".exe", ".bat", ".ps1", ".sh"].iter().find(|e| lower.ends_with(*e)).map(|e| &t[..t.len() - e.len()])
}

/// `/^[A-Za-z]:[\\/]/`.
fn drive_prefix(s: &str) -> bool {
    let b = s.as_bytes();
    b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && matches!(b[2], b'\\' | b'/')
}

/// `/^\.{1,2}[\\/]/`.
fn dot_prefix(s: &str) -> bool {
    let b = s.as_bytes();
    let n = b.iter().take(2).take_while(|&&c| c == b'.').count();
    n >= 1 && matches!(b.get(n), Some(b'\\' | b'/'))
}

/// `hasFilesystemPrefix`: a drive, `/`, `~/`, `./` or `../`.
fn has_filesystem_prefix(clean: &str) -> bool {
    drive_prefix(clean) || clean.starts_with('/') || clean.starts_with("~/") || dot_prefix(clean)
}

/// Removes a `:line[-end][:col]` tail (`/(?::\d+(?:-\d+)?)(?::\d+)?$/`).
fn strip_line_tail(s: &str) -> &str {
    let digits = |t: &str| -> usize { t.bytes().rev().take_while(u8::is_ascii_digit).count() };
    // The optional `:col`, then the required `:line[-end]`; the regex takes the longest tail.
    let try_tail = |t: &str| -> Option<usize> {
        let n = digits(t);
        if n == 0 {
            return None;
        }
        let mut cut = t.len() - n;
        if t[..cut].ends_with('-') {
            let m = digits(&t[..cut - 1]);
            if m > 0 && t[..cut - 1 - m].ends_with(':') {
                return Some(cut - 1 - m - 1);
            }
        }
        if t[..cut].ends_with(':') {
            cut -= 1;
            return Some(cut);
        }
        None
    };
    let Some(first) = try_tail(s) else { return s };
    // `(:line[-end])(:col)`: a second tail before the first makes the first one `:col`.
    match try_tail(&s[..first]) {
        Some(second) if !s[first..].contains('-') => &s[..second],
        _ => &s[..first],
    }
}

/// `hasFilenameExtension`: the last part ends in `.ext`, the extension a letter then up to 7
/// word characters, or `7z`.
fn has_filename_extension(clean: &str) -> bool {
    let without = strip_line_tail(clean);
    let base = without.rsplit(['\\', '/']).next().unwrap_or("");
    let Some(dot) = base.rfind('.') else { return false };
    let ext = &base[dot + 1..];
    ext == "7z" || (!ext.is_empty() && ext.len() <= 12 && ext.as_bytes()[0].is_ascii_alphabetic() && ext.chars().all(w))
}

/// `SCALED_IMAGE`: the end of a retina image name, `logo@2x.png`. `end` is the text after the `@`.
fn scaled_image(end: &str) -> bool {
    let end = end.to_ascii_lowercase();
    let end = end.trim_end_matches(|c: char| c.is_ascii_digit() || c == ':');
    end.strip_prefix(|c: char| c.is_ascii_digit()).and_then(|r| r.strip_prefix("x.")).is_some_and(|e| matches!(e, "png" | "jpg" | "jpeg" | "webp" | "gif" | "avif" | "heic"))
}

/// `looksLikePackageSpec`: `@` with no filesystem prefix (`@scope/pkg`, `tar@6.2.1`).
fn looks_like_package_spec(clean: &str) -> bool {
    // `node_modules/@types/node/index.d.ts` is a path, and `logo@2x.png` is an image.
    if clean.split_once('@').is_some_and(|(n, r)| !n.is_empty() && !n.contains(['/', '\\']) && scaled_image(r)) {
        return false;
    }
    clean.split(['\\', '/']).next().is_some_and(|s| s.contains('@')) && !has_filesystem_prefix(clean)
}

/// `/^file:\/\//i` and the quotes `/^["']|["']$/g`, removed.
fn clean_href(text: &str) -> &str {
    let mut t = text;
    if t.get(..7).is_some_and(|p| p.eq_ignore_ascii_case("file://")) {
        t = &t[7..];
    }
    let t = t.strip_prefix(['"', '\'']).unwrap_or(t);
    t.strip_suffix(['"', '\'']).unwrap_or(t)
}

/// `&&`, `||` or one of `|<>;&`.
fn has_shell_operator(t: &str) -> bool {
    t.contains("&&") || t.contains("||") || t.contains(['|', '<', '>', ';', '&'])
}

/// `looksLikeSpacedFilePath`: a path with a space, a directory separator and a filename.
fn looks_like_spaced_file_path(text: &str) -> bool {
    let clean = clean_href(text);
    if clean.is_empty() || !clean.chars().any(char::is_whitespace) || has_shell_operator(clean) {
        return false;
    }
    if !clean.contains(['\\', '/']) || looks_like_package_spec(clean) {
        return false;
    }
    has_filename_extension(clean)
}

/// `looksLikeShellCommand`.
pub fn looks_like_shell_command(text: &str) -> bool {
    let t = text.trim();
    if t.is_empty() {
        return false;
    }
    if has_shell_operator(t) || t.starts_with(['-', '+']) {
        return true;
    }
    if t.chars().any(char::is_whitespace) {
        return !looks_like_spaced_file_path(t);
    }
    let base = strip_exec_ext(t).unwrap_or(t);
    SHELL_LAUNCHERS.contains(&base.to_ascii_lowercase().as_str())
}

/// `isExternalUrl`: `http://` or `https://`, any case.
pub fn is_external_url(href: &str) -> bool {
    let l = href.get(..8).unwrap_or(href).to_ascii_lowercase();
    l.starts_with("http://") || l.starts_with("https://")
}

/// `looksLikeFilePath`.
pub fn looks_like_file_path(href: &str) -> bool {
    let h = href.trim();
    if h.is_empty() || h.starts_with('#') {
        return false;
    }
    let lower = h.to_ascii_lowercase();
    const SCHEMES: &[&str] = &["http:", "https:", "mailto:", "tel:", "data:", "javascript:", "spill:", "artifact:", "job:", "agent:", "conflict:"];
    if SCHEMES.iter().any(|s| lower.starts_with(s)) || looks_like_shell_command(h) {
        return false;
    }
    let clean = clean_href(h);
    if looks_like_package_spec(clean) {
        return false;
    }
    if !clean.contains(['\\', '/']) && strip_exec_ext(clean).is_some() {
        return false;
    }
    has_filesystem_prefix(clean) || has_filename_extension(clean)
}

/// `looksLikePathInlineCode`: inline code that is a file link. A bare `backend.py` is not one:
/// it needs a filesystem prefix or a directory separator.
pub fn looks_like_path_inline_code(text: &str) -> bool {
    let t = text.trim();
    if t.is_empty() || t.contains('\n') || t.encode_utf16().count() > 260 || t.starts_with(['-', '+']) {
        return false;
    }
    if t.chars().any(char::is_whitespace) {
        return looks_like_spaced_file_path(t);
    }
    if looks_like_shell_command(t) || !looks_like_file_path(t) {
        return false;
    }
    let clean = clean_href(t);
    has_filesystem_prefix(clean) || clean.contains(['\\', '/'])
}

/// `decodeURIComponent`: `None` for a bad escape or bytes that are not UTF-8.
pub fn percent_decode(s: &str) -> Option<String> {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' {
            let hex = s.get(i + 1..i + 3).filter(|h| h.bytes().all(|c| c.is_ascii_hexdigit()))?;
            out.push(u8::from_str_radix(hex, 16).ok()?);
            i += 3;
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    String::from_utf8(out).ok()
}

/// `/^(.+\.\w{1,8}):(\d+)(?:-\d+)?(?::(\d+))?$/`: the path, the line and the column.
fn split_line_suffix(raw: &str) -> Option<(&str, u64, Option<u64>)> {
    let is_digits = |t: &str| !t.is_empty() && t.bytes().all(|c| c.is_ascii_digit());
    // `.+` is greedy: the path takes the last colon that leaves a valid tail.
    for (i, _) in raw.match_indices(':').collect::<Vec<_>>().into_iter().rev() {
        let (path, tail) = (&raw[..i], &raw[i + 1..]);
        let Some(dot) = path.rfind('.') else { continue };
        let ext = &path[dot + 1..];
        if dot == 0 || ext.is_empty() || ext.len() > 8 || !ext.chars().all(w) {
            continue;
        }
        let (line_part, col) = match tail.split_once(':') {
            Some((l, c)) if is_digits(c) => (l, Some(c)),
            Some(_) => continue,
            None => (tail, None),
        };
        let line = match line_part.split_once('-') {
            Some((l, e)) if is_digits(e) => l,
            Some(_) => continue,
            None => line_part,
        };
        if !is_digits(line) {
            continue;
        }
        return Some((path, line.parse().ok()?, col.and_then(|c| c.parse().ok())));
    }
    None
}

/// `parseFileHref`: the path and the `:line[:col]` tail of a file link, `None` when it is not one.
pub fn parse_file_href(href: &str) -> Option<FileHref> {
    if !looks_like_file_path(href) {
        return None;
    }
    let t = href.trim();
    let t = t.strip_prefix(['"', '\'']).unwrap_or(t);
    let mut raw = t.strip_suffix(['"', '\'']).unwrap_or(t).to_owned();
    let (mut line, mut col) = (None, None);
    if let Some((p, l, c)) = split_line_suffix(&raw) {
        (line, col) = (Some(l), c);
        raw = p.to_owned();
    }
    if raw.get(..5).is_some_and(|p| p.eq_ignore_ascii_case("file:")) {
        // `new URL(raw)`: a local host only, no query, no fragment, no encoded separator.
        let rest = raw[5..].strip_prefix("//")?;
        let (host, path) = rest.split_at(rest.find('/').unwrap_or(rest.len()));
        if !(host.is_empty() || host.eq_ignore_ascii_case("localhost")) || path.contains(['?', '#']) {
            return None;
        }
        let lower = path.to_ascii_lowercase();
        if lower.contains("%2f") || lower.contains("%5c") {
            return None;
        }
        raw = percent_decode(path)?;
    } else if let Some(colon) = raw.find(':')
        && colon > 0
        && raw.as_bytes()[0].is_ascii_alphabetic()
        && raw[1..colon].bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'+' | b'.' | b'-'))
        && !drive_prefix(&raw)
    {
        return None;
    }
    if raw.chars().any(|c| (c as u32) < 0x20 || c as u32 == 0x7f) {
        return None;
    }
    let b = raw.as_bytes();
    if b.len() >= 4 && b[0] == b'/' && drive_prefix(&raw[1..]) {
        raw.remove(0);
    }
    if raw.is_empty() {
        return None;
    }
    Some(FileHref { path: raw, line, col })
}

/// `looksLikeSpillUri`.
fn looks_like_spill_uri(t: &str) -> bool {
    let ok = |p: &str| !p.is_empty() && p.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
    t.len() <= 200 && t.strip_prefix("spill://").and_then(|r| r.split_once('/')).is_some_and(|(a, b)| ok(a) && ok(b))
}

/// `looksLikeJobId`.
fn looks_like_job_id(t: &str) -> bool {
    if t.is_empty() || t.len() > 80 || t.contains(['\\', '/']) || t.chars().any(char::is_whitespace) {
        return false;
    }
    let alnum = |s: &str| s.bytes().all(|c| c.is_ascii_alphanumeric());
    if let Some(h) = t.strip_prefix("job_") {
        return h.len() == 12 && h.bytes().all(|c| c.is_ascii_hexdigit());
    }
    let Some(rest) = t.strip_prefix("local-") else { return false };
    for kind in ["swarm-", "cmd-", "cmdbatch-"] {
        if let Some(id) = rest.strip_prefix(kind)
            && id.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
            && id.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
        {
            return true;
        }
    }
    (1..=32).contains(&rest.len()) && alnum(rest)
}

/// `classifyTranscriptTarget`, kind `file`: the file that a press on a link of the transcript
/// opens, `None` for a URL, a spill, a job, a command or text that is not a path.
pub fn file_target(href: &str) -> Option<String> {
    let h = href.trim();
    if h.is_empty() || is_external_url(h) || looks_like_spill_uri(h) || looks_like_job_id(h) || h.starts_with("#command/") {
        return None;
    }
    if let Some(enc) = h.strip_prefix("#file/") {
        return percent_decode(enc).filter(|p| !p.is_empty() && looks_like_file_path(p));
    }
    looks_like_path_inline_code(h).then(|| h.to_owned())
}

/// `looksLikeSpillUri`, public for the link router.
pub fn is_spill_uri(href: &str) -> bool {
    looks_like_spill_uri(href.trim())
}

/// `looksLikeJobId`, public for the link router.
pub fn is_job_id(href: &str) -> bool {
    looks_like_job_id(href.trim())
}

/// `classifyTranscriptTarget(href).kind != "none"` for the kinds that this client opens: a URL,
/// a spill, a job and a file. React has no command index here either, so a `#command/` link
/// that names no live command is kind `none`.
pub fn link_opens(href: &str) -> bool {
    let h = href.trim();
    !h.is_empty() && (is_external_url(h) || looks_like_spill_uri(h) || looks_like_job_id(h) || file_target(h).is_some())
}

/// What a press on the goal of a tool row opens (`AgentLinkKind`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GoalKind {
    None,
    File,
    Url,
    Command,
    Image,
    Workspace,
    Job,
    Spill,
}

/// `classifyActionGoal` (`lib/agentLinks.ts`): what the goal `goal` of a call of tool `kind` is.
/// `kind` is the Marionette name of the tool ("read_file").
pub fn goal_kind(kind: &str, goal: &str) -> GoalKind {
    let (k, g) = (kind.to_lowercase(), goal.trim());
    if g.is_empty() {
        return GoalKind::None;
    }
    match k.as_str() {
        "view_image" => return GoalKind::Image,
        "open_project" => return GoalKind::Workspace,
        "read_file" | "write_file" | "edit_file" | "hash_edit" => return GoalKind::File,
        "web_fetch" => return GoalKind::Url,
        // The query of a search is text, also when it looks like a command. The goal of a batch is
        // a count, and a job of workers belongs in the Jobs card.
        "web_search" | "query_wiki" | "run_command_batch" | "run_implement" | "run_parallel" | "run_swarm" | "route_task" => return GoalKind::None,
        "run_command" | "run_ipython" | "shell" | "bash" | "execute" => return GoalKind::Command,
        _ if k.contains("codegraph") || k.starts_with("search_") => return GoalKind::None,
        _ => {}
    }
    if is_external_url(g) {
        GoalKind::Url
    } else if k == "spill" || looks_like_spill_uri(g) {
        GoalKind::Spill
    } else if k == "job" || looks_like_job_id(g) {
        GoalKind::Job
    } else if looks_like_shell_command(g) {
        if k.is_empty() || k == "run_terminal" { GoalKind::Command } else { GoalKind::None }
    } else if looks_like_file_path(g) {
        GoalKind::File
    } else {
        GoalKind::None
    }
}

/// `openAgentFile`: the `shell::OPEN_FILE` value of a press on a file link. It is not trusted:
/// a path that does not resolve gives a notice and opens no tab.
pub fn open_request(target: &str) -> Option<Value> {
    let f = parse_file_href(target)?;
    let mut req = json!({ "path": f.path });
    if let Some(l) = f.line {
        req["line"] = json!(l);
    }
    if let Some(c) = f.col {
        req["col"] = json!(c);
    }
    Some(req)
}

/// The inline code spans of `src` that are file links, each with the text that Markdown draws.
/// The timeline asks for this set to know which inline code is a link.
pub fn inline_code_paths(src: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    // The parser makes two spaces of a Windows line end in a span, and the timeline draws one.
    for event in Parser::new_ext(&src.replace("\r\n", "\n"), MARKDOWN) {
        if let Event::Code(code) = event
            && looks_like_path_inline_code(&code)
            && !out.iter().any(|c| **c == *code)
        {
            out.push(code.into_string());
        }
    }
    out
}

// ---- `autolinkAgentText` ----

/// A node of the `BARE_PATH` pattern. [`Pat::m`] matches it as JavaScript does: alternatives in
/// order, greedy and lazy repeats with backtracking, so the same text gives the same link.
enum Pat {
    Set(fn(char) -> bool),
    Lit(char),
    Seq(Vec<Pat>),
    Alt(Vec<Pat>),
    Rep(Box<Pat>, usize, Option<usize>, bool),
    /// A lookahead: the rest of the line holds a space.
    SpaceAhead,
    /// The end lookahead `(?=[\s).,]|$)`.
    EndAhead,
}

/// The work limit of one line. A line that needs more steps gets no links (the regex of React
/// would finish, but a pathological line must not stall a frame).
const STEP_LIMIT: usize = 200_000;

/// The longest path in chars. The matcher calls itself for each char, so this bounds its stack.
const PATH_MAX: usize = 512;

struct Run<'a> {
    s: &'a [char],
    steps: std::cell::Cell<usize>,
    /// Where the match that runs now ends at the latest.
    end: std::cell::Cell<usize>,
}

impl Pat {
    fn m(&self, r: &Run, i: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
        let n = r.steps.get() + 1;
        r.steps.set(n);
        if n > STEP_LIMIT || i > r.end.get() {
            return false;
        }
        let s = r.s;
        match self {
            Pat::Set(f) => i < s.len() && f(s[i]) && k(i + 1),
            Pat::Lit(c) => i < s.len() && s[i] == *c && k(i + 1),
            Pat::Seq(v) => seq(v, r, i, k),
            Pat::Alt(v) => v.iter().any(|a| a.m(r, i, k)),
            Pat::Rep(p, min, max, greedy) => rep(p, *min, *max, *greedy, r, i, 0, k),
            Pat::SpaceAhead => s[i..].contains(&' ') && k(i),
            Pat::EndAhead => (i == s.len() || s[i].is_whitespace() || matches!(s[i], ')' | '.' | ',')) && k(i),
        }
    }
}

fn seq(v: &[Pat], r: &Run, i: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    match v.split_first() {
        None => k(i),
        Some((first, rest)) => first.m(r, i, &mut |j| seq(rest, r, j, &mut *k)),
    }
}

#[allow(clippy::too_many_arguments)]
fn rep(p: &Pat, min: usize, max: Option<usize>, greedy: bool, r: &Run, i: usize, count: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    let more = max.is_none_or(|m| count < m);
    let again = |k: &mut dyn FnMut(usize) -> bool| more && p.m(r, i, &mut |j| j != i && rep(p, min, max, greedy, r, j, count + 1, &mut *k));
    if greedy {
        again(k) || (count >= min && k(i))
    } else {
        (count >= min && k(i)) || again(k)
    }
}

fn plus(p: Pat) -> Pat {
    Pat::Rep(Box::new(p), 1, None, true)
}
fn star(p: Pat) -> Pat {
    Pat::Rep(Box::new(p), 0, None, true)
}
fn word_dot_dash(c: char) -> bool {
    w(c) || c == '.' || c == '-'
}
fn word_dash(c: char) -> bool {
    w(c) || c == '-'
}
fn sep(c: char) -> bool {
    c == '\\' || c == '/'
}

/// `(?:[A-Za-z]:[\\/]|\/|\.{1,2}[\\/])`.
fn prefix() -> Pat {
    Pat::Alt(vec![
        Pat::Seq(vec![Pat::Set(|c| c.is_ascii_alphabetic()), Pat::Lit(':'), Pat::Set(sep)]),
        Pat::Lit('/'),
        Pat::Seq(vec![Pat::Rep(Box::new(Pat::Lit('.')), 1, Some(2), true), Pat::Set(sep)]),
    ])
}

/// `\.\w{1,8}(?::\d+){0,2}`.
fn ext_tail() -> Vec<Pat> {
    vec![
        Pat::Lit('.'),
        Pat::Rep(Box::new(Pat::Set(w)), 1, Some(8), true),
        Pat::Rep(Box::new(Pat::Seq(vec![Pat::Lit(':'), plus(Pat::Set(|c| c.is_ascii_digit()))])), 0, Some(2), true),
    ]
}

/// `BARE_PATH` after its lead: the three forms in React's order, each with the end lookahead.
fn bare_path() -> Pat {
    // `[\w.-]+(?: [\w-]+)*` and `[\w-]+(?: [\w-]+)*`.
    let spaced = |first: fn(char) -> bool| Pat::Seq(vec![plus(Pat::Set(first)), star(Pat::Seq(vec![Pat::Lit(' '), plus(Pat::Set(word_dash))]))]);
    let mut a = vec![prefix(), Pat::SpaceAhead, plus(Pat::Seq(vec![spaced(word_dot_dash), Pat::Set(sep)])), spaced(word_dash)];
    a.extend(ext_tail());
    let mut b = vec![prefix(), Pat::Rep(Box::new(Pat::Set(|c| !c.is_whitespace() && !matches!(c, '`' | '"' | '\'' | '<' | '>' | ']' | '|'))), 1, None, false)];
    b.extend(ext_tail());
    let mut c = vec![plus(Pat::Seq(vec![plus(Pat::Set(word_dot_dash)), Pat::Lit('/')])), plus(Pat::Set(word_dot_dash))];
    c.extend(ext_tail());
    Pat::Alt([a, b, c].into_iter().map(|mut v| {
        v.push(Pat::EndAhead);
        Pat::Seq(v)
    }).collect())
}

const MARKDOWN: Options = Options::ENABLE_TABLES.union(Options::ENABLE_STRIKETHROUGH).union(Options::ENABLE_TASKLISTS);

/// The places of `text` that are no prose (code, HTML blocks, links, images, link definitions), in
/// order. The bool is true for a place that ends the line before it.
fn no_prose(text: &str) -> Vec<(Range<usize>, bool)> {
    let events = Parser::new_ext(text, MARKDOWN).into_offset_iter();
    let mut out: Vec<_> = events.reference_definitions().iter().map(|(_, d)| (d.span.clone(), true)).collect();
    out.extend(events.filter_map(|(event, at)| match event {
        Event::Start(Tag::CodeBlock(_) | Tag::HtmlBlock) => Some((at, true)),
        Event::Code(_) | Event::Start(Tag::Link { .. } | Tag::Image { .. }) => Some((at, false)),
        _ => None,
    }));
    out.sort_by_key(|(at, _)| at.start);
    out
}

/// `text` with each place of `edits` (in order) replaced.
fn rewrite(text: &str, edits: Vec<(Range<usize>, String)>) -> String {
    let mut out = String::with_capacity(text.len());
    let mut done = 0;
    for (at, new) in edits {
        out.push_str(&text[done..at.start]);
        out.push_str(&new);
        done = at.end;
    }
    out.push_str(&text[done..]);
    out
}

/// `autolinkAgentText`: each bare path of the prose becomes `` [`path`](path) `` (a path with a
/// space or a bracket gets `<path>` as its destination), and each bare `spill://` URI a link.
/// Code and links stay as they are. Bare URLs stay: the Markdown reader links them itself.
pub fn autolink(text: &str) -> String {
    let pat = bare_path();
    // The chars of the prose and where each is in `text`. A place that is no prose is one char
    // that no path can hold.
    let mut chars: Vec<(usize, char)> = Vec::new();
    let mut i = 0;
    for (skip, ends_line) in no_prose(text) {
        // A place in the one before it: the image of a link.
        if skip.start < i {
            continue;
        }
        chars.extend(text[i..skip.start].char_indices().map(|(n, c)| (i + n, c)));
        chars.push((skip.start, if ends_line { '\n' } else { '`' }));
        i = skip.end;
    }
    chars.extend(text[i..].char_indices().map(|(n, c)| (i + n, c)));
    let (at, chars): (Vec<usize>, Vec<char>) = chars.into_iter().chain([(text.len(), '\n')]).unzip();
    let (mut edits, mut from) = (Vec::new(), 0);
    for line in chars.split(|c| *c == '\n') {
        edits.extend(line_links(&pat, line).into_iter().map(|(l, new)| (at[from + l.start]..at[from + l.end], new)));
        from += line.len() + 1;
    }
    rewrite(text, edits)
}

/// `MarkdownLink` with kind `none` draws its label as plain text (`<span>{children}</span>`).
/// Each such link of the prose becomes its label, so the Markdown draws no link for it.
/// Images (`![alt](src)`) and code stay as they are.
pub fn unlink_dead(text: &str) -> String {
    if !text.contains('[') {
        return text.to_owned();
    }
    // Each dead link, its label, and where the text of its line starts.
    let mut edits: Vec<(Range<usize>, &str, usize)> = Vec::new();
    let mut live = Vec::new();
    // The dead link that is open, and the end of its label up to now.
    let mut dead: Option<(Range<usize>, usize)> = None;
    let mut collapsed = false;
    let mut images = 0;
    let mut line = None;
    for (event, at) in Parser::new_ext(text, MARKDOWN).into_offset_iter() {
        let line_at = match &event {
            Event::Start(Tag::Link { .. } | Tag::Image { .. } | Tag::Emphasis | Tag::Strong | Tag::Strikethrough) => *line.get_or_insert(at.start),
            // A label of two lines belongs to the line of its link.
            Event::Start(_) | Event::SoftBreak | Event::HardBreak if dead.is_none() => {
                line = None;
                at.end
            }
            _ => *line.get_or_insert(at.start),
        };
        match event {
            Event::Start(Tag::Link { link_type: link_type @ (LinkType::Inline | LinkType::Reference | LinkType::Collapsed | LinkType::Shortcut), dest_url, .. }) if images == 0 && !link_opens(&dest_url) => {
                let label = at.start + 1;
                dead = Some((at, label));
                collapsed = link_type == LinkType::Collapsed;
                continue;
            }
            Event::Start(Tag::Link { .. }) => live.push(&text[at.clone()]),
            Event::End(TagEnd::Link) => {
                if let Some((mut link, end)) = dead.take()
                    && let Some(n) = text[end..link.end].find(']')
                {
                    let label = &text[link.start + 1..end + n];
                    // The parser leaves the `[]` of `[label][]` out.
                    if collapsed && text[link.end..].starts_with("[]") {
                        link.end += 2;
                    }
                    // An empty line would end the paragraph.
                    edits.push((link, if label.trim().is_empty() { "\u{200b}" } else { label }, line_at));
                }
            }
            Event::Start(Tag::Image { .. }) => images += 1,
            Event::End(TagEnd::Image) => images -= 1,
            _ => {}
        }
        if let Some((_, end)) = &mut dead {
            *end = at.end.max(*end);
        }
    }
    let mut out = text.to_owned();
    // From the end, so the places before an edit stay as they are.
    let mut edits = edits.into_iter().rev().peekable();
    while let Some((link, label, line_at)) = edits.next() {
        out.replace_range(link, label);
        if edits.peek().is_none_or(|next| next.2 != line_at) {
            keep_line_as_text(&mut out, line_at);
        }
    }
    // `[[a](dead)](b)` was text around a dead link. With the label alone it must stay text.
    let mut live = live.into_iter().peekable();
    let links = Parser::new_ext(&out, MARKDOWN).into_offset_iter().filter(|(e, _)| matches!(e, Event::Start(Tag::Link { .. })));
    let new: Vec<usize> = links.filter(|(_, at)| live.next_if_eq(&&out[at.clone()]).is_none()).map(|(_, at)| at.start).collect();
    for at in new.into_iter().rev() {
        out.insert(at, '\\');
    }
    out
}

/// Escapes the mark at `at`, the start of the text of a line, when the line reads as a block (a
/// heading, a list, a rule) and not as the text of a paragraph.
fn keep_line_as_text(out: &mut String, at: usize) {
    // Four spaces are a code block. Markdown does not draw the spaces at the start of a line.
    let spaces = out[at..].len() - out[at..].trim_start_matches([' ', '\t']).len();
    out.replace_range(at..at + spaces, "");
    let line = out[at..].split(['\n', '\r']).next().unwrap_or("").trim_end();
    let is_text = |src: &str| matches!(Parser::new_ext(src, MARKDOWN).into_offset_iter().next(), Some((Event::Start(Tag::Paragraph), p)) if p.end >= src.len());
    // The line at the start of a paragraph, and below other text: `---` makes a heading or a table
    // of the line above it.
    let above = line.replace(['-', ':'], "a");
    if is_text(line) && is_text(&format!("{above}\n{line}")) {
        return;
    }
    // The mark of `1.` is the period.
    let mark = line.bytes().take_while(u8::is_ascii_digit).count();
    if line[mark..].starts_with(|c: char| c.is_ascii_punctuation()) {
        out.insert(at + mark, '\\');
    }
}

/// The bare paths and `spill://` URIs of one line of prose, each with the link for it.
fn line_links(pat: &Pat, chars: &[char]) -> Vec<(Range<usize>, String)> {
    let run = Run { s: chars, steps: std::cell::Cell::new(0), end: std::cell::Cell::new(0) };
    let mut out = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        if let Some(uri) = spill_uri(&chars[i..]) {
            let end = i + uri.len();
            out.push((i..end, format!("[{uri}]({uri})")));
            i = end;
            continue;
        }
        // `(?:^|[\s(])(...)`: a path starts at the line start or after a space or `(`.
        let mut end = None;
        if i == 0 || chars[i - 1].is_whitespace() || chars[i - 1] == '(' {
            run.end.set(i + PATH_MAX);
            pat.m(&run, i, &mut |e| {
                end = Some(e);
                true
            });
        }
        if run.steps.get() > STEP_LIMIT {
            return Vec::new();
        }
        let Some(e) = end else {
            i += 1;
            continue;
        };
        let path: String = chars[i..e].iter().collect();
        if !is_external_url(&path) && looks_like_file_path(&path) {
            // Markdown takes the `\` of `\_` away.
            let dest = path.replace('\\', "\\\\");
            let dest = if path.contains(|c: char| c.is_whitespace() || matches!(c, '(' | ')')) { format!("<{dest}>") } else { dest };
            out.push((i..e, format!("[`{path}`]({dest})")));
        }
        // `lastIndex` moves to the end of the match whether or not it was replaced.
        i = e.max(i + 1);
    }
    out
}

/// `BARE_SPILL` at the start of `s`. The period of a sentence is not part of it.
fn spill_uri(s: &[char]) -> Option<String> {
    let scheme = "spill://";
    if !s.iter().copied().take(scheme.len()).eq(scheme.chars()) {
        return None;
    }
    let rest: String = s[scheme.len()..].iter().take_while(|&&c| word_dot_dash(c) || c == '/').collect();
    let two = rest.match_indices('/').nth(1).map_or(&*rest, |(n, _)| &rest[..n]);
    Some(format!("{scheme}{}", two.trim_end_matches('.'))).filter(|u| looks_like_spill_uri(u))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_goal_of_a_call_is_what_react_says() {
        use GoalKind::*;
        for (kind, goal, want) in [
            ("read_file", "Makefile", File),
            ("run_command", "ls | wc", Command),
            ("run_command_batch", "command batch (3 commands)", None),
            ("search_files", "a|b", None),
            ("web_fetch", "example.com", Url),
            ("list_files", "https://example.com", Url),
            ("read_output", "spill://f3caa9860da7/call_7", Spill),
            ("wait", "job_0123456789ab", Job),
            ("list_files", "src/lib.rs", File),
            ("open_project", "/Users/dev/work", Workspace),
            ("view_image", "a.png", Image),
            ("grep", "TODO|FIXME", None),
            ("read_file", " ", None),
        ] {
            assert_eq!(goal_kind(kind, goal), want, "{kind} {goal}");
        }
    }

    #[test]
    fn file_paths() {
        assert!(looks_like_file_path("webapp/src/App.tsx"));
        assert!(looks_like_file_path("C:\\a\\b.py"));
        assert!(looks_like_file_path("./foo/bar.py:12"));
        assert!(!looks_like_file_path("https://x.com"));
        assert!(!looks_like_file_path("mailto:a@b.c"));
        assert!(!looks_like_file_path("npm.cmd"));
        assert!(!looks_like_file_path("pytest -q"));
        assert!(!looks_like_file_path("python setup.py"));
        assert!(looks_like_file_path("/Users/me/My Projects/app.ts"));
        assert!(looks_like_file_path("\"/Users/me/My Projects/app.ts\""));
        assert!(!looks_like_file_path("anysphere/ui"));
        assert!(looks_like_file_path("package.json"));
        assert!(looks_like_file_path("/tmp/@scope/pkg/index.ts"));
        for spec in ["@anysphere/ui", "@cursor/july@0.1.40", "tar@6.2.1", "@/lib/utils"] {
            assert!(!looks_like_file_path(spec), "{spec}");
            assert!(!looks_like_path_inline_code(spec), "{spec}");
        }
    }

    #[test]
    fn inline_code() {
        assert!(looks_like_path_inline_code("harness/server.py"));
        assert!(!looks_like_path_inline_code("foo.py:3"));
        assert!(looks_like_path_inline_code("src/foo.py:3"));
        assert!(!looks_like_path_inline_code("--flag"));
        assert!(!looks_like_path_inline_code("npm install"));
        assert!(looks_like_path_inline_code("/Users/me/My Projects/app.ts"));
        assert!(looks_like_path_inline_code("/Users/me/My Projects/app.ts:12"));
        assert!(!looks_like_path_inline_code("backend.py"));
        assert!(!looks_like_path_inline_code("job_thread_id"));
        assert!(!looks_like_path_inline_code("package.json"));
        assert!(looks_like_path_inline_code("~/Downloads/security-assessment-report.md"));
        assert!(looks_like_path_inline_code("~/Projects/Puppetmaster/puppetmaster/router.py"));
    }

    #[test]
    fn hrefs() {
        let f = |p: &str, l: Option<u64>, c: Option<u64>| Some(FileHref { path: p.into(), line: l, col: c });
        assert_eq!(parse_file_href("/Users/me/My Projects/app.ts:12"), f("/Users/me/My Projects/app.ts", Some(12), None));
        assert_eq!(parse_file_href("\"/Users/me/My Projects/app.ts\""), f("/Users/me/My Projects/app.ts", None, None));
        assert_eq!(parse_file_href("src/main.py:10"), f("src/main.py", Some(10), None));
        assert_eq!(parse_file_href("src/main.py:10:4"), f("src/main.py", Some(10), Some(4)));
        assert_eq!(parse_file_href("src/main.py:165-210"), f("src/main.py", Some(165), None));
        assert_eq!(parse_file_href("file:///C:/proj/a.ts"), f("C:/proj/a.ts", None, None));
        assert_eq!(parse_file_href("file:///tmp/space%20%2520.txt:12:3"), f("/tmp/space %20.txt", Some(12), Some(3)));
        assert_eq!(parse_file_href("file://localhost/tmp/a%23b.txt").map(|h| h.path), Some("/tmp/a#b.txt".into()));
        assert_eq!(parse_file_href("/tmp/literal%20.txt").map(|h| h.path), Some("/tmp/literal%20.txt".into()));
        assert_eq!(parse_file_href("file://server/share/a.txt"), None);
        assert_eq!(parse_file_href("file:///tmp/%00.txt"), None);
        assert_eq!(parse_file_href("file:///tmp/a.txt%3A12").map(|h| h.path), Some("/tmp/a.txt:12".into()));
    }

    #[test]
    fn targets() {
        assert_eq!(file_target("harness/compaction_residual.py").as_deref(), Some("harness/compaction_residual.py"));
        assert_eq!(file_target("#file/src%2Fa.ts").as_deref(), Some("src/a.ts"));
        assert_eq!(file_target("backend.py"), None);
        assert_eq!(file_target("https://example.com/a.py"), None);
        assert_eq!(file_target("spill://s/c"), None);
        assert_eq!(file_target("job_abcdef012345"), None);
        assert_eq!(open_request("src/a.py:3:2"), Some(json!({"path": "src/a.py", "line": 3, "col": 2})));
    }

    #[test]
    fn autolinks() {
        let out = autolink("See https://example.com/docs and webapp/src/App.tsx please.");
        assert!(out.contains("[`webapp/src/App.tsx`](webapp/src/App.tsx)"), "{out}");
        assert!(out.contains("https://example.com/docs and"), "{out}");
        let out = autolink("Open /Users/me/My Projects/app.ts next.");
        assert!(out.contains("[`/Users/me/My Projects/app.ts`](</Users/me/My Projects/app.ts>)"), "{out}");
        let src = "The critical tar@6.2.1 finding and @anysphere/ui stay plain.";
        assert_eq!(autolink(src), src);
        let src = "```\npath/to/x.py\n```\nAlready [ok](src/a.ts) and `keep/me.py`.";
        assert_eq!(autolink(src), src);
        let src = "Starting Plan Steps Done job_thread_id backend.py PROGRESS.";
        assert_eq!(autolink(src), src);
        let src = "Dispatched job_abcdef012345 and local-swarm-a1 already.";
        assert_eq!(autolink(src), src);
        assert_eq!(autolink("Edit ~/Projects/x/router.py now"), "Edit ~/Projects/x/router.py now");
        assert_eq!(autolink("(see harness/a.py:12, then b/c.rs)"), "(see [`harness/a.py:12`](harness/a.py:12), then [`b/c.rs`](b/c.rs))");
    }

    #[test]
    fn dead_links() {
        assert_eq!(unlink_dead(&autolink("see src/a.py now")), autolink("see src/a.py now"));
        assert_eq!(unlink_dead("[x](bare.py)"), "x");
        assert_eq!(unlink_dead("[x](src/a.py)"), "[x](src/a.py)");
        assert_eq!(unlink_dead("a\n[](bare.py)\nb"), "a\n\u{200b}\nb");
        assert_eq!(unlink_dead("[x](bare.py)[]"), "x[]");
        assert_eq!(unlink_dead("see [x][r], [r][] and [r]\n\n[r]: bare.py"), "see x, r and r\n\n[r]: bare.py");
        assert_eq!(unlink_dead("[x](b.py) [[a](bare.py)](src/a.py) [y](c/d.py)"), r"x \[a](src/a.py) [y](c/d.py)");
        assert_eq!(unlink_dead("[x](https://e.com/a)"), "[x](https://e.com/a)");
        assert_eq!(unlink_dead("[x](job_0123456789ab)"), "[x](job_0123456789ab)");
        assert_eq!(unlink_dead("[x](#command/abc)"), "x");
        assert_eq!(unlink_dead("![x](bare.png)"), "![x](bare.png)");
        assert_eq!(unlink_dead("`[x](bare.py)`"), "`[x](bare.py)`");
        assert_eq!(unlink_dead("```\n[x](bare.py)\n```"), "```\n[x](bare.py)\n```");
        assert_eq!(unlink_dead("[`a b.py`](<src/a b.py>)"), "[`a b.py`](<src/a b.py>)");
        assert_eq!(unlink_dead("[x](src/a.py \"title\")"), "[x](src/a.py \"title\")");
        for src in ["[page.tsx](app/(dashboard)/page.tsx)", "[![b](x.png)](https://e.com/a)", "[`foo.py`](src/foo.py)", "[x](src/a.py \"smile :(\")"] {
            assert_eq!(unlink_dead(&autolink(src)), src);
        }
    }

    #[test]
    fn a_code_block_has_no_links() {
        let code = "handlers[name](args) src/a.py";
        for src in [
            format!("~~~\n{code}\n~~~"),
            format!("> ```\n> {code}\n> ```"),
            format!("````\n```\n{code}\n```\n{code}\n````"),
            format!("text\n\n    {code}\n\n    {code}"),
            format!("- ```\n  {code}\n  ```"),
        ] {
            assert_eq!(autolink(&src), src);
            assert_eq!(unlink_dead(&src), src);
        }
        for before in ["> ```\n> a", "- item\n\n    more", "```a``` b\n", "~~~\na\n~~~"] {
            let out = autolink(&format!("{before}\nsee src/a.py"));
            assert!(out.ends_with("[`src/a.py`](src/a.py)"), "{out}");
        }
        assert!(autolink("- item\n\n    src/a.py").contains("]("), "a paragraph of a list item is no code");
        for before in ["## Run\n    ", "- item\n\n        ", "- a\n  - b\n\n        ", "- a\n  - b\n\n  c\n\n      "] {
            let src = format!("{before}{code}");
            assert_eq!(unlink_dead(&autolink(&src)), src);
        }
        assert!(autolink("\n\u{3000}\u{3000}\u{6587} src/a.py").contains("]("), "a wide space is no indent");
    }

    /// The rules of Markdown that a reader by lines gets wrong.
    #[test]
    fn only_markdown_code_and_links_count() {
        let same = |src: &str| assert_eq!(unlink_dead(&autolink(src)), src);
        // A fence line with four spaces more is code, and it opens no fence in a paragraph.
        same("```\n    ```\nsee src/a.py\n```");
        assert!(autolink("text\n    ```\nsee src/a.py").contains("]("));
        // Ten digits and a line of marks are no list item.
        assert!(autolink("1234567890. ```\nsee src/a.py").contains("]("));
        same("- - -\n    see src/a.py");
        same(r"\[x](bare.py)");
        same("[x](bare b)");
        same("`` a`b [x](bare.py) ``");
        same("[a]: src/a.py");
        assert_eq!(unlink_dead(r"a [b\] `c](d)`](bare.py) e"), r"a b\] `c](d)` e");
    }

    /// The label is text, also where it reads as a heading, a list or a rule at a line start.
    #[test]
    fn the_label_of_a_dead_link_starts_no_block() {
        for (src, want) in [
            ("[# Title](bare.py)", r"\# Title"),
            ("> - [- a](b.py)", r"> - \- a"),
            ("a\n[1](b.py)[.](c.py) x\n[2) y](b.py)", "a\n1\\. x\n2\\) y"),
            ("a\r\n[---](b.py)\r\nc", "a\r\n\\---\r\nc"),
            ("a | b\n[-|-](b.py)", "a | b\n\\-|-"),
            ("[- a\nb](b.py) [c](d.py)\n[- e](f.py)", "\\- a\nb c\n\\- e"),
            ("[    a](b.py) *c*", "a *c*"),
            ("[[a]](b.py): c", r"\[a]: c"),
            ("[<div>](b.py)", r"\<div>"),
            ("a [# b](b.py) [`c`](d.py)\n[**e**](b.py)", "a # b `c`\n**e**"),
        ] {
            assert_eq!(unlink_dead(src), want, "{src}");
        }
    }

    #[test]
    fn a_path_with_a_bracket_is_one_link() {
        let out = autolink("see /tmp/a)b.py now");
        assert_eq!(out, "see [`/tmp/a)b.py`](</tmp/a)b.py>) now");
        assert_eq!(unlink_dead(&out), out);
    }

    #[test]
    fn a_bare_spill_uri_is_a_link() {
        let link = "[spill://f3caa9860da7/call_7](spill://f3caa9860da7/call_7)";
        assert_eq!(autolink("Saved at spill://f3caa9860da7/call_7."), format!("Saved at {link}."));
        assert_eq!(unlink_dead(&autolink(link)), link);
    }

    /// Markdown reads `\_` as `_`, so the link doubles each backslash.
    #[test]
    fn a_windows_path_keeps_its_backslashes() {
        let out = autolink(r"see C:\proj\_x\a.py now");
        assert_eq!(out, r"see [`C:\proj\_x\a.py`](C:\\proj\\_x\\a.py) now");
        assert_eq!(unlink_dead(&out), out);
    }

    #[test]
    fn a_very_long_word_does_not_overflow_the_stack() {
        let src = "a".repeat(100_000);
        assert_eq!(autolink(&src), src);
    }

    #[test]
    fn code_spans() {
        let src = "Read `harness/compaction_residual.py` and `backend.py`.\n```\n`in/fence.py`\n```\n`` a/b.rs ``";
        assert_eq!(inline_code_paths(src), vec!["harness/compaction_residual.py".to_owned(), "a/b.rs".to_owned()]);
        for src in ["> see `docs/my\n> file.rs`", "`docs/my\r\nfile.rs`"] {
            assert_eq!(inline_code_paths(src), ["docs/my file.rs"]);
        }
    }
}
