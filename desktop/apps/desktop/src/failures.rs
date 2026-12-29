//! The words and the steps of failures that the app owns: a session that could not open, a delete
//! or an archive that failed, and the turn-failure diagnostic (`LeftRail.tsx`
//! `notifySessionActivationBlocked`, `leaseExhausted.ts`, `operationalRecovery.ts`).

use marionette_client::{error_body, error_code, error_words};
use marionette_ui::diagnostic::{self, Diagnostic, New, Recovery, Severity};
use marionette_ui::row_edits::DELETE;
use marionette_ui::{Action, ShellHost};
use serde_json::{Value, json};

use crate::host::Host;

/// An archive or a delete post with no reply yet.
pub struct Removal {
    pub path: String,
    pub body: Value,
    /// The session and its folder, when the post removes the session on screen.
    pub follow: Option<(String, String)>,
}

/// `shell.local` key of the notice in the rail (React `sessionActivationNotice`): `{"text"}`.
pub const BLOCKED: &str = "sessions.blocked";

/// `SESSION_SEALED_LOCKED_NOTICE`.
const SEALED_LOCKED: &str = "This session is encrypted and locked. Unlock it in Settings > Safety > Encrypted sessions.";
const TURN_FAILURE: &str = "conversation_turn_failure";

/// The rail text of a refusal because all session slots are busy, else none.
#[cfg(feature = "rail")]
pub fn lease_text(err: &str) -> Option<String> {
    mn_rail::lease_message(&error_body(err).unwrap_or_else(|| Value::from(err)))
}
#[cfg(not(feature = "rail"))]
pub fn lease_text(_err: &str) -> Option<String> {
    None
}

/// The text of a failed transcript read: a locked session has its own.
pub fn transcript_text(err: &str) -> String {
    if error_code(err) == "sealed_locked" { SEALED_LOCKED.into() } else { err.to_owned() }
}

impl Host {
    /// `notifySessionActivationBlocked`: the rail notice and the toast. False for another error.
    pub fn blocked(&mut self, err: &str) -> bool {
        let Some(text) = lease_text(err) else { return false };
        self.act(Action::Local(BLOCKED.into(), json!({"text": text})));
        self.notice = Some(text);
        true
    }

    /// The switch to `id` failed: the chat before it comes back (`handleSwitchSession`). A later
    /// click wins.
    pub fn switch_failed(&mut self, id: &str, err: &str) {
        if !self.blocked(err) {
            self.notice = Some(error_words(err).to_owned());
        }
        if self.shell.active.as_deref() != Some(id) {
            return;
        }
        if let Some(before) = self.opened_from.take().filter(|b| b != id && self.shell.sessions.iter().any(|r| r.id == *b)) {
            self.open(&before);
            // A second failure must not bring the two chats back and forth.
            self.opened_from = None;
        }
    }

    /// The reply of a delete or an archive post. The replies of one path come in the order of the
    /// posts, so it is of the oldest one.
    pub fn remove_replied(&mut self, path: &str, res: &Result<Value, String>) {
        if res.as_ref().is_err_and(|e| e == marionette_client::PENDING) {
            return;
        }
        let Some(i) = self.removals.iter().position(|r| r.path == path) else { return };
        let Some(sent) = self.removals.remove(i) else { return };
        if let Err(e) = res {
            return self.remove_failed(path, &sent.body, e);
        }
        if let Some(id) = sent.body["id"].as_str().filter(|_| path == DELETE) {
            self.drop_draft(id);
        }
        if sent.follow.is_some() {
            self.remove_follow = sent.follow;
        }
    }

    /// The error of a delete or an archive post (`handleDeleteSession`, `handleArchiveSession`).
    fn remove_failed(&mut self, path: &str, body: &Value, err: &str) {
        if path == DELETE {
            if !self.blocked(err) {
                let words = error_words(err);
                self.notice = Some(if words.is_empty() { "Could not delete session.".into() } else { words.to_owned() });
            }
        } else {
            let verb = if body["archived"] == false { "unarchive" } else { "archive" };
            let words = error_words(err);
            self.notice = Some(if words.is_empty() { format!("Could not {verb} session") } else { format!("Could not {verb} session: {words}") });
        }
        // The lists show the session again.
        let _ = self.cmds.send(crate::net::Cmd::Sessions);
        for path in crate::data_wants(&self.shell) {
            let _ = self.cmds.send(crate::net::Cmd::Get(path));
        }
    }

