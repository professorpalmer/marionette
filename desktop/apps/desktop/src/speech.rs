//! On-device dictation (Electron `speech-bridge.cjs`).
//!
//! The dictation steps (`mn_access::voice`) record the microphone and send 16 kHz PCM chunks
//! here. A helper turns them into text, and this bridge forwards its JSON lines as events:
//! - `speech-macos` (`native/speech-macos.swift`, SpeechAnalyzer) on Apple silicon with macOS 26,
//! - `speech-local` (`apps/speech`) on each other computer. It needs a model file, which the user
//!   downloads one time (`speech_model.rs`, `voice.download`).
//!
//! The bridge calls (`/bridge/desktop/voice.<call>`):
//! - `voice.status`, `voice.requestMicrophone` and `voice.start` are `Action::Post`: [`take_post`]
//!   answers them on a thread, and the reply comes back as `Ev::Posted`, as a backend post does.
//! - `voice.write`, `voice.stop` and `voice.cancel` are `Action::PostOnly`, in order and with no
//!   reply (Electron `ipcMain.on`). [`take_post_only`] runs them at once. The body of
//!   `voice.write` is `{"args": [id, "<base64 PCM>"]}`.
//!
//! Push events: each helper line, and the end of the helper, goes into a queue with the session
//! id (`{id, type, ...}`, the Electron `voice:event` payload). [`sync`] moves the queue to the end
//! of the array in `shell.local[mn_access::voice::EVENTS]` in each app poll, and the dictation
//! steps take the array. This is the pattern of `shell.local[UPDATE_PROGRESS]` (`update.rs`), with
//! an array, because several events can come between two polls.
//!
//! A parity run (`MARIONETTE_FIXTURES` set) never reaches the bridge: the fixtures answer.

use std::collections::HashMap;
use std::ffi::OsString;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::Sender;
use std::sync::{Arc, LazyLock, Mutex};
use std::time::Duration;

use marionette_ui::Shell;
use rune::Waker;
use serde_json::{Value, json};

use crate::net::Ev;

const STATUS: &str = "/bridge/desktop/voice.status";
const MICROPHONE: &str = "/bridge/desktop/voice.requestMicrophone";
const START: &str = "/bridge/desktop/voice.start";
const WRITE: &str = "/bridge/desktop/voice.write";
const STOP: &str = "/bridge/desktop/voice.stop";
const CANCEL: &str = "/bridge/desktop/voice.cancel";
const DOWNLOAD: &str = "/bridge/desktop/voice.download";

/// `MAX_CHUNK_BYTES`: a larger chunk is dropped.
pub const MAX_CHUNK_BYTES: usize = 64 * 1024;

/// `LOCALE_PATTERN`: `^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*$`.
pub fn locale_ok(locale: &str) -> bool {
    let mut parts = locale.split(['-', '_']);
    let first = parts.next().unwrap_or("");
    (2..=3).contains(&first.len())
        && first.chars().all(|c| c.is_ascii_alphabetic())
        && parts.all(|p| (2..=8).contains(&p.len()) && p.chars().all(|c| c.is_ascii_alphanumeric()))
}

/// `macMajor`: Darwin 25 is macOS 26.
pub fn mac_major(darwin_release: &str) -> u32 {
    darwin_release.split('.').next().and_then(|d| d.trim().parse::<u32>().ok()).map_or(0, |d| d + 1)
}

/// The Darwin release of this Mac (`os.release()`), from `uname -r`.
fn darwin_release() -> String {
    static RELEASE: LazyLock<String> = LazyLock::new(|| {
        Command::new("/usr/bin/uname")
            .arg("-r")
            .output()
            .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_owned())
            .unwrap_or_default()
    });
    RELEASE.clone()
}

/// The helper of a computer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Engine {
    Apple,
    Local,
}

impl Engine {
    fn of(platform: &str, arch: &str, release: &str) -> Engine {
        if platform == "macos" && arch == "aarch64" && mac_major(release) >= 26 { Engine::Apple } else { Engine::Local }
    }

    fn name(self) -> &'static str {
        match self {
            Engine::Apple => "macos",
            Engine::Local => "local",
        }
    }

    /// The helper of this computer. `speech-local` is beside the app.
    fn find(self) -> Result<PathBuf, String> {
        if self == Engine::Apple {
            return crate::native::helper(&crate::native::SPEECH);
        }
        let exe = std::env::current_exe().map_err(|e| e.to_string())?.with_file_name(format!("speech-local{}", std::env::consts::EXE_SUFFIX));
        if exe.is_file() { Ok(exe) } else { Err("This build does not include the dictation helper.".into()) }
    }
}

