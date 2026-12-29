//! The edit bar at the top of the composer card (React `ComposerDock.tsx`, the block that shows
//! when `editingIndex !== null || canRevertEdit || editNotice`): the pencil, the text ("Editing
//! message #N", "Prior turns set aside" or the notice), and the buttons Resubmit, Cancel,
//! Revert?, Dismiss and the X of a notice alone.
//!
//! The state is `edit_flow::EditState`. The host owns it and runs the effects.

use marionette_ui::tokens::{self, colors};
use rune::tok::TextStyle;
use rune::{El, Icon, Key, KeyEvent, Tx, el, icon, row, text};

use crate::edit_flow::{EditState, Event};
use crate::{BORDER, ComposerHost, FIELD_KEY, body, card_radius, dictation, fast, has_input, hovered, track_hover};

static PENCIL: Icon = Icon {
    name: "lucide-pencil",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/><path d="m15 5 4 4"/></g>"#,
};
static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};

/// `text-ui-11.5` (the body line height is 1.5).
const BAR_TYPE: TextStyle = tokens::ui(11.5, 400.0).lh(17.25);
/// `font-semibold text-ui-10` (Resubmit, Revert?).
const STRONG_TYPE: TextStyle = tokens::ui(10.0, 600.0).lh(15.0);
/// `font-medium text-ui-10` (Cancel, Dismiss).
const QUIET_TYPE: TextStyle = tokens::ui(10.0, 500.0).lh(15.0);

/// The look of a bar button.
#[derive(Clone, Copy)]
enum Tone {
    /// `text-accent hover:text-txt border-accent/40 bg-accent/10 hover:bg-accent/20`.
    Accent,
    /// `text-faint hover:text-muted border-edge bg-panel2/50 hover:bg-panel2`.
    Quiet,
}

/// The bar, or `None` when it does not show.
pub(crate) fn view<S: ComposerHost>(s: &S) -> Option<El> {
    let state = s.edit_flow();
    if !state.bar_shows() {
        return None;
    }
    let c = colors();
    let busy = state.busy();
    let editing = state.editing_index().is_some();
    let revert = !editing && state.can_revert();
    // `showStandaloneEditNoticeDismiss`: a notice with no edit and no revert.
    let lone = matches!(state.shown(), EditState::Idle { notice: Some(_) });
    let label = state.bar_text().unwrap_or_default();
    let left = row()
        .key("edit-bar-text")
        .gap(tokens::rem(0.375))
        .center_y()
        .min_w(0.0)
        .shrink_by(1.0)
        .child(icon(&PENCIL, 11.0).color(c.accent))
        .child(text(label).font(body(BAR_TYPE)).color(c.accent).nowrap().truncate().min_w(0.0));
    let right = row()
        .key("edit-bar-actions")
        .gap(tokens::rem(0.25))
        .center_y()
        .children(editing.then(|| {
            // A press runs `send()`. While dictation runs, it finishes that first, as Enter does.
            button::<S>(s, "edit-resubmit", "Resubmit", Tone::Accent, busy || !has_input(s), |s, tx| {
                if dictation::active(s) { dictation::stop_and_submit(s) } else { s.send(tx) }
            })
        }))
        .children(editing.then(|| button::<S>(s, "edit-cancel", "Cancel", Tone::Quiet, busy, |s, tx| s.edit_event(Event::Cancel, tx))))
        .children(revert.then(|| button::<S>(s, "edit-revert", "Revert?", Tone::Accent, busy, |s, tx| s.edit_event(Event::Revert, tx))))
        // Dismiss has no `disabled` in React.
        .children(revert.then(|| button::<S>(s, "edit-dismiss", "Dismiss", Tone::Quiet, false, |s, tx| s.edit_event(Event::Dismiss, tx))))
        .children(lone.then(|| close::<S>(s)));
    let r = card_radius() - BORDER;
    Some(
        row()
            .key("edit-bar")
            .w_full()
            .px(tokens::rem(0.875))
            .py(tokens::rem(0.375))
            .gap(tokens::rem(0.5))
            .center_y()
            .fill(c.panel)
            .corners([r, r, 0.0, 0.0])
            .border_sides([0.0, 0.0, 1.0, 0.0], c.edge)
            // A press on the bar does not move the caret to the field (`select-none`).
            .on_press(|_: &mut S| {})
            .child(left)
            .child(el().grow(1.0))
            .child(right),
    )
}

/// One bar button: `px-1.5 py-0.5 rounded border`, `disabled:opacity-50`.
fn button<S: ComposerHost>(s: &S, key: &'static str, word: &'static str, tone: Tone, disabled: bool, press: fn(&mut S, &mut Tx)) -> El {
    let c = colors();
    let hot = !disabled && hovered(s, key);
    let (ink, border, fill, style) = match tone {
        Tone::Accent => (if hot { c.txt } else { c.accent }, c.accent.alpha(0.4), c.accent.alpha(if hot { 0.2 } else { 0.1 }), STRONG_TYPE),
        Tone::Quiet => (if hot { c.muted } else { c.faint }, c.edge, if hot { c.panel2 } else { c.panel2.alpha(0.5) }, QUIET_TYPE),
    };
    let b = row()
        .key(key)
        .role("button")
        .label(word)
        .px(tokens::rem(0.375) + BORDER)
        .py(tokens::rem(0.125) + BORDER)
        .center_y()
        .radius(tokens::rem(0.25))
        .border(1.0, border)
        .fill(fill)
        .motion(fast())
        .child(text(word).font(body(style)).color(ink).nowrap());
    if disabled {
        return b.opacity(0.5).disabled(true).focusable(false);
    }
    let b = b
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent.alpha(0.6))
        .on_press(move |s: &mut S, tx: &mut Tx| press(s, tx));
    track_hover::<S>(b, key)
}

/// The X of a notice alone (`aria-label="Dismiss notice"`): the quiet button with the 11 px X.
fn close<S: ComposerHost>(s: &S) -> El {
    let c = colors();
    let hot = hovered(s, "edit-notice-dismiss");
    let ink = if hot { c.muted } else { c.faint };
    let b = row()
        .key("edit-notice-dismiss")
        .role("button")
        .label("Dismiss notice")
        .px(tokens::rem(0.375) + BORDER)
        .py(tokens::rem(0.125) + BORDER)
        .center_y()
        .radius(tokens::rem(0.25))
        .border(1.0, c.edge)
        .fill(if hot { c.panel2 } else { c.panel2.alpha(0.5) })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent.alpha(0.6))
        // The button keeps the line box of its 10 px text: the icon sits in a 15 px line.
        .child(el().h(15.0).center_y().child(icon(&X, 11.0).color(ink)))
        .on_press(|s: &mut S, tx: &mut Tx| s.edit_event(Event::Dismiss, tx));
    track_hover::<S>(b, "edit-notice-dismiss")
}

/// Escape in the composer field while an edit is open (`handleKeyDown`): Cancel.
pub(crate) fn on_escape<S: ComposerHost>(s: &mut S, key: &KeyEvent, tx: &mut Tx) -> bool {
    if key.key != Key::Escape || !tx.focused().is_some_and(|k| k.ends_with(FIELD_KEY)) {
        return false;
    }
    let state = s.edit_flow();
    if state.editing_index().is_none() && !state.can_revert() {
        return false;
    }
    s.edit_event(Event::Cancel, tx);
    true
}
