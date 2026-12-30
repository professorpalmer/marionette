//! The desktop bridge: the calls that the Settings pages make to the Electron main process
//! through `window.harnessIPC` (glass, voice, updates, the live UI and the relaunch).
//!
//! A feature posts to `DESKTOP_BRIDGE` + the Electron name of the call
//! (`/bridge/desktop/updates.check`) with the arguments as the body. The reply is in
//! `Shell::posted(path)`, as for a backend post. A fixture for the path wins.
//!
//! This client has no Electron main process. Without a fixture, each call replies
//! `{"ok": false, "error": "..."}`, and the page shows its "not available" state. The one
//! exceptions are `pickFolder` (the rail "Open folder"), which shows the native folder dialog, and
//! the `seal.*` calls of encrypted sessions (`crate::seal`).

use serde_json::{Value, json};

/// The path prefix of a desktop bridge call.
pub const DESKTOP_BRIDGE: &str = "/bridge/desktop/";

/// The Electron calls of the ten Settings pages and the rail, by their `harnessIPC` name. Each one
/// is a post to `DESKTOP_BRIDGE` + the name.
pub const CALLS: &[&str] = &[
    "translucency.get",
    "translucency.set",
    "translucency.capabilities",
    "voice.status",
    "voice.requestMicrophone",
    "voice.openMicrophoneSettings",
    "voice.start",
    "voice.write",
    "voice.stop",
    "voice.cancel",
    "updates.check",
    "updates.apply",
    "updates.openReleases",
    "selfDev.get",
    "selfDev.set",
    "restart",
    "notification.requestPermission",
    "pickFolder",
    "seal.status",
    "seal.enable",
    "seal.disable",
    "seal.recover",
];

#[cfg(test)]
mod tests {
    /// `desktop_defaults.json` (the replies of a run with fixtures) has a reply for
    /// each call and no other.
    #[test]
    fn the_reference_stub_has_each_call() {
        let file: serde_json::Value = serde_json::from_str(include_str!("desktop_defaults.json")).unwrap();
        let mut stub: Vec<&str> = file["calls"].as_object().unwrap().keys().map(String::as_str).collect();
        let mut calls = super::CALLS.to_vec();
        stub.sort_unstable();
        calls.sort_unstable();
        assert_eq!(stub, calls);
    }
}

/// Runs call `op`. This client has no Electron main process, so each call is "not available",
/// except `pickFolder`, `voice.openMicrophoneSettings` and the `seal.*` calls (`crate::seal`).
/// `send_key` posts a master key to the backend.
pub(crate) fn call(op: &str, body: &Value, send_key: impl FnOnce(&Value) -> Result<Value, String>) -> Value {
    if let Some(seal_op) = op.strip_prefix("seal.") {
        return crate::seal::call(seal_op, body, send_key);
    }
    if op == "pickFolder" {
        return pick_folder();
    }
    if op == "voice.openMicrophoneSettings" {
        return Value::Bool(open_microphone_settings());
    }
    if CALLS.contains(&op) {
        json!({"ok": false, "error": format!("{op} is not available in this client")})
    } else {
        json!({"ok": false, "error": format!("unknown desktop call {op}")})
    }
}

/// `harnessIPC.pickFolder()`: the native folder dialog. The reply is the absolute path, or null
/// when the user cancels or no dialog can show. A parity run (`MARIONETTE_FIXTURES` set) never
/// shows a dialog: its fixture answers, else the reply is null.
fn pick_folder() -> Value {
    if std::env::var_os("MARIONETTE_FIXTURES").is_some() {
        return Value::Null;
    }
    #[cfg(target_os = "macos")]
    {
        let out = std::process::Command::new("osascript").args(["-e", "POSIX path of (choose folder with prompt \"Open folder\")"]).output();
        match out {
            Ok(o) if o.status.success() => folder_reply(&String::from_utf8_lossy(&o.stdout)),
            _ => Value::Null,
        }
    }
    #[cfg(not(target_os = "macos"))]
    Value::Null
}

/// `voice:openMicrophoneSettings` (`speech-bridge.cjs`): opens the macOS microphone privacy page.
/// The reply is true when the page opens, else false. A parity run (`MARIONETTE_FIXTURES` set)
/// never opens it: its fixture answers, else the reply is false.
fn open_microphone_settings() -> bool {
    const URL: &str = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone";
    if std::env::var_os("MARIONETTE_FIXTURES").is_some() {
        return false;
    }
    #[cfg(target_os = "macos")]
    {
        std::process::Command::new("open").arg(URL).status().is_ok_and(|s| s.success())
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = URL;
        false
    }
}

/// The path that `choose folder` prints (`/Users/dev/work/` and a newline), as Electron gives it:
/// no end slash, except the root.
#[cfg(target_os = "macos")]
fn folder_reply(out: &str) -> Value {
    let p = out.trim_end_matches(['\n', '\r']);
    if p.is_empty() {
        return Value::Null;
    }
    let p = if p.len() > 1 { p.trim_end_matches('/') } else { p };
    Value::String(p.to_owned())
}

#[cfg(all(test, target_os = "macos"))]
mod pick_tests {
    use serde_json::{Value, json};

    #[test]
    fn the_folder_reply_has_no_end_slash() {
        assert_eq!(super::folder_reply("/Users/dev/work/\n"), json!("/Users/dev/work"));
        assert_eq!(super::folder_reply("/\n"), json!("/"));
        assert_eq!(super::folder_reply("\n"), Value::Null);
    }
}
