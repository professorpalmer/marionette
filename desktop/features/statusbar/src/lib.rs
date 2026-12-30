//! The status bar along the bottom of the window: panel toggles, connection dot, token count,
//! cost pill. React source: `StatusBar.tsx` and the `.status-bar*` classes in `index.css`.
//!
//! Sizes come from the computed styles of the React app. The bar is 1.75 rem + 2 px
//! high and spans the window. Inside a 1 px frame is a rounded `--shell-sidebar` strip with a
//! 1 px white border at 8 percent, side padding 0.75 rem and a gap of 0.75 rem between items.

use marionette_ui::tokens::{self, colors};
use marionette_ui::shell::{SESSION_STATE, wants_key};
use marionette_ui::{Action, ShellHost};
use rune::{Anim, Color, Curve, Cycle, Easing, El, Icon, LoopSpec, TextStyle, Tx, el, icon, row, text};
use serde_json::{Value, json};

/// React `api.getUsage()` (`processUsage.ts`): `GET /api/usage` (`harness/http_routes.py`).
/// Its `ledger` gives the numbers, and `session_total` is the fallback before the first
/// ledger row.
pub const WANTS: &[&str] = &["/api/usage", CONFIG, SESSION_CONFIG];

/// `api.config()` with no session, and `api.config(activeSessionId)` (App.tsx `fetchConfig`).
const CONFIG: &str = "/api/config";
const SESSION_CONFIG: &str = "/api/config?session_id={session}";

// Sizes. React gives most of them in rem (Tailwind spacing and `.status-bar` in `index.css`),
// so they follow the window width through `tokens::rem`. The px sizes stay numbers.

/// The strip: `h-7` (1.75 rem), radius 10 px (`--shell-panel-radius` - 2 px).
fn strip_h() -> f32 {
    tokens::rem(1.75)
}
const STRIP_RADIUS: f32 = 10.0;
/// Side padding `px-3` (0.75 rem).
fn strip_pad_x() -> f32 {
    tokens::rem(0.75)
}
/// The item gap: 0.75 rem, 0.5 rem when the strip is 980 px or less (`@container`).
fn strip_gap() -> f32 {
    tokens::rem(if inner_w() <= 980.0 { 0.5 } else { 0.75 })
}
/// A toggle button: `p-0.5 rounded` around a 12 px icon.
fn toggle_pad() -> f32 {
    tokens::rem(0.125)
}
fn toggle_radius() -> f32 {
    tokens::rem(0.25)
}
const TOGGLE_ICON: f32 = 12.0;
/// A divider: `w-px h-3`.
fn divider_h() -> f32 {
    tokens::rem(0.75)
}
/// The connection dot: 7 px.
const DOT: f32 = 7.0;
/// The usage group: `gap-1.5`, coins icon 10 px.
fn usage_gap() -> f32 {
    tokens::rem(0.375)
}
const COINS_ICON: f32 = 10.0;
/// The cost pill: line height 15 + `py-px` + a 1 px border = 19 px; `px-1.5 gap-1`.
const PILL_H: f32 = 19.0;
fn pill_pad_x() -> f32 {
    tokens::rem(0.375)
}
fn pill_gap() -> f32 {
    tokens::rem(0.25)
}
/// The plan button: `px-1`.
fn plan_pad_x() -> f32 {
    tokens::rem(0.25)
}

/// The content width of the `.shell-inset-footer` container: the window less the 1 px frame,
/// the 1 px border and the side padding on each side. The `@container` rules read it.
fn inner_w() -> f32 {
    tokens::viewport().0 - 4.0 - 2.0 * strip_pad_x()
}
/// `status-bar-optional-md`: hidden when the container is 980 px or less.
fn show_md() -> bool {
    inner_w() > 980.0
}
/// `status-bar-optional-sm`: hidden when the container is 820 px or less.
fn show_sm() -> bool {
    inner_w() > 820.0
}
/// `status-bar-optional-xs`: hidden when the container is 640 px or less.
fn show_xs() -> bool {
    inner_w() > 640.0
}

/// Letter spacing of the bar text: the body tracking, 0.0040625 rem (0.0611 px at 1280).
fn tracking() -> f32 {
    tokens::rem(0.0040625)
}
/// Chrome draws SF Pro at 10 px with the text optical size, which is wider than the glyphs
/// that `tokens::SANS` gives here. The review measured about 0.2 px less for each character
/// ("10.2k tok local": 69.5 against 72.6). This extra spacing makes up the width. Remove it
/// when the shared family in `marionette-ui` matches the optical size of Chrome.
const WIDTH_FIX: f32 = 0.2;
fn small(weight: f32) -> TextStyle {
    tokens::ui(10.0, weight).lh(15.0).tracking(tracking() + WIDTH_FIX)
}
/// "spent this session" has no letter spacing (`tracking-normal`). The plain family gives
/// its React width (87 px), so it gets no width fix.
fn label_style() -> TextStyle {
    tokens::ui(10.0, 400.0).lh(15.0)
}

// Lucide icons, the SVG body copied from the spec. Stroke width 2 on a 24 view box.

static PANEL_LEFT: Icon = Icon {
    name: "lucide-panel-left",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/></g>"#,
};
static PANEL_RIGHT: Icon = Icon {
    name: "lucide-panel-right",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M15 3v18"/></g>"#,
};
/// `lucide-circle` with `fill-good text-good`: the fill and the stroke both take the dot color.
static DOT_CIRCLE: Icon = Icon {
    name: "lucide-circle-filled",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" fill="currentColor" stroke="currentColor" stroke-width="2"/>"#,
};
/// `lucide-circle` with `text-faint` and no fill: the "No model connected" dot.
static DOT_RING: Icon = Icon {
    name: "lucide-circle",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="2"/>"#,
};
/// Lucide `zap` of the Depth chip.
static ZAP: Icon = Icon {
    name: "lucide-zap",
    view: 24.0,
    body: r#"<path d="M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
/// Lucide `target`, `pause`, `play`, `check`, `x` of the GOAL chip (`StatusBar.tsx`).
static TARGET: Icon = Icon {
    name: "lucide-target",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/></g>"#,
};
static PAUSE: Icon = Icon {
    name: "lucide-pause",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="14" y="3" width="5" height="18" rx="1"/><rect x="5" y="3" width="5" height="18" rx="1"/></g>"#,
};
static PLAY: Icon = Icon {
    name: "lucide-play",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z"/></g>"#,
};
static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></g>"#,
};
static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};

static COINS: Icon = Icon {
    name: "lucide-coins-2",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13.744 17.736a6 6 0 1 1-7.48-7.48"/><path d="M15 6h1v4"/><path d="m6.134 14.768.866-.5 2 3.464"/><circle cx="16" cy="8" r="6"/></g>"#,
};

/// The color change on hover: `duration-fast` with the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

// The update keys of the banners part (`features/banners/src/lib.rs`). The status bar does not
// depend on that crate, so it copies the names.

/// `banners::AVAILABLE`: the update that the banner found (`{kind, version, behind, branch}`), the
/// `update` prop of React `StatusBar`.
const AVAILABLE: &str = "banners.available";
/// `banners::COMMITTED`: a value while an apply runs (React `apply` is not null).
const COMMITTED: &str = "banners.committed";
/// `banners::PROGRESS`: the progress text of the apply (`apply.message` with its percent).
const PROGRESS: &str = "banners.progress";
/// `banners::APPLY_REQUEST`: the pill sets the time of its press (`harness-update-apply`), and the
/// banners part runs its one apply path.
const APPLY_REQUEST: &str = "banners.apply_request";

/// `shell.local` key of the toast (React `harness-toast`): `{"id", "message", "tone", "at", "until"}`,
/// with `tone` "ok" or "warn", and `at` and `until` on the `Shell::now` clock. The banners part writes it.
pub const TOAST: &str = "statusbar.toast";

/// The toast to show now: its message and true for the "ok" tone. `None` when there is no toast
/// or its time (`until`, set by the banners part from `toastDurationMs`) is over.
fn live_toast(shell: &marionette_ui::Shell) -> Option<(String, bool)> {
    let t = shell.local(TOAST).filter(|t| t.is_object())?;
    let message = t["message"].as_str().filter(|m| !m.is_empty())?.to_owned();
    let until = t["until"].as_f64().unwrap_or(f64::INFINITY);
    (shell.now < until).then(|| (message, t["tone"] == "ok"))
}

/// The text of the end cluster (toast, update pill): the bar size and tracking with no
/// `WIDTH_FIX`. Measured at 2x, `small` drew the runtime note toast 22 px wider than React.
fn end_style(weight: f32) -> TextStyle {
    tokens::ui(10.0, weight).lh(15.0).tracking(tracking())
}

