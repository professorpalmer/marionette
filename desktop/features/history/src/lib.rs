//! The History panel of the right board (React `components/CheckpointsPane.tsx`).
//!
//! The app draws this view in the board card of tab [`TAB`]. While the card is open, the app
//! fetches each [`WANTS`] path when the card opens and again every [`POLL_MS`] (0: only once).
//!
//! Sizes: Tailwind spacing is rem (`tokens::rem`), `text-ui-*` sizes are px. Each box with a
//! CSS border uses `border_layout`, so its padding is the CSS padding.
//!
//! The result of a snapshot or a restore is the reply of its post (`Shell::posted`). The app
//! fetches the list again when the reply comes, as React `fetchCheckpoints` after a success.

mod clock;
mod scroll;

use std::borrow::Cow;

use marionette_ui::tokens::{self, colors, mono, rem, ui};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Anim, Curve, Easing, El, Icon, TextEdit, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The board tab id of this panel (`marionette_ui::board::TABS`).
pub const TAB: &str = "checkpoints";

/// `api.getCheckpoints()`: the checkpoints of the active session. `s={session}` (the backend
/// ignores it) gives each session its own list, so the list of the old session does not show
/// after a switch.
const LIST: &str = "/api/checkpoints?s={session}";
/// `api.getWorkspace()`: the repo of the scope key.
const WORKSPACE: &str = "/api/workspace";
const DIFF: &str = "/api/checkpoints/diff";
const SNAPSHOT: &str = "/api/checkpoints/snapshot";
const RESTORE: &str = "/api/checkpoints/restore";

/// The `GET` paths that this panel reads (`{session}` is the active session).
pub const WANTS: &[&str] = &[LIST, WORKSPACE];

/// React fetches on mount, on a scope change, on focus and after a repo change. It does not poll.
pub const POLL_MS: u64 = 0;
/// The poll while no session runs a turn: the same as `POLL_MS`.
pub const IDLE_POLL_MS: u64 = POLL_MS;

/// Local keys. Each value carries the scope key (repo and session) that it belongs to, so a
/// project or session change shows a clean panel, as React `clearLocalState` does.
const OPEN: &str = "history.open";
/// The last snapshot and the last restore or undo. They can run at the same time. `at` is the wall
/// time at which the success effects ran.
const SNAPSHOT_OP: &str = "history.op.snapshot";
const RESTORE_OP: &str = "history.op.restore";
const SEQ: &str = "history.seq";
const GEN: &str = "history.generation";
const FOCUS: &str = "history.focus";
/// The number of the last workspace mutation that made the diffs stale.
const MUTATION: &str = "history.mutation";
/// The retry of a list read that failed while the backend starts:
/// `{"path", "attempt", "due", "seq", "fired"}`. `seq` is the reply count of the failed read.
const RETRY: &str = "history.retry";
/// React retries a transient failure 5 times, after 350 ms times the attempt number.
const RETRIES: u64 = 5;
const RETRY_STEP_S: f64 = 0.35;
/// The marker fetch of the last refresh press.
const REFRESHING: &str = "history.refreshing";
/// The width of the unified diff box, for the hand-made `break-all` wrap.
const DIFF_W: &str = "history.diffw";
/// The height of the lines of one diff (`history.diffh.<id>`), to know if the box scrolls.
const DIFF_H: &str = "history.diffh";
/// The text field of the snapshot label.
const LABEL: &str = "history.label";

/// React shows its tooltips with the `title` attribute. In a macOS window Rune shows `.help` as
/// the AppKit tooltip too, with the system delay, and neither appears in a window capture. Where
/// Rune draws the box itself (other systems, the headless parity snapshot), its default delay is
/// 0.5 s, and the box covers the panel in a hover state. This delay keeps the drawn box for a
/// pointer that rests, as a native tooltip waits, and is longer than the longest rest in a
/// parity capture (1.7 s in `diff-hide-hover`: a click, then a move to the same point).
const HELP_DELAY_S: f64 = 2.0;

/// React clears "Snapshot created" after 3 s.
const SNAPSHOT_NOTICE_S: f64 = 3.0;

/// `max-w-[180px]` of a file path, `max-h-[120px]` of the file list, `max-h-[180px]` of the diff.
const PATH_MAX_W: f32 = 180.0;
const FILES_MAX_H: f32 = 120.0;
const DIFF_MAX_H: f32 = 180.0;

static HISTORY: Icon = Icon {
    name: "lucide-history",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/></g>"#,
};
static REFRESH: Icon = Icon {
    name: "lucide-refresh-cw",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></g>"#,
};
static EYE: Icon = Icon {
    name: "lucide-eye",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/></g>"#,
};
static EYE_OFF: Icon = Icon {
    name: "lucide-eye-off",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/></g>"#,
};
/// `Play` with `fill-accent/20`: the CSS fill wins over the `fill="none"` of the SVG.
static PLAY: Icon = Icon {
    name: "lucide-play-fill",
    view: 24.0,
    body: r#"<g fill="currentColor" fill-opacity="0.2" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z"/></g>"#,
};
static SHIELD_ALERT: Icon = Icon {
    name: "lucide-shield-alert",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="M12 8v4"/><path d="M12 16h.01"/></g>"#,
};
static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></g>"#,
};

// ---------------------------------------------------------------------------------------------
// Text styles. The pane is `text-xs` (0.75 rem on a 1 rem line). `text-ui-N` sets only the size,
// so the line height stays 1 rem unless a `leading-*` class sets it.

fn tracking() -> f32 {
    rem(0.0040625)
}
fn line() -> f32 {
    rem(1.0)
}
fn sans(size: f32, weight: f32, lh: f32) -> TextStyle {
    ui(size, weight).lh(lh).tracking(tracking())
}
fn code(size: f32, weight: f32, lh: f32) -> TextStyle {
    // Rune draws SF Mono 0.0155 em wider than Chrome draws `ui-monospace` (measured at 10 px).
    mono(size, weight).lh(lh).tracking(tracking() - 0.0155 * size)
}

/// `transition-colors` with `duration-fast` and the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// `animate-spin`: one turn each second.
fn spin() -> rune::LoopSpec {
    rune::LoopSpec::rotation(1.0)
}

/// `rounded`: 0.25 rem.
fn radius() -> f32 {
    rem(0.25)
}

// ---------------------------------------------------------------------------------------------
// Data.

/// One row of `GET /api/checkpoints`.
#[derive(Clone)]
struct Checkpoint {
    id: String,
    label: String,
    trigger: String,
    timestamp: f64,
}

impl Checkpoint {
    fn from_api(v: &Value) -> Option<Self> {
        let s = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
        Some(Self { id: v.get("id")?.as_str()?.to_owned(), label: s("label"), trigger: s("trigger"), timestamp: v.get("timestamp").and_then(Value::as_f64).unwrap_or(0.0) })
    }
}

/// The list newest first (React sorts by `timestamp`, descending).
fn rows(v: Option<&Value>) -> Option<Vec<Checkpoint>> {
    let mut list: Vec<Checkpoint> = v?.as_array()?.iter().filter_map(Checkpoint::from_api).collect();
    list.sort_by(|a, b| b.timestamp.total_cmp(&a.timestamp));
    Some(list)
}

/// React `scopeKey`: the repo of `/api/workspace` and the active session.
fn scope<S: ShellHost>(s: &S) -> String {
    let repo = s.shell().get(WORKSPACE).and_then(|w| w.get("repo")).and_then(Value::as_str).unwrap_or("");
    format!("{}::{}", if repo.is_empty() { "__none__" } else { repo }, s.shell().active.as_deref().unwrap_or("__none__"))
}

