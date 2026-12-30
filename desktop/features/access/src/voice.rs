//! Dictation steps (React `lib/useDictation.ts` and `lib/dictationEngine.ts`).
//!
//! The composer mic button sends `Action::Command("dictate")`, and the app adds one to
//! `shell::DICTATE`. This module sees the new count in the app poll and starts or stops a
//! dictation. Enter and Escape in the message box ask for a stop through [`STOP`]. The state is in
//! `shell.local[STATE]`, which the composer reads to draw the mic button and the error line, and to
//! write the spoken text into the message box.
//!
//! The two React engines:
//! - `macos` (the setting "Built in"): the speech helper of this computer
//!   (`apps/desktop/src/speech.rs`, Electron `speech-bridge.cjs`).
//!   Calls `voice.status`, then `voice.requestMicrophone`, then opens the microphone and calls
//!   `voice.start` (`POST /bridge/desktop/voice.<call>`). While it listens, the microphone PCM
//!   goes to `voice.write` in chunks (`Action::PostOnly`, base64), and the helper events come in
//!   `shell.local[EVENTS]`: `partial` and `final` give the text, `done` ends it. A stop sends
//!   `voice.stop` and waits for `done` (8 s at most). A failure sends `voice.cancel`. A helper
//!   that needs its model first gives `model: "missing"`: the composer then offers the download
//!   ([`MODEL`]). With no speech bridge (a parity run), `voice.status` replies `{"ok": false}` with
//!   no `available` field, and dictation goes on with the `whisper` engine.
//! - `whisper`: `GET /api/voice/status`, then the microphone (`mic::Capture`), a
//!   `POST /api/voice/transcribe` of the whole recording every 1.2 s while it listens, and one
//!   more after the stop.

use crate::mic::{self, Capture, SAMPLE_RATE};
use marionette_ui::shell::{CONTEXT_DETAILS, DICTATE, STORAGE_PREFIX};
use marionette_ui::{Action, ShellHost};
use rune::{Tx, WakeKey};
use serde_json::{Value, json};
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

/// `shell.local` key of the dictation state. The fields:
/// - `phase`: React `DictationState.phase` (`idle`, `starting`, `listening`, `finishing`, `error`).
/// - `message`, `mic_denied`: the error.
/// - `model`: with an error, true when only the download of the speech model is left to do.
/// - `seen`: the last `shell::DICTATE` count that this module took.
/// - `stops`: the last [`STOP`] count that this module took.
/// - `session`: the chat that was active when the dictation started. A switch to another chat ends
///   the dictation.
/// - `engine`, `step`: the engine and the reply that `starting` waits for.
/// - `whisper_seq`: the reply count of `WHISPER_STATUS` before the last check went out.
/// - `level`: the microphone loudness, 0 to 1, while it listens.
/// - `text`, `n`: the spoken text and a count that goes up with each new text. With `final`
///   true, the dictation is over: `write` says whether the text replaces the anchor, `send`
///   whether the message box sends.
pub const STATE: &str = "composer.dictation";

/// `shell.local` key of a stop that the message box asks for: `{"n": count, "send": bool}`
/// (React `handleKey`: Enter finishes and sends, Escape finishes).
pub const STOP: &str = "composer.dictation.stop";

/// The React voice settings (`VOICE_SETTINGS_KEY`).
const SETTINGS: &str = "pmharness.voice";

/// `shell.local` key: true while a dictation that already ended waits for its `voice.start` reply,
/// so the helper of that reply is cancelled.
const CANCEL_START: &str = "composer.dictation.cancel_start";

const STATUS: &str = "/bridge/desktop/voice.status";
const MICROPHONE: &str = "/bridge/desktop/voice.requestMicrophone";
const START: &str = "/bridge/desktop/voice.start";
const WRITE: &str = "/bridge/desktop/voice.write";
const HELPER_STOP: &str = "/bridge/desktop/voice.stop";
const CANCEL: &str = "/bridge/desktop/voice.cancel";
pub const OPEN_SETTINGS: &str = "/bridge/desktop/voice.openMicrophoneSettings";
const WHISPER_STATUS: &str = "/api/voice/status";
const TRANSCRIBE: &str = "/api/voice/transcribe";
/// The usage path of the composer context ring (`mn_composer` `CONTEXT`).
const CONTEXT_USAGE: &str = "/api/context/usage?session_id={session}";

pub use mic::MICROPHONE_DENIED_MESSAGE;

/// `shell.local` key of the speech helper events that the app has not given out yet: an array of
/// the Electron `voice:event` payloads (`{id, type, text | code, message | code, stderr}`). The
/// app adds to the end. This module takes the whole array in each poll.
pub const EVENTS: &str = "voice.events";

/// `shell.local` key of the speech model download (the app writes it, `speech_model.rs`):
/// `{"state": "loading" | "ready" | "failed", "percent", "error"}`.
pub const MODEL: &str = "voice.model";

/// `STOP_TIMEOUT_MS`: after a stop, the text so far wins when `done` does not come.
const STOP_TIMEOUT: Duration = Duration::from_secs(8);
/// `MAX_CHUNK_BYTES` of the bridge, in samples.
const MAX_CHUNK_SAMPLES: usize = 32 * 1024;
/// The React texts of a helper failure.
const HELPER_STOPPED: &str = "The dictation helper stopped.";

/// `WHISPER_MAX_SECONDS`: the backend refuses a longer recording.
const WHISPER_MAX_SAMPLES: usize = SAMPLE_RATE * 180;
/// `WHISPER_PARTIAL_MS`.
const PARTIAL: Duration = Duration::from_millis(1200);
/// How often the poll runs while the microphone is open: the level dot and the partial timer.
const TICK: Duration = Duration::from_millis(125);
/// React polls the context usage every 5 s while the panel is open or a turn runs
/// (`Conversation.tsx`).
const USAGE_POLL: Duration = Duration::from_secs(5);
const WAKE: WakeKey = WakeKey::new(0x6d6e_766f_6963_6501);
const USAGE_WAKE: WakeKey = WakeKey::new(0x6d6e_766f_6963_6502);

/// The open recording (one at a time).
struct Session {
    capture: Option<Capture>,
    samples: Vec<i16>,
    /// The sample count of the last transcription that went out (`sentSamples`).
    sent: usize,
    /// The path of its transcriptions. The backend ignores the number in it, which keeps a late
    /// reply of an older recording out of this one.
    request: String,
    /// A transcription is in flight; `true` when it is the last one, after the stop.
    inflight: Option<bool>,
    last_partial: Instant,
    language: String,
    /// The stop and its send flag, once asked for.
    stopping: Option<bool>,
    /// The speech helper engine: the session id of `voice.start` (none until its reply).
    helper: Option<Helper>,
}

/// The state of a speech helper session (`startMacos`).
struct Helper {
    id: Option<String>,
    /// `ready` came: the speech model is installed. The helper downloads it before it reads audio.
    ready: bool,
    /// The last `partial` or `final` text.
    text: String,
    /// The helper ended (`done`, or an `exit`): its last text.
    ended: Option<String>,
    /// When the stop went out.
    stop_at: Option<Instant>,
}

