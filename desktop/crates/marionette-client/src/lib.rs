//! Blocking HTTP and SSE client for the Marionette Python backend.
//!
//! The backend listens on loopback and checks `X-Harness-Token` on each request. Calls here
//! block: the desktop app runs them on worker threads and sends results to the UI thread.

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use serde_json::Value;

mod desktop_bridge;
pub mod safe_storage;
pub mod seal;
pub mod vault;
pub mod endpoint_fence;
mod git_bridge;
pub use desktop_bridge::{CALLS as DESKTOP_CALLS, DESKTOP_BRIDGE};
pub use git_bridge::{GIT_BRIDGE, set_git_tools};

/// The home folder. On Windows it is the profile folder, as in Electron and Python: another
/// program can set `HOME` there.
pub fn home() -> Option<PathBuf> {
    let names = if cfg!(windows) { ["USERPROFILE", "HOME"] } else { ["HOME", "USERPROFILE"] };
    names.iter().find_map(std::env::var_os).map(PathBuf::from)
}

/// Where the backend is and how to authenticate to it.
#[derive(Clone, Debug)]
pub struct Backend {
    pub base: String,
    pub token: String,
    /// Canned replies for parity runs (`MARIONETTE_FIXTURES`, see [`fixture`]).
    pub fixtures: Option<Arc<Value>>,
    /// Fixtures only (`MARIONETTE_FIXTURES_ONLY=1`): a request with no fixture never reaches the
    /// backend. It gets HTTP 599 `{"error": "no fixture"}`, and its method and path go on one line
    /// of the file `MARIONETTE_FIXTURES_MISSING` names, so the parity run can fail with the path.
    pub fixtures_only: Option<Arc<FixturesOnly>>,
}

/// The fixtures-only rule of a parity run (the Settings area).
#[derive(Debug, Default)]
pub struct FixturesOnly {
    /// The file that gets one line `METHOD path` for each request with no fixture.
    pub missing: Option<PathBuf>,
}

impl FixturesOnly {
    fn from_env() -> Option<Arc<Self>> {
        let on = std::env::var("MARIONETTE_FIXTURES_ONLY").is_ok_and(|v| v == "1");
        on.then(|| Arc::new(Self { missing: std::env::var_os("MARIONETTE_FIXTURES_MISSING").map(PathBuf::from) }))
    }

    /// Records a request with no fixture and gives its error reply.
    fn refuse(&self, method: &str, path: &str) -> String {
        eprintln!("marionette: no fixture: {method} {path}");
        if let Some(file) = &self.missing
            && let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(file)
        {
            use std::io::Write;
            let _ = writeln!(f, "{method} {path}");
        }
        format!("{path}: HTTP {NO_FIXTURE_STATUS}: no fixture")
    }
}

/// The HTTP status of a request with no fixture in a fixtures-only run.
pub const NO_FIXTURE_STATUS: u16 = 599;

impl Backend {
    pub fn new(base: impl Into<String>, token: impl Into<String>) -> Self {
        Self { base: base.into().trim_end_matches('/').to_owned(), token: token.into(), fixtures: fixtures_from_env(), fixtures_only: FixturesOnly::from_env() }
    }

    /// The error of a request with no fixture in a fixtures-only run, else none.
    fn refused(&self, method: &str, path: &str) -> Option<String> {
        self.fixtures_only.as_deref().map(|f| f.refuse(method, path))
    }

    /// Finds the backend: `MARIONETTE_URL` + `MARIONETTE_TOKEN` when set, else the marker
    /// that the backend writes ([`seal::state_dir`]:
    /// `backend.json` and `token`).
    pub fn discover() -> Result<Self, String> {
        if let (Ok(url), Ok(token)) = (std::env::var("MARIONETTE_URL"), std::env::var("MARIONETTE_TOKEN")) {
            return Ok(Self::new(url, token));
        }
        let dir = seal::state_dir();
        let marker = std::fs::read_to_string(dir.join("backend.json"))
            .map_err(|e| format!("no running Marionette backend ({}): {e}", dir.join("backend.json").display()))?;
        let marker: Value = serde_json::from_str(&marker).map_err(|e| format!("bad backend.json: {e}"))?;
        let port = marker["port"].as_u64().filter(|p| (1..=65535).contains(p)).ok_or("backend.json has no port")?;
        let token = std::fs::read_to_string(dir.join("token")).map_err(|e| format!("no backend token: {e}"))?;
        Ok(Self::new(format!("http://127.0.0.1:{port}"), token.trim()))
    }

    /// True when the backend answers an authenticated `GET /api/config` within `timeout`: a
    /// live backend that holds this token, not only a marker file.
    pub fn answers(&self, timeout: Duration) -> bool {
        if self.fixtures.is_some() || self.fixtures_only.is_some() {
            return true;
        }
        Self::agent(Some(timeout))
            .get(format!("{}/api/config", self.base))
            .header("X-Harness-Token", &self.token)
            .call()
            .is_ok_and(|r| r.status().is_success())
    }

    /// No agent takes the proxy of the environment: the backend is on loopback.
    fn agent(timeout: Option<Duration>) -> ureq::Agent {
        ureq::Agent::config_builder()
            .proxy(None)
            .timeout_global(timeout)
            .http_status_as_error(false)
            .build()
            .into()
    }

    /// The agent of a JSON read. React's `fetch` has no time limit, and the backend builds some
    /// replies slowly (one model catalog read takes about 16 s, and the reads queue). So a read
    /// has only a limit to connect. Each read of the app runs on its own thread.
    fn read_agent() -> ureq::Agent {
        ureq::Agent::config_builder()
            .proxy(None)
            .timeout_connect(Some(Duration::from_secs(10)))
            .http_status_as_error(false)
            .build()
            .into()
    }