/// A local value, if it belongs to the current scope.
fn scoped<'a, S: ShellHost>(s: &'a S, key: &str) -> Option<&'a Value> {
    let v = s.shell().local(key)?;
    (v.get("scope").and_then(Value::as_str) == Some(scope(s).as_str())).then_some(v)
}

/// The rows whose diff is open.
fn open_ids<S: ShellHost>(s: &S) -> Vec<String> {
    scoped(s, OPEN).and_then(|v| v.get("ids")).and_then(Value::as_array).map(|a| a.iter().filter_map(|x| x.as_str().map(str::to_owned)).collect()).unwrap_or_default()
}

/// The diff generation. A change of the workspace makes every cached diff stale (React
/// `invalidateDiffs`), so it moves the diffs of each scope to new paths.
fn diff_gen<S: ShellHost>(s: &S) -> u64 {
    s.shell().local(GEN).and_then(Value::as_u64).unwrap_or(0)
}

/// `/api/checkpoints/diff?id=...` of `id` at generation `generation`.
fn diff_path(id: &str, generation: u64) -> String {
    let base = format!("{DIFF}?id={}", encode(id));
    if generation == 0 { base } else { format!("{base}&gen={generation}") }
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

/// React `formatTrigger`.
fn trigger_name(t: &str) -> String {
    match t {
        "write_file" => "Write File",
        "swarm_patch" => "Swarm Patch",
        "manual" => "Manual",
        "restore_checkpoint" => "Pre-Restore",
        other => other,
    }
    .to_uppercase()
}

// ---------------------------------------------------------------------------------------------
// Operations: snapshot, restore and undo.

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Snapshot,
    Restore,
    Undo,
}

/// A sent operation (React `isCreatingSnapshot`, `isRestoring`, `success` and `error`).
struct Op {
    kind: Kind,
    /// The restored checkpoint (empty for a snapshot).
    id: String,
    label: String,
    /// The wall time of the reply, after the success effects ran.
    at: Option<f64>,
}

enum Outcome {
    Pending,
    Done { text: String, undo: Option<String> },
    Failed(String),
}

fn op_key(path: &str) -> &'static str {
    if path == SNAPSHOT { SNAPSHOT_OP } else { RESTORE_OP }
}

/// The last operation of the current scope that posted to `path`.
fn op<S: ShellHost>(s: &S, path: &str) -> Option<Op> {
    let v = scoped(s, op_key(path))?;
    let f = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
    let kind = match v.get("kind").and_then(Value::as_str)? {
        "snapshot" => Kind::Snapshot,
        "restore" => Kind::Restore,
        _ => Kind::Undo,
    };
    Some(Op { kind, id: f("id"), label: f("label"), at: v.get("at").and_then(Value::as_f64) })
}

impl Op {
    fn path(&self) -> &'static str {
        if self.kind == Kind::Snapshot { SNAPSHOT } else { RESTORE }
    }

    /// The result from the reply of the post (`Shell::posted`).
    fn outcome<S: ShellHost>(&self, s: &S) -> Outcome {
        let fallback = if self.kind == Kind::Snapshot { "Failed to create snapshot" } else { "Restore failed" };
        if s.shell().is_posting(self.path()) {
            return Outcome::Pending;
        }
        let v = match s.shell().posted(self.path()) {
            None => return Outcome::Pending,
            Some(Err(e)) => return Outcome::Failed(error_message(e).unwrap_or_else(|| fallback.to_owned())),
            Some(Ok(v)) => v,
        };
        if v.get("ok").and_then(Value::as_bool) != Some(true) {
            return Outcome::Failed(fallback.to_owned());
        }
        // React `res.auto_snapshot_id || undefined`: no Undo without the auto-snapshot.
        let undo = v.get("auto_snapshot_id").and_then(Value::as_str).filter(|x| !x.is_empty()).map(str::to_owned);
        match self.kind {
            Kind::Snapshot => Outcome::Done { text: "Snapshot created".into(), undo: None },
            Kind::Restore => Outcome::Done { text: format!("Restored \"{}\".", self.label), undo },
            Kind::Undo => Outcome::Done { text: "Restore undone.".into(), undo },
        }
    }
}

/// React `err.message`: the `error` of the reply body for an HTTP error, else the transport
/// text. The client writes `"<path>: HTTP <status>: <error>"`.
fn error_message(e: &str) -> Option<String> {
    let msg = match e.find(": HTTP ") {
        Some(i) => {
            let rest = &e[i + 7..];
            rest.find(": ").map_or(rest, |j| &rest[j + 2..])
        }
        None => e,
    };
    let msg = msg.trim();
    (!msg.is_empty()).then(|| msg.to_owned())
}

/// React `isTransientHarnessConnError`: the backend is not listening for a moment.
fn transient(e: &str) -> bool {
    let e = e.to_lowercase();
    ["econnrefused", "econnreset", "epipe", "etimedout", "socket hang up", "connection refused", "connection reset", "broken pipe", "timed out"]
        .iter()
        .any(|k| e.contains(k))
}

/// The restore that runs now (React `isRestoring`): empty when another chat runs it. The replies
/// are stored by path, so a second restore waits for the first one in any chat.
fn restoring<S: ShellHost>(s: &S) -> Option<String> {
    s.shell().is_posting(RESTORE).then(|| op(s, RESTORE).map(|o| o.id).unwrap_or_default())
}

fn creating<S: ShellHost>(s: &S) -> bool {
    s.shell().is_posting(SNAPSHOT)
}

fn next_seq<S: ShellHost>(s: &mut S) -> u64 {
    let n = s.shell().local(SEQ).and_then(Value::as_u64).unwrap_or(0) + 1;
    s.act(Action::Local(SEQ.into(), json!(n)));
    n
}

/// Posts. The app fetches the list again when the reply comes (React `fetchCheckpoints`).
fn send<S: ShellHost>(s: &mut S, kind: Kind, id: &str, label: &str, path: &str, body: Value) {
    apply_done(s);
    // The notice of an operation that ended goes away.
    let other = if path == SNAPSHOT { RESTORE } else { SNAPSHOT };
    if !s.shell().is_posting(other) {
        s.act(Action::Local(op_key(other).into(), Value::Null));
    }
    let sc = scope(s);
    let name = match kind {
        Kind::Snapshot => "snapshot",
        Kind::Restore => "restore",
        Kind::Undo => "undo",
    };
    s.act(Action::Local(op_key(path).into(), json!({"scope": sc, "kind": name, "id": id, "label": label})));
    s.act(Action::Post { path: path.into(), body });
}

/// Runs in each poll of the app, also while the card is closed: the effects of an operation
/// that worked, once (see [`apply_done`]), the reads of the diffs after a change of the
/// workspace, and the retry of the list read. True when the view must draw again.
pub fn sync<S: ShellHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let mut changed = apply_done(s);
    changed |= follow_mutations(s);
    changed |= retry(s, now, tx);
    changed
}

/// React `invalidateDiffs` on `harness-repo-mutated`: drops the cached diffs and reads the open
/// ones again. A closed card has no open diff in React.
fn follow_mutations<S: ShellHost>(s: &mut S) -> bool {
    let last = s.shell().mutations.last().map_or(0, |m| m.seq);
    if last <= s.shell().local(MUTATION).and_then(Value::as_u64).unwrap_or(0) {
        return false;
    }
    s.act(Action::Local(MUTATION.into(), json!(last)));
    let sh = s.shell();
    let old: Vec<String> = sh.get.keys().chain(sh.get_errors.keys()).filter(|k| k.starts_with(DIFF)).cloned().collect();
    for path in old {
        s.act(Action::ForgetGet(path));
    }
    let generation = diff_gen(s) + 1;
    s.act(Action::Local(GEN.into(), json!(generation)));
    let open = if s.shell().board.shows(TAB) { open_ids(s) } else { Vec::new() };
    if open.is_empty() {
        // Diffs that no read follows, also those of another scope.
        s.act(Action::Local(OPEN.into(), Value::Null));
    }
    for id in open {
        s.act(Action::Refresh(diff_path(&id, generation)));
    }
    true
}

