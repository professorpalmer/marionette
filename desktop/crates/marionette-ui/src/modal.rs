//! The one modal of the app (React `components/ui/overlay.tsx` `Modal`, a Base UI `Dialog`).
//!
//! React `Modal` has no look of its own: each caller gives the backdrop, the viewport and the
//! popup classes. This module gives the behavior and the two frames that the callers use:
//!
//! - The backdrop (`fixed inset-0 bg-black/<n>`) and the viewport (`fixed inset-0 flex`, the
//!   popup in the center, or at the top with a top pad as the palette).
//! - The popup traps the focus and makes the page under it inert: no key, no pointer, no hover
//!   reaches the page (Rune `El::modal_tx`).
//! - Escape closes the open modal first, before a Settings popover, the Settings search and the
//!   Settings overlay (the innermost open thing first). The app calls [`on_key_capture`] before
//!   the Settings key handler.
//! - A press outside the popup closes it, unless the spec says no (`dismissOnOutsidePress`).
//! - On close, the focus goes back to the element that had it when the modal opened (Base UI
//!   `finalFocus`, default: the opener). The app calls [`sync`] in each poll, and it asks Rune
//!   for that focus. The focus ring shows when a key closed the modal (Chromium
//!   `:focus-visible` after a key), not after a pointer press.
//!
//! State: one `shell.local` key, [`OPEN`], holds the id of the open modal, as
//! `settings::POPOVER` does for a Settings page. A part reads [`is_open_id`] to know when to draw
//! its modal, and opens it with [`open`] (or [`open_from`] in a handler that has the `Tx`).

use crate::tokens::colors;
use crate::{Action, ShellHost};
use rune::{Color, El, Key, KeyEvent, Tx, col, el};
use serde_json::{Value, json};

/// `shell.local` key: the id of the open modal (a string), or no value.
pub const OPEN: &str = "modal.open";
/// `shell.local` key: the key of the element that gets the focus back when the modal closes.
pub const RETURN: &str = "modal.return";
/// `shell.local` key: a focus return that [`sync`] still has to ask for: `{"key", "ring"}`.
const RETURN_NOW: &str = "modal.return_now";

/// The modal ids of the app overlays (`features/<part>`). A part may use its own id for a
/// modal that only it opens (a dialog of a Settings page).
pub const PALETTE: &str = "palette";
pub const ONBOARDING: &str = "onboarding";
pub const WIZARD: &str = "wizard";
pub const ACCESS: &str = "access";
/// The query field of the palette.
pub const PALETTE_QUERY: &str = "palette.query";

/// The id of the open modal.
pub fn current(shell: &crate::Shell) -> Option<&str> {
    shell.local(OPEN).and_then(Value::as_str)
}

/// Is a modal open?
pub fn is_open(shell: &crate::Shell) -> bool {
    current(shell).is_some()
}

/// Is the modal `id` open?
pub fn is_open_id(shell: &crate::Shell, id: &str) -> bool {
    current(shell) == Some(id)
}

/// Opens modal `id`. `opener` is the key of the element that gets the focus back at the close
/// (none: the focus goes nowhere). A modal that is open already is replaced.
pub fn open<S: ShellHost>(s: &mut S, id: &str, opener: Option<&str>) {
    s.act(Action::Local(RETURN.into(), opener.map_or(Value::Null, |k| json!(k))));
    s.act(Action::Local(OPEN.into(), json!(id)));
}

/// Opens modal `id` from a handler: the element that has the focus now gets it back at the close.
/// In a press handler that is the pressed control (when it takes the focus).
pub fn open_from<S: ShellHost>(s: &mut S, tx: &Tx, id: &str) {
    let opener = tx.focused().map(str::to_owned);
    open(s, id, opener.as_deref());
}

/// Closes the open modal. `by_key`: a key closed it (Escape), so the focus that goes back shows
/// its ring.
pub fn close<S: ShellHost>(s: &mut S, by_key: bool) {
    if !is_open(s.shell()) {
        return;
    }
    let back = s.shell().local(RETURN).and_then(Value::as_str).map(str::to_owned);
    s.act(Action::Local(OPEN.into(), Value::Null));
    s.act(Action::Local(RETURN.into(), Value::Null));
    if let Some(key) = back {
        s.act(Action::Local(RETURN_NOW.into(), json!({ "key": key, "ring": by_key })));
    }
}

/// Runs in each poll of the app: gives the focus back after a close. Returns true when it changed
/// the state.
pub fn sync<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let Some(ask) = s.shell().local(RETURN_NOW).filter(|v| !v.is_null()).cloned() else { return false };
    s.act(Action::Local(RETURN_NOW.into(), Value::Null));
    if let Some(key) = ask["key"].as_str() {
        tx.focus_when_shown(key.to_owned(), ask["ring"].as_bool().unwrap_or(false));
    }
    true
}

/// Does an input method compose in the palette query? Escape then ends the composition only.
fn composes<S: ShellHost>(s: &S) -> bool {
    is_open_id(s.shell(), PALETTE) && s.field(PALETTE_QUERY).is_some_and(rune::TextEdit::is_composing)
}

