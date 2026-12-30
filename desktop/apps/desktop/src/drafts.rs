//! The composer draft of each chat (React `composerDraftCache.ts`).
//!
//! A switch to another chat keeps the typed text of the chat it leaves and shows the text of the
//! chat it opens. A draft of a chat that the session list names as not encrypted also goes to the
//! storage file (key [`STORE_KEY`], the React shape), so it outlives a restart. The file is plain
//! text: a draft with a key or token in it stays in memory, and the draft of an encrypted chat goes
//! to the backend, which keeps it encrypted (`harness/sealed_drafts.py`).

use std::collections::HashMap;

use marionette_ui::board::Storage;
use marionette_wire::quoted::{QuoteItem, is_space, normal_item};
use serde_json::{Map, Value, json};

/// React `STORE_KEY`.
pub const STORE_KEY: &str = "marionette.composerDrafts.v1";
pub const MAX_STORED_DRAFTS: usize = 100;
const MAX_STORED_CHARS: usize = 100_000;
/// The pause after the last key before the draft goes to the file (React
/// `REPLY_STORE_DELAY_MS`).
const STORE_DELAY_MS: u64 = 300;

#[derive(Default)]
pub struct Drafts {
    mem: HashMap<String, String>,
    /// The quote items of each chat, in the order made (`composerQuotesBySessionId`). The key of
    /// a composer with no chat is `_draft`.
    quotes: HashMap<String, Vec<QuoteItem>>,
    /// The chat whose draft the composer shows. `None` before the first chat opens.
    active: Option<String>,
    /// The text that waits for its pause, and when it changed.
    waiting: Option<(String, u64)>,
    /// What the backend holds for each encrypted chat (React `sealedSaved`). `None` until the kept
    /// drafts came: an empty composer must not delete one before that.
    sealed: Option<HashMap<String, (String, Vec<QuoteItem>)>>,
    /// The encrypted chats whose draft went out in this run.
    posted: std::collections::BTreeSet<String>,
    /// The unsent draft from before an open edit, for each chat: it is stored alone when the store
    /// does not take it with the text of the edit (a key in it, or too long).
    held: HashMap<String, (String, Vec<QuoteItem>)>,
    /// When the one timer in flight wakes the app (`wake_in`).
    armed: Option<u64>,
}

impl Drafts {
    pub fn has_sealed(&self) -> bool {
        self.sealed.is_some()
    }

    /// Takes the kept drafts of the encrypted chats (`GET /api/session/drafts`, React
    /// `takeSealedDrafts`). A draft typed since the start stays. Returns the text for an empty
    /// composer of the open chat.
    pub fn take_sealed(&mut self, kept: &Map<String, Value>, typed: &str) -> Option<String> {
        let mut held = HashMap::new();
        let mut shown = None;
        for (id, v) in kept {
            let text = v["text"].as_str().unwrap_or("").to_owned();
            let quotes: Vec<QuoteItem> = v["quotes"].as_array().map_or_else(Vec::new, |a| {
                a.iter().filter_map(|q| normal_item(q["quote"].as_str()?, q["reply"].as_str().unwrap_or(""))).collect()
            });
            held.insert(id.clone(), (text.clone(), quotes.clone()));
            let open = self.active.as_deref() == Some(id.as_str());
            let text_now = if open { typed } else { self.mem.get(id).map_or("", String::as_str) };
            if !text_now.trim().is_empty() || self.quotes.get(id).is_some_and(|q| !q.is_empty()) {
                continue;
            }
            self.mem.insert(id.clone(), text.clone());
            self.quotes.insert(id.clone(), quotes);
            if open {
                self.waiting = None;
                shown = Some(text);
            }
        }
        self.sealed = Some(held);
        shown
    }

