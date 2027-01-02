//! Input while a turn runs, and the server prompt queue (`Conversation.tsx`: `send` with a busy
//! composer, `handleQueueAdd`, `handleQueueEdit`, `handleQueueRemove`, `handleQueueClearAll`,
//! `moveServerQueueItem`, `refreshQueue`, `maybeDrainQueue`, and the `queued_prompt` frame).
//!
//! A steer or a queue change is a tagged post (`Cmd::Input`). Its reply (`Ev::Input`) clears
//! the field or sets the queue error. A steer waits in the queue box until the turn reads it. When a stream ends
//! and the user did not press Stop, the app runs the head of the queue (`Cmd::Drain`).

use std::collections::{HashMap, HashSet};

use marionette_ui::shell::QUEUE;
use marionette_wire::quoted::QuoteItem;
use mn_composer::attach::Pasted;
use rune::{TextEdit, Tx};
use serde_json::{Value, json};

use crate::host::{Host, wall_ms};
use crate::net::Cmd;

/// `usePolling(..., 3000)` of the queue read.
const QUEUE_POLL: f64 = 3.0;
/// `QUEUE_LOAD_FAIL_NOTICE` (`queueOps.ts`).
const QUEUE_LOAD_FAIL: &str = "Couldn\u{2019}t refresh prompt queue";
/// The error of `queue_edit` during an open edit. It goes with the edit.
const EDIT_OPEN: &str = "Finish or cancel the open edit first.";
/// The field of the composer (`mn_composer::FIELD_KEY`).
const FIELD: &str = "composer-field";

/// A post in flight whose reply the app acts on.
enum Pending {
    /// `api.steerSession`: the field text when it was sent, and the text of the steer.
    /// (The text stops a second press on the same words.)
    Steer { session: String, draft: String, text: String, interrupt: bool, quotes: Vec<QuoteItem>, files: Vec<Pasted>, key: String },
    /// `api.queueAdd`.
    QueueAdd { session: String, draft: String, quotes: Vec<QuoteItem>, files: Vec<Pasted>, key: String },
    /// A post of a timeline card (`crate::cards`).
    #[cfg(feature = "timeline")]
    Card(crate::cards::CardPost),
    /// `api.queueSendNow`.
    SendNow { session: String },
    /// A queue change: the error text when it fails.
    Queue { session: String, fail: &'static str },
    /// The X of a row.
    Remove { session: String },
    /// The X of a waiting steer. Its text is in the draft.
    TakeBack { session: String, id: String },
}

#[derive(Default)]
pub struct Inputs {
    tag: u64,
    pending: HashMap<u64, Pending>,
    /// The last queue read: the session and the time.
    queue_at: Option<(String, f64)>,
    /// `queueWriteError`, for each session.
    errors: HashMap<String, String>,
    /// Sessions where the user pressed Stop: no queued prompt runs until the next send
    /// (`userStoppedRef`).
    stopped: HashSet<String>,
    /// Queue items that a drain tried (`attemptedHandoffs`): a drain never tries one again.
    attempted: HashMap<String, Vec<String>>,
    /// The steers that the stream showed.
    read: HashSet<String>,
    /// The message of the last "Send now".
    sending: String,
    /// Sessions with a drain in flight (`queueDrainPendingRef`).
    draining: HashSet<String>,
    /// Sessions whose live turns added rows that the backend numbers in another way (a queued
    /// prompt in the same stream). Their next transcript read replaces the local rows.
    rebuild: HashSet<String>,
    /// Sessions whose open stream ran a queued prompt: the app does not read the transcript
    /// when that stream ends.
    kept: HashSet<String>,
    /// Sessions that start a drain when their transcript read lands, so the next turn gets
    /// ids that follow the stored rows.
    drain_after_load: HashSet<String>,
    /// Sessions whose resume waits for a transcript read (`crate::live`).
    load_waits: HashSet<String>,
}

impl Host {
    fn post_input(&mut self, path: &str, body: Value, pending: Pending) {
        self.inputs.tag += 1;
        let tag = self.inputs.tag;
        self.inputs.pending.insert(tag, pending);
        let _ = self.cmds.send(Cmd::Input { tag, path: path.to_owned(), body });
    }

