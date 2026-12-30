//! The Git card (React `components/SourceControl.tsx`), with the desktop git bridge on.
//!
//! The card shows the branches, the staged and the unstaged files, the commit box and the diff
//! of the selected file. The reads go to the backend routes `/api/git/status`, `/api/git/branches`
//! and `/api/git/diff`. Each write (stage, unstage, commit, a hunk) is a post to
//! `/bridge/git/<call>`, which the desktop app runs with git, as the Electron preload bridge does.
//!
//! React keeps the selection, the busy flags and the errors in component state. Here the view
//! reads them from `shell.local` (what the user clicked) and from the replies of the posts
//! (`Shell::posted`, `Shell::is_posting`), so a reply changes the view without a new action.

use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Anim, Color, Curve, Easing, El, Icon, TextEdit, TextStyle, col, el, icon, row, text};
use serde_json::{Value, json};

mod data;
mod scroll;

use data::{Changed, Hunk, Parsed};

/// The board tab of this panel.
pub const TAB: &str = "git";

/// The read routes. `repo=.` is the open workspace (`git_workspace.resolve_open_repo`): the
/// `repo` of `/api/config` that React sends. `s={session}` (the backend ignores it) gives each
/// session its own key, so a late read of the repo before a switch cannot replace the lists of
/// the new repo (React `gitRefreshCoordinator.ts` drops a reply whose epoch is not current).
const STATUS: &str = "/api/git/status?repo=.&s={session}";
const BRANCHES: &str = "/api/git/branches?repo=.&s={session}";
/// The open workspace: its `repo` is the folder of each git write. React reads `repo` from
/// `/api/config`; the workspace route has the same folder, it is the root that the bridge
/// allows, and it answers in about 16 ms where the config route takes about 170 ms. Each
/// selection reads the `WANTS` again, and a slow read holds back the post after it.
const WORKSPACE: &str = "/api/workspace";

/// The backend paths that this panel reads.
pub const WANTS: &[&str] = &[WORKSPACE, STATUS, BRANCHES];
/// React reads the status again on each workspace change (tool edits during a turn, at most
/// every 500 ms) and on each config change. The app has no such events, so the card reads it
/// every 2 s while a turn runs.
pub const POLL_MS: u64 = 2000;
/// React does not poll while no turn runs.
pub const IDLE_POLL_MS: u64 = 0;

/// The git bridge calls (`marionette_client::GIT_BRIDGE` + the Electron name).
const STAGE_FILE: &str = "/bridge/git/stageFile";
const UNSTAGE_FILE: &str = "/bridge/git/unstageFile";
const STAGE_ALL: &str = "/bridge/git/stageAll";
const UNSTAGE_ALL: &str = "/bridge/git/unstageAll";
const COMMIT: &str = "/bridge/git/commit";
const APPLY_HUNK: &str = "/bridge/git/applyHunk";

// `shell.local` keys.

/// The number of the last selection.
const SEQ: &str = "git.seq";
/// The selected file: `{"file", "staged", "seq", "then": {"post", "staged"}}`. `then` is the
/// list that React selects after the post `post` works (a stage or unstage of the selection).
/// `seq` is in the path of the diff read, so each selection reads again and shows no older diff.
const SEL: &str = "git.sel";
/// The last stage or unstage: `{"post"}`. Its failure is the error line (React `error`).
const OP: &str = "git.op";
/// The last commit: `{}`, and `{"done"}` (the time of the reply) while "Committed successfully"
/// shows. Null after that, or when the commit failed.
const COMMIT_SENT: &str = "git.commit_sent";
/// The last hunk post: `{"diff"}`. Its failure replaces the diff (React `diffError`).
const HUNK_SENT: &str = "git.hunk_sent";
/// The diff path that shows every line (React `showFullDiff`).
const FULL: &str = "git.full";
/// The commit message field.
const MESSAGE: &str = "git.message";
/// True while the commit message field has focus.
const FOCUS: &str = "git.focus";
/// The file row that the last click focused, `"<s|u>:<path>"`. Its stage or unstage button
/// stays visible (React `group-focus-within:opacity-100`) until another control takes focus.
const FOCUS_ROW: &str = "git.focus_row";
/// The number of the last refresh press (see `reload`).
const RELOAD: &str = "git.reload";
/// The status read path whose error a write cleared (React `setError(null)`).
const HIDE_ERROR: &str = "git.hide_error";
/// The `repo` of `/api/workspace` that the local state above belongs to.
const REPO: &str = "git.repo";

/// React clears "Committed successfully" after 4 s.
const COMMITTED_FOR_S: f64 = 4.0;

// Sizes. Tailwind spacing is rem (`tokens::rem`); the `text-ui-*` sizes and the `max-h-[..]`
// values are px.

/// `max-h-[80px]` of the branch box.
const BRANCHES_MAX_H: f32 = 80.0;
/// `max-h-[160px]` of a file list.
const LIST_MAX_H: f32 = 160.0;
/// `min-h-[120px]` of the two lists.
const LISTS_MIN_H: f32 = 120.0;
/// `rows={2}` of the commit message.
const MESSAGE_ROWS: f32 = 2.0;
/// `border-l-2` of an added or a removed line.
const LINE_BAR: f32 = 2.0;
/// Rune draws `tokens::MONO` wider for each character than Chrome draws `ui-monospace`:
/// about 0.15 px at 9 and 10 px (the fix of the Review panel), and 0.175 px at 11 px (measured
/// on the binary diff comparison: a 66-character line was 2 px longer with 0.15).
fn mono_width_fix(size: f32) -> f32 {
    if size >= 11.0 { -0.175 } else { -0.15 }
}

// Lucide icons, the SVG body copied from `lucide-react`. Stroke width 2 on a 24 view box.

static GIT_BRANCH: Icon = Icon {
    name: "lucide-git-branch",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 6a9 9 0 0 0-9 9V3"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/></g>"#,
};
static FILE_CODE: Icon = Icon {
    name: "lucide-file-code",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 12.5 8 15l2 2.5"/><path d="m14 12.5 2 2.5-2 2.5"/></g>"#,
};
static REFRESH: Icon = Icon {
    name: "lucide-refresh-cw",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></g>"#,
};
static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};
static PLUS: Icon = Icon {
    name: "lucide-plus",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M12 5v14"/></g>"#,
};
static MINUS: Icon = Icon {
    name: "lucide-minus",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/></g>"#,
};

// Type.