static SESSION: Mutex<Option<Session>> = Mutex::new(None);
static RECORDINGS: AtomicU64 = AtomicU64::new(0);
static USAGE_AT: Mutex<Option<Instant>> = Mutex::new(None);

fn session() -> std::sync::MutexGuard<'static, Option<Session>> {
    SESSION.lock().unwrap_or_else(|e| e.into_inner())
}

/// The engine step that `starting` waits for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Step {
    None,
    /// `voice.status` of the speech helper.
    Status,
    /// `voice.requestMicrophone`.
    Microphone,
    /// `voice.start`, with the microphone open.
    Start,
    /// `GET /api/voice/status`.
    Whisper,
}

impl Step {
    fn name(self) -> &'static str {
        match self {
            Step::None => "",
            Step::Status => "status",
            Step::Microphone => "microphone",
            Step::Start => "start",
            Step::Whisper => "whisper",
        }
    }
    fn parse(v: Option<&str>) -> Self {
        match v {
            Some("status") => Step::Status,
            Some("microphone") => Step::Microphone,
            Some("start") => Step::Start,
            Some("whisper") => Step::Whisper,
            _ => Step::None,
        }
    }
}

fn state<S: ShellHost>(s: &S) -> Value {
    s.shell().local(STATE).cloned().unwrap_or_else(|| json!({"phase": "idle"}))
}

fn phase(v: &Value) -> &str {
    v.get("phase").and_then(Value::as_str).unwrap_or("idle")
}

fn count(v: &Value, key: &str) -> u64 {
    v.get(key).and_then(Value::as_u64).unwrap_or(0)
}

/// The voice settings (`readVoiceSettings`): the engine (`whisper` when stored, else `macos`), the
/// language (`en-US`) and "Send when I say send".
fn settings<S: ShellHost>(s: &S) -> (&'static str, String, bool) {
    let stored = s.shell().local(&format!("{STORAGE_PREFIX}{SETTINGS}")).cloned();
    let stored = match stored {
        Some(Value::String(text)) => serde_json::from_str::<Value>(&text).ok(),
        other => other,
    };
    let get = |k: &str| stored.as_ref().and_then(|v| v.get(k)).cloned();
    let engine = match get("engine").as_ref().and_then(Value::as_str) {
        Some("whisper") => "whisper",
        _ => "macos",
    };
    let language = get("language").and_then(|v| v.as_str().map(str::to_owned)).unwrap_or_else(|| "en-US".into());
    (engine, language, get("sendOnPhrase").and_then(|v| v.as_bool()) == Some(true))
}

/// Writes the state, keeping the counts and the text of the last one.
fn set<S: ShellHost>(s: &mut S, mut v: Value) {
    let now = state(s);
    for k in ["seen", "stops", "n", "text", "session"] {
        if v.get(k).is_none()
            && let Some(x) = now.get(k)
        {
            v[k] = x.clone();
        }
    }
    s.act(Action::Local(STATE.into(), v));
}

/// Ends the recording.
fn close_session() {
    session().take();
}

fn fail<S: ShellHost>(s: &mut S, message: &str, mic_denied: bool) {
    // The React `fail` of the helper engine: the microphone stops and the helper is cancelled.
    cancel_session(s);
    set(s, json!({"phase": "error", "message": message, "mic_denied": mic_denied}));
}

/// Drops the recording and cancels its speech helper.
fn cancel_session<S: ShellHost>(s: &mut S) {
    let helper = session().take().and_then(|x| x.helper).filter(|h| h.ended.is_none()).and_then(|h| h.id);
    if let Some(id) = helper {
        s.act(Action::PostOnly { path: CANCEL.into(), body: json!({"args": [id]}) });
    }
}

/// True when a dictation runs and its chat is not the active one. A state with no `session` field
/// belongs to no chat.
fn left_chat(now: &Value, active: Option<&str>) -> bool {
    matches!(phase(now), "starting" | "listening" | "finishing") && now.get("session").is_some_and(|v| v.as_str() != active)
}

/// The window closes, and on macOS the app goes on: a dictation that holds the microphone, or
/// waits for it, ends. One that finishes has closed it, and its last text still comes.
pub fn window_closed<S: ShellHost>(s: &mut S) {
    let now = state(s);
    if matches!(phase(&now), "starting" | "listening") {
        abandon(s, &now);
    }
}

/// Ends a dictation with no text: the user went to another chat, or closed the window. A press or
/// a stop that came since then goes with it.
fn abandon<S: ShellHost>(s: &mut S, now: &Value) {
    let presses = s.shell().local(DICTATE).and_then(Value::as_u64).unwrap_or(0);
    let stops = s.shell().local(STOP).map_or(0, |v| count(v, "n"));
    if Step::parse(now.get("step").and_then(Value::as_str)) == Step::Start {
        s.act(Action::Local(CANCEL_START.into(), json!(true)));
    }
    cancel_session(s);
    set(s, json!({"phase": "idle", "seen": presses, "stops": stops}));
}

/// Cancels the helper that a late `voice.start` reply names.
fn cancel_late_start<S: ShellHost>(s: &mut S) {
    if s.shell().local(CANCEL_START).and_then(Value::as_bool) != Some(true) {
        return;
    }
    let Some(reply) = s.shell().posted(START).cloned() else { return };
    s.act(Action::Local(CANCEL_START.into(), Value::Null));
    s.act(Action::ForgetPost(START.into()));
    if let Some(id) = reply.ok().as_ref().and_then(|v| v.get("id")).and_then(Value::as_str) {
        s.act(Action::PostOnly { path: CANCEL.into(), body: json!({"args": [id]}) });
    }
}

fn post<S: ShellHost>(s: &mut S, path: &str, body: Value) {
    s.act(Action::ForgetPost(path.into()));
    s.act(Action::Post { path: path.into(), body });
}

/// `start`: the phase is `starting` while the engine checks run.
fn start<S: ShellHost>(s: &mut S) {
    close_session();
    let (engine, _, _) = settings(s);
    let mut next = json!({"phase": "starting", "engine": engine, "session": s.shell().active});
    if engine == "macos" {
        post(s, STATUS, json!({"args": []}));
        next["step"] = json!(Step::Status.name());
    } else {
        whisper_status(s, &mut next);
    }
    set(s, next);
}

/// Asks for the whisper status. `next` waits for a reply newer than the ones that came before.
fn whisper_status<S: ShellHost>(s: &mut S, next: &mut Value) {
    next["step"] = json!(Step::Whisper.name());
    next["whisper_seq"] = json!(s.shell().get_seq(WHISPER_STATUS));
    s.act(Action::Refresh(WHISPER_STATUS.into()));
}

/// The text that React shows for a failed request (`String(error)`, or the `error` field of the
/// reply): the client error is `<path>: HTTP <status>: <error>`.
fn error_text(e: &str) -> String {
    if let Some(i) = e.find(": HTTP ") {
        let rest = &e[i + 7..];
        if let Some(j) = rest.find(": ") {
            return rest[j + 2..].to_owned();
        }
    }
    if e.is_empty() { "Dictation failed.".into() } else { e.to_owned() }
}

