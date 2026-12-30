//! The session tools panel: the Advice and Routines modal that `/advise`, `/advice`, `/routine`
//! and `/routines` open.
//!
//! React sources: `conversation/SessionToolsPanel.tsx`, `AdvicePane.tsx` and the `scheduleButton`
//! classes of `ScheduleEditor.tsx`. The Routines pane is `SchedulesPane.tsx`, which this client
//! draws in the Advanced settings page: the host gives it through
//! [`ComposerHost::routines_pane`].

use crate::{ComposerHost, body, clock, encode, fast, slash};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost, modal, settings};
use rune::tok::TextStyle;
use rune::{El, Key, KeyEvent, OverlayTarget, Tx, col, el, row, text};
use serde_json::{Value, json};

/// The view of the panel: `{"kind": "advice" | "routines", "session": <id>, "error": <text>}`.
const VIEW: &str = "composer.session_tools";
/// The modal id.
pub const MODAL: &str = "composer.session_tools";
const DIALOG: OverlayTarget = OverlayTarget::new("marionette.composer.session_tools");
const CLOSE_KEY: &str = "session-tools-close";
/// `api.cancelAdvice`.
const CANCEL: &str = "/api/session/advice/cancel";
/// The wall clock second of the last advice read.
const ADVICE_AT: &str = "composer.advice_at";
/// A cancel that waits for its reply: `{"session": <id>}`.
const CANCEL_WAIT: &str = "composer.advice_cancel_wait";
/// The error of a failed cancel, until the next read: `{"error", "seq"}`.
const CANCEL_ERROR: &str = "composer.advice_cancel_error";

/// `api.getAdvice(sessionId)`.
fn advice_path(session: &str) -> String {
    format!("/api/session/advice?session_id={}", encode(session))
}

/// `setSessionToolsView({kind, sessionId, error})`: the panel shows with this view.
pub fn show<S: ShellHost>(s: &mut S, tx: &Tx, kind: &str, session: &str, error: &str) {
    s.act(Action::Local(VIEW.into(), json!({"kind": kind, "session": session, "error": error})));
    s.act(Action::Local(ADVICE_AT.into(), Value::Null));
    if !modal::is_open_id(s.shell(), MODAL) {
        modal::open_from(s, tx, MODAL);
    }
}

/// The reply of an advice or routine post sets the view again (`setSessionToolsView`), which
/// also opens the panel when the user closed it.
pub fn set<S: ShellHost>(s: &mut S, kind: &str, session: &str, error: &str) {
    s.act(Action::Local(VIEW.into(), json!({"kind": kind, "session": session, "error": error})));
    if !modal::is_open_id(s.shell(), MODAL) {
        modal::open(s, MODAL, Some(crate::FIELD_KEY));
    }
}

fn close<S: ShellHost>(s: &mut S) {
    modal::close(s, false);
    s.act(Action::Local(VIEW.into(), Value::Null));
}

/// `text-sm`.
fn text_sm(weight: f32) -> TextStyle {
    tokens::ui(tokens::rem(0.875), weight).lh(tokens::rem(1.25))
}

/// `text-xs`.
fn text_xs() -> TextStyle {
    tokens::ui(tokens::rem(0.75), 400.0).lh(tokens::rem(1.0))
}

/// `scheduleButton`: `min-h-11 rounded border border-edge px-3 py-2 text-sm text-txt
/// hover:border-accent`.
fn button<S: ShellHost>(key: String, label: &str, press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let c = colors();
    row()
        .key(key)
        .role("button")
        .label(label.to_owned())
        .focusable(true)
        .min_h(tokens::rem(2.75))
        .center_y()
        .px(tokens::rem(0.75))
        .py(tokens::rem(0.5))
        .radius(tokens::rem(0.25))
        .border(1.0, c.edge)
        .hover_border(c.accent)
        .focus_ring(2.0, 0.0, c.accent)
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .child(text(label.to_owned()).font(body(text_sm(400.0))).color(c.txt))
        .on_press(move |s: &mut S, tx: &mut Tx| press(s, tx))
}

/// True for a receipt that waits for the provider (`inFlight`).
fn in_flight(status: &str) -> bool {
    matches!(status, "pending" | "running" | "cancelling")
}