/// The backoff of React `fetchCheckpoints(attempt)`, while the card shows. A failure that follows
/// a retry counts on; any other failure starts at 1.
fn retry<S: ShellHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let sh = s.shell();
    let (path, seq) = (sh.expand(LIST), sh.get_seq(LIST));
    let prev = sh.local(RETRY).filter(|v| v.is_object()).cloned();
    if !sh.board.shows(TAB) || !sh.get_error(LIST).is_some_and(transient) {
        if prev.is_some() {
            s.act(Action::Local(RETRY.into(), Value::Null));
        }
        return prev.is_some();
    }
    let prev = prev.filter(|p| p["path"] == path.as_str());
    let attempt = prev.as_ref().and_then(|p| p["attempt"].as_u64()).unwrap_or(0);
    let fired = prev.as_ref().is_some_and(|p| p["fired"] == true);
    if let Some(mut p) = prev.filter(|p| p["seq"] == seq) {
        if attempt > RETRIES || fired {
            return false;
        }
        let due = p["due"].as_f64().unwrap_or(now);
        if now < due {
            tx.wake_at(due);
            return false;
        }
        p["fired"] = json!(true);
        s.act(Action::Local(RETRY.into(), p));
        s.act(Action::Refresh(LIST.into()));
        return true;
    }
    let attempt = if fired { attempt + 1 } else { 1 };
    let due = now + RETRY_STEP_S * attempt as f64;
    s.act(Action::Local(RETRY.into(), json!({"path": path, "attempt": attempt, "due": due, "seq": seq, "fired": false})));
    if attempt <= RETRIES {
        tx.wake_at(due);
    }
    true
}

/// Does a retry of the last list failure wait or run (React stays in the loading state)?
fn retrying<S: ShellHost>(s: &S) -> bool {
    let sh = s.shell();
    sh.get_error(LIST).is_some()
        && sh.local(RETRY).is_some_and(|p| p["path"] == sh.expand(LIST).as_str() && p["seq"] == sh.get_seq(LIST) && p["attempt"].as_u64().is_some_and(|a| a <= RETRIES))
}

/// The effects of each operation that worked, once: React clears the label after a snapshot and
/// sends `harness-repo-mutated` after a restore (see [`follow_mutations`]). It reads the operation
/// of any scope: React runs the effects in the promise of the post, so a switch of session or
/// project before the reply does not stop them. The label belongs to the scope of the operation,
/// so a scope that changed keeps it. True when an effect ran.
fn apply_done<S: ShellHost>(s: &mut S) -> bool {
    let mut changed = false;
    for path in [SNAPSHOT, RESTORE] {
        let sh = s.shell();
        let Some(mut raw) = sh.local(op_key(path)).filter(|v| v.is_object() && v.get("at").is_none()).cloned() else { continue };
        let ok = matches!(sh.posted(path), Some(Ok(r)) if r.get("ok").and_then(Value::as_bool) == Some(true));
        if sh.is_posting(path) || !ok {
            continue;
        }
        changed = true;
        let same_scope = raw.get("scope").and_then(Value::as_str) == Some(scope(s).as_str());
        raw["at"] = json!(sh.now);
        s.act(Action::Local(op_key(path).into(), raw));
        if path == RESTORE {
            // React `runRestore`: `harness-repo-mutated`, so open editors read their files again.
            s.act(Action::Mutated(None));
        } else if same_scope {
            *s.field_mut(LABEL) = TextEdit::new("");
        }
    }
    changed
}

/// React `handleCreateSnapshot`.
fn snapshot<S: ShellHost>(s: &mut S) {
    let label = s.field(LABEL).map(|f| f.text.trim().to_owned()).unwrap_or_default();
    if label.is_empty() || creating(s) {
        return;
    }
    send(s, Kind::Snapshot, "", "", SNAPSHOT, json!({"label": label}));
}

/// React `runRestore`. No confirm step: the auto-snapshot of the restore is the undo.
fn restore<S: ShellHost>(s: &mut S, kind: Kind, id: &str, label: &str) {
    if restoring(s).is_some() {
        return;
    }
    send(s, kind, id, label, RESTORE, json!({"id": id}));
}

/// React `toggleDiff`.
fn toggle_diff<S: ShellHost>(s: &mut S, id: &str) {
    let mut ids = open_ids(s);
    let was_open = ids.iter().any(|x| x == id);
    if was_open {
        ids.retain(|x| x != id);
    } else {
        ids.push(id.to_owned());
    }
    let sc = scope(s);
    s.act(Action::Local(OPEN.into(), json!({"scope": sc, "ids": ids})));
    let path = diff_path(id, diff_gen(s));
    if !was_open && !s.shell().get.contains_key(&path) {
        s.act(Action::Refresh(path));
    }
}

/// Is a list fetch in flight (React `isLoading`)? Before the first reply, while a retry waits, or
/// until the marker fetch of the last refresh press comes back. The worker thread runs fetches in order, so the
/// marker comes after the list.
fn loading<S: ShellHost>(s: &S) -> bool {
    let sh = s.shell();
    if sh.get(LIST).is_none() && sh.get_error(LIST).is_none() || retrying(s) {
        return true;
    }
    let marker = scoped(s, REFRESHING).and_then(|v| v.get("marker")).and_then(Value::as_str);
    marker.is_some_and(|m| !sh.get.contains_key(m) && sh.get_error(m).is_none())
}

/// React `fetchCheckpoints` from the refresh button: it clears the error, not the success.
fn refresh<S: ShellHost>(s: &mut S) {
    if loading(s) {
        return;
    }
    for path in [SNAPSHOT, RESTORE] {
        if op(s, path).is_some_and(|o| matches!(o.outcome(s), Outcome::Failed(_))) {
            s.act(Action::Local(op_key(path).into(), Value::Null));
        }
    }
    let sc = scope(s);
    let marker = format!("{}&refresh={}", s.shell().expand(LIST), next_seq(s));
    s.act(Action::Local(REFRESHING.into(), json!({"scope": sc, "marker": marker})));
    s.act(Action::Refresh(LIST.into()));
    s.act(Action::Refresh(marker));
}

/// The error of the last list fetch, as React words it. A fetch in flight clears it.
fn list_error<S: ShellHost>(s: &S) -> Option<String> {
    if loading(s) {
        return None;
    }
    let e = s.shell().get_error(LIST)?;
    Some(if transient(e) { "Harness briefly unavailable \u{2014} click refresh".to_owned() } else { error_message(e).unwrap_or_else(|| "Failed to fetch checkpoints".to_owned()) })
}

// ---------------------------------------------------------------------------------------------
// View.

/// The panel body. It fills the card below the card header.
pub fn view<S: ShellHost>(s: &S) -> El {
    let mut body = col().key("history-panel").w_full().h_full().child(header(s));
    let mut error = list_error(s);
    let mut success = None;
    // Both can end while the other one shows: the restore wins, because it holds the Undo.
    for o in [SNAPSHOT, RESTORE].into_iter().filter_map(|path| op(s, path)) {
        match o.outcome(s) {
            Outcome::Pending => {}
            // The operation is newer than the list fetch, so its error wins the one slot.
            Outcome::Failed(msg) => error = Some(msg),
            Outcome::Done { text, undo } => success = Some((o, text, undo)),
        }
    }
    if let Some(msg) = error {
        body = body.child(error_notice(&msg));
    }
    if let Some((o, text, undo)) = success {
        let hidden = o.kind == Kind::Snapshot && notice_over(s, &o);
        // The success effects run in `sync`, not here: the card can close before the reply.
        if !hidden {
            body = body.child(success_notice::<S>(s, &text, undo));
        }
    }
    body.child(list(s))
}

