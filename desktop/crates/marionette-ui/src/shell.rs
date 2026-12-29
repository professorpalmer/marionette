//! The data that every feature reads, and the actions that a feature asks the app to do.
//!
//! A feature view is generic over [`ShellHost`]: `pub fn view<S: ShellHost>(s: &S) -> El`.
//! The app implements `ShellHost`, and so does the story harness, so a feature draws the same
//! in the app and in its own story binary.

use crate::board::{Board, BoardOp};
use serde_json::Value;
use std::collections::HashMap;

/// One row of `GET /api/sessions`.
#[derive(Clone, Debug, Default)]
pub struct SessionInfo {
    pub id: String,
    pub title: String,
    pub preview: String,
    /// Seconds since the epoch.
    pub updated: f64,
    pub created: f64,
    /// The workspace folder (`repo` on the row).
    pub repo: String,
    pub busy: bool,
    /// The whole row, for fields that this struct does not name.
    pub raw: Value,
}

impl SessionInfo {
    pub fn from_api(v: &Value) -> Option<Self> {
        let id = v.get("id")?.as_str()?.to_owned();
        let s = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
        let f = |k: &str| v.get(k).and_then(Value::as_f64).unwrap_or_default();
        Some(Self {
            title: if s("title").is_empty() { "New session".into() } else { s("title") },
            preview: s("preview"),
            updated: f("updated"),
            created: f("created"),
            repo: s("repo"),
            busy: false,
            id,
            raw: v.clone(),
        })
    }
}

#[derive(Clone, Debug, Default)]
pub struct Shell {
    pub sessions: Vec<SessionInfo>,
    pub active: Option<String>,
    /// The folder of a session create in flight (React `pendingSessionRoots`), from the press of
    /// a new session until the create ends. The rail shows "Loading sessions..." under that
    /// folder while it has no session row.
    pub creating: Option<String>,
    /// Responses of `GET` paths that features asked for in their `WANTS`, keyed by the path
    /// after `{session}` is replaced.
    pub get: HashMap<String, Value>,
    /// Feature-local UI state (an open menu, a selected tab), keyed `"<feature>.<name>"`.
    pub local: HashMap<String, Value>,
    /// Seconds since the epoch, for "41m" ages.
    pub now: f64,
    /// The right board: open panels, columns and widths.
    pub board: Board,
    /// The error of the last `GET` of a path, until a later `GET` of it succeeds.
    pub get_errors: HashMap<String, String>,
    /// The reply of the last `Action::Post` to a path: the JSON, or the error text (an HTTP
    /// status that is not 2xx, with the reply body, or a transport error).
    pub posts: HashMap<String, Result<Value, String>>,
    /// The paths with an `Action::Post` in flight.
    pub posting: std::collections::HashSet<String>,
    /// Raw replies of `Action::RefreshBytes` (an image), keyed by the expanded path. A failed
    /// read is in `get_errors`.
    pub bytes: HashMap<String, marionette_client::Bytes>,
    /// The last workspace mutations (React `notifyWorkspaceMutated`), oldest first. The host
    /// adds one for each stream frame that changes the workspace: an `action_result` with no
    /// error whose `types` hold `"file"` and that has a `path`, and every `checkpoint`.
    pub mutations: Vec<Mutation>,
    /// The deletes and renames of workspace files that the editor did not take yet (React
    /// `harness-file-deleted`, `harness-file-renamed`), oldest first.
    pub file_ops: Vec<FileOp>,
    /// The SSE streams that features opened with `Action::Stream`, keyed by the stream key.
    /// An entry stays until its owner ends it with `Action::EndStream`. The app removes it when
    /// the card of its tab closes.
    pub streams: HashMap<String, Stream>,
    /// Facts of the desktop app that React reads from Electron or the browser, not from the
    /// backend. A Settings page reads them as values. A call to Electron is a post to
    /// `marionette_client::DESKTOP_BRIDGE` instead.
    pub facts: AppFacts,
    /// The one current operational diagnostic (React `operationalDiagnosticBus`). The app sets
    /// it: a failed `GET`, post or stream publishes one (`Shell::store_get`, `store_post`,
    /// `publish_failure`), and the reply of `GET /api/diagnostics` publishes or clears it.
    pub diagnostic: Option<crate::diagnostic::Diagnostic>,
    /// The global correlation id (React `getCorrelationId`): the `correlation_id` of the last
    /// `GET /api/diagnostics` reply.
    pub correlation: String,
    /// The count of replies of each `GET` path (a value or an error). A feature that reads a path
    /// again records the count first and waits for a higher one, so an equal reply still counts.
    pub get_seq: HashMap<String, u64>,
    /// The body of each post in flight, for the scope of a failure diagnostic.
    pub post_bodies: HashMap<String, Value>,
    /// The archives, deletes and renames that a list from the backend can miss
    /// (`crate::row_edits`).
    pub row_edits: Vec<crate::row_edits::RowEdit>,
}

