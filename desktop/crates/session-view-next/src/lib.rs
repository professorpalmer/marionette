//! Shared OpenCode session timeline (`p255`).
//!
//! Renders an [`opencode_kit::model::Transcript`] in a virtualized, bottom-following timeline with
//! user bubbles (long-prompt folding, `@` mention badges, quote cards, images, hover copy),
//! assistant turns (Markdown, `genui`, Mermaid diagrams, reasoning, folded tool groups, subagent
//! cards, question rows, inline images, turn errors/retries, compactions, notices, streamed line
//! reveal, Working/Copy/Interrupted tail), linear bottom fade, two-layer live overlay scroll bar,
//! and "Jump to latest", with no OpenCode (Rune)-only shell or side-panel assumptions inside.

#![forbid(unsafe_code)]

pub use opencode_runtime::detail;
pub use opencode_ui::keymap::base as keymap;
pub use opencode_ui::{dialog, focus, inline, keycap, odometer, palette, portal, roll, scroller, sheet, themes};

pub mod activity;
pub mod agent_start;
pub mod approval;
pub mod notes;
pub mod receipts;
pub mod arrivals;
pub mod compaction;
pub mod composer;
pub mod copied;
pub mod diagram;
pub mod disclosure;
pub mod experiments;
pub mod dock;
pub mod fixture;
pub mod fold;
pub mod follow;
pub mod genui;
pub mod images;
pub mod media;
pub mod mn;
mod video;
pub mod jump;
pub mod knobs;
pub mod peek;
pub mod line_reveal;
pub mod pickers;
pub mod popover;
pub mod question_row;
pub mod quote_blocks;
pub mod recall;
pub mod returning;
pub mod run_state;
pub mod session_chips;
pub mod sources_chip;
pub mod story;
pub mod style;
pub mod subagent_card;
mod builtins;
mod table_fmt;
pub mod timeline;
pub mod title;
pub mod tools;
pub mod turn_diff;
pub mod turn_errors;
pub mod turns;
pub mod usage;
pub use timeline::user_markdown;

/// Trims UI-thread timeline and tool TLS caches to active session(s) (`keep_sessions`), shrinking
/// map/buffer capacities while keeping active sessions warm for 0 ms resume.
/// Pass `full_rest = true` on `App::on_rest` idle passes and `false` on periodic maintenance.
pub fn trim_caches_at_rest(keep_sessions: Option<&[&str]>, full_rest: bool) {
    timeline::rest_trim(keep_sessions, full_rest);
    tools::rest_trim(keep_sessions, full_rest);
}
pub mod user_parts;
pub mod user_quotes;
pub mod working;

use std::ops::Range;

use opencode_kit::client::Request;
use opencode_kit::model::{Inbox, InboxItem, ModelRef, ToolStatus, Transcript};
use rune::{Cx, El, ScrollPos, SelectionChange, TextHighlight, Tx, Waker};
use rune_knobs::Knobs;

/// Bundled per-window state for a host that embeds a session timeline.
#[derive(Default)]
pub struct ViewState {
    pub expanded: disclosure::Disclosures,
    pub copied: copied::Copied,
    pub working: working::Working,
    pub diagram: diagram::Diagrams,
    pub media: images::MediaStore,
    pub line_hold: line_reveal::Hold,
    pub ends: jump::Ends,
    pub composer: composer::ComposerState,
    /// This window's part in display math: its wake and what it has seen finish.
    pub math: rune_kit::math::Client,
    /// The spill preview and the image lightbox.
    pub peek: peek::Peek,
    /// The local state of the Marionette parts (find in chat, secret drafts, Run confirms).
    pub mn: mn::MnState,
}

impl ViewState {
    /// Connects the background waker for media decoding and display math.
    pub fn setup(&mut self, waker: Waker, _headless: bool) {
        self.math.set_waker(waker.clone());
        self.media.set_waker(waker);
    }
}

/// Implements [`TimelineHost`]'s state-accessor pairs by delegating to a [`ViewState`] field.
#[macro_export]
macro_rules! delegate_view_state {
    ($field:ident) => {
        fn expanded(&self) -> &$crate::disclosure::Disclosures { &self.$field.expanded }
        fn expanded_mut(&mut self) -> &mut $crate::disclosure::Disclosures { &mut self.$field.expanded }
        fn copied_state(&self) -> &$crate::copied::Copied { &self.$field.copied }
        fn copied_state_mut(&mut self) -> &mut $crate::copied::Copied { &mut self.$field.copied }
        fn working_state(&self) -> &$crate::working::Working { &self.$field.working }
        fn working_state_mut(&mut self) -> &mut $crate::working::Working { &mut self.$field.working }
        fn diagrams(&self) -> &$crate::diagram::Diagrams { &self.$field.diagram }
        fn diagrams_mut(&mut self) -> &mut $crate::diagram::Diagrams { &mut self.$field.diagram }
        fn media_store(&self) -> &$crate::images::MediaStore { &self.$field.media }
        fn media_store_mut(&mut self) -> &mut $crate::images::MediaStore { &mut self.$field.media }
        fn line_hold(&self) -> &$crate::line_reveal::Hold { &self.$field.line_hold }
        fn line_hold_mut(&mut self) -> &mut $crate::line_reveal::Hold { &mut self.$field.line_hold }
        fn ends(&self) -> &$crate::jump::Ends { &self.$field.ends }
        fn ends_mut(&mut self) -> &mut $crate::jump::Ends { &mut self.$field.ends }
        fn math_client(&self) -> Option<&rune_kit::math::Client> { Some(&self.$field.math) }
        fn peek(&self) -> &$crate::peek::Peek { &self.$field.peek }
        fn peek_mut(&mut self) -> &mut $crate::peek::Peek { &mut self.$field.peek }
        fn mn(&self) -> &$crate::mn::MnState { &self.$field.mn }
        fn mn_mut(&mut self) -> &mut $crate::mn::MnState { &mut self.$field.mn }
    };
}

