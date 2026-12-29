//! The Files card (React `components/FileTree.tsx`).
//!
//! The header names the repo (`/api/config`), a note tells when the backend capped the
//! listing, and the tree (`/api/workspace/files`) has folders first. A press on a folder opens
//! or closes it, and a press on a file selects it and opens it in the editor. A right press opens
//! the file menu (`menu.rs`) at the pointer, and its New, Rename and Delete items post to the
//! `/api/file/*` routes through the name prompt (`prompt.rs`).

use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::shell::FileOp;
use marionette_ui::{Action, Shell, ShellHost};
use rune::{Anim, Curve, Easing, El, Icon, OverlayTarget, PointerPress, TextStyle, Tx, col, el, icon, row, text};
use serde_json::{Map, Value, json};

mod menu;
mod prompt;
mod scroll;
mod tree;

use tree::Node;

/// The board tab of this panel.
pub const TAB: &str = "files";

/// `api.config()` with no session (`/api/config`): the `repo` folder names the card.
const CONFIG: &str = "/api/config";
/// `api.getWorkspaceFiles()`.
const FILES: &str = "/api/workspace/files";
/// The write routes of `lib/api.ts` (`writeFile`, `mkdir`, `renameFile`, `deleteFile`) and the
/// HTTP path of `revealWorkspacePath` in `lib/transport.ts`.
const WRITE: &str = "/api/file/write";
const MKDIR: &str = "/api/file/mkdir";
const RENAME: &str = "/api/file/rename";
const DELETE: &str = "/api/file/delete";
const REVEAL: &str = "/api/file/reveal";

/// The backend paths that this panel reads.
pub const WANTS: &[&str] = &[CONFIG, FILES];
/// No poll, as React: it loads the tree again only on `harness-config-changed`,
/// `harness-session-relocated`, `harness-file-saved` and a backend respawn, never during a turn.
pub const POLL_MS: u64 = 0;
/// The poll while no session runs a turn (0: none, as React).
pub const IDLE_POLL_MS: u64 = 0;

// `shell.local` keys.

/// The open folders: an object of path to `true` (React keeps `expanded` in each `TreeNode`).
const EXPANDED: &str = "files.expanded";
/// The selected path (`selectedPath`).
const SELECTED: &str = "files.selected";
/// The open file menu: `{"x", "y", "node": {"path", "name", "dir"} | null, "confirm": bool}`.
const MENU: &str = "files.menu";
/// The open name prompt: `{"mode", "title", "dir", "node"}`.
const PROMPT: &str = "files.prompt";
/// The prompt field (`nameValue`).
const NAME: &str = "files.name";
/// Is the prompt field focused (`focus:border-accent`)?
const NAME_FOCUS: &str = "files.name_focus";
/// The posts whose replies have effects (a toast, a new selection), oldest first: an array of
/// `{"kind", "post", ...}`. `post` is the path with its number, so each has its own reply.
const OPS: &str = "files.ops";
/// The last number of `OPS`.
const SEQ: &str = "files.seq";
/// The project of the tree: `{"repo", "hold"}` (React `treeRootRef`). `hold` is the reply count of
/// the list when the project changed. The list of the old project does not draw until a newer
/// read works.
const TREE: &str = "files.tree";
/// The retry of a load that failed while the backend starts (React `loadFiles({ attempt })`):
/// `{"attempt", "due", "seq", "fired"}`. `seq` is the reply count of the failed load.
const RETRY: &str = "files.retry";
/// React retries a transient failure 5 times, after 350 ms times the attempt number.
const RETRIES: u64 = 5;
const RETRY_STEP_S: f64 = 0.35;
const STARTING: &str = "Harness is starting up \u{2014} retrying\u{2026}";
const UNAVAILABLE: &str = "Harness briefly unavailable \u{2014} click refresh";

/// The root key of the panel. The menu and the prompt layers anchor to it.
const PANEL: &str = "files-panel";
/// The menu and the prompt mount in the window layer, out of the card clip.
const LAYER: OverlayTarget = OverlayTarget::new("marionette.files.overlay");

// Lucide icons, the SVG body copied from `lucide-react` (`base.spec.json`).

