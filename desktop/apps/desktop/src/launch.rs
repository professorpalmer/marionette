//! Starts a Marionette backend when none runs (Electron `_startBackendOnce`).
//!
//! The app first attaches to a live backend (`Backend::discover` and a probe). When no backend
//! answers, it starts one from the Marionette checkout that the Electron app installed
//! (`~/.marionette/release`, or `MARIONETTE_CHECKOUT`), the same way Electron does:
//! `<venv python> -m harness.cli gui --port N` in its own process group, with a new token and
//! `HARNESS_PARENT_PID`, so the backend stops itself when this app is gone.
//!
//! The secrets of the Electron vault (`secret-vault.enc.json`) go into the backend environment,
//! and the key of encrypted sessions goes on stdin, both opened with the Electron safe storage
//! key (`marionette_client::vault`, `marionette_client::seal`).
//!
//! With no checkout that can start a backend, the app makes one first (`crate::setup`,
//! Electron `runBootstrap`), and the window shows each step.
//!
//! A watch thread follows the backend that this app started (Electron `backend.on("exit")`). After
//! a crash it starts the backend again on the same port with the same token, so each copy of the
//! `Backend` client stays valid, and the app reads its data again. After `/api/restart` (a fresh
//! `backend-restart.json`) the whole app opens again. Six crashes in 60 s end the restarts.

use marionette_client::Backend;
use std::collections::HashMap;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// How long a new backend has to answer. A cold start of the release checkout took about 10 s
/// on this Mac; Electron waits 20 s.
const READY_TIMEOUT: Duration = Duration::from_secs(90);

/// The newest backend process of this app, and the end of all starts when the app quits. A quit
/// can come before the app has the [`Owned`] of a start.
struct Gate(Mutex<(bool, Option<Arc<Mutex<Child>>>)>);

static GATE: Gate = Gate::new();

impl Gate {
    const fn new() -> Gate {
        Gate(Mutex::new((false, None)))
    }

    fn quit(&self) {
        let child = {
            let mut gate = self.0.lock().unwrap_or_else(|e| e.into_inner());
            gate.0 = true;
            gate.1.take()
        };
        if let Some(child) = child {
            stop_child(&mut child.lock().unwrap_or_else(|e| e.into_inner()));
        }
    }
}

/// The app quits: stops a backend that still starts, and no new one starts.
pub fn quit() {
    GATE.quit();
}

/// How the app starts the backend: the same command, port and token each time.
struct Spawn {
    gate: &'static Gate,
    python: PathBuf,
    root: PathBuf,
    env: HashMap<String, String>,
    port: u16,
    log: PathBuf,
    /// The state folder, where `/api/restart` writes its signal.
    state: PathBuf,
}

impl Spawn {
    /// The new process goes into `slot`, or into a new one.
    fn spawn(&self, slot: Option<&Arc<Mutex<Child>>>) -> Result<Arc<Mutex<Child>>, String> {
        clear_dead_marker(&self.state);
        let out = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.log)
            .map_err(|e| format!("backend log {}: {e}", self.log.display()))?;
        let err = out.try_clone().map_err(|e| e.to_string())?;
        // The master key of the saved API keys and of encrypted sessions goes on stdin (Electron
        // `spawnLine`), or `{}` when encryption is set up but no key store copy or recovery code
        // opened the key.
        let seal_line = marionette_client::seal::spawn_line(&self.state);
        let mut cmd = Command::new(&self.python);
        cmd.args(["-m", "harness.cli", "gui", "--port", &self.port.to_string()])
            .current_dir(&self.root)
            .env_clear()
            .envs(&self.env)
            .stdin(if seal_line.is_some() { Stdio::piped() } else { Stdio::null() })
            .stdout(out)
            .stderr(err);
        if seal_line.is_some() {
            cmd.env("HARNESS_SEAL_STDIN", "1");
        }
        // Its own process group, so a stop reaches the workers too (Electron `detached`).
        #[cfg(unix)]
        std::os::unix::process::CommandExt::process_group(&mut cmd, 0);
        let mut gate = self.gate.0.lock().unwrap_or_else(|e| e.into_inner());
        if gate.0 {
            return Err("the app quits".into());
        }
        let mut child = marionette_client::no_window(&mut cmd).spawn().map_err(|e| format!("could not start the backend ({}): {e}", self.python.display()))?;
        let stdin = child.stdin.take();
        let slot = match slot {
            Some(slot) => {
                *slot.lock().unwrap_or_else(|e| e.into_inner()) = child;
                slot.clone()
            }
            None => Arc::new(Mutex::new(child)),
        };
        gate.1 = Some(slot.clone());
        drop(gate);
        if let (Some(mut stdin), Some(line)) = (stdin, seal_line) {
            use std::io::Write;
            let _ = stdin.write_all(line.as_bytes());
        }
        Ok(slot)
    }
}

/// Is no backend running on `state`? Each backend holds a lock on this file for its whole life
/// (`harness/backend_lifetime.py`), and the system drops the lock when the process ends.
fn lease_free(state: &Path) -> bool {
    match std::fs::OpenOptions::new().read(true).write(true).open(state.join(".backend-lifetime.lock")) {
        Ok(file) => file.try_lock().is_ok(),
        Err(e) => e.kind() == std::io::ErrorKind::NotFound,
    }
}

/// Deletes the marker of a backend that is gone. A forced stop leaves it, Windows has no other
/// stop, and there the next backend refuses to start beside it (Electron `unlinkMarkerIfOwned`).
fn clear_dead_marker(state: &Path) {
    if lease_free(state) {
        let _ = std::fs::remove_file(state.join("backend.json"));
    }
}

/// The news of the watch thread for the UI.
pub enum Watch {
    /// A new backend answers after a crash: the app reads its data again.
    Respawned,
    /// The backend stopped, and no new one runs.
    Down(String),
}

