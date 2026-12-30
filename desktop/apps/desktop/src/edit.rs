//! The host side of "Edit message" and of a send with no session (React `Conversation.tsx`:
//! `handleEditMessage`, `handleRevertEdit`, `handleCancelEdit`, `send()` with a pilot pick that
//! waits for a session, and the effect that sends the draft after the pilot bind).
//!
//! The two state machines are `mn_composer::edit_flow` and `mn_composer::pending_send`. This
//! module feeds them the clicks and the replies, and carries out their effects: the posts, the
//! transcript cut, the restore load and the draft changes.

use std::collections::HashMap;

use marionette_wire::quoted::{QuoteItem, sent_composer_content, without_layout_marks};

use marionette_ui::{Action, ShellHost};
use mn_composer::edit_flow::{self, EditState, Effect, Event, Target};
use mn_composer::pending_send::{self, PendingSend};
use rune::machine::Seq;
use rune::{TextEdit, Tx};
use serde_json::{Value, json};

use crate::host::Host;

/// The state of both machines, and what their effects need.
#[derive(Default)]
pub struct Edits {
    pub state: EditState,
    seq: Seq,
    /// The unsent draft before the edit (`preEditDraftRef`).
    pre_edit: Option<PreEdit>,
    /// The literal text of the message that the open edit loads: it names the quote items.
    literal: String,
    pub pending: PendingSend,
    /// The end of a pilot bind (session, worked), until `follow_pending_send` feeds it.
    bound: Option<(String, bool)>,
    /// The display rows of the user prompts of each loaded session: the row index and the
    /// persisted id (`id` or `input_id`). Steers are not prompts (`_display_user_rows`).
    users: HashMap<String, Vec<(usize, Option<String>)>>,
    /// The model text of each prompt that shows its literal text, by message id.
    model_texts: HashMap<String, String>,
    /// The display rows of the restore reply, for `Effect::LoadRestored`.
    restored: Option<Vec<Value>>,
    /// The end notes and local rows that the last edit took (`cut_terminals`).
    cut: Vec<(Option<usize>, Value)>,
}

/// The unsent draft that Edit replaced (`PreEditDraft`): the composer text, its quote items, and
/// the quotes of the items that the edit loaded from the old message. Items have no id here, so
/// an item is its quote.
#[derive(Default)]
struct PreEdit {
    text: String,
    quotes: Vec<QuoteItem>,
    loaded: Vec<String>,
}

impl PreEdit {
    /// The items of the composer that the user made in the edit (`madeInEdit`).
    fn made_in_edit(&self, current: &[QuoteItem]) -> Vec<QuoteItem> {
        current.iter().filter(|c| !self.loaded.contains(&c.quote) && !self.quotes.iter().any(|q| q.quote == c.quote)).cloned().collect()
    }
}

/// The display row index of a user message id (`marionette_wire::user_id`).
fn row_of(id: &str) -> Option<usize> {
    id.strip_suffix("_u")?.rsplit('_').next()?.parse().ok()
}

impl Edits {
    /// Has the last read of `session` stored prompts?
    pub fn has_users(&self, session: &str) -> bool {
        self.users.get(session).is_some_and(|u| !u.is_empty())
    }
}

impl Host {
    /// Records the user prompts of `display` (`Host::load`).
    pub fn note_user_rows(&mut self, id: &str, display: &[Value]) {
        let rows = display
            .iter()
            .enumerate()
            .filter(|(_, r)| r["type"] == "message" && r["role"] == "user" && r["steer"] != true)
            .map(|(i, r)| (i, [&r["id"], &r["input_id"]].into_iter().find_map(|v| v.as_str().map(str::trim).filter(|s| !s.is_empty()).map(str::to_owned))))
            .collect();
        self.edits.users.insert(id.to_owned(), rows);
        for (i, r) in display.iter().enumerate().filter(|(_, r)| r["type"] == "message" && r["role"] == "user") {
            let mid = marionette_wire::user_id(id, i);
            // A live row can still show the literal text after the read.
            let text = r["text"].as_str().filter(|t| !t.trim().is_empty());
            if let Some(text) = text.filter(|_| r["literal"].is_string() || self.edits.model_texts.contains_key(&mid)) {
                self.edits.model_texts.insert(mid, text.to_owned());
            }
        }
    }