/// Opens the microphone and starts to listen. With the speech helper, `voice.start` comes next.
fn open_microphone<S: ShellHost>(s: &mut S, helper: bool) {
    let capture = match Capture::open() {
        Ok(c) => c,
        Err(e) => return fail(s, &e.message, e.denied),
    };
    let (_, language, _) = settings(s);
    *session() = Some(Session {
        capture: Some(capture),
        samples: Vec::new(),
        sent: 0,
        request: format!("{TRANSCRIBE}?n={}", RECORDINGS.fetch_add(1, Ordering::Relaxed)),
        inflight: None,
        last_partial: Instant::now(),
        language: language.clone(),
        stopping: None,
        // The PCM waits in the capture until the helper runs, so the first words are not lost.
        helper: helper.then(|| Helper { id: None, ready: false, text: String::new(), ended: None, stop_at: None }),
    });
    if helper {
        s.act(Action::Local(CANCEL_START.into(), Value::Null));
        post(s, START, json!({"args": [{"locale": language}]}));
        let mut next = state(s);
        next["step"] = json!(Step::Start.name());
        set(s, next);
    } else {
        listening(s);
    }
}

/// The phase is `listening`. A stop asked for while it started runs now (`takePendingStop`).
fn listening<S: ShellHost>(s: &mut S) {
    let pending = state(s).get("pending_stop").and_then(Value::as_bool);
    set(s, json!({"phase": "listening", "level": 0.0}));
    if let Some(send) = pending {
        finish(s, send);
    }
}

/// Sends the recording to whisper.cpp. `last` marks the transcription after the stop.
fn transcribe<S: ShellHost>(s: &mut S, last: bool) {
    let (path, body) = {
        let mut guard = session();
        let Some(sess) = guard.as_mut() else { return };
        sess.sent = sess.samples.len();
        sess.inflight = Some(last);
        (sess.request.clone(), json!({"pcm16": mic::pcm16_base64(&sess.samples), "language": sess.language}))
    };
    post(s, &path, body);
}

/// `finish`: stops the microphone and asks for the final text. `send` comes from Enter.
fn finish<S: ShellHost>(s: &mut S, send: bool) {
    let now = state(s);
    if phase(&now) == "starting" {
        // `pendingStop`: the stop runs once the engine is ready.
        let mut next = now.clone();
        next["pending_stop"] = json!(send);
        set(s, next);
        return;
    }
    if session().as_ref().is_some_and(|x| x.helper.is_some()) {
        return finish_helper(s, send);
    }
    let (empty, waiting) = {
        let mut guard = session();
        let Some(sess) = guard.as_mut() else {
            drop(guard);
            set(s, json!({"phase": "idle"}));
            return;
        };
        if let Some(mut c) = sess.capture.take() {
            let rest = c.take();
            push_samples(sess, &rest);
        }
        sess.stopping = Some(send);
        (sess.samples.is_empty(), sess.inflight.is_some())
    };
    set(s, json!({"phase": "finishing", "level": 0.0}));
    if empty {
        settle(s, "", false);
    } else if !waiting {
        transcribe(s, true);
    }
}

/// The stop of the helper engine (`stop` of `startMacos`): the microphone stops, its last PCM
/// goes out, then `voice.stop` ends the input. The text comes with `done`, or after 8 s.
fn finish_helper<S: ShellHost>(s: &mut S, send: bool) {
    let (id, rest, ended) = {
        let mut guard = session();
        let Some(sess) = guard.as_mut() else { return };
        let rest = sess.capture.take().map(|mut c| c.take()).unwrap_or_default();
        sess.stopping = Some(send);
        let Some(h) = sess.helper.as_mut() else { return };
        h.stop_at = Some(Instant::now());
        (h.id.clone(), rest, h.ended.clone())
    };
    set(s, json!({"phase": "finishing", "level": 0.0}));
    if let Some(text) = ended {
        return settle(s, &text, false);
    }
    if let Some(id) = id {
        write_pcm(s, &id, &rest);
        s.act(Action::PostOnly { path: HELPER_STOP.into(), body: json!({"args": [id]}) });
    }
}

/// `ipc.write`: the PCM in chunks of 64 KB or less.
fn write_pcm<S: ShellHost>(s: &mut S, id: &str, samples: &[i16]) {
    for chunk in samples.chunks(MAX_CHUNK_SAMPLES) {
        s.act(Action::PostOnly { path: WRITE.into(), body: json!({"args": [id, mic::pcm16_base64(chunk)]}) });
    }
}

/// The helper events of this session, oldest first (`ipc.onEvent`). Events of another session
/// are dropped, as React does.
fn take_events<S: ShellHost>(s: &mut S) -> Vec<Value> {
    let Some(Value::Array(all)) = s.shell().local(EVENTS).cloned() else { return Vec::new() };
    if all.is_empty() {
        return all;
    }
    s.act(Action::Local(EVENTS.into(), Value::Array(Vec::new())));
    let id = session().as_ref().and_then(|x| x.helper.as_ref()).and_then(|h| h.id.clone());
    all.into_iter().filter(|e| id.is_some() && e.get("id").and_then(Value::as_str) == id.as_deref()).collect()
}

/// The steps of the helper engine while it listens or finishes. True when it changed the state.
fn helper_step<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let mut changed = false;
    for event in take_events(s) {
        let text = event.get("text").and_then(Value::as_str).unwrap_or("").to_owned();
        match event.get("type").and_then(Value::as_str) {
            Some("ready") => {
                if let Some(h) = session().as_mut().and_then(|x| x.helper.as_mut()) {
                    h.ready = true;
                }
            }
            Some("partial" | "final") => {
                if let Some(h) = session().as_mut().and_then(|x| x.helper.as_mut()) {
                    h.text = text.clone();
                }
                // React writes each helper text, also while the stop waits for `done`.
                show_text(s, &text, true);
            }
            Some("done") => {
                if !end_helper(s, text) {
                    return true;
                }
            }
            Some("error") => {
                let message = event.get("message").and_then(Value::as_str).unwrap_or("Dictation failed.").to_owned();
                fail(s, &message, false);
                return true;
            }
            Some("exit") => {
                let code = event.get("code").and_then(Value::as_i64);
                let open = session().as_ref().and_then(|x| x.helper.as_ref()).is_some_and(|h| h.ended.is_none());
                if open && code != Some(0) {
                    let stderr = event.get("stderr").and_then(Value::as_str).filter(|e| !e.is_empty()).unwrap_or(HELPER_STOPPED).to_owned();
                    fail(s, &stderr, false);
                    return true;
                }
                let last = session().as_ref().and_then(|x| x.helper.as_ref()).map(|h| h.text.clone()).unwrap_or_default();
                if open && !end_helper(s, last) {
                    return true;
                }
            }
            _ => {}
        }
        changed = true;
    }
    // The PCM and the level while it listens.
    let (id, chunk, timed_out, lost) = {
        let mut guard = session();
        let Some(sess) = guard.as_mut() else { return changed };
        let chunk = sess.capture.as_mut().map(Capture::take).unwrap_or_default();
        let lost = sess.capture.as_ref().is_some_and(Capture::lost);
        if sess.capture.is_some() {
            tx.wake_after_key(WAKE, TICK);
        }
        let Some(h) = sess.helper.as_ref() else { return changed };
        let timed_out = h.stop_at.is_some_and(|t| t.elapsed() >= STOP_TIMEOUT).then(|| (h.ready, h.text.clone()));
        if let Some(t) = h.stop_at {
            tx.wake_after_key(WAKE, STOP_TIMEOUT.saturating_sub(t.elapsed()));
        }
        (h.id.clone(), chunk, timed_out, lost)
    };
    // React `onLost`: the microphone went away while it listens.
    if lost {
        fail(s, mic::MICROPHONE_LOST_MESSAGE, false);
        return true;
    }
    if let Some((ready, text)) = timed_out {
        if ready {
            settle(s, &text, false);
        } else {
            // No cancel: the download goes on for the next try.
            close_session();
            set(s, json!({"phase": "error", "message": "The speech model is not ready yet. Try again in a minute.", "mic_denied": false}));
        }
        return true;
    }
    if !chunk.is_empty() {
        if let Some(id) = &id {
            write_pcm(s, id, &chunk);
        }
        changed |= show_level(s, &chunk);
    }
    changed
}

