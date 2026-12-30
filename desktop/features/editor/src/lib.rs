//! The file editor (React `components/Conversation.tsx` tab handling,
//! `components/conversation/EditorTabStrip.tsx` and `components/FileEditorPane.tsx`).
//!
//! A press on a file in the Files card sets `shell::OPEN_FILE`. [`sync`] resolves the path
//! (`GET /api/file/resolve`), adds a tab, makes it active and reads the file
//! (`GET /api/file/read`). Below the header, [`center`] draws the tab strip, and the file pane in
//! place of the chat while a file tab is active.
//!
//! The model ([`Editor`]) lives in the host ([`EditorHost`]). The text of each open file is the
//! host field [`text_key`], so the code view edits it in place.
//!
//! Hooks: `views.rs` (feature `views`), `inline.rs` (feature `inline`) and `web.rs` (feature
//! `web`) are the points where later builders add the previews, the inline edit and the HTML and
//! PDF previews. They do nothing while off.
//!
//! One difference from React, on purpose: unsaved edits survive a switch to another tab. React
//! mounts one pane for the active tab and reads the file again on each change of `path`. A user
//! who goes back to a dirty tab then loses the edits with no confirm, and while another tab is
//! active the dirty dot stays on a tab whose edits are already gone. Here each tab keeps its
//! [`Doc`] and its text, and [`activate`] reads a dirty file again only when it is not loaded.
//! The dirty dot, the close confirms and the save then tell the truth.

use std::collections::{HashMap, VecDeque};

use marionette_client::encode;
use marionette_ui::tokens::{self, rem};
use marionette_ui::{Action, Shell, ShellHost};
use rune::{Anim, Curve, Easing, El, Key, KeyEvent, TextStyle, Tx};
use serde_json::{Value, json};

mod code;
pub mod inline;
mod menu;
mod pane;
mod strip;
pub mod views;
#[cfg(feature = "web")]
pub mod web;

pub use code::okaidia;

/// `api.config()`: `repo` is the workspace root (Copy Path, Reveal).
pub const CONFIG: &str = "/api/config";
/// `api.writeFile(path, content)`. The backend ignores the query: with it, the reply is not the one
/// of the Files card, which posts to the same route.
pub const WRITE: &str = "/api/file/write?from=editor";
/// The HTTP path of `revealWorkspacePath` (`lib/transport.ts`).
pub const REVEAL: &str = "/api/file/reveal";
/// The `GET` paths that the editor reads for the active session.
pub const WANTS: &[&str] = &[CONFIG];

/// `SLOW_READ_MS`: the reading spinner shows after this long.
const SLOW_READ_S: f64 = 0.150;
/// The Saved note goes back to idle after this long (`setTimeout(.., 2000)`).
const SAVED_S: f64 = 2.0;

/// The base of [`EditorHost`]: the shell, and with feature `web` the shared web engine.
#[cfg(feature = "web")]
pub trait Base: ShellHost + marionette_web::WebHost {}
#[cfg(feature = "web")]
impl<T: ShellHost + marionette_web::WebHost> Base for T {}
#[cfg(not(feature = "web"))]
pub trait Base: ShellHost {}
#[cfg(not(feature = "web"))]
impl<T: ShellHost> Base for T {}

/// The host of the editor: the app keeps one [`Editor`].
pub trait EditorHost: Base {
    fn editor(&self) -> &Editor;
    fn editor_mut(&mut self) -> &mut Editor;
    fn shell_mut(&mut self) -> &mut Shell;
    /// Can the app show a native dialog? A headless run cannot: a confirm is then Cancel, as a
    /// dismissed `window.confirm`.
    fn can_dialog(&self) -> bool;
}

/// One file tab (`OpenEditorTab`).
#[derive(Clone, Debug, PartialEq)]
pub struct Tab {
    pub path: String,
    pub dirty: bool,
    /// The 1-based line and column of the last open (an agent link).
    pub line: Option<usize>,
    pub col: Option<usize>,
}

/// What the pane shows for a file (`EditorKind`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Default)]
pub enum Kind {
    #[default]
    Code,
    Markdown,
    Html,
    Pdf,
    Image,
    Binary,
}

impl Kind {
    /// `detectEditorKind(path, binary)`.
    pub fn detect(path: &str, binary: bool) -> Kind {
        let ext = ext(path);
        if binary {
            return match ext.as_str() {
                "pdf" => Kind::Pdf,
                "png" | "jpg" | "jpeg" | "gif" | "webp" | "bmp" | "svg" | "ico" => Kind::Image,
                _ => Kind::Binary,
            };
        }
        match ext.as_str() {
            "md" | "markdown" => Kind::Markdown,
            "html" | "htm" => Kind::Html,
            _ => Kind::Code,
        }
    }
    /// `isTextEditable`.
    pub fn text(self) -> bool {
        matches!(self, Kind::Code | Kind::Markdown | Kind::Html)
    }
}

/// `saveStatus`.
#[derive(Clone, Debug, PartialEq, Default)]
pub enum Save {
    #[default]
    Idle,
    Saving,
    /// Saved at this clock time.
    Saved(f64),
    Error,
}

/// The pane state of one open file (the state of `FileEditorPane` for its path).
#[derive(Clone, Debug, Default)]
pub struct Doc {
    pub path: String,
    /// The workspace root that the text came from. A save goes only there.
    root: String,
    /// A read is in flight (`loading`).
    pub loading: bool,
    /// The clock time when the read started.
    pub load_started: f64,
    /// The read in flight is a soft reload (an agent wrote the file): no loading view.
    pub soft: bool,
    /// The text in the editor when a soft reload started. Text typed after that stays.
    soft_from: String,
    /// A read landed (`docPath === path`).
    pub loaded: bool,
    pub error: Option<String>,
    pub kind: Kind,
    pub read_only: bool,
    /// Why the backend gives the file read-only, for the header.
    pub read_only_reason: String,
    pub truncated: bool,
    /// The text on disk (`originalContent`).
    pub original: String,
    /// The reply of a binary read (`name`, `size`, `mime`, `ext`, `sqlite_tables`).
    pub binary: Option<Value>,
    pub dirty: bool,
    pub save: Save,
    /// The file changed on disk under unsaved edits (`diskConflict`).
    pub conflict: bool,
    /// A jump to a 1-based line and column that waits for the code view.
    pub jump: Option<(usize, Option<usize>)>,
    /// Frames to wait before the jump: the code view must have a layout.
    pub jump_wait: u8,
    /// The read path whose reply this doc waits for.
    read_req: Option<String>,
}

impl Doc {
    fn new(path: &str) -> Self {
        Self { path: path.to_owned(), kind: Kind::detect(path, false), ..Self::default() }
    }
    /// `slowLoad`: a read that runs longer than 150 ms.
    pub fn slow(&self, now: f64) -> bool {
        self.loading && now - self.load_started >= SLOW_READ_S
    }
}

/// An open right-click menu: at the window point, for a path.
#[derive(Clone, Debug, PartialEq)]
pub struct MenuAt {
    pub x: f32,
    pub y: f32,
    pub path: String,
    /// The highlighted item (pointer or arrow keys).
    pub hi: Option<usize>,
}

/// A `harness-open-file` that waits for its resolve reply.
#[derive(Clone, Debug)]
struct Opening {
    hint: String,
    line: Option<usize>,
    col: Option<usize>,
    trusted: bool,
    resolve: String,
}

/// The editor model. The app keeps one and gives it through [`EditorHost`].
#[derive(Default)]
pub struct Editor {
    pub tabs: Vec<Tab>,
    /// The active file tab, or none for the Chat tab.
    pub active: Option<String>,
    pub docs: HashMap<String, Doc>,
    pub tab_menu: Option<MenuAt>,
    pub path_menu: Option<MenuAt>,
    opening: Vec<Opening>,
    /// The saves with no reply yet, as the path, the text of the press and the workspace root. The
    /// first one is in flight. The app keeps one reply for each route, so the next one waits for
    /// that reply.
    saves: VecDeque<(String, String, String)>,
    /// The count of the reads. Each one has its number in its path.
    reads: u64,
    /// The last workspace root that the app showed.
    repo: String,
    /// True while a post to [`OPEN_PATH`] of this editor waits for its reply.
    opening_external: bool,
    /// The last workspace mutation that the editor handled (`Shell::mutations`).
    seen_mutation: u64,
    /// The clock time of the last [`sync`].
    pub now: f64,
    /// The state of the `views` hooks.
    pub views: views::State,
    /// The state of the `inline` hooks.
    pub inline: inline::State,
}

