//! The secret request card (React `TranscriptList.tsx:2119`, `it.kind === "secret_request"`):
//! the label, the description, then a password field with "Save securely" and "Dismiss" while
//! the request waits or failed, else the end status. The wire gives it as a part of tool
//! `marionette_wire::SECRET_TOOL` whose input is `marionette_wire::secret_input`.
//!
//! The typed value stays in [`super::MnState`] until Save. Save gives it to
//! [`TimelineHost::answer_secret_request`] and clears the field. Nothing else reads it.

use rune::{Cursor, El, Icon, Tx, col, icon, row, text};
use rune_kit::TextInput;
use serde_json::Value;

use super::{ACCENT, EDGE, FAINT, MUTED, PANEL, PANEL2, RISK, TXT, UI_11, UI_11_MEDIUM, UI_12, sans, tone};
use crate::TimelineHost;
use crate::palette::{Pal, kit};
use crate::style::mn_rem;

/// One secret request, as the host posts it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SecretRequest {
    pub session_id: String,
    pub connector: String,
    pub field: String,
    /// The one key of its host state and its draft ([`request_key`]).
    pub key: String,
}

/// The key of request part `id` in `session`: two chats can have the same part id.
pub fn request_key(session: &str, id: &str) -> String {
    format!("{session}/{id}")
}

/// Whether the card `id` comes after a card for the same pair that is still pending (React
/// `appendSecretRequest` adds no card then). `cards`: each secret card of the transcript in
/// order, as `(part id, connector, field, status)`, with the host state over the row status.
pub fn shadowed_by<'a>(mut cards: impl Iterator<Item = (&'a str, &'a str, &'a str, String)>, id: &str, connector: &str, field: &str) -> bool {
    cards
        .by_ref()
        .take_while(|(k, ..)| *k != id)
        .any(|(_, c, f, status)| c == connector && f == field && status == "pending")
}

/// [`shadowed_by`] over transcript `t`. It reads only on a cache miss of a secret card row.
pub fn shadowed<S: TimelineHost>(s: &S, t: &opencode_kit::model::Transcript, id: &str, input: &Value) -> bool {
    use opencode_kit::model::{Message, Part};
    let inputs: Vec<(&str, Value)> = t
        .messages
        .iter()
        .filter_map(|m| if let Message::Assistant(a) = m { Some(a) } else { None })
        .flat_map(|a| a.parts.iter())
        .filter_map(|p| match p {
            Part::Tool(tool) if tool.name == marionette_wire::SECRET_TOOL => Some((&*tool.id, tool.payload.input())),
            _ => None,
        })
        .take_while(|(k, _)| *k != id)
        .collect();
    let cards = inputs.iter().map(|(k, v)| {
        let status = s
            .secret_request_state(&t.session, k)
            .map(|st| st.status)
            .unwrap_or_else(|| v["status"].as_str().unwrap_or("pending").to_owned());
        (*k, v["connector"].as_str().unwrap_or(""), v["field"].as_str().unwrap_or(""), status)
    });
    shadowed_by(cards, id, input["connector"].as_str().unwrap_or(""), input["field"].as_str().unwrap_or(""))
}

/// The state that a Save or Dismiss of this client gives (React `updateSecretRequest`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SecretState {
    /// `pending`, `saving`, `saved`, `declined` or `error`.
    pub status: String,
    pub error: Option<String>,
}

/// The fields of the card.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Card {
    pub req: SecretRequest,
    pub label: String,
    pub description: String,
    pub status: String,
    pub error: Option<String>,
}

impl Card {
    /// The card of a part input, with the host state over the status of the row.
    /// `key`: the one key of its host state and its draft ([`request_key`]).
    pub fn of(key: &str, input: &Value, state: Option<SecretState>) -> Option<Card> {
        let s = |k: &str| input[k].as_str().unwrap_or("").to_owned();
        let (connector, field) = (s("connector"), s("field"));
        if connector.is_empty() || field.is_empty() {
            return None;
        }
        let key = key.to_owned();
        let (status, error) = match state {
            Some(st) => (st.status, st.error),
            None => (match s("status") { x if x.is_empty() => "pending".to_owned(), x => x }, None),
        };
        Some(Card {
            req: SecretRequest { session_id: s("session_id"), connector, field, key },
            label: s("label"),
            description: s("description"),
            status,
            error,
        })
    }

