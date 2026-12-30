//! A native `<select>` of the General page: `bg-panel border border-edge rounded px-1.5 py-0.5
//! text-ui-11 text-txt focus:outline-none focus:border-accent`.
//!
//! Chromium draws the closed select as wide as its widest option. A press opens the option list.
//! Chromium shows that list as a macOS system menu, which a page screenshot does not hold, so the
//! menu copies the system menu of the dark appearance (as the Economics card does). Up and Down
//! on the closed select choose the previous or next option, and a typed letter chooses the next
//! option that starts with it, as Chromium does. In the open menu these keys only move the
//! highlight, and Enter or Space chooses the highlighted option.

use marionette_ui::settings::{self, POPOVER};
use marionette_ui::tokens::{colors, hex, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Align, Color, El, Icon, Key, KeyEvent, OverlayTarget, Side, Tx, col, el, icon, row, text};
use serde_json::{Value, json};
use std::rc::Rc;

/// The same-window layer of the option menus.
const MENUS: OverlayTarget = OverlayTarget::new("marionette.settings-general.menus");

/// The closed select arrow of Chrome on macOS: a thin chevron in a 12 px box.
static ARROW_DOWN: Icon = Icon {
    name: "settings-general-select-arrow",
    view: 12.0,
    body: r#"<path d="M2.125 4 6 7.875 9.875 4" fill="none" stroke="currentColor" stroke-width="0.92" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Lucide `check`: the mark of the chosen option.
static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The arrow box.
const ARROW: f32 = 12.0;
/// Chrome draws the text of a select about 4.5 px inside its padding (measured on the 2x
/// references: ink starts 23 device px after the border).
const TEXT_INSET: f32 = 4.5;
/// The extra space of Chrome between the widest option and the arrow (measured: 26 device px
/// from the text ink to the arrow ink, against 19 with the padding alone).
const ARROW_GAP: f32 = 3.0;
/// The space after the arrow, inside the border.
const ARROW_PAD_R: f32 = 1.0;
/// The line box of an 11 px select.
const LINE: f32 = 15.0;

/// The macOS popup menu (see the Economics card).
const PAD_Y: f32 = 5.0;
const ROW_H: f32 = 18.0;
const INSET: f32 = 5.0;
const CHECK_COL: f32 = 18.0;
const PAD_R: f32 = 14.0;

/// `shell.local` key: the index of the option that the keyboard highlights in the open menu. No
/// value: the highlight is on the chosen option, and the menu does not draw it.
const HIGHLIGHT: &str = "general.select_at";

/// One option: value and label.
pub type Options = &'static [(&'static str, &'static str)];

/// A select. `on_choose` gets the value of the chosen option (only when it changes).
/// `drops_focus`: a choice disables the select while it saves, so the browser drops the focus
/// (React then shows no focus border). The select parks the focus after a choice (`crate::parking`).
#[allow(clippy::too_many_arguments)]
pub fn select<S: ShellHost>(
    s: &S,
    id: &'static str,
    label: &'static str,
    options: Options,
    value: &str,
    disabled: bool,
    drops_focus: bool,
    on_choose: impl Fn(&mut S, &'static str) + 'static,
) -> El {
    let c = colors();
    let key = format!("settings-select-{id}");
    let on_choose: Rc<dyn Fn(&mut S, &'static str)> = Rc::new(on_choose);
    let chosen = options.iter().position(|(v, _)| *v == value).unwrap_or(0);
    let open = is_open(s, id);
    // The text column is as wide as the widest option: each option is a line, and all but the
    // chosen one have no height and no paint.
    let words = col().key(format!("{key}-words")).children(options.iter().enumerate().map(|(i, (_, l))| {
        let t = text(*l).font(settings::font(11.0, 400.0).lh(LINE)).color(c.txt).single_line();
        if i == chosen { t } else { el().h(0.0).clip_y().opacity(0.0).a11y_hidden().child(t) }
    }));
    let pad_x = rem(0.375);
    let mut out = row()
        .key(key.clone())
        .role("combobox")
        .label(label)
        .expanded(open)
        .focusable(!disabled)
        .disabled(disabled)
        .no_focus_ring()
        .cursor(rune::Cursor::Default)
        .items_center()
        .h(rem(0.125) * 2.0 + LINE + 2.0)
        .radius(rem(0.25))
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        .pl(pad_x + TEXT_INSET)
        .pr(ARROW_PAD_R)
        .child(words)
        .child(el().w(pad_x + ARROW_GAP))
        .child(icon(&ARROW_DOWN, ARROW).color(c.txt));
    if disabled {
        let out = out.opacity(0.3);
        return if drops_focus { crate::parking(&key, out) } else { out };
    }
    let pick = on_choose.clone();
    let key_park = key.clone();
    out = out
        .focus_border(c.accent)
        .on_key(move |s: &mut S, k: &KeyEvent, tx: &mut Tx| {
            let open = is_open(s, id);
            let at = if open { highlight(s).unwrap_or(chosen) } else { chosen };
            match key_step(options, open, at, k) {
                Step::Ignore => return false,
                Step::Toggle => toggle(s, id),
                Step::Highlight(i) => s.act(Action::Local(HIGHLIGHT.into(), json!(i))),
                Step::Choose(i) => {
                    if open {
                        close(s);
                    }
                    if let Some((v, _)) = options.get(i).filter(|_| i != chosen) {
                        pick(s, v);
                        if drops_focus {
                            tx.focus(crate::park_key(&key_park), false);
                        }
                    }
                }
            }
            true
        })
        .on_press(move |s: &mut S| toggle(s, id));
    if open {
        let scrim = el()
            .key(format!("{key}-scrim"))
            .anchored_backdrop(key.clone())
            .w_full()
            .h_full()
            .focusable(false)
            .hover_passes_below()
            .press_focuses_below()
            .a11y_hidden()
            .on_press(|s: &mut S, tx: &mut Tx| {
                tx.instant();
                close(s);
            });
        let mut menu = col()
            .key(format!("{key}-menu"))
            .role("listbox")
            .label(label)
            .py(PAD_Y)
            .fill(hex("#2b2b2dfa"))
            .border(1.0, Color::WHITE.alpha(0.14))
            .radius(8.0)
            .shadow(16.0, 30.0, Color::BLACK.alpha(0.35))
            .shadow(1.0, 3.0, Color::BLACK.alpha(0.3))
            .on_press(|_: &mut S| {});
        let lit = highlight(s);
        for (i, (v, l)) in options.iter().enumerate() {
            let pick = on_choose.clone();
            let park = key.clone();
            let mark = if *v == value { icon(&CHECK, 10.0).color(Color::WHITE.alpha(0.87)) } else { el().size(10.0, 10.0) };
            let option = row()
                .key(format!("{key}-option-{v}"))
                .role("option")
                .label(*l)
                .focusable(true)
                .no_focus_ring()
                .cursor(rune::Cursor::Default)
                .h(ROW_H)
                .mx(INSET)
                .pr(PAD_R)
                .radius(4.0)
                .items_center()
                // The pointer takes the highlight back from the keyboard.
                .on_hover_change(|s: &mut S, on: bool, _tx: &mut Tx| {
                    if on && highlight(s).is_some() {
                        s.act(Action::Local(HIGHLIGHT.into(), Value::Null));
                    }
                })
                .on_press(move |s: &mut S, tx: &mut Tx| {
                    close(s);
                    if *v != options[chosen].0 {
                        pick(s, v);
                        if drops_focus {
                            tx.focus(crate::park_key(&park), false);
                        }
                    }
                })
                .child(el().w(CHECK_COL).items_center().child(mark))
                .child(text(*l).font(settings::font(11.0, 400.0)).color(Color::WHITE.alpha(0.87)).single_line());
            // One row at a time is blue: the one of the keyboard, else the one under the pointer.
            menu = menu.child(match lit {
                None => option.hover(hex("#0a63d6")),
                Some(at) if at == i => option.fill(hex("#0a63d6")),
                Some(_) => option,
            });
        }
        let dx = INSET + CHECK_COL - (1.0 + rem(0.375) + TEXT_INSET);
        let dy = -((rem(0.125) * 2.0 + LINE + 2.0) / 2.0 + PAD_Y + chosen as f32 * ROW_H + ROW_H / 2.0);
        let menu = menu.anchored(key.clone(), Side::Bottom, Align::Start, 0.0).anchored_margin(0.0).anchored_round().offset(-dx, dy);
        out = out.portal(MENUS, scrim).portal(MENUS, menu);
    }
    if drops_focus { crate::parking(&key, out) } else { out }
}

/// The index of the first option after `at` (with wrap) whose label starts with `typed`, case
/// blind. None for a blank `typed`.
fn type_ahead(options: Options, at: usize, typed: &str) -> Option<usize> {
    let typed = typed.trim().to_lowercase();
    if typed.is_empty() {
        return None;
    }
    let n = options.len();
    (1..=n).map(|d| (at + d) % n).find(|&i| options[i].1.to_lowercase().starts_with(&typed))
}

/// What a key does on the select.
#[derive(Debug, PartialEq, Eq)]
enum Step {
    /// The key is not for the select.
    Ignore,
    Toggle,
    /// Moves the highlight of the open menu.
    Highlight(usize),
    /// Takes the option and closes the menu.
    Choose(usize),
}

/// The step of a key. `at`: the highlighted option of the open menu, or the chosen option of the
/// closed select.
fn key_step(options: Options, open: bool, at: usize, k: &KeyEvent) -> Step {
    let last = options.len().saturating_sub(1);
    let go = |i: usize| if open { Step::Highlight(i) } else { Step::Choose(i) };
    let press = if open { Step::Choose(at) } else { Step::Toggle };
    match &k.key {
        Key::Enter => press,
        Key::Text(t) if t == " " => press,
        Key::Up | Key::Down if k.mods.alt && !open => Step::Toggle,
        Key::Up => go(at.saturating_sub(1)),
        Key::Down => go((at + 1).min(last)),
        // Type-ahead, as Chromium does: the next option after `at` whose label starts with it.
        Key::Text(t) if !k.mods.cmd && !k.mods.ctrl && !k.mods.alt => type_ahead(options, at, t).map_or(Step::Ignore, go),
        _ => Step::Ignore,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(key: Key) -> KeyEvent {
        KeyEvent { key, mods: rune::Mods::default() }
    }

    /// In the open menu the arrows and letters move the highlight only. Enter chooses it.
    #[test]
    fn the_open_menu_chooses_only_on_enter() {
        assert_eq!(key_step(OPTS, true, 0, &key(Key::Down)), Step::Highlight(1));
        assert_eq!(key_step(OPTS, true, 2, &key(Key::Down)), Step::Highlight(2));
        assert_eq!(key_step(OPTS, true, 1, &key(Key::Up)), Step::Highlight(0));
        assert_eq!(key_step(OPTS, true, 0, &key(Key::Text("s".into()))), Step::Highlight(1));
        assert_eq!(key_step(OPTS, true, 2, &key(Key::Enter)), Step::Choose(2));
        assert_eq!(key_step(OPTS, true, 2, &key(Key::Text(" ".into()))), Step::Choose(2));
    }

    /// The closed select chooses at once, and Enter opens it.
    #[test]
    fn the_closed_select_chooses_with_the_arrows() {
        assert_eq!(key_step(OPTS, false, 0, &key(Key::Down)), Step::Choose(1));
        assert_eq!(key_step(OPTS, false, 0, &key(Key::Up)), Step::Choose(0));
        assert_eq!(key_step(OPTS, false, 0, &key(Key::Enter)), Step::Toggle);
        assert_eq!(key_step(OPTS, false, 0, &key(Key::Escape)), Step::Ignore);
        assert_eq!(key_step(&[], false, 0, &key(Key::Down)), Step::Choose(0));
    }

    const OPTS: Options = &[("catalog", "Catalog"), ("hybrid", "Summary and handle index"), ("summary", "Summary")];

    #[test]
    fn a_letter_chooses_the_next_match() {
        assert_eq!(type_ahead(OPTS, 0, "s"), Some(1));
        assert_eq!(type_ahead(OPTS, 1, "S"), Some(2));
        assert_eq!(type_ahead(OPTS, 2, "s"), Some(1));
        assert_eq!(type_ahead(OPTS, 1, "c"), Some(0));
        assert_eq!(type_ahead(OPTS, 0, "x"), None);
        assert_eq!(type_ahead(OPTS, 0, " "), None);
    }
}

fn is_open<S: ShellHost>(s: &S, id: &str) -> bool {
    s.shell().local(POPOVER).and_then(Value::as_str) == Some(id)
}

fn highlight<S: ShellHost>(s: &S) -> Option<usize> {
    s.shell().local(HIGHLIGHT).and_then(Value::as_u64).map(|n| n as usize)
}

/// Opens or closes the menu, with no highlight. Escape closes a menu outside this file, so the
/// highlight goes at the next open too.
fn toggle<S: ShellHost>(s: &mut S, id: &str) {
    let open = is_open(s, id);
    s.act(Action::Local(HIGHLIGHT.into(), Value::Null));
    s.act(Action::Local(POPOVER.into(), if open { Value::Null } else { json!(id) }));
}

fn close<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(POPOVER.into(), Value::Null));
}
