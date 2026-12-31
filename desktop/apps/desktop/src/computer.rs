//! Agent computer control (Electron `computer-controller.cjs` and `native-computer.cjs`).
//!
//! The backend sends the action `computer` through the agent browser bridge
//! (`agent_browser.rs`). [`dispatch_request`] runs it on a thread of its own through the
//! [`Controller`]:
//!
//! - One request at a time ("Another computer request is in progress.").
//! - The request belongs to one session. The bridge refuses a session that is not on screen. A
//!   change of session revokes each grant (Electron `setSession`).
//! - Each app needs the approval of the user, once for each session and app instance: a native
//!   dialog with the Electron texts. Until the user answers, the request gives `approval:
//!   "pending"`. A denial gives `approval: "denied"` and asks again only after a revoke.
//! - A generation counter: a revoke, a session switch or a stop makes each request in flight fail
//!   with "Computer context changed. Take a fresh snapshot.", and ends the helper.
//!
//! The state `{sessionId, apps: [{app_id, name}], pending}` goes to `shell.local["computer.state"]`
//! (`mn_access::COMPUTER_STATE`), which the access strip draws. The strip's stop posts
//! `revokeComputerAccess` (`Action::PostOnly`), and [`take_post_only`] revokes.
//!
//! The helper is `computer-macos` (`native/computer-macos.swift`, `native.rs`). It reads the
//! Accessibility and Screen Recording permissions without a prompt. A parity run
//! (`MARIONETTE_FIXTURES` set) has no producer: the strip then reads its stored state, as the
//! Electron stub of `snap.mjs` does.

use std::collections::{HashMap, HashSet, VecDeque};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

/// `shell.local` key of the state (`mn_access::COMPUTER_STATE`).
pub const STATE_KEY: &str = "computer.state";
/// The bridge call of the strip's stop (React `revokeComputerAccess`).
pub const REVOKE: &str = "/bridge/desktop/revokeComputerAccess";

const OPERATIONS: [&str; 7] = ["status", "apps", "snapshot", "click", "type", "keypress", "scroll"];
const INPUTS: [&str; 4] = ["click", "type", "keypress", "scroll"];

pub const ACTIVE_ONLY: &str = "Computer control belongs to the active conversation. Switch back before continuing.";
const CHANGED: &str = "Computer context changed. Take a fresh snapshot.";

/// The bundle ids that the pilot must never control: the Electron app and this app.
const OWN_APPS: [&str; 2] = ["bundle:com.marionette.app", "bundle:gg.puppetmaster.marionette-rune"];

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

// The controller.

/// The native side: the helper process, or a fake in a test.
pub trait Native: Send + Sync {
    /// One helper request. `aborted` turns true when the request must end at once.
    fn dispatch(&self, args: &Value, aborted: &dyn Fn() -> bool) -> Result<Value, String>;
    fn close(&self);
}

/// Asks the user about `target` (an entry of `apps`), and calls the answer function once.
pub type Approve = Box<dyn Fn(Value, Box<dyn FnOnce(bool) + Send>) + Send + Sync>;

#[derive(Default)]
struct State {
    session: String,
    generation: u64,
    native: Option<Arc<dyn Native>>,
    /// The abort flag of the request in flight.
    pending: Option<Arc<AtomicBool>>,
    busy: bool,
    /// The granted apps, in grant order: app id and the app entry.
    grants: Vec<(String, Value)>,
    denied: HashSet<String>,
    approvals: Vec<String>,
}

pub struct Controller {
    state: Mutex<State>,
    create_native: Box<dyn Fn() -> Arc<dyn Native> + Send + Sync>,
    request_approval: Approve,
    on_state: Box<dyn Fn(Value) + Send + Sync>,
    /// The pid of this process (`process.pid`).
    own_pid: u32,
}

/// A session id as Electron takes it: a string of at most 256 characters, else empty.
fn session_value(value: &str) -> String {
    if value.chars().count() <= 256 { value.to_owned() } else { String::new() }
}

impl Controller {
    pub fn new(
        create_native: Box<dyn Fn() -> Arc<dyn Native> + Send + Sync>,
        request_approval: Approve,
        on_state: Box<dyn Fn(Value) + Send + Sync>,
    ) -> Arc<Controller> {
        Arc::new(Controller { state: Mutex::default(), create_native, request_approval, on_state, own_pid: std::process::id() })
    }

    fn state_value(st: &State) -> Value {
        let apps: Vec<Value> = st.grants.iter().map(|(_, a)| json!({"app_id": a["app_id"], "name": a["name"]})).collect();
        json!({"sessionId": st.session, "apps": apps, "pending": !st.approvals.is_empty()})
    }

    fn publish(&self, value: Value) {
        (self.on_state)(value);
    }

    /// `revoke`: each grant, approval and denial goes, the request in flight is aborted and the
    /// helper ends.
    pub fn revoke(&self) {
        let (native, value) = {
            let mut st = lock(&self.state);
            st.generation += 1;
            if let Some(p) = &st.pending {
                p.store(true, Ordering::SeqCst);
            }
            st.grants.clear();
            st.approvals.clear();
            st.denied.clear();
            (st.native.take(), Self::state_value(&st))
        };
        if let Some(n) = native {
            n.close();
        }
        self.publish(value);
    }

    /// `setSession`: a new session revokes.
    pub fn set_session(&self, value: &str) {
        let next = session_value(value);
        let changed = {
            let mut st = lock(&self.state);
            let changed = st.session != next;
            st.session = next;
            changed
        };
        if changed {
            self.revoke();
        }
    }

    /// `releaseSession`: only the session that has the control lets it go.
    pub fn release_session(&self, value: &str) {
        let current = session_value(value);
        let release = {
            let mut st = lock(&self.state);
            let release = !current.is_empty() && current == st.session;
            if release {
                st.session.clear();
            }
            release
        };
        if release {
            self.revoke();
        }
    }

    pub fn session(&self) -> String {
        lock(&self.state).session.clone()
    }

