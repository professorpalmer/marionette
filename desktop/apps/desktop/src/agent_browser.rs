//! The agent browser bridge (Electron `browser-bridge.cjs` and `browser-controller.cjs`).
//!
//! The backend drives the Browser card through a local HTTP server. When the app connects to a
//! backend, it registers the server with `POST /api/browser/controller {port, token}` (Electron
//! `connectDesktopBrowser`). The backend then sends `POST /browser` with the bearer token and
//! `{session_id, action, arguments}` (`harness/desktop_browser.py`).
//!
//! A server thread checks each request and gives it to the UI thread ([`poll`]). The UI thread
//! runs one action at a time on the engine tab of the active card tab. Each step is a typed CDP
//! call, and its reply comes in a later poll. The reply texts are the texts of Electron.
//!
//! Differences from Electron:
//! - A snapshot is the accessibility tree of the engine (`browser_pane::tools::snapshot`), not a
//!   walk of the DOM. A ref names a backend DOM node. A field value shows when the engine check
//!   (`field_value::readable_field`) passes, else `<hidden>`. Electron prints no field value.
//!
//! The action `computer` does not go to the engine. [`poll`] gives it to the computer controller
//! (`computer.rs`) at once when the session is on screen, and a browser action of a session binds the computer control to that
//! session, as in Electron.

use std::collections::{BTreeMap, HashMap, VecDeque};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::mpsc::{self, Receiver, Sender};
use std::time::{Duration, Instant};

use marionette_client::Backend;
use marionette_ui::{Action, BoardOp, ShellHost};
use marionette_web::BrowserHost as Engine;
use marionette_web::tools::{field_value, keys, snapshot};
use rune::Waker;
use serde_json::{Value, json};

use crate::host::Host;

/// The actions of the backend (`ACTIONS` of `browser-bridge.cjs`).
pub const ACTIONS: [&str; 12] =
    ["tabs", "tab_activate", "navigate", "back", "snapshot", "get_text", "click", "type", "scroll", "screenshot", "input", "computer"];
/// A request that gets no reply in this time gets 408 (`timeoutMs`).
const TIMEOUT: Duration = Duration::from_secs(15);
const MAX_BODY: usize = 65_536;
const MAX_HEAD: usize = 16_384;
/// While a request waits, its thread wakes the UI thread at this interval, so a step that waits
/// for the page (a navigation) is checked again.
const TICK: Duration = Duration::from_millis(250);
/// The screenshots that stay on disk (`pruneScreenshots(8)`).
const KEEP_SHOTS: usize = 8;

const BUSY: &str = "Another browser action is in progress; wait for its result.";
const LOADING: &str = "Browser page is still loading; retry the observation shortly.";
const STALE_REF: &str = "Stale or invalid browser ref; take a new snapshot.";
const STALE_SNAPSHOT: &str = "Stale browser snapshot; take a new snapshot or screenshot.";
const CHANGED: &str = "Browser target changed or request expired; take a new snapshot.";
const TIMED_OUT: &str = "Browser request timed out; inspect the page before retrying an action.";

// The server thread.

/// One request of the backend, on its way to the UI thread.
pub struct Request {
    session: String,
    action: String,
    args: Value,
    deadline: Instant,
    reply: Sender<Result<Value, String>>,
}

impl Request {
    fn answer(&self, result: Result<Value, String>) {
        let _ = self.reply.send(result);
    }
}

/// The listening server: its port, its token, and the requests it takes.
pub struct Bridge {
    pub port: u16,
    pub token: String,
    rx: Receiver<Request>,
}

/// Starts the server on a free loopback port with a new token.
pub fn listen(waker: Waker) -> std::io::Result<Bridge> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    let port = listener.local_addr()?.port();
    let token = random_hex(32);
    let (tx, rx) = mpsc::channel();
    let key = token.clone();
    std::thread::Builder::new().name("marionette-browser-bridge".into()).spawn(move || {
        for conn in listener.incoming() {
            let Ok(stream) = conn else { continue };
            let (tx, key, waker) = (tx.clone(), key.clone(), waker.clone());
            let _ = std::thread::Builder::new()
                .name("marionette-browser-request".into())
                .spawn(move || serve(stream, port, &key, &tx, &waker));
        }
    })?;
    Ok(Bridge { port, token, rx })
}

fn serve(mut stream: TcpStream, port: u16, token: &str, tx: &Sender<Request>, waker: &Waker) {
    let start = Instant::now();
    let _ = stream.set_read_timeout(Some(TIMEOUT));
    let _ = stream.set_write_timeout(Some(TIMEOUT));
    let (status, body) = exchange(&mut stream, port, token, tx, waker, start);
    let text = body.to_string();
    let reason = match status {
        200 => "OK",
        403 => "Forbidden",
        408 => "Request Timeout",
        413 => "Payload Too Large",
        _ => "Bad Request",
    };
    let head = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nCache-Control: no-store\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        text.len()
    );
    let _ = stream.write_all(head.as_bytes()).and_then(|()| stream.write_all(text.as_bytes()));
    let _ = stream.flush();
    // A reply before the whole body is read (403, 413) must not reset the connection: end the
    // write side, then read what the client still sends (bounded).
    let _ = stream.shutdown(std::net::Shutdown::Write);
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let (mut sink, mut total) = ([0u8; 4096], 0);
    while total < (1 << 20) {
        match stream.read(&mut sink) {
            Ok(0) | Err(_) => break,
            Ok(n) => total += n,
        }
    }
}

fn fail(error: &str) -> Value {
    json!({ "ok": false, "error": error })
}

/// Reads one request, gives it to the UI thread and waits for the reply.
fn exchange(stream: &mut TcpStream, port: u16, token: &str, tx: &Sender<Request>, waker: &Waker, start: Instant) -> (u16, Value) {
    let Ok((head, mut body)) = read_head(stream) else { return (400, fail("invalid request")) };
    let length = match check_head(&head, port, token) {
        Ok(n) => n,
        Err((status, error)) => return (status, fail(error)),
    };
    if length > MAX_BODY {
        return (413, fail("request too large"));
    }
    if body.len() < length {
        let mut rest = vec![0; length - body.len()];
        if stream.read_exact(&mut rest).is_err() {
            return (400, fail("invalid request"));
        }
        body.extend(rest);
    }
    body.truncate(length);
    let (session, action, args) = match parse_payload(&body) {
        Ok(p) => p,
        Err(e) => return (400, fail(e)),
    };
    let (reply, wait) = mpsc::channel();
    let deadline = start + TIMEOUT;
    if tx.send(Request { session, action, args, deadline, reply }).is_err() {
        return (400, fail("browser request failed"));
    }
    loop {
        waker();
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            // One more wake, so the app ends the job now and not at the next request.
            waker();
            return (408, fail(TIMED_OUT));
        }
        match wait.recv_timeout(left.min(TICK)) {
            Ok(Ok(result)) => return (200, json!({ "ok": true, "result": result })),
            Ok(Err(e)) => return (400, fail(&e)),
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(mpsc::RecvTimeoutError::Disconnected) => return (400, fail("browser request failed")),
        }
    }
}