/// The update of the pill (`UpdateAvailability`).
#[derive(Debug, PartialEq)]
enum Update {
    Release { version: String },
    Commits { behind: u64, branch: String, version: String },
}

impl Update {
    fn read(v: &Value) -> Option<Self> {
        let s = |k: &str| v[k].as_str().unwrap_or("").to_owned();
        match v["kind"].as_str()? {
            "release" => Some(Update::Release { version: s("version") }),
            "commits" => Some(Update::Commits { behind: v["behind"].as_u64().unwrap_or(0), branch: s("branch"), version: s("version") }),
            _ => None,
        }
    }

    /// `updatePillLabel`.
    fn label(&self) -> String {
        match self {
            Update::Release { version } if version.is_empty() => "update ready".into(),
            Update::Release { version } => format!("{} ready", version_label(version)),
            Update::Commits { behind, .. } => format!("{behind} new commit{}", if *behind == 1 { "" } else { "s" }),
        }
    }

    /// `updatePillTitle`.
    fn title(&self) -> String {
        match self {
            Update::Release { version } => format!("{} of Marionette is ready. Click to update and relaunch.", version_label(version)),
            Update::Commits { behind, branch, version } => {
                let commits = format!("{behind} commit{}", if *behind == 1 { "" } else { "s" });
                let same = if version.is_empty() { String::new() } else { format!(" Version {} does not change.", version_label(version)) };
                format!("{commits} behind {branch}.{same} Click to pull and relaunch.")
            }
        }
    }
}

/// `versionLabel` of `lib/updateAvailability.ts`.
fn version_label(version: &str) -> String {
    if version.is_empty() {
        "A new version".into()
    } else if version.starts_with('v') {
        version.into()
    } else {
        format!("v{version}")
    }
}

/// React shows a `title` as a native tooltip after the system delay. Rune draws `.help` in the
/// headless snapshot, so this delay keeps it out of a hover state, as in the History panel.
const HELP_DELAY_S: f64 = 2.0;

// lucide-react 1.21.0, the SVG bodies as they are.
static ARROW_UP_CIRCLE: Icon = Icon {
    name: "lucide-circle-arrow-up",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m16 12-4-4-4 4"/><path d="M12 16V8"/></g>"#,
};
static REFRESH: Icon = Icon {
    name: "lucide-refresh-cw",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></g>"#,
};
/// The update pill icon: 11 px.
const PILL_ICON: f32 = 11.0;
/// `max-w-[64ch]` of the toast: 64 widths of "0" in the 10 px face.
const TOAST_MAX_W: f32 = 64.0 * 6.1;

/// The toast pill (`role="status"`): `flex items-center gap-1.5 min-w-0 max-w-[64ch] px-2 py-0.5
/// rounded border`, warn or good at 10 percent with a 30 percent border and the text at 90 percent.
fn toast_pill(message: &str, ok: bool) -> El {
    let c = colors();
    let tone = if ok { c.good } else { c.warn };
    row()
        .key("toast")
        .role("status")
        .label(message.to_owned())
        .min_w(0.0)
        .max_w(TOAST_MAX_W)
        .shrink()
        .center_y()
        .px(tokens::rem(0.5))
        .py(tokens::rem(0.125))
        .radius(tokens::rem(0.25))
        .fill(tone.alpha(0.1))
        .border(1.0, tone.alpha(0.3))
        .border_layout()
        .help_delay(HELP_DELAY_S)
        .help(message.to_owned())
        .child(text(message.to_owned()).key("toast-text").font(end_style(400.0)).color(tone.alpha(0.9)).single_line().truncate().min_w(0.0).shrink())
}

/// True while the banners part runs an apply.
fn applying(sh: &marionette_ui::Shell) -> bool {
    sh.local(COMMITTED).is_some_and(|v| !v.is_null())
}

/// The update pill. While an apply runs: the spinner and the progress text (a span). Else, when an
/// update is ready: the button `flex items-center gap-1 px-1.5 py-0.5 rounded text-accent
/// hover:bg-accent/10 transition font-medium`, which asks the banners part to apply it.
fn update_pill<S: ShellHost>(s: &S) -> Option<El> {
    let sh = s.shell();
    let c = colors();
    let frame = |key: &'static str| row().key(key).gap(tokens::rem(0.25)).px(tokens::rem(0.375)).py(tokens::rem(0.125)).center_y().radius(tokens::rem(0.25)).shrink_by(0.0);
    if applying(sh) {
        let message = sh.local(PROGRESS).and_then(Value::as_str).filter(|m| !m.is_empty()).unwrap_or("Preparing update").to_owned();
        return Some(
            frame("update-applying")
                .help_delay(HELP_DELAY_S)
                .help(message.clone())
                .child(icon(&REFRESH, PILL_ICON).key("update-spin").color(c.accent).looping(LoopSpec::rotation(1.0)))
                .child(text(message).key("update-applying-text").font(end_style(400.0)).color(c.accent).single_line()),
        );
    }
    let update = sh.local(AVAILABLE).and_then(Update::read)?;
    let label = update.label();
    Some(
        ring(frame("update-pill").role("button").label(label.clone()).cursor(rune::Cursor::Pointer))
            .hover(c.accent.alpha(0.1))
            .hover_group_pointer()
            .hover_motion(fade(), fade())
            .help_delay(HELP_DELAY_S)
            .help(update.title())
            // `runUpdate`: the banners part owns the one apply path.
            .on_press(move |s: &mut S, _tx: &mut Tx| {
                if applying(s.shell()) {
                    return;
                }
                let now = s.shell().now;
                s.act(Action::Local(APPLY_REQUEST.into(), json!(now)));
            })
            .child(icon(&ARROW_UP_CIRCLE, PILL_ICON).key("update-icon").color(c.accent))
            .child(text(label).key("update-text").font(end_style(500.0)).color(c.accent).single_line()),
    )
}

/// The keyboard focus ring (`focus-visible:ring-1 ring-accent`).
fn ring(e: El) -> El {
    e.focusable(true).focus_ring(1.0, 1.0, colors().accent)
}

pub fn view<S: ShellHost>(s: &S) -> El {
    let retry = usage_retry_state(s.shell());
    let usage_failed = retry.phase == UsagePhase::Unavailable;
    let footer = s
        .shell()
        .get(USAGE)
        .filter(|_| s.shell().get_error(USAGE).is_none())
        .filter(|v| usage_is_for(v, s.shell().active.as_deref()))
        .and_then(Footer::from_usage);
    // `status-bar-cluster-start`: `flex: 1 1 auto; overflow: hidden`.
    let mut start = row()
        .key("cluster-start")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .gap(strip_gap())
        .center_y()
        .clip_x()
        .child(toggle::<S>("toggle-rail", "Toggle sessions panel (Ctrl/Cmd+B)", &PANEL_LEFT, s.shell().board.left_open))
        .child(toggle::<S>("toggle-panel", "Toggle floating panels (Ctrl/Cmd+J)", &PANEL_RIGHT, s.shell().board.open))
        .child(divider("divider-1", colors().edge))
        .child(dot(s));
    if show_xs()
        && expert(s.shell())
        && let Some(chip) = task_profile(s.shell())
    {
        start = start.child(depth_chip(&chip));
    }
    if show_xs()
        && let Some(goal) = session_goal(s.shell())
    {
        start = start.child(goal_chip::<S>(s, &goal));
    }
    if usage_failed {
        start = start.child(usage_retry::<S>());
    }
    // React draws nothing after the dot when it has no ledger and no usage
    // (`StatusBar.tsx:452-511`).
    if let Some(f) = &footer {
        start = start.child(divider("divider-2", colors().edge.alpha(0.4))).child(usage_group::<S>(f));
    }
    // `status-bar-cluster-end`: `flex: 0 1 auto; justify-content: flex-end; overflow: hidden`.
    let mut end = row().key("cluster-end").min_w(0.0).shrink().h_full().gap(strip_gap()).center_y().clip_x();
    if let Some((message, ok)) = live_toast(s.shell()) {
        end = end.child(toast_pill(&message, ok));
    }
    if let Some(pill) = update_pill(s) {
        end = end.child(pill);
    }
    let strip = row()
        .key("strip")
        .w_full()
        .h_full()
        // The CSS border takes 1 px of layout space before the padding (content x 13.3 in the
        // spec). The Rune border does not, so the padding gets that 1 px.
        .px(strip_pad_x() + 1.0)
        .gap(strip_gap())
        .center_y()
        .radius(STRIP_RADIUS)
        .fill(colors().shell_sidebar)
        .border(1.0, Color::WHITE.alpha(0.08))
        .child(start)
        .child(end);
    let mut bar = row()
        .key("statusbar")
        .role("region")
        .label("Status bar")
        .w_full()
        .h(strip_h() + 2.0)
        .padding(1.0)
        // The gutter around the strip is window frame (`--shell-chrome`).
        .fill(tokens::frame_fill())
        .child(strip);
    if let Some(w) = goal_refresh::<S>(s) {
        bar = bar.child(w);
    }
    if let Some(w) = usage_retry_watch::<S>(s, &retry) {
        bar = bar.child(w);
    }
    bar
}