/// One running helper.
struct Session {
    child: Arc<Mutex<Child>>,
    /// The chunks for the writer thread. The helper can read slowly, and the window does not wait.
    /// Its end is the end of the helper input.
    stdin: Option<Sender<Vec<u8>>>,
}

/// The sessions, the event queue and how to find the helper.
pub struct Bridge {
    sessions: Mutex<HashMap<String, Session>>,
    events: Mutex<Vec<Value>>,
    waker: Mutex<Option<Waker>>,
    engine: Engine,
    /// The helper path. Tests give a fixed one; the app compiles or finds it (`native::helper`).
    find: Box<dyn Fn() -> Result<PathBuf, String> + Send + Sync>,
    /// The helper that [`Bridge::helper`] found, so the compile runs once.
    found: Mutex<Option<PathBuf>>,
}

static BRIDGE: LazyLock<Bridge> = LazyLock::new(|| {
    let release = if cfg!(target_os = "macos") { darwin_release() } else { String::new() };
    let engine = Engine::of(std::env::consts::OS, std::env::consts::ARCH, &release);
    Bridge::new(engine, Box::new(move || engine.find()))
});

impl Bridge {
    pub fn new(engine: Engine, find: Box<dyn Fn() -> Result<PathBuf, String> + Send + Sync>) -> Bridge {
        Bridge { sessions: Mutex::default(), events: Mutex::default(), waker: Mutex::default(), engine, find, found: Mutex::default() }
    }

    /// The helper, found or compiled once. A failure is tried again at the next call.
    fn helper(&self) -> Result<PathBuf, String> {
        let mut found = self.found.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(p) = found.as_ref() {
            return Ok(p.clone());
        }
        let p = (self.find)()?;
        *found = Some(p.clone());
        Ok(p)
    }