/// The head of the request (up to the empty line) and the body bytes read with it.
fn read_head(stream: &mut impl Read) -> Result<(String, Vec<u8>), ()> {
    let mut buf = Vec::new();
    let mut chunk = [0u8; 4096];
    loop {
        if let Some(end) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            let head = String::from_utf8(buf[..end].to_vec()).map_err(|_| ())?;
            return Ok((head, buf[end + 4..].to_vec()));
        }
        if buf.len() > MAX_HEAD {
            return Err(());
        }
        let n = stream.read(&mut chunk).map_err(|_| ())?;
        if n == 0 {
            return Err(());
        }
        buf.extend_from_slice(&chunk[..n]);
    }
}

/// Checks the request line and the headers (`browser-bridge.cjs`): only `POST /browser`, no
/// `Origin`, the loopback `Host` of this port, and the bearer token. Gives the body length.
fn check_head(head: &str, port: u16, token: &str) -> Result<usize, (u16, &'static str)> {
    let mut lines = head.split("\r\n");
    let mut line = lines.next().unwrap_or("").split(' ');
    let (method, path) = (line.next().unwrap_or(""), line.next().unwrap_or(""));
    let mut headers: Vec<(String, &str)> = Vec::new();
    for l in lines {
        let Some((name, value)) = l.split_once(':') else { return Err((400, "invalid request")) };
        headers.push((name.trim().to_ascii_lowercase(), value.trim()));
    }
    let one = |name: &str| header(&headers, name);
    let host = one("host")?;
    let auth = one("authorization")?;
    let allowed = method == "POST"
        && path == "/browser"
        && one("origin")?.is_none()
        && host == Some(format!("127.0.0.1:{port}").as_str())
        && auth.is_some_and(|a| same(a.as_bytes(), format!("Bearer {token}").as_bytes()));
    if !allowed {
        return Err((403, "authentication failed"));
    }
    if one("transfer-encoding")?.is_some() {
        return Err((400, "invalid request"));
    }
    match one("content-length")? {
        None => Ok(0),
        Some(v) => v.parse().map_err(|_| (400, "invalid request")),
    }
}

/// The one value of header `name` (a lowercase name). Two values are an invalid request.
fn header<'a>(headers: &[(String, &'a str)], name: &str) -> Result<Option<&'a str>, (u16, &'static str)> {
    let mut found = headers.iter().filter(|(n, _)| n == name).map(|(_, v)| *v);
    let first = found.next();
    if found.next().is_some() {
        return Err((400, "invalid request"));
    }
    Ok(first)
}

/// A compare whose time does not depend on where the two differ.
fn same(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

/// `{session_id, action, arguments}`, as `browser-bridge.cjs` checks it.
fn parse_payload(body: &[u8]) -> Result<(String, String, Value), &'static str> {
    const INVALID: &str = "invalid browser request";
    let v: Value = serde_json::from_slice(body).map_err(|_| INVALID)?;
    let session = v.get("session_id").and_then(Value::as_str).filter(|s| !s.is_empty() && s.chars().count() <= 256).ok_or(INVALID)?;
    let action = v.get("action").and_then(Value::as_str).filter(|a| ACTIONS.contains(a)).ok_or(INVALID)?;
    let args = v.get("arguments").filter(|a| a.is_object()).ok_or(INVALID)?;
    Ok((session.to_owned(), action.to_owned(), args.clone()))
}

// The UI thread.

/// The bridge state of the app.
#[derive(Default)]
pub struct Agent {
    bridge: Option<Bridge>,
    job: Option<Job>,
    /// The refs and the last observation of the page, for `ctx`.
    page: Page,
    /// The session and the engine tab that `page` is for.
    ctx: Option<(String, u64)>,
    shots: VecDeque<PathBuf>,
    dir: PathBuf,
}

#[derive(Default)]
struct Page {
    /// Ref to backend DOM node id, from the last snapshot.
    refs: BTreeMap<String, i64>,
    /// The URL of the page at that snapshot.
    url: String,
    observation: Option<Observation>,
}

struct Observation {
    id: String,
    /// The page of the picture. Input for another page is refused.
    url: String,
    /// The document of the page: a reload at the same URL makes a new one.
    document: Option<i64>,
    /// The image size and the viewport (CSS px) of a screenshot. None for a snapshot.
    image: Option<((f64, f64), (f64, f64))>,
}

/// Starts the server once. `dir` takes the screenshots.
pub fn start(agent: &mut Agent, waker: Waker, dir: PathBuf) {
    if agent.bridge.is_some() {
        return;
    }
    match listen(waker) {
        Ok(b) => {
            // The screenshots that a crash or a kill left.
            for file in std::fs::read_dir(&dir).into_iter().flatten().flatten() {
                let name = file.file_name();
                if name.to_str().is_some_and(|n| n.starts_with("browser-") && n.ends_with(".png")) {
                    let _ = std::fs::remove_file(file.path());
                }
            }
            agent.bridge = Some(b);
            agent.dir = dir;
        }
        Err(e) => eprintln!("[browser] the agent browser bridge did not start: {e}"),
    }
}

/// The app quits: the screenshots go.
pub fn quit(agent: &mut Agent) {
    prune(&mut agent.shots, 0);
}

/// Writes `{port, token}` of the server to `file` (owner only), for a test run.
pub fn write_probe(agent: &Agent, file: &std::path::Path) {
    let Some(b) = &agent.bridge else { return };
    let body = json!({ "port": b.port, "token": b.token }).to_string();
    let mut open = std::fs::OpenOptions::new();
    open.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut open, 0o600);
    if let Err(e) = open.open(file).and_then(|mut f| f.write_all(body.as_bytes())) {
        eprintln!("[browser] the bridge probe file did not write: {e}");
    }
}

/// Tells `backend` where the server is (`POST /api/browser/controller`), on a thread.
pub fn register(agent: &Agent, backend: &Backend) {
    let Some(b) = &agent.bridge else { return };
    let (backend, body) = (backend.clone(), json!({ "port": b.port, "token": b.token }));
    let _ = std::thread::Builder::new().name("marionette-browser-register".into()).spawn(move || {
        match backend.post("/api/browser/controller", &body) {
            Ok(v) if v.get("ok") == Some(&Value::Bool(true)) => {}
            Ok(_) => eprintln!("[browser] desktop browser registration failed"),
            Err(e) => eprintln!("[browser] desktop browser registration failed: {e}"),
        }
    });
}