impl Editor {
    pub fn doc(&self, path: &str) -> Option<&Doc> {
        self.docs.get(path)
    }
    /// The active file and its doc.
    pub fn active_doc(&self) -> Option<&Doc> {
        self.active.as_deref().and_then(|p| self.docs.get(p))
    }
    fn tab_dirty(&self, path: Option<&str>) -> bool {
        self.tabs.iter().any(|t| t.dirty && path.is_none_or(|p| t.path == p))
    }
    fn set_dirty(&mut self, path: &str, dirty: bool) {
        if let Some(t) = self.tabs.iter_mut().find(|t| t.path == path) {
            t.dirty = dirty;
        }
        if let Some(d) = self.docs.get_mut(path) {
            d.dirty = dirty;
        }
    }
}

/// The host field that holds the text of `path`.
pub fn text_key(path: &str) -> String {
    format!("editor.text:{path}")
}

/// The extension of a path, lower case (`fileExt`).
pub fn ext(path: &str) -> String {
    let base = path.rsplit(['/', '\\']).next().unwrap_or(path);
    base.rfind('.').map(|i| base[i + 1..].to_lowercase()).unwrap_or_default()
}

/// The last part of a path (`path.split(/[/\\]/).pop()`).
pub fn file_name(path: &str) -> &str {
    path.rsplit(['/', '\\']).next().filter(|s| !s.is_empty()).unwrap_or(path)
}

const READ: &str = "/api/file/read?path=";

// Type and motion of the React app.

/// The letter spacing of the body (`0.0040625rem`), on every text.
fn tracking() -> f32 {
    rem(0.0040625)
}
/// `text-ui-<n>` at a weight, with the body line (1.5).
fn ui(size: f32, weight: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * 1.5).tracking(tracking())
}
/// `font-mono text-ui-<n>`. The face is the one Chromium picks from `MONO_STACK` (Menlo).
fn mono(size: f32, weight: f32) -> TextStyle {
    TextStyle::new(size, weight).family(code::CODE_FAMILY).lh(size * 1.5).tracking(tracking())
}
/// `rounded`: 0.25 rem.
fn radius() -> f32 {
    rem(0.25)
}
/// `transition-colors`: `duration-fast` with the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}
/// `animate-spin`: one turn each second.
fn spin() -> rune::LoopSpec {
    rune::LoopSpec::rotation(1.0)
}

/// The workspace root of `/api/config`.
fn repo_root<S: ShellHost>(s: &S) -> String {
    s.shell().get(CONFIG).and_then(|c| c["repo"].as_str()).unwrap_or("").to_owned()
}

/// `toAbsoluteWorkspacePath(repoRoot, path)`.
fn absolute(root: &str, path: &str) -> String {
    let abs = path.starts_with('/') || path.starts_with("\\\\") || path.get(1..3).is_some_and(|p| p == ":\\" || p == ":/");
    if abs || root.is_empty() {
        return path.to_owned();
    }
    let sep = if root.contains('\\') && !root.contains('/') { '\\' } else { '/' };
    let rel = path.trim_start_matches(['/', '\\']);
    format!("{}{sep}{rel}", root.trim_end_matches(['/', '\\']))
}

/// `window.confirm(message)`: a native dialog. No dialog (a headless run) is Cancel.
fn confirm<S: EditorHost>(s: &S, message: &str) -> bool {
    if !s.can_dialog() {
        return false;
    }
    rune::MessageDialog::info(message).ok_cancel("OK", "Cancel").show() == Some(0)
}

/// `revealWorkspacePath(repoRoot, path)` over HTTP: `POST /api/file/reveal`.
fn reveal<S: EditorHost>(s: &mut S, path: &str) {
    if repo_root(s).is_empty() {
        s.act(Action::Notice("No open workspace".into()));
        return;
    }
    let rel = path.replace('\\', "/");
    s.act(Action::Post { path: REVEAL.into(), body: json!({ "path": rel }) });
}

/// The root key of the center. The menu scrims cover it.
const ROOT: &str = "editor-center";
/// The menus mount in the window layer.
const LAYER: rune::OverlayTarget = rune::OverlayTarget::new("marionette.editor.overlay");

/// The center below the header: the tab strip, then the chat, or the pane of the active file
/// in its place (`chatColumnMountClass`).
pub fn center<S: EditorHost>(s: &S, chat: El) -> El {
    let e = s.editor();
    let mut out = rune::col().key(ROOT).grow(1.0).w_full().min_w(0.0).min_h(0.0).children(strip::view(s));
    out = match &e.active {
        Some(path) => out.child(pane::view(s, path)),
        None => out.child(chat),
    };
    if let Some(m) = &e.tab_menu {
        let (scrim, panel) = menu::view::<S>(menu::Which::Tab, m, ROOT);
        out = out.portal(LAYER, scrim).portal(LAYER, panel);
    }
    if let Some(m) = &e.path_menu {
        let (scrim, panel) = menu::view::<S>(menu::Which::Path, m, ROOT);
        out = out.portal(LAYER, scrim).portal(LAYER, panel);
    }
    out
}

// Tabs (`Conversation.tsx`).

/// `upsertOpenTab` and `setActiveTab`, then the read of a file that is not loaded.
fn open_tab<S: EditorHost>(s: &mut S, path: &str, line: Option<usize>, col: Option<usize>) {
    let now = s.editor().now;
    let e = s.editor_mut();
    match e.tabs.iter_mut().find(|t| t.path == path) {
        Some(t) => {
            t.line = line;
            t.col = col;
        }
        None => e.tabs.push(Tab { path: path.to_owned(), dirty: false, line, col }),
    }
    let doc = e.docs.entry(path.to_owned()).or_insert_with(|| Doc::new(path));
    if let Some(l) = line {
        doc.jump = Some((l, col));
        doc.jump_wait = 2;
    }
    activate(s, Some(path.to_owned()), now);
}

/// `setActiveTab`. A file tab that becomes active reads its file again, as the pane does on a
/// path change, unless it has unsaved edits (see the difference from React in the crate docs).
fn activate<S: EditorHost>(s: &mut S, path: Option<String>, now: f64) {
    let changed = s.editor().active != path;
    if changed {
        inline::switched(s);
    }
    let e = s.editor_mut();
    e.active = path.clone();
    let Some(p) = path else { return };
    let doc = e.docs.entry(p.clone()).or_insert_with(|| Doc::new(&p));
    if (changed || !doc.loaded) && !doc.dirty && !doc.loading {
        load(s, &p, false, now);
    }
}

/// `handleCloseTab`.
pub fn close_tab<S: EditorHost>(s: &mut S, path: &str) {
    if s.editor().tab_dirty(Some(path)) && !confirm(s, &format!("Discard unsaved changes for {path}?")) {
        return;
    }
    let now = s.editor().now;
    close(s, path);
    let e = s.editor_mut();
    e.tabs.retain(|t| t.path != path);
    e.docs.remove(path);
    let next = if e.active.as_deref() == Some(path) { None } else { e.active.clone() };
    activate(s, next, now);
}

/// `handleCloseOtherTabs`.
fn close_others<S: EditorHost>(s: &mut S, keep: &str) {
    if s.editor().tabs.iter().any(|t| t.path != keep && t.dirty) && !confirm(s, "Discard unsaved changes in other tabs?") {
        return;
    }
    let now = s.editor().now;
    let closed: Vec<String> = s.editor().docs.keys().filter(|p| *p != keep).cloned().collect();
    for p in &closed {
        close(s, p);
    }
    let e = s.editor_mut();
    e.tabs.retain(|t| t.path == keep);
    e.docs.retain(|p, _| p == keep);
    activate(s, Some(keep.to_owned()), now);
}

