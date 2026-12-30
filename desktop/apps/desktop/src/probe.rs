//! The parity probe of the shared modal (`marionette_ui::modal`): an opener button and one dialog
//! with the frame of React `SessionFork.tsx` (`bg-black/50` backdrop, a centered `w-[480px]
//! rounded-xl border border-edge bg-panel p-4` popup).
//!
//! It shows only in a parity state with the storage key `parity.modal` set to `"1"`. The React
//! reference draws the same probe with the real `ui/overlay.tsx` `Modal`,
//! so the two sides compare the backdrop,
//! the popup, Escape, a press outside, the focus trap, the focus return and the inert page.

use crate::host::Host;
use marionette_ui::modal::{self, Spec};
use marionette_ui::settings::body_tracking;
use marionette_ui::tokens::{self, colors, rem};
use rune::tok::TextStyle;
use rune::{El, Tx, col, el, row, text};

/// The modal id of the probe.
pub const ID: &str = "probe";
/// The storage key that turns the probe on.
pub const STORAGE: &str = "parity.modal";
/// The key of the opener. The focus comes back to it when the probe closes.
const OPENER: &str = "probe-open";

/// The opener position in CSS px (`fixed` at `left: 400px; top: 48px`), over the empty top of
/// the chat at each parity size.
const OPENER_AT: (f32, f32) = (400.0, 48.0);

/// `text-sm`: 0.875rem on a 1.25rem line, with the body letter spacing.
fn text_sm(weight: f32) -> TextStyle {
    tokens::ui(rem(0.875), weight).lh(rem(1.25)).tracking(body_tracking())
}

/// The `SessionFork.tsx` button: `min-h-8 px-2 rounded text-sm text-txt hover:bg-panel2
/// focus-visible:outline focus-visible:outline-accent` (2 px at offset -2 px, `index.css`).
fn button(key: &str, label: &str, framed: bool, on_press: impl Fn(&mut Host, &mut Tx) + 'static) -> El {
    let c = colors();
    let b = row()
        .key(key.to_owned())
        .role("button")
        .label(label.to_owned())
        .focusable(true)
        .min_h(rem(2.0))
        .px(rem(0.5))
        .items_center()
        .radius(rem(0.25))
        .cursor(rune::Cursor::Pointer)
        .hover(c.panel2)
        .focus_ring(2.0, -2.0, c.accent)
        .on_press(on_press)
        .child(text(label.to_owned()).key(format!("{key}-text")).font(text_sm(400.0)).color(c.txt).single_line());
    if framed { b.fill(c.panel).border(1.0, c.edge).border_layout() } else { b }
}

/// The probe: the opener, and the dialog while it is open. None when the state does not ask for it.
pub fn view(s: &Host) -> Option<El> {
    if s.storage.get(STORAGE).map(String::as_str) != Some("1") {
        return None;
    }
    let c = colors();
    let opener = button(OPENER, "Open probe", true, |s: &mut Host, tx: &mut Tx| modal::open_from(s, tx, ID)).absolute(OPENER_AT.0, OPENER_AT.1);
    let layer = el().key("probe-layer").pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)).child(opener);
    if !modal::is_open_id(&s.shell, ID) {
        return Some(layer);
    }
    let (window_w, window_h) = tokens::viewport();
    let close = |s: &mut Host, tx: &mut Tx| {
        modal::close(s, false);
        tx.instant();
    };
    let header = row()
        .key("probe-header")
        .w_full()
        .items_center()
        .justify_between()
        .gap(rem(0.5))
        .mb(rem(0.75))
        .child(text("Probe dialog").key("probe-title").font(text_sm(600.0)).color(c.txt).truncate().shrink())
        .child(button("probe-close", "Close", false, close).autofocus());
    let body = text("A test of the shared modal.").key("probe-body").font(text_sm(400.0)).color(c.muted).wrap();
    let actions = row()
        .key("probe-actions")
        .mt(rem(0.75))
        .gap(rem(0.5))
        .child(button("probe-first", "First", false, |_: &mut Host, _: &mut Tx| {}))
        .child(button("probe-second", "Second", false, |_: &mut Host, _: &mut Tx| {}));
    let (edge, fill) = modal::panel_colors();
    let popup = col()
        .key("probe-popup")
        .w(480.0_f32.min(window_w - 32.0))
        .max_h(window_h - 32.0)
        .radius(rem(0.75))
        .fill(fill)
        .border(1.0, edge)
        .border_layout()
        .padding(rem(1.0))
        .child(header)
        .child(body)
        .child(actions);
    Some(layer.child(modal::view::<Host>(&Spec::new(ID, "Probe dialog"), popup)))
}
