//! The `@` mention picker and the terminal mentions of the composer.
//!
//! React sources: `composerInput.ts` (`detectComposerTrigger`, the inserts, `filterMentionPaths`),
//! `slashCommands.ts` (`formatMentionListingCapMessage`), `Conversation.tsx` lines 2048-2318 (the
//! file list, the symbol search, the inserts) and `ComposerDock.tsx` lines 801-954 (the list).
//! Terminal mentions: `lib/terminalSelection.ts` and `terminalSelectionCache.ts`.
//!
//! The trigger comes from the field text and the caret in each frame. Escape or an insert closes
//! the open list until the text changes again (React `handleInputChange` runs on each change).

use crate::{ComposerHost, FIELD_KEY, body, fast, slash};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Color, El, Icon, Key, KeyEvent, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// `api.getWorkspaceFiles`.
pub const FILES: &str = "/api/workspace/files";
/// `api.searchSymbols`.
const SYMBOLS: &str = "/api/workspace/symbols?q=";

/// The field text at which the user closed the lists (Escape, an insert). They stay closed
/// until the text changes.
const DISMISSED: &str = "composer.suggest_dismissed";
/// The selected mention row: `{"q": <query>, "i": <index>}`.
const SELECTED: &str = "composer.mention_selected";
/// The wall clock second of the last file list read (`mentionListedAtRef`).
const FILES_AT: &str = "composer.mention_files_at";
/// The symbol search that waits for its 150 ms: `{"q", "at", "fired"}`.
const SYMBOL_WAIT: &str = "composer.symbol_wait";
/// The path of the last symbol search that went out. Its reply is the list that shows.
const SYMBOL_SHOWN: &str = "composer.symbol_shown";
/// The key of the bodies with no session.
const NO_SESSION: &str = "_draft";
/// The bodies of the terminal mentions: `{<session or "_draft">: {<label>: <text>}}`.
pub const TERMINAL_BODIES: &str = "composer.terminal_bodies";

/// `ComposerTrigger`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Trigger {
    Slash(String),
    /// The query after `@`, and the byte index of the `@`.
    Mention { query: String, at: usize },
    None,
}

/// `isActiveMentionQuery`.
fn active_query(after: &str) -> bool {
    if after.contains('\n') {
        return false;
    }
    let lower = after.to_lowercase();
    let kind = ["folder:", "symbol:", "codebase:", "terminal:"].into_iter().find(|k| lower.starts_with(k)).unwrap_or("");
    let body = &after[kind.len()..];
    if kind == "terminal:" {
        return false;
    }
    if let Some(rest) = body.strip_prefix('"') {
        return rest.is_empty() || !rest.contains('"');
    }
    if (kind == "folder:" || kind == "symbol:") && body.contains(char::is_whitespace) {
        return false;
    }
    if kind.is_empty() && lower.starts_with("codebase") && lower["codebase".len()..].starts_with(char::is_whitespace) {
        return false;
    }
    if let Some(space) = body.find(char::is_whitespace) {
        // `/\.\w{1,8}(?::\d+){0,2}$/`: the first token looks like `file.ext` (with `:line:col`).
        if looks_complete(&body[..space]) {
            return false;
        }
    }
    true
}

/// `/\.\w{1,8}(?::\d+){0,2}$/` on a token: the token ends in `.ext`, with up to two `:digits`
/// after it. The regex can take fewer `:digits` parts, so each cut is a candidate.
fn looks_complete(token: &str) -> bool {
    let mut cuts = vec![token];
    let mut u = token;
    for _ in 0..2 {
        match u.rsplit_once(':') {
            Some((head, digits)) if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) => {
                cuts.push(head);
                u = head;
            }
            _ => break,
        }
    }
    cuts.into_iter().any(|t| {
        t.rsplit_once('.').is_some_and(|(_, ext)| (1..=8).contains(&ext.len()) && ext.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_'))
    })
}

/// `detectComposerTrigger(val, cursorPosition)`, with byte offsets.
pub fn detect(val: &str, caret: usize) -> Trigger {
    let caret = caret.min(val.len());
    if val.starts_with('/') && !val.contains('\n') {
        match val.find(' ') {
            Some(space) if caret > space => {}
            _ => return Trigger::Slash(val[1..].to_owned()),
        }
    }
    // `lastIndexOf("@", -1)` looks at index 0 only, so a caret at 0 sees an `@` there.
    if caret == 0 {
        return if val.starts_with('@') { Trigger::Mention { query: String::new(), at: 0 } } else { Trigger::None };
    }
    if !val.is_char_boundary(caret) {
        return Trigger::None;
    }
    if let Some(at) = val[..caret].rfind('@') {
        let before = val[..at].chars().next_back();
        if before.is_none_or(char::is_whitespace) {
            let after = &val[at + 1..caret];
            if active_query(after) {
                return Trigger::Mention { query: after.to_owned(), at };
            }
        }
    }
    Trigger::None
}

/// The trigger of the field now, none while the lists are closed for this text.
pub fn current<S: ComposerHost>(s: &S) -> Trigger {
    let e = s.edit();
    if s.shell().local(DISMISSED).and_then(Value::as_str) == Some(e.text.as_str()) {
        return Trigger::None;
    }
    // `selectionStart`.
    detect(&e.text, e.anchor.min(e.focus))
}

/// Closes the lists until the text changes from `text` (`closeComposerMenus`).
pub fn dismiss<S: ShellHost>(s: &mut S, text: &str) {
    s.act(Action::Local(DISMISSED.into(), json!(text)));
}

/// The text changed since the lists closed, so the same text opens them again later.
pub fn reopen_hook<S: ComposerHost>(s: &S) -> Option<El> {
    s.shell().local(DISMISSED).and_then(Value::as_str).filter(|t| *t != s.edit().text)?;
    Some(el().key("composer-suggest-reopen").size(0.0, 0.0).a11y_hidden().on_mount(|s: &mut S, _: &mut Tx| {
        s.act(Action::Local(DISMISSED.into(), Value::Null));
    }))
}

