//! The native selects of the Local Models page (`<select>`).
//!
//! A press or a key opens the option list. Chromium shows it as a macOS system menu, which a page
//! screenshot does not hold, so the menu copies the dark system menu, as the other Settings pages
//! do. A server can list many models, so the list scrolls. A choice changes `shell.local` once,
//! when the user picks an option.

use marionette_ui::settings::{self, POPOVER, font};
use marionette_ui::tokens::{self, colors, hex, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Align, Color, El, Icon, Key, KeyEvent, OverlayTarget, Side, Tx, col, el, icon, row, text};
use serde_json::{Value, json};
use std::rc::Rc;

/// The same-window layer of the option menus.
const MENUS: OverlayTarget = OverlayTarget::new("marionette.settings-local-models.menus");
/// `shell.local` key: the highlighted option of the open menu. The pointer and the arrow keys
/// move it. Only one menu is open at a time.
const HIGHLIGHT: &str = "local_models.select_highlight";

/// The closed select arrow of Chrome on macOS: a thin chevron.
static SELECT_ARROW: Icon = Icon {
    name: "local-models-select-arrow",
    view: 12.0,
    body: r#"<path d="M2.125 4 6 7.875 9.875 4" fill="none" stroke="currentColor" stroke-width="0.92" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Lucide `check`: the mark of the chosen option.
static CHOSEN: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The macOS popup menu, as `features/settings-providers` draws it.
const PAD_Y: f32 = 5.0;
const ROW_H: f32 = 18.0;
const INSET: f32 = 5.0;
const CHECK_COL: f32 = 18.0;
const PAD_R: f32 = 14.0;

/// The three select looks of the page.
#[derive(Clone, Copy, PartialEq)]
pub(crate) enum Look {
    /// The catalog select: `bg-panel border border-edge rounded px-1.5 py-0.5`.
    Catalog,
    /// `FIELD`: `w-full px-2 py-1 rounded bg-panel border border-edge`.
    Field,
    /// The sampling model: `px-2 py-1 rounded-md bg-panel2 border border-edge/50`.
    Sampling,
}

/// What a key does in a select.
#[derive(Clone, Copy, Debug, PartialEq)]
enum SelectKey {
    Open,
    /// Closes the menu and chooses this option.
    Choose(usize),
    /// Moves the highlight of the open menu.
    Highlight(usize),
}

/// The key rules of Chromium on macOS: the arrows, Enter and Space open the menu. In the open menu
/// the arrows move the highlight, and Enter or Space chooses it.
fn select_key(key: &Key, open: Option<usize>, len: usize) -> Option<SelectKey> {
    let last = len.checked_sub(1)?;
    let press = matches!(key, Key::Enter) || matches!(key, Key::Text(t) if t == " ");
    if !press && !matches!(key, Key::Up | Key::Down) {
        return None;
    }
    let Some(at) = open.map(|i| i.min(last)) else { return Some(SelectKey::Open) };
    Some(match key {
        Key::Up => SelectKey::Highlight(at.saturating_sub(1)),
        Key::Down => SelectKey::Highlight((at + 1).min(last)),
        _ => SelectKey::Choose(at),
    })
}

fn is_open<S: ShellHost>(s: &S, key: &str) -> bool {
    s.shell().local(POPOVER).and_then(Value::as_str) == Some(key)
}

fn highlighted<S: ShellHost>(s: &S) -> Option<usize> {
    s.shell().local(HIGHLIGHT).and_then(Value::as_u64).map(|i| i as usize)
}

fn highlight<S: ShellHost>(s: &mut S, i: usize) {
    s.act(Action::Local(HIGHLIGHT.into(), json!(i)));
}

fn close<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(POPOVER.into(), Value::Null));
}

/// Opens the menu of select `key` with its chosen option highlighted, or closes it.
fn toggle<S: ShellHost>(s: &mut S, key: &str, chosen: usize) {
    if is_open(s, key) {
        close(s);
        return;
    }
    highlight(s, chosen);
    s.act(Action::Local(POPOVER.into(), json!(key)));
}

/// Closes the menu and stores option `i` in `shell.local[set_key]`.
fn choose<S: ShellHost>(s: &mut S, values: &[String], i: usize, set_key: &str) {
    close(s);
    if let Some(v) = values.get(i) {
        s.act(Action::Local(set_key.into(), json!(v)));
    }
}

