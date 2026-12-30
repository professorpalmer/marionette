//! Schedules, open under its row (React `components/SchedulesPane.tsx`).
//!
//! The list, Refresh, Pause or Resume, Run now and History. Create and Edit open the schedule
//! editor (`schedule_editor`, React `ScheduleEditor.tsx`) under the buttons.

use crate::kit::{backend_error, clear, local, post, set, settle};
use crate::schedule_editor as editor;
use marionette_ui::settings::font;
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, TextStyle, Tx, col, el, row, text};
use serde_json::{Value, json};

const LIST: &str = "/api/schedules";

/// The `GET` paths of the open pane.
pub const WANTS: &[&str] = &[LIST];

const STATUS: &str = "advanced.schedules_status";
const ERROR: &str = "advanced.schedules_error";
const POST: &str = "advanced.schedules_post";
/// The open History: `{"id", "at"}`. `at` is the reply count of its `GET` at the press, so an
/// older reply does not show (React sets `runs` to null first).
const HISTORY: &str = "advanced.schedules_history";
/// The cancel of a running schedule waits for its reply (React `pausingRun`): `{"id", ...}`.
const PAUSING: &str = "advanced.schedules_pausing";
/// The reply count of `GET /api/schedules` when the last [`load`] started (React `loading`).
const LOADING: &str = "advanced.schedules_loading";

/// React `load()`: reads the list again and shows "Loading schedules..." until the reply.
pub fn load<S: ShellHost>(s: &mut S) {
    let at = s.shell().get_seq(LIST) as i64;
    set(s, LOADING, json!(at));
    s.act(Action::Refresh(LIST.into()));
}

/// React `loading`: the first read of the pane, or a [`load`], waits for its reply. A change
/// (React `mutate`) sets it to false and reads again at its end.
fn loading<S: ShellHost>(s: &S) -> bool {
    let sh = s.shell();
    match local(s, LOADING).and_then(Value::as_i64) {
        Some(at) => (sh.get_seq(LIST) as i64) <= at,
        None => sh.get(LIST).is_none() && sh.get_error(LIST).is_none(),
    }
}

pub fn reset<S: ShellHost>(s: &mut S) {
    for k in [STATUS, ERROR, HISTORY, LOADING, editor::EDITOR, editor::FOCUS] {
        clear(s, k);
    }
    // A post in flight keeps its mark: a run can take minutes, and its reply still settles here.
    for k in [POST, PAUSING] {
        if !local(s, k).and_then(|p| p["path"].as_str()).is_some_and(|p| s.shell().is_posting(p)) {
            clear(s, k);
        }
    }
    editor::close_select(s);
}

/// The open History of schedule `id`: its `at` count.
fn history_at<S: ShellHost>(s: &S, id: &str) -> Option<u64> {
    local(s, HISTORY).filter(|h| h["id"] == id).map(|h| h["at"].as_u64().unwrap_or(0))
}

/// The History press: closes the open one, or reads the runs of `id` again.
fn toggle_history<S: ShellHost>(s: &mut S, id: &str) {
    if history_at(s, id).is_some() {
        return set(s, HISTORY, Value::Null);
    }
    let path = history_path(id);
    let at = s.shell().get_seq(&path);
    set(s, HISTORY, json!({"id": id, "at": at}));
    s.act(Action::Refresh(path));
}

/// `SchedulesPane.save`: posts the editor draft (the `"editor"` mutation).
fn save<S: ShellHost>(s: &mut S) {
    if local(s, POST).is_some() {
        return;
    }
    clear(s, ERROR);
    clear(s, STATUS);
    clear(s, HISTORY);
    stop_loading(s);
    let (path, body) = editor::body(s);
    let op = if path.ends_with("/add") { "create" } else { "edit" };
    post(s, POST, &path, body, json!({"op": op, "id": "editor"}));
}

/// React `setLoading(false)` before a change (`mutate`) and after a cancel that works
/// (`pauseRunningSchedule`): a value under
/// the reply count ends the line now. The read at the end of a change shows it again.
fn stop_loading<S: ShellHost>(s: &mut S) {
    let at = s.shell().get_seq(LIST) as i64 - 1;
    set(s, LOADING, json!(at));
}

