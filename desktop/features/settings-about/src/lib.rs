//! The About page of Settings (React `components/AboutSettingsPage.tsx`, with
//! `lib/updateAvailability.ts`).
//!
//! The app draws [`view`] in the content box of the Settings overlay while page [`PAGE`] shows.
//! While it shows, the app fetches each [`WANTS`] path when the page opens and after each
//! `Action::Post` that works.
//!
//! The page runs the Electron update check (`updates.check`) when it mounts and on Check. Each
//! Electron call is a post to `/bridge/desktop/<call>` with the body `{"args": []}`.

use marionette_ui::settings::{self, ButtonKind, Row};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::{El, Tx, text};
use serde_json::{Value, json};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "about";

/// `api.config()`.
const CONFIG: &str = "/api/config";

/// The `GET` paths that this page reads.
pub const WANTS: &[&str] = &[CONFIG];

/// The poll while the page shows (0: no timer). React reads the config once.
pub const POLL_MS: u64 = 0;

/// The letter spacing of `font-mono text-ui-11`: Chrome draws ui-monospace (SF Mono) at 13.3
/// device px for each character at 2x, and Rune's system mono at 13.5 (measured on the General
/// page paths).
const MONO_TRACKING: f32 = -0.085;

/// `marionette_client::DESKTOP_BRIDGE`. The page crate does not depend on the client crate.
const DESKTOP_BRIDGE: &str = "/bridge/desktop/";

/// The path of Electron call `call`.
fn bridge(call: &str) -> String {
    format!("{DESKTOP_BRIDGE}{call}")
}

/// `UpdateState`.
#[derive(Clone, Debug, PartialEq)]
enum Update {
    NoBridge,
    Checking,
    Current(String),
    /// The pill label and true for a new release.
    Ready(String, bool),
    Busy,
    Failed(String),
}

/// The reply of this client's own bridge, which has no Electron updater: React then has no
/// `harnessIPC.updates`.
fn no_electron(v: &Value) -> bool {
    v["ok"] == false && v["error"].as_str().is_some_and(|e| e.ends_with("is not available in this client"))
}

/// React `bridge?.openReleases`. Electron `preload.cjs` defines `updates.openReleases` in the same
/// object as `updates.check`, and this client's bridge lists both calls. So the bridge has
/// `openReleases` exactly when it has `check`: when the check reply is not "not available".
fn has_open_releases(update: &Update) -> bool {
    *update != Update::NoBridge
}

fn text_of(v: &Value) -> String {
    v.as_str().map(str::trim).unwrap_or_default().to_owned()
}

/// `versionLabel`.
fn version_label(version: &str) -> String {
    if version.is_empty() {
        "A new version".into()
    } else if version.starts_with('v') {
        version.into()
    } else {
        format!("v{version}")
    }
}

/// `parseUpdateAvailability` and `updatePillLabel`: the label and whether it is a release.
fn availability(res: &Value) -> Option<(String, bool)> {
    let truthy = |k: &str| match &res[k] {
        Value::Bool(b) => *b,
        Value::Null => false,
        Value::Number(n) => n.as_f64().is_some_and(|n| n != 0.0),
        Value::String(t) => !t.is_empty(),
        _ => true,
    };
    if !truthy("available") && !truthy("downloaded") {
        return None;
    }
    let latest = text_of(&res["latest"]);
    let current = [&res["current"], &res["shellVersion"], &res["currentVersion"]].into_iter().map(text_of).find(|t| !t.is_empty()).unwrap_or_default();
    let behind = res["behind"].as_f64().or_else(|| res["behind"].as_str().and_then(|t| t.trim().parse().ok())).filter(|n| n.is_finite() && *n > 0.0).map_or(0, |n| n.floor() as u64);
    let installer = truthy("downloaded") || truthy("packagedAvailable") || truthy("installerUpdateRequired");
    let bare = |v: &str| v.strip_prefix(['v', 'V']).unwrap_or(v).to_owned();
    let new_version = !latest.is_empty() && bare(&latest) != bare(&current);
    if new_version || installer || behind == 0 {
        let label = if latest.is_empty() { "update ready".to_owned() } else { format!("{} ready", version_label(&latest)) };
        return Some((label, true));
    }
    Some((format!("{behind} new commit{}", if behind == 1 { "" } else { "s" }), false))
}

