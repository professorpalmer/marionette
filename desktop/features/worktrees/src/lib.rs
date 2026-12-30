//! The Worktrees panel of the right board (React `components/WorktreesPane.tsx`).
//!
//! The app draws this view in the board card of tab [`TAB`]. While the card is open, the app
//! fetches each [`WANTS`] path when the card opens and again every [`POLL_MS`] (0: only once).
//!
//! Sizes: Tailwind spacing is rem (`tokens::rem`), `text-ui-*` sizes are px. A Rune border takes
//! no layout space and a CSS border does, so each box with a border gets 1 px more padding.
//!
//! The reply of a post is in `shell.posted(path)`, and the error of a failed list load is in
//! `shell.get_error(LIST)`. See [`Op`] and [`load`].

use marionette_ui::diagnostic::Failure;
use marionette_ui::scroll::{Place, draggable};
use marionette_ui::tokens::{self, colors, mono, rem, ui};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Anim, Color, Curve, Easing, El, Icon, Live, MessageDialog, ScrollPos, TextEdit, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The board tab id of this panel (`marionette_ui::board::TABS`).
pub const TAB: &str = "worktrees";

/// `api.getWorktrees()`: `{repo, worktrees, max}`.
const LIST: &str = "/api/worktrees";

/// The `GET` paths that this panel reads (`{session}` is the active session).
pub const WANTS: &[&str] = &[LIST];

/// React loads the list on mount and on a session or project change only. It does not poll.
pub const POLL_MS: u64 = 0;
/// The poll while no session runs a turn: the same as `POLL_MS`.
pub const IDLE_POLL_MS: u64 = POLL_MS;

/// Local keys, each with the session id (see [`scoped`]). React `refresh` clears the notices
/// and the add form on each session change: [`reset`] does that when the panel of a session
/// mounts.
const STATUS: &str = "worktrees.status";
const ERROR: &str = "worktrees.error";
const OP: &str = "worktrees.op";
const FOCUS: &str = "worktrees.focus";
/// The op whose form clear ran (React `onSuccess` of an add).
const SETTLED: &str = "worktrees.settled";
/// The measured heights of the scroll box and of its content.
const BOX_H: &str = "worktrees.box_h";
const INNER_H: &str = "worktrees.inner_h";
/// Text fields.
const BRANCH: &str = "worktrees.branch";
const BASE: &str = "worktrees.base";
const MAX: &str = "worktrees.max";
/// The loaded `max` when the max field took its last edit. A load with another `max` replaces
/// the typed text, as React `setMaxWorktrees(data.max)` does.
const MAX_SEEN: &str = "worktrees.max_seen";
/// The field that takes edits while the panel is disabled, so a disabled field does not change.
const SCRATCH: &str = "worktrees.scratch";

/// React `useState("HEAD")` for the base field.
const BASE_DEFAULT: &str = "HEAD";

/// The Chromium scrollbar (`index.css`): 7 px wide, thumb `#2c3036` (`edge`), hover `#3b4046`
/// (`edge2`), radius 4. It takes layout width from the scroll box.
const SCROLLBAR: f32 = 7.0;
const THUMB_RADIUS: f32 = 4.0;
/// The room that Chromium keeps for the spin buttons of `<input type="number">`: the value is
/// centered in the rest of the field.
const SPIN: f32 = 15.0;

static GIT_FORK: Icon = Icon {
    name: "lucide-git-fork",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="18" r="3"/><circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><path d="M18 9v2c0 .6-.4 1-1 1H7c-.6 0-1-.4-1-1V9"/><path d="M12 12v3"/></g>"#,
};
static TRASH: Icon = Icon {
    name: "lucide-trash-2",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 11v6"/><path d="M14 11v6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></g>"#,
};
static PLUS: Icon = Icon {
    name: "lucide-plus",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M12 5v14"/></g>"#,
};

// Text styles. `tracking-wider` is 0.05em. Other text keeps the body tracking (0.0040625 rem).
fn body_tracking() -> f32 {
    rem(0.0040625)
}
fn sans(size: f32, w: f32, lh: f32) -> TextStyle {
    ui(size, w).lh(lh).tracking(body_tracking())
}
/// Mono text with no tracking still drew a 54-character path 599 px wide at 2x against 591 px
/// in React (`base.cmp.png`): the Rune advance is 0.0085 em wider. This tracking takes it back.
fn code(size: f32, lh: f32) -> TextStyle {
    mono(size, 400.0).lh(lh).tracking(-size * 0.0085)
}
fn wide(size: f32, w: f32, lh: f32) -> TextStyle {
    ui(size, w).lh(lh).tracking(size * 0.05)
}

/// `transition-colors` with `duration-fast` and the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// `key` for the active session.
fn scoped<S: ShellHost>(s: &S, key: &str) -> String {
    format!("{key}@{}", s.shell().active.as_deref().unwrap_or(""))
}

fn local<'a, S: ShellHost>(s: &'a S, key: &str) -> Option<&'a Value> {
    s.shell().local(&scoped(s, key)).filter(|v| !v.is_null())
}

fn set_local<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    let k = scoped(s, key);
    s.act(Action::Local(k, v));
}

/// One row of `worktrees`.
struct Tree {
    path: String,
    branch: String,
    head: String,
    is_main: bool,
    locked: bool,
}

impl Tree {
    fn from_api(v: &Value) -> Option<Self> {
        let s = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
        let b = |k: &str| v.get(k).and_then(Value::as_bool).unwrap_or(false);
        Some(Self { path: v.get("path")?.as_str()?.to_owned(), branch: s("branch"), head: s("head"), is_main: b("is_main"), locked: b("locked") })
    }
}

/// The reply of `GET /api/worktrees`, or the state before it.
enum Load {
    Loading,
    /// The load failed, or the reply holds `error` (React `errorMessage`): no repo, the error
    /// notice shows it.
    Failed(String),
    Ready { repo: String, max: i64, trees: Vec<Tree> },
}