static CHEVRON_RIGHT: Icon = Icon {
    name: "lucide-chevron-right",
    view: 24.0,
    body: r#"<path d="m9 18 6-6-6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static CHEVRON_DOWN: Icon = Icon {
    name: "lucide-chevron-down",
    view: 24.0,
    body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static FILE: Icon = Icon {
    name: "lucide-file",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/></g>"#,
};
static REFRESH: Icon = Icon {
    name: "lucide-refresh-cw",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></g>"#,
};

/// `<ChevronRight size={14}>`, `<File size={14} className="ml-[14px]">`, `<RefreshCw size={11}>`.
const NODE_ICON: f32 = 14.0;
const FILE_INDENT: f32 = 14.0;
const REFRESH_ICON: f32 = 11.0;
/// Room that the name keeps free at its right edge, so the ellipsis cut matches Chrome.
const CUT_INSET: f32 = 0.25;

// Type. `text-ui-<n>` sets only the size: the line (1.5) and the letter spacing (0.0040625 rem)
// come from the body.

fn tracking() -> f32 {
    rem(0.0040625)
}
/// `text-ui-<n>` at a weight.
fn ui(size: f32, weight: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * 1.5).tracking(tracking())
}
/// `rounded`: 0.25 rem.
fn radius() -> f32 {
    rem(0.25)
}
/// `transition`: `duration-fast` with the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// The card body.
pub fn view<S: ShellHost>(s: &S) -> El {
    let shell = s.shell();
    let listing = shell.get(FILES).filter(|_| !held(shell));
    let files: Option<Vec<&str>> = listing.and_then(|v| v.get("files")).and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).collect());
    let nodes = files.as_deref().map(tree::build).unwrap_or_default();
    // `setError(err.message)`: a failed config read fails the load too. A reply without
    // `files` is "Failed to get workspace files". A transient failure shows the retry text.
    let notice = load_error(shell)
        .map(|e| match retry_state(shell, transient(e), !nodes_empty(listing)) {
            Retry::Waiting { painted: true } => None,
            Retry::Waiting { painted: false } => Some(STARTING.to_owned()),
            Retry::Exhausted => Some(UNAVAILABLE.to_owned()),
            Retry::None => Some(error_message(e).unwrap_or("Error loading workspace files").to_owned()),
        })
        .unwrap_or_else(|| (listing.is_some() && files.is_none()).then(|| "Failed to get workspace files".to_owned()));
    let loading = listing.is_none() && notice.is_none();
    let selected = shell.local(SELECTED).and_then(Value::as_str);
    let expanded = shell.local(EXPANDED).and_then(Value::as_object).cloned().unwrap_or_default();

    let mut body = col()
        .key("files-list-body")
        .w_full()
        .items_stretch()
        .padding(rem(0.5))
        .gap(rem(0.125))
        .children(loading.then(|| {
            el().key("files-loading").padding(rem(0.5)).child(text("Loading workspace...").font(ui(11.0, 400.0)).color(colors().muted).wrap())
        }))
        .children(notice.as_ref().map(|n| {
            el().key("files-notice").role("alert").padding(rem(0.5)).child(text(n.clone()).font(ui(11.0, 400.0)).color(colors().risk).wrap())
        }))
        .children((!loading && notice.is_none() && nodes.is_empty()).then(|| {
            el().key("files-none").padding(rem(0.5)).child(text("No files found").font(ui(11.0, 400.0).italic()).color(colors().muted).wrap())
        }));
    for n in &nodes {
        // `<div data-file-tree-node>`: a right press inside a top-level node (the gutter of an
        // open folder too) opens no root menu.
        let top = node::<S>(n, selected, &expanded).on_secondary_press(|_: &mut S, _: PointerPress, _: &mut Tx| {});
        body = body.child(top);
    }
    let list = scroll::scroller("files-list", body, |view| {
        // A right press on empty space opens the menu for the workspace root.
        view.on_secondary_press(|s: &mut S, p: PointerPress, _tx: &mut Tx| menu::open(s, p, None))
    });

    let mut out = col()
        .key(PANEL)
        .w_full()
        .h_full()
        .min_h(0.0)
        .child(header::<S>(s))
        .children(listing.and_then(cap_note))
        .child(list);
    if let Some(m) = shell.local(MENU).filter(|m| m.is_object()) {
        let (scrim, panel) = menu::view::<S>(s, m);
        out = out.portal(LAYER, scrim).portal(LAYER, panel);
    }
    if let Some(p) = shell.local(PROMPT).filter(|p| p.is_object()) {
        out = out.portal(LAYER, prompt::view::<S>(s, p));
    }
    out
}

/// The error of the load: the config read first, then the listing (React awaits both in turn).
fn load_error(shell: &Shell) -> Option<&str> {
    shell.get_error(CONFIG).or_else(|| shell.get_error(FILES))
}

/// Does the last listing hold no file (React `rootNodesRef.current.length === 0`)?
fn nodes_empty(listing: Option<&Value>) -> bool {
    listing.and_then(|v| v.get("files")).and_then(Value::as_array).is_none_or(|a| a.is_empty())
}