    /// The drafts of encrypted chats that changed since the backend got them, each with its new
    /// value, or null for an empty one (React `storeSealed`). A draft that waits for its pause
    /// comes later. `open`: the quote items of the open chat, when an open edit put some aside.
    pub fn sealed_changes(&mut self, sealed: &dyn Fn(&str) -> bool, open: Option<&[QuoteItem]>) -> Vec<(String, Value)> {
        let Some(held) = &mut self.sealed else { return Vec::new() };
        let mut out = Vec::new();
        let waits = self.waiting.is_some().then_some(self.active.as_deref()).flatten();
        let ids: std::collections::BTreeSet<&String> = self.mem.keys().chain(self.quotes.keys()).collect();
        for id in ids {
            if Some(id.as_str()) == waits || !sealed(id) {
                continue;
            }
            let mut text = self.mem.get(id).map_or("", String::as_str);
            let mut quotes = open.filter(|_| self.active.as_ref() == Some(id)).unwrap_or_else(|| self.quotes.get(id).map_or(&[][..], Vec::as_slice));
            if size(text, quotes) > MAX_STORED_CHARS
                && let Some((t, q)) = self.held.get(id)
            {
                (text, quotes) = (t.as_str(), q.as_slice());
            }
            let keep = (!text.trim().is_empty() || !quotes.is_empty()) && size(text, quotes) <= MAX_STORED_CHARS;
            let same = match held.get(id) {
                Some((t, q)) => keep && t == text && q == quotes,
                None => !keep,
            };
            if same {
                continue;
            }
            self.posted.insert(id.clone());
            if keep {
                held.insert(id.clone(), (text.to_owned(), quotes.to_vec()));
                let quotes: Vec<Value> = quotes.iter().map(|q| json!({"quote": q.quote, "reply": q.reply})).collect();
                out.push((id.clone(), json!({"text": text, "quotes": quotes})));
            } else {
                held.remove(id);
                out.push((id.clone(), Value::Null));
            }
        }
        out
    }

    /// The app quits, and a post that waits can end with it: `sealed_changes` gives each draft of
    /// this run again.
    pub fn post_sealed_again(&mut self) {
        let Some(sealed) = &mut self.sealed else { return };
        // No draft is equal to an empty entry, so each one counts as a change.
        sealed.extend(self.posted.iter().map(|id| (id.clone(), Default::default())));
    }

    /// Keeps the unsent draft that an open edit of chat `id` put aside.
    pub fn hold(&mut self, id: &str, text: &str, quotes: &[QuoteItem]) {
        self.held.insert(id.to_owned(), (text.to_owned(), quotes.to_vec()));
    }

    /// [`store`], with the draft from before an open edit when the whole draft cannot go there.
    fn put(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, id: &str, text: &str, quotes: &[QuoteItem]) -> bool {
        if storable(text, quotes) {
            self.held.remove(id);
        } else if let Some((text, quotes)) = self.held.get(id) {
            return store(storage, id, text, quotes, plain(id));
        }
        store(storage, id, text, quotes, plain(id))
    }

    /// Chat `id` is in the session list now: the draft that it got before goes to the file.
    pub fn listed(&mut self, storage: &mut Storage, id: &str) -> bool {
        let (text, quotes) = (self.peek(storage, id).unwrap_or_default(), self.quotes(storage, id));
        self.put(storage, &|_| true, id, &text, &quotes)
    }

    /// The draft of `id`: the memory copy, else the stored one.
    pub fn peek(&self, storage: &Storage, id: &str) -> Option<String> {
        self.mem.get(id).cloned().or_else(|| read(storage).get(id).and_then(|e| e.get("text")).and_then(Value::as_str).map(str::to_owned))
    }

    /// Follows the open chat (React `resolveComposerDraftOnSwitch`). `text` is the composer text
    /// now. Returns the text for the composer when the chat changed. A first chat after no chat
    /// keeps a typed text (a send that waits for its new session). True in `.1` when `storage`
    /// changed.
    pub fn follow(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, active: Option<&str>, text: &str) -> (Option<String>, bool) {
        if self.active.as_deref() == active {
            return (None, false);
        }
        let mut changed = false;
        let next_text = match self.active.take() {
            Some(prev) => {
                self.waiting = None;
                self.mem.insert(prev.clone(), text.to_owned());
                let quotes = self.quotes(storage, &prev);
                changed = self.put(storage, plain, &prev, text, &quotes);
                active.map(|id| self.peek(storage, id).unwrap_or_default())
            }
            None => active.and_then(|id| if text.is_empty() { self.peek(storage, id) } else { None }),
        };
        self.active = active.map(str::to_owned);
        (next_text, changed)
    }