/// The values that the Settings pages read from the desktop shell. A headless run gets the same
/// fixed values, so the pictures hold no fact of the host.
#[derive(Clone, Debug, PartialEq)]
pub struct AppFacts {
    /// Node `process.platform`: `darwin`, `win32` or `linux`.
    pub platform: String,
    /// The version of this client (React shows the backend `package_version` instead).
    pub version: String,
    /// `Notification.permission` (React `NotificationsSettingsPage.tsx`): `default`, `granted`,
    /// `denied` or `unsupported`. A window run reads the system value at start
    /// (`apps/desktop/src/notify.rs`). A headless or parity run keeps the fixed `default`.
    pub notification_permission: String,
}

impl Default for AppFacts {
    fn default() -> Self {
        let platform = match std::env::consts::OS {
            "macos" => "darwin",
            "windows" => "win32",
            other => other,
        };
        Self { platform: platform.into(), version: env!("CARGO_PKG_VERSION").into(), notification_permission: "default".into() }
    }
}

/// One SSE stream that a feature holds open (`Action::Stream`).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Stream {
    /// The board tab whose card owns the stream.
    pub tab: String,
    /// The expanded `GET` path.
    pub path: String,
    /// The frames that came and that the owner did not take yet, oldest first.
    pub frames: Vec<Value>,
    /// Set when the stream ended by itself: `Some(None)` at its end, `Some(Some(error))` on an
    /// error.
    pub ended: Option<Option<String>>,
}

/// One workspace mutation (`harness-file-edited` / `harness-repo-mutated`).
#[derive(Clone, Debug, PartialEq)]
pub struct Mutation {
    /// Grows by one for each mutation, so a reader keeps the last one it handled.
    pub seq: u64,
    /// The changed path, or none when the emitter does not know which files changed.
    pub path: Option<String>,
}

/// A delete or a rename of a workspace file or folder that the user made in a card.
#[derive(Clone, Debug, PartialEq)]
pub enum FileOp {
    Deleted(String),
    Renamed { from: String, to: String },
}

/// The mutations that `Shell::mutations` keeps.
const MUTATIONS_KEPT: usize = 64;

impl Shell {
    pub fn active_session(&self) -> Option<&SessionInfo> {
        let id = self.active.as_deref()?;
        self.sessions.iter().find(|s| s.id == id)
    }

    /// The folder of a new chat that shows before the backend made its session.
    pub fn new_chat_in(&self) -> Option<&str> {
        self.creating.as_deref().filter(|p| !p.is_empty() && self.active.is_none())
    }

    /// The cached response of a `WANTS` path, with `{session}` replaced by the active session.
    pub fn get(&self, path: &str) -> Option<&Value> {
        self.get.get(&self.expand(path))
    }

    pub fn expand(&self, path: &str) -> String {
        path.replace("{session}", self.active.as_deref().unwrap_or(""))
    }

    pub fn local(&self, key: &str) -> Option<&Value> {
        self.local.get(key)
    }

    /// The error of the last `GET` of `path` (with `{session}` replaced), if it failed.
    pub fn get_error(&self, path: &str) -> Option<&str> {
        self.get_errors.get(&self.expand(path)).map(String::as_str)
    }