/// The next read of the advice list: 1 s after the last while a consultation is in flight, else
/// 10 s (`schedule`).
pub fn poll_seconds(reply: Option<&Value>) -> f64 {
    let busy = reply.and_then(|v| v["receipts"].as_array()).is_some_and(|a| a.iter().any(|r| in_flight(r["status"].as_str().unwrap_or_default())));
    if busy { 1.0 } else { 10.0 }
}

/// The usage line of a receipt.
pub fn usage_line(u: &Value) -> String {
    let n = |k: &str| match &u[k] {
        Value::Number(x) => x.to_string(),
        _ => "Unknown".to_owned(),
    };
    let cost = match u["cost_usd"].as_f64() {
        Some(c) => format!("${c:.6} ({})", u["cost_source"].as_str().unwrap_or("undefined")),
        None => "Cost unknown".to_owned(),
    };
    format!("{} input tokens · {} output tokens · {cost}", n("tokens_in"), n("tokens_out"))
}

/// The receipts of the last read for `session`, none while the last read was for another one.
fn receipts<'a>(reply: Option<&'a Value>, session: &str) -> Vec<&'a Value> {
    let Some(v) = reply.filter(|v| v["session_id"].as_str() == Some(session)) else { return Vec::new() };
    v["receipts"].as_array().map(|a| a.iter().collect()).unwrap_or_default()
}

/// The hooks of the advice pane: the poll and the reply of a cancel.
fn advice_hooks<S: ComposerHost>(s: &S, session: &str) -> Vec<El> {
    let shell = s.shell();
    let path = advice_path(session);
    let mut out = Vec::new();
    let at = shell.local(ADVICE_AT).and_then(Value::as_f64);
    let wait = poll_seconds(shell.get(&path));
    match at {
        Some(t) if shell.now - t < wait => {
            let left = wait - (shell.now - t);
            out.push(el().key(format!("advice-wake-{}", ((t + wait) * 1000.0) as i64)).size(0.0, 0.0).a11y_hidden().on_mount(move |_: &mut S, tx: &mut Tx| {
                tx.wake_after(std::time::Duration::from_secs_f64(left.max(0.01)));
            }));
        }
        _ => {
            let key = format!("advice-read-{}", at.map_or(0, |t| (t * 1000.0) as i64));
            out.push(el().key(key).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, _: &mut Tx| {
                let now = s.shell().now;
                s.act(Action::Local(ADVICE_AT.into(), json!(now)));
                s.act(Action::Refresh(path.clone()));
            }));
        }
    }
    if shell.local(CANCEL_WAIT).is_some_and(|v| !v.is_null()) && !shell.is_posting(CANCEL) && shell.posted(CANCEL).is_some() {
        let sid = session.to_owned();
        out.push(el().key("advice-cancel-reply").size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, _: &mut Tx| {
            let res = s.shell().posted(CANCEL).cloned();
            s.act(Action::Local(CANCEL_WAIT.into(), Value::Null));
            s.act(Action::ForgetPost(CANCEL.into()));
            let path = advice_path(&sid);
            match res {
                // `setReceipts(rows.map(...))`: the next read shows the new receipt at once.
                Some(Ok(_)) => s.act(Action::Refresh(path)),
                Some(Err(e)) => {
                    let words = slash::error_words(&e);
                    let error = if words.is_empty() { "Cancellation failed" } else { words };
                    let seq = s.shell().get_seq(&path);
                    s.act(Action::Local(CANCEL_ERROR.into(), json!({"error": error, "seq": seq})));
                }
                None => {}
            }
        }));
    }
    out
}