/// Did the 3 s of "Snapshot created" end? React starts its timer at the reply.
fn notice_over<S: ShellHost>(s: &S, o: &Op) -> bool {
    o.at.is_some_and(|at| s.shell().now - at > SNAPSHOT_NOTICE_S)
}

/// `px-2 py-1.5 border-b`: the History icon, the snapshot form and the refresh button.
fn header<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let busy = creating(s);
    let label = s.field(LABEL).map(|f| f.text.trim().to_owned()).unwrap_or_default();
    let focused = s.shell().local(FOCUS).and_then(Value::as_bool).unwrap_or(false);
    let edit = s.field(LABEL).cloned().unwrap_or_default();
    let input = rune::text_input(&edit, sans(11.0, 400.0, line()))
        .key("history-label")
        .label("Snapshot label")
        .help_delay(HELP_DELAY_S).help("Auto-snapshots are taken before agent edits and swarm patches. Restores are fully undoable.")
        .single_line()
        .color(c.txt)
        .placeholder("Snapshot label...", c.faint)
        .caret(c.txt, c.accent.alpha(0.3))
        .on_edit(|s: &mut S| s.field_mut(LABEL))
        .on_submit(|s: &mut S, _tx: &mut Tx| snapshot(s))
        .disabled(busy)
        .grow(1.0)
        .min_w(0.0)
        .shrink()
        .px(rem(0.375))
        .py(rem(0.125))
        .radius(radius())
        .fill(c.panel2.alpha(0.4))
        .border(1.0, if focused { c.accent.alpha(0.5) } else { c.edge.alpha(0.6) })
        .border_layout()
        .no_focus_ring()
        .on_focus_change(|s: &mut S, on: bool, _tx: &mut Tx| s.act(Action::Local(FOCUS.into(), json!(on))));
    let can_snap = !busy && !label.is_empty();
    let snap = row()
        .key("history-snap")
        .role("button")
        .label("Snap")
        .focusable(can_snap)
        .cursor(if can_snap { rune::Cursor::Pointer } else { rune::Cursor::NotAllowed })
        .px(rem(0.5))
        .py(rem(0.125))
        .radius(radius())
        .fill(c.accent.alpha(0.1))
        .hover_fill(c.accent.alpha(0.2))
        .border(1.0, c.accent.alpha(0.2))
        .border_layout()
        .hover_motion(fade(), fade())
        .opacity(if can_snap { 1.0 } else { 0.4 })
        .on_press(|s: &mut S, _tx: &mut Tx| {
            // A press on the button takes the focus from the field, as in the browser.
            s.act(Action::Local(FOCUS.into(), json!(false)));
            snapshot(s);
        })
        .child(text(if busy { "..." } else { "Snap" }).key("history-snap-text").font(sans(11.0, 500.0, line())).color(c.accent).single_line());
    let form = row().key("history-form").grow(1.0).min_w(0.0).shrink().gap(rem(0.25)).center_y().child(input).child(snap);
    // `disabled={isLoading}` with no disabled style: the hover colors stay, the press does
    // nothing, and the icon spins (`animate-spin`).
    let fetching = loading(s);
    let mut refresh_icon = icon(&REFRESH, 11.0).key("history-refresh-icon").color(c.faint).group_color(c.muted);
    if fetching {
        refresh_icon = refresh_icon.looping(spin());
    }
    let refresh_btn = el()
        .key("history-refresh")
        .role("button")
        .label("Refresh checkpoints")
        .help_delay(HELP_DELAY_S).help("Refresh checkpoints")
        .focusable(!fetching)
        .cursor(if fetching { rune::Cursor::Default } else { rune::Cursor::Pointer })
        .padding(rem(0.125))
        .radius(radius())
        .hover_fill(c.edge.alpha(0.5))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(|s: &mut S, _tx: &mut Tx| refresh(s))
        .child(refresh_icon);
    let bar = row()
        .key("history-header-row")
        .w_full()
        .px(rem(0.5))
        .py(rem(0.375))
        .gap(rem(0.375))
        .center_y()
        .child(icon(&HISTORY, 12.0).key("history-icon").color(c.accent))
        .child(form)
        .child(refresh_btn);
    col().key("history-header").w_full().child(bar).child(el().key("history-header-border").w_full().h(1.0).fill(marionette_ui::tokens::panel_border()))
}

/// `mx-2 mt-1.5 p-1.5 border rounded flex items-start gap-1.5 text-ui-10`, in risk.
fn error_notice(msg: &str) -> El {
    let c = colors();
    let inner = row()
        .key("history-error-box")
        .role("alert")
        .grow(1.0)
        .padding(rem(0.375))
        .gap(rem(0.375))
        .items_start()
        .radius(radius())
        .fill(c.risk.alpha(0.1))
        .border(1.0, c.risk.alpha(0.2))
        .border_layout()
        .child(el().key("history-error-icon-box").pt(rem(0.125)).child(icon(&SHIELD_ALERT, 12.0).key("history-error-icon").color(c.risk)))
        .child(text(msg.to_owned()).key("history-error-text").font(sans(10.0, 400.0, 13.75)).color(c.risk).wrap().grow(1.0).min_w(0.0).shrink());
    row().key("history-error").w_full().px(rem(0.5)).pt(rem(0.375)).child(inner)
}

fn success_notice<S: ShellHost>(s: &S, msg: &str, undo: Option<String>) -> El {
    let c = colors();
    let mut inner = row()
        .key("history-success-box")
        .role("status")
        .grow(1.0)
        .padding(rem(0.375))
        .gap(rem(0.375))
        .items_start()
        .radius(radius())
        .fill(c.accent2.alpha(0.1))
        .border(1.0, c.accent2.alpha(0.2))
        .border_layout()
        .child(el().key("history-success-icon-box").pt(rem(0.125)).child(icon(&CHECK, 12.0).key("history-success-icon").color(c.accent)))
        .child(text(msg.to_owned()).key("history-success-text").font(sans(10.0, 400.0, 13.75)).color(c.accent).wrap().grow(1.0).min_w(0.0).shrink());
    if let Some(id) = undo {
        let enabled = restoring(s).is_none();
        inner = inner.child(
            row()
                .key("history-undo")
                .role("button")
                .label("Undo")
                .focusable(enabled)
                .cursor(if enabled { rune::Cursor::Pointer } else { rune::Cursor::Default })
                .px(rem(0.375))
                .py(1.0)
                .radius(radius())
                .border(1.0, c.accent.alpha(0.3))
                .border_layout()
                .hover_fill(c.accent.alpha(0.1))
                .opacity(if enabled { 1.0 } else { 0.4 })
                .on_press(move |s: &mut S, _tx: &mut Tx| restore(s, Kind::Undo, &id, ""))
                .child(text("Undo").key("history-undo-text").font(sans(10.0, 400.0, line())).color(c.accent).single_line()),
        );
    }
    row().key("history-success").w_full().px(rem(0.5)).pt(rem(0.375)).child(inner)
}