    fn push(&self, event: Value) {
        self.events.lock().unwrap_or_else(|e| e.into_inner()).push(event);
        if let Some(w) = self.waker.lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
            w();
        }
    }

    /// The events since the last call, oldest first.
    pub fn take_events(&self) -> Vec<Value> {
        std::mem::take(&mut *self.events.lock().unwrap_or_else(|e| e.into_inner()))
    }

    /// `status`. `model` is `missing` when only the download is left to do.
    pub fn status(&self) -> Value {
        let reason = self.helper().err();
        let missing = reason.is_none() && self.engine == Engine::Local && crate::speech_model::file().is_none();
        json!({
            "engine": self.engine.name(),
            "available": reason.is_none() && !missing,
            "reason": reason,
            "model": missing.then_some("missing"),
            "microphone": mn_access::mic::permission(),
        })
    }

    /// `requestMicrophone`: the OS asks only when the state is not decided.
    pub fn request_microphone(&self) -> Value {
        let current = mn_access::mic::permission();
        match current {
            "granted" => json!({"granted": true, "status": current}),
            "denied" | "restricted" => json!({"granted": false, "status": current}),
            _ => {
                let granted = mn_access::mic::request_permission();
                json!({"granted": granted, "status": mn_access::mic::permission()})
            }
        }
    }

    /// `start`: a new helper for `{locale}`. Each session of the window ends first.
    pub fn start(&self, payload: &Value) -> Value {
        let mut args = Vec::new();
        if self.engine == Engine::Local {
            match crate::speech_model::file() {
                Some(model) => args = vec!["--model".into(), model.into_os_string()],
                None => return json!({"ok": false, "code": "model_missing", "error": "The speech model is not on this computer."}),
            }
        }
        self.start_helper(payload, args)
    }

    /// The part of `start` after the model check.
    fn start_helper(&self, payload: &Value, mut args: Vec<OsString>) -> Value {
        let locale = payload.get("locale").and_then(Value::as_str).filter(|l| !l.is_empty()).unwrap_or("en-US").to_owned();
        if !locale_ok(&locale) {
            return json!({"ok": false, "code": "invalid_locale", "error": format!("Unknown language {locale}.")});
        }
        let exe = match self.helper() {
            Ok(p) => p,
            Err(e) => return json!({"ok": false, "code": "helper_missing", "error": e}),
        };
        // This app has one window: each session of it ends.
        self.stop_all();
        let id = new_id();
        args.extend(["--locale".into(), locale.into()]);
        let mut command = Command::new(&exe);
        #[cfg(windows)]
        std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000);
        let mut child = match command.args(args).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn() {
            Ok(c) => c,
            Err(e) => {
                // Electron: the child `error` event comes after the start reply.
                self.push(json!({"id": id, "type": "error", "code": "spawn_failed", "message": e.to_string()}));
                return json!({"ok": true, "id": id});
            }
        };
        let (stdin, stdout, stderr) = (child.stdin.take(), child.stdout.take(), child.stderr.take());
        let child = Arc::new(Mutex::new(child));
        self.sessions.lock().unwrap_or_else(|e| e.into_inner()).insert(id.clone(), Session { child: child.clone(), stdin: stdin.map(writer) });
        let tail = Arc::new(Mutex::new(String::new()));
        if let Some(mut err) = stderr {
            let tail = tail.clone();
            let _ = std::thread::Builder::new().name("marionette-speech-err".into()).spawn(move || {
                let mut buf = [0u8; 4096];
                while let Ok(n) = err.read(&mut buf) {
                    if n == 0 {
                        break;
                    }
                    let mut t = tail.lock().unwrap_or_else(|e| e.into_inner());
                    t.push_str(&String::from_utf8_lossy(&buf[..n]));
                    // The last 2000 characters (`slice(-2000)`).
                    let n = t.chars().count();
                    if n > 2000 {
                        *t = t.chars().skip(n - 2000).collect();
                    }
                }
            });
        }
        let me: &'static Bridge = self.as_static();
        let session = id.clone();
        let _ = std::thread::Builder::new().name("marionette-speech".into()).spawn(move || {
            if let Some(out) = stdout {
                for line in BufReader::new(out).lines() {
                    let Ok(line) = line else { break };
                    let line = line.trim();
                    if line.is_empty() {
                        continue;
                    }
                    // A line that is not a JSON object is helper noise, not an event.
                    if let Ok(Value::Object(mut map)) = serde_json::from_str::<Value>(line) {
                        let mut event = serde_json::Map::new();
                        event.insert("id".into(), json!(session));
                        event.append(&mut map);
                        me.push(Value::Object(event));
                    }
                }
            }
            // The output ended: the helper exits.
            let status = loop {
                match child.lock().unwrap_or_else(|e| e.into_inner()).try_wait() {
                    Ok(Some(s)) => break Some(s),
                    Ok(None) => {}
                    Err(_) => break None,
                }
                std::thread::sleep(Duration::from_millis(20));
            };
            me.sessions.lock().unwrap_or_else(|e| e.into_inner()).remove(&session);
            // Give the stderr reader a moment to take the last text.
            std::thread::sleep(Duration::from_millis(20));
            let stderr = tail.lock().unwrap_or_else(|e| e.into_inner()).trim().to_owned();
            let (code, signal) = exit_parts(status);
            let mut event = json!({"id": session, "type": "exit", "code": code, "signal": signal});
            if !stderr.is_empty() {
                event["stderr"] = json!(stderr);
            }
            me.push(event);
        });
        json!({"ok": true, "id": id})
    }

    /// A `'static` view of a bridge that lives for the process (the app bridge, or a leaked test
    /// bridge).
    fn as_static(&self) -> &'static Bridge {
        // SAFETY: each `Bridge` that starts a helper is `BRIDGE` (a static) or a test bridge that
        // the test leaks with `Box::leak`, so it lives to the end of the process.
        unsafe { &*(self as *const Bridge) }
    }

    /// `write`: drops an empty chunk, a chunk over 64 KB, and a chunk with an odd length.
    pub fn write(&self, id: &str, bytes: &[u8]) {
        if bytes.is_empty() || bytes.len() > MAX_CHUNK_BYTES || bytes.len() % 2 != 0 {
            return;
        }
        let mut sessions = self.sessions.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(stdin) = sessions.get(id).and_then(|s| s.stdin.as_ref())
            && stdin.send(bytes.to_vec()).is_err()
        {
            // The helper takes no more input: the exit event tells the rest.
            sessions.get_mut(id).map(|s| s.stdin.take());
        }
    }

    /// `stop` (`kill` false: end of input, the helper finishes) and `cancel` (`kill` true).
    pub fn end(&self, id: &str, kill: bool) {
        let mut sessions = self.sessions.lock().unwrap_or_else(|e| e.into_inner());
        let Some(s) = sessions.get_mut(id) else { return };
        if kill {
            let _ = s.child.lock().unwrap_or_else(|e| e.into_inner()).kill();
        } else {
            s.stdin.take();
        }
    }

    /// `stopAll`: on quit.
    pub fn stop_all(&self) {
        let ids: Vec<String> = self.sessions.lock().unwrap_or_else(|e| e.into_inner()).keys().cloned().collect();
        for id in ids {
            self.end(&id, true);
        }
    }
}