    /// `dispatch` of one request `{session_id, arguments}`. `cancel` is the signal of the bridge
    /// (its time limit).
    pub fn dispatch(self: &Arc<Self>, session_id: &str, args: &Value, cancel: &dyn Fn() -> bool) -> Result<Value, String> {
        if !session_id.is_empty() && session_id != self.session() {
            self.set_session(session_id);
        }
        let (epoch, token, native) = {
            let mut st = lock(&self.state);
            if st.session.is_empty() || session_id != st.session {
                return Err(ACTIVE_ONLY.into());
            }
            let op = args.get("operation").and_then(Value::as_str).unwrap_or_default();
            if !args.is_object() || !OPERATIONS.contains(&op) {
                return Err("Unknown computer operation.".into());
            }
            if cancel() {
                return Err("Computer request cancelled.".into());
            }
            if st.busy {
                return Err("Another computer request is in progress.".into());
            }
            st.busy = true;
            let token = Arc::new(AtomicBool::new(false));
            st.pending = Some(token.clone());
            let native = match &st.native {
                Some(n) => n.clone(),
                None => {
                    let n = (self.create_native)();
                    st.native = Some(n.clone());
                    n
                }
            };
            (st.generation, token, native)
        };
        let result = self.run(session_id, args, cancel, epoch, &token, native.as_ref());
        let mut st = lock(&self.state);
        if st.pending.as_ref().is_some_and(|p| Arc::ptr_eq(p, &token)) {
            st.pending = None;
        }
        st.busy = false;
        result
    }

    fn run(self: &Arc<Self>, session_id: &str, args: &Value, cancel: &dyn Fn() -> bool, epoch: u64, token: &AtomicBool, native: &dyn Native) -> Result<Value, String> {
        let aborted = || token.load(Ordering::SeqCst) || cancel();
        let current = || -> Result<(), String> {
            let st = lock(&self.state);
            if aborted() || epoch != st.generation || session_id != st.session { Err(CHANGED.into()) } else { Ok(()) }
        };
        let op = args["operation"].as_str().unwrap_or_default();
        if op == "status" || op == "apps" {
            let result = native.dispatch(args, &aborted)?;
            current()?;
            return Ok(result);
        }
        let Some(app_id) = args.get("app_id").and_then(Value::as_str).filter(|a| !a.is_empty()) else {
            return Err("Choose an app_id returned by computer_use apps.".into());
        };
        let inventory = native.dispatch(&json!({"operation": "apps"}), &aborted)?;
        current()?;
        let apps = if inventory.is_array() { &inventory } else { &inventory["apps"] };
        let Some(target) = apps.as_array().and_then(|a| a.iter().find(|x| x["app_id"] == app_id)).cloned() else {
            return Err("The selected application is not running. Do not substitute another app.".into());
        };
        if target["pid"].as_u64() == Some(u64::from(self.own_pid)) || OWN_APPS.contains(&app_id) {
            return Err("The pilot cannot operate Marionette or approve its own permissions.".into());
        }
        let granted = {
            let mut st = lock(&self.state);
            let grant = st.grants.iter().find(|(id, _)| id == app_id).map(|(_, g)| g.clone());
            let same = grant.is_some_and(|g| g["pid"] == target["pid"] && g["instance_id"] == target["instance_id"]);
            if !same {
                st.grants.retain(|(id, _)| id != app_id);
                if st.denied.contains(app_id) {
                    return Ok(json!({"approval": "denied", "app_id": app_id, "message": "The user denied access. Do not retry or use another tool to bypass it."}));
                }
            }
            same
        };
        if !granted {
            let ask = {
                let mut st = lock(&self.state);
                let ask = !st.approvals.iter().any(|a| a == app_id);
                if ask {
                    st.approvals.push(app_id.to_owned());
                }
                ask.then(|| Self::state_value(&st))
            };
            if let Some(value) = ask {
                self.publish(value);
                let me = Arc::clone(self);
                let (session, app) = (session_id.to_owned(), app_id.to_owned());
                let entry = target.clone();
                (self.request_approval)(
                    target.clone(),
                    Box::new(move |allowed| {
                        let value = {
                            let mut st = lock(&me.state);
                            if epoch != st.generation || session != st.session {
                                return;
                            }
                            st.approvals.retain(|a| *a != app);
                            if allowed {
                                st.grants.push((app.clone(), entry));
                            } else {
                                st.denied.insert(app.clone());
                            }
                            Self::state_value(&st)
                        };
                        me.publish(value);
                    }),
                );
            }
            return Ok(json!({"approval": "pending", "app_id": app_id, "message": "Waiting for the user's app-access decision. Yield to the user; do not poll or bypass the prompt."}));
        }
        let result = native.dispatch(args, &aborted)?;
        current()?;
        if !INPUTS.contains(&op) {
            return Ok(result);
        }
        let verify = native.dispatch(&json!({"operation": "snapshot", "app_id": app_id}), &aborted).and_then(|state| current().map(|()| state));
        Ok(match verify {
            Ok(state) => json!({"action": result, "state": state}),
            Err(e) => json!({"action": result, "verification_error": e, "message": "The input was sent but verification failed. Inspect the app before retrying; do not repeat blindly."}),
        })
    }
}

// The native helper (`native-computer.cjs`).

const DIRECTIONS: [&str; 4] = ["up", "down", "left", "right"];
const MAX_LINE_BYTES: usize = 1024 * 1024;
const MAX_TEXT_BYTES: usize = 64 * 1024;
const REQUEST_TIMEOUT: Duration = Duration::from_secs(20);

fn native_error(message: &str) -> String {
    format!("Native computer: {message}")
}