    /// The model text of prompt `mid`, which shows `shown`. The row can have the id of a prompt
    /// that an edit took away.
    pub fn note_model_text(&mut self, mid: &str, shown: &str, model: &str) {
        if shown == model {
            self.edits.model_texts.remove(mid);
        } else {
            self.edits.model_texts.insert(mid.to_owned(), without_layout_marks(model));
        }
    }

    #[cfg(feature = "timeline")]
    pub fn model_text(&self, mid: &str) -> Option<String> {
        self.edits.model_texts.get(mid).cloned()
    }

    /// "Edit message" on prompt `id` of `session` (`handleEditMessage`).
    pub fn edit_message(&mut self, session: &str, id: &str, body: &str, tx: &mut Tx) {
        if self.shell.active.as_deref() != Some(session) {
            return;
        }
        // The backend does not have a local row (a typed slash command).
        let Some(row) = row_of(id) else { return };
        // The replies name no chat: an edit of another chat that still runs would take this one.
        if self.edits.state.busy() || [edit_flow::INTERRUPT_PATH, edit_flow::REWIND_PATH, edit_flow::RESTORE_PATH].iter().any(|p| self.shell.is_posting(p)) {
            return;
        }
        let users = self.edits.users.get(session).map(Vec::as_slice).unwrap_or_default();
        // `userOrdinalBeforeIndex`: the prompts above the clicked one.
        let user_ordinal = users.iter().filter(|(i, _)| *i < row).count();
        let message_id = users.iter().find(|(i, _)| *i == row).and_then(|(_, p)| p.clone());
        let index = self.talks.borrow().get(session).and_then(|t| t.messages.iter().position(|m| m.id() == id)).unwrap_or(0);
        // `body` is the literal text. A terminal mention in it is only a label: the typed text of
        // the edit comes from the rewind reply, which has the model text.
        let model = without_layout_marks(body);
        self.edits.literal = body.to_owned();
        let target = Target { index, user_ordinal, text: model, message_id };
        let composer_busy = self.busy(session);
        self.edit_step(Event::Edit { target, composer_busy }, tx);
    }

    /// One event of the edit flow, then its effects.
    pub fn edit_step(&mut self, event: Event, tx: &mut Tx) {
        let effects = edit_flow::step(&mut self.edits.seq, &mut self.edits.state, event);
        for effect in effects {
            self.edit_effect(effect, tx);
        }
        // A dismissed edit has no way back to the draft.
        if !self.edit_open() {
            self.edits.pre_edit = None;
        }
        // A headless run without `--async` posts at once: take the reply now.
        self.follow_edit(tx);
    }

    fn edit_open(&self) -> bool {
        let s = &self.edits.state;
        s.busy() || s.can_revert() || s.editing_index().is_some()
    }

    /// The draft of the open chat: the composer text, after the unsent draft that an open edit
    /// put aside.
    pub(crate) fn draft_text(&self) -> String {
        match &self.edits.pre_edit {
            Some(held) if !held.text.trim().is_empty() => crate::sends::joined(&held.text, &self.edit.text),
            _ => self.edit.text.clone(),
        }
    }

    /// The quote items of that draft, when an open edit put some aside.
    pub(crate) fn draft_quotes(&self) -> Option<Vec<QuoteItem>> {
        let mut quotes = self.edits.pre_edit.as_ref()?.quotes.clone();
        for q in self.composer_quotes() {
            if !quotes.contains(&q) {
                quotes.push(q);
            }
        }
        Some(quotes)
    }

    /// The draft that an open edit put aside, for a store that does not take the text of the edit.
    pub(crate) fn hold_pre_edit(&mut self) {
        if let (Some(id), Some(held)) = (&self.shell.active, &self.edits.pre_edit) {
            self.drafts.hold(id, &held.text, &held.quotes);
        }
    }

    /// The chat goes off the screen: the draft that an open edit put aside is in the composer
    /// again, so it stays with the chat.
    pub(crate) fn keep_pre_edit(&mut self) {
        let Some(quotes) = self.draft_quotes() else { return };
        self.hold_pre_edit();
        self.set_open_quote(None);
        self.save_quotes(quotes);
        let text = self.draft_text();
        self.set_draft(&text);
        self.edits.pre_edit = None;
    }