/// React `isTransientHarnessConnError`: the code names or the message, in the Node and in the
/// Rust spelling of the client.
fn transient(e: &str) -> bool {
    let e = e.to_lowercase();
    ["econnrefused", "econnreset", "epipe", "etimedout", "socket hang up", "connection refused", "connection reset", "broken pipe", "timed out"]
        .iter()
        .any(|k| e.contains(k))
}

/// The reply count of the file list. One retry refetches the config and the list, so the
/// list reply alone counts as one step. The config reply does not start a new chain.
fn load_seq(shell: &Shell) -> u64 {
    shell.get_seq(FILES)
}

#[derive(Debug, PartialEq)]
enum Retry {
    /// No retry for this failure: not transient.
    None,
    /// A retry waits. React keeps a painted tree with no notice.
    Waiting { painted: bool },
    /// The 5 retries are spent, or no `sync` plans them.
    Exhausted,
}

fn retry_state(shell: &Shell, transient: bool, painted: bool) -> Retry {
    if !transient {
        return Retry::None;
    }
    let r = shell.local(RETRY);
    let planned = r.and_then(|r| r.get("seq")).and_then(Value::as_u64) == Some(load_seq(shell));
    let left = r.and_then(|r| r.get("attempt")).and_then(Value::as_u64).is_some_and(|a| a <= RETRIES);
    if planned && left { Retry::Waiting { painted } } else { Retry::Exhausted }
}

/// Runs in each poll of the app: the effects of the replies, also while the card is closed (React
/// ends each handler after the card unmounts), the project of the tree, and the load retry.
pub fn sync<S: ShellHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let mut changed = finish(s);
    changed |= follow_repo(s);
    if s.shell().board.shows(TAB) {
        changed |= retry(s, now, tx);
    }
    changed
}

/// Does the last list belong to another project than the config?
fn held(shell: &Shell) -> bool {
    let Some(tree) = shell.local(TREE) else { return false };
    let repo = shell.get(CONFIG).and_then(|c| c.get("repo")).and_then(Value::as_str);
    tree.get("hold").is_some_and(Value::is_u64) || repo.is_some_and(|r| tree.get("repo").and_then(Value::as_str) != Some(r))
}

/// React `loadFiles`: a new `cfg.repo` drops the tree at once. The new nodes start closed.
fn follow_repo<S: ShellHost>(s: &mut S) -> bool {
    let Some(repo) = repo_root(s) else { return false };
    let seq = load_seq(s.shell());
    let tree = s.shell().local(TREE);
    let Some(before) = tree.and_then(|t| t.get("repo")).and_then(Value::as_str) else {
        s.act(Action::Local(TREE.into(), json!({ "repo": repo })));
        return false;
    };
    if before != repo {
        s.act(Action::Local(TREE.into(), json!({ "repo": repo, "hold": seq })));
        s.act(Action::Local(EXPANDED.into(), Value::Null));
        // The last reply can be of the old project. A closed card reads the list when it opens.
        if s.shell().board.shows(TAB) {
            s.act(Action::Refresh(FILES.into()));
        }
        return true;
    }
    let hold = tree.and_then(|t| t.get("hold")).and_then(Value::as_u64);
    if hold.is_some_and(|h| seq > h) && s.shell().get_error(FILES).is_none() {
        s.act(Action::Local(TREE.into(), json!({ "repo": repo })));
        return true;
    }
    false
}

/// The retry timer of `loadFiles`, while the Files card shows. A transient failure of the load
/// plans a new load after 350 ms times the attempt number, at most 5 times. A failure that
/// follows a retry counts on; any other failure starts at 1. A load that works, or a failure
/// that is not transient, ends the chain.
fn retry<S: ShellHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let shell = s.shell();
    let seq = load_seq(shell);
    let prev = shell.local(RETRY).filter(|v| v.is_object()).cloned();
    let failed = load_error(shell).is_some_and(transient);
    if !failed {
        if prev.is_some() {
            s.act(Action::Local(RETRY.into(), Value::Null));
            return true;
        }
        return false;
    }
    let num = |k: &str| prev.as_ref().and_then(|p| p.get(k)).and_then(Value::as_u64);
    let fired = prev.as_ref().and_then(|p| p.get("fired")).and_then(Value::as_bool).unwrap_or(false);
    if num("seq") == Some(seq) {
        let attempt = num("attempt").unwrap_or(0);
        if attempt > RETRIES || fired {
            return false;
        }
        let due = prev.as_ref().and_then(|p| p.get("due")).and_then(Value::as_f64).unwrap_or(now);
        if now < due {
            tx.wake_at(due);
            return false;
        }
        let mut next = prev.clone().unwrap_or_default();
        next["fired"] = json!(true);
        s.act(Action::Local(RETRY.into(), next));
        s.act(Action::Refresh(CONFIG.into()));
        s.act(Action::Refresh(FILES.into()));
        return true;
    }
    // A new failure. It continues the chain only when the last retry fired.
    let attempt = if fired { num("attempt").unwrap_or(0) + 1 } else { 1 };
    let due = now + RETRY_STEP_S * attempt as f64;
    s.act(Action::Local(RETRY.into(), json!({"attempt": attempt, "due": due, "seq": seq, "fired": attempt > RETRIES})));
    if attempt <= RETRIES {
        tx.wake_at(due);
    }
    true
}