/// The window key handler before any focused element (`App::on_key_capture`): Escape closes the
/// open modal. Returns true when it took the key.
pub fn on_key_capture<S: ShellHost>(s: &mut S, ev: &KeyEvent, tx: &mut Tx) -> bool {
    if !is_open(s.shell()) || ev.key != Key::Escape || ev.mods != Default::default() || composes(s) {
        return false;
    }
    close(s, true);
    tx.instant();
    true
}

/// Where the viewport puts the popup.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Place {
    /// `flex items-center justify-center`.
    Center,
    /// `flex items-start justify-center`, with a top pad (CSS px) and a side pad (the palette:
    /// `pt-[18vh] px-4`).
    Top { top: f32, side: f32 },
}

/// The frame of one modal: the React `backdropClassName`, `viewportClassName` and the
/// `Modal` props.
#[derive(Clone, Debug)]
pub struct Spec {
    /// The modal id (the value of [`OPEN`] while it shows).
    pub id: String,
    /// The `aria-label` of the popup.
    pub label: String,
    /// The backdrop fill (`bg-black/50` is black at 0.5). None: no backdrop.
    pub backdrop: Option<Color>,
    pub place: Place,
    /// `dismissOnOutsidePress`.
    pub outside_press: bool,
}

impl Spec {
    /// A centered modal with a `bg-black/50` backdrop that a press outside closes (the
    /// `SessionFork.tsx` frame).
    pub fn new(id: &str, label: &str) -> Self {
        Self { id: id.to_owned(), label: label.to_owned(), backdrop: Some(Color::BLACK.alpha(0.5)), place: Place::Center, outside_press: true }
    }

    /// The backdrop: black at `alpha`, or none.
    pub fn backdrop(mut self, alpha: Option<f32>) -> Self {
        self.backdrop = alpha.map(|a| Color::BLACK.alpha(a));
        self
    }

    pub fn place(mut self, place: Place) -> Self {
        self.place = place;
        self
    }

    pub fn outside_press(mut self, on: bool) -> Self {
        self.outside_press = on;
        self
    }
}

/// The modal: the backdrop, the viewport and `popup` (the panel that the part draws, with its
/// classes). Draw it over the whole window while [`is_open_id`] is true for `spec.id`.
pub fn view<S: ShellHost>(spec: &Spec, popup: El) -> El {
    let outside = spec.outside_press;
    let popup = popup.role("dialog").label(spec.label.clone()).modal_tx(outside, move |s: &mut S, tx: &mut Tx| {
        // Escape goes through `on_key_capture` first, so this runs for a press outside, and for the
        // Escape of an input method.
        if composes(s) {
            return;
        }
        close(s, false);
        tx.instant();
    });
    let viewport = match spec.place {
        Place::Center => col().center().child(popup),
        Place::Top { top, side } => col().items_center().pt(top).px(side).child(popup),
    };
    let viewport = viewport.key(format!("modal-viewport-{}", spec.id)).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0));
    let backdrop = spec.backdrop.map(|c| el().key(format!("modal-backdrop-{}", spec.id)).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)).fill(c));
    el().key(format!("modal-{}", spec.id)).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)).children(backdrop).child(viewport)
}

/// The panel border and fill that most React modals use (`border border-edge bg-panel`).
pub fn panel_colors() -> (Color, Color) {
    let c = colors();
    (c.edge, c.panel)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Shell;

    #[derive(Default)]
    struct H {
        shell: Shell,
        fields: std::collections::HashMap<String, rune::TextEdit>,
    }

    impl ShellHost for H {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            if let Action::Local(k, v) = action {
                self.shell.local.insert(k, v);
            }
        }
        fn field(&self, key: &str) -> Option<&rune::TextEdit> {
            self.fields.get(key)
        }
        fn field_mut(&mut self, key: &str) -> &mut rune::TextEdit {
            self.fields.entry(key.into()).or_default()
        }
    }

    /// One key holds the open modal. A close clears it and asks once for the focus return, with
    /// the ring only after a key.
    #[test]
    fn open_and_close_return_the_focus_once() {
        let mut h = H::default();
        assert!(!is_open(&h.shell));
        open(&mut h, "probe", Some("opener"));
        assert!(is_open_id(&h.shell, "probe"));
        assert_eq!(current(&h.shell), Some("probe"));
        close(&mut h, true);
        assert!(!is_open(&h.shell));
        assert_eq!(h.shell.local(RETURN_NOW), Some(&json!({"key": "opener", "ring": true})));
        open(&mut h, "probe", Some("opener"));
        close(&mut h, false);
        assert_eq!(h.shell.local(RETURN_NOW), Some(&json!({"key": "opener", "ring": false})));
        // A second close does nothing.
        h.shell.local.insert(RETURN_NOW.into(), Value::Null);
        close(&mut h, true);
        assert_eq!(h.shell.local(RETURN_NOW), Some(&Value::Null));
    }

    #[test]
    fn a_modal_with_no_opener_returns_no_focus() {
        let mut h = H::default();
        open(&mut h, "probe", None);
        close(&mut h, true);
        assert!(h.shell.local(RETURN_NOW).is_none());
    }
}
