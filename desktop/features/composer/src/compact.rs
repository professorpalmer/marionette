//! Compact now (React `Conversation.tsx` `onCompactSession`, `composerSend.ts`
//! `appendCompactResult` / `appendCompactFailure`).
//!
//! The context panel posts `/api/session/compact` and records the session in
//! `shell.local[COMPACT_STATE]`. [`compact_row`] gives the transcript row that React shows for
//! the active session: the progress row while the post runs, then the compaction row of the
//! result or of the failure. The transcript draws it (the app passes it to the timeline).

use marionette_ui::{Action, Shell, ShellHost};
use serde_json::{Value, json};

/// `api.compactSession`.
pub const COMPACT: &str = "/api/session/compact";

/// `{"session": "<id>"}`: the session that started the last Compact now.
pub const COMPACT_STATE: &str = "composer.compact";

/// The text of the React progress row (`kind: "thinking"`).
pub const PROGRESS_TEXT: &str = "Compacting session context on backend...";

/// The transcript row of a manual compaction for the active session.
#[derive(Clone, Debug, PartialEq)]
pub enum CompactRow {
    /// The `thinking` row with [`PROGRESS_TEXT`] while the post runs. React's status is
    /// `thinking`: the Send button is Stop.
    Progress,
    /// `appendCompaction(items, before, after, {mode, kept, dropped, handles, story})`.
    Done { before_tokens: f64, after_tokens: f64, meta: Value },
    /// `appendCompaction(items, 0, 0, {aborted: true, reason, message})`. `noop` is
    /// `compactFailureIsNoop` (React's status is then `done`, else `error`).
    Failed { reason: String, message: String, noop: bool },
}

/// The React reason texts (`COMPACT_REASON_MESSAGES`).
fn reason_message(reason: &str) -> Option<&'static str> {
    Some(match reason {
        "no_compactable_history" => "Nothing to compact: the recent turn is already compact",
        "summary_rejected" => "Compaction summary rejected: history unchanged",
        "below_min_compactable" => "Not enough history to compact yet",
        "archive_failed" => "Compaction could not archive the old history: history unchanged",
        _ => return None,
    })
}

/// Posts Compact now for the active session. One compaction at a time.
pub(crate) fn compact_now<S: ShellHost>(s: &mut S) {
    if s.shell().is_posting(COMPACT) {
        return;
    }
    let session = s.shell().active.clone().unwrap_or_default();
    s.act(Action::Local(COMPACT_STATE.into(), json!({ "session": session })));
    s.act(Action::Post { path: COMPACT.into(), body: json!({}) });
}

/// Is a compaction of the active session in flight?
pub fn compacting(shell: &Shell) -> bool {
    matches!(compact_row(shell), Some(CompactRow::Progress))
}

/// The row for the active session (`shouldApplyCompactSettle`: only the session that started
/// the request paints it).
pub fn compact_row(shell: &Shell) -> Option<CompactRow> {
    let session = shell.local(COMPACT_STATE)?.get("session")?.as_str()?;
    if shell.active.as_deref().unwrap_or("") != session {
        return None;
    }
    if shell.is_posting(COMPACT) {
        return Some(CompactRow::Progress);
    }
    Some(match shell.posted(COMPACT)? {
        Ok(v) => settle(v),
        Err(e) => failure(e),
    })
}

/// A 200 reply. A reply with `ok: false` is a failure too (`postJSON` rejects it).
fn settle(v: &Value) -> CompactRow {
    if v.get("ok").and_then(Value::as_bool) == Some(false) {
        let reason = v.get("reason").and_then(Value::as_str).unwrap_or("").to_owned();
        let error = v.get("error").and_then(Value::as_str).unwrap_or("");
        return failed(reason, error);
    }
    let num = |k: &str| v.get(k).and_then(Value::as_f64).unwrap_or(0.0);
    let mut meta = serde_json::Map::new();
    for k in ["mode", "kept", "dropped", "handles", "story"] {
        if let Some(x) = v.get(k).filter(|x| !x.is_null()) {
            meta.insert(k.into(), x.clone());
        }
    }
    CompactRow::Done { before_tokens: num("before_tokens"), after_tokens: num("after_tokens"), meta: Value::Object(meta) }
}

/// An HTTP error. The client gives `"<path>: HTTP <status>: <error>"` and drops the body, so
/// the reason is read from the error text when it names one.
fn failure(text: &str) -> CompactRow {
    let error = text.split_once(": HTTP ").and_then(|(_, rest)| rest.split_once(": ")).map_or(text, |(_, m)| m);
    let reason = ["no_compactable_history", "summary_rejected", "below_min_compactable", "archive_failed"]
        .into_iter()
        .find(|r| error.contains(r))
        .unwrap_or("");
    failed(reason.into(), error)
}

fn failed(reason: String, error: &str) -> CompactRow {
    // `formatCompactErrorMessage`: the reason text, else `inputFailureMessage`, else the
    // generic text; the leading "[error] " is cut.
    let message = match reason_message(&reason) {
        Some(m) => m.to_owned(),
        None if !error.trim().is_empty() => error.trim().to_owned(),
        None => "Compaction failed. Please try again.".to_owned(),
    };
    let noop = reason == "no_compactable_history" || reason == "below_min_compactable";
    CompactRow::Failed { reason, message, noop }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failure_reads_the_reason_and_the_react_text() {
        let r = failure("/api/session/compact: HTTP 409: summary_rejected");
        assert_eq!(
            r,
            CompactRow::Failed {
                reason: "summary_rejected".into(),
                message: "Compaction summary rejected: history unchanged".into(),
                noop: false
            }
        );
        let r = failure("/api/session/compact: HTTP 500: boom");
        assert_eq!(r, CompactRow::Failed { reason: String::new(), message: "boom".into(), noop: false });
    }

    #[test]
    fn settle_keeps_the_numbers_and_the_meta() {
        let r = settle(&json!({"ok": true, "before_tokens": 162400, "after_tokens": 41200, "mode": "catalog", "kept": []}));
        let CompactRow::Done { before_tokens, after_tokens, meta } = r else { panic!() };
        assert_eq!((before_tokens, after_tokens), (162400.0, 41200.0));
        assert_eq!(meta, json!({"mode": "catalog", "kept": []}));
        let r = settle(&json!({"ok": false, "reason": "below_min_compactable"}));
        assert!(matches!(r, CompactRow::Failed { noop: true, .. }));
    }
}
