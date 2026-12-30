//! The page dialogs and the page context menu of the Browser card.
//!
//! Electron shows these with native parts (`electron/main.cjs`): a message box for `alert` and
//! `confirm`, and a popup menu (`wireContextMenu`). The card draws them over the page, with
//! `marionette_ui` tokens. The engine waits for each answer (`marionette_web::Web`).
//!
//! Electron has no permission handler, so it grants the camera, the microphone or the location
//! with no question. The card asks first.
//!
//! Context menu (`wireContextMenu`):
//! - In an editable field: up to 5 spelling suggestions and "Add to dictionary" for a misspelled
//!   word (`editableContextMenuTemplate`), then Cut, Copy, Paste, Select All.
//! - On a link that `isAllowedExternalUrl` takes: "Open in system browser", "Open in-app
//!   browser", "Copy link" (`linkContextMenuTemplate`).
//! - Else no menu.

use marionette_ui::shell::BROWSER_URL;
use marionette_ui::tokens::{colors, rem};
use marionette_ui::Action;
use marionette_web::{ContextMenuCommand, DialogKind, PageContextMenu, PermissionKind};
use rune::{El, Key, KeyEvent, Tx, col, el, row, text};
use serde_json::Value;

use crate::{BrowserHost, TEXT, fade, radius, ui};

/// `MAX_SPELLCHECK_WORD`.
const MAX_SPELLCHECK_WORD: usize = 128;
/// `suggestions.slice(0, 5)`.
const MAX_SUGGESTIONS: usize = 5;
/// The menu width before its first layout.
const MENU_W: f32 = 200.0;
/// The width of the dialog card.
const DIALOG_W: f32 = 320.0;
pub(crate) const MENU_KEY: &str = "browser-menu";
/// The key of the first menu row, which gets the keyboard when the menu opens. A menu never
/// starts with a separator.
pub(crate) const FIRST_ROW: &str = "browser-menu-item-0";
/// The key of the page surface (`Web::surface`), which gets the keyboard back after the menu.
const PAGE_KEY: &str = "browser-page";

/// One row of the page context menu.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum Item {
    Suggest(String),
    AddWord(String),
    Separator,
    Cut,
    Copy,
    Paste,
    SelectAll,
    External(String),
    InApp(String),
    CopyLink(String),
}

impl Item {
    fn label(&self) -> &str {
        match self {
            Item::Suggest(w) => w,
            Item::AddWord(_) => "Add to dictionary",
            Item::Separator => "",
            Item::Cut => "Cut",
            Item::Copy => "Copy",
            Item::Paste => "Paste",
            Item::SelectAll => "Select All",
            Item::External(_) => "Open in system browser",
            Item::InApp(_) => "Open in-app browser",
            Item::CopyLink(_) => "Copy link",
        }
    }
}

/// `spellcheckWord`: the trimmed word, or none when empty or longer than 128 characters.
fn spellcheck_word(value: Option<&str>) -> Option<&str> {
    let w = value?.trim();
    (!w.is_empty() && w.chars().count() <= MAX_SPELLCHECK_WORD).then_some(w)
}

/// `isAllowedExternalUrl`: a `mailto:`, `http:` or `https:` URL.
fn allowed_external(url: &str) -> bool {
    let t = url.trim().to_ascii_lowercase();
    !t.is_empty() && (t.starts_with("mailto:") || t.starts_with("http://") || t.starts_with("https://"))
}

/// The rows of the menu for a right-click (empty: Electron shows no menu).
pub(crate) fn menu_items(m: &PageContextMenu) -> Vec<Item> {
    let mut items = Vec::new();
    if m.is_editable {
        if let Some(word) = spellcheck_word(m.misspelled_word.as_deref()) {
            items.extend(m.suggestions.iter().take(MAX_SUGGESTIONS).filter(|s| !s.is_empty()).map(|s| Item::Suggest(s.clone())));
            items.push(Item::AddWord(word.to_owned()));
            items.push(Item::Separator);
        }
        items.extend([Item::Cut, Item::Copy, Item::Paste, Item::Separator, Item::SelectAll]);
        return items;
    }
    match m.link_url.as_deref().filter(|u| allowed_external(u)) {
        Some(url) => vec![Item::External(url.to_owned()), Item::InApp(url.to_owned()), Item::CopyLink(url.to_owned())],
        None => items,
    }
}