fn load<S: ShellHost>(s: &S) -> Load {
    if let Some(e) = s.shell().get_error(LIST) {
        return Load::Failed(reason(LIST, e));
    }
    let Some(v) = s.shell().get(LIST) else { return Load::Loading };
    if let Some(e) = v.get("error") {
        return Load::Failed(e.as_str().map_or_else(|| e.to_string(), str::to_owned));
    }
    let trees = v.get("worktrees").and_then(Value::as_array).map(|a| a.iter().filter_map(Tree::from_api).collect()).unwrap_or_default();
    Load::Ready {
        repo: v.get("repo").and_then(Value::as_str).unwrap_or_default().to_owned(),
        max: v.get("max").and_then(Value::as_i64).unwrap_or(25),
        trees,
    }
}

/// The text that React `errorMessage` shows for a failed request to `path`.
fn reason(path: &str, e: &str) -> String {
    Failure::parse(path, e).message
}

/// React `cleanupStatus`: the success text, then what the cleanup removed and kept.
fn cleanup_status(message: &str, reply: &Value) -> String {
    let Some(c) = reply.get("cleanup").filter(|c| c.is_object()) else { return message.to_owned() };
    let mut out = message.to_owned();
    let count = c.get("count").and_then(Value::as_i64).unwrap_or(0);
    if count != 0 {
        out.push_str(&format!("; removed {count} clean worktree(s)"));
    }
    let skipped = c.get("skipped").and_then(Value::as_array).cloned().unwrap_or_default();
    if !skipped.is_empty() {
        let f = |v: &Value, k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
        let items: Vec<String> = skipped.iter().map(|v| format!("{} ({})", f(v, "path"), f(v, "reason"))).collect();
        out.push_str(&format!("; kept {}: {}", skipped.len(), items.join("; ")));
    }
    out
}

/// The repo of the loaded list ("" while it loads or failed).
fn repo_of<S: ShellHost>(s: &S) -> String {
    match load(s) {
        Load::Ready { repo, .. } => repo,
        _ => String::new(),
    }
}

/// A running or finished operation (React `wtStatus` and `pending`). The panel posts to `post`,
/// then fetches the list once more under a path of its own (`path`). It ends when both
/// replies are in: the fetch does not wait for a slow post. `prev` is the limit before a limit save (React `previous`).
struct Op {
    n: u64,
    kind: String,
    post: String,
    path: String,
    busy: String,
    done: String,
    repo: String,
    prev: String,
}

/// The end of an operation.
enum End {
    Running,
    Done(String),
    Failed(String),
}

fn op<S: ShellHost>(s: &S) -> Option<Op> {
    let v = local(s, STATUS)?;
    let f = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
    Some(Op {
        n: v.get("n").and_then(Value::as_u64).unwrap_or(0),
        kind: f("kind"),
        post: f("post"),
        path: f("path"),
        busy: f("busy"),
        done: f("done"),
        repo: f("repo"),
        prev: f("prev"),
    })
}

impl Op {
    fn finished<S: ShellHost>(&self, s: &S) -> bool {
        if s.shell().is_posting(&self.post) {
            return false;
        }
        s.shell().get.contains_key(&self.path) || s.shell().get_error(&self.path).is_some()
    }

    fn end<S: ShellHost>(&self, s: &S) -> End {
        if !self.finished(s) {
            return End::Running;
        }
        match s.shell().posted(&self.post) {
            Some(Err(e)) => End::Failed(reason(&self.post, e)),
            Some(Ok(v)) if self.kind == "add" || self.kind == "max" => End::Done(cleanup_status(&self.done, v)),
            _ => End::Done(self.done.clone()),
        }
    }
}

/// React `pending`: a post runs for the loaded repo.
fn pending<S: ShellHost>(s: &S) -> bool {
    let repo = repo_of(s);
    op(s).is_some_and(|o| o.repo == repo && !o.finished(s))
}

/// React `disabled = loading || pending || !repo`.
fn disabled<S: ShellHost>(s: &S) -> bool {
    repo_of(s).is_empty() || pending(s)
}

/// `encodeURIComponent`.
fn encode(v: &str) -> String {
    let mut out = String::new();
    for b in v.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'!' | b'~' | b'*' | b'\'' | b'(' | b')' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// React `mutate`: clears the error, shows `busy`, posts, and shows `done` once the list is
/// fetched again.
fn mutate<S: ShellHost>(s: &mut S, kind: &str, path: &str, body: Value, busy: &str, done: &str) {
    if disabled(s) {
        return;
    }
    let repo = repo_of(s);
    let n = s.shell().local(OP).and_then(Value::as_u64).unwrap_or(0) + 1;
    let marker = format!("{LIST}?repo={}&op={n}", encode(&repo));
    let prev = max_now(s);
    s.act(Action::Local(OP.into(), json!(n)));
    set_local(s, ERROR, Value::Null);
    set_local(s, STATUS, json!({"n": n, "kind": kind, "post": path, "path": marker, "busy": busy, "done": done, "repo": repo, "prev": prev}));
    s.act(Action::Post { path: path.into(), body });
    s.act(Action::Refresh(marker));
}

/// The text of field `key` of this session, or `default` before its first edit.
fn field_text<S: ShellHost>(s: &S, key: &str, default: &str) -> String {
    s.field(&scoped(s, key)).map_or_else(|| default.to_owned(), |f| f.text.clone())
}

/// The field that takes an edit: field `key` of this session, seeded with `default` so the
/// first edit starts from the text on screen. While the panel is disabled (React `disabled` on
/// each input) edits go to a scratch field and the field stays as it is.
fn edit_target<'a, S: ShellHost>(s: &'a mut S, key: &str, default: &str) -> &'a mut TextEdit {
    if disabled(s) {
        let shown = field_text(s, key, default);
        let scratch = s.field_mut(SCRATCH);
        *scratch = TextEdit::new(&shown);
        return scratch;
    }
    let k = scoped(s, key);
    if s.field(&k).is_none() {
        *s.field_mut(&k) = TextEdit::new(default);
    }
    s.field_mut(&k)
}