    /// The reply of the last post to `path`, if one came back.
    pub fn posted(&self, path: &str) -> Option<&Result<Value, String>> {
        self.posts.get(path)
    }

    /// Is a post to `path` in flight?
    pub fn is_posting(&self, path: &str) -> bool {
        self.posting.contains(path)
    }

    /// Stores the reply of a `GET` of `path`. A pending fixture reply (`marionette_client::PENDING`)
    /// stores nothing, so the page stays in its loading state.
    pub fn store_get(&mut self, path: String, res: Result<Value, String>) {
        match res {
            Ok(mut v) => {
                self.edit_list(&path, &mut v);
                *self.get_seq.entry(path.clone()).or_default() += 1;
                self.get_errors.remove(&path);
                if self.diagnostic.as_ref().is_some_and(|d| crate::diagnostic::repaired_by(d, &path, &v)) {
                    self.clear_diagnostic(None);
                }
                self.get.insert(path, v);
            }
            Err(e) if e == marionette_client::PENDING => {}
            Err(e) => {
                eprintln!("marionette: GET {path}: {e}");
                *self.get_seq.entry(path.clone()).or_default() += 1;
                self.publish_failure("GET", &path, None, &e);
                self.get_errors.insert(path, e);
            }
        }
    }

    /// The count of replies of `GET path` (with `{session}` replaced) so far.
    pub fn get_seq(&self, path: &str) -> u64 {
        self.get_seq.get(&self.expand(path)).copied().unwrap_or(0)
    }

    /// `publishTransportFailure` for a failed request (`method`: `GET`, `POST` or `STREAM`).
    pub fn publish_failure(&mut self, method: &str, path: &str, body: Option<&Value>, err: &str) {
        if let Some(d) = crate::diagnostic::from_failure(method, path, body, err) {
            self.publish(Some(d));
        }
    }

    /// `publishDiagnostic` (`nextDiagnostic` decides which one stays).
    pub fn publish(&mut self, d: Option<crate::diagnostic::Diagnostic>) {
        self.diagnostic = crate::diagnostic::next(self.diagnostic.take(), d);
    }

    /// `clearDiagnostic`: all, or only the diagnostic that `repaired` names.
    pub fn clear_diagnostic(&mut self, repaired: Option<&crate::diagnostic::Diagnostic>) {
        self.diagnostic = match repaired {
            Some(r) => crate::diagnostic::resolve_repaired(self.diagnostic.take(), r),
            None => None,
        };
    }

    /// The diagnostic that the chat header shows (`useOperationalDiagnostic` with the active
    /// scope): none when it names another session or another workspace.
    pub fn active_diagnostic(&self) -> Option<&crate::diagnostic::Diagnostic> {
        let d = self.diagnostic.as_ref()?;
        let repo = self.active_session().map(|r| r.repo.as_str()).filter(|r| !r.is_empty());
        crate::diagnostic::belongs_to(d, self.active.as_deref(), repo).then_some(d)
    }

    /// Stores the raw reply of a `GET` of `path`, as [`Shell::store_get`] does.
    pub fn store_bytes(&mut self, path: String, res: Result<marionette_client::Bytes, String>) {
        match res {
            Ok(v) => {
                self.get_errors.remove(&path);
                self.bytes.insert(path, v);
            }
            Err(e) if e == marionette_client::PENDING => {}
            Err(e) => {
                // React reads images outside `requestJSON`: a failed image publishes nothing.
                eprintln!("marionette: GET {path}: {e}");
                self.get_errors.insert(path, e);
            }
        }
    }

    /// Stores the reply of a post to `path` and gives true when it worked. A pending fixture
    /// reply keeps the post in flight (`is_posting`).
    pub fn store_post(&mut self, path: String, res: Result<Value, String>) -> bool {
        if res.as_ref().is_err_and(|e| e == marionette_client::PENDING) {
            self.posting.insert(path);
            return false;
        }
        self.posting.remove(&path);
        let body = self.post_bodies.remove(&path);
        if let Err(e) = &res {
            self.publish_failure("POST", &path, body.as_ref(), e);
        }
        let ok = res.is_ok();
        self.settle_row_edit(&path, ok);
        self.posts.insert(path, res);
        ok
    }

