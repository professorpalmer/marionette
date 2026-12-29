//! The bridge from the update service (`mn_updater`) to the app: the state of the update banner
//! and the bridge calls `updates.check` and `updates.apply` (wave 9 item `updater`).
//!
//! The banner (`features/banners`, React `UpdateBanner.tsx`) posts to
//! `/bridge/desktop/updates.check` and `/bridge/desktop/updates.apply` and reads the push events
//! of the updater in `shell.local[UPDATE_PROGRESS]`. This module gives it:
//!
//! - [`post`]: answers the two calls from the update service, on a thread of its own. The reply
//!   comes back as `Ev::Posted`, as a backend post does.
//! - [`sync`]: puts each new state of the service in `shell.local[UPDATE_PROGRESS]`, in the shape
//!   of the Electron `onProgress` payload (`{stage, message, percent, version}`), and quits the app
//!   after an install.
//!
//! The map from the states of the service to the banner:
//!
//! | Service | `updates.check` reply | `UPDATE_PROGRESS` |
//! | --- | --- | --- |
//! | off (no feed, bare binary, ad-hoc app and a real feed) | `{ok: false, error: "... not available ..."}` | none |
//! | idle (no update) | `{ok: true, available: false, current}` | `{stage: "idle"}` |
//! | checking | (the post waits) | `{stage: "check"}` |
//! | available | `{ok: true, available: true, latest, current, packagedAvailable: true}` | `{stage: "available", version}` |
//! | downloading | | `{stage: "download", percent, version}` |
//! | ready | | `{stage: "downloaded", version}` |
//! | installing | `updates.apply`: `{ok: true, packagedInstallPending: true}` | `{stage: "done", version}` |
//! | error | `{ok: false, error}` | `{stage: "error", message}` |
//!
//! A parity run (`MARIONETTE_FIXTURES` set) never reaches the service: the fixtures answer.

use std::sync::mpsc::Sender;

use marionette_ui::Shell;
use rune::{Tx, Waker};

use crate::net::Ev;

pub use service::{post, sync};

/// The seam in `Host::act` (`Action::Post`): answers an update call and marks it in flight. True
/// when it took the post.
pub fn take_post(h: &mut crate::host::Host, path: &str) -> bool {
    if !post(path, &h.ev_tx, h.waker.clone()) {
        return false;
    }
    h.shell.posting.insert(path.to_owned());
    true
}

mod service {
    use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
    use std::sync::{Arc, OnceLock};
    use std::time::Duration;

    use marionette_ui::shell::UPDATE_PROGRESS;
    use mn_updater::{NO_UPDATE, Service, State};
    use serde_json::{Value, json};

    use super::{Ev, Sender, Shell, Tx, Waker};

    /// The bridge path of the update check.
    const CHECK: &str = "/bridge/desktop/updates.check";
    /// The bridge path of "Restart to update".
    const APPLY: &str = "/bridge/desktop/updates.apply";

    /// The service, made on the first bridge call. `None`: the updater is off.
    static SERVICE: OnceLock<Option<Arc<Service>>> = OnceLock::new();
    /// Set after an install: the next `sync` quits the app.
    static QUIT: AtomicBool = AtomicBool::new(false);
    /// The change count of the last state that `sync` published.
    static PUBLISHED: AtomicU64 = AtomicU64::new(u64::MAX);
    /// The poll while the service works, so the banner shows the progress.
    const BUSY_POLL: Duration = Duration::from_millis(200);

    /// The service. The first call reads the bundle and its signature (`PlistBuddy`, `codesign`), so
    /// call it off the UI thread.
    fn service() -> Option<Arc<Service>> {
        SERVICE
            .get_or_init(|| match Service::from_env() {
                Ok(s) => {
                    eprintln!("updater: on for {} {} ({:?})", s.running().id, s.running().version, s.trust());
                    Some(Arc::new(s))
                }
                Err(why) => {
                    eprintln!("updater: off: {why}");
                    None
                }
            })
            .clone()
    }

    /// The reply of this client's bridge when it has no updater (as `marionette_client`): the About
    /// page then shows its "not available" state.
    fn not_available(call: &str) -> Value {
        json!({"ok": false, "error": format!("{call} is not available in this client")})
    }