/// Writes each chunk to the helper on a thread, until the sender goes away or the helper ends.
fn writer(mut stdin: ChildStdin) -> Sender<Vec<u8>> {
    let (tx, rx) = std::sync::mpsc::channel::<Vec<u8>>();
    let _ = std::thread::Builder::new().name("marionette-speech-in".into()).spawn(move || {
        for chunk in rx {
            if stdin.write_all(&chunk).is_err() {
                break;
            }
        }
    });
    tx
}

/// The exit code and the signal name of a helper end.
fn exit_parts(status: Option<std::process::ExitStatus>) -> (Value, Value) {
    let Some(s) = status else { return (Value::Null, Value::Null) };
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;
        if let Some(sig) = s.signal() {
            let name = match sig {
                9 => "SIGKILL".to_owned(),
                15 => "SIGTERM".to_owned(),
                n => format!("SIG{n}"),
            };
            return (Value::Null, json!(name));
        }
    }
    (s.code().map_or(Value::Null, |c| json!(c)), Value::Null)
}

/// `voice-<time base 36>-<6 random characters>`.
fn new_id() -> String {
    let ms = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_millis()).unwrap_or(0);
    let mut n = ms;
    let mut time = String::new();
    loop {
        time.insert(0, char::from_digit((n % 36) as u32, 36).unwrap_or('0'));
        n /= 36;
        if n == 0 {
            break;
        }
    }
    let mut seed = [0u8; 6];
    if std::fs::File::open("/dev/urandom").and_then(|mut f| f.read_exact(&mut seed)).is_err() {
        // Windows has no `/dev/urandom`. Each `RandomState` has keys of its own, from the system's
        // random source, so two ids of one millisecond differ.
        use std::hash::{BuildHasher, Hasher};
        let mut h = std::collections::hash_map::RandomState::new().build_hasher();
        h.write_u128(ms);
        seed = h.finish().to_le_bytes()[..6].try_into().unwrap_or([0; 6]);
    }
    let rand: String = seed.iter().map(|b| char::from_digit(u32::from(*b) % 36, 36).unwrap_or('0')).collect();
    format!("voice-{time}-{rand}")
}

/// Decodes standard base64 (with or without padding). None for a bad character.
pub fn base64_decode(text: &str) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(text.len() / 4 * 3);
    let (mut acc, mut bits) = (0u32, 0u32);
    for c in text.bytes() {
        let v = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            b'=' => break,
            _ => return None,
        };
        acc = (acc << 6) | u32::from(v);
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    Some(out)
}

/// The first `args` entry of a bridge body (`{"args": [...]}`).
fn arg(body: &Value, i: usize) -> Option<&Value> {
    body.get("args").and_then(Value::as_array).and_then(|a| a.get(i))
}

/// No bridge in a parity run: the calls take the normal post path, and the bridge of
/// `marionette_client` answers "not available", so dictation uses whisper.
fn on() -> bool {
    std::env::var_os("MARIONETTE_FIXTURES").is_none()
}

/// The seam in `Host::act` (`Action::Post`): answers `voice.status`, `voice.requestMicrophone` and
/// `voice.start` on a thread. True when it took the post.
pub fn take_post(h: &mut crate::host::Host, path: &str, body: &Value) -> bool {
    if !on() || ![STATUS, MICROPHONE, START].contains(&path) {
        return false;
    }
    *BRIDGE.waker.lock().unwrap_or_else(|e| e.into_inner()) = h.waker.clone();
    let (path, body, evs) = (path.to_owned(), body.clone(), h.ev_tx.clone());
    let waker = h.waker.clone();
    if !answer_on_thread(path.clone(), body, evs, waker) {
        return false;
    }
    h.shell.posting.insert(path);
    true
}

