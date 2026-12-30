//! The banners strip at the top of the chat surface (React `UpdateBanner.tsx`,
//! `ProviderKeyBanner.tsx`, `KeyBootstrapBanner.tsx`, placed by `App.tsx`).
//!
//! An overlay slot of the app (`apps/desktop`, cargo feature `banners`). The app draws [`view`] at
//! the top of the chat column, above the header and the timeline. It is not a modal.
//!
//! The contract of an overlay slot:
//! - [`WANTS`]: `GET` paths that the app fetches with the other `WANTS` of the window.
//! - [`sync`]: runs in each poll of the app. It returns true when it changed the state.
//! - [`view`]: the slot. `None` draws nothing.
//!
//! The three strips, top to bottom:
//! - The update banner. It runs the Electron update check (`updates.check`) once at the start and
//!   each 30 minutes, and shows only when a new release is ready. "Restart now" runs
//!   `updates.apply`. The push events of the updater (`onProgress`, `onAvailable`) come as the last
//!   payload in `shell.local[UPDATE_PROGRESS]`.
//! - The provider key banner: the pilot runs, but no key drives workers.
//! - The key bootstrap banner: a provider key did not save at startup.
//!
//! Each Electron call is a post to `/bridge/desktop/<call>` with the body `{"args": [...]}`.

use marionette_ui::modal;
use marionette_ui::settings;
use marionette_ui::shell::UPDATE_PROGRESS;
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Align, Anim, Color, Curve, Easing, El, Icon, Key, KeyEvent, LoopSpec, TextStyle, Tx, col, el, icon, row, text};
use std::rc::Rc;
use serde_json::{Value, json};

/// `api.config()`: `pilot_ready`, `workers_ready`, `agentic_ready`, `key_bootstrap_issues`.
const CONFIG: &str = "/api/config";
/// `api.config(activeSessionId)` (App.tsx `fetchConfig`): the config of the active session.
const SESSION_CONFIG: &str = "/api/config?session_id={session}";

/// The `GET` paths that this part reads.
pub const WANTS: &[&str] = &[CONFIG, SESSION_CONFIG];

/// `marionette_client::DESKTOP_BRIDGE`. The part does not depend on the client crate.
const DESKTOP_BRIDGE: &str = "/bridge/desktop/";

fn bridge(call: &str) -> String {
    format!("{DESKTOP_BRIDGE}{call}")
}

/// `shell.local` key: the update that the banner found (`UpdateAvailability`, `{kind, version,
/// behind, branch}`), or no value. React gives it to `App` with `onAvailabilityChange` for the
/// status bar pill. The pill can read this key.
pub const AVAILABLE: &str = "banners.available";

// ---- Local state keys (`shell.local`) ----

/// The time (`Shell::now`) of the last update check that this part started.
const LAST_CHECK: &str = "banners.last_check";
/// The check reply that this part handled last (React reads each promise once).
const CHECK_SEEN: &str = "banners.check_seen";
/// True while the reply of this part's own apply is still to handle.
const APPLY_WAIT: &str = "banners.apply_wait";
/// `committedRef`: the time (`Shell::now`) of the press on Restart, while the apply runs. A value
/// is React's `harness-update-committing`, no value is `harness-update-idle`: the status bar pill
/// reads this key to show "Preparing update" in step with the banner.
pub const COMMITTED: &str = "banners.committed";
/// The pill's `harness-update-apply`: the status bar sets a new value (the time of its press) and
/// this part runs the one apply path (`restart`).
pub const APPLY_REQUEST: &str = "banners.apply_request";
/// The window `focus` event: the app sets the time (`Shell::now`) of each window focus here. The
/// part checks again on a focus, at most once in `MIN_GAP_SECONDS`.
pub const WINDOW_FOCUS: &str = "app.window_focus";
/// `readyRef`: an update latched.
const READY: &str = "banners.ready";
/// `applying` and `progress`: the progress text while it shows (null: the ready view). The status
/// bar pill shows the same text while `COMMITTED` has a value.
pub const PROGRESS: &str = "banners.progress";
/// `shell.local` key of the status bar toast (React `showToast`, the `harness-toast` event):
/// `{"id", "message", "tone", "at"}`. The status bar (`mn_statusbar::TOAST`) draws it as the
/// toast pill. This part does not depend on the status bar crate, so it copies the name.
pub const TOAST: &str = "statusbar.toast";
/// `onboarding.gate` of `features/onboarding/src/lib.rs`: "done" stops the first-run auto-open for
/// the session, as React `setManual(true)`.
const ONBOARDING_GATE: &str = "onboarding.gate";
/// The last `APPLY_REQUEST` and `WINDOW_FOCUS` values that this part handled.
const APPLY_REQUEST_SEEN: &str = "banners.apply_request_seen";
const WINDOW_FOCUS_SEEN: &str = "banners.window_focus_seen";
/// `lastRuntimeNoteRef`: the last `runtimeNote` that this part showed.
const RUNTIME_NOTE: &str = "banners.runtime_note";
/// The last `UPDATE_PROGRESS` payload that this part handled.
const PROGRESS_SEEN: &str = "banners.progress_seen";
/// The dismiss state of each strip (React `dismissed`, until the next launch).
const UPDATE_DISMISSED: &str = "banners.update_dismissed";
const KEY_DISMISSED: &str = "banners.key_dismissed";
const BOOT_DISMISSED: &str = "banners.boot_dismissed";
/// The mount count of the key strip and the bootstrap strip. A strip that comes back is a new
/// element (new keys), as a React remount: the modal then finds no old button to focus.
const KEY_MOUNT: &str = "banners.key_mount";
const BOOT_MOUNT: &str = "banners.boot_mount";
/// The open confirm (`window.confirm`): `{"kind": "dirty"|"installer", "text": ...}`.
const CONFIRM: &str = "banners.confirm";
/// The modal id of the confirm.
const CONFIRM_MODAL: &str = "banners-confirm";

/// React re-checks every 30 minutes.
const RECHECK_SECONDS: f64 = 30.0 * 60.0;
/// `MIN_GAP_MS`: a check on window focus waits 5 minutes after the last check.
const MIN_GAP_SECONDS: f64 = 5.0 * 60.0;
/// The apply watchdog: 90 s.
const WATCHDOG_SECONDS: f64 = 90.0;
const STALL_TEXT: &str = "Update is taking longer than expected. Try Restart again, or download from GitHub releases if it keeps stalling.";
const INSTALLING_TEXT: &str = "Installing app shell \u{2014} Marionette will relaunch";

// ---- Icons (lucide-react 1.21.0, paths as they are) ----