    #[cfg(feature = "timeline")]
    pub fn post_card(&mut self, path: &str, body: Value, post: crate::cards::CardPost) {
        self.post_input(path, body, Pending::Card(post));
    }

    /// Reads the queue of the active session again, now.
    pub fn refresh_queue(&mut self) {
        let Some(sid) = self.shell.active.clone() else { return };
        let _ = self.cmds.send(Cmd::Get(self.shell.expand(QUEUE)));
        self.inputs.queue_at = Some((sid, self.clock));
    }

    /// Reads the queue each 3 s, and at once after a chat switch.
    pub fn poll_queue(&mut self, now: f64, tx: &mut Tx) {
        // So a later edit does not show the old line again.
        if !self.edit_waits() {
            self.inputs.errors.retain(|_, e| e != EDIT_OPEN);
        }
        let Some(sid) = self.shell.active.clone() else {
            self.inputs.queue_at = None;
            return;
        };
        let due = match &self.inputs.queue_at {
            Some((s, last)) => *s != sid || now - last >= QUEUE_POLL,
            None => true,
        };
        if due {
            let _ = self.cmds.send(Cmd::Get(self.shell.expand(QUEUE)));
            self.inputs.queue_at = Some((sid.clone(), now));
        }
        self.read_steer_files(&sid);
        tx.wake_at(self.inputs.queue_at.as_ref().map_or(now, |q| q.1) + QUEUE_POLL);
    }

    /// The open edit that `EDIT_OPEN` names.
    fn edit_waits(&self) -> bool {
        self.edits.state.busy() || self.edits.state.can_revert()
    }

    /// `queueWriteError || queueLoadError` of the active session.
    pub fn queue_error(&self) -> Option<String> {
        let sid = self.shell.active.as_deref().unwrap_or_default();
        if let Some(e) = self.inputs.errors.get(sid).filter(|e| self.edit_waits() || *e != EDIT_OPEN) {
            return Some(e.clone());
        }
        if sid.is_empty() {
            return None;
        }
        if self.shell.get_error(QUEUE).is_some() {
            return Some(QUEUE_LOAD_FAIL.to_owned());
        }
        let v = self.shell.get(QUEUE)?;
        (v["ok"] == false).then(|| v["error"].as_str().unwrap_or(QUEUE_LOAD_FAIL).to_owned())
    }

    /// The next send of the user lets queued prompts run again (`userStoppedRef = false`).
    pub fn input_released(&mut self, session: &str) {
        self.inputs.stopped.remove(session);
        self.live.stop_chip.remove(session);
    }

    /// The user pressed Stop: no queued prompt runs at the end of this stream.
    pub fn input_stopped(&mut self, session: &str) {
        self.inputs.stopped.insert(session.to_owned());
        self.resume_dropped(session);
        #[cfg(feature = "timeline")]
        self.approvals.stopped(session);
    }

    /// Did the user press Stop in `session` after its last send (`userStoppedRef`)?
    pub fn user_stopped(&self, session: &str) -> bool {
        self.inputs.stopped.contains(session)
    }

    /// A send waits while a drain starts the next queued prompt.
    #[cfg(test)]
    pub fn inputs_in_flight(&self) -> usize {
        self.inputs.pending.len()
    }

    pub fn draining(&self, session: &str) -> bool {
        self.inputs.draining.contains(session)
    }