    /// React `pending`: the form shows.
    pub fn pending(&self) -> bool {
        self.status == "pending" || self.status == "error"
    }

    /// The end text of a card with no form.
    pub fn status_text(&self) -> &str {
        match self.status.as_str() {
            "saved" => "Stored securely",
            "declined" => "Declined",
            s => s,
        }
    }
}

/// The value that Save posts: `None` for a blank value (React returns at `!value.trim()`). The
/// value goes as it is typed, not trimmed.
pub fn save_value(typed: &str) -> Option<String> {
    (!typed.trim().is_empty()).then(|| typed.to_owned())
}

/// Lucide `shield`.
static SHIELD: Icon = Icon {
    name: "lucide-shield",
    view: 24.0,
    body: r#"<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

fn save<S: TimelineHost>(s: &mut S, req: &SecretRequest, tx: &mut Tx) {
    let typed = s.mn().secrets.get(&req.key).map(|e| e.text.as_str()).unwrap_or("");
    let Some(value) = save_value(typed) else { return };
    // React clears the field after the call.
    s.mn_mut().secrets.remove(&req.key);
    s.mn_mut().bump();
    s.answer_secret_request(req.clone(), Some(value), tx);
}

/// `rounded-md border border-edge px-2.5 py-1`: the Save button (`bg-panel font-medium
/// text-txt hover:border-accent/40`) or the Dismiss button (`bg-panel2/60 text-muted
/// hover:text-txt`).
fn button<S: TimelineHost>(key: &'static str, title: &'static str, primary: bool, on: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let b = row()
        .key(key)
        .role("button")
        .label(title)
        .px(mn_rem(0.625))
        .py(mn_rem(0.25))
        .radius(mn_rem(0.375))
        .border(1.0, tone(EDGE, 1.0))
        .fill(if primary { tone(PANEL, 1.0) } else { tone(PANEL2, 0.6) })
        .cursor(Cursor::Pointer)
        .hover_group_pointer()
        .on_press(move |s: &mut S, tx: &mut Tx| on(s, tx));
    let b = if primary { b.hover_border(tone(ACCENT, 0.4)) } else { b };
    let words = if primary {
        text(title).font(UI_11_MEDIUM).color(tone(TXT, 1.0))
    } else {
        text(title).font(UI_11).color(tone(MUTED, 1.0)).group_color(tone(TXT, 1.0))
    };
    b.child(words.single_line())
}

/// The card of a part input, or `None` when the input names no request.
/// `id`: the part id of the request.
pub fn view<S: TimelineHost>(s: &S, p: &Pal, key: &str, id: &str, session: &str, input: &Value) -> Option<El> {
    let state = s.secret_request_state(session, id);
    let mut card = Card::of(&request_key(session, id), input, state)?;
    if card.req.session_id.is_empty() {
        card.req.session_id = session.to_owned();
    }
    let mut c = col()
        .key(key.to_owned())
        .w_full()
        .max_w(672.0)
        .my(mn_rem(0.375))
        .px(mn_rem(0.875))
        .py(mn_rem(0.75))
        .radius(mn_rem(0.375))
        .border(1.0, tone(EDGE, 1.0))
        .fill(tone(PANEL2, 0.4))
        .child(text(card.label.clone()).key("label").font(UI_11_MEDIUM).color(tone(TXT, 1.0)).wrap_anywhere())
        .children((!card.description.is_empty()).then(|| text(card.description.clone()).key("desc").font(UI_11).color(tone(MUTED, 1.0)).mt(mn_rem(0.125)).wrap_anywhere()));
    if !card.pending() {
        return Some(c.child(text(card.status_text().to_owned()).key("status").font(UI_11).color(tone(FAINT, 1.0)).mt(mn_rem(0.5))));
    }
    let empty = rune::TextEdit::new("");
    let edit = s.mn().secrets.get(&card.req.key).unwrap_or(&empty);
    let (edit_key, submit_req) = (card.req.key.clone(), card.req.clone());
    let input = TextInput::new(edit)
        .placeholder(format!("Paste your {}", card.label))
        .label(card.label.clone())
        .spellcheck(false)
        .width(None)
        .height(30.0)
        .text_style(UI_12)
        .invalid(card.error.is_some())
        .secure()
        .on_edit_opt(move |s: &mut S| Some(s.mn_mut().secrets.entry(edit_key.clone()).or_insert_with(|| rune::TextEdit::new(""))))
        .on_submit(move |s: &mut S, tx: &mut Tx| save(s, &submit_req, tx))
        .build(&kit(p))
        .key("secret-input")
        .w_full();
    let (save_req, dismiss_req) = (card.req.clone(), card.req.clone());
    let form = col()
        .key("form")
        .w_full()
        .mt(mn_rem(0.5))
        .gap(mn_rem(0.5))
        .child(input)
        .children(card.error.clone().map(|e| text(e).key("error").font(UI_11).color(tone(RISK, 0.9)).wrap_anywhere()))
        .child(
            row()
                .key("buttons")
                .gap(mn_rem(0.5))
                .center_y()
                .child(button::<S>("save", "Save securely", true, move |s, tx| save(s, &save_req, tx)))
                .child(button::<S>("dismiss", "Dismiss", false, move |s, tx| {
                    s.mn_mut().secrets.remove(&dismiss_req.key);
                    s.answer_secret_request(dismiss_req.clone(), None, tx);
                })),
        )
        .child(
            row()
                .key("note")
                .gap(mn_rem(0.25))
                .center_y()
                .child(icon(&SHIELD, 12.0).color(tone(MUTED, 1.0)))
                .child(text("Stored securely, never shown to your Bot.").font(sans(10.5, 400.0)).color(tone(MUTED, 1.0))),
        );
    c = c.child(form);
    Some(c)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn input(status: &str) -> Value {
        json!({"connector": "github", "field": "token", "label": "GitHub token", "description": "d", "status": status, "session_id": "s1"})
    }

    #[test]
    fn form_shows_while_pending_or_failed() {
        assert!(Card::of("secret-1-github::token", &input("pending"), None).unwrap().pending());
        assert!(Card::of("secret-1-github::token", &input(""), None).unwrap().pending());
        let failed = Card::of("secret-1-github::token", &input("pending"), Some(SecretState { status: "error".into(), error: Some("bad".into()) })).unwrap();
        assert!(failed.pending());
        assert_eq!(failed.error.as_deref(), Some("bad"));
        let saving = Card::of("secret-1-github::token", &input("pending"), Some(SecretState { status: "saving".into(), error: None })).unwrap();
        assert!(!saving.pending());
        assert_eq!(saving.status_text(), "saving");
    }

    #[test]
    fn end_status_text() {
        assert_eq!(Card::of("secret-1-github::token", &input("saved"), None).unwrap().status_text(), "Stored securely");
        assert_eq!(Card::of("secret-1-github::token", &input("declined"), None).unwrap().status_text(), "Declined");
    }

    #[test]
    fn request_needs_connector_and_field() {
        assert!(Card::of("k", &json!({"connector": "github"}), None).is_none());
        let c = Card::of("secret-1-github::token", &input("pending"), None).unwrap();
        assert_eq!(c.req.key, "secret-1-github::token");
        assert_eq!(c.req.session_id, "s1");
    }

    #[test]
    fn a_later_card_waits_only_behind_a_pending_card_of_its_pair() {
        let card = |k: &'static str, f: &'static str, st: &str| (k, "github", f, st.to_owned());
        // An earlier pending card of the pair hides the later card.
        assert!(shadowed_by([card("a", "token", "pending"), card("b", "token", "pending")].into_iter(), "b", "github", "token"));
        // A saved, declined or failed one does not.
        for st in ["saved", "declined", "error"] {
            assert!(!shadowed_by([card("a", "token", st), card("b", "token", "pending")].into_iter(), "b", "github", "token"));
        }
        // Another field, or a card after it, does not.
        assert!(!shadowed_by([card("a", "user", "pending"), card("b", "token", "pending")].into_iter(), "b", "github", "token"));
        assert!(!shadowed_by([card("b", "token", "pending"), card("c", "token", "pending")].into_iter(), "b", "github", "token"));
    }

    #[test]
    fn blank_value_does_not_save() {
        assert_eq!(save_value(""), None);
        assert_eq!(save_value("  \n"), None);
        assert_eq!(save_value(" abc "), Some(" abc ".to_owned()));
    }
}
