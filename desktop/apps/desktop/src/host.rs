//! App state: the backend connection, the session list, one transcript per opened session,
//! and the composer. It implements the `session-view` host traits, so the OpenCode (Rune)
//! timeline and composer draw Marionette sessions.

use std::cell::RefCell;
use std::collections::HashMap;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{SystemTime, UNIX_EPOCH};

use marionette_client::{Backend, TurnMode};
use marionette_wire::{Turn, last_model, messages_page, model_switch, model_switch_id, reply_id, user_id};
use opencode_kit::model::{Attachment, Transcript, parse_message, parse_messages};
use rune::{KeyEvent, TextEdit, Tx, Waker};
use rune_knobs::Knobs;
use serde_json::Value;
use crate::sv::arrivals::{Arrivals, Seen};
use crate::sv::composer::attachments::push_unique;
use crate::sv::composer::history::{Entry, PromptHistory, arrow_up};
use crate::sv::composer::{ComposerHost, is_stop_shortcut_tx, land};
use crate::sv::{TimelineHost, ViewState};

use crate::net::{Cmd, Ev};
use marionette_ui::board::{Board, Storage};
use marionette_ui::{Action, Shell, ShellHost};
use std::path::PathBuf;

/// The usage of the open session (React `api.getUsage`).
#[cfg(feature = "statusbar")]
pub const USAGE: &str = "/api/usage";
/// The interval of React `usePolling(fetchContextUsage, 5000)`.
#[cfg(feature = "composer")]
const CONTEXT_POLL_S: f64 = 5.0;
/// The reads after a turn or a compaction: one at once, one after the pause.
pub const CONTEXT_AFTER: u8 = 2;

#[derive(Clone, Debug)]
pub enum Link {
    Connecting,
    /// The first-run setup (`crate::setup`): the step and its percent.
    Setup(String, u8),
    Ready,
    Down(String),
}

/// The route that keeps the draft of an encrypted chat.
pub const SEALED_DRAFT: &str = "/api/session/draft";

/// A new chat before its session is there.
pub struct NewChat {
    /// The chat on screen before it.
    from: String,
    /// The text that the user sent already.
    pub send: Option<String>,
    /// The composer text of the new chat, after the user went to another chat.
    typed: String,
}

pub struct Host {
    pub knobs: Knobs,
    pub clock: f64,
    pub now_ms: i64,
    pub link: Link,
    pub notice: Option<String>,
    /// The Mono screen while it shows, and the jobs that ran at the last frame.
    pub mono: Option<mn_mono::room::Room>,
    pub mono_live: usize,
    /// Sessions, the active one, `WANTS` responses and feature-local state.
    pub shell: Shell,
    pub talks: RefCell<HashMap<String, Transcript>>,
    /// The stored id of each call of the last turn that has another id in the live rows.
    renamed: HashMap<String, HashMap<String, String>>,
    /// The turn end chips of each session, which the backend does not store (React
    /// `mergeLocalTurnTerminals`): the user turn each one ends (set at the first load after the
    /// turn) and its `turn_terminal` row. A load puts them back at the end of their turn.
    pub terminals: HashMap<String, Vec<(Option<usize>, Value)>>,
    /// The first message id that a cleared chat shows, and the count of its hidden prompts
    /// (`clear_shown`).
    pub cleared: HashMap<String, (String, usize)>,
    /// The count of the local rows, for their ids.
    pub said: usize,
    /// The last read of `SESSION_STATE`: the session and the time.
    pub state_at: Option<(String, f64)>,
    #[cfg(feature = "statusbar")]
    pub usage_at: f64,
    /// The tries of each failed read of a stored image.
    image_tries: HashMap<String, usize>,
    /// The open calls of the pilot that move the session to another folder (`open_project`,
    /// `relocate_session`), with the folder that each names.
    pub relocates: HashMap<String, String>,
    pub plans: crate::plan_reply::Plans,
    /// The chat of the last usage read, and the quick reads since its switch (React
    /// `switchRetries`).
    usage_for: Option<String>,
    usage_tries: u32,
    /// The last usage reply gave no numbers of the open chat: a quick read follows.
    #[cfg(feature = "statusbar")]
    usage_again: bool,
    /// The last good usage of each chat (React `lastBySession`): a switch shows it at once.
    #[cfg(feature = "statusbar")]
    usages: HashMap<String, Value>,
    /// A usage read has no reply yet.
    #[cfg(feature = "statusbar")]
    usage_waits: bool,
    /// When the context usage of the open chat was read last.
    #[cfg(feature = "composer")]
    context_at: f64,
    /// The reads of the context usage that are left after the turn ended.
    #[cfg(feature = "composer")]
    pub context_left: u8,
    /// The next read of the session list, after one that failed.
    pub sessions_retry: Option<f64>,
    /// When the app reads the workspace again, while the open folder gets its CodeGraph index.
    pub codegraph_next: Option<f64>,
    /// The session list reads in a row that reached no backend.
    pub backend_misses: u32,
    /// False when the app left the backend of the last `connect`.
    pub net_live: Arc<AtomicBool>,
    /// The files of drops and pastes that the read threads gave back.
    #[cfg(feature = "composer")]
    pub files_read: Vec<mn_composer::attach::ReadDone>,
    /// When the board layout of a resize goes to the storage file (`SHELL_RESIZE_SETTLE_MS`).
    pub board_save_at: Option<f64>,
    /// A panel opened, closed or moved. The next commit draws the new layout at once: with a
    /// layout spring, the rows of the chat fly to their places when its width changes.
    pub board_moved: bool,
    /// The time of the last read of the review list for the badge (`poll_reviews`).
    pub reviews_at: f64,
    /// Display rows the backend holds for each loaded session: the ids of the next user
    /// message and reply come from it, so a live turn and a reload agree on ids.
    pub rows: HashMap<String, usize>,
    /// The model of the last prompt of each loaded session (React `insertModelSwitches`).
    pub models: HashMap<String, String>,
    pub turns: HashMap<String, Turn>,
    pub edit: TextEdit,
    /// The composer draft of each chat, and the stored copies (React `composerDraftCache`).
    pub drafts: crate::drafts::Drafts,
    /// Chats with a draft that no session list had yet (`store_unlisted`).
    pub unlisted: Vec<String>,
    pub files: Vec<Attachment>,
    /// The images on the Marionette composer, uploaded (`attachedImages`).
    pub pasted: Vec<mn_composer::attach::Pasted>,
    /// The inputs that the backend has not accepted yet, and their retry keys (`crate::sends`).
    pub sent: HashMap<String, crate::sends::SentDraft>,
    pub retry_keys: crate::sends::RetryKeys,
    /// The chat of `pasted`, and the images and files of the other chats.
    pub pasted_for: Option<String>,
    pub pasted_kept: HashMap<String, Vec<mn_composer::attach::Pasted>>,
    /// The chat that was open before the last switch (`crate::failures`).
    pub opened_from: Option<String>,
    /// The folder of the open post in flight.
    pub opening: Option<String>,
    /// Uploads in flight by tag.
    pub uploads: HashMap<u64, Upload>,
    /// Image reads of loaded user rows (`/api/image?path=`) by path: the message and the place in
    /// its `user_files`.
    pub user_image_reads: HashMap<String, Vec<(String, usize)>>,
    /// The files of each loaded user message: the images in the stored order, then the documents.
    /// An image that is not here yet has no bytes.
    pub user_files: HashMap<String, Vec<Attachment>>,
    pub upload_tag: u64,
    /// The archive and delete posts that wait for their reply, oldest first.
    pub removals: std::collections::VecDeque<crate::failures::Removal>,
    /// The session on screen that an archive or a delete removed, and its folder
    /// (`followUpAfterSessionRemove`).
    pub remove_follow: Option<(String, String)>,
    /// The decisions on the command approval cards.
    #[cfg(feature = "timeline")]
    pub approvals: crate::approval::Approvals,
    /// The last upload error (`uploadError`).
    pub upload_error: Option<(String, i64)>,
    pub history: PromptHistory<String>,
    pub waker: Option<Waker>,
    pub view: ViewState,
    pub arrivals: Arrivals,
    pub backend: Option<Backend>,
    /// The backend start in flight (`launch::start` on its own thread).
    pub launching: Option<std::sync::mpsc::Receiver<crate::launch::Launch>>,
    /// The backend that this app started. It stops when the window closes.
    pub owned: Option<crate::launch::Owned>,
    /// The news of the watch thread of `owned` (a restart after a crash).
    pub watch: Option<std::sync::mpsc::Receiver<crate::launch::Watch>>,
    /// The clock times of the wiki status reads after a wiki connect.
    pub wiki_retry: Vec<f64>,
    pub cmds: Sender<Cmd>,
    pub evs: Receiver<Ev>,
    /// The worker's ends of the channels, until `setup` starts it.
    pub parked: Option<(Receiver<Cmd>, Sender<Ev>)>,
    /// The React `localStorage` keys that this client keeps (the board state), and the file
    /// that holds them. No file: the state is not saved (a headless run or a `--storage` preset).
    pub storage: Storage,
    pub storage_file: Option<PathBuf>,
    /// The open board panels and the clock time of their last fetch (`crate::panels`).
    pub panel_fetched: HashMap<&'static str, f64>,
    /// The rail rows of the last warm-up (`prefetchSessionTranscripts`), and when the next one is
    /// due.
    prefetch: (Vec<String>, Option<f64>),
    /// The swarms that the timeline drew, with "it runs" (`swarm_workers`).
    #[cfg(feature = "jobs")]
    pub swarm_wants: RefCell<HashMap<String, bool>>,
    /// The time of the last metadata read for them.
    #[cfg(feature = "jobs")]
    pub swarm_polled: Option<f64>,
    /// The turn of the status streams (`crate::swarm_workers`).
    pub swarm_turn: usize,
    /// The count of metadata replies at the last count of the live jobs.
    pub swarm_version: u64,
    /// The paths that were absent at that read.
    #[cfg(feature = "jobs")]
    pub swarm_missing: std::collections::BTreeSet<String>,
    /// The view capture whose stores this host asked the backend to find.
    #[cfg(feature = "jobs")]
    pub swarm_sources: String,
    /// The session of `swarm_wants`: a switch forgets them.
    #[cfg(feature = "jobs")]
    pub swarm_session: Option<String>,
    /// Did a session run a turn at the last panel poll?
    pub was_busy: bool,
    /// A turn started: read the session rows again soon (`refresh_started_row`). The time is `None`
    /// until the next frame gives it.
    pub rows_due: Option<Option<f64>>,
    /// The last list fetch of the Processes data: the session and the time.
    #[cfg(feature = "processes")]
    pub processes_at: Option<(String, f64)>,
    /// The last output fetch of the open command: the job, whether it ran, and the time.
    #[cfg(feature = "processes")]
    pub process_out_at: Option<(String, bool, f64)>,
    /// The text fields of the features (`ShellHost::field`).
    pub fields: HashMap<String, TextEdit>,
    /// The wrap choice of each code block (`TimelineHost::code_wrap_overrides`).
    #[cfg(feature = "timeline")]
    pub code_wrap: HashMap<String, bool>,
    /// The Reduce Motion setting of the system, as the last view read it.
    #[cfg(feature = "timeline")]
    pub reduced_motion: std::cell::Cell<bool>,
    /// A headless run (`--snap` and the like): no native dialog can show.
    pub headless: bool,
    /// The turn-end notification, the tone and the notification permission (`notify.rs`).
    pub notify: crate::notify::Notifier,
    /// The file editor: open tabs and the state of each open file.
    #[cfg(feature = "editor")]
    pub editor: mn_editor::Editor,
    /// The worker's sender of events, for the stream threads (`Action::Stream`).
    pub ev_tx: Sender<Ev>,
    /// The open streams: the generation and the stop flag of each key. The entry of each key
    /// in `shell.streams` holds its frames.
    pub stream_stops: HashMap<String, (u64, Arc<AtomicBool>)>,
    pub stream_gen: u64,
    /// The spill reads and lightbox images that the timeline asked for, until their reply comes
    /// (`TimelineHost::read_spill`, `load_peek_image`).
    pub peeks: Vec<PeekWait>,
    /// The `GET /api/diagnostics` read in flight: the reply count before it (`fetchDiagnostics`).
    pub diag_read: Option<u64>,
    /// The pilot swap of a new session (React `handleSessionCreated`), until its reply comes.
    pub pilot_bind: Option<PilotBind>,
    /// "Edit message" and the send that waits for its session (`crate::edit`).
    pub edits: crate::edit::Edits,
    /// `POST /api/workspace/open` of a rail `+` is in flight: when it works, a session opens in
    /// that folder (`follow_open_folder`).
    pub new_session_after_open: bool,
    /// The new chat that shows before the backend made it (`Host::show_new_chat`).
    pub new_chat: Option<NewChat>,
    /// A text that the user sent before its session was there (`Host::follow_new_chat_send`).
    pub send_when_open: Option<String>,
    /// The Terminal card: the Ghostty panes and the backend PTY.
    #[cfg(feature = "terminal")]
    pub terminal: mn_terminal::Terminal,
    /// The thread that posts its keys (`crate::terminal_input`).
    #[cfg(feature = "terminal")]
    pub term_input: Option<crate::terminal_input::Input>,
    /// The one web engine (the Browser card and the editor previews).
    #[cfg(feature = "web")]
    pub web: marionette_web::Web,
    /// The agent browser bridge: the backend drives the Browser card through it.
    #[cfg(feature = "browser")]
    pub agent: crate::agent_browser::Agent,
    /// The plan, Undo, secret and Run parts of the timeline (`crate::cards`).
    #[cfg(feature = "timeline")]
    pub cards: crate::cards::Cards,
    /// The turns and results that this client did not start (`crate::live`).
    pub live: crate::live::Live,
    /// Steers, queue changes and the queue drain (`crate::inputs`).
    pub inputs: crate::inputs::Inputs,
    /// The Quote button and the reply card (`crate::quote_card`).
    pub quote_card: crate::quote_card::QuoteCard,
}

pub fn wall_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

impl Host {
    pub fn new() -> Self {
        let (cmds, cmd_rx) = channel();
        let (ev_tx, evs) = channel();
        Self {
            knobs: Knobs::default(),
            clock: 0.0,
            now_ms: wall_ms(),
            link: Link::Connecting,
            notice: None,
            mono: None,
            mono_live: 0,
            shell: Shell { facts: marionette_ui::AppFacts { version: crate::bundle::version(), ..Default::default() }, ..Shell::default() },
            talks: RefCell::new(HashMap::new()),
            renamed: HashMap::new(),
            terminals: HashMap::new(),
            cleared: HashMap::new(),
            said: 0,
            state_at: None,
            #[cfg(feature = "statusbar")]
            usage_at: 0.0,
            image_tries: HashMap::new(),
            relocates: HashMap::new(),
            plans: Default::default(),
            usage_for: None,
            usage_tries: 0,
            #[cfg(feature = "statusbar")]
            usage_again: false,
            #[cfg(feature = "statusbar")]
            usages: HashMap::new(),
            #[cfg(feature = "statusbar")]
            usage_waits: false,
            #[cfg(feature = "composer")]
            context_at: 0.0,
            #[cfg(feature = "composer")]
            context_left: 0,
            sessions_retry: None,
            codegraph_next: None,
            backend_misses: 0,
            net_live: Arc::default(),
            #[cfg(feature = "composer")]
            files_read: Vec::new(),
            board_save_at: None,
            board_moved: false,
            reviews_at: 0.0,
            rows: HashMap::new(),
            models: HashMap::new(),
            turns: HashMap::new(),
            edit: TextEdit::new(""),
            drafts: Default::default(),
            files: Vec::new(),
            pasted: Vec::new(),
            pasted_for: None,
            pasted_kept: HashMap::new(),
            unlisted: Vec::new(),
            sent: HashMap::new(),
            retry_keys: crate::sends::RetryKeys::default(),
            opened_from: None,
            opening: None,
            uploads: HashMap::new(),
            user_image_reads: HashMap::new(),
            user_files: HashMap::new(),
            upload_tag: 0,
            removals: Default::default(),
            remove_follow: None,
            #[cfg(feature = "timeline")]
            approvals: Default::default(),
            upload_error: None,
            history: PromptHistory::default(),
            waker: None,
            view: ViewState::default(),
            arrivals: Arrivals::default(),
            backend: None,
            launching: None,
            watch: None,
            wiki_retry: Vec::new(),
            owned: None,
            cmds,
            evs,
            parked: Some((cmd_rx, ev_tx.clone())),
            ev_tx,
            stream_stops: HashMap::new(),
            stream_gen: 0,
            peeks: Vec::new(),
            diag_read: None,
            pilot_bind: None,
            edits: Default::default(),
            new_session_after_open: false,
            new_chat: None,
            send_when_open: None,
            #[cfg(feature = "terminal")]
            terminal: mn_terminal::Terminal::default(),
            #[cfg(feature = "terminal")]
            term_input: None,
            #[cfg(feature = "web")]
            web: marionette_web::Web::default(),
            #[cfg(feature = "browser")]
            agent: crate::agent_browser::Agent::default(),
            #[cfg(feature = "timeline")]
            cards: Default::default(),
            live: Default::default(),
            inputs: Default::default(),
            quote_card: Default::default(),
            storage: Storage::new(),
            storage_file: None,
            panel_fetched: HashMap::new(),
            prefetch: (Vec::new(), None),
            #[cfg(feature = "jobs")]
            swarm_wants: RefCell::new(HashMap::new()),
            #[cfg(feature = "jobs")]
            swarm_polled: None,
            swarm_turn: 0,
            swarm_version: 0,
            #[cfg(feature = "jobs")]
            swarm_missing: Default::default(),
            #[cfg(feature = "jobs")]
            swarm_sources: String::new(),
            #[cfg(feature = "jobs")]
            swarm_session: None,
            was_busy: false,
            rows_due: None,
            #[cfg(feature = "processes")]
            processes_at: None,
            #[cfg(feature = "processes")]
            process_out_at: None,
            fields: HashMap::new(),
            #[cfg(feature = "timeline")]
            code_wrap: HashMap::new(),
            #[cfg(feature = "timeline")]
            reduced_motion: Default::default(),
            headless: false,
            notify: crate::notify::Notifier::default(),
            #[cfg(feature = "editor")]
            editor: mn_editor::Editor::default(),
        }
    }

    /// Loads the stored UI state: `preset` (a `--storage` JSON object) when given, else the
    /// storage file. Only the file form saves changes.
    pub fn load_storage(&mut self, preset: Option<&str>, file: Option<PathBuf>) {
        let text = match preset {
            Some(p) => Some(p.to_owned()),
            None => file.as_ref().and_then(|f| std::fs::read_to_string(f).ok()),
        };
        self.storage = text.as_deref().map(parse_storage).unwrap_or_default();
        self.storage_file = if preset.is_some() { None } else { file };
        self.shell.board = Board::from_storage(&self.storage);
        self.save_storage();
    }

    /// Writes the board keys when the board changed.
    pub fn save_storage(&mut self) {
        if !self.shell.board.dirty {
            return;
        }
        self.shell.board.to_storage(&mut self.storage);
        // A write that failed is due again.
        self.shell.board.dirty = self.storage_file.as_ref().is_some_and(|file| !write_storage(file, &self.storage));
    }