    /// Enter, Steer or Interrupt while a turn runs: the field text goes into the turn.
    pub fn steer_input(&mut self, interrupt: bool) {
        let Some(session) = self.shell.active.clone() else { return };
        let draft = self.edit.text.clone();
        let sub = self.submission();
        // `shouldSteerWhileBusy`: a steer needs text (typed, or a quote item) or attachments.
        if sub.text.trim().is_empty() && self.pasted.is_empty() {
            return;
        }
        // Two presses on one draft are one steer. Other text goes out while the first one waits, and
        // so do files: the first press took its own files out of the composer.
        let busy = self.pasted.is_empty() && self.inputs.pending.values().any(|p| matches!(p, Pending::Steer { session: s, text, .. } if *s == session && *text == sub.literal));
        if busy {
            return;
        }
        self.input_released(&session);
        let files = self.pasted.clone();
        let sent = self.take_images();
        let key = self.retry_key(&session, &sub, &sent);
        let mut body = json!({"text": sub.text, "original_text": sub.literal, "session_id": session, "images": sent.images, "documents": sent.documents, "retry_key": key});
        if interrupt {
            body["delivery_mode"] = "interrupt".into();
        }
        let text = sub.literal.clone();
        self.post_input("/api/session/steer", body, Pending::Steer { session, draft, text, interrupt, quotes: sub.quotes, files, key });
    }

    /// Queue (button or Cmd/Ctrl+Enter): the field text goes to the prompt queue.
    pub fn queue_input(&mut self) {
        let draft = self.edit.text.clone();
        let sub = self.submission();
        if sub.text.trim().is_empty() && self.pasted.is_empty() {
            return;
        }
        let Some(session) = self.shell.active.clone().filter(|s| !s.is_empty()) else {
            self.inputs.errors.insert(String::new(), "Choose a session before saving input. Your draft is retained.".into());
            return;
        };
        if self.inputs.pending.values().any(|p| matches!(p, Pending::QueueAdd { session: s, .. } if *s == session)) {
            return;
        }
        let files = self.pasted.clone();
        let sent = self.take_images();
        let key = self.retry_key(&session, &sub, &sent);
        let body = json!({"text": sub.text, "images": sent.images, "documents": sent.documents, "session_id": session, "original_text": sub.literal, "retry_key": key});
        self.post_input("/api/session/queue", body, Pending::QueueAdd { session, draft, quotes: sub.quotes, files, key });
    }

    /// `copied`: the text of the item is in the draft.
    pub fn queue_remove(&mut self, id: &str, copied: Option<&'static str>) {
        let Some(session) = self.shell.active.clone() else { return };
        let body = json!({"id": id, "session_id": session});
        let pending = match copied {
            Some(fail) => Pending::Queue { session, fail },
            None => Pending::Remove { session },
        };
        self.post_input("/api/session/queue", body, pending);
    }

    /// The steers of the queue read that the turn did not read yet. The queue read can still name
    /// one for a moment after the stream showed it.
    #[cfg(feature = "timeline")]
    pub fn unread_steers(&self, session: &str) -> Vec<crate::sv::turns::Waiting> {
        if self.shell.active.as_deref() != Some(session) {
            return Vec::new();
        }
        let list = self.steer_rows().filter(|(id, _, _)| !self.inputs.read.contains(*id));
        list.map(|(id, text, files)| crate::sv::turns::Waiting {
            id: id.to_owned(),
            text: text.as_str().unwrap_or_default().to_owned(),
            files: (!files.is_empty()).then(|| marionette_wire::steer_live_files_id(session, id)),
            sending: self.inputs.sending == id,
        })
        .collect()
    }

    /// The id, the text and the attachments of each steer of the queue read.
    fn steer_rows(&self) -> impl Iterator<Item = (&str, Value, &[Value])> {
        let read = self.shell.get(QUEUE).filter(|v| v["ok"] == true);
        read.into_iter().flat_map(|v| {
            v["steers"].as_array().into_iter().flatten().filter_map(|w| {
                let id = w["id"].as_str()?;
                let receipt = v["receipts"].as_array().into_iter().flatten().find(|r| r["id"] == id);
                let text = marionette_wire::shown_text(&json!({"text": w["text"], "literal": receipt.map(|r| &r["original_text"])}));
                Some((id, text, receipt.and_then(|r| r["attachments"].as_array()).map_or(&[][..], Vec::as_slice)))
            })
        })
    }