/// The body letter spacing, 0.0040625 rem, that every text inherits.
fn trk() -> f32 {
    rem(0.0040625)
}
/// `text-ui-<n>`: `n` px on a 1.5 line.
fn ui(size: f32, weight: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * 1.5).tracking(trk())
}
/// `text-ui-<n> uppercase tracking-wider` (0.05 em).
fn caps(size: f32, weight: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * 1.5).tracking(size * 0.05)
}
/// `text-ui-<n> font-mono`.
fn mono(size: f32, weight: f32) -> TextStyle {
    tokens::mono(size, weight).lh(size * 1.5).tracking(trk() + mono_width_fix(size))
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

/// What the view reads from the shell once.
struct Model {
    staged: Vec<Changed>,
    unstaged: Vec<Changed>,
    branches: Vec<(String, bool)>,
    /// The first status and branch reads have not come back (React `loading`).
    loading: bool,
    /// The error line above the branches (React `error`).
    error: Option<String>,
    sel: Option<Sel>,
}

#[derive(Clone, Debug, PartialEq)]
struct Sel {
    file: String,
    staged: bool,
    seq: i64,
}

impl Sel {
    fn path(&self) -> String {
        numbered(&self.file, self.staged, self.seq)
    }
}

/// The diff read of selection `seq`. The backend ignores the extra query.
fn numbered(file: &str, staged: bool, seq: i64) -> String {
    format!("{}&n={seq}", data::diff_path(file, staged))
}

/// The panel body. It fills the card below the card header.
pub fn view<S: ShellHost>(s: &S) -> El {
    let m = model(s);
    // An empty element that clears the state of the old repo when the card shows a new one.
    let repo_key = s.shell().get(WORKSPACE).and_then(|w| w["repo"].as_str()).unwrap_or_default().to_owned();
    col()
        .key("git-panel")
        .child(el().key(format!("git-repo-{repo_key}")).on_mount(|s: &mut S, _tx: &mut rune::Tx| {
            follow_repo(s);
        }))
        .w_full()
        .h_full()
        .min_h(0.0)
        .child(top::<S>(&m))
        .child(middle::<S>(s, &m))
        .child(commit_box::<S>(s, &m))
        .child(diff_pane::<S>(s, &m))
}

/// Runs in each poll of the app: clears the state of the old repo after a repo change, and does
/// one time what React does when the reply of a write arrives. True when the view must draw again.
pub fn sync<S: ShellHost>(s: &mut S, now: f64, tx: &mut rune::Tx) -> bool {
    let mut changed = follow_repo(s);
    changed |= commit_reply(s, now, tx);
    changed |= move_reply(s);
    changed |= hunk_reply(s);
    changed
}

/// The reply of a commit (React `handleCommit`). A commit that worked empties the message, closes
/// the diff and shows "Committed successfully" for 4 s.
fn commit_reply<S: ShellHost>(s: &mut S, now: f64, tx: &mut rune::Tx) -> bool {
    let Some(sent) = s.shell().local(COMMIT_SENT).filter(|v| v.is_object()) else { return false };
    if let Some(done) = sent["done"].as_f64() {
        let due = done + COMMITTED_FOR_S;
        if now < due {
            tx.wake_at(due);
            return false;
        }
        s.act(Action::Local(COMMIT_SENT.into(), Value::Null));
        return true;
    }
    if s.shell().is_posting(COMMIT) || s.shell().posted(COMMIT).is_none() {
        return false;
    }
    if !post_ok(s, COMMIT) {
        s.act(Action::Local(COMMIT_SENT.into(), Value::Null));
        return true;
    }
    s.act(Action::Local(COMMIT_SENT.into(), json!({"done": now})));
    tx.wake_at(now + COMMITTED_FOR_S);
    *s.field_mut(MESSAGE) = TextEdit::default();
    s.act(Action::Local(SEL.into(), Value::Null));
    set_wants(s, Vec::new());
    true
}

/// The reply of a stage or an unstage that moves the selection: React calls `handleFileClick` in
/// the other list when the write worked.
fn move_reply<S: ShellHost>(s: &mut S) -> bool {
    let Some(sel) = s.shell().local(SEL).filter(|v| v["then"].is_object()).cloned() else { return false };
    let post = sel["then"]["post"].as_str().unwrap_or_default();
    if s.shell().is_posting(post) || s.shell().posted(post).is_none() {
        return false;
    }
    if post_ok(s, post) {
        select(s, sel["file"].as_str().unwrap_or_default(), sel["then"]["staged"] == true);
    } else {
        let mut kept = sel;
        kept["then"] = Value::Null;
        s.act(Action::Local(SEL.into(), kept));
    }
    true
}

/// The reply of a hunk: React `handleApplyHunk` reads the diff again when the hunk worked.
fn hunk_reply<S: ShellHost>(s: &mut S) -> bool {
    let Some(diff) = s.shell().local(HUNK_SENT).and_then(|h| h["diff"].as_str()).map(str::to_owned) else { return false };
    if s.shell().is_posting(APPLY_HUNK) || !post_ok(s, APPLY_HUNK) {
        return false;
    }
    s.act(Action::Local(HUNK_SENT.into(), Value::Null));
    // `select` forgets the reply that ends the hold of the status error (see `clear_error`).
    if s.shell().local(HIDE_ERROR).is_some_and(|h| h["post"] == APPLY_HUNK) {
        s.act(Action::Local(HIDE_ERROR.into(), Value::Null));
    }
    if let Some(sel) = selection(s).filter(|x| x.path() == diff) {
        select(s, &sel.file, sel.staged);
    }
    true
}

/// React `activate` in `SourceControl.tsx`: a new repo path calls `resetRepoLocalChrome`. The
/// selection, the diff, the commit message, the errors and the status line of the old repo go
/// away. The same repo keeps them. True when it cleared the state.
fn follow_repo<S: ShellHost>(s: &mut S) -> bool {
    let Some(now) = s.shell().get(WORKSPACE).and_then(|w| w["repo"].as_str()).map(str::to_owned) else { return false };
    let before = s.shell().local(REPO).and_then(Value::as_str).map(str::to_owned);
    if before.as_deref() == Some(now.as_str()) {
        return false;
    }
    s.act(Action::Local(REPO.into(), json!(now)));
    if before.is_none() {
        return false;
    }
    reset_repo_chrome(s);
    true
}

/// React `resetRepoLocalChrome`.
fn reset_repo_chrome<S: ShellHost>(s: &mut S) {
    if let Some(post) = s.shell().local(OP).and_then(|v| v["post"].as_str()).map(str::to_owned) {
        s.act(Action::ForgetPost(post));
    }
    for post in [COMMIT, APPLY_HUNK] {
        s.act(Action::ForgetPost(post.into()));
    }
    for key in [SEL, OP, COMMIT_SENT, HUNK_SENT, FULL, HIDE_ERROR, FOCUS_ROW] {
        if s.shell().local(key).is_some_and(|v| !v.is_null()) {
            s.act(Action::Local(key.into(), Value::Null));
        }
    }
    if s.field(MESSAGE).is_some_and(|f| !f.text.is_empty()) {
        *s.field_mut(MESSAGE) = TextEdit::default();
    }
    if !diff_wants(s).is_empty() {
        set_wants(s, Vec::new());
    }
}

/// The number of the last press on the refresh button. Each press reads the status and the
/// branches at a new path (`&r=<n>`; the backend ignores the extra query), so the view knows that
/// a read is in flight: the new path has no reply yet (React `loading` during each refresh).
fn reload<S: ShellHost>(s: &S) -> i64 {
    s.shell().local(RELOAD).and_then(Value::as_i64).unwrap_or(0)
}

/// The read path of `base` for refresh `n`.
fn read_path(base: &str, n: i64) -> String {
    if n > 0 { format!("{base}&r={n}") } else { base.to_owned() }
}

/// The newest read of `base` that has a reply (the path, its value or its error), and whether
/// the read of the last refresh is still in flight.
fn read<'a, S: ShellHost>(s: &'a S, base: &str) -> (Option<(String, Option<&'a Value>, Option<&'a str>)>, bool) {
    let sh = s.shell();
    let n = reload(s);
    let pending = {
        let p = read_path(base, n);
        sh.get(&p).is_none() && sh.get_error(&p).is_none()
    };
    let mut tries = vec![n];
    if n > 1 {
        tries.push(n - 1);
    }
    if n > 0 {
        tries.push(0);
    }
    let hit = tries.into_iter().map(|k| read_path(base, k)).find_map(|p| {
        let (v, e) = (sh.get(&p), sh.get_error(&p));
        (v.is_some() || e.is_some()).then_some((p, v, e))
    });
    (hit, pending)
}