    /// The raw reply of `Action::RefreshBytes(path)` (with `{session}` replaced), once it came.
    pub fn bytes(&self, path: &str) -> Option<&marionette_client::Bytes> {
        self.bytes.get(&self.expand(path))
    }

    /// Takes the frames of stream `key` that came since the last take, oldest first.
    pub fn take_frames(&mut self, key: &str) -> Vec<Value> {
        self.streams.get_mut(key).map(|s| std::mem::take(&mut s.frames)).unwrap_or_default()
    }

    /// Records a workspace mutation (`notifyWorkspaceMutated(path)`).
    pub fn mutated(&mut self, path: Option<String>) {
        let seq = self.mutations.last().map_or(1, |m| m.seq + 1);
        self.mutations.push(Mutation { seq, path });
        if self.mutations.len() > MUTATIONS_KEPT {
            self.mutations.remove(0);
        }
    }

    /// The workspace mutation of one stream frame (`{"kind", "data"}`), as
    /// `streamEventHandler.ts` sends it: `Some(path)` for an `action_result` with no error whose
    /// `types` hold `"file"` and that has a path, `Some(None)` for a `checkpoint` (its path if it
    /// has one), else none.
    pub fn frame_mutation(frame: &Value) -> Option<Option<String>> {
        let d = &frame["data"];
        let path = || d["path"].as_str().map(str::trim).filter(|p| !p.is_empty()).map(str::to_owned);
        match frame["kind"].as_str()? {
            "action_result" => {
                // React: `!d.error`.
                let error = !(d["error"].is_null() || d["error"] == false || d["error"] == "" || d["error"] == 0);
                let file = d["types"].as_array().is_some_and(|t| t.iter().any(|x| x.as_str() == Some("file")));
                let p = path()?;
                (!error && file).then_some(Some(p))
            }
            "checkpoint" => Some(path()),
            _ => None,
        }
    }
}

/// `shell.local` key prefix of the extra paths of a board panel: `wants.<tab>` holds a JSON array
/// of `GET` paths that the app fetches with the panel's `WANTS` (when the card opens, after a post,
/// every `POLL_MS`). A panel sets it with `Action::Local` when its selection picks another path;
/// a changed value is fetched at once.
/// `shell.local` key prefix of a React `localStorage` key: `storage:<key>`. The app loads each
/// stored key under this prefix at start (the JSON value, else the text), and an `Action::Local`
/// of a key with this prefix saves the value as JSON text under `<key>`. A feature that keeps
/// a React storage value (a cache that outlives the app) reads and writes it here.
pub const STORAGE_PREFIX: &str = "storage:";

pub const WANTS_PREFIX: &str = "wants.";

/// The `shell.local` key of the extra paths of the panel of `tab`.
pub fn wants_key(tab: &str) -> String {
    format!("{WANTS_PREFIX}{tab}")
}

/// `shell.local` key of the job that the Jobs panel opens (a job id string): another panel
/// sets it with `Action::Local` and opens the `swarm` card (React `onOpenJob`).
pub const OPEN_JOB: &str = "swarm.open_job";

/// Set to true with [`OPEN_JOB`] when the press was on one artifact of the job: the Jobs panel
/// then says where the artifact details are (React `pending.artifactId`).
pub const OPEN_JOB_ARTIFACT: &str = "swarm.open_job_artifact";

/// The end of a job link that a press on one artifact gives to `open_link`.
pub const ARTIFACT_LINK: &str = "#artifact";

/// `GET /api/session/state` of the active chat (React `sessionStateFeed`): `todos`, `goal`,
/// `runners`, `nest`, `pending_swarms`, `state`, `active_view_id`. The app polls it
/// every 4 s, and every second while a nested session works. Read it with
/// `shell.get(SESSION_STATE)`. After a post that changes it, send `Action::Refresh`.
pub const SESSION_STATE: &str = "/api/session/state?session_id={session}";

/// `shell.local` key: true opens the pilot model picker of the composer (React
/// `harness-open-model-picker`). The composer clears it.
pub const OPEN_MODEL_PICKER: &str = "composer.open_model_picker";