/// A backend that this app started. Drop stops its process group.
pub struct Owned {
    child: Arc<Mutex<Child>>,
    /// Set when the app stops the backend: the watch thread then starts no new one.
    stopping: Arc<AtomicBool>,
    spawn: Option<Spawn>,
}

impl Owned {
    pub fn pid(&self) -> u32 {
        self.child.lock().unwrap_or_else(|e| e.into_inner()).id()
    }

    /// Stops the backend and its workers: a stop signal to the group, then a forced stop.
    pub fn stop(&mut self) {
        self.stopping.store(true, Ordering::SeqCst);
        let mut child = self.child.lock().unwrap_or_else(|e| e.into_inner());
        stop_child(&mut child);
    }

    /// Starts the watch thread (once). `relaunch` opens the app again; it runs on that thread.
    pub fn watch(&mut self, backend: Backend, waker: rune::Waker, relaunch: fn() -> Result<(), String>) -> Receiver<Watch> {
        let (tx, rx) = std::sync::mpsc::channel();
        let Some(spawn) = self.spawn.take() else { return rx };
        let (child, stopping) = (self.child.clone(), self.stopping.clone());
        std::thread::Builder::new()
            .name("marionette-backend-watch".into())
            .spawn(move || watch_loop(&child, &stopping, &spawn, &backend, &tx, &*waker, relaunch))
            .expect("backend watch thread");
        rx
    }
}

fn stop_child(child: &mut Child) {
    if matches!(child.try_wait(), Ok(Some(_))) {
        return;
    }
    let pid = child.id();
    #[cfg(unix)]
    let _ = Command::new("/bin/kill").args(["-TERM", "--", &format!("-{pid}")]).status();
    #[cfg(windows)]
    let _ = marionette_client::no_window(Command::new("taskkill").args(["/T", "/PID", &pid.to_string()])).status();
    // Windows gives a program with no window no stop signal, so only the forced stop ends it.
    let end = Instant::now() + Duration::from_millis(if cfg!(windows) { 800 } else { 5000 });
    while Instant::now() < end {
        if matches!(child.try_wait(), Ok(Some(_))) {
            return;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    #[cfg(unix)]
    let _ = Command::new("/bin/kill").args(["-KILL", "--", &format!("-{pid}")]).status();
    #[cfg(windows)]
    let _ = marionette_client::no_window(Command::new("taskkill").args(["/T", "/F", "/PID", &pid.to_string()])).status();
    let _ = child.wait();
}

/// The file that `/api/restart` writes before the backend exits (`harness/backend_restart_signal.py`).
const RESTART_SIGNAL: &str = "backend-restart.json";
/// A signal older than this is stale (Electron `isFreshIntentionalRestartSignal`).
const SIGNAL_MAX_AGE_MS: u128 = 30_000;
/// More crashes than this in [`CRASH_WINDOW`] end the restarts (Electron `respawnTimes`).
const CRASH_LIMIT: usize = 5;
const CRASH_WINDOW: Duration = Duration::from_secs(60);

/// Is `raw` a restart signal from the last 30 s? `now_ms` is the wall clock in ms.
fn fresh_signal(raw: &str, now_ms: u128) -> bool {
    let Ok(v) = serde_json::from_str::<serde_json::Value>(raw) else { return false };
    let Some(at) = v.get("at").and_then(serde_json::Value::as_f64).filter(|a| a.is_finite() && *a > 0.0) else { return false };
    now_ms.saturating_sub(at as u128) <= SIGNAL_MAX_AGE_MS
}

/// Reads and deletes the restart signal. True when it was fresh.
fn take_signal(state: &Path) -> bool {
    let path = state.join(RESTART_SIGNAL);
    let Ok(raw) = std::fs::read_to_string(&path) else { return false };
    let _ = std::fs::remove_file(&path);
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_millis());
    fresh_signal(&raw, now)
}

/// Records a crash at `now` and drops the crashes older than the window. True when the
/// restarts must end.
fn too_many(crashes: &mut Vec<Instant>, now: Instant) -> bool {
    crashes.retain(|t| now.duration_since(*t) < CRASH_WINDOW);
    crashes.push(now);
    crashes.len() > CRASH_LIMIT
}

fn watch_loop(
    child: &Arc<Mutex<Child>>,
    stopping: &AtomicBool,
    spawn: &Spawn,
    backend: &Backend,
    tx: &Sender<Watch>,
    waker: &(dyn Fn() + Send + Sync),
    relaunch: fn() -> Result<(), String>,
) {
    let mut crashes = Vec::new();
    loop {
        std::thread::sleep(Duration::from_millis(250));
        let status = child.lock().unwrap_or_else(|e| e.into_inner()).try_wait();
        let status = match status {
            Ok(None) => continue,
            Ok(Some(s)) => s.to_string(),
            Err(e) => e.to_string(),
        };
        if stopping.load(Ordering::SeqCst) {
            return;
        }
        let send = |w: Watch| {
            let _ = tx.send(w);
            waker();
        };
        if take_signal(&spawn.state) {
            if let Err(e) = relaunch() {
                send(Watch::Down(format!("the backend stopped for a restart, and the app could not open again: {e}")));
            }
            return;
        }
        if too_many(&mut crashes, Instant::now()) {
            send(Watch::Down(format!("the backend stopped {} times in {} s ({status})", crashes.len(), CRASH_WINDOW.as_secs())));
            return;
        }
        if let Err(e) = spawn.spawn(Some(child)) {
            send(Watch::Down(e));
            return;
        }
        // The app can quit while the new backend starts: its stop then reaches the new child.
        if stopping.load(Ordering::SeqCst) {
            stop_child(&mut child.lock().unwrap_or_else(|e| e.into_inner()));
            return;
        }
        let end = Instant::now() + READY_TIMEOUT;
        let ready = loop {
            if backend.answers(Duration::from_secs(3)) {
                break true;
            }
            let gone = matches!(child.lock().unwrap_or_else(|e| e.into_inner()).try_wait(), Ok(Some(_)));
            if gone || Instant::now() >= end || stopping.load(Ordering::SeqCst) {
                break false;
            }
            std::thread::sleep(Duration::from_millis(300));
        };
        if ready {
            send(Watch::Respawned);
        } else if !stopping.load(Ordering::SeqCst) && !matches!(child.lock().unwrap_or_else(|e| e.into_inner()).try_wait(), Ok(Some(_))) {
            stop_child(&mut child.lock().unwrap_or_else(|e| e.into_inner()));
            send(Watch::Down(format!("the backend did not answer in {} s after a restart:\n{}", READY_TIMEOUT.as_secs(), tail(&spawn.log))));
            return;
        }
        // A new backend that stopped at start counts as the next crash in the loop.
    }
}

impl Drop for Owned {
    fn drop(&mut self) {
        self.stop();
    }
}

pub fn home() -> PathBuf {
    marionette_client::home().unwrap_or_default()
}

/// The state folder of the backend (Electron `resolveHarnessStateDir`).
pub fn state_dir() -> PathBuf {
    marionette_client::seal::state_dir()
}

pub(crate) fn venv_python(root: &Path) -> PathBuf {
    if cfg!(windows) { root.join(".venv").join("Scripts").join("python.exe") } else { root.join(".venv").join("bin").join("python") }
}

/// The checkout and interpreter to run, or why there is none. `env` gives the variables
/// (`MARIONETTE_CHECKOUT`, `HARNESS_CHECKOUT`, `PMHARNESS_PYTHON`).
pub fn pick(env: &HashMap<String, String>, home: &Path) -> Result<(PathBuf, PathBuf), String> {
    let (root, python) = paths(env, home);
    if !crate::setup::ready(&root, &python) {
        return Err(format!(
            "No Marionette backend runs, and no checkout to start one was found at {}. Set MARIONETTE_CHECKOUT, or relaunch to install it.",
            root.display()
        ));
    }
    Ok((root, python))
}

/// The value of a variable. An empty one counts as not set (Electron `||`).
fn var<'a>(env: &'a HashMap<String, String>, key: &str) -> Option<&'a String> {
    env.get(key).filter(|v| !v.is_empty())
}