/// One action in progress.
struct Job {
    req: Request,
    step: u8,
    /// The CDP request whose reply the step waits for.
    wait: Option<u64>,
    /// The Browser card was asked to open.
    opened: bool,
    /// The session of the job was on screen. A later switch of the user ends the job.
    shown: bool,
    /// The engine tab of the job. The job does not go on in another tab.
    engine: Option<u64>,
    /// The document of the observation ([`document_id`]).
    document: Option<i64>,
    started: Instant,
    seen_loading: bool,
    start_url: String,
    rejected: u64,
    object: String,
    bytes: Vec<u8>,
    queue: VecDeque<(&'static str, Value)>,
    done: String,
    /// A snapshot that waits for its field checks.
    snap: Option<Snap>,
    /// The active session when the job began to wait for its own session to show.
    away_from: Option<Option<String>>,
}

/// A snapshot whose field values the engine checks one at a time (`DESCRIBE_FIELD_JS`). A field
/// that is not checked, or whose check fails, prints `value=<hidden>`.
struct Snap {
    prepared: snapshot::PreparedSnapshot,
    targets: Vec<(i64, String)>,
    next: usize,
    readable: HashMap<i64, bool>,
}

/// The most fields that one snapshot checks. Each check is two engine calls.
const MAX_FIELD_CHECKS: usize = 40;

/// The object group of the field checks, released when the snapshot ends.
const FIELD_GROUP: &str = "marionette-snapshot-fields";

impl Job {
    fn new(req: Request) -> Job {
        Job {
            req,
            step: 0,
            wait: None,
            opened: false,
            shown: false,
            engine: None,
            document: None,
            started: Instant::now(),
            seen_loading: false,
            start_url: String::new(),
            rejected: 0,
            object: String::new(),
            bytes: Vec::new(),
            queue: VecDeque::new(),
            done: String::new(),
            snap: None,
            away_from: None,
        }
    }

    fn arg(&self, name: &str) -> Option<&Value> {
        self.req.args.get(name)
    }

    fn str_arg(&self, name: &str) -> Option<&str> {
        self.arg(name).and_then(Value::as_str)
    }
}

/// Takes the new requests and moves the action in progress. Runs in each app poll, after the
/// engine poll, so the CDP replies of this poll are there.
pub fn poll(s: &mut Host) -> bool {
    let mut changed = false;
    // A job past its deadline ends before a new request comes in: the server answered 408 for it.
    if s.agent.job.as_ref().is_some_and(|j| Instant::now() >= j.req.deadline) {
        let job = s.agent.job.take().expect("checked above");
        end(s, job, Err(TIMED_OUT.into()));
        changed = true;
    }
    if let Some(b) = &s.agent.bridge {
        while let Ok(req) = b.rx.try_recv() {
            // `computer` goes to its controller and does not wait for a browser action, as in
            // Electron (`browserBridge` calls `computerController.dispatch` first).
            if req.action == "computer" {
                // The approval dialog says "this conversation", and the strip with Stop shows
                // only for the chat on screen.
                if s.shell.active.as_deref() != Some(req.session.as_str()) {
                    req.answer(Err(crate::computer::ACTIVE_ONLY.into()));
                    continue;
                }
                let waker = s.waker.clone().unwrap_or_else(|| std::sync::Arc::new(|| {}));
                crate::computer::dispatch_request(req.session, req.args, req.deadline, req.reply, waker);
                continue;
            }
            // A browser action of a session takes the computer control (`setSession`).
            crate::computer::bind_session(&req.session);
            if s.agent.job.is_some() {
                req.answer(Err(BUSY.into()));
            } else {
                s.agent.job = Some(Job::new(req));
            }
        }
    }
    let Some(mut job) = s.agent.job.take() else { return changed };
    match run(s, &mut job) {
        None => s.agent.job = Some(job),
        Some(r) => {
            end(s, job, r);
            changed = true;
        }
    }
    changed
}

/// Gives `job` its result and drops its CDP call that still waits.
fn end(s: &mut Host, job: Job, result: Result<Value, String>) {
    if let (Some(id), Some(engine)) = (job.wait, s.web.host_mut()) {
        engine.cancel_cdp(id);
    }
    job.req.answer(result);
}

/// Moves `job` as far as it can go now. None: it waits.
fn run(s: &mut Host, job: &mut Job) -> Option<Result<Value, String>> {
    let active = s.shell.active.clone();
    // `browser:openForSession` for another session: the app goes to that session and opens the
    // Browser card (`onStealSession`), and the action waits for them. A switch to a third session
    // ends the wait.
    if active.as_deref() != Some(job.req.session.as_str()) {
        match &job.away_from {
            None if !job.shown => job.away_from = Some(active),
            Some(from) if !job.shown && *from == active => {}
            _ => return Some(Err("Browser opening cancelled.".into())),
        }
        if !job.opened {
            job.opened = true;
            s.act(Action::OpenSession(job.req.session.clone()));
            if !s.shell.board.shows(mn_browser::TAB) {
                s.act(Action::Board(BoardOp::Open(mn_browser::TAB.into())));
            }
        }
        return None;
    }
    job.shown = true;
    let session = job.req.session.clone();
    if !s.web.ready() {
        return Some(Err("The browser engine is not available in this build.".into()));
    }
    // `browser:openForSession`: the card opens, then the action waits for its tab.
    if !s.shell.board.shows(mn_browser::TAB) {
        if !job.opened {
            job.opened = true;
            s.act(Action::Board(BoardOp::Open(mn_browser::TAB.into())));
        }
        return None;
    }
    let tabs = mn_browser::agent_tabs(s);
    if job.req.action == "tabs" {
        let list: Vec<Value> = tabs
            .iter()
            .map(|t| json!({ "tab_id": t.id.to_string(), "active": t.active, "url": t.url, "title": t.title }))
            .collect();
        return Some(Ok(Value::Array(list)));
    }
    if job.req.action == "tab_activate" {
        let want = job.str_arg("tab_id").and_then(|id| id.parse::<u64>().ok()).filter(|id| tabs.iter().any(|t| t.id == *id));
        let Some(want) = want else { return Some(Err("Unknown or closed browser tab.".into())) };
        if !tabs.iter().any(|t| t.id == want && t.active) {
            mn_browser::agent_activate(s, want);
            return None;
        }
    }
    let tab = tabs.into_iter().find(|t| t.active)?;
    let host = s.web.host_mut()?;
    // The queued calls end on the tab of the job: a click can open a popup that becomes active.
    let engine = match job.engine {
        Some(e) if job.step == DRAIN && host.tab_open_in_engine(e) => e,
        _ => tab.engine.filter(|e| host.tab_open_in_engine(*e))?,
    };
    if job.req.action == "tab_activate" {
        return Some(Ok(Value::String(format!("Activated {}", tab.id))));
    }
    if *job.engine.get_or_insert(engine) != engine {
        return Some(Err(CHANGED.into()));
    }
    // A new session or tab starts with no refs (`setContext`).
    let ctx = (session, engine);
    if s.agent.ctx.as_ref() != Some(&ctx) {
        if s.agent.ctx.as_ref().is_some_and(|(old, _)| *old != ctx.0) {
            prune(&mut s.agent.shots, 0);
        }
        s.agent.page = Page::default();
        s.agent.ctx = Some(ctx);
    }
    let Host { web, agent, .. } = s;
    let host = web.host_mut()?;
    let mut cx = Cx { host, page: &mut agent.page, shots: &mut agent.shots, dir: &agent.dir, tab: &tab, engine };
    loop {
        // A CDP reply waits behind each earlier event. No part of the app reads the events.
        if cx.host.has_cdp_events() {
            cx.host.clear_cdp_events();
        }
        let input = match job.wait {
            Some(id) => match cx.host.take_cdp_response(id) {
                None => return None,
                Some(r) => {
                    job.wait = None;
                    Some(r)
                }
            },
            None => None,
        };
        match step(job, &mut cx, input) {
            Next::Call(method, params) => match cx.host.send_typed_cdp(engine, method, params, None) {
                Ok(id) => job.wait = Some(id),
                Err(e) => return Some(Err(e)),
            },
            Next::Poll => return None,
            Next::Done(r) => return Some(r),
        }
    }
}

/// What a step needs: the engine, the page state and the tab.
struct Cx<'a> {
    host: &'a mut Engine,
    page: &'a mut Page,
    shots: &'a mut VecDeque<PathBuf>,
    dir: &'a PathBuf,
    tab: &'a mn_browser::AgentTab,
    engine: u64,
}