/// `AdvicePane`.
fn advice_pane<S: ComposerHost>(s: &S, session: &str) -> El {
    let c = colors();
    let shell = s.shell();
    let path = advice_path(session);
    let reply = shell.get(&path);
    let load_error = shell.get_error(&path).map(|e| {
        let w = slash::error_words(e);
        if w.is_empty() { "Could not load advice".to_owned() } else { w.to_owned() }
    });
    let cancel_error = shell
        .local(CANCEL_ERROR)
        .filter(|v| v["seq"].as_u64().is_some_and(|q| shell.get_seq(&path) <= q))
        .and_then(|v| v["error"].as_str())
        .map(str::to_owned);
    let error = cancel_error.or(load_error);
    let rows = receipts(reply, session);
    let mut pane = col()
        .key("advice-pane")
        .role("region")
        .label("Advice history")
        .w_full()
        .gap(tokens::rem(0.75))
        .children(advice_hooks(s, session))
        .child(
            text("Each consultation makes one request with tools disabled. Use /advise followed by an optional question to request another opinion.")
                .font(body(text_sm(400.0)))
                .color(c.muted)
                .wrap(),
        );
    if let Some(e) = error {
        pane = pane.child(text(e).role("alert").font(body(tokens::ui(tokens::body_size(), 400.0))).color(c.risk).wrap());
    }
    if rows.is_empty() {
        pane = pane.child(text("No consultations recorded yet.").font(body(text_sm(400.0))).color(c.muted));
    }
    for r in rows.into_iter().filter(|r| r["session_id"].as_str() == Some(session)) {
        let id = r["request_id"].as_str().unwrap_or_default().to_owned();
        let status = r["status"].as_str().unwrap_or_default();
        let model = r["model"].as_str().filter(|m| !m.is_empty()).unwrap_or("Resolving advisor");
        let when = clock::locale_string(r["created_at"].as_f64().unwrap_or(0.0));
        let mut card = col()
            .key(format!("advice-{id}"))
            .w_full()
            .gap(tokens::rem(0.5))
            .padding(tokens::rem(0.75))
            .radius(tokens::rem(0.25))
            .border(1.0, c.edge)
            .fill(c.panel2)
            .child(text(format!("{when} · {status} · {model}")).font(body(text_sm(400.0))).color(c.txt).wrap());
        for (k, w, color) in [("question", 500.0, c.txt), ("answer", 400.0, c.txt), ("error", 400.0, c.risk)] {
            if let Some(t) = r[k].as_str().filter(|t| !t.is_empty()) {
                card = card.child(text(t.to_owned()).font(body(text_sm(w))).color(color).wrap());
            }
        }
        card = card.child(text(usage_line(&r["usage"])).font(body(text_xs())).color(c.muted).wrap());
        if matches!(status, "pending" | "running") {
            let sid = session.to_owned();
            let rid = id.clone();
            card = card.child(row().child(button::<S>(format!("advice-cancel-{id}"), "Cancel consultation", move |s: &mut S, _: &mut Tx| {
                s.act(Action::Local(CANCEL_WAIT.into(), json!({"session": sid})));
                s.act(Action::Post { path: CANCEL.into(), body: json!({"session_id": sid, "request_id": rid}) });
            })));
        }
        if status == "cancelling" {
            card = card.child(text("Cancellation requested; waiting for the provider receipt.").font(body(text_sm(400.0))).color(c.muted).wrap());
        }
        pane = pane.child(card);
    }
    pane
}

/// Escape with an open option list of the Routines editor closes that list and not the panel. The
/// app calls it before `modal::on_key_capture`, which closes the panel.
pub fn on_key_capture<S: ShellHost>(s: &mut S, ev: &KeyEvent, tx: &mut Tx) -> bool {
    // A list that was open when the panel closed stays recorded, so the panel must show Routines.
    let list = s.shell().local(VIEW).is_some_and(|v| v["kind"] == "routines")
        && s.shell().local(settings::POPOVER).and_then(Value::as_str).is_some_and(|k| k.starts_with("sched-"));
    if !list ||!modal::is_open_id(s.shell(), MODAL) || ev.key != Key::Escape || ev.mods != Default::default() {
        return false;
    }
    s.act(Action::Local(settings::POPOVER.into(), Value::Null));
    tx.instant();
    true
}