/// The helper ended with `text`: a stop that waits settles now. False when the dictation is over.
fn end_helper<S: ShellHost>(s: &mut S, text: String) -> bool {
    let stopping = {
        let mut guard = session();
        let Some(h) = guard.as_mut().and_then(|x| x.helper.as_mut()) else { return false };
        h.text = text.clone();
        h.ended = Some(text.clone());
        guard.as_ref().and_then(|x| x.stopping).is_some()
    };
    if stopping {
        settle(s, &text, false);
        return false;
    }
    publish(s, &text);
    true
}

/// The level dot from the newest samples of a chunk. True when it changed.
fn show_level<S: ShellHost>(s: &mut S, chunk: &[i16]) -> bool {
    let tail = &chunk[chunk.len().saturating_sub(2048)..];
    let l = (mic::level(tail) * 20.0).round() / 20.0;
    let now = state(s);
    if (now.get("level").and_then(Value::as_f64).unwrap_or(0.0) - f64::from(l)).abs() <= 0.01 {
        return false;
    }
    let mut next = now.clone();
    next["level"] = json!(l);
    set(s, next);
    true
}

fn push_samples(sess: &mut Session, chunk: &[i16]) {
    let room = WHISPER_MAX_SAMPLES.saturating_sub(sess.samples.len());
    sess.samples.extend_from_slice(&chunk[..chunk.len().min(room)]);
}

/// The dictation is over with the final text (`finish` after `stop()` resolves).
fn settle<S: ShellHost>(s: &mut S, text: &str, failed: bool) {
    let send = session().as_ref().and_then(|x| x.stopping).unwrap_or(false);
    close_session();
    if failed {
        return;
    }
    let (_, _, phrase) = settings(s);
    let (text, said_send) = if phrase { strip_send_phrase(text) } else { (text.to_owned(), false) };
    let n = count(&state(s), "n") + 1;
    // React: `final || command.send ? write(command.text) : written.current`.
    let write = !text.is_empty() || said_send;
    set(s, json!({"phase": "idle", "text": text, "n": n, "final": true, "write": write, "send": send || said_send}));
}

/// `stripSendPhrase`: a text that ends with "send" or "send it" (after a space or a mark, with an
/// optional "and"), without it. React `SEND_PHRASE` is
/// `/(?:^|[\s,.;:!?])(?:and\s+)?send(?:\s+it)?[\s.!?]*$/i`. Each index here is an index of
/// `spoken` itself, and the case match is ASCII only (a JavaScript `i` regex without `u`), so a
/// letter that changes its length in `to_lowercase` cannot move a cut.
pub fn strip_send_phrase(spoken: &str) -> (String, bool) {
    let trimmed = spoken.trim_end_matches(|c: char| c.is_whitespace() || matches!(c, '.' | '!' | '?'));
    let Some(send_at) = word_before(trimmed, "it").and_then(|at| spaces_before(trimmed, at)).and_then(|at| word_before(&trimmed[..at], "send")).or_else(|| word_before(trimmed, "send")) else {
        return (spoken.to_owned(), false);
    };
    // The leftmost match wins: the form with "and" starts before the form without it.
    let with_and = spaces_before(trimmed, send_at).and_then(|at| word_before(&trimmed[..at], "and")).and_then(|at| match_start(trimmed, at));
    let Some(index) = with_and.or_else(|| match_start(trimmed, send_at)) else {
        return (spoken.to_owned(), false);
    };
    let text = spoken[..index].trim_end_matches(|c: char| c.is_whitespace() || ",;:".contains(c));
    (text.to_owned(), true)
}

/// The start of `word` when `text` ends with it (ASCII case-insensitive).
fn word_before(text: &str, word: &str) -> Option<usize> {
    let at = text.len().checked_sub(word.len())?;
    (text.is_char_boundary(at) && text[at..].eq_ignore_ascii_case(word)).then_some(at)
}

/// The start of the run of one or more spaces that ends at `at` (React `\s+`).
fn spaces_before(text: &str, at: usize) -> Option<usize> {
    let head = text[..at].trim_end_matches(char::is_whitespace);
    (head.len() < at).then_some(head.len())
}

/// Where the match starts when the phrase starts at `at`: 0 at the start of the text (`^`), else
/// the index of the space or mark before it (`[\s,.;:!?]`).
fn match_start(text: &str, at: usize) -> Option<usize> {
    if at == 0 {
        return Some(0);
    }
    let (i, c) = text[..at].char_indices().next_back()?;
    (c.is_whitespace() || ",.;:!?".contains(c)).then_some(i)
}

/// Runs in each app poll. Returns true when it changed the state.
pub fn sync<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let mut changed = poll_usage(s, tx) | open_settings_fallback(s);
    let now = state(s);
    let presses = s.shell().local(DICTATE).and_then(Value::as_u64).unwrap_or(0);
    cancel_late_start(s);
    if left_chat(&now, s.shell().active.as_deref()) {
        abandon(s, &now);
        return true;
    }
    if presses > count(&now, "seen") {
        // `toggle`: a press while it starts or listens finishes it, a press while idle or after
        // an error starts it. A press while it finishes does nothing (the button is disabled).
        let mut seen = now.clone();
        seen["seen"] = json!(presses);
        s.act(Action::Local(STATE.into(), seen));
        match phase(&now) {
            "idle" | "error" => start(s),
            "starting" | "listening" => finish(s, false),
            _ => {}
        }
        return true;
    }
    let stop = s.shell().local(STOP).cloned().unwrap_or(Value::Null);
    if count(&stop, "n") > count(&now, "stops") {
        let mut seen = now.clone();
        seen["stops"] = json!(count(&stop, "n"));
        s.act(Action::Local(STATE.into(), seen));
        let send = stop.get("send").and_then(Value::as_bool) == Some(true);
        match phase(&now) {
            "starting" | "listening" => finish(s, send),
            // The last text is on its way: the send goes out with it.
            "finishing" if send => {
                if let Some(sess) = session().as_mut() {
                    sess.stopping = Some(true);
                }
            }
            _ => {}
        }
        return true;
    }
    // Helper events after the end of a dictation (the `exit` after `done`) go nowhere.
    if matches!(phase(&now), "idle" | "error") && s.shell().local(EVENTS).and_then(Value::as_array).is_some_and(|a| !a.is_empty()) {
        s.act(Action::Local(EVENTS.into(), Value::Array(Vec::new())));
    }
    changed |= match phase(&now) {
        "starting" => starting(s, &now),
        "listening" | "finishing" => recording(s, tx),
        _ => false,
    };
    changed
}