/// The height of a menu row: `text-ui-11` and `py-1`, and of a separator: 1 px and `my-1`.
fn row_h(item: &Item) -> f32 {
    if *item == Item::Separator { 1.0 + 2.0 * rem(0.25) } else { TEXT * 1.5 + 2.0 * rem(0.25) }
}

/// The menu box at the press point, moved in so it fits in the page box, as a native menu.
pub(crate) fn place_menu(at: (f32, f32), size: (f32, f32), bounds: (f32, f32)) -> (f32, f32) {
    let fit = |p: f32, s: f32, b: f32| if p + s > b { (b - s).max(0.0) } else { p.max(0.0) };
    (fit(at.0, size.0, bounds.0), fit(at.1, size.1, bounds.1))
}

/// Runs the pick of `item` for the menu of engine tab `tab`, and closes the menu.
fn pick<S: BrowserHost>(s: &mut S, tab: u64, item: &Item, tx: &mut Tx) {
    let host_clip = s.web().uses_host_clipboard();
    let cmd = match item {
        Item::Separator => return,
        Item::Suggest(w) => Some(ContextMenuCommand::ReplaceMisspelling { word: w.clone() }),
        Item::AddWord(w) => Some(ContextMenuCommand::AddToDictionary { word: w.clone() }),
        Item::Cut => Some(if host_clip { ContextMenuCommand::CutToHost } else { ContextMenuCommand::Cut }),
        Item::Copy => Some(if host_clip { ContextMenuCommand::CopyToHost } else { ContextMenuCommand::Copy }),
        Item::Paste if host_clip => {
            tx.read_clipboard(move |s: &mut S, content, _tx| s.web_mut().paste_text(tab, content.text()));
            None
        }
        Item::Paste => Some(ContextMenuCommand::Paste),
        Item::SelectAll => Some(ContextMenuCommand::SelectAll),
        Item::External(url) => {
            s.act(Action::OpenUrl(url.clone()));
            None
        }
        Item::InApp(url) => {
            // `openAgentUrl`: only an http(s) URL opens in the card, in a new tab.
            let lower = url.to_ascii_lowercase();
            if lower.starts_with("http://") || lower.starts_with("https://") {
                s.act(Action::Local(BROWSER_URL.into(), Value::String(url.clone())));
            }
            None
        }
        Item::CopyLink(url) => {
            tx.copy(url.clone());
            None
        }
    };
    s.web_mut().answer_menu(tab, cmd);
    tx.focus(PAGE_KEY, false);
    tx.instant();
}

/// The open menu of engine tab `tab`: a clear layer over the page (a press there closes the
/// menu) and the menu box at the press point.
pub(crate) fn menu<S: BrowserHost>(s: &S, tab: u64) -> Option<El> {
    let m = s.web().context_menu(tab)?;
    let items = menu_items(m);
    if items.is_empty() {
        return None;
    }
    let c = colors();
    let h = items.iter().map(row_h).sum::<f32>() + 2.0 * rem(0.25) + 2.0;
    let w = rune::memo::window_layout_with(MENU_KEY, |r| r[2]).unwrap_or(MENU_W);
    let bounds = rune::memo::window_layout_with("browser-body", |r| (r[2], r[3])).unwrap_or((w, h));
    let (x, y) = place_menu((m.x as f32, m.y as f32), (w, h), bounds);
    let rows = items.into_iter().enumerate().map(|(i, item)| {
        if item == Item::Separator {
            return el().key(format!("browser-menu-sep-{i}")).w_full().h(1.0).my(rem(0.25)).fill(c.edge);
        }
        let label = item.label().to_owned();
        row()
            .key(format!("browser-menu-item-{i}"))
            .role("menuitem")
            .label(label.clone())
            .focusable(true)
            .press_on_return()
            .cursor(rune::Cursor::Pointer)
            .w_full()
            .px(rem(0.75))
            .py(rem(0.25))
            .hover_fill(c.panel2)
            .hover_motion(fade(), fade())
            .on_press(move |s: &mut S, tx: &mut Tx| pick(s, tab, &item, tx))
            .child(text(label).font(ui(400.0)).color(c.txt).single_line())
    });
    let boxed = col()
        .key(MENU_KEY)
        .role("menu")
        .label("Page menu")
        .absolute(x, y)
        .min_w(MENU_W)
        .py(rem(0.25))
        .radius(radius())
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        // A press on the box padding keeps the menu open.
        .on_press(|_s: &mut S, _tx: &mut Tx| {})
        .children(rows);
    Some(
        el().key("browser-menu-layer")
            .pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0))
            .on_press(move |s: &mut S, tx: &mut Tx| {
                s.web_mut().answer_menu(tab, None);
                tx.focus(PAGE_KEY, false);
                tx.instant();
            })
            .child(boxed),
    )
}