/// The detail of a chat style (Settings > General). `steps`: each run of thoughts is its own row,
/// as in React `groupAgentActivity`. `answer`: the texts before the last one join the fold too.
pub fn work_detail(steps: bool, answer: bool) -> detail::Detail {
    use detail::{Activity, Category, Placement};
    let place = |separate| Activity { placement: if separate { Placement::Separate } else { Placement::Grouped }, expanded: false };
    let mut d = detail::Detail::default();
    d.set(Category::Thinking, place(steps));
    d.set(Category::Commentary, place(!answer));
    d
}

/// Host state and callbacks required by interactive timeline parts and overlays.
pub trait TimelineHost: Sized + 'static {
    fn knobs(&self) -> &Knobs;
    fn clock(&self) -> f64;
    /// Current display refresh rate in Hz when the host knows it (e.g. from Rune's
    /// `FrameEncoded::refresh_hz`), used to pace streaming text bursts at the display's cadence
    /// rather than Desktop's fixed 24 ms timer. `None` keeps the 24 ms fallback.
    fn display_hz(&self) -> Option<f64> {
        None
    }
    /// Raw wall-clock snapshot, without a reactive subscription. Labels use the coarse clocks.
    fn now_ms(&self) -> i64 {
        0
    }
    /// Explicit non-subscribing read, also for hosts whose legacy `now_ms` still tracks reads.
    fn now_ms_untracked(&self) -> i64 {
        self.now_ms()
    }
    fn now_minute_ms(&self) -> i64 {
        self.now_ms().div_euclid(60_000) * 60_000
    }
    fn now_second_ms(&self) -> i64 {
        self.now_ms().div_euclid(1_000) * 1_000
    }
    fn reduced_motion(&self) -> bool {
        false
    }
    /// Animate a live delivery's Pending label in addition to its row geometry.
    fn smooth_timeline(&self) -> bool {
        false
    }
    /// Settings › Experimental › Timeline icon tiles: draw standalone subagents, background
    /// scripts, shells, and notices on unified 22 pt outline icon tiles.
    fn timeline_tiles(&self) -> bool {
        false
    }

    fn active_session_id(&self) -> Option<&str>;
    /// Whether `active_session_id()`'s timeline is currently visible on screen (not covered by a
    /// full-page surface such as Settings), so streaming pacers pause wakes and snap unwatched
    /// bytes cleanly while occluded.
    fn is_timeline_visible(&self) -> bool {
        true
    }
    fn transcript(&self, _session: &str) -> Option<&Transcript> {
        None
    }
    fn with_transcript<R>(&self, session: &str, f: impl FnOnce(&Transcript) -> R) -> Option<R> {
        Self::transcript(self, session).map(f)
    }
    /// A number that moves whenever session `session`'s transcript may have changed (a
    /// `Tracked` cell's version), so the timeline keeps its projection while it holds. `None`,
    /// the default: the host can't say, and the timeline projects its rows on every build.
    fn transcript_version(&self, _session: &str) -> Option<u64> {
        None
    }
    /// Session `session`'s first message that may have changed since `transcript_version` read
    /// `since` (past the end when none did). `None`, the default: the host can't say, and every
    /// span's messages are compared.
    fn transcript_changed_from(&self, _session: &str, _since: u64) -> Option<usize> {
        None
    }
    /// Stable identity of the host's active transcript store (e.g. a per-server `Tracked` cell id),
    /// disambiguating thread-local session caches across servers that share a session id.
    fn transcript_source_id(&self) -> u64 {
        0
    }
    fn session_directory(&self, _session: &str) -> Option<&str> {
        None
    }

    /// Save the original bytes, not the cleaned/shortened text in the console. Resolve the
    /// result on press, so a closed card retains neither a second copy nor an open file.
    fn save_tool_output(&mut self, session: &str, id: &str, tx: &mut rune::Tx) {
        let Some(raw) = tools::raw_output(self, session, id) else { return };
        #[cfg(not(target_arch = "wasm32"))]
        {
            let options = rune::FileDialogOptions { title: opencode_i18n::t!("rune.scale.save").into(), file_name: Some("output.txt".into()), ..Default::default() };
            tx.save_file(options, move |s: &mut Self, answer, _| match answer {
                Ok(Some(path)) => {
                    let report = s.output_save_reporter();
                    if let Err(e) = rune::task::spawn("save-tool-output", move || {
                        use std::io::Write;
                        let write = || -> std::io::Result<()> {
                            let dir = path.parent().ok_or(std::io::ErrorKind::InvalidInput)?;
                            let mut temp = tempfile::NamedTempFile::new_in(dir)?;
                            temp.write_all(raw.as_bytes())?;
                            temp.as_file().sync_all()?;
                            temp.persist(path)?;
                            Ok(())
                        };
                        if let Err(e) = write() { report(e.to_string()); }
                    }) { s.output_save_failed(e.to_string()); }
                }
                Err(e) => s.output_save_failed(e.to_string()),
                Ok(None) => {}
            });
        }
        #[cfg(target_arch = "wasm32")]
        {
            let _ = tx;
            if let Err(e) = opencode_kit::client::save_download("output.txt", &raw) { self.output_save_failed(e); }
        }
    }

    fn output_save_failed(&mut self, reason: String) { eprintln!("save output: {reason}"); }
    fn output_save_reporter(&mut self) -> Box<dyn FnOnce(String) + Send> { Box::new(|why| eprintln!("save output: {why}")) }
    fn session_title(&self, _session: &str) -> Option<String> {
        None
    }
    /// Hosts with a local outbox can exclude undelivered bubbles from run status.
    fn timeline_busy(&self, transcript: &opencode_kit::model::Transcript) -> bool { transcript.busy() }

    fn is_session_live(&self, session: &str) -> bool {
        Self::with_transcript(self, session, Transcript::busy).unwrap_or(false)
    }
    /// Whether `session`'s own server execution is currently active (matching official
    /// `data.session.status(id) === "running"`), excluding undelivered local inbox prompts and
    /// descendant subagents.
    fn is_session_executing(&self, session: &str) -> bool {
        !self.is_session_stopped(session) && self.is_session_live(session)
    }
    fn is_session_stopped(&self, _session: &str) -> bool {
        false
    }
    /// What session `session`'s run is doing: the one answer the turn's tail reads (Working's
    /// words, Move to background, Copy and Interrupted). Hosts that can stop runs or move work
    /// to the background say so here.
    fn run_state(&self, session: &str) -> run_state::SessionRunState {
        run_state::derive(self, session)
    }
    /// The words in place of "Working" under a session that is still being started (Desktop's
    /// `PreparingSession` status line: "Creating worktree", "Starting session").
    fn working_label_for(&self, _session: &str) -> Option<&'static str> {
        None
    }
    /// What session `session` waits on the user for, which its status line says
    /// (`timeline-next/status.ts`): a permission, or an answer to a question.
    fn session_waiting(&self, _session: &str) -> Option<working::Waiting> {
        None
    }
    /// How many subagents alone keep session `session` live: its own turn has stopped and it
    /// waits to hear back from them, which its status line says in place of Working.
    fn subagents_awaited(&self, _session: &str) -> usize {
        0
    }
    fn session_revert(&self, _session: &str) -> Option<&str> {
        None
    }
    fn for_each_tracked_session(&self, mut f: impl FnMut(&str)) {
        if let Some(id) = Self::active_session_id(self) {
            f(id);
        }
    }

    /// Whether a plugin renders fenced code blocks of `language` (Desktop's `CodeBlock`): a
    /// reply's ```` ```ui ```` outlines draw as parts only while one does.
    fn code_block_lang(&self, language: &str) -> bool {
        language == "ui"
    }
    /// The plugin's view of one such block, `code` its source between the fences, `key` its
    /// place in the reply; `native` is the host's own view of it (an outline), which the plugin
    /// places (`ui.genUi`), and `version` changes whenever `native` would. None keeps the
    /// block as code.
    #[allow(clippy::too_many_arguments)]
    fn code_block(&self, _p: &palette::Pal, _language: &str, _key: &str, _code: &str, _streaming: bool, _version: u64, native: El) -> Option<El> {
        Some(native)
    }

    fn expanded(&self) -> &disclosure::Disclosures;
    fn expanded_mut(&mut self) -> &mut disclosure::Disclosures;

    fn copied_state(&self) -> &copied::Copied;
    fn copied_state_mut(&mut self) -> &mut copied::Copied;

    fn working_state(&self) -> &working::Working;
    fn working_state_mut(&mut self) -> &mut working::Working;

    fn diagrams(&self) -> &diagram::Diagrams;
    fn diagrams_mut(&mut self) -> &mut diagram::Diagrams;

    fn media_store(&self) -> &images::MediaStore;
    fn media_store_mut(&mut self) -> &mut images::MediaStore;

    fn line_hold(&self) -> &line_reveal::Hold;
    fn line_hold_mut(&mut self) -> &mut line_reveal::Hold;

    fn ends(&self) -> &jump::Ends;
    fn ends_mut(&mut self) -> &mut jump::Ends;

    fn peek(&self) -> &peek::Peek;
    fn peek_mut(&mut self) -> &mut peek::Peek;

    /// The local state of the Marionette parts. [`delegate_view_state`] gives it.
    fn mn(&self) -> &mn::MnState;
    fn mn_mut(&mut self) -> &mut mn::MnState;

    /// The pilot plan of `session` for the plan card (React `PlanCard`): the `todos` snapshot,
    /// the live job labels, the nested children, the turn state and the version numbers. `None`:
    /// no card.
    fn plan(&self, _session: &str) -> Option<mn::plan::PlanData> {
        None
    }
    /// The messages that the running turn of `session` did not read yet, in order.
    fn waiting_steers(&self, _session: &str) -> Vec<turns::Waiting> {
        Vec::new()
    }
    /// "Send now" under a waiting steer: the running step ends, and the turn reads the steers.
    fn send_steer_now(&mut self, _id: &str, _tx: &mut Tx) {}
    /// The X under a waiting steer: it goes back into the message box.
    fn take_back_steer(&mut self, _id: &str, _tx: &mut Tx) {}
    /// "Dismiss plan": the host posts `/todo clear` to `/api/session/todo`.
    fn dismiss_plan(&mut self, _session: &str, _tx: &mut Tx) {}
    /// A press on the chip of nested session `child` in the plan card: open that session.
    fn open_nested_session(&mut self, child: &str, tx: &mut Tx) {
        self.open_session(child, tx);
    }
    /// The wait text that the live line of `session` shows beside its words: the line of
    /// [`marionette_wire::wait::waiting_line`] (a notice hint, "Waiting on <model>… · 12s"), or a
    /// hint that the app sets itself ("Still working…", "Looking…"). Change it each second
    /// while it holds a timer.
    fn wait_hint(&self, _session: &str) -> Option<String> {
        None
    }
    /// The state of the secret request with part id `_id` in `_session`, after a Save or Dismiss of this client, over the status of its row (React
    /// `updateSecretRequest`). Each request has its own key, so an old answer does not hide a
    /// later request for the same pair.
    fn secret_request_state(&self, _session: &str, _id: &str) -> Option<mn::secret_card::SecretState> {
        None
    }
    /// Save (`value` is `Some`, React `api.submitSecret`) or Dismiss (`None`, `api.dismissSecret`)
    /// of secret request `req`. The host posts it and keeps the state for
    /// [`Self::secret_request_state`]. The value goes nowhere else: no log, no transcript.
    /// The host keeps the state under `req.key` ([`mn::secret_card::request_key`]). It has nothing to tell the
    /// stream: a later request for the same pair is a new card in a later turn.
    fn answer_secret_request(&mut self, _req: mn::secret_card::SecretRequest, _value: Option<String>, _tx: &mut Tx) {}
    /// The Run button of a command row (React `openAgentCommand(cmd, {run: true})`): open the
    /// Terminal card and write `command` and a return to its shell.
    fn run_command(&mut self, _command: &str, _tx: &mut Tx) {}
    /// Whether a press on the goal `goal` of a call of tool `kind` (the Marionette name) opens
    /// something (React `classifyActionGoal`). The timeline itself opens images and spills.
    fn goal_opens(_kind: &str, _goal: &str) -> bool {
        false
    }
    /// A press on that goal (React `onGoalClick`). `id` is the call.
    fn open_goal(&mut self, _id: &str, _kind: &str, _goal: &str, _tx: &mut Tx) {}
    /// The links in the output of a call: the bytes of each, and what it opens (React
    /// `tokenizeClickableOutput`).
    fn output_links(_text: &str) -> Vec<(std::ops::Range<usize>, String)> {
        Vec::new()
    }
    /// A press on the folder of a call: open it as the project (React `openAgentWorkspace`).
    fn open_folder(&mut self, _path: &str, _tx: &mut Tx) {}
    /// Shows the output of the command call `id` in the Processes card.
    fn open_command(&mut self, _id: &str, _command: &str, _tx: &mut Tx) {}
    /// The Undo state of the turn whose first restore point is `checkpoint` (React
    /// `TurnChangesFooter`). `checkpoint` is the one key of the state.
    fn turn_undo(&self, _checkpoint: &str) -> mn::changes::UndoState {
        mn::changes::UndoState::Idle
    }
    /// Undo (`redo: false`, `target` is `checkpoint`) or Redo (`target` is the `redo` snapshot
    /// of the Undo state) of the turn whose first restore point is `checkpoint`. The host posts
    /// `/api/checkpoints/restore` with `id: target` and keeps the state under `checkpoint` for
    /// [`Self::turn_undo`]: busy, then Undone with the `auto_snapshot_id` of the reply after an
    /// Undo, Idle after a Redo, or the error.
    fn restore_turn(&mut self, _checkpoint: &str, _target: &str, _redo: bool, _tx: &mut Tx) {}
    /// Is `text` of `session` the plan that a Plan turn gave (React `msg.isPlan`)? Its reply gets
    /// "Execute this plan".
    fn is_plan_reply(&self, _session: &str, _text: &str) -> bool {
        false
    }
    /// "Execute this plan": an autopilot turn with the plan `text`.
    fn execute_plan(&mut self, _session: &str, _text: &str, _tx: &mut Tx) {}
    /// Changes whenever [`Self::turn_undo`], [`Self::secret_request_state`] or
    /// [`Self::is_plan_reply`] does.
    fn mn_version(&self) -> u64 {
        0
    }
    /// "Open in-app browser" on a chat link (Electron `browser:openInApp`).
    fn open_in_app_browser(&mut self, url: &str, tx: &mut Tx) {
        self.open_link(url, tx);
    }
    /// Reads spill `uri` for the spill preview: `GET /api/spill/read?uri=<uri>`, then
    /// `peek::spill_reply` with the reply. The default does no read, so the preview stays on
    /// "Loading…".
    fn read_spill(&mut self, _uri: &str, _tx: &mut Tx) {}
    /// Loads the image at `url` (not a `data:` URL) for the lightbox, then `peek::image_bytes`
    /// with its bytes. A path resolves as React `api.imageUrl`. The default loads nothing.
    fn load_peek_image(&mut self, _url: &str, _tx: &mut Tx) {}

    /// This window's display math client (`rune_kit::math::Client`): its wake when an equation
    /// finishes rendering, and its say in when cached bitmaps go. `None`: the host doesn't follow
    /// renders, and equations show once something else builds their row.
    fn math_client(&self) -> Option<&rune_kit::math::Client> {
        None
    }

    fn fold_user_messages(&self) -> bool {
        true
    }
    /// A sent prompt shows its quotes and comments inline in its bubble (`user_quotes`) in every
    /// build (`packages/session-ui/src/message/message-content.tsx`, `opencode#66823`).
    fn inline_quotes(&self) -> bool {
        true
    }
    /// A right-click on a chat link. The default shows the Electron link menu ("Open in system
    /// browser", "Open in-app browser", "Copy link", `main.cjs` `linkContextMenuTemplate`) for an
    /// `http`, `https` or `mailto` link, and nothing for another link (false).
    fn reply_link_menu(&mut self, url: &str, press: rune::PointerPress, tx: &mut Tx) -> bool {
        mn::link_menu::open(self, url, press, tx)
    }
    /// Settings › Experimental › Media in the timeline (`general.transcriptMedia`, `opencode#68464`).
    fn transcript_media(&self) -> bool { false }
    fn reply_video_source(&self, _session: &str, _url: &str) -> Option<String> { None }
    fn load_reply_video(&mut self, _session: &str, _url: &str, _tx: &mut Tx) -> Option<String> { None }
    /// Lexical pre-check for a video or audio file named in reply inline code (zero disk/network I/O).
    fn reply_media_source(&self, _session: &str, _path: &str, _folder: Option<&str>, _lookup: bool) -> Option<String> { None }
    /// Verifies and resolves a video or audio file strictly on an explicit user click on Play.
    fn load_reply_media(&mut self, _session: &str, _path: &str, _folder: Option<&str>, _lookup: bool, _tx: &mut Tx) -> Option<String> { None }

    /// Opens a link of the timeline. The default opens a spill link in the spill preview
    /// (`peek::route`) and does nothing for other links.
    fn open_link(&mut self, url: &str, tx: &mut Tx) {
        peek::route(self, url, tx);
    }
    /// Opens a validated external URL in the user's browser (`platform.openExternal`, `<a target="_blank">`).
    fn open_external(&mut self, url: &str, tx: &mut Tx) {
        self.open_link(url, tx);
    }
    /// A right-click in the timeline on `at`: a message, an image, or an image in a message.
    /// By default an image gets its own items (`images::menu`) and a message nothing.
    fn context_menu(&mut self, at: images::menu::MenuAt, press: rune::PointerPress, tx: &mut Tx) {
        images::menu::open_default(self, at, press, tx);
    }
    /// Opens the file at `path` in its default app (an image's Open in Preview).
    fn open_file(&mut self, path: std::path::PathBuf) {
        images::menu::open_with_system(&path);
    }
    /// Shows the file at `path` selected in the file manager (Desktop's `revealPath`); false
    /// when it couldn't.
    fn reveal_file(&mut self, path: &std::path::Path) -> bool {
        images::menu::reveal_with_system(path)
    }
    /// The output the host read from shell shell while its console shows (`tools::shell_follow`),
    /// which the console shows in place of its call's.
    fn shell_output(&self, _shell: &str) -> Option<&str> {
        None
    }
    /// Changes whenever any [`TimelineHost::shell_output`] does, so the rows showing them build again.
    fn shell_output_version(&self) -> u64 {
        0
    }
    fn reply_link_help(_url: &str) -> Option<String> {
        None
    }
    /// Changes whenever [`TimelineHost::reply_link_help`] may return a different tooltip for the
    /// same URL (for example when the open session's directory or known file list changes).
    /// Returning `None` leaves Markdown link tooltips unkeyed so custom dynamic implementations
    /// stay fresh without explicit invalidation.
    fn reply_link_help_version() -> Option<u64> {
        None
    }
    /// The inline code in finished reply `body` that names a file the host found, mapped to an
    /// optional hover tooltip shown when the resolved target differs from what was written
    /// (Desktop's `markInlineCode`); `None` while there is none or the reply streams.
    fn code_links(&self, _session: &str, _body: &str, _live: bool) -> Option<std::rc::Rc<std::collections::HashMap<String, Option<String>>>> {
        None
    }
    /// Changes whenever a [`TimelineHost::code_links`] answer may have, so rows with code build again.
    fn code_links_version(&self, _session: &str) -> u64 {
        0
    }
    /// A reply's Markdown as the host wants it drawn, e.g. its own ids made links; `None` draws
    /// it as written. Find highlights index the text as written, so a host that rewrites
    /// shouldn't also use find.
    fn rewrite_markdown(_src: &str) -> Option<String> {
        None
    }
    /// Extra hover buttons for a finished code block in `language` holding `source`, drawn left
    /// of its Copy button (a host's plugins' code block actions). Markdown draws code blocks
    /// without the host's state, so these come from what the host registered up front.
    fn code_block_actions(_p: &palette::Pal, _language: Option<&str>, _source: &str) -> Vec<El> {
        Vec::new()
    }
    fn send_request(&self, _req: Request) {}
    fn can_switch_model(&self) -> bool {
        false
    }
    fn switch_model(&mut self, _tx: &mut Tx) {}
    /// Returns focus to the composer after a keyboard-triggered Jump to latest (`virtualizer.tsx:1171`).
    fn focus_composer(&mut self, _tx: &mut Tx) {}
    fn model_name(&self, model: &ModelRef) -> String {
        if model.id.is_empty() {
            model.provider.clone()
        } else {
            model.id.clone()
        }
    }
    /// If switching from `previous` to `model` is a speed change on the same base model, returns
    /// `Some(Some(speed_id))` for a named speed or `Some(None)` for standard speed (`opencode#69456`).
    fn model_speed_switch(&self, _model: &ModelRef, _previous: &ModelRef) -> Option<Option<String>> {
        None
    }
    /// A button beside call `call`'s row in session `session`: it opens what the call touched in
    /// the host's side panel (a read file at its lines); `None` for none. A press on the row
    /// itself opens the call inline. Rest its glyph hidden with `group_opacity(0.0, 1.0)`, so it
    /// shows while the tool is hovered and stays pressable. An edit card's file rows take none,
    /// as Desktop's `accordion-trigger` has none.
    fn tool_row_action(&self, _p: &palette::Pal, _session: &str, _call: &tools::Call) -> Option<El> {
        None
    }
    /// Included in a tool row's memo key: what [`Self::tool_row_action`] shows for call `id` can
    /// change without the call changing.
    fn tool_row_action_version(&self, _id: &str) -> u64 {
        0
    }

    fn can_open_subagent(&self) -> bool {
        false
    }
    /// The subagent call whose row the pointer is over (`subagent_card`), whose chevron slides in
    /// as Desktop's `task-tool-action` does; `None` without one, or in a host that doesn't track it.
    fn subagent_hover(&self) -> Option<&str> {
        None
    }
    fn set_subagent_hover(&mut self, _call: Option<String>) {}
    fn resolve_subagent<'a>(&'a self, _parent: &str, session: Option<&'a str>, _title: &str) -> Option<&'a str> {
        session
    }
    fn subagent_run(&self, _parent: &str, _call: &str, _child: Option<&str>, status: &ToolStatus) -> subagent_card::Run {
        subagent_card::Run::from_status(status)
    }
    /// Whether child session `child` (or a subagent below it) has an open permission or question
    /// waiting on the user.
    fn subagent_waiting(&self, _child: &str) -> bool {
        false
    }
    /// Whether background shell `shell` is currently running on the server.
    fn shell_running(&self, _shell: &str) -> bool {
        false
    }
    fn prefetch_subagent(&self, _child: &str) {}
    fn open_subagent(&mut self, _parent: &str, _child: &str, _title: &str, _agent: &str, _tx: &mut Tx) {}
    /// Whether a session mention's badge in a prompt opens that session ([`open_session`]).
    ///
    /// [`open_session`]: TimelineHost::open_session
    fn can_open_session(&self) -> bool {
        false
    }
    fn open_session(&mut self, _id: &str, _tx: &mut Tx) {}
    /// What session `id`, named in a reply or a prompt, stands for: `None` while the host doesn't
    /// know it, and for good when the server doesn't either, so it stays text. A host that
    /// looks one up remembers asking, as this runs on every build of the row.
    fn session_ref(&self, _id: &str) -> Option<session_chips::SessionRef> {
        None
    }
    /// A right-click on the chip of session `id` (`session_chips`): its menu at `press`.
    fn session_chip_menu(&mut self, _id: &str, _press: rune::PointerPress, _tx: &mut Tx) {}

    fn loading_error(&self, _session: &str) -> Option<&str> {
        None
    }
    /// The loading row's Retry, after `loading_error`: read the messages again.
    fn retry_loading(&mut self, _session: &str, _tx: &mut Tx) {}
    fn partial_output(&self, _session:&str) -> Option<&str>{None}
    fn loading_older(&self, _session: &str) -> bool {
        false
    }
    fn more_above(&self, _session: &str) -> bool {
        false
    }
    /// Whether an assistive client reads the window: what only a screen reader uses (a turn's
    /// heading) is built only then, and costs nothing without one. A change re-runs the rows.
    fn assistive(&self) -> bool {
        true
    }
    #[allow(clippy::type_complexity)]
    fn watch_scroll_top(&self, _session: &str) -> Option<Box<dyn Fn(ScrollPos)>> {
        None
    }
    fn on_timeline_selection_change(_s: &mut Self, _change: &SelectionChange, _tx: &mut Tx) {}
    /// The card of the command approval of `hash` in `session`: `base` is the stored row or the
    /// stream frame. A host that posts decisions puts its local state over it.
    fn approval_card(&self, _session: &str, _hash: &str, base: approval::ApprovalCard) -> approval::ApprovalCard {
        base
    }
    /// A press on a review hold receipt: open the Review card (`focusReviewTabAndRefresh`).
    fn open_review(&mut self, _tx: &mut Tx) {}
    /// A press that opens Settings on page `page` (`focusSettingsPage`).
    fn open_settings_page(&mut self, _page: &str, _tx: &mut Tx) {}
    /// The workers of the swarm job that `key` names (React `useSwarmWorkers`). A read asks the
    /// host to load them: `running` asks it to read them again on the detail cadence. Put what
    /// they show in [`Self::tool_row_action_version`] of the receipt ids.
    fn swarm_workers(&self, _key: &str, _running: bool) -> Option<receipts::SwarmWorkers> {
        None
    }
    /// The global correlation id (React `getCorrelationId`), for a trace copy button.
    fn trace_id(&self) -> String {
        String::new()
    }
    /// A press on the name of a nested session report: open that session.
    fn open_child_session(_s: &mut Self, _id: &str, _tx: &mut Tx) {}
    /// A press on a decision button of the approval card of `row` (its stored row or stream
    /// frame) in `session`.
    fn decide_approval(_s: &mut Self, _session: &str, _row: &serde_json::Value, _decision: approval::Decision, _tx: &mut Tx) {}
    /// Key handler checked on the timeline viewport ahead of Rune's `caret_browsing` keys when
    /// the chat timeline holds focus (`tx.focused() == Some("timeline")`).
    fn on_timeline_key(&mut self, _ev: &rune::KeyEvent, _tx: &mut Tx) -> bool {
        false
    }

    /// The space on the right of the find bar (`right-4`). A host with the panel bar over the
    /// chat keeps the bar clear of it.
    fn find_bar_end(&self) -> f32 {
        16.0
    }
    /// The defaults read find in chat of this crate (`mn::find`).
    fn find_row_version(&self, row_key: &str) -> u64 {
        self.mn().find.row_version(row_key)
    }
    fn find_text_highlights(&self, p: &palette::Pal, row_key: &str) -> Vec<TextHighlight> {
        mn::find::text_highlights(&self.mn().find, p, row_key)
    }
    fn find_markdown_highlights(&self, p: &palette::Pal, row_key: &str) -> Vec<(&[Range<usize>], rune_kit::Highlight)> {
        mn::find::markdown_highlights(&self.mn().find, p, row_key)
    }
    #[allow(clippy::type_complexity)]
    fn find_row_hits(&self, row_key: &str) -> Option<(&[Vec<Range<usize>>], Option<usize>)> {
        self.mn().find.row_hits(row_key)
    }

    fn user_glow_at(&self, _id: &str) -> Option<f64> {
        None
    }
    fn user_menu_open_on(&self, _id: &str) -> bool {
        false
    }
    fn quote_more_open(&self, id: &str) -> bool {
        Self::expanded(self).contains(&format!("quote-more:{id}"))
    }
    fn open_quote_more(&mut self, id: String) {
        Self::expanded_mut(self).insert(format!("quote-more:{id}"));
    }
    /// The button in a prompt's top trailing corner (`timeline::user_menu_button`), which opens
    /// its actions; `pending` for a steer the server hasn't delivered. `None` for none.
    /// Marionette draws no corner button: Copy and Edit sit beside the bubble.
    fn user_menu(&self, _p: &palette::Pal, _session: &str, _id: &str, _body: &str, _pending: bool) -> Option<El> {
        None
    }
    /// "Edit message" on a prompt (React `UserBubble`): puts the prompt's words back in the
    /// composer to change and send again. The host owns the composer, so it must override this
    /// to load `body`; the default only moves focus to the composer.
    fn edit_user_message(&mut self, _session: &str, _id: &str, _body: &str, tx: &mut Tx) {
        self.focus_composer(tx);
    }
    /// "Regenerate response" on the last reply (React `Bubble` `onRegenerate`): sends `prompt`,
    /// the last prompt of `session`, again through `/api/chat`, as the composer's Send does. The
    /// host owns the send, so it must override this. The default puts `prompt` back in the
    /// composer through [`Self::edit_user_message`].
    fn regenerate_reply(&mut self, session: &str, prompt_id: &str, prompt: &str, tx: &mut Tx) {
        self.edit_user_message(session, prompt_id, prompt, tx);
    }
    /// The text of prompt `id` that the model got, when it is not the text that shows.
    fn prompt_text(&self, _id: &str) -> Option<String> { None }
    /// Delivery status belongs below its own bubble, even inside a run of user messages.
    fn user_status(&self, _p: &palette::Pal, _id: &str) -> Option<El> { None }
    /// Included in the user-row memo key; a receipt can change without changing the message.
    fn user_status_version(&self, _id: &str) -> u64 { 0 }

    fn inbox_for(&self, _session: &str) -> Option<&Inbox> {
        None
    }
    fn queued_compaction(&self, _session: &str) -> Option<&str> {
        None
    }
    fn pending_steer_label(&self, item: &InboxItem) -> String {
        item.text.clone()
    }
    /// What sits beside the status line in a turn's lane, 8 after its words and centred on it
    /// (OpenCode (Rune)'s "Move to background" hint).
    fn turn_tail_extra(&self, _p: &palette::Pal, _session: &str, _lane: bool) -> Option<El> {
        None
    }
    fn turn_tail_extra_version(&self, _session: &str) -> u64 {
        0
    }
    /// Extra elements rendered beneath an assistant turn's footer (`session.message.footer`).
    fn message_footer(&self, _p: &palette::Pal, _info: &timeline::MessageFooterInfo<'_>) -> Vec<El> {
        Vec::new()
    }
    /// Memo invalidation stamp for [`Self::message_footer`]. Returning `0` when no plugin registers
    /// `session.message.footer` keeps finished turn footers cached without extra rebuilds.
    fn message_footer_version(&self) -> u64 {
        0
    }
    /// Row key briefly pulse-highlighted on `session` after a programmatic timeline jump.
    fn timeline_highlighted_row(&self, _session: &str) -> Option<&str> {
        None
    }

    /// Settings › Preferences › Timeline detail: what of a turn's work shows, and how.
    /// Marionette: Compact, where a thought joins the fold of the work around it (an owner change:
    /// in React each run of thoughts is its own row). See [`work_detail`] for the other choices.
    fn timeline_detail(&self) -> detail::Detail {
        work_detail(false, false)
    }
    /// Settings › Preferences › Changed files: a finished turn lists the files it changed.
    fn turn_diffs(&self) -> bool {
        false
    }
    /// The server's `full_codemode` flag (`GET /api/experimental/flag`, `opencode#66509`):
    /// gates script file diffs/counts and enables the flat execute layout.
    fn full_codemode(&self, _session: &str) -> bool {
        false
    }
    /// The server's `go_notices` flag (`GET /api/experimental/flag`, `opencode#68526`):
    /// turns OpenCode Go refusals with a Console step into status lines and names the Go limit
    /// window and Go Plus upgrade link.
    fn go_notices(&self, _session: &str) -> bool {
        false
    }
    /// Settings › Experimental › New Code Mode timeline (`opencode#67515`): flatten Code Mode
    /// `execute` scripts into native timeline rows even when `full_codemode` is enabled.
    fn flatten_code_mode(&self) -> bool {
        false
    }
    /// Settings › Preferences › Wrap code blocks (`general.wrapCodeBlocks`, anomalyco/opencode#64545).
    fn wrap_code_blocks(&self) -> bool {
        false
    }
    /// Per-block code-wrap overrides keyed by `"{row_key}:{block_index}"`.
    fn code_wrap_overrides(&self) -> Option<&std::collections::HashMap<String, bool>> {
        None
    }
    /// Sets or clears a per-block code-wrap override (`None` resumes following `wrap_code_blocks`).
    fn set_code_wrap_override(&mut self, _key: String, _override: Option<bool>) {}
    /// The diff of session `session`'s run from prompt `from`, for Changed files; a host loads
    /// it when first asked.
    fn turn_diff(&self, _session: &str, _from: &str) -> turn_diff::State<'_> {
        turn_diff::State::Failed
    }
    /// Loads that diff again after a failure.
    fn retry_turn_diff(&mut self, _session: &str, _from: &str) {}
    /// The key of the pane the timeline scrolls in, header and composer included: Desktop's
    /// timeline viewport runs under both, and Jump to latest shows past its height from the end.
    /// Rune measures it as the timeline scrolls, so no view reads it. None: the timeline's own.
    fn timeline_frame(&self) -> Option<&'static str> {
        None
    }
    /// Settings › Preferences › Background activity: where the pills over the composer sit.
    fn lane_align(&self) -> jump::Align {
        jump::Align::Start
    }
    /// Whether a raised composer-surface card (`Pal::ring_out(p.bg_base)` + `p.raised`) sits
    /// directly below `timeline-area`'s bottom edge, so `JumpStyle::ComposerTab` can dock flush
    /// onto its top rim; `false` falls back to a self-contained closed capsule.
    fn composer_rim_card(&self) -> bool {
        false
    }
    /// Settings › Preferences › Timeline width: the column the timeline draws at.
    fn content_width(&self) -> f32 {
        // The React reading column (`max-w` 45 rem), not the OpenCode `CONTENT_W`.
        style::mn_column_max()
    }
    /// Room on the right of the reading column, so its text clears a floating pill over the
    /// timeline (React `dockClearancePad`, less its base padding).
    /// The widest that a table of a reply can get, centred on the reading column, in whole steps
    /// of 4 pt. It reads the layout on the spot, so that only the rows with a table build again
    /// when the pane changes. `None`: a table stays in the column.
    fn table_room(&self) -> Option<f32> {
        None
    }
    fn column_end_pad(&self) -> f32 {
        0.0
    }
}