/// `GET /api/usage` (`api.getUsage`).
const USAGE: &str = "/api/usage";

/// `processUsage.status === "unavailable"`: the read failed, or the reply has no session, or
/// its session total is unavailable (`sessionUsageUnavailable`).
fn usage_unavailable(sh: &marionette_ui::Shell) -> bool {
    if sh.get_error(USAGE).is_some() {
        return true;
    }
    let Some(v) = sh.get(USAGE) else { return false };
    let unavailable = |p: &str| v.pointer(p).and_then(Value::as_str) == Some("unavailable");
    v.get("session").is_none_or(Value::is_null)
        || unavailable("/session_total/read_status")
        || (v.get("session_total").is_none() && unavailable("/session/read_status"))
}

/// `STARTUP_RETRIES` of `processUsage.ts`: reads of an unavailable usage before the footer says so.
const STARTUP_RETRIES: u64 = 3;
/// The wait before each startup retry (`scheduleStartupRetry`: 1000 ms).
const RETRY_WAIT_S: f64 = 1.0;
/// `{session, attempts, seq, at}`: the startup retries of the active session. `seq` is the
/// `/api/usage` reply that the next retry waits for, `at` the wall time of that retry.
const USAGE_RETRY: &str = "statusbar.usage_retry";
/// A due time that never comes: a manual retry waits for its reply, not for the clock.
const NEVER: f64 = 1e300;

#[derive(Clone, Copy, Debug, PartialEq)]
enum UsagePhase {
    Ready,
    /// Unavailable, with startup retries left (`status: "loading"`).
    Loading,
    Unavailable,
}

#[derive(Clone, Debug, PartialEq)]
struct UsageRetry {
    phase: UsagePhase,
    session: String,
    attempts: u64,
    /// The `/api/usage` reply count now.
    seq: u64,
    /// The reply count that the stored retry waits on, and its due time.
    armed: Option<(u64, f64)>,
}

/// The `processUsage` status: a read that fails or comes back unavailable shows "loading"
/// until [`STARTUP_RETRIES`] retries are used. A session change starts the count again.
fn usage_retry_state(sh: &marionette_ui::Shell) -> UsageRetry {
    let session = sh.active.clone().unwrap_or_default();
    let stored = sh.local(USAGE_RETRY).filter(|r| r["session"].as_str() == Some(session.as_str()));
    let attempts = stored.and_then(|r| r["attempts"].as_u64()).unwrap_or(0);
    let armed = stored.and_then(|r| Some((r["seq"].as_u64()?, r["at"].as_f64()?)));
    let phase = if !usage_unavailable(sh) {
        UsagePhase::Ready
    } else if attempts >= STARTUP_RETRIES {
        UsagePhase::Unavailable
    } else {
        UsagePhase::Loading
    };
    UsageRetry { phase, session, attempts, seq: sh.get_seq(USAGE), armed }
}

/// The work that the retry state asks for at `now`.
#[derive(Debug, PartialEq)]
enum RetryStep {
    None,
    /// A read came back usable: no startup retry is left (`retryAttempts = STARTUP_RETRIES`).
    Settle,
    /// A new unavailable reply: wait [`RETRY_WAIT_S`].
    Arm,
    /// The wait is over: read again.
    Fire,
}

fn retry_step(r: &UsageRetry, now: f64) -> RetryStep {
    match r.phase {
        UsagePhase::Ready if r.seq > 0 && r.attempts < STARTUP_RETRIES => RetryStep::Settle,
        UsagePhase::Loading => match r.armed {
            Some((seq, at)) if seq == r.seq => if now >= at { RetryStep::Fire } else { RetryStep::None },
            _ => RetryStep::Arm,
        },
        _ => RetryStep::None,
    }
}

/// Runs the step of [`retry_step`] once: each watcher key holds the session and the reply count.
fn usage_retry_watch<S: ShellHost>(s: &S, r: &UsageRetry) -> Option<El> {
    if r.session.is_empty() {
        return None;
    }
    let (session, attempts, seq) = (r.session.clone(), r.attempts, r.seq);
    let watch = |name: &str| el().key(format!("usage-{name}-{session}-{seq}")).size(0.0, 0.0);
    match retry_step(r, s.shell().now) {
        RetryStep::None => None,
        // After a chat switch the stored reply can be none, or of the chat before.
        RetryStep::Settle if !s.shell().get(USAGE).is_some_and(|v| usage_is_for(v, Some(session.as_str()))) => None,
        RetryStep::Settle => Some(watch("settle").on_mount(move |s: &mut S, _tx: &mut Tx| {
            s.act(Action::Local(USAGE_RETRY.into(), json!({"session": session, "attempts": STARTUP_RETRIES})));
        })),
        RetryStep::Arm => Some(watch("arm").on_mount(move |s: &mut S, tx: &mut Tx| {
            let at = s.shell().now + RETRY_WAIT_S;
            s.act(Action::Local(USAGE_RETRY.into(), json!({"session": session, "attempts": attempts, "seq": seq, "at": at})));
            tx.wake_after(std::time::Duration::from_secs_f64(RETRY_WAIT_S));
        })),
        RetryStep::Fire => Some(watch("fire").on_mount(move |s: &mut S, _tx: &mut Tx| {
            s.act(Action::Local(USAGE_RETRY.into(), json!({"session": session, "attempts": attempts + 1, "seq": seq, "at": NEVER})));
            s.act(Action::Refresh(USAGE.into()));
        })),
    }
}

/// `refreshProcessUsage({manual: true})`: the count starts again, and the next retry waits for
/// the reply of this read.
fn manual_usage_retry<S: ShellHost>(s: &mut S) {
    let r = usage_retry_state(s.shell());
    s.act(Action::Local(USAGE_RETRY.into(), json!({"session": r.session, "attempts": 0, "seq": r.seq, "at": NEVER})));
    s.act(Action::Refresh(USAGE.into()));
}

/// "Usage unavailable": `text-faint hover:text-muted`, a press reads the usage again.
fn usage_retry<S: ShellHost>() -> El {
    let c = colors();
    ring(row().key("usage-retry").role("button").label("Retry loading session usage").h(PILL_H).center_y().cursor(rune::Cursor::Pointer))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .help_delay(HELP_DELAY_S)
        .help("Session usage is unavailable. Retry")
        .on_press(|s: &mut S, _tx: &mut Tx| manual_usage_retry(s))
        .child(text("Usage unavailable").key("usage-retry-text").font(small(400.0)).color(c.faint).group_color(c.muted).single_line())
}

/// The local keys of the Economics panel (`features/economics`). The status bar does not
/// depend on that crate, so it copies the names.
const ECONOMICS_SCOPE: &str = "economics.scope";
const ECONOMICS_PERIOD: &str = "economics.period";
const ECONOMICS_ASKED: &str = "economics.asked";

/// `openSessionEconomics`: open Economics at "This session" and "All time", and read that report.
fn open_session_economics<S: ShellHost>(s: &mut S) {
    let path = "/api/economics?scope=conversation";
    let is = |key: &str, value: &str, default: &str| s.shell().local(key).and_then(Value::as_str).unwrap_or(default) == value;
    let same = is(ECONOMICS_SCOPE, "conversation", "repo") && is(ECONOMICS_PERIOD, "all", "all");
    s.act(Action::Local(ECONOMICS_SCOPE.into(), json!("conversation")));
    s.act(Action::Local(ECONOMICS_PERIOD.into(), json!("all")));
    s.act(Action::Local(wants_key("economics"), json!([path])));
    // As a select of the panel does: a stored report of the old project is no failed read.
    let root = s.shell().get("/api/workspace").and_then(|w| w.get("repo")).and_then(Value::as_str).unwrap_or("").to_owned();
    if !root.is_empty() && !same {
        let seq = s.shell().get_seq(path);
        s.act(Action::Local(ECONOMICS_ASKED.into(), json!({"root": root, "path": path, "seq": seq})));
    }
    s.act(Action::Board(marionette_ui::BoardOp::Open("economics".to_owned())));
}

/// `FooterRuntimeStatus`.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Runtime {
    Ready,
    NoModel,
    Thinking,
    Busy,
}