/// `readUpdateCheck`.
fn read_check(res: &Value) -> Update {
    let busy = match &res["busy"] {
        Value::Bool(b) => *b,
        Value::Null => false,
        Value::String(t) => !t.is_empty(),
        Value::Number(n) => n.as_f64().is_some_and(|n| n != 0.0),
        _ => true,
    };
    if busy {
        return Update::Busy;
    }
    if let Some((label, release)) = availability(res) {
        return Update::Ready(label, release);
    }
    let error = text_of(&res["error"]);
    if !error.is_empty() {
        return Update::Failed(error);
    }
    Update::Current(res["branch"].as_str().filter(|b| !b.is_empty()).unwrap_or("main").to_owned())
}

fn update_state<S: ShellHost>(s: &S) -> Update {
    let path = bridge("updates.check");
    if s.shell().is_posting(&path) {
        return Update::Checking;
    }
    match s.shell().posted(&path) {
        None => Update::Checking,
        Some(Ok(v)) if no_electron(v) => Update::NoBridge,
        Some(Ok(v)) => read_check(v),
        Some(Err(e)) => Update::Failed(error_message(e).to_owned()),
    }
}

/// React shows `err.message` of a rejected check. A client error is `<path>: HTTP <code>:
/// <message>` (or `<path>: <message>`): the page shows the message only.
fn error_message(e: &str) -> &str {
    let rest = e.split_once(": HTTP ").and_then(|(_, r)| r.split_once(": ")).map(|(_, m)| m);
    let msg = rest.or_else(|| e.split_once(": ").map(|(_, m)| m)).unwrap_or(e).trim();
    if msg.is_empty() { e } else { msg }
}

/// `updateText`: the state words, the help line, and true for a risk help line.
fn update_text(u: &Update) -> (String, String, bool) {
    match u {
        Update::NoBridge => ("Not available".into(), "Only the desktop app checks for updates.".into(), false),
        Update::Checking => ("Checking...".into(), "The app checks for updates in the background.".into(), false),
        Update::Current(branch) => ("Up to date".into(), format!("This copy has the latest commit on {branch}."), false),
        Update::Ready(label, release) => (
            label.clone(),
            if *release { "Click the update pill in the status bar to install it." } else { "The version does not change. Click the update pill in the status bar to get them." }.into(),
            false,
        ),
        Update::Busy => ("Update in progress".into(), "The updater is busy. Check again when it stops.".into(), false),
        Update::Failed(message) => ("Check failed".into(), message.clone(), true),
    }
}