macro_rules! lucide {
    ($id:ident, $name:literal, $body:literal) => {
        static $id: Icon = Icon {
            name: $name,
            view: 24.0,
            body: concat!(r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#, $body, "</g>"),
        };
    };
}

lucide!(ARROW_UP_CIRCLE, "mn-banners-circle-arrow-up", r#"<circle cx="12" cy="12" r="10"/><path d="m16 12-4-4-4 4"/><path d="M12 16V8"/>"#);
lucide!(
    REFRESH,
    "mn-banners-refresh-cw",
    r#"<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>"#
);
lucide!(
    KEY_ROUND,
    "mn-banners-key-round",
    r#"<path d="M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z"/><circle cx="16.5" cy="7.5" r=".5" fill="currentColor"/>"#
);
lucide!(
    ALERT,
    "mn-banners-triangle-alert",
    r#"<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>"#
);
lucide!(X, "mn-banners-x", r#"<path d="M18 6 6 18"/><path d="m6 6 12 12"/>"#);

// ---- Update availability (`lib/updateAvailability.ts`) ----

/// `UpdateAvailability`.
#[derive(Clone, Debug, PartialEq)]
enum Availability {
    Release { version: String, behind: u64, branch: String },
    Commits { behind: u64, branch: String, version: String },
}

impl Availability {
    fn to_json(&self) -> Value {
        match self {
            Self::Release { version, behind, branch } => json!({"kind": "release", "version": version, "behind": behind, "branch": branch}),
            Self::Commits { behind, branch, version } => json!({"kind": "commits", "version": version, "behind": behind, "branch": branch}),
        }
    }
}

fn text_of(v: &Value) -> String {
    v.as_str().map(str::trim).unwrap_or_default().to_owned()
}

/// JavaScript truthiness of a field.
fn truthy(v: &Value) -> bool {
    match v {
        Value::Bool(b) => *b,
        Value::Null => false,
        Value::Number(n) => n.as_f64().is_some_and(|n| n != 0.0 && !n.is_nan()),
        Value::String(t) => !t.is_empty(),
        _ => true,
    }
}

/// `count`: a positive whole number, else 0.
fn count(v: &Value) -> u64 {
    let n = v.as_f64().or_else(|| v.as_str().and_then(|t| t.trim().parse().ok()));
    n.filter(|n| n.is_finite() && *n > 0.0).map_or(0, |n| n.floor() as u64)
}

/// `parseUpdateAvailability`.
fn parse_availability(res: &Value) -> Option<Availability> {
    if !res.is_object() || (!truthy(&res["available"]) && !truthy(&res["downloaded"])) {
        return None;
    }
    let latest = text_of(&res["latest"]);
    let current = [&res["current"], &res["shellVersion"], &res["currentVersion"]].into_iter().map(text_of).find(|t| !t.is_empty()).unwrap_or_default();
    let behind = count(&res["behind"]);
    let branch = Some(text_of(&res["branch"])).filter(|b| !b.is_empty()).unwrap_or_else(|| "main".into());
    let installer = truthy(&res["downloaded"]) || truthy(&res["packagedAvailable"]) || truthy(&res["installerUpdateRequired"]);
    let bare = |v: &str| v.strip_prefix(['v', 'V']).unwrap_or(v).to_owned();
    let new_version = !latest.is_empty() && bare(&latest) != bare(&current);
    if new_version || installer || behind == 0 {
        return Some(Availability::Release { version: latest, behind, branch });
    }
    Some(Availability::Commits { behind, branch, version: current })
}

/// `releaseFromProgress`.
fn release_from_progress(version: &Value) -> Availability {
    Availability::Release { version: text_of(version), behind: 0, branch: "main".into() }
}

/// `versionLabel`.
fn version_label(version: &str) -> String {
    if version.is_empty() {
        "A new version".into()
    } else if version.starts_with('v') {
        version.into()
    } else {
        format!("v{version}")
    }
}

// ---- Progress text (`lib/updateMessages.ts`) ----

fn calm_stage_label(stage: &str) -> &'static str {
    match stage {
        "fetch" => "Fetching latest changes",
        "pull" => "Updating source",
        "deps" => "Updating dependencies",
        "build" => "Rebuilding app",
        "done" => "Update ready -- relaunching",
        "prepare" => "Preparing update",
        _ => "Updating",
    }
}

/// `RAW_TOOL_OUTPUT`: case-insensitive prefixes of raw tool output.
const RAW_PREFIXES: &[&str] = &[
    "npm warn",
    "npm error",
    "npm notice",
    "npm err!",
    "warning:",
    "remote:",
    "receiving objects",
    "resolving deltas",
    "compressing objects",
    "counting objects",
    "collecting ",
    "downloading ",
    "installing collected",
    "requirement already",
    "successfully installed",
    "building wheel",
    "preparing metadata",
    "deprecated ",
    "up to date",
];

/// `looksLikeRawToolOutput`.
fn looks_like_raw_tool_output(message: &str) -> bool {
    if message.is_empty() {
        return false;
    }
    if message.contains('\n') || message.encode_utf16().count() > 120 {
        return true;
    }
    let m = message.trim().to_lowercase();
    if RAW_PREFIXES.iter().any(|p| m.starts_with(p)) {
        return true;
    }
    // `audited \d`, `added \d+ packages`, `found \d+ vulnerabilit`.
    let digit_after = |p: &str| m.strip_prefix(p).is_some_and(|r| r.starts_with(|c: char| c.is_ascii_digit()));
    if digit_after("audited ") {
        return true;
    }
    let number_then = |p: &str, tail: &str| {
        m.strip_prefix(p).is_some_and(|r| {
            let rest = r.trim_start_matches(|c: char| c.is_ascii_digit());
            rest.len() < r.len() && rest.starts_with(tail)
        })
    };
    number_then("added ", " packages") || number_then("found ", " vulnerabilit")
}

/// `sanitizeUpdateMessage`.
fn sanitize_update_message(stage: &str, message: &str) -> String {
    if message.is_empty() || looks_like_raw_tool_output(message) {
        calm_stage_label(stage).to_owned()
    } else {
        message.to_owned()
    }
}

/// `showProgress`: the progress text of an event payload.
fn progress_text(p: &Value) -> String {
    let base = sanitize_update_message(p["stage"].as_str().unwrap_or(""), p["message"].as_str().unwrap_or(""));
    // `/\d%\s*$/`.
    let has_pct = {
        let t = base.trim_end();
        t.strip_suffix('%').is_some_and(|r| r.ends_with(|c: char| c.is_ascii_digit()))
    };
    match &p["percent"] {
        Value::Null => base,
        _ if has_pct => base,
        Value::Number(n) => format!("{base} {n}%"),
        Value::String(t) => format!("{base} {t}%"),
        other => format!("{base} {other}%"),
    }
}

/// The message of a client error (`<path>: HTTP <code>: <message>` or `<path>: <message>`).
fn error_message(e: &str) -> &str {
    let rest = e.split_once(": HTTP ").and_then(|(_, r)| r.split_once(": ")).map(|(_, m)| m);
    let msg = rest.or_else(|| e.split_once(": ").map(|(_, m)| m)).unwrap_or(e).trim();
    if msg.is_empty() { e } else { msg }
}

// ---- State helpers ----

fn local<'a, S: ShellHost>(s: &'a S, key: &str) -> Option<&'a Value> {
    s.shell().local(key).filter(|v| !v.is_null())
}

fn flag<S: ShellHost>(s: &S, key: &str) -> bool {
    local(s, key).and_then(Value::as_bool).unwrap_or(false)
}

fn set<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    s.act(Action::Local(key.into(), v));
}