/// `deriveFooterRuntimeStatus`, then `footerStatusWithTurn` and `footerStatusWithModel`.
fn runtime_status(state: Option<&Value>, turn: bool, needs_model: bool) -> Runtime {
    let feed = match state.filter(|v| v.is_object()) {
        None => Runtime::Ready,
        Some(v) if v["state"] == "awaiting_swarm" || v["pending_swarms"].as_bool().unwrap_or(false) => Runtime::Busy,
        Some(v) if v["state"] == "thinking" => Runtime::Thinking,
        Some(v) => match v["active_view_id"].as_str().filter(|id| !id.is_empty()) {
            Some(id) if v["runners"][id] == "running" => Runtime::Thinking,
            _ => Runtime::Ready,
        },
    };
    let feed = if turn && feed == Runtime::Ready { Runtime::Thinking } else { feed };
    if needs_model && feed == Runtime::Ready { Runtime::NoModel } else { feed }
}

/// `slashMenuPrefs.ts` `KEY`: the composer keeps the expert flag there (`useSlashMenuPrefs`).
const SLASH_PREFS: &str = "storage:marionette.slashMenu.v1";

/// `useSlashMenuPrefs().expert`: only a stored `true` turns expert mode on.
fn expert(sh: &marionette_ui::Shell) -> bool {
    sh.local(SLASH_PREFS).and_then(|p| p.get("expert")) == Some(&Value::Bool(true))
}

/// `shell.local` key prefix: `TASK_PROFILE` + `<session id>` holds the last `task_profile` event
/// of the chat stream of that session, `{profile, source, escalated_from}` (React
/// `publishTaskProfile`, remembered for each session in `lastKnownRef`).
pub const TASK_PROFILE: &str = "statusbar.task_profile:";

/// `TaskProfileChip`, with the profile from `normalizeTaskProfile`.
#[derive(Debug, PartialEq)]
struct Profile {
    profile: String,
    source: String,
    escalated_from: String,
}

/// `normalizeTaskProfile`: MICRO, STANDARD or DEEP, else nothing.
fn normalize_profile(v: &Value) -> Option<String> {
    let p = v.as_str().unwrap_or_default().trim().to_uppercase();
    matches!(p.as_str(), "MICRO" | "STANDARD" | "DEEP").then_some(p)
}

fn profile_of(v: &Value) -> Option<Profile> {
    let text = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().trim().to_owned();
    Some(Profile { profile: normalize_profile(v.get("profile")?)?, source: text("source"), escalated_from: text("escalated_from") })
}

fn task_profile(sh: &marionette_ui::Shell) -> Option<Profile> {
    profile_of(sh.local(&format!("{TASK_PROFILE}{}", sh.active.as_deref()?))?)
}

/// `taskProfileTitle`.
fn profile_title(p: &Profile) -> String {
    let mut parts = vec![p.profile.clone()];
    if !p.source.is_empty() {
        parts.push(format!("source {}", p.source));
    }
    if !p.escalated_from.is_empty() {
        parts.push(format!("escalated from {}", p.escalated_from));
    }
    if p.profile == "MICRO" {
        parts.push("skipped wiki and CodeGraph auto-inject".into());
    }
    parts.join(" \u{2014} ")
}

/// The Depth chip (expert only): `inline-flex items-center gap-1 px-1.5 py-px rounded-full
/// bg-panel2 border border-edge text-txt/90`, a 10 px accent `Zap`, "Depth" (`text-faint`,
/// `status-bar-optional-md`) and the profile.
fn depth_chip(p: &Profile) -> El {
    let c = colors();
    let title = profile_title(p);
    let mut chip = row()
        .key("depth")
        .h(PILL_H)
        .px(pill_pad_x())
        .gap(pill_gap())
        .center_y()
        .radius(PILL_H / 2.0)
        .fill(c.panel2)
        .border(1.0, c.edge)
        .help_delay(HELP_DELAY_S)
        .help(title)
        .child(icon(&ZAP, 10.0).key("depth-icon").color(c.accent));
    if show_md() {
        chip = chip.child(text("Depth").key("depth-kicker").font(small(400.0)).color(c.faint).single_line());
    }
    chip.child(text(p.profile.clone()).key("depth-text").font(small(400.0)).color(c.txt.alpha(0.9)).single_line())
}

/// The sticky session GOAL of the chip (`sessionGoalForChip`): its text and its status.
#[derive(Debug, PartialEq)]
struct Goal {
    text: String,
    status: String,
}

fn goal_of(v: &Value) -> Option<Goal> {
    let g = v.get("goal").filter(|g| g.is_object())?;
    let text = g["text"].as_str().unwrap_or("").trim().to_owned();
    if text.is_empty() {
        return None;
    }
    let status = g["status"].as_str().filter(|s| !s.is_empty()).unwrap_or("cleared").to_lowercase();
    (status != "cleared").then_some(Goal { text, status })
}

fn session_goal(sh: &marionette_ui::Shell) -> Option<Goal> {
    sh.active.as_ref()?;
    goal_of(sh.get(SESSION_STATE)?)
}

/// `truncateGoalText`: 36 characters at most, the last one an ellipsis.
fn truncate_goal(text: &str) -> String {
    const MAX: usize = 36;
    if text.chars().count() <= MAX {
        return text.to_owned();
    }
    let cut: String = text.chars().take(MAX - 1).collect();
    format!("{cut}\u{2026}")
}

/// `POST /api/session/goal` (`api.pauseSessionGoal` and the others).
const GOAL: &str = "/api/session/goal";
/// The count of goal posts of this window. A post that ends reads the session state again.
const GOAL_POSTS: &str = "statusbar.goal_posts";

/// `applyGoalMutation`: one post at a time, for the active session.
fn goal_action<S: ShellHost>(s: &mut S, action: &'static str) {
    let Some(id) = s.shell().active.clone() else { return };
    if s.shell().is_posting(GOAL) {
        return;
    }
    let n = s.shell().local(GOAL_POSTS).and_then(Value::as_u64).unwrap_or(0) + 1;
    s.act(Action::Local(GOAL_POSTS.into(), json!(n)));
    s.act(Action::Post { path: GOAL.into(), body: json!({"action": action, "session_id": id}) });
}

/// After a goal post ends, read the session state again, once for each post.
fn goal_refresh<S: ShellHost>(s: &S) -> Option<El> {
    let sh = s.shell();
    let n = sh.local(GOAL_POSTS).and_then(Value::as_u64)?;
    if sh.is_posting(GOAL) || sh.posted(GOAL).is_none() {
        return None;
    }
    Some(el().key(format!("goal-refresh-{n}")).size(0.0, 0.0).on_mount(|s: &mut S, _tx: &mut Tx| s.act(Action::Refresh(SESSION_STATE.into()))))
}

/// The GOAL chip: `inline-flex items-center gap-1 max-w-[240px] px-1.5 py-px rounded-full
/// bg-panel2 border border-edge text-txt/90`, with the controls of its status.
fn goal_chip<S: ShellHost>(s: &S, goal: &Goal) -> El {
    let c = colors();
    let busy = s.shell().is_posting(GOAL);
    let title = format!("Session GOAL ({}): {}", goal.status, goal.text);
    // A control: `p-0.5 rounded hover:bg-panel hover:text-<tone> disabled:opacity-50`, icon 9 px.
    let control = |key: &'static str, label: &'static str, glyph: &'static Icon, hover: Color, action: &'static str| -> El {
        ring(
            row()
                .key(key)
                .role("button")
                .label(label)
                .padding(tokens::rem(0.125))
                .radius(tokens::rem(0.25))
                .center()
                .cursor(if busy { rune::Cursor::Default } else { rune::Cursor::Pointer })
                .opacity(if busy { 0.5 } else { 1.0 }),
        )
        // CSS `hover:` also applies to a disabled button.
        .hover(c.panel)
        .hover_group_pointer()
        .help_delay(HELP_DELAY_S)
        .help(label)
        .on_press(move |s: &mut S, _tx: &mut Tx| goal_action(s, action))
        .child(icon(glyph, 9.0).key("icon").color(c.txt.alpha(0.9)).group_color(hover))
    };
    let mut chip = row()
        .key("goal")
        .label(title.clone())
        .max_w(240.0)
        .min_w(0.0)
        .shrink()
        .h(PILL_H)
        .px(pill_pad_x())
        .gap(pill_gap())
        .center_y()
        .radius(PILL_H / 2.0)
        .fill(c.panel2)
        .border(1.0, c.edge)
        .help_delay(HELP_DELAY_S)
        .help(title)
        .child(icon(&TARGET, 10.0).key("goal-icon").color(c.accent))
        // `uppercase tracking-wide`: 0.025 em.
        .child(text("GOAL").key("goal-kicker").font(small(400.0).tracking(10.0 * 0.025)).color(c.faint).single_line())
        .child(text(truncate_goal(&goal.text)).key("goal-text").font(small(400.0)).color(c.txt.alpha(0.9)).single_line().truncate().min_w(0.0).shrink());
    match goal.status.as_str() {
        "paused" => chip = chip.child(text("paused").key("goal-paused").font(small(400.0)).color(c.warn.alpha(0.8)).single_line()),
        "complete" => chip = chip.child(text("done").key("goal-done").font(small(400.0)).color(c.good.alpha(0.8)).single_line()),
        _ => {}
    }
    if goal.status == "active" {
        chip = chip.child(control("goal-pause", "Pause session GOAL", &PAUSE, c.txt, "pause"));
    }
    if goal.status == "paused" {
        chip = chip.child(control("goal-resume", "Resume session GOAL", &PLAY, c.txt, "resume"));
    }
    if goal.status == "active" || goal.status == "paused" {
        chip = chip.child(control("goal-complete", "Complete session GOAL", &CHECK, c.good, "complete"));
    }
    chip.child(control("goal-clear", "Clear session GOAL", &X, c.risk, "clear"))
}