    /// The images of the waiting steers that are not here (`read_files` skips the others).
    fn read_steer_files(&mut self, session: &str) {
        let files: Vec<_> = self.steer_rows().filter(|(_, _, f)| !f.is_empty()).map(|(id, _, f)| (id.to_owned(), f.to_vec())).collect();
        for (id, list) in files {
            self.read_files(marionette_wire::steer_live_files_id(session, &id), &list);
        }
    }

    /// The stream showed the steer `id`.
    pub fn steer_read(&mut self, id: &str) {
        self.inputs.read.insert(id.to_owned());
    }

    /// `handleSteerSendNow` and `handleQueueSendNow`. The turn goes on with a steer. For a queued
    /// message the backend ends the open turn and puts the message first: the end of the stream
    /// starts it, or the reply in an idle chat.
    pub fn queue_send_now(&mut self, id: &str) {
        let Some(session) = self.shell.active.clone() else { return };
        self.inputs.sending = id.to_owned();
        // The end of the stream can come before the reply. It must not send another message.
        if self.inputs.draining.insert(session.clone()) {
            let body = json!({"send_now": id, "session_id": session});
            self.post_input("/api/session/queue", body, Pending::SendNow { session });
        }
    }

    pub fn queue_clear(&mut self) {
        let Some(session) = self.shell.active.clone() else { return };
        let body = json!({"clear": true, "session_id": session});
        self.post_input("/api/session/queue", body, Pending::Queue { session, fail: "Queue was not cleared." });
    }

    /// The item at `from` goes to `to` (`moveServerQueueItem`).
    pub fn queue_move(&mut self, ids: Vec<String>, from: usize, to: usize) {
        let Some(session) = self.shell.active.clone() else { return };
        if from == to || from >= ids.len() || to >= ids.len() {
            return;
        }
        let mut next = ids;
        let item = next.remove(from);
        next.insert(to, item);
        let body = json!({"ids": next, "session_id": session});
        self.post_input("/api/session/queue/reorder", body, Pending::Queue { session, fail: "Queue reorder was not saved." });
    }

    /// `handleQueueEdit`: the quote items, the text and the attachments of the item go into the
    /// composer, then the item leaves the queue. The copy comes first, so a failed removal loses
    /// nothing. An item that does not fit stays in the queue.
    pub fn queue_edit(&mut self, item: &mn_composer::queue::Item, tx: &mut Tx) {
        if self.copy_to_draft(item, tx).is_some() {
            self.queue_remove(&item.id, Some("Queued prompt was not removed. The copy remains in your draft."));
        }
    }

    /// The X of a waiting steer: as [`Self::queue_edit`]. The bubble goes at once.
    pub fn take_back_steer(&mut self, id: &str, tx: &mut Tx) {
        let Some(item) = self.shell.get(QUEUE).and_then(|v| mn_composer::queue::steer(v, id)) else { return };
        let Some(session) = self.copy_to_draft(&item, tx) else { return };
        self.inputs.read.insert(item.id.clone());
        let body = json!({"id": item.id, "session_id": session});
        self.post_input("/api/session/queue", body, Pending::TakeBack { session, id: item.id });
    }

    /// The content of `item` goes into the composer of the open chat. `None`: it does not fit.
    fn copy_to_draft(&mut self, item: &mn_composer::queue::Item, tx: &mut Tx) -> Option<String> {
        let session = self.shell.active.clone()?;
        // The end of an open edit puts the older draft back over the composer text.
        if self.edits.state.busy() || self.edits.state.can_revert() {
            self.inputs.errors.insert(session, EDIT_OPEN.into());
            return None;
        }
        let images = self.pasted.iter().filter(|p| p.is_image()).count();
        let original = match mn_composer::queue::edit_original(item, &session, images) {
            Ok(o) => o,
            Err(e) => {
                self.inputs.errors.insert(session, e);
                return None;
            }
        };
        for q in &original.input.items {
            self.add_quote(&q.quote, &q.reply);
        }
        for a in original.images {
            // The thumbnail comes with the bytes (`on_user_image`).
            let _ = self.cmds.send(Cmd::GetBytes(crate::host::image_path(&a.path)));
            self.pasted.push(Pasted::new(a.path, a.name, "image/png".into(), std::sync::Arc::from([])));
        }
        for a in original.documents {
            let mime = mn_composer::attach::document_mime(&a.name).to_owned();
            self.pasted.push(Pasted::new(a.path, a.name, mime, std::sync::Arc::from([])));
        }
        let (draft, text) = (&self.edit.text, original.input.text.as_str());
        let next = match (draft.is_empty(), text.is_empty()) {
            (false, false) => format!("{draft}\n\n{text}"),
            (true, _) => text.to_owned(),
            (false, true) => draft.clone(),
        };
        let end = next.len();
        self.edit = TextEdit::new(next);
        self.edit.set_selection(end, end);
        self.edit.focused = true;
        tx.focus(FIELD, false);
        // The copy is a new input (`inputRetryKeys.copied`).
        self.retry_keys.copied(&session);
        Some(session)
    }