/// Puts the reads of the last refresh and the diff paths `diffs` in the extra wants of the card.
fn set_wants<S: ShellHost>(s: &mut S, diffs: Vec<String>) {
    let n = reload(s);
    let mut paths = Vec::new();
    if n > 0 {
        paths.push(read_path(STATUS, n));
        paths.push(read_path(BRANCHES, n));
    }
    paths.extend(diffs);
    s.act(Action::Local(marionette_ui::shell::wants_key(TAB), json!(paths)));
}

/// The diff paths in the extra wants of the card.
fn diff_wants<S: ShellHost>(s: &S) -> Vec<String> {
    s.shell()
        .local(&marionette_ui::shell::wants_key(TAB))
        .and_then(Value::as_array)
        .map(|ps| ps.iter().filter_map(Value::as_str).filter(|p| p.starts_with("/api/git/diff")).map(str::to_owned).collect())
        .unwrap_or_default()
}

/// React `setError(null)` at the start of a write to `post`: the stage or unstage error and the
/// status error that the view shows now go away. The status error stays hidden while the write
/// runs or after it fails. When the write works, React reads the status again
/// (`loadGitStatus`). Here the app fetches the `WANTS` again, and the view shows the status
/// error of that read.
fn clear_error<S: ShellHost>(s: &mut S, post: &str) {
    if let Some(post) = s.shell().local(OP).and_then(|v| v["post"].as_str()).map(str::to_owned) {
        s.act(Action::ForgetPost(post));
    }
    s.act(Action::Local(OP.into(), Value::Null));
    let shown = read(s, STATUS).0.map(|(p, _, _)| p);
    s.act(Action::Local(HIDE_ERROR.into(), json!({"path": shown, "post": post})));
}

fn model<S: ShellHost>(s: &S) -> Model {
    let sh = s.shell();
    let (status_read, status_pending) = read(s, STATUS);
    let (branch_read, branch_pending) = read(s, BRANCHES);
    // The status error that a write hid, until that write works (see `clear_error`).
    let hidden = sh
        .local(HIDE_ERROR)
        .filter(|h| h["post"].as_str().is_some_and(|post| !post_ok(s, post)))
        .and_then(|h| h["path"].as_str());
    let status_error = match &status_read {
        Some((p, _, _)) if Some(p.as_str()) == hidden => None,
        Some((_, Some(v), None)) if v["ok"] != true => Some(v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("Failed to load git status").to_owned()),
        Some((_, _, Some(e))) => Some(data::error_message(e)),
        _ => None,
    };
    let status = status_read.as_ref().and_then(|r| r.1);
    let files: Vec<(String, String)> = status
        .filter(|v| v["ok"] == true)
        .and_then(|v| v["files"].as_array())
        .map(|fs| fs.iter().map(|f| (str_of(&f["status"]), str_of(&f["path"]))).collect())
        .unwrap_or_default();
    let (staged, unstaged) = data::split(&files);
    let branches = branch_read
        .and_then(|r| r.1)
        .filter(|v| v["ok"] == true)
        .and_then(|v| v["branches"].as_array())
        .map(|bs| bs.iter().map(|b| (str_of(&b["name"]), b["active"] == true)).collect())
        .unwrap_or_default();
    let loading = status_pending || branch_pending;
    Model { staged, unstaged, branches, loading, error: op_error(s).or(status_error), sel: selection(s) }
}

fn str_of(v: &Value) -> String {
    v.as_str().unwrap_or_default().to_owned()
}

/// Did the post to `path` come back with `ok: true`?
fn post_ok<S: ShellHost>(s: &S, path: &str) -> bool {
    matches!(s.shell().posted(path), Some(Ok(v)) if v["ok"] == true)
}

/// The error of a post to `path` that failed: the bridge `error`, else `fallback`.
fn post_error<S: ShellHost>(s: &S, path: &str, fallback: &str) -> Option<String> {
    match s.shell().posted(path)? {
        Ok(v) if v["ok"] == true => None,
        Ok(v) => Some(v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or(fallback).to_owned()),
        Err(e) => Some(Some(data::error_message(e)).filter(|e| !e.is_empty()).unwrap_or_else(|| fallback.to_owned())),
    }
}

/// The error of the last stage or unstage (React `setError(res.error || "Failed to ...")`).
fn op_error<S: ShellHost>(s: &S) -> Option<String> {
    let post = s.shell().local(OP)?["post"].as_str()?.to_owned();
    let fallback = match post.as_str() {
        STAGE_FILE => "Failed to stage file",
        UNSTAGE_FILE => "Failed to unstage file",
        STAGE_ALL => "Failed to stage all files",
        UNSTAGE_ALL => "Failed to unstage all files",
        _ => return None,
    };
    post_error(s, &post, fallback)
}

/// The selected file and its list.
fn selection<S: ShellHost>(s: &S) -> Option<Sel> {
    let sel = s.shell().local(SEL).filter(|v| v.is_object())?;
    Some(Sel { file: sel["file"].as_str()?.to_owned(), staged: sel["staged"] == true, seq: sel["seq"].as_i64().unwrap_or(0) })
}

/// The focus key of a file row.
fn row_key(staged: bool, path: &str) -> String {
    format!("{}:{path}", if staged { "s" } else { "u" })
}

/// Another control took focus from the file rows.
fn blur_row<S: ShellHost>(s: &mut S) {
    if s.shell().local(FOCUS_ROW).is_some_and(|v| !v.is_null()) {
        s.act(Action::Local(FOCUS_ROW.into(), Value::Null));
    }
}

/// The next selection number.
fn next_seq<S: ShellHost>(s: &mut S) -> i64 {
    let n = s.shell().local(SEQ).and_then(Value::as_i64).unwrap_or(0) + 1;
    s.act(Action::Local(SEQ.into(), json!(n)));
    n
}

/// The repo folder of a write (React `cfg.repo || "."`).
fn repo<S: ShellHost>(s: &S) -> String {
    s.shell().get(WORKSPACE).and_then(|c| c["repo"].as_str()).filter(|r| !r.is_empty()).unwrap_or(".").to_owned()
}

