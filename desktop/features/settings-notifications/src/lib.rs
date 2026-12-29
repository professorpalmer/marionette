//! The Notifications page of Settings (React `components/NotificationsSettingsPage.tsx`).
//!
//! The app draws [`view`] in the content box of the Settings overlay while page [`PAGE`] shows.
//! The page reads no backend path. Its two settings are window preferences (React
//! `localStorage["pmharness.notify"]` and `["pmharness.sound"]`), kept in `shell.local` under
//! the same storage keys, which the app saves.
//! The system permission is the app fact `notification_permission`. A switch that turns the
//! notification on while that permission is `default` asks for it (React
//! `Notification.requestPermission`, the desktop call `notification.requestPermission`).

use marionette_ui::settings::{self, Row};
use marionette_ui::{Action, ShellHost};
use rune::El;
use serde_json::{Value, json};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "notifications";

/// The `GET` paths that this page reads.
pub const WANTS: &[&str] = &[];

/// The poll while the page shows (0: no timer).
pub const POLL_MS: u64 = 0;

/// `shell.local` key: the notification preference (React `NOTIFY_PREF_KEY`). No value: on. It is a
/// storage key (`shell::STORAGE_PREFIX`), so the app saves it as React saves `localStorage`.
pub const NOTIFY: &str = "storage:pmharness.notify";
/// `shell.local` key: the sound preference (React `SOUND_PREF_KEY`). No value: off. Saved too.
pub const SOUND: &str = "storage:pmharness.sound";

/// The desktop call that asks for the system permission.
const REQUEST_PERMISSION: &str = "/bridge/desktop/notification.requestPermission";

/// React `notifyPrefEnabled`: on unless the user turned it off.
pub fn notify_enabled(shell: &marionette_ui::Shell) -> bool {
    shell.local(NOTIFY).and_then(Value::as_bool).unwrap_or(true)
}

/// React `soundPrefEnabled`: off unless the user turned it on.
pub fn sound_enabled(shell: &marionette_ui::Shell) -> bool {
    shell.local(SOUND).and_then(Value::as_bool).unwrap_or(false)
}

/// The permission: the reply of the last request, else the app fact (React `useState(permission)`
/// then `setAllowed`).
fn permission(shell: &marionette_ui::Shell) -> String {
    match shell.posted(REQUEST_PERMISSION) {
        Some(Ok(Value::String(p))) => p.clone(),
        _ => shell.facts.notification_permission.clone(),
    }
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let shell = s.shell();
    let notify = notify_enabled(shell);
    let sound = sound_enabled(shell);
    let allowed = permission(shell);

    let mut notify_row = Row::new("notifications-row-notify", "Desktop notification")
        .description("Shows a notice when a turn ends and Marionette is not in front.")
        .control(settings::switch::<S>("notifications-switch-notify", notify, "Desktop notification", false, change_notify::<S>));
    if notify && allowed == "denied" {
        notify_row = notify_row.state("Blocked in system settings");
    }
    let sound_row = Row::new("notifications-row-sound", "Sound")
        .description("Plays a short tone when a turn ends.")
        .control(settings::switch::<S>("notifications-switch-sound", sound, "Sound", false, |s: &mut S, on: bool| {
            s.act(Action::Local(SOUND.into(), json!(on)));
        }));

    settings::page(
        "notifications-settings",
        "Notifications",
        Some("What Marionette does when a turn ends."),
        vec![settings::group("notifications-group", None, None, vec![notify_row.build(), sound_row.build()])],
    )
}

/// React `changeNotify`: store the preference, and ask for the permission when it is still open.
fn change_notify<S: ShellHost>(s: &mut S, on: bool) {
    s.act(Action::Local(NOTIFY.into(), json!(on)));
    if on && permission(s.shell()) == "default" && !s.shell().is_posting(REQUEST_PERMISSION) {
        s.act(Action::Post { path: REQUEST_PERMISSION.into(), body: json!({ "args": [] }) });
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_preferences_are_saved_storage_keys() {
        assert_eq!(super::NOTIFY, format!("{}pmharness.notify", marionette_ui::shell::STORAGE_PREFIX));
        assert_eq!(super::SOUND, format!("{}pmharness.sound", marionette_ui::shell::STORAGE_PREFIX));
    }
}