    fn edit_effect(&mut self, effect: Effect, _tx: &mut Tx) {
        let Some(session) = self.shell.active.clone() else { return };
        match effect {
            // The turn ends on the screen now (`stopLocal`): its stream can stay open after the
            // backend stopped. No queued prompt starts under the rewind (`userStoppedRef`).
            Effect::Interrupt(_) => {
                self.input_stopped(&session);
                if self.busy(&session) {
                    self.end_local(&session);
                    self.send_ended(&session);
                }
                self.act(Action::Post { path: edit_flow::INTERRUPT_PATH.into(), body: json!({}) });
            }
            Effect::Rewind { user_ordinal, text, input_id, .. } => {
                let body = edit_flow::rewind_body(user_ordinal, &text, input_id.as_deref());
                self.act(Action::Post { path: edit_flow::REWIND_PATH.into(), body });
            }
            Effect::Truncate(index) => {
                self.edits.cut.clear();
                // `setItems(prev.slice(0, idx))`. React reads no transcript after the rewind. The
                // backend display now ends before the edited prompt, so the next prompt takes
                // that row: the ids of the next turn and of the reload after it agree.
                let mut row = None;
                if let Some(t) = self.talks.borrow_mut().get_mut(&session)
                    && index < t.messages.len()
                {
                    row = row_of(t.messages[index].id());
                    t.messages.truncate(index);
                    t.bump_structural_rev();
                }
                if let Some(row) = row {
                    self.rows.insert(session.clone(), row);
                    if let Some(users) = self.edits.users.get_mut(&session) {
                        users.retain(|(i, _)| *i < row);
                    }
                    self.cut_terminals(&session);
                }
            }
            // `stashPreEditDraft`: while an edit is open the composer holds the old message, so the
            // first stashed text stays, and the items made in that edit join the stash.
            Effect::StashDraft { edit_open } => {
                self.set_open_quote(None);
                let current = self.composer_quotes();
                match self.edits.pre_edit.as_mut() {
                    Some(held) if edit_open => {
                        let made = held.made_in_edit(&current);
                        held.quotes.extend(made);
                        held.loaded.clear();
                    }
                    _ => self.edits.pre_edit = Some(PreEdit { text: self.edit.text.clone(), quotes: current, loaded: Vec::new() }),
                }
            }
            // The items of the old message come back into the composer with their replies.
            Effect::SetDraft(prefill) => {
                let sent = sent_composer_content(&std::mem::take(&mut self.edits.literal), &prefill);
                let items = sent.as_ref().map(|s| s.items.clone()).unwrap_or_default();
                if let Some(held) = self.edits.pre_edit.as_mut() {
                    held.loaded = items.iter().map(|q| q.quote.clone()).collect();
                }
                self.save_quotes(items);
                self.set_draft(sent.as_ref().map_or(prefill.as_str(), |s| s.text.as_str()));
            }
            // `restorePreEditDraft`: the unsent text and its items come back. The items of the old
            // message go away.
            Effect::RestoreDraft => {
                self.set_open_quote(None);
                let held = self.edits.pre_edit.take().unwrap_or_default();
                let mut quotes = held.quotes.clone();
                quotes.extend(held.made_in_edit(&self.composer_quotes()));
                self.save_quotes(quotes);
                self.set_draft(&held.text);
            }
            Effect::DropDraft => self.edits.pre_edit = None,
            Effect::Restore(_) => self.act(Action::Post { path: edit_flow::RESTORE_PATH.into(), body: json!({}) }),
            Effect::LoadRestored => {
                let display = self.edits.restored.take().unwrap_or_default();
                let cut = std::mem::take(&mut self.edits.cut);
                self.terminals.entry(session.clone()).or_default().extend(cut);
                self.talks.borrow_mut().remove(&session);
                self.load(&session, &display);
            }
            Effect::WorkspaceMutated => {
                self.shell.mutated(None);
                self.panel_fetched.clear();
            }
            Effect::FocusComposer => {
                self.edit.focused = true;
                self.act(Action::Local(marionette_ui::shell::FOCUS_COMPOSER.into(), json!(true)));
            }
        }
    }