/// `text-sm`: 0.875 rem on a 1.25 rem line.
fn sm(weight: f32) -> TextStyle {
    font(rem(0.875), weight).lh(rem(1.25))
}

/// React `busy.current`: a change waits for its reply.
pub fn busy<S: ShellHost>(s: &S) -> bool {
    local(s, POST).is_some()
}

/// React `manualRunId`: the schedule of the Run now that waits for its reply.
fn manual_run<S: ShellHost>(s: &S) -> Option<String> {
    local(s, POST).filter(|p| p["op"] == "run").and_then(|p| p["id"].as_str()).map(str::to_owned)
}

/// The Pause button of a card (`SchedulesPane.tsx`): its text, its accessible name, whether it
/// is disabled, and whether a press cancels the run (`pauseRunningSchedule`).
#[derive(Debug, PartialEq, Eq)]
struct PauseButton {
    text: &'static str,
    label: String,
    disabled: bool,
    cancels: bool,
}

fn pause_button(name: &str, enabled: bool, display_running: bool, this_manual: bool, pending: bool, pausing: bool) -> PauseButton {
    let running = this_manual || display_running;
    let cancel_only = running && !enabled;
    let text = if pausing && this_manual {
        "Cancelling\u{2026}"
    } else if cancel_only {
        "Cancel run"
    } else if enabled {
        "Pause"
    } else {
        "Resume"
    };
    let label = if cancel_only { format!("Cancel run for {name}") } else { format!("{} {name}", if enabled { "Pause" } else { "Resume" }) };
    PauseButton { text, label, disabled: pausing || (pending && !this_manual), cancels: running }
}

fn history_path(id: &str) -> String {
    format!("/api/schedules/history?id={id}&limit=20")
}

pub fn settles<S: ShellHost>(s: &S) -> Vec<El> {
    let mut out = Vec::new();
    for path in ["/api/schedules/enable", "/api/schedules/disable", "/api/schedules/run-now"] {
        out.extend(settle(s, POST, path, |s: &mut S, p, r| {
            match r {
                Ok(v) if p["op"] == "run" => {
                    if v["ok"].as_bool() == Some(true) {
                        set(s, STATUS, json!(format!("Run finished: {}", v["run"]["status"].as_str().unwrap_or(""))));
                    } else {
                        let halt = v["run"]["halt_reason"].as_str().filter(|h| !h.is_empty()).unwrap_or("Open history for details");
                        set(s, ERROR, json!(format!("{}: {halt}", v["run"]["status"].as_str().unwrap_or(""))));
                    }
                }
                Ok(_) => set(s, STATUS, json!(if p["op"] == "pause" { "Schedule paused" } else { "Schedule resumed" })),
                // The client stops the wait after its time limit. The backend still runs the schedule.
                Err(e) if p["op"] == "run" && e.contains("timeout: global") => {
                    set(s, STATUS, json!("The run continues. Open History for the result."));
                }
                Err(e) => set(s, ERROR, json!(backend_error(&e))),
            }
            load(s);
        }));
    }
    // `pauseRunningSchedule`: the run goes on until it exits, so only the status says so.
    out.extend(settle(s, PAUSING, "/api/schedules/disable", |s: &mut S, _p, r| {
        match r {
            Ok(_) => {
                // React `setLoading(false)` after the reply that works.
                stop_loading(s);
                set(s, STATUS, json!("Schedule paused; cancellation requested"));
            }
            Err(e) => set(s, ERROR, json!(backend_error(&e))),
        }
        s.act(Action::Refresh(LIST.into()));
    }));
    for path in ["/api/schedules/add", "/api/schedules/update"] {
        out.extend(settle(s, POST, path, |s: &mut S, p, r| {
            match r {
                Ok(_) => {
                    editor::close(s);
                    set(s, STATUS, json!(if p["op"] == "edit" { "Schedule updated" } else { "Schedule created" }));
                }
                Err(e) => set(s, ERROR, json!(backend_error(&e))),
            }
            load(s);
        }));
    }
    out
}