/// Selects `file` in the list `staged` and fetches its diff (React `handleFileClick`).
fn select<S: ShellHost>(s: &mut S, file: &str, staged: bool) {
    let seq = next_seq(s);
    let path = numbered(file, staged, seq);
    s.act(Action::ForgetPost(APPLY_HUNK.into()));
    s.act(Action::Local(SEL.into(), json!({"file": file, "staged": staged, "seq": seq})));
    set_wants(s, vec![path.clone()]);
    s.act(Action::Refresh(path));
}

/// Posts a stage or an unstage. A post that works reads the status again (the app fetches the
/// `WANTS` after it); React then opens the selection in the list that the file moved to.
///
/// `moves` is the selection to move: React opens it in list `after` when the post works.
fn write<S: ShellHost>(s: &mut S, post: &'static str, body: Value, moves: Option<Sel>, after: bool) {
    clear_error(s, post);
    s.act(Action::ForgetPost(post.into()));
    s.act(Action::Local(OP.into(), json!({"post": post})));
    if let Some(x) = moves {
        s.act(Action::Local(SEL.into(), json!({"file": x.file, "staged": x.staged, "seq": x.seq, "then": {"post": post, "staged": after}})));
    }
    s.act(Action::Post { path: post.into(), body });
}

// The header row: "Git Status" and the refresh button.

fn top<S: ShellHost>(m: &Model) -> El {
    let mut glyph = icon(&REFRESH, 11.0).key("icon").color(colors().muted);
    let mut button = el().key("git-refresh").role("button").label("Refresh Git status").shrink_by(0.0);
    if m.loading {
        glyph = glyph.looping(rune::LoopSpec::rotation(1.0));
        button = button.opacity(0.5).disabled(true);
    } else {
        glyph = glyph.group_color(colors().txt);
        button = button.cursor(rune::Cursor::Pointer).hover_group_pointer().hover_motion(fade(), fade()).on_press(|s: &mut S| {
            blur_row(s);
            // React `loadGitStatus(context, true)`: the status run clears the error line and
            // sets `loading` until both reads come back. The new read paths go in the wants,
            // which the app fetches at once.
            if let Some(post) = s.shell().local(OP).and_then(|v| v["post"].as_str()).map(str::to_owned) {
                s.act(Action::ForgetPost(post));
            }
            s.act(Action::Local(HIDE_ERROR.into(), Value::Null));
            let n = reload(s) + 1;
            s.act(Action::Local(RELOAD.into(), json!(n)));
            let diffs = diff_wants(s);
            set_wants(s, diffs);
        });
    }
    row()
        .key("git-top")
        .w_full()
        .shrink_by(0.0)
        .center_y()
        .justify_between()
        .px(rem(0.75))
        .pt(rem(0.5))
        .child(text("GIT STATUS").key("git-title").font(caps(10.0, 400.0)).color(colors().muted))
        .child(button.child(glyph))
}

// The middle: the error line, the branches and the two file lists.

fn middle<S: ShellHost>(s: &S, m: &Model) -> El {
    // `flex-1 overflow-y-auto px-3 py-2 flex flex-col gap-3`: the lists fill what is left, down
    // to their `min-h-[120px]`; below that the whole middle scrolls.
    let view = col()
        .px(rem(0.75))
        .py(rem(0.5))
        .gap(rem(0.75))
        .children(m.error.as_deref().map(|e| text(data::one_line(e)).key("git-error").font(ui(11.0, 400.0)).color(colors().risk).wrap().w_full().shrink_by(0.0)))
        .child(branches::<S>(m))
        .child(lists::<S>(s, m));
    col().key("git-middle").w_full().grow(1.0).shrink().min_h(0.0).child(scroll::view_scroller::<S>("git-middle-scroll", view, None))
}

/// A section caption: `text-ui-9 uppercase tracking-wider text-muted font-semibold`.
fn caption(key: &str, words: &str) -> El {
    text(words.to_uppercase()).key(key.to_owned()).font(caps(9.0, 600.0)).color(colors().muted)
}

fn branches<S: ShellHost>(m: &Model) -> El {
    let chips: Vec<El> = if m.branches.is_empty() {
        if m.loading {
            Vec::new()
        } else {
            vec![text("No branches found").key("git-no-branches").font(ui(10.0, 400.0).italic()).color(colors().muted)]
        }
    } else {
        m.branches.iter().map(|(name, active)| chip(name, *active)).collect()
    };
    let list = col().key("git-chips").w_full().padding(rem(0.375)).child(row().key("git-chip-row").w_full().flex_wrap().gap(rem(0.25)).children(chips));
    col()
        .key("git-branches")
        .w_full()
        .shrink_by(0.0)
        .child(caption("git-branches-caption", "Branches").mb(rem(0.375)))
        .child(
            col()
                .key("git-branch-box")
                .w_full()
                .max_h(BRANCHES_MAX_H)
                .radius(radius())
                .clip_rounded(radius())
                .fill(colors().panel2.alpha(0.5))
                .border(1.0, colors().edge.alpha(0.3))
                .border_layout()
                .child(scroll::scroller::<S>("git-branch-scroll", list, Some(BRANCHES_MAX_H - 2.0))),
        )
}

/// One branch: `GitBranch` and the name; the active one is accent and semibold.
fn chip(name: &str, active: bool) -> El {
    let c = colors();
    let ink = if active { c.accent } else { c.muted };
    let mut glyph = icon(&GIT_BRANCH, 10.0).key("icon").color(ink);
    let mut words = text(name.to_owned()).key("name").font(ui(10.0, if active { 600.0 } else { 400.0 })).color(ink);
    if !active {
        // `hover:text-txt`: the icon and the name follow the chip.
        glyph = glyph.group_color(c.txt);
        words = words.group_color(c.txt);
    }
    let e = row()
        .key(format!("branch-{name}"))
        .center_y()
        .gap(rem(0.25))
        .px(rem(0.375))
        .py(rem(0.125))
        .radius(radius())
        .border(1.0, if active { c.accent.alpha(0.4) } else { c.edge })
        .border_layout()
        .child(glyph)
        .child(words);
    if active { e.fill(c.accent.alpha(0.05)) } else { e.hover_group_pointer().hover_motion(fade(), fade()) }
}

/// The staged and the unstaged groups: `flex-1 min-h-[120px] overflow-y-auto gap-4 pr-1`.
fn lists<S: ShellHost>(s: &S, m: &Model) -> El {
    let busy = s.shell().is_posting(STAGE_ALL) || s.shell().is_posting(UNSTAGE_ALL);
    let focus = s.shell().local(FOCUS_ROW).and_then(Value::as_str);
    let body = col()
        .key("git-groups")
        .w_full()
        .pr(rem(0.25))
        .gap(rem(1.0))
        .child(group::<S>(m, true, busy, focus))
        .child(group::<S>(m, false, busy, focus));
    scroll::scroller::<S>("git-lists", body, None).min_h(LISTS_MIN_H)
}