/// The scroll box: `flex-1 overflow-y-auto p-1.5 space-y-1`.
fn list<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let pad = rem(0.375);
    let mut content = col().key("history-list").w_full().padding(pad).gap(rem(0.25));
    // React keeps the last list when a fetch fails, and shows Loading only while a fetch runs
    // with no rows.
    let list = rows(s.shell().get(LIST)).unwrap_or_default();
    match Some(list).filter(|l| !(l.is_empty() && loading(s))) {
        None => {
            content = content.child(
                row()
                    .key("history-loading")
                    .w_full()
                    .py(rem(2.0))
                    .center()
                    .child(text("Loading restore points...").key("history-loading-text").font(sans(rem(0.75), 400.0, line())).color(c.faint).single_line()),
            );
        }
        Some(list) if list.is_empty() => {
            content = content.child(
                col()
                    .key("history-empty")
                    .w_full()
                    .py(rem(3.0))
                    .gap(rem(0.25))
                    .center()
                    .child(text("No restore points available yet.").key("history-empty-title").font(sans(rem(0.75), 400.0, line())).color(c.faint).single_line())
                    .child(text("Edits from the agent will create checkpoints here.").key("history-empty-note").font(sans(10.0, 400.0, line())).color(c.faint).single_line()),
            );
        }
        Some(list) => {
            let busy = restoring(s);
            let open = open_ids(s);
            let generation = diff_gen(s);
            for cp in &list {
                let expanded = open.iter().any(|x| x == &cp.id);
                content = content.child(checkpoint_row::<S>(s, cp, busy.as_deref(), expanded, generation));
            }
        }
    }
    scroll::scroller("history-scroll", content, None)
}

/// One row: label and trigger, id and time, Diff and Restore, then the diff when open.
fn checkpoint_row<S: ShellHost>(s: &S, cp: &Checkpoint, busy: Option<&str>, expanded: bool, generation: u64) -> El {
    let c = colors();
    let badge = row()
        .key("history-trigger")
        .px(rem(0.25))
        .py(1.0)
        .radius(radius())
        .fill(c.panel2.alpha(0.3))
        .border(1.0, c.edge.alpha(0.6))
        .border_layout()
        .child(text(trigger_name(&cp.trigger)).key("history-trigger-text").font(sans(8.0, 600.0, line()).tracking(0.2)).color(c.faint).single_line());
    let top = row()
        .key("history-top")
        .w_full()
        .gap(rem(0.375))
        .center_y()
        .child(text(cp.label.clone()).key("history-label-text").font(sans(11.0, 500.0, 15.125)).color(c.txt).help_delay(HELP_DELAY_S).help(cp.label.clone()).single_line().truncate().grow(1.0).min_w(0.0).shrink())
        .child(badge);
    let short: String = cp.id.chars().take(8).collect();
    let meta = row()
        .key("history-meta")
        .w_full()
        .center_y()
        .child(text(short).key("history-id").font(code(9.0, 400.0, line())).color(c.faint).single_line())
        .child(el().key("history-meta-space").grow(1.0))
        .child(text(clock::format_time(cp.timestamp)).key("history-time").font(sans(9.0, 400.0, line())).color(c.faint).single_line());
    let id = cp.id.clone();
    let diff_btn = row()
        .key("history-diff-btn")
        .role("button")
        .label(if expanded { "Hide diff" } else { "View diff" })
        .help_delay(HELP_DELAY_S).help(if expanded { "Hide diff" } else { "View diff" })
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .px(rem(0.375))
        .py(rem(0.125))
        .gap(rem(0.25))
        .center_y()
        .radius(radius())
        .fill(c.panel2.alpha(0.3))
        .hover_fill(c.panel2.alpha(0.5))
        .border(1.0, c.edge.alpha(0.6))
        .border_layout()
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| toggle_diff(s, &id))
        .child(icon(if expanded { &EYE_OFF } else { &EYE }, 10.0).key("history-diff-icon").color(c.muted).group_color(c.txt))
        .child(text("Diff").key("history-diff-text").font(sans(10.0, 500.0, line())).color(c.muted).group_color(c.txt).single_line());
    let pending = busy == Some(cp.id.as_str());
    let enabled = busy.is_none();
    let (id, label) = (cp.id.clone(), cp.label.clone());
    let mut restore_btn = row()
        .key("history-restore")
        .role("button")
        .label("Restore")
        .focusable(enabled)
        .cursor(if enabled { rune::Cursor::Pointer } else { rune::Cursor::Default })
        .grow(1.0)
        .px(rem(0.375))
        .py(rem(0.125))
        .gap(rem(0.25))
        .center()
        .radius(radius())
        .fill(c.accent.alpha(0.05))
        .border(1.0, c.accent.alpha(0.25))
        .border_layout()
        .opacity(if enabled { 1.0 } else { 0.4 })
        .on_press(move |s: &mut S, _tx: &mut Tx| restore(s, Kind::Restore, &id, &label))
        .child(icon(&PLAY, 10.0).key("history-play").color(c.accent))
        .child(text(if pending { "Restoring..." } else { "Restore" }).key("history-restore-text").font(sans(10.0, 500.0, line())).color(c.accent).single_line());
    if enabled {
        restore_btn = restore_btn.hover_fill(c.accent.alpha(0.15)).hover_border(c.accent.alpha(0.4)).hover_motion(fade(), fade());
    }
    let actions = row().key("history-actions").w_full().gap(rem(0.25)).child(diff_btn).child(restore_btn);
    let mut card = col()
        .key(format!("history-row-{}", cp.id))
        .w_full()
        .px(rem(0.375))
        .py(rem(0.25))
        .gap(rem(0.125))
        .radius(radius())
        .fill(c.panel2.alpha(0.3))
        .hover_fill(c.panel2.alpha(0.5))
        .border(1.0, c.edge.alpha(0.6))
        .border_layout()
        .hover_motion(fade(), fade())
        .child(top)
        .child(meta)
        .child(actions);
    if expanded {
        card = card.child(diff_section(s, &cp.id, generation));
    }
    card
}

/// `mt-2 border-t border-edge/30 pt-2`: the loading line, the error, or the files and the diff.
fn diff_section<S: ShellHost>(s: &S, id: &str, generation: u64) -> El {
    let c = colors();
    let inner = match diff_reply(s, &diff_path(id, generation)) {
        None => row()
            .key("history-diff-loading")
            .w_full()
            .py(rem(0.5))
            .gap(rem(0.5))
            .center_y()
            .child(icon(&REFRESH, 10.0).key("history-diff-spin").color(c.faint).looping(spin()))
            .child(text("Fetching diff...").key("history-diff-loading-text").font(sans(rem(0.75), 500.0, line())).color(c.faint).single_line()),
        Some(d) => diff_body(s, id, &d),
    };
    col()
        .key("history-diff")
        .w_full()
        .mt(rem(0.5))
        .child(el().key("history-diff-border").w_full().h(1.0).fill(c.edge.alpha(0.3)))
        .child(col().key("history-diff-inner").w_full().pt(rem(0.5)).child(inner))
}

/// The reply of a diff read. A failed read gives the reply that React `loadDiff` makes of it.
fn diff_reply<'a, S: ShellHost>(s: &'a S, path: &str) -> Option<Cow<'a, Value>> {
    if let Some(e) = s.shell().get_error(path) {
        let msg = error_message(e).unwrap_or_else(|| "Failed to fetch diff".to_owned());
        return Some(Cow::Owned(json!({"ok": false, "error": msg})));
    }
    s.shell().get.get(path).map(Cow::Borrowed)
}

