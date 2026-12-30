//! An input that the backend has not accepted yet (`Conversation.tsx` `kickSend`, `onAccepted`,
//! `InputRetryKeys`).
//!
//! React keeps the draft in the composer until an `input_receipt` frame says that the backend has
//! the input. This client clears the composer at once and keeps a copy: a stream that ends before
//! the input was accepted gives the text, the quote items and the attachments back.

use std::collections::HashMap;

use marionette_wire::quoted::QuoteItem;
use mn_composer::attach::Pasted;
use serde_json::Value;

use crate::host::Host;

/// What the composer held when the send went out.
pub struct SentDraft {
    pub text: String,
    pub quotes: Vec<QuoteItem>,
    pub typed: String,
    pub files: Vec<Pasted>,
    pub retry_key: String,
    /// The plan that lost its button to this send.
    pub plan: Option<String>,
}

/// `InputRetryKeys`: the same payload sent again keeps its key, so the backend takes it one time.
#[derive(Default)]
pub struct RetryKeys(HashMap<String, (String, String)>);

impl RetryKeys {
    pub fn for_payload(&mut self, session: &str, payload: &Value) -> String {
        let payload = payload.to_string();
        if let Some((prior, key)) = self.0.get(session)
            && *prior == payload
        {
            return key.clone();
        }
        let key = new_key();
        self.0.insert(session.to_owned(), (payload, key.clone()));
        key
    }

    pub fn accepted(&mut self, session: &str, key: &str) {
        if self.0.get(session).is_some_and(|(_, k)| k == key) {
            self.0.remove(session);
        }
    }

    /// The input of `session` is in the composer again as a copy: its next send is a new input.
    pub fn copied(&mut self, session: &str) {
        self.0.remove(session);
    }
}

/// 128 random bits as hex (`crypto.randomUUID`).
pub(crate) fn new_key() -> String {
    use std::hash::{BuildHasher, Hasher};
    (0..2).map(|_| format!("{:016x}", std::collections::hash_map::RandomState::new().build_hasher().finish())).collect()
}

/// Does `frame` say that the backend has the input? A turn that ended well also had it (an older
/// backend sends no receipt).
pub fn accepts(frame: &Value) -> bool {
    match frame["kind"].as_str() {
        Some("input_receipt") => {
            let d = &frame["data"];
            d["input_id"].as_str().is_some_and(|i| !i.is_empty()) && matches!(d["status"].as_str(), Some("accepted" | "delivering" | "injected"))
        }
        Some("assistant_done") => true,
        _ => false,
    }
}

impl Host {
    /// The backend has the input of `session`: its copy goes.
    pub fn send_accepted(&mut self, session: &str) {
        if let Some(d) = self.sent.remove(session) {
            // The terminal texts of a chat are read through the open chat.
            if self.shell.active.as_deref() == Some(session) {
                self.sent_mentions(&d.typed);
            }
            self.retry_keys.accepted(session, &d.retry_key);
        }
    }

    /// The stream of `session` ended. An input that was not accepted goes back into its composer.
    /// Text that the user typed after the send follows it, so its files keep their text.
    /// True when that happened.
    pub fn send_ended(&mut self, session: &str) -> bool {
        let Some(d) = self.sent.remove(session) else { return false };
        self.give_back(session, d.files);
        if let Some(plan) = d.plan {
            self.set_plan(session, plan);
        }
        let here = self.shell.active.as_deref() == Some(session);
        if here {
            self.move_open_quote(|open| Some(open + d.quotes.len()));
        }
        let sessions = &self.shell.sessions;
        let plain = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(Value::as_bool) != Some(true));
        let mut quotes = d.quotes;
        quotes.extend(self.drafts.quotes(&self.storage, session));
        let mut stored = self.drafts.set_quotes(&mut self.storage, &plain, session, quotes);
        if here {
            if !d.text.is_empty() {
                let focused = self.edit.focused;
                let next = joined(&d.text, &self.edit.text);
                let end = next.len();
                self.edit = rune::TextEdit::new(next);
                self.edit.set_selection(end, end);
                self.edit.focused = focused;
            }
        } else {
            stored |= self.drafts.put_back(&mut self.storage, &plain, session, &d.text);
        }
        if stored {
            self.shell.board.dirty = true;
            self.save_storage();
        }
        true
    }
}

/// The text of a send that came back, then the text that the user typed after it.
pub(crate) fn joined(sent: &str, typed: &str) -> String {
    if typed.trim().is_empty() { sent.to_owned() } else { format!("{sent}\n\n{typed}") }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn the_same_payload_keeps_its_key_until_it_is_accepted() {
        let mut k = RetryKeys::default();
        let a = k.for_payload("s", &json!({"text": "hi"}));
        assert_eq!(a.len(), 32);
        assert_eq!(k.for_payload("s", &json!({"text": "hi"})), a);
        assert_ne!(k.for_payload("t", &json!({"text": "hi"})), a);
        k.accepted("s", "other");
        assert_eq!(k.for_payload("s", &json!({"text": "hi"})), a);
        k.accepted("s", &a);
        assert_ne!(k.for_payload("s", &json!({"text": "hi"})), a);
    }

    #[test]
    fn a_text_that_came_back_goes_before_the_new_one() {
        assert_eq!(joined("first", ""), "first");
        assert_eq!(joined("first", "second"), "first\n\nsecond");
    }

    #[test]
    fn a_receipt_accepts_only_with_an_id_and_a_good_status() {
        assert!(accepts(&json!({"kind": "input_receipt", "data": {"input_id": "i", "status": "delivering"}})));
        assert!(!accepts(&json!({"kind": "input_receipt", "data": {"input_id": "", "status": "accepted"}})));
        assert!(!accepts(&json!({"kind": "input_receipt", "data": {"input_id": "i", "status": "rejected"}})));
        assert!(!accepts(&json!({"kind": "error", "data": {}})));
        assert!(accepts(&json!({"kind": "assistant_done", "data": {}})));
    }
}