    /// Takes the end notes and the local rows of the turns that the edit removed. The next turn
    /// has the number of the edited one, so a kept note would show under its answer. The cancel
    /// of the edit puts them back.
    fn cut_terminals(&mut self, session: &str) {
        let left = self.edits.users.get(session).map_or(0, Vec::len);
        if let Some(list) = self.terminals.get_mut(session) {
            self.edits.cut = list.extract_if(.., |(turn, _)| turn.is_none_or(|t| t >= left)).collect();
        }
    }

    /// Puts `text` in the composer, the caret at its end (`setInput`).
    fn set_draft(&mut self, text: &str) {
        let focused = self.edit.focused;
        self.edit = TextEdit::new(text);
        self.edit.focused = focused;
    }

    /// The reply of the post that the edit flow waits for. True when it changed the state.
    pub fn follow_edit(&mut self, tx: &mut Tx) -> bool {
        let (path, attempt) = match &self.edits.state {
            EditState::Stopping { attempt, .. } => (edit_flow::INTERRUPT_PATH, *attempt),
            EditState::Rewinding { attempt, .. } => (edit_flow::REWIND_PATH, *attempt),
            EditState::Reverting { attempt, .. } => (edit_flow::RESTORE_PATH, *attempt),
            _ => return false,
        };
        if self.shell.is_posting(path) {
            return false;
        }
        let Some(res) = self.shell.posted(path).cloned() else { return false };
        self.shell.posts.remove(path);
        let event = match &self.edits.state {
            EditState::Stopping { .. } => Event::Interrupted { attempt, ok: res.as_ref().is_ok_and(|v| v["ok"] == true) },
            EditState::Rewinding { .. } => Event::Rewound { attempt, reply: res.map(|v| edit_flow::parse_rewind(&v)) },
            _ => {
                if let Ok(v) = &res {
                    self.edits.restored = v["display"].as_array().cloned();
                }
                Event::Restored { attempt, reply: res.map(|v| edit_flow::parse_restore(&v)) }
            }
        };
        // The edit ended the turn on the screen: when it goes no further, the chat shows what the
        // backend has.
        if let Some(id) = self.shell.active.clone().filter(|id| self.user_stopped(id)) {
            match &event {
                Event::Interrupted { ok: false, .. } => self.stop_failed(&id),
                Event::Interrupted { .. } => _ = self.live.stop_chip.remove(&id),
                Event::Rewound { reply, .. } if !reply.as_ref().is_ok_and(|r| r.ok) => {
                    self.rebuild_next(&id);
                    let _ = self.cmds.send(crate::net::Cmd::Reload(id));
                }
                _ => {}
            }
        }
        self.edit_step(event, tx);
        true
    }

    /// The active session changed (`Host::open`). An open edit of the old session ends. A notice
    /// alone stays (the notice of a send that waits for its session).
    pub fn edit_session_changed(&mut self, active: Option<&str>) {
        if self.edit_open() {
            let effects = edit_flow::step(&mut self.edits.seq, &mut self.edits.state, Event::SessionChanged);
            for effect in effects {
                if effect == Effect::DropDraft {
                    self.edits.pre_edit = None;
                }
            }
        }
        self.pending_step(pending_send::Event::Active(active.map(str::to_owned)), None);
    }

    /// The send gate of `composer_send` (React `send()`, `executeSendGate`). True when the send
    /// stops here.
    pub fn send_gate(&mut self, tx: &mut Tx) -> bool {
        // `if (editBusy) return`.
        if self.edits.state.busy() {
            return true;
        }
        let Some(active) = self.shell.active.clone() else {
            // A pilot pick that waits for a session (`awaiting_session`): keep the draft, ask
            // for a session, and send after its pilot bind.
            let picked = self.shell.local(mn_composer::PENDING_MODEL).and_then(Value::as_str).is_some_and(|m| !m.trim().is_empty());
            if picked {
                let draft = self.edit.text.clone();
                self.pending_step(pending_send::Event::Send { draft }, Some(tx));
            } else if let Some(new) = &mut self.new_chat {
                // The session of this new chat is not here yet: the text goes out when it is.
                new.send = Some(self.edit.text.clone()).filter(|t| !t.trim().is_empty());
            }
            return true;
        };
        // `pilotSetupBlocksDispatch`: the pilot bind of this session runs.
        if let Some(b) = self.pilot_bind.as_ref().filter(|b| b.session == active) {
            let notice = format!("Setting {} for this session...", crate::host::pilot_name(&b.model));
            self.edit_step(Event::Notice(Some(notice)), tx);
            return true;
        }
        false
    }