/// `handleCloseAllTabs`.
fn close_all<S: EditorHost>(s: &mut S) {
    if s.editor().tab_dirty(None) && !confirm(s, "Discard unsaved changes in all tabs?") {
        return;
    }
    let closed: Vec<String> = s.editor().docs.keys().cloned().collect();
    for p in &closed {
        close(s, p);
    }
    inline::switched(s);
    let e = s.editor_mut();
    e.tabs.clear();
    e.docs.clear();
    e.active = None;
}

/// The tab of `path` closes: its text goes too.
fn close<S: EditorHost>(s: &mut S, path: &str) {
    forget(s, path);
    *s.field_mut(&text_key(path)) = rune::TextEdit::default();
}

/// The parts drop their state of the file `path`, so a new open starts clean (Code mode, a new
/// image read, no popover, no menu).
fn forget<S: EditorHost>(s: &mut S, path: &str) {
    views::forget(s, path);
    inline::forget(s, path);
    let e = s.editor_mut();
    e.tab_menu.take_if(|m| m.path == path);
    e.path_menu.take_if(|m| m.path == path);
}

// The file (`FileEditorPane.tsx`).

/// `loadFile`: reads the file. A soft reload keeps the view (an agent wrote the file).
fn load<S: EditorHost>(s: &mut S, path: &str, soft: bool, now: f64) {
    let text = if soft { s.field(&text_key(path)).map(|f| f.text.clone()).unwrap_or_default() } else { String::new() };
    let e = s.editor_mut();
    let doc = e.docs.entry(path.to_owned()).or_insert_with(|| Doc::new(path));
    // A read in flight, also of a tab that closed, can give an older text: only the reply of this
    // one counts.
    e.reads += 1;
    let req = format!("{READ}{}&n={}", encode(path), e.reads);
    if !soft {
        doc.loading = true;
        doc.load_started = now;
        doc.conflict = false;
    }
    doc.soft = soft && !doc.loading;
    doc.soft_from = text;
    doc.error = None;
    doc.binary = None;
    doc.truncated = false;
    doc.read_only_reason.clear();
    doc.read_req = Some(req.clone());
    let shell = s.shell_mut();
    shell.get.remove(&req);
    shell.get_errors.remove(&req);
    s.act(Action::Refresh(req));
}

/// The reply of a read lands.
fn apply_read<S: EditorHost>(s: &mut S, path: &str, res: Result<Value, String>) {
    let Some(doc) = s.editor_mut().docs.get_mut(path) else { return };
    let soft = doc.soft;
    let before = std::mem::take(&mut doc.soft_from);
    if soft
        && let Ok(v) = &res
        && (v["ok"].as_bool() == Some(true) || v["binary"].as_bool() == Some(true))
        && s.field(&text_key(path)).is_some_and(|f| f.text != before)
    {
        // The user typed during the reload: the edits stay, and the banner says that the disk
        // changed.
        let e = s.editor_mut();
        let doc = e.docs.get_mut(path).expect("doc");
        if let Some(content) = v["content"].as_str() {
            doc.original = lf(content);
        }
        doc.conflict = true;
        doc.soft = false;
        e.set_dirty(path, true);
        return;
    }
    match res {
        Ok(v) if v["ok"].as_bool() == Some(true) => {
            let content = lf(v["content"].as_str().unwrap_or(""));
            let read_only = v["read_only"].as_bool().unwrap_or(false);
            let truncated = v["truncated"].as_bool().unwrap_or(false);
            // A soft reload keeps the caret where it can.
            let field = s.field_mut(&text_key(path));
            let (anchor, focus, focused) = (field.anchor, field.focus, field.focused);
            *field = rune::TextEdit::new(content.clone());
            if soft {
                field.set_selection(anchor, focus);
            } else {
                // CodeMirror starts a new document with the caret at the start.
                field.set_caret(0);
            }
            field.focused = focused;
            let e = s.editor_mut();
            let doc = e.docs.get_mut(path).expect("doc");
            doc.kind = Kind::detect(path, false);
            doc.original = content;
            doc.root = v["root"].as_str().unwrap_or("").to_owned();
            doc.loaded = true;
            doc.read_only = truncated || read_only;
            doc.read_only_reason = v["read_only_reason"].as_str().unwrap_or("").to_owned();
            doc.truncated = truncated;
            doc.conflict = false;
            if doc.jump.is_some() {
                doc.jump_wait = 2;
            }
            e.set_dirty(path, false);
            views::loaded(s, path, soft, read_only);
        }
        Ok(v) if v["binary"].as_bool() == Some(true) => {
            *s.field_mut(&text_key(path)) = rune::TextEdit::new("");
            let e = s.editor_mut();
            let doc = e.docs.get_mut(path).expect("doc");
            doc.kind = Kind::detect(path, true);
            doc.binary = Some(v);
            doc.loaded = true;
            doc.original.clear();
            doc.read_only = true;
            doc.conflict = false;
            doc.error = None;
            doc.jump = None;
            e.set_dirty(path, false);
            views::loaded(s, path, soft, true);
        }
        Ok(v) => {
            let doc = s.editor_mut().docs.get_mut(path).expect("doc");
            doc.kind = Kind::detect(path, false);
            doc.error = Some(v["error"].as_str().unwrap_or("Failed to read file").to_owned());
            if !soft {
                doc.loaded = false;
            }
        }
        Err(e) => {
            let doc = s.editor_mut().docs.get_mut(path).expect("doc");
            doc.error = Some(error_text(&e, "Error reading file contents"));
            if !soft {
                doc.loaded = false;
            }
        }
    }
    let doc = s.editor_mut().docs.get_mut(path).expect("doc");
    doc.loading = false;
    doc.soft = false;
}