    /// A settled turn (`paintTurnSettle`, `syncConversationTurnFailureDiagnostic`): a failed one
    /// publishes its reason, and another clears the diagnostic.
    pub fn turn_settled(&mut self, id: &str, failure: Option<&str>) {
        if self.shell.active.as_deref() != Some(id) {
            return;
        }
        match failure {
            Some(text) => self.shell.publish(Some(turn_failure(text, id))),
            None => self.shell.clear_diagnostic(None),
        }
    }
}

/// The words of a failed chat stream, with no path (it holds the whole message).
pub fn stream_text(err: &str) -> String {
    let words = match err.strip_prefix("stream ").and_then(|r| r.split_once(": ")) {
        Some((_, rest)) if !rest.starts_with("HTTP ") => rest,
        Some((_, rest)) => rest.split_once(": ").map_or(rest, |(_, body)| body),
        None => error_words(err),
    };
    let said = serde_json::from_str::<Value>(words).ok().and_then(|v| v["error"].as_str().map(str::to_owned));
    let text = said.unwrap_or_else(|| words.trim().to_owned());
    if text.is_empty() { "The turn failed. Please try again.".into() } else { text }
}

/// `conversationTurnFailureDiagnostic`.
fn turn_failure(summary: &str, session: &str) -> Diagnostic {
    let low = summary.trim_start().to_ascii_lowercase();
    let text = ["[error]", "[aborted]"].iter().find(|p| low.starts_with(**p)).map_or(summary.trim(), |p| summary.trim_start()[p.len()..].trim());
    diagnostic::create(New {
        scope: "conversation",
        operation: "turn",
        code: Some(TURN_FAILURE.into()),
        summary: if text.is_empty() { "Turn failed" } else { text },
        detail: None,
        severity: Severity::Error,
        retryable: true,
        recovery: Recovery::Retry("Retry".into()),
        session_id: Some(session.to_owned()),
        repo: None,
        correlation_id: None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failed_stream_says_its_reason_and_not_its_path() {
        assert_eq!(stream_text(r#"stream /api/chat?message=a%3A%20b: HTTP 409: {"error":"The session is busy."}"#), "The session is busy.");
        assert_eq!(stream_text("stream /api/chat?message=hi: HTTP 502: Bad Gateway"), "Bad Gateway");
        assert_eq!(stream_text("stream /api/chat?message=hi: io: Connection refused"), "io: Connection refused");
        assert_eq!(stream_text("/api/chat/stash: HTTP 500: broken"), "broken");
    }

    fn err(path: &str, body: Value) -> String {
        let backend = marionette_client::Backend { base: "http://127.0.0.1:9".into(), token: String::new(), fixtures: Some(std::sync::Arc::new(json!({ (path): body }))), fixtures_only: None };
        backend.get(path).unwrap_err()
    }

    #[test]
    fn a_full_lease_names_the_busy_chats() {
        let e = err("/api/a", json!({"__status": 409, "code": "lease_exhausted", "error": "full", "max_concurrent": 4, "active_count": 4, "busy_session_titles": ["One", " ", "Two"]}));
        assert_eq!(lease_text(&e).unwrap(), "Too many sessions are busy (4/4). Stop one of: \"One\", \"Two\" \u{2014} then try again.");
        let e = err("/api/b", json!({"__status": 409, "code": "session_changed", "error": "changed"}));
        assert_eq!(lease_text(&e), None);
        assert!(lease_text("session runner lease exhausted").is_some());
    }

    #[test]
    fn a_failed_switch_brings_the_chat_back_one_time() {
        let mut h = Host::new();
        let row = |id: &str| marionette_ui::SessionInfo::from_api(&json!({"id": id, "title": id})).unwrap();
        h.shell.sessions = vec![row("a"), row("b")];
        h.open("a");
        h.open("b");
        h.switch_failed("b", "/api/sessions/switch: HTTP 500: no");
        assert_eq!(h.shell.active.as_deref(), Some("a"));
        h.switch_failed("a", "/api/sessions/switch: HTTP 500: no");
        assert_eq!(h.shell.active.as_deref(), Some("a"));
    }

    #[test]
    fn a_failed_archive_says_which_way() {
        let mut h = Host::new();
        // The Archived chats page names the chat in the path.
        for path in ["/api/sessions/archive", "/api/sessions/archive?session=a"] {
            h.notice = None;
            h.act(Action::Post { path: path.into(), body: json!({"session": "a", "archived": false}) });
            crate::handle(&mut h, crate::net::Ev::Posted(path.into(), Err(format!("{path}: HTTP 500: disk full"))));
            assert_eq!(h.notice.as_deref(), Some("Could not unarchive session: disk full"));
        }
    }

    /// A failed delete keeps the unsent text of the chat, and a delete that worked drops it.
    #[test]
    fn a_failed_delete_keeps_the_draft() {
        let mut h = Host::new();
        let kept = |h: &Host| h.storage.iter().any(|(_, v)| v.contains("unsent words"));
        h.storage.insert(crate::drafts::STORE_KEY.into(), json!({"s1": {"text": "unsent words", "at": 1}}).to_string());
        for (res, want) in [(Err("HTTP 500: no".to_owned()), true), (Ok(json!({"ok": true})), false)] {
            h.act(Action::Post { path: "/api/sessions/delete".into(), body: json!({"id": "s1"}) });
            assert!(kept(&h));
            crate::handle(&mut h, crate::net::Ev::Posted("/api/sessions/delete".into(), res));
            assert_eq!(kept(&h), want);
        }
        // The first of two replies is of the first delete.
        h.storage.insert(crate::drafts::STORE_KEY.into(), json!({"s2": {"text": "unsent words", "at": 1}}).to_string());
        for id in ["s1", "s2"] {
            h.act(Action::Post { path: "/api/sessions/delete".into(), body: json!({"id": id}) });
        }
        for want in [true, false] {
            crate::handle(&mut h, crate::net::Ev::Posted("/api/sessions/delete".into(), Ok(json!({"ok": true}))));
            assert_eq!(kept(&h), want);
        }
    }

    /// One failed read of the session list keeps the chat on the screen and reads again.
    #[test]
    fn a_failed_list_read_keeps_the_chat() {
        let mut h = Host::new();
        let row = json!({"id": "s1", "title": "One", "updated": 1.0});
        h.shell.sessions = marionette_ui::shell::SessionInfo::from_api(&row).into_iter().collect();
        h.link = crate::host::Link::Ready;
        crate::handle(&mut h, crate::net::Ev::Sessions(Err("HTTP 500: no".into())));
        assert!(matches!(h.link, crate::host::Link::Ready) && h.sessions_retry.is_some());
        h.shell.sessions.clear();
        crate::handle(&mut h, crate::net::Ev::Sessions(Err("HTTP 500: no".into())));
        assert!(matches!(h.link, crate::host::Link::Down(_)));
    }

    /// The app starts on the chat that the backend marks active, and never on an archived one.
    #[test]
    fn the_first_chat_is_the_active_one() {
        let rows = |v: serde_json::Value| -> Vec<_> { v.as_array().unwrap().iter().filter_map(marionette_ui::shell::SessionInfo::from_api).collect() };
        let list = json!([{"id": "old", "archived": true}, {"id": "nested"}, {"id": "last", "active": true}]);
        assert_eq!(crate::resume_session(&rows(list)).as_deref(), Some("last"));
        let list = json!([{"id": "old", "archived": true, "active": true}, {"id": "new"}]);
        assert_eq!(crate::resume_session(&rows(list)).as_deref(), Some("new"));
    }
}