/// `px-3 py-2 border-b border-edge/30`: `Files (<repo>)` and the refresh button.
fn header<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let title = format!("Files ({})", repo_name(s).unwrap_or_else(|| "unknown".into())).to_uppercase();
    let refresh = el()
        .key("files-refresh")
        .role("button")
        .label("Refresh file tree")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .shrink_by(0.0)
        .padding(rem(0.25))
        .radius(radius())
        .hover_fill(c.panel2)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(|s: &mut S, _tx: &mut Tx| refresh(s))
        .child(icon(&REFRESH, REFRESH_ICON).key("files-refresh-icon").color(c.muted).group_color(c.txt));
    row()
        .key("files-head")
        .w_full()
        .shrink_by(0.0)
        .px(rem(0.75))
        .py(rem(0.5))
        .items_center()
        .justify_between()
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.3))
        .border_layout()
        // `text-ui-10 uppercase tracking-wider`: 0.05 em.
        .child(text(title).key("files-title").font(tokens::ui(10.0, 400.0).lh(15.0).tracking(0.5)).color(c.muted).single_line())
        .child(refresh)
}

/// `loadFiles()`: the config and the listing again.
fn refresh<S: ShellHost>(s: &mut S) {
    s.act(Action::Refresh(CONFIG.into()));
    s.act(Action::Refresh(FILES.into()));
}

/// The workspace folder (`cfg.repo`), once the config came back.
fn repo_root<S: ShellHost>(s: &S) -> Option<String> {
    s.shell().get(CONFIG).map(|v| v.get("repo").and_then(Value::as_str).unwrap_or("").to_owned())
}

/// `workspacePath.split(/[/\\]/).pop() || "workspace"`, once the config came back.
fn repo_name<S: ShellHost>(s: &S) -> Option<String> {
    let root = repo_root(s)?;
    let last = root.rsplit(['/', '\\']).next().unwrap_or("");
    Some(if last.is_empty() { "workspace".into() } else { last.to_owned() })
}

/// The note of a capped listing: `text-ui-10 text-muted px-3 py-1.5 border-b border-edge/20`.
fn cap_note(listing: &Value) -> Option<El> {
    let flag = |k: &str| listing.get(k).and_then(Value::as_bool).unwrap_or(false);
    let num = |k: &str| listing.get(k).and_then(Value::as_f64);
    let (files_cut, folders_cut) = (flag("truncated"), flag("folders_truncated"));
    if !files_cut && !folders_cut {
        return None;
    }
    let (total, capped) = if files_cut { (num("total"), num("capped")) } else { (None, None) };
    let (folders_total, folders_capped) = if folders_cut { (num("folders_total"), num("folders_capped")) } else { (None, None) };
    let msg = cap_message(total, capped, folders_total, folders_capped);
    Some(
        el().key("files-cap")
            .w_full()
            .shrink_by(0.0)
            .px(rem(0.75))
            .py(rem(0.375))
            .border_sides([0.0, 0.0, 1.0, 0.0], colors().edge.alpha(0.2))
            .border_layout()
            .child(text(msg).font(ui(10.0, 400.0)).color(colors().muted).wrap()),
    )
}

/// `formatListingCapMessage`.
fn cap_message(total: Option<f64>, capped: Option<f64>, folders_total: Option<f64>, folders_capped: Option<f64>) -> String {
    let mut parts = Vec::new();
    match (total, capped) {
        (Some(t), Some(c)) if t > c => parts.push(format!("Showing {} of {} files", grouped(c), grouped(t))),
        (t, Some(c)) if t.is_none_or(|t| t > c) => parts.push(format!("File listing capped at {} files", grouped(c))),
        _ => {}
    }
    if let (Some(t), Some(c)) = (folders_total, folders_capped)
        && t > c
    {
        parts.push(format!("Showing {} of {} folders", grouped(c), grouped(t)));
    }
    if parts.is_empty() { "File listing is capped for large workspaces".into() } else { parts.join(". ") }
}