    /// The agent of a JSON write: the deadline of the desktop app (`JSON_TIMEOUT_MS`). A compaction
    /// or a clone takes longer than the usual request.
    fn write_agent() -> ureq::Agent {
        ureq::Agent::config_builder()
            .proxy(None)
            .timeout_connect(Some(Duration::from_secs(10)))
            .timeout_global(Some(Duration::from_secs(120)))
            .http_status_as_error(false)
            .build()
            .into()
    }

    /// `GET path` (with its query) and parse the JSON reply.
    pub fn get(&self, path: &str) -> Result<Value, String> {
        if let Some(v) = self.fixtures.as_deref().and_then(|f| fixture(f, "GET", path)) {
            return fixture_reply(path, v);
        }
        if let Some(e) = self.refused("GET", path) {
            return Err(e);
        }
        let mut tries = 0;
        let mut res = loop {
            let mut req = Self::read_agent().get(format!("{}{path}", self.base)).header("X-Harness-Token", &self.token);
            for (k, v) in endpoint_fence::headers(&self.base, path) {
                req = req.header(k, v);
            }
            match req.call() {
                Ok(res) => break res,
                // `backendRequest`: a read that meets a backend which starts again tries once more.
                // A write does not: it can have an effect already.
                Err(e) if tries < READ_RETRIES && gap(&e) => {
                    tries += 1;
                    std::thread::sleep(READ_RETRY_DELAY * tries);
                }
                Err(e) => return Err(format!("GET {path}: {e}")),
            }
        };
        let v = read_json(path, res.status().as_u16(), body_text(&mut res))?;
        endpoint_fence::learn(&self.base, path, &v);
        Ok(v)
    }

    /// `GET path` and keep the raw reply: the bytes and the `Content-Type` (an image for the
    /// editor's image view, `GET /api/file/raw`). A fixture `{"__base64": .., "__type": ..}`
    /// gives those bytes (see [`fixture_bytes`]).
    pub fn get_bytes(&self, path: &str) -> Result<Bytes, String> {
        if let Some(v) = self.fixtures.as_deref().and_then(|f| fixture(f, "GET", path)) {
            return fixture_bytes(path, &v);
        }
        if let Some(e) = self.refused("GET", path) {
            return Err(e);
        }
        let res = Self::agent(Some(Duration::from_secs(20)))
            .get(format!("{}{path}", self.base))
            .header("X-Harness-Token", &self.token)
            .call()
            .map_err(|e| format!("GET {path}: {e}"))?;
        let status = res.status().as_u16();
        let kind = res.headers().get("content-type").and_then(|v| v.to_str().ok()).unwrap_or("").to_owned();
        let data = res.into_body().with_config().limit(64 << 20).read_to_vec().map_err(|e| format!("{path}: {e}"))?;
        if status >= 400 {
            let body = String::from_utf8_lossy(&data);
            let msg = serde_json::from_str::<Value>(&body)
                .ok()
                .and_then(|v| v["error"].as_str().map(str::to_owned))
                .unwrap_or_else(|| body.chars().take(200).collect());
            return Err(format!("{path}: HTTP {status}: {msg}"));
        }
        Ok(Bytes { data: Arc::new(data), kind })
    }

    /// `POST path` with a JSON body and parse the JSON reply. A `GIT_BRIDGE` path runs git here.
    pub fn post(&self, path: &str, body: &Value) -> Result<Value, String> {
        if let Some(v) = self.fixtures.as_deref().and_then(|f| fixture(f, "POST", path)) {
            return fixture_reply(path, v);
        }
        if let Some(e) = self.refused("POST", path) {
            return Err(e);
        }
        if let Some(op) = path.strip_prefix(GIT_BRIDGE) {
            return Ok(git_bridge::call(self, op, body));
        }
        if let Some(op) = path.strip_prefix(DESKTOP_BRIDGE) {
            return Ok(desktop_bridge::call(op, body, |key| self.post("/api/seal/unlock", key)));
        }
        let mut req = Self::write_agent()
            .post(format!("{}{path}", self.base))
            .header("X-Harness-Token", &self.token)
            .header("Content-Type", "application/json");
        for (k, v) in endpoint_fence::headers(&self.base, path) {
            req = req.header(k, v);
        }
        let mut res = req.send(body.to_string()).map_err(|e| format!("POST {path}: {e}"))?;
        read_json(path, res.status().as_u16(), body_text(&mut res))
    }