/// `quoteMentionPathIfNeeded`. The backend ends a bare name at the first character that is not a
/// letter, a digit or one of `_-./:`, and takes a `.` or `:` at the end as the end of a sentence
/// (`harness/mention_context.py`), so other names get quotes.
pub fn quote_path(path: &str) -> String {
    if path.is_empty() || (path.len() >= 2 && path.starts_with('"') && path.ends_with('"')) {
        return path.to_owned();
    }
    if path.chars().all(|c| c.is_ascii_alphanumeric() || "_-./:".contains(c)) && !path.ends_with(['.', ':']) {
        return path.to_owned();
    }
    format!("\"{}\"", path.replace('"', ""))
}

/// The mention of a file. The backend reads `codebase`, `codebase:`, `folder:` and `symbol:` at the
/// start as its own words, also in quotes, so a file with such a name gets a `./`.
pub fn file_token(path: &str) -> String {
    let own = path == "codebase" || ["codebase:", "folder:", "symbol:"].iter().any(|w| path.starts_with(w));
    format!("@{}", quote_path(&if own { format!("./{path}") } else { path.to_owned() }))
}

/// What a pick inserts.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Pick {
    File(String),
    Folder(String),
    Symbol(String),
    /// `@codebase`, or `@codebase:<filter>`.
    Codebase(Option<String>),
}

/// `buildMentionInsert`, `buildFolderInsert`, `buildSymbolInsert`, `buildCodebaseInsert`: the
/// text before the `@`, the token and a space, then the text after the caret. Byte offsets.
pub fn insert_text(input: &str, at: usize, caret: usize, pick: &Pick) -> (String, usize) {
    let caret = caret.clamp(at.min(input.len()), input.len());
    let before = &input[..at.min(input.len())];
    let after = &input[caret..];
    let token = match pick {
        Pick::File(p) => file_token(p),
        Pick::Folder(p) => format!("@folder:{}", quote_path(p)),
        Pick::Symbol(n) => format!("@symbol:{}", quote_path(n)),
        Pick::Codebase(f) => match f.as_deref().map(str::trim).filter(|f| !f.is_empty()) {
            Some(f) => format!("@codebase:{}", quote_path(f)),
            None => "@codebase".to_owned(),
        },
    };
    (format!("{before}{token} {after}"), before.len() + token.len() + 1)
}

/// `codebaseMentionMatches`.
pub fn codebase_matches(query: &str) -> bool {
    let q = query.to_lowercase();
    q.is_empty() || "codebase".starts_with(&q) || q.starts_with("codebase")
}

/// `codebaseQueryFromMentionSearch`.
pub fn codebase_filter(search: &str) -> Option<String> {
    if !search.to_lowercase().starts_with("codebase:") {
        return None;
    }
    let f = &search["codebase:".len()..];
    (!f.is_empty()).then(|| f.to_owned())
}

/// `filterMentionPaths`.
pub fn filter_paths(paths: &[String], query: &str, limit: usize) -> Vec<String> {
    let q = query.to_lowercase();
    paths.iter().filter(|p| q.is_empty() || p.to_lowercase().contains(&q)).take(limit).cloned().collect()
}