/// Runs a key of select `key`. Returns true when the select uses it.
fn on_select_key<S: ShellHost>(s: &mut S, key: &str, pressed: &Key, chosen: usize, values: &[String], set_key: &str) -> bool {
    let open = is_open(s, key).then(|| highlighted(s).unwrap_or(chosen));
    match select_key(pressed, open, values.len()) {
        None => return false,
        Some(SelectKey::Open) => toggle(s, key, chosen),
        Some(SelectKey::Highlight(i)) => highlight(s, i),
        Some(SelectKey::Choose(i)) => choose(s, values, i, set_key),
    }
    true
}

/// A native select: the text, then Chrome's arrow. `options` are pairs of value and label. The
/// chosen value goes to `shell.local[set_key]`.
pub(crate) fn select<S: ShellHost>(s: &S, key: &str, label: &str, options: Vec<(String, String)>, value: &str, look: Look, set_key: impl Into<String>) -> El {
    let set_key: String = set_key.into();
    let set_key: Rc<str> = set_key.into();
    let c = colors();
    let chosen = options.iter().position(|(v, _)| v == value).unwrap_or(0);
    let words = options.get(chosen).map(|(_, l)| l.clone()).unwrap_or_default();
    let open = is_open(s, key);
    // Chrome sizes a select to its widest option. Each other option is a line of no height and
    // no color, so it adds width only.
    let mut cell = col().w_full().child(text(words.clone()).font(font(11.0, 400.0)).color(c.txt).single_line());
    for (_, l) in options.iter().filter(|(_, l)| *l != words) {
        cell = cell.child(el().h(0.0).clip_y().child(text(l.clone()).font(font(11.0, 400.0)).color(c.txt.alpha(0.0)).single_line()));
    }
    // Chrome puts the arrow about 11.5 px after the text and 4 px inside the right border, in
    // each look (measured at 2x: 23 and 8 device px).
    let body = row()
        .items_center()
        .w_full()
        .gap(8.0)
        .child(el().grow(1.0).min_w(0.0).clip_x().child(cell))
        .child(icon(&SELECT_ARROW, 12.0).color(c.txt).shrink_by(0.0));
    let values: Rc<Vec<String>> = Rc::new(options.iter().map(|(v, _)| v.clone()).collect());
    let scroll_key = format!("{key}-menu-scroll");
    let (key1, key2, scroll1) = (key.to_owned(), key.to_owned(), scroll_key.clone());
    let (values1, set1) = (values.clone(), set_key.clone());
    let mut b = row()
        .key(key.to_owned())
        .role("combobox")
        .label(label.to_owned())
        .expanded(open)
        .focusable(true)
        .focus_ring(2.0, 0.0, c.accent)
        .cursor(rune::Cursor::Default)
        .items_center()
        .border_layout()
        .on_key(move |s: &mut S, k: &KeyEvent, tx: &mut Tx| {
            let used = on_select_key(s, &key1, &k.key, chosen, &values1, &set1);
            if used
                && is_open(s, &key1)
                && let Some(i) = highlighted(s)
            {
                tx.scroll_into_view_in(scroll1.clone(), option_key(&key1, i));
            }
            used
        })
        .on_press(move |s: &mut S| toggle(s, &key2, chosen))
        .child(body);
    if open {
        let (scrim, list) = menu(s, key, label, &options, chosen, values, set_key, scroll_key);
        b = b.portal(MENUS, scrim).portal(MENUS, list);
    }
    // Chrome draws the select text about 4 px inside the padding.
    match look {
        Look::Catalog => b.border(1.0, c.edge).fill(c.panel).pl(rem(0.375) + 4.0).pr(2.0).py(rem(0.125)).radius(settings::radius()),
        Look::Field => b.border(1.0, c.edge).fill(c.panel).w_full().pl(rem(0.5) + 4.0).pr(2.0).py(rem(0.25)).radius(settings::radius()),
        Look::Sampling => b.border(1.0, c.edge.alpha(0.5)).fill(c.panel2).pl(rem(0.5) + 4.0).pr(2.0).py(rem(0.25)).radius(settings::radius_md()),
    }
}

fn option_key(key: &str, i: usize) -> String {
    format!("{key}-option-{i}")
}