    /// The reply of a `Cmd::Input` post.
    pub fn on_input(&mut self, tag: u64, res: Result<Value, String>) {
        let Some(p) = self.inputs.pending.remove(&tag) else { return };
        // A steer that comes after a Stop answers `ok`, but the backend dropped the text.
        let ok = res.as_ref().is_ok_and(|v| v["ok"] == true && v["status"] != "dropped");
        match p {
            #[cfg(feature = "timeline")]
            Pending::Card(post) => self.on_card(post, res),
            Pending::Steer { session, draft, text: _, interrupt, quotes, files, key } => {
                if !ok {
                    self.give_back(&session, files);
                    let what = if interrupt { "Interrupt" } else { "Steer" };
                    let why = match &res {
                        Ok(v) if v["status"] == "dropped" => crate::input_failure::message("input_stopped"),
                        Ok(v) => crate::input_failure::message(v["code"].as_str().unwrap_or("")),
                        Err(e) => crate::input_failure::message(&marionette_client::error_code(e)),
                    };
                    self.notice = Some(why.map_or_else(|| format!("[error] {what} failed. Please try again."), str::to_owned));
                    return;
                }
                self.retry_keys.accepted(&session, &key);
                // The terminal texts stay: a Stop puts an unread steer in the queue, and `queue_edit`
                // can bring it back.
                self.input_left(&session, &draft, &quotes);
                self.refresh_queue();
            }
            Pending::SendNow { session } => {
                self.inputs.draining.remove(&session);
                if ok {
                    self.inputs.errors.remove(&session);
                    self.input_released(&session);
                } else {
                    self.inputs.sending.clear();
                    // The turn read it before the press.
                    if !res.as_ref().is_err_and(|e| marionette_client::error_code(e) == "input_sent") {
                        self.inputs.errors.insert(session.clone(), failure(&res, "Message was not sent."));
                    }
                }
                self.refresh_queue();
                // The turn ended before this reply, or the chat was idle.
                self.maybe_drain(&session, false);
            }
            Pending::QueueAdd { session, draft, quotes, files, key } => {
                if ok {
                    self.retry_keys.accepted(&session, &key);
                    // The terminal texts stay: `queue_edit` can bring the prompt back.
                    self.input_left(&session, &draft, &quotes);
                    self.inputs.errors.remove(&session);
                } else {
                    self.give_back(&session, files);
                    self.inputs.errors.insert(session, failure(&res, "Prompt was not saved. Your draft is retained."));
                }
                self.refresh_queue();
            }
            Pending::Remove { session } => {
                // `ok: false`: a turn took it before the press. The queue read shows that.
                if res.is_ok() {
                    self.inputs.errors.remove(&session);
                } else {
                    self.inputs.errors.insert(session, failure(&res, "Queued prompt was not removed."));
                }
                self.refresh_queue();
            }
            Pending::TakeBack { session, id } => {
                if ok {
                    self.inputs.errors.remove(&session);
                } else if res.is_ok() {
                    self.inputs.errors.insert(session, "The agent already read this message. The copy remains in your draft.".into());
                } else {
                    // It still waits, so it shows again.
                    self.inputs.read.remove(&id);
                    self.inputs.errors.insert(session, failure(&res, "Message was not taken back. The copy remains in your draft."));
                }
                self.refresh_queue();
            }
            Pending::Queue { session, fail } => {
                if ok {
                    self.inputs.errors.remove(&session);
                } else {
                    self.inputs.errors.insert(session, failure(&res, fail));
                }
                self.refresh_queue();
            }
        }
    }