/// The dialog button: OK in the accent (`bg-accent/20 border-accent text-accent`), Cancel with
/// the edge. A button waits until the dialog takes a press (`InputGuard`).
fn button<S: BrowserHost>(key: &'static str, label: &'static str, primary: bool, armed: bool, f: impl Fn(&mut S) + Copy + 'static) -> El {
    let c = colors();
    let (ink, edge, fill, hover) = if primary {
        (c.accent, c.accent, c.accent.alpha(0.2), c.accent.alpha(0.3))
    } else {
        (c.muted, c.edge, rune::Color::TRANSPARENT, c.panel2)
    };
    let b = row()
        .key(key)
        .role("button")
        .label(label)
        .shrink_by(0.0)
        .px(rem(0.75))
        .py(rem(0.25))
        .radius(radius())
        .fill(fill)
        .border(1.0, edge)
        .border_layout()
        .child(text(label).font(ui(500.0)).color(ink).single_line());
    if !armed {
        return b.disabled(true).opacity(0.4);
    }
    b.focusable(true)
        .cursor(rune::Cursor::Pointer)
        .hover_fill(hover)
        .hover_motion(fade(), fade())
        // Not `press_on_return`: the card takes Return as OK ([`on_key`]) before that acts.
        .on_key(move |s: &mut S, ev: &KeyEvent, tx: &mut Tx| {
            let press = ev.key == Key::Enter && !tx.key_repeat();
            if press {
                f(s);
                tx.instant();
            }
            press
        })
        .on_press(move |s: &mut S, tx: &mut Tx| {
            f(s);
            tx.instant();
        })
}

/// The card of a dialog or a permission request. It stays in the page box: a long text scrolls,
/// and the buttons always show.
fn card<S: BrowserHost>(key: &str, origin: &str, message: String, buttons: El) -> El {
    let c = colors();
    let gap = 2.0 * rem(0.5);
    let (w, h) = rune::memo::window_layout_with("browser-body", move |r| (r[2] - gap, r[3] - gap)).unwrap_or((DIALOG_W, f32::INFINITY));
    let words = col()
        .key(format!("{key}-words"))
        .w_full()
        .min_h(0.0)
        .shrink()
        .gap(rem(0.75))
        .scroll(rune::ScrollSpec::default())
        .children((!origin.is_empty()).then(|| text(origin.to_owned()).key(format!("{key}-origin")).font(ui(500.0)).color(c.txt).wrap_anywhere().w_full()))
        .children((!message.is_empty()).then(|| text(message).key(format!("{key}-text")).font(ui(400.0)).color(c.muted).wrap_anywhere().w_full()));
    col()
        .key(key.to_owned())
        .role("alertdialog")
        .label(origin.to_owned())
        .w(DIALOG_W.min(w.max(0.0)))
        .max_h(h.max(0.0))
        .gap(rem(0.75))
        .padding(rem(1.0))
        .radius(rem(0.5))
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        .on_press(|_s: &mut S, _tx: &mut Tx| {})
        .child(words)
        .child(buttons.shrink_by(0.0))
}