/// `shell.local` key: `{"command": <text>, "seq": <number>}`, a command that the Terminal card
/// writes to its shell with a Return (React `harness-run-command`). The sender opens the card
/// `terminal`. The terminal clears the key when it wrote the command.
pub const TERMINAL_RUN: &str = "terminal.run";

/// `shell.local` key: `{"label": "term:N-M", "text": <selection>}`, a terminal selection for the
/// composer (React `harness-add-terminal-selection`). The composer adds the `@terminal:` mention
/// and clears the key.
pub const TERMINAL_SELECTION: &str = "composer.terminal_selection";

/// `shell.local` key: `"mcp"` makes the State card show and open that section (React
/// `harness-expand-mcp`). The State card clears it.
pub const REVEAL_STATE: &str = "state.reveal";

/// `GET /api/processes?session_id=...`: the running and recent pilot commands of the active chat
/// (React `listProcesses`). The Processes panel and the composer chip read it. The app polls it
/// every second while a command runs, else every 3 s (`useProcessRows`).
/// The server prompt queue of the active session (`api.queueList`).
pub const QUEUE: &str = "/api/session/queue?session_id={session}";
pub const PROCESSES: &str = "/api/processes?session_id={session}";

/// `shell.local` key of the command that the Processes panel shows (React `selectProcess`):
/// `{"id": <job or card id>, "command": <text>, "for": <session>}`, or null for the list. A
/// selection shows only in the chat named by `for` (React `processSelectionFor`).
pub const OPEN_PROCESS: &str = "processes.open";

/// Opens a file in the editor: the Files card sets it to `{"path": "<workspace path>"}` with
/// `Action::Local` (React `harness-open-file`). The editor reads the key.
pub const OPEN_FILE: &str = "editor.open_file";

/// `shell.local` key: true when the composer field must take the focus (React
/// `focusComposer`, the `harness-focus-input` event). The app gives the focus in its next poll
/// and clears the key. Cmd/Ctrl+L, Cmd/Ctrl+I and `prefill:<text>` set it.
pub const FOCUS_COMPOSER: &str = "composer.focus";

/// `shell.local` key: true while the composer context ring shows its details popover
/// (`ContextRing.tsx`). `Action::Command("context-details")` toggles it. The composer owns it.
pub const CONTEXT_DETAILS: &str = "composer.context_details";

/// `shell.local` key: how the next prompt runs, [`MODE_AUTO`] or [`MODE_PLAN`]. No value is a
/// usual turn (`auto` and `plan` in `Conversation.tsx`: one of them at a time, for all chats).
pub const TURN_MODE: &str = "composer.mode";
pub const MODE_AUTO: &str = "auto";
pub const MODE_PLAN: &str = "plan";

/// `shell.local` key: a dictation request from the mic button, a count that grows by one for each
/// press (`Action::Command("dictate")`). The composer owns dictation: it reads the count and
/// starts or stops (`DictationButton.tsx`).
pub const DICTATE: &str = "composer.dictate";

/// `shell.local` key: the last update event of the app updater, in the shape of the Electron
/// `harnessIPC.updates.onProgress` payload (`{stage, message, percent, version}`). The update
/// banner reads it as `UpdateBanner.tsx` reads its events. The updater bridge (wave 9) sets it.
pub const UPDATE_PROGRESS: &str = "updates.progress";