fn group<S: ShellHost>(m: &Model, staged: bool, busy: bool, focus: Option<&str>) -> El {
    let files = if staged { &m.staged } else { &m.unstaged };
    let (name, all, empty) = if staged { ("Staged", "Unstage all", "No staged changes") } else { ("Changes", "Stage all", "No unstaged changes") };
    let mut head = row()
        .key("head")
        .w_full()
        .center_y()
        .justify_between()
        .mb(rem(0.375))
        .child(caption("caption", &format!("{name} ({})", files.len())));
    // A reset of everything also drops the conflict stages.
    let conflict = staged && m.unstaged.iter().any(|f| f.status == "U");
    if !files.is_empty() && !conflict {
        head = head.child(bulk::<S>(all, staged, busy));
    }
    let rows: Vec<El> = if files.is_empty() {
        vec![
            el().key("empty")
                .w_full()
                .padding(rem(0.5))
                .center()
                .child(text(empty).key("text").font(ui(10.0, 400.0).italic()).color(colors().muted)),
        ]
    } else {
        let sel = m.sel.as_ref().filter(|x| x.staged == staged).map(|x| x.file.as_str());
        files.iter().enumerate().map(|(i, f)| file_row::<S>(i, f, staged, sel == Some(f.path.as_str()), focus == Some(row_key(staged, &f.path).as_str()))).collect()
    };
    let key = if staged { "git-staged" } else { "git-unstaged" };
    col().key(key).w_full().child(head).child(
        col()
            .key("list")
            .w_full()
            .max_h(LIST_MAX_H)
            .radius(radius())
            .clip_rounded(radius())
            .fill(colors().panel2.alpha(0.3))
            .border(1.0, colors().edge.alpha(0.3))
            .border_layout()
            .child(scroll::scroller::<S>(&format!("{key}-scroll"), col().key("rows").w_full().children(rows), Some(LIST_MAX_H - 2.0))),
    )
}

/// "Unstage all" or "Stage all". One bulk call runs at a time (React `bulkBusy`).
fn bulk<S: ShellHost>(label: &'static str, staged: bool, busy: bool) -> El {
    let b = el()
        .key("bulk")
        .role("button")
        .label(label)
        .child(text(label.to_uppercase()).key("label").font(caps(9.0, 500.0)).color(colors().muted).group_color(colors().accent));
    if busy {
        return b.opacity(0.4).disabled(true);
    }
    b.cursor(rune::Cursor::Pointer).hover_group_pointer().hover_motion(fade(), fade()).on_press(move |s: &mut S| {
            blur_row(s);
        let post = if staged { UNSTAGE_ALL } else { STAGE_ALL };
        let body = json!({"repo": repo(s)});
        // React reopens the selected file in the list it moved to.
        let moves = selection(s);
        write(s, post, body, moves, !staged);
    })
}

/// One file row: `FileCode`, the path, the stage or unstage button (shown on hover) and the
/// status badge. The selected row is accent on `panel2/80`.
fn file_row<S: ShellHost>(i: usize, f: &Changed, staged: bool, selected: bool, focused: bool) -> El {
    let c = colors();
    let path = f.path.clone();
    let click = f.path.clone();
    let (glyph, tint, title) = if staged { (&MINUS, c.risk, "Unstage file") } else { (&PLUS, c.good, "Stage file") };
    let button = el()
        .key("toggle")
        .role("button")
        .label(title)
        .cursor(rune::Cursor::Pointer)
        .padding(rem(0.125))
        .radius(radius())
        .border(1.0, c.edge.alpha(0.3))
        .border_layout()
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .child(icon(glyph, 10.0).key("icon").color(c.muted).group_color(tint))
        .on_press(move |s: &mut S| {
            s.act(Action::Local(FOCUS_ROW.into(), json!(row_key(staged, &path))));
            let post = if staged { UNSTAGE_FILE } else { STAGE_FILE };
            let body = json!({"repo": repo(s), "file": path});
            let moves = selection(s).filter(|x| x.file == path);
            write(s, post, body, moves, !staged);
        });
    // `opacity-0 group-hover:opacity-100`: the wrapper follows the row, the button its own hover.
    let reveal = el().key("reveal").child(button);
    let reveal = if focused { reveal } else { reveal.group_opacity(0.0, 1.0).hover_motion(fade(), fade()) };
    let mut r = row()
        .key(format!("file-{i}"))
        .w_full()
        .center_y()
        .justify_between()
        .padding(rem(0.5))
        .cursor(rune::Cursor::Pointer)
        .hover_fill(c.panel2.alpha(0.6))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .child(
            row()
                .key("name")
                .grow(1.0)
                .shrink()
                .min_w(0.0)
                .center_y()
                .gap(rem(0.5))
                .child(icon(&FILE_CODE, 12.0).key("icon").color(c.muted).shrink_by(0.0))
                .child(text(f.path.clone()).key("path").font(ui(11.0, 400.0)).color(if selected { c.accent } else { c.txt }).nowrap().truncate()),
        )
        .child(row().key("side").shrink_by(0.0).center_y().gap(rem(0.375)).child(reveal).child(badge(&f.status)))
        .on_press(move |s: &mut S| {
            s.act(Action::Local(FOCUS_ROW.into(), json!(row_key(staged, &click))));
            select(s, &click, staged);
        });
    if selected {
        r = r.fill(c.panel2.alpha(0.8));
    }
    if i > 0 {
        r = r.border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.2)).border_layout();
    }
    r
}

/// The status badge: warn for `M`, good for `A`, risk for `D`, muted on `panel2` else.
fn badge(status: &str) -> El {
    let c = colors();
    let (ink, edge, fill) = match status.trim() {
        "M" => (c.warn, c.warn.alpha(0.3), c.warn.alpha(0.05)),
        "A" => (c.good, c.good.alpha(0.3), c.good.alpha(0.05)),
        "D" => (c.risk, c.risk.alpha(0.3), c.risk.alpha(0.05)),
        _ => (c.muted, c.edge, c.panel2),
    };
    text(status.to_uppercase())
        .key("badge")
        .font(mono(9.0, 600.0))
        .color(ink)
        .fill(fill)
        .border(1.0, edge)
        .border_layout()
        .radius(radius())
        .px(rem(0.25))
        .shrink_by(0.0)
}

// The commit box.