/// A panel toggle: `txt` icon while its panel shows, `muted` while it is shut. A hover gives a
/// `panel2` fill and a `txt` icon. Two icon copies fade into each other, because a hover tints
/// only the fill of the button.
fn toggle<S: ShellHost>(cmd: &'static str, label: &'static str, glyph: &'static Icon, open: bool) -> El {
    let pad = toggle_pad();
    let side = TOGGLE_ICON + 2.0 * pad;
    let rest = icon(glyph, TOGGLE_ICON)
        .key("icon")
        .color(if open { colors().txt } else { colors().muted })
        .group_opacity(1.0, 0.0);
    let lit = icon(glyph, TOGGLE_ICON)
        .key("icon-hover")
        .color(colors().txt)
        .absolute(pad, pad)
        .group_opacity(0.0, 1.0);
    ring(
        el().key(cmd)
            .role("button")
            .label(label)
            .expanded(open)
            .size(side, side)
            .center()
            .radius(toggle_radius())
            .cursor(rune::Cursor::Pointer),
    )
    .hover(colors().panel2)
    .hover_group_pointer()
    .hover_motion(fade(), fade())
    .help_delay(HELP_DELAY_S)
    .help(label)
    .on_press(move |s: &mut S, _tx: &mut Tx| match cmd {
        // `toggleRight` (`App.tsx`).
        "toggle-panel" => s.act(Action::Board(marionette_ui::BoardOp::Toggle)),
        _ => s.act(Action::Command(cmd.to_owned())),
    })
    .child(rest)
    .child(lit)
}

fn divider(key: &'static str, color: Color) -> El {
    el().key(key).w(1.0).h(divider_h()).fill(color)
}

/// `mn_composer::compact::COMPACT` and `COMPACT_STATE` (the status bar does not depend on the
/// composer crate).
const COMPACT: &str = "/api/session/compact";
const COMPACT_STATE: &str = "composer.compact";

/// Compact now runs for the active session. React's status is then `thinking`
/// (`Conversation.tsx` `onCompactSession`), and the dot shows it.
fn compacting(sh: &marionette_ui::Shell) -> bool {
    sh.is_posting(COMPACT)
        && sh.local(COMPACT_STATE).and_then(|v| v["session"].as_str()) == sh.active.as_deref()
}

/// Tailwind `animate-pulse` (the dot of a working session): opacity 1, 0.5 at the half, 1, each
/// 2 s, on `cubic-bezier(0.4, 0, 0.6, 1)`.
const PULSE: Cycle = Cycle {
    period: 2.0,
    phase: 0.0,
    stops: &[(0.0, 1.0), (0.1, 0.957), (0.2, 0.832), (0.3, 0.668), (0.4, 0.543), (0.5, 0.5), (0.6, 0.543), (0.7, 0.668), (0.8, 0.832), (0.9, 0.957), (1.0, 1.0)],
    still: 1.0,
    fps: Cycle::DISPLAY_RATE,
};

/// `emptySessionContext(config).needsModel` (`TranscriptEmptyState.tsx`) on the config that
/// App.tsx holds: the config of the active session, else the unscoped one.
fn needs_model(sh: &marionette_ui::Shell) -> bool {
    let scoped = sh.active.as_ref().and_then(|_| sh.get(SESSION_CONFIG)).filter(|v| v.is_object());
    let Some(config) = scoped.or_else(|| sh.get(CONFIG)).filter(|v| v.is_object()) else {
        return false;
    };
    config["pilot_ready"] == false && !config["driver"].as_str().unwrap_or("").starts_with("local:")
}

/// The connection dot (`FOOTER_DOT` of `StatusBar.tsx`): `faint` while the state loads, accent
/// with a pulse while the active session works (`thinking`, `busy`), a faint ring when no model
/// is connected (`no_model`), else `good`. The word is for screen readers only, as in React
/// (`sr-only`).
/// `statePending && !turnBusy`: no session state reply for the active session yet.
fn dot_pending(sh: &marionette_ui::Shell, turn: bool) -> bool {
    sh.active.is_some() && sh.get(SESSION_STATE).is_none() && !turn
}

fn dot<S: ShellHost>(s: &S) -> El {
    let sh = s.shell();
    let up = !sh.sessions.is_empty() || !sh.get.is_empty();
    let turn = sh.active_session().is_some_and(|r| r.busy) || compacting(sh);
    let c = colors();
    // `footerStatusWithModel(footerStatusWithTurn(deriveFooterRuntimeStatus(..)))`.
    let status = runtime_status(sh.get(SESSION_STATE), turn, needs_model(sh));
    let pending = !up || dot_pending(sh, turn);
    let (mark, word, title) = match (!pending, status) {
        (false, _) => (icon(&DOT_CIRCLE, DOT).color(c.faint), "Loading", "Loading session state"),
        (true, Runtime::Busy) => (icon(&DOT_CIRCLE, DOT).color(c.accent).cycle(PULSE), "Busy", "Swarm or background work in progress"),
        (true, Runtime::Thinking) => (icon(&DOT_CIRCLE, DOT).color(c.accent).cycle(PULSE), "Thinking\u{2026}", "Working"),
        (true, Runtime::NoModel) => (icon(&DOT_RING, DOT).color(c.faint), "No model connected", "No model connected"),
        (true, Runtime::Ready) => (icon(&DOT_CIRCLE, DOT).color(c.good), "Idle", "Idle"),
    };
    el().key("dot")
        .role("status")
        .label(word)
        .help_delay(HELP_DELAY_S)
        .help(title)
        .size(DOT, DOT)
        .center()
        .child(mark.key("dot-icon"))
}

/// The usage group, made from `GET /api/usage` as React `ledgerFooter` makes it
/// (`ledgerDisplay.ts:50-71`, `StatusBar.tsx:452-511`).
#[derive(Debug, PartialEq)]
enum Footer {
    /// The ledger has rows. Each part is its own span, as in React.
    Ledger {
        /// "12.4k tok": only when no plan or local part is the whole total.
        total: Option<String>,
        /// "8k tok on plan · $0.42 at list": a button that opens economics (`good/65`).
        plan: Option<String>,
        /// "10.2k tok local".
        local: Option<String>,
        /// "35% cache".
        cache: Option<String>,
        /// "$0.00", or "~$0.012" for a computed or mixed spend: the pill.
        cost: String,
        /// `spendTitle` of `ledgerDisplay.ts`.
        spend_title: &'static str,
        /// "+ 2 unpriced calls" (`warn/80`).
        unpriced: Option<String>,
    },
    /// No ledger row yet, but the session total has tokens (`showUsage`).
    Estimate {
        tokens: String,
        /// "~$0.02 estimate, before ledger": one button, no pill (`faint/80`).
        words: String,
    },
}

/// `spendTitle` of `ledgerDisplay.ts`: where the spend of the ledger comes from.
fn spend_title(ledger: &Value) -> &'static str {
    if ledger.get("spent_confidence").and_then(Value::as_str) == Some("none") {
        "No pay-as-you-go spend recorded for this session."
    } else if ledger.get("spent_exact").and_then(Value::as_bool) == Some(true) {
        "Cash spent this session, from the providers' reported costs."
    } else {
        "Cash spent this session: provider-reported costs where given, otherwise the provider's published rates."
    }
}

/// Whether a `/api/usage` reply is for the active session. The backend answers for its open
/// session, so a read during a switch can name the outgoing one. React (`processUsage.ts`) does
/// not show the numbers of another session under the active one.
fn usage_is_for(v: &Value, active: Option<&str>) -> bool {
    let answered = v["session_total"]["session_id"].as_str().filter(|id| !id.is_empty());
    match (active.filter(|id| !id.is_empty()), answered) {
        (Some(active), Some(answered)) => active == answered,
        _ => true,
    }
}