fn committed<S: ShellHost>(s: &S) -> bool {
    local(s, COMMITTED).is_some()
}

/// `latch`.
fn latch<S: ShellHost>(s: &mut S, next: Option<Availability>) {
    let Some(next) = next else { return };
    set(s, READY, json!(true));
    set(s, AVAILABLE, next.to_json());
}

/// `revokeAvailability`.
fn revoke<S: ShellHost>(s: &mut S) {
    set(s, READY, json!(false));
    set(s, AVAILABLE, Value::Null);
}

/// `clearCheckProgress`.
fn clear_check_progress<S: ShellHost>(s: &mut S) {
    if flag(s, READY) {
        return;
    }
    set(s, PROGRESS, Value::Null);
}

/// `settleApply`.
fn settle_apply<S: ShellHost>(s: &mut S) {
    set(s, COMMITTED, Value::Null);
    set(s, PROGRESS, Value::Null);
}

/// `toastDurationMs` of `lib/harnessToast.ts`, in seconds.
fn toast_seconds(message: &str) -> f64 {
    const PROBLEM_WORDS: &[&str] = &["unavailable", "failed", "error", "refused", "could not", "cannot", "did not"];
    let text = message.to_lowercase();
    if PROBLEM_WORDS.iter().any(|w| text.contains(w)) {
        return 12.0;
    }
    (2.0 + text.encode_utf16().count() as f64 * 0.06).clamp(4.0, 12.0)
}

/// `showToast(message)`: a warn toast in the status bar until `until` (`Shell::now` plus
/// `toastDurationMs`). A new toast gets a new id, so the same text again starts its time again.
fn toast<S: ShellHost>(s: &mut S, message: &str) {
    let id = local(s, TOAST).and_then(|t| t["id"].as_u64()).unwrap_or(0) + 1;
    let now = s.shell().now;
    set(s, TOAST, json!({"id": id, "message": message, "tone": "warn", "at": now, "until": now + toast_seconds(message)}));
}

/// The React `setTimeout` of the toast: clears the toast when its time is over (true: the view
/// must draw again), else asks for a wake at that time, so an idle window removes it too.
fn expire_toast<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let Some(until) = local(s, TOAST).and_then(|t| t["until"].as_f64()) else {
        return false;
    };
    let left = until - s.shell().now;
    if left <= 0.0 {
        set(s, TOAST, Value::Null);
        return true;
    }
    tx.wake_after(std::time::Duration::from_secs_f64(left));
    false
}

/// `recover`: back to the ready view, with a toast.
fn recover<S: ShellHost>(s: &mut S, message: &str) {
    settle_apply(s);
    toast(s, message);
}

/// `check`: runs `updates.check` (never while an apply runs).
fn check<S: ShellHost>(s: &mut S) {
    if committed(s) {
        return;
    }
    let now = s.shell().now;
    set(s, LAST_CHECK, json!(now));
    set(s, CHECK_SEEN, Value::Null);
    s.act(Action::Post { path: bridge("updates.check"), body: json!({"args": []}) });
}

/// The reply of a check.
fn handle_check<S: ShellHost>(s: &mut S, reply: &Result<Value, String>) {
    if committed(s) {
        return;
    }
    let res = match reply {
        Ok(v) => v,
        Err(_) => {
            clear_check_progress(s);
            return;
        }
    };
    if truthy(&res["busy"]) {
        return;
    }
    // `runtimeStale` with a new `runtimeNote`: one toast for each note.
    if truthy(&res["runtimeStale"]) {
        let note = text_of(&res["runtimeNote"]);
        if !note.is_empty() && local(s, RUNTIME_NOTE).and_then(Value::as_str) != Some(note.as_str()) {
            set(s, RUNTIME_NOTE, json!(note));
            toast(s, &note);
        }
    }
    if let Some(found) = parse_availability(res) {
        latch(s, Some(found));
    } else if truthy(&res["error"]) {
        // A transient failure keeps a latched update.
        clear_check_progress(s);
    } else {
        revoke(s);
        clear_check_progress(s);
    }
}

/// `restart`: the one apply driver.
fn restart<S: ShellHost>(s: &mut S, strategy: Option<&str>) {
    if committed(s) {
        return;
    }
    let now = s.shell().now;
    set(s, COMMITTED, json!(now));
    set(s, PROGRESS, json!("Preparing update"));
    set(s, APPLY_WAIT, json!(true));
    let args = match strategy {
        Some(st) => json!([{ "strategy": st }]),
        None => json!([]),
    };
    let path = bridge("updates.apply");
    s.act(Action::ForgetPost(path.clone()));
    s.act(Action::Post { path, body: json!({ "args": args }) });
}

/// The reply of an apply.
fn handle_apply<S: ShellHost>(s: &mut S, reply: &Result<Value, String>) {
    let r = match reply {
        Ok(v) => v,
        Err(e) => {
            recover(s, &format!("Update failed: Error: {}", error_message(e)));
            return;
        }
    };
    if r["ok"] == false {
        let error = text_of(&r["error"]);
        let or = |fallback: &str| if error.is_empty() { fallback.to_owned() } else { error.clone() };
        match r["code"].as_str().unwrap_or("") {
            "no_update" => {
                revoke(s);
                settle_apply(s);
            }
            "dirty" => {
                recover(s, &or("You have local self-edits."));
                open_confirm(s, "dirty", "You have local self-edits in your Marionette checkout.\n\nStash them, update, then reapply them automatically?");
            }
            "diverged" | "conflict" => recover(s, &or("Your checkout has diverged from origin.")),
            "installer_required" => {
                recover(s, &or("Install the latest Marionette release to finish updating the app shell."));
                let lead = or("Could not finish the app shell update.");
                open_confirm(s, "installer", &format!("{lead}\n\nOpen the GitHub releases page to download the installer?"));
            }
            _ => recover(s, &format!("Update failed: {}", or("no update available"))),
        }
        return;
    }
    if r["ok"] == true && truthy(&r["packagedInstallPending"]) {
        // The window relaunches: the watchdog stops.
        set(s, COMMITTED, json!(f64::MAX));
        set(s, PROGRESS, json!(INSTALLING_TEXT));
    }
}

/// One push event of the updater (`onProgress`, or `onAvailable` when it has no `stage`).
fn handle_event<S: ShellHost>(s: &mut S, p: &Value) {
    if !p.is_object() {
        return;
    }
    let Some(stage) = p["stage"].as_str().filter(|t| !t.is_empty()) else {
        // `onAvailable`.
        if !committed(s) {
            latch(s, parse_availability(p));
        }
        return;
    };
    match stage {
        "idle" => clear_check_progress(s),
        "error" => {
            settle_apply(s);
            if let Some(m) = p["message"].as_str().filter(|m| !m.is_empty()) {
                toast(s, m);
            }
        }
        _ if committed(s) => {
            // The apply waits for the download, so the watchdog counts from its last progress.
            if stage == "download" {
                let now = s.shell().now;
                set(s, COMMITTED, json!(now));
            }
            set(s, PROGRESS, json!(progress_text(p)));
        }
        "available" | "downloaded" => {
            latch(s, Some(release_from_progress(&p["version"])));
            set(s, PROGRESS, Value::Null);
        }
        // Updater work before a commit does not show.
        _ => {}
    }
}