enum Next {
    /// Send this CDP call; its reply is the input of the next step.
    Call(&'static str, Value),
    /// Wait for a later poll.
    Poll,
    Done(Result<Value, String>),
}

/// The step that sends the calls of `job.queue` in order, then gives `job.done`.
const DRAIN: u8 = 200;

/// The text of a CDP error.
fn cdp_error(v: &Value) -> String {
    v.get("message").and_then(Value::as_str).map_or_else(|| v.to_string(), str::to_owned)
}

/// The message of a thrown page error (`exceptionDetails`), first line, with no `Error: `.
fn thrown(v: &Value) -> Option<String> {
    let d = v.get("exceptionDetails")?;
    let text = d.pointer("/exception/description").and_then(Value::as_str).or_else(|| d.get("text").and_then(Value::as_str)).unwrap_or("Page script failed.");
    let line = text.lines().next().unwrap_or(text);
    Some(line.strip_prefix("Error: ").unwrap_or(line).to_owned())
}

/// The reply of the last call, or why it failed.
fn reply(input: Option<Result<Value, Value>>) -> Result<Value, String> {
    let v = input.ok_or("Browser step lost its reply.")?.map_err(|e| cdp_error(&e))?;
    match thrown(&v) {
        Some(e) => Err(e),
        None => Ok(v),
    }
}

macro_rules! tryr {
    ($e:expr) => {
        match $e {
            Ok(v) => v,
            Err(e) => return Next::Done(Err(e.into())),
        }
    };
}

/// Moves one step of `job` with the reply of its last call (`input`).
fn step(job: &mut Job, cx: &mut Cx, input: Option<Result<Value, Value>>) -> Next {
    if job.step == DRAIN {
        if input.is_some() {
            tryr!(reply(input));
        }
        return match job.queue.pop_front() {
            Some((method, params)) => Next::Call(method, params),
            None => Next::Done(Ok(Value::String(std::mem::take(&mut job.done)))),
        };
    }
    let action = job.req.action.clone();
    let first = job.step == 0;
    job.step += 1;
    if first && !matches!(action.as_str(), "navigate" | "back") && cx.tab.loading {
        return Next::Done(Err(LOADING.into()));
    }
    match (action.as_str(), job.step) {
        ("navigate", 1) => {
            let url = tryr!(check_url(job.str_arg("url").unwrap_or("")));
            cx.page.refs.clear();
            cx.page.observation = None;
            job.start_url = cx.tab.url.clone();
            job.rejected = cx.host.tab(cx.engine).map_or(0, |t| t.rejected);
            cx.host.navigate_with_policy(cx.engine, &url, false);
            Next::Poll
        }
        ("navigate", _) => {
            job.step = 2;
            let Some(t) = cx.host.tab(cx.engine) else { return Next::Done(Err(CHANGED.into())) };
            if t.rejected > job.rejected {
                return Next::Done(Err(t.refusal.clone().unwrap_or_else(|| "Browser navigation was refused.".into())));
            }
            if t.loading && t.load_error.is_none() {
                job.seen_loading = true;
                return Next::Poll;
            }
            if let Some(e) = &t.load_error
                && job.seen_loading
            {
                return Next::Done(Err(format!("Navigation failed: {e}")));
            }
            let settled = job.seen_loading || t.url != job.start_url || job.started.elapsed() > Duration::from_millis(1500);
            if !settled {
                return Next::Poll;
            }
            let title: String = t.title.split_whitespace().collect::<Vec<_>>().join(" ").chars().take(200).collect();
            // The engine names a page that has no title "New tab".
            let title = if title.is_empty() || title == "New tab" { String::new() } else { format!(" Page title: {title:?}.") };
            Next::Done(Ok(Value::String(format!("Navigated to {}.{title} Take a new browser_snapshot.", t.url))))
        }
        ("back", _) => {
            if !cx.host.tab(cx.engine).is_some_and(|t| t.can_go_back) {
                return Next::Done(Ok(Value::String("No previous page.".into())));
            }
            cx.page.refs.clear();
            cx.page.observation = None;
            cx.host.back(cx.engine);
            Next::Done(Ok(Value::String("Back navigation started. Take a new browser_snapshot after loading.".into())))
        }
        ("snapshot", 1) => document(),
        ("snapshot", 2) => {
            job.document = document_id(&tryr!(reply(input)));
            Next::Call("Accessibility.getFullAXTree", json!({}))
        }
        ("snapshot", 3) => {
            let v = tryr!(reply(input));
            let nodes = v.get("nodes").and_then(Value::as_array).cloned().unwrap_or_default();
            let none = HashMap::new();
            let prepared = tryr!(snapshot::prepare_snapshot(&nodes, snapshot::SnapshotOptions::default(), &none, &none));
            let mut targets = prepared.value_targets();
            targets.truncate(MAX_FIELD_CHECKS);
            job.snap = Some(Snap { prepared, targets, next: 0, readable: HashMap::new() });
            next_field(job, cx)
        }
        ("snapshot", 4) => {
            // A field whose node is gone stays hidden.
            match reply(input).ok().and_then(|v| v.pointer("/object/objectId").and_then(Value::as_str).map(str::to_owned)) {
                Some(object) => Next::Call(
                    "Runtime.callFunctionOn",
                    json!({ "functionDeclaration": field_value::DESCRIBE_FIELD_JS, "objectId": object, "returnByValue": true }),
                ),
                None => next_field(job, cx),
            }
        }
        ("snapshot", _) => {
            if let Some(snap) = job.snap.as_mut()
                && let Some((id, name)) = snap.targets.get(snap.next.wrapping_sub(1))
                && let Some(info) = reply(input).ok().and_then(|v| v.pointer("/result/value").and_then(field_value::FieldInfo::from_value))
            {
                snap.readable.insert(*id, field_value::readable_field(&info, name));
            }
            next_field(job, cx)
        }
        ("get_text", 1) => document(),
        ("get_text", 2) => resolve_document(input),
        ("get_text", 3) => on_document(input, TEXT_FN),
        ("get_text", _) => {
            let v = tryr!(reply(input));
            Next::Done(Ok(v.pointer("/result/value").cloned().unwrap_or(Value::String(String::new()))))
        }
        ("click" | "type", 1) => {
            let r = job.str_arg("ref").unwrap_or("");
            let Some(&node) = cx.page.refs.get(r.strip_prefix('@').unwrap_or(r)).filter(|_| cx.page.url == cx.tab.url) else { return Next::Done(Err(STALE_REF.into())) };
            if action == "type" && !job.str_arg("text").is_some_and(|t| t.chars().count() <= 10_000) {
                return Next::Done(Err("Invalid browser text.".into()));
            }
            Next::Call("DOM.resolveNode", json!({ "backendNodeId": node }))
        }
        ("click" | "type", 2) => {
            let v = tryr!(reply(input).map_err(|_| "Stale browser ref; take a new snapshot.".to_owned()));
            let Some(object) = v.pointer("/object/objectId").and_then(Value::as_str) else { return Next::Done(Err("Stale browser ref; take a new snapshot.".into())) };
            job.object = object.to_owned();
            Next::Call(
                "Runtime.callFunctionOn",
                json!({ "functionDeclaration": LOCATE_JS, "objectId": job.object, "arguments": [{ "value": action == "type" }], "returnByValue": true }),
            )
        }
        ("click" | "type", _) => {
            let v = tryr!(reply(input));
            let (Some(x), Some(y)) = (v.pointer("/result/value/x").and_then(Value::as_f64), v.pointer("/result/value/y").and_then(Value::as_f64)) else {
                return Next::Done(Err("Element is hidden or covered.".into()));
            };
            cx.page.observation = None;
            let r = job.str_arg("ref").unwrap_or("").to_owned();
            job.queue.push_back(("Input.dispatchMouseEvent", json!({ "type": "mousePressed", "x": x, "y": y, "button": "left", "buttons": 1, "clickCount": 1 })));
            job.queue.push_back(("Input.dispatchMouseEvent", json!({ "type": "mouseReleased", "x": x, "y": y, "button": "left", "buttons": 0, "clickCount": 1 })));
            if action == "type" {
                job.queue.push_back(("Runtime.callFunctionOn", json!({ "functionDeclaration": FOCUS_JS, "objectId": job.object, "returnByValue": true })));
                job.queue.push_back(("Input.insertText", json!({ "text": job.str_arg("text").unwrap_or("") })));
                job.done = format!("Typed into {r}");
            } else {
                job.done = format!("Clicked {r}. Take a new snapshot.");
            }
            job.step = DRAIN;
            step(job, cx, None)
        }
        ("scroll", 1) => {
            let delta = match job.str_arg("direction") {
                Some("up") => (0, -600),
                Some("down") => (0, 600),
                Some("left") => (-600, 0),
                Some("right") => (600, 0),
                _ => return Next::Done(Err("Invalid scroll direction.".into())),
            };
            cx.page.observation = None;
            Next::Call("Input.dispatchMouseEvent", json!({ "type": "mouseWheel", "x": 20, "y": 20, "deltaX": delta.0, "deltaY": delta.1 }))
        }
        ("scroll", _) => {
            tryr!(reply(input));
            Next::Done(Ok(Value::String("Scrolled. Take a new snapshot.".into())))
        }
        ("screenshot", 1) => Next::Call("Page.captureScreenshot", json!({ "format": "png" })),
        ("screenshot", 2) => {
            let v = tryr!(reply(input));
            job.bytes = tryr!(v.get("data").and_then(Value::as_str).and_then(base64).ok_or("The browser gave no screenshot."));
            document()
        }
        ("screenshot", 3) => {
            let v = tryr!(reply(input));
            job.document = document_id(&v);
            resolve_document(Some(Ok(v)))
        }
        ("screenshot", 4) => on_document(input, VIEWPORT_FN),
        ("screenshot", _) => {
            let v = tryr!(reply(input));
            let viewport = tryr!(viewport(&v));
            let (w, h) = tryr!(png_size(&job.bytes).ok_or("The browser gave no screenshot."));
            let path = cx.dir.join(format!("browser-{}.png", random_id()));
            tryr!(std::fs::create_dir_all(cx.dir).and_then(|()| std::fs::write(&path, &job.bytes)).map_err(|e| format!("The screenshot was not saved: {e}")));
            cx.shots.push_back(path.clone());
            prune(cx.shots, KEEP_SHOTS);
            let id = random_id();
            cx.page.observation = Some(Observation { id: id.clone(), url: cx.tab.url.clone(), document: job.document, image: Some(((w as f64, h as f64), viewport)) });
            Next::Done(Ok(json!({
                "screenshot_path": path.to_string_lossy(),
                "snapshot_id": id,
                "width": w,
                "height": h,
                "coordinates": "image pixels relative to this browser viewport",
            })))
        }
        ("input", 1) => {
            let current = cx.page.observation.as_ref().filter(|o| Some(o.id.as_str()) == job.str_arg("snapshot_id") && o.url == cx.tab.url);
            let Some(obs) = current else { return Next::Done(Err(STALE_SNAPSHOT.into())) };
            match job.str_arg("operation") {
                Some("keypress") => {
                    let keys: Vec<String> = job.arg("keys").and_then(Value::as_array).map(|a| a.iter().map(|k| k.as_str().unwrap_or("").to_owned()).collect()).unwrap_or_default();
                    let spec = tryr!(key_chord(&keys));
                    let mut down = json!({ "type": "keyDown", "key": spec.key, "code": spec.code, "modifiers": spec.modifiers, "windowsVirtualKeyCode": spec.windows_virtual_key_code });
                    if let Some(text) = &spec.text {
                        down["text"] = json!(text);
                    }
                    job.queue.push_back(("Input.dispatchKeyEvent", down));
                    job.queue.push_back(("Input.dispatchKeyEvent", json!({ "type": "keyUp", "key": spec.key, "code": spec.code, "modifiers": spec.modifiers, "windowsVirtualKeyCode": spec.windows_virtual_key_code })));
                    document()
                }
                Some(op @ ("click" | "drag")) => {
                    let Some((size, _)) = obs.image else { return Next::Done(Err("Coordinate input requires a fresh screenshot.".into())) };
                    let mut points = vec![(job.arg("x"), job.arg("y"))];
                    if op == "drag" {
                        points.push((job.arg("to_x"), job.arg("to_y")));
                    }
                    let points: Option<Vec<(f64, f64)>> = points.into_iter().map(|(x, y)| Some((x?.as_f64()?, y?.as_f64()?))).collect();
                    let inside = |&(x, y): &(f64, f64)| x.is_finite() && y.is_finite() && x >= 0.0 && y >= 0.0 && x < size.0 && y < size.1;
                    let Some(points) = points.filter(|p| p.iter().all(inside)) else { return Next::Done(Err("Point is outside the observed browser viewport.".into())) };
                    job.bytes = serde_json::to_vec(&points).unwrap_or_default();
                    document()
                }
                _ => Next::Done(Err("Unknown browser input operation.".into())),
            }
        }
        ("input", 2) => {
            let v = tryr!(reply(input));
            if cx.page.observation.as_ref().is_none_or(|o| o.document != document_id(&v)) {
                return Next::Done(Err(STALE_SNAPSHOT.into()));
            }
            // A key press needs no viewport: its calls are in the queue.
            if !job.queue.is_empty() {
                input_sent(job, cx);
                return step(job, cx, None);
            }
            resolve_document(Some(Ok(v)))
        }
        ("input", 3) => on_document(input, VIEWPORT_FN),
        ("input", _) => {
            let v = tryr!(reply(input));
            let now = tryr!(viewport(&v));
            let Some(((size, seen), points)) = cx.page.observation.as_ref().and_then(|o| o.image).zip(serde_json::from_slice::<Vec<(f64, f64)>>(&job.bytes).ok()) else {
                return Next::Done(Err(STALE_SNAPSHOT.into()));
            };
            if now != seen {
                return Next::Done(Err("Browser viewport changed; take a new screenshot.".into()));
            }
            let at = |(x, y): (f64, f64)| ((x * now.0 / size.0).floor(), (y * now.1 / size.1).floor());
            let (start, end) = (at(points[0]), at(*points.last().unwrap_or(&points[0])));
            job.queue.push_back(("Input.dispatchMouseEvent", json!({ "type": "mouseMoved", "x": start.0, "y": start.1 })));
            job.queue.push_back(("Input.dispatchMouseEvent", json!({ "type": "mousePressed", "x": start.0, "y": start.1, "button": "left", "buttons": 1, "clickCount": 1 })));
            if points.len() > 1 {
                job.queue.push_back(("Input.dispatchMouseEvent", json!({ "type": "mouseMoved", "x": end.0, "y": end.1, "button": "left", "buttons": 1 })));
            }
            job.queue.push_back(("Input.dispatchMouseEvent", json!({ "type": "mouseReleased", "x": end.0, "y": end.1, "button": "left", "buttons": 0, "clickCount": 1 })));
            input_sent(job, cx);
            step(job, cx, None)
        }
        _ => Next::Done(Err("Unknown browser action.".into())),
    }
}

// A page read runs a function on the document node. The engine refuses `Runtime.evaluate`
// without a context id that it checked, but it takes `Runtime.callFunctionOn` on a node object.

/// Asks for the node of the next field to check, else prints the snapshot.
fn next_field(job: &mut Job, cx: &mut Cx) -> Next {
    let Some(snap) = job.snap.as_mut() else { return Next::Done(Err("Browser step lost its snapshot.".into())) };
    if let Some(&(id, _)) = snap.targets.get(snap.next) {
        snap.next += 1;
        // The reply goes to step 4.
        job.step = 3;
        return Next::Call("DOM.resolveNode", json!({ "backendNodeId": id, "objectGroup": FIELD_GROUP }));
    }
    let checked = !snap.targets.is_empty();
    let snap = job.snap.take().expect("checked above");
    // The engine prints each ref with a leading `@`: `@<hex>-eN`, as Electron.
    let prefix = format!("{}-e", random_hex(6));
    let mut n = 0;
    let none = HashMap::new();
    let out = snap.prepared.finish(&snap.readable, &HashMap::new(), &none, &none, &mut || {
        n += 1;
        format!("{prefix}{n}")
    });
    let id = random_id();
    cx.page.refs = out.refs;
    cx.page.url = cx.tab.url.clone();
    cx.page.observation = Some(Observation { id: id.clone(), url: cx.tab.url.clone(), document: job.document, image: None });
    let text = format!(
        "Snapshot: {id}\nTab: {}\nPage: {}\nURL: {}\n{}\n(Main document only; use screenshot for embedded frames or canvas.)",
        cx.tab.id, cx.tab.title, cx.tab.url, out.content
    );
    if !checked {
        return Next::Done(Ok(Value::String(text)));
    }
    job.done = text;
    job.step = DRAIN;
    Next::Call("Runtime.releaseObjectGroup", json!({ "objectGroup": FIELD_GROUP }))
}

fn document() -> Next {
    Next::Call("DOM.getDocument", json!({ "depth": 0 }))
}

/// The id of the document in a `DOM.getDocument` reply.
fn document_id(v: &Value) -> Option<i64> {
    v.pointer("/root/backendNodeId").and_then(Value::as_i64)
}

fn resolve_document(input: Option<Result<Value, Value>>) -> Next {
    let v = tryr!(reply(input));
    let node = tryr!(v.pointer("/root/nodeId").and_then(Value::as_i64).ok_or("The browser gave no document."));
    Next::Call("DOM.resolveNode", json!({ "nodeId": node }))
}

fn on_document(input: Option<Result<Value, Value>>, function: &str) -> Next {
    let v = tryr!(reply(input));
    let object = tryr!(v.pointer("/object/objectId").and_then(Value::as_str).ok_or("The browser gave no document."));
    Next::Call("Runtime.callFunctionOn", json!({ "functionDeclaration": function, "objectId": object, "returnByValue": true }))
}

/// Input changes the page: the refs and the observation end, then the queue runs.
fn input_sent(job: &mut Job, cx: &mut Cx) {
    cx.page.refs.clear();
    cx.page.observation = None;
    job.done = "Input sent. Take a fresh snapshot or screenshot to verify the result before deciding another action.".into();
    job.step = DRAIN;
}

/// `browser_input` keys (`browser-controller.cjs`): up to three modifiers, then one named key or
/// one letter or digit. A Control or Meta chord takes only a, c, v, x, z, y or f.
fn key_chord(keys: &[String]) -> Result<keys::CdpKeySpec, String> {
    const INVALID: &str = "Invalid browser key combination.";
    const NAMES: [&str; 14] = ["Enter", "Tab", "Escape", "Backspace", "Delete", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown", "Space"];
    let Some((last, mods)) = keys.split_last() else { return Err(INVALID.into()) };
    let one_char = last.len() == 1 && last.chars().all(|c| c.is_ascii_alphanumeric());
    if keys.len() > 4 || mods.iter().any(|m| !["Control", "Meta", "Alt", "Shift"].contains(&m.as_str())) || !(NAMES.contains(&last.as_str()) || one_char) {
        return Err(INVALID.into());
    }
    if mods.iter().any(|m| m == "Meta" || m == "Control") && !["a", "c", "v", "x", "z", "y", "f"].contains(&last.to_ascii_lowercase().as_str()) {
        return Err("This browser shortcut could affect app chrome; use the browser tools instead.".into());
    }
    // The engine refuses the clipboard chords (Electron sends them): an agent paste would put the
    // clipboard of the user into a page.
    keys::parse_key_chord(&keys.join("+"))
}

/// `navigate` takes only an HTTP(S) URL without credentials.
fn check_url(raw: &str) -> Result<String, String> {
    let url = raw.trim();
    let lower = url.to_ascii_lowercase();
    let rest = lower.strip_prefix("http://").or_else(|| lower.strip_prefix("https://"));
    let Some(rest) = rest else {
        return Err(if url.contains("://") { "Only HTTP(S) browser URLs without credentials are allowed." } else { "Invalid URL" }.into());
    };
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    if authority.is_empty() || url.chars().any(char::is_whitespace) {
        return Err("Invalid URL".into());
    }
    if authority.contains('@') {
        return Err("Only HTTP(S) browser URLs without credentials are allowed.".into());
    }
    Ok(url.to_owned())
}

fn viewport(v: &Value) -> Result<(f64, f64), String> {
    let w = v.pointer("/result/value/width").and_then(Value::as_f64);
    let h = v.pointer("/result/value/height").and_then(Value::as_f64);
    w.zip(h).ok_or_else(|| "The browser gave no viewport size.".into())
}

/// Deletes the oldest screenshots until `keep` stay.
fn prune(shots: &mut VecDeque<PathBuf>, keep: usize) {
    while shots.len() > keep {
        if let Some(old) = shots.pop_front() {
            let _ = std::fs::remove_file(old);
        }
    }
}

/// On the document node (`this`).
const TEXT_FN: &str = r#"function() { return (this.body?.innerText || "").slice(0, 20000); }"#;
const VIEWPORT_FN: &str = "function() { return { width: this.defaultView.innerWidth, height: this.defaultView.innerHeight }; }";
/// `locateElement` of `browser-controller.cjs`, on the node of a ref.
const LOCATE_JS: &str = r#"function(typing) {
  const element = this.nodeType === 1 ? this : this.parentElement;
  if (!element || !element.isConnected) throw new Error("Stale browser ref; take a new snapshot.");
  if (element.disabled || element.readOnly) throw new Error("Element is disabled or read-only.");
  if (typing && !(element.matches('input:not([type="file"]),textarea') || element.isContentEditable)) throw new Error("Element is not a text field.");
  element.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
  const rect = element.getBoundingClientRect();
  const x = Math.floor(rect.left + rect.width / 2), y = Math.floor(rect.top + rect.height / 2);
  const top = element.getRootNode().elementFromPoint(x, y);
  let hit = top;
  while (hit && hit !== element) hit = hit.assignedSlot || hit.parentNode || hit.host;
  // A closed shadow root hides `assignedSlot`, and a slotted text gives its host: look from the slots too.
  const slotted = (n) => n.nodeType === 3 ? n.parentNode === top : n.contains(top);
  const covers = hit || (top && [...element.querySelectorAll("slot")].some((s) => s.assignedNodes({ flatten: true }).some(slotted)));
  if (!rect.width || !rect.height || !covers) throw new Error("Element is hidden or covered.");
  return { x, y };
}"#;
/// `focusTextField` of `browser-controller.cjs`.
const FOCUS_JS: &str = r#"function() {
  const element = this.nodeType === 1 ? this : this.parentElement;
  element.focus();
  if (element.getRootNode().activeElement !== element) throw new Error("Browser field did not accept focus.");
}"#;