fn answer_on_thread(path: String, body: Value, evs: Sender<Ev>, waker: Option<Waker>) -> bool {
    let spawned = std::thread::Builder::new().name("marionette-voice".into()).spawn(move || {
        let reply = match path.as_str() {
            STATUS => BRIDGE.status(),
            MICROPHONE => BRIDGE.request_microphone(),
            _ => BRIDGE.start(arg(&body, 0).unwrap_or(&Value::Null)),
        };
        let _ = evs.send(Ev::Posted(path, Ok(reply)));
        if let Some(w) = &waker {
            w();
        }
    });
    spawned.is_ok()
}

/// The seam in `Host::act` (`Action::PostOnly`): `voice.write`, `voice.stop`, `voice.cancel` and
/// `voice.download`. True when it took the post.
pub fn take_post_only(h: &crate::host::Host, path: &str, body: &Value) -> bool {
    if !on() || ![WRITE, STOP, CANCEL, DOWNLOAD].contains(&path) {
        return false;
    }
    if path == DOWNLOAD {
        crate::speech_model::download(h.waker.clone());
        return true;
    }
    let id = arg(body, 0).and_then(Value::as_str).unwrap_or_default();
    match path {
        WRITE => {
            if let Some(bytes) = arg(body, 1).and_then(Value::as_str).and_then(base64_decode) {
                BRIDGE.write(id, &bytes);
            }
        }
        STOP => BRIDGE.end(id, false),
        _ => BRIDGE.end(id, true),
    }
    true
}

/// Runs in each app poll: moves the new helper events to `shell.local[EVENTS]`. True when it
/// changed the shell.
pub fn sync(shell: &mut Shell) -> bool {
    let changed = crate::speech_model::sync(shell);
    let new = BRIDGE.take_events();
    if new.is_empty() {
        return changed;
    }
    let key = mn_access::voice::EVENTS;
    let mut all = match shell.local.remove(key) {
        Some(Value::Array(a)) => a,
        _ => Vec::new(),
    };
    all.extend(new);
    shell.local.insert(key.into(), Value::Array(all));
    true
}