/// The panel body. It fills the card below the card header.
pub fn view<S: ShellHost>(s: &S) -> El {
    let sid = s.shell().active.clone().unwrap_or_default();
    col().key(format!("worktrees-panel-{sid}")).w_full().h_full().on_mount(|s: &mut S, _tx: &mut Tx| reset(s)).child(header()).child(body(s))
}

/// React `refresh` on mount and on `harness-session-changed`: no notice, no status, an empty
/// branch, base `HEAD`, and the loaded limit in the max field.
fn reset<S: ShellHost>(s: &mut S) {
    for key in [STATUS, ERROR, SETTLED, FOCUS, MAX_SEEN] {
        if local(s, key).is_some() {
            set_local(s, key, Value::Null);
        }
    }
    let (branch, base) = (scoped(s, BRANCH), scoped(s, BASE));
    *s.field_mut(&branch) = TextEdit::new("");
    *s.field_mut(&base) = TextEdit::new(BASE_DEFAULT);
}

/// `px-3 py-2 border-b border-edge`: the GitFork icon and "Git Worktrees".
fn header() -> El {
    let c = colors();
    let line = row()
        .key("worktrees-title")
        .gap(rem(0.375))
        .center_y()
        .child(icon(&GIT_FORK, 11.0).key("worktrees-fork").color(c.accent))
        .child(text("GIT WORKTREES").key("worktrees-title-text").font(wide(10.0, 500.0, 15.0)).color(c.faint).single_line());
    col()
        .key("worktrees-header")
        .w_full()
        .child(row().key("worktrees-header-row").w_full().px(rem(0.75)).py(rem(0.5)).center_y().child(line))
        .child(el().key("worktrees-header-border").w_full().h(1.0).fill(c.edge))
}

/// The scrollbar thumb: its offset, height and opacity follow the scroll box each frame.
struct Thumb {
    offset: Live<[f32; 2]>,
    height: Live<f32>,
    opacity: Live<f32>,
    at: Place,
}

thread_local! {
    static THUMB: Thumb = Thumb { offset: Live::new([0.0, 0.0]), height: Live::new(0.0), opacity: Live::new(0.0), at: Place::default() };
}

/// Chromium thumb geometry: length `track * viewport / content`, at `offset / max` of the rest.
fn place_thumb(at: ScrollPos) {
    let (view, max) = (at.viewport[1], at.max[1]);
    THUMB.with(|t| {
        if max <= 0.5 || view <= 0.0 {
            t.opacity.set(0.0);
            t.at.set([0.0; 3]);
            return;
        }
        let len = (view * view / (view + max)).max(2.0 * SCROLLBAR);
        t.at.set([at.offset[1], max, view - len]);
        t.height.set(len);
        t.offset.set([0.0, (at.offset[1] / max).clamp(0.0, 1.0) * (view - len)]);
        t.opacity.set(1.0);
    });
}

/// Stores a measured height when it changes by more than half a point.
fn measure<S: ShellHost>(s: &mut S, key: &'static str, h: f32) {
    let old = s.shell().local(key).and_then(Value::as_f64).unwrap_or(-1.0) as f32;
    if (old - h).abs() > 0.5 {
        s.act(Action::Local(key.into(), json!(h)));
    }
}

/// Does the content pass the height of the scroll box (both measured)?
fn overflows<S: ShellHost>(s: &S) -> bool {
    let f = |k: &str| s.shell().local(k).and_then(Value::as_f64);
    matches!((f(BOX_H), f(INNER_H)), (Some(b), Some(i)) if i > b + 0.5)
}

/// The scroll box: notices, the list, the actions, the note and the add form. When the content
/// overflows, a 7 px scrollbar column takes the right edge, as Chromium gives it layout width.
fn body<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let state = load(s);
    let mut content = col()
        .key("worktrees-content")
        .w_full()
        .padding(rem(0.625))
        .gap(rem(0.75))
        .on_layout(|s: &mut S, r: [f32; 4]| measure(s, INNER_H, r[3]));
    if let Some(msg) = notice_text(s, &state) {
        content = content.child(error_notice::<S>(s, &msg));
    }
    let repo = repo_of(s);
    if let Some(o) = op(s).filter(|o| o.repo == repo) {
        let end = o.end(s);
        let msg = match &end {
            End::Running => o.busy.clone(),
            End::Done(msg) => msg.clone(),
            // React `setWtStatus("")`: the error notice shows the failure.
            End::Failed(_) => String::new(),
        };
        if !msg.is_empty() {
            content = content.child(notice("worktrees-status", &msg, c.good));
        }
        // React clears the add form in `onSuccess` and puts the old limit back in `onFailure`.
        // The view cannot change state, so a hidden element does it from its first layout.
        let act = match end {
            End::Done(_) => o.kind == "add",
            End::Failed(_) => o.kind == "max",
            End::Running => false,
        };
        if act && local(s, SETTLED).and_then(Value::as_u64) != Some(o.n) {
            let (n, ok, prev) = (o.n, o.kind == "add", o.prev.clone());
            content = content.child(el().key(format!("worktrees-settle-{n}")).w(0.0).h(0.0).on_layout(move |s: &mut S, _r: [f32; 4]| settle(s, n, ok, &prev)));
        }
    }
    content = content
        .child(list::<S>(s, &state))
        .child(actions::<S>(s))
        .child(
            text("Adding a worktree or saving the global limit removes eligible clean worktrees, oldest first. Dirty, ignored-file, locked, active, and newly created trees are kept, so the count may exceed the limit.")
                .key("worktrees-note")
                .font(sans(12.0, 400.0, 18.0))
                .color(c.faint)
                .wrap()
                .w_full(),
        )
        .child(add_form::<S>(s));
    let scroll = col()
        .key("worktrees-scroll")
        .h_full()
        .grow(1.0)
        .min_w(0.0)
        .scroll(rune::ScrollSpec::default())
        .on_layout(|s: &mut S, r: [f32; 4]| measure(s, BOX_H, r[3]))
        .on_scroll_offset(place_thumb)
        .child(content);
    let mut frame = row().key("worktrees-scroll-frame").w_full().grow(1.0).min_h(0.0).child(scroll);
    if overflows(s) {
        let thumb = THUMB.with(|t| {
            let thumb = el().key("worktrees-thumb")
                .w(SCROLLBAR)
                .live_height(&t.height)
                .live_offset(&t.offset)
                .live_opacity(&t.opacity)
                .radius(THUMB_RADIUS)
                .fill(c.edge)
                .hover_fill(c.edge2);
            draggable::<S>(thumb, t.at.clone(), false, |tx, y| tx.scroll_to_y("worktrees-scroll", y))
        });
        frame = frame.child(col().key("worktrees-scrollbar").w(SCROLLBAR).h_full().child(thumb));
    }
    frame
}