    /// Keeps the composer draft of each chat: a switch shows the draft of the chat it opens, and
    /// a draft goes to the storage file after its pause. True when a switch changed the text.
    pub fn sync_drafts(&mut self) -> bool {
        self.keep_open_reply();
        #[cfg(feature = "composer")]
        self.take_sealed_drafts();
        self.quote_session_changed();
        self.swap_attachments();
        let sessions = &self.shell.sessions;
        let plain = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(Value::as_bool) != Some(true));
        let active = self.shell.active.clone();
        let (next, mut stored) = self.drafts.follow(&mut self.storage, &plain, active.as_deref(), &self.edit.text);
        let switched = next.is_some();
        if let Some(text) = next {
            let focused = self.edit.focused;
            self.edit = TextEdit::new(&text);
            self.edit.focused = focused;
        }
        let now = self.now_ms.max(0) as u64;
        let text = self.draft_text();
        stored |= self.drafts.tick(&mut self.storage, &plain, &text, now);
        stored |= self.store_unlisted();
        self.hold_pre_edit();
        self.send_sealed_drafts();
        // An idle window draws no frame: a timer wakes it when the draft is due.
        if let (Some(ms), Some(waker)) = (self.drafts.wake_in(now), self.waker.clone()) {
            let _ = std::thread::Builder::new().name("marionette-draft".into()).spawn(move || {
                std::thread::sleep(std::time::Duration::from_millis(ms + 5));
                waker();
            });
        }
        if stored {
            self.shell.board.dirty = true;
            self.save_storage();
        }
        switched
    }

    /// A chat that the user left before the session list had it got its draft in memory only, as
    /// nothing said whether it is encrypted. Its row says that now. True when the storage changed.
    fn store_unlisted(&mut self) -> bool {
        let mut stored = false;
        for id in std::mem::take(&mut self.unlisted) {
            match self.listed_row(&id) {
                None => self.unlisted.push(id),
                // `send_sealed_drafts` reads the list of the app.
                Some(row) if row.raw["sealed"] == true => self.seed_row(&id),
                Some(_) => stored |= self.drafts.listed(&mut self.storage, &id),
            }
        }
        stored
    }

    /// The draft of an encrypted chat goes to the backend, and comes back at the start
    /// (React `useSealedDrafts`).
    #[cfg(feature = "composer")]
    fn take_sealed_drafts(&mut self) {
        if self.drafts.has_sealed() {
            return;
        }
        let Some(kept) = self.shell.get(mn_composer::SEALED_DRAFTS).filter(|v| v["locked"] != true) else { return };
        let kept = kept["drafts"].as_object().cloned().unwrap_or_default();
        if let Some(text) = self.drafts.take_sealed(&kept, &self.edit.text) {
            let focused = self.edit.focused;
            self.edit = TextEdit::new(&text);
            self.edit.focused = focused;
        }
    }

    fn send_sealed_drafts(&mut self) {
        for body in self.sealed_posts() {
            let _ = self.cmds.send(Cmd::PostOnly { path: SEALED_DRAFT.into(), body });
        }
    }

    /// The posts to [`SEALED_DRAFT`] for the drafts of encrypted chats that changed.
    pub fn sealed_posts(&mut self) -> Vec<Value> {
        let open = self.draft_quotes();
        let sessions = &self.shell.sessions;
        let sealed = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(Value::as_bool) == Some(true));
        let changes = self.drafts.sealed_changes(&sealed, open.as_deref());
        changes.into_iter().map(|(id, draft)| serde_json::json!({"session": id, "draft": draft})).collect()
    }

    /// `resolveComposerAttachmentsOnSwitch`: each chat keeps its own images and files.
    fn swap_attachments(&mut self) {
        if self.pasted_for == self.shell.active {
            return;
        }
        let kept = std::mem::take(&mut self.pasted);
        let before = std::mem::replace(&mut self.pasted_for, self.shell.active.clone());
        #[cfg(feature = "composer")]
        if before.is_none() {
            mn_composer::mention::claim_draft_bodies(&mut self.shell);
        }
        // The files of a chat that had no session yet go with it.
        if before.is_none() && !kept.is_empty() {
            self.pasted = kept;
            return;
        }
        if !kept.is_empty() {
            self.pasted_kept.insert(before.unwrap_or_default(), kept);
        }
        self.pasted = self.pasted_kept.remove(self.pasted_for.as_deref().unwrap_or_default()).unwrap_or_default();
        self.upload_error = None;
    }

    /// Writes the draft that waits for its pause (the window closes).
    pub fn flush_drafts(&mut self) {
        self.keep_open_reply();
        self.hold_pre_edit();
        let sessions = &self.shell.sessions;
        let plain = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(Value::as_bool) != Some(true));
        let text = self.draft_text();
        let stored = match self.draft_quotes() {
            Some(quotes) => self.drafts.flush_with(&mut self.storage, &plain, &text, &quotes),
            None => self.drafts.flush(&mut self.storage, &plain),
        };
        self.send_sealed_drafts();
        if stored {
            self.shell.board.dirty = true;
            self.save_storage();
        }
    }

    /// The size of the whole app (the Electron View menu): one step is half a Chromium zoom level,
    /// and a level is a factor of 1.2.
    pub fn zoom(&self) -> f32 {
        1.2f32.powf(self.zoom_level() as f32 / 2.0)
    }

    fn zoom_level(&self) -> i32 {
        self.storage.get(ZOOM).and_then(|v| v.parse::<i32>().ok()).unwrap_or(0).clamp(-ZOOM_MOST, ZOOM_MOST)
    }

    /// Zoom In (1), Zoom Out (-1) or Actual Size (0). The size is there again at the next start.
    pub fn zoom_step(&mut self, dir: i32) {
        let next = if dir == 0 { 0 } else { (self.zoom_level() + dir).clamp(-ZOOM_MOST, ZOOM_MOST) };
        self.storage.insert(ZOOM.into(), next.to_string());
        self.shell.board.dirty = true;
        self.save_storage();
    }

    pub fn busy(&self, id: &str) -> bool {
        self.turns.get(id).is_some_and(|t| !t.ended())
    }

    pub fn open(&mut self, id: &str) {
        if self.shell.active.as_deref() == Some(id) {
            return;
        }
        // `handleSessionChange`: a switch drops the pilot setup that waits for a session.
        self.shell.local.remove(PENDING_MODEL);
        self.shell.local.remove(PENDING_REASONING);
        self.keep_pre_edit();
        // The words typed in a new chat wait for its session. They are no draft of this chat.
        if self.shell.active.is_none()
            && let Some(new) = &mut self.new_chat
        {
            new.typed = std::mem::take(&mut self.edit.text);
            self.set_composer("");
        }
        self.opened_from = self.shell.active.replace(id.to_owned());
        self.seed_row(id);
        self.cleared.remove(id);
        #[cfg(feature = "rail")]
        mn_rail::clear_unread(self, id);
        self.sync_drafts();
        self.edit_session_changed(Some(id));
        self.panel_fetched.clear();
        // A headless run without `--async` starts no worker: switch and load here, as the worker
        // does.
        if let Some(b) = self.sync_backend() {
            if let Err(e) = b.switch(id) {
                self.notice = Some(e);
            }
            match b.transcript(id) {
                Ok(rows) => self.load(id, &rows),
                Err(e) => self.notice = Some(e),
            }
            crate::fetch_wants_now(self, &b);
            return;
        }
        self.shell.local.insert(RAIL_SWITCHING.into(), Value::String(id.to_owned()));
        let _ = self.cmds.send(Cmd::Open(id.to_owned()));
    }

    /// The press of "New session" shows the new chat at once: no session is active, and that view
    /// is the empty chat with the composer. The backend makes the session behind it, and
    /// `on_created` puts it in the same place. A run with no worker makes no session.
    fn show_new_chat(&mut self) {
        let Some(from) = self.shell.active.clone().filter(|_| self.sync_backend().is_none()) else { return };
        self.keep_pre_edit();
        self.shell.active = None;
        #[cfg(feature = "statusbar")]
        {
            self.forget_usage();
            self.usage_for = None;
        }
        self.sync_drafts();
        let typed = self.new_chat.take().map(|new| new.typed).unwrap_or_default();
        self.set_composer(&typed);
        self.edit_session_changed(None);
        self.panel_fetched.clear();
        self.new_chat = Some(NewChat { from, send: None, typed: String::new() });
    }

    fn set_composer(&mut self, text: &str) {
        let focused = self.edit.focused;
        self.edit = TextEdit::new(text);
        self.edit.focused = focused;
    }

    /// Ends the new chat that the user left. The words typed in it go to chat `id`: its own
    /// session, else the chat from before.
    pub fn end_left_new_chat(&mut self, id: Option<&str>) {
        let Some(new) = self.new_chat.take().filter(|n| !n.typed.trim().is_empty()) else { return };
        let id = id.unwrap_or(&new.from);
        if self.shell.active.as_deref() == Some(id) {
            let text = if self.edit.text.is_empty() { new.typed } else { format!("{}\n\n{}", self.edit.text, new.typed) };
            return self.set_composer(&text);
        }
        let sessions = &self.shell.sessions;
        let plain = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(Value::as_bool) != Some(true));
        if !sessions.iter().any(|r| r.id == id) {
            self.unlisted.push(id.to_owned());
        }
        if self.drafts.append(&mut self.storage, &plain, id, &new.typed) {
            self.shell.board.dirty = true;
            self.save_storage();
        }
    }

    /// Did the user open another chat while the new one was not there yet?
    pub fn left_new_chat(&self) -> bool {
        self.new_chat.is_some() && self.shell.active.is_some()
    }

    /// The backend made no session: the chat from before shows again. A text that the user typed
    /// in the meantime goes after the draft of that chat.
    pub fn new_chat_failed(&mut self) {
        if self.left_new_chat() {
            return self.end_left_new_chat(None);
        }
        let Some(new) = self.new_chat.take() else { return };
        let draft = self.drafts.peek(&self.storage, &new.from).unwrap_or_default();
        if self.edit.text.trim().is_empty() {
            // Blanks would hide the draft of that chat.
            self.set_composer("");
        } else if !draft.is_empty() {
            self.set_composer(&format!("{draft}\n\n{}", self.edit.text));
        }
        self.open(&new.from);
    }

    /// The session of the new chat is here. The create made it the active session of the backend,
    /// with no rows, so the app posts no switch and reads no transcript (React
    /// `publishActiveSession`, `seededEmpty`).
    pub fn open_created(&mut self, id: &str) {
        #[cfg(feature = "browser")]
        if self.shell.active.is_none() {
            mn_browser::session_made(self, id);
        }
        let Some(new) = self.new_chat.take() else {
            // With no chat before, the user was in this one: the line about a file stays.
            let line = self.upload_error.take().filter(|_| self.shell.active.is_none());
            self.load(id, &[]);
            self.open(id);
            self.upload_error = self.upload_error.take().or(line);
            return;
        };
        self.shell.local.remove(PENDING_MODEL);
        self.shell.local.remove(PENDING_REASONING);
        self.load(id, &[]);
        self.shell.active = Some(id.to_owned());
        self.opened_from = None;
        // The line about a file that the new chat did not take stays with it.
        let line = self.upload_error.take();
        self.sync_drafts();
        self.upload_error = line;
        self.edit_session_changed(Some(id));
        self.panel_fetched.clear();
        self.send_when_open = new.send;
        self.fetch_wants();
        let _ = self.cmds.send(Cmd::Sessions);
    }

    /// Sends the text that the user sent before the session was there, when it did not change.
    pub fn follow_new_chat_send(&mut self, tx: &mut Tx) -> bool {
        let Some(text) = self.send_when_open.take() else { return false };
        if self.shell.active.is_some() && self.edit.text == text {
            self.composer_send(tx);
        }
        true
    }

    /// A session of another folder is not in the list of the app before that list loads again. Its
    /// row from a folder list or the session bank gives the header its title, and the composer and
    /// the draft store their session, at once.
    fn seed_row(&mut self, id: &str) {
        if self.shell.sessions.iter().any(|r| r.id == id) {
            return;
        }
        let row = self.listed_row(id);
        self.shell.sessions.extend(row);
    }

    /// The row of session `id` in the list of the app, a folder list or the session bank.
    fn listed_row(&self, id: &str) -> Option<marionette_ui::SessionInfo> {
        self.shell.sessions.iter().find(|r| r.id == id).cloned().or_else(|| {
            self.shell.get.iter().filter(|(k, _)| k.starts_with("/api/sessions")).find_map(|(_, v)| {
                let rows = v.as_array().or_else(|| v["sessions"].as_array()).or_else(|| v["items"].as_array())?;
                rows.iter().find(|r| r["id"] == id).and_then(marionette_ui::SessionInfo::from_api)
            })
        })
    }

    /// Stores display rows of `id` as its transcript. An open turn keeps its live transcript:
    /// the reload after the turn ends merges, so rows that did not change keep their state.
    pub fn load(&mut self, id: &str, display: &[Value]) {
        // An empty reply over a chat with stored rows is a read that came too early
        // (`keep_warm_with_notice`): the rows stay.
        if display.is_empty() && self.edits.has_users(id) && self.talks.borrow().get(id).is_some_and(|t| !t.messages.is_empty()) {
            self.loaded(id);
            return;
        }
        self.rows.insert(id.to_owned(), display.len());
        self.note_user_rows(id, display);
        self.note_user_files(id, display);
        self.models.insert(id.to_owned(), last_model(display));
        // A drain that waits for this read starts now: the next turn takes its ids from `rows`.
        self.loaded(id);
        if self.busy(id) {
            return;
        }
        let kept = self.with_terminals(id, display);
        let mut fresh = parse_messages(&messages_page(id, kept.as_deref().unwrap_or(display)));
        if let Some((from, _)) = self.cleared.get(id) {
            fresh.retain(|m| m.id() >= from.as_str());
        }
        // A queued prompt that ran in the same stream gave local rows ids that the backend
        // numbers in another way: the read replaces them, so no row shows twice.
        let rebuild = self.take_rebuild(id);
        use session_view_next::turns::{fold_keys, open_folds, open_keys};
        let mut open = self.talks.borrow().get(id).and_then(|t| open_folds(self, &t.messages));
        if let (Some(open), Some(stored)) = (&mut open, self.renamed.remove(id)) {
            open.rename(&stored);
        }
        let mut talks = self.talks.borrow_mut();
        match talks.get_mut(id) {
            Some(t) if !rebuild => t.merge(fresh),
            _ => _ = talks.insert(id.to_owned(), Transcript::new(id.to_owned(), fresh)),
        }
        drop(talks);
        let keys = open.and_then(|open| self.talks.borrow().get(id).map(|t| fold_keys(self, &open, &t.messages)));
        open_keys(self, keys.unwrap_or_default());
    }

    /// `Action::Say`: a local assistant row at the end of the active chat. A load keeps it.
    pub(crate) fn say(&mut self, text: &str) {
        self.local_row("assistant", text);
    }

    /// A row of the active chat that the backend does not store: a typed slash command
    /// (`role` `user`) or its reply.
    pub fn local_row(&mut self, role: &str, text: &str) {
        let Some(id) = self.shell.active.clone().filter(|_| !text.trim().is_empty()) else { return };
        self.said += 1;
        let now = wall_ms();
        let row_id = format!("msg_{id}_{LOCAL_ROW}_{now}_{:06}", self.said);
        let row = serde_json::json!({"type": "message", "role": role, "text": text, "ts": now, "id": row_id, "_local": true});
        let page = messages_page(&id, std::slice::from_ref(&row));
        let mut shown = page["data"][0].clone();
        shown["id"] = Value::String(row_id);
        // The turn that the row ends: the last prompt that the backend knows.
        let at = self.stored_prompts(&id).checked_sub(1);
        self.terminals.entry(id.clone()).or_default().push((at, row));
        // A read numbers the row in another way.
        self.rebuild_next(&id);
        let mut talks = self.talks.borrow_mut();
        let t = talks.entry(id.clone()).or_insert_with(|| Transcript::new(id, Vec::new()));
        if let Some(m) = parse_message(&shown) {
            t.merge(vec![m]);
        }
    }

    /// The prompts of `id` that the backend stores, with those that a clear hides.
    fn stored_prompts(&self, id: &str) -> usize {
        use opencode_kit::model::Message;
        let shown = self.talks.borrow().get(id).map_or(0, |t| t.messages.iter().filter(|m| matches!(m, Message::User { id, .. } if !id.contains(LOCAL_ROW))).count());
        shown + self.cleared.get(id).map_or(0, |c| c.1)
    }

    /// `harness-clear-transcript`: the shown rows go, and the backend keeps the session. A turn
    /// that runs goes on under the clear. The rows come back when the chat opens again.
    fn clear_shown(&mut self, id: &str) {
        self.terminals.remove(id);
        let hidden = self.stored_prompts(id);
        let from = match self.turns.get(id).filter(|t| !t.ended()) {
            Some(turn) => turn.reply().to_owned(),
            // The ids of the next row start with its index.
            None => format!("msg_{id}_{:06}", self.rows.get(id).copied().unwrap_or(0)),
        };
        if let Some(t) = self.talks.borrow_mut().get_mut(id) {
            // A "Compact now" row sorts after each stored row, so its id says nothing of its time.
            t.messages.retain(|m| m.id() >= from.as_str() && !m.id().contains(LOCAL_ROW) && !m.id().contains("_compact_"));
        }
        self.cleared.insert(id.to_owned(), (from, hidden));
        self.rebuild_next(id);
    }

    /// The display rows of `id` with its kept turn end chips, or `None` when it has none.
    fn with_terminals(&mut self, id: &str, display: &[Value]) -> Option<Vec<Value>> {
        let list = self.terminals.get_mut(id).filter(|l| !l.is_empty())?;
        Some(with_terminals(list, display))
    }

    /// Applies one SSE frame of session `id`'s open turn.
    pub fn frame(&mut self, id: &str, frame: &Value) -> bool {
        if self.shell.active.as_deref() == Some(id) {
            crate::dock::on_frame(&mut self.shell, frame);
        }
        if crate::sends::accepts(frame) {
            self.send_accepted(id);
        }
        // A frame that changes the workspace (`notifyWorkspaceMutated` in `streamEventHandler.ts`):
        // open editors reload or flag a conflict, and the open board panels (Files, Git) fetch
        // their data again.
        if let Some(path) = Shell::frame_mutation(frame) {
            self.shell.mutated(path);
            self.panel_fetched.clear();
        }
        // A background job gave its result in this turn: the pilot goes on when the turn ends.
        if frame["kind"] == "pilot_resume" {
            self.pilot_resume(id);
            return false;
        }
        // A worker patch waits for its review: the Review card opens over the running turn.
        if frame["kind"] == "pending_review" && self.shell.active.as_deref() == Some(id) {
            self.review_landed();
        }
        #[cfg(feature = "timeline")]
        if frame["kind"] == "action_result" || frame["kind"] == "swarm_result" {
            self.publish_plan(&frame["data"]);
        }
        self.follow_relocation(id, frame);
        self.carry_frame(id, frame);
        if frame["kind"] == "compaction" {
            self.context_changed(id);
        }
        // The Depth chip of the status bar (`publishTaskProfile`).
        #[cfg(feature = "statusbar")]
        if frame["kind"] == "task_profile" {
            self.shell.local.insert(format!("{}{id}", mn_statusbar::TASK_PROFILE), frame["data"].clone());
            return true;
        }
        // The turn read a waiting message: it joins the reply.
        if frame["kind"] == "steer" {
            let d = &frame["data"];
            self.steer_read(d["input_id"].as_str().unwrap_or(""));
            if let Some(list) = d["attachments"].as_array().filter(|l| !l.is_empty()) {
                self.read_files(marionette_wire::steer_live_files_id(id, d["input_id"].as_str().unwrap_or("")), list);
            }
            if self.shell.active.as_deref() == Some(id) {
                self.refresh_queue();
            }
        }
        if frame["kind"] == "queued_prompt" {
            self.queued_prompt(id, frame);
            return true;
        }
        let now = wall_ms();
        let Some(turn) = self.turns.get_mut(id) else {
            return false;
        };
        let was_open = !turn.ended();
        let events = turn.frame(frame, now);
        // The turn end (React: `status` becomes `done` at `assistant_done`, `error` at an error
        // frame): the turn-end effects, one time for each turn.
        if was_open && turn.ended() {
            let end = if frame["kind"] == "assistant_done" { crate::notify::End::Done } else { crate::notify::End::Error };
            let reply = turn.reply().to_owned();
            // The failure of the turn, or none (`paintTurnSettle`).
            let failure = turn.terminal().filter(|t| t["state"] == "error").and_then(|t| t["text"].as_str()).map(str::to_owned);
            self.notify.turn_end(&self.shell, &reply, end);
            self.carry_turn_end(id);
            self.turn_settled(id, failure.as_deref());
        }
        let mut talks = self.talks.borrow_mut();
        let Some(t) = talks.get_mut(id) else {
            return false;
        };
        let mut changed = false;
        for (ty, body) in events {
            changed |= t.apply(ty, &body, now);
        }
        drop(talks);
        if frame["kind"] == "assistant_done" && frame["data"]["terminal"] != false {
            self.plan_ready(id);
        }
        changed
    }

    /// The pilot opened a project or moved its session (`harness-session-relocated`): the config,
    /// the folders and the session lists load again now, and the rail shows the new folder open.
    fn follow_relocation(&mut self, id: &str, frame: &Value) {
        let d = &frame["data"];
        let Some(call) = d["id"].as_str().filter(|c| !c.is_empty()) else { return };
        if frame["kind"] == "action_start" {
            if matches!(d["kind"].as_str(), Some("open_project" | "relocate_session")) {
                self.relocates.insert(call.to_owned(), d["goal"].as_str().unwrap_or_default().trim().to_owned());
            }
            return;
        }
        if frame["kind"] != "action_result" {
            return;
        }
        let Some(goal) = self.relocates.remove(call) else { return };
        let failed = match &d["error"] {
            Value::Null | Value::Bool(false) => false,
            Value::String(e) => !e.is_empty(),
            _ => true,
        };
        if failed {
            return;
        }
        self.refetch();
        self.read_diagnostics();
        let _ = self.cmds.send(Cmd::Sessions);
        // `workspaceRootFromActionResult`.
        let root = ["workspace_root", "path", "repo"].iter().find_map(|k| d[*k].as_str().map(str::trim).filter(|p| !p.is_empty())).unwrap_or(&goal).to_owned();
        if root.is_empty() || root == "(workspace root)" || self.shell.active.as_deref() != Some(id) {
            return;
        }
        // The keys of `features/rail` (`TAB`, `OPEN`).
        self.act(Action::Local("storage:pmharness.leftRail.tab".into(), "projects".into()));
        let mut open = self.shell.local("rail.open").cloned().filter(Value::is_object).unwrap_or_else(|| serde_json::json!({}));
        open[root.as_str()] = true.into();
        self.act(Action::Local("rail.open".into(), open));
    }

    /// Settles session `id`'s turn when its stream closed, then reloads it from the backend. The
    /// reload does not switch the backend: the session can be in the background.
    pub fn stream_end(&mut self, id: &str, err: Option<String>) {
        let stopped = self.user_stopped(id);
        if let Some(turn) = self.turns.get_mut(id) {
            // A stream that failed before the turn ended: React `onError` sets `status` to
            // `error`. A stream that closed with no error and no end (a Stop) has no effects.
            if !turn.ended() && err.is_some() {
                let reply = turn.reply().to_owned();
                self.notify.turn_end(&self.shell, &reply, crate::notify::End::Error);
            }
        }
        self.end_turn_now(id, stopped);
        // The input is in the composer again: its row and its end chip go with the next read.
        if self.send_ended(id) {
            if let Some(list) = self.terminals.get_mut(id) {
                list.pop_if(|(at, _)| at.is_none());
            }
            self.rebuild_next(id);
        }
        if let Some(e) = err
            && !self.blocked(&e)
        {
            self.notice = Some(crate::failures::stream_text(&e));
        }
        self.stream_fence(id);
        // `maybeRunQueuedResume` runs before `maybeDrainQueue`.
        let resume = self.resume_follows(id);
        // A stream that ran a queued prompt keeps its live rows, as React: the backend stores no
        // row for that prompt, so a read now would take its bubble away.
        let reload = !self.kept_live(id) || resume;
        if reload {
            let _ = self.cmds.send(Cmd::Reload(id.to_owned()));
        }
        let _ = self.cmds.send(Cmd::Sessions);
        // An approval that landed while the turn ran retries its command now
        // (`maybeRunApprovedCommandRetry` in `closeStream`). The queue waits for that turn: a
        // drain would take its stream.
        #[cfg(feature = "timeline")]
        crate::approval::run_retry(self, id);
        if resume {
            self.wait_for_load(id);
        } else {
            self.maybe_drain(id, reload);
        }
    }

    /// Ends the live turn of `id` in the timeline, with its end chip.
    pub(crate) fn end_turn_now(&mut self, id: &str, stopped: bool) {
        let now = wall_ms();
        if let Some(turn) = self.turns.get_mut(id) {
            let events = turn.abort(now, stopped);
            if let Some(t) = self.talks.borrow_mut().get_mut(id) {
                for (ty, body) in events {
                    t.apply(ty, &body, now);
                }
            }
        }
        if let Some(row) = self.turns.get(id).and_then(|t| t.terminal()).cloned() {
            self.terminals.entry(id.to_owned()).or_default().push((None, row));
        }
        self.drop_turn(id);
    }

    /// The context of chat `id` changed: the chip of the open chat reads its numbers now.
    pub(crate) fn context_changed(&mut self, id: &str) {
        #[cfg(feature = "composer")]
        if self.shell.active.as_deref() == Some(id) {
            self.context_left = CONTEXT_AFTER;
        }
    }

    /// Forgets the live turn, and keeps the stored ids of its calls for the next load.
    pub(crate) fn drop_turn(&mut self, id: &str) {
        self.context_changed(id);
        if let Some(turn) = self.turns.remove(id) {
            self.renamed.insert(id.to_owned(), turn.renamed().collect());
        }
    }

    /// The pilot model of session `id`: `driver` of its config reply (React `config.driver`).
    pub(crate) fn driver(&self, id: &str) -> String {
        let mut configs = self.shell.get.iter().filter(|(k, _)| k.starts_with("/api/config")).map(|(_, v)| v);
        let own = configs.clone().find(|v| v["session_id"] == id);
        own.or_else(|| configs.find(|v| v["session_id"].as_str().is_none_or(str::is_empty)))
            .and_then(|v| v["driver"].as_str())
            .unwrap_or_default()
            .to_owned()
    }

    /// Starts a turn: adds the prompt to the timeline at once and asks the backend to run it.
    /// Returns the local id of the user message.
    pub fn start_turn(&mut self, id: &str, text: &str) -> String {
        self.start_turn_with(id, text, None)
    }

    /// `start_turn` with the literal text of the input (`original_text`). The timeline shows the
    /// literal text, so quote items show as quote blocks at once.
    pub fn start_turn_with(&mut self, id: &str, text: &str, literal: Option<&str>) -> String {
        self.start_turn_images(id, TurnMode::Chat, text, literal, Sent::default(), String::new())
    }

    /// The mode of the next prompt: the Auto and Plan buttons of the composer.
    pub fn turn_mode(&self) -> TurnMode {
        use marionette_ui::shell::{MODE_AUTO, MODE_PLAN, TURN_MODE};
        match self.shell.local(TURN_MODE).and_then(Value::as_str) {
            Some(MODE_AUTO) => TurnMode::Auto,
            Some(MODE_PLAN) => TurnMode::Plan,
            _ => TurnMode::Chat,
        }
    }

    /// `onSetAuto` and `onSetPlan`: a press on the mode that is on turns it off, and one mode
    /// ends the other.
    fn toggle_mode(&mut self, mode: &str) {
        use marionette_ui::shell::TURN_MODE;
        if self.shell.local(TURN_MODE).and_then(Value::as_str) == Some(mode) {
            self.shell.local.remove(TURN_MODE);
        } else {
            self.shell.local.insert(TURN_MODE.into(), mode.into());
        }
    }

    /// [`Self::start_turn_with`] with the attachments of the turn. The new user message shows
    /// them at once (React's echo row has `images` and `documents`).
    pub fn start_turn_images(&mut self, id: &str, mode: TurnMode, text: &str, literal: Option<&str>, sent: Sent, retry_key: String) -> String {
        self.plan_turn(id, mode);
        let shown = literal.unwrap_or(text);
        let mid = self.begin_turn(id, shown);
        self.note_model_text(&mid, shown, text);
        if !sent.echo.is_empty() {
            opencode_kit::model::set_user_files(&mid, sent.echo);
        }
        let generation = self.next_stream(id);
        self.stream_heard(id);
        let _ = self.cmds.send(Cmd::Send {
            session: id.to_owned(),
            generation,
            mode,
            text: text.to_owned(),
            literal: literal.map(str::to_owned),
            images: sent.images,
            documents: sent.documents,
            retry_key,
        });
        self.rows_due = Some(None);
        mid
    }

    /// The key of an input with this payload (`inputRetryKeys.forPayload`).
    pub fn retry_key(&mut self, session: &str, sub: &crate::quotes::Submission, sent: &Sent) -> String {
        let payload = serde_json::json!([sub.text, sub.literal, sent.images, sent.documents, self.driver(session)]);
        self.retry_keys.for_payload(session, &payload)
    }

    /// The attachments of the composer. They leave the composer.
    pub fn take_images(&mut self) -> Sent {
        self.upload_error = None;
        let mut sent = Sent::default();
        for p in std::mem::take(&mut self.pasted) {
            if p.is_image() {
                sent.images.push(p.path.clone());
            } else if p.path.starts_with("input:") {
                // A document of a stored input (`receiptDraft`): the backend has it already.
                sent.documents.push(serde_json::json!({"ref": p.path, "name": p.name}));
            } else {
                sent.documents.push(serde_json::json!({"path": p.path, "name": p.name}));
            }
            sent.echo.push(Attachment { mime: p.mime, name: p.name, bytes: p.bytes, media: None });
        }
        sent
    }

    /// The attachments of the user rows of a loaded transcript (`displayAttachments`): files show
    /// at once, and each image reads its bytes through `/api/image`.
    fn note_user_files(&mut self, id: &str, display: &[Value]) {
        for (index, row) in display.iter().enumerate() {
            if row["type"] != "message" || row["role"] != "user" {
                continue;
            }
            let Some(list) = row["attachments"].as_array().filter(|l| !l.is_empty()) else { continue };
            let mid = if row["steer"] == true { marionette_wire::steer_files_id(id, index) } else { marionette_wire::user_id(id, index) };
            self.read_files(mid, list);
        }
    }

    /// Gives the user row `mid` the stored attachments of `list` (`{"kind", "ref", "name"}`).
    pub(crate) fn read_files(&mut self, mid: String, list: &[Value]) {
        {
            let known = self.user_files.contains_key(&mid);
            if !known && !opencode_kit::model::user_files(&mid).is_empty() {
                return;
            }
            let (mut images, mut files, mut documents) = (Vec::new(), Vec::new(), Vec::new());
            let empty = || std::sync::Arc::from([]);
            for a in list {
                let name = a["name"].as_str().unwrap_or("").to_owned();
                match (a["kind"].as_str(), a["ref"].as_str()) {
                    (Some("image"), Some(r)) if !r.is_empty() => {
                        images.push(image_path(r));
                        let name = if name.is_empty() { "image".into() } else { name };
                        files.push(Attachment { mime: "image/png".into(), name, bytes: empty(), media: None });
                    }
                    (Some("document"), _) if !name.is_empty() => {
                        let mime = mn_composer::attach::document_mime(&name).to_owned();
                        documents.push(Attachment { mime, name, bytes: empty(), media: None });
                    }
                    _ => {}
                }
            }
            if !known {
                files.extend(documents);
                self.user_files.insert(mid.clone(), files);
                self.show_user_files(&mid);
            }
            // The images that are not here and that no read brings.
            for (slot, path) in images.into_iter().enumerate() {
                if self.user_files[&mid].get(slot).is_none_or(|f| !f.bytes.is_empty()) {
                    continue;
                }
                let rows = self.user_image_reads.entry(path.clone()).or_default();
                if rows.iter().any(|(m, s)| *m == mid && *s == slot) {
                    continue;
                }
                rows.push((mid.clone(), slot));
                // One read serves each row that waits for this image.
                if rows.len() == 1 {
                    let _ = self.cmds.send(Cmd::GetBytes(path));
                }
            }
        }
    }

    /// Gives the timeline the files of `mid` that are here.
    fn show_user_files(&self, mid: &str) {
        let files: Vec<_> = self.user_files.get(mid).into_iter().flatten().filter(|f| !f.is_image() || !f.bytes.is_empty()).cloned().collect();
        if !files.is_empty() {
            opencode_kit::model::set_user_files(mid, files);
        }
    }

    /// A new backend connection: the replies of the old one do not come any more.
    pub fn read_images_again(&mut self) {
        self.image_tries.clear();
        let paths: std::collections::BTreeSet<String> = self.user_image_reads.keys().cloned().chain(self.composer_image_reads()).collect();
        for path in paths {
            let _ = self.cmds.send(Cmd::GetBytes(path));
        }
    }

    /// The reads of the stored images in the composers (the edit of a queued prompt) that did not
    /// come yet.
    fn composer_image_reads(&self) -> impl Iterator<Item = String> + '_ {
        self.pasted.iter().chain(self.pasted_kept.values().flatten()).filter(|p| p.is_image() && p.bytes.is_empty()).map(|p| image_path(&p.path))
    }

    /// `flashUploadError`: the line shows for 6 s. An idle window draws no frame, so a timer
    /// wakes it when the line goes.
    fn flash_upload_error(&mut self, msg: String) {
        self.upload_error = Some((msg, wall_ms()));
        if let Some(waker) = self.waker.clone() {
            let _ = std::thread::Builder::new().name("marionette-upload-error".into()).spawn(move || {
                std::thread::sleep(std::time::Duration::from_millis(UPLOAD_ERROR_MS as u64 + 5));
                waker();
            });
        }
    }

    /// The bytes of an image of a loaded user row: it joins the files of its message.
    pub fn on_user_image(&mut self, path: &str, res: &Result<marionette_client::Bytes, String>) {
        let Ok(bytes) = res else {
            self.retry_user_image(path);
            return;
        };
        self.image_tries.remove(path);
        let mime = if bytes.kind.starts_with("image/") { bytes.kind.split(';').next().unwrap_or("image/png").to_owned() } else { "image/png".into() };
        let data: std::sync::Arc<[u8]> = std::sync::Arc::from(bytes.data.as_slice());
        // A stored image in the composer (the edit of a queued prompt): its thumbnail comes.
        for p in self.pasted.iter_mut().chain(self.pasted_kept.values_mut().flatten()) {
            if p.is_image() && p.bytes.is_empty() && image_path(&p.path) == path {
                *p = mn_composer::attach::Pasted::new(p.path.clone(), p.name.clone(), mime.clone(), data.clone());
            }
        }
        for (mid, slot) in self.user_image_reads.remove(path).unwrap_or_default() {
            if let Some(f) = self.user_files.get_mut(&mid).and_then(|f| f.get_mut(slot)) {
                f.mime = mime.clone();
                f.bytes = data.clone();
                self.show_user_files(&mid);
            }
        }
    }

    /// A failed read of a stored image (`transcriptImageRetry.ts`): 5 more tries, each after a
    /// longer wait. After the last one, the next load of the chat starts again.
    fn retry_user_image(&mut self, path: &str) {
        const WAITS: [u64; 5] = [200, 500, 1000, 2000, 4000];
        if !self.user_image_reads.contains_key(path) && !self.composer_image_reads().any(|p| p == path) {
            self.image_tries.remove(path);
            return;
        }
        let tries = self.image_tries.entry(path.to_owned()).or_default();
        let Some(wait) = WAITS.get(*tries).copied() else {
            self.image_tries.remove(path);
            self.user_image_reads.remove(path);
            return;
        };
        *tries += 1;
        let (cmds, path) = (self.cmds.clone(), path.to_owned());
        std::thread::spawn(move || {
            std::thread::sleep(std::time::Duration::from_millis(wait));
            let _ = cmds.send(Cmd::GetBytes(path));
        });
    }

    /// The reply of an upload (`handlePaste`): a saved image joins the tray, unless the session
    /// changed while it uploaded.
    pub fn on_uploaded(&mut self, tag: u64, res: Result<serde_json::Value, String>) {
        let Some(up) = self.uploads.remove(&tag) else { return };
        if self.shell.active.as_deref() != Some(up.session.as_str()) {
            return;
        }
        let res = res.and_then(|v| {
            let first = v["saved"].get(0).ok_or_else(|| "Upload failed".to_owned())?;
            let path = first["path"].as_str().ok_or_else(|| "Upload failed".to_owned())?.to_owned();
            Ok((path, first["name"].as_str().unwrap_or(&up.name).to_owned()))
        });
        let images = self.pasted.iter().filter(|p| p.is_image()).count();
        match res {
            Ok((path, name)) if up.document || images < mn_composer::attach::MAX_IMAGES => {
                self.pasted.push(mn_composer::attach::Pasted::new(path, name, up.mime.to_owned(), up.bytes));
            }
            Ok(_) => {}
            // `uploadErrorMessage`: the server's own words, else the generic line.
            Err(e) => {
                let said = e.split_once("HTTP ").and_then(|(_, r)| r.split_once(": ")).map(|(_, m)| m.trim()).filter(|m| !m.is_empty() && *m != "Upload failed");
                let fallback = if up.document { "File upload failed" } else { "Image upload failed" };
                self.flash_upload_error(said.map_or(fallback.to_owned(), str::to_owned));
            }
        }
    }

    /// The card ids that the timeline of `id` has: a new turn must not use one again.
    pub(crate) fn shown_cards(&self, id: &str) -> Vec<String> {
        use opencode_kit::model::{Message, Part};
        let talks = self.talks.borrow();
        let parts = talks.get(id).into_iter().flat_map(|t| &t.messages).filter_map(|m| match m {
            Message::Assistant(a) => Some(&a.parts),
            _ => None,
        });
        parts.flatten().filter_map(|p| if let Part::Tool(tool) = p { Some(tool.id.to_string()) } else { None }).collect()
    }

    /// Adds the prompt `text` to the timeline and opens a live turn for the frames of a stream
    /// that runs it. Returns the local id of the user message.
    pub fn begin_turn(&mut self, id: &str, text: &str) -> String {
        let at = self.rows.get(id).copied().unwrap_or(0);
        // A second turn of the same stream (a queued prompt) gets the next ids.
        self.rows.insert(id.to_owned(), at + 2);
        let mid = user_id(id, at);
        // The row can have the id of a prompt that an edit took away: its files go.
        if self.user_files.remove(&mid).is_some() || !opencode_kit::model::user_files(&mid).is_empty() {
            opencode_kit::model::set_user_files(&mid, Vec::new());
        }
        let reply = reply_id(id, at + 1);
        self.notify.turn_began(&reply);
        let turn = Turn::new(id, reply).with_model(self.driver(id)).with_cards(self.shown_cards(id));
        let now = wall_ms();
        let (ty, body) = turn.prompt(&mid, text, now);
        let mut talks = self.talks.borrow_mut();
        let t = talks
            .entry(id.to_owned())
            .or_insert_with(|| Transcript::new(id.to_owned(), Vec::new()));
        let seen = Seen::of(t);
        // React's echo row carries `config.driver`, so the switch row shows before the reply.
        let row = serde_json::json!({"model": self.driver(id), "ts": now});
        let last = self.models.entry(id.to_owned()).or_default();
        if let Some(switch) = model_switch(last, model_switch_id(id, at), &row).as_ref().and_then(parse_message) {
            t.merge(vec![switch]);
        }
        t.apply(ty, &body, now);
        // The first prompt of a chat flies in from the composer. A glow start there would settle it.
        if seen.is_some() && self.shell.active.as_deref() == Some(id) {
            self.arrivals.landed(seen.as_ref(), t, self.clock);
        }
        drop(talks);
        self.turns.insert(id.to_owned(), turn);
        #[cfg(feature = "timeline")]
        {
            self.turn_began(id);
            self.plan_is_old(id);
        }
        mid
    }
}