    /// The images and files of a steer or a queue add that failed come back to their chat.
    pub(crate) fn give_back(&mut self, session: &str, files: Vec<Pasted>) {
        if self.shell.active.as_deref() == Some(session) {
            self.pasted.splice(0..0, files);
        } else if !files.is_empty() {
            self.pasted_kept.entry(session.to_owned()).or_default().splice(0..0, files);
        }
    }

    /// The backend took the input of `session`: the text, when the draft of that chat is still the
    /// text that went out, and its quote items leave the composer. The chat can be closed now.
    fn input_left(&mut self, session: &str, draft: &str, quotes: &[QuoteItem]) {
        if self.shell.active.as_deref() == Some(session) {
            if self.edit.text == draft {
                let focused = self.edit.focused;
                self.edit = TextEdit::new("");
                self.edit.focused = focused;
            }
            self.drop_quotes(session, quotes);
            return;
        }
        let sessions = &self.shell.sessions;
        let plain = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(Value::as_bool) != Some(true));
        if self.drafts.taken(&mut self.storage, &plain, session, draft, quotes) {
            self.shell.board.dirty = true;
            self.save_storage();
        }
    }

    /// At the end of a stream: run the head of the queue, unless the user pressed Stop
    /// (`maybeDrainQueue`). Only for the open chat, as React. With a transcript read in flight
    /// (`after_load`), the drain starts when the read lands.
    pub fn maybe_drain(&mut self, session: &str, after_load: bool) {
        if self.shell.active.as_deref() != Some(session)
            || self.inputs.stopped.contains(session)
            || self.inputs.draining.contains(session)
            || self.busy(session)
        {
            return;
        }
        self.inputs.draining.insert(session.to_owned());
        if after_load {
            self.inputs.drain_after_load.insert(session.to_owned());
        } else {
            self.send_drain(session);
        }
    }

    fn send_drain(&mut self, session: &str) {
        let skip = self.inputs.attempted.get(session).cloned().unwrap_or_default();
        let generation = self.next_stream(session);
        let _ = self.cmds.send(Cmd::Drain { session: session.to_owned(), generation, skip });
    }

    /// A transcript read of `session` landed: a drain that waits for it starts.
    pub fn loaded(&mut self, session: &str) {
        self.inputs.load_waits.remove(session);
        if self.inputs.drain_after_load.remove(session) {
            self.send_drain(session);
        }
    }

    /// The next resume of `session` waits for its transcript read.
    pub fn wait_for_load(&mut self, session: &str) {
        self.inputs.load_waits.insert(session.to_owned());
    }

    pub fn inputs_wait(&self, session: &str) -> bool {
        self.inputs.load_waits.contains(session)
    }

    /// Whether the stream of `session` ran a queued prompt (and forgets that).
    pub fn kept_live(&mut self, session: &str) -> bool {
        self.inputs.kept.remove(session)
    }