/// A number at `path` under `v`, or 0.
fn num(v: &Value, path: &[&str]) -> f64 {
    path.iter().try_fold(v, |v, k| v.get(*k)).and_then(Value::as_f64).unwrap_or(0.0)
}

impl Footer {
    /// `None` when the reply has no ledger row and no usage: React then draws nothing after
    /// the dot.
    fn from_usage(v: &Value) -> Option<Self> {
        if let Some(l) = v.get("ledger").filter(|l| num(l, &["calls"]) > 0.0) {
            let total = num(l, &["tokens"]);
            // A part is present when it has calls (`plan !== null`, `local !== null`).
            let plan = (num(l, &["plan", "calls"]) > 0.0).then(|| num(l, &["plan", "tokens"]));
            let local = (num(l, &["local", "calls"]) > 0.0).then(|| num(l, &["local", "tokens"]));
            let whole = |part: Option<f64>| part.is_some_and(|t| t == total);
            let estimate = matches!(
                l.get("spent_confidence").and_then(Value::as_str),
                Some("computed") | Some("mixed")
            );
            let usd = fmt_usd(num(l, &["spent_usd"]));
            let cache = num(l, &["cache_hit"]);
            let unpriced = num(l, &["unpriced_calls"]);
            return Some(Footer::Ledger {
                total: (!whole(plan) && !whole(local)).then(|| format!("{} tok", fmt_tokens(total))),
                plan: plan.map(|t| {
                    let list = num(l, &["plan", "list_usd"]);
                    if list > 0.0 {
                        format!("{} tok on plan \u{00b7} {} at list", fmt_tokens(t), fmt_usd(list))
                    } else {
                        format!("{} tok on plan", fmt_tokens(t))
                    }
                }),
                local: local.map(|t| format!("{} tok local", fmt_tokens(t))),
                // `cache_hit` is a share from 0 to 1.
                cache: (cache > 0.0).then(|| format!("{}% cache", (cache.min(1.0) * 100.0).round() as u64)),
                cost: if estimate { format!("~{usd}") } else { usd },
                spend_title: spend_title(l),
                unpriced: (unpriced > 0.0).then(|| {
                    let n = unpriced as u64;
                    format!("+ {n} unpriced call{}", if n == 1 { "" } else { "s" })
                }),
            });
        }
        let used = num(v, &["session_total", "tokens_used"]);
        (used > 0.0).then(|| Footer::Estimate {
            tokens: format!("{} tok", fmt_tokens(used)),
            words: format!("~{} estimate, before ledger", fmt_usd(num(v, &["session_total", "est_cost_usd"]))),
        })
    }
}

/// React `formatTokenCount`: "10.2k", "10k", "1.4M", "850". A trailing ".0" is dropped.
fn fmt_tokens(n: f64) -> String {
    let n = n.max(0.0);
    let short = |x: f64, unit: &str| {
        let s = format!("{x:.1}");
        format!("{}{unit}", s.strip_suffix(".0").unwrap_or(&s))
    };
    if n >= 999_950.0 {
        short(n / 1_000_000.0, "M")
    } else if n >= 1_000.0 {
        short(n / 1_000.0, "k")
    } else {
        format!("{}", n.round() as u64)
    }
}

/// React `formatUsd`: 4 decimals below $0.001, 3 decimals below $0.01, else 2.
fn fmt_usd(usd: f64) -> String {
    let usd = usd.max(0.0);
    if usd > 0.0 && usd < 0.001 {
        format!("${usd:.4}")
    } else if usd > 0.0 && usd < 0.01 {
        format!("${usd:.3}")
    } else {
        format!("${usd:.2}")
    }
}

/// One span of the usage group.
fn span(key: &'static str, words: &str, color: Color) -> El {
    text(words.to_owned()).key(key).font(small(400.0)).color(color).single_line()
}

/// A text button of the usage group that opens the Economics panel: the plan part
/// (`px-1 text-good/65 hover:text-good/80`), with the `planTitle` of React.
fn plan_button<S: ShellHost>(words: &str) -> El {
    let c = colors();
    ring(
        row()
            .key("plan")
            .role("button")
            .label(words.to_owned())
            .help_delay(HELP_DELAY_S)
            .help("Included in your subscription: $0 extra cash. List price is what the same usage would cost pay-as-you-go.")
            .h(PILL_H)
            .px(plan_pad_x())
            .center_y()
            .cursor(rune::Cursor::Pointer),
    )
    .hover_group_pointer()
    .hover_motion(fade(), fade())
    // `openSessionEconomics`: Economics at This session, All time.
    .on_press(move |s: &mut S, _tx: &mut Tx| open_session_economics(s))
    .child(
        text(words.to_owned())
            .key("words")
            .font(small(400.0))
            .color(c.good.alpha(0.65))
            .group_color(c.good.alpha(0.8))
            .single_line(),
    )
}

/// The coins icon, the token parts, the cost pill and its label, in the order of
/// `StatusBar.tsx:455-493`. The text color of the group is `muted/80`.
fn usage_group<S: ShellHost>(f: &Footer) -> El {
    let c = colors();
    let base = c.muted.alpha(0.8);
    let coins = icon(&COINS, COINS_ICON).key("coins").color(c.faint);
    match f {
        // One button: `text-muted/80 hover:text-muted`. The words keep `faint/80`.
        Footer::Estimate { tokens, words } => {
            let mut b = ring(
                row()
                    .key("usage")
                    .role("button")
                    .label(words.to_owned())
                    .help_delay(HELP_DELAY_S)
                    .help("This session started before usage was recorded per call, so its figures are an estimate.")
                    .gap(usage_gap())
                    .center_y()
                    .h(PILL_H)
                    .cursor(rune::Cursor::Pointer),
            )
            .hover_group_pointer()
            .hover_motion(fade(), fade())
            // `openSessionEconomics`: Economics at This session, All time.
    .on_press(move |s: &mut S, _tx: &mut Tx| open_session_economics(s))
            .child(coins);
            if show_xs() {
                b = b.child(
                    text(tokens.to_owned())
                        .key("tokens")
                        .font(small(400.0))
                        .color(base)
                        .group_color(c.muted)
                        .single_line(),
                );
            }
            b.child(span("words", words, c.faint.alpha(0.8)))
        }
        Footer::Ledger { total, plan, local, cache, cost, spend_title, unpriced } => {
            let mut g = row()
                .key("usage")
                .help_delay(HELP_DELAY_S)
                .help("This session, all time: every model call recorded once and priced when it was made. Click for the breakdown.")
                .gap(usage_gap()).center_y().h(PILL_H).child(coins);
            if let Some(t) = total.as_ref().filter(|_| show_xs()) {
                g = g.child(span("tokens", t, base));
            }
            if let Some(t) = cache.as_ref().filter(|_| show_sm()) {
                g = g.child(span("cache", t, c.good.alpha(0.65)));
            }
            if let Some(p) = plan.as_ref().filter(|_| show_sm()) {
                g = g.child(plan_button::<S>(p));
            }
            if let Some(t) = local.as_ref().filter(|_| show_sm()) {
                g = g.child(span("local", t, c.faint));
            }
            g = g.child(cost_pill::<S>(cost, spend_title));
            if let Some(t) = unpriced {
                g = g.child(span("unpriced", t, c.warn.alpha(0.8)).help_delay(HELP_DELAY_S).help("Calls with no reported cost and no published rate. Not counted as $0."));
            }
            g.child(
                text("spent this session")
                    .key("spent")
                    .font(label_style())
                    .color(c.faint.alpha(0.7))
                    .single_line(),
            )
        }
    }
}