/// A number with thousands separators (`toLocaleString()` in en-US).
fn grouped(n: u64) -> String {
    let s = n.to_string();
    let mut out = String::new();
    for (i, ch) in s.chars().enumerate() {
        if i > 0 && (s.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

/// The cap note of a truncated listing (`formatMentionListingCapMessage`), or none.
pub fn cap_message(v: &Value) -> Option<String> {
    let files = v["truncated"] == true;
    let folders = v["folders_truncated"] == true;
    if !files && !folders {
        return None;
    }
    let n = |k: &str| v[k].as_f64().map(|x| x as u64);
    let (total, capped) = if files { (n("total"), n("capped")) } else { (None, None) };
    let (ftotal, fcapped) = if folders { (n("folders_total"), n("folders_capped")) } else { (None, None) };
    let mut parts = Vec::new();
    match (total, capped) {
        (Some(t), Some(c)) if t > c => parts.push(format!("Showing {} of {} files", grouped(c), grouped(t))),
        (t, Some(c)) if t.is_none_or(|t| t > c) => parts.push(format!("File listing capped at {} files", grouped(c))),
        _ => {}
    }
    if let (Some(t), Some(c)) = (ftotal, fcapped)
        && t > c
    {
        parts.push(format!("Showing {} of {} folders", grouped(c), grouped(t)));
    }
    Some(if parts.is_empty() { "File listing is capped for large workspaces".into() } else { parts.join(". ") })
}

/// One symbol hit.
#[derive(Clone, Debug, PartialEq)]
pub struct Symbol {
    pub name: String,
    pub kind: String,
    pub path: String,
    pub line: u64,
}

/// The rows of the open list.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Rows {
    pub codebase: bool,
    pub files: Vec<String>,
    pub folders: Vec<String>,
    pub symbols: Vec<Symbol>,
    pub cap: Option<String>,
    /// `codegraphStatus === "indexing"`.
    pub indexing: bool,
}

impl Rows {
    pub fn total(&self) -> usize {
        usize::from(self.codebase) + self.files.len() + self.folders.len() + self.symbols.len()
    }

    /// The pick of row `i` (the `handleKeyDown` Enter order).
    pub fn pick(&self, i: usize, query: &str) -> Option<Pick> {
        let mut i = i;
        if self.codebase {
            if i == 0 {
                return Some(Pick::Codebase(codebase_filter(query)));
            }
            i -= 1;
        }
        if let Some(f) = self.files.get(i) {
            return Some(Pick::File(f.clone()));
        }
        i -= self.files.len();
        if let Some(f) = self.folders.get(i) {
            return Some(Pick::Folder(f.clone()));
        }
        i -= self.folders.len();
        self.symbols.get(i).map(|s| Pick::Symbol(s.name.clone()))
    }

    /// The element key of row `i`.
    fn key(&self, i: usize) -> String {
        match self.pick(i, "") {
            Some(Pick::File(f)) => format!("mention-file-{f}"),
            Some(Pick::Folder(f)) => format!("mention-folder-{f}"),
            Some(Pick::Symbol(_)) => {
                let s = &self.symbols[i + self.symbols.len() - self.total()];
                format!("mention-symbol-{}:{}:{}", s.path, s.line, s.name)
            }
            Some(Pick::Codebase(_)) | None => "mention-codebase".into(),
        }
    }
}

/// Scrolls the list to row `i`.
fn show_row(tx: &mut Tx, r: &Rows, i: usize) {
    tx.scroll_into_view_in("composer-mention-scroll", r.key(i));
}

/// A query that can name a symbol: some text with no space.
fn names_symbol(query: &str) -> bool {
    !query.is_empty() && !query.contains(char::is_whitespace)
}

fn symbols_path(query: &str) -> String {
    format!("{SYMBOLS}{}", crate::encode(query))
}

/// The rows for `query` from the replies the shell holds.
pub fn rows<S: ShellHost>(s: &S, query: &str) -> Rows {
    let shell = s.shell();
    let listing = shell.get(FILES).filter(|v| v["files"].is_array());
    let list = |k: &str| -> Vec<String> {
        listing.and_then(|v| v[k].as_array()).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default()
    };
    let shown = shell.local(SYMBOL_SHOWN).and_then(Value::as_str);
    let reply = shown.filter(|p| names_symbol(query) && shell.get_error(p).is_none()).and_then(|p| shell.get(p));
    let symbols = reply
        .and_then(|v| v["symbols"].as_array())
        .map(|a| {
            a.iter()
                .map(|x| Symbol {
                    name: x["name"].as_str().unwrap_or_default().to_owned(),
                    kind: x["kind"].as_str().unwrap_or_default().to_owned(),
                    path: x["path"].as_str().unwrap_or_default().to_owned(),
                    line: x["line"].as_u64().unwrap_or(0),
                })
                .collect()
        })
        .unwrap_or_default();
    // `setCodegraphStatus` keeps the last status a reply named.
    let indexing = shown.and_then(|p| shell.get(p)).and_then(|v| v["status"].as_str()) == Some("indexing");
    Rows {
        codebase: codebase_matches(query),
        files: filter_paths(&list("files"), query, 10),
        folders: filter_paths(&list("folders"), query, 8),
        symbols,
        cap: listing.and_then(cap_message),
        indexing,
    }
}

fn selected<S: ShellHost>(s: &S, query: &str, n: usize) -> usize {
    let v = s.shell().local(SELECTED);
    let i = v.filter(|v| v["q"].as_str() == Some(query)).and_then(|v| v["i"].as_u64()).unwrap_or(0) as usize;
    i.min(n.saturating_sub(1))
}

fn select<S: ShellHost>(s: &mut S, query: &str, i: usize) {
    let now = s.shell().local(SELECTED);
    if now.and_then(|v| v["q"].as_str()) != Some(query) || now.and_then(|v| v["i"].as_u64()) != Some(i as u64) {
        s.act(Action::Local(SELECTED.into(), json!({"q": query, "i": i})));
    }
}

/// Puts the pick in the field, with the caret after it, and closes the list.
fn apply<S: ComposerHost>(s: &mut S, at: usize, pick: &Pick, tx: &mut Tx) {
    let e = s.edit();
    let caret = e.anchor.min(e.focus);
    let (next, cursor) = insert_text(&e.text, at, caret, pick);
    let e = s.edit_mut();
    e.replace_text(next.clone());
    e.set_caret(cursor);
    e.focused = true;
    dismiss(s, &next);
    // The hits are of the text that the pick replaced.
    s.act(Action::Local(SYMBOL_WAIT.into(), Value::Null));
    s.act(Action::Local(SYMBOL_SHOWN.into(), Value::Null));
    tx.focus(FIELD_KEY, false);
}

/// The keys of an open mention list with rows: the arrows move, Enter inserts. With no row the
/// keys go on.
pub fn on_key<S: ComposerHost>(s: &mut S, query: &str, at: usize, key: &KeyEvent, tx: &mut Tx) -> bool {
    let r = rows(s, query);
    let n = r.total();
    if n == 0 {
        return false;
    }
    let i = selected(s, query, n);
    let mut go = |s: &mut S, i: usize| {
        select(s, query, i);
        show_row(tx, &r, i);
    };
    match key.key {
        Key::Down => go(s, (i + 1) % n),
        Key::Up => go(s, (i + n - 1) % n),
        Key::Enter => {
            // Hits of an older text show until the new search starts. Enter does not take them.
            let old = i >= n - r.symbols.len() && s.shell().local(SYMBOL_SHOWN).and_then(Value::as_str) != Some(symbols_path(query).as_str());
            if !old
                && !tx.key_repeat()
                && let Some(p) = r.pick(i, query)
            {
                apply(s, at, &p, tx);
            }
        }
        _ => return false,
    }
    true
}

/// The hidden hooks of an open list: the file list read when the list opens (again when the
/// last read is older than 5 s), and the symbol search 150 ms after the last change of a query.
pub fn hooks<S: ComposerHost>(s: &S, query: &str) -> Vec<El> {
    let shell = s.shell();
    let mut out = vec![el().key("mention-files").size(0.0, 0.0).a11y_hidden().on_mount(|s: &mut S, _: &mut Tx| {
        let now = s.shell().now;
        let at = s.shell().local(FILES_AT).and_then(Value::as_f64);
        if s.shell().get(FILES).is_none() || at.is_none_or(|t| now - t > 5.0) {
            s.act(Action::Local(FILES_AT.into(), json!(now)));
            s.act(Action::Refresh(FILES.into()));
        }
    })];
    let q = query.to_owned();
    // A new query selects the first row, and a query that comes back keeps its row.
    // The number of rows is a part of the key: the rows of the query before it can show first.
    let n = rows(s, query).total();
    out.push(el().key(format!("mention-top-{query}-{n}")).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, tx: &mut Tx| {
        let r = rows(s, &q);
        show_row(tx, &r, selected(s, &q, r.total()));
    }));
    if !names_symbol(query) {
        return out;
    }
    let wait = shell.local(SYMBOL_WAIT);
    let q = query.to_owned();
    if wait.and_then(|w| w["q"].as_str()) != Some(query) {
        out.push(el().key(format!("mention-symbols-arm-{query}")).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, tx: &mut Tx| {
            let now = s.shell().now;
            s.act(Action::Local(SYMBOL_WAIT.into(), json!({"q": q, "at": now, "fired": false})));
            tx.wake_after(std::time::Duration::from_millis(160));
        }));
        return out;
    }
    let w = wait.cloned().unwrap_or_default();
    if w["fired"] != true {
        let due = w["at"].as_f64().unwrap_or(0.0) + 0.15;
        if shell.now >= due {
            out.push(el().key(format!("mention-symbols-fire-{query}")).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, _: &mut Tx| {
                let path = symbols_path(&q);
                s.act(Action::Local(SYMBOL_WAIT.into(), json!({"q": q, "at": 0.0, "fired": true})));
                s.act(Action::Local(SYMBOL_SHOWN.into(), json!(path)));
                s.act(Action::Refresh(path));
            }));
        } else {
            let left = due - shell.now;
            out.push(el().key(format!("mention-symbols-wake-{query}-{}", (due * 1000.0) as i64)).size(0.0, 0.0).a11y_hidden().on_mount(
                move |_: &mut S, tx: &mut Tx| tx.wake_after(std::time::Duration::from_secs_f64(left.max(0.01))),
            ));
        }
    }
    out
}