    /// Notes the composer text of the open chat at `now_ms`. The text goes to the file once it
    /// did not change for [`STORE_DELAY_MS`]. True when `storage` changed.
    pub fn tick(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, text: &str, now_ms: u64) -> bool {
        let Some(id) = self.active.clone() else { return false };
        if self.mem.get(&id).map(String::as_str) != Some(text) {
            // `hold` comes again while the edit is open.
            self.held.remove(&id);
            self.mem.insert(id.clone(), text.to_owned());
            self.waiting = Some((text.to_owned(), now_ms));
            return false;
        }
        match &self.waiting {
            Some((t, at)) if t == text && now_ms.saturating_sub(*at) >= STORE_DELAY_MS => {
                self.waiting = None;
                let quotes = self.quotes(storage, &id);
                self.put(storage, plain, &id, text, &quotes)
            }
            _ => false,
        }
    }

    /// The wait in ms for a timer that wakes the app when the waiting draft is due, at `now_ms`.
    /// `None` when no draft waits or a timer is in flight. One timer at a time: a draft that
    /// changed again while it ran gets the next one.
    pub fn wake_in(&mut self, now_ms: u64) -> Option<u64> {
        let (_, at) = self.waiting.as_ref()?;
        if self.armed.is_some_and(|due| now_ms < due) {
            return None;
        }
        let due = at + STORE_DELAY_MS;
        self.armed = Some(due);
        Some(due.saturating_sub(now_ms))
    }

    /// The text of a send that failed goes back to chat `id`, which is not open, before the newer
    /// draft of that chat. True when `storage` changed.
    pub fn put_back(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, id: &str, text: &str) -> bool {
        if text.is_empty() {
            return false;
        }
        let text = crate::sends::joined(text, &self.peek(storage, id).unwrap_or_default());
        self.mem.insert(id.to_owned(), text.clone());
        let quotes = self.quotes(storage, id);
        self.put(storage, plain, id, &text, &quotes)
    }

    /// `text` goes after the draft of chat `id`, which is not open. True when `storage` changed.
    pub fn append(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, id: &str, text: &str) -> bool {
        let next = match self.peek(storage, id).filter(|t| !t.is_empty()) {
            Some(draft) => format!("{draft}\n\n{text}"),
            None => text.to_owned(),
        };
        self.mem.insert(id.to_owned(), next.clone());
        let quotes = self.quotes(storage, id);
        self.put(storage, plain, id, &next, &quotes)
    }

    /// The backend took an input of chat `id`, which is not open: its text goes when the draft is
    /// still that text, and its quote items go. True when `storage` changed.
    pub fn taken(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, id: &str, text: &str, sent: &[QuoteItem]) -> bool {
        let mut quotes = self.quotes(storage, id);
        for q in sent {
            if let Some(i) = quotes.iter().position(|l| l == q) {
                quotes.remove(i);
            }
        }
        if self.peek(storage, id).is_some_and(|t| t == text) {
            self.mem.insert(id.to_owned(), String::new());
        }
        self.set_quotes(storage, plain, id, quotes)
    }

    /// A deleted chat has no draft (React `dropComposerDraft`). True when `storage` changed.
    pub fn drop_chat(&mut self, storage: &mut Storage, id: &str) -> bool {
        self.mem.remove(id);
        self.held.remove(id);
        self.posted.remove(id);
        self.quotes.insert(id.to_owned(), Vec::new());
        // The backend deletes the kept draft with the chat.
        if let Some(held) = &mut self.sealed {
            held.remove(id);
        }
        store(storage, id, "", &[], false)
    }

    /// The quote items of chat `id` (`peekComposerQuotes`): the memory copy, else the stored one.
    pub fn quotes(&self, storage: &Storage, id: &str) -> Vec<QuoteItem> {
        let key = quote_key(id);
        if let Some(q) = self.quotes.get(key) {
            return q.clone();
        }
        read(storage).get(key).and_then(|e| e.get("quotes")).and_then(Value::as_array).map_or_else(Vec::new, |a| {
            a.iter().filter_map(|q| normal_item(q["quote"].as_str()?, q["reply"].as_str().unwrap_or(""))).collect()
        })
    }

    /// Sets the quote items of chat `id` and stores them with its draft. True when `storage`
    /// changed.
    pub fn set_quotes(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, id: &str, quotes: Vec<QuoteItem>) -> bool {
        let key = quote_key(id).to_owned();
        self.quotes.insert(key.clone(), quotes.clone());
        let text = self.peek(storage, &key).unwrap_or_default();
        self.put(storage, plain, &key, &text, &quotes)
    }