/// What a feature asks the app to do. The app (or the story harness) carries it out.
#[derive(Clone, Debug)]
pub enum Action {
    OpenSession(String),
    NewSession,
    /// A new session in the folder at this path (the rail `+` of a folder row, React
    /// `newSession(projectPath)`). Another folder than the current one opens first.
    NewSessionIn(String),
    /// Set feature-local UI state.
    Local(String, Value),
    /// `POST path` with a JSON body, then fetch the `WANTS` paths again.
    Post { path: String, body: Value },
    /// Fetch one `GET` path again (with `{session}` replaced).
    Refresh(String),
    /// A change to the right board.
    Board(BoardOp),
    /// A named app command that has no backend call yet (for example `"toggle-rail"`).
    Command(String),
    /// Open a URL in the default browser (React `window.open` / `openExternal`).
    OpenUrl(String),
    /// Show a short notice (React `showToast`).
    Notice(String),
    /// Forget the stored reply of a post to this path (`Shell::posted`).
    ForgetPost(String),
    /// Forget the stored reply and error of a read. For a path that is read one time (a list page).
    ForgetGet(String),
    /// `GET` a path and keep the raw bytes (`Shell::bytes`), for an image.
    RefreshBytes(String),
    /// Open an SSE stream at `path` (with `{session}` replaced) under `key`, for the card of
    /// `tab`. The app runs it on its own thread and puts each frame, in order, in
    /// `Shell::streams[key].frames`. A key that is open already is not opened again. The app
    /// ends the stream when the card of `tab` closes.
    Stream { tab: String, key: String, path: String },
    /// End stream `key` and forget its entry.
    EndStream(String),
    /// `POST path` with a JSON body, in the order of the calls, with no stored reply and no
    /// fetch after it (terminal keys and resizes).
    PostOnly { path: String, body: Value },
    /// The workspace changed (React `notifyWorkspaceMutated(path)`, `harness-repo-mutated`):
    /// open editors read their files again or flag a conflict, and the open Files and History
    /// cards fetch again.
    Mutated(Option<String>),
    /// The user deleted or renamed a workspace file or folder. The editor closes or moves the
    /// matching tabs.
    FileOp(FileOp),
    /// Adds an assistant row to the active chat that the backend does not store (React
    /// `setItems((p) => [...p, { type: "message", role: "assistant", ... }])` of a slash
    /// command). Markdown. It never starts a turn.
    Say(String),
    /// Starts a turn in the active chat with this text (a rendered custom command). The draft
    /// does not change. Does nothing while a turn runs.
    SendText(String),
}

/// The `shell.local` key of a URL that waits for the Browser card (React
/// `window.__pmPendingBrowserUrl`). The card opens it in a new tab.
pub const BROWSER_URL: &str = "browser.pending_url";

pub trait ShellHost: 'static {
    fn shell(&self) -> &Shell;
    fn act(&mut self, action: Action);
    /// The text of field `key` (`"<feature>.<name>"`), or none before its first edit. Draw it
    /// with `rune::text_input(s.field(k).unwrap_or(&TextEdit::default()), ..)` and route edits
    /// with `.on_edit(move |s: &mut S| s.field_mut(&k))`.
    fn field(&self, key: &str) -> Option<&rune::TextEdit>;
    /// Field `key`, made empty on first use.
    fn field_mut(&mut self, key: &str) -> &mut rune::TextEdit;
}

/// `shell.local` key of the status bar toast: `{"id", "message", "tone", "at", "until"}`. The
/// status bar draws it, and the banners part clears it at `until`.
pub const TOAST: &str = "statusbar.toast";

/// `toastDurationMs` (`lib/harnessToast.ts`), in seconds.
fn toast_seconds(message: &str) -> f64 {
    const PROBLEM_WORDS: [&str; 7] = ["unavailable", "failed", "error", "refused", "could not", "cannot", "did not"];
    let text = message.to_lowercase();
    if PROBLEM_WORDS.iter().any(|w| text.contains(w)) {
        return 12.0;
    }
    (2.0 + text.encode_utf16().count() as f64 * 0.06).clamp(4.0, 12.0)
}

impl Shell {
    /// `showToast(message, tone)`: `ok` is the tone of a completed action. A new toast gets a new
    /// id, so the same text starts its time again.
    pub fn toast(&mut self, message: &str, ok: bool) {
        let id = self.local(TOAST).and_then(|t| t["id"].as_u64()).unwrap_or(0) + 1;
        let tone = if ok { "ok" } else { "warn" };
        self.local.insert(TOAST.into(), serde_json::json!({"id": id, "message": message, "tone": tone, "at": self.now, "until": self.now + toast_seconds(message)}));
    }
}