/// Full timeline region: virtualized message stack, linear bottom fade, live overlay scroll bar,
/// and floating `pills` + "Jump to latest" button. A session `header` sticks over the
/// timeline's top as rows scroll under it (`timeline::timeline`).
pub fn timeline_area<S: TimelineHost>(s: &S, p: &palette::Pal, id: &str, t: Option<&Transcript>, pills: Vec<El>, header: Option<El>) -> El {
    diagram::prepare(s);
    style::sync_root_font();
    style::set_content_w(s.content_width());
    style::set_mn_end_pad(s.column_end_pad());
    let lane = jump::lane(!pills.is_empty());
    let top = if header.is_some() { style::HEADER_H } else { 0.0 };
    let area = jump::over(s, p, id, timeline::timeline(s, p, id, t, lane, header), pills, top);
    // Marionette: the find bar over the top right of the chat (React `TranscriptFindBar`,
    // `absolute top-2 right-4`).
    // The wrap stays when the bar closes, so the chat keeps its place in the tree.
    rune::col()
        .key("mn-find-over")
        .grow(1.0)
        .w_full()
        .child(area)
        .children(t.and_then(|t| mn::find::view(s, p, t)).map(|bar| bar.pin(None, Some(top + 8.0), Some(s.find_bar_end()), None)))
}