/// `validatePayload` for `platform` (`darwin`, `win32`, ...).
pub fn validate_payload(payload: &Value, platform: &str) -> Result<(), String> {
    let fail = |m: &str| Err(native_error(m));
    let Some(map) = payload.as_object() else { return fail("operation is invalid") };
    let op = map.get("operation").and_then(Value::as_str).unwrap_or_default();
    if !OPERATIONS.contains(&op) {
        return fail("operation is invalid");
    }
    const ALLOWED: [&str; 9] = ["operation", "app_id", "snapshot_id", "ref", "text", "keys", "direction", "x", "y"];
    if let Some(key) = map.keys().find(|k| !ALLOWED.contains(&k.as_str())) {
        return fail(&format!("unknown field {key}"));
    }
    for (name, max) in [("app_id", 512), ("snapshot_id", 512), ("ref", 128)] {
        if let Some(v) = map.get(name)
            && !v.as_str().is_some_and(|s| !s.is_empty() && s.len() <= max)
        {
            return fail(&format!("{name} is invalid"));
        }
    }
    if let Some(v) = map.get("text")
        && !v.as_str().is_some_and(|s| s.len() <= MAX_TEXT_BYTES)
    {
        return fail("text is invalid");
    }
    let keys: Option<Vec<String>> = match map.get("keys") {
        None => None,
        Some(v) => {
            let list = v.as_array().filter(|a| (1..=8).contains(&a.len()));
            let ok = list.and_then(|a| {
                a.iter().map(|k| k.as_str().filter(|s| !s.is_empty() && s.encode_utf16().count() <= 32).map(str::to_owned)).collect::<Option<Vec<_>>>()
            });
            match ok {
                Some(k) => Some(k),
                None => return fail("keys are invalid"),
            }
        }
    };
    if let Some(v) = map.get("direction")
        && !v.as_str().is_some_and(|d| DIRECTIONS.contains(&d))
    {
        return fail("direction is invalid");
    }
    for name in ["x", "y"] {
        if let Some(v) = map.get(name)
            && !v.as_f64().is_some_and(|n| n.is_finite() && n.abs() <= 100_000.0)
        {
            return fail(&format!("{name} is invalid"));
        }
    }
    let has = |k: &str| map.get(k).is_some();
    if ["snapshot", "click", "type", "keypress", "scroll"].contains(&op) && !map.get("app_id").and_then(Value::as_str).is_some_and(|s| !s.is_empty()) {
        return fail("app_id is required");
    }
    if INPUTS.contains(&op) && !map.get("snapshot_id").and_then(Value::as_str).is_some_and(|s| !s.is_empty()) {
        return fail("snapshot_id is required");
    }
    let coords = map.get("x").and_then(Value::as_f64).is_some() && map.get("y").and_then(Value::as_f64).is_some();
    if op == "click" && !map.get("ref").and_then(Value::as_str).is_some_and(|s| !s.is_empty()) && !coords {
        return fail("click requires ref or coordinates");
    }
    if op == "type" && !has("text") {
        return fail("type requires text");
    }
    if op == "keypress" {
        let Some(keys) = keys else { return fail("keypress requires keys") };
        let keys: Vec<String> = keys.iter().map(|k| k.to_uppercase()).collect();
        let (modifiers, last) = keys.split_at(keys.len() - 1);
        let last = last[0].as_str();
        let command: &[&str] = if platform == "darwin" { &["CMD", "COMMAND", "META"] } else { &[] };
        let edit_mod = |k: &str| k == "CTRL" || k == "CONTROL" || command.contains(&k);
        const EDIT_KEYS: [&str; 20] = ["A", "C", "V", "X", "Z", "Y", "F", "L", "R", "W", "T", "N", "S", "O", "P", "LEFT", "RIGHT", "UP", "DOWN", "BACKSPACE"];
        let selection = modifiers.iter().all(|k| k == "SHIFT");
        let editing = modifiers.iter().any(|k| edit_mod(k)) && modifiers.iter().all(|k| k == "SHIFT" || edit_mod(k)) && EDIT_KEYS.contains(&last);
        let word = modifiers.iter().any(|k| k == "ALT" || k == "OPTION")
            && modifiers.iter().all(|k| ["ALT", "OPTION", "SHIFT"].contains(&k.as_str()))
            && ["LEFT", "RIGHT", "BACKSPACE"].contains(&last);
        if !selection && !editing && !word {
            return fail("key combination leaves app-scoped editing/navigation; use an approved app target instead");
        }
    }
    if op == "scroll" && !has("direction") {
        return fail("scroll requires direction");
    }
    Ok(())
}

/// `unsupportedStatus`.
fn unsupported_status(platform: &str) -> Value {
    json!({
        "supported": false,
        "accessibility": false,
        "screenRecording": false,
        "setup": format!("Native computer control is not available on {platform}. Supported platforms are macOS and Windows."),
    })
}

/// The Node name of this system (`process.platform`).
fn platform() -> &'static str {
    match std::env::consts::OS {
        "macos" => "darwin",
        "windows" => "win32",
        other => other,
    }
}

/// A helper process and the requests that wait for it (`createProtocolClient`).
pub struct Client {
    file: PathBuf,
    args: Vec<String>,
    inner: Mutex<ClientState>,
}

#[derive(Default)]
struct ClientState {
    child: Option<(u64, Child, ChildStdin)>,
    generation: u64,
    pending: HashMap<String, Sender<Result<Value, String>>>,
    closed: bool,
}

impl Client {
    pub fn new(file: PathBuf, args: Vec<String>) -> Arc<Client> {
        Arc::new(Client { file, args, inner: Mutex::default() })
    }

    /// `stop`: ends the helper and fails each waiting request with `error`.
    fn stop(&self, st: &mut ClientState, error: &str) {
        if let Some((_, mut child, stdin)) = st.child.take() {
            drop(stdin);
            let _ = child.kill();
            // A thread reaps it, so it leaves no zombie process.
            let _ = std::thread::Builder::new().name("marionette-computer-reap".into()).spawn(move || child.wait());
        }
        for (_, tx) in st.pending.drain() {
            let _ = tx.send(Err(error.to_owned()));
        }
    }