/// `check`: runs the update check.
fn check<S: ShellHost>(s: &mut S) {
    s.act(Action::Post { path: bridge("updates.check"), body: json!({"args": []}) });
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let config = s.shell().get(CONFIG).filter(|v| v.is_object());
    let unknown = if config.is_some() {
        "Unknown"
    } else if s.shell().get_error(CONFIG).is_some() {
        "Could not read the backend."
    } else {
        "Reading..."
    };
    let field = |k: &str| config.and_then(|c| c[k].as_str()).filter(|v| !v.is_empty());
    let version = field("package_version").map_or_else(|| unknown.to_owned(), version_label);
    let commit: String = field("checkout_sha").map_or_else(|| unknown.to_owned(), |sha| sha.chars().take(8).collect());
    let puppetmaster = match config {
        Some(_) => field("puppetmaster_version").map_or_else(|| "Not found".to_owned(), version_label),
        None => unknown.to_owned(),
    };
    // `<span className="font-mono select-all">` in the `text-ui-11 text-muted` state.
    let commit_el = text(commit).key("about-commit-state").font(tokens::mono(11.0, 400.0).lh(16.5).tracking(MONO_TRACKING)).color(c.muted).selectable(true).single_line();
    let copy = settings::group(
        "about-copy",
        Some("This copy"),
        None,
        vec![
            Row::new("about-version", "Marionette").description("The release that runs now.").state(&version).build(),
            Row::new("about-commit", "Checkout commit").description("The git commit of the app source.").state_el(commit_el).build(),
            Row::new("about-puppetmaster", "Puppetmaster").description("The engine that runs workers and flows.").state(&puppetmaster).build(),
        ],
    );

    let update = update_state(s);
    let bridge_on = update != Update::NoBridge;
    let (state, help, risk) = update_text(&update);
    let help_el = text(help).key("about-update-description").font(settings::font(11.0, 400.0)).color(if risk { c.risk } else { c.faint }).wrap();
    let mut update_row = Row::new("about-update", "Updates").description_el(help_el).state(&state);
    if bridge_on {
        update_row = update_row.control(settings::button::<S>("about-check", "Check", ButtonKind::Quiet, update == Update::Checking, |s, _tx: &mut Tx| check(s)));
    }
    let mut update_rows = vec![update_row.build()];
    if has_open_releases(&update) {
        update_rows.push(
            Row::new("about-releases", "Release notes")
                .description("The latest release on GitHub.")
                .control(settings::button::<S>("about-open-releases", "Open", ButtonKind::Quiet, false, |s, _tx: &mut Tx| {
                    s.act(Action::PostOnly { path: bridge("updates.openReleases"), body: json!({"args": []}) });
                }))
                .build(),
        );
    }
    let updates = settings::group("about-updates", Some("Updates"), None, update_rows);

    settings::page("settings-page-about", "About", Some("Marionette runs any model as the pilot. Puppetmaster runs the workers."), vec![copy, updates]).on_mount(|s: &mut S, _tx: &mut Tx| check(s))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_check_reply_reads_as_the_update_banner() {
        assert_eq!(read_check(&json!({"branch": "main"})), Update::Current("main".into()));
        assert_eq!(read_check(&json!({})), Update::Current("main".into()));
        assert_eq!(read_check(&json!({"busy": true})), Update::Busy);
        assert_eq!(read_check(&json!({"error": " down "})), Update::Failed("down".into()));
        assert_eq!(read_check(&json!({"available": true, "latest": "0.9.710", "current": "0.9.705"})), Update::Ready("v0.9.710 ready".into(), true));
        assert_eq!(read_check(&json!({"available": true, "latest": "v0.9.705", "current": "0.9.705", "behind": 3})), Update::Ready("3 new commits".into(), false));
        assert_eq!(read_check(&json!({"available": true, "latest": "0.9.705", "current": "0.9.705", "behind": 1})), Update::Ready("1 new commit".into(), false));
        assert_eq!(read_check(&json!({"downloaded": true})), Update::Ready("update ready".into(), true));
    }

    #[test]
    fn a_failed_check_shows_the_message_only() {
        assert_eq!(error_message("/bridge/desktop/updates.check: HTTP 500: The updater crashed."), "The updater crashed.");
        assert_eq!(error_message("/bridge/desktop/updates.check: connection refused"), "connection refused");
        assert_eq!(error_message("timed out"), "timed out");
    }

    #[test]
    fn release_notes_need_the_bridge() {
        assert!(!has_open_releases(&Update::NoBridge));
        for u in [Update::Checking, Update::Busy, Update::Current("x".into()), Update::Failed("x".into()), Update::Ready("v1".into(), true)] {
            assert!(has_open_releases(&u), "{u:?}");
        }
    }

    #[test]
    fn labels() {
        assert_eq!(version_label("0.9.705"), "v0.9.705");
        assert_eq!(version_label("v1.0"), "v1.0");
        assert_eq!(version_label(""), "A new version");
    }
}