/// "41m", "3h", "2d": the age that the React rail shows next to a session.
pub fn age(now: f64, then: f64) -> String {
    let s = (now - then).max(0.0);
    match s {
        s if s < 60.0 => "now".into(),
        s if s < 3600.0 => format!("{}m", (s / 60.0) as u64),
        s if s < 86400.0 => format!("{}h", (s / 3600.0) as u64),
        s => format!("{}d", (s / 86400.0) as u64),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// A pending fixture reply stores nothing for a GET and keeps a post in flight. Other replies
    /// store their value or their error.
    #[test]
    fn pending_reply_keeps_loading_and_saving() {
        let mut s = Shell::default();
        s.store_get("/api/a".into(), Err(marionette_client::PENDING.into()));
        assert!(s.get.get("/api/a").is_none() && s.get_error("/api/a").is_none());
        s.store_get("/api/a".into(), Err("boom".into()));
        assert_eq!(s.get_error("/api/a"), Some("boom"));
        s.store_get("/api/a".into(), Ok(json!(1)));
        assert_eq!(s.get.get("/api/a"), Some(&json!(1)));
        assert!(s.get_error("/api/a").is_none());

        s.posting.insert("/api/p".into());
        assert!(!s.store_post("/api/p".into(), Err(marionette_client::PENDING.into())));
        assert!(s.is_posting("/api/p") && s.posted("/api/p").is_none());
        assert!(s.store_post("/api/p".into(), Ok(json!({"ok": true}))));
        assert!(!s.is_posting("/api/p"));
        assert!(!s.store_post("/api/p".into(), Err("no".into())));
        assert_eq!(s.posted("/api/p"), Some(&Err("no".to_string())));
    }

    /// A good usage reply of the same chat takes the warning of a failed one away.
    #[test]
    fn a_good_usage_reply_clears_its_own_warning() {
        let mut s = Shell::default();
        let path = |id: &str| format!("/api/context/usage?session_id={id}");
        let good = |id: &str| Ok(json!({"available": true, "session_id": id}));
        s.store_get(path("a"), Err("io: Connection refused".into()));
        s.store_get(path("b"), good("b"));
        assert!(s.diagnostic.is_some());
        s.store_get(path("a"), good("a"));
        assert_eq!(s.diagnostic, None);
        s.store_get("/api/x?session_id=a".into(), Err("io: Connection refused".into()));
        s.store_get(path("a"), good("a"));
        assert!(s.diagnostic.is_some(), "the warning of another read stays");
    }

    #[test]
    fn a_toast_stays_for_the_time_of_its_text() {
        let mut s = Shell { now: 100.0, ..Shell::default() };
        s.toast("Path copied", true);
        let t = s.local(TOAST).unwrap().clone();
        assert_eq!((t["id"].as_u64(), t["until"].as_f64(), t["tone"].as_str()), (Some(1), Some(104.0), Some("ok")));
        s.toast("Could not copy", false);
        let t = s.local(TOAST).unwrap();
        assert_eq!((t["id"].as_u64(), t["until"].as_f64()), (Some(2), Some(112.0)));
    }

    #[test]
    fn frames_that_change_the_workspace() {
        let f = |kind: &str, data: Value| Shell::frame_mutation(&json!({ "kind": kind, "data": data }));
        assert_eq!(f("action_result", json!({"types": ["file"], "path": " a.ts "})), Some(Some("a.ts".into())));
        assert_eq!(f("action_result", json!({"types": ["file"], "path": "a.ts", "error": "no"})), None);
        assert_eq!(f("action_result", json!({"types": ["shell"], "path": "a.ts"})), None);
        assert_eq!(f("action_result", json!({"types": ["file"]})), None);
        assert_eq!(f("checkpoint", json!({})), Some(None));
        assert_eq!(f("checkpoint", json!({"path": "b.py"})), Some(Some("b.py".into())));
        assert_eq!(f("delta", json!({})), None);
        let mut s = Shell::default();
        for _ in 0..70 {
            s.mutated(None);
        }
        assert_eq!(s.mutations.len(), MUTATIONS_KEPT);
        assert_eq!(s.mutations.last().map(|m| m.seq), Some(70));
    }
}