/// The checkout that the user names.
fn named_checkout(env: &HashMap<String, String>) -> Option<&String> {
    var(env, "MARIONETTE_CHECKOUT").or_else(|| var(env, "HARNESS_CHECKOUT"))
}

/// Does `MARIONETTE_URL` name the backend to use?
pub fn names_backend() -> bool {
    std::env::var_os("MARIONETTE_URL").is_some_and(|v| !v.is_empty())
}

/// The checkout folder and its interpreter, ready or not.
fn paths(env: &HashMap<String, String>, home: &Path) -> (PathBuf, PathBuf) {
    let root = named_checkout(env).map(PathBuf::from).unwrap_or_else(|| home.join(".marionette").join("release"));
    let python = var(env, "PMHARNESS_PYTHON").map(PathBuf::from).unwrap_or_else(|| venv_python(&root));
    (root, python)
}

/// The variables that a Claude Code session gives to its child processes. An app that such a
/// session opens must not hand them to the backend: they name that session and its Anthropic
/// endpoint, and a worker then calls a wrong URL (seen 2026-12-22, HTTP 404 for each worker).
/// Empty when no such session started the app, so a proxy URL that the user sets stays.
fn session_vars(own: &HashMap<String, String>) -> Vec<String> {
    if !own.contains_key("CLAUDECODE") && !own.contains_key("CLAUDE_CODE_SESSION_ID") {
        return Vec::new();
    }
    own.keys().filter(|k| k.starts_with("CLAUDE") || k.starts_with("ANTHROPIC_")).cloned().collect()
}

/// The environment of the backend (Electron `customEnv`): the login shell variables under this
/// process's, then the values the backend needs. `HARNESS_REPO` goes, so the backend opens the
/// last project from its own state (the packaged Electron rule).
static RUN_ID: std::sync::LazyLock<String> = std::sync::LazyLock::new(token);

pub fn backend_env(
    shell: &HashMap<String, String>,
    own: &HashMap<String, String>,
    token: &str,
    state: &Path,
    root: &Path,
    python: &Path,
    parent: u32,
    home: &Path,
) -> HashMap<String, String> {
    let mut env = tools_env(shell, own, home);
    for k in ["HARNESS_REPO", "PUPPETMASTER_ONLY_ADAPTERS", "PUPPETMASTER_DISABLED_PROVIDERS", "PUPPETMASTER_STATE_DIR", "MARIONETTE_URL", "MARIONETTE_TOKEN"] {
        env.remove(k);
    }
    let path = |p: &Path| p.to_string_lossy().into_owned();
    env.insert("PYTHONUNBUFFERED".into(), "1".into());
    env.insert("HARNESS_TOKEN".into(), token.into());
    env.insert("HARNESS_STATE_DIR".into(), path(state));
    env.insert("MARIONETTE_APP_ROOT".into(), path(root));
    env.insert("HARNESS_PARENT_PID".into(), parent.to_string());
    // One id for the life of this app: the backend keeps the usage of this run over a restart.
    if var(&env, "HARNESS_APP_RUN_ID").is_none() {
        env.insert("HARNESS_APP_RUN_ID".into(), RUN_ID.clone());
    }
    env.insert("PUPPETMASTER_MODELS_PATH".into(), path(&home.join(".pmharness").join("marionette-models.json")));
    if var(&env, "PMHARNESS_PYTHON").is_none() {
        env.insert("PMHARNESS_PYTHON".into(), path(python));
    }
    env
}