/// The editor has LF only, as CodeMirror. The backend gives a save the line endings of the file.
fn lf(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

/// The message of a failed call: the backend's `error` text after the `path: HTTP N: ` prefix
/// of `marionette_client`, as `err.message` in React.
fn error_text(e: &str, fallback: &str) -> String {
    let msg = match e.find(": HTTP ") {
        Some(i) => {
            let rest = &e[i + 7..];
            rest.find(": ").map(|j| &rest[j + 2..]).unwrap_or(rest)
        }
        None => e,
    };
    if msg.trim().is_empty() { fallback.to_owned() } else { msg.to_owned() }
}

/// `handleSave`: posts the text, then shows Saving, Saved or Save failed. A save of another file
/// waits for the reply of the first one and is sent then.
pub fn save<S: EditorHost>(s: &mut S, path: &str) {
    let e = s.editor();
    let Some(doc) = e.docs.get(path) else { return };
    if doc.loading || !doc.dirty || !doc.kind.text() || e.saves.iter().any(|(p, ..)| p == path) {
        return;
    }
    let root = doc.root.clone();
    let content = s.field(&text_key(path)).map(|f| f.text.clone()).unwrap_or_default();
    let e = s.editor_mut();
    e.saves.push_back((path.to_owned(), content, root));
    let first = e.saves.len() == 1;
    if let Some(doc) = e.docs.get_mut(path) {
        doc.save = Save::Saving;
        doc.error = None;
    }
    if first {
        send_save(s);
    }
}

/// Posts the first save of the queue. The backend refuses it when `root` is not its workspace: the
/// user can open a chat of another project while the tab stays.
fn send_save<S: EditorHost>(s: &mut S) {
    let Some((path, content, root)) = s.editor().saves.front().cloned() else { return };
    s.act(Action::ForgetPost(WRITE.into()));
    s.act(Action::Post { path: WRITE.into(), body: json!({ "path": path, "content": content, "root": root }) });
}

/// `handleRevert`: asks, then puts the text on disk back.
fn revert<S: EditorHost>(s: &mut S, path: &str) {
    if !confirm(s, "Discard all local edits and restore file from disk?") {
        return;
    }
    let original = s.editor().docs.get(path).map(|d| d.original.clone()).unwrap_or_default();
    let field = s.field_mut(&text_key(path));
    let focused = field.focused;
    *field = rune::TextEdit::new(original);
    field.focused = focused;
    s.editor_mut().set_dirty(path, false);
}

/// The editor of `path` changed (`onChange`): the tab is dirty.
fn edited<S: EditorHost>(s: &mut S, path: &str) {
    s.editor_mut().set_dirty(path, true);
}

/// The 'Reload from disk' of the conflict banner (`softReloadFromDisk`).
fn reload_from_disk<S: EditorHost>(s: &mut S, path: &str) {
    let now = s.editor().now;
    if let Some(d) = s.editor_mut().docs.get_mut(path) {
        d.conflict = false;
    }
    load(s, path, true, now);
}

/// The keys of the app window: Cmd+S saves the active file (`handleGlobalKeyDown`).
pub fn on_key<S: EditorHost>(s: &mut S, ev: &KeyEvent, tx: &mut Tx) -> bool {
    let Some(path) = s.editor().active.clone() else { return false };
    if is_save(ev) {
        if s.editor().docs.get(&path).is_some_and(|d| d.kind.text()) {
            save(s, &path);
        }
        tx.instant();
        return true;
    }
    false
}

/// Cmd+S (Ctrl+S off macOS).
fn is_save(ev: &KeyEvent) -> bool {
    match &ev.key {
        Key::Command(c) => c.eq_ignore_ascii_case(&'s'),
        Key::Text(t) => (ev.mods.cmd || ev.mods.ctrl) && t.eq_ignore_ascii_case("s"),
        _ => false,
    }
}

// The per-poll work.

/// Runs in each poll of the app: opens a file that the Files card asked for, applies the
/// replies of reads and saves, handles workspace mutations, and does the jump to a line.
/// True when the view must draw again.
pub fn sync<S: EditorHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let before = stamp(s.editor(), s.editor().now);
    s.editor_mut().now = now;
    // File events first, then mutations: an open of a renamed file that the Files card asks
    // for in the same pass then finds the moved tab (React handles the events before the open).
    // The mutation that the Files card sends with a delete or a rename names the path that the
    // event already handled, so it does not read a deleted file or flag a moved tab.
    let handled = file_ops(s, now);
    workspace(s, now);
    mutations(s, now, &handled);
    take_open_request(s);
    resolve_openings(s, now);
    // Read replies. A headless run without the worker reads at once, so a reply can land in
    // the same call.
    let waiting: Vec<(String, String)> =
        s.editor().docs.values().filter_map(|d| d.read_req.clone().map(|r| (d.path.clone(), r))).collect();
    for (path, req) in waiting {
        let res = match (s.shell().get.get(&req), s.shell().get_errors.get(&req)) {
            (Some(v), _) => Some(Ok(v.clone())),
            (None, Some(e)) => Some(Err(e.clone())),
            _ => None,
        };
        if let Some(res) = res {
            if let Some(d) = s.editor_mut().docs.get_mut(&path) {
                d.read_req = None;
            }
            apply_read(s, &path, res);
        }
    }
    // A read reply is used once. One that no file waits for (a closed tab, an older read) goes too.
    let waits: std::collections::HashSet<String> = s.editor().docs.values().filter_map(|d| d.read_req.clone()).collect();
    let shell = s.shell_mut();
    shell.get.retain(|k, _| !k.starts_with(READ) || waits.contains(k));
    shell.get_errors.retain(|k, _| !k.starts_with(READ) || waits.contains(k));
    // The bytes of an image or a PDF can come after its tab closed.
    let raws: std::collections::HashSet<String> = s.editor().docs.keys().map(|p| views::raw_path(p)).collect();
    let shell = s.shell_mut();
    shell.bytes.retain(|k, _| !k.starts_with(views::RAW) || raws.contains(k));
    shell.get_errors.retain(|k, _| !k.starts_with(views::RAW) || raws.contains(k));
    save_reply(s, now);
    jump(s, tx);
    // Wake for the reading spinner and the end of Saved.
    let e = s.editor();
    for d in e.docs.values() {
        if d.loading && now - d.load_started < SLOW_READ_S {
            tx.wake_at(d.load_started + SLOW_READ_S);
        }
        if let Save::Saved(at) = d.save
            && now - at < SAVED_S
        {
            tx.wake_at(at + SAVED_S);
        }
    }
    let ended: Vec<String> =
        e.docs.values().filter(|d| matches!(d.save, Save::Saved(at) if now - at >= SAVED_S)).map(|d| d.path.clone()).collect();
    for p in ended {
        if let Some(d) = s.editor_mut().docs.get_mut(&p) {
            d.save = Save::Idle;
        }
    }
    views::sync(s, now, tx);
    inline::sync(s, now, tx);
    stamp(s.editor(), now) != before
}

/// What the view shows of the model, as one number: a change means a new frame.
fn stamp(e: &Editor, now: f64) -> u64 {
    use std::hash::{Hash, Hasher};
    let mut h = std::collections::hash_map::DefaultHasher::new();
    e.tabs.iter().for_each(|t| (&t.path, t.dirty).hash(&mut h));
    e.active.hash(&mut h);
    let mut docs: Vec<&Doc> = e.docs.values().collect();
    docs.sort_by(|a, b| a.path.cmp(&b.path));
    for d in docs {
        (&d.path, d.loading, d.slow(now), d.loaded, &d.error, d.dirty, d.conflict, d.read_only, d.truncated, d.jump).hash(&mut h);
        std::mem::discriminant(&d.save).hash(&mut h);
        d.kind.hash(&mut h);
    }
    (e.tab_menu.is_some(), e.path_menu.is_some(), e.opening.len()).hash(&mut h);
    h.finish()
}

/// `harness-open-file`: `shell.local[OPEN_FILE]` is `{"path", "line"?, "col"?, "trusted"?}`.
/// `trusted` is `!!detail.trusted`, as in React: a request without it is untrusted, so a hint
/// that does not resolve gives a notice and opens no tab. Each trusted sender must set it, as
/// `FileTree.tsx` does: the Files card (`features/files/src/lib.rs`) must send `"trusted": true`.
fn take_open_request<S: EditorHost>(s: &mut S) {
    let Some(req) = s.shell().local(marionette_ui::shell::OPEN_FILE).filter(|v| v.is_object()).cloned() else { return };
    s.act(Action::Local(marionette_ui::shell::OPEN_FILE.into(), Value::Null));
    let Some(hint) = req["path"].as_str().map(str::to_owned).filter(|p| !p.trim().is_empty()) else { return };
    let num = |k: &str| req[k].as_u64().map(|n| n as usize);
    let resolve = format!("/api/file/resolve?path={}", encode(&hint));
    let shell = s.shell_mut();
    shell.get.remove(&resolve);
    shell.get_errors.remove(&resolve);
    s.editor_mut().opening.push(Opening {
        hint,
        line: num("line"),
        col: num("col"),
        trusted: req["trusted"].as_bool().unwrap_or(false),
        resolve: resolve.clone(),
    });
    s.act(Action::Refresh(resolve));
}

/// The resolve replies: `chooseResolvedFilePath`, then the tab, the desktop opener or a notice.
fn resolve_openings<S: EditorHost>(s: &mut S, _now: f64) {
    let pending = std::mem::take(&mut s.editor_mut().opening);
    for o in pending {
        let reply = match (s.shell().get.get(&o.resolve), s.shell().get_errors.get(&o.resolve)) {
            (Some(v), _) => Some(v.clone()),
            // The 409 of an ambiguous path has the candidates.
            (None, Some(e)) => Some(marionette_client::error_body(e).unwrap_or(Value::Null)),
            _ => None,
        };
        let Some(v) = reply else {
            s.editor_mut().opening.push(o);
            continue;
        };
        match choose_path(&o.hint, &v, o.trusted) {
            Choice::Path(path) => open_tab(s, &path, o.line, o.col),
            Choice::Toast(note) => s.act(Action::Notice(note)),
            Choice::External(path) => {
                // `nativeFs.openPath(choice.external)` (`Conversation.tsx`). The desktop part
                // applies the rules of `electron/open-local-path.cjs`.
                s.shell_mut().posts.remove(OPEN_PATH);
                s.editor_mut().opening_external = true;
                s.act(Action::Post { path: OPEN_PATH.into(), body: json!({ "path": path }) });
            }
        }
    }
    external_reply(s);
}

