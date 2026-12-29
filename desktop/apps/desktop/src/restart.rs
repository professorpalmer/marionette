//! Two desktop calls that need the app process: `restart` (Electron `persistAndRelaunch`) and
//! `updates.openReleases` (Electron `updates:openReleases`).
//!
//! `restart` saves the open session (`POST /api/session/persist`), starts a helper that opens the
//! app again after this process ends, and quits. The quit stops a backend that this app started,
//! so the new app starts a fresh one, as Electron relaunches the backend with the renderer.
//!
//! A parity run (`MARIONETTE_FIXTURES` set) never reaches this module: the fixtures answer.

use std::sync::atomic::{AtomicBool, Ordering};

use rune::Tx;
use serde_json::{Value, json};

use crate::net::Ev;

const RESTART: &str = "/bridge/desktop/restart";
const OPEN_RELEASES: &str = "/bridge/desktop/updates.openReleases";
/// The releases of this client when the build has no feed (Electron `${REPO_HTML_URL}/releases/latest`).
const RELEASES_URL: &str = "https://github.com/professorpalmer/marionette/releases/latest";

/// Set after a relaunch helper started: the next [`sync`] quits the app.
static QUIT: AtomicBool = AtomicBool::new(false);
/// Electron `restarting`: a second restart while one runs is refused.
static RESTARTING: AtomicBool = AtomicBool::new(false);

/// The seam in `Host::act` (`Action::Post` with `stored` true, `Action::PostOnly` with false).
/// True when it took the post. A stored post shows in flight, and its reply comes as `Ev::Posted`.
pub fn take_post(h: &mut crate::host::Host, path: &str, stored: bool) -> bool {
    if (path != RESTART && path != OPEN_RELEASES) || std::env::var_os("MARIONETTE_FIXTURES").is_some() {
        return false;
    }
    let (path, evs, waker, backend) = (path.to_owned(), h.ev_tx.clone(), h.waker.clone(), h.backend.clone());
    if stored {
        h.shell.posting.insert(path.clone());
    }
    std::thread::spawn(move || {
        let reply = if path == RESTART { restart(backend.as_ref()) } else { Value::Bool(crate::host::open_url(&mn_updater::feed::release_page().unwrap_or_else(|| RELEASES_URL.to_owned()))) };
        if stored {
            let _ = evs.send(Ev::Posted(path, Ok(reply)));
        }
        if let Some(w) = &waker {
            w();
        }
    });
    true
}

/// Runs in each poll of the app: quits after a restart started its helper.
pub fn sync(tx: &mut Tx) {
    if QUIT.swap(false, Ordering::SeqCst) {
        tx.quit();
    }
}

fn restart(backend: Option<&marionette_client::Backend>) -> Value {
    if RESTARTING.swap(true, Ordering::SeqCst) {
        return json!({"ok": false, "error": "relaunch already in progress"});
    }
    // An older backend has no persist route: it saves each turn.
    if let Some(b) = backend {
        let _ = b.post("/api/session/persist", &json!({}));
    }
    match spawn_relaunch() {
        Ok(()) => {
            QUIT.store(true, Ordering::SeqCst);
            json!({"ok": true, "relaunching": true})
        }
        Err(e) => {
            RESTARTING.store(false, Ordering::SeqCst);
            json!({"ok": false, "error": e})
        }
    }
}

/// Opens the app again after the backend stopped for `/api/restart` (Electron
/// `relaunchMarionette`): the backend is gone, so no save goes to it. Runs on the backend watch
/// thread.
pub fn relaunch() -> Result<(), String> {
    if RESTARTING.swap(true, Ordering::SeqCst) {
        return Ok(());
    }
    match spawn_relaunch() {
        Ok(()) => {
            QUIT.store(true, Ordering::SeqCst);
            Ok(())
        }
        Err(e) => {
            RESTARTING.store(false, Ordering::SeqCst);
            Err(e)
        }
    }
}

/// Starts a detached helper that opens this app again after this process ends. An app bundle
/// opens through Launch Services (`mn_updater::mac::spawn_relaunch`). A bare binary runs again
/// with the same arguments.
fn spawn_relaunch() -> Result<(), String> {
    let exe = std::env::current_exe().map_err(|e| format!("could not find this executable: {e}"))?;
    #[cfg(target_os = "macos")]
    if let Some(app) = mn_updater::mac::bundle_root_from_exe(&exe.canonicalize().unwrap_or_else(|_| exe.clone())) {
        return mn_updater::mac::spawn_relaunch(&app, false);
    }
    // An AppImage runs from a mount that goes with this process: the file itself starts again.
    #[cfg(target_os = "linux")]
    if let Ok(Some(app)) = mn_updater::platform::running() {
        return mn_updater::platform::relaunch(&app, false);
    }
    spawn_exe_again(&exe)
}

/// Waits until process `$1` ends, then runs `$2` with the other arguments.
#[cfg(unix)]
const AGAIN_SCRIPT: &str = r#"pid="$1"
shift
i=0
while /bin/kill -0 "$pid" 2>/dev/null; do
    i=$((i + 1))
    if [ "$i" -ge 600 ]; then
        exit 0
    fi
    sleep 0.05
done
exec "$@"
"#;

#[cfg(unix)]
fn spawn_exe_again(exe: &std::path::Path) -> Result<(), String> {
    use std::os::unix::process::CommandExt;
    use std::process::{Command, Stdio};
    Command::new("/bin/sh")
        .args(["-c", AGAIN_SCRIPT, "marionette-relaunch"])
        .arg(std::process::id().to_string())
        .arg(exe)
        .args(std::env::args_os().skip(1))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .process_group(0)
        .spawn()
        .map(drop)
        .map_err(|e| format!("could not start the relaunch helper: {e}"))
}

#[cfg(windows)]
fn spawn_exe_again(exe: &std::path::Path) -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let quote = |s: &str| format!("'{}'", s.replace('\'', "''"));
    let args: Vec<String> = std::env::args().skip(1).map(|a| quote(&a)).collect();
    let mut script = format!("Wait-Process -Id {} -ErrorAction SilentlyContinue; Start-Process -FilePath {}", std::process::id(), quote(&exe.to_string_lossy()));
    if !args.is_empty() {
        script.push_str(&format!(" -ArgumentList {}", args.join(",")));
    }
    Command::new("powershell.exe")
        .args(["-NoProfile", "-NonInteractive", "-Command", &script])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(DETACHED_PROCESS | CREATE_NO_WINDOW)
        .spawn()
        .map(drop)
        .map_err(|e| format!("could not start the relaunch helper: {e}"))
}