fn open_confirm<S: ShellHost>(s: &mut S, kind: &str, message: &str) {
    set(s, CONFIRM, json!({"kind": kind, "text": message}));
    modal::open(s, CONFIRM_MODAL, None);
}

fn answer_confirm<S: ShellHost>(s: &mut S, ok: bool) {
    let kind = local(s, CONFIRM).and_then(|c| c["kind"].as_str()).unwrap_or("").to_owned();
    set(s, CONFIRM, Value::Null);
    modal::close(s, false);
    if !ok {
        return;
    }
    match kind.as_str() {
        "dirty" => restart(s, Some("stash")),
        "installer" => s.act(Action::PostOnly { path: bridge("updates.openReleases"), body: json!({"args": []}) }),
        _ => {}
    }
}

/// Runs in each poll of the app. Returns true when it changed the state.
pub fn sync<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let mut changed = expire_toast(s, tx);
    let now = s.shell().now;
    let check_path = bridge("updates.check");
    let apply_path = bridge("updates.apply");

    // Check now, then every 30 minutes.
    let due = match local(s, LAST_CHECK).and_then(Value::as_f64) {
        None => true,
        Some(last) => now - last >= RECHECK_SECONDS,
    };
    if due && !committed(s) && !s.shell().is_posting(&check_path) {
        check(s);
        changed = true;
    }

    // A window focus checks again, at most once in five minutes.
    if let Some(focus) = local(s, WINDOW_FOCUS).cloned()
        && local(s, WINDOW_FOCUS_SEEN) != Some(&focus)
    {
        set(s, WINDOW_FOCUS_SEEN, focus);
        let last = local(s, LAST_CHECK).and_then(Value::as_f64).unwrap_or(f64::MIN);
        if now - last >= MIN_GAP_SECONDS && !committed(s) && !s.shell().is_posting(&check_path) {
            check(s);
        }
        changed = true;
    }

    // A press on the status bar pill runs the same apply path.
    if let Some(req) = local(s, APPLY_REQUEST).cloned()
        && local(s, APPLY_REQUEST_SEEN) != Some(&req)
    {
        set(s, APPLY_REQUEST_SEEN, req);
        restart(s, None);
        changed = true;
    }

    // A strip that does not show (its condition is false, or the wizard or the onboarding overlay
    // is up) unmounts in React, so its `dismissed` state starts again when it comes back.
    let shown = strips_shown(s);
    for (dismissed, mount, on) in [(KEY_DISMISSED, KEY_MOUNT, shown.0), (BOOT_DISMISSED, BOOT_MOUNT, shown.1)] {
        let state = local(s, mount).cloned().unwrap_or(json!({"n": 0, "on": false}));
        if state["on"] != on {
            let n = state["n"].as_u64().unwrap_or(0) + u64::from(on);
            set(s, mount, json!({"n": n, "on": on}));
            changed = true;
        }
        if !on && local(s, dismissed).is_some() {
            set(s, dismissed, Value::Null);
            changed = true;
        }
    }

    // The reply of a check (this part's, or one that another surface ran).
    if !s.shell().is_posting(&check_path)
        && let Some(reply) = s.shell().posted(&check_path).cloned()
    {
        let seen = json!(match &reply {
            Ok(v) => json!({"ok": v}),
            Err(e) => json!({"err": e}),
        });
        if local(s, CHECK_SEEN) != Some(&seen) {
            set(s, CHECK_SEEN, seen);
            handle_check(s, &reply);
            changed = true;
        }
    }

    // The reply of this part's apply.
    if flag(s, APPLY_WAIT)
        && !s.shell().is_posting(&apply_path)
        && let Some(reply) = s.shell().posted(&apply_path).cloned()
    {
        set(s, APPLY_WAIT, json!(false));
        handle_apply(s, &reply);
        changed = true;
    }

    // The watchdog. An apply that still runs can wait for a long download, and it always replies.
    if let Some(at) = local(s, COMMITTED).and_then(Value::as_f64)
        && now - at > WATCHDOG_SECONDS
        && !s.shell().is_posting(&apply_path)
    {
        set(s, APPLY_WAIT, json!(false));
        recover(s, STALL_TEXT);
        changed = true;
    }

    // The push events of the updater.
    if let Some(p) = s.shell().local(UPDATE_PROGRESS).cloned().filter(|v| !v.is_null())
        && local(s, PROGRESS_SEEN) != Some(&p)
    {
        set(s, PROGRESS_SEEN, p.clone());
        handle_event(s, &p);
        changed = true;
    }
    ask_wakes(s, tx);
    changed
}

/// The longest wake that [`ask_wakes`] asks for (one year).
const MAX_WAKE_SECONDS: f64 = 365.0 * 86_400.0;

/// The React timers of the banner: the 30-minute re-check (`setInterval`) and the 90 s apply
/// watchdog (`setTimeout`). An idle window polls only on a wake, so ask for one at each time.
fn ask_wakes<S: ShellHost>(s: &S, tx: &mut Tx) {
    let now = s.shell().now;
    // A packaged install sets `COMMITTED` to `f64::MAX` (the watchdog stops): that time is not a
    // wake. `Duration::from_secs_f64` panics on a value that does not fit, so only a finite wait
    // of less than one year asks for a wake.
    let wake = |tx: &mut Tx, left: f64| {
        if left.is_finite() && left < MAX_WAKE_SECONDS {
            tx.wake_after(std::time::Duration::from_secs_f64(left.max(0.0)));
        }
    };
    // An overdue re-check waits for an apply or a check in flight, which wake the app
    // themselves. A zero wake on each poll would draw each frame.
    if let Some(left) = local(s, LAST_CHECK).and_then(Value::as_f64).map(|last| last + RECHECK_SECONDS - now).filter(|l| *l > 0.0) {
        wake(tx, left);
    }
    // The watchdog fires when more than 90 s passed, so wake a little after it.
    if let Some(at) = local(s, COMMITTED).and_then(Value::as_f64)
        && !s.shell().is_posting(&bridge("updates.apply"))
    {
        wake(tx, at + WATCHDOG_SECONDS - now + 0.05);
    }
}

// ---- View ----

/// `transition` with `duration-fast` and the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// `text-ui-<size>` with a weight.
fn font(size: f32, weight: f32) -> TextStyle {
    settings::font(size, weight)
}

/// `hover:brightness-110` of a filled button: the fill and the text at 110%.
fn brighter(c: Color) -> Color {
    c.brightness(1.1)
}

/// `TITLEBAR_*` of `lib/titlebarSafe.ts`.
const TRAFFIC_PAD: f32 = 120.0;
const CHROME_PAD: f32 = 24.0;
const TITLEBAR_BAND: f32 = 40.0;

/// `titlebarLeftPad` for a strip at (`left`, `top`) in the window.
fn left_pad(left: f32, top: f32) -> f32 {
    if top >= TITLEBAR_BAND {
        return CHROME_PAD;
    }
    CHROME_PAD.max(TRAFFIC_PAD - left.max(0.0))
}