/// The desktop opener (React `nativeFs.openPath`, IPC `fs:openPath`).
pub const OPEN_PATH: &str = "/bridge/desktop/fs.openPath";

/// React `nativeFs.openPath` when the desktop bridge has no `fs.openPath`.
const NO_OPENER: &str = "Open this link in the updated Marionette desktop app, or open the path in your file manager.";

/// The reply of the desktop opener: a notice with `result.error` when it is not `ok`.
fn external_reply<S: EditorHost>(s: &mut S) {
    if !s.editor().opening_external {
        return;
    }
    let Some(res) = s.shell().posted(OPEN_PATH).cloned() else { return };
    s.act(Action::ForgetPost(OPEN_PATH.into()));
    s.editor_mut().opening_external = false;
    let note = match res {
        Ok(v) if v["ok"].as_bool() == Some(true) => None,
        Ok(v) => Some(v["error"].as_str().filter(|e| !e.trim().is_empty()).unwrap_or(NO_OPENER).to_owned()),
        Err(e) => Some(error_text(&e, NO_OPENER)),
    };
    if let Some(n) = note {
        s.act(Action::Notice(n));
    }
}

/// The result of `chooseResolvedFilePath`.
#[derive(Debug, PartialEq)]
enum Choice {
    /// A workspace path to open in a tab.
    Path(String),
    /// A notice (`harness-toast`).
    Toast(String),
    /// An explicit local path for the desktop opener, as the user wrote it.
    External(String),
}

/// `chooseResolvedFilePath`.
fn choose_path(requested: &str, v: &Value, trusted: bool) -> Choice {
    let hint = requested.trim();
    if v["ok"].as_bool() == Some(true)
        && let Some(p) = v["path"].as_str().filter(|p| !p.is_empty())
    {
        return Choice::Path(p.to_owned());
    }
    let cands: Vec<&str> = v["candidates"].as_array().into_iter().flatten().filter_map(Value::as_str).map(str::trim).filter(|c| !c.is_empty()).collect();
    match cands.len() {
        1 => return Choice::Path(cands[0].to_owned()),
        n if n > 1 => return Choice::Toast(format!("Multiple files match {hint}; use a more specific path.")),
        _ => {}
    }
    if trusted {
        return Choice::Path(hint.to_owned());
    }
    if is_explicit_local(hint) {
        return Choice::External(requested.to_owned());
    }
    Choice::Toast(format!("Couldn't open {hint}."))
}

/// React `/^(?:~\/|\/(?!\/)|[A-Za-z]:[\\/]|file:\/\/)/i`: a home path, an absolute path (not
/// `//`), a Windows drive path or a `file://` URL.
fn is_explicit_local(hint: &str) -> bool {
    let b = hint.as_bytes();
    hint.starts_with("~/")
        || (b.first() == Some(&b'/') && b.get(1) != Some(&b'/'))
        || (b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && matches!(b[2], b'\\' | b'/'))
        || hint.get(..7).is_some_and(|p| p.eq_ignore_ascii_case("file://"))
}

/// The reply of a save. The text that was sent is the text on disk now: text typed after the
/// press keeps the tab dirty. Then the next save goes out, also when the tab of this one closed.
fn save_reply<S: EditorHost>(s: &mut S, now: f64) {
    if s.editor().saves.is_empty() {
        return;
    }
    let Some(res) = s.shell().posted(WRITE).cloned() else { return };
    s.act(Action::ForgetPost(WRITE.into()));
    let Some((path, sent, _)) = s.editor_mut().saves.pop_front() else { return };
    send_save(s);
    let typed = s.field(&text_key(&path)).is_some_and(|f| f.text != sent);
    let e = s.editor_mut();
    let Some(doc) = e.docs.get_mut(&path) else { return };
    match res {
        Ok(v) if v["ok"].as_bool() == Some(true) => {
            doc.save = Save::Saved(now);
            doc.original = sent;
            e.set_dirty(&path, typed);
        }
        Ok(v) => {
            doc.save = Save::Error;
            doc.error = Some(v["error"].as_str().unwrap_or("Failed to save file").to_owned());
        }
        Err(err) => {
            doc.save = Save::Error;
            doc.error = Some(error_text(&err, "Error saving file"));
        }
    }
}

/// The workspace changed (a chat of another project). A tab names its file by a relative path, so
/// the clean active file reads again in the new project. A dirty one keeps its edits and its root.
fn workspace<S: EditorHost>(s: &mut S, now: f64) {
    let repo = repo_root(s);
    if repo.is_empty() || repo == s.editor().repo {
        return;
    }
    let old = std::mem::replace(&mut s.editor_mut().repo, repo);
    let clean = s.editor().active_doc().filter(|d| !d.dirty).map(|d| d.path.clone());
    if let Some(path) = clean.filter(|_| !old.is_empty()) {
        load(s, &path, false, now);
    }
}

/// `subscribeWorkspaceMutations` of the pane: a change of the active file (or a change with no
/// path) reloads a clean file and keeps its scroll, or shows the conflict banner over edits. A tab
/// that is not active keeps its edits here, so it gets the banner too. A clean one reads its file
/// again when it becomes active ([`activate`]).
/// `handled`: the paths of the deletes and renames of this pass, whose mutations are skipped.
fn mutations<S: EditorHost>(s: &mut S, now: f64, handled: &[String]) {
    let seen = s.editor().seen_mutation;
    let news: Vec<Option<String>> = s.shell().mutations.iter().filter(|m| m.seq > seen).map(|m| m.path.clone()).collect();
    if let Some(last) = s.shell().mutations.last() {
        s.editor_mut().seen_mutation = last.seq;
    }
    for path in news {
        if path.as_ref().is_some_and(|p| handled.iter().any(|h| path_is_under(p, h))) {
            continue;
        }
        let hit = |doc: &str| path.as_ref().is_none_or(|p| same_file(p, doc));
        let e = s.editor_mut();
        for doc in e.docs.values_mut().filter(|d| d.dirty && hit(&d.path)) {
            doc.conflict = true;
        }
        let clean = e.active_doc().filter(|d| !d.dirty && hit(&d.path)).map(|d| d.path.clone());
        if let Some(active) = clean {
            load(s, &active, true, now);
        }
    }
}

/// `normalizeTabPath`.
fn tab_norm(path: &str) -> String {
    path.replace('\\', "/")
}

/// `pathIsUnder(candidate, root)`: the same path, or a path below it.
fn path_is_under(candidate: &str, root: &str) -> bool {
    let (c, r) = (tab_norm(candidate), tab_norm(root));
    c == r || c.starts_with(&format!("{r}/"))
}

/// `remapTabsAfterRename` for one path: the new path, or none when the rename does not touch it.
fn renamed_path(path: &str, from: &str, to: &str) -> Option<String> {
    if tab_norm(path) == tab_norm(from) {
        return Some(to.to_owned());
    }
    // React `to + t.path.slice(from.length)`.
    (tab_norm(path).starts_with(&format!("{}/", tab_norm(from)))).then(|| format!("{to}{}", path.get(from.len()..).unwrap_or("")))
}