    /// A send went out: all edit chrome clears (`executeSend`).
    pub fn edit_sent(&mut self, tx: &mut Tx) {
        self.edit_step(Event::Sent, tx);
    }

    /// The new session of a waiting send exists (`on_created`).
    pub fn pending_created(&mut self, session: &str) {
        self.pending_step(pending_send::Event::Created { session: session.to_owned() }, None);
    }

    /// The create of a waiting send failed.
    pub fn pending_create_failed(&mut self) {
        self.pending_step(pending_send::Event::CreateFailed, None);
    }

    /// The pilot bind of `session` ended (`follow_pilot_bind`). The send waits for the next poll,
    /// so the new session is open first.
    pub fn pilot_bound(&mut self, session: &str, ok: bool) {
        if self.edits.pending.waits() {
            self.edits.bound = Some((session.to_owned(), ok));
        }
    }

    /// Feeds the end of the pilot bind to the waiting send. True when it changed the state.
    pub fn follow_pending_send(&mut self, tx: &mut Tx) -> bool {
        // A new session with no pick to bind: the bind never starts, so the send drops.
        if let PendingSend::Binding { session, .. } = &self.edits.pending
            && self.edits.bound.is_none()
            && self.pilot_bind.as_ref().is_none_or(|b| &b.session != session)
        {
            self.edits.bound = Some((session.clone(), false));
        }
        let Some((session, ok)) = self.edits.bound.take() else { return false };
        let draft = self.edit.text.clone();
        self.pending_step(pending_send::Event::BindEnded { session, ok, draft }, Some(tx));
        true
    }

    fn pending_step(&mut self, event: pending_send::Event, mut tx: Option<&mut Tx>) {
        let effects = pending_send::step(&mut self.edits.pending, event);
        for effect in effects {
            match effect {
                pending_send::Effect::Notice(text) => self.notice_only(Some(text.to_owned())),
                pending_send::Effect::ClearNotice => self.notice_only(None),
                pending_send::Effect::CreateSession => self.act(Action::NewSession),
                pending_send::Effect::FillDraft(draft) => {
                    if self.edit.text.is_empty() {
                        self.set_draft(&draft);
                    }
                }
                pending_send::Effect::Send => {
                    if let Some(tx) = tx.as_deref_mut() {
                        crate::sv::composer::ComposerHost::composer_send(self, tx);
                    }
                }
            }
        }
    }

    /// `setEditNotice(text)` with no post to follow.
    fn notice_only(&mut self, notice: Option<String>) {
        let _ = edit_flow::step(&mut self.edits.seq, &mut self.edits.state, Event::Notice(notice));
    }
}