    /// `start`: the running helper, or a new one with a reader thread.
    fn start(self: &Arc<Self>, st: &mut ClientState) -> Result<(), String> {
        if st.closed {
            return Err(native_error("client is closed"));
        }
        if st.child.is_some() {
            return Ok(());
        }
        let mut child = marionette_client::no_window(Command::new(&self.file).args(&self.args).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()))
            .spawn()
            .map_err(|e| format!("Native computer helper failed: {e}"))?;
        let (stdin, stdout, stderr) = (child.stdin.take(), child.stdout.take(), child.stderr.take());
        let Some(stdin) = stdin else { return Err("Native computer helper failed: no input".into()) };
        st.generation += 1;
        let generation = st.generation;
        st.child = Some((generation, child, stdin));
        let tail = Arc::new(Mutex::new(String::new()));
        // Closes when the error output ends.
        let (open, err_end) = mpsc::channel::<()>();
        if let Some(mut err) = stderr {
            let tail = tail.clone();
            let _ = std::thread::Builder::new().name("marionette-computer-err".into()).spawn(move || {
                let _open = open;
                let mut buf = [0u8; 4096];
                while let Ok(n) = err.read(&mut buf) {
                    if n == 0 {
                        break;
                    }
                    let mut t = lock(&tail);
                    t.push_str(&String::from_utf8_lossy(&buf[..n]));
                    if t.len() > 65_536 {
                        let cut = t.len() - 65_536;
                        let cut = (cut..t.len()).find(|i| t.is_char_boundary(*i)).unwrap_or(t.len());
                        t.drain(..cut);
                    }
                }
            });
        }
        let me = Arc::clone(self);
        let _ = std::thread::Builder::new().name("marionette-computer".into()).spawn(move || me.read(stdout, generation, &tail, &err_end));
        Ok(())
    }

    /// The reader of one helper: each line answers the request with its id.
    fn read(&self, stdout: Option<std::process::ChildStdout>, generation: u64, tail: &Mutex<String>, err_end: &mpsc::Receiver<()>) {
        let mine = |st: &ClientState| st.child.as_ref().is_some_and(|(g, ..)| *g == generation);
        if let Some(out) = stdout {
            let mut reader = BufReader::new(out);
            let mut line = Vec::new();
            loop {
                line.clear();
                let n = match (&mut reader).take(MAX_LINE_BYTES as u64 + 1).read_until(b'\n', &mut line) {
                    Ok(n) => n,
                    Err(_) => break,
                };
                if n == 0 {
                    break;
                }
                if line.len() > MAX_LINE_BYTES {
                    let mut st = lock(&self.inner);
                    if mine(&st) {
                        self.stop(&mut st, "Native computer helper output exceeded its limit");
                    }
                    return;
                }
                let text = String::from_utf8_lossy(&line);
                let text = text.trim_end_matches(['\n', '\r']);
                if text.is_empty() {
                    continue;
                }
                let mut st = lock(&self.inner);
                if !mine(&st) {
                    return;
                }
                let Ok(message) = serde_json::from_str::<Value>(text) else {
                    self.stop(&mut st, "Native computer helper returned invalid JSON");
                    return;
                };
                let Some(tx) = message.get("id").and_then(Value::as_str).and_then(|id| st.pending.remove(id)) else { continue };
                let reply = if message.get("ok") == Some(&Value::Bool(true)) {
                    Ok(message.get("result").cloned().unwrap_or(Value::Null))
                } else {
                    Err(message.get("error").and_then(Value::as_str).unwrap_or("Native computer request failed").to_owned())
                };
                let _ = tx.send(reply);
            }
        }
        // The output ended: the helper exits.
        let mut st = lock(&self.inner);
        if !mine(&st) {
            return;
        }
        let code = st.child.as_mut().and_then(|(_, c, _)| {
            for _ in 0..50 {
                if let Ok(Some(s)) = c.try_wait() {
                    return Some(s);
                }
                std::thread::sleep(Duration::from_millis(10));
            }
            None
        });
        let code = code.and_then(|s| s.code()).map_or_else(|| "signal".to_owned(), |c| c.to_string());
        // The last words can come after the end of the output. A child of the helper can hold them open.
        let _ = err_end.recv_timeout(Duration::from_millis(500));
        let stderr = lock(tail).trim().to_owned();
        let suffix = if stderr.is_empty() { String::new() } else { format!(": {stderr}") };
        self.stop(&mut st, &format!("Native computer helper exited ({code}){suffix}"));
    }

    /// `request`: one line out, the line with the same id back.
    pub fn request(self: &Arc<Self>, payload: &Value, aborted: &dyn Fn() -> bool) -> Result<Value, String> {
        if aborted() {
            return Err("Native computer request cancelled".into());
        }
        let id = random_id();
        let (tx, rx) = mpsc::channel();
        {
            let mut st = lock(&self.inner);
            st.pending.insert(id.clone(), tx);
            if let Err(e) = self.start(&mut st) {
                self.stop(&mut st, &e);
                return Err(e);
            }
            let mut line = payload.as_object().cloned().unwrap_or_default();
            line.insert("id".into(), json!(id));
            let text = format!("{}\n", Value::Object(line));
            let wrote = st.child.as_mut().map(|(_, _, stdin)| stdin.write_all(text.as_bytes()).and_then(|()| stdin.flush()));
            if let Some(Err(e)) = wrote {
                self.stop(&mut st, &format!("Native computer helper input failed: {e}"));
            }
        }
        let start = Instant::now();
        loop {
            match rx.recv_timeout(Duration::from_millis(50)) {
                Ok(reply) => return reply,
                Err(mpsc::RecvTimeoutError::Disconnected) => return Err("Native computer helper stopped".into()),
                Err(mpsc::RecvTimeoutError::Timeout) => {}
            }
            let why = if aborted() {
                "Native computer request cancelled"
            } else if start.elapsed() >= REQUEST_TIMEOUT {
                "Native computer request timed out"
            } else {
                continue;
            };
            let mut st = lock(&self.inner);
            if st.pending.contains_key(&id) {
                self.stop(&mut st, why);
            }
        }
    }

    /// `close`.
    pub fn close(&self) {
        let mut st = lock(&self.inner);
        st.closed = true;
        self.stop(&mut st, "Native computer client closed");
    }
}