/// The Electron URL of "Open Microphone settings" (`speech-bridge.cjs` `MICROPHONE_SETTINGS_URL`).
const MICROPHONE_SETTINGS_URL: &str ="x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone";

/// "Open Microphone settings" posts `voice.openMicrophoneSettings`. This client has no Electron
/// main process, so the bridge replies "not available in this client". The engine then opens
/// the page itself, as Electron does (`shell.openExternal`). A parity run opens nothing.
fn open_settings_fallback<S: ShellHost>(s: &mut S) -> bool {
    let Some(reply) = s.shell().posted(OPEN_SETTINGS).cloned() else { return false };
    s.act(Action::ForgetPost(OPEN_SETTINGS.into()));
    let unavailable = match &reply {
        Ok(v) => v.get("ok").and_then(Value::as_bool) == Some(false),
        Err(_) => true,
    };
    if unavailable && cfg!(target_os = "macos") && std::env::var_os("MARIONETTE_FIXTURES").is_none() {
        match std::process::Command::new("/usr/bin/open").arg(MICROPHONE_SETTINGS_URL).spawn() {
            // `open` ends at once. A thread reaps it, so it leaves no zombie process.
            Ok(mut child) => drop(std::thread::spawn(move || child.wait())),
            Err(e) => eprintln!("marionette: open microphone settings: {e}"),
        }
    }
    false
}

/// `enabled: (showContextPanel || turnOpen) && !!activeSessionId`.
fn usage_wanted(shell: &marionette_ui::Shell) -> bool {
    let open = shell.local(CONTEXT_DETAILS).and_then(Value::as_bool) == Some(true);
    shell.active.is_some() && (open || shell.active_session().is_some_and(|row| row.busy))
}

/// React polls the context usage every 5 s while the panel is open, and while a turn runs, so the
/// ring follows a long turn.
fn poll_usage<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let mut at = USAGE_AT.lock().unwrap_or_else(|e| e.into_inner());
    if !usage_wanted(s.shell()) {
        *at = None;
        return false;
    }
    let due = at.is_none_or(|t| t.elapsed() >= USAGE_POLL);
    if due {
        // The ring press fetches at once; this poll starts 5 s after the panel opens
        // or the turn starts.
        if at.is_some() {
            s.act(Action::Refresh(CONTEXT_USAGE.into()));
        }
        *at = Some(Instant::now());
    }
    tx.wake_after_key(USAGE_WAKE, USAGE_POLL.saturating_sub(at.map_or(Duration::ZERO, |t| t.elapsed())));
    false
}

/// The engine checks of `starting`.
fn starting<S: ShellHost>(s: &mut S, now: &Value) -> bool {
    match Step::parse(now.get("step").and_then(Value::as_str)) {
        Step::None => false,
        Step::Status => {
            // `startMacos`: the helper must be available, then the microphone granted.
            let Some(reply) = s.shell().posted(STATUS).cloned() else { return false };
            match reply {
                Ok(v) if v.get("available").and_then(Value::as_bool) == Some(true) => {
                    post(s, MICROPHONE, json!({"args": []}));
                    let mut next = now.clone();
                    next["step"] = json!(Step::Microphone.name());
                    set(s, next);
                }
                // No speech helper in this client (`{"ok": false}`, no `available`): whisper.
                Ok(v) if v.get("available").is_none() => {
                    let mut next = now.clone();
                    next["engine"] = json!("whisper");
                    whisper_status(s, &mut next);
                    set(s, next);
                }
                Ok(v) if v.get("model").is_some_and(|m| !m.is_null()) => {
                    // A file that went away after its download: offer it again.
                    if s.shell().local(MODEL).is_some_and(|m| m["state"] == "ready") {
                        s.act(Action::Local(MODEL.into(), Value::Null));
                    }
                    set(s, json!({"phase": "error", "message": "", "mic_denied": false, "model": true}));
                }
                Ok(v) => {
                    let reason = v.get("reason").and_then(Value::as_str).filter(|r| !r.is_empty());
                    fail(s, reason.unwrap_or("On-device dictation is not available."), false);
                }
                Err(e) => fail(s, &error_text(&e), false),
            }
            true
        }
        Step::Microphone => {
            let Some(reply) = s.shell().posted(MICROPHONE).cloned() else { return false };
            match reply {
                Ok(v) if v.get("granted").and_then(Value::as_bool) == Some(true) => {
                    open_microphone(s, true);
                }
                Ok(_) => fail(s, MICROPHONE_DENIED_MESSAGE, true),
                Err(e) => fail(s, &error_text(&e), false),
            }
            true
        }
        Step::Start => {
            let Some(reply) = s.shell().posted(START).cloned() else { return false };
            match reply {
                Ok(v) if v.get("ok").and_then(Value::as_bool) == Some(true) => {
                    let id = v.get("id").and_then(Value::as_str).map(str::to_owned);
                    if let Some(h) = session().as_mut().and_then(|x| x.helper.as_mut()) {
                        h.id = id;
                    }
                    listening(s);
                }
                Ok(v) => {
                    let e = v.get("error").and_then(Value::as_str).unwrap_or("Dictation failed.").to_owned();
                    fail(s, &e, false);
                }
                Err(e) => fail(s, &error_text(&e), false),
            }
            true
        }
        Step::Whisper => {
            // `startWhisper`: the backend must have whisper.cpp. The shell keeps the last reply and
            // the last error, so an older one is not the answer to this check.
            if s.shell().get_seq(WHISPER_STATUS) <= count(now, "whisper_seq") {
                return false;
            }
            if let Some(e) = s.shell().get_error(WHISPER_STATUS).map(str::to_owned) {
                fail(s, &error_text(&e), false);
                return true;
            }
            let Some(v) = s.shell().get(WHISPER_STATUS).cloned() else { return false };
            let whisper = v.get("whisper");
            if whisper.and_then(|w| w.get("available")).and_then(Value::as_bool) == Some(true) {
                open_microphone(s, false);
            } else {
                let reason = whisper.and_then(|w| w.get("reason")).and_then(Value::as_str).filter(|r| !r.is_empty());
                fail(s, reason.unwrap_or("The local Whisper engine is not set up."), false);
            }
            true
        }
    }
}