impl TimelineHost for Host {
    fn knobs(&self) -> &Knobs {
        &self.knobs
    }
    #[cfg(feature = "timeline")]
    fn timeline_detail(&self) -> session_view_next::detail::Detail {
        use marionette_ui::chat_work::ChatWork;
        let work = ChatWork::of(&self.shell);
        // Find in chat goes to the row of a match, so its texts stand in the chat while the bar is open.
        session_view_next::work_detail(work == ChatWork::Steps, work == ChatWork::Answer && !self.mn().find.open)
    }
    #[cfg(all(feature = "jobs", feature = "timeline"))]
    fn swarm_workers(&self, key: &str, running: bool) -> Option<session_view_next::receipts::SwarmWorkers> {
        let mut wants = self.swarm_wants.borrow_mut();
        if wants.get(key) != Some(&running) {
            wants.insert(key.to_owned(), running);
        }
        crate::swarm_workers::read(&self.shell, key)
    }
    #[cfg(feature = "timeline")]
    fn trace_id(&self) -> String {
        self.shell.correlation.clone()
    }
    #[cfg(all(feature = "jobs", feature = "timeline"))]
    fn tool_row_action_version(&self, id: &str) -> u64 {
        if id.starts_with("swr-") || id.starts_with("swp-") { crate::swarm_workers::version(&self.shell) } else { 0 }
    }
    fn on_timeline_selection_change(s: &mut Self, change: &rune::SelectionChange, tx: &mut Tx) {
        s.quote_selection(change, tx);
    }
    #[cfg(feature = "timeline")]
    fn approval_card(&self, session: &str, _hash: &str, base: crate::sv::approval::ApprovalCard) -> crate::sv::approval::ApprovalCard {
        self.approvals.card(session, base)
    }
    /// `focusReviewTabAndRefresh`: open the Review card.
    #[cfg(feature = "timeline")]
    fn open_review(&mut self, tx: &mut Tx) {
        tx.instant();
        self.act(Action::Board(marionette_ui::BoardOp::Open("review".into())));
    }
    /// `focusSettingsPage(page)`.
    #[cfg(feature = "timeline")]
    fn open_settings_page(&mut self, page: &str, tx: &mut Tx) {
        tx.instant();
        #[cfg(feature = "settings")]
        marionette_ui::settings::focus_page(self, page);
        #[cfg(not(feature = "settings"))]
        let _ = page;
    }
    #[cfg(feature = "timeline")]
    fn open_child_session(s: &mut Self, id: &str, _tx: &mut Tx) {
        s.act(Action::OpenSession(id.to_owned()));
    }
    #[cfg(feature = "timeline")]
    fn decide_approval(s: &mut Self, session: &str, row: &Value, decision: crate::sv::approval::Decision, _tx: &mut Tx) {
        crate::approval::decide(s, session, row, decision);
    }
    #[cfg(feature = "timeline")]
    fn content_width(&self) -> f32 {
        column_fit().0
    }
    #[cfg(feature = "timeline")]
    fn column_end_pad(&self) -> f32 {
        column_fit().1
    }
    #[cfg(feature = "timeline")]
    fn table_room(&self) -> Option<f32> {
        table_room()
    }
    fn clock(&self) -> f64 {
        self.clock
    }
    fn now_ms(&self) -> i64 {
        self.now_ms
    }
    fn active_session_id(&self) -> Option<&str> {
        self.shell.active.as_deref()
    }
    fn with_transcript<R>(&self, session: &str, f: impl FnOnce(&Transcript) -> R) -> Option<R> {
        self.talks.borrow().get(session).map(f)
    }
    fn is_session_live(&self, session: &str) -> bool {
        self.busy(session) || self.carries_on(session)
    }
    fn is_session_executing(&self, session: &str) -> bool {
        self.busy(session)
    }
    fn subagents_awaited(&self, session: &str) -> usize {
        usize::from(self.carries_on(session))
    }
    fn fold_user_messages(&self) -> bool {
        true
    }
    fn smooth_timeline(&self) -> bool {
        true
    }
    fn user_glow_at(&self, id: &str) -> Option<f64> {
        self.arrivals.glow_at(id)
    }
    #[cfg(feature = "timeline")]
    /// "Edit message" (`handleEditMessage`): the rewind, the cut and the edit bar
    /// (`crate::edit`).
    fn edit_user_message(&mut self, session: &str, id: &str, body: &str, tx: &mut Tx) {
        self.edit_message(session, id, body, tx);
    }
    #[cfg(feature = "timeline")]
    fn prompt_text(&self, id: &str) -> Option<String> {
        self.model_text(id)
    }
    /// `onRegenerate`: sends the last prompt again. It rewinds nothing, and the draft stays.
    #[cfg(feature = "timeline")]
    fn regenerate_reply(&mut self, session: &str, prompt_id: &str, prompt: &str, tx: &mut Tx) {
        use opencode_kit::model::Message;
        let last = self.talks.borrow().get(session).is_some_and(|t| t.messages.iter().rev().find(|m| matches!(m, Message::User { .. })).is_some_and(|m| m.id() == prompt_id));
        if !last || self.shell.active.as_deref() != Some(session) || self.send_gate(tx) || self.busy(session) || self.draining(session) {
            return;
        }
        self.input_released(session);
        self.edit_sent(tx);
        let text = self.model_text(prompt_id).unwrap_or_else(|| marionette_wire::quoted::without_layout_marks(prompt));
        let literal = Some(prompt).filter(|p| *p != text);
        let mid = self.start_turn_images(session, self.turn_mode(), &text, literal, Sent::default(), String::new());
        land(self, session, &mid, "prompt", tx);
    }
    /// "Open in system browser" of the link menu. [`open_url`] reads a lowercase scheme.
    #[cfg(feature = "timeline")]
    fn open_external(&mut self, url: &str, tx: &mut Tx) {
        let url = url.trim();
        let url = url.split_once(':').map_or(url.to_owned(), |(scheme, rest)| format!("{}:{rest}", scheme.to_ascii_lowercase()));
        self.act(Action::OpenUrl(url));
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn focus_composer(&mut self, tx: &mut Tx) {
        crate::focus_composer(tx);
    }
    #[cfg(feature = "timeline")]
    fn code_wrap_overrides(&self) -> Option<&HashMap<String, bool>> {
        Some(&self.code_wrap)
    }
    #[cfg(feature = "timeline")]
    fn set_code_wrap_override(&mut self, key: String, wrap: Option<bool>) {
        match wrap {
            Some(wrap) => self.code_wrap.insert(key, wrap),
            None => self.code_wrap.remove(&key),
        };
    }
    #[cfg(feature = "timeline")]
    fn reduced_motion(&self) -> bool {
        self.reduced_motion.get()
    }
    /// The project folder of the session (`workspace_root || repo`).
    #[cfg(feature = "timeline")]
    fn session_directory(&self, session: &str) -> Option<&str> {
        let row = self.shell.sessions.iter().find(|r| r.id == session)?;
        let root = row.raw.get("workspace_root").and_then(Value::as_str).unwrap_or("");
        [root, &row.repo].into_iter().map(str::trim).find(|r| !r.is_empty())
    }
    #[cfg(feature = "timeline")]
    fn plan(&self, session: &str) -> Option<crate::sv::mn::plan::PlanData> {
        self.plan_data(session)
    }
    #[cfg(feature = "timeline")]
    fn waiting_steers(&self, session: &str) -> Vec<crate::sv::turns::Waiting> {
        self.unread_steers(session)
    }
    #[cfg(feature = "timeline")]
    fn send_steer_now(&mut self, id: &str, tx: &mut Tx) {
        self.queue_send_now(id);
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn take_back_steer(&mut self, id: &str, tx: &mut Tx) {
        Host::take_back_steer(self, id, tx);
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn dismiss_plan(&mut self, session: &str, tx: &mut Tx) {
        self.plan_dismiss(session);
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn open_nested_session(&mut self, child: &str, tx: &mut Tx) {
        self.open(child);
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn wait_hint(&self, session: &str) -> Option<String> {
        self.wait_line(session)
    }
    #[cfg(feature = "timeline")]
    fn secret_request_state(&self, session: &str, id: &str) -> Option<crate::sv::mn::secret_card::SecretState> {
        self.secret_state(&crate::sv::mn::secret_card::request_key(session, id))
    }
    #[cfg(feature = "timeline")]
    fn answer_secret_request(&mut self, req: crate::sv::mn::secret_card::SecretRequest, value: Option<String>, tx: &mut Tx) {
        self.answer_secret(req, value);
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn run_command(&mut self, command: &str, tx: &mut Tx) {
        self.run_in_terminal(command);
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn goal_opens(kind: &str, goal: &str) -> bool {
        marionette_ui::links::goal_kind(kind, goal) != marionette_ui::links::GoalKind::None
    }
    #[cfg(feature = "timeline")]
    fn open_goal(&mut self, id: &str, kind: &str, goal: &str, tx: &mut Tx) {
        use marionette_ui::links::{GoalKind, goal_kind, open_request};
        let goal = goal.trim();
        match goal_kind(kind, goal) {
            GoalKind::None => {}
            GoalKind::Command => self.open_command(id, goal, tx),
            GoalKind::Workspace => self.open_folder(goal, tx),
            GoalKind::Image => crate::sv::peek::open_image(self, goal, tx),
            // The tool says that it is a file, so the name does not have to look like one.
            GoalKind::File => {
                let req = open_request(goal).unwrap_or_else(|| serde_json::json!({"path": goal}));
                tx.instant();
                self.act(Action::Local(marionette_ui::shell::OPEN_FILE.into(), req));
            }
            GoalKind::Url | GoalKind::Job | GoalKind::Spill => self.open_link(goal, tx),
        }
    }
    #[cfg(feature = "timeline")]
    fn output_links(text: &str) -> Vec<(std::ops::Range<usize>, String)> {
        marionette_ui::text_links::output_links(text).iter().map(|l| (l.range.clone(), l.target.clone())).collect()
    }
    #[cfg(feature = "timeline")]
    fn open_folder(&mut self, path: &str, tx: &mut Tx) {
        tx.instant();
        self.act(Action::Post { path: OPEN_WORKSPACE.into(), body: serde_json::json!({ "path": path }) });
    }
    #[cfg(all(feature = "timeline", feature = "processes"))]
    fn open_command(&mut self, id: &str, command: &str, tx: &mut Tx) {
        let output = self.command_output(id);
        let card = self.shell.active.as_ref().and_then(|a| self.turns.get(a)).map_or(id, |t| t.card_of(id)).to_owned();
        mn_processes::select(self, &card, command, &output);
        self.act(marionette_ui::Action::Board(marionette_ui::BoardOp::Open(mn_processes::TAB.into())));
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn turn_undo(&self, checkpoint: &str) -> crate::sv::mn::changes::UndoState {
        self.undo_state(checkpoint)
    }
    #[cfg(feature = "timeline")]
    fn restore_turn(&mut self, checkpoint: &str, target: &str, redo: bool, tx: &mut Tx) {
        self.restore(checkpoint, target, redo);
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn find_bar_end(&self) -> f32 {
        // The panel bar pill (33 px, 14 px from the edge) shows while the board is shut.
        if cfg!(feature = "panelbar") && !self.shell.board.open { 58.0 } else { 16.0 }
    }
    #[cfg(feature = "timeline")]
    fn mn_version(&self) -> u64 {
        self.cards_version().wrapping_add(self.plans_version() << 32)
    }
    #[cfg(feature = "timeline")]
    fn is_plan_reply(&self, session: &str, text: &str) -> bool {
        self.plan_text(session).is_some_and(|p| p == text.trim())
    }
    #[cfg(feature = "timeline")]
    fn execute_plan(&mut self, session: &str, _text: &str, tx: &mut Tx) {
        self.run_plan(session);
        tx.instant();
    }
    #[cfg(feature = "timeline")]
    fn open_in_app_browser(&mut self, url: &str, tx: &mut Tx) {
        self.open_in_browser_card(url, tx);
    }
    #[cfg(feature = "timeline")]
    fn read_spill(&mut self, uri: &str, _tx: &mut Tx) {
        let path = format!("/api/spill/read?uri={}", marionette_client::encode(uri));
        let session = self.shell.active.clone();
        self.peeks.push(PeekWait::Spill { uri: uri.to_owned(), session, path: path.clone() });
        self.act(Action::Refresh(path));
    }
    #[cfg(feature = "timeline")]
    fn load_peek_image(&mut self, url: &str, _tx: &mut Tx) {
        let Some(path) = peek_image_path(url) else { return };
        self.peeks.push(PeekWait::Image { url: url.to_owned(), path: path.clone() });
        self.act(Action::RefreshBytes(path));
    }
    /// `MarkdownLink` and `MarkdownCode` (`TranscriptList.tsx`, `openAgentLink`): a file link
    /// opens the file in the editor (`openAgentFile`). A URL opens in the board Browser card
    /// (`openAgentUrl`), and a job in the Jobs card (`openSwarmJob`). A spill opens its peek.
    fn open_link(&mut self, url: &str, tx: &mut Tx) {
        let href = url.strip_prefix(CODE_LINK).unwrap_or(url).trim();
        if marionette_ui::links::is_external_url(href) {
            tx.instant();
            self.act(Action::Local(marionette_ui::shell::BROWSER_URL.into(), Value::String(href.to_owned())));
            self.act(Action::Board(marionette_ui::BoardOp::Open("browser".into())));
            return;
        }
        let (href, artifact) = href.strip_suffix(marionette_ui::shell::ARTIFACT_LINK).map_or((href, false), |job| (job, true));
        if marionette_ui::links::is_job_id(href) {
            tx.instant();
            self.act(Action::Local(marionette_ui::shell::OPEN_JOB_ARTIFACT.into(), Value::Bool(artifact)));
            self.act(Action::Local(marionette_ui::shell::OPEN_JOB.into(), Value::String(href.to_owned())));
            self.act(Action::Board(marionette_ui::BoardOp::Open("swarm".into())));
            return;
        }
        if let Some(req) = marionette_ui::links::file_target(href).and_then(|t| marionette_ui::links::open_request(&t)) {
            tx.instant();
            self.act(Action::Local(marionette_ui::shell::OPEN_FILE.into(), req));
            return;
        }
        // The old timeline (a build without `timeline`) has no link peek.
        #[cfg(feature = "timeline")]
        crate::sv::peek::route(self, url, tx);
        #[cfg(not(feature = "timeline"))]
        let _ = (url, tx);
    }
    /// `autolinkAgentText`: each bare path of a reply is a link before the Markdown reads it.
    /// A link that opens nothing is plain text, as `MarkdownLink` draws kind `none`.
    fn rewrite_markdown(src: &str) -> Option<String> {
        let out = marionette_ui::links::unlink_dead(&marionette_ui::links::autolink(src));
        (out != src).then_some(out)
    }
    /// `MarkdownCode`: inline code that `looksLikePathInlineCode` accepts is a file link. React
    /// does not check that the file is there before the press; the editor resolves it then.
    fn code_links(&self, _session: &str, body: &str, _live: bool) -> Option<std::rc::Rc<HashMap<String, Option<String>>>> {
        code_links_of(body)
    }
    crate::sv::delegate_view_state!(view);
}

/// The link prefix that the timeline gives to a press on inline code in [`TimelineHost::code_links`]
/// (`opencode_ui::style::CODE_LINK`).
const CODE_LINK: &str = "opencode-code-path:";

/// The file links of the inline code of `body`, kept for the last bodies that the timeline asked
/// for, so a row that builds again gets the same map.
fn code_links_of(body: &str) -> Option<std::rc::Rc<HashMap<String, Option<String>>>> {
    use std::hash::{Hash, Hasher};
    type Links = std::rc::Rc<HashMap<String, Option<String>>>;
    thread_local! {
        static KEPT: RefCell<HashMap<u64, Option<Links>>> = RefCell::new(HashMap::new());
    }
    let mut h = std::collections::hash_map::DefaultHasher::new();
    body.hash(&mut h);
    let key = h.finish();
    KEPT.with(|kept| {
        let mut kept = kept.borrow_mut();
        if let Some(found) = kept.get(&key) {
            return found.clone();
        }
        let paths = marionette_ui::links::inline_code_paths(body);
        let found = (!paths.is_empty()).then(|| std::rc::Rc::new(paths.into_iter().map(|p| (p, None)).collect::<HashMap<_, _>>()));
        if kept.len() >= 512 {
            kept.clear();
        }
        kept.insert(key, found.clone());
        found
    })
}

/// `shell.local` keys of the pilot setup that waits for a session (written by the composer and
/// the palette, React `pendingPilotSetup`).
pub const PENDING_MODEL: &str = "pilot.pending_model";
pub const PENDING_REASONING: &str = "pilot.pending_reasoning";

/// The pilot swap of a new session (`bind_pending_pilot`).
pub struct PilotBind {
    pub session: String,
    pub model: String,
    pub reasoning: Option<String>,
    pub path: String,
    /// The reply count of `path` before the swap.
    pub seq: u64,
    /// True after the swap worked and the reasoning post went out: the bind waits for the reply
    /// of `PILOT_PREFERENCES`.
    pub posted: bool,
}

/// The post of the reasoning of a new session (`api.setPilotPreferences`).
const PILOT_PREFERENCES: &str = "/api/session/pilot-preferences";

/// React `pilotName` (`App.tsx`): the last part of the model id after `/`, then after `:`.
pub(crate) fn pilot_name(model: &str) -> &str {
    let leaf = model.rsplit('/').next().unwrap_or(model);
    Some(leaf.rsplit(':').next().unwrap_or(leaf)).filter(|n| !n.is_empty()).unwrap_or(model)
}

/// How long an upload error shows (`flashUploadError`).
const UPLOAD_ERROR_MS: i64 = 6000;

/// An upload in flight: the session it is for, the file, and whether it is a document.
pub struct Upload {
    pub session: String,
    pub name: String,
    pub mime: &'static str,
    pub bytes: std::sync::Arc<[u8]>,
    pub document: bool,
}

/// The attachments of one send: image paths (`images`), documents (`documents`), and the files
/// the new user message shows.
#[derive(Default)]
pub struct Sent {
    pub images: Vec<String>,
    pub documents: Vec<Value>,
    pub echo: Vec<Attachment>,
}

/// A spill read or a lightbox image that waits for its reply.
#[cfg_attr(not(feature = "timeline"), allow(dead_code))]
pub enum PeekWait {
    Spill { uri: String, session: Option<String>, path: String },
    Image { url: String, path: String },
}

/// The backend path of a lightbox image (React `api.imageUrl`): a path of the backend as it is,
/// a file path through `/api/image`. A URL of another host is not loaded: this client reads only
/// its backend.
#[cfg(feature = "timeline")]
fn peek_image_path(url: &str) -> Option<String> {
    if url.starts_with("/api/") {
        Some(url.to_owned())
    } else if url.contains("://") {
        None
    } else {
        Some(format!("/api/image?path={}", marionette_client::encode(url)))
    }
}

impl Host {
    /// Gives each peek reply that came to the timeline (`peek::spill_reply`, `peek::image_bytes`).
    /// True when one came. Only the Marionette timeline (`timeline`) opens a peek.
    #[cfg(not(feature = "timeline"))]
    pub fn poll_peeks(&mut self) -> bool {
        false
    }

    /// Gives each peek reply that came to the timeline (`peek::spill_reply`, `peek::image_bytes`).
    /// True when one came.
    #[cfg(feature = "timeline")]
    pub fn poll_peeks(&mut self) -> bool {
        let mut done = Vec::new();
        for (i, w) in self.peeks.iter().enumerate() {
            let path = match w {
                PeekWait::Spill { path, .. } | PeekWait::Image { path, .. } => path,
            };
            let came = match w {
                PeekWait::Spill { .. } => self.shell.get.contains_key(path),
                PeekWait::Image { .. } => self.shell.bytes(path).is_some(),
            };
            if came || self.shell.get_error(path).is_some() {
                done.push(i);
            }
        }
        // Two waits can have one path: the bytes stay until each has them.
        let mut taken = Vec::new();
        for i in done.iter().rev() {
            match self.peeks.remove(*i) {
                PeekWait::Spill { uri, session, path } => {
                    // Take the reply, so a later read of the same spill waits for its own reply.
                    let reply = match self.shell.get_errors.remove(&path) {
                        Some(e) => Err(e),
                        None => Ok(self.shell.get.remove(&path).unwrap_or_default()),
                    };
                    crate::sv::peek::spill_reply(self, &uri, session.as_deref(), reply);
                }
                PeekWait::Image { url, path } => {
                    self.shell.get_errors.remove(&path);
                    if let Some(data) = self.shell.bytes(&path).map(|b| b.data.to_vec()) {
                        crate::sv::peek::image_bytes(self, &url, data);
                        taken.push(path);
                    } else if let Some(file) = path.strip_prefix("/api/image?path=") {
                        // That route has only uploads. `view_image` also reads other files.
                        let path = format!("/api/file/raw?path={file}");
                        self.peeks.push(PeekWait::Image { url, path: path.clone() });
                        self.act(Action::RefreshBytes(path));
                    }
                }
            }
        }
        for path in taken {
            self.shell.bytes.remove(&path);
        }
        !done.is_empty()
    }
}

impl ComposerHost for Host {
    fn composer_edit(&self) -> &TextEdit {
        &self.edit
    }
    fn composer_edit_mut(&mut self) -> &mut TextEdit {
        &mut self.edit
    }
    fn composer_busy(&self) -> bool {
        self.shell.active.as_deref().is_some_and(|id| self.busy(id))
    }
    fn composer_send(&mut self, tx: &mut Tx) {
        // `send()`: a busy edit, a send with no session, or a pilot bind in flight stops here.
        if self.send_gate(tx) {
            return;
        }
        let sub = self.submission();
        let Some(id) = self.shell.active.clone() else {
            return;
        };
        if (sub.text.trim().is_empty() && self.pasted.is_empty()) || self.busy(&id) || self.draining(&id) {
            return;
        }
        self.input_released(&id);
        // `executeSend`: a resubmit clears all edit chrome before the turn starts.
        self.edit_sent(tx);
        let entry = Entry::of(&self.edit);
        let focused = self.edit.focused;
        let draft = std::mem::replace(&mut self.edit, TextEdit::new("")).text.clone();
        self.edit.focused = focused;
        self.history.add(entry, false);
        self.drop_quotes(&id, &sub.quotes);
        let files = self.pasted.clone();
        let images = self.take_images();
        let key = self.retry_key(&id, &sub, &images);
        let plan = self.plan_text(&id).map(str::to_owned);
        self.sent.insert(id.clone(), crate::sends::SentDraft { text: draft, quotes: sub.quotes.clone(), typed: sub.typed.clone(), files, retry_key: key.clone(), plan });
        let mid = self.start_turn_images(&id, self.turn_mode(), &sub.text, sub.original(), images, key);
        land(self, &id, &mid, "prompt", tx);
    }
    fn composer_stop(&mut self, tx: &mut Tx) {
        self.stop_turn();
        tx.instant();
    }
    fn composer_attachments(&self) -> &[Attachment] {
        &self.files
    }
    fn composer_remove_attachment(&mut self, id: &str) {
        self.files
            .retain(|f| crate::sv::images::identity(f) != id);
    }
    fn composer_paste_attachment(&mut self, a: Attachment) -> bool {
        push_unique(&mut self.files, a);
        true
    }
    fn composer_on_key(&mut self, ev: &KeyEvent, tx: &mut Tx) -> bool {
        if self.composer_busy() && is_stop_shortcut_tx(ev, tx) {
            self.composer_stop(tx);
            return true;
        }
        if let Some(up) = arrow_up(ev)
            && let Some(scope) = self.shell.active.clone()
            && self.history.step(&mut self.edit, &scope, false, up)
        {
            tx.instant();
            return true;
        }
        false
    }
}

impl mn_mono::MonoHost for Host {
    fn room(&self) -> Option<&mn_mono::room::Room> {
        self.mono.as_ref()
    }
    fn room_mut(&mut self) -> Option<&mut mn_mono::room::Room> {
        self.mono.as_mut()
    }
}

impl ShellHost for Host {
    fn shell(&self) -> &Shell {
        &self.shell
    }
    fn field(&self, key: &str) -> Option<&TextEdit> {
        self.fields.get(key)
    }
    fn field_mut(&mut self, key: &str) -> &mut TextEdit {
        self.fields.entry(key.to_owned()).or_insert_with(|| TextEdit::new(""))
    }
    fn act(&mut self, action: Action) {
        match action {
            Action::OpenSession(id) => self.open(&id),
            Action::NewSession => {
                // React `newSession`: one create at a time for each folder.
                let target = self.shell.get("/api/workspace").and_then(|v| v["repo"].as_str()).unwrap_or_default().to_owned();
                if self.shell.creating.as_deref() == Some(target.as_str()) {
                    return;
                }
                self.shell.creating = Some(target);
                self.show_new_chat();
                let _ = self.cmds.send(Cmd::Create);
            }
            Action::NewSessionIn(path) => {
                if self.shell.is_posting(OPEN_WORKSPACE) || self.shell.creating.as_deref() == Some(path.as_str()) {
                    return;
                }
                self.shell.creating = Some(path.clone());
                self.new_session_after_open = true;
                self.show_new_chat();
                self.act(Action::Post { path: OPEN_WORKSPACE.into(), body: serde_json::json!({ "path": path }) });
            }
            Action::Local(key, value) => {
                // New paths of a panel: fetch them now (the next poll sees the panel as due).
                if let Some(tab) = key.strip_prefix(marionette_ui::shell::WANTS_PREFIX) {
                    if self.shell.local.get(&key) != Some(&value) {
                        self.panel_fetched.retain(|t, _| *t != tab);
                    }
                }
                // A React storage key: save it.
                if let Some(k) = key.strip_prefix(marionette_ui::shell::STORAGE_PREFIX) {
                    self.storage.insert(k.to_owned(), value.to_string());
                    self.shell.board.dirty = true;
                }
                // The open state of the Settings collapses is a React storage key: save it.
                if key == marionette_ui::settings::SECTION_OPEN {
                    self.storage.insert(marionette_ui::settings::SECTION_OPEN_STORAGE.into(), value.to_string());
                    self.shell.board.dirty = true;
                }
                // A build without the overlay: an open shows the notice of an unbuilt area, as
                // the gear did before the overlay.
                if !cfg!(feature = "settings") && key == marionette_ui::settings::OPEN && value == serde_json::json!(true) {
                    self.notice = Some("settings is not built yet".into());
                    return;
                }
                self.shell.local.insert(key, value);
                self.save_storage();
            }
            Action::Post { path, body } => {
                self.note_remove(&path, &body);
                self.shell.edit_row(&path, &body);
                if path == OPEN_WORKSPACE {
                    self.opening = body["path"].as_str().map(str::to_owned);
                }
                self.shell.posts.remove(&path);
                self.shell.post_bodies.insert(path.clone(), body.clone());
                // `updates.check` and `updates.apply` go to the update service, not the backend.
                // `translucency.*` goes to the window glass of this app.
                if crate::update::take_post(self, &path)
                    || crate::restart::take_post(self, &path, true)
                    || crate::notify::take_post(self, &path)
                    || crate::open_path::take_post(self, &path, &body)
                    || crate::glass::take_post(self, &path, &body)
                {
                    return;
                }
                #[cfg(feature = "terminal")]
                if crate::terminal_input::take_post(self, &path, &body, true) {
                    return;
                }
                // The speech helper calls (`voice.status`, `requestMicrophone`, `start`).
                #[cfg(feature = "access")]
                if crate::speech::take_post(self, &path, &body) {
                    return;
                }
                // A headless run without `--async` starts no worker: post here, as the worker does.
                if let Some(b) = self.sync_backend() {
                    let res = b.post(&path, &body);
                    self.remove_replied(&path, &res);
                    if self.shell.store_post(path, res) {
                        crate::fetch_wants_now(self, &b);
                    }
                    return;
                }
                self.shell.posting.insert(path.clone());
                let _ = self.cmds.send(Cmd::Post { path, body });
            }
            Action::Refresh(path) => {
                let path = self.shell.expand(&path);
                // A headless run without `--async` starts no worker: read here, as `load_now` does.
                if let Some(b) = self.sync_backend() {
                    let res = b.get(&path);
                    #[cfg(feature = "composer")]
                    let swap = path.starts_with(mn_composer::PILOT_SWAP);
                    #[cfg(feature = "composer")]
                    let ok = res.is_ok();
                    self.shell.store_get(path, res);
                    #[cfg(feature = "composer")]
                    if swap {
                        mn_composer::swap_landed(&mut self.shell, ok);
                    }
                    // The config read after a pilot swap (`main.rs`, `Ev::Got`).
                    #[cfg(feature = "composer")]
                    if swap {
                        self.refetch();
                    }
                    return;
                }
                let _ = self.cmds.send(Cmd::Get(path));
            }
            Action::Board(op) => {
                // A drag gives a change for each pointer move: the file gets the last one.
                if matches!(op, marionette_ui::BoardOp::Width(..) | marionette_ui::BoardOp::Widths { .. }) {
                    self.board_save_at = Some(self.clock + BOARD_SETTLE);
                    self.shell.board.apply(op);
                } else {
                    self.shell.board.apply(op);
                    self.board_moved = true;
                    self.save_storage();
                }
            }
            Action::Command(name) => self.command(&name),
            Action::OpenUrl(url) => drop(open_url(&url)),
            Action::Notice(text) => self.notice = Some(text),
            Action::ForgetPost(path) => {
                self.shell.posts.remove(&path);
            }
            Action::ForgetGet(path) => {
                let path = self.shell.expand(&path);
                self.shell.get.remove(&path);
                self.shell.get_errors.remove(&path);
                self.shell.get_seq.remove(&path);
            }
            Action::RefreshBytes(path) => {
                let path = self.shell.expand(&path);
                if let Some(b) = self.sync_backend() {
                    let res = b.get_bytes(&path);
                    self.shell.store_bytes(path, res);
                    return;
                }
                let _ = self.cmds.send(Cmd::GetBytes(path));
            }
            Action::Mutated(path) => {
                self.shell.mutated(path);
                self.panel_fetched.clear();
            }
            Action::FileOp(op) => self.shell.file_ops.push(op),
            Action::Say(text) => self.say(&text),
            Action::SendText(text) => {
                if let Some(id) = self.shell.active.clone().filter(|id| !self.busy(id) && !text.trim().is_empty()) {
                    self.input_released(&id);
                    self.start_turn(&id, &text);
                }
            }
            Action::Stream { tab, key, path } => self.open_stream(tab, key, path),
            Action::EndStream(key) => self.end_stream(&key),
            Action::PostOnly { path, body } => {
                if crate::restart::take_post(self, &path, false) {
                    return;
                }
                #[cfg(feature = "terminal")]
                if crate::terminal_input::take_post(self, &path, &body, false) {
                    return;
                }
                // `voice.write`, `voice.stop`, `voice.cancel` and `voice.download` go to the speech helper.
                #[cfg(feature = "access")]
                if crate::speech::take_post_only(self, &path, &body) {
                    return;
                }
                // The stop of the access strip revokes the computer control.
                #[cfg(feature = "browser")]
                if crate::computer::take_post_only(&path) {
                    return;
                }
                #[cfg(feature = "browser")]
                if crate::popout::take_post(&path, &body) {
                    return;
                }
                // With no browser, the pop-out URL opens in the system browser.
                #[cfg(not(feature = "browser"))]
                if path == "/bridge/desktop/browser.popout" {
                    open_url(body.get("url").and_then(serde_json::Value::as_str).unwrap_or(""));
                    return;
                }
                // A headless run without `--async` starts no worker: post here, in order.
                if let Some(b) = self.sync_backend() {
                    if let Err(e) = b.post(&path, &body) {
                        eprintln!("marionette: {e}");
                    }
                    return;
                }
                let _ = self.cmds.send(Cmd::PostOnly { path, body });
            }
        }
        if let Some(w) = &self.waker {
            w();
        }
    }
}

/// `api.openWorkspace(path)`.
pub const OPEN_WORKSPACE: &str = "/api/workspace/open";

impl Host {
    /// Runs a named command (`Action::Command`). Each name that a feature sends goes to its real
    /// action. A name with no route yet shows a notice.
    fn command(&mut self, name: &str) {
        use marionette_ui::shell::{CONTEXT_DETAILS, DICTATE, FOCUS_COMPOSER};
        use serde_json::json;
        if let Some(text) = name.strip_prefix("prefill:") {
            // `prefillComposer(text)`: the text replaces the draft and the field takes the focus.
            // It never sends. An empty text does nothing.
            if !text.is_empty() {
                self.edit = TextEdit::new(text);
                self.act(Action::Local(FOCUS_COMPOSER.into(), json!(true)));
            }
            return;
        }
        match name {
            // `setLeftOpen((v) => !v)`.
            "toggle-rail" => self.act(Action::Board(marionette_ui::BoardOp::ToggleRail)),
            // `toggleRight`.
            "toggle-panel" => self.act(Action::Board(marionette_ui::BoardOp::Toggle)),
            // The rail Search row: the palette (`openCommandPalette`).
            "search" if palette_built() => marionette_ui::modal::open(self, marionette_ui::modal::PALETTE, None),
            // The rail Plugins row: Settings on the Plugins page (`focusSettingsPage("plugins")`).
            "plugins" if cfg!(feature = "settings") => marionette_ui::settings::focus_page(self, "plugins"),
            "toggle-autopilot" => self.toggle_mode(marionette_ui::shell::MODE_AUTO),
            "toggle-plan-mode" => self.toggle_mode(marionette_ui::shell::MODE_PLAN),
            // The composer owns these two: its context ring popover and its dictation.
            "context-details" => {
                let open = self.shell.local(CONTEXT_DETAILS).and_then(Value::as_bool).unwrap_or(false);
                self.act(Action::Local(CONTEXT_DETAILS.into(), json!(!open)));
            }
            "dictate" => {
                let n = self.shell.local(DICTATE).and_then(Value::as_u64).unwrap_or(0);
                self.act(Action::Local(DICTATE.into(), json!(n + 1)));
            }
            // `harness-config-changed`: a key or an account changed.
            "config-changed" => {
                self.refetch();
                self.read_diagnostics();
            }
            // `harness-compact-session` (`crate::compact` draws the rows).
            "compact-now" => {
                if let Some(id) = self.shell.active.clone().filter(|_| !self.shell.is_posting("/api/session/compact")) {
                    self.act(Action::Local("composer.compact".into(), json!({"session": id})));
                    self.act(Action::Post { path: "/api/session/compact".into(), body: json!({}) });
                }
            }
            // `harness-clear-transcript`: the shown rows go. The backend keeps the session.
            "clear-transcript" => {
                if let Some(id) = self.shell.active.clone() {
                    self.clear_shown(&id);
                }
            }
            "switch-model" => self.act(Action::Local(marionette_ui::shell::OPEN_MODEL_PICKER.into(), json!(true))),
            _ => self.notice = Some(format!("{name} is not built yet")),
        }
    }

    /// Reads `GET /api/diagnostics` (React `fetchDiagnostics`). `follow_diagnostics` applies the
    /// reply.
    pub fn read_diagnostics(&mut self) {
        use marionette_ui::diagnostic::DIAGNOSTICS;
        self.diag_read = Some(self.shell.get_seq(DIAGNOSTICS));
        self.act(Action::Refresh(DIAGNOSTICS.into()));
        self.follow_diagnostics();
    }

    /// Applies the reply of `read_diagnostics`: a backend diagnostic publishes, an absent one
    /// clears the diagnostic, a malformed one publishes "Backend diagnostic payload was
    /// malformed". A failed read keeps the diagnostic (the failure itself publishes). True when
    /// it changed the state.
    pub fn follow_diagnostics(&mut self) -> bool {
        use marionette_ui::diagnostic::{DIAGNOSTICS, Parsed, malformed, parse_backend};
        let Some(before) = self.diag_read else { return false };
        if self.shell.get_seq(DIAGNOSTICS) <= before {
            return false;
        }
        self.diag_read = None;
        let Some(reply) = self.shell.get(DIAGNOSTICS).cloned().filter(|_| self.shell.get_error(DIAGNOSTICS).is_none()) else {
            return true;
        };
        if let Some(c) = reply["correlation_id"].as_str().filter(|c| !c.is_empty())
        {
            self.shell.correlation = c.to_owned();
        }
        match parse_backend(&reply["diagnostic"], &self.shell.correlation) {
            Parsed::Ok(d) => self.shell.publish(Some(d)),
            Parsed::Absent => self.shell.clear_diagnostic(None),
            Parsed::Invalid(reason) => self.shell.publish(Some(malformed(&reason))),
        }
        true
    }

    /// Fetches the `WANTS` paths again, on the worker or, in a headless run without `--async`,
    /// here.
    /// Electron `wiki:connected` (a window finished a load of the wiki return page): the State
    /// panel opens its Wiki card and shows the toast, the app reads its state again
    /// (`harness-config-changed`), and the wiki status is read again at 350 ms and 1 s while it
    /// is not configured (React `delays = [0, 350, 1000]`).
    #[cfg(feature = "state")]
    pub fn wiki_connected(&mut self) {
        mn_state::wiki_connected(self);
        self.refetch();
        self.wiki_retry = vec![self.clock + 0.35, self.clock + 1.0];
        if let Some(wake) = self.waker.clone() {
            std::thread::spawn(move || {
                std::thread::sleep(std::time::Duration::from_millis(360));
                wake();
                std::thread::sleep(std::time::Duration::from_millis(650));
                wake();
            });
        }
    }

    /// The wiki status reads after a connect that are due now.
    #[cfg(feature = "state")]
    pub fn wiki_retries(&mut self) {
        let now = self.clock;
        let due = self.wiki_retry.iter().any(|t| *t <= now);
        self.wiki_retry.retain(|t| *t > now);
        if due && !mn_state::wiki_configured(self) {
            self.act(Action::Refresh(mn_state::WIKI_STATUS.into()));
        }
    }

    fn refetch(&mut self) {
        match self.sync_backend() {
            Some(b) => crate::fetch_wants_now(self, &b),
            None => self.fetch_wants(),
        }
    }

    /// `handleSessionCreated`: when a model was picked before any session existed
    /// (`pilot.pending_model`, `pilot.pending_reasoning`), the new session gets it
    /// (`requestSessionPilot`: `GET /api/pilot`, then the reasoning). Both keys clear.
    pub fn bind_pending_pilot(&mut self, session: &str) {
        let text = |s: &Self, k: &str| s.shell.local(k).and_then(Value::as_str).map(str::trim).filter(|v| !v.is_empty()).map(str::to_owned);
        let model = text(self, PENDING_MODEL);
        let reasoning = text(self, PENDING_REASONING);
        self.shell.local.remove(PENDING_MODEL);
        self.shell.local.remove(PENDING_REASONING);
        let Some(model) = model else { return };
        let path = format!("/api/pilot?model={}&session_id={}", marionette_client::encode(&model), marionette_client::encode(session));
        let seq = self.shell.get_seq(&path);
        self.pilot_bind = Some(PilotBind { session: session.to_owned(), model, reasoning, path: path.clone(), seq, posted: false });
        self.act(Action::Refresh(path));
        self.follow_pilot_bind();
    }

    /// The replies of `bind_pending_pilot`: after the swap the reasoning goes to
    /// `POST /api/session/pilot-preferences`, then the app reads its data again. A failure of
    /// either call shows the React toast (one `.catch` covers both). True when it changed the
    /// state.
    pub fn follow_pilot_bind(&mut self) -> bool {
        let Some(b) = &self.pilot_bind else { return false };
        let failed = if b.posted {
            match self.shell.posted(PILOT_PREFERENCES) {
                None => return false,
                Some(res) => res.is_err(),
            }
        } else {
            if self.shell.get_seq(&b.path) <= b.seq {
                return false;
            }
            self.shell.get_error(&b.path).is_some()
        };
        let Some(mut b) = self.pilot_bind.take() else { return false };
        if failed {
            self.notice = Some(format!("Could not set {} -- choose a model and try again", pilot_name(&b.model)));
            self.pilot_bound(&b.session, false);
            return true;
        }
        match b.reasoning.take() {
            // The app fetches the `WANTS` again after a post that works.
            Some(r) if !b.posted => {
                let body = serde_json::json!({ "session_id": b.session, "reasoning_effort": r });
                b.posted = true;
                self.pilot_bind = Some(b);
                self.act(Action::Post { path: PILOT_PREFERENCES.into(), body });
                self.follow_pilot_bind();
            }
            _ if b.posted => self.pilot_bound(&b.session, true),
            _ => {
                self.refetch();
                self.pilot_bound(&b.session, true);
            }
        }
        true
    }

    /// The steps after a folder row's "Remove from list" (`handleForgetProject`): the workspace
    /// takes the recents of the reply. When the removed folder was the current one, the fallback
    /// folder (Home first) is the current folder and opens (`openProjectWorkspace(fallback)`). A
    /// failure changes nothing (React puts the old workspace back). Returns true when it changed
    /// the state.
    pub fn follow_forget(&mut self) -> bool {
        #[cfg(feature = "rail")]
        {
            use serde_json::json;
            let Some(reply) = self.shell.posts.remove(mn_rail::FORGET_WORKSPACE) else { return false };
            let path = self.shell.local(mn_rail::FORGETTING).and_then(Value::as_str).map(str::to_owned);
            self.act(Action::Local(mn_rail::FORGETTING.into(), Value::Null));
            let (Ok(v), Some(path)) = (reply, path) else { return true };
            let Some((get, ws, fallback)) = mn_rail::workspace_after_forget(&self.shell, &path, &v) else { return true };
            let before = crate::data_wants(&self.shell);
            self.shell.store_get(get, Ok(ws));
            for p in crate::data_wants(&self.shell).into_iter().filter(|p| !before.contains(p)) {
                let _ = self.cmds.send(Cmd::Get(p));
            }
            match fallback {
                Some(f) => self.act(Action::Post { path: OPEN_WORKSPACE.into(), body: json!({ "path": f }) }),
                // `harness-config-changed`: the app reads its state again.
                None if v["cleared_active"].as_bool() == Some(true) => self.refetch(),
                None => {}
            }
            true
        }
        #[cfg(not(feature = "rail"))]
        false
    }

    /// Records an archive or a delete until its reply (`remove_replied`), with the folder of the
    /// session when it is on screen, for [`Self::follow_remove`].
    fn note_remove(&mut self, path: &str, body: &Value) {
        use marionette_ui::row_edits::{ARCHIVE, DELETE, route};
        let kind = route(path);
        if kind != ARCHIVE && kind != DELETE {
            return;
        }
        #[cfg(feature = "rail")]
        let follow = {
            let id = match kind {
                ARCHIVE if body["archived"] == Value::Bool(true) => body["session"].as_str(),
                DELETE => body["id"].as_str(),
                _ => None,
            };
            id.filter(|id| self.shell.active.as_deref() == Some(*id)).map(|id| (id.to_owned(), mn_rail::session_project(&self.shell, id)))
        };
        #[cfg(not(feature = "rail"))]
        let follow = None;
        self.removals.push_back(crate::failures::Removal { path: path.to_owned(), body: body.clone(), follow });
    }

    /// The step after an archive or delete of the session on screen worked: the newest open
    /// session left in its folder opens, or a new session starts there. A failure, or a switch
    /// to another session while the post ran, changes nothing. Returns true when it changed
    /// the state.
    pub fn follow_remove(&mut self) -> bool {
        #[cfg(feature = "rail")]
        {
            let Some((id, project)) = self.remove_follow.take() else { return false };
            if self.shell.active.as_deref() == Some(id.as_str()) {
                let next = mn_rail::after_remove(&self.shell, &id, &project);
                self.act(next);
            }
            true
        }
        #[cfg(not(feature = "rail"))]
        false
    }

    /// The steps after `POST /api/workspace/open` (`openProjectWorkspace`; the rail Open folder
    /// row posts it after its folder panel). When that works, the session list loads again and its `active_session` opens. A failure shows "Could
    /// not open the folder." Returns true when it changed the state.
    pub fn follow_open_folder(&mut self) -> bool {
        use serde_json::json;
        let Some(reply) = self.shell.posts.remove(OPEN_WORKSPACE) else { return false };
        let new_session = std::mem::take(&mut self.new_session_after_open);
        // The user went to another chat while the folder opened: no new chat.
        let left = new_session && self.left_new_chat();
        // The create that follows the open keeps `creating` until `Ev::Created`.
        let mut still_creating = false;
        match reply {
            Ok(v) if v["ok"].as_bool() == Some(true) => {
                // The opened folder is the current folder at once (`mutateWorkspace`), and its
                // session list loads now (`fetchSessionRows(res.repo)`), not after the next read of
                // `GET /api/workspace`.
                #[cfg(feature = "rail")]
                if let Some((path, ws)) = mn_rail::workspace_after_open(&self.shell, &v) {
                    let before = crate::data_wants(&self.shell);
                    self.shell.store_get(path, Ok(ws));
                    for p in crate::data_wants(&self.shell).into_iter().filter(|p| !before.contains(p)) {
                        let _ = self.cmds.send(Cmd::Get(p));
                    }
                }
                let active = v["active_session"].as_str().filter(|id| !id.is_empty());
                let created = v["created_session"].as_bool() == Some(true);
                // A rail `+`: the open made a session (a folder with none), else make one now.
                if left {
                    self.end_left_new_chat(active.filter(|_| created));
                } else if new_session && !(created && active.is_some()) {
                    let _ = self.cmds.send(Cmd::Create);
                    still_creating = true;
                } else if let (Some(id), true) = (active, created) {
                    // `publishActiveSession` with the row of the folder list, else a new row.
                    let repo = v["repo"].as_str().unwrap_or_default();
                    let row = self.shell.sessions.iter().find(|r| r.id == id).map(|r| r.raw.clone()).unwrap_or_else(|| {
                        json!({"id": id, "title": "New session", "created": self.now_ms as f64 / 1000.0, "repo": repo, "workspace_root": repo})
                    });
                    crate::on_created(self, &row);
                } else if let Some(id) = active {
                    self.open(id);
                }
                let _ = self.cmds.send(Cmd::Sessions);
            }
            Ok(_) => {
                self.notice = Some("Could not open the folder.".into());
                self.open_failed();
            }
            Err(e) if self.blocked(&e) => self.open_failed(),
            Err(e) => {
                self.notice = Some(format!("Could not open the folder: {}", marionette_client::error_words(&e)));
                self.open_failed();
            }
        }
        if new_session && !still_creating {
            self.shell.creating = None;
            self.new_chat_failed();
        }
        true
    }

    /// The folder of the last open shows "Could not open project. Retry" in the rail.
    fn open_failed(&mut self) {
        #[cfg(feature = "rail")]
        if let Some(path) = self.opening.take() {
            let mut errors = self.shell.local(mn_rail::OPEN_ERROR).cloned().filter(Value::is_object).unwrap_or_else(|| serde_json::json!({}));
            errors[path.as_str()] = true.into();
            self.act(Action::Local(mn_rail::OPEN_ERROR.into(), errors));
        }
    }

    /// Opens the SSE stream of `Action::Stream` on its own thread. A key that is open already
    /// stays as it is. A headless run without `--async` runs streams on threads too.
    fn open_stream(&mut self, tab: String, key: String, path: String) {
        if self.shell.streams.contains_key(&key) {
            return;
        }
        let Some(backend) = self.backend.clone() else { return };
        let path = self.shell.expand(&path);
        self.stream_gen += 1;
        let stop = Arc::new(AtomicBool::new(false));
        self.stream_stops.insert(key.clone(), (self.stream_gen, stop.clone()));
        self.shell.streams.insert(key.clone(), marionette_ui::shell::Stream { tab, path: path.clone(), ..Default::default() });
        crate::net::stream(backend, key, self.stream_gen, path, stop, self.ev_tx.clone(), self.waker.clone());
    }

    /// Stops stream `key` and forgets it. Frames that are still on the way are dropped
    /// (`stream_is`).
    pub fn end_stream(&mut self, key: &str) {
        if let Some((_, stop)) = self.stream_stops.remove(key) {
            stop.store(true, Ordering::Relaxed);
        }
        self.shell.streams.remove(key);
    }

    /// Is `generation` the open stream of `key`? A frame of an older stream is dropped.
    pub fn stream_is(&self, key: &str, generation: u64) -> bool {
        self.stream_stops.get(key).is_some_and(|(g, _)| *g == generation)
    }

    /// Ends each stream whose card is not on the open board.
    pub fn end_hidden_streams(&mut self) {
        // The stream of a Settings page (`settings:<page>`) stays while that page shows.
        let shows = |tab: &str| match tab.strip_prefix("settings:") {
            Some(page) => marionette_ui::settings::is_open(&self.shell) && marionette_ui::settings::current_page(&self.shell) == page,
            None => self.shell.board.shows(tab),
        };
        let hidden: Vec<String> = self.shell.streams.iter().filter(|(_, st)| !shows(&st.tab)).map(|(k, _)| k.clone()).collect();
        for key in hidden {
            self.end_stream(&key);
        }
    }

    /// The backend of a headless run without `--async`. It starts no worker thread (`parked`
    /// stays set), so a queued command never runs, and an action calls the backend at once.
    pub(crate) fn sync_backend(&self) -> Option<Backend> {
        self.parked.as_ref().and(self.backend.clone())
    }

    /// Asks the worker for every `WANTS` path of the enabled features, for the active session.
    pub fn fetch_wants(&mut self) {
        let open = self.open_panel_wants(true);
        let data = crate::data_wants(&self.shell);
        for path in crate::wants().into_iter().map(|p| self.shell.expand(p)).chain(open).chain(data) {
            let _ = self.cmds.send(Cmd::Get(path));
        }
    }

    /// Reads the session lists and the open panels again, after a post that changed one session
    /// row. The rest of the app data did not change (React `refreshSessions`).
    pub fn fetch_rows(&mut self) {
        let open = self.open_panel_wants(true);
        let lists = crate::wants().into_iter().filter(|p| p.starts_with("/api/sessions")).map(|p| self.shell.expand(p));
        let paths: Vec<String> = lists.chain(open).chain(crate::data_wants(&self.shell)).collect();
        for path in paths {
            let _ = self.cmds.send(Cmd::Get(path));
        }
    }

    /// The backend names a session from its first message, right after it takes the send. The rows
    /// load again 1 s after a turn starts, so the name shows while the model works (React
    /// `refreshSessionRowsAfterFirstSend`).
    pub fn refresh_started_row(&mut self, now: f64, tx: &mut rune::Tx) {
        let Some(due) = self.rows_due else { return };
        let due = due.unwrap_or(now + 1.0);
        if now < due {
            self.rows_due = Some(Some(due));
            tx.wake_at(due);
            return;
        }
        self.rows_due = None;
        let _ = self.cmds.send(Cmd::Sessions);
        for path in crate::data_wants(&self.shell) {
            let _ = self.cmds.send(Cmd::Get(path));
        }
    }

    /// Warms the transcripts of the rail rows, so a switch paints at once (LeftRail
    /// `prefetchSessionTranscripts(ids, 8)`): 400 ms after the folder lists change, the first 8
    /// rows of the folder lists whose transcript is not here load, two at a time. A warm load does
    /// not count as a change, so the warm-up does not go on through every session.
    pub fn prefetch_transcripts(&mut self, now: f64, tx: &mut rune::Tx) {
        let mut all: Vec<String> = Vec::new();
        for path in crate::data_wants(&self.shell) {
            let Some(Value::Array(rows)) = self.shell.get.get(&path) else { continue };
            all.extend(rows.iter().filter_map(|r| r.get("id").and_then(Value::as_str)).map(str::to_owned));
        }
        if all != self.prefetch.0 {
            let due = (!all.is_empty()).then_some(now + 0.4);
            self.prefetch = (all, due);
        }
        let Some(due) = self.prefetch.1 else { return };
        if now < due {
            tx.wake_at(due);
            return;
        }
        self.prefetch.1 = None;
        let talks = self.talks.borrow();
        let mut ids: Vec<String> = Vec::new();
        for id in &self.prefetch.0 {
            if ids.len() < 8 && !talks.contains_key(id) && !ids.contains(id) {
                ids.push(id.clone());
            }
        }
        drop(talks);
        if !ids.is_empty() {
            let _ = self.cmds.send(Cmd::Prefetch(ids));
        }
    }

    /// The output that the transcript holds for the command card `id` (`agentLinks.ts`).
    #[cfg(feature = "timeline")]
    pub fn command_output(&self, id: &str) -> String {
        use opencode_kit::model::{Message, Part};
        let talks = self.talks.borrow();
        let Some(t) = self.shell.active.as_deref().and_then(|a| talks.get(a)) else { return String::new() };
        let tools = t.messages.iter().rev().filter_map(|m| if let Message::Assistant(a) = m { Some(&a.parts) } else { None }).flatten();
        tools
            .filter_map(|p| if let Part::Tool(tool) = p { Some(tool) } else { None })
            .find(|tool| &*tool.id == id)
            .and_then(|tool| {
                // The text of the command itself, else the headline of an old row.
                let real = tool.payload.metadata()[marionette_wire::CARD_KEY]["output"].as_str().map(str::to_owned);
                real.or_else(|| tool.payload.output(&tool.status).map(std::borrow::Cow::into_owned))
            })
            .unwrap_or_default()
    }

    /// The unsent text and the quotes of a deleted chat go away.
    pub fn drop_draft(&mut self, id: &str) {
        if self.drafts.drop_chat(&mut self.storage, id) {
            self.shell.board.dirty = true;
            self.save_storage();
        }
    }

    /// Is the card of `tab` on the board, and the board open?
    fn panel_open(&self, tab: &str) -> bool {
        self.shell.board.open && self.shell.board.columns.iter().flatten().any(|t| t == tab)
    }

    /// Does `p` show: its board card is open, or the Settings overlay shows its page?
    fn shows(&self, p: &crate::Panel) -> bool {
        if p.page {
            marionette_ui::settings::is_open(&self.shell) && marionette_ui::settings::current_page(&self.shell) == p.tab
        } else {
            self.panel_open(p.tab)
        }
    }

    /// The expanded paths of a panel: its `WANTS`, then the paths the panel put in
    /// `shell.local["wants.<tab>"]` (`marionette_ui::shell::wants_key`).
    fn panel_paths(&self, p: &crate::Panel) -> Vec<String> {
        let own = self.shell.local(&marionette_ui::shell::wants_key(p.tab)).and_then(Value::as_array);
        let own = own.into_iter().flatten().filter_map(Value::as_str);
        p.wants.iter().copied().chain(own).map(|w| self.shell.expand(w)).collect()
    }

    /// The expanded `WANTS` paths of the open panels. `mark` records them as fetched now.
    pub fn open_panel_wants(&mut self, mark: bool) -> Vec<String> {
        let mut out = Vec::new();
        for p in crate::fetchers() {
            if !self.shows(&p) {
                continue;
            }
            out.extend(self.panel_paths(&p));
            if mark {
                self.panel_fetched.insert(p.tab, self.clock);
            }
        }
        out
    }

    /// Fetches the `WANTS` of a panel when its card opens and every `poll_ms` while it stays
    /// open (`idle_poll_ms` while no session runs a turn), and wakes the app when the next fetch
    /// is due.
    pub fn poll_panels(&mut self, now: f64, tx: &mut rune::Tx) {
        let busy = self.shell.sessions.iter().any(|r| r.busy);
        let started = busy && !self.was_busy;
        self.was_busy = busy;
        for p in crate::fetchers() {
            // A panel that polls slower while idle fetches at once when a turn starts.
            if started && p.idle_poll_ms != p.poll_ms {
                self.panel_fetched.remove(p.tab);
            }
            // A Settings page does not need a session.
            if !self.shows(&p) || (!p.page && self.shell.active.is_none()) {
                self.panel_fetched.remove(p.tab);
                continue;
            }
            let every = if busy { p.poll_ms } else { p.idle_poll_ms } as f64 / 1000.0;
            let due = match self.panel_fetched.get(p.tab) {
                None => true,
                Some(&last) => every > 0.0 && now - last >= every,
            };
            if due {
                // A headless run without `--async` starts no worker: a Settings page that opens
                // by a click reads here, as `load_now` does. A board card keeps its old path.
                let sync = if p.page { self.sync_backend() } else { None };
                for w in self.panel_paths(&p) {
                    match &sync {
                        Some(b) => {
                            let res = b.get(&w);
                            self.shell.store_get(w, res);
                        }
                        None => {
                            let _ = self.cmds.send(Cmd::Get(w));
                        }
                    }
                }
                self.panel_fetched.insert(p.tab, now);
            }
            if every > 0.0 {
                tx.wake_at(self.panel_fetched[p.tab] + every);
            }
        }
    }
}

impl Host {
    /// The Review badge of the panel bar while the board is shut (`RightDock.tsx`: 5 s, and 15 s
    /// while no session runs). The Review card reads its own list while the board is open.
    pub fn poll_reviews(&mut self, now: f64, tx: &mut rune::Tx) {
        if self.shell.board.open || self.shell.active.is_none() || self.sync_backend().is_some() {
            return;
        }
        let every = if self.shell.sessions.iter().any(|r| r.busy) { 5.0 } else { 15.0 };
        if now - self.reviews_at >= every {
            self.reviews_at = now;
            let _ = self.cmds.send(Cmd::Get("/api/reviews".into()));
        }
        tx.wake_at(self.reviews_at + every);
    }

    /// React `processUsage.ts` `schedulePoll`: `GET /api/usage` each 2 s while a session runs, else
    /// each 10 s.
    #[cfg(feature = "statusbar")]
    pub fn poll_usage(&mut self, now: f64, tx: &mut rune::Tx) {
        if self.shell.active.is_some() && self.sync_backend().is_none() {
            tx.wake_at(self.step_usage(now));
        }
    }

    /// Reads the usage when it is time. Returns the time of the next step.
    #[cfg(feature = "statusbar")]
    fn step_usage(&mut self, now: f64) -> f64 {
        let mut every: f64 = if self.shell.sessions.iter().any(|r| r.busy) { 2.0 } else { 10.0 };
        // `processUsage.ts`: a switch shows the last numbers of the chat and reads again at once,
        // then up to 8 times, 150 ms after the last read, while a reply has no numbers of the chat.
        let switched = self.usage_for != self.shell.active;
        if switched {
            self.usage_for = self.shell.active.clone();
            self.usage_tries = 0;
            self.forget_usage();
            self.usage_again = false;
            if let Some(known) = self.shell.active.as_ref().and_then(|id| self.usages.get(id)) {
                self.shell.get.insert(USAGE.into(), known.clone());
            }
        }
        if self.usage_again {
            every = 0.15;
        }
        // One read at a time: the backend answers them one after the other. A reply can be lost.
        if self.usage_waits && !switched {
            every = every.max(10.0);
        }
        if switched || now - self.usage_at >= every {
            self.usage_at = now;
            self.usage_waits = true;
            let _ = self.cmds.send(Cmd::Get(USAGE.into()));
        }
        self.usage_at + every
    }

    /// The numbers of the chat before never show in the next one, also when its read fails.
    #[cfg(feature = "statusbar")]
    fn forget_usage(&mut self) {
        self.shell.get.remove(USAGE);
        self.shell.get_errors.remove(USAGE);
    }

    /// The reply gave no numbers of the open chat: a quick read follows, 8 at most after a switch.
    #[cfg(feature = "statusbar")]
    fn retry_usage(&mut self) -> bool {
        self.usage_again = self.usage_tries < 8;
        self.usage_tries += u32::from(self.usage_again);
        self.usage_again
    }

    /// A reply of `GET /api/usage`. `None` when it must not show: it is of another chat, or it is
    /// unavailable while good numbers of the open chat show (`processUsage.ts` `otherSession`,
    /// `hidesKnown`).
    #[cfg(feature = "statusbar")]
    pub fn take_usage(&mut self, res: Result<Value, String>) -> Option<Result<Value, String>> {
        self.usage_waits = false;
        self.usage_again = false;
        let Ok(v) = &res else {
            self.retry_usage();
            return Some(res);
        };
        let failed = |part: &str| v[part]["read_status"] == "unavailable";
        let owner = usage_owner(Some(v)).map(str::to_owned);
        if let Some(id) = owner.clone().filter(|_| !failed("session_total") && !failed("session")) {
            self.usages.insert(id, v.clone());
        }
        let active = self.shell.active.as_deref();
        if owner.is_some() && owner.as_deref() != active {
            self.retry_usage();
            return None;
        }
        let known = active.is_some_and(|id| self.usages.contains_key(id));
        // `sessionUsageUnavailable`.
        let unavailable = failed("session_total") || (v["session_total"].is_null() && failed("session"));
        if known && unavailable && self.retry_usage() {
            return None;
        }
        Some(res)
    }

    /// React `sessionStateFeed`: `GET /api/session/state` of the active chat every 4 s, and every
    /// second while a nested session of it works. A chat switch reads at once.
    pub fn poll_session_state(&mut self, now: f64, tx: &mut rune::Tx) {
        use marionette_ui::shell::SESSION_STATE;
        let Some(sid) = self.shell.active.clone().filter(|_| self.sync_backend().is_none()) else {
            self.state_at = None;
            return;
        };
        let nest = self.shell.get(SESSION_STATE).and_then(|v| v["nest"]["children"].as_array()).is_some_and(|c| c.iter().any(|c| c["status"] == "working"));
        let every = if nest { 1.0 } else { 4.0 };
        if self.state_at.as_ref().is_none_or(|(s, at)| *s != sid || now - at >= every) {
            let _ = self.cmds.send(Cmd::Get(self.shell.expand(SESSION_STATE)));
            self.state_at = Some((sid, now));
        }
        if let Some((_, at)) = &self.state_at {
            tx.wake_at(at + every);
        }
    }
}

/// The session that a usage reply is for.
#[cfg(feature = "statusbar")]
fn usage_owner(v: Option<&Value>) -> Option<&str> {
    v?["session_total"]["session_id"].as_str().filter(|id| !id.is_empty())
}

#[cfg(feature = "composer")]
impl Host {
    /// React `usePolling(fetchContextUsage, 5000)`: the context chip and its panel follow a long
    /// turn live. The end of a turn and a compaction change the numbers too, so the chip reads them
    /// at once and once more after the pause. Then it stays still while the panel is shut.
    pub fn poll_context(&mut self, now: f64, tx: &mut rune::Tx) {
        let Some(sid) = self.shell.active.clone().filter(|_| self.sync_backend().is_none()) else { return };
        let open = self.shell.local(marionette_ui::shell::CONTEXT_DETAILS).and_then(Value::as_bool) == Some(true);
        let busy = self.shell.sessions.iter().any(|r| r.busy && r.id == sid);
        if !open && !busy && self.context_left == 0 {
            self.context_at = now;
            return;
        }
        if self.context_left == CONTEXT_AFTER || now - self.context_at >= CONTEXT_POLL_S {
            self.context_left = self.context_left.saturating_sub(1);
            self.context_at = now;
            let _ = self.cmds.send(Cmd::Get(self.shell.expand(mn_composer::CONTEXT)));
        }
        tx.wake_at(self.context_at + CONTEXT_POLL_S);
    }
}

#[cfg(feature = "processes")]
impl Host {
    /// React `useProcessRows` and `OUTPUT_POLL_MS`. The composer chip reads the list of the
    /// active chat while the card is shut, so the list polls whenever a chat is open: each second
    /// while a command runs, else each 3 s. A chat switch fetches at once. While the card shows
    /// a command, its output polls each 500 ms while it runs, and once more when it ends.
    pub fn poll_processes(&mut self, now: f64, tx: &mut rune::Tx) {
        use marionette_ui::shell::{OPEN_PROCESS, PROCESSES};
        let Some(sid) = self.shell.active.clone() else {
            self.processes_at = None;
            self.process_out_at = None;
            return;
        };
        let rows = mn_processes::rows(&self.shell);
        let every = if rows.iter().any(|r| r.running) { mn_processes::LIST_POLL_RUNNING_MS } else { mn_processes::LIST_POLL_IDLE_MS } as f64 / 1000.0;
        let due = match &self.processes_at {
            Some((s, last)) => *s != sid || now - last >= every,
            None => true,
        };
        if due {
            let _ = self.cmds.send(Cmd::Get(self.shell.expand(PROCESSES)));
            self.processes_at = Some((sid.clone(), now));
        }
        tx.wake_at(self.processes_at.as_ref().map_or(now, |p| p.1) + every);

        let open = self.panel_open(mn_processes::TAB).then(|| self.shell.local(OPEN_PROCESS)).flatten();
        let target = open.filter(|v| v.get("for").and_then(Value::as_str) == Some(sid.as_str())).and_then(|v| v.get("id")).and_then(Value::as_str);
        let Some(row) = target.and_then(|id| mn_processes::match_process(&rows, id)) else {
            self.process_out_at = None;
            return;
        };
        let every = mn_processes::OUTPUT_POLL_MS as f64 / 1000.0;
        // The last read of an ended command failed: read again. A 404 is a record that is gone.
        let failed = self.shell.get_error(&mn_processes::output_path(&row.job_id)).is_some_and(|e| !e.contains("HTTP 404:"));
        let due = match &self.process_out_at {
            Some((job, ran, last)) => *job != row.job_id || ((row.running || failed) && now - last >= every) || (*ran && !row.running),
            None => true,
        };
        if due {
            let _ = self.cmds.send(Cmd::Get(mn_processes::output_path(&row.job_id)));
            self.process_out_at = Some((row.job_id.clone(), row.running, now));
        }
        if row.running || failed {
            tx.wake_at(self.process_out_at.as_ref().map_or(now, |p| p.2) + every);
        }
    }
}

#[cfg(feature = "editor")]
impl mn_editor::EditorHost for Host {
    fn editor(&self) -> &mn_editor::Editor {
        &self.editor
    }
    fn editor_mut(&mut self) -> &mut mn_editor::Editor {
        &mut self.editor
    }
    fn shell_mut(&mut self) -> &mut Shell {
        &mut self.shell
    }
    fn can_dialog(&self) -> bool {
        !self.headless
    }
}

#[cfg(feature = "terminal")]
impl mn_terminal::TerminalHost for Host {
    fn term(&self) -> &mn_terminal::Terminal {
        &self.terminal
    }
    fn term_mut(&mut self) -> &mut mn_terminal::Terminal {
        &mut self.terminal
    }
    fn term_shell_mut(&mut self) -> &mut Shell {
        &mut self.shell
    }
}

#[cfg(feature = "terminal")]
mn_terminal::surface_host!(Host);

#[cfg(feature = "web")]
impl marionette_web::WebHost for Host {
    fn web(&self) -> &marionette_web::Web {
        &self.web
    }
    fn web_mut(&mut self) -> &mut marionette_web::Web {
        &mut self.web
    }
}

#[cfg(feature = "composer")]
impl mn_composer::ComposerHost for Host {
    fn edit(&self) -> &TextEdit {
        &self.edit
    }
    fn edit_mut(&mut self) -> &mut TextEdit {
        &mut self.edit
    }
    fn busy(&self) -> bool {
        ComposerHost::composer_busy(self)
    }
    fn send(&mut self, tx: &mut Tx) {
        ComposerHost::composer_send(self, tx)
    }
    fn stop(&mut self, tx: &mut Tx) {
        ComposerHost::composer_stop(self, tx)
    }
    fn steer(&mut self, interrupt: bool, tx: &mut Tx) {
        // "Edit-resubmit must start a new loop, not silently steer into a dead turn."
        if self.edits.state.editing_index().is_some() || self.edits.state.can_revert() {
            if !self.edits.state.busy() {
                self.stop_local();
                ComposerHost::composer_send(self, tx);
            }
            tx.instant();
            return;
        }
        self.steer_input(interrupt);
        tx.instant();
    }
    fn queue_add(&mut self, tx: &mut Tx) {
        self.queue_input();
        tx.instant();
    }
    fn images(&self) -> &[mn_composer::attach::Pasted] {
        &self.pasted
    }
    fn attach(&mut self, name: String, mime: &'static str, bytes: std::sync::Arc<[u8]>, document: bool, tx: &mut Tx) {
        let Some(session) = self.shell.active.clone().filter(|s| !s.is_empty()) else {
            return self.upload_failed(mn_composer::attach::NO_CHAT.into(), tx);
        };
        let images = self.pasted.iter().filter(|p| p.is_image()).count() + self.uploads.values().filter(|u| !u.document && u.session == session).count();
        if !document && images >= mn_composer::attach::MAX_IMAGES {
            self.flash_upload_error("Maximum 8 images allowed per message".into());
            tx.instant();
            return;
        }
        self.upload_tag += 1;
        let tag = self.upload_tag;
        self.uploads.insert(tag, Upload { session, name: name.clone(), mime, bytes: bytes.clone(), document });
        let _ = self.cmds.send(Cmd::Upload { tag, name, mime, bytes });
        tx.instant();
    }
    /// The disk reads run on their own thread, so a slow disk does not stop the window.
    fn read_files(&mut self, job: mn_composer::attach::ReadJob, tx: &mut Tx) {
        let (Some(wake), None) = (self.waker.clone(), self.sync_backend()) else {
            let done = job.run();
            return mn_composer::attach::finish_read(self, done, tx);
        };
        let evs = self.ev_tx.clone();
        std::thread::spawn(move || {
            let _ = evs.send(crate::net::Ev::FilesRead(job.run()));
            wake();
        });
    }
    fn upload_failed(&mut self, error: String, tx: &mut Tx) {
        self.flash_upload_error(error);
        tx.instant();
    }
    fn remove_image(&mut self, index: usize) {
        if index < self.pasted.len() {
            self.pasted.remove(index);
        }
        self.upload_error = None;
    }
    fn clear_images(&mut self) {
        self.pasted.clear();
        self.upload_error = None;
    }
    #[cfg(feature = "timeline")]
    fn preview_image(&mut self, path: &str, tx: &mut Tx) {
        tx.instant();
        crate::sv::peek::open_image(self, path, tx);
    }
    fn upload_error(&self) -> Option<String> {
        self.upload_error.as_ref().filter(|(_, at)| wall_ms() - at < UPLOAD_ERROR_MS).map(|(m, _)| m.clone())
    }
    fn queue_op(&mut self, op: mn_composer::queue::Op, tx: &mut Tx) {
        use mn_composer::queue::{Op, Wait, items};
        let list = items(self);
        match op {
            Op::Remove(id) => self.queue_remove(&id, None),
            Op::Clear => self.queue_clear(),
            Op::SendNow(id) => self.queue_send_now(&id),
            Op::Move { from, to } => self.queue_move(list.into_iter().filter(|i| i.wait == Wait::Turn).map(|i| i.id).collect(), from, to),
            Op::Edit(id) => {
                if let Some(item) = list.iter().find(|i| i.id == id) {
                    self.queue_edit(item, tx);
                }
            }
        }
        tx.instant();
    }
    fn queue_error(&self) -> Option<String> {
        Host::queue_error(self)
    }
    #[cfg(feature = "settings")]
    fn routines_pane(&self) -> Option<rune::El> {
        Some(mn_settings_advanced::routines(self))
    }
    fn local_exchange(&mut self, user: &str, reply: Option<String>) {
        self.local_row("user", user);
        if let Some(r) = reply {
            self.local_row("assistant", &r);
        }
    }
    fn quotes(&self) -> Vec<marionette_wire::quoted::QuoteItem> {
        self.composer_quotes()
    }
    fn open_quote(&self) -> Option<usize> {
        Host::open_quote(self)
    }
    fn set_open_quote(&mut self, index: Option<usize>) {
        Host::set_open_quote(self, index)
    }
    fn remove_quote(&mut self, index: usize) {
        Host::remove_quote(self, index)
    }
    fn edit_flow(&self) -> &mn_composer::edit_flow::EditState {
        &self.edits.state
    }
    fn edit_event(&mut self, event: mn_composer::edit_flow::Event, tx: &mut Tx) {
        self.edit_step(event, tx);
    }
}

/// The backend path that gives the image `path` (React `api.imageUrl`).
pub(crate) fn image_path(path: &str) -> String {
    format!("/api/image?path={}", marionette_client::encode(path))
}

/// The storage key of the app size, in steps of Zoom In.
const ZOOM: &str = "marionette-rune.zoom";
const ZOOM_MOST: i32 = 6;

/// `SHELL_RESIZE_SETTLE_MS` (`RightPane.tsx`), in seconds.
pub const BOARD_SETTLE: f64 = 0.25;

/// `shell.local` key: the session that a switch opens now (React `switchingSessionId`). The rail
/// draws its spinner from it.
pub const RAIL_SWITCHING: &str = "rail.switching";

/// Writes `file` in one step. False when that was not possible.
pub(crate) fn write_storage(file: &std::path::Path, storage: &Storage) -> bool {
    let map: serde_json::Map<String, Value> = storage.iter().map(|(k, v)| (k.clone(), Value::String(v.clone()))).collect();
    if let Some(dir) = file.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let tmp = file.with_extension("json.tmp");
    std::fs::write(&tmp, Value::Object(map).to_string()).is_ok() && std::fs::rename(&tmp, file).is_ok()
}

/// A storage JSON object: key to value text. A value that is not a string keeps its JSON text.
pub(crate) fn parse_storage(text: &str) -> Storage {
    match serde_json::from_str::<Value>(text) {
        Ok(Value::Object(m)) => m
            .into_iter()
            .map(|(k, v)| {
                let v = match v {
                    Value::String(s) => s,
                    other => other.to_string(),
                };
                (k, v)
            })
            .collect(),
        _ => Storage::new(),
    }
}

/// The React transcript scroll gutter (`::-webkit-scrollbar { width: 7px }`, `index.css`).
#[cfg(feature = "timeline")]
const SCROLL_GUTTER: f32 = 7.0;
/// The gap React keeps between the text and the panel bar pill (`DOCK_CLEARANCE_GAP_PX`).
#[cfg(feature = "timeline")]
const DOCK_CLEARANCE_GAP: f32 = 8.0;

/// The reading column width and the room on its right for the panel bar pill, from the chat
/// pane and the pill of the last layout, as React measures them (`feedContentLayoutClass`:
/// `max-w-3xl mx-auto px-6`, and `dockClearancePad`). Before the first layout: the widest column.
#[cfg(feature = "timeline")]
fn column_fit() -> (f32, f32) {
    use marionette_ui::tokens::rem;
    let pane = rune::memo::window_layout_with("chat-pane", |r| [(r[0] * 4.0).round() as i32, (r[2] * 4.0).round() as i32]);
    let Some([x, w]) = pane else { return (rem(45.0), 0.0) };
    let (pane_x, pane_w) = (x as f32 / 4.0, w as f32 / 4.0);
    let base = rem(1.5);
    let inner = (pane_w - SCROLL_GUTTER).max(0.0);
    let outer = inner.min(rem(48.0));
    let column_right = pane_x + (inner + outer) / 2.0;
    let pill = rune::memo::window_layout_with("panelbar", |r| (r[0] * 4.0).round() as i32).map(|x| x as f32 / 4.0);
    let extra = pill.map_or(0.0, |left| (column_right - base - (left - DOCK_CLEARANCE_GAP)).max(0.0));
    ((outer - 2.0 * base - extra).max(0.0), extra)
}

/// The widest that a table can get around the centre of the reading column ([`column_fit`]): clear
/// of the pane's sides, its scroll gutter and the pill. All reads are in steps of 4 pt.
#[cfg(feature = "timeline")]
fn table_room() -> Option<f32> {
    let step = |v: f32| (v / 4.0).floor() as i32;
    let [x, w] = rune::memo::window_layout_with("chat-pane", move |r| [step(r[0]), step(r[2])])?;
    let pill = rune::memo::window_layout_with("panelbar", move |r| step(r[0]));
    let (pane_x, pane_w) = (x as f32 * 4.0, w as f32 * 4.0);
    let (base, inner) = (marionette_ui::tokens::rem(1.5), (pane_w - SCROLL_GUTTER).max(0.0));
    let clear = pill.map(|left| left as f32 * 4.0 - pane_x - DOCK_CLEARANCE_GAP);
    let column_end = (inner + inner.min(marionette_ui::tokens::rem(48.0))) / 2.0 - base;
    let extra = clear.map_or(0.0, |clear| (column_end - clear).max(0.0));
    let centre = (inner - extra) / 2.0;
    let end = clear.map_or(inner - base, |clear| clear.min(inner - base));
    let half = (centre - base).min(end - centre).max(0.0);
    Some((half * 2.0 / 4.0).floor() * 4.0)
}

/// Opens `url` in the default browser (Electron `shell.openExternal`). Only `http`, `https` and
/// `mailto` URLs open. True when the system took it.
///
/// On Windows the shell opens it. `explorer <url>` opens a folder in place of the browser when the
/// URL has a query, as each sign-in URL has.
pub fn open_url(url: &str) -> bool {
    if !["http://", "https://", "mailto:"].iter().any(|p| url.starts_with(p)) {
        return false;
    }
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};
        let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<u16>>();
        let (verb, target) = (wide("open"), wide(url));
        // SAFETY: both strings end in NUL and live longer than the call. The other pointers are null.
        let code = unsafe { ShellExecuteW(std::ptr::null_mut(), verb.as_ptr(), target.as_ptr(), std::ptr::null(), std::ptr::null(), SW_SHOWNORMAL) };
        // A value over 32 is a success.
        code as usize > 32
    }
    #[cfg(not(windows))]
    {
        let opener = if cfg!(target_os = "macos") { "/usr/bin/open" } else { "xdg-open" };
        let child = std::process::Command::new(opener).arg(url).spawn();
        // The wait takes the ended opener away, and the window does not wait for it.
        child.map(|mut c| drop(std::thread::spawn(move || c.wait()))).is_ok()
    }
}

/// True when the palette part draws its view (`mn_palette::BUILT`). Until then the app does not
/// open the palette modal, because a modal that draws nothing holds every key of the window.
pub fn palette_built() -> bool {
    #[cfg(feature = "palette")]
    return mn_palette::BUILT;
    #[cfg(not(feature = "palette"))]
    return false;
}

#[cfg(test)]
mod pilot_name_tests {
    use super::pilot_name;

    /// React `pilotName`: the toast names the model, not the provider prefix.
    #[test]
    fn pilot_name_takes_the_last_part() {
        assert_eq!(pilot_name("openrouter:deepseek/deepseek-v4.1-flash"), "deepseek-v4.1-flash");
        assert_eq!(pilot_name("anthropic:claude-opus-5-5"), "claude-opus-5-5");
        assert_eq!(pilot_name("local:openai-compatible-127-0-0-1-8901/stub-1"), "stub-1");
        assert_eq!(pilot_name("stub-1"), "stub-1");
        assert_eq!(pilot_name("x/"), "x/");
    }
}

#[cfg(all(test, feature = "rail"))]
mod remove_follow_tests {
    use super::*;
    use serde_json::json;

    const ARCHIVE: &str = "/api/sessions/archive";

    /// The session `a2` is on screen in folder `/w/a`, which also holds `a1` and the newer `a3`.
    fn host() -> Host {
        let mut h = Host::new();
        h.shell.store_get("/api/workspace".into(), Ok(json!({"repo": "/w/a", "home": "/h", "recents": ["/w/a"]})));
        let row = |id: &str, created: f64| json!({"id": id, "title": id, "repo": "/w/a", "created": created, "updated": created});
        h.shell.store_get(mn_rail::folder_path("/w/a"), Ok(json!([row("a1", 1.0), row("a2", 2.0), row("a3", 3.0)])));
        h.shell.active = Some("a2".into());
        h
    }

    /// React `followUpAfterSessionRemove`: archiving the session on screen opens the newest
    /// open session left in its folder.
    #[test]
    fn archive_of_the_open_session_switches_to_the_newest_left() {
        let mut h = host();
        h.act(Action::Post { path: ARCHIVE.into(), body: json!({"session": "a2", "archived": true}) });
        assert!(!h.follow_remove(), "no step before the reply");
        reply(&mut h, Ok(json!({"ok": true})));
        assert!(h.follow_remove());
        assert_eq!(h.shell.active.as_deref(), Some("a3"));
        assert!(h.remove_follow.is_none());
    }

    fn reply(h: &mut Host, res: Result<Value, String>) {
        crate::handle(h, crate::net::Ev::Posted(ARCHIVE.into(), res));
    }

    /// The replies come in the order of the posts: the first one is of the other session.
    #[test]
    fn two_archives_each_take_their_own_reply() {
        let mut h = host();
        for id in ["a1", "a2"] {
            h.act(Action::Post { path: ARCHIVE.into(), body: json!({"session": id, "archived": true}) });
        }
        reply(&mut h, Err("HTTP 500: no".into()));
        h.follow_remove();
        assert_eq!(h.shell.active.as_deref(), Some("a2"));
        reply(&mut h, Ok(json!({"ok": true})));
        h.follow_remove();
        assert_ne!(h.shell.active.as_deref(), Some("a2"));
    }

    /// A failed archive keeps the session on screen. An unarchive or an archive of another
    /// session never moves the screen.
    #[test]
    fn a_failed_or_other_archive_keeps_the_screen() {
        let mut h = host();
        h.act(Action::Post { path: ARCHIVE.into(), body: json!({"session": "a2", "archived": true}) });
        reply(&mut h, Err("HTTP 500: no".into()));
        h.follow_remove();
        assert_eq!(h.shell.active.as_deref(), Some("a2"));
        h.act(Action::Post { path: ARCHIVE.into(), body: json!({"session": "a1", "archived": true}) });
        assert!(h.remove_follow.is_none());
        h.act(Action::Post { path: ARCHIVE.into(), body: json!({"session": "a2", "archived": false}) });
        assert!(h.remove_follow.is_none());
    }

    #[test]
    fn a_failed_delete_after_a_new_chat_gives_the_row_back() {
        const DELETE: &str = "/api/sessions/delete";
        let mut h = host();
        h.act(Action::Post { path: DELETE.into(), body: json!({"id": "a1"}) });
        crate::on_created(&mut h, &json!({"id": "n", "title": "n", "repo": "/w/a", "created": 4.0}));
        crate::handle(&mut h, crate::net::Ev::Posted(DELETE.into(), Err("HTTP 500: no".into())));
        let list = h.shell.get(&mn_rail::folder_path("/w/a")).and_then(Value::as_array).unwrap();
        assert_eq!(list.iter().filter_map(|r| r["id"].as_str()).collect::<Vec<_>>(), ["n", "a1", "a2", "a3"]);
    }
}

#[cfg(test)]
mod chat_file_tests {
    use super::*;
    use serde_json::json;

    fn host() -> (Host, Receiver<Cmd>) {
        let mut h = Host::new();
        let (cmds, rx) = channel();
        h.cmds = cmds;
        h.shell.active = Some("files-a".into());
        (h, rx)
    }

    fn reads(rx: &Receiver<Cmd>) -> Vec<String> {
        rx.try_iter().filter_map(|c| if let Cmd::GetBytes(p) = c { Some(p) } else { None }).collect()
    }

    fn image(byte: u8) -> Result<marionette_client::Bytes, String> {
        Ok(marionette_client::Bytes { data: vec![byte].into(), kind: "image/png".into() })
    }

    /// The images of a message keep the stored order, and one that failed loads at the next read.
    #[test]
    fn stored_images_keep_their_order_and_load_again() {
        let (mut h, rx) = host();
        let att = |kind: &str, name: &str| json!({"kind": kind, "ref": name, "name": name});
        let list = [att("image", "one.png"), att("document", "map.md"), att("image", "two.png")];
        let mid = "msg_files-a_000000_u".to_owned();
        let names = || opencode_kit::model::user_files("msg_files-a_000000_u").iter().map(|f| f.name.clone()).collect::<Vec<_>>();
        h.read_files(mid.clone(), &list);
        assert_eq!(reads(&rx).len(), 2);
        h.on_user_image(&image_path("two.png"), &image(2));
        h.image_tries.insert(image_path("one.png"), 5);
        h.on_user_image(&image_path("one.png"), &Err("HTTP 500: no".into()));
        assert_eq!(names(), ["two.png", "map.md"]);
        h.read_files(mid, &list);
        assert_eq!(reads(&rx), [image_path("one.png")]);
        h.on_user_image(&image_path("one.png"), &image(1));
        assert_eq!(names(), ["one.png", "two.png", "map.md"]);
    }

    /// A chat that opens while the new chat has no session yet shows its own draft.
    #[test]
    fn the_text_of_a_new_chat_does_not_go_into_another_chat() {
        let (mut h, _rx) = host();
        h.parked = None;
        h.shell.sessions = ["files-a", "b"].iter().filter_map(|id| marionette_ui::SessionInfo::from_api(&json!({"id": id, "title": id}))).collect();
        h.sync_drafts();
        h.open("b");
        h.edit = TextEdit::new("draft of b");
        h.open("files-a");
        h.act(Action::NewSession);
        h.edit = TextEdit::new("xyz");
        h.open("b");
        assert_eq!(h.edit.text, "draft of b");
        crate::on_created(&mut h, &json!({"id": "new", "title": "New session"}));
        h.open("new");
        assert_eq!(h.edit.text, "xyz");
    }

    /// The rail `+` on an empty folder: the session comes before any list has its row.
    #[test]
    fn the_text_of_a_left_new_chat_goes_to_the_file_when_the_list_has_it() {
        let (mut h, _rx) = host();
        h.parked = None;
        h.shell.sessions = ["files-a", "b"].iter().filter_map(|id| marionette_ui::SessionInfo::from_api(&json!({"id": id, "title": id}))).collect();
        h.sync_drafts();
        for (id, sealed) in [("plain", false), ("secret", true)] {
            h.open("files-a");
            h.act(Action::NewSession);
            h.edit = TextEdit::new(id);
            h.open("b");
            h.end_left_new_chat(Some(id));
            h.sync_drafts();
            assert!(!h.storage.get(crate::drafts::STORE_KEY).is_some_and(|s| s.contains(id)));
            h.shell.store_get("/api/sessions?repo=/n".into(), Ok(json!([{"id": id, "sealed": sealed}])));
            h.sync_drafts();
            assert_eq!(h.storage.get(crate::drafts::STORE_KEY).is_some_and(|s| s.contains(id)), !sealed, "{id}");
            h.shell.creating = None;
        }
    }

    #[test]
    fn the_line_about_a_refused_file_stays_when_the_new_chat_comes() {
        let (mut h, _rx) = host();
        h.parked = None;
        h.sync_drafts();
        h.act(Action::NewSession);
        h.sync_drafts();
        h.flash_upload_error("Add the file again".into());
        crate::on_created(&mut h, &json!({"id": "new", "title": "New session"}));
        assert!(h.upload_error.is_some());
    }

    /// A stored image in the composer (the edit of a queued prompt) loads as one of a message does.
    #[test]
    fn an_image_in_the_composer_loads_again() {
        let (mut h, rx) = host();
        let image = || mn_composer::attach::Pasted::new("one.png".into(), "one.png".into(), "image/png".into(), std::sync::Arc::from([]));
        h.pasted.push(image());
        h.pasted_kept.insert("b".into(), vec![image()]);
        h.read_images_again();
        assert_eq!(reads(&rx), [image_path("one.png")], "a new connection reads it one time");
        h.on_user_image(&image_path("one.png"), &Err("HTTP 500: no".into()));
        assert_eq!(h.image_tries.get(&image_path("one.png")), Some(&1), "a failed read has another try");
    }

    #[test]
    fn the_uploads_of_another_chat_do_not_count() {
        let (mut h, _rx) = host();
        for tag in 100..108 {
            h.uploads.insert(tag, Upload { session: "b".into(), name: "x.png".into(), mime: "image/png", bytes: std::sync::Arc::from([1]), document: false });
        }
        mn_composer::ComposerHost::attach(&mut h, "n.png".into(), "image/png", std::sync::Arc::from([1]), false, &mut Tx::default());
        assert_eq!((h.uploads.len(), h.upload_error.is_some()), (9, false));
    }

    #[test]
    fn blanks_in_a_failed_new_chat_do_not_hide_the_draft() {
        let (mut h, _rx) = host();
        h.parked = None;
        h.sync_drafts();
        h.edit = TextEdit::new("draft of a");
        h.act(Action::NewSession);
        h.edit = TextEdit::new("  ");
        h.new_chat_failed();
        assert_eq!(h.edit.text, "draft of a");
        // The blanks around a typed text stay.
        h.shell.creating = None;
        h.act(Action::NewSession);
        h.edit = TextEdit::new("    code\n");
        h.new_chat_failed();
        assert_eq!(h.edit.text, "draft of a\n\n    code\n");
    }

    #[test]
    #[cfg(feature = "timeline")]
    fn one_reply_serves_each_wait_for_an_image() {
        let (mut h, rx) = host();
        h.load_peek_image("one.png", &mut Tx::default());
        h.load_peek_image("one.png", &mut Tx::default());
        let path = reads(&rx).remove(0);
        h.shell.store_bytes(path.clone(), image(1));
        h.poll_peeks();
        assert!(h.peeks.is_empty() && reads(&rx).is_empty() && h.shell.bytes(&path).is_none());
    }

    /// `view_image` reads workspace files, and `/api/image` gives only uploads.
    #[test]
    #[cfg(feature = "timeline")]
    fn a_workspace_image_loads_from_the_file_route() {
        let (mut h, rx) = host();
        h.load_peek_image("shots/page.png", &mut Tx::default());
        let first = reads(&rx).remove(0);
        h.shell.store_bytes(first, Err("HTTP 403: no".into()));
        h.poll_peeks();
        let next = reads(&rx);
        assert_eq!(next, [image_path("shots/page.png").replace("/api/image", "/api/file/raw")]);
        h.shell.store_bytes(next[0].clone(), Err("HTTP 404: no".into()));
        h.poll_peeks();
        assert!(h.peeks.is_empty() && reads(&rx).is_empty());
    }

    /// The tool says that it is a file, so a name with no extension opens.
    #[test]
    #[cfg(feature = "timeline")]
    fn a_file_row_with_a_bare_name_opens() {
        let (mut h, _rx) = host();
        h.open_goal("c1", "read_file", "Makefile", &mut Tx::default());
        assert_eq!(h.shell.local(marionette_ui::shell::OPEN_FILE).unwrap()["path"], "Makefile");
    }
}

/// The part of the id of each local row (`Host::local_row`).
pub const LOCAL_ROW: &str = "say";

/// `display` with the kept turn end chips of `list` at the end of their turns (React
/// `mergeLocalTurnTerminals`). A chip with no turn yet takes the last prompt of `display`: the
/// first load after its turn holds that prompt. A turn that has a chip keeps it.
fn with_terminals(list: &mut [(Option<usize>, Value)], display: &[Value]) -> Vec<Value> {
    // The prompts that the backend stores: a local command row does not count.
    // A message that the running turn read (`steer`) starts no turn.
    let user = |r: &Value| r["type"] == "message" && r["role"] == "user" && r["_local"] != true && r["steer"] != true;
    let users = display.iter().filter(|r| user(r)).count();
    for entry in list.iter_mut() {
        if entry.0.is_none() {
            entry.0 = users.checked_sub(1);
        }
    }
    let mut rows = display.to_vec();
    for (turn, row) in list.iter() {
        let Some(turn) = *turn else {
            // A chat with no prompt yet: the row of a slash command.
            rows.push(row.clone());
            continue;
        };
        // The rows of the turn: after its prompt, up to the next prompt.
        let mut seen = 0usize;
        let (mut start, mut end) = (None, rows.len());
        for (i, r) in rows.iter().enumerate() {
            if user(r) {
                if seen == turn + 1 {
                    end = i;
                    break;
                }
                if seen == turn {
                    start = Some(i);
                }
                seen += 1;
            }
        }
        let Some(start) = start else { continue };
        if row["type"] == "turn_terminal" && rows[start..end].iter().any(|r| r["type"] == "turn_terminal") {
            continue;
        }
        rows.insert(end, row.clone());
    }
    rows
}

#[cfg(all(test, feature = "statusbar"))]
mod usage_tests {
    use super::*;
    use serde_json::json;

    fn reply(id: &str, tokens: u64) -> Value {
        json!({"session": {}, "session_total": {"session_id": id, "tokens_used": tokens}})
    }

    /// The numbers of another chat never show, and a chat keeps its own while a read fails.
    #[test]
    fn a_usage_reply_shows_only_for_its_chat() {
        let mut h = Host::new();
        h.shell.active = Some("b".into());
        assert_eq!(h.take_usage(Ok(reply("a", 5))), None);
        assert_eq!(h.usages["a"], reply("a", 5), "the numbers wait for a switch back");
        let bare = json!({"session": {}, "session_total": {"read_status": "unavailable"}});
        assert_eq!(h.take_usage(Ok(bare.clone())), Some(Ok(bare.clone())), "nothing better is known");
        assert_eq!(h.take_usage(Ok(reply("b", 7))), Some(Ok(reply("b", 7))));
        h.usage_tries = 0;
        for _ in 0..8 {
            assert_eq!(h.take_usage(Ok(bare.clone())), None);
        }
        assert_eq!(h.take_usage(Ok(bare.clone())), Some(Ok(bare)));
        assert_eq!(h.take_usage(Err("down".into())), Some(Err("down".into())));
    }

    #[test]
    fn a_switch_reads_and_then_tries_8_times() {
        let mut h = Host::new();
        let (tx, sent) = channel();
        h.cmds = tx;
        h.shell.active = Some("a".into());
        // The known numbers show, and they are no reply.
        h.usages.insert("a".into(), reply("a", 5));
        for n in 0..12 {
            h.step_usage(100.0 + f64::from(n) * 0.2);
            h.take_usage(Ok(reply("b", 1)));
        }
        assert_eq!(sent.try_iter().count(), 9);
    }

    #[test]
    fn a_switch_shows_the_last_numbers_and_sends_one_read() {
        let mut h = Host::new();
        let (tx, sent) = channel();
        h.cmds = tx;
        h.shell.active = Some("a".into());
        h.step_usage(100.0);
        h.step_usage(100.5);
        assert_eq!(sent.try_iter().count(), 1, "the next read waits for the reply");
        let a = h.take_usage(Ok(reply("a", 5))).unwrap();
        h.shell.store_get(USAGE.into(), a);
        h.shell.active = Some("b".into());
        h.step_usage(101.0);
        assert_eq!(h.shell.get(USAGE), None, "nothing is known of the new chat");
        h.shell.active = Some("a".into());
        h.take_usage(Ok(reply("b", 9)));
        h.shell.get.insert(USAGE.into(), json!(null));
        h.step_usage(101.1);
        assert_eq!(h.shell.get(USAGE), Some(&reply("a", 5)));
        assert_eq!(sent.try_iter().count(), 2, "one read for each switch");
    }
}

#[cfg(test)]
mod terminal_tests {
    use super::with_terminals;
    use serde_json::json;

    /// `/clear`: the rows go and stay away after a read, and new rows show. The chat shows all of
    /// them when it opens again. A typed command does not count as a prompt.
    #[test]
    fn a_cleared_chat_shows_only_new_rows() {
        use marionette_ui::{Action, ShellHost};
        let mut h = super::Host::new();
        h.shell.active = Some("a".into());
        let mut rows = vec![json!({"type": "message", "role": "user", "text": "q1", "ts": 5}), json!({"type": "message", "role": "assistant", "text": "a1", "ts": 6})];
        h.load("a", &rows);
        h.act(Action::Command("clear-transcript".into()));
        assert_eq!(h.talks.borrow()["a"].messages.len(), 0);
        h.load("a", &rows);
        assert_eq!(h.talks.borrow()["a"].messages.len(), 0);
        rows.extend([json!({"type": "message", "role": "user", "text": "q2", "ts": 7}), json!({"type": "message", "role": "assistant", "text": "a2", "ts": 8})]);
        h.load("a", &rows);
        assert_eq!(h.talks.borrow()["a"].messages.len(), 2);
        h.local_row("user", "/todo");
        h.local_row("assistant", "No plan.");
        h.load("a", &rows);
        assert_eq!(h.talks.borrow()["a"].messages.len(), 4);
        let kept = h.with_terminals("a", &rows).unwrap();
        assert_eq!(kept.last().map(|r| r["text"].clone()), Some(json!("No plan.")));
        h.shell.active = Some("b".into());
        h.open("a");
        h.load("a", &rows);
        assert_eq!(h.talks.borrow()["a"].messages.len(), 6);
    }

    /// `Action::Say`: the row shows at once and stays after a load, in a chat with no prompt and
    /// at the end of its turn.
    #[test]
    fn a_said_row_stays_after_a_load() {
        use marionette_ui::{Action, ShellHost};
        let mut h = super::Host::new();
        h.shell.active = Some("a".into());
        h.act(Action::Say("Unknown command.".into()));
        assert_eq!(h.talks.borrow()["a"].messages.len(), 1);
        h.load("a", &[]);
        assert_eq!(h.talks.borrow()["a"].messages.len(), 1);
        let rows = [json!({"type": "message", "role": "user", "text": "q1", "ts": 5}), json!({"type": "message", "role": "assistant", "text": "a1", "ts": 6})];
        h.load("a", &rows);
        h.act(Action::Say("Listed.".into()));
        h.load("a", &rows);
        let kept = h.with_terminals("a", &rows).unwrap();
        assert_eq!(kept.last().map(|r| r["text"].clone()), Some(json!("Listed.")));
    }

    #[test]
    fn a_kept_chip_returns_at_the_end_of_its_turn() {
        let chip = json!({"type": "turn_terminal", "id": "live-r1", "text": "Stopped.", "_local": true});
        let mut list = vec![(None, chip.clone())];
        let first = [json!({"type": "message", "role": "user", "text": "q1"}), json!({"type": "message", "role": "assistant", "text": "a1"})];
        assert_eq!(with_terminals(&mut list, &first).last(), Some(&chip));
        assert_eq!(list[0].0, Some(0));
        // A later turn: the chip stays under the first one.
        let later = [first[0].clone(), first[1].clone(), json!({"type": "message", "role": "user", "text": "q2"})];
        let rows = with_terminals(&mut list, &later);
        assert_eq!(rows[2], chip);
        assert_eq!(rows.len(), 4);
        // A stored chip wins.
        let stored = [first[0].clone(), json!({"type": "turn_terminal", "text": "x"}), later[2].clone()];
        assert_eq!(with_terminals(&mut list, &stored).len(), 3);
    }
}