fn random_id() -> String {
    let mut bytes = [0u8; 16];
    if std::fs::File::open("/dev/urandom").and_then(|mut f| f.read_exact(&mut bytes)).is_err() {
        let n = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        bytes = n.to_le_bytes();
    }
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// `createNativeComputer`: the payload check, the helper client, and the screenshots.
pub struct NativeComputer {
    find: Box<dyn Fn() -> Result<PathBuf, String> + Send + Sync>,
    shots_dir: PathBuf,
    client: Mutex<Option<Arc<Client>>>,
    shots: Mutex<VecDeque<PathBuf>>,
}

impl NativeComputer {
    /// `dir` is the state folder (`userData/native-computer`). The screenshots go to `dir/tmp`.
    pub fn new(dir: &Path, find: Box<dyn Fn() -> Result<PathBuf, String> + Send + Sync>) -> NativeComputer {
        NativeComputer { find, shots_dir: dir.join("tmp"), client: Mutex::default(), shots: Mutex::default() }
    }

    fn client(&self) -> Result<Option<Arc<Client>>, String> {
        if !matches!(platform(), "darwin" | "win32") {
            return Ok(None);
        }
        let mut slot = lock(&self.client);
        if let Some(c) = slot.as_ref() {
            return Ok(Some(c.clone()));
        }
        let _ = std::fs::create_dir_all(&self.shots_dir);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions(&self.shots_dir, std::fs::Permissions::from_mode(0o700));
        }
        let file = (self.find)()?;
        let (file, args) = helper_command(platform(), file, &self.shots_dir);
        let client = Client::new(file, args);
        *slot = Some(client.clone());
        Ok(Some(client))
    }

    fn prune(&self, keep: usize) {
        let mut shots = lock(&self.shots);
        while shots.len() > keep {
            if let Some(p) = shots.pop_front() {
                let _ = std::fs::remove_file(p);
            }
        }
    }
}