static LIBRARY: Icon = Icon {
    name: "lucide-library",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m16 6 4 14"/><path d="M12 6v14"/><path d="M8 8v12"/><path d="M4 4v16"/></g>"#,
};
static FILE_TEXT: Icon = Icon {
    name: "lucide-file-text",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/></g>"#,
};
static FOLDER: Icon = Icon {
    name: "lucide-folder",
    view: 24.0,
    body: r#"<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static CODE: Icon = Icon {
    name: "lucide-code",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></g>"#,
};

const ROW_TYPE: TextStyle = tokens::mono(11.5, 400.0).lh(17.25);
const ROW_ON_TYPE: TextStyle = tokens::mono(11.5, 500.0).lh(17.25);
const HEAD_TYPE: TextStyle = tokens::ui(10.0, 700.0).lh(15.0).tracking(0.5);
const TAG_TYPE: TextStyle = tokens::mono(9.0, 400.0).lh(13.5);
const NOTE_TYPE: TextStyle = tokens::ui(10.0, 400.0).lh(15.0);
const EMPTY_TYPE: TextStyle = tokens::ui(11.0, 400.0).lh(16.5);
const PATH_TYPE: TextStyle = tokens::mono(10.0, 400.0).lh(15.0);
/// `w-[340px] max-h-[250px]`.
const LIST_W: f32 = 340.0;
const LIST_MAX_H: f32 = 250.0;

/// A group header: `px-2.5 py-1 text-ui-10 uppercase font-bold tracking-wider text-faint
/// border-b border-edge/30` (`mt-1` after the first group).
fn header(key: &str, label: &str, gap_above: bool, extra: Option<El>) -> El {
    let c = colors();
    row()
        .key(key.to_owned())
        .w_full()
        .px(tokens::rem(0.625))
        .pt(tokens::rem(0.25))
        .pb(tokens::rem(0.25) + 1.0)
        .mt(if gap_above { tokens::rem(0.25) } else { 0.0 })
        .center_y()
        .justify_between()
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.3))
        .a11y_hidden()
        .child(text(label.to_uppercase()).font(body(HEAD_TYPE)).color(c.faint))
        .children(extra)
}

/// `text-ui-9 font-mono px-1 py-px bg-edge/30 rounded text-muted lowercase`.
fn tag(word: &str) -> El {
    let c = colors();
    row().px(tokens::rem(0.25)).py(1.0).radius(tokens::rem(0.25)).fill(c.edge.alpha(0.3)).child(text(word.to_lowercase()).font(body(TAG_TYPE)).color(c.muted))
}

/// One pickable row.
#[allow(clippy::too_many_arguments)]
fn item<S: ComposerHost>(key: String, glyph: &'static Icon, label: &str, tagged: Option<&str>, on: bool, i: usize, query: &str, at: usize, pick: Pick) -> El {
    let c = colors();
    let q = query.to_owned();
    row()
        .key(key)
        .role("option")
        .label(label.to_owned())
        .w_full()
        .gap(tokens::rem(0.5))
        .px(tokens::rem(0.75))
        .py(tokens::rem(0.375))
        .center_y()
        .fill(if on { c.panel2 } else { Color::TRANSPARENT })
        .hover(if on { Color::TRANSPARENT } else { c.panel2.alpha(0.5) })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .child(icon(glyph, 11.5).color(if on { c.accent } else { c.txt.alpha(0.9) }).opacity(0.6))
        .child(
            text(label.to_owned())
                .font(body(if on { ROW_ON_TYPE } else { ROW_TYPE }))
                .color(if on { c.accent } else { c.txt.alpha(0.9) })
                .nowrap()
                .truncate()
                .min_w(0.0)
                .shrink()
                .grow(1.0),
        )
        .children(tagged.map(tag))
        .on_pointer_move(move |s: &mut S, _| select(s, &q, i))
        .on_press(move |s: &mut S, tx: &mut Tx| apply(s, at, &pick, tx))
}