/// The login shell variables under this process's, with a `PATH` that has the tools of both.
fn tools_env(shell: &HashMap<String, String>, own: &HashMap<String, String>, home: &Path) -> HashMap<String, String> {
    let mut env = shell.clone();
    env.extend(own.iter().map(|(k, v)| (k.clone(), v.clone())));
    // A Finder launch has a short PATH: the folders of the login shell that it lacks come first.
    if let (Some((_, more)), Some((key, base))) = (crate::setup::path_var(shell), crate::setup::path_var(own)) {
        let sep = if cfg!(windows) { ';' } else { ':' };
        let have: Vec<&str> = base.split(sep).collect();
        let mut path: Vec<&str> = more.split(sep).filter(|p| !p.is_empty() && !have.contains(p)).collect();
        path.extend(have.iter().filter(|p| !p.is_empty()));
        env.retain(|k, _| !k.eq_ignore_ascii_case("PATH"));
        env.insert(key.to_owned(), path.join(&sep.to_string()));
    }
    // The portable tools of the setup (Electron `reinjectPortableTools`): the backend runs git.
    let portable = crate::setup::portable_dirs(&env, home);
    if !portable.is_empty() {
        let (key, value) = crate::setup::path_var(&env).map_or(("PATH".to_owned(), String::new()), |(k, v)| (k.to_owned(), v.to_owned()));
        env.insert(key, crate::setup::join_path(&value, &portable));
    }
    env
}

/// The git calls of the app get the `PATH` of `env`, as the backend does.
fn share_git_tools(env: &HashMap<String, String>) {
    if let Some((_, path)) = crate::setup::path_var(env) {
        marionette_client::set_git_tools(crate::setup::full_path(path, "git"), path.to_owned());
    }
}

/// The same for a backend that ran already. The login shell can take seconds: it has its own thread.
pub fn find_git_tools() {
    std::thread::spawn(|| {
        let own: HashMap<String, String> = std::env::vars().collect();
        share_git_tools(&tools_env(&login_shell_env(&session_vars(&own)), &own, &home()));
    });
}

/// `windowsShellEnv`: a Windows app start has a short PATH. The user and the machine PATH of the
/// registry (`query` runs `reg query`), after the tool folders of the profile that exist.
#[cfg(any(windows, test))]
fn windows_path(env: &HashMap<String, String>, query: &dyn Fn(&str) -> String) -> String {
    let get = |k: &str| env.iter().find(|(n, _)| n.eq_ignore_ascii_case(k)).map(|(_, v)| v.clone());
    let mut dirs: Vec<String> = Vec::new();
    if let Some(home) = get("USERPROFILE").map(PathBuf::from) {
        for dir in [&[".local", "bin"][..], &[".cargo", "bin"], &["AppData", "Roaming", "npm"], &[".volta", "bin"], &["scoop", "shims"]] {
            let path = dir.iter().fold(home.clone(), |p, d| p.join(d));
            if path.is_dir() {
                dirs.push(path.to_string_lossy().into_owned());
            }
        }
    }
    for hive in ["HKCU\\Environment", "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment"] {
        dirs.extend(expand_vars(&reg_path(&query(hive)), &get).split(';').map(str::trim).filter(|p| !p.is_empty()).map(str::to_owned));
    }
    let mut seen = std::collections::HashSet::new();
    dirs.retain(|d| seen.insert(d.to_ascii_lowercase()));
    dirs.join(";")
}

/// The value of the `PATH    REG_EXPAND_SZ    ...` line of `reg query` (`parseRegQueryPath`).
#[cfg(any(windows, test))]
fn reg_path(out: &str) -> String {
    out.lines()
        .map(str::trim)
        .filter(|l| l.get(..4).is_some_and(|k| k.eq_ignore_ascii_case("path")))
        .find_map(|l| ["REG_EXPAND_SZ", "REG_SZ"].iter().find_map(|t| l.split_once(t)))
        .map(|(_, v)| v.trim().to_owned())
        .unwrap_or_default()
}

/// `%NAME%` as its value (`expandWinEnv`). An unknown name stays.
#[cfg(any(windows, test))]
fn expand_vars(text: &str, get: &dyn Fn(&str) -> Option<String>) -> String {
    let parts: Vec<&str> = text.split('%').collect();
    let mut out = String::new();
    let mut i = 0;
    while i < parts.len() {
        out.push_str(parts[i]);
        if i + 2 < parts.len() {
            match get(parts[i + 1]) {
                Some(v) if !parts[i + 1].is_empty() => {
                    out.push_str(&v);
                    i += 2;
                    continue;
                }
                _ => {}
            }
        }
        if i + 1 < parts.len() {
            out.push('%');
        }
        i += 1;
    }
    out
}

/// The variables of a login, interactive shell (Electron `loginShellEnv`): a Finder launch has
/// a short `PATH` with no Homebrew or `~/.local/bin`, and the backend runs the user's tools.
///
/// `without`: variables of this process that the shell does not get ([`session_vars`]).
fn login_shell_env(without: &[String]) -> HashMap<String, String> {
    let mut out = HashMap::new();
    #[cfg(windows)]
    {
        let env = own_vars();
        let path = windows_path(&env, &|hive| {
            let mut cmd = Command::new("reg");
            cmd.args(["query", hive, "/v", "PATH"]).stdin(Stdio::null()).stderr(Stdio::null());
            marionette_client::no_window(&mut cmd).output().map(|o| String::from_utf8_lossy(&o.stdout).into_owned()).unwrap_or_default()
        });
        if !path.is_empty() {
            out.insert("PATH".into(), path);
        }
    }
    if cfg!(windows) {
        return out;
    }
    let shell = std::env::var("SHELL").unwrap_or_else(|_| "/bin/zsh".into());
    let mark = format!("__MN_RUNE_ENV_{}__", std::process::id());
    let script = format!("printf '%s\\n' '{mark}'; /usr/bin/env; printf '%s\\n' '{mark}'");
    let mut cmd = Command::new(&shell);
    for k in without {
        cmd.env_remove(k);
    }
    let Ok(mut child) = cmd.args(["-l", "-i", "-c", &script]).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn() else {
        return out;
    };
    // A shell start file that waits for input must not hold the app: 5 s at most.
    let text = child.stdout.take().map(|o| read_marked(o, &mark, Duration::from_secs(5))).unwrap_or_default();
    let _ = child.kill();
    let _ = child.wait();
    let parts: Vec<&str> = text.split(mark.as_str()).collect();
    if parts.len() >= 3 {
        for line in parts[1].lines() {
            if let Some((k, v)) = line.split_once('=').filter(|(k, _)| !k.is_empty()) {
                out.insert(k.into(), v.into());
            }
        }
    }
    out
}

