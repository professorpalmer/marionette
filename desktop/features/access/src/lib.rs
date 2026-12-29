//! Device access of the window: the computer-use access strip (React
//! `components/ComputerAccess.tsx`) and the dictation steps of the composer mic (`voice`).
//!
//! An overlay slot of the app (`apps/desktop`, cargo feature `access`).
//!
//! The contract of an overlay slot:
//! - [`WANTS`]: `GET` paths that the app fetches with the other `WANTS` of the window.
//! - [`sync`]: runs in each poll of the app. It returns true when it changed the state.
//! - [`view`]: the slot. `None` draws nothing.
//!
//! React reads the computer-use state from the Electron bridge (`onComputerState`:
//! `{sessionId, apps, pending}`). In this client the computer controller of the app
//! (`apps/desktop/src/computer.rs`) puts that payload in `shell.local[COMPUTER_STATE]`. The strip
//! reads it only for the active session. A parity state seeds it with the storage key
//! `computer.state`. The stop posts [`REVOKE_COMPUTER`]. React is not a modal here: it is a status
//! strip above the window frame.

pub mod mic;
pub mod voice;

use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{El, Tx, el, row, text};
use serde_json::Value;

/// The `GET` paths that this part reads.
pub const WANTS: &[&str] = &[];

/// `shell.local` key of the computer-use state, in the shape of the Electron
/// `onComputerState` payload: `{"sessionId", "apps": [{"app_id", "name"}], "pending"}`.
pub const COMPUTER_STATE: &str = "computer.state";

/// The bridge call of the stop (React `revokeComputerAccess`). The app takes it
/// (`Action::PostOnly`): it does not go to the backend.
pub const REVOKE_COMPUTER: &str = "/bridge/desktop/revokeComputerAccess";

/// The stored copy of [`COMPUTER_STATE`] (`--storage` key `computer.state`). A parity state
/// seeds the strip with it. The app copies storage keys under `shell::STORAGE_PREFIX`.
const COMPUTER_STATE_STORED: &str = "storage:computer.state";

/// `TITLEBAR_TRAFFIC_PAD_PX` of `lib/titlebarSafe.ts`: the left pad of a strip at the top-left of
/// the window, past the macOS traffic lights.
const TRAFFIC_PAD: f32 = 120.0;

/// Runs in each poll of the app. Returns true when it changed the state.
pub fn sync<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    seed(s) | voice::sync(s, tx)
}

/// Copies the stored computer state into [`COMPUTER_STATE`] while that key is not set. A stop
/// sets it to null, so the stored copy does not come back.
fn seed<S: ShellHost>(s: &mut S) -> bool {
    if s.shell().local(COMPUTER_STATE).is_some() {
        return false;
    }
    let stored = s.shell().local(COMPUTER_STATE_STORED).filter(|v| v.is_object()).cloned();
    match stored {
        Some(v) if s.shell().local(COMPUTER_STATE).is_none() => {
            s.act(Action::Local(COMPUTER_STATE.into(), v));
            true
        }
        _ => false,
    }
}

/// The strip text, or none when React draws nothing: no state, another session, or nothing
/// pending and no app.
fn strip_text(state: &Value, session: &str) -> Option<String> {
    if state.get("sessionId").and_then(Value::as_str) != Some(session) {
        return None;
    }
    let pending = state.get("pending").and_then(Value::as_bool).unwrap_or(false);
    let apps: Vec<&str> = state
        .get("apps")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(|x| x.get("name").and_then(Value::as_str)).collect())
        .unwrap_or_default();
    if pending {
        Some("Computer access awaiting approval".into())
    } else if apps.is_empty() {
        None
    } else {
        Some(format!("Computer access: {}", apps.join(", ")))
    }
}

/// `text-sm`: 0.875rem, line height 1.25rem.
fn strip_type() -> TextStyle {
    let size = tokens::rem(0.875);
    tokens::ui(size, 400.0).lh(tokens::rem(1.25))
}

/// The slot: `flex items-center justify-between gap-3 px-4 py-2 text-sm`, the shell chrome fill,
/// the primary text color and a bottom border in the panel border color.
pub fn view<S: ShellHost>(s: &S) -> Option<El> {
    let session = s.shell().active.clone().unwrap_or_default();
    let line = strip_text(s.shell().local(COMPUTER_STATE)?, &session)?;
    let c = colors();
    let style = strip_type();
    let stop = row()
        .key("access-stop")
        .role("button")
        .label("Stop computer control")
        .cursor(rune::Cursor::Pointer)
        // `focus-visible:outline` (Tailwind 3.4) sets only `outline-style: solid`. The color stays
        // the transparent of the global `:focus-visible` rule (`index.css`), so React shows no
        // ring. The button takes the focus and no ring is drawn.
        .focusable(true)
        .child(text("Stop computer control").font(style).color(c.txt))
        .child(el().pin(Some(0.0), None, Some(0.0), Some(2.0)).h(1.0).fill(c.txt).a11y_hidden())
        // A native button: Rune presses it on Space, and gives Return to `on_key`.
        .on_key(|s: &mut S, key: &rune::KeyEvent, tx: &mut Tx| {
            let press = matches!(&key.key, rune::Key::Enter);
            if press && key.mods == rune::Mods::default() && !tx.key_repeat() {
                stop(s);
            }
            press
        })
        .on_press(|s: &mut S, _: &mut Tx| stop(s));
    Some(
        // React draws the strip above the shell row (`App.tsx`). The app draws this slot as the
        // first row of the window, so the rest of the window moves down under it.
        row()
            .key("access-strip")
            .role("status")
            .w_full()
            // Owner change (2026-12-17): React pads this strip with `px-4` and draws its text
            // under the macOS traffic lights. The strip is the top-left row of the window, so it
            // takes the `titlebarLeftPad` of `lib/titlebarSafe.ts`, as the banners do.
            .pl(TRAFFIC_PAD)
            .pr(tokens::rem(1.0))
            .py(tokens::rem(0.5))
            .gap(tokens::rem(0.75))
            .center_y()
            // `bg-[var(--shell-chrome)]`: window frame.
            .fill(tokens::frame_fill())
            .border_sides([0.0, 0.0, 1.0, 0.0], marionette_ui::tokens::panel_border())
            .child(text(line).font(style).color(c.txt))
            .child(el().grow(1.0))
            .child(stop),
    )
}

/// React calls `revokeComputerAccess`, and Electron sends a state with no app. This client has no
/// Electron producer: the press clears the state.
fn stop<S: ShellHost>(s: &mut S) {
    // React `revokeComputerAccess`: the app revokes each grant and stops the helper.
    s.act(Action::PostOnly { path: REVOKE_COMPUTER.into(), body: Value::Null });
    s.act(Action::Local(COMPUTER_STATE.into(), Value::Null));
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn strip_text_follows_computer_access() {
        let s = "f3caa9860da7";
        assert_eq!(strip_text(&json!({"sessionId": s, "apps": [], "pending": true}), s).as_deref(), Some("Computer access awaiting approval"));
        let apps = json!({"sessionId": s, "apps": [{"app_id": "a", "name": "Finder"}, {"app_id": "b", "name": "Notes"}], "pending": false});
        assert_eq!(strip_text(&apps, s).as_deref(), Some("Computer access: Finder, Notes"));
        assert_eq!(strip_text(&apps, "other"), None);
        assert_eq!(strip_text(&json!({"sessionId": s, "apps": [], "pending": false}), s), None);
    }
}