/// Runs once for op `n`. After an add (`added`): React `onSuccess` clears the branch and puts
/// the base back to `HEAD`. After a failed limit save: React `onFailure` puts back `prev`.
fn settle<S: ShellHost>(s: &mut S, n: u64, added: bool, prev: &str) {
    if local(s, SETTLED).and_then(Value::as_u64) == Some(n) {
        return;
    }
    set_local(s, SETTLED, json!(n));
    if added {
        let (branch, base) = (scoped(s, BRANCH), scoped(s, BASE));
        *s.field_mut(&branch) = TextEdit::new("");
        *s.field_mut(&base) = TextEdit::new(BASE_DEFAULT);
    } else {
        let max = scoped(s, MAX);
        *s.field_mut(&max) = TextEdit::new(prev);
        let seen = max_now(s);
        set_local(s, MAX_SEEN, json!(seen));
    }
}

/// React `wtNotice`: the local error, else the error of the last post, else the error of the
/// list load.
fn notice_text<S: ShellHost>(s: &S, state: &Load) -> Option<String> {
    if let Some(msg) = local(s, ERROR).and_then(Value::as_str) {
        return Some(msg.to_owned());
    }
    if let Some(End::Failed(msg)) = op(s).map(|o| o.end(s)) {
        return Some(msg);
    }
    match state {
        Load::Failed(msg) => Some(msg.clone()),
        _ => None,
    }
}

/// `p-2 border rounded text-ui-10.5 font-medium leading-relaxed`, in `tone`.
fn notice(key: &'static str, msg: &str, tone: Color) -> El {
    row()
        .key(key)
        .role("status")
        .w_full()
        .padding(rem(0.5) + 1.0)
        .radius(rem(0.25))
        .fill(tone.alpha(0.1))
        .border(1.0, tone.alpha(0.3))
        .child(text(msg.to_owned()).key("worktrees-notice-text").font(sans(10.5, 500.0, 17.0625)).color(tone).wrap().w_full())
}

/// The error notice with its Retry button (`ml-2 underline`, disabled while loading or
/// pending). Retry clears the error and loads the list again.
fn error_notice<S: ShellHost>(s: &S, msg: &str) -> El {
    let c = colors();
    let off = matches!(load(s), Load::Loading) || pending(s);
    let retry = col()
        .key("worktrees-retry")
        .role("button")
        .label("Retry")
        .focusable(!off)
        .cursor(if off { rune::Cursor::Default } else { rune::Cursor::Pointer })
        .ml(rem(0.5))
        .preserve_focus_on_press(true)
        .on_press(|s: &mut S, _tx: &mut Tx| {
            if matches!(load(s), Load::Loading) || pending(s) {
                return;
            }
            set_local(s, ERROR, Value::Null);
            if matches!(op(s).map(|o| o.end(s)), Some(End::Failed(_))) {
                set_local(s, STATUS, Value::Null);
            }
            s.act(Action::Refresh(LIST.into()));
        })
        .child(text("Retry").key("worktrees-retry-text").font(sans(10.5, 500.0, 15.0)).color(c.risk).single_line())
        // The CSS underline sits about 2 px under the baseline, inside the line box.
        .child(el().key("worktrees-retry-line").w_full().h(1.0).mt(-1.5).fill(c.risk));
    row()
        .key("worktrees-error")
        .role("alert")
        .w_full()
        .padding(rem(0.5) + 1.0)
        .radius(rem(0.25))
        .fill(c.risk.alpha(0.1))
        .border(1.0, c.risk.alpha(0.3))
        .center_y()
        .child(text(msg.to_owned()).key("worktrees-error-text").font(sans(10.5, 500.0, 17.0625)).color(c.risk).wrap().min_w(0.0).shrink())
        .child(retry)
}

/// "Active Worktrees (N)" and the rows.
fn list<S: ShellHost>(s: &S, state: &Load) -> El {
    let c = colors();
    let count = match state {
        Load::Ready { trees, .. } => trees.len(),
        _ => 0,
    };
    let caption = row()
        .key("worktrees-caption")
        .w_full()
        .px(rem(0.125))
        .child(text(format!("ACTIVE WORKTREES ({count})")).key("worktrees-caption-text").font(wide(9.0, 600.0, 13.5)).color(c.faint).single_line());
    let mut rows = col().key("worktrees-rows").w_full().gap(rem(0.375));
    let error = notice_text(s, state).is_some();
    match state {
        Load::Loading => rows = rows.child(placeholder("worktrees-loading", "Loading worktrees...", rem(1.0))),
        Load::Failed(_) => rows = rows.child(placeholder("worktrees-empty", "Worktrees unavailable.", rem(1.5))),
        Load::Ready { trees, .. } if trees.is_empty() => {
            let msg = if error { "Worktrees unavailable." } else { "No active worktrees found." };
            rows = rows.child(placeholder("worktrees-empty", msg, rem(1.5)));
        }
        Load::Ready { trees, .. } => {
            let off = disabled(s);
            for (i, t) in trees.iter().enumerate() {
                rows = rows.child(tree_row::<S>(i, t, off));
            }
        }
    }
    col().key("worktrees-list").w_full().gap(rem(0.375)).child(caption).child(rows)
}