    /// The user types in the reply of quote `index` of chat `id`. It goes to the file with the
    /// draft of that chat, after the same pause.
    pub fn set_reply(&mut self, storage: &Storage, id: &str, index: usize, reply: &str, now_ms: u64) {
        let mut quotes = self.quotes(storage, id);
        match quotes.get_mut(index) {
            Some(q) if q.reply != reply => q.reply = reply.to_owned(),
            _ => return,
        }
        self.quotes.insert(quote_key(id).to_owned(), quotes);
        if self.active.as_deref() == Some(id) {
            self.waiting = Some((self.peek(storage, id).unwrap_or_default(), now_ms));
        }
    }

    /// `addComposerQuote`: a quote with its reply after the other items. A blank quote, and an
    /// item with the same quote and the same reply, do nothing. True when the items changed.
    pub fn add_quote(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, id: &str, quote: &str, reply: &str) -> bool {
        let Some(item) = normal_item(quote, reply) else { return false };
        let mut quotes = self.quotes(storage, id);
        if quotes.iter().any(|q| q.quote == item.quote && q.reply.trim() == item.reply.trim()) {
            return false;
        }
        quotes.push(item);
        self.set_quotes(storage, plain, id, quotes);
        true
    }

    /// Writes the draft that waits for its pause (React `pagehide`). True when `storage` changed.
    pub fn flush(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool) -> bool {
        match (self.waiting.take(), self.active.clone()) {
            (Some((text, _)), Some(id)) => {
                let quotes = self.quotes(storage, &id);
                self.put(storage, plain, &id, &text, &quotes)
            }
            _ => false,
        }
    }

    /// Writes the draft of the open chat with these quote items (an open edit has others in the
    /// composer). True when `storage` changed.
    pub fn flush_with(&mut self, storage: &mut Storage, plain: &dyn Fn(&str) -> bool, text: &str, quotes: &[QuoteItem]) -> bool {
        self.waiting = None;
        self.active.clone().is_some_and(|id| self.put(storage, plain, &id, text, quotes))
    }
}

/// The length of `text` as React counts it (`String.length`).
fn length(text: &str) -> usize {
    text.encode_utf16().count()
}

/// The length of a draft.
fn size(text: &str, quotes: &[QuoteItem]) -> usize {
    quotes.iter().fold(length(text), |n, q| n + length(&q.quote) + length(&q.reply))
}

/// Can the plain file take this draft? Not a long one, and not one with a key in it.
fn storable(text: &str, quotes: &[QuoteItem]) -> bool {
    size(text, quotes) <= MAX_STORED_CHARS && !has_secret_shape(text) && !quotes.iter().any(|q| has_secret_shape(&q.quote) || has_secret_shape(&q.reply))
}

fn read(storage: &Storage) -> Map<String, Value> {
    let Some(Value::Object(m)) = storage.get(STORE_KEY).and_then(|t| serde_json::from_str(t).ok()) else { return Map::new() };
    m.into_iter().filter(|(_, e)| e.get("text").is_some_and(Value::is_string) && e.get("at").is_some_and(Value::is_number)).collect()
}

/// The quote key of chat `id` (`quoteKey`).
fn quote_key(id: &str) -> &str {
    if id.is_empty() { "_draft" } else { id }
}

/// React `store`: puts the draft of `id` in the file, or takes it out. An empty draft with no
/// quote, a long one, one with a key in it, and a draft of a chat that is not `plain` have no
/// entry. True when the storage changed.
fn store(storage: &mut Storage, id: &str, text: &str, quotes: &[QuoteItem], plain: bool) -> bool {
    let mut drafts = read(storage);
    let held = drafts.get(id).cloned();
    let keep = plain && (!text.trim().is_empty() || !quotes.is_empty()) && storable(text, quotes);
    if !keep && held.is_none() {
        return false;
    }
    if keep {
        let quotes: Vec<Value> = quotes.iter().map(|q| json!({"quote": q.quote, "reply": q.reply})).collect();
        let at = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_millis() as u64);
        drafts.insert(id.to_owned(), json!({ "text": text, "at": at, "quotes": quotes }));
    } else {
        drafts.remove(id);
    }
    let mut newest: Vec<(String, Value)> = drafts.into_iter().collect();
    newest.sort_by(|a, b| at_of(&b.1).total_cmp(&at_of(&a.1)));
    newest.truncate(MAX_STORED_DRAFTS);
    if newest.is_empty() {
        storage.remove(STORE_KEY);
    } else {
        storage.insert(STORE_KEY.to_owned(), Value::Object(newest.into_iter().collect()).to_string());
    }
    true
}