/// The mention list (`role="listbox" aria-label="Mentions"`).
pub fn view<S: ComposerHost>(s: &S, query: &str, at: usize) -> El {
    let c = colors();
    let r = rows(s, query);
    let sel = selected(s, query, r.total());
    let mut list = col().key("composer-mention-list").role("listbox").label("Mentions").w_full().py(tokens::rem(0.25));
    if r.total() == 0 && r.cap.is_none() {
        list = list.child(row().key("mention-no-matches").px(tokens::rem(0.75)).py(tokens::rem(0.5)).child(text("No matches").font(body(EMPTY_TYPE)).color(c.muted)));
    }
    let mut i = 0;
    if r.codebase {
        list = list.child(header("mention-head-scope", "Scope", false, None));
        list = list.child(item::<S>(r.key(0), &LIBRARY, "Codebase", Some("codebase"), sel == 0, 0, query, at, Pick::Codebase(codebase_filter(query))));
        i += 1;
    }
    if !r.files.is_empty() {
        list = list.child(header("mention-head-files", "Files", r.codebase, None));
        for f in &r.files {
            list = list.child(item::<S>(r.key(i), &FILE_TEXT, f, None, sel == i, i, query, at, Pick::File(f.clone())));
            i += 1;
        }
    }
    if !r.folders.is_empty() {
        list = list.child(header("mention-head-folders", "Folders", true, None));
        for f in &r.folders {
            list = list.child(item::<S>(r.key(i), &FOLDER, f, Some("folder"), sel == i, i, query, at, Pick::Folder(f.clone())));
            i += 1;
        }
    }
    if !r.symbols.is_empty() {
        let note = r.indexing.then(|| text("indexing...").font(body(TAG_TYPE)).color(c.muted));
        list = list.child(header("mention-head-symbols", "Symbols", true, note));
        for sym in &r.symbols {
            let on = sel == i;
            let q = query.to_owned();
            let idx = i;
            let pick = Pick::Symbol(sym.name.clone());
            list = list.child(
                col()
                    .key(r.key(i))
                    .role("option")
                    .label(sym.name.clone())
                    .w_full()
                    .gap(tokens::rem(0.125))
                    .px(tokens::rem(0.75))
                    .py(tokens::rem(0.375))
                    .fill(if on { c.panel2 } else { Color::TRANSPARENT })
                    .hover(if on { Color::TRANSPARENT } else { c.panel2.alpha(0.5) })
                    .motion(fast())
                    .cursor(rune::Cursor::Pointer)
                    .child(
                        row()
                            .w_full()
                            .gap(tokens::rem(0.375))
                            .center_y()
                            .child(icon(&CODE, 11.5).color(if on { c.accent } else { c.txt.alpha(0.9) }).opacity(0.6))
                            .child(text(sym.name.clone()).font(body(ROW_ON_TYPE)).color(if on { c.accent } else { c.txt.alpha(0.9) }).nowrap().truncate().min_w(0.0).shrink().grow(1.0))
                            .child(tag(&sym.kind)),
                    )
                    .child(text(format!("{}:{}", sym.path, sym.line)).font(body(PATH_TYPE)).color(c.muted).nowrap().truncate().pl(tokens::rem(1.25)))
                    .on_pointer_move(move |s: &mut S, _| select(s, &q, idx))
                    .on_press(move |s: &mut S, tx: &mut Tx| apply(s, at, &pick, tx)),
            );
            i += 1;
        }
    }
    if (!r.files.is_empty() || !r.folders.is_empty()) && r.symbols.is_empty() && r.indexing {
        list = list.child(row().key("mention-indexing").w_full().px(tokens::rem(0.75)).py(tokens::rem(0.25)).justify_end().child(text("symbols indexing...").font(body(NOTE_TYPE)).color(c.muted.alpha(0.6))));
    }
    if let Some(cap) = &r.cap {
        list = list.child(
            row()
                .key("mention-cap")
                .w_full()
                .px(tokens::rem(0.75))
                .pt(tokens::rem(0.375) + 1.0)
                .pb(tokens::rem(0.375))
                .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.2))
                .child(text(cap.clone()).font(body(NOTE_TYPE)).color(c.muted)),
        );
    }
    let surface = slash::popup("composer-mention-menu").w(LIST_W).child(col().key("composer-mention-scroll").w_full().max_h(LIST_MAX_H).scroll(rune::ScrollSpec::default()).child(list));
    slash::place(surface)
}

// ---- Terminal mentions ----------------------------------------------------------------------

/// `formatTerminalMention`.
pub fn terminal_mention(label: &str) -> String {
    let t = label.trim();
    if t.is_empty() {
        return String::new();
    }
    if t.contains(char::is_whitespace) { format!("@terminal:\"{}\"", t.replace('"', "")) } else { format!("@terminal:{t}") }
}

/// `appendTerminalMention`.
pub fn append_terminal_mention(draft: &str, label: &str) -> String {
    let token = terminal_mention(label);
    if token.is_empty() || terminal_labels(draft).iter().any(|l| terminal_labels(&token).contains(l)) {
        return draft.to_owned();
    }
    let trimmed = draft.trim_end();
    if trimmed.is_empty() { format!("{token} ") } else { format!("{trimmed} {token} ") }
}

/// The matches of `TERMINAL_REF_RE` (`/@terminal:(?:"([^"]+)"|(\S+))/g`): the byte range of each
/// match and its label.
fn terminal_refs(text: &str) -> Vec<(std::ops::Range<usize>, String)> {
    const LEAD: &str = "@terminal:";
    let mut out = Vec::new();
    let mut from = 0;
    while let Some(i) = text[from..].find(LEAD) {
        let start = from + i;
        let body = &text[start + LEAD.len()..];
        let quoted = body.strip_prefix('"').and_then(|r| r.find('"').filter(|n| *n > 0).map(|n| (n, r[..n].to_owned())));
        let (len, label) = match quoted {
            Some((n, label)) => (n + 2, label),
            None => {
                let n = body.find(char::is_whitespace).unwrap_or(body.len());
                (n, body[..n].to_owned())
            }
        };
        if len == 0 {
            from = start + LEAD.len();
            continue;
        }
        let end = start + LEAD.len() + len;
        out.push((start..end, label));
        from = end;
    }
    out
}

/// `terminalLabelsFromDraft`.
pub fn terminal_labels(draft: &str) -> Vec<String> {
    terminal_refs(draft).into_iter().map(|(_, l)| l).filter(|l| !l.is_empty()).collect()
}