/// `toLocaleString()` in `en-US`: digits in groups of three.
fn grouped(n: f64) -> String {
    let digits = format!("{}", n.round().abs() as u64);
    let mut out = String::new();
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    if n < 0.0 { format!("-{out}") } else { out }
}

/// One `TreeNode`: the row, and the children of an open folder
/// (`pl-3 border-l border-edge/40 ml-2.5 mt-0.5 mb-1 flex flex-col gap-0.5`).
fn node<S: ShellHost>(n: &Node, selected: Option<&str>, expanded: &Map<String, Value>) -> El {
    let open = n.is_dir && expanded.contains_key(&n.path);
    let mut out = col().key(format!("node:{}", n.path)).items_stretch().child(node_row::<S>(n, open, selected == Some(n.path.as_str())));
    if open {
        let mut kids = col()
            .key("kids")
            .items_stretch()
            .ml(rem(0.625))
            .mt(rem(0.125))
            .mb(rem(0.25))
            .pl(rem(0.75))
            .gap(rem(0.125))
            .border_sides([0.0, 0.0, 0.0, 1.0], colors().edge.alpha(0.4))
            .border_layout();
        for k in &n.children {
            kids = kids.child(node::<S>(k, selected, expanded));
        }
        out = out.child(kids);
    }
    out
}

/// The row: `flex items-center gap-1.5 py-1 px-1.5 rounded text-ui-12 hover:bg-panel2/80`, and
/// `bg-panel2 text-accent` when selected. A folder name is `font-medium`.
fn node_row<S: ShellHost>(n: &Node, open: bool, selected: bool) -> El {
    let c = colors();
    let glyph = if !n.is_dir {
        icon(&FILE, NODE_ICON).color(c.muted).ml(FILE_INDENT)
    } else if open {
        icon(&CHEVRON_DOWN, NODE_ICON).color(c.muted)
    } else {
        icon(&CHEVRON_RIGHT, NODE_ICON).color(c.muted)
    };
    let weight = if n.is_dir { 500.0 } else { 400.0 };
    let (path, is_dir) = (n.path.clone(), n.is_dir);
    let target = menu::Target { path: n.path.clone(), name: n.name.clone(), dir: n.is_dir };
    let mut r = row()
        .key("row")
        .role(if n.is_dir { "treeitem" } else { "button" })
        .label(n.name.clone())
        .w_full()
        .items_center()
        .gap(rem(0.375))
        .py(rem(0.25))
        .px(rem(0.375))
        .radius(radius())
        .cursor(rune::Cursor::Pointer)
        .hover_fill(c.panel2.alpha(0.8))
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            if is_dir {
                toggle(s, &path);
            } else {
                select_file(s, &path);
            }
        })
        .on_secondary_press(move |s: &mut S, p: PointerPress, _tx: &mut Tx| menu::open(s, p, Some(target.clone())))
        .child(glyph.shrink_by(0.0))
        .child(
            text(n.name.clone())
                .key("name")
                .font(ui(12.0, weight).lh(18.0))
                .color(if selected { c.accent } else { c.txt })
                .single_line()
                .truncate()
                // Chrome cuts a little earlier than Rune: at 1680 it drops the `w` of
                // `every-w…` in a 465 px box, and Rune keeps it (probed 2026-12-10).
                .mr(CUT_INSET)
                .min_w(0.0)
                .shrink(),
        );
    if selected {
        r = r.fill(c.panel2);
    }
    r
}

fn toggle<S: ShellHost>(s: &mut S, path: &str) {
    let mut open = s.shell().local(EXPANDED).and_then(Value::as_object).cloned().unwrap_or_default();
    if open.remove(path).is_none() {
        open.insert(path.to_owned(), Value::Bool(true));
    }
    s.act(Action::Local(EXPANDED.into(), Value::Object(open)));
}

/// `handleFileSelect`: select the file and open it in the editor (`harness-open-file`).
fn select_file<S: ShellHost>(s: &mut S, path: &str) {
    s.act(Action::Local(SELECTED.into(), json!(path)));
    // A Files card click is trusted (React `FileTree.tsx`): the editor opens the path even when
    // the resolve fails.
    s.act(Action::Local(marionette_ui::shell::OPEN_FILE.into(), json!({ "path": path, "trusted": true })));
}