/// The reply of `/api/checkpoints/diff`.
fn diff_body<S: ShellHost>(s: &S, id: &str, d: &Value) -> El {
    let c = colors();
    let ok = d.get("ok").and_then(Value::as_bool).unwrap_or(false);
    if !ok {
        let msg = d.get("error").and_then(Value::as_str).filter(|m| !m.is_empty()).unwrap_or("Failed to load diff.");
        return row()
            .key("history-diff-error")
            .w_full()
            .padding(rem(0.5))
            .radius(radius())
            .fill(c.risk.alpha(0.1))
            .border(1.0, c.risk.alpha(0.2))
            .border_layout()
            .child(text(msg.to_owned()).key("history-diff-error-text").font(sans(10.0, 400.0, line())).color(c.risk).wrap().w_full());
    }
    let files: Vec<(String, String)> = d
        .get("files")
        .and_then(Value::as_array)
        .map(|a| a.iter().map(|f| (f.get("path").and_then(Value::as_str).unwrap_or("").to_owned(), f.get("status").and_then(Value::as_str).unwrap_or("").to_owned())).collect())
        .unwrap_or_default();
    if files.is_empty() {
        return row()
            .key("history-diff-none")
            .w_full()
            .py(rem(0.25))
            .child(text("No changes since this checkpoint").key("history-diff-none-text").font(sans(10.5, 400.0, line()).italic()).color(c.faint).single_line());
    }
    let mut out = col().key("history-diff-files-wrap").w_full().gap(rem(0.5)).clip_x().child(file_list(id, &files));
    let diff = d.get("diff").and_then(Value::as_str).unwrap_or("");
    if !diff.is_empty() {
        let mut block = col()
            .key("history-unified")
            .w_full()
            .gap(rem(0.25))
            .child(text("UNIFIED DIFF").key("history-unified-title").font(sans(9.0, 600.0, line()).tracking(0.45)).color(c.faint).single_line())
            .child(diff_box(s, id, diff));
        if d.get("truncated").and_then(Value::as_bool).unwrap_or(false) {
            block = block.child(text("Diff truncated (size limit exceeded)").key("history-truncated").font(sans(9.0, 400.0, line()).italic()).color(c.warn).single_line());
        }
        out = out.child(block);
    }
    out
}

/// `flex flex-col gap-1 max-h-[120px] overflow-y-auto pr-1`: one line per file.
fn file_list(id: &str, files: &[(String, String)]) -> El {
    let c = colors();
    let mut list = col().key("history-files").w_full().gap(rem(0.25)).pr(rem(0.25));
    let last = files.len().saturating_sub(1);
    for (i, (path, status)) in files.iter().enumerate() {
        let (tone, word) = match status.as_str() {
            "added" => (c.good, "ADDED"),
            "removed" => (c.risk, "REMOVED"),
            _ => (c.warn, "MODIFIED"),
        };
        let badge = row()
            .key("history-file-badge")
            .px(rem(0.25))
            .py(1.0)
            .radius(radius())
            .fill(tone.alpha(0.05))
            .border(1.0, tone.alpha(0.3))
            .border_layout()
            .child(text(word).key("history-file-badge-text").font(sans(8.0, 700.0, line()).tracking(0.4)).color(tone).single_line());
        let bottom = if i == last { 0.0 } else { 1.0 };
        list = list.child(
            row()
                .key(format!("history-file-{i}"))
                .w_full()
                .py(rem(0.125))
                .gap(rem(0.5))
                .center_y()
                .border_sides([0.0, 0.0, bottom, 0.0], c.edge.alpha(0.1))
                .border_layout()
                .child(text(path.clone()).key("history-file-path").font(code(10.0, 400.0, line())).color(c.muted).help_delay(HELP_DELAY_S).help(path.clone()).single_line().truncate().max_w(PATH_MAX_W).min_w(0.0).shrink())
                .child(el().key("history-file-space").grow(1.0))
                .child(badge),
        );
    }
    scroll::scroller(&format!("history-files-{id}"), list, Some(FILES_MAX_H))
}

/// `p-1.5 border rounded max-h-[180px] overflow-auto font-mono text-ui-10 leading-relaxed`.
fn diff_box<S: ShellHost>(s: &S, id: &str, diff: &str) -> El {
    let c = colors();
    let lh = 16.25;
    let min_h = rem(1.1);
    // The width of the lines, from the last layout. Before the first layout the lines wrap at
    // any character that Rune picks.
    let pad = rem(0.375);
    // The text width: the box less its border and padding, less the scroll bar gutter while the
    // lines are taller than the box (`overflow-auto` keeps room for the bar). The gutter of the
    // scroller does not move the reported layout, so the panel counts it here.
    let tall_key = format!("{DIFF_H}.{id}");
    let overflow = s.shell().local(&tall_key).and_then(Value::as_f64).is_some_and(|h| h as f32 + 2.0 * pad > DIFF_MAX_H - 2.0 + 0.5);
    let width = s.shell().local(DIFF_W).and_then(Value::as_f64).map(|w| w as f32 - 2.0 - 2.0 * pad - if overflow { scroll::BAR_W } else { 0.0 });
    let mut lines = col().key("history-diff-lines").w_full().on_layout(move |s: &mut S, r: [f32; 4]| remember(s, &tall_key, r[3]));
    // After the first `@@` of a file, `--- x` is the removed line `-- x`.
    let mut header = true;
    for (i, l) in diff.split('\n').enumerate() {
        header = l.starts_with("diff --git ") || header && !l.starts_with("@@");
        let (add, del) = (!header && l.starts_with('+'), !header && l.starts_with('-'));
        let (color, weight, fill, bar) = if add {
            (c.good, 400.0, Some(c.good.alpha(0.05)), Some(c.good.alpha(0.3)))
        } else if del {
            (c.risk, 400.0, Some(c.risk.alpha(0.05)), Some(c.risk.alpha(0.3)))
        } else if l.starts_with("@@") {
            (c.accent, 600.0, None, None)
        } else if l.starts_with("diff") || l.starts_with("index") || l.starts_with("---") || l.starts_with("+++") {
            (c.faint, 500.0, None, None)
        } else {
            (c.muted.alpha(0.8), 400.0, None, None)
        };
        let pad = add || del || l.starts_with("@@");
        // `border-l` (1 px) and `pl-1` come off the text width.
        let inset = if bar.is_some() { 1.0 } else { 0.0 } + if pad { rem(0.25) } else { 0.0 };
        let per = width.map_or(0, |w| ((w - inset) / mono_advance() + 0.001).floor().max(1.0) as usize);
        let mut body = col().key("history-diff-rows").w_full();
        for (k, part) in break_all(l, per).into_iter().enumerate() {
            body = body.child(text(part).key(format!("history-diff-text-{k}")).font(code(10.0, weight, lh)).color(color).single_line());
        }
        let mut r = row().key(format!("history-diff-line-{i}")).w_full().min_h(min_h).child(body);
        if pad {
            r = r.pl(rem(0.25));
        }
        if let Some(f) = fill {
            r = r.fill(f);
        }
        if let Some(b) = bar {
            r = r.border_sides([0.0, 0.0, 0.0, 1.0], b).border_layout();
        }
        lines = lines.child(r);
    }
    col()
        .key("history-diff-box")
        .w_full()
        .on_layout(|s: &mut S, r: [f32; 4]| remember(s, DIFF_W, r[2]))
        .max_h(DIFF_MAX_H)
        .radius(radius())
        .fill(c.panel2.alpha(0.3))
        .border(1.0, c.edge.alpha(0.6))
        .border_layout()
        .clip_rounded(radius())
        .child(scroll::scroller(&format!("history-diff-{id}"), col().key("history-diff-pad").w_full().padding(pad).child(lines), Some(DIFF_MAX_H - 2.0)))
}