/// The panel, while its view names the active session.
pub fn view<S: ComposerHost>(s: &S) -> Option<El> {
    let shell = s.shell();
    if !modal::is_open_id(shell, MODAL) {
        return None;
    }
    let v = shell.local(VIEW).filter(|v| v.is_object()).cloned().unwrap_or_default();
    let session = v["session"].as_str().unwrap_or_default().to_owned();
    if session.is_empty() || shell.active.as_deref() != Some(session.as_str()) {
        // `useEffect(() => setSessionTools(null), [activeSessionId])`: a session switch closes
        // the panel, so no hidden modal keeps the app keys.
        return Some(el().key("session-tools-switch").size(0.0, 0.0).a11y_hidden().on_mount(|s: &mut S, _: &mut Tx| {
            if modal::is_open_id(s.shell(), MODAL) {
                close(s);
            }
        }));
    }
    let c = colors();
    let routines = v["kind"] == "routines";
    let title = if routines { "Routines" } else { "Advice" };
    let header = row()
        .key("session-tools-header")
        .w_full()
        .center_y()
        .justify_between()
        .mb(tokens::rem(0.75))
        .child(text(title).role("heading").font(body(tokens::ui(tokens::body_size(), 400.0))).color(c.txt))
        .child(button::<S>(CLOSE_KEY.into(), "Close", |s: &mut S, _: &mut Tx| close(s)).autofocus());
    let error = v["error"].as_str().filter(|e| !e.is_empty()).map(|e| text(e.to_owned()).role("alert").font(body(tokens::ui(tokens::body_size(), 400.0))).color(c.risk).wrap());
    let content = if routines {
        s.routines_pane().unwrap_or_else(|| text("Routines are in Settings, Advanced.").font(body(text_sm(400.0))).color(c.muted))
    } else {
        advice_pane(s, &session)
    };
    let (window_w, window_h) = tokens::viewport();
    let (edge, fill) = modal::panel_colors();
    let popup = col()
        .key("session-tools-popup")
        .w(920.0_f32.min(window_w * 0.92))
        .max_h(window_h * 0.85)
        .radius(tokens::rem(0.25))
        .fill(fill)
        .border(1.0, edge)
        .border_layout()
        .padding(tokens::rem(1.0))
        .scroll(rune::ScrollSpec::default())
        .focusable(true)
        .tab_index(-1)
        .child(header)
        .children(error)
        .child(content);
    let layer = modal::view::<S>(&modal::Spec::new(MODAL, title).backdrop(Some(0.7)), popup).paint_order(1000);
    Some(el().key("composer-session-tools-host").size(0.0, 0.0).absolute(0.0, 0.0).portal(DIALOG, layer))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escape_closes_an_open_list_before_the_panel() {
        let mut s = crate::tests::fit_layout::Fake::default();
        modal::open(&mut s, MODAL, None);
        s.act(Action::Local(settings::POPOVER.into(), json!("sched-timing")));
        let esc = KeyEvent { key: Key::Escape, mods: Default::default() };
        // The list of a closed Routines panel does not take the Escape of the Advice panel.
        s.act(Action::Local(VIEW.into(), json!({"kind": "advice"})));
        assert!(!on_key_capture(&mut s, &esc, &mut Tx::default()));
        s.act(Action::Local(VIEW.into(), json!({"kind": "routines"})));
        assert!(on_key_capture(&mut s, &esc, &mut Tx::default()));
        assert!(modal::is_open_id(&s.shell, MODAL));
        // The next one goes on to the panel.
        assert!(!on_key_capture(&mut s, &esc, &mut Tx::default()));
    }

    #[test]
    fn poll_is_fast_only_while_a_consultation_waits() {
        assert_eq!(poll_seconds(None), 10.0);
        assert_eq!(poll_seconds(Some(&json!({"receipts": [{"status": "done"}]}))), 10.0);
        for s in ["pending", "running", "cancelling"] {
            assert_eq!(poll_seconds(Some(&json!({"receipts": [{"status": "done"}, {"status": s}]}))), 1.0);
        }
    }

    #[test]
    fn usage_line_names_unknown_parts() {
        assert_eq!(usage_line(&json!({"tokens_in": 10, "tokens_out": null, "cost_usd": null})), "10 input tokens · Unknown output tokens · Cost unknown");
        assert_eq!(usage_line(&json!({"tokens_in": 1, "tokens_out": 2, "cost_usd": 0.0012, "cost_source": "provider"})), "1 input tokens · 2 output tokens · $0.001200 (provider)");
    }

    #[test]
    fn receipts_of_another_session_do_not_show() {
        let v = json!({"session_id": "a", "receipts": [{"request_id": "1"}]});
        assert_eq!(receipts(Some(&v), "a").len(), 1);
        assert!(receipts(Some(&v), "b").is_empty());
    }
}