fn commit_box<S: ShellHost>(s: &S, m: &Model) -> El {
    let c = colors();
    let sh = s.shell();
    let committed = sh.local(COMMIT_SENT).is_some_and(|v| v["done"].is_number());
    let edit = s.field(MESSAGE).cloned().unwrap_or_default();
    let message = edit.text.trim().to_owned();
    let posting = sh.is_posting(COMMIT);
    let focused = sh.local(FOCUS).and_then(Value::as_bool).unwrap_or(false);
    let line = ui(11.0, 400.0);
    let pad = rem(0.375);
    let input = rune::text_input(&edit, line)
        .key("git-message")
        .label("Commit message")
        .w_full()
        .h(MESSAGE_ROWS * 16.5 + 2.0 * pad + 2.0)
        .padding(pad)
        .radius(radius())
        .fill(c.bg)
        .border(1.0, if focused { c.accent.alpha(0.5) } else { c.edge.alpha(0.4) })
        .border_layout()
        .color(c.txt)
        .placeholder("Commit message... (no emojis)", c.muted)
        .caret(c.txt, c.accent.alpha(0.3))
        .no_focus_ring()
        .on_edit(|s: &mut S| s.field_mut(MESSAGE))
        .on_input_key(|s: &mut S, ev, _tx| marionette_ui::enter_line(s.field_mut(MESSAGE), ev))
        .on_focus_change(|s: &mut S, on: bool, _tx: &mut rune::Tx| {
            if on {
                blur_row(s);
            }
            s.act(Action::Local(FOCUS.into(), json!(on)));
        });
    let status = if posting {
        "Committing...".to_owned()
    } else if committed {
        "Committed successfully".to_owned()
    } else if m.staged.is_empty() {
        "Nothing staged".to_owned()
    } else {
        format!("{} files staged", m.staged.len())
    };
    let disabled = message.is_empty() || m.staged.is_empty() || posting;
    let label = text(if posting { "Committing..." } else { "Commit" }).key("label").font(ui(11.0, 500.0)).color(c.txt);
    let mut button = row()
        .key("git-commit")
        .role("button")
        .label("Commit")
        .shrink_by(0.0)
        .center_y()
        .px(rem(0.75))
        .py(rem(0.25))
        .radius(radius())
        .fill(c.panel2)
        .border(1.0, c.edge)
        .border_layout()
        .hover_group_pointer()
        .hover_motion(fade(), fade());
    if disabled {
        // `disabled:opacity-50 disabled:hover:text-muted disabled:hover:border-edge`.
        button = button.opacity(0.5).aria_disabled(true).child(label.group_color(c.muted));
    } else {
        let full = edit.text.clone();
        button = button.cursor(rune::Cursor::Pointer).hover_border(c.accent.alpha(0.4)).child(label.group_color(c.accent)).on_press(move |s: &mut S| {
            blur_row(s);
            s.act(Action::Local(COMMIT_SENT.into(), json!({})));
            s.act(Action::Post { path: COMMIT.into(), body: json!({"repo": repo(s), "message": full}) });
        });
    }
    let error = if posting { None } else { post_error(s, COMMIT, "Failed to commit") };
    col()
        .key("git-commit-box")
        .w_full()
        .shrink_by(0.0)
        .padding(rem(0.75))
        .gap(rem(0.5))
        .fill(c.panel.alpha(0.5))
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.3))
        .border_layout()
        .child(input)
        .child(
            row()
                .key("git-commit-row")
                .w_full()
                .center_y()
                .justify_between()
                .gap(rem(0.5))
                .child(text(status).key("git-commit-status").font(ui(10.0, 400.0)).color(c.muted).nowrap().truncate())
                .child(button),
        )
        .children(error.map(|e| text(data::one_line(&e)).key("git-commit-error").font(ui(10.0, 400.0)).color(c.risk).wrap().w_full().mt(rem(0.25))))
}

// The diff pane: `h-1/2`, a title bar and the diff.

fn diff_pane<S: ShellHost>(s: &S, m: &Model) -> El {
    let c = colors();
    let title = match &m.sel {
        Some(x) => format!("Diff: {} {}", data::file_name(&x.file), if x.staged { "(staged)" } else { "(unstaged)" }),
        None => "No diff loaded".to_owned(),
    };
    let mut bar = row()
        .key("git-diff-bar")
        .w_full()
        .shrink_by(0.0)
        .center_y()
        .justify_between()
        .gap(rem(0.5))
        .px(rem(0.75))
        .py(rem(0.375))
        .fill(c.panel)
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge)
        .border_layout()
        .child(text(title.to_uppercase()).key("git-diff-title").font(caps(10.0, 400.0)).color(c.muted).nowrap().truncate());
    if m.sel.is_some() {
        bar = bar.child(
            el().key("git-diff-close")
                .role("button")
                .label("Clear diff view")
                .cursor(rune::Cursor::Pointer)
                .shrink_by(0.0)
                .hover_group_pointer()
                .hover_motion(fade(), fade())
                .child(icon(&X, 12.0).key("icon").color(c.muted).group_color(c.txt))
                .on_press(|s: &mut S| {
            blur_row(s);
                    s.act(Action::ForgetPost(APPLY_HUNK.into()));
                    s.act(Action::Local(SEL.into(), Value::Null));
                    set_wants(s, Vec::new());
                }),
        );
    }
    let body = col().key("git-diff-content").w_full().padding(rem(0.75)).children(diff_body::<S>(s, m));
    col()
        .key("git-diff")
        .w_full()
        .h_frac(0.5)
        .shrink_by(0.0)
        .fill(c.panel2)
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge)
        .border_layout()
        .child(bar)
        .child(row().key("git-diff-scroll-box").w_full().grow(1.0).min_h(0.0).fill(c.bg).child(scroll::scroller::<S>("git-diff-scroll", body, None)))
}

/// The diff text of the selection, or the reason that there is none.
enum DiffState {
    None,
    Loading,
    Error(String),
    Text(String),
}

fn diff_state<S: ShellHost>(s: &S, sel: Option<&Sel>) -> DiffState {
    let sh = s.shell();
    let Some(sel) = sel else { return DiffState::None };
    let path = sel.path();
    if sh.is_posting(APPLY_HUNK) {
        return DiffState::Loading;
    }
    let hunk = sh.local(HUNK_SENT);
    if hunk.and_then(|h| h["diff"].as_str()) == Some(path.as_str())
        && let Some(e) = post_error(s, APPLY_HUNK, "Failed to apply hunk patch")
    {
        return DiffState::Error(e);
    }
    match (sh.get(&path), sh.get_error(&path)) {
        (_, Some(e)) => DiffState::Error(Some(data::error_message(e)).filter(|e| !e.is_empty()).unwrap_or_else(|| "Failed to get diff".into())),
        (Some(v), _) if v["ok"] == true => {
            let out = v["out"].as_str().unwrap_or_default();
            DiffState::Text(if out.is_empty() { "No changes / empty diff".into() } else { out.to_owned() })
        }
        (Some(v), _) => DiffState::Error(v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("Failed to get diff").to_owned()),
        (None, None) => DiffState::Loading,
    }
}