/// The cost pill. `hover:border-edge hover:text-txt`: the border is `edge` already, so only
/// the text goes from `txt/90` to `txt`. The fill does not change.
fn cost_pill<S: ShellHost>(cost: &str, spend_title: &str) -> El {
    ring(
        row()
            .key("cost")
            .role("button")
            .label("Session cost")
            .help_delay(HELP_DELAY_S)
            .help(format!("{spend_title} Click for the breakdown."))
            .h(PILL_H)
            .min_w(PILL_H)
            .px(pill_pad_x())
            .gap(pill_gap())
            .center()
            .radius(PILL_H / 2.0)
            .fill(colors().panel2)
            .border(1.0, colors().edge)
            .cursor(rune::Cursor::Pointer),
    )
    .hover_group_pointer()
    .hover_motion(fade(), fade())
    // `openSessionEconomics`: Economics at This session, All time.
    .on_press(move |s: &mut S, _tx: &mut Tx| open_session_economics(s))
    .child(
        text(cost.to_owned())
            .key("cost-text")
            .font(small(500.0))
            .color(colors().txt.alpha(0.9))
            .group_color(colors().txt)
            .single_line(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn formats_like_react() {
        assert_eq!(fmt_tokens(10_200.0), "10.2k");
        assert_eq!(fmt_tokens(10_000.0), "10k");
        assert_eq!(fmt_tokens(1_000_000.0), "1M");
        assert_eq!(fmt_tokens(850.0), "850");
        assert_eq!(fmt_usd(0.0), "$0.00");
        assert_eq!(fmt_usd(1.234), "$1.23");
        assert_eq!(fmt_usd(0.0123), "$0.01");
        // 0.0045 is not exact in binary (0.00449...), so the test uses a value with no tie.
        assert_eq!(fmt_usd(0.0046), "$0.005");
        assert_eq!(fmt_usd(0.00042), "$0.0004");
    }

    #[test]
    fn ledger_local_only() {
        let v = json!({"ledger": {"calls": 3, "tokens": 10200, "local": {"calls": 3, "tokens": 10200},
            "plan": {"calls": 0, "tokens": 0}, "spent_usd": 0.0, "spent_confidence": "exact"}});
        let Some(Footer::Ledger { total, plan, local, cache, cost, spend_title, unpriced }) = Footer::from_usage(&v) else {
            panic!("no ledger footer");
        };
        assert_eq!(total, None);
        assert_eq!(plan, None);
        assert_eq!(local.as_deref(), Some("10.2k tok local"));
        assert_eq!(cache, None);
        assert_eq!(cost, "$0.00");
        assert!(spend_title.contains("published rates"));
        assert_eq!(unpriced, None);
    }

    #[test]
    fn ledger_parts() {
        let v = json!({"ledger": {"calls": 4, "tokens": 5000, "local": {"calls": 0, "tokens": 0},
            "plan": {"calls": 2, "tokens": 3000, "list_usd": 0.42}, "spent_usd": 0.5,
            "spent_confidence": "computed", "cache_hit": 0.35, "unpriced_calls": 2}});
        let Some(Footer::Ledger { total, plan, local, cache, cost, spend_title, unpriced }) = Footer::from_usage(&v) else {
            panic!("no ledger footer");
        };
        assert_eq!(total.as_deref(), Some("5k tok"));
        assert_eq!(plan.as_deref(), Some("3k tok on plan \u{00b7} $0.42 at list"));
        assert_eq!(local, None);
        assert_eq!(cache.as_deref(), Some("35% cache"));
        assert_eq!(cost, "~$0.50");
        assert!(spend_title.contains("published rates"));
        assert!(super::spend_title(&json!({"spent_exact": true})).ends_with("reported costs."));
        assert!(super::spend_title(&json!({"spent_confidence": "none", "spent_exact": true})).starts_with("No pay-as-you-go"));
        assert_eq!(unpriced.as_deref(), Some("+ 2 unpriced calls"));
    }

    #[test]
    fn local_tokens_without_calls_do_not_hide_total() {
        let v = json!({"ledger": {"calls": 1, "tokens": 0, "local": {"calls": 0, "tokens": 0}}});
        let Some(Footer::Ledger { total, .. }) = Footer::from_usage(&v) else { panic!() };
        // Total 0 with no present part: the total still shows, as React shows it.
        assert_eq!(total.as_deref(), Some("0 tok"));
    }

    #[test]
    fn update_pill_reads_as_update_availability_ts() {
        let rel = Update::read(&json!({"kind": "release", "version": "0.9.710", "behind": 4, "branch": "main"})).unwrap();
        assert_eq!(rel.label(), "v0.9.710 ready");
        assert_eq!(rel.title(), "v0.9.710 of Marionette is ready. Click to update and relaunch.");
        let bare = Update::read(&json!({"kind": "release", "version": ""})).unwrap();
        assert_eq!(bare.label(), "update ready");
        assert_eq!(bare.title(), "A new version of Marionette is ready. Click to update and relaunch.");
        let one = Update::read(&json!({"kind": "commits", "version": "0.9.705", "behind": 1, "branch": "dev"})).unwrap();
        assert_eq!(one.label(), "1 new commit");
        assert_eq!(one.title(), "1 commit behind dev. Version v0.9.705 does not change. Click to pull and relaunch.");
        let many = Update::read(&json!({"kind": "commits", "version": "", "behind": 3, "branch": "main"})).unwrap();
        assert_eq!(many.label(), "3 new commits");
        assert_eq!(many.title(), "3 commits behind main. Click to pull and relaunch.");
        assert_eq!(Update::read(&json!(null)), None);
    }

    #[test]
    fn the_toast_shows_until_its_time() {
        let mut sh = marionette_ui::Shell::default();
        sh.local.insert(TOAST.into(), json!({"id": 1, "message": "ok", "tone": "ok", "at": 100.0, "until": 104.0}));
        sh.now = 103.9;
        assert_eq!(live_toast(&sh), Some(("ok".into(), true)));
        sh.now = 104.0;
        assert_eq!(live_toast(&sh), None);
    }

    #[test]
    fn fallback_and_empty() {
        let v = json!({"ledger": {"calls": 0}, "session_total": {"tokens_used": 1500, "est_cost_usd": 0.02}});
        assert_eq!(
            Footer::from_usage(&v),
            Some(Footer::Estimate { tokens: "1.5k tok".into(), words: "~$0.02 estimate, before ledger".into() })
        );
        assert_eq!(Footer::from_usage(&json!({})), None);
    }

    #[test]
    fn needs_model_reads_the_config_of_the_active_session() {
        let mut sh = marionette_ui::Shell::default();
        assert!(!needs_model(&sh));
        sh.get.insert(CONFIG.into(), json!({"pilot_ready": false, "driver": "openrouter:x"}));
        assert!(needs_model(&sh));
        sh.get.insert(CONFIG.into(), json!({"pilot_ready": false, "driver": "local:stub"}));
        assert!(!needs_model(&sh));
        sh.active = Some("b1".into());
        sh.get.insert("/api/config?session_id=b1".into(), json!({"pilot_ready": false, "driver": ""}));
        assert!(needs_model(&sh));
        sh.get.insert("/api/config?session_id=b1".into(), json!({"pilot_ready": true}));
        assert!(!needs_model(&sh));
    }

    #[test]
    fn usage_of_another_session_is_not_shown() {
        let v = json!({"session_total": {"session_id": "a1"}});
        assert!(usage_is_for(&v, Some("a1")));
        assert!(!usage_is_for(&v, Some("b1")));
        assert!(usage_is_for(&v, None));
        assert!(usage_is_for(&json!({}), Some("b1")));
    }

    #[test]
    fn the_goal_chip_reads_as_session_goal_for_chip() {
        assert_eq!(goal_of(&json!({"goal": {"text": "  ship it ", "status": "Paused"}})), Some(Goal { text: "ship it".into(), status: "paused".into() }));
        assert_eq!(goal_of(&json!({"goal": {"text": "x"}})), None);
        assert_eq!(goal_of(&json!({"goal": {"text": "x", "status": "cleared"}})), None);
        assert_eq!(goal_of(&json!({"goal": {"text": "  ", "status": "active"}})), None);
        assert_eq!(goal_of(&json!({})), None);
        let cut = truncate_goal(&"a".repeat(40));
        assert_eq!(cut.chars().count(), 36);
        assert!(cut.ends_with('\u{2026}'));
        assert_eq!(truncate_goal("short"), "short");
        // A multibyte text cuts on characters, not on bytes.
        assert_eq!(truncate_goal(&"\u{e9}".repeat(40)).chars().count(), 36);
    }

    #[test]
    fn the_dot_follows_the_session_state() {
        let st = |v: Value| runtime_status(Some(&v), false, false);
        assert_eq!(st(json!({"state": "awaiting_swarm"})), Runtime::Busy);
        assert_eq!(st(json!({"state": "idle", "pending_swarms": true})), Runtime::Busy);
        assert_eq!(st(json!({"state": "thinking"})), Runtime::Thinking);
        assert_eq!(st(json!({"state": "idle", "active_view_id": "a", "runners": {"a": "running"}})), Runtime::Thinking);
        assert_eq!(st(json!({"state": "idle", "active_view_id": "a", "runners": {"b": "running"}})), Runtime::Ready);
        assert_eq!(runtime_status(None, true, true), Runtime::Thinking);
        assert_eq!(runtime_status(None, false, true), Runtime::NoModel);
        assert_eq!(runtime_status(Some(&json!({"pending_swarms": true})), false, true), Runtime::Busy);
    }

    #[test]
    fn usage_is_unavailable_on_a_failed_or_empty_read() {
        let mut sh = marionette_ui::Shell::default();
        assert!(!usage_unavailable(&sh));
        sh.get.insert(USAGE.into(), json!({"session": {"tokens_used": 1}, "session_total": {"session_id": "a"}}));
        assert!(!usage_unavailable(&sh));
        sh.get.insert(USAGE.into(), json!({"session": {}, "session_total": {"read_status": "unavailable"}}));
        assert!(usage_unavailable(&sh));
        sh.get.insert(USAGE.into(), json!({"session": {"read_status": "unavailable"}}));
        assert!(usage_unavailable(&sh));
        sh.get.insert(USAGE.into(), json!({"session": {"tokens_used": 1}}));
        sh.get_errors.insert(USAGE.into(), "HTTP 500".into());
        assert!(usage_unavailable(&sh));
    }

    struct Host(marionette_ui::Shell, Vec<Action>);
    impl ShellHost for Host {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.0
        }
        fn act(&mut self, a: Action) {
            if let Action::Local(k, v) = &a {
                self.0.local.insert(k.clone(), v.clone());
            }
            self.1.push(a);
        }
        fn field(&self, _key: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _key: &str) -> &mut rune::TextEdit {
            unimplemented!()
        }
    }

    #[test]
    fn cost_opens_economics_at_this_session_all_time() {
        let mut h = Host(marionette_ui::Shell::default(), Vec::new());
        open_session_economics(&mut h);
        assert_eq!(h.0.local(ECONOMICS_SCOPE), Some(&json!("conversation")));
        assert_eq!(h.0.local(ECONOMICS_PERIOD), Some(&json!("all")));
        assert_eq!(h.0.local(&wants_key("economics")), Some(&json!(["/api/economics?scope=conversation"])));
        assert!(matches!(h.1.last(), Some(Action::Board(marionette_ui::BoardOp::Open(t))) if t == "economics"));
        // A stored report of the project before this one is no failed read.
        h.0.get.insert("/api/workspace".into(), json!({"repo": "/b"}));
        h.0.local.insert(ECONOMICS_SCOPE.into(), json!("repo"));
        open_session_economics(&mut h);
        assert_eq!(h.0.local(ECONOMICS_ASKED), Some(&json!({"root": "/b", "path": "/api/economics?scope=conversation", "seq": 0})));
    }

    #[test]
    fn a_goal_post_names_the_active_session_and_waits_for_the_last() {
        let mut h = Host(marionette_ui::Shell::default(), Vec::new());
        goal_action(&mut h, "pause");
        assert!(h.1.is_empty(), "no active session, no post");
        h.0.active = Some("s1".into());
        goal_action(&mut h, "pause");
        assert!(matches!(h.1.last(), Some(Action::Post { path, body }) if path == GOAL && body == &json!({"action": "pause", "session_id": "s1"})));
        h.0.posting.insert(GOAL.into());
        let n = h.1.len();
        goal_action(&mut h, "clear");
        assert_eq!(h.1.len(), n, "a second post waits for the first");
    }

    #[test]
    fn the_depth_chip_needs_expert_mode_and_a_known_profile() {
        let mut sh = marionette_ui::Shell::default();
        sh.active = Some("s1".into());
        sh.local.insert(format!("{TASK_PROFILE}s1"), json!({"profile": " micro ", "source": "heuristic", "escalated_from": null}));
        let p = task_profile(&sh).unwrap();
        assert_eq!(p.profile, "MICRO");
        assert_eq!(profile_title(&p), "MICRO \u{2014} source heuristic \u{2014} skipped wiki and CodeGraph auto-inject");
        assert!(!expert(&sh));
        sh.local.insert(SLASH_PREFS.into(), json!({"expert": true, "uses": {}}));
        assert!(expert(&sh));
        sh.local.insert(SLASH_PREFS.into(), json!({"expert": "yes"}));
        assert!(!expert(&sh));
        sh.local.insert(format!("{TASK_PROFILE}s1"), json!({"profile": "huge"}));
        assert!(task_profile(&sh).is_none());
        sh.active = Some("s2".into());
        assert!(task_profile(&sh).is_none(), "the profile of another session does not show");
    }

    #[test]
    fn the_dot_waits_for_the_first_session_state() {
        let mut sh = marionette_ui::Shell::default();
        sh.active = Some("s1".into());
        sh.get.insert("/api/usage".into(), json!({}));
        assert!(dot_pending(&sh, false));
        assert!(!dot_pending(&sh, true), "a running turn shows its own state");
        sh.get.insert(sh.expand(SESSION_STATE), json!({"state": "idle"}));
        assert!(!dot_pending(&sh, false));
    }

    fn failed_read(sh: &mut marionette_ui::Shell, seq: u64) {
        sh.get_errors.insert(USAGE.into(), "HTTP 500".into());
        sh.get_seq.insert(USAGE.into(), seq);
    }

    #[test]
    fn usage_says_unavailable_only_after_the_startup_retries() {
        let mut h = Host(marionette_ui::Shell::default(), Vec::new());
        h.0.active = Some("s1".into());
        failed_read(&mut h.0, 1);
        h.0.now = 100.0;
        for attempt in 0..STARTUP_RETRIES {
            let r = usage_retry_state(&h.0);
            assert_eq!((r.phase, r.attempts), (UsagePhase::Loading, attempt));
            // A new unavailable reply waits one second, then reads again.
            assert_eq!(retry_step(&r, h.0.now), RetryStep::Arm);
            h.act(Action::Local(USAGE_RETRY.into(), json!({"session": "s1", "attempts": attempt, "seq": r.seq, "at": h.0.now + RETRY_WAIT_S})));
            let r = usage_retry_state(&h.0);
            assert_eq!(retry_step(&r, h.0.now + 0.5), RetryStep::None);
            assert_eq!(retry_step(&r, h.0.now + 1.0), RetryStep::Fire);
            h.act(Action::Local(USAGE_RETRY.into(), json!({"session": "s1", "attempts": attempt + 1, "seq": r.seq, "at": NEVER})));
            // No second read before the reply of this one.
            assert_eq!(retry_step(&usage_retry_state(&h.0), h.0.now + 5.0), RetryStep::None);
            failed_read(&mut h.0, r.seq + 1);
        }
        let r = usage_retry_state(&h.0);
        assert_eq!(r.phase, UsagePhase::Unavailable);
        assert_eq!(retry_step(&r, h.0.now + 5.0), RetryStep::None);
    }

    #[test]
    fn a_session_change_or_a_manual_retry_starts_the_count_again() {
        let mut h = Host(marionette_ui::Shell::default(), Vec::new());
        h.0.active = Some("s1".into());
        failed_read(&mut h.0, 4);
        h.act(Action::Local(USAGE_RETRY.into(), json!({"session": "s1", "attempts": STARTUP_RETRIES})));
        assert_eq!(usage_retry_state(&h.0).phase, UsagePhase::Unavailable);
        h.0.active = Some("s2".into());
        assert_eq!(usage_retry_state(&h.0).phase, UsagePhase::Loading);
        h.0.active = Some("s1".into());
        manual_usage_retry(&mut h);
        assert!(matches!(h.1.last(), Some(Action::Refresh(p)) if p == USAGE));
        let r = usage_retry_state(&h.0);
        assert_eq!((r.phase, r.attempts), (UsagePhase::Loading, 0));
        assert_eq!(retry_step(&r, 1e9), RetryStep::None, "the retry waits for its reply");
    }

    #[test]
    fn a_reply_of_another_chat_spends_no_retries() {
        let mut h = Host(marionette_ui::Shell::default(), Vec::new());
        h.0.get.insert(USAGE.into(), json!({"session": {"tokens_used": 1}, "session_total": {"session_id": "s1"}}));
        h.0.get_seq.insert(USAGE.into(), 1);
        h.0.active = Some("s1".into());
        assert!(usage_retry_watch(&h, &usage_retry_state(&h.0)).is_some());
        h.0.active = Some("s2".into());
        assert!(usage_retry_watch(&h, &usage_retry_state(&h.0)).is_none());
    }

    #[test]
    fn a_usable_read_spends_the_startup_retries() {
        let mut sh = marionette_ui::Shell::default();
        sh.active = Some("s1".into());
        sh.get.insert(USAGE.into(), json!({"session": {"tokens_used": 1}, "session_total": {"session_id": "s1"}}));
        sh.get_seq.insert(USAGE.into(), 1);
        let r = usage_retry_state(&sh);
        assert_eq!(retry_step(&r, 0.0), RetryStep::Settle);
        sh.local.insert(USAGE_RETRY.into(), json!({"session": "s1", "attempts": STARTUP_RETRIES}));
        assert_eq!(retry_step(&usage_retry_state(&sh), 0.0), RetryStep::None);
        // A later failure then shows at once, as in React.
        failed_read(&mut sh, 2);
        assert_eq!(usage_retry_state(&sh).phase, UsagePhase::Unavailable);
    }
}