/// Read-only session timeline region (`timeline_area` with no composer activity pills).
pub fn read_only<S: TimelineHost>(s: &S, p: &palette::Pal, id: &str, t: Option<&Transcript>) -> El {
    timeline_area(s, p, id, t, Vec::new(), None)
}

/// Modal overlays opened from timeline rows (full-size image viewer, Mermaid diagram lightbox,
/// Execute's View code dialog, the spill preview and the image lightbox).
pub fn overlays<S: TimelineHost>(s: &S, p: &palette::Pal, cx: &mut Cx<S>) -> Vec<El> {
    let mut out = Vec::new();
    out.extend(images::viewer(s, p, cx));
    out.extend(diagram::view(s, p, cx));
    out.extend(tools::details_overlay(s, p, cx));
    let window = cx.layout_size("window").unwrap_or([1280.0, 820.0]);
    out.extend(peek::view(s, window));
    out
}

/// A press with no modifier key held. A link to another session in the timeline opens only on
/// one: Desktop's `navigate` returns on `altKey || ctrlKey || metaKey || shiftKey`
/// (`tool-renderer.tsx`, `session-timeline-row.tsx`), and its window-open handler refuses the
/// app's own address a modified click would open.
pub(crate) fn plain_click(tx: &Tx) -> bool {
    let m = tx.mods();
    !(m.shift || m.alt || m.ctrl || m.cmd || m.logo)
}