    /// The result of `Cmd::Drain`.
    pub fn on_drained(&mut self, session: &str, res: Option<Result<Value, (Option<String>, String)>>) {
        self.inputs.draining.remove(session);
        let runs = matches!(res, Some(Ok(_)));
        match res {
            None => self.drained_nothing(session),
            Some(Ok(item)) => {
                if let Some(id) = item["id"].as_str() {
                    self.inputs.attempted.entry(session.to_owned()).or_default().push(id.to_owned());
                }
                let receipt = &item["receipt"];
                let text = receipt["original_text"].as_str().filter(|t| !t.is_empty()).or_else(|| item["text"].as_str()).unwrap_or_default().to_owned();
                self.inputs.errors.remove(session);
                // The drain sends it as a usual prompt.
                self.plan_turn(session, marionette_client::TurnMode::Chat);
                let mid = self.begin_turn(session, &text);
                self.note_model_text(&mid, &text, item["text"].as_str().unwrap_or(&text));
                match receipt["attachments"].as_array() {
                    Some(list) => self.read_files(mid, list),
                    None => self.read_files(mid, &image_attachments(&item["images"])),
                }
            }
            Some(Err((id, e))) => {
                if let Some(id) = id {
                    self.inputs.attempted.entry(session.to_owned()).or_default().push(id);
                }
                let why = crate::input_failure::message(&marionette_client::error_code(&e));
                let why = why.unwrap_or_else(|| marionette_client::error_words(&e)).to_owned();
                self.inputs.errors.insert(session.to_owned(), why);
                self.drained_nothing(session);
            }
        }
        // No turn runs, so no stream end starts a resume that came during the drain.
        if !runs {
            self.resume_follows(session);
        }
        if self.shell.active.as_deref() == Some(session) {
            self.refresh_queue();
        }
    }

    /// A drain started no turn: what came while it ran starts now.
    fn drained_nothing(&mut self, session: &str) {
        #[cfg(feature = "timeline")]
        crate::approval::run_retry(self, session);
        if !self.busy(session) {
            self.resume_follows(session);
        }
    }

    /// A `queued_prompt` frame: the backend runs a queued prompt in the same stream. The reply
    /// so far ends, and the prompt starts a new turn (`appendQueuedPromptUserBubble`).
    pub fn queued_prompt(&mut self, session: &str, frame: &Value) {
        // The bubble shows the literal text when the prompt has quote items (`literal ?? text`).
        let data = &frame["data"];
        let text = data["literal"].as_str().filter(|l| !l.is_empty()).or_else(|| data["text"].as_str()).unwrap_or_default().to_owned();
        let now = wall_ms();
        if let Some(turn) = self.turns.get_mut(session) {
            let events = turn.finish(now);
            if let Some(t) = self.talks.borrow_mut().get_mut(session) {
                for (ty, body) in events {
                    t.apply(ty, &body, now);
                }
            }
        }
        if !text.is_empty() {
            let mid = self.begin_turn(session, &text);
            self.note_model_text(&mid, &text, data["text"].as_str().unwrap_or(&text));
            self.read_files(mid, &image_attachments(&data["images"]));
        }
        self.inputs.rebuild.insert(session.to_owned());
        self.inputs.kept.insert(session.to_owned());
        if self.shell.active.as_deref() == Some(session) {
            self.refresh_queue();
        }
    }

    /// The next transcript read of `session` replaces the local rows.
    pub fn rebuild_next(&mut self, session: &str) {
        self.inputs.rebuild.insert(session.to_owned());
    }

    /// Whether the next transcript read of `session` replaces its local rows (and forgets that).
    pub fn take_rebuild(&mut self, session: &str) -> bool {
        self.inputs.rebuild.remove(session)
    }
}

/// Image paths as stored attachments (`appendQueuedPromptUserBubble`): the name is the last part.
fn image_attachments(images: &Value) -> Vec<Value> {
    let paths = images.as_array().into_iter().flatten().filter_map(Value::as_str);
    paths.map(|p| json!({"kind": "image", "ref": p, "name": p.rsplit(['/', '\\']).next().filter(|n| !n.is_empty()).unwrap_or(p)})).collect()
}