/// `scheduleButton`: `min-h-11 rounded border border-edge px-3 py-2 text-sm text-txt
/// hover:border-accent disabled:opacity-50`.
fn button<S: ShellHost>(key: String, label: &str, disabled: bool, on: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let c = colors();
    let b = row()
        .key(key.clone())
        .role("button")
        .label(label.to_owned())
        .items_center()
        .min_h(rem(2.75))
        .px(rem(0.75))
        .py(rem(0.5))
        .radius(rem(0.25))
        .border(1.0, c.edge)
        .border_layout()
        .child(text(label.to_owned()).key(format!("{key}-text")).font(sm(400.0)).color(c.txt).single_line());
    if disabled {
        // `hover:border-accent` applies to a disabled button too.
        return b.opacity(0.5).hover_border(c.accent);
    }
    // `focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent`, with the global
    // `outline-offset: -2px` of `index.css` (the ring covers the border).
    // An HTML button: Enter presses it too.
    b.focusable(true).press_on_return().focus_ring(2.0, -2.0, c.accent).cursor(rune::Cursor::Pointer).hover_border(c.accent).on_press(move |s: &mut S, tx: &mut Tx| on(s, tx))
}

/// [`button`] in the form that the editor takes.
fn editor_button<S: ShellHost>(key: String, label: &str, disabled: bool, on: Box<dyn Fn(&mut S, &mut Tx)>) -> El {
    button::<S>(key, label, disabled, move |s, tx| on(s, tx))
}

fn p(key: String, t: String, muted: bool, mono: bool) -> El {
    let c = colors();
    let style = if mono { tokens::mono(rem(0.875), 400.0).lh(rem(1.25)) } else { sm(400.0) };
    text(t).key(key).font(style).color(if muted { c.muted } else { c.txt }).wrap()
}

/// The pane.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let pending = local(s, POST).is_some();
    let editing = editor::is_open(s);
    let loaded = s.shell().get(LIST).and_then(|v| v["schedules"].as_array()).cloned();
    let mut parts = vec![p(
        "schedules-intro".into(),
        "Recurring runs fire while the app is open. An external daemon can also run these schedules. Pause requests cancellation and keeps the active claim until execution exits.".into(),
        true,
        false,
    )];
    let create_key = if editing { format!("{}-off", editor::CREATE) } else { editor::CREATE.to_owned() };
    let create = button::<S>(create_key, "Create schedule", pending || editing, |s, tx| {
        clear(s, ERROR);
        editor::open(s, None);
        tx.focus_when_shown(editor::NAME_INPUT, true);
    });
    let is_loading = loading(s);
    let refresh = button::<S>("schedules-refresh".into(), "Refresh schedules", pending || is_loading, |s, _tx| {
        clear(s, ERROR);
        load(s);
    });
    parts.push(row().key("schedules-actions").flex_wrap().gap(rem(0.5)).child(create).child(refresh));
    let error = local(s, ERROR).and_then(Value::as_str).map(str::to_owned).or_else(|| s.shell().get_error(LIST).map(backend_error));
    if let Some(e) = error {
        parts.push(text(e).key("schedules-error").role("alert").font(sm(400.0)).color(c.risk).wrap());
    }
    if let Some(st) = local(s, STATUS).and_then(Value::as_str) {
        parts.push(text(st.to_owned()).key("schedules-status").role("status").font(sm(400.0)).color(c.good).wrap());
    }
    // React `restoreFocus`: after a close of the editor, Create schedule takes the focus. The
    // element mounts in the first build with the editor closed, so Create is focusable then.
    if let Some(ask) = local(s, editor::FOCUS).filter(|_| !editing).cloned() {
        let seq = ask["seq"].as_u64().unwrap_or(0);
        let ring = ask["ring"].as_bool().unwrap_or(false);
        parts.push(el().key(format!("schedules-focus-{seq}")).size(0.0, 0.0).on_mount(move |s: &mut S, tx: &mut Tx| {
            clear(s, editor::FOCUS);
            tx.focus(editor::CREATE, ring);
            // Chromium `focus()`: no scroll when the button shows, else it comes to the middle.
            tx.scroll_center_unless_visible_in_instant("settings-content-box", editor::CREATE);
        }));
    }
    if editing {
        parts.push(editor::view(s, pending, editor_button::<S>, save::<S>));
        if let Some(sc) = local(s, editor::EDITOR).filter(|e| e["kind"] == "edit").map(|e| e["schedule"].clone()) {
            parts.push(button::<S>("schedules-reload".into(), "Reload saved values", pending || is_loading, move |s, tx| {
                let id = sc["id"].clone();
                let latest = s.shell().get(LIST).and_then(|v| v["schedules"].as_array()).and_then(|a| a.iter().find(|r| r["id"] == id).cloned());
                match latest {
                    Some(l) => {
                        editor::open(s, Some(&l));
                        clear(s, ERROR);
                        tx.focus_when_shown(editor::NAME_INPUT, true);
                    }
                    None => set(s, ERROR, json!("Schedule no longer exists. Cancel this edit and create a new schedule.")),
                }
            }));
        }
    }
    if is_loading {
        parts.push(p("schedules-loading".into(), "Loading schedules\u{2026}".into(), true, false).role("status"));
    }
    if loaded.as_ref().is_some_and(Vec::is_empty) {
        parts.push(p("schedules-empty".into(), "No schedules configured. Create one to run an objective on a recurring schedule.".into(), true, false));
    }
    let cards: Vec<El> = loaded.unwrap_or_default().iter().map(|sc| card(s, sc, pending, editing)).collect();
    parts.push(col().key("schedules-list").w_full().gap(rem(0.75)).children(cards));
    col().key("schedules-pane").w_full().gap(rem(0.75)).children(parts)
}