/// The output of a shell up to the second `mark`, or what came in `limit`. It does not wait for
/// the end of the output: a program that a start file left behind can hold it open.
fn read_marked(mut out: impl Read + Send + 'static, mark: &str, limit: Duration) -> String {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut buf = vec![0; 65_536];
        while let Ok(n @ 1..) = out.read(&mut buf) {
            if tx.send(buf[..n].to_vec()).is_err() {
                return;
            }
        }
    });
    let end = Instant::now() + limit;
    let (mut got, mut text) = (Vec::new(), String::new());
    // With no time left, `recv_timeout` still gives a part that waits: output with no end stops here.
    while Instant::now() < end
        && text.matches(mark).count() < 2
        && let Ok(part) = rx.recv_timeout(end.saturating_duration_since(Instant::now()))
    {
        got.extend(part);
        text = String::from_utf8_lossy(&got).into_owned();
    }
    text
}

/// The variables of this process. One that is not UTF-8 is left out (`std::env::vars` panics).
fn own_vars() -> HashMap<String, String> {
    std::env::vars_os().filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?))).collect()
}

/// 32 hex characters from the random keys of the standard library (`RandomState` seeds from
/// the system).
fn token() -> String {
    use std::hash::{BuildHasher, Hasher};
    let mut out = String::new();
    for _ in 0..2 {
        let mut h = std::collections::hash_map::RandomState::new().build_hasher();
        h.write_u128(std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0));
        out.push_str(&format!("{:016x}", h.finish()));
    }
    out
}

fn free_port() -> Result<u16, String> {
    let l = std::net::TcpListener::bind("127.0.0.1:0").map_err(|e| format!("no free port: {e}"))?;
    l.local_addr().map(|a| a.port()).map_err(|e| e.to_string())
}

/// The last lines of the backend log, for a start that failed.
fn tail(log: &Path) -> String {
    let bytes = std::fs::read(log).unwrap_or_default();
    let text = String::from_utf8_lossy(&bytes);
    let lines: Vec<&str> = text.lines().collect();
    lines[lines.len().saturating_sub(6)..].join("\n")
}

/// The news of the launch thread: a setup step (message, percent), then the result.
pub enum Launch {
    Step(String, u8),
    /// A backend that ran already.
    Found(Backend),
    Done(Result<(Backend, Owned), String>),
}

/// Why the backend update at this start failed.
static RUNTIME_NOTE: Mutex<Option<String>> = Mutex::new(None);

/// `runtimeParityFields`: the fields of an update check that say that the backend is old. True when
/// it is.
pub fn runtime_note(reply: &mut serde_json::Value) -> bool {
    let note = RUNTIME_NOTE.lock().unwrap_or_else(|p| p.into_inner());
    if let (Some(why), Some(o)) = (note.as_ref(), reply.as_object_mut()) {
        o.insert("runtimeStale".into(), true.into());
        o.insert("runtimeNote".into(), format!("The Marionette backend is older than this app -- {why}. Reconnect and start the app again to finish.").into());
        return true;
    }
    false
}

/// How long a backend that ends keeps a new one waiting. A stop takes 5 s at most, then it is forced.
const LEASE_TIMEOUT: Duration = Duration::from_secs(20);

/// The backend that runs now, else a new one when `start_one` says so. A `MARIONETTE_URL` names the
/// only one to use. A backend that does not answer but still runs is busy, or it ends with the app
/// that the person just closed: this waits for the one or the other.
pub fn attach_or_start(log: &Path, progress: &dyn Fn(&str, u8), start_one: bool) -> Launch {
    let explicit = !start_one || names_backend();
    let end = Instant::now() + LEASE_TIMEOUT;
    loop {
        match Backend::discover() {
            Ok(b) if b.answers(Duration::from_secs(3)) => {
                if start_one {
                    find_git_tools();
                }
                return Launch::Found(b);
            }
            Ok(_) if explicit => return Launch::Done(Err("the Marionette backend does not answer".into())),
            Err(e) if explicit => return Launch::Done(Err(e)),
            _ => {}
        }
        if lease_free(&state_dir()) || Instant::now() >= end {
            return Launch::Done(start(log, progress));
        }
        std::thread::sleep(Duration::from_millis(300));
    }
}