/// The option list under select `key`, and the layer behind it that closes it.
#[allow(clippy::too_many_arguments)]
fn menu<S: ShellHost>(s: &S, key: &str, label: &str, options: &[(String, String)], chosen: usize, values: Rc<Vec<String>>, set_key: Rc<str>, scroll_key: String) -> (El, El) {
    let scrim = el()
        .key(format!("{key}-scrim"))
        .anchored_backdrop(key.to_owned())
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
    let lit = highlighted(s).unwrap_or(chosen);
    let mut rows = col().key(format!("{key}-menu-rows")).w_full();
    for (i, (_, l)) in options.iter().enumerate() {
        let (values, set_key) = (values.clone(), set_key.clone());
        let mark = if i == chosen { icon(&CHOSEN, 10.0).color(Color::WHITE.alpha(0.87)) } else { el().size(10.0, 10.0) };
        let mut option = row()
            .key(option_key(key, i))
            .role("option")
            .label(l.clone())
            .no_focus_ring()
            .cursor(rune::Cursor::Default)
            .h(ROW_H)
            .mx(INSET)
            .pr(PAD_R)
            .radius(4.0)
            .items_center()
            .fill(if i == lit { hex("#0a63d6") } else { Color::TRANSPARENT })
            // A real move only: a row that a key scrolls under the pointer keeps the highlight of
            // the key.
            .on_pointer_move_local(move |s: &mut S, _ev, _tx: &mut Tx| {
                if highlighted(s) != Some(i) {
                    highlight(s, i);
                }
            })
            .on_press(move |s: &mut S| choose(s, &values, i, &set_key))
            .child(el().w(CHECK_COL).items_center().child(mark))
            .child(text(l.clone()).font(font(11.0, 400.0)).color(Color::WHITE.alpha(0.87)).single_line());
        if i == chosen {
            let (scope, own) = (scroll_key.clone(), option_key(key, i));
            option = option.on_mount(move |_s: &mut S, tx: &mut Tx| tx.scroll_into_view_in(scope.clone(), own.clone()));
        }
        rows = rows.child(option);
    }
    let (vw, vh) = tokens::viewport();
    let list = col()
        .key(format!("{key}-menu"))
        .role("listbox")
        .label(label.to_owned())
        .py(PAD_Y)
        .max_w((vw - 16.0).max(0.0))
        .fill(hex("#2b2b2dfa"))
        .border(1.0, Color::WHITE.alpha(0.14))
        .radius(8.0)
        .shadow(16.0, 30.0, Color::BLACK.alpha(0.35))
        .shadow(1.0, 3.0, Color::BLACK.alpha(0.3))
        .on_press(|_: &mut S| {})
        // At this height the list fits above or below its select.
        .child(col().key(scroll_key).w_full().max_h((vh * 0.4).max(ROW_H)).scroll(rune::ScrollSpec::default()).child(rows))
        .anchored(key.to_owned(), Side::Bottom, Align::Start, 2.0)
        .anchored_round();
    (scrim, list)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::Fake;

    /// The keys open the menu, move the highlight, and choose one option at the end. The value
    /// does not change before that.
    #[test]
    fn keys_choose_an_option_from_the_open_menu() {
        let values: Vec<String> = (0..30).map(|i| format!("m{i}")).collect();
        let mut s = Fake::default();
        let key = |s: &mut Fake, k: Key| assert!(on_select_key(s, "x", &k, 3, &values, "picked"));
        key(&mut s, Key::Down);
        assert!(is_open(&s, "x"));
        assert_eq!(highlighted(&s), Some(3));
        for _ in 0..40 {
            key(&mut s, Key::Down);
        }
        key(&mut s, Key::Up);
        assert_eq!(highlighted(&s), Some(28));
        assert!(s.shell().local("picked").is_none());
        key(&mut s, Key::Enter);
        assert_eq!(s.shell().local("picked"), Some(&json!("m28")));
        assert!(!is_open(&s, "x"));
        assert!(!on_select_key(&mut s, "x", &Key::Text("q".into()), 3, &values, "picked"));
        assert_eq!(select_key(&Key::Enter, None, 0), None);
    }

    /// A press opens the list and does not change the value. A press on an option chooses it.
    #[test]
    fn a_press_opens_the_list() {
        let values = ["a".to_owned(), "b".to_owned()];
        let mut s = Fake::default();
        toggle(&mut s, "x", 0);
        assert!(is_open(&s, "x"));
        assert!(s.shell().local("picked").is_none());
        choose(&mut s, &values, 1, "picked");
        assert_eq!(s.shell().local("picked"), Some(&json!("b")));
        assert!(!is_open(&s, "x"));
        toggle(&mut s, "x", 1);
        toggle(&mut s, "x", 1);
        assert!(!is_open(&s, "x"));
    }
}
