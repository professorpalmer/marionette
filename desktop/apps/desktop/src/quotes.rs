//! The quote items of the composer (`composerDraftCache.ts` quotes, `composeQuotedSubmission`).
//!
//! The items of each chat live in `Drafts`. A send, a steer and a queue add take the items and
//! the typed text together: the model text goes as the message, the literal text as
//! `original_text`. When the backend takes the input, the sent items leave the composer.

use marionette_wire::quoted::{QuoteItem, QuotedInput, compose_literal, compose_message};
use serde_json::Value;

use crate::host::Host;

/// The open reply of the stack: `{"for": chat, "i": index}` (`openId`).
pub const QUOTE_OPEN: &str = "composer.quote_open";
/// The field of the open reply.
pub const QUOTE_FIELD: &str = "composer.quote_reply";

/// The texts of one input.
#[derive(Clone, Debug)]
pub struct Submission {
    /// What the model gets.
    pub text: String,
    /// The same text with the layout marks (`original_text`).
    pub literal: String,
    /// The items that went into it.
    pub quotes: Vec<QuoteItem>,
    /// The typed text, for the terminal selections that it names.
    pub typed: String,
}

impl Submission {
    /// `original_text` of the request, when it is not the model text.
    pub fn original(&self) -> Option<&str> {
        (self.literal != self.text).then_some(self.literal.as_str())
    }
}

impl Host {
    fn quote_chat(&self) -> String {
        self.shell.active.clone().unwrap_or_default()
    }

    pub(crate) fn save_quotes(&mut self, quotes: Vec<QuoteItem>) {
        let id = self.quote_chat();
        let sessions = &self.shell.sessions;
        let plain = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(Value::as_bool) != Some(true));
        if self.drafts.set_quotes(&mut self.storage, &plain, &id, quotes) {
            self.shell.board.dirty = true;
            self.save_storage();
        }
    }

    /// The stored quote items of the open chat, in the order made.
    fn stored_quotes(&self) -> Vec<QuoteItem> {
        self.drafts.quotes(&self.storage, &self.quote_chat())
    }

    /// The row whose reply is open, in the open chat.
    pub fn open_quote(&self) -> Option<usize> {
        let v = self.shell.local(QUOTE_OPEN)?;
        (v["for"].as_str() == Some(self.quote_chat().as_str())).then(|| v["i"].as_u64()).flatten().map(|i| i as usize)
    }

    /// The quote items of the open chat, with the reply that the open field holds now.
    pub fn composer_quotes(&self) -> Vec<QuoteItem> {
        let mut quotes = self.stored_quotes();
        if let (Some(i), Some(f)) = (self.open_quote(), self.fields.get(QUOTE_FIELD))
            && let Some(q) = quotes.get_mut(i)
        {
            q.reply = f.text.clone();
        }
        quotes
    }

    /// Opens the reply of row `index`, or closes the open one (`None`). The reply that was open
    /// goes to the draft store.
    pub fn set_open_quote(&mut self, index: Option<usize>) {
        if let Some(i) = self.open_quote() {
            let reply = self.fields.get(QUOTE_FIELD).map(|f| f.text.clone()).unwrap_or_default();
            self.shell.local.remove(QUOTE_OPEN);
            self.set_quote_reply(i, &reply);
        }
        let Some(i) = index else { return };
        let Some(item) = self.stored_quotes().into_iter().nth(i) else { return };
        let mut field = rune::TextEdit::new(item.reply.as_str());
        let end = field.text.len();
        field.set_selection(end, end);
        field.focused = true;
        self.fields.insert(QUOTE_FIELD.to_owned(), field);
        self.shell.local.insert(QUOTE_OPEN.to_owned(), serde_json::json!({"for": self.quote_chat(), "i": i}));
    }

    /// `addComposerQuote` for the open chat. True when an item came in.
    pub fn add_quote(&mut self, quote: &str, reply: &str) -> bool {
        let id = self.quote_chat();
        let sessions = &self.shell.sessions;
        let plain = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(Value::as_bool) != Some(true));
        let added = self.drafts.add_quote(&mut self.storage, &plain, &id, quote, reply);
        if added {
            self.shell.board.dirty = true;
            self.save_storage();
        }
        added
    }

    /// `setComposerQuoteReply`.
    pub fn set_quote_reply(&mut self, index: usize, reply: &str) {
        let mut quotes = self.stored_quotes();
        match quotes.get_mut(index) {
            Some(q) if q.reply != reply => q.reply = reply.to_owned(),
            _ => return,
        }
        self.save_quotes(quotes);
    }

    /// The item at `index` leaves the composer.
    pub fn remove_quote(&mut self, index: usize) {
        self.set_open_quote(None);
        let mut quotes = self.stored_quotes();
        if index < quotes.len() {
            quotes.remove(index);
            self.save_quotes(quotes);
        }
    }

    /// The terminal selections that the sent text names leave the store
    /// (`dropTerminalLabels`).
    pub fn sent_mentions(&mut self, typed: &str) {
        #[cfg(feature = "composer")]
        mn_composer::mention::forget_sent(self, typed);
        #[cfg(not(feature = "composer"))]
        let _ = typed;
    }

    /// `dropComposerQuotes`: the sent items of `session` leave its composer. Items made after
    /// the send stay.
    pub fn drop_quotes(&mut self, session: &str, sent: &[QuoteItem]) {
        if sent.is_empty() || self.quote_chat() != session {
            return;
        }
        let mut left = self.stored_quotes();
        for q in sent {
            if let Some(i) = left.iter().position(|l| l.quote == q.quote && l.reply.trim() == q.reply.trim()) {
                left.remove(i);
            }
        }
        self.save_quotes(left);
    }

    /// The input of the composer now: its quote items, then the typed text. With no item, the
    /// typed text is trimmed, as a plain send does.
    pub fn submission(&mut self) -> Submission {
        self.set_open_quote(None);
        let quotes = self.stored_quotes();
        let typed = if quotes.is_empty() { self.edit.text.trim().to_owned() } else { self.edit.text.clone() };
        // The model gets each `@terminal:` mention with the text of its selection
        // (`composeQuotedSubmission(quotes, raw, msg)`).
        #[cfg(feature = "composer")]
        let msg = mn_composer::mention::model_text(&self.shell, &typed);
        #[cfg(not(feature = "composer"))]
        let msg = typed.clone();
        let text = compose_message(&QuotedInput { items: quotes.clone(), text: msg });
        Submission { text, literal: compose_literal(&QuotedInput { items: quotes.clone(), text: typed.clone() }), quotes, typed }
    }
}