/// Stores a laid-out size in a local, to a quarter point, when it changes.
fn remember<S: ShellHost>(s: &mut S, key: &str, v: f32) {
    let v = (v * 4.0).round() / 4.0;
    if s.shell().local(key).and_then(Value::as_f64) != Some(f64::from(v)) {
        s.act(Action::Local(key.into(), json!(v)));
    }
}

/// The advance of one `text-ui-10` mono character, with the pane letter spacing.
fn mono_advance() -> f32 {
    10.0 * MONO_EM + tracking()
}

/// The advance of SF Mono (1233 of 2048 units), in em, as Chrome draws it and [`code`] sets it.
const MONO_EM: f32 = 0.602;

/// CSS `white-space: pre-wrap` with `word-break: break-all`: each row holds as many characters
/// as fit (`per`), and a space at the end of a row hangs past the edge. Spaces become no-break
/// spaces, so the text does not wrap or collapse them. `per` 0 keeps the line whole.
fn break_all(line: &str, per: usize) -> Vec<String> {
    let chars = line.chars().map(|ch| if ch == ' ' { '\u{a0}' } else { ch });
    if per == 0 {
        return vec![chars.collect()];
    }
    let (mut out, mut part, mut used) = (Vec::new(), String::new(), 0);
    for ch in chars {
        let w = columns(ch);
        if used + w > per && ch != '\u{a0}' && !part.is_empty() {
            out.push(std::mem::take(&mut part));
            used = 0;
        }
        part.push(ch);
        used += w;
    }
    out.push(part);
    out
}