fn diff_body<S: ShellHost>(s: &S, m: &Model) -> Vec<El> {
    let c = colors();
    let text_11 = |key: &str, words: String, ink: Color| text(words).key(key.to_owned()).font(ui(11.0, 400.0)).color(ink).wrap().w_full();
    let diff = match diff_state(s, m.sel.as_ref()) {
        DiffState::None => return vec![text_11("git-diff-none", "Select a changed file above to view its diff".into(), c.muted).font(ui(11.0, 400.0).italic())],
        DiffState::Loading => return vec![text_11("git-diff-loading", "Generating diff view...".into(), c.muted)],
        DiffState::Error(e) => return vec![text_11("git-diff-error", data::one_line(&e), c.risk)],
        DiffState::Text(t) => t,
    };
    let Some(sel) = m.sel.as_ref() else { return Vec::new() };
    let path = sel.path();
    let parsed = data::parse(&diff);
    let full = s.shell().local(FULL).and_then(Value::as_str) == Some(path.as_str());
    let hidden = if full { 0 } else { parsed.total - parsed.total.min(data::LINE_CAP) };
    let mut out = Vec::new();
    // A patch from text that lost bytes would damage the file: no hunk buttons.
    let lossy = s.shell().get(&path).is_some_and(|v| v["lossy"] == true);
    if parsed.has_hunks() {
        out.push(hunks::<S>(&parsed, full, sel, &path, lossy));
    } else {
        let lines = if full { &parsed.plain[..] } else { &parsed.plain[..parsed.plain.len().min(data::LINE_CAP)] };
        out.push(col().key("git-plain").w_full().gap(rem(0.125)).children(lines.iter().enumerate().map(|(i, l)| line(i, l))));
    }
    if hidden > 0 {
        let p = path.clone();
        out.push(
            el().key("git-show-more")
                .role("button")
                .cursor(rune::Cursor::Pointer)
                .mt(rem(0.5))
                .hover_group_pointer()
                .child(text(format!("Show {} more lines", data::grouped(hidden))).key("label").font(ui(11.0, 400.0)).color(c.accent))
                // `hover:underline`: Chrome draws it about 1 px under the baseline, 2.5 px above
                // the bottom of the 16.5 px line box.
                .child(el().key("underline").pin(Some(0.0), None, Some(0.0), Some(2.5)).h(1.0).fill(c.accent).group_opacity(0.0, 1.0))
                .on_press(move |s: &mut S| {
                    blur_row(s);
                    s.act(Action::Local(FULL.into(), json!(p)));
                }),
        );
    }
    out
}

fn hunks<S: ShellHost>(parsed: &Parsed, full: bool, sel: &Sel, path: &str, lossy: bool) -> El {
    let c = colors();
    let shown = if full { parsed.hunks.clone() } else { data::cap(&parsed.hunks, data::LINE_CAP) };
    let mut out = col().key("git-hunks").w_full().gap(rem(1.0));
    for (i, h) in shown.iter().enumerate() {
        // The header of a file section goes before its first hunk.
        if !h.file.is_empty() && (i == 0 || shown[i - 1].file != h.file) {
            out = out.child(
                col()
                    .key(format!("git-diff-header-{i}"))
                    .w_full()
                    .padding(rem(0.375))
                    .radius(radius())
                    .fill(c.panel2.alpha(0.3))
                    .border(1.0, c.edge.alpha(0.1))
                    .border_layout()
                    .children(h.file.iter().enumerate().map(|(i, l)| {
                        text(if l.is_empty() { " ".to_owned() } else { l.clone() }).key(format!("h-{i}")).font(mono(10.0, 400.0)).color(c.muted).nowrap().truncate().w_full()
                    })),
            );
        }
        // The line cap cuts what shows, not what the button applies.
        out = out.child(hunk::<S>(i, h, parsed.patch(i, sel.staged), sel.staged, path, lossy));
    }
    out
}

/// One hunk, with the button that applies `patch`.
fn hunk<S: ShellHost>(i: usize, h: &Hunk, patch: Option<String>, staged: bool, path: &str, lossy: bool) -> El {
    let c = colors();
    let diff = path.to_owned();
    let label = if staged { "Unstage hunk" } else { "Stage hunk" };
    let button = |patch: String| el()
        .key("apply")
        .role("button")
        .label(label)
        .cursor(rune::Cursor::Pointer)
        .shrink_by(0.0)
        .px(rem(0.5))
        .py(rem(0.125))
        .radius(radius())
        .fill(c.panel2)
        .border(1.0, c.edge.alpha(0.6))
        .border_layout()
        .hover_border(c.accent.alpha(0.4))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .child(text(label).key("label").font(ui(9.0, 500.0)).color(c.muted).group_color(c.accent))
        .on_press(move |s: &mut S| {
            blur_row(s);
            // React `handleApplyHunk`: `setError(null)` first.
            clear_error(s, APPLY_HUNK);
            s.act(Action::Local(HUNK_SENT.into(), json!({"diff": diff})));
            s.act(Action::Post { path: APPLY_HUNK.into(), body: json!({"repo": repo(s), "patch": patch, "reverse": staged}) });
        });
    let head = row()
        .key("head")
        .w_full()
        .center_y()
        .justify_between()
        .gap(rem(0.5))
        .px(rem(0.5))
        .py(rem(0.25))
        .fill(c.panel)
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.2))
        .border_layout()
        .child(text(h.header.trim_end_matches('\r').to_owned()).key("header").font(mono(10.0, 600.0)).color(c.accent).nowrap().shrink().min_w(0.0).clip_x())
        .child(el().key("reveal").shrink_by(0.0).group_opacity(0.0, 1.0).hover_motion(fade(), fade()).children(patch.filter(|_| !lossy).map(button)));
    col()
        .key(format!("hunk-{i}"))
        .w_full()
        .radius(radius())
        .clip_rounded(radius())
        .fill(c.bg.alpha(0.5))
        .border(1.0, c.edge.alpha(0.2))
        .border_layout()
        .hover_group_pointer()
        .child(head)
        .child(col().key("lines").w_full().padding(rem(0.5)).gap(rem(0.125)).children(h.lines[1..].iter().enumerate().map(|(j, l)| line(j, l))))
}