/// `helperCommand`: the program and its arguments. The Windows helper is a PowerShell script.
fn helper_command(platform: &str, file: PathBuf, shots: &Path) -> (PathBuf, Vec<String>) {
    let shots = shots.display().to_string();
    if platform != "win32" {
        return (file, vec!["--screenshot-dir".into(), shots]);
    }
    let mut args: Vec<String> = ["-NoLogo", "-NoProfile", "-Mta", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"].map(str::to_owned).into();
    args.extend([file.display().to_string(), "-ScreenshotDir".into(), shots]);
    ("powershell.exe".into(), args)
}

/// `snapshot-<hex and dashes>.png`.
fn shot_name_ok(name: &str) -> bool {
    name.strip_prefix("snapshot-")
        .and_then(|r| r.strip_suffix(".png").or_else(|| r.strip_suffix(".PNG")))
        .is_some_and(|m| !m.is_empty() && m.chars().all(|c| c.is_ascii_hexdigit() || c == '-'))
}

impl Native for NativeComputer {
    fn dispatch(&self, args: &Value, aborted: &dyn Fn() -> bool) -> Result<Value, String> {
        validate_payload(args, platform())?;
        let Some(client) = self.client()? else {
            if args["operation"] == "status" {
                return Ok(unsupported_status(platform()));
            }
            return Err(native_error(&format!("platform {} is unsupported", platform())));
        };
        let result = client.request(args, aborted)?;
        if let Some(path) = result.get("screenshot_path").and_then(Value::as_str) {
            let p = PathBuf::from(path);
            let in_dir = p.parent() == Some(self.shots_dir.as_path());
            let named = p.file_name().and_then(|n| n.to_str()).is_some_and(shot_name_ok);
            if !in_dir || !named {
                return Err(native_error("helper returned an invalid screenshot path"));
            }
            lock(&self.shots).push_back(p);
            self.prune(8);
        }
        Ok(result)
    }

    fn close(&self) {
        self.prune(0);
        if let Some(c) = lock(&self.client).take() {
            c.close();
        }
    }
}

// The app glue.

/// The approvals that wait for the UI thread: the app entry and the answer function.
type Ask = (Value, Box<dyn FnOnce(bool) + Send>);

static ASKS: Mutex<VecDeque<Ask>> = Mutex::new(VecDeque::new());
/// The newest state that the UI thread has not put in `shell.local` yet.
static STATE: Mutex<Option<Value>> = Mutex::new(None);
static WAKER: Mutex<Option<rune::Waker>> = Mutex::new(None);
/// The active session that the controller saw last (`ComputerAccess` `setComputerSession`).
static ACTIVE: Mutex<Option<String>> = Mutex::new(None);

fn wake() {
    if let Some(w) = lock(&WAKER).as_ref() {
        w();
    }
}

/// The folder of the helper state: `~/.marionette-rune/native-computer`.
fn state_dir() -> PathBuf {
    crate::launch::home().join(".marionette-rune").join("native-computer")
}

static CONTROLLER: LazyLock<Arc<Controller>> = LazyLock::new(|| {
    Controller::new(
        Box::new(|| Arc::new(NativeComputer::new(&state_dir(), Box::new(|| crate::native::helper(&crate::native::COMPUTER))))),
        Box::new(|target, answer| {
            lock(&ASKS).push_back((target, answer));
            wake();
        }),
        Box::new(|value| {
            *lock(&STATE) = Some(value);
            wake();
        }),
    )
});

/// The producer runs on macOS and outside a parity run. Elsewhere the helper answers `status`
/// with "not available" and the strip keeps its stored state.
fn on() -> bool {
    std::env::var_os("MARIONETTE_FIXTURES").is_none()
}

/// Runs one `computer` action of the bridge on a thread. `reply` gets the result. The request
/// ends at `deadline` (the 15 s limit of the bridge).
pub fn dispatch_request(session: String, args: Value, deadline: Instant, reply: Sender<Result<Value, String>>, waker: rune::Waker) {
    *lock(&WAKER) = Some(waker);
    let spawned = std::thread::Builder::new().name("marionette-computer-request".into()).spawn(move || {
        let result = if on() {
            CONTROLLER.dispatch(&session, &args, &|| Instant::now() >= deadline)
        } else {
            Err("Computer control is not available in this app.".into())
        };
        let _ = reply.send(result);
    });
    if let Err(e) = spawned {
        eprintln!("marionette: computer thread: {e}");
    }
}

/// A browser action of another session takes the control, as in Electron
/// (`connectDesktopBrowser`).
pub fn bind_session(session: &str) {
    if on() && !session.is_empty() && CONTROLLER.session() != session {
        CONTROLLER.set_session(session);
    }
}

/// The seam in `Host::act` (`Action::PostOnly`): the strip's stop. In a parity run it does
/// nothing, as the Electron stub of `snap.mjs`.
pub fn take_post_only(path: &str) -> bool {
    if path != REVOKE {
        return false;
    }
    if on() {
        let _ = std::thread::Builder::new().name("marionette-computer-revoke".into()).spawn(|| CONTROLLER.revoke());
    }
    true
}

/// The window closes: the control ends and the helper stops (Electron `win.on("closed")`).
pub fn close() {
    if on() && LazyLock::get(&CONTROLLER).is_some() {
        CONTROLLER.set_session("");
        CONTROLLER.revoke();
    }
}

/// The Electron texts of the approval dialog (`main.cjs` `requestApproval`). Deny is the default
/// and the cancel answer.
fn approval_dialog(target: &Value) -> rune::MessageDialog {
    let name = target["name"].as_str().unwrap_or("this app");
    rune::MessageDialog::info(format!("Allow this conversation to view and control {name}?"))
        .title("Allow computer control?")
        .detail("The pilot can read this app's accessibility content, capture its selected window, and send mouse and keyboard input. Content is sent to your selected model provider. Access ends when you switch sessions or choose Stop computer control. This does not approve purchases, messages, deletion, or other sensitive actions.")
        .button(rune::MessageButton::default_action("Deny"))
        .button(rune::MessageButton::new("Allow for this session"))
}

/// Runs in each app poll, on the UI thread: the session follows the active session, each
/// approval shows its dialog, and a new state goes to `shell.local[STATE_KEY]`. True when it
/// changed the shell.
pub fn sync(h: &mut crate::host::Host) -> bool {
    if !on() {
        return false;
    }
    if let Some(w) = &h.waker {
        let mut slot = lock(&WAKER);
        if slot.is_none() {
            *slot = Some(w.clone());
        }
    }
    let active = h.shell.active.clone().unwrap_or_default();
    {
        let mut last = lock(&ACTIVE);
        if last.as_deref() != Some(active.as_str()) {
            let previous = last.replace(active.clone()).unwrap_or_default();
            drop(last);
            // React `ComputerAccess`: the effect of the old session releases it, and the new
            // session takes the control. With no active session, only the release runs.
            let session = active.clone();
            let _ = std::thread::Builder::new().name("marionette-computer-session".into()).spawn(move || {
                if session.is_empty() {
                    CONTROLLER.release_session(&previous);
                } else {
                    CONTROLLER.set_session(&session);
                }
            });
        }
    }
    loop {
        let Some((target, answer)) = lock(&ASKS).pop_front() else { break };
        // A headless run shows no dialog: that is a denial.
        let allowed = !h.headless && approval_dialog(&target).show() == Some(1);
        answer(allowed);
    }
    let Some(value) = lock(&STATE).take() else { return false };
    h.shell.local.insert(STATE_KEY.into(), value);
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_windows_helper_runs_through_powershell() {
        let (file, args) = helper_command("win32", "C:\\n\\computer.ps1".into(), Path::new("shots"));
        assert_eq!(file, Path::new("powershell.exe"));
        assert_eq!(args[args.len() - 4..], ["-File", "C:\\n\\computer.ps1", "-ScreenshotDir", "shots"]);
        let (file, args) = helper_command("darwin", "/b/computer-macos".into(), Path::new("shots"));
        assert_eq!((file.as_path(), args.join(" ").as_str()), (Path::new("/b/computer-macos"), "--screenshot-dir shots"));
    }
    use std::sync::atomic::AtomicU64;

    /// The fake helper of `computer-controller.test.cjs`.
    struct FakeNative {
        calls: Mutex<Vec<Value>>,
        pid: AtomicU64,
        fail_snapshot: AtomicBool,
    }

    impl Native for FakeNative {
        fn dispatch(&self, args: &Value, _: &dyn Fn() -> bool) -> Result<Value, String> {
            lock(&self.calls).push(args.clone());
            match args["operation"].as_str() {
                Some("apps") => Ok(json!({"apps": [{"app_id": "fixture.app", "name": "Fixture", "pid": self.pid.load(Ordering::SeqCst)}]})),
                Some("snapshot") if self.fail_snapshot.load(Ordering::SeqCst) => Err("window closed".into()),
                Some("snapshot") => Ok(json!({"snapshot_id": "fresh", "app_id": args["app_id"]})),
                _ => Ok(json!({"ok": true})),
            }
        }
        fn close(&self) {}
    }

    type Decisions = Arc<Mutex<Vec<Box<dyn FnOnce(bool) + Send>>>>;

    struct Fixture {
        controller: Arc<Controller>,
        native: Arc<FakeNative>,
        decisions: Decisions,
    }

    impl Fixture {
        fn new() -> Fixture {
            let native = Arc::new(FakeNative { calls: Mutex::default(), pid: AtomicU64::new(90001), fail_snapshot: AtomicBool::new(false) });
            let decisions: Decisions = Arc::default();
            let n = native.clone();
            let d = decisions.clone();
            let controller = Controller::new(Box::new(move || n.clone() as Arc<dyn Native>), Box::new(move |_, answer| lock(&d).push(answer)), Box::new(|_| {}));
            controller.set_session("session");
            Fixture { controller, native, decisions }
        }
        fn dispatch(&self, op: &str, session: &str) -> Result<Value, String> {
            self.controller.dispatch(session, &json!({"operation": op, "app_id": "fixture.app", "snapshot_id": "old", "ref": "r1"}), &|| false)
        }
        fn snapshot(&self) -> Result<Value, String> {
            self.dispatch("snapshot", "session")
        }
        fn decide(&self, i: usize, allowed: bool) {
            let answer = {
                let mut d = lock(&self.decisions);
                std::mem::replace(&mut d[i], Box::new(|_| {}))
            };
            answer(allowed);
        }
        fn decisions(&self) -> usize {
            lock(&self.decisions).len()
        }
        fn ops(&self) -> Vec<String> {
            lock(&self.native.calls).iter().map(|c| c["operation"].as_str().unwrap_or_default().to_owned()).collect()
        }
    }

    #[test]
    fn computer_access_requires_a_session_and_human_app_approval() {
        let f = Fixture::new();
        f.controller.set_session("");
        assert!(f.dispatch("snapshot", "").unwrap_err().contains("active conversation"));
        assert!(f.ops().is_empty());
        f.controller.set_session("session");
        assert_eq!(f.snapshot().unwrap()["approval"], "pending");
        assert_eq!(f.ops(), ["apps"]);
        f.decide(0, true);
        assert_eq!(f.snapshot().unwrap()["snapshot_id"], "fresh");
        let result = f.dispatch("click", "session").unwrap();
        assert_eq!(result["state"]["snapshot_id"], "fresh");
        let ops = f.ops();
        assert_eq!(ops[ops.len() - 3..], ["apps", "click", "snapshot"]);
    }

    #[test]
    fn another_conversation_steals_computer_control() {
        let f = Fixture::new();
        assert_eq!(f.snapshot().unwrap()["approval"], "pending");
        f.decide(0, true);
        assert_eq!(f.snapshot().unwrap()["snapshot_id"], "fresh");
        let stolen = f.dispatch("snapshot", "other").unwrap();
        assert_eq!(f.controller.session(), "other");
        assert_eq!(stolen["approval"], "pending");
    }

    #[test]
    fn release_session_only_clears_the_owning_conversation() {
        let f = Fixture::new();
        f.controller.set_session("other");
        f.controller.release_session("session");
        assert_eq!(f.controller.session(), "other");
        f.controller.release_session("other");
        assert_eq!(f.controller.session(), "");
    }

    #[test]
    fn session_switches_revoke_access_and_ignore_late_permission_decisions() {
        let f = Fixture::new();
        f.snapshot().unwrap();
        f.controller.set_session("other");
        f.decide(0, true);
        f.controller.set_session("session");
        assert_eq!(f.snapshot().unwrap()["approval"], "pending");
        assert_eq!(f.decisions(), 2);
    }

    #[test]
    fn denial_does_not_nag_and_revoke_and_app_restart_invalidate_grants() {
        let f = Fixture::new();
        f.snapshot().unwrap();
        f.decide(0, false);
        assert_eq!(f.snapshot().unwrap()["approval"], "denied");
        assert_eq!(f.decisions(), 1);
        f.controller.revoke();
        f.snapshot().unwrap();
        f.decide(1, true);
        f.native.pid.fetch_add(1, Ordering::SeqCst);
        assert_eq!(f.snapshot().unwrap()["approval"], "pending");
    }

    #[test]
    fn verification_failure_reports_sent_input_instead_of_inviting_blind_retry() {
        let f = Fixture::new();
        f.snapshot().unwrap();
        f.decide(0, true);
        f.native.fail_snapshot.store(true, Ordering::SeqCst);
        let result = f.dispatch("click", "session").unwrap();
        assert_eq!(result["action"]["ok"], true);
        assert!(result["verification_error"].as_str().unwrap().contains("window closed"));
    }

    /// The state that the strip draws: pending while the dialog waits, then the granted app.
    #[test]
    fn the_state_names_the_granted_apps() {
        let seen: Arc<Mutex<Vec<Value>>> = Arc::default();
        let s = seen.clone();
        let native = Arc::new(FakeNative { calls: Mutex::default(), pid: AtomicU64::new(7), fail_snapshot: AtomicBool::new(false) });
        let decisions: Decisions = Arc::default();
        let d = decisions.clone();
        let c = Controller::new(Box::new(move || native.clone() as Arc<dyn Native>), Box::new(move |_, a| lock(&d).push(a)), Box::new(move |v| lock(&s).push(v)));
        c.set_session("s1");
        c.dispatch("s1", &json!({"operation": "snapshot", "app_id": "fixture.app"}), &|| false).unwrap();
        assert_eq!(lock(&seen).last().unwrap(), &json!({"sessionId": "s1", "apps": [], "pending": true}));
        let answer = lock(&decisions).pop().unwrap();
        answer(true);
        assert_eq!(lock(&seen).last().unwrap(), &json!({"sessionId": "s1", "apps": [{"app_id": "fixture.app", "name": "Fixture"}], "pending": false}));
        c.revoke();
        assert_eq!(lock(&seen).last().unwrap(), &json!({"sessionId": "s1", "apps": [], "pending": false}));
    }

    /// A revoke while a request waits for the helper ends that request with the context error.
    #[test]
    fn a_revoke_cancels_the_request_in_flight() {
        struct Slow;
        impl Native for Slow {
            fn dispatch(&self, _: &Value, aborted: &dyn Fn() -> bool) -> Result<Value, String> {
                for _ in 0..200 {
                    if aborted() {
                        return Err("Native computer request cancelled".into());
                    }
                    std::thread::sleep(Duration::from_millis(5));
                }
                Ok(json!({"supported": true}))
            }
            fn close(&self) {}
        }
        let c = Controller::new(Box::new(|| Arc::new(Slow) as Arc<dyn Native>), Box::new(|_, _| {}), Box::new(|_| {}));
        c.set_session("s1");
        let c2 = c.clone();
        let t = std::thread::spawn(move || c2.dispatch("s1", &json!({"operation": "status"}), &|| false));
        std::thread::sleep(Duration::from_millis(50));
        assert_eq!(c.dispatch("s1", &json!({"operation": "status"}), &|| false).unwrap_err(), "Another computer request is in progress.");
        c.revoke();
        assert_eq!(t.join().unwrap().unwrap_err(), "Native computer request cancelled");
        // The next request runs.
        assert!(c.dispatch("s1", &json!({"operation": "status"}), &|| false).is_ok());
    }

    #[test]
    fn the_own_app_is_refused() {
        let f = Fixture::new();
        f.native.pid.store(u64::from(std::process::id()), Ordering::SeqCst);
        assert!(f.snapshot().unwrap_err().contains("cannot operate Marionette"));
    }

    #[test]
    fn payloads_are_checked_as_electron_checks_them() {
        let ok = |v: Value| validate_payload(&v, "darwin");
        assert!(ok(json!({"operation": "status"})).is_ok());
        assert_eq!(ok(json!({"operation": "eval"})).unwrap_err(), "Native computer: operation is invalid");
        assert_eq!(ok(json!({"operation": "status", "x2": 1})).unwrap_err(), "Native computer: unknown field x2");
        assert_eq!(ok(json!({"operation": "snapshot"})).unwrap_err(), "Native computer: app_id is required");
        assert_eq!(ok(json!({"operation": "click", "app_id": "a"})).unwrap_err(), "Native computer: snapshot_id is required");
        assert_eq!(ok(json!({"operation": "click", "app_id": "a", "snapshot_id": "s"})).unwrap_err(), "Native computer: click requires ref or coordinates");
        assert!(ok(json!({"operation": "click", "app_id": "a", "snapshot_id": "s", "x": 1, "y": 2})).is_ok());
        assert_eq!(ok(json!({"operation": "click", "app_id": "a", "snapshot_id": "s", "x": 1e6, "y": 2})).unwrap_err(), "Native computer: x is invalid");
        assert_eq!(ok(json!({"operation": "type", "app_id": "a", "snapshot_id": "s"})).unwrap_err(), "Native computer: type requires text");
        assert_eq!(ok(json!({"operation": "scroll", "app_id": "a", "snapshot_id": "s"})).unwrap_err(), "Native computer: scroll requires direction");
        assert_eq!(ok(json!({"operation": "scroll", "app_id": "a", "snapshot_id": "s", "direction": "in"})).unwrap_err(), "Native computer: direction is invalid");
        let key = |keys: Value, platform: &str| validate_payload(&json!({"operation": "keypress", "app_id": "a", "snapshot_id": "s", "keys": keys}), platform);
        assert!(key(json!(["cmd", "c"]), "darwin").is_ok());
        assert!(key(json!(["cmd", "c"]), "win32").is_err());
        assert!(key(json!(["ctrl", "shift", "z"]), "win32").is_ok());
        assert!(key(json!(["option", "left"]), "darwin").is_ok());
        assert!(key(json!(["shift", "tab"]), "darwin").is_ok());
        assert!(key(json!(["cmd", "q"]), "darwin").unwrap_err().contains("leaves app-scoped"));
        assert!(key(json!(["cmd", "tab"]), "darwin").is_err());
        assert_eq!(key(json!([]), "darwin").unwrap_err(), "Native computer: keys are invalid");
    }

    #[test]
    fn screenshot_names_follow_the_helper() {
        assert!(shot_name_ok("snapshot-0a1b-2C.png"));
        assert!(!shot_name_ok("snapshot-.png"));
        assert!(!shot_name_ok("snapshot-../x.png"));
        assert!(!shot_name_ok("other-1.png"));
    }

    /// A stand-in helper (a shell script) answers each line. The client matches the replies by id,
    /// and an exit fails the requests that wait.
    #[cfg(unix)]
    #[test]
    fn the_client_matches_replies_by_id() {
        let dir = std::env::temp_dir().join(format!("mn-computer-client-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let script = dir.join("fake-computer");
        std::fs::write(
            &script,
            "#!/bin/sh\nwhile IFS= read -r line; do\n  id=$(printf '%s' \"$line\" | sed 's/.*\"id\":\"\\([0-9a-f]*\\)\".*/\\1/')\n  case \"$line\" in\n    *quit*) (sleep 0.1; echo bye >&2) >/dev/null & exit 4 ;;\n    *status*) printf '{\"id\":\"%s\",\"ok\":true,\"result\":{\"supported\":true}}\\n' \"$id\" ;;\n    *) printf '{\"id\":\"%s\",\"ok\":false,\"error\":\"Unsupported operation\"}\\n' \"$id\" ;;\n  esac\ndone\n",
        )
        .unwrap();
        std::fs::set_permissions(&script, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
        let client = Client::new(script, Vec::new());
        assert_eq!(client.request(&json!({"operation": "status"}), &|| false).unwrap(), json!({"supported": true}));
        assert_eq!(client.request(&json!({"operation": "apps"}), &|| false).unwrap_err(), "Unsupported operation");
        let err = client.request(&json!({"operation": "quit"}), &|| false).unwrap_err();
        assert!(err.starts_with("Native computer helper exited (4)"), "{err}");
        assert!(err.ends_with(": bye"), "{err}");
        // A new helper starts for the next request.
        assert!(client.request(&json!({"operation": "status"}), &|| false).is_ok());
        assert_eq!(client.request(&json!({"operation": "status"}), &|| true).unwrap_err(), "Native computer request cancelled");
        client.close();
        assert_eq!(client.request(&json!({"operation": "status"}), &|| false).unwrap_err(), "Native computer: client is closed");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The real helper from the app path (`cargo test -p marionette-desktop -- --ignored
    /// computer_helper_status`): the dev compile, then `status`. It only reads the permissions,
    /// with no prompt. No input goes to any app.
    #[cfg(target_os = "macos")]
    #[test]
    #[ignore]
    fn computer_helper_status() {
        let dir = std::env::temp_dir().join(format!("mn-computer-live-{}", std::process::id()));
        let cache = dir.join("native");
        let native = Arc::new(NativeComputer::new(&dir.join("state"), Box::new(move || crate::native::compile_cached(&crate::native::COMPUTER, &cache))));
        let n = native.clone();
        let c = Controller::new(Box::new(move || n.clone() as Arc<dyn Native>), Box::new(|_, answer| answer(false)), Box::new(|_| {}));
        let status = c.dispatch("live", &json!({"operation": "status"}), &|| false).unwrap();
        eprintln!("status: {status}");
        assert_eq!(status["supported"], true);
        assert!(status["accessibility"].is_boolean() && status["screenRecording"].is_boolean());
        c.revoke();
        let _ = std::fs::remove_dir_all(&dir);
    }
}