/// `applyTerminalSelectionsToMessage`: each mention with a kept body becomes a fenced
/// `terminal` block. A mention with no body stays as it is.
pub fn apply_terminal(message: &str, bodies: &serde_json::Map<String, Value>) -> String {
    let mut out = String::new();
    let mut last = 0;
    for (range, label) in terminal_refs(message) {
        let Some(b) = bodies.get(&label).and_then(Value::as_str).filter(|b| !b.is_empty()) else { continue };
        out.push_str(&message[last..range.start]);
        // One backtick more than the longest run in the text, so the text cannot end the block.
        let fence = "`".repeat(b.split(|c| c != '`').map(str::len).max().unwrap_or(0).max(2) + 1);
        out.push_str(&format!("{fence}terminal\n{}\n{fence}", b.trim_end()));
        last = range.end;
    }
    out.push_str(&message[last..]);
    out
}

fn bodies_key(shell: &marionette_ui::Shell) -> String {
    shell.active.clone().filter(|a| !a.is_empty()).unwrap_or_else(|| NO_SESSION.into())
}

/// The first session after no session takes the text that was typed before it, so it takes the
/// bodies of its terminal mentions too.
pub fn claim_draft_bodies(shell: &mut marionette_ui::Shell) {
    let key = bodies_key(shell);
    if key == NO_SESSION {
        return;
    }
    let Some(all) = shell.local.get_mut(TERMINAL_BODIES).and_then(Value::as_object_mut) else { return };
    let Some(Value::Object(mut draft)) = all.remove(NO_SESSION) else { return };
    if let Some(m) = all.entry(key).or_insert_with(|| json!({})).as_object_mut() {
        m.append(&mut draft);
    }
}

/// The text that goes to the model for the composer text `raw`: the terminal mentions expanded
/// with the bodies of the active session (`applyTerminalSelectionsToMessage(raw,
/// peekTerminalSelections(sid))`). Codebase, folder, symbol and file mentions stay text: the
/// backend resolves them.
pub fn model_text(shell: &marionette_ui::Shell, raw: &str) -> String {
    let key = bodies_key(shell);
    match shell.local(TERMINAL_BODIES).and_then(|v| v[key.as_str()].as_object()) {
        Some(b) => apply_terminal(raw, b),
        None => raw.to_owned(),
    }
}

/// `dropTerminalLabels(sid, terminalLabelsFromDraft(raw))`: after a send or a steer of `raw` went
/// through, its terminal bodies go.
pub fn forget_sent<S: ShellHost>(s: &mut S, raw: &str) {
    let key = bodies_key(s.shell());
    let labels = terminal_labels(raw);
    let Some(mut all) = s.shell().local(TERMINAL_BODIES).cloned() else { return };
    let Some(m) = all[key.as_str()].as_object_mut() else { return };
    let before = m.len();
    for l in &labels {
        m.remove(l);
    }
    if m.len() == before {
        return;
    }
    if m.is_empty()
        && let Some(o) = all.as_object_mut()
    {
        o.remove(&key);
    }
    s.act(Action::Local(TERMINAL_BODIES.into(), all));
}

/// The label for a selection with the text `body`. A label holds only row numbers, and rows repeat
/// after a clear: when the draft names `label` with another text, the label gets a number.
fn free_label(draft: &str, bodies: &Value, label: &str, body: &str) -> String {
    let used = terminal_labels(draft);
    let mut free = label.to_owned();
    let mut n = 1;
    while used.contains(&free) && bodies[free.as_str()].as_str().is_some_and(|b| b != body) {
        n += 1;
        free = format!("{label}#{n}");
    }
    free
}