/// The error text of a failed queue post. A reply with `ok: false` gives `fallback` (React throws
/// it); an HTTP error gives the backend message (`err.message`).
fn failure(res: &Result<Value, String>, fallback: &str) -> String {
    match res {
        Ok(_) => fallback.to_owned(),
        Err(e) => match e.split_once(": HTTP ").and_then(|(_, rest)| rest.split_once(": ")) {
            Some((_, msg)) if !msg.is_empty() => msg.to_owned(),
            _ => fallback.to_owned(),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failed_post_names_the_backend_message_or_the_fallback() {
        assert_eq!(failure(&Ok(json!({"ok": false})), "Queue was not cleared."), "Queue was not cleared.");
        assert_eq!(failure(&Err("/api/session/queue: HTTP 409: queue is busy".into()), "x"), "queue is busy");
        assert_eq!(failure(&Err("/api/session/queue: connection refused".into()), "x"), "x");
    }

    fn host() -> Host {
        let mut h = Host::new();
        h.shell.active = Some("a".into());
        h
    }

    #[test]
    fn a_resume_that_came_in_a_drain_starts_when_no_prompt_ran() {
        let mut h = host();
        h.maybe_drain("a", true);
        h.pilot_resume("a");
        h.on_drained("a", None);
        assert!(!h.resume_follows("a"), "it does not wait for the end of a turn");
        assert!(h.resume_waits("a"));
    }

    #[test]
    fn a_failed_handoff_shows_the_words_of_the_backend() {
        let mut h = host();
        for (error, shown) in [("/api/session/queue: HTTP 409: queue is busy", "queue is busy"), ("Queued model could not be selected.", "Queued model could not be selected.")] {
            h.on_drained("a", Some(Err((None, error.into()))));
            assert_eq!(h.queue_error().as_deref(), Some(shown));
        }
    }

    #[test]
    fn a_queued_prompt_stays_in_the_queue_while_an_edit_is_open() {
        let mut h = host();
        h.edits.state = mn_composer::edit_flow::EditState::SetAside { notice: None };
        let item = mn_composer::queue::parse_items(&json!({"ok": true, "items": [{"id": "q1", "text": "queued"}]})).remove(0);
        h.queue_edit(&item, &mut Tx::default());
        assert_eq!(h.edit.text, "");
        assert_eq!(h.inputs_in_flight(), 0);
        assert_eq!(h.queue_error().as_deref(), Some(EDIT_OPEN));
        h.edits.state = Default::default();
        assert_eq!(h.queue_error(), None, "the line goes with the edit");
        h.poll_queue(0.0, &mut Tx::default());
        h.edits.state = mn_composer::edit_flow::EditState::SetAside { notice: None };
        assert_eq!(h.queue_error(), None, "and does not come back with the next one");
    }

    #[test]
    fn the_image_of_a_waiting_steer_is_read_again_after_the_last_failed_try() {
        let mut h = host();
        h.parked = None;
        let (cmds, rx) = std::sync::mpsc::channel();
        h.cmds = cmds;
        let queue = json!({"ok": true, "items": [], "steers": [{"id": "i1", "text": "look"}],
            "receipts": [{"id": "i1", "original_text": "look", "attachments": [{"kind": "image", "ref": "input:i1:a", "name": "a.png"}]}]});
        h.shell.store_get(h.shell.expand(QUEUE), Ok(queue));
        let reads = || rx.try_iter().filter(|c| matches!(c, Cmd::GetBytes(_))).count();
        h.read_steer_files("a");
        h.read_steer_files("a");
        assert_eq!(reads(), 1);
        h.user_image_reads.clear();
        h.read_steer_files("a");
        assert_eq!(reads(), 1);
    }

    #[test]
    fn a_queued_prompt_keeps_its_terminal_text_for_an_edit() {
        // A Stop puts a steer that no turn read in the queue.
        for send in [Host::queue_input, |h: &mut Host| h.steer_input(false)] {
            let mut h = host();
            let bodies = json!({"a": {"shell": "ls"}});
            h.shell.local.insert(mn_composer::mention::TERMINAL_BODIES.into(), bodies.clone());
            h.edit = TextEdit::new("see @terminal:shell ");
            assert!(h.submission().text.contains("ls"), "{}", h.submission().text);
            send(&mut h);
            h.on_input(h.inputs.tag, Ok(json!({"ok": true})));
            assert_eq!(h.edit.text, "");
            assert_eq!(h.shell.local.get(mn_composer::mention::TERMINAL_BODIES), Some(&bodies));
        }
    }
}