/// Starts a post whose reply has effects: [`finish`] runs them once the reply is back. The backend
/// ignores the number in the query.
fn post_op<S: ShellHost>(s: &mut S, path: &str, body: Value, mut op: Map<String, Value>) {
    let seq = s.shell().local(SEQ).and_then(Value::as_u64).unwrap_or(0) + 1;
    s.act(Action::Local(SEQ.into(), json!(seq)));
    let post = format!("{path}?op={seq}");
    op.insert("post".into(), json!(post));
    let mut ops = pending_ops(s.shell());
    ops.push(Value::Object(op));
    s.act(Action::Local(OPS.into(), Value::Array(ops)));
    s.act(Action::Post { path: post, body });
}

fn pending_ops(shell: &Shell) -> Vec<Value> {
    shell.local(OPS).and_then(Value::as_array).cloned().unwrap_or_default()
}

/// What a finished post does: a toast, a new selection, a file to open.
#[derive(Default)]
struct Outcome {
    notice: Option<String>,
    /// `Some(None)` clears the selection.
    select: Option<Option<String>>,
    open: Option<String>,
    /// React `notifyTreeMutated`: `notifyWorkspaceMutated(deleted || renamed.to)`.
    mutated: Option<Option<String>>,
    /// React `harness-file-deleted` or `harness-file-renamed`.
    file_op: Option<FileOp>,
}

/// The tail of `submitNamePrompt`, `handleDeleteConfirmed` and `handleReveal` for the post `op`,
/// once its reply is back: a toast for a failure, else the new selection.
fn outcome(shell: &Shell, op: &Value) -> Option<Outcome> {
    let post = op.get("post")?.as_str()?;
    if shell.is_posting(post) {
        return None;
    }
    let field = |k: &str| op.get(k).and_then(Value::as_str).unwrap_or("").to_owned();
    let kind = field("kind");
    let fallback = match kind.as_str() {
        "new-file" => "Could not create file",
        "new-folder" => "Could not create folder",
        "rename" => "Could not rename",
        "delete" => "Could not delete",
        _ => "Could not reveal path",
    };
    let mut out = Outcome::default();
    let v = match shell.posted(post)? {
        Err(e) => {
            out.notice = Some(error_message(e).unwrap_or(fallback).to_owned());
            return Some(out);
        }
        // `revealWorkspacePath` takes any 2xx reply as done.
        Ok(_) if kind == "reveal" => return Some(out),
        Ok(v) if v.get("ok").and_then(Value::as_bool) != Some(true) => {
            let e = v.get("error").and_then(Value::as_str).filter(|e| !e.is_empty()).unwrap_or(fallback);
            out.notice = Some(e.to_owned());
            return Some(out);
        }
        Ok(v) => v,
    };
    let selected = shell.local(SELECTED).and_then(Value::as_str);
    match kind.as_str() {
        "new-file" => {
            out.mutated = Some(None);
            out.select = Some(Some(field("rel")));
            out.open = Some(field("rel"));
        }
        "new-folder" => out.mutated = Some(None),
        "rename" => {
            let from = field("from");
            let to = v.get("to").and_then(Value::as_str).filter(|t| !t.is_empty()).map(str::to_owned).unwrap_or_else(|| field("rel"));
            out.mutated = Some(Some(to.clone()));
            out.file_op = Some(FileOp::Renamed { from: from.clone(), to: to.clone() });
            if selected == Some(from.as_str()) {
                out.select = Some(Some(to.clone()));
            }
            if op.get("dir").and_then(Value::as_bool) != Some(true) {
                out.select = Some(Some(to.clone()));
                out.open = Some(to);
            }
        }
        "delete" => {
            let gone = field("path");
            out.mutated = Some(Some(gone.clone()));
            out.file_op = Some(FileOp::Deleted(gone.clone()));
            if selected.is_some_and(|p| p == gone || p.starts_with(&format!("{gone}/"))) {
                out.select = Some(None);
            }
        }
        _ => {}
    }
    Some(out)
}

/// Runs the effects of each post whose reply is back. True when one ran.
fn finish<S: ShellHost>(s: &mut S) -> bool {
    let ops = pending_ops(s.shell());
    let (mut left, mut ran) = (Vec::new(), false);
    for op in ops {
        let Some(out) = outcome(s.shell(), &op) else {
            left.push(op);
            continue;
        };
        if let Some(post) = op.get("post").and_then(Value::as_str) {
            s.act(Action::ForgetPost(post.to_owned()));
        }
        apply(s, out);
        ran = true;
    }
    if ran {
        s.act(Action::Local(OPS.into(), Value::Array(left)));
    }
    ran
}

fn apply<S: ShellHost>(s: &mut S, out: Outcome) {
    if let Some(e) = out.notice {
        s.act(Action::Notice(e));
    }
    // React `notifyOwnMutation`: the mutation, then the delete or rename event.
    if let Some(m) = out.mutated {
        s.act(Action::Mutated(m));
    }
    if let Some(op) = out.file_op {
        s.act(Action::FileOp(op));
    }
    if let Some(sel) = out.select {
        s.act(Action::Local(SELECTED.into(), sel.map_or(Value::Null, Value::String)));
    }
    if let Some(p) = out.open {
        select_file(s, &p);
    }
}