/// The strip frame: `flex items-center pr-4 border-b select-none shrink-0`.
fn strip(key: &str, gap: f32, py: f32, fill: Color, border: Color, pad: f32) -> El {
    row()
        .key(key.to_owned())
        .w_full()
        .shrink_by(0.0)
        .items_center()
        .gap(gap)
        .pl(pad)
        .pr(rem(1.0))
        .py(py)
        .fill(fill)
        .border_sides([0.0, 0.0, 1.0, 0.0], border)
        .border_layout()
}

/// The press of a banner button: a pointer press, and Enter and Space on a focused button (Chrome
/// presses a focused `<button>` on both keys).
trait Pressable {
    fn pressable<S: ShellHost>(self, f: impl Fn(&mut S, &mut Tx) + 'static) -> Self;
    /// As `pressable`, and the handler gets `by_key`: true for Enter and Space. The key handler
    /// takes both keys before Rune's own Space press, so `on_press` is a pointer press only.
    fn pressable_by<S: ShellHost>(self, f: impl Fn(&mut S, &mut Tx, bool) + 'static) -> Self;
}

impl Pressable for El {
    fn pressable<S: ShellHost>(self, f: impl Fn(&mut S, &mut Tx) + 'static) -> Self {
        self.pressable_by(move |s: &mut S, tx: &mut Tx, _| f(s, tx))
    }

    fn pressable_by<S: ShellHost>(self, f: impl Fn(&mut S, &mut Tx, bool) + 'static) -> Self {
        let f = Rc::new(f);
        let on_key = f.clone();
        self.on_press(move |s: &mut S, tx: &mut Tx| f(s, tx, false)).on_key(move |s: &mut S, k: &KeyEvent, tx: &mut Tx| {
            let space = matches!(&k.key, Key::Text(t) if t == " ");
            if !(k.key == Key::Enter || space) || k.mods != Default::default() {
                return false;
            }
            on_key(s, tx, true);
            true
        })
    }
}

/// React `focusSettingsPage("providers")` with `openRightTo("settings")`. A pointer press opens
/// the overlay as the gear does (`open_by_pointer`: no focus ring on its close button). Enter
/// opens it from the keyboard (`focus_page`).
fn open_settings_page<S: ShellHost>(s: &mut S, id: &str, by_key: bool) {
    if by_key {
        settings::focus_page(s, id);
        return;
    }
    *s.field_mut(settings::SEARCH) = rune::TextEdit::new("");
    s.act(Action::Local(settings::PAGE.into(), json!(id)));
    settings::open_by_pointer(s);
}

/// A filled action button: `px-2.5 rounded-md font-semibold text-ui-11 text-panel
/// hover:brightness-110 transition`, with `py` and the fill.
fn action_button<S: ShellHost>(key: &str, label: &str, py: f32, fill: Color, ring: Color, on_press: impl Fn(&mut S, &mut Tx, bool) + 'static) -> El {
    let c = colors();
    row()
        .key(key.to_owned())
        .role("button")
        .label(label.to_owned())
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        // A `<button>` is a flex item with `flex-shrink: 1`: on a narrow strip its label wraps,
        // centered, as the title and the help line do.
        .shrink()
        .items_center()
        .justify_center()
        .px(rem(0.625))
        .py(py)
        .radius(settings::radius_md())
        .fill(fill)
        .hover(brighter(fill))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .focus_ring(2.0, -2.0, ring)
        .pressable_by(on_press)
        .child(text(label.to_owned()).key(format!("{key}-text")).font(font(11.0, 600.0)).color(c.panel).group_color(brighter(c.panel)).wrap().shrink().align(Align::Center))
}

/// The dismiss button: `p-1 rounded text-muted hover:text-txt hover:bg-edge/40 transition`.
fn dismiss_button<S: ShellHost>(key: &str, label: &str, on_press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let c = colors();
    el().key(key.to_owned())
        .role("button")
        .label(label.to_owned())
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .shrink_by(0.0)
        .padding(rem(0.25))
        .radius(settings::radius())
        .hover(c.edge.alpha(0.4))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .focus_ring(2.0, -2.0, c.accent)
        .pressable(on_press)
        .child(icon(&X, 13.0).key(format!("{key}-icon")).color(c.muted).group_color(c.txt))
}

/// The update banner (`UpdateBanner`): only for a release.
fn update_banner<S: ShellHost>(s: &S, pad: f32) -> Option<El> {
    if flag(s, UPDATE_DISMISSED) {
        return None;
    }
    let available = local(s, AVAILABLE)?;
    if available["kind"] != "release" {
        return None;
    }
    let c = colors();
    let size = 12.0;
    let mut bar = strip("update-banner", rem(0.75), rem(0.5), c.accent.alpha(0.1), c.accent.alpha(0.3), pad)
        .child(icon(&ARROW_UP_CIRCLE, 15.0).key("update-banner-icon").color(c.accent).shrink_by(0.0));
    if let Some(progress) = local(s, PROGRESS) {
        let progress = progress.as_str().filter(|p| !p.is_empty()).unwrap_or("Updating").to_owned();
        bar = bar.child(
            row()
                .key("update-banner-progress")
                .items_center()
                .gap(rem(0.5))
                .min_w(0.0)
                .child(icon(&REFRESH, 12.0).key("update-banner-spin").color(c.accent).looping(LoopSpec::rotation(1.0)))
                .child(text(progress).key("update-banner-progress-text").font(font(size, 400.0)).color(c.txt).wrap().shrink()),
        );
        return Some(bar);
    }
    let version = version_label(available["version"].as_str().unwrap_or(""));
    bar = bar
        .child(text(format!("{version} of Marionette is ready.")).key("update-banner-title").font(font(size, 500.0)).color(c.txt).wrap().shrink())
        .child(text("Restart to finish updating.").key("update-banner-help").font(font(size, 400.0)).color(c.muted).wrap().shrink())
        .child(el().key("update-banner-space").grow(1.0))
        .child(action_button::<S>("update-banner-restart", "Restart now", rem(0.25), c.accent, c.bg, |s, tx, _| {
            // The button goes away: Chrome then drops the focus to the page.
            tx.instant();
            tx.blur();
            restart(s, None);
        }))
        .child(dismiss_button::<S>("update-banner-dismiss", "Dismiss (updates on next relaunch)", |s, tx| {
            tx.instant();
            tx.blur();
            set(s, UPDATE_DISMISSED, json!(true));
        }));
    Some(bar)
}

/// `ProviderKeyBanner` and `KeyBootstrapBanner`: one icon, a title, a help line, a button and the
/// dismiss button.
#[allow(clippy::too_many_arguments)]
fn notice_strip<S: ShellHost>(
    key: &str,
    tint: Color,
    border: Color,
    glyph: &'static Icon,
    title: &str,
    help: &str,
    button: El,
    dismiss_label: &str,
    dismissed_key: &'static str,
    pad: f32,
) -> El {
    let c = colors();
    let size = 11.5;
    strip(key, rem(0.625), rem(0.375), tint.alpha(0.1), border, pad)
        .child(icon(glyph, 13.0).key(format!("{key}-icon")).color(tint).shrink_by(0.0))
        .child(text(title.to_owned()).key(format!("{key}-title")).font(font(size, 500.0)).color(c.txt).wrap().shrink())
        .child(text(help.to_owned()).key(format!("{key}-help")).font(font(size, 400.0)).color(c.muted).wrap().shrink())
        .child(el().key(format!("{key}-space")).grow(1.0))
        .child(button)
        .child(dismiss_button::<S>(&format!("{key}-dismiss"), dismiss_label, move |s, tx| {
            tx.instant();
            tx.blur();
            set(s, dismissed_key, json!(true));
        }))
}

/// "Add key" (`onAddKey`): `setManual(true)`, so the first-run overlay does not open by itself
/// after this in the session, then `setShowWizard(true)`.
fn add_key<S: ShellHost>(s: &mut S, tx: &mut Tx) {
    tx.instant();
    set(s, ONBOARDING_GATE, json!("done"));
    modal::open_from(s, tx, modal::WIZARD);
}

/// `pilot_ready && (workers_ready ?? agentic_ready) === false`.
fn workers_gap(config: &Value) -> bool {
    if !truthy(&config["pilot_ready"]) {
        return false;
    }
    let ready = match &config["workers_ready"] {
        Value::Null => &config["agentic_ready"],
        v => v,
    };
    *ready == Value::Bool(false)
}

fn bootstrap_issues(config: &Value) -> bool {
    config["key_bootstrap_issues"].as_array().is_some_and(|a| !a.is_empty())
}

/// The key of a strip for its mount count: `key` for the first mount, `key-<n>` after.
fn mount_key<S: ShellHost>(s: &S, key: &str, mount: &str) -> String {
    match local(s, mount).and_then(|m| m["n"].as_u64()).unwrap_or(0) {
        0 | 1 => key.to_owned(),
        n => format!("{key}-{n}"),
    }
}

/// Whether React mounts the key strip and the bootstrap strip (their `dismissed` state aside).
fn strips_shown<S: ShellHost>(s: &S) -> (bool, bool) {
    let shell = s.shell();
    let covered = modal::is_open_id(shell, modal::WIZARD) || modal::is_open_id(shell, modal::ONBOARDING);
    // App.tsx reads the config of the active session, and the unscoped config with no session.
    // Until the reply of the session comes, React keeps the config that it has.
    let scoped = shell.active.as_ref().and_then(|_| shell.get(SESSION_CONFIG)).filter(|v| v.is_object());
    match scoped.or_else(|| shell.get(CONFIG)).filter(|v| v.is_object()) {
        Some(config) if !covered => (workers_gap(config), bootstrap_issues(config)),
        _ => (false, false),
    }
}

/// The heights (CSS px) of the strips with one line, for the title bar pad of the next strip.
fn strip_height(update: bool) -> f32 {
    if update {
        // `py-2`, the `py-1` button (16.5 px line), the border.
        rem(1.0) + rem(0.5) + 16.5 + 1.0
    } else {
        // `py-1.5`, the `py-0.5` button, the border.
        rem(0.75) + rem(0.25) + 16.5 + 1.0
    }
}

/// The confirm of `window.confirm` (a dirty checkout, an installer that must download).
fn confirm_view<S: ShellHost>(s: &S) -> Option<El> {
    if !modal::is_open_id(s.shell(), CONFIRM_MODAL) {
        return None;
    }
    let message = local(s, CONFIRM).and_then(|c| c["text"].as_str()).unwrap_or("").to_owned();
    let c = colors();
    let (edge, panel) = modal::panel_colors();
    let plain = |key: &str, label: &str, ok: bool| {
        let fill = if ok { c.accent } else { Color::TRANSPARENT };
        let fg = if ok { c.panel } else { c.txt };
        row()
            .key(key.to_owned())
            .role("button")
            .label(label.to_owned())
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .px(rem(0.75))
            .py(rem(0.25))
            .radius(settings::radius_md())
            .fill(fill)
            .border(1.0, if ok { c.accent } else { edge })
            .border_layout()
            .hover(if ok { brighter(c.accent) } else { c.edge.alpha(0.4) })
            .hover_motion(fade(), fade())
            .focus_ring(2.0, -2.0, if ok { c.bg } else { c.accent })
            .pressable(move |s: &mut S, tx: &mut Tx| {
                tx.instant();
                answer_confirm(s, ok);
            })
            .child(text(label.to_owned()).key(format!("{key}-text")).font(font(12.0, 500.0)).color(fg).single_line())
    };
    let popup = col()
        .key("banners-confirm-panel")
        .w(rem(26.0))
        .padding(rem(1.0))
        .gap(rem(1.0))
        .fill(panel)
        .border(1.0, edge)
        .border_layout()
        .radius(tokens::RADIUS_LG)
        .child(text(message).key("banners-confirm-text").font(font(12.0, 400.0)).color(c.txt).wrap())
        .child(
            row()
                .key("banners-confirm-actions")
                .gap(rem(0.5))
                .child(el().key("banners-confirm-space").grow(1.0))
                .child(plain("banners-confirm-cancel", "Cancel", false))
                .child(plain("banners-confirm-ok", "OK", true)),
        );
    Some(modal::view::<S>(&modal::Spec::new(CONFIRM_MODAL, "Confirm"), popup))
}

/// The slot. `None` draws nothing.
pub fn view<S: ShellHost>(s: &S) -> Option<El> {
    let shell = s.shell();
    let c = colors();
    // The strip starts at the left of the chat surface: right of the rail when it shows. The rail
    // is always wider than the traffic pad, so its exact width does not change the pad.
    let left = if shell.board.left_open { TRAFFIC_PAD } else { 0.0 };
    let mut top = 0.0;
    let mut strips = Vec::new();
    if let Some(update) = update_banner(s, left_pad(left, top)) {
        strips.push(update);
        top += strip_height(true);
    }
    // Hidden while the wizard or the onboarding overlay is up.
    let (key_strip, boot_strip) = strips_shown(s);
    if key_strip && !flag(s, KEY_DISMISSED) {
        let key = mount_key(s, "provider-key-banner", KEY_MOUNT);
        let add = action_button::<S>(&format!("{key}-add"), "Add key", rem(0.125), c.accent, c.bg, |s, tx, _| add_key(s, tx));
        strips.push(notice_strip::<S>(
            &key,
            c.accent,
            c.accent.alpha(0.25),
            &KEY_ROUND,
            "Chat works. Add an API key for swarms.",
            "A CLI login runs chat only. Add an API key (OpenRouter, Codex, \u{2026}) in Settings > Accounts.",
            add,
            "Dismiss (reappears next launch until a key is added)",
            KEY_DISMISSED,
            left_pad(left, top),
        ));
        top += strip_height(false);
    }
    if boot_strip && !flag(s, BOOT_DISMISSED) {
        let key = mount_key(s, "key-bootstrap-banner", BOOT_MOUNT);
        let open = action_button::<S>(&format!("{key}-open"), "Open API keys", rem(0.125), c.warn.alpha(0.8), c.accent, |s, tx, by_key| {
            tx.instant();
            open_settings_page(s, "providers", by_key);
        });
        strips.push(notice_strip::<S>(
            &key,
            c.warn,
            c.warn.alpha(0.3),
            &ALERT,
            "A provider key did not save on startup.",
            "Open Settings \u{2192} API keys to confirm stored credentials. The server kept running.",
            open,
            "Dismiss",
            BOOT_DISMISSED,
            left_pad(left, top),
        ));
    }
    let confirm = confirm_view(s);
    if strips.is_empty() && confirm.is_none() {
        return None;
    }
    // The confirm is a window layer: it portals out of the strip.
    let mut out = col().key("banners").w_full().shrink_by(0.0).children(strips);
    if let Some(confirm) = confirm {
        out = out.child(confirm);
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn availability_reads_as_update_availability_ts() {
        let rel = |v: &str, b: u64| Some(Availability::Release { version: v.into(), behind: b, branch: "main".into() });
        assert_eq!(parse_availability(&json!({"branch": "main"})), None);
        assert_eq!(parse_availability(&json!({"available": false, "error": "down"})), None);
        assert_eq!(parse_availability(&json!({"available": true, "latest": "0.9.710", "current": "0.9.705", "behind": 4})), rel("0.9.710", 4));
        assert_eq!(parse_availability(&json!({"downloaded": true})), rel("", 0));
        assert_eq!(
            parse_availability(&json!({"available": true, "latest": "v0.9.705", "current": "0.9.705", "behind": 3, "branch": "dev"})),
            Some(Availability::Commits { behind: 3, branch: "dev".into(), version: "0.9.705".into() })
        );
        assert_eq!(version_label(""), "A new version");
        assert_eq!(version_label("v1"), "v1");
        assert_eq!(version_label("1"), "v1");
    }

    #[test]
    fn progress_text_reads_as_show_progress() {
        assert_eq!(progress_text(&json!({"stage": "deps", "message": "npm warn deprecated x"})), "Updating dependencies");
        assert_eq!(progress_text(&json!({"stage": "fetch", "message": "", "percent": 40})), "Fetching latest changes 40%");
        assert_eq!(progress_text(&json!({"stage": "x", "message": "Downloading update 72%", "percent": 72})), "Updating 72%");
        assert_eq!(progress_text(&json!({"stage": "x", "message": "Copying files 72%", "percent": 72})), "Copying files 72%");
        assert_eq!(progress_text(&json!({"stage": "x", "message": "added 12 packages"})), "Updating");
        assert_eq!(progress_text(&json!({"stage": "x", "message": "Swap bundle"})), "Swap bundle");
    }

    #[test]
    fn key_banner_shows_only_for_a_workers_gap() {
        assert!(workers_gap(&json!({"pilot_ready": true, "workers_ready": false})));
        assert!(workers_gap(&json!({"pilot_ready": true, "agentic_ready": false})));
        assert!(!workers_gap(&json!({"pilot_ready": true, "workers_ready": true, "agentic_ready": false})));
        assert!(!workers_gap(&json!({"pilot_ready": false, "workers_ready": false})));
        assert!(!workers_gap(&json!({"pilot_ready": true})));
    }

    /// A host that applies `Local` and records the other actions.
    #[derive(Default)]
    struct Fake {
        shell: marionette_ui::Shell,
        field: rune::TextEdit,
        acts: Vec<Action>,
        toasts: Vec<String>,
    }

    impl ShellHost for Fake {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Local(k, v) => {
                    if k == TOAST {
                        self.toasts.push(v["message"].as_str().unwrap_or("").to_owned());
                    }
                    self.shell.local.insert(k, v);
                }
                other => self.acts.push(other),
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.field
        }
    }

    fn sync_at(s: &mut Fake, now: f64) {
        s.shell.now = now;
        sync(s, &mut Tx::default());
    }

    fn posts(s: &Fake, call: &str) -> usize {
        let path = bridge(call);
        s.acts.iter().filter(|a| matches!(a, Action::Post { path: p, .. } if *p == path)).count()
    }

    /// The toasts in order: each `TOAST` write that the host saw.
    fn notices(s: &Fake) -> Vec<String> {
        s.toasts.clone()
    }

    #[test]
    fn runtime_note_toasts_once_for_each_note() {
        let mut s = Fake::default();
        let reply = |note: &str| Ok(json!({"available": false, "runtimeStale": true, "runtimeNote": note}));
        handle_check(&mut s, &reply("old build"));
        handle_check(&mut s, &reply("old build"));
        handle_check(&mut s, &Ok(json!({"available": false, "runtimeStale": false, "runtimeNote": "other"})));
        handle_check(&mut s, &reply("new build"));
        assert_eq!(notices(&s), vec!["old build".to_owned(), "new build".to_owned()]);
    }

    #[test]
    fn window_focus_checks_again_at_most_once_in_five_minutes() {
        let mut s = Fake::default();
        sync_at(&mut s, 0.0);
        assert_eq!(posts(&s, "updates.check"), 1);
        s.shell.local.insert(WINDOW_FOCUS.into(), json!(10.0));
        sync_at(&mut s, 10.0);
        assert_eq!(posts(&s, "updates.check"), 1);
        s.shell.local.insert(WINDOW_FOCUS.into(), json!(301.0));
        sync_at(&mut s, 301.0);
        assert_eq!(posts(&s, "updates.check"), 2);
        // The same focus value does not check again.
        sync_at(&mut s, 700.0);
        assert_eq!(posts(&s, "updates.check"), 2);
    }

    #[test]
    fn idle_window_wakes_for_the_recheck_and_the_watchdog() {
        let mut s = Fake::default();
        s.shell.now = 10.0;
        let mut tx = Tx::default();
        sync(&mut s, &mut tx);
        // The check ran at 10 s: the next one is due 30 minutes later.
        assert!(tx.wakes.iter().any(|w| (w.as_secs_f64() - RECHECK_SECONDS).abs() < 1e-6), "{:?}", tx.wakes);
        // An apply that runs: a wake just after the watchdog time.
        s.shell.local.insert(COMMITTED.into(), json!(20.0));
        s.shell.now = 30.0;
        let mut tx = Tx::default();
        sync(&mut s, &mut tx);
        assert!(tx.wakes.iter().any(|w| (w.as_secs_f64() - (WATCHDOG_SECONDS - 10.0 + 0.05)).abs() < 1e-6), "{:?}", tx.wakes);
        // At the wake the watchdog fires and the apply ends.
        s.shell.now = 30.0 + WATCHDOG_SECONDS - 10.0 + 0.05;
        sync(&mut s, &mut Tx::default());
        assert!(local(&s, COMMITTED).is_none_or(Value::is_null));
        // An apply whose post still runs (a slow download) does not end, and asks for no wake.
        s.shell.local.insert(COMMITTED.into(), json!(20.0));
        s.shell.posting.insert(bridge("updates.apply"));
        s.shell.now = 200.0;
        let mut tx = Tx::default();
        sync(&mut s, &mut tx);
        assert_eq!(local(&s, COMMITTED), Some(&json!(20.0)));
        assert!(tx.wakes.iter().all(|w| w.as_secs_f64() > 1.0), "{:?}", tx.wakes);
        s.shell.posting.clear();
        // An overdue re-check that an apply blocks asks for no wake.
        s.shell.local.insert(COMMITTED.into(), json!(1900.0));
        s.shell.now = 1900.0;
        let mut tx = Tx::default();
        sync(&mut s, &mut tx);
        assert!(tx.wakes.iter().all(|w| w.as_secs_f64() > 1.0), "{:?}", tx.wakes);
    }

    #[test]
    fn the_watchdog_waits_for_a_download_that_goes_on() {
        let mut s = Fake::default();
        s.shell.local.insert(COMMITTED.into(), json!(10.0));
        s.shell.local.insert(UPDATE_PROGRESS.into(), json!({"stage": "download", "percent": 40, "seq": 1}));
        sync_at(&mut s, 80.0);
        sync_at(&mut s, 120.0);
        assert!(committed(&s));
        sync_at(&mut s, 80.0 + WATCHDOG_SECONDS + 1.0);
        assert!(!committed(&s), "no progress for 90 s");
    }

    /// A packaged install stops the watchdog with `f64::MAX`: the poll asks for no wake at that
    /// time and does not panic.
    #[test]
    fn a_packaged_install_does_not_panic_the_wakes() {
        let mut s = Fake::default();
        s.shell.now = 10.0;
        s.shell.local.insert(COMMITTED.into(), json!(f64::MAX));
        let mut tx = Tx::default();
        sync(&mut s, &mut tx);
        assert!(tx.wakes.iter().all(|w| w.as_secs_f64() <= RECHECK_SECONDS + 1.0), "{:?}", tx.wakes);
        assert_eq!(local(&s, COMMITTED), Some(&json!(f64::MAX)), "the watchdog does not fire");
    }

    #[test]
    fn pill_apply_request_runs_the_one_apply_path() {
        let mut s = Fake::default();
        sync_at(&mut s, 0.0);
        s.shell.local.insert(APPLY_REQUEST.into(), json!(5.0));
        sync_at(&mut s, 5.0);
        assert_eq!(posts(&s, "updates.apply"), 1);
        assert_eq!(local(&s, COMMITTED), Some(&json!(5.0)));
        // A second press while the apply runs is a no-op.
        s.shell.local.insert(APPLY_REQUEST.into(), json!(6.0));
        sync_at(&mut s, 6.0);
        assert_eq!(posts(&s, "updates.apply"), 1);
    }

    #[test]
    fn a_strip_that_comes_back_is_a_new_mount() {
        let mut s = Fake::default();
        s.shell.get.insert(CONFIG.into(), json!({"pilot_ready": true, "workers_ready": false}));
        sync_at(&mut s, 0.0);
        assert_eq!(mount_key(&s, "provider-key-banner", KEY_MOUNT), "provider-key-banner");
        s.shell.local.insert(KEY_DISMISSED.into(), json!(true));
        sync_at(&mut s, 1.0);
        assert!(flag(&s, KEY_DISMISSED));
        // The strip unmounts (here: no workers gap), so its dismiss state goes.
        s.shell.get.insert(CONFIG.into(), json!({"pilot_ready": true, "workers_ready": true}));
        sync_at(&mut s, 2.0);
        assert!(!flag(&s, KEY_DISMISSED));
        s.shell.get.insert(CONFIG.into(), json!({"pilot_ready": true, "workers_ready": false}));
        sync_at(&mut s, 3.0);
        assert_eq!(mount_key(&s, "provider-key-banner", KEY_MOUNT), "provider-key-banner-2");
    }

    #[test]
    fn the_strip_reads_the_config_of_the_active_session() {
        let mut s = Fake::default();
        s.shell.get.insert(CONFIG.into(), json!({"pilot_ready": false, "workers_ready": false}));
        assert_eq!(strips_shown(&s), (false, false));
        s.shell.active = Some("b1".into());
        // No reply for the session yet: the unscoped config stays.
        assert_eq!(strips_shown(&s), (false, false));
        s.shell.get.insert("/api/config?session_id=b1".into(), json!({"pilot_ready": true, "workers_ready": false}));
        assert_eq!(strips_shown(&s), (true, false));
    }

    #[test]
    fn open_api_keys_opens_settings_by_pointer_or_by_key() {
        let mut s = Fake::default();
        open_settings_page(&mut s, "providers", false);
        assert!(settings::is_open(&s.shell));
        assert_eq!(settings::current_page(&s.shell), "providers");
        assert_eq!(local(&s, settings::OPENED_BY), Some(&json!("pointer")));

        let mut s = Fake::default();
        open_settings_page(&mut s, "providers", true);
        assert_eq!(settings::current_page(&s.shell), "providers");
        assert_eq!(local(&s, settings::OPENED_BY), Some(&json!("key")));
    }

    #[test]
    fn add_key_stops_the_first_run_auto_open() {
        let mut s = Fake::default();
        add_key(&mut s, &mut Tx::default());
        assert_eq!(local(&s, ONBOARDING_GATE), Some(&json!("done")));
        assert!(modal::is_open_id(&s.shell, modal::WIZARD));
    }

    #[test]
    fn notices_go_to_the_status_bar_toast() {
        let mut s = Fake::default();
        s.shell.now = 50.0;
        recover(&mut s, "Update failed: x");
        recover(&mut s, "Update failed: x");
        let t = local(&s, TOAST).unwrap();
        assert_eq!(t["message"], "Update failed: x");
        assert_eq!(t["tone"], "warn");
        assert_eq!(t["at"], 50.0);
        assert_eq!(t["until"], 62.0);
        // The same text again is a new toast.
        assert_eq!(t["id"], 2);
        assert!(!s.acts.iter().any(|a| matches!(a, Action::Notice(_))));
    }

    #[test]
    fn toast_time_reads_as_toast_duration_ms() {
        assert_eq!(toast_seconds("Update failed: x"), 12.0);
        assert_eq!(toast_seconds("ok"), 4.0);
        let note = "The backend runs an older build. Restart to load the new one.";
        assert!((toast_seconds(note) - (2.0 + note.len() as f64 * 0.06)).abs() < 1e-9);
    }

    #[test]
    fn the_toast_leaves_when_its_time_is_over() {
        let mut s = Fake::default();
        s.shell.now = 100.0;
        toast(&mut s, "ok");
        let mut tx = Tx::default();
        s.shell.now = 103.0;
        assert!(!expire_toast(&mut s, &mut tx));
        assert!(local(&s, TOAST).is_some_and(|t| t.is_object()));
        s.shell.now = 104.0;
        assert!(expire_toast(&mut s, &mut tx));
        assert!(local(&s, TOAST).is_none_or(Value::is_null));
        assert!(!expire_toast(&mut s, &mut tx));
    }

    #[test]
    fn left_pad_clears_the_traffic_lights_only_beside_them() {
        assert_eq!(left_pad(0.0, 0.0), 120.0);
        assert_eq!(left_pad(260.0, 0.0), 24.0);
        assert_eq!(left_pad(0.0, 41.0), 24.0);
    }
}