/// `text-muted text-ui-11 text-center bg-panel2/15 border border-edge/35 rounded-lg`, `py` = `pad`.
fn placeholder(key: &'static str, msg: &'static str, pad: f32) -> El {
    let c = colors();
    row()
        .key(key)
        .w_full()
        .py(pad + 1.0)
        .center()
        .radius(rem(0.5))
        .fill(c.panel2.alpha(0.15))
        .border(1.0, c.edge.alpha(0.35))
        .child(text(msg).key("worktrees-placeholder-text").font(sans(11.0, 400.0, 16.5)).color(c.muted).single_line())
}

/// A badge: `text-ui-8.5 px-1 rounded font-bold uppercase tracking-wider`.
fn badge(key: &'static str, word: &'static str, tone: Color) -> El {
    row()
        .key(key)
        .px(rem(0.25))
        .radius(rem(0.25))
        .fill(tone.alpha(0.15))
        .child(text(word).key("worktrees-badge-text").font(wide(8.5, 700.0, 12.75)).color(tone).single_line())
}

/// One worktree: `p-2.5 bg-panel2/40 border border-edge rounded-lg gap-1 hover:border-edge/70`.
/// `off`: the panel is disabled, so the Remove button takes no focus and no pointer cursor.
fn tree_row<S: ShellHost>(i: usize, t: &Tree, off: bool) -> El {
    let c = colors();
    let name = if t.branch.is_empty() { "detached".to_owned() } else { t.branch.clone() };
    let mut title = row()
        .key("worktrees-name")
        .gap(rem(0.375))
        .center_y()
        .min_w(0.0)
        .shrink()
        .grow(1.0)
        .child(text(name).key("worktrees-branch").font(sans(11.0, 600.0, 16.5)).color(c.txt).single_line().truncate().min_w(0.0).shrink());
    if t.is_main {
        title = title.child(badge("worktrees-main", "MAIN", c.accent));
    }
    if t.locked {
        title = title.child(badge("worktrees-locked", "LOCKED", c.risk));
    }
    let mut line = row().key("worktrees-line").w_full().h(16.5).gap(rem(0.5)).center_y().child(title);
    if !t.is_main {
        let (path, branch) = (t.path.clone(), t.branch.clone());
        let pad = rem(0.125);
        line = line.child(
            el().key("worktrees-remove")
                .role("button")
                .label("Remove worktree")
                .focusable(!off)
                .cursor(if off { rune::Cursor::Default } else { rune::Cursor::Pointer })
                .padding(pad)
                .hover_group_pointer()
                .hover_motion(fade(), fade())
                .preserve_focus_on_press(true)
                .on_press(move |s: &mut S, _tx: &mut Tx| remove(s, &path, &branch))
                .child(icon(&TRASH, 12.0).key("worktrees-trash").color(c.muted).group_color(c.risk)),
        );
    }
    let mut card = col()
        .key(format!("worktrees-row-{i}"))
        .w_full()
        .padding(rem(0.625) + 1.0)
        .gap(rem(0.25))
        .radius(rem(0.5))
        .fill(c.panel2.alpha(0.4))
        .border(1.0, c.edge)
        .hover_border(c.edge.alpha(0.7))
        .hover_motion(fade(), fade())
        .child(line)
        .child(text(t.path.clone()).key("worktrees-path").font(code(9.0, 13.5)).color(c.faint).single_line().truncate().w_full());
    if !t.head.is_empty() {
        let short: String = t.head.chars().take(7).collect();
        // `w-fit`: a row around the chip, so the column does not stretch it.
        let chip = row()
            .key("worktrees-head")
            .px(rem(0.375) + 1.0)
            .py(rem(0.125) + 1.0)
            .radius(rem(0.25))
            .fill(c.panel.alpha(0.35))
            .border(1.0, c.edge.alpha(0.3))
            .child(text(format!("HEAD: {short}")).key("worktrees-head-text").font(code(9.5, 14.25)).color(c.muted).single_line());
        card = card.child(row().key("worktrees-head-line").w_full().child(chip));
    }
    card
}

/// React `handleRemoveWorktree`: `window.confirm`, then post.
fn remove<S: ShellHost>(s: &mut S, path: &str, branch: &str) {
    if disabled(s) {
        return;
    }
    let ok = MessageDialog::warning(format!("Remove worktree for branch \"{branch}\"?")).ok_cancel("OK", "Cancel").show() == Some(0);
    if ok {
        let repo = repo_of(s);
        mutate(s, "remove", "/api/worktrees/remove", json!({"path": path, "force": false, "repo": repo}), "Removing worktree...", "Worktree removed successfully");
    }
}