/// The deletes and renames of the Files card (`harness-file-deleted`, `harness-file-renamed`
/// in `Conversation.tsx`).
///
/// A delete closes each tab at or below the path with no confirm, as React does, and the Chat
/// tab becomes active when the active tab closes. A rename moves each tab at or below the old
/// path. React mounts its pane again on the new path and reads the file, so the edits of the
/// active tab are lost there. Here the doc and its text move with the tab (the same difference
/// as in the crate docs): a clean tab reads the file at its new path, a dirty tab keeps its
/// edits, and a save writes them to the new path.
fn file_ops<S: EditorHost>(s: &mut S, now: f64) -> Vec<String> {
    let ops = std::mem::take(&mut s.shell_mut().file_ops);
    let mut handled = Vec::new();
    for op in ops {
        match op {
            marionette_ui::shell::FileOp::Deleted(gone) => {
                handled.push(gone.clone());
                // A save that did not go out yet must not make the file again.
                let mut at = 0;
                s.editor_mut().saves.retain(|(p, ..)| {
                    at += 1;
                    at == 1 || !path_is_under(p, &gone)
                });
                let closed: Vec<String> = s.editor().tabs.iter().filter(|t| path_is_under(&t.path, &gone)).map(|t| t.path.clone()).collect();
                if closed.is_empty() {
                    continue;
                }
                for p in &closed {
                    close(s, p);
                }
                let e = s.editor_mut();
                e.tabs.retain(|t| !closed.contains(&t.path));
                e.docs.retain(|p, _| !closed.contains(p));
                let next = e.active.clone().filter(|a| !path_is_under(a, &gone));
                activate(s, next, now);
            }
            marionette_ui::shell::FileOp::Renamed { from, to } => {
                rename_tabs(s, &from, &to, now);
                handled.push(to);
            }
        }
    }
    handled
}

fn rename_tabs<S: EditorHost>(s: &mut S, from: &str, to: &str, now: f64) {
    let moves: Vec<(String, String)> =
        s.editor().tabs.iter().filter_map(|t| renamed_path(&t.path, from, to).map(|n| (t.path.clone(), n))).filter(|(o, n)| o != n).collect();
    if moves.is_empty() {
        return;
    }
    let mut reload = Vec::new();
    for (old, new) in &moves {
        forget(s, old);
        let text = s.field(&text_key(old)).cloned();
        if let Some(t) = text {
            *s.field_mut(&text_key(new)) = t;
            *s.field_mut(&text_key(old)) = rune::TextEdit::default();
        }
        let e = s.editor_mut();
        if let Some(mut d) = e.docs.remove(old) {
            d.path = new.clone();
            d.read_req = None;
            d.loading = false;
            if !d.dirty {
                reload.push(new.clone());
            }
            e.docs.insert(new.clone(), d);
        }
        for (path, ..) in e.saves.iter_mut().filter(|(p, ..)| p == old) {
            path.clone_from(new);
        }
    }
    let e = s.editor_mut();
    for t in e.tabs.iter_mut() {
        if let Some((_, new)) = moves.iter().find(|(o, _)| *o == t.path) {
            t.path = new.clone();
        }
    }
    // A tab that was open at the new path already stays one tab (React `upsertOpenTab`).
    let mut seen = std::collections::HashSet::new();
    e.tabs.retain(|t| seen.insert(t.path.clone()));
    let active = e.active.clone().map(|a| renamed_path(&a, from, to).unwrap_or(a));
    e.active = active.clone();
    for p in reload {
        if active.as_deref() == Some(p.as_str()) {
            load(s, &p, false, now);
        } else if let Some(d) = s.editor_mut().docs.get_mut(&p) {
            // An inactive clean tab reads its file when it becomes active.
            d.loaded = false;
        }
    }
}

/// `pathsReferToSameFile`.
pub fn same_file(a: &str, b: &str) -> bool {
    let norm = |p: &str| p.replace('\\', "/").trim_end_matches('/').to_owned();
    let (l, r) = (norm(a), norm(b));
    if l.is_empty() || r.is_empty() {
        return false;
    }
    let abs = |p: &str| p.starts_with('/') || p.get(1..3) == Some(":/");
    l == r || (abs(&l) && l.ends_with(&format!("/{r}"))) || (abs(&r) && r.ends_with(&format!("/{l}")))
}

/// `scrollEditorToLine`: the caret at the line and column, and the line in the middle of the view.
fn jump<S: EditorHost>(s: &mut S, tx: &mut Tx) {
    let Some(path) = s.editor().active.clone() else { return };
    let Some(doc) = s.editor_mut().docs.get_mut(&path) else { return };
    let Some((line, col)) = doc.jump else { return };
    if !doc.loaded || doc.loading || !doc.kind.text() {
        return;
    }
    if doc.jump_wait > 0 {
        doc.jump_wait -= 1;
        tx.wake_at(0.0);
        return;
    }
    doc.jump = None;
    let field = s.field_mut(&text_key(&path));
    let (ln, caret) = line_caret(&field.text, line, col);
    field.set_caret(caret);
    field.focused = true;
    code::scroll_to_line(tx, &path, ln);
    inline::scroll_to_line(s, tx, &path, ln);
}

/// The line a jump goes to (clamped to the document) and the byte offset of the caret: the
/// 1-based column on that line, clamped to its end, or the line start when there is no column.
fn line_caret(text: &str, line: usize, col: Option<usize>) -> (usize, usize) {
    let starts: Vec<usize> = std::iter::once(0).chain(text.match_indices('\n').map(|(i, _)| i + 1)).collect();
    let ln = line.clamp(1, starts.len());
    let from = starts[ln - 1];
    let to = starts.get(ln).map_or(text.len(), |n| n - 1);
    let at = text[from..to].char_indices().nth(col.unwrap_or(1).saturating_sub(1)).map_or(to, |(i, _)| from + i);
    (ln, at)
}

#[cfg(test)]
mod tests {
    use super::line_caret;

    #[cfg(not(feature = "web"))]
    mod file_ops {
        use super::super::*;
        use marionette_ui::shell::FileOp;

        #[derive(Default)]
        struct Host {
            shell: Shell,
            editor: Editor,
            fields: HashMap<String, rune::TextEdit>,
            sent: Vec<(String, Value)>,
            notices: Vec<String>,
        }

        impl ShellHost for Host {
            fn shell(&self) -> &Shell {
                &self.shell
            }
            fn act(&mut self, action: Action) {
                match action {
                    Action::Local(k, v) => {
                        self.shell.local.insert(k, v);
                    }
                    Action::Mutated(p) => self.shell.mutated(p),
                    Action::Post { path, body } => self.sent.push((path, body)),
                    Action::Notice(n) => self.notices.push(n),
                    Action::ForgetPost(p) => {
                        self.shell.posts.remove(&p);
                    }
                    _ => {}
                }
            }
            fn field(&self, key: &str) -> Option<&rune::TextEdit> {
                self.fields.get(key)
            }
            fn field_mut(&mut self, key: &str) -> &mut rune::TextEdit {
                self.fields.entry(key.to_owned()).or_default()
            }
        }

        impl EditorHost for Host {
            fn editor(&self) -> &Editor {
                &self.editor
            }
            fn editor_mut(&mut self) -> &mut Editor {
                &mut self.editor
            }
            fn shell_mut(&mut self) -> &mut Shell {
                &mut self.shell
            }
            fn can_dialog(&self) -> bool {
                false
            }
        }

        /// Opens `path` with its text on disk. `dirty` puts unsaved text in it.
        fn open(h: &mut Host, path: &str, dirty: bool) {
            open_tab(h, path, None, None);
            h.editor.docs.get_mut(path).unwrap().read_req = None;
            apply_read(h, path, Ok(json!({"ok": true, "content": "disk"})));
            if dirty {
                *h.field_mut(&text_key(path)) = rune::TextEdit::new("mine");
                h.editor.set_dirty(path, true);
            }
        }

        fn paths(h: &Host) -> Vec<&str> {
            h.editor.tabs.iter().map(|t| t.path.as_str()).collect()
        }

        fn run(h: &mut Host, op: FileOp, mutated: Option<&str>) {
            h.shell.mutated(mutated.map(str::to_owned));
            h.shell.file_ops.push(op);
            let mut tx = Tx::default();
            sync(h, 1.0, &mut tx);
        }