/// The open `alert` or `confirm` of engine tab `tab`: a dim layer over the page that takes every
/// press, and a card with the page origin, the message, and OK (and Cancel for `confirm`).
pub(crate) fn dialog<S: BrowserHost>(s: &S, tab: u64) -> Option<El> {
    let (d, armed) = s.web().dialog(tab)?;
    let id = d.id;
    let confirm = d.kind == DialogKind::Confirm;
    let mut buttons = row().key("browser-dialog-buttons").w_full().flex_wrap().justify_end().gap(rem(0.5));
    if confirm {
        buttons = buttons.child(button::<S>("browser-dialog-cancel", "Cancel", false, armed, move |s| {
            s.web_mut().answer_dialog(tab, id, false);
        }));
    }
    buttons = buttons.child(button::<S>("browser-dialog-ok", "OK", true, armed, move |s| {
        s.web_mut().answer_dialog(tab, id, true);
    }));
    Some(
        col()
            .key("browser-dialog-layer")
            .pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0))
            .center()
            .fill(rune::Color::BLACK.alpha(0.4))
            .on_press(|_s: &mut S, _tx: &mut Tx| {})
            .child(card::<S>("browser-dialog", &d.origin, d.message.clone(), buttons)),
    )
}

/// What a page asks for, as one sentence.
fn permission_text(kinds: &[PermissionKind]) -> String {
    let names: Vec<&str> = kinds
        .iter()
        .map(|k| match k {
            PermissionKind::Camera => "use your camera",
            PermissionKind::Microphone => "use your microphone",
            PermissionKind::Location => "know your location",
            PermissionKind::Notifications => "show notifications",
            PermissionKind::ClipboardRead => "read your clipboard",
        })
        .collect();
    format!("This page wants to {}.", names.join(" and "))
}

/// The open permission request of engine tab `tab`: a card at the top left of the page with the
/// page origin, the request, and Block and Allow. The page stays usable around it.
pub(crate) fn permission<S: BrowserHost>(s: &S, tab: u64) -> Option<El> {
    let (p, armed) = s.web().permission(tab)?;
    let id = p.id;
    let buttons = row()
        .key("browser-permission-buttons")
        .w_full()
        .flex_wrap()
        .justify_end()
        .gap(rem(0.5))
        .child(button::<S>("browser-permission-block", "Block", false, armed, move |s| {
            s.web_mut().answer_permission(tab, id, false);
        }))
        .child(button::<S>("browser-permission-allow", "Allow", true, armed, move |s| {
            s.web_mut().answer_permission(tab, id, true);
        }));
    Some(card::<S>("browser-permission", &p.origin, permission_text(&p.kinds), buttons).absolute(rem(0.5), rem(0.5)))
}

