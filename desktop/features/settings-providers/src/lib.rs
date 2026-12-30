//! The Accounts page of Settings (React `components/AccountsSettingsPage.tsx`, `AccountsList.tsx`,
//! `AccountsSettingsGroups.tsx`, and `ProviderConfigModal.tsx` for the details of a provider).
//!
//! The app draws [`view`] in the content box of the Settings overlay while page [`PAGE`] shows.
//! While it shows, the app fetches each [`WANTS`] path when the page opens, after each
//! `Action::Post` that works, and every [`POLL_MS`] (0: no timer).
//!
//! The page has these parts, in the React order:
//!
//! - The startup issues of the key store (`GET /api/config` `key_bootstrap_issues`).
//! - Providers: one row for each provider (`list.rs`).
//! - Stored keys, AWS Bedrock and Worker platforms (`groups.rs`).
//! - The details modal of a provider (`modal.rs`).
//!
//! A press goes to the queue of `presses.rs`. [`sync`] takes the replies and sends the follow-up
//! requests. The app must call it on each poll, also while the page does not show.

mod groups;
mod list;
mod modal;
mod parts;
mod presses;

use marionette_ui::ShellHost;
use marionette_ui::settings;
use marionette_ui::tokens::{colors, rem};
use rune::{El, Tx, col, text};
use serde_json::Value;

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "providers";

/// The `GET` paths that this page reads. React reads the same paths at mount.
pub const WANTS: &[&str] = &[list::ACCOUNTS, groups::POOLS, groups::BEDROCK, groups::PLATFORM, CONFIG, modal::PROVIDERS, list::SETTINGS];

/// The poll while the page shows (0: no timer). React reads each path once at mount and after a
/// change.
pub const POLL_MS: u64 = 0;

const CONFIG: &str = "/api/config";

const KEY: &str = "settings-page-providers";

/// Takes the replies of the presses, sends their next requests, and runs the poll of a sign-in.
/// The app calls it on each poll, also while Settings is closed. Returns true when it changed the
/// state.
pub fn sync<S: ShellHost>(s: &mut S) -> bool {
    let moved = presses::advance(s);
    list::sync(s) | moved
}

/// The state of a new mount. React keeps the state of this page in `useState`, so each open
/// starts with empty fields and no result lines.
fn mount<S: ShellHost>(s: &mut S) {
    presses::quiet_all(s);
    list::mount(s);
    groups::mount(s);
    modal::mount(s);
}

/// The box of the key store issues at startup.
fn bootstrap(shell: &marionette_ui::Shell) -> Option<El> {
    let issues = shell.get(CONFIG)?.get("key_bootstrap_issues")?.as_array()?;
    if issues.is_empty() {
        return None;
    }
    let c = colors();
    let lines = issues.iter().enumerate().map(|(i, issue)| {
        let s = |k: &str| issue.get(k).and_then(Value::as_str).unwrap_or("").to_owned();
        text(format!("{}: {}", s("step"), s("message"))).key(format!("accounts-issue-{i}")).font(parts::mono(10.0, 400.0)).color(c.faint).wrap_anywhere()
    });
    Some(
        col()
            .key("settings-key-bootstrap-issues")
            .role("alert")
            .w_full()
            .gap(rem(0.25))
            .px(rem(0.75))
            .py(rem(0.5))
            .radius(settings::radius_md())
            .fill(c.warn.alpha(0.1))
            .border(1.0, c.warn.alpha(0.4))
            .border_layout()
            .child(text("The key store did not finish its save at startup.").key("accounts-issues-title").font(parts::sans(11.0, 500.0)).color(c.txt).wrap())
            .child(text("Save the key again if a provider is missing.").key("accounts-issues-help").font(parts::sans(11.0, 400.0)).color(c.muted).wrap())
            .children(lines),
    )
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let providers = col()
        .key("accounts-group")
        .w_full()
        .gap(rem(0.375))
        .child(text("PROVIDERS").key("accounts-group-title").font(settings::caps(11.0, 500.0, 0.025)).color(c.faint).wrap())
        .children(list::view(s, modal::open::<S>));
    let children: Vec<El> = bootstrap(s.shell())
        .into_iter()
        .chain([providers, groups::pools_view(s), groups::bedrock_view(s), groups::platforms_view(s)])
        .collect();
    let page = settings::page(
        KEY,
        "Accounts",
        Some("Each provider has one row. The row shows the credential the pilot uses. Check sends one request to the provider and shows its answer."),
        children,
    );
    let page = page.on_mount(|s: &mut S, _tx: &mut Tx| mount(s));
    match modal::view(s, KEY) {
        Some(m) => page.portal(parts::LAYER, m),
        None => page,
    }
}