// Small helpers.

/// `bytes` random bytes as hex: the system random source, else the hasher seeds of std. On
/// Windows `/dev/urandom` is a normal path that another user can create.
fn random_hex(bytes: usize) -> String {
    let mut buf = vec![0u8; bytes];
    let from_os = cfg!(unix) && std::fs::File::open("/dev/urandom").and_then(|mut f| f.read_exact(&mut buf)).is_ok();
    if !from_os {
        use std::hash::{BuildHasher, Hasher};
        for (i, chunk) in buf.chunks_mut(8).enumerate() {
            let mut h = std::collections::hash_map::RandomState::new().build_hasher();
            h.write_usize(i);
            h.write_u128(std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0));
            chunk.copy_from_slice(&h.finish().to_le_bytes()[..chunk.len()]);
        }
    }
    buf.iter().map(|b| format!("{b:02x}")).collect()
}

/// A random id in the shape of a UUID.
fn random_id() -> String {
    let h = random_hex(16);
    format!("{}-{}-{}-{}-{}", &h[..8], &h[8..12], &h[12..16], &h[16..20], &h[20..])
}

/// Standard base64 (the `data` of `Page.captureScreenshot`).
fn base64(text: &str) -> Option<Vec<u8>> {
    let value = |c: u8| match c {
        b'A'..=b'Z' => Some(c - b'A'),
        b'a'..=b'z' => Some(c - b'a' + 26),
        b'0'..=b'9' => Some(c - b'0' + 52),
        b'+' => Some(62),
        b'/' => Some(63),
        _ => None,
    };
    let clean: Vec<u8> = text.bytes().filter(|c| !c.is_ascii_whitespace()).collect();
    let body = clean.strip_suffix(b"==").or_else(|| clean.strip_suffix(b"=")).unwrap_or(&clean);
    let mut out = Vec::with_capacity(body.len() * 3 / 4);
    let (mut acc, mut bits) = (0u32, 0);
    for &c in body {
        acc = (acc << 6) | u32::from(value(c)?);
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    Some(out)
}

/// The width and height of a PNG (its `IHDR`).
fn png_size(png: &[u8]) -> Option<(u32, u32)> {
    if png.len() < 24 || &png[..8] != b"\x89PNG\r\n\x1a\n" || &png[12..16] != b"IHDR" {
        return None;
    }
    let be = |b: &[u8]| u32::from_be_bytes([b[0], b[1], b[2], b[3]]);
    Some((be(&png[16..20]), be(&png[20..24])))
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOKEN: &str = "ab";

    fn head(lines: &[&str]) -> String {
        lines.join("\r\n")
    }

    #[test]
    fn the_head_needs_the_route_the_host_and_the_token() {
        let ok = ["POST /browser HTTP/1.1", "Host: 127.0.0.1:4000", "Authorization: Bearer ab", "Content-Length: 12"];
        assert_eq!(check_head(&head(&ok), 4000, TOKEN), Ok(12));
        let denied = Err((403, "authentication failed"));
        let mut bad = ok;
        bad[0] = "GET /browser HTTP/1.1";
        assert_eq!(check_head(&head(&bad), 4000, TOKEN), denied);
        bad = ok;
        bad[0] = "POST /other HTTP/1.1";
        assert_eq!(check_head(&head(&bad), 4000, TOKEN), denied);
        bad = ok;
        bad[1] = "Host: localhost:4000";
        assert_eq!(check_head(&head(&bad), 4000, TOKEN), denied);
        bad = ok;
        bad[2] = "Authorization: Bearer ac";
        assert_eq!(check_head(&head(&bad), 4000, TOKEN), denied);
        assert_eq!(check_head(&head(&ok), 4001, TOKEN), denied);
        let mut origin = ok.to_vec();
        origin.push("Origin: http://example.com");
        assert_eq!(check_head(&head(&origin), 4000, TOKEN), denied);
        let mut twice = ok.to_vec();
        twice.push("Authorization: Bearer ab");
        assert_eq!(check_head(&head(&twice), 4000, TOKEN), Err((400, "invalid request")));
        let mut chunked = ok.to_vec();
        chunked.push("Transfer-Encoding: chunked");
        assert_eq!(check_head(&head(&chunked), 4000, TOKEN), Err((400, "invalid request")));
    }

    #[test]
    fn the_payload_is_checked_as_the_electron_bridge_checks_it() {
        let ok = br#"{"session_id":"s1","action":"snapshot","arguments":{}}"#;
        assert_eq!(parse_payload(ok), Ok(("s1".into(), "snapshot".into(), json!({}))));
        for bad in [
            &br#"{"session_id":"","action":"snapshot","arguments":{}}"#[..],
            br#"{"session_id":"s1","action":"eval","arguments":{}}"#,
            br#"{"session_id":"s1","action":"snapshot","arguments":[]}"#,
            br#"{"session_id":"s1","action":"snapshot"}"#,
            b"not json",
        ] {
            assert_eq!(parse_payload(bad), Err("invalid browser request"));
        }
        let long = format!(r#"{{"session_id":"{}","action":"tabs","arguments":{{}}}}"#, "s".repeat(257));
        assert!(parse_payload(long.as_bytes()).is_err());
    }

    #[test]
    fn navigation_takes_plain_http_urls_only() {
        assert_eq!(check_url(" https://example.com/a?b "), Ok("https://example.com/a?b".into()));
        assert!(check_url("http://127.0.0.1:5293/").is_ok());
        assert!(check_url("file:///etc/passwd").is_err());
        assert!(check_url("javascript:alert(1)").is_err());
        assert!(check_url("https://user:pw@example.com/").is_err());
        assert!(check_url("https://example.com/@me").is_ok());
        assert!(check_url("https:///x").is_err());
    }

    #[test]
    fn keys_follow_the_electron_rules() {
        let k = |list: &[&str]| key_chord(&list.iter().map(|s| (*s).to_owned()).collect::<Vec<_>>());
        assert_eq!(k(&["Enter"]).map(|s| s.windows_virtual_key_code), Ok(13));
        assert_eq!(k(&["Shift", "Tab"]).map(|s| s.modifiers), Ok(8));
        assert!(k(&["Control", "a"]).is_ok());
        assert!(k(&[]).is_err());
        assert!(k(&["F5"]).is_err());
        assert!(k(&["Meta", "w"]).unwrap_err().contains("app chrome"));
        assert!(k(&["Hyper", "a"]).is_err());
        // The engine refuses clipboard chords too.
        assert!(k(&["Control", "v"]).is_err());
    }

    #[test]
    fn screenshots_decode_and_give_their_size() {
        assert_eq!(base64("aGVsbG8="), Some(b"hello".to_vec()));
        assert_eq!(base64("aGk="), Some(b"hi".to_vec()));
        assert_eq!(base64("a$=="), None);
        let mut png = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR".to_vec();
        png.extend(800u32.to_be_bytes());
        png.extend(600u32.to_be_bytes());
        assert_eq!(png_size(&png), Some((800, 600)));
        assert_eq!(png_size(b"GIF89a"), None);
    }

    #[test]
    fn page_errors_give_their_first_line() {
        let v = json!({ "exceptionDetails": { "exception": { "description": "Error: Element is hidden or covered.\n    at x" } } });
        assert_eq!(thrown(&v).as_deref(), Some("Element is hidden or covered."));
        assert_eq!(reply(Some(Ok(v))), Err("Element is hidden or covered.".into()));
        assert_eq!(reply(Some(Err(json!({ "message": "No node" })))), Err("No node".into()));
    }

    #[test]
    fn tokens_are_long_and_differ() {
        let (a, b) = (random_hex(32), random_hex(32));
        assert_eq!(a.len(), 64);
        assert_ne!(a, b);
        assert_eq!(random_id().len(), 36);
    }

    /// A raw HTTP exchange with a server whose UI side answers each request with its action.
    fn exchange_with(port: u16, head: String, body: &str) -> String {
        let mut stream = TcpStream::connect(("127.0.0.1", port)).expect("connect");
        stream.write_all(format!("{head}\r\nContent-Length: {}\r\n\r\n{body}", body.len()).as_bytes()).expect("write");
        let mut out = String::new();
        stream.read_to_string(&mut out).expect("read");
        out
    }

    #[test]
    fn the_server_answers_only_the_token_holder() {
        let bridge = listen(std::sync::Arc::new(|| {})).expect("listen");
        let good = format!("POST /browser HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nAuthorization: Bearer {}", bridge.port, bridge.token);
        let body = r#"{"session_id":"s1","action":"tabs","arguments":{}}"#;
        let port = bridge.port;
        let client = {
            let head = good.clone();
            std::thread::spawn(move || exchange_with(port, head, body))
        };
        let req = bridge.rx.recv_timeout(Duration::from_secs(5)).expect("a request");
        req.answer(Ok(json!(req.action)));
        let out = client.join().expect("client");
        assert!(out.starts_with("HTTP/1.1 200 OK"), "{out}");
        assert!(out.ends_with(r#"{"ok":true,"result":"tabs"}"#), "{out}");
        let wrong = format!("POST /browser HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nAuthorization: Bearer {}", bridge.port, "0".repeat(64));
        let out = exchange_with(port, wrong, body);
        assert!(out.starts_with("HTTP/1.1 403"), "{out}");
        assert!(out.contains("authentication failed"), "{out}");
        let big = "x".repeat(MAX_BODY + 1);
        let out = exchange_with(port, good, &big);
        assert!(out.starts_with("HTTP/1.1 413"), "{out}");
        // No request reached the UI side.
        assert!(bridge.rx.try_recv().is_err());
    }

    fn request(session: &str, action: &str) -> (Request, Receiver<Result<Value, String>>) {
        let (reply, wait) = mpsc::channel();
        (Request { session: session.into(), action: action.into(), args: json!({}), deadline: Instant::now() + TIMEOUT, reply }, wait)
    }

    #[test]
    fn a_job_does_not_undo_a_chat_switch_of_the_user() {
        let mut h = Host::new();
        h.shell.active = Some("a".into());
        let mut job = Job::new(request("a", "snapshot").0);
        assert!(run(&mut h, &mut job).is_some_and(|r| r.is_err()), "a test has no engine");
        h.shell.active = Some("b".into());
        assert_eq!(run(&mut h, &mut job), Some(Err("Browser opening cancelled.".into())));
        assert_eq!(h.shell.active.as_deref(), Some("b"));
    }

    #[test]
    fn a_chat_that_is_not_on_screen_gets_no_computer_control() {
        let mut h = Host::new();
        h.shell.active = Some("a".into());
        let (tx, rx) = mpsc::channel();
        h.agent.bridge = Some(Bridge { port: 0, token: String::new(), rx });
        let (req, wait) = request("b", "computer");
        tx.send(req).expect("send");
        poll(&mut h);
        assert_eq!(wait.recv_timeout(Duration::from_secs(5)), Ok(Err(crate::computer::ACTIVE_ONLY.into())));
    }

    #[test]
    fn a_start_deletes_the_screenshots_of_earlier_runs() {
        let dir = std::env::temp_dir().join(format!("marionette-shots-{}", random_id()));
        std::fs::create_dir_all(&dir).expect("dir");
        std::fs::write(dir.join("browser-1.png"), "x").expect("shot");
        std::fs::write(dir.join("other.png"), "x").expect("other");
        start(&mut Agent::default(), std::sync::Arc::new(|| {}), dir.clone());
        let left: Vec<_> = std::fs::read_dir(&dir).expect("list").flatten().map(|e| e.file_name()).collect();
        std::fs::remove_dir_all(&dir).ok();
        assert_eq!(left, ["other.png"]);
    }
}