/// The `err.message` that React shows for a failed request: the backend `error` field, which
/// the client puts after `HTTP <status>: `. A transport error has no such part: its whole text.
fn error_message(e: &str) -> Option<&str> {
    let msg = match e.find("HTTP ") {
        Some(i) => e[i..].split_once(": ").map_or(e, |(_, m)| m),
        None => e,
    };
    Some(msg.trim()).filter(|m| !m.is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::board::BoardOp;

    fn done(op: Value, reply: Value) -> Outcome {
        let mut shell = Shell::default();
        shell.posts.insert(op["post"].as_str().unwrap().to_owned(), Ok(reply));
        outcome(&shell, &op).unwrap()
    }

    /// A delete or a rename that worked sends the mutation and the file event; a failed one
    /// sends neither (React returns after the toast).
    #[test]
    fn file_ops_after_delete_and_rename() {
        let del = done(json!({"post": "/api/file/delete", "kind": "delete", "path": "src/a"}), json!({"ok": true}));
        assert_eq!(del.file_op, Some(FileOp::Deleted("src/a".into())));
        assert_eq!(del.mutated, Some(Some("src/a".into())));
        let ren = done(
            json!({"post": "/api/file/rename", "kind": "rename", "from": "src/a", "rel": "src/b", "dir": true}),
            json!({"ok": true, "to": "src/c"}),
        );
        assert_eq!(ren.file_op, Some(FileOp::Renamed { from: "src/a".into(), to: "src/c".into() }));
        assert_eq!(ren.mutated, Some(Some("src/c".into())));
        assert_eq!(ren.open, None);
        let bad = done(json!({"post": "/api/file/delete", "kind": "delete", "path": "x"}), json!({"ok": false}));
        assert!(bad.file_op.is_none() && bad.mutated.is_none());
        let dir = done(json!({"post": "/api/file/mkdir", "kind": "new-folder", "rel": "d"}), json!({"ok": true}));
        assert_eq!((dir.mutated, dir.file_op), (Some(None), None));
    }

    #[derive(Default)]
    struct Host {
        shell: Shell,
        refreshes: Vec<String>,
        sent: Vec<String>,
    }

    /// A host whose board shows the Files card.
    fn shown() -> Host {
        let mut h = Host::default();
        h.shell.board.apply(BoardOp::Open(TAB.into()));
        assert!(h.shell.board.shows(TAB));
        h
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
                Action::Refresh(p) => self.refreshes.push(p),
                Action::Post { path, .. } => self.sent.push(path),
                Action::ForgetPost(p) => {
                    self.shell.posts.remove(&p);
                }
                Action::FileOp(op) => self.shell.file_ops.push(op),
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            unreachable!()
        }
    }

    const REFUSED: &str = "GET /api/workspace/files: io: Connection refused (os error 61)";

    /// React `loadFiles({ attempt })`: 5 retries after 350 ms times the attempt, the
    /// starting-up text while the tree is empty, then the click-refresh text.
    #[test]
    fn transient_failures_retry_five_times_with_backoff() {
        let mut h = shown();
        let mut tx = Tx::default();
        let mut now = 10.0;
        h.shell.store_get(FILES.into(), Err(REFUSED.into()));
        for attempt in 1..=RETRIES {
            assert!(sync(&mut h, now, &mut tx));
            assert_eq!(retry_state(&h.shell, true, false), Retry::Waiting { painted: false });
            let due = now + RETRY_STEP_S * attempt as f64;
            // Before the due time nothing loads.
            sync(&mut h, due - 0.01, &mut tx);
            assert_eq!(h.refreshes.len() as u64, (attempt - 1) * 2);
            sync(&mut h, due, &mut tx);
            assert_eq!(h.refreshes.len() as u64, attempt * 2);
            now = due + 0.1;
            // The two replies of one retry come in separate polls.
            h.shell.store_get(CONFIG.into(), Err(REFUSED.into()));
            assert!(!sync(&mut h, now, &mut tx));
            h.shell.store_get(FILES.into(), Err(REFUSED.into()));
        }
        assert!(sync(&mut h, now, &mut tx));
        assert_eq!(retry_state(&h.shell, true, false), Retry::Exhausted);
        sync(&mut h, now + 10.0, &mut tx);
        assert_eq!(h.refreshes.len() as u64, RETRIES * 2);
        // A late config reply does not start a new chain.
        h.shell.store_get(CONFIG.into(), Err(REFUSED.into()));
        sync(&mut h, now + 20.0, &mut tx);
        assert_eq!(h.refreshes.len() as u64, RETRIES * 2);
        assert_eq!(retry_state(&h.shell, true, false), Retry::Exhausted);
        // A load that works ends the chain; the next failure starts at 1.
        h.shell.store_get(CONFIG.into(), Ok(json!({})));
        h.shell.store_get(FILES.into(), Ok(json!({"files": []})));
        assert!(sync(&mut h, now, &mut tx));
        assert!(h.shell.local(RETRY).is_none_or(Value::is_null));
        h.shell.store_get(FILES.into(), Err(REFUSED.into()));
        sync(&mut h, now, &mut tx);
        assert_eq!(h.shell.local(RETRY).unwrap()["attempt"], json!(1));
    }

    /// A failure that is not transient shows its own text and plans no retry.
    #[test]
    fn other_failures_do_not_retry() {
        let mut h = shown();
        let mut tx = Tx::default();
        h.shell.store_get(FILES.into(), Err("/api/workspace/files: HTTP 500: disk".into()));
        assert!(!sync(&mut h, 1.0, &mut tx));
        assert_eq!(retry_state(&h.shell, false, false), Retry::None);
        // Without a planned retry a transient failure gives the click-refresh text.
        assert_eq!(retry_state(&h.shell, true, true), Retry::Exhausted);
    }

    #[test]
    fn cap_messages() {
        assert_eq!(cap_message(Some(5481.0), Some(2000.0), Some(1312.0), Some(1000.0)), "Showing 2,000 of 5,481 files. Showing 1,000 of 1,312 folders");
        assert_eq!(cap_message(None, None, Some(1312.0), Some(1000.0)), "Showing 1,000 of 1,312 folders");
        assert_eq!(cap_message(None, Some(2000.0), None, None), "File listing capped at 2,000 files");
        assert_eq!(cap_message(None, None, None, None), "File listing is capped for large workspaces");
    }

    /// Two operations each run their effects, in any reply order, while the card is closed.
    #[test]
    fn each_operation_ends_with_the_card_closed() {
        let mut h = Host::default();
        h.shell.board.open = false;
        for path in ["a.rs", "b.rs"] {
            let op = Map::from_iter([("kind".to_owned(), json!("delete")), ("path".to_owned(), json!(path))]);
            post_op(&mut h, DELETE, json!({ "path": path }), op);
        }
        let mut tx = Tx::default();
        assert!(!sync(&mut h, 1.0, &mut tx));
        for (sent, path) in [(1, "b.rs"), (0, "a.rs")] {
            h.shell.posts.insert(h.sent[sent].clone(), Ok(json!({ "ok": true })));
            assert!(sync(&mut h, 1.0, &mut tx));
            assert!(!sync(&mut h, 1.0, &mut tx));
            assert_eq!(h.shell.file_ops.pop(), Some(FileOp::Deleted(path.into())));
            assert!(h.shell.file_ops.is_empty());
        }
    }

    /// The tree of the old project does not draw under the new name, also when the read fails.
    #[test]
    fn a_new_project_drops_the_old_tree() {
        let mut h = shown();
        let mut tx = Tx::default();
        let list = |h: &mut Host, reply| h.shell.store_get(FILES.into(), reply);
        h.shell.store_get(CONFIG.into(), Ok(json!({ "repo": "/Users/dev/a" })));
        list(&mut h, Ok(json!({ "files": ["src/a.rs"] })));
        sync(&mut h, 1.0, &mut tx);
        assert!(!held(&h.shell));
        toggle(&mut h, "src");
        h.shell.store_get(CONFIG.into(), Ok(json!({ "repo": "/Users/dev/b" })));
        assert!(held(&h.shell));
        assert!(sync(&mut h, 1.0, &mut tx));
        assert!(held(&h.shell));
        assert_eq!(h.refreshes, [FILES]);
        assert!(h.shell.local(EXPANDED).is_none_or(Value::is_null));
        list(&mut h, Err("/api/workspace/files: HTTP 500: disk".into()));
        sync(&mut h, 1.0, &mut tx);
        assert!(held(&h.shell));
        list(&mut h, Ok(json!({ "files": ["b.rs"] })));
        assert!(sync(&mut h, 1.0, &mut tx));
        assert!(!held(&h.shell));
        // A later read that fails keeps the tree of this project.
        list(&mut h, Err("/api/workspace/files: HTTP 500: disk".into()));
        sync(&mut h, 1.0, &mut tx);
        assert!(!held(&h.shell));
    }
}