/// One diff line (React `renderDiffLine`): green with a bar for `+`, red with a bar for `-`,
/// accent for `@@`, muted for the file header lines, muted at 80 percent else. The `---` and `+++`
/// lines of a header do not come here, so such a line is a change.
fn line(i: usize, l: &str) -> El {
    let c = colors();
    // The CR of a CRLF file stays in the patch only.
    let l = l.trim_end_matches('\r');
    let pad = rem(0.25);
    let add = l.starts_with('+');
    let del = l.starts_with('-');
    let meta = ["diff", "index"].iter().any(|p| l.starts_with(p));
    let (ink, weight) = if add {
        (c.good, 400.0)
    } else if del {
        (c.risk, 400.0)
    } else if l.starts_with("@@") {
        (c.accent, 600.0)
    } else if meta {
        (c.muted, 500.0)
    } else {
        (c.muted.alpha(0.8), 400.0)
    };
    let words = text(if l.is_empty() { " ".to_owned() } else { l.to_owned() }).key("text").font(mono(11.0, weight)).color(ink).nowrap().shrink_by(0.0);
    let mut e = row().key(format!("line-{i}")).w_full().min_w(0.0).min_h(rem(1.2)).child(words);
    if add || del {
        e = e.pl(pad).fill(ink.alpha(0.05)).border_sides([0.0, 0.0, 0.0, LINE_BAR], ink.alpha(0.3)).border_layout();
    } else if l.starts_with("@@") {
        e = e.pl(pad);
    }
    e
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::Shell;
    use std::collections::HashMap;

    #[derive(Default)]
    struct Host {
        shell: Shell,
        fields: HashMap<String, TextEdit>,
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
                Action::ForgetPost(p) => {
                    self.shell.posts.remove(&p);
                }
                _ => {}
            }
        }
        fn field(&self, key: &str) -> Option<&TextEdit> {
            self.fields.get(key)
        }
        fn field_mut(&mut self, key: &str) -> &mut TextEdit {
            self.fields.entry(key.to_owned()).or_default()
        }
    }

    fn at_repo(h: &mut Host, repo: &str) -> bool {
        h.shell.get.insert(WORKSPACE.into(), json!({ "repo": repo }));
        sync(h, 0.0, &mut rune::Tx::default())
    }

    /// React `activate`: the same repo keeps the draft and the selection, a new repo clears them.
    #[test]
    fn a_new_repo_clears_the_draft_and_the_selection() {
        let mut h = Host::default();
        // No workspace reply yet: nothing to compare.
        assert!(!sync(&mut h, 0.0, &mut rune::Tx::default()));
        assert!(!at_repo(&mut h, "/Users/dev/work/a"));
        *h.field_mut(MESSAGE) = TextEdit::new("fix: draft");
        select(&mut h, "src/x.rs", false);
        h.shell.local.insert(COMMIT_SENT.into(), json!({ "done": 0.0 }));
        h.shell.posts.insert(COMMIT.into(), Ok(json!({ "ok": true })));
        assert!(!at_repo(&mut h, "/Users/dev/work/a"));
        assert_eq!(h.fields[MESSAGE].text, "fix: draft");
        assert!(h.shell.local(SEL).is_some_and(Value::is_object));
        assert!(!diff_wants(&h).is_empty());

        assert!(at_repo(&mut h, "/Users/dev/work/b"));
        assert_eq!(h.fields[MESSAGE].text, "");
        assert!(selection(&h).is_none());
        assert!(diff_wants(&h).is_empty());
        assert!(h.shell.local(COMMIT_SENT).is_some_and(Value::is_null));
        assert!(h.shell.posted(COMMIT).is_none());
        // Once for each change.
        assert!(!at_repo(&mut h, "/Users/dev/work/b"));
    }

    /// Each session reads at its own path, so a late reply of the old session is not shown.
    #[test]
    fn reads_are_keyed_by_session() {
        let mut h = Host::default();
        h.shell.active = Some("s1".into());
        let old = json!({ "ok": true, "files": [{ "status": "M", "path": "old.rs" }] });
        h.shell.get.insert("/api/git/status?repo=.&s=s1".into(), old);
        let m = model(&h);
        assert_eq!(m.unstaged.len() + m.staged.len(), 1);
        h.shell.active = Some("s2".into());
        let m = model(&h);
        assert_eq!(m.unstaged.len() + m.staged.len(), 0);
        assert!(m.loading);
    }

    fn poll(h: &mut Host, now: f64) {
        sync(h, now, &mut rune::Tx::default());
    }

    /// React clears the box one time, when the reply arrives: a later message with the same text
    /// stays.
    #[test]
    fn a_commit_empties_the_message_one_time() {
        let mut h = Host::default();
        select(&mut h, "a.rs", true);
        h.shell.local.insert(COMMIT_SENT.into(), json!({}));
        *h.field_mut(MESSAGE) = TextEdit::new("wip");
        poll(&mut h, 1.0);
        assert_eq!(h.fields[MESSAGE].text, "wip");
        h.shell.posts.insert(COMMIT.into(), Ok(json!({ "ok": true })));
        poll(&mut h, 2.0);
        assert_eq!(h.fields[MESSAGE].text, "");
        assert!(selection(&h).is_none() && diff_wants(&h).is_empty());
        *h.field_mut(MESSAGE) = TextEdit::new("wip");
        poll(&mut h, 3.0);
        poll(&mut h, 60.0);
        assert_eq!(h.fields[MESSAGE].text, "wip");
    }

    /// The 4 s of the success text start at the reply, however long the commit ran.
    #[test]
    fn the_success_text_starts_at_the_reply() {
        let done = |h: &Host| h.shell.local(COMMIT_SENT).is_some_and(|v| v["done"].is_number());
        let mut h = Host::default();
        h.shell.local.insert(COMMIT_SENT.into(), json!({}));
        poll(&mut h, 30.0);
        assert!(!done(&h));
        h.shell.posts.insert(COMMIT.into(), Ok(json!({ "ok": true })));
        poll(&mut h, 31.0);
        poll(&mut h, 34.9);
        assert!(done(&h));
        poll(&mut h, 35.0);
        assert!(!done(&h));
        // A commit that failed keeps the message.
        *h.field_mut(MESSAGE) = TextEdit::new("wip");
        h.shell.local.insert(COMMIT_SENT.into(), json!({}));
        h.shell.posts.insert(COMMIT.into(), Ok(json!({ "ok": false, "error": "hook" })));
        poll(&mut h, 36.0);
        assert!(!done(&h));
        assert_eq!(h.fields[MESSAGE].text, "wip");
    }

    /// A file that is selected again shows the loading text, not its older diff.
    #[test]
    fn each_selection_reads_its_own_diff() {
        fn state(h: &Host) -> DiffState {
            diff_state(h, selection(h).as_ref())
        }
        fn reply(h: &mut Host, out: &str) {
            let path = selection(h).unwrap().path();
            assert_eq!(diff_wants(h), [path.clone()]);
            h.shell.get.insert(path, json!({ "ok": true, "out": out }));
        }
        let mut h = Host::default();
        select(&mut h, "a.rs", false);
        reply(&mut h, "old");
        assert!(matches!(state(&h), DiffState::Text(t) if t == "old"));
        select(&mut h, "b.rs", false);
        select(&mut h, "a.rs", false);
        assert!(matches!(state(&h), DiffState::Loading));
        reply(&mut h, "new");

        // A stage of the selected file keeps its diff until the reply, then reads the other list.
        let sel = selection(&h);
        write(&mut h, STAGE_FILE, json!({}), sel, true);
        poll(&mut h, 1.0);
        assert!(matches!(state(&h), DiffState::Text(t) if t == "new"));
        h.shell.posts.insert(STAGE_FILE.into(), Ok(json!({ "ok": true })));
        poll(&mut h, 1.0);
        assert!(selection(&h).is_some_and(|x| x.staged && x.file == "a.rs"));
        assert!(matches!(state(&h), DiffState::Loading));
        reply(&mut h, "staged");

        // A hunk that worked reads the diff again, one time.
        let path = selection(&h).unwrap().path();
        h.shell.local.insert(HUNK_SENT.into(), json!({ "diff": path }));
        h.shell.posts.insert(APPLY_HUNK.into(), Ok(json!({ "ok": true })));
        poll(&mut h, 2.0);
        assert!(matches!(state(&h), DiffState::Loading));
        reply(&mut h, "after");
        poll(&mut h, 3.0);
        assert!(matches!(state(&h), DiffState::Text(t) if t == "after"));

        // A stage that failed leaves the selection.
        let sel = selection(&h);
        write(&mut h, UNSTAGE_FILE, json!({}), sel, false);
        h.shell.posts.insert(UNSTAGE_FILE.into(), Ok(json!({ "ok": false })));
        poll(&mut h, 4.0);
        assert!(selection(&h).is_some_and(|x| x.staged));
        assert!(matches!(state(&h), DiffState::Text(t) if t == "after"));
    }
}