    /// Answers `updates.check` and `updates.apply` from the update service. True when `path` is one of
    /// the two: the reply then comes as `Ev::Posted(path, ...)` on `evs`, and the caller marks the post
    /// in flight. False for any other path, and in a parity run.
    pub fn post(path: &str, evs: &Sender<Ev>, waker: Option<Waker>) -> bool {
        if (path != CHECK && path != APPLY) || std::env::var_os("MARIONETTE_FIXTURES").is_some() {
            return false;
        }
        let (path, evs) = (path.to_owned(), evs.clone());
        let wake = move || {
            if let Some(w) = &waker {
                w();
            }
        };
        let spawned = std::thread::Builder::new().name("marionette-update".into()).spawn(move || {
            let svc = service();
            let call = path.trim_start_matches(marionette_client::DESKTOP_BRIDGE).to_owned();
            let mut reply = match &svc {
                None => not_available(&call),
                Some(svc) if path == CHECK => check(svc),
                Some(svc) => apply(svc),
            };
            if path == CHECK {
                crate::launch::runtime_note(&mut reply);
            }
            let found = reply["available"] == true;
            let _ = evs.send(Ev::Posted(path, Ok(reply)));
            wake();
            // A found update downloads and stages at once, so "Restart to update" installs fast. A
            // failure shows as the error state.
            if let (Some(svc), true) = (svc, found) {
                let _ = svc.stage();
                wake();
            }
        });
        if let Err(e) = spawned {
            eprintln!("marionette: update thread: {e}");
            return false;
        }
        true
    }

    /// `updates.check`.
    fn check(svc: &Service) -> Value {
        let current = svc.running().version.clone();
        match svc.check() {
            Ok(Some(f)) => json!({"ok": true, "available": true, "latest": f.version, "current": current, "packagedAvailable": true, "notes": f.notes, "branch": "main"}),
            Ok(None) => json!({"ok": true, "available": false, "latest": current, "current": current, "branch": "main"}),
            Err(e) => json!({"ok": false, "error": e, "current": current}),
        }
    }

    /// `updates.apply`: stage (when the background stage has not finished), install, then quit.
    fn apply(svc: &Service) -> Value {
        if let Err(e) = svc.stage() {
            return if e == NO_UPDATE { json!({"ok": false, "code": "no_update", "error": e}) } else { json!({"ok": false, "error": e}) };
        }
        match svc.install() {
            Ok(()) => {
                QUIT.store(true, Ordering::SeqCst);
                json!({"ok": true, "packagedInstallPending": true})
            }
            Err(e) => json!({"ok": false, "error": e}),
        }
    }

    /// The `onProgress` payload of a state. `seq` makes each change a new value.
    fn progress(state: &State, seq: u64) -> Value {
        match state {
            State::Idle => json!({"stage": "idle", "seq": seq}),
            State::Checking => json!({"stage": "check", "message": "Checking for updates", "seq": seq}),
            State::Available { version, .. } => json!({"stage": "available", "message": "Update available", "version": version, "seq": seq}),
            State::Downloading { version, done, total } => {
                let percent = if *total > 0 { (done.saturating_mul(100) / total).min(100) } else { 0 };
                json!({"stage": "download", "message": "Downloading update", "percent": percent, "version": version, "seq": seq})
            }
            State::Ready { version } => json!({"stage": "downloaded", "message": "Update ready", "version": version, "seq": seq}),
            State::Installing { version } => json!({"stage": "done", "message": "Installing update", "version": version, "seq": seq}),
            State::Error(why) => json!({"stage": "error", "message": format!("Update failed: {why}"), "seq": seq}),
        }
    }

    /// Runs in each poll of the app. Puts a new state of the service in
    /// `shell.local[UPDATE_PROGRESS]` and quits the app after an install. True when it changed the
    /// shell.
    pub fn sync(shell: &mut Shell, tx: &mut Tx) -> bool {
        let Some(svc) = SERVICE.get().and_then(Option::as_ref) else { return false };
        if QUIT.swap(false, Ordering::SeqCst) {
            tx.quit();
        }
        let (seq, state) = svc.state();
        if matches!(state, State::Checking | State::Downloading { .. } | State::Installing { .. }) {
            tx.wake_after(BUSY_POLL);
        }
        if PUBLISHED.swap(seq, Ordering::SeqCst) == seq {
            return false;
        }
        shell.local.insert(UPDATE_PROGRESS.into(), progress(&state, seq));
        true
    }
}