        #[test]
        fn explicit_local_forms_go_to_the_desktop_opener() {
            let none = Value::Null;
            for p in ["~/Downloads/report.pdf", "/Users/dev/work/a.txt", "C:\\dev\\a.txt", "c:/dev/a.txt", "FILE:///Users/dev/a.txt"] {
                assert_eq!(choose_path(p, &none, false), Choice::External(p.to_owned()), "{p}");
            }
            // A network path, a relative path and a bare name fail closed.
            for p in ["//host/share/a.txt", "src/a.txt", "a.txt", "~a", "C:a.txt", "file:/x"] {
                assert_eq!(choose_path(p, &none, false), Choice::Toast(format!("Couldn't open {p}.")), "{p}");
            }
            // The opener gets the text as written, the test reads it trimmed.
            assert_eq!(choose_path(" /Users/dev/a.txt", &none, false), Choice::External(" /Users/dev/a.txt".into()));
            // A trusted press, a resolved path and one candidate open a tab first.
            assert_eq!(choose_path("/Users/dev/a.txt", &none, true), Choice::Path("/Users/dev/a.txt".into()));
            assert_eq!(choose_path("/x", &json!({"ok": true, "path": "a.txt"}), false), Choice::Path("a.txt".into()));
            assert_eq!(choose_path("/x", &json!({"candidates": ["b.txt"]}), false), Choice::Path("b.txt".into()));
            assert!(matches!(choose_path("/x", &json!({"candidates": ["b", "c"]}), false), Choice::Toast(_)));
        }

        /// Puts a press on `hint` through the resolve with a failed reply.
        fn press_unresolved(h: &mut Host, hint: &str) {
            h.shell.local.insert(marionette_ui::shell::OPEN_FILE.into(), json!({ "path": hint }));
            sync(h, 0.0, &mut Tx::default());
            let resolve = format!("/api/file/resolve?path={}", encode(hint));
            h.shell.get_errors.insert(resolve, "HTTP 404: not found".into());
            sync(h, 0.0, &mut Tx::default());
        }

        #[test]
        fn an_external_open_posts_once_and_shows_only_a_failure() {
            let mut h = Host::default();
            press_unresolved(&mut h, "~/Downloads/report.pdf");
            assert_eq!(h.sent, vec![(OPEN_PATH.to_owned(), json!({ "path": "~/Downloads/report.pdf" }))]);
            assert!(h.editor.tabs.is_empty());
            assert!(h.notices.is_empty());
            // No reply yet: nothing more.
            sync(&mut h, 0.0, &mut Tx::default());
            assert_eq!(h.sent.len(), 1);
            // A good reply shows nothing and clears the wait.
            h.shell.posts.insert(OPEN_PATH.into(), Ok(json!({ "ok": true, "action": "opened" })));
            sync(&mut h, 0.0, &mut Tx::default());
            assert!(h.notices.is_empty());
            assert!(!h.editor.opening_external && h.shell.posted(OPEN_PATH).is_none());
            // A refused open shows its error.
            press_unresolved(&mut h, "/Users/dev/work/x.bin");
            h.shell.posts.insert(OPEN_PATH.into(), Ok(json!({ "ok": false, "error": "No application associated" })));
            sync(&mut h, 0.0, &mut Tx::default());
            assert_eq!(h.notices, vec!["No application associated".to_owned()]);
            // A failed call shows the words of the error.
            press_unresolved(&mut h, "/Users/dev/work/y.bin");
            h.shell.posts.insert(OPEN_PATH.into(), Err("/bridge/desktop/fs.openPath: HTTP 500: Error: EACCES".into()));
            sync(&mut h, 0.0, &mut Tx::default());
            assert_eq!(h.notices.last().map(String::as_str), Some("Error: EACCES"));
            // A reply that this editor did not ask for is not its reply.
            h.shell.posts.insert(OPEN_PATH.into(), Ok(json!({ "ok": false, "error": "other" })));
            sync(&mut h, 0.0, &mut Tx::default());
            assert_eq!(h.notices.len(), 2);
        }

        #[test]
        fn path_rules_match_tab_paths() {
            assert!(path_is_under("src/a/b.rs", "src/a"));
            assert!(path_is_under("src\\a", "src/a"));
            assert!(!path_is_under("src/ab.rs", "src/a"));
            assert_eq!(renamed_path("src/a", "src/a", "src/z").as_deref(), Some("src/z"));
            assert_eq!(renamed_path("src/a/b.rs", "src/a", "lib").as_deref(), Some("lib/b.rs"));
            assert_eq!(renamed_path("src/ab.rs", "src/a", "lib"), None);
        }

        /// A delete closes each tab at or below the path, dirty ones too, and the Chat tab
        /// becomes active. It reads no deleted file and flags no conflict.
        #[test]
        fn delete_closes_tabs_below_the_path() {
            let mut h = Host::default();
            open(&mut h, "keep.rs", false);
            open(&mut h, "src/a/one.rs", true);
            open(&mut h, "src/a/two.rs", false);
            let raw = format!("/api/file/raw?path={}", encode("src/a/two.rs"));
            h.shell.store_bytes(raw.clone(), Ok(marionette_client::Bytes { data: Default::default(), kind: "image/png".into() }));
            run(&mut h, FileOp::Deleted("src/a".into()), Some("src/a"));
            assert!(h.shell.bytes(&raw).is_none(), "the bytes of a closed file stay in memory");
            assert_eq!(paths(&h), vec!["keep.rs"]);
            assert_eq!(h.editor.active, None);
            assert!(!h.editor.docs.contains_key("src/a/two.rs"));
            assert_eq!(h.fields[&text_key("src/a/two.rs")].text, "");
            assert!(h.shell.file_ops.is_empty());
        }

        /// A folder rename moves its tabs and the active tab; a dirty tab keeps its text and
        /// gets no conflict banner; a clean active tab reads its new path.
        #[test]
        fn rename_moves_tabs_and_keeps_edits() {
            let mut h = Host::default();
            open(&mut h, "src/a/one.rs", true);
            open(&mut h, "other.rs", false);
            open(&mut h, "src/a/two.rs", false);
            run(&mut h, FileOp::Renamed { from: "src/a".into(), to: "lib".into() }, Some("lib"));
            assert_eq!(paths(&h), vec!["lib/one.rs", "other.rs", "lib/two.rs"]);
            assert_eq!(h.editor.active.as_deref(), Some("lib/two.rs"));
            let one = h.editor.doc("lib/one.rs").unwrap();
            assert!(one.dirty && !one.conflict);
            assert_eq!(h.field(&text_key("lib/one.rs")).unwrap().text, "mine");
            assert!(h.editor.tabs[0].dirty);
            let read = format!("{READ}{}&", encode("lib/two.rs"));
            assert!(h.editor.doc("lib/two.rs").unwrap().read_req.as_deref().is_some_and(|r| r.starts_with(&read)));
            assert!(h.editor.doc("src/a/one.rs").is_none());
        }

        /// A rename onto a path that is open already leaves one tab.
        #[test]
        fn rename_onto_an_open_tab_keeps_one() {
            let mut h = Host::default();
            open(&mut h, "b.rs", false);
            open(&mut h, "a.rs", false);
            run(&mut h, FileOp::Renamed { from: "a.rs".into(), to: "b.rs".into() }, None);
            assert_eq!(paths(&h), vec!["b.rs"]);
            assert_eq!(h.editor.active.as_deref(), Some("b.rs"));
        }

        fn poll(h: &mut Host) {
            sync(h, 1.0, &mut Tx::default());
        }

        fn saved(h: &mut Host) {
            h.shell.posts.insert(WRITE.into(), Ok(json!({ "ok": true })));
            poll(h);
        }