#[cfg(test)]
mod tests {
    /// An edit takes the end note and the local rows of the turns that it removes. The new turn
    /// takes the place of the old one, so a kept note would show under the new answer.
    #[test]
    fn an_edit_takes_the_end_note_of_its_turn() {
        use rune::Tx;
        use mn_composer::edit_flow::Effect;
        use serde_json::json;
        let row = |i: usize, role: &str, text: &str| json!({"type": "message", "role": role, "text": text, "ts": i});
        let note = |text: &str| json!({"type": "turn_terminal", "id": format!("live-{text}"), "state": "error", "text": text, "_local": true});
        let mut h = crate::host::Host::new();
        let tx = &mut Tx::default();
        h.shell.active = Some("a".into());
        let old = [row(1, "user", "q1"), row(2, "assistant", "a1"), row(3, "user", "q2")];
        h.terminals.insert("a".into(), vec![(Some(0), note("first")), (Some(1), note("bad key")), (None, note("not read yet"))]);
        h.load("a", &old);
        let shown = |h: &crate::host::Host| format!("{:?}", h.talks.borrow()["a"].messages);
        assert!(shown(&h).contains("bad key"));
        let index = h.talks.borrow()["a"].messages.iter().position(|m| super::row_of(m.id()) == Some(2)).unwrap();
        h.edit_effect(Effect::Truncate(index), tx);
        let new = [row(1, "user", "q1"), row(2, "assistant", "a1"), row(4, "user", "q2"), row(5, "assistant", "a2")];
        h.load("a", &new);
        assert!(!shown(&h).contains("bad key") && !shown(&h).contains("not read yet"), "{}", shown(&h));
        assert!(shown(&h).contains("first"), "the note of an earlier turn stays");
        // Cancel of the edit: the notes come back with their turns.
        h.edits.restored = Some(old.to_vec());
        h.edit_effect(Effect::LoadRestored, tx);
        assert!(shown(&h).contains("bad key"));
        // An edit that went out leaves nothing for the edit of another chat.
        h.edit_effect(Effect::Truncate(index), tx);
        h.shell.active = Some("b".into());
        h.load("b", &[row(1, "user", "other")]);
        h.edit_effect(Effect::Truncate(0), tx);
        h.edit_effect(Effect::LoadRestored, tx);
        assert!(!h.terminals.contains_key("b") || h.terminals["b"].is_empty());
    }

    use super::*;
    use marionette_wire::quoted::QuotedInput;

    /// Chat `a` with the prompts `q1` and `q2`, and chat `b`.
    fn host() -> Host {
        let mut h = Host::new();
        h.shell.sessions = ["a", "b"].iter().filter_map(|id| marionette_ui::SessionInfo::from_api(&json!({"id": id, "title": id}))).collect();
        h.shell.active = Some("a".into());
        h.sync_drafts();
        let row = |role: &str, text: &str| json!({"type": "message", "role": role, "text": text, "ts": 1});
        for id in ["a", "b"] {
            h.load(id, &[row("user", "q1"), row("assistant", "a1"), row("user", "q2")]);
        }
        h
    }

    fn press(h: &mut Host, chat: &str, body: &str) {
        h.edit_message(chat, &marionette_wire::user_id(chat, 2), body, &mut Tx::default());
    }

    fn rewound(h: &mut Host, prefill: &str) {
        h.shell.store_post(edit_flow::REWIND_PATH.into(), Ok(json!({"ok": true, "prefill": prefill})));
        h.follow_edit(&mut Tx::default());
    }

    /// The composer gets the model text of the backend, not the short label of the bubble.
    #[test]
    fn an_edit_with_a_quote_keeps_the_terminal_text() {
        let mut h = host();
        let input = |text: &str| QuotedInput { items: vec![QuoteItem { quote: "said".into(), reply: String::new() }], text: text.into() };
        press(&mut h, "a", &marionette_wire::quoted::compose_literal(&input("see @terminal:term")));
        rewound(&mut h, &marionette_wire::quoted::compose_message(&input("see the long output")));
        assert_eq!(h.edit.text, "see the long output");
        assert_eq!(h.composer_quotes().len(), 1);
    }

    /// Copy and Regenerate use the model text of a prompt that shows its literal text.
    #[cfg(feature = "timeline")]
    #[test]
    fn a_prompt_keeps_its_model_text() {
        let mut h = host();
        let mid = h.start_turn_with("a", "see the long output", Some("see @terminal:term"));
        assert_eq!(h.model_text(&mid).as_deref(), Some("see the long output"));
        let row = json!({"type": "message", "role": "user", "text": "stored output", "literal": "see @terminal:term", "ts": 1});
        h.load("b", &[row]);
        assert_eq!(h.model_text(&marionette_wire::user_id("b", 0)).as_deref(), Some("stored output"));
    }

    /// The backend stores no row for a typed slash command.
    #[test]
    fn a_local_row_has_no_edit() {
        let mut h = host();
        h.local_row("user", "/todo");
        let id = h.talks.borrow()["a"].messages.last().unwrap().id().to_owned();
        h.edit_message("a", &id, "/todo", &mut Tx::default());
        assert!(!h.edits.state.busy());
    }