fn card<S: ShellHost>(s: &S, sc: &Value, pending: bool, editing: bool) -> El {
    let c = colors();
    let id = sc["id"].as_str().unwrap_or("").to_owned();
    let k = format!("schedule-{id}");
    let st = |f: &str| sc[f].as_str().unwrap_or("").to_owned();
    let enabled = sc["enabled"].as_bool().unwrap_or(false);
    let display_running = st("display_status") == "running";
    let this_manual = manual_run(s).as_deref() == Some(id.as_str());
    let pause = pause_button(&st("name"), enabled, display_running, this_manual, pending, local(s, PAUSING).is_some());
    let when = match sc["interval_seconds"].as_f64().filter(|v| *v > 0.0) {
        Some(sec) => format!("Every {} minutes (elapsed)", js_number(sec / 60.0)),
        None => format!("{} · {}", st("cron"), if st("timezone").is_empty() { "Host-local (daemon timezone)".into() } else { st("timezone") }),
    };
    let repo = if st("repo").is_empty() { "Not set — edit before running".into() } else { st("repo") };
    let delivery = if st("delivery_mode").is_empty() { "Fresh session per run".into() } else { format!("Legacy delivery: {} (daemon target)", st("delivery_mode")) };
    let status = [st("display_status"), st("last_status")].into_iter().find(|v| !v.is_empty()).unwrap_or_else(|| "Never run".into());
    let mut lines = vec![
        text(st("name")).key(format!("{k}-name")).font(sm(500.0)).color(c.txt).wrap(),
        p(format!("{k}-objective"), st("objective"), true, false),
        p(format!("{k}-when"), when, false, true),
        p(format!("{k}-project"), format!("Project: {repo} · {delivery}"), true, false),
        p(format!("{k}-state"), format!("{} · {status}", if enabled { "Enabled" } else { "Paused" }), true, false),
    ];
    if enabled {
        let tz = if st("timezone").is_empty() { "daemon host-local".into() } else { st("timezone") };
        let fires: Vec<String> = sc["next_fires"].as_array().map(|a| a.iter().take(3).filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default();
        let next = if fires.is_empty() { "Unavailable — check the cron and timezone".into() } else { fires.join(", ") };
        lines.push(p(format!("{k}-next"), format!("Next ({tz}): {next}"), true, false));
    }
    let monitor = sc["monitor_mode"].as_bool().unwrap_or(false);
    let suppress = st("failure_deliver") == "suppress";
    if monitor || suppress {
        let parts: Vec<&str> = [monitor.then_some("Monitor continuity"), suppress.then_some("Failure notifications suppressed")].into_iter().flatten().collect();
        lines.push(p(format!("{k}-flags"), parts.join(" · "), true, false));
    }
    let rev = sc["revision"].clone();
    let (pid, rid, hid) = (id.clone(), id.clone(), id.clone());
    let buttons = row()
        .key(format!("{k}-buttons"))
        .flex_wrap()
        .gap(rem(0.5))
        .child(button::<S>(format!("{k}-edit"), "Edit", pending || editing, {
            let sc = sc.clone();
            move |s, tx| {
                clear(s, ERROR);
                editor::open(s, Some(&sc));
                tx.focus_when_shown(editor::NAME_INPUT, true);
            }
        }))
        .child(
            button::<S>(format!("{k}-pause"), pause.text, pause.disabled, {
                let rev = rev.clone();
                let cancels = pause.cancels;
                move |s, _tx| {
                    if cancels {
                        // `pauseRunningSchedule`: no change of error, status or history first.
                        if local(s, PAUSING).is_none() {
                            post(s, PAUSING, "/api/schedules/disable", json!({"id": pid, "revision": rev}), json!({"id": pid}));
                        }
                        return;
                    }
                    clear(s, ERROR);
                    clear(s, STATUS);
                    clear(s, HISTORY);
                    stop_loading(s);
                    let path = if enabled { "/api/schedules/disable" } else { "/api/schedules/enable" };
                    post(s, POST, path, json!({"id": pid, "revision": rev}), json!({"op": if enabled { "pause" } else { "resume" }, "id": pid}));
                }
            })
            .label(pause.label),
        )
        .child(button::<S>(format!("{k}-run"), "Run now", pending || display_running, move |s, _tx| {
            clear(s, ERROR);
            clear(s, STATUS);
            clear(s, HISTORY);
            stop_loading(s);
            post(s, POST, "/api/schedules/run-now", json!({"id": rid, "revision": rev}), json!({"op": "run", "id": rid}));
        }))
        .child(button::<S>(format!("{k}-history"), "History", pending, move |s, _tx| toggle_history(s, &hid)));
    lines.push(buttons);
    if local(s, POST).is_some_and(|p| p["id"] == id.as_str()) {
        lines.push(p(format!("{k}-waiting"), "Waiting for schedule result…".into(), true, false));
    }
    if let Some(at) = history_at(s, &id) {
        lines.push(history(s, &k, &id, at));
    }
    col()
        .key(k.clone())
        .role("article")
        .label(st("name"))
        .w_full()
        .gap(rem(0.5))
        .padding(rem(0.75))
        .radius(rem(0.25))
        .fill(c.panel2)
        .border(1.0, c.edge)
        .border_layout()
        .children(lines)
}

/// The runs or the error of the read that started at reply count `at`, or none until its reply.
fn history_reply<S: ShellHost>(s: &S, id: &str, at: u64) -> Option<Result<Vec<Value>, String>> {
    let path = history_path(id);
    let sh = s.shell();
    if sh.get_seq(&path) <= at {
        return None;
    }
    if let Some(e) = sh.get_error(&path) {
        return Some(Err(backend_error(e)));
    }
    sh.get(&path).map(|v| Ok(v["runs"].as_array().cloned().unwrap_or_default()))
}

fn history<S: ShellHost>(s: &S, k: &str, id: &str, at: u64) -> El {
    let c = colors();
    let mut out = col().key(format!("{k}-history-list")).w_full().gap(rem(0.5)).pt(rem(0.5)).border_sides([1.0, 0.0, 0.0, 0.0], c.edge).border_layout();
    let runs = match history_reply(s, id, at) {
        None => return out.child(text("Loading history…").key(format!("{k}-history-loading")).font(font(13.0, 400.0)).color(c.txt).wrap()),
        Some(Err(e)) => return out.child(text(e).key(format!("{k}-history-error")).font(font(13.0, 400.0)).color(c.risk).wrap()),
        Some(Ok(runs)) => runs,
    };
    if runs.is_empty() {
        return out.child(p(format!("{k}-history-empty"), "No runs yet.".into(), true, false));
    }
    for (i, r) in runs.iter().enumerate() {
        let st = |f: &str| r[f].as_str().unwrap_or("").to_owned();
        let halt = if st("halt_reason").is_empty() { String::new() } else { format!(" — {}", st("halt_reason")) };
        let tokens_used = r["tokens_used"].as_i64().map(|n| n.to_string()).unwrap_or_else(|| "Unknown".into());
        let cost = match r["usage_receipt"]["cost_usd"].as_f64() {
            Some(v) => format!("${v:.6} ({})", r["usage_receipt"]["source"].as_str().filter(|x| !x.is_empty()).unwrap_or("reported")),
            None => "Cost unknown".into(),
        };
        let mut a = col().key(format!("{k}-run-{i}")).w_full().gap(rem(0.25)).child(p(format!("{k}-run-{i}-head"), format!("{} · {}{halt}", started(&r["started_at"]), st("status")), true, false));
        if !st("session_id").is_empty() {
            a = a.child(p(format!("{k}-run-{i}-session"), format!("Session: {}", st("session_id")), true, false));
        }
        a = a.child(p(format!("{k}-run-{i}-usage"), format!("{tokens_used} tokens · {cost}"), true, false));
        if !st("result_text").is_empty() {
            a = a.child(p(format!("{k}-run-{i}-result"), st("result_text"), false, false));
        }
        out = out.child(a);
    }
    out
}

/// `r.started_at ? new Date(r.started_at * 1000).toLocaleString() : ""`: the backend sends a
/// number of seconds (`schedule_store.py`: `started_at REAL`).
fn started(v: &Value) -> String {
    match v.as_f64() {
        Some(t) if t != 0.0 => crate::clock::locale_string(t),
        _ => String::new(),
    }
}

/// A number as JavaScript prints it in a template (`60`, `1.5`).
fn js_number(v: f64) -> String {
    if v.fract() == 0.0 { format!("{}", v as i64) } else { format!("{v}") }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::H;

    /// A run that is in flight stays tracked when the pane opens again.
    #[test]
    fn a_reset_keeps_a_run_in_flight() {
        let mut h = H::default();
        let path = "/api/schedules/run-now";
        post(&mut h, POST, path, json!({"id": "s1"}), json!({"op": "run", "id": "s1"}));
        h.shell.posting.insert(path.into());
        reset(&mut h);
        assert_eq!(manual_run(&h).as_deref(), Some("s1"));
        h.shell.posting.clear();
        reset(&mut h);
        assert!(!busy(&h));
    }

    /// A second open of History shows no run of the first read until its own reply.
    #[test]
    fn history_hides_the_runs_of_an_older_read() {
        let mut h = H::default();
        let path = history_path("s1");
        toggle_history(&mut h, "s1");
        assert_eq!(h.reads, [path.clone()]);
        let at = history_at(&h, "s1").unwrap();
        assert_eq!(history_reply(&h, "s1", at), None);
        h.shell.store_get(path.clone(), Ok(json!({"runs": [{"id": 1}]})));
        assert_eq!(history_reply(&h, "s1", at), Some(Ok(vec![json!({"id": 1})])));

        toggle_history(&mut h, "s1");
        assert_eq!(history_at(&h, "s1"), None);
        toggle_history(&mut h, "s1");
        let at = history_at(&h, "s1").unwrap();
        assert_eq!(history_reply(&h, "s1", at), None);
        h.shell.store_get(path, Err("/api/schedules/history: HTTP 500: no store".into()));
        assert_eq!(history_reply(&h, "s1", at), Some(Err("no store".into())));
    }

    #[test]
    fn a_run_start_time_is_a_local_date() {
        assert_eq!(started(&json!(0)), "");
        assert_eq!(started(&json!(null)), "");
        let t = started(&json!(1_800_000_000.5));
        assert!(t.contains('/') && (t.ends_with(" AM") || t.ends_with(" PM")), "{t}");
    }

    #[test]
    fn a_manual_run_keeps_its_pause_button_for_the_cancel() {
        // Run now of this enabled schedule waits: Pause stays on and cancels the run.
        let b = pause_button("Nightly", true, false, true, true, false);
        assert_eq!((b.text, b.disabled, b.cancels), ("Pause", false, true));
        // Another schedule while that run waits: off.
        let other = pause_button("Other", true, false, false, true, false);
        assert!(other.disabled && !other.cancels);
        // The cancel waits for its reply.
        let c = pause_button("Nightly", true, false, true, true, true);
        assert_eq!((c.text, c.disabled), ("Cancelling\u{2026}", true));
    }

    #[test]
    fn a_paused_running_schedule_offers_only_the_cancel() {
        let b = pause_button("Nightly", false, true, false, false, false);
        assert_eq!((b.text, b.label.as_str(), b.disabled, b.cancels), ("Cancel run", "Cancel run for Nightly", false, true));
        let idle = pause_button("Nightly", false, false, false, false, false);
        assert_eq!((idle.text, idle.label.as_str(), idle.cancels), ("Resume", "Resume Nightly", false));
    }
}