/// Ends each helper (Electron `stopAll` at quit).
pub fn stop_all() {
    if on() {
        BRIDGE.stop_all();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn locales_follow_the_electron_pattern() {
        for ok in ["en-US", "en", "fra", "zh_Hans_CN", "de-CH-1996"] {
            assert!(locale_ok(ok), "{ok}");
        }
        for bad in ["", "e", "english", "en-", "en-US;rm", "en US", "1n-US", "en-ABCDEFGHI"] {
            assert!(!locale_ok(bad), "{bad}");
        }
    }

    #[test]
    fn darwin_25_is_macos_26() {
        assert_eq!(mac_major("25.4.0"), 26);
        assert_eq!(mac_major("24.6.0"), 25);
        assert_eq!(mac_major(""), 0);
        assert_eq!(Engine::of("macos", "aarch64", "25.4.0"), Engine::Apple);
        assert_eq!(Engine::of("macos", "aarch64", "24.0.0"), Engine::Local);
        assert_eq!(Engine::of("macos", "x86_64", "25.4.0"), Engine::Local);
        assert_eq!(Engine::of("windows", "x86_64", ""), Engine::Local);
    }

    #[test]
    fn base64_round_trips_the_pcm_encoder() {
        let samples = [1i16, 32767, -32768, 0, 12345];
        let text = mn_access::mic::pcm16_base64(&samples);
        let bytes = base64_decode(&text).unwrap();
        let back: Vec<i16> = bytes.chunks(2).map(|c| i16::from_le_bytes([c[0], c[1]])).collect();
        assert_eq!(back, samples);
        assert_eq!(base64_decode("AQ=="), Some(vec![1]));
        assert_eq!(base64_decode("A*"), None);
    }

    #[test]
    fn ids_have_the_electron_shape() {
        let id = new_id();
        let parts: Vec<&str> = id.split('-').collect();
        assert_eq!(parts.len(), 3, "{id}");
        assert_eq!(parts[0], "voice");
        assert_eq!(parts[2].len(), 6);
        assert_ne!(new_id(), new_id());
    }

    /// A stand-in helper (a shell script) prints JSON lines, reads stdin to its end, and exits.
    /// The bridge forwards each line with the session id, drops noise, and ends with `exit`.
    #[cfg(unix)]
    #[test]
    fn helper_lines_become_events() {
        let dir = std::env::temp_dir().join(format!("mn-speech-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let script = dir.join("fake-helper");
        std::fs::write(
            &script,
            "#!/bin/sh\necho '{\"type\":\"ready\"}'\necho 'noise'\nn=$(wc -c)\necho \"{\\\"type\\\":\\\"done\\\",\\\"text\\\":\\\"$n bytes\\\"}\"\necho oops >&2\nexit 3\n",
        )
        .unwrap();
        std::fs::set_permissions(&script, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
        let path = script.clone();
        let bridge: &'static Bridge = Box::leak(Box::new(Bridge::new(Engine::Apple, Box::new(move || Ok(path.clone())))));
        let reply = bridge.start_helper(&json!({"locale": "en-US"}), Vec::new());
        let id = reply["id"].as_str().unwrap().to_owned();
        bridge.write(&id, &[1, 2, 3, 4]);
        bridge.write(&id, &[1, 2, 3]);
        bridge.write(&id, &vec![0; MAX_CHUNK_BYTES + 2]);
        bridge.end(&id, false);
        let mut events = Vec::new();
        // The first start of a new executable can wait some seconds while macOS checks it.
        for _ in 0..1000 {
            events.extend(bridge.take_events());
            if events.iter().any(|e| e["type"] == "exit") {
                break;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let types: Vec<&str> = events.iter().filter_map(|e| e["type"].as_str()).collect();
        assert_eq!(types, ["ready", "done", "exit"], "{events:?}");
        assert!(events.iter().all(|e| e["id"] == id.as_str()));
        assert_eq!(events[1]["text"].as_str().unwrap().trim(), "4 bytes");
        assert_eq!(events[2]["code"], 3);
        assert_eq!(events[2]["stderr"], "oops");
        assert_eq!(bridge.start_helper(&json!({"locale": "bad locale"}), Vec::new())["code"], "invalid_locale");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The real helper on a spoken recording (`cargo test -p marionette-desktop -- --ignored
    /// speech_helper_transcribes_a_recording`). `say` makes the speech, `afconvert` makes 16 kHz
    /// mono 16-bit PCM, and the bridge sends it in 4096-byte chunks, as the dictation steps do. No
    /// microphone opens.
    #[cfg(target_os = "macos")]
    #[test]
    #[ignore]
    fn speech_helper_transcribes_a_recording() {
        let dir = std::env::temp_dir().join(format!("mn-speech-live-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let aiff = dir.join("speech.aiff");
        let raw = dir.join("speech.raw");
        let words = "The quick brown fox jumps over the lazy dog";
        assert!(Command::new("/usr/bin/say").arg("-o").arg(&aiff).arg(words).status().unwrap().success());
        assert!(
            Command::new("/usr/bin/afconvert")
                .args(["-f", "WAVE", "-d", "LEI16@16000", "-c", "1"])
                .arg(&aiff)
                .arg(dir.join("speech.wav"))
                .status()
                .unwrap()
                .success()
        );
        // The WAVE data chunk is the raw PCM.
        let wav = std::fs::read(dir.join("speech.wav")).unwrap();
        let at = wav.windows(4).position(|w| w == b"data").expect("data chunk");
        let pcm = &wav[at + 8..];
        std::fs::write(&raw, pcm).unwrap();
        let cache = dir.join("native");
        let bridge: &'static Bridge =
            Box::leak(Box::new(Bridge::new(Engine::Apple, Box::new(move || crate::native::compile_cached(&crate::native::SPEECH, &cache)))));
        let status = bridge.status();
        eprintln!("status: {status}");
        assert_eq!(status["available"], true, "{status}");
        let reply = bridge.start(&json!({"locale": "en-US"}));
        eprintln!("start: {reply}");
        let id = reply["id"].as_str().unwrap().to_owned();
        for chunk in pcm.chunks(4096) {
            bridge.write(&id, chunk);
        }
        bridge.end(&id, false);
        let mut events = Vec::new();
        for _ in 0..1500 {
            let new = bridge.take_events();
            for e in &new {
                eprintln!("event: {e}");
            }
            events.extend(new);
            if events.iter().any(|e| e["type"] == "exit") {
                break;
            }
            std::thread::sleep(Duration::from_millis(40));
        }
        let done = events.iter().find(|e| e["type"] == "done").expect("a done event").clone();
        let text = done["text"].as_str().unwrap().to_lowercase();
        for w in ["quick", "brown", "fox", "lazy", "dog"] {
            assert!(text.contains(w), "{text}");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }
}