/// The steps while the microphone is open or the last text is on its way.
fn recording<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    if session().as_ref().is_some_and(|x| x.helper.is_some()) {
        return helper_step(s, tx);
    }
    let mut changed = false;
    // The reply of a transcription in flight.
    let inflight = session().as_ref().and_then(|x| Some((x.inflight?, x.request.clone())));
    if let Some((last, path)) = inflight
        && !s.shell().is_posting(&path)
        && let Some(reply) = s.shell().posted(&path).cloned()
    {
        s.act(Action::ForgetPost(path));
        let stopping = {
            let mut guard = session();
            if let Some(sess) = guard.as_mut() {
                sess.inflight = None;
            }
            guard.as_ref().and_then(|x| x.stopping)
        };
        match reply {
            Ok(v) => {
                let text = v.get("text").and_then(Value::as_str).unwrap_or("").to_owned();
                if last {
                    settle(s, &text, false);
                } else if stopping.is_some() {
                    // The stop came while a partial ran: the last one goes out now.
                    transcribe(s, true);
                } else {
                    publish(s, &text);
                }
            }
            Err(e) => {
                // `whisperFailure`.
                fail(s, &error_text(&e), false);
            }
        }
        return true;
    }
    // New samples, the level and the partial timer while it listens.
    let mut partial = false;
    let mut level = None;
    let (mut denied, mut lost, mut full) = (false, false, false);
    {
        let mut guard = session();
        let Some(sess) = guard.as_mut() else { return changed };
        if let Some(c) = sess.capture.as_mut() {
            denied = c.denied();
            lost = c.lost();
            let chunk = c.take();
            if !chunk.is_empty() {
                let tail = &chunk[chunk.len().saturating_sub(2048)..];
                level = Some(mic::level(tail));
                push_samples(sess, &chunk);
            }
            full = sess.samples.len() >= WHISPER_MAX_SAMPLES;
            if sess.inflight.is_none() && sess.last_partial.elapsed() >= PARTIAL {
                sess.last_partial = Instant::now();
                partial = sess.samples.len() - sess.sent >= SAMPLE_RATE / 2;
            }
            tx.wake_after_key(WAKE, TICK);
        }
    }
    if denied {
        fail(s, MICROPHONE_DENIED_MESSAGE, true);
        return true;
    }
    // React `onLost` of the whisper path.
    if lost {
        fail(s, mic::MICROPHONE_LOST_MESSAGE, false);
        return true;
    }
    // The backend takes no longer recording: it ends here, so no later word is lost unseen.
    if full {
        finish(s, false);
        return true;
    }
    if let Some(l) = level {
        let l = (l * 20.0).round() / 20.0;
        let now = state(s);
        if (now.get("level").and_then(Value::as_f64).unwrap_or(0.0) - f64::from(l)).abs() > 0.01 {
            let mut next = now.clone();
            next["level"] = json!(l);
            set(s, next);
            changed = true;
        }
    }
    if partial {
        transcribe(s, false);
        changed = true;
    }
    changed
}

/// A partial text while it listens (`onText`).
fn publish<S: ShellHost>(s: &mut S, text: &str) {
    show_text(s, text, false);
}