/// Prune and the max limit: `bg-panel2/20 border border-edge/50 rounded-lg p-2.5`.
fn actions<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let off = disabled(s);
    let prune = row()
        .key("worktrees-prune")
        .role("button")
        .label("Prune Worktrees")
        .focusable(!off)
        .cursor(if off { rune::Cursor::Default } else { rune::Cursor::Pointer })
        .px(rem(0.625) + 1.0)
        .py(rem(0.25) + 1.0)
        .radius(rem(0.25))
        .fill(c.panel2)
        .border(1.0, c.edge)
        .hover_fill(c.edge.alpha(0.4))
        .hover_motion(fade(), fade())
        // A press that ends the focus of the limit field saves the limit first, and then this
        // action is lost.
        .preserve_focus_on_press(true)
        .on_press(|s: &mut S, _tx: &mut Tx| {
            let repo = repo_of(s);
            mutate(s, "prune", "/api/worktrees/prune", json!({"repo": repo}), "Pruning worktrees...", "Worktrees pruned successfully");
        })
        .child(text("Prune Worktrees").key("worktrees-prune-text").font(sans(10.5, 500.0, 15.75)).color(c.txt).single_line());
    let limit = row()
        .key("worktrees-limit")
        .gap(rem(0.5))
        .center_y()
        .child(text("MAX LIMIT:").key("worktrees-limit-label").font(sans(9.0, 600.0, 13.5)).color(c.faint).single_line())
        .child(max_field::<S>(s));
    // `flex-wrap justify-between`: in a narrow card the limit goes to a second line.
    row()
        .key("worktrees-actions")
        .w_full()
        .padding(rem(0.625) + 1.0)
        .gap(rem(0.5))
        .flex_wrap()
        .justify_between()
        .center_y()
        .radius(rem(0.5))
        .fill(c.panel2.alpha(0.2))
        .border(1.0, c.edge.alpha(0.5))
        .child(prune)
        .child(limit)
}

/// The `w-12` number field. Enter or a blur saves the typed number: each save removes worktrees,
/// so half a number must not go out. It shows the typed text until a load brings another `max`
/// (see [`max_shown`]).
fn max_field<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let edit = s.field(&scoped(s, MAX)).filter(|_| typed_max(s)).cloned().unwrap_or_else(|| TextEdit::new(max_now(s)));
    let w = rem(3.0);
    let px = rem(0.375) + 1.0;
    let input = rune::text_input(&edit, code(11.0, 16.5))
        .key("worktrees-max-input")
        .label("Max worktrees")
        .single_line()
        .color(c.txt)
        .caret(c.txt, c.accent.alpha(0.3))
        .on_edit(|s: &mut S| {
            let shown = max_shown(s);
            if !disabled(s) {
                let seen = max_now(s);
                set_local(s, MAX_SEEN, json!(seen));
                let k = scoped(s, MAX);
                if s.field(&k).is_none_or(|f| f.text != shown) {
                    *s.field_mut(&k) = TextEdit::new(&shown);
                }
            }
            edit_target(s, MAX, &shown)
        })
        .on_input_key(|s: &mut S, ev, _tx: &mut Tx| {
            // Escape cancels. It also ends the focus, which would save the typed number.
            if ev.key == rune::Key::Escape {
                set_local(s, MAX_SEEN, Value::Null);
            }
            false
        })
        .on_submit(|s: &mut S, _tx: &mut Tx| commit_max(s));
    let field = framed(s, MAX, input.w(w).pl(px).pr(px + SPIN).py(rem(0.125) + 1.0).radius(rem(0.25)).align(rune::Align::Center));
    let mut wrap = row().key("worktrees-max").child(field);
    if local(s, FOCUS).and_then(Value::as_str) == Some(MAX) {
        wrap = wrap.child(spin::<S>().absolute(w - 6.0 - SPIN, 3.0));
    }
    wrap
}

/// The Chromium spin buttons of a focused number field (measured on `focus-max.ref.png`): a
/// 15x16 box of `#424242`, 3 px from the top and 6 px from the right edge, with a white 7x4
/// triangle in each half. A press on a half steps the value by 1, as in Chromium.
fn spin<S: ShellHost>() -> El {
    let half = |key: &'static str, glyph: &'static Icon, step: i64| {
        row()
            .key(key)
            .w(SPIN)
            .h(8.0)
            .center()
            .cursor(rune::Cursor::Default)
            .preserve_focus_on_press(true)
            .on_press(move |s: &mut S, _tx: &mut Tx| step_max(s, step))
            .child(icon(glyph, 8.0).key("worktrees-spin-glyph").color(Color::WHITE))
    };
    col()
        .key("worktrees-spin")
        .w(SPIN)
        .h(16.0)
        .fill(tokens::hex("#424242"))
        .child(half("worktrees-spin-up", &SPIN_UP, 1))
        .child(half("worktrees-spin-down", &SPIN_DOWN, -1))
}