/// Advances all shared timeline animations and timers for one frame.
pub fn poll<S: TimelineHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let mut changed = false;
    changed |= turn_errors::poll(s, tx);
    changed |= working::sync(s, tx);
    changed |= disclosure::poll(s, now, tx);
    changed |= timeline::projection_poll(s, tx);
    changed |= line_reveal::poll(s, now, tx);
    changed |= copied::poll(s, now, tx);
    changed |= diagram::poll(s, now, tx);
    changed |= images::poll(s, now, tx);
    changed |= poll_math(s);
    changed |= mn::poll(s, now, tx);
    changed
}

/// True on this window's frame after background LaTeX renders finish, so the rows that drew them
/// (only those: `rune_kit::math::version`) swap from the code fallback to the rendered equation
/// without waiting for user input.
pub fn poll_math<S: TimelineHost>(s: &S) -> bool {
    let changed = s.math_client().is_some_and(rune_kit::math::Client::changed);
    if changed {
        timeline::note_math_changed();
    }
    changed
}

/// All ⌥⇧⌘K knob groups owned by `session-view`.
pub const KNOB_GROUPS: &[rune_knobs::Group] = &[
    knobs::TIMELINE_GROUP,
    jump::GROUP,
    knobs::TILES,
    knobs::TABLES,
    disclosure::GROUP,
    knobs::WORKING,
    compaction::GROUP,
    copied::GROUP,
];