    /// `POST /api/upload` (`uploadFile`): sends one file as multipart form data. The reply names
    /// the path the backend saved it at (`{"saved": [{"path", "name"}]}`).
    pub fn upload(&self, name: &str, mime: &str, bytes: &[u8]) -> Result<Value, String> {
        const PATH: &str = "/api/upload";
        if let Some(v) = self.fixtures.as_deref().and_then(|f| fixture(f, "POST", PATH)) {
            return fixture_reply(PATH, v);
        }
        if let Some(e) = self.refused("POST", PATH) {
            return Err(e);
        }
        let mut seed = [0u8; 12];
        getrandom::fill(&mut seed).map_err(|e| format!("{PATH}: {e}"))?;
        let boundary = format!("marionette-{}", seed.iter().map(|b| format!("{b:02x}")).collect::<String>());
        let name = name.replace(['"', '\r', '\n'], "_");
        let mut body = format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\nContent-Type: {mime}\r\n\r\n"
        )
        .into_bytes();
        body.extend_from_slice(bytes);
        body.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());
        let mut req = Self::agent(Some(Duration::from_secs(60)))
            .post(format!("{}{PATH}", self.base))
            .header("X-Harness-Token", &self.token)
            .header("Content-Type", &format!("multipart/form-data; boundary={boundary}"));
        for (k, v) in endpoint_fence::headers(&self.base, PATH) {
            req = req.header(k, v);
        }
        let mut res = req.send(&body[..]).map_err(|e| format!("POST {PATH}: {e}"))?;
        read_json(PATH, res.status().as_u16(), body_text(&mut res))
    }

    /// Opens an SSE stream at `path` and calls `on_frame` with each parsed `data:` frame until
    /// the stream ends, a `done` frame arrives, or `on_frame` returns false.
    pub fn stream(&self, path: &str, mut on_frame: impl FnMut(Value) -> bool) -> Result<(), String> {
        if let Some(v) = self.fixtures.as_deref().and_then(|f| fixture(f, "GET", path)) {
            for frame in fixture_frames(path, v)? {
                let done = frame["kind"] == "done";
                if !on_frame(frame) || done {
                    break;
                }
            }
            return Ok(());
        }
        if let Some(e) = self.refused("GET", path) {
            return Err(e);
        }
        let mut res = Self::agent(None)
            .get(format!("{}{path}", self.base))
            .header("X-Harness-Token", &self.token)
            .header("Accept", "text/event-stream")
            .call()
            .map_err(|e| format!("stream {path}: {e}"))?;
        let status = res.status().as_u16();
        if status != 200 {
            let path = format!("stream {path}");
            return Err(read_json(&path, status, body_text(&mut res)).err().unwrap_or_else(|| format!("{path}: HTTP {status}: no stream")));
        }
        let reader = BufReader::new(res.into_body().into_reader());
        for line in reader.lines() {
            let line = line.map_err(|e| format!("stream {path}: {e}"))?;
            let Some(data) = line.strip_prefix("data:") else { continue };
            let Ok(frame) = serde_json::from_str::<Value>(data.trim()) else { continue };
            let done = frame["kind"] == "done";
            if !on_frame(frame) || done {
                break;
            }
        }
        Ok(())
    }

    pub fn sessions(&self) -> Result<Vec<Value>, String> {
        match self.get("/api/sessions")? {
            Value::Array(rows) => Ok(rows),
            other => Err(format!("/api/sessions: expected a list, got {}", short(&other))),
        }
    }

    /// The display rows of session `id`. The backend reads `session` (React `api.transcript`).
    /// With another name it gives the transcript of the active session.
    pub fn transcript(&self, id: &str) -> Result<Vec<Value>, String> {
        let v = self.get(&transcript_path(id))?;
        Ok(match v["display"].as_array() {
            Some(rows) if !rows.is_empty() => rows.clone(),
            _ => history_rows(v["history"].as_array().map_or(&[], Vec::as_slice)),
        })
    }

    /// `{"ok": false}` is an error: the backend did not switch.
    pub fn switch(&self, id: &str) -> Result<Value, String> {
        let v = self.post("/api/sessions/switch", &serde_json::json!({ "id": id }))?;
        if v["ok"] == false {
            return Err(format!("/api/sessions/switch: {}", v["error"].as_str().unwrap_or("the session did not open")));
        }
        Ok(v)
    }

    pub fn create(&self) -> Result<Value, String> {
        self.post("/api/sessions/create", &serde_json::json!({}))
    }

    /// Sends `message` to session `id` and streams the turn's frames to `on_frame`.
    pub fn chat(&self, id: &str, message: &str, on_frame: impl FnMut(Value) -> bool) -> Result<(), String> {
        self.chat_with(id, message, &[], on_frame)
    }

    /// `chat` with more query fields (`inputQuery` in `api.ts`): `original_text`, and the
    /// `input_id` and `handoff_token` of a queued prompt that this client takes from the queue.
    pub fn chat_with(&self, id: &str, message: &str, extra: &[(&str, &str)], on_frame: impl FnMut(Value) -> bool) -> Result<(), String> {
        self.turn(id, TurnMode::Chat, message, extra, on_frame)
    }

    /// Runs a turn of session `id` in `mode` (`api.chat`, `api.auto`, `api.resume`).
    pub fn turn(&self, id: &str, mode: TurnMode, message: &str, extra: &[(&str, &str)], on_frame: impl FnMut(Value) -> bool) -> Result<(), String> {
        let path = turn_path(id, mode, &TurnText::Inline(message), extra);
        if path.len() <= CHAT_STASH_THRESHOLD || mode == TurnMode::Resume {
            return self.stream(&path, on_frame);
        }
        // A long input goes to the backend with a post first (`api.chat`): the request line of a
        // GET has a limit.
        let stash = self.post("/api/chat/stash", &chat_stash(id, message, extra))?;
        let mid = stash["id"].as_str().filter(|m| !m.is_empty()).ok_or("/api/chat/stash: no id")?;
        self.stream(&turn_path(id, mode, &TurnText::Stashed(mid), extra), on_frame)
    }

    /// Asks the backend to stop the open turn of session `id`.
    pub fn stop(&self, id: &str) -> Result<Value, String> {
        self.post("/api/session/interrupt", &serde_json::json!({ "session_id": id }))
    }
}

/// On Windows, a console program that a window app starts opens a console window of its own. This
/// flag hides it (Electron `windowsHide`). Its children share the hidden console.
pub fn no_window(cmd: &mut std::process::Command) -> &mut std::process::Command {
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(cmd, 0x0800_0000);
    cmd
}

/// How a turn runs.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum TurnMode {
    #[default]
    Chat,
    /// A read-only turn that gives a plan.
    Plan,
    /// Autopilot: the text is the objective, and the pilot goes on by itself.
    Auto,
    /// The pilot goes on with the result of a background job. The turn has no user message.
    Resume,
}