/// Escape and Enter in the card while a menu or a dialog of the shown engine tab is open:
/// Escape closes the menu, or answers the dialog as a native box does (OK for `alert`, Cancel
/// for `confirm`); Enter is OK.
pub(crate) fn on_key<S: BrowserHost>(s: &mut S, tab: u64, ev: &KeyEvent, tx: &mut Tx) -> bool {
    let (escape, enter) = (ev.key == Key::Escape, ev.key == Key::Enter);
    if !escape && !enter {
        return false;
    }
    if s.web().context_menu(tab).is_some_and(|m| !menu_items(m).is_empty()) {
        if escape {
            s.web_mut().answer_menu(tab, None);
            tx.focus(PAGE_KEY, false);
            tx.instant();
            return true;
        }
        return false;
    }
    let Some((d, _)) = s.web().dialog(tab) else { return false };
    // A key that the user still holds from the page is no answer.
    if tx.key_repeat() {
        return true;
    }
    let (id, accept) = (d.id, enter || d.kind == DialogKind::Alert);
    s.web_mut().answer_dialog(tab, id, accept);
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::Fake;
    use marionette_ui::ShellHost;

    fn prompt_view(_: &Fake, _: &mut rune::Cx<Fake>) -> El {
        let cancel = button::<Fake>("cancel", "Cancel", false, true, |s| s.act(Action::Notice("cancel".into())));
        let buttons = row().key("buttons").w_full().justify_end().gap(rem(0.5)).child(cancel);
        let body = el()
            .key("browser-body")
            .size(200.0, 160.0)
            .on_key(|s: &mut Fake, _: &KeyEvent, _: &mut Tx| {
                s.act(Action::Notice("ok".into()));
                true
            })
            .child(card::<Fake>("card", "https://a.example", "word ".repeat(300), buttons));
        el().key("root").w_full().h_full().child(body)
    }

    #[test]
    fn return_presses_the_focused_button_of_a_card_that_fits_a_small_page() {
        let mut rt = rune::Runtime::new(Fake::default(), prompt_view, (400.0, 300.0), rune::Env::new(true, 1.0));
        rt.frame(0.1);
        rt.update(|_, tx| tx.focus("cancel", true));
        rt.frame(0.2);
        rt.key(KeyEvent { key: Key::Enter, mods: rune::Mods::default() });
        for i in 0..30 {
            rt.frame(0.3 + f64::from(i) / 60.0);
        }
        assert!(matches!(rt.state.acts.as_slice(), [Action::Notice(n)] if n == "cancel"), "{:?}", rt.state.acts);
        let rect = |key: &str| rt.elements().into_iter().find(|e| e.key.as_deref() == Some(key)).expect("element").rect;
        for key in ["card", "cancel"] {
            let [x, y, w, h] = rect(key);
            assert!(w > 0.0 && h > 0.0 && x + w <= 200.0 && y + h <= 160.0, "{key}: {:?}", [x, y, w, h]);
        }
    }

    fn menu(json: serde_json::Value) -> PageContextMenu {
        serde_json::from_value(json).expect("menu")
    }

    #[test]
    fn an_editable_field_gets_the_edit_rows() {
        let m = menu(serde_json::json!({"id": 1, "x": 0, "y": 0, "is_editable": true, "link_url": "https://a.example/"}));
        assert_eq!(menu_items(&m), vec![Item::Cut, Item::Copy, Item::Paste, Item::Separator, Item::SelectAll]);
    }

    #[test]
    fn a_misspelled_word_gets_five_suggestions_and_the_dictionary() {
        let m = menu(serde_json::json!({
            "id": 1, "x": 0, "y": 0, "is_editable": true, "misspelled_word": " teh ",
            "suggestions": ["the", "", "tea", "ten", "tech", "eh", "meh"],
        }));
        let items = menu_items(&m);
        // `slice(0, 5)` comes before the empty entry is skipped.
        assert_eq!(&items[..5], &[Item::Suggest("the".into()), Item::Suggest("tea".into()), Item::Suggest("ten".into()), Item::Suggest("tech".into()), Item::AddWord("teh".into())]);
        assert_eq!(items[5], Item::Separator);
        let long = menu(serde_json::json!({"id": 1, "x": 0, "y": 0, "is_editable": true, "misspelled_word": "x".repeat(129), "suggestions": ["y"]}));
        assert_eq!(menu_items(&long)[0], Item::Cut);
    }

    #[test]
    fn only_an_allowed_link_gets_the_link_rows() {
        let link = menu(serde_json::json!({"id": 1, "x": 0, "y": 0, "link_url": "mailto:dev@example.com"}));
        assert_eq!(menu_items(&link).len(), 3);
        for url in ["javascript:alert(1)", "file:///Users/dev/work/a.txt", ""] {
            assert!(menu_items(&menu(serde_json::json!({"id": 1, "x": 0, "y": 0, "link_url": url}))).is_empty(), "{url}");
        }
        assert!(menu_items(&menu(serde_json::json!({"id": 1, "x": 0, "y": 0}))).is_empty());
    }

    #[test]
    fn a_permission_prompt_names_each_request() {
        assert_eq!(permission_text(&[PermissionKind::Location]), "This page wants to know your location.");
        assert_eq!(permission_text(&[PermissionKind::Camera, PermissionKind::Microphone]), "This page wants to use your camera and use your microphone.");
    }

    #[test]
    fn the_menu_moves_in_to_fit_the_page() {
        assert_eq!(place_menu((10.0, 20.0), (200.0, 100.0), (500.0, 400.0)), (10.0, 20.0));
        assert_eq!(place_menu((450.0, 350.0), (200.0, 100.0), (500.0, 400.0)), (300.0, 300.0));
        // A page smaller than the menu puts it at the corner.
        assert_eq!(place_menu((50.0, 50.0), (200.0, 100.0), (100.0, 80.0)), (0.0, 0.0));
        assert_eq!(place_menu((-5.0, -5.0), (10.0, 10.0), (100.0, 80.0)), (0.0, 0.0));
    }
}