/// Takes a terminal selection of the shell (`harness-add-terminal-selection`): keeps its body
/// for the session, adds the mention to the field and gives the field the focus.
pub fn terminal_hook<S: ComposerHost>(s: &S) -> Option<El> {
    let v = s.shell().local(marionette_ui::shell::TERMINAL_SELECTION).filter(|v| !v.is_null())?;
    let label = v["label"].as_str().unwrap_or_default().trim().to_owned();
    let body = v["text"].as_str().unwrap_or_default().trim().to_owned();
    Some(el().key(format!("terminal-selection-{label}-{}", body.len())).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, tx: &mut Tx| {
        s.act(Action::Local(marionette_ui::shell::TERMINAL_SELECTION.into(), Value::Null));
        if label.is_empty() || body.is_empty() {
            return;
        }
        let key = bodies_key(s.shell());
        let mut all = s.shell().local(TERMINAL_BODIES).filter(|v| v.is_object()).cloned().unwrap_or_else(|| json!({}));
        if !all[key.as_str()].is_object() {
            all[key.as_str()] = json!({});
        }
        let label = free_label(&s.edit().text, &all[key.as_str()], &label, &body);
        all[key.as_str()][label.as_str()] = json!(body);
        s.act(Action::Local(TERMINAL_BODIES.into(), all));
        let next = append_terminal_mention(&s.edit().text, &label);
        if next != s.edit().text {
            let end = next.len();
            let e = s.edit_mut();
            e.replace_text(next);
            e.set_caret(end);
        }
        s.edit_mut().focused = true;
        tx.focus(FIELD_KEY, false);
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slash_trigger_holds_until_the_caret_passes_the_first_space() {
        assert_eq!(detect("/ad", 3), Trigger::Slash("ad".into()));
        assert_eq!(detect("/ad foo", 2), Trigger::Slash("ad foo".into()));
        assert_eq!(detect("/ad foo", 7), Trigger::None);
        assert_eq!(detect("/ad\nx", 3), Trigger::None);
    }

    #[test]
    fn mention_trigger_rules() {
        assert_eq!(detect("see @src", 8), Trigger::Mention { query: "src".into(), at: 4 });
        assert_eq!(detect("a@b", 3), Trigger::None);
        assert_eq!(detect("@my docs", 8), Trigger::Mention { query: "my docs".into(), at: 0 });
        // A completed `file.ext` token closes the list.
        assert_eq!(detect("@main.rs more", 13), Trigger::None);
        assert_eq!(detect("@main.rs:12:3 more", 18), Trigger::None);
        assert_eq!(detect("@folder:src x", 13), Trigger::None);
        assert_eq!(detect("@codebase x", 11), Trigger::None);
        assert_eq!(detect("@codebase:auth", 14), Trigger::Mention { query: "codebase:auth".into(), at: 0 });
        assert_eq!(detect("@terminal:zsh", 13), Trigger::None);
        assert_eq!(detect("@\"my fi", 7), Trigger::Mention { query: "\"my fi".into(), at: 0 });
        assert_eq!(detect("@\"my file\" x", 12), Trigger::None);
        // The caret before the `@` sees no mention.
        assert_eq!(detect("x @a", 1), Trigger::None);
        // `lastIndexOf("@", -1)` sees index 0: a caret at 0 before a leading `@` opens the list.
        assert_eq!(detect("@a", 0), Trigger::Mention { query: String::new(), at: 0 });
        assert_eq!(detect("a@", 0), Trigger::None);
        // A caret inside a character is not a trigger and does not panic.
        assert_eq!(detect("x @é", 4), Trigger::None);
    }

    #[test]
    fn inserts_quote_spaced_paths_and_keep_the_tail() {
        assert_eq!(insert_text("see @sr more", 4, 7, &Pick::File("src/a b.rs".into())), ("see @\"src/a b.rs\"  more".into(), 18));
        // The backend cuts a bare name at these characters.
        assert_eq!(quote_path("src/routes/+page.svelte"), "\"src/routes/+page.svelte\"");
        assert_eq!(quote_path("app/(tabs)/index.tsx"), "\"app/(tabs)/index.tsx\"");
        assert_eq!(quote_path("src/a-b_c.rs:12"), "src/a-b_c.rs:12");
        // The backend takes these ends off a bare name.
        assert_eq!([quote_path("notes."), quote_path("a:")], ["\"notes.\"", "\"a:\""]);
        // These names are words of the backend.
        assert_eq!([file_token("codebase"), file_token("folder:a b"), file_token("codebase.md")], ["@./codebase", "@\"./folder:a b\"", "@codebase.md"]);
        assert_eq!(insert_text("@d", 0, 2, &Pick::Folder("docs".into())), ("@folder:docs ".into(), 13));
        assert_eq!(insert_text("@fo", 0, 3, &Pick::Symbol("foo".into())), ("@symbol:foo ".into(), 12));
        assert_eq!(insert_text("@codebase:auth", 0, 14, &Pick::Codebase(Some("auth".into()))), ("@codebase:auth ".into(), 15));
        assert_eq!(insert_text("@co", 0, 3, &Pick::Codebase(None)), ("@codebase ".into(), 10));
    }

    #[test]
    fn rows_order_codebase_files_folders_symbols() {
        let r = Rows {
            codebase: true,
            files: vec!["a.rs".into()],
            folders: vec!["src".into()],
            symbols: vec![Symbol { name: "run".into(), kind: "fn".into(), path: "a.rs".into(), line: 3 }],
            ..Rows::default()
        };
        assert_eq!(r.total(), 4);
        assert_eq!(r.pick(0, "codebase:x"), Some(Pick::Codebase(Some("x".into()))));
        assert_eq!(r.pick(1, ""), Some(Pick::File("a.rs".into())));
        assert_eq!(r.pick(2, ""), Some(Pick::Folder("src".into())));
        assert_eq!(r.pick(3, ""), Some(Pick::Symbol("run".into())));
        assert_eq!(r.pick(4, ""), None);
        assert!(codebase_matches("cod"));
        assert!(codebase_matches("codebase:x"));
        assert!(!codebase_matches("src"));
    }

    #[test]
    fn path_filter_caps_and_matches_case_free() {
        let paths: Vec<String> = (0..20).map(|i| format!("Src/f{i}.rs")).collect();
        assert_eq!(filter_paths(&paths, "", 10).len(), 10);
        assert_eq!(filter_paths(&paths, "F1", 10), vec!["Src/f1.rs".to_string()].into_iter().chain((10..19).map(|i| format!("Src/f{i}.rs"))).collect::<Vec<_>>());
    }

    #[test]
    fn cap_note_names_the_counts() {
        assert_eq!(cap_message(&json!({"truncated": false})), None);
        assert_eq!(cap_message(&json!({"truncated": true, "total": 12000, "capped": 5000})).as_deref(), Some("Showing 5,000 of 12,000 files"));
        assert_eq!(cap_message(&json!({"truncated": true, "capped": 5000})).as_deref(), Some("File listing capped at 5,000 files"));
        assert_eq!(
            cap_message(&json!({"truncated": true, "total": 9, "capped": 5, "folders_truncated": true, "folders_total": 3000, "folders_capped": 2000})).as_deref(),
            Some("Showing 5 of 9 files. Showing 2,000 of 3,000 folders")
        );
        assert_eq!(cap_message(&json!({"folders_truncated": true})).as_deref(), Some("File listing is capped for large workspaces"));
    }

    #[test]
    fn enter_does_not_take_a_symbol_of_an_older_text() {
        let mut s = crate::tests::fit_layout::Fake { edit: rune::TextEdit::new("@new"), ..Default::default() };
        let old = symbols_path("old");
        s.shell.store_get(old.clone(), Ok(json!({"symbols": [{"name": "old_fn", "kind": "fn", "path": "a.rs", "line": 1}]})));
        s.act(Action::Local(SYMBOL_SHOWN.into(), json!(old)));
        let enter = KeyEvent { key: Key::Enter, mods: Default::default() };
        // The row still shows, so Enter does not send the half-typed mention.
        assert!(on_key(&mut s, "new", 0, &enter, &mut Tx::default()));
        assert_eq!(s.edit.text, "@new");
        // A symbol name has no space: Enter sends the sentence after a picked name.
        let sentence = "Makefile fix it";
        s.act(Action::Local(SYMBOL_SHOWN.into(), json!(symbols_path(sentence))));
        s.shell.store_get(symbols_path(sentence), Ok(json!({"symbols": [{"name": "fix_it"}]})));
        assert!(!on_key(&mut s, sentence, 0, &enter, &mut Tx::default()));
        // The status of the last reply stays when the query names no symbol.
        s.shell.store_get(symbols_path(sentence), Ok(json!({"symbols": [{"name": "fix_it"}], "status": "indexing"})));
        assert!(rows(&s, "").indexing && rows(&s, "").symbols.is_empty());
    }

    #[test]
    fn the_list_scrolls_to_the_selected_row() {
        let mut s = crate::tests::fit_layout::Fake { edit: rune::TextEdit::new("@"), ..Default::default() };
        let names = |lead: &str, n: usize| (0..n).map(|i| format!("{lead}{i}")).collect::<Vec<_>>();
        s.shell.store_get(FILES.into(), Ok(json!({"files": names("xf", 10), "folders": names("xd", 8)})));
        let root = |s: &crate::tests::fit_layout::Fake, _: &mut rune::Cx<crate::tests::fit_layout::Fake>| {
            let keys = |s: &mut crate::tests::fit_layout::Fake, ev: &KeyEvent, tx: &mut Tx| on_key(s, "", 0, ev, tx);
            let q = s.edit.text[1..].to_owned();
            col()
                .key("root")
                .size(700.0, 700.0)
                .justify_end()
                .child(el().key("composer-card").w(400.0).h(20.0))
                .children(hooks(s, &q))
                .child(view(s, &q, 0).key_layer(keys))
        };
        let mut rt = rune::Runtime::new(s, root, (700.0, 700.0), rune::Env::new(true, 1.0));
        rt.frame(0.5);
        rt.key(KeyEvent { key: Key::Up, mods: Default::default() });
        for t in 2..8 {
            rt.frame(t as f64 * 0.5);
        }
        let (list, _) = rt.presented("composer-mention-scroll").expect("list");
        let shows = |row: [f32; 4]| row[1] >= list[1] && row[1] + row[3] <= list[1] + list[3] + 0.5;
        assert!(shows(rt.presented("mention-folder-xd7").expect("last row").0));
        // A new text selects the first row again.
        rt.update(|s, _| s.edit = rune::TextEdit::new("@x"));
        for t in 8..14 {
            rt.frame(t as f64 * 0.5);
        }
        assert!(shows(rt.presented("mention-file-xf0").expect("first row").0));
    }

    #[test]
    fn a_closed_list_opens_again_after_the_text_changed() {
        let mut s = crate::tests::fit_layout::Fake { edit: rune::TextEdit::new("@a"), ..Default::default() };
        s.edit.set_caret(2);
        dismiss(&mut s, "@a");
        assert_eq!(current(&s), Trigger::None);
        s.edit = rune::TextEdit::new("@ab");
        let root = |s: &crate::tests::fit_layout::Fake, _: &mut rune::Cx<crate::tests::fit_layout::Fake>| el().key("root").children(reopen_hook(s));
        let mut rt = rune::Runtime::new(s, root, (100.0, 100.0), rune::Env::new(true, 1.0));
        rt.frame(0.5);
        rt.update(|s, _| {
            s.edit = rune::TextEdit::new("@a");
            s.edit.set_caret(2);
            assert_eq!(current(s), Trigger::Mention { query: "a".into(), at: 0 });
        });
    }

    #[test]
    fn a_second_selection_of_the_same_rows_gets_its_own_label() {
        let bodies = json!({"term:3-5": "old", "term:3-5#2": "new"});
        assert_eq!(free_label("", &bodies, "term:3-5", "new"), "term:3-5");
        assert_eq!(free_label("@terminal:term:3-5 ", &bodies, "term:3-5", "old"), "term:3-5");
        assert_eq!(free_label("@terminal:term:3-5 ", &bodies, "term:3-5", "new"), "term:3-5#2");
        assert_eq!(free_label("@terminal:term:3-5 @terminal:term:3-5#2 ", &bodies, "term:3-5", "x"), "term:3-5#3");
    }

    #[test]
    fn a_new_session_takes_the_terminal_text_of_the_draft() {
        let mut shell = marionette_ui::Shell::default();
        shell.local.insert(TERMINAL_BODIES.into(), json!({"_draft": {"term:1": "ls"}}));
        shell.active = Some("s1".into());
        claim_draft_bodies(&mut shell);
        assert_eq!(model_text(&shell, "@terminal:term:1"), "```terminal\nls\n```");
        assert!(shell.local(TERMINAL_BODIES).unwrap()["_draft"].is_null());
    }

    #[test]
    fn terminal_mentions_expand_only_with_a_body() {
        assert_eq!(append_terminal_mention("", "zsh:3"), "@terminal:zsh:3 ");
        assert_eq!(append_terminal_mention("look  ", "my term:1"), "look @terminal:\"my term:1\" ");
        assert_eq!(append_terminal_mention("x @terminal:zsh:3 ", "zsh:3"), "x @terminal:zsh:3 ");
        assert_eq!(append_terminal_mention("x @terminal:zsh:12 ", "zsh:1"), "x @terminal:zsh:12 @terminal:zsh:1 ");
        let mut b = serde_json::Map::new();
        b.insert("zsh:1-2".into(), json!("ls\nout  \n"));
        assert_eq!(apply_terminal("see @terminal:zsh:1-2 now", &b), "see ```terminal\nls\nout\n``` now");
        assert_eq!(apply_terminal("see @terminal:other ok", &b), "see @terminal:other ok");
        let fenced = serde_json::from_str(r#"{"a": "x\n```\ny"}"#).unwrap();
        assert_eq!(apply_terminal("@terminal:a", &fenced), "````terminal\nx\n```\ny\n````");
        b.insert("my term".into(), json!("pwd"));
        assert_eq!(apply_terminal("@terminal:\"my term\"!", &b), "```terminal\npwd\n```!");
        assert_eq!(terminal_labels("a @terminal:x b @terminal:\"y z\" @terminal:"), vec!["x".to_string(), "y z".to_string()]);
    }
}