/// A new text in the message box. `finishing`: also while the stop waits.
fn show_text<S: ShellHost>(s: &mut S, text: &str, finishing: bool) {
    let mut next = state(s);
    if !(phase(&next) == "listening" || finishing && phase(&next) == "finishing") {
        return;
    }
    next["text"] = json!(text);
    next["n"] = json!(count(&next, "n") + 1);
    next["final"] = json!(false);
    set(s, next);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn step_names_round_trip() {
        for step in [Step::Status, Step::Microphone, Step::Start, Step::Whisper] {
            assert_eq!(Step::parse(Some(step.name())), step);
        }
        assert_eq!(Step::parse(None), Step::None);
    }

    #[test]
    fn send_phrase_matches_react() {
        assert_eq!(strip_send_phrase("fix the bug and send"), ("fix the bug".into(), true));
        assert_eq!(strip_send_phrase("fix the bug, send it."), ("fix the bug".into(), true));
        assert_eq!(strip_send_phrase("Send"), ("".into(), true));
        assert_eq!(strip_send_phrase("resend"), ("resend".into(), false));
        assert_eq!(strip_send_phrase("send the mail now"), ("send the mail now".into(), false));
        // A letter that grows in `to_lowercase` (U+0130 is 2 bytes, its lowercase is 3).
        assert_eq!(strip_send_phrase("\u{130}stanbul send"), ("\u{130}stanbul".into(), true));
        assert_eq!(strip_send_phrase("\u{130}\u{130}\u{130}\u{130}\u{130}\u{130} send"), ("\u{130}\u{130}\u{130}\u{130}\u{130}\u{130}".into(), true));
        assert_eq!(strip_send_phrase("\u{130}send"), ("\u{130}send".into(), false));
        // "and" goes with the phrase, and "send   it" takes several spaces.
        assert_eq!(strip_send_phrase("x and send"), ("x".into(), true));
        assert_eq!(strip_send_phrase("Fix it AND   Send   IT!"), ("Fix it".into(), true));
        assert_eq!(strip_send_phrase("brand send"), ("brand".into(), true));
        assert_eq!(strip_send_phrase("sendit"), ("sendit".into(), false));
        assert_eq!(strip_send_phrase("and send"), ("".into(), true));
    }

    /// A host that applies `Local`, and answers each post and fetch from `replies` at once, as
    /// the backend and the desktop bridge do.
    #[derive(Default)]
    struct Fake {
        shell: marionette_ui::Shell,
        field: rune::TextEdit,
        replies: std::collections::HashMap<String, Result<Value, String>>,
        posts: Vec<(String, Value)>,
    }

    impl ShellHost for Fake {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                Action::Post { path, body } => {
                    let route = path.split('?').next().unwrap_or_default();
                    let reply = self.replies.get(route).cloned().unwrap_or_else(|| Ok(json!({"ok": false, "error": "not available"})));
                    self.posts.push((path.clone(), body));
                    self.shell.store_post(path, reply);
                }
                Action::Refresh(path) => {
                    let reply = self.replies.get(&path).cloned().unwrap_or_else(|| Err("no reply".into()));
                    self.shell.store_get(path, reply);
                }
                Action::ForgetPost(path) => {
                    self.shell.posts.remove(&path);
                }
                Action::PostOnly { path, body } => self.posts.push((path, body)),
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.field
        }
    }

    /// The tests that use the one dictation session (`SESSION`) run one at a time.
    static ONE: Mutex<()> = Mutex::new(());

    fn one() -> std::sync::MutexGuard<'static, ()> {
        ONE.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn press(s: &mut Fake) {
        let n = s.shell.local.get(DICTATE).and_then(Value::as_u64).unwrap_or(0) + 1;
        s.shell.local.insert(DICTATE.into(), json!(n));
    }

    fn run(s: &mut Fake, polls: usize) {
        for _ in 0..polls {
            sync(s, &mut Tx::default());
        }
    }

    /// The whole whisper path with no speech helper: the macOS engine falls back, the microphone
    /// (the silent stand-in of a parity run) records, a partial goes out after 1.2 s, and a second
    /// press sends the last transcription and ends with the final text.
    #[test]
    fn whisper_path_records_transcribes_and_settles() {
        let _one = one();
        // SAFETY: no other test of this crate reads the environment at the same time.
        unsafe { std::env::set_var("MARIONETTE_FIXTURES", "{}") };
        let mut s = Fake::default();
        s.shell.facts.platform = "darwin".into();
        s.replies.insert(WHISPER_STATUS.into(), Ok(json!({"whisper": {"available": true}})));
        s.replies.insert(TRANSCRIBE.into(), Ok(json!({"text": "hello there"})));
        press(&mut s);
        run(&mut s, 3);
        assert_eq!(phase(&state(&s)), "listening", "{:?}", state(&s));
        std::thread::sleep(PARTIAL + Duration::from_millis(100));
        run(&mut s, 2);
        let partial = s.posts.iter().find(|(p, _)| p.starts_with(TRANSCRIBE)).expect("a partial transcription");
        assert_eq!(partial.1["language"], "en-US");
        assert!(partial.1["pcm16"].as_str().unwrap().len() > 20_000);
        assert_eq!(state(&s)["text"], "hello there");
        assert_eq!(state(&s)["final"], false);
        press(&mut s);
        run(&mut s, 3);
        let v = state(&s);
        assert_eq!(phase(&v), "idle", "{v:?}");
        assert_eq!((v["final"].clone(), v["write"].clone(), v["send"].clone()), (json!(true), json!(true), json!(false)));
        assert_eq!(s.posts.iter().filter(|(p, _)| p.starts_with(TRANSCRIBE)).count(), 2);
        assert!(session().is_none());
    }

    /// A whisper dictation that listens. Its transcriptions stay in flight.
    fn whisper_listens(s: &mut Fake) {
        // SAFETY: as above (the silent capture of a parity run).
        unsafe { std::env::set_var("MARIONETTE_FIXTURES", "{}") };
        s.replies.insert(WHISPER_STATUS.into(), Ok(json!({"whisper": {"available": true}})));
        s.replies.insert(TRANSCRIBE.into(), Err("__pending".into()));
        press(s);
        run(s, 3);
        assert_eq!(phase(&state(s)), "listening", "{:?}", state(s));
    }

    #[test]
    fn a_late_transcription_does_not_go_into_the_next_dictation() {
        let _one = one();
        let mut s = Fake::default();
        for chat in ["a", "b"] {
            s.shell.active = Some(chat.into());
            run(&mut s, 1);
            whisper_listens(&mut s);
            transcribe(&mut s, false);
        }
        let old = s.posts.iter().find(|(p, _)| p.starts_with(TRANSCRIBE)).unwrap().0.clone();
        s.shell.store_post(old, Ok(json!({"text": "for chat a"})));
        run(&mut s, 1);
        assert!(state(&s).get("text").is_none(), "{:?}", state(&s));
        close_session();
    }

    #[test]
    fn a_full_recording_finishes() {
        let _one = one();
        let mut s = Fake::default();
        whisper_listens(&mut s);
        session().as_mut().unwrap().samples = vec![0; WHISPER_MAX_SAMPLES];
        run(&mut s, 1);
        assert_eq!(phase(&state(&s)), "finishing");
        close_session();
    }

    fn helper_fake() -> Fake {
        let mut s = Fake::default();
        s.shell.facts.platform = "darwin".into();
        s.replies.insert(STATUS.into(), Ok(json!({"engine": "macos", "available": true, "reason": null, "microphone": "granted"})));
        s.replies.insert(MICROPHONE.into(), Ok(json!({"granted": true, "status": "granted"})));
        s.replies.insert(START.into(), Ok(json!({"ok": true, "id": "voice-a-1"})));
        s
    }

    fn events(s: &mut Fake, list: Value) {
        s.shell.local.insert(EVENTS.into(), list);
    }

    /// The speech helper path (`startMacos`): status, microphone, start, the PCM to `voice.write`,
    /// the helper text to the message box, and a stop that waits for `done`. The two tests share
    /// the one session, so they run as one test.
    #[test]
    fn helper_path_streams_pcm_and_takes_the_helper_text() {
        let _one = one();
        // SAFETY: as above (the silent capture of a parity run).
        unsafe { std::env::set_var("MARIONETTE_FIXTURES", "{}") };
        let mut s = helper_fake();
        press(&mut s);
        run(&mut s, 4);
        assert_eq!(phase(&state(&s)), "listening", "{:?}", state(&s));
        let paths: Vec<&str> = s.posts.iter().map(|(p, _)| p.as_str()).collect();
        assert_eq!(paths, [STATUS, MICROPHONE, START]);
        assert_eq!(s.posts[2].1["args"][0]["locale"], "en-US");
        std::thread::sleep(Duration::from_millis(300));
        run(&mut s, 1);
        let writes: Vec<&Value> = s.posts.iter().filter(|(p, _)| p == WRITE).map(|(_, b)| b).collect();
        assert!(!writes.is_empty());
        assert!(writes.iter().all(|b| b["args"][0] == "voice-a-1"));
        // About 0.3 s of silence at 16 kHz, as base64 of 16-bit samples.
        let bytes: usize = writes.iter().map(|b| b["args"][1].as_str().unwrap().len() / 4 * 3).sum();
        assert!((6_000..=40_000).contains(&bytes), "{bytes}");
        events(&mut s, json!([{"id": "voice-a-1", "type": "ready"}, {"id": "voice-a-1", "type": "partial", "text": "hello"}, {"id": "other", "type": "partial", "text": "no"}]));
        run(&mut s, 1);
        assert_eq!(state(&s)["text"], "hello");
        assert_eq!(state(&s)["final"], false);
        // Escape asks for a stop: the last PCM, then `voice.stop`, then the wait for `done`.
        s.shell.local.insert(STOP.into(), json!({"n": 1, "send": false}));
        run(&mut s, 2);
        assert_eq!(phase(&state(&s)), "finishing");
        assert_eq!(s.posts.last().map(|(p, b)| (p.as_str(), b["args"][0].clone())), Some((HELPER_STOP, json!("voice-a-1"))));
        events(&mut s, json!([{"id": "voice-a-1", "type": "final", "text": "hello world"}, {"id": "voice-a-1", "type": "done", "text": "hello world."}]));
        run(&mut s, 1);
        let v = state(&s);
        assert_eq!(phase(&v), "idle", "{v:?}");
        assert_eq!((v["text"].clone(), v["final"].clone(), v["send"].clone()), (json!("hello world."), json!(true), json!(false)));
        assert!(session().is_none());
        // The `exit` after `done` goes nowhere.
        events(&mut s, json!([{"id": "voice-a-1", "type": "exit", "code": 0}]));
        run(&mut s, 1);
        assert_eq!(s.shell.local.get(EVENTS), Some(&json!([])));
        assert!(!s.posts.iter().any(|(p, _)| p == CANCEL));

        // A helper error ends the dictation with its message and cancels the helper.
        let mut s = helper_fake();
        press(&mut s);
        run(&mut s, 4);
        events(&mut s, json!([{"id": "voice-a-1", "type": "error", "code": "speech_failed", "message": "No model."}]));
        run(&mut s, 1);
        let v = state(&s);
        assert_eq!((phase(&v), v["message"].clone()), ("error", json!("No model.")));
        assert_eq!(s.posts.last().map(|(p, _)| p.as_str()), Some(CANCEL));

        // A helper that exits with an error code gives its stderr.
        let mut s = helper_fake();
        press(&mut s);
        run(&mut s, 4);
        events(&mut s, json!([{"id": "voice-a-1", "type": "exit", "code": 1, "signal": null, "stderr": "boom"}]));
        run(&mut s, 1);
        assert_eq!(state(&s)["message"], "boom");

        // A computer without the speech model gets the offer to load it, and no microphone opens.
        let mut s = helper_fake();
        s.replies.insert(STATUS.into(), Ok(json!({"engine": "local", "available": false, "reason": null, "model": "missing", "microphone": "granted"})));
        press(&mut s);
        run(&mut s, 4);
        assert_eq!((phase(&state(&s)), state(&s)["model"].clone()), ("error", json!(true)));
        assert_eq!(s.posts.len(), 1);

        // A start that fails is the error of its reply.
        let mut s = helper_fake();
        s.replies.insert(START.into(), Ok(json!({"ok": false, "code": "invalid_locale", "error": "Unknown language x."})));
        press(&mut s);
        run(&mut s, 4);
        assert_eq!(state(&s)["message"], "Unknown language x.");
        assert!(session().is_none());
    }

    #[test]
    fn a_send_while_it_finishes_goes_out_with_the_last_text() {
        let _one = one();
        // SAFETY: as above (the silent capture of a parity run).
        unsafe { std::env::set_var("MARIONETTE_FIXTURES", "{}") };
        let mut s = helper_fake();
        press(&mut s);
        run(&mut s, 4);
        press(&mut s);
        run(&mut s, 1);
        assert_eq!(phase(&state(&s)), "finishing");
        s.shell.local.insert(STOP.into(), json!({"n": 1, "send": true}));
        run(&mut s, 1);
        events(&mut s, json!([{"id": "voice-a-1", "type": "done", "text": "hello"}]));
        run(&mut s, 1);
        assert_eq!((phase(&state(&s)), state(&s)["send"].clone()), ("idle", json!(true)));
    }

    /// A window that closes during a Whisper dictation frees the microphone.
    #[test]
    fn a_closed_window_ends_the_dictation() {
        let _one = one();
        // SAFETY: as above (the silent capture of a parity run).
        unsafe { std::env::set_var("MARIONETTE_FIXTURES", "{}") };
        let mut s = Fake::default();
        s.replies.insert(WHISPER_STATUS.into(), Ok(json!({"whisper": {"available": true}})));
        press(&mut s);
        run(&mut s, 3);
        assert!(session().is_some(), "{:?}", state(&s));
        window_closed(&mut s);
        assert!(session().is_none());
        run(&mut s, 1);
        assert_eq!(phase(&state(&s)), "idle");
    }

    /// A stop while the helper still downloads the speech model gives an error, and the download goes on.
    #[test]
    fn a_stop_before_the_speech_model_is_ready_says_so() {
        let _one = one();
        // SAFETY: as above (the silent capture of a parity run).
        unsafe { std::env::set_var("MARIONETTE_FIXTURES", "{}") };
        let mut s = helper_fake();
        press(&mut s);
        run(&mut s, 4);
        press(&mut s);
        run(&mut s, 1);
        session().as_mut().unwrap().helper.as_mut().unwrap().stop_at = Instant::now().checked_sub(STOP_TIMEOUT);
        run(&mut s, 1);
        assert_eq!(phase(&state(&s)), "error", "{:?}", state(&s));
        assert!(!s.posts.iter().any(|(p, _)| p == CANCEL));
        assert!(session().is_none());
    }

    /// A switch of the chat ends the dictation: the helper is cancelled, no text goes to the new
    /// chat, and a press in the new chat starts again.
    #[test]
    fn a_chat_switch_ends_the_dictation() {
        let _one = one();
        // SAFETY: as above (the silent capture of a parity run).
        unsafe { std::env::set_var("MARIONETTE_FIXTURES", "{}") };
        let mut s = helper_fake();
        s.shell.active = Some("a".into());
        press(&mut s);
        run(&mut s, 4);
        assert_eq!(phase(&state(&s)), "listening");
        s.shell.active = Some("b".into());
        events(&mut s, json!([{"id": "voice-a-1", "type": "partial", "text": "for chat a"}]));
        run(&mut s, 2);
        let v = state(&s);
        assert_eq!(phase(&v), "idle", "{v:?}");
        assert_eq!(count(&v, "n"), 0, "{v:?}");
        assert!(session().is_none());
        assert_eq!(s.posts.last().map(|(p, _)| p.as_str()), Some(CANCEL));
        press(&mut s);
        run(&mut s, 4);
        assert_eq!((phase(&state(&s)), state(&s)["session"].clone()), ("listening", json!("b")));
        close_session();

        // The switch comes while `voice.start` is on its way: its helper is cancelled too.
        let mut s = helper_fake();
        s.shell.active = Some("a".into());
        press(&mut s);
        run(&mut s, 3);
        assert_eq!(state(&s)["step"], Step::Start.name());
        s.shell.active = Some("b".into());
        run(&mut s, 2);
        assert_eq!(phase(&state(&s)), "idle");
        assert_eq!(s.posts.last().map(|(p, b)| (p.as_str(), b["args"][0].clone())), Some((CANCEL, json!("voice-a-1"))));
    }

    /// The usage poll runs while a turn runs, also with the panel closed.
    #[test]
    fn the_context_ring_follows_a_running_turn() {
        let mut shell = marionette_ui::Shell::default();
        shell.sessions = vec![marionette_ui::shell::SessionInfo { id: "a".into(), ..Default::default() }];
        assert!(!usage_wanted(&shell));
        shell.active = Some("a".into());
        assert!(!usage_wanted(&shell));
        shell.sessions[0].busy = true;
        assert!(usage_wanted(&shell));
        shell.sessions[0].busy = false;
        shell.local.insert(CONTEXT_DETAILS.into(), json!(true));
        assert!(usage_wanted(&shell));
        shell.active = None;
        assert!(!usage_wanted(&shell));
    }

    /// A second try waits for its own whisper status: the error of the first try does not end it.
    #[test]
    fn a_whisper_retry_does_not_take_the_old_error() {
        let _one = one();
        let mut s = Fake::default();
        s.shell.store_get(WHISPER_STATUS.into(), Err("offline".into()));
        let now = json!({"phase": "starting", "step": "whisper", "whisper_seq": 1});
        set(&mut s, now.clone());
        assert!(!starting(&mut s, &now));
        assert_eq!(phase(&state(&s)), "starting");
        s.shell.store_get(WHISPER_STATUS.into(), Ok(json!({"whisper": {"available": false, "reason": "No model."}})));
        assert!(starting(&mut s, &now));
        assert_eq!(state(&s)["message"], "No model.");
    }

    /// The bridge reply "not available" is taken once (and opens System Settings outside a
    /// parity run).
    #[test]
    fn open_settings_reply_is_taken_once() {
        // SAFETY: as above; this test must never open System Settings.
        unsafe { std::env::set_var("MARIONETTE_FIXTURES", "{}") };
        let mut s = Fake::default();
        s.act(Action::Post { path: OPEN_SETTINGS.into(), body: json!({"args": []}) });
        assert!(s.shell.posted(OPEN_SETTINGS).is_some());
        sync(&mut s, &mut Tx::default());
        assert!(s.shell.posted(OPEN_SETTINGS).is_none());
    }

    #[test]
    fn error_text_keeps_the_reply_error() {
        assert_eq!(error_text("/api/voice/transcribe: HTTP 413: Dictation is limited to 180 seconds."), "Dictation is limited to 180 seconds.");
        assert_eq!(error_text(""), "Dictation failed.");
    }
}