static SPIN_UP: Icon = Icon { name: "worktrees-spin-up", view: 8.0, body: r#"<path fill="currentColor" d="M0.5 6H7.5L4 2Z"/>"# };
static SPIN_DOWN: Icon = Icon { name: "worktrees-spin-down", view: 8.0, body: r#"<path fill="currentColor" d="M0.5 2H7.5L4 6Z"/>"# };

/// Saves the typed limit. A text that is no new number goes back to the loaded limit.
fn commit_max<S: ShellHost>(s: &mut S) {
    if disabled(s) || !typed_max(s) {
        return;
    }
    match field_text(s, MAX, "").trim().parse::<i64>() {
        Ok(v) if v.to_string() != max_now(s) => {
            let repo = repo_of(s);
            mutate(s, "max", "/api/worktrees/max", json!({"max": v, "repo": repo}), "Saving limit...", "Limit saved");
        }
        _ => set_local(s, MAX_SEEN, Value::Null),
    }
}

/// A spin press: the field shows the new value, and React `onChange` posts it. As in a number
/// input with `min=1 max=100`, a press that cannot step inside the limits does nothing, and 50.5
/// steps to 51 or 50. A text that is no number steps from the loaded limit.
fn step_max<S: ShellHost>(s: &mut S, step: i64) {
    if disabled(s) {
        return;
    }
    let number = |text: String| text.trim().parse::<f64>().ok().filter(|n| n.is_finite());
    let Some(old) = number(max_shown(s)).or_else(|| number(max_now(s))) else { return };
    let next = old + step as f64;
    let v = if step > 0 { next.floor() } else { next.ceil() }.clamp(1.0, 100.0);
    if v == old || (v > old) != (step > 0) {
        return;
    }
    let v = v as i64;
    let k = scoped(s, MAX);
    *s.field_mut(&k) = TextEdit::new(v.to_string());
    let seen = max_now(s);
    set_local(s, MAX_SEEN, json!(seen));
    let repo = repo_of(s);
    mutate(s, "max", "/api/worktrees/max", json!({"max": v, "repo": repo}), "Saving limit...", "Limit saved");
}

/// Does the max field show its typed text? Only while the loaded `max` is the one that the last
/// edit saw. After that, the field shows the loaded `max`.
fn typed_max<S: ShellHost>(s: &S) -> bool {
    s.field(&scoped(s, MAX)).is_some() && local(s, MAX_SEEN).and_then(Value::as_str) == Some(max_now(s).as_str())
}

/// The text of the max field on screen.
fn max_shown<S: ShellHost>(s: &S) -> String {
    if typed_max(s) { field_text(s, MAX, "") } else { max_now(s) }
}

/// The loaded `max` (25 before the first load, as React `useState(25)`).
fn max_now<S: ShellHost>(s: &S) -> String {
    match load(s) {
        Load::Ready { max, .. } => max.to_string(),
        _ => "25".into(),
    }
}

/// The look of a field: `bg-panel2 border border-edge rounded focus:border-accent`. The field
/// itself carries the frame, so a press anywhere in it focuses it, as on an `<input>`. Focus is
/// kept in `worktrees.focus`, because `focus:` matches a pointer focus too.
fn framed<S: ShellHost>(s: &S, field: &'static str, input: El) -> El {
    let c = colors();
    let focused = local(s, FOCUS).and_then(Value::as_str) == Some(field);
    input
        .fill(c.panel2)
        .border(1.0, if focused { c.accent } else { c.edge })
        .no_focus_ring()
        .on_focus_change(move |s: &mut S, on: bool, _tx: &mut Tx| {
            let now = local(s, FOCUS).and_then(Value::as_str) == Some(field);
            if on {
                set_local(s, FOCUS, json!(field));
            } else if now {
                set_local(s, FOCUS, Value::Null);
                if field == MAX {
                    commit_max(s);
                }
            }
        })
}

/// The add form: branch, base and the Add button.
fn add_form<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let off = disabled(s);
    let caption = row()
        .key("worktrees-add-caption")
        .w_full()
        .px(rem(0.125))
        .child(text("ADD WORKTREE").key("worktrees-add-caption-text").font(wide(9.0, 600.0, 13.5)).color(c.faint).single_line());
    let pad = rem(0.625) + 1.0;
    let add = row()
        .key("worktrees-add")
        .role("button")
        .label("Add Worktree")
        .focusable(!off)
        .cursor(if off { rune::Cursor::Default } else { rune::Cursor::Pointer })
        .w_full()
        // React also sets `mt-1`, but the `space-y-2` of the box wins over it.
        .py(rem(0.375) + 1.0)
        .gap(rem(0.25))
        .center()
        .radius(rem(0.25))
        .fill(c.accent.alpha(0.15))
        .border(1.0, c.accent.alpha(0.3))
        .hover_fill(c.accent.alpha(0.25))
        .hover_border(c.accent.alpha(0.5))
        .hover_motion(fade(), fade())
        .preserve_focus_on_press(true)
        .on_press(|s: &mut S, _tx: &mut Tx| add(s))
        .child(icon(&PLUS, 12.0).key("worktrees-plus").color(c.accent))
        .child(text("Add Worktree").key("worktrees-add-text").font(sans(11.0, 600.0, 16.5)).color(c.accent).single_line());
    let form = col()
        .key("worktrees-add-box")
        .w_full()
        .padding(pad)
        .gap(rem(0.5))
        .radius(rem(0.5))
        .fill(c.panel2.alpha(0.25))
        .border(1.0, c.edge.alpha(0.4))
        .child(text_field::<S>(s, "branch", "BRANCH NAME", BRANCH, "", "e.g., feature-x", false))
        .child(text_field::<S>(s, "base", "BASE COMMIT-ISH", BASE, BASE_DEFAULT, "HEAD", true))
        .child(add);
    col()
        .key("worktrees-add-section")
        .w_full()
        .mt(rem(0.375))
        .child(el().key("worktrees-add-border").w_full().h(1.0).fill(c.edge.alpha(0.65)))
        .child(col().key("worktrees-add-inner").w_full().pt(rem(0.75)).gap(rem(0.5)).child(caption).child(form))
}

/// A labeled text field: `text-ui-9 uppercase tracking-wider font-medium` label (an inline label
/// on an 18 px line), then `px-2.5 py-1.5 text-ui-11`.
fn text_field<S: ShellHost>(s: &S, id: &'static str, label: &'static str, field: &'static str, default: &'static str, hint: &'static str, is_mono: bool) -> El {
    let c = colors();
    let style = if is_mono { code(11.0, 16.5) } else { sans(11.0, 400.0, 16.5) };
    let edit = s.field(&scoped(s, field)).cloned().unwrap_or_else(|| TextEdit::new(default));
    let input = rune::text_input(&edit, style)
        .key(format!("worktrees-{id}-input"))
        .label(label)
        .single_line()
        .w_full()
        .color(c.txt)
        .placeholder(hint, c.faint)
        .caret(c.txt, c.accent.alpha(0.3))
        .on_edit(move |s: &mut S| edit_target(s, field, default))
        .on_submit(|_s: &mut S, _tx: &mut Tx| {})
        .px(rem(0.625) + 1.0)
        .py(rem(0.375) + 1.0)
        .radius(rem(0.25));
    col()
        .key(format!("worktrees-{id}-group"))
        .w_full()
        .gap(rem(0.25))
        // The inline label sits on the 18 px line of the 12 px parent, on its baseline.
        .child(row().key("worktrees-label").h(18.0).pt(2.0).center_y().child(text(label).key("worktrees-label-text").font(wide(9.0, 500.0, 13.5)).color(c.faint).single_line()))
        .child(framed(s, field, input))
}

/// React `handleAddWorktree`. The form clears when the post ends ([`settle`]).
fn add<S: ShellHost>(s: &mut S) {
    let branch = field_text(s, BRANCH, "").trim().to_owned();
    if branch.is_empty() {
        set_local(s, ERROR, json!("Branch name is required"));
        return;
    }
    if disabled(s) {
        return;
    }
    let base = field_text(s, BASE, BASE_DEFAULT).trim().to_owned();
    let repo = repo_of(s);
    let mut body = json!({"branch": branch, "repo": repo});
    if !base.is_empty() {
        body["base"] = json!(base);
    }
    mutate(s, "add", "/api/worktrees/add", body, "Adding worktree...", "Worktree added successfully");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct Host {
        shell: marionette_ui::Shell,
        fields: std::collections::HashMap<String, TextEdit>,
    }

    impl ShellHost for Host {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                Action::Post { path, .. } => {
                    self.shell.posting.insert(path);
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

    /// The list can come back before the reply of a slow post: the operation still runs.
    #[test]
    fn an_operation_ends_with_the_reply_of_its_post() {
        let mut h = Host::default();
        h.shell.get.insert(LIST.into(), json!({"repo": "/Users/dev/work", "max": 25, "worktrees": []}));
        mutate(&mut h, "add", "/api/worktrees/add", json!({}), "Adding worktree...", "Added");
        let path = op(&h).unwrap().path;
        h.shell.get.insert(path, json!({}));
        assert!(disabled(&h));
        assert!(matches!(op(&h).unwrap().end(&h), End::Running));
        h.shell.posting.clear();
        assert!(matches!(op(&h).unwrap().end(&h), End::Done(_)));
    }

    /// Escape in the limit field saves nothing, and a press on a button runs that button.
    #[test]
    fn a_typed_limit_does_not_post_on_escape_or_take_a_press() {
        fn root(s: &Host, _: &mut rune::Cx<Host>) -> El {
            col().key("root").size(400.0, 600.0).child(view(s))
        }
        for (button, want) in [(None, None), (Some("worktrees-prune"), Some("/api/worktrees/prune")), (Some("worktrees-spin-up"), Some("/api/worktrees/max"))] {
            let mut h = Host::default();
            h.shell.get.insert(LIST.into(), json!({"repo": "/Users/dev/work", "max": 5, "worktrees": []}));
            let mut rt = rune::Runtime::new(h, root, (400.0, 600.0), rune::Env::new(true, 1.0));
            let mut now = 0.0;
            let mut frame = |rt: &mut rune::Runtime<Host>| {
                now += 0.5;
                rt.frame(now);
            };
            let press = |rt: &mut rune::Runtime<Host>, key: &str| {
                let (b, _) = rt.presented(key).expect(key);
                let (x, y) = (b[0] + b[2] / 2.0, b[1] + b[3] / 2.0);
                rt.pointer_move(x, y);
                rt.pointer_down(x, y);
                rt.pointer_up(x, y);
            };
            let key = |k: rune::Key| rune::KeyEvent { key: k, mods: rune::Mods::default() };
            frame(&mut rt);
            press(&mut rt, "worktrees-max-input");
            frame(&mut rt);
            rt.key(key(rune::Key::Text("3".into())));
            frame(&mut rt);
            assert!(typed_max(&rt.state) && max_shown(&rt.state) != "5", "the field took the key");
            match button {
                Some(b) => press(&mut rt, b),
                None => {
                    rt.key(key(rune::Key::Escape));
                }
            }
            frame(&mut rt);
            assert_eq!(rt.state.shell.posting.iter().map(String::as_str).collect::<Vec<_>>(), Vec::from_iter(want), "{button:?}");
            if button.is_none() {
                assert_eq!((local(&rt.state, FOCUS), max_shown(&rt.state).as_str()), (None, "5"));
            }
        }
    }

    #[test]
    fn a_spin_press_stays_in_the_limits() {
        for (max, step, want) in [(100, 1, "100"), (1, -1, "1"), (i64::MAX, 1, "9223372036854775807"), (99, 1, "100")] {
            let mut h = Host::default();
            h.shell.get.insert(LIST.into(), json!({"repo": "/Users/dev/work", "max": max, "worktrees": []}));
            step_max(&mut h, step);
            assert_eq!((max_shown(&h).as_str(), h.shell.posting.is_empty()), (want, max != 99));
        }
    }

    #[test]
    fn a_spin_press_steps_from_the_typed_number() {
        for (typed, step, want) in [("50.5", 1, "51"), ("50.5", -1, "50"), (" 7 ", 1, "8"), ("", 1, "26"), ("5x", -1, "24"), ("inf", 1, "26"), ("0.5", -1, "0.5"), ("1e9", -1, "100")] {
            let mut h = Host::default();
            h.shell.get.insert(LIST.into(), json!({"repo": "/Users/dev/work", "max": 25, "worktrees": []}));
            let k = scoped(&h, MAX);
            *h.field_mut(&k) = TextEdit::new(typed);
            set_local(&mut h, MAX_SEEN, json!("25"));
            step_max(&mut h, step);
            assert_eq!(max_shown(&h), want, "{typed:?} {step}");
        }
    }

    #[test]
    fn a_failed_post_reads_as_in_react() {
        let p = "/api/worktrees/add";
        assert_eq!(reason(p, &format!("{p}: HTTP 409: branch exists")), "branch exists");
        assert_eq!(reason(p, &format!("{p}: HTTP 502: not JSON (bad): <html>")), "/api/worktrees/add -> 502");
        assert_eq!(reason(p, &format!("POST {p}: connection refused")), "connection refused");
    }

    #[test]
    fn encodes_like_encode_uri_component() {
        assert_eq!(encode("/Users/dev/work/a b"), "%2FUsers%2Fdev%2Fwork%2Fa%20b");
    }
}