/// The mono columns of a character: 2 for East Asian wide characters and for the characters that
/// show as emoji by default.
fn columns(ch: char) -> usize {
    match ch {
        '\u{231A}'..='\u{231B}' | '\u{23E9}'..='\u{23EC}' | '\u{23F0}' | '\u{23F3}' | '\u{25FD}'..='\u{25FE}' | '\u{2614}'..='\u{2615}'
        | '\u{2648}'..='\u{2653}' | '\u{267F}' | '\u{2693}' | '\u{26A1}' | '\u{26AA}'..='\u{26AB}' | '\u{26BD}'..='\u{26BE}'
        | '\u{26C4}'..='\u{26C5}' | '\u{26CE}' | '\u{26D4}' | '\u{26EA}' | '\u{26F2}'..='\u{26F3}' | '\u{26F5}' | '\u{26FA}' | '\u{26FD}'
        | '\u{2705}' | '\u{270A}'..='\u{270B}' | '\u{2728}' | '\u{274C}' | '\u{274E}' | '\u{2753}'..='\u{2755}' | '\u{2757}'
        | '\u{2795}'..='\u{2797}' | '\u{27B0}' | '\u{27BF}' | '\u{2B1B}'..='\u{2B1C}' | '\u{2B50}' | '\u{2B55}'
        | '\u{1F004}' | '\u{1F0CF}' | '\u{1F18E}' | '\u{1F191}'..='\u{1F19A}' | '\u{1F200}'..='\u{1F265}' => 2,
        '\u{1100}'..='\u{115F}' | '\u{2E80}'..='\u{303E}' | '\u{3041}'..='\u{A4CF}' | '\u{AC00}'..='\u{D7A3}' | '\u{F900}'..='\u{FAFF}'
        | '\u{FE30}'..='\u{FE6F}' | '\u{FF01}'..='\u{FF60}' | '\u{FFE0}'..='\u{FFE6}' | '\u{1F300}'..='\u{1FAFF}' | '\u{20000}'..='\u{3FFFF}' => 2,
        _ => 1,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::Shell;

    /// A host that keeps local state and records the other actions.
    #[derive(Default)]
    struct Host {
        shell: Shell,
        acts: Vec<Action>,
        fields: std::collections::HashMap<String, TextEdit>,
    }

    impl ShellHost for Host {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            if let Action::Local(k, v) = &action {
                self.shell.local.insert(k.clone(), v.clone());
            }
            self.acts.push(action);
        }
        fn field(&self, key: &str) -> Option<&TextEdit> {
            self.fields.get(key)
        }
        fn field_mut(&mut self, key: &str) -> &mut TextEdit {
            self.fields.entry(key.to_owned()).or_default()
        }
    }

    fn mutations(h: &Host) -> usize {
        h.acts.iter().filter(|a| matches!(a, Action::Mutated(None))).count()
    }

    /// React `runRestore` sends `harness-repo-mutated` one time after a restore or an undo
    /// that worked, and never after a snapshot.
    #[test]
    fn restore_and_undo_signal_one_mutation() {
        for (kind, want) in [(Kind::Restore, 1), (Kind::Undo, 1), (Kind::Snapshot, 0)] {
            let mut h = Host::default();
            let (path, id) = if kind == Kind::Snapshot { (SNAPSHOT, "") } else { (RESTORE, "cp1") };
            send(&mut h, kind, id, "x", path, json!({}));
            h.shell.posting.insert(path.into());
            assert!(!sync(&mut h, 0.0, &mut Tx::default()));
            h.shell.posting.remove(path);
            h.shell.posts.insert(path.into(), Ok(json!({"ok": true})));
            assert!(sync(&mut h, 0.0, &mut Tx::default()));
            assert!(!sync(&mut h, 0.0, &mut Tx::default()));
            assert_eq!(mutations(&h), want);
        }
    }

    /// A restore whose reply comes after a switch of session still tells the editors, once.
    #[test]
    fn a_restore_signals_after_a_scope_change() {
        let mut h = Host::default();
        h.shell.active = Some("s1".into());
        send(&mut h, Kind::Restore, "cp1", "x", RESTORE, json!({}));
        h.shell.active = Some("s2".into());
        assert!(op(&h, RESTORE).is_none());
        h.shell.posts.insert(RESTORE.into(), Ok(json!({"ok": true})));
        assert!(sync(&mut h, 0.0, &mut Tx::default()));
        assert!(!sync(&mut h, 0.0, &mut Tx::default()));
        assert_eq!(mutations(&h), 1);
    }

    /// A snapshot during a restore keeps the restore, and a second restore waits, in any chat.
    #[test]
    fn a_running_restore_is_not_replaced() {
        let mut h = Host::default();
        h.shell.active = Some("s1".into());
        restore(&mut h, Kind::Restore, "cp1", "x");
        h.shell.posting.insert(RESTORE.into());
        *h.field_mut(LABEL) = TextEdit::new("before");
        snapshot(&mut h);
        h.shell.active = Some("s2".into());
        restore(&mut h, Kind::Restore, "cp2", "y");
        assert_eq!(h.acts.iter().filter(|a| matches!(a, Action::Post { .. })).count(), 2);
        h.shell.posts.insert(SNAPSHOT.into(), Ok(json!({"ok": true})));
        assert!(sync(&mut h, 0.0, &mut Tx::default()));
        h.shell.posting.remove(RESTORE);
        h.shell.posts.insert(RESTORE.into(), Ok(json!({"ok": true})));
        assert!(sync(&mut h, 0.0, &mut Tx::default()));
        assert_eq!(mutations(&h), 1);
    }

    /// A failed restore and a snapshot run no mutation; a snapshot clears the label once.
    #[test]
    fn failures_signal_nothing_and_a_snapshot_clears_the_label() {
        let mut h = Host::default();
        send(&mut h, Kind::Restore, "cp1", "x", RESTORE, json!({}));
        h.shell.posts.insert(RESTORE.into(), Ok(json!({"ok": false})));
        assert!(!sync(&mut h, 0.0, &mut Tx::default()));
        h.shell.posts.insert(RESTORE.into(), Err("/api/checkpoints/restore: HTTP 500: no".into()));
        assert!(!sync(&mut h, 0.0, &mut Tx::default()));
        assert_eq!(mutations(&h), 0);
        *h.field_mut(LABEL) = TextEdit::new("before");
        send(&mut h, Kind::Snapshot, "", "", SNAPSHOT, json!({}));
        h.shell.posts.insert(SNAPSHOT.into(), Ok(json!({"ok": true})));
        assert!(sync(&mut h, 0.0, &mut Tx::default()));
        assert_eq!(h.fields[LABEL].text, "");
        *h.field_mut(LABEL) = TextEdit::new("next");
        assert!(!sync(&mut h, 0.0, &mut Tx::default()));
        assert_eq!(h.fields[LABEL].text, "next");
        assert_eq!(mutations(&h), 0);
    }

    #[test]
    fn trigger_names() {
        assert_eq!(trigger_name("restore_checkpoint"), "PRE-RESTORE");
        assert_eq!(trigger_name("hash_edit"), "HASH_EDIT");
    }

    #[test]
    fn break_all_rows() {
        assert_eq!(break_all("abcdef", 0), vec!["abcdef"]);
        assert_eq!(break_all("abcdef", 4), vec!["abcd", "ef"]);
        assert_eq!(break_all("ab  cd", 2), vec!["ab\u{a0}\u{a0}", "cd"]);
        assert_eq!(break_all("a漢字b", 4), vec!["a漢", "字b"]);
    }

    #[test]
    fn error_messages() {
        assert_eq!(error_message("/api/checkpoints: HTTP 500: disk full").as_deref(), Some("disk full"));
        assert_eq!(error_message("GET /api/checkpoints: Connection refused").as_deref(), Some("GET /api/checkpoints: Connection refused"));
        assert!(transient("GET /api/checkpoints: io: Connection refused (os error 61)"));
    }

    #[test]
    fn diff_paths() {
        assert_eq!(diff_path("ab", 0), "/api/checkpoints/diff?id=ab");
        assert_eq!(diff_path("ab", 2), "/api/checkpoints/diff?id=ab&gen=2");
    }

    fn shown() -> Host {
        let mut h = Host::default();
        h.shell.active = Some("s1".into());
        h.shell.board.apply(marionette_ui::board::BoardOp::Open(TAB.into()));
        h
    }

    fn poll(h: &mut Host, now: f64) {
        sync(h, now, &mut Tx::default());
    }

    fn reads(h: &Host) -> Vec<&str> {
        h.acts.iter().filter_map(|a| if let Action::Refresh(p) = a { Some(p.as_str()) } else { None }).collect()
    }

    /// A diff that fails shows the error of the backend, not the loading line.
    #[test]
    fn a_failed_diff_gives_its_error() {
        let mut h = shown();
        toggle_diff(&mut h, "cp1");
        let path = diff_path("cp1", 0);
        assert!(diff_reply(&h, &path).is_none());
        h.shell.store_get(path.clone(), Err("/api/checkpoints/diff: HTTP 400: unknown checkpoint".into()));
        assert_eq!(diff_reply(&h, &path).as_deref(), Some(&json!({"ok": false, "error": "unknown checkpoint"})));
        // A new open reads again.
        toggle_diff(&mut h, "cp1");
        toggle_diff(&mut h, "cp1");
        assert_eq!(reads(&h), [path.as_str(), path.as_str()]);
        h.shell.store_get(path.clone(), Ok(json!({"ok": true})));
        assert_eq!(diff_reply(&h, &path).as_deref(), Some(&json!({"ok": true})));
    }

    /// Each change of the workspace reads the open diffs again, one time.
    #[test]
    fn a_mutation_reads_the_open_diffs_again() {
        let mut h = shown();
        toggle_diff(&mut h, "cp1");
        h.shell.store_get(diff_path("cp1", 0), Ok(json!({"ok": true})));
        h.shell.mutated(Some("a.rs".into()));
        poll(&mut h, 1.0);
        poll(&mut h, 1.0);
        assert_eq!(reads(&h), [diff_path("cp1", 0), diff_path("cp1", 1)]);
        assert!(diff_reply(&h, &diff_path("cp1", diff_gen(&h))).is_none());
        assert!(h.acts.iter().any(|a| matches!(a, Action::ForgetGet(p) if *p == diff_path("cp1", 0))));
        // With the card closed the diffs close, and nothing is read.
        h.shell.board.open = false;
        h.shell.mutated(None);
        poll(&mut h, 1.0);
        assert_eq!(reads(&h).len(), 2);
        assert!(open_ids(&h).is_empty());
    }

    /// The list of the old session does not show after a switch.
    #[test]
    fn each_session_has_its_own_list() {
        let mut h = shown();
        let path = h.shell.expand(WANTS[0]);
        h.shell.store_get(path, Ok(json!([{"id": "cp1"}])));
        assert_eq!(rows(h.shell.get(LIST)).unwrap().len(), 1);
        assert!(!loading(&h));
        refresh(&mut h);
        assert!(loading(&h));
        let marker = reads(&h)[1].to_owned();
        assert_eq!(marker, "/api/checkpoints?s=s1&refresh=1");
        h.shell.store_get(marker, Ok(json!([])));
        assert!(!loading(&h));
        h.shell.active = Some("s2".into());
        assert!(rows(h.shell.get(LIST)).is_none());
        assert!(loading(&h));
    }

    /// The 3 s of "Snapshot created" start at the reply, however long the snapshot ran.
    #[test]
    fn the_snapshot_notice_starts_at_the_reply() {
        let mut h = shown();
        h.shell.now = 100.0;
        send(&mut h, Kind::Snapshot, "", "", SNAPSHOT, json!({}));
        h.shell.now = 110.0;
        h.shell.posts.insert(SNAPSHOT.into(), Ok(json!({"ok": true})));
        poll(&mut h, 1.0);
        assert!(!notice_over(&h, &op(&h, SNAPSHOT).unwrap()));
        h.shell.now = 113.5;
        assert!(notice_over(&h, &op(&h, SNAPSHOT).unwrap()));
    }

    /// React `fetchCheckpoints(attempt)`: 5 retries after 350 ms times the attempt in the loading
    /// state, then the click-refresh text.
    #[test]
    fn a_transient_list_failure_retries_five_times() {
        let mut h = shown();
        let path = h.shell.expand(LIST);
        let fail = |h: &mut Host, e: &str| h.shell.store_get(path.clone(), Err(e.into()));
        let refused = "GET /api/checkpoints: io: Connection refused (os error 61)";
        let mut now = 10.0;
        for attempt in 1..=RETRIES {
            fail(&mut h, refused);
            poll(&mut h, now);
            assert!(loading(&h) && list_error(&h).is_none());
            now += RETRY_STEP_S * attempt as f64;
            poll(&mut h, now - 0.01);
            assert_eq!(reads(&h).len() as u64, attempt - 1);
            poll(&mut h, now);
            poll(&mut h, now);
            assert_eq!(reads(&h).len() as u64, attempt);
        }
        fail(&mut h, refused);
        poll(&mut h, now);
        poll(&mut h, now + 10.0);
        assert_eq!(reads(&h).len() as u64, RETRIES);
        assert!(list_error(&h).is_some_and(|e| e.contains("click refresh")));
        // The next read starts a new count. A failure of another kind shows at once.
        fail(&mut h, refused);
        poll(&mut h, now);
        assert!(loading(&h));
        fail(&mut h, "/api/checkpoints: HTTP 500: disk full");
        poll(&mut h, now);
        assert_eq!(list_error(&h).as_deref(), Some("disk full"));
    }
}