enum TurnText<'a> {
    Inline(&'a str),
    Stashed(&'a str),
}

/// The path of the stream of a turn.
fn turn_path(id: &str, mode: TurnMode, text: &TurnText, extra: &[(&str, &str)]) -> String {
    let session = encode(id);
    if mode == TurnMode::Resume {
        return format!("/api/chat?resume=true&session_id={session}");
    }
    let (route, field) = if mode == TurnMode::Auto { ("/api/auto", "objective") } else { ("/api/chat", "message") };
    let mut path = match text {
        TurnText::Inline(t) => format!("{route}?{field}={}&session_id={session}", encode(t)),
        TurnText::Stashed(mid) => format!("{route}?mid={}&session_id={session}", encode(mid)),
    };
    if mode == TurnMode::Plan {
        path.push_str("&plan=true");
    }
    for (k, v) in extra {
        // The stash holds these.
        if matches!(text, TurnText::Inline(_)) || !matches!(*k, "images" | "documents" | "original_text") {
            path.push_str(&format!("&{k}={}", encode(v)));
        }
    }
    path
}

/// The tries of `backendRequest` after the first one, and the wait before each (times the try).
const READ_RETRIES: u32 = 5;
const READ_RETRY_DELAY: Duration = Duration::from_millis(200);

/// `_isTransientBackendConnError`: the backend was not there, or it went away.
fn gap(e: &ureq::Error) -> bool {
    use std::io::ErrorKind::{BrokenPipe, ConnectionAborted, ConnectionRefused, ConnectionReset, UnexpectedEof};
    matches!(e, ureq::Error::ConnectionFailed) || matches!(e, ureq::Error::Io(e) if matches!(e.kind(), BrokenPipe | ConnectionAborted | ConnectionRefused | ConnectionReset | UnexpectedEof))
}

/// `MAX_JSON_BYTES`: a long transcript comes in one reply.
fn body_text(res: &mut ureq::http::Response<ureq::Body>) -> Result<String, ureq::Error> {
    res.body_mut().with_config().limit(64 << 20).read_to_string()
}

/// `CHAT_STASH_THRESHOLD` (`api.ts`).
const CHAT_STASH_THRESHOLD: usize = 4000;

/// The body of `POST /api/chat/stash`: the images as a list, the documents as JSON.
fn chat_stash(id: &str, message: &str, extra: &[(&str, &str)]) -> Value {
    let mut body = serde_json::json!({"message": message, "images": [], "session_id": id});
    for (k, v) in extra {
        body[*k] = match *k {
            "images" => v.split('|').filter(|p| !p.is_empty()).collect::<Vec<_>>().into(),
            "documents" => serde_json::from_str(v).unwrap_or(Value::Null),
            _ => Value::from(*v),
        };
    }
    body
}

fn read_json(path: &str, status: u16, body: Result<String, ureq::Error>) -> Result<Value, String> {
    let body = body.map_err(|e| format!("{path}: {e}"))?;
    let v: Value = serde_json::from_str(&body)
        .map_err(|e| format!("{path}: HTTP {status}: not JSON ({e}): {}", body.chars().take(200).collect::<String>()))?;
    if status >= 400 {
        let mut msg = v["error"].as_str().map(str::to_owned).unwrap_or_else(|| short(&v));
        // The dashboard route puts a code in `error` and the reason in `detail`.
        if let Some(detail) = v["detail"].as_str().filter(|d| !d.is_empty() && path.starts_with("/api/dashboard")) {
            msg = detail.to_owned();
        }
        let text = format!("{path}: HTTP {status}: {msg}");
        keep_error_body(&text, v);
        return Err(text);
    }
    Ok(v)
}

/// The JSON bodies of the last failed replies, by error text. The error itself stays text, and a
/// caller that needs a field of the body (React `ApiError.body`) reads it here.
static ERROR_BODIES: std::sync::Mutex<Vec<(String, Value)>> = std::sync::Mutex::new(Vec::new());
const ERROR_BODIES_KEPT: usize = 64;

fn keep_error_body(text: &str, body: Value) {
    let mut kept = ERROR_BODIES.lock().unwrap_or_else(|e| e.into_inner());
    kept.retain(|(t, _)| t != text);
    if kept.len() >= ERROR_BODIES_KEPT {
        kept.remove(0);
    }
    kept.push((text.to_owned(), body));
}

/// The JSON body of the failed reply whose error text is `err`, while it is kept.
pub fn error_body(err: &str) -> Option<Value> {
    let kept = ERROR_BODIES.lock().unwrap_or_else(|e| e.into_inner());
    kept.iter().rev().find(|(t, _)| t == err).map(|(_, b)| b.clone())
}

/// The `code` of that body (`lease_exhausted`, `sealed_locked`, `session_changed`, ...), or "".
pub fn error_code(err: &str) -> String {
    error_body(err).and_then(|b| b["code"].as_str().map(str::to_owned)).unwrap_or_default()
}

/// The words of the backend in an error text: the part after `HTTP <status>: `, else all of it.
pub fn error_words(err: &str) -> &str {
    let words = err.split_once("HTTP ").and_then(|(_, r)| r.split_once(": ")).filter(|(status, _)| status.parse::<u16>().is_ok());
    words.map_or(err, |(_, m)| m).trim()
}

fn short(v: &Value) -> String {
    v.to_string().chars().take(200).collect()
}

/// Percent-encodes a query value (RFC 3986 unreserved characters stay).
pub fn encode(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// The rows of a chat that has only the model's history (React `transcriptResponseToItems` without
/// `display`): the messages of the user and the answers, not the texts that the backend adds.
fn history_rows(history: &[Value]) -> Vec<Value> {
    history
        .iter()
        .filter_map(|m| {
            let role = m["role"].as_str()?;
            let mut text = match &m["content"] {
                Value::Array(parts) => parts.iter().filter_map(|p| p.as_str().or(p["text"].as_str())).collect::<Vec<_>>().join("\n"),
                other => other.as_str()?.to_owned(),
            };
            match role {
                "assistant" => {}
                "user" if !text.starts_with('(') => {
                    if let Some(cut) = text.find("[context for this turn]") {
                        text.truncate(text[..cut].trim_end().len());
                    }
                    if text.trim_start().starts_with("CODEGRAPH HAS ALREADY BEEN QUERIED") {
                        return None;
                    }
                }
                _ => return None,
            }
            (!text.trim().is_empty()).then(|| serde_json::json!({"type": "message", "role": role, "text": text}))
        })
        .collect()
}

/// `GET /api/sessions/transcript?session=<id>`.
pub fn transcript_path(id: &str) -> String {
    format!("/api/sessions/transcript?session={}", encode(id))
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_long_input_goes_through_the_stash() {
        let body = super::chat_stash("s", "hi", &[("original_text", "lit"), ("images", "/a.png|/b.png"), ("documents", r#"[{"path":"/c"}]"#)]);
        assert_eq!(body, serde_json::json!({"message": "hi", "session_id": "s", "original_text": "lit", "images": ["/a.png", "/b.png"], "documents": [{"path": "/c"}]}));
    }

    /// `api.chat`, `api.auto` and `api.resume`: the route and the text field of each mode.
    #[test]
    fn each_mode_has_its_route() {
        use super::{TurnMode, TurnText, turn_path};
        let extra = [("images", "/a"), ("retry_key", "k")];
        let path = |mode, text| turn_path("s", mode, &text, &extra);
        assert_eq!(path(TurnMode::Chat, TurnText::Inline("a b")), "/api/chat?message=a%20b&session_id=s&images=%2Fa&retry_key=k");
        assert_eq!(path(TurnMode::Plan, TurnText::Inline("p")), "/api/chat?message=p&session_id=s&plan=true&images=%2Fa&retry_key=k");
        assert_eq!(path(TurnMode::Auto, TurnText::Inline("o")), "/api/auto?objective=o&session_id=s&images=%2Fa&retry_key=k");
        assert_eq!(path(TurnMode::Auto, TurnText::Stashed("m")), "/api/auto?mid=m&session_id=s&retry_key=k");
        assert_eq!(path(TurnMode::Resume, TurnText::Inline("")), "/api/chat?resume=true&session_id=s");
    }

    /// A server that answers each request with `body`, after it closed `drops` connections.
    fn server(drops: usize, body: String) -> super::Backend {
        use std::io::{Read, Write};
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", l.local_addr().unwrap());
        std::thread::spawn(move || {
            for (n, c) in l.incoming().enumerate() {
                let Ok(mut c) = c else { return };
                if n < drops {
                    continue;
                }
                // The whole request: a close with unread bytes resets the connection.
                let (mut got, mut buf) = (Vec::new(), [0u8; 8192]);
                loop {
                    let n = c.read(&mut buf).unwrap_or(0);
                    got.extend_from_slice(&buf[..n]);
                    let text = String::from_utf8_lossy(&got).to_lowercase();
                    let whole = text.split_once("\r\n\r\n").is_some_and(|(head, body)| {
                        let len = head.split_once("content-length: ").and_then(|(_, r)| r.lines().next()?.trim().parse().ok()).unwrap_or(0);
                        body.len() >= len
                    });
                    if n == 0 || whole {
                        break;
                    }
                }
                let _ = write!(c, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
            }
        });
        super::Backend::new(base, "t")
    }

    /// A long transcript is over the 10 MB limit of the HTTP library.
    #[test]
    fn a_reply_of_twelve_megabytes_reads() {
        let long = "x".repeat(12 << 20);
        let v = server(0, format!("{{\"a\":\"{long}\"}}")).get("/api/x").unwrap();
        assert_eq!(v["a"].as_str().map(str::len), Some(long.len()));
    }

    /// The backend starts again: a read tries once more, and a write does not.
    #[test]
    fn a_read_tries_again_and_a_write_does_not() {
        assert_eq!(server(2, "{\"a\":1}".into()).get("/api/x"), Ok(serde_json::json!({"a": 1})));
        assert!(server(1, "{\"a\":1}".into()).post("/api/x", &serde_json::json!({})).is_err());
    }

    /// Runs one loopback test again in a process whose environment names a proxy that is not there.
    #[test]
    fn a_proxy_in_the_environment_gets_no_request() {
        let mut cmd = std::process::Command::new(std::env::current_exe().unwrap());
        cmd.args(["--exact", "tests::a_switch_that_the_backend_refused_is_an_error"]);
        cmd.env_remove("NO_PROXY").env_remove("no_proxy");
        for name in ["ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY"] {
            cmd.env(name, "http://127.0.0.1:1");
        }
        let out = cmd.output().unwrap();
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stdout));
    }

    #[test]
    fn a_refused_stream_keeps_its_code() {
        use std::io::{Read, Write};
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", l.local_addr().unwrap());
        std::thread::spawn(move || {
            let (mut c, _) = l.accept().unwrap();
            let _ = c.read(&mut [0u8; 8192]);
            let body = r#"{"error": "held", "code": "input_held"}"#;
            let _ = write!(c, "HTTP/1.1 503 Service Unavailable\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
        });
        let err = super::Backend::new(base, "t").stream("/api/chat", |_| true).unwrap_err();
        assert_eq!((super::error_code(&err).as_str(), super::error_words(&err)), ("input_held", "held"));
    }

    #[test]
    fn a_reply_that_is_not_json_says_so() {
        let err = server(0, "<html>".into()).get("/api/x").unwrap_err();
        let words = super::error_words(&err);
        assert!(words.starts_with("not JSON (") && words.ends_with("): <html>"), "{err}");
    }

    #[test]
    fn a_switch_that_the_backend_refused_is_an_error() {
        assert_eq!(server(0, "{\"ok\":false,\"error\":\"no such session\"}".into()).switch("s"), Err("/api/sessions/switch: no such session".into()));
        assert!(server(0, "{\"ok\":true}".into()).switch("s").is_ok());
    }

    #[test]
    fn the_transcript_read_names_the_session() {
        assert_eq!(super::transcript_path("a b"), "/api/sessions/transcript?session=a%20b");
    }

    #[test]
    fn a_chat_with_only_a_history_shows_its_messages() {
        let history = serde_json::json!([
            {"role": "system", "content": "s"},
            {"role": "user", "content": "Hi é\n\n[context for this turn]\nfiles"},
            {"role": "assistant", "content": null, "tool_calls": []},
            {"role": "tool", "content": "out"},
            {"role": "user", "content": "(a note of the backend)"},
            {"role": "user", "content": "CODEGRAPH HAS ALREADY BEEN QUERIED x"},
            {"role": "user", "content": ["Hello", {"type": "text", "text": "Look"}, {"type": "image_url"}]},
            {"role": "assistant", "content": "Done."},
        ]);
        let said = |body: serde_json::Value| {
            let rows = server(0, body.to_string()).transcript("s").unwrap();
            rows.iter().map(|r| format!("{}: {}", r["role"].as_str().unwrap(), r["text"].as_str().unwrap())).collect::<Vec<_>>()
        };
        assert_eq!(said(serde_json::json!({"display": [], "history": history})), ["user: Hi é", "user: Hello\nLook", "assistant: Done."]);
        assert_eq!(said(serde_json::json!({"display": [{"type": "message", "role": "user", "text": "d"}], "history": history})), ["user: d"]);
        assert!(said(serde_json::json!({})).is_empty());
    }

    /// A read that takes longer than the old 20 s limit still answers, as a React `fetch` does.
    /// Slow (22 s): `cargo test -p marionette-client -- --ignored slow_read`.
    #[test]
    #[ignore]
    fn a_slow_read_answers() {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        std::thread::spawn(move || {
            let (mut c, _) = listener.accept().unwrap();
            let mut buf = [0u8; 4096];
            let _ = c.read(&mut buf);
            std::thread::sleep(std::time::Duration::from_secs(22));
            let body = r#"{"catalog": []}"#;
            let _ = write!(c, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
        });
        let started = std::time::Instant::now();
        let v = super::Backend::new(base, "t").get("/api/models/catalog?refresh=1").unwrap();
        assert!(started.elapsed() >= std::time::Duration::from_secs(22));
        assert_eq!(v["catalog"], serde_json::json!([]));
    }

    #[test]
    fn encode_keeps_unreserved_and_escapes_the_rest() {
        assert_eq!(super::encode("a b/c?d=é"), "a%20b%2Fc%3Fd%3D%C3%A9");
    }

    /// A one-reply HTTP server on loopback: it answers `body` and gives the request head.
    fn serve_once(body: &'static str) -> (String, std::thread::JoinHandle<String>) {
        use std::io::{Read, Write};
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", l.local_addr().unwrap());
        let t = std::thread::spawn(move || {
            let (mut c, _) = l.accept().unwrap();
            let mut head = Vec::new();
            let mut b = [0u8; 1];
            while !head.ends_with(b"\r\n\r\n") && c.read(&mut b).unwrap() == 1 {
                head.push(b[0]);
            }
            let _ = write!(c, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
            String::from_utf8_lossy(&head).to_lowercase()
        });
        (base, t)
    }

    #[test]
    fn device_requests_carry_the_endpoint_pin_on_the_wire() {
        let (base, t) = serve_once(r#"{"ok":true,"protocol_version":1,"endpoint_id":"e7","boot_id":"b7","capabilities":["endpoint_fence_v1"]}"#);
        let backend = super::Backend { base: base.clone(), token: "t".into(), fixtures: None, fixtures_only: None };
        backend.get("/api/endpoint").unwrap();
        let head = t.join().unwrap();
        assert!(head.contains("x-harness-protocol: 1") && !head.contains("x-harness-boot"), "{head}");
        let (base2, t) = serve_once(r#"{"ok":true,"devices":[]}"#);
        // The same backend URL keeps its pin: point the server at it.
        let backend = super::Backend { base: base2.clone(), ..backend };
        super::endpoint_fence::learn(&base2, "/api/endpoint", &serde_json::json!({"protocol_version":1,"endpoint_id":"e7","boot_id":"b7","capabilities":["endpoint_fence_v1"]}));
        backend.get("/api/devices").unwrap();
        let head = t.join().unwrap();
        assert!(head.contains("x-harness-endpoint: e7") && head.contains("x-harness-boot: b7"), "{head}");
        let (base3, t) = serve_once(r#"{"ok":true}"#);
        super::Backend { base: base3, ..backend }.get("/api/sessions").unwrap();
        assert!(!t.join().unwrap().contains("x-harness-protocol"));
    }
}

/// The fixture file of a parity run: `MARIONETTE_FIXTURES` names a JSON object.
fn fixtures_from_env() -> Option<Arc<Value>> {
    let path = std::env::var_os("MARIONETTE_FIXTURES")?;
    let text = std::fs::read_to_string(&path).map_err(|e| eprintln!("marionette: fixtures {}: {e}", PathBuf::from(&path).display())).ok()?;
    serde_json::from_str(&text).map_err(|e| eprintln!("marionette: fixtures: {e}")).ok().map(Arc::new)
}

/// The error of a pending fixture reply (`{"__pending": true}`): the request never gets an
/// answer. The app stores nothing for it (`Shell::store_get`), so the page stays in its loading or
/// saving state.
pub const PENDING: &str = "__pending";

fn is_pending(v: &Value) -> bool {
    v.get("__pending").and_then(Value::as_bool) == Some(true)
}

/// A canned reply: an object with `"__status": N` (N >= 400) is that HTTP error, with the
/// rest of the object as the body, as `read_json` reports a real one. `{"__pending": true}` is
/// the error [`PENDING`].
fn fixture_reply(path: &str, mut v: Value) -> Result<Value, String> {
    if is_pending(&v) {
        return Err(PENDING.into());
    }
    let status = v.get("__status").and_then(Value::as_u64).unwrap_or(200);
    if let Some(o) = v.as_object_mut() {
        o.remove("__status");
    }
    read_json(path, status as u16, Ok(v.to_string()))
}

/// A raw reply: the bytes and the `Content-Type`.
#[derive(Clone, Debug, PartialEq)]
pub struct Bytes {
    pub data: Arc<Vec<u8>>,
    pub kind: String,
}

/// A canned raw reply. `{"__base64": "<data>", "__type": "image/png"}` is those bytes with that
/// content type. Another reply is its JSON text, or
/// an HTTP error for `{"__status": N}`.
pub fn fixture_bytes(path: &str, v: &Value) -> Result<Bytes, String> {
    if is_pending(v) {
        return Err(PENDING.into());
    }
    if let Some(b64) = v.get("__base64").and_then(Value::as_str) {
        let status = v.get("__status").and_then(Value::as_u64).unwrap_or(200);
        if status >= 400 {
            return Err(format!("{path}: HTTP {status}"));
        }
        let data = decode_base64(b64).ok_or_else(|| format!("{path}: bad __base64 fixture"))?;
        let kind = v.get("__type").and_then(Value::as_str).unwrap_or("application/octet-stream").to_owned();
        return Ok(Bytes { data: Arc::new(data), kind });
    }
    let json = fixture_reply(path, v.clone())?;
    Ok(Bytes { data: Arc::new(json.to_string().into_bytes()), kind: "application/json".into() })
}

/// Decodes base64 (standard or URL alphabet, with or without `=` padding; whitespace is skipped).
pub fn decode_base64(s: &str) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(s.len() * 3 / 4);
    let (mut acc, mut bits) = (0u32, 0u32);
    for c in s.bytes() {
        let v = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' | b'-' => 62,
            b'/' | b'_' => 63,
            b'=' => break,
            b' ' | b'\n' | b'\r' | b'\t' => continue,
            _ => return None,
        } as u32;
        acc = (acc << 6) | v;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
            acc &= (1 << bits) - 1;
        }
    }
    Some(out)
}

/// The canned reply for `method path`, if the fixture object has one. Keys are `"GET /api/x"`,
/// `"POST /api/x"` or a bare path (a `GET`). A key with a query matches that path and query
/// only. A key without a query matches the path with any query.
/// The frames of a stream fixture `{"__sse": [frame, ...]}` (each frame is the JSON of one
/// `data:` line). Another fixture is a reply as [`fixture_reply`] gives it: an error, or a
/// stream with no frames.
pub fn fixture_frames(path: &str, v: Value) -> Result<Vec<Value>, String> {
    if let Some(frames) = v.get("__sse").and_then(Value::as_array) {
        return Ok(frames.clone());
    }
    fixture_reply(path, v).map(|_| Vec::new())
}

pub fn fixture(fixtures: &Value, method: &str, path: &str) -> Option<Value> {
    let map = fixtures.as_object()?;
    let bare = path.split('?').next().unwrap_or(path);
    let find = |p: &str| map.get(&format!("{method} {p}")).or_else(|| (method == "GET").then(|| map.get(p)).flatten());
    find(path).or_else(|| find(bare)).cloned()
}

#[cfg(test)]
mod fixture_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn fixture_matches_query_then_bare_path() {
        let f = json!({"/api/jobs": [1], "/api/economics?scope=repo": {"a": 1}, "POST /api/worktrees/add": {"ok": true}});
        assert_eq!(fixture(&f, "GET", "/api/jobs?repo=x"), Some(json!([1])));
        assert_eq!(fixture(&f, "GET", "/api/economics?scope=repo"), Some(json!({"a": 1})));
        assert_eq!(fixture(&f, "GET", "/api/economics?scope=all"), None);
        assert_eq!(fixture(&f, "POST", "/api/worktrees/add"), Some(json!({"ok": true})));
        assert_eq!(fixture(&f, "POST", "/api/jobs"), None);
        let frames = fixture_frames("/api/chat", json!({"__sse": [{"kind": "compacting"}, {"kind": "done"}]}));
        assert_eq!(frames, Ok(vec![json!({"kind": "compacting"}), json!({"kind": "done"})]));
        assert_eq!(fixture_frames("/api/chat", json!({"__status": 500, "error": "x"})), Err("/api/chat: HTTP 500: x".into()));
        let coded = fixture_reply("/api/x", json!({"__status": 409, "error": "full", "code": "lease_exhausted"})).unwrap_err();
        assert_eq!((error_code(&coded).as_str(), error_words(&coded)), ("lease_exhausted", "full"));
        assert_eq!(error_code("/api/x: HTTP 500: other"), "");
        let err = fixture_reply("/api/x", json!({"__status": 409, "error": "busy"}));
        assert_eq!(err, Err("/api/x: HTTP 409: busy".into()));
    }

    /// A fixtures-only run: a fixture answers, a request with no fixture gets HTTP 599 and its
    /// path goes to the missing file, and no request reaches the base address (a closed port).
    #[test]
    fn fixtures_only_refuses_a_request_with_no_fixture() {
        let missing = std::env::temp_dir().join(format!("mn-missing-{}.txt", std::process::id()));
        let _ = std::fs::remove_file(&missing);
        let b = Backend {
            base: "http://127.0.0.1:9".into(),
            token: String::new(),
            fixtures: Some(Arc::new(json!({"/api/config": {"repo": "/Users/dev/work"}, "POST /bridge/desktop/updates.check": {"branch": "main"}}))),
            fixtures_only: Some(Arc::new(FixturesOnly { missing: Some(missing.clone()) })),
        };
        assert_eq!(b.get("/api/config").unwrap()["repo"], "/Users/dev/work");
        assert_eq!(b.post("/bridge/desktop/updates.check", &json!({})).unwrap()["branch"], "main");
        assert_eq!(b.get("/api/sessions"), Err("/api/sessions: HTTP 599: no fixture".into()));
        assert!(b.post("/api/settings", &json!({"x": 1})).unwrap_err().contains("HTTP 599"));
        assert!(b.post("/bridge/desktop/restart", &json!({})).unwrap_err().contains("HTTP 599"));
        assert!(b.get_bytes("/api/file/raw?path=a").unwrap_err().contains("HTTP 599"));
        assert!(b.stream("/api/terminal/stream?id=1", |_| true).unwrap_err().contains("HTTP 599"));
        let lines = std::fs::read_to_string(&missing).unwrap();
        assert_eq!(lines.lines().collect::<Vec<_>>(), ["GET /api/sessions", "POST /api/settings", "POST /bridge/desktop/restart", "GET /api/file/raw?path=a", "GET /api/terminal/stream?id=1"]);
        let _ = std::fs::remove_file(&missing);
    }

    #[test]
    fn desktop_bridge_without_electron_is_not_available() {
        let b = Backend { base: "http://127.0.0.1:9".into(), token: String::new(), fixtures: None, fixtures_only: None };
        let v = b.post("/bridge/desktop/updates.check", &json!({})).unwrap();
        assert_eq!(v["ok"], false);
        assert!(v["error"].as_str().unwrap().contains("not available"));
    }

    #[test]
    fn pending_fixture_is_the_pending_error() {
        assert_eq!(fixture_reply("/api/x", json!({"__pending": true})), Err(PENDING.into()));
        assert_eq!(fixture_bytes("/api/x", &json!({"__pending": true})), Err(PENDING.into()));
        assert!(fixture_reply("/api/x", json!({"__pending": false})).is_ok());
    }

    #[test]
    fn fixture_bytes_decodes_base64_with_its_type() {
        let b = fixture_bytes("/api/file/raw", &json!({"__base64": "iVBORw0K", "__type": "image/png"})).unwrap();
        assert_eq!(*b.data, vec![0x89, b'P', b'N', b'G', 13, 10]);
        assert_eq!(b.kind, "image/png");
        assert_eq!(decode_base64("aGk="), Some(b"hi".to_vec()));
        assert_eq!(decode_base64("aGVsbG8"), Some(b"hello".to_vec()));
        let json = fixture_bytes("/x", &json!({"ok": true})).unwrap();
        assert_eq!(json.kind, "application/json");
        assert!(fixture_bytes("/x", &json!({"__status": 500, "error": "no"})).is_err());
    }
}

#[cfg(test)]
mod upload_live {
    /// Live check of `Backend::upload` against a running backend:
    /// `MN_UPLOAD_BASE=http://127.0.0.1:PORT MN_UPLOAD_TOKEN=... cargo test -p marionette-client upload_live -- --ignored`.
    #[test]
    #[ignore]
    fn uploads_a_png() {
        let base = std::env::var("MN_UPLOAD_BASE").expect("MN_UPLOAD_BASE");
        let token = std::env::var("MN_UPLOAD_TOKEN").expect("MN_UPLOAD_TOKEN");
        let png: &[u8] = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x01\0\0\0\x01\x08\x06\0\0\0\x1f\x15\xc4\x89\0\0\0\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\0\x05\0\x01\xff\x89\x99=\x1d\0\0\0\0IEND\xaeB`\x82";
        let v = super::Backend::new(base, token).upload("pasted \"x\".png", "image/png", png).expect("upload");
        let path = v["saved"][0]["path"].as_str().expect("saved path");
        assert!(path.ends_with(".png"), "{v}");
        assert_eq!(std::fs::read(path).expect("saved file"), png);
        println!("saved {path} as {}", v["saved"][0]["name"]);
    }

    /// A turn with an uploaded image and an uploaded document: the stored user row names both
    /// (`attachments`). Also needs `MN_UPLOAD_SESSION` (a session with a working pilot).
    #[test]
    #[ignore]
    fn a_turn_keeps_its_attachments() {
        let base = std::env::var("MN_UPLOAD_BASE").expect("MN_UPLOAD_BASE");
        let token = std::env::var("MN_UPLOAD_TOKEN").expect("MN_UPLOAD_TOKEN");
        let sid = std::env::var("MN_UPLOAD_SESSION").expect("MN_UPLOAD_SESSION");
        let b = super::Backend::new(base, token);
        let png: &[u8] = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x01\0\0\0\x01\x08\x06\0\0\0\x1f\x15\xc4\x89\0\0\0\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\0\x05\0\x01\xff\x89\x99=\x1d\0\0\0\0IEND\xaeB`\x82";
        let img = b.upload("shot.png", "image/png", png).expect("image");
        let doc = b.upload("notes.md", "text/markdown", b"# Notes\nhello").expect("doc");
        let img_path = img["saved"][0]["path"].as_str().unwrap().to_owned();
        let docs = serde_json::json!([{"path": doc["saved"][0]["path"], "name": "notes.md"}]).to_string();
        let mut kinds = Vec::new();
        b.chat_with(&sid, "Look at these.", &[("images", &img_path), ("documents", &docs)], |f| {
            kinds.push(f["kind"].as_str().unwrap_or("").to_owned());
            true
        })
        .expect("chat");
        assert!(kinds.iter().any(|k| k == "done"), "{kinds:?}");
        let t = b.get(&super::transcript_path(&sid)).expect("transcript");
        let rows = t["display"].as_array().expect("display");
        let user = rows.iter().rev().find(|r| r["role"] == "user").expect("user row");
        println!("user row attachments: {}", user["attachments"]);
        let list = user["attachments"].as_array().expect("attachments");
        assert!(list.iter().any(|a| a["kind"] == "image" && a["ref"].as_str().is_some_and(|r| !r.is_empty())));
        assert!(list.iter().any(|a| a["kind"] == "document" && a["name"] == "notes.md"));
        let r = list.iter().find(|a| a["kind"] == "image").unwrap()["ref"].as_str().unwrap().to_owned();
        let bytes = b.get_bytes(&format!("/api/image?path={}", super::encode(&r))).expect("image read");
        assert_eq!(bytes.data.as_slice(), png, "the image reads back ({})", bytes.kind);
    }
}