/// Starts a backend and waits until it answers. `log` gets its output. With no checkout that
/// can start one, the first-run setup makes it, and `progress` gets each step.
pub fn start(log: &Path, progress: &dyn Fn(&str, u8)) -> Result<(Backend, Owned), String> {
    let mut own = own_vars();
    let session = session_vars(&own);
    own.retain(|k, _| !session.contains(k));
    let own = own;
    let home = home();
    let (root, python) = paths(&own, &home);
    // A user interpreter (`PMHARNESS_PYTHON`) is the user's to install: no setup for it.
    let shell = login_shell_env(&session);
    if var(&own, "PMHARNESS_PYTHON").is_none() {
        let mut env = own.clone();
        if let Some(path) = shell.get("PATH") {
            let key = crate::setup::path_var(&env).map_or("PATH".to_owned(), |(k, _)| k.to_owned());
            env.insert(key, path.clone());
        }
        if !crate::setup::ready(&root, &python) {
            crate::setup::run(&root, &env, &home, progress).map_err(|e| format!("Marionette setup failed: {e}"))?;
        } else if named_checkout(&own).is_none() {
            // The app's own release checkout follows the app. A folder that the user names does not.
            if let Err(e) = crate::setup::advance(&root, &env, &home, progress) {
                eprintln!("marionette: the backend update failed, the old one starts: {e}");
                *RUNTIME_NOTE.lock().unwrap_or_else(|p| p.into_inner()) = Some(e);
            }
        }
    }
    let (root, python) = pick(&own, &home)?;
    let state = state_dir();
    let token = token();
    let port = free_port()?;
    let mut env = backend_env(&shell, &own, &token, &state, &root, &python, std::process::id(), &home);
    share_git_tools(&env);
    marionette_client::vault::inject_env(&state, &mut env);
    if let Some(dir) = log.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let spawn = Spawn { gate: &GATE, python, root, env, port, log: log.to_owned(), state };
    let child = spawn.spawn(None)?;
    let mut owned = Owned { child, stopping: Arc::new(AtomicBool::new(false)), spawn: Some(spawn) };
    let backend = Backend::new(format!("http://127.0.0.1:{port}"), token);
    let end = Instant::now() + READY_TIMEOUT;
    while Instant::now() < end {
        let status = owned.child.lock().unwrap_or_else(|e| e.into_inner()).try_wait();
        if let Ok(Some(status)) = status {
            return Err(format!("the backend stopped at start ({status}):\n{}", tail(log)));
        }
        if backend.answers(Duration::from_secs(3)) {
            return Ok((backend, owned));
        }
        std::thread::sleep(Duration::from_millis(300));
    }
    owned.stop();
    Err(format!("the backend did not answer in {} s:\n{}", READY_TIMEOUT.as_secs(), tail(log)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn map(pairs: &[(&str, &str)]) -> HashMap<String, String> {
        pairs.iter().map(|(k, v)| ((*k).into(), (*v).into())).collect()
    }

    #[test]
    fn pick_needs_a_checkout_and_its_python() {
        let dir = std::env::temp_dir().join(format!("mn-launch-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let err = pick(&map(&[("MARIONETTE_CHECKOUT", dir.to_str().unwrap())]), Path::new("/nowhere")).unwrap_err();
        assert!(err.contains("no checkout"), "{err}");
        std::fs::create_dir_all(dir.join("harness")).unwrap();
        let py = venv_python(&dir);
        std::fs::create_dir_all(py.parent().unwrap()).unwrap();
        std::fs::write(&py, "").unwrap();
        let (root, python) = pick(&map(&[("MARIONETTE_CHECKOUT", dir.to_str().unwrap())]), Path::new("/nowhere")).unwrap();
        assert_eq!((root, python), (dir.clone(), py));
        // The default checkout is the one the Electron app installs.
        let err = pick(&HashMap::new(), &dir).unwrap_err();
        assert!(err.contains(".marionette"), "{err}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_log_that_is_not_utf8_shows_its_end() {
        let log = std::env::temp_dir().join(format!("mn-tail-{}.log", std::process::id()));
        std::fs::write(&log, b"1\n2\n3\n4\n5\n6\xff\r\n7\n").unwrap();
        let end = tail(&log);
        let _ = std::fs::remove_file(&log);
        assert_eq!(end, "2\n3\n4\n5\n6\u{fffd}\n7");
    }

    #[test]
    fn an_empty_variable_counts_as_not_set() {
        let own = map(&[("MARIONETTE_CHECKOUT", ""), ("HARNESS_CHECKOUT", "/co"), ("PMHARNESS_PYTHON", ""), ("HARNESS_APP_RUN_ID", "")]);
        let (root, python) = paths(&own, Path::new("/h"));
        assert_eq!((root.as_path(), &python), (Path::new("/co"), &venv_python(Path::new("/co"))));
        let env = backend_env(&HashMap::new(), &own, "tok", Path::new("/st"), &root, &python, 42, Path::new("/h"));
        assert_eq!(env["HARNESS_APP_RUN_ID"], *RUN_ID);
        assert_eq!(env["PMHARNESS_PYTHON"], python.to_string_lossy());
    }

    #[test]
    fn the_variables_of_a_claude_session_do_not_reach_the_backend() {
        let own = map(&[("PATH", "/bin"), ("CLAUDECODE", "1"), ("CLAUDE_CODE_SESSION_ID", "s"), ("ANTHROPIC_BASE_URL", "https://api.anthropic.com")]);
        let mut gone = session_vars(&own);
        gone.sort();
        assert_eq!(gone, ["ANTHROPIC_BASE_URL", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID"]);
        // A normal start keeps the proxy URL of the user.
        assert!(session_vars(&map(&[("ANTHROPIC_BASE_URL", "https://proxy.test"), ("CLAUDE_CONFIG_DIR", "/c")])).is_empty());
    }

    #[test]
    fn env_puts_the_app_values_over_the_shell() {
        let shell = map(&[("PATH", "/shell/bin"), ("HARNESS_TOKEN", "old"), ("ONLY_SHELL", "1")]);
        let own = map(&[("PATH", "/app/bin"), ("HARNESS_REPO", "/x"), ("MARIONETTE_TOKEN", "t"), ("PUPPETMASTER_STATE_DIR", "/s")]);
        let env = backend_env(&shell, &own, "tok", Path::new("/st"), Path::new("/co"), Path::new("/co/py"), 42, Path::new("/h"));
        assert_eq!(env["PATH"], if cfg!(windows) { "/shell/bin;/app/bin" } else { "/shell/bin:/app/bin" });
        assert_eq!(env["HARNESS_APP_RUN_ID"], *RUN_ID);
        assert_eq!(env["ONLY_SHELL"], "1");
        assert_eq!(env["HARNESS_TOKEN"], "tok");
        assert_eq!(env["HARNESS_STATE_DIR"], "/st");
        assert_eq!(env["MARIONETTE_APP_ROOT"], "/co");
        assert_eq!(env["HARNESS_PARENT_PID"], "42");
        assert_eq!(env["PMHARNESS_PYTHON"], "/co/py");
        let models = Path::new("/h").join(".pmharness").join("marionette-models.json");
        assert_eq!(env["PUPPETMASTER_MODELS_PATH"], models.to_string_lossy());
        for gone in ["HARNESS_REPO", "MARIONETTE_TOKEN", "PUPPETMASTER_STATE_DIR"] {
            assert!(!env.contains_key(gone), "{gone}");
        }
    }

    #[test]
    fn the_windows_path_comes_from_the_registry() {
        let env = map(&[("SystemRoot", "C:\\Windows"), ("USERPROFILE", "/nonexistent-mn")]);
        let path = windows_path(&env, &|hive| {
            if hive.starts_with("HKCU") {
                "\r\nHKEY_CURRENT_USER\\Environment\r\n    Path    REG_EXPAND_SZ    %SystemRoot%\\u;%NOPE%\\x;C:\\100%\r\n".into()
            } else {
                "    PATH    REG_SZ    c:\\windows\\U;C:\\m\r\n".into()
            }
        });
        assert_eq!(path, "C:\\Windows\\u;%NOPE%\\x;C:\\100%;C:\\m");
        assert_eq!(windows_path(&env, &|_| String::new()), "");
    }

    /// The first run on a machine with no checkout: setup, then a backend that answers. It
    /// clones Marionette and installs it, so it runs only on request, in a scratch HOME:
    /// `env -i HOME=<scratch> HARNESS_STATE_DIR=<scratch>/state PATH=/usr/bin:/bin <test binary>
    /// --ignored first_run`.
    #[test]
    #[ignore = "network: clones Marionette and installs it"]
    fn first_run_setup_starts_a_backend() {
        let log = state_dir().join("logs").join("backend.log");
        let (backend, owned) = start(&log, &|message: &str, pct: u8| eprintln!("setup {pct:>3}% {message}")).unwrap();
        assert!(backend.answers(Duration::from_secs(3)));
        drop(owned);
        // The app opens again, two times: the marker of a stopped backend does not hold it.
        for _ in 0..2 {
            let Launch::Done(Ok((backend, owned))) = attach_or_start(&log, &|_: &str, _: u8| {}, true) else {
                panic!("the second start failed:\n{}", tail(&log));
            };
            assert!(backend.answers(Duration::from_secs(3)));
            assert!(!lease_free(&state_dir()), "a running backend holds the lock");
            drop(owned);
            eprintln!("marker after the stop: {}", state_dir().join("backend.json").exists());
        }
    }

    /// A marker goes only when no backend holds the lock of the state folder.
    #[test]
    fn a_marker_of_a_dead_backend_goes_away() {
        let dir = std::env::temp_dir().join(format!("mn-marker-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let marker = dir.join("backend.json");
        std::fs::write(&marker, "{}").unwrap();
        let lock = std::fs::File::create(dir.join(".backend-lifetime.lock")).unwrap();
        lock.lock().unwrap();
        clear_dead_marker(&dir);
        assert!(marker.exists(), "a backend runs");
        drop(lock);
        clear_dead_marker(&dir);
        assert!(!marker.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The vault secrets and the seal key of the Electron app reach a backend that this app
    /// starts. Run it in a scratch state with data in the Electron form and a test Keychain:
    /// `MARIONETTE_KEYCHAIN=<file> HARNESS_STATE_DIR=<dir> MN_EXPECT_ENV=NAME=value
    /// cargo test -p marionette-desktop -- --ignored electron_secrets`.
    #[test]
    #[ignore = "needs a scratch state, a test Keychain and a checkout"]
    fn electron_secrets_reach_a_backend() {
        let log = state_dir().join("logs").join("backend.log");
        let (backend, owned) = start(&log, &|_: &str, _: u8| {}).unwrap();
        assert!(backend.answers(Duration::from_secs(3)));
        let status = backend.get("/api/seal/status").unwrap();
        eprintln!("seal status: {status}");
        assert_eq!(status["unlocked"], true, "the backend has no seal key");
        let expect = std::env::var("MN_EXPECT_ENV").unwrap();
        let pid = owned.pid().to_string();
        let ps = Command::new("ps").args(["-E", "-ww", "-o", "command=", "-p", &pid]).output().unwrap();
        let env = String::from_utf8_lossy(&ps.stdout);
        assert!(env.split(' ').any(|w| w == expect), "the backend environment has no {}", expect.split('=').next().unwrap());
        eprintln!("backend environment has {}", expect.split('=').next().unwrap());
        drop(owned);
    }

    #[test]
    fn tokens_differ() {
        let (a, b) = (token(), token());
        assert_eq!(a.len(), 32);
        assert_ne!(a, b);
    }

    #[test]
    fn a_restart_signal_counts_for_30_s() {
        assert!(fresh_signal(r#"{"at": 1000000, "pid": 4, "reason": "api_restart"}"#, 1_030_000));
        assert!(!fresh_signal(r#"{"at": 1000000}"#, 1_030_001));
        assert!(!fresh_signal(r#"{"at": 0}"#, 10));
        assert!(!fresh_signal(r#"{"at": "x"}"#, 10));
        assert!(!fresh_signal("not json", 10));
    }

    #[test]
    fn six_crashes_in_a_minute_end_the_restarts() {
        let start = Instant::now();
        let mut crashes = Vec::new();
        for i in 0..5 {
            assert!(!too_many(&mut crashes, start + Duration::from_secs(i)));
        }
        assert!(too_many(&mut crashes, start + Duration::from_secs(5)));
        // Crashes older than the window do not count.
        let mut crashes = Vec::new();
        for i in 0..5 {
            assert!(!too_many(&mut crashes, start + Duration::from_secs(i)));
        }
        assert!(!too_many(&mut crashes, start + Duration::from_secs(61)));
    }

    #[cfg(unix)]
    static RELAUNCHED: AtomicBool = AtomicBool::new(false);
    #[cfg(unix)]
    fn fake_relaunch() -> Result<(), String> {
        RELAUNCHED.store(true, Ordering::SeqCst);
        Ok(())
    }

    /// A crash gets a new backend on the same port, and a fresh restart signal opens the app
    /// again in place of a new backend. The backend is a small Python HTTP server.
    #[cfg(unix)]
    #[test]
    fn the_watch_restarts_a_crashed_backend_and_relaunches_after_api_restart() {
        let dir = std::env::temp_dir().join(format!("mn-watch-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("harness")).unwrap();
        std::fs::write(dir.join("harness/__init__.py"), "").unwrap();
        std::fs::write(
            dir.join("harness/cli.py"),
            "import sys, http.server\n\
             port = int(sys.argv[sys.argv.index('--port') + 1])\n\
             class H(http.server.BaseHTTPRequestHandler):\n\
             \x20   def do_GET(self):\n\
             \x20       self.send_response(200); self.end_headers(); self.wfile.write(b'{}')\n\
             \x20   def log_message(self, *a): pass\n\
             http.server.ThreadingHTTPServer(('127.0.0.1', port), H).serve_forever()\n",
        )
        .unwrap();
        let env: HashMap<String, String> = std::env::vars().filter(|(k, _)| k == "PATH" || k == "HOME").collect();
        let port = free_port().unwrap();
        let python = crate::setup::full_path(env.get("PATH").map_or("", String::as_str), "python3");
        static GATE: Gate = Gate::new();
        let spawn = Spawn { gate: &GATE, python, root: dir.clone(), env, port, log: dir.join("backend.log"), state: dir.clone() };
        let mut owned = Owned { child: spawn.spawn(None).unwrap(), stopping: Arc::new(AtomicBool::new(false)), spawn: Some(spawn) };
        let backend = Backend::new(format!("http://127.0.0.1:{port}"), "t");
        let ready = |b: &Backend| (0..100).any(|_| b.answers(Duration::from_secs(1)) || { std::thread::sleep(Duration::from_millis(100)); false });
        assert!(ready(&backend));
        let rx = owned.watch(backend.clone(), Arc::new(|| {}), fake_relaunch);
        let kill = |pid: u32| Command::new("/bin/kill").args(["-KILL", &pid.to_string()]).status().unwrap();

        let first = owned.pid();
        kill(first);
        match rx.recv_timeout(Duration::from_secs(30)) {
            Ok(Watch::Respawned) => {}
            Ok(Watch::Down(e)) => panic!("down: {e}"),
            Err(e) => panic!("no news: {e}"),
        }
        assert_ne!(owned.pid(), first);
        assert!(backend.answers(Duration::from_secs(2)), "the new backend answers on the same port with the same client");

        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis();
        std::fs::write(dir.join(RESTART_SIGNAL), format!(r#"{{"at": {now}, "pid": 1, "reason": "api_restart"}}"#)).unwrap();
        kill(owned.pid());
        let end = Instant::now() + Duration::from_secs(10);
        while !RELAUNCHED.load(Ordering::SeqCst) && Instant::now() < end {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(RELAUNCHED.load(Ordering::SeqCst), "a fresh signal opens the app again");
        assert!(!dir.join(RESTART_SIGNAL).exists(), "the signal is used once");
        assert!(rx.recv_timeout(Duration::from_millis(500)).is_err(), "no new backend after the signal");
        owned.stop();
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// A quit in a cold start: the app has no `Owned` yet.
    #[cfg(unix)]
    #[test]
    fn a_quit_stops_a_backend_that_starts_and_no_new_one_starts() {
        let dir = std::env::temp_dir().join(format!("mn-quit-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("harness")).unwrap();
        std::fs::write(dir.join("harness/__init__.py"), "").unwrap();
        std::fs::write(dir.join("harness/cli.py"), "import time\ntime.sleep(60)\n").unwrap();
        static GATE: Gate = Gate::new();
        let python = crate::setup::full_path(&std::env::var("PATH").unwrap(), "python3");
        let spawn = Spawn { gate: &GATE, python, root: dir.clone(), env: HashMap::new(), port: 1, log: dir.join("backend.log"), state: dir.clone() };
        let child = spawn.spawn(None).unwrap();
        assert!(matches!(child.lock().unwrap().try_wait(), Ok(None)));
        GATE.quit();
        assert!(matches!(child.lock().unwrap().try_wait(), Ok(Some(_))));
        assert!(spawn.spawn(None).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// A start file left a program that holds the output, the output is larger than a pipe, and
    /// one value is not UTF-8.
    #[cfg(unix)]
    #[test]
    fn the_shell_output_ends_at_the_second_mark() {
        let script = r"sleep 20 & echo MARK; printf 'BAD=\377\n'; head -c 200000 /dev/zero | tr '\0' x; echo; echo MARK";
        let mut cmd = Command::new("/bin/sh");
        std::os::unix::process::CommandExt::process_group(&mut cmd, 0);
        let mut child = cmd.args(["-c", script]).stdout(Stdio::piped()).spawn().unwrap();
        let start = Instant::now();
        let text = read_marked(child.stdout.take().unwrap(), "MARK", Duration::from_secs(10));
        let took = start.elapsed();
        let _ = Command::new("/bin/kill").args(["-KILL", "--", &format!("-{}", child.id())]).status();
        let _ = child.wait();
        assert!(took < Duration::from_secs(10), "{took:?}");
        assert_eq!(text.matches("MARK").count(), 2);
        assert!(text.contains("BAD=\u{fffd}\n") && text.len() > 200_000);
    }

    #[test]
    fn shell_output_with_no_end_stops_at_the_limit() {
        struct Endless;
        impl Read for Endless {
            fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
                buf.fill(b'x');
                Ok(buf.len())
            }
        }
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || tx.send(read_marked(Endless, "MARK", Duration::from_millis(10)).len()));
        assert!(rx.recv_timeout(Duration::from_secs(10)).is_ok());
    }
}