fn at_of(v: &Value) -> f64 {
    v.get("at").and_then(Value::as_f64).unwrap_or(0.0)
}

/// React `hasSecretShape` (`lib/secretShape.ts`, `KEY_TOKEN`): the text holds a token-like key.
/// A form needs a boundary before it, a digit in its value and a minimum length, so words such as
/// "task-scheduler" or "bearer token" do not match. Case is ignored, as the React `i` flag does.
pub fn has_secret_shape(text: &str) -> bool {
    let low = text.to_ascii_lowercase();
    let b = low.as_bytes();
    let alnum = |c: u8| c.is_ascii_alphanumeric();
    let boundary = |at: usize| at == 0 || !alnum(b[at - 1]);
    // The run of bytes from `at` that `ok` takes.
    let run = |at: usize, ok: &dyn Fn(u8) -> bool| b[at..].iter().take_while(|&&c| ok(c)).count();
    let digit_in = |at: usize, len: usize| b[at..at + len].iter().any(u8::is_ascii_digit);
    let starts = |pat: &str| low.match_indices(pat).map(|(i, _)| i).collect::<Vec<_>>();
    let word = |c: u8| alnum(c) || c == b'_' || c == b'-';
    // sk-<16+ of [a-z0-9_-] with a digit>
    for i in starts("sk-") {
        let n = run(i + 3, &word);
        if boundary(i) && n >= 16 && digit_in(i + 3, n) {
            return true;
        }
    }
    // AIza<30+>, ghp_<20+>, github_pat_<20+>
    let fixed: [(&str, usize, &dyn Fn(u8) -> bool); 3] = [("aiza", 30, &word), ("ghp_", 20, &alnum), ("github_pat_", 20, &|c| alnum(c) || c == b'_')];
    for (pat, min, ok) in fixed {
        if starts(pat).into_iter().any(|i| boundary(i) && run(i + pat.len(), ok) >= min) {
            return true;
        }
    }
    // xox<letter>-<16+ with a digit> (each Slack token form)
    let slack = |c: u8| word(c) || matches!(c, b'%' | b'+' | b'/' | b'=');
    for i in starts("xox") {
        if boundary(i) && b.get(i + 3).is_some_and(u8::is_ascii_lowercase) && b.get(i + 4) == Some(&b'-') {
            let n = run(i + 5, &slack);
            if n >= 16 && digit_in(i + 5, n) {
                return true;
            }
        }
    }
    // eyJ<8+>.<8+>.<8+> (a JSON web token)
    for i in starts("eyj") {
        if !boundary(i) {
            continue;
        }
        let mut at = i + 3;
        let mut parts = 0;
        loop {
            let n = run(at, &word);
            if n < 8 {
                break;
            }
            parts += 1;
            at += n;
            if parts == 3 || b.get(at) != Some(&b'.') {
                break;
            }
            at += 1;
        }
        if parts == 3 {
            return true;
        }
    }
    // bearer <20+ of [a-z0-9._-+=/] with a digit>
    let token = |c: u8| alnum(c) || b"._-+=/".contains(&c);
    for i in starts("bearer") {
        let at = low.len() - low[i + 6..].trim_start_matches(is_space).len();
        if at == i + 6 {
            continue;
        }
        let n = run(at, &token);
        if n >= 20 && digit_in(at, n) {
            return true;
        }
    }
    // api_key / api-key / apikey / x-harness-token / authorization, then : or =, then a value of
    // 16+ with a digit.
    let names = ["api_key", "api-key", "apikey", "x-harness-token", "authorization"];
    for name in names {
        for i in starts(name) {
            let Some(value) = low[i + name.len()..].trim_start_matches(is_space).strip_prefix([':', '=']) else { continue };
            let value = value.trim_start_matches(is_space);
            let value = value.strip_prefix(['"', '\'']).unwrap_or(value);
            let value = value.split(|c: char| is_space(c) || c == '"' || c == '\'').next().unwrap_or_default();
            if length(value) >= 16 && value.bytes().any(|c| c.is_ascii_digit()) {
                return true;
            }
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn secret_shapes_follow_react() {
        // The cases of React `composerDraftStore.test.ts`, then one of each other form.
        assert!(has_secret_shape("use sk-ant-api03-AAAAAAAAAAAAAAAA for it"));
        assert!(has_secret_shape("OPENROUTER key sk-or-v1-0123456789abcdef"));
        assert!(has_secret_shape("use sk-ant-api03-AAAA1111BBBB2222"));
        assert!(!has_secret_shape(
            "pip install flask-sqlalchemy, add a task-scheduler, ask-anything about task-12345678, \
             risk-assessment, the bearer token expires, Authorization: required, api_key = os.environ"
        ));
        assert!(has_secret_shape("my key is sk-abc123def456ghi789jkl"));
        assert!(has_secret_shape("AIza0123456789abcdefghijklmnopqrstuv"));
        assert!(has_secret_shape("ghp_0123456789abcdefghijABCD"));
        assert!(has_secret_shape("github_pat_11ABCDEFG0123456789_abc"));
        assert!(has_secret_shape("eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeK"));
        assert!(has_secret_shape("Authorization: Bearer abc123def456ghi789jkl0"));
        assert!(has_secret_shape("api_key = \"12345678abcdefgh\""));
        assert!(has_secret_shape("X-Harness-Token: 0123456789abcdefg"));
        // Split, so that no scanner takes the test text for a live token.
        assert!(has_secret_shape(concat!("token xox", "b-0123456789ab-abcdefgh")));
        assert!(has_secret_shape(concat!("xoxe.xox", "p-1-Mi0yLTAtabcdefghij")));
        assert!(!has_secret_shape("xoxo-hugs-and-kisses-to-all"));
        // Ordinary words do not match.
        assert!(!has_secret_shape("look at the task-scheduler and risk-assessment-document"));
        assert!(!has_secret_shape("send the bearer token in the header"));
        assert!(!has_secret_shape("the api key field is empty"));
        assert!(!has_secret_shape("disk-abcdefghijklmnop12345"));
        assert!(!has_secret_shape("sk-abcdefghijklmnopqrstuv"));
    }

    #[test]
    fn a_limit_counts_characters_as_react_does() {
        // 120,000 bytes and 40,000 characters, then one character over the limit.
        assert!(storable(&"\u{65e5}".repeat(40_000), &[]));
        assert!(!storable(&"\u{65e5}".repeat(MAX_STORED_CHARS + 1), &[]));
        // A value of 9 characters is no key.
        assert!(!has_secret_shape("api_key=1\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}"));
        // `\s` takes a no-break space.
        assert!(has_secret_shape("api_key:\u{a0}'12345678abcdefgh'"));
        assert!(has_secret_shape("bearer\u{a0}abc123def456ghi789jkl0"));
        // It takes U+FEFF too, and not U+0085.
        assert!(has_secret_shape("bearer\u{feff}abc123def456ghi789jkl0"));
        assert!(has_secret_shape("api_key\u{feff}=\u{feff}12345678\u{85}abcdefgh"));
    }

    fn plain(_: &str) -> bool {
        true
    }

    #[test]
    fn a_switch_keeps_each_draft() {
        let mut d = Drafts::default();
        let mut st = Storage::new();
        assert_eq!(d.follow(&mut st, &plain, Some("a"), "").0, None);
        assert!(!d.tick(&mut st, &plain, "hello", 0));
        assert_eq!(d.follow(&mut st, &plain, Some("b"), "hello").0.as_deref(), Some(""));
        assert_eq!(d.follow(&mut st, &plain, Some("a"), "").0.as_deref(), Some("hello"));
        // The draft of `a` went to the file on the switch.
        assert_eq!(read(&st)["a"]["text"], "hello");
    }

    #[test]
    fn a_failed_send_goes_before_the_newer_draft() {
        let (mut d, mut st) = (Drafts::default(), Storage::new());
        store(&mut st, "a", "newer", &[], true);
        assert!(d.put_back(&mut st, &plain, "a", "sent"));
        assert_eq!(read(&st)["a"]["text"], "sent\n\nnewer");
    }

    #[test]
    fn a_draft_goes_to_the_file_after_its_pause() {
        let mut d = Drafts::default();
        let mut st = Storage::new();
        d.follow(&mut st, &plain, Some("a"), "");
        assert!(!d.tick(&mut st, &plain, "hi", 1000));
        assert!(!d.tick(&mut st, &plain, "hi", 1200));
        assert!(d.tick(&mut st, &plain, "hi", 1300));
        assert_eq!(read(&st)["a"]["text"], "hi");
        // A send clears the text: the entry goes.
        d.tick(&mut st, &plain, "", 2000);
        assert!(d.tick(&mut st, &plain, "", 2300));
        assert!(!st.contains_key(STORE_KEY));
    }

    #[test]
    fn one_timer_at_a_time() {
        let mut d = Drafts::default();
        let mut st = Storage::new();
        d.follow(&mut st, &plain, Some("a"), "");
        assert_eq!(d.wake_in(0), None);
        d.tick(&mut st, &plain, "h", 1000);
        assert_eq!(d.wake_in(1000), Some(300));
        d.tick(&mut st, &plain, "hi", 1100);
        assert_eq!(d.wake_in(1100), None);
        // The first timer fires at 1300: the text that changed at 1100 gets a new one.
        assert!(!d.tick(&mut st, &plain, "hi", 1300));
        assert_eq!(d.wake_in(1300), Some(100));
        assert!(d.tick(&mut st, &plain, "hi", 1400));
        assert_eq!(d.wake_in(1400), None);
    }

    #[test]
    fn a_restart_shows_the_stored_draft() {
        let mut st = Storage::new();
        store(&mut st, "a", "later", &[], true);
        let mut d = Drafts::default();
        assert_eq!(d.follow(&mut st, &plain, Some("a"), "").0.as_deref(), Some("later"));
        // A text typed before the first chat opens stays (a send that waits for its session).
        let mut d = Drafts::default();
        assert_eq!(d.follow(&mut st, &plain, Some("a"), "typed").0, None);
    }

    #[test]
    fn a_key_or_an_encrypted_chat_stays_in_memory() {
        let mut st = Storage::new();
        assert!(!store(&mut st, "a", "use sk-abc123def456ghi789jkl", &[], true));
        assert!(!store(&mut st, "b", "plain words", &[], false));
        assert!(!st.contains_key(STORE_KEY));
        store(&mut st, "c", "plain words", &[], true);
        // The same chat with a key now: its entry goes.
        assert!(store(&mut st, "c", "now sk-abc123def456ghi789jkl", &[], true));
        assert!(!st.contains_key(STORE_KEY));
    }

    /// React `composerDraftStore.test.ts`: the draft of an encrypted chat goes to the backend, and
    /// only when it changed.
    #[test]
    fn a_draft_of_an_encrypted_chat_goes_to_the_backend() {
        let (mut d, mut st) = (Drafts::default(), Storage::default());
        let (plain, sealed) = (|_: &str| false, |id: &str| id != "p");
        d.follow(&mut st, &plain, Some("s"), "");
        assert_eq!(d.sealed_changes(&sealed, None), vec![], "nothing goes before the kept drafts came");
        let kept = json!({"s": {"text": "kept words", "quotes": [{"quote": "q", "reply": "r"}]}, "t": {"text": "old"}});
        assert_eq!(d.take_sealed(kept.as_object().unwrap(), ""), Some("kept words".into()));
        assert_eq!(d.quotes(&st, "s").len(), 1);
        assert_eq!(d.sealed_changes(&sealed, None), vec![]);
        d.tick(&mut st, &plain, "new words", 1000);
        assert_eq!(d.sealed_changes(&sealed, None), vec![], "the draft waits for its pause");
        d.tick(&mut st, &plain, "new words", 1300);
        assert_eq!(d.sealed_changes(&sealed, None), vec![("s".into(), json!({"text": "new words", "quotes": [{"quote": "q", "reply": "r"}]}))]);
        assert_eq!(d.sealed_changes(&sealed, None), vec![]);
        assert_eq!(d.follow(&mut st, &plain, Some("t"), "new words").0, Some("old".into()));
        d.follow(&mut st, &plain, Some("p"), "");
        assert_eq!(d.sealed_changes(&sealed, None), vec![("t".into(), Value::Null)]);
        // At a quit, each draft that went out in this run goes again.
        d.post_sealed_again();
        let again: Vec<String> = d.sealed_changes(&sealed, None).into_iter().map(|(id, _)| id).collect();
        assert_eq!(again, ["s", "t"]);
        assert!(st.get(STORE_KEY).is_none(), "no plain copy");
    }

    #[test]
    fn words_typed_before_the_kept_drafts_came_stay() {
        let (mut d, mut st) = (Drafts::default(), Storage::default());
        d.follow(&mut st, &|_| false, Some("s"), "");
        assert_eq!(d.take_sealed(json!({"s": {"text": "old"}}).as_object().unwrap(), "typed first"), None);
        d.tick(&mut st, &|_| false, "typed first", 0);
        d.tick(&mut st, &|_| false, "typed first", 400);
        assert_eq!(d.sealed_changes(&|_| true, None), vec![("s".into(), json!({"text": "typed first", "quotes": []}))]);
    }

    #[test]
    fn words_of_a_new_chat_that_the_user_left_go_to_its_session() {
        use marionette_ui::{Action, ShellHost};
        use rune::TextEdit;
        let mut h = crate::host::Host::new();
        h.open("b");
        h.edit = TextEdit::new("draft of b");
        h.sync_drafts();
        h.open("a");
        h.act(Action::NewSession);
        h.edit = TextEdit::new("new words");
        h.sync_drafts();
        h.open("b");
        assert_eq!(h.edit.text, "draft of b");
        crate::on_created(&mut h, &json!({"id": "n"}));
        h.sync_drafts();
        assert_eq!((h.shell.active.as_deref(), h.edit.text.as_str()), (Some("b"), "draft of b"));
        assert_eq!(h.drafts.peek(&h.storage, "n").as_deref(), Some("new words"));
        // No session comes: the words go after the draft of the chat from before.
        h.shell.creating = None;
        h.act(Action::NewSession);
        h.edit = TextEdit::new("more words");
        h.open("a");
        h.new_chat_failed();
        assert_eq!(h.drafts.peek(&h.storage, "b").as_deref(), Some("draft of b\n\nmore words"));
    }

    #[test]
    fn a_deleted_chat_loses_its_draft() {
        let mut d = Drafts::default();
        let mut st = Storage::new();
        store(&mut st, "a", "words", &[], true);
        assert!(d.drop_chat(&mut st, "a"));
        assert!(!st.contains_key(STORE_KEY));
        assert_eq!(d.peek(&st, "a"), None);
    }

    #[test]
    fn only_the_newest_hundred_stay() {
        let mut st = Storage::new();
        for n in 0..105 {
            store(&mut st, &format!("s{n}"), "x", &[], true);
        }
        assert_eq!(read(&st).len(), MAX_STORED_DRAFTS);
    }

    #[test]
    fn quotes_stay_with_the_draft_and_a_restart_shows_them() {
        let mut st = Storage::new();
        let mut d = Drafts::default();
        assert!(d.add_quote(&mut st, &plain, "a", " a quote ", "my reply"));
        // The same quote and reply again do nothing, and a blank quote does nothing.
        assert!(!d.add_quote(&mut st, &plain, "a", "a quote", "my reply "));
        assert!(!d.add_quote(&mut st, &plain, "a", "  ", "x"));
        let restarted = Drafts::default();
        assert_eq!(restarted.quotes(&st, "a"), vec![QuoteItem { quote: "a quote".into(), reply: "my reply".into() }]);
        // A reply that the user types goes to the file after the pause.
        d.follow(&mut st, &plain, Some("a"), "");
        d.tick(&mut st, &plain, "", 0);
        d.set_reply(&st, "a", 0, "longer", 1000);
        assert!(!d.tick(&mut st, &plain, "", 1200));
        assert!(d.tick(&mut st, &plain, "", 1300));
        assert_eq!(Drafts::default().quotes(&st, "a")[0].reply, "longer");
        // A quote with a key in it stays in memory.
        let mut st = Storage::new();
        d.add_quote(&mut st, &plain, "b", "sk-abc123def456ghi789jkl", "");
        assert!(read(&st).get("b").is_none());
    }
}