        /// An agent write to a dirty tab that is not active shows the banner when the user goes
        /// back, and it touches no other tab.
        #[test]
        fn a_write_flags_a_dirty_tab_that_is_not_active() {
            let mut h = Host::default();
            open(&mut h, "a.rs", true);
            open(&mut h, "c.rs", true);
            open(&mut h, "b.rs", false);
            activate(&mut h, None, 1.0);
            h.shell.mutated(Some("a.rs".into()));
            poll(&mut h);
            assert!(h.editor.docs["a.rs"].conflict);
            assert!(!h.editor.docs["b.rs"].conflict && !h.editor.docs["c.rs"].conflict);
            // A change with no path can be a change of each file.
            h.shell.mutated(None);
            poll(&mut h);
            assert!(h.editor.docs["c.rs"].conflict && !h.editor.docs["b.rs"].conflict);
        }

        /// Text typed between the press and the reply is not on disk: the tab stays dirty, and
        /// Discard goes back to the text that was sent.
        #[test]
        fn text_typed_during_a_save_stays_dirty() {
            let mut h = Host::default();
            open(&mut h, "a.rs", true);
            save(&mut h, "a.rs");
            *h.field_mut(&text_key("a.rs")) = rune::TextEdit::new("mine and more");
            edited(&mut h, "a.rs");
            saved(&mut h);
            assert!(h.editor.docs["a.rs"].dirty && h.editor.tabs[0].dirty);
            assert_eq!(h.editor.docs["a.rs"].original, "mine");
            save(&mut h, "a.rs");
            assert_eq!(h.sent.last().unwrap().1, json!({ "path": "a.rs", "content": "mine and more", "root": "" }));
            saved(&mut h);
            assert!(!h.editor.docs["a.rs"].dirty);
        }

        /// Text typed while a soft reload reads the file stays, with the conflict banner.
        #[test]
        fn text_typed_during_a_reload_stays() {
            let mut h = Host::default();
            open(&mut h, "a.rs", false);
            load(&mut h, "a.rs", true, 1.0);
            h.field_mut(&text_key("a.rs")).insert("mine ");
            edited(&mut h, "a.rs");
            let req = h.editor.docs["a.rs"].read_req.clone().unwrap();
            h.shell.get.insert(req, json!({"ok": true, "content": "agent"}));
            poll(&mut h);
            assert_eq!(h.fields[&text_key("a.rs")].text, "mine disk");
            let doc = &h.editor.docs["a.rs"];
            assert!(doc.dirty && doc.conflict && doc.original == "agent");
        }

        /// Of two reads of one file, only the reply of the last one counts, also when the tab closed
        /// between them. A used reply goes.
        #[test]
        fn the_last_read_gives_the_text() {
            for closes in [false, true] {
                let mut h = Host::default();
                open(&mut h, "a.rs", false);
                load(&mut h, "a.rs", true, 1.0);
                let first = h.editor.docs["a.rs"].read_req.clone().unwrap();
                if closes {
                    close_tab(&mut h, "a.rs");
                    open_tab(&mut h, "a.rs", None, None);
                } else {
                    load(&mut h, "a.rs", true, 1.0);
                }
                let last = h.editor.docs["a.rs"].read_req.clone().unwrap();
                h.shell.get.insert(first, json!({"ok": true, "content": "old"}));
                poll(&mut h);
                assert_ne!(h.fields[&text_key("a.rs")].text, "old");
                h.shell.get.insert(last, json!({"ok": true, "content": "new"}));
                poll(&mut h);
                assert_eq!(h.fields[&text_key("a.rs")].text, "new");
                assert!(h.shell.get.is_empty());
            }
        }

        /// The bytes of a closed image do not stay, also when they come after the close.
        #[test]
        fn late_bytes_of_a_closed_tab_go() {
            let mut h = Host::default();
            open(&mut h, "a.png", false);
            for p in ["a.png", "b.png"] {
                h.shell.store_bytes(views::raw_path(p), Ok(marionette_client::Bytes { data: Default::default(), kind: "image/png".into() }));
            }
            poll(&mut h);
            assert!(h.shell.bytes(&views::raw_path("a.png")).is_some());
            assert!(h.shell.bytes(&views::raw_path("b.png")).is_none());
        }

        /// A chat of another project opens: a save names the project that the text is from, and a
        /// clean file reads again.
        #[test]
        fn a_tab_knows_its_project() {
            let mut h = Host::default();
            h.shell.get.insert(CONFIG.into(), json!({"repo": "/one"}));
            open(&mut h, "a.rs", false);
            apply_read(&mut h, "a.rs", Ok(json!({"ok": true, "content": "disk", "root": "/one"})));
            poll(&mut h);
            assert!(h.editor.docs["a.rs"].read_req.is_none());
            h.editor.set_dirty("a.rs", true);
            h.shell.get.insert(CONFIG.into(), json!({"repo": "/two"}));
            poll(&mut h);
            assert!(h.editor.docs["a.rs"].read_req.is_none());
            save(&mut h, "a.rs");
            assert_eq!(h.sent.last().unwrap().1["root"], "/one");
            h.editor.set_dirty("a.rs", false);
            h.shell.get.insert(CONFIG.into(), json!({"repo": "/one"}));
            poll(&mut h);
            assert!(h.editor.docs["a.rs"].read_req.is_some());
        }

        /// The editor has LF only, and a file in another encoding says why it is read-only.
        #[test]
        fn a_read_gives_lf_text_and_the_read_only_reason() {
            let mut h = Host::default();
            open(&mut h, "a.txt", false);
            let read = |h: &mut Host, more: Value| {
                let mut v = json!({"ok": true, "content": "one\r\ntwo\rthree\n"});
                v.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
                apply_read(h, "a.txt", Ok(v));
            };
            read(&mut h, json!({}));
            assert_eq!(h.fields[&text_key("a.txt")].text, "one\ntwo\nthree\n");
            assert_eq!(h.editor.docs["a.txt"].original, "one\ntwo\nthree\n");
            assert_eq!(h.editor.docs["a.txt"].read_only_reason, "");
            read(&mut h, json!({"read_only": true, "read_only_reason": "This file is not UTF-8 text."}));
            assert!(h.editor.docs["a.txt"].read_only);
            assert_eq!(h.editor.docs["a.txt"].read_only_reason, "This file is not UTF-8 text.");
            load(&mut h, "a.txt", false, 1.0);
            assert_eq!(h.editor.docs["a.txt"].read_only_reason, "");
        }

        /// A save during another save goes out after the first reply.
        #[test]
        fn a_second_save_waits_for_the_first() {
            let mut h = Host::default();
            for p in ["a.rs", "b.rs", "c.rs"] {
                open(&mut h, p, true);
                save(&mut h, p);
                save(&mut h, p);
            }
            let sent = |h: &Host| h.sent.iter().map(|(_, b)| b["path"].as_str().unwrap().to_owned()).collect::<Vec<_>>();
            assert_eq!(sent(&h), ["a.rs"]);
            assert_eq!(h.editor.docs["b.rs"].save, Save::Saving);
            // The tab of the first save closes, and a queued file goes away before its save.
            h.editor.docs.remove("a.rs");
            h.shell.file_ops.push(FileOp::Deleted("c.rs".into()));
            saved(&mut h);
            assert_eq!(sent(&h), ["a.rs", "b.rs"]);
            saved(&mut h);
            assert!(!h.editor.docs["b.rs"].dirty);
            assert_eq!(sent(&h), ["a.rs", "b.rs"]);
            assert!(h.editor.saves.is_empty());
        }
    }

    #[test]
    fn a_jump_puts_the_caret_on_the_line_and_column() {
        let text = "one\ntwo\nthree";
        assert_eq!(line_caret(text, 2, None), (2, 4));
        assert_eq!(line_caret(text, 2, Some(3)), (2, 6));
        // A column past the end stops at the end of the line, before its newline.
        assert_eq!(line_caret(text, 1, Some(40)), (1, 3));
        // A column counts characters.
        assert_eq!(line_caret("\u{e9}\u{e9}x", 1, Some(3)), (1, 4));
        // A line past the end goes to the last line. Line 0 goes to the first.
        assert_eq!(line_caret(text, 9, None), (3, 8));
        assert_eq!(line_caret(text, 0, Some(1)), (1, 0));
    }
}