    /// A switch and a quit in an open edit keep the text and the quotes from before it.
    #[test]
    fn an_open_edit_keeps_the_unsent_draft() {
        let mut h = host();
        h.edit = TextEdit::new("unsent");
        h.add_quote("mine", "");
        press(&mut h, "a", "q2");
        rewound(&mut h, "q2");
        assert_eq!(h.edit.text, "q2");
        h.sync_drafts();
        h.flush_drafts();
        let stored = h.storage[crate::drafts::STORE_KEY].clone();
        assert!(stored.contains("unsent\\n\\nq2") && stored.contains("mine"), "{stored}");
        assert_eq!(h.edit.text, "q2", "the edit goes on after the window closed");
        h.open("b");
        assert_eq!(h.edit.text, "");
        h.open("a");
        assert_eq!(h.edit.text, "unsent\n\nq2");
        assert_eq!(h.composer_quotes().len(), 1);
    }

    /// The file takes no key, and the text of the edit has one.
    #[test]
    fn an_edit_of_a_prompt_with_a_key_keeps_the_stored_draft() {
        let mut h = host();
        h.edit = TextEdit::new("unsent");
        press(&mut h, "a", "q2");
        rewound(&mut h, "use sk-ant-api03-AAAA1111BBBB2222");
        h.sync_drafts();
        let stored = |h: &Host| h.storage.get(crate::drafts::STORE_KEY).cloned().unwrap_or_default();
        h.flush_drafts();
        assert!(stored(&h).contains("\"unsent\"") && !stored(&h).contains("sk-ant"), "{}", stored(&h));
        h.open("b");
        assert!(stored(&h).contains("\"unsent\"") && !stored(&h).contains("sk-ant"), "{}", stored(&h));
    }

    /// The backend keeps the draft of an encrypted chat. A close sends it, with the quotes that an
    /// open edit put aside.
    #[test]
    fn a_close_sends_the_draft_of_an_encrypted_chat() {
        let mut h = host();
        h.shell.sessions[0].raw["sealed"] = true.into();
        h.shell.store_get(mn_composer::SEALED_DRAFTS.into(), Ok(json!({"drafts": {}})));
        let (cmds, rx) = std::sync::mpsc::channel();
        h.cmds = cmds;
        h.edit = TextEdit::new("unsent");
        h.add_quote("mine", "");
        press(&mut h, "a", "q2");
        rewound(&mut h, "q2");
        h.sync_drafts();
        h.flush_drafts();
        let last = rx.try_iter().filter_map(|c| if let crate::net::Cmd::PostOnly { path, body } = c { (path == crate::host::SEALED_DRAFT).then_some(body) } else { None }).last();
        assert_eq!(last, Some(json!({"session": "a", "draft": {"text": "unsent\n\nq2", "quotes": [{"quote": "mine", "reply": ""}]}})));
        assert!(!h.storage.contains_key(crate::drafts::STORE_KEY));
    }

    /// The open turn ends at the press, and comes back when the backend did not stop it.
    #[test]
    fn an_edit_ends_the_open_turn() {
        let mut h = host();
        let (cmds, rx) = std::sync::mpsc::channel();
        h.cmds = cmds;
        h.start_turn("a", "q3");
        press(&mut h, "a", "q2");
        assert!(!h.busy("a") && h.user_stopped("a"));
        rx.try_iter().count();
        h.shell.store_post(edit_flow::INTERRUPT_PATH.into(), Err("no".into()));
        h.follow_edit(&mut Tx::default());
        assert!(!h.user_stopped("a"));
        assert!(rx.try_iter().any(|c| matches!(c, crate::net::Cmd::Reload(s) if s == "a")));
    }

    /// The posts have no chat in them, so a second edit waits for the reply of the first one.
    #[test]
    fn an_edit_does_not_take_the_reply_of_another_chat() {
        let mut h = host();
        press(&mut h, "a", "q2");
        h.open("b");
        press(&mut h, "b", "q2");
        assert!(!h.edits.state.busy());
    }

    #[test]
    fn row_of_reads_the_user_id() {
        assert_eq!(super::row_of(&marionette_wire::user_id("f3caa9860da7", 12)), Some(12));
        assert_eq!(super::row_of("msg_a_b_000003_u"), Some(3));
        assert_eq!(super::row_of("msg_a_000003_a"), None);
    }
}
