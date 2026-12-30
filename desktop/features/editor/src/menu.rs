//! The right-click menus of the editor: the tab menu of `EditorTabStrip.tsx` and the path menu
//! of the pane header (`FileEditorPane.tsx`). Both are `MenuRoot` + `MenuPanel` at
//! `pointAnchor(x, y)` with `sideOffset={0}`, on
//! `bg-panel border border-edge rounded shadow-lg text-ui-12 py-1 min-w-[160px]`.
//!
//! As the Base UI menu: a press outside it, a right press outside it and Escape close it, and
//! the pointer highlights an item (`data-[highlighted]:bg-panel2`).

use marionette_ui::tokens::{colors, rem};
use marionette_ui::Action;
use rune::{Align, Color, El, PointerPress, Shadow, Side, Tx, col, el, text};

use crate::{EditorHost, MenuAt, absolute, close_all, close_others, close_tab, fade, radius, repo_root, reveal, ui};

/// `min-w-[160px]`.
const MIN_W: f32 = 160.0;
/// Base UI keeps a popup 5 px inside the window (`collisionPadding`).
const COLLISION_PAD: f32 = 5.0;

/// Which menu.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Which {
    Tab,
    Path,
}

impl Which {
    fn at(self) -> &'static str {
        match self {
            Which::Tab => "editor-tab-menu-at",
            Which::Path => "editor-path-menu-at",
        }
    }
    fn label(self) -> &'static str {
        match self {
            Which::Tab => "Editor tab menu",
            Which::Path => "Path actions",
        }
    }
    fn get<S: EditorHost>(self, s: &S) -> Option<&MenuAt> {
        match self {
            Which::Tab => s.editor().tab_menu.as_ref(),
            Which::Path => s.editor().path_menu.as_ref(),
        }
    }
    fn set<S: EditorHost>(self, s: &mut S, m: Option<MenuAt>) {
        match self {
            Which::Tab => s.editor_mut().tab_menu = m,
            Which::Path => s.editor_mut().path_menu = m,
        }
    }
    fn items(self) -> &'static [Item] {
        match self {
            Which::Tab => &[Item::Reveal, Item::CopyPath, Item::CopyRelative, Item::Sep, Item::Close, Item::CloseOthers, Item::CloseAll],
            Which::Path => &[Item::Reveal],
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Item {
    Reveal,
    CopyPath,
    CopyRelative,
    Sep,
    Close,
    CloseOthers,
    CloseAll,
}

impl Item {
    fn label(self) -> &'static str {
        match self {
            Item::Reveal => reveal_label(),
            Item::CopyPath => "Copy Path",
            Item::CopyRelative => "Copy Relative Path",
            Item::Sep => "",
            Item::Close => "Close",
            Item::CloseOthers => "Close others",
            Item::CloseAll => "Close all",
        }
    }
}

/// `revealInFolderLabel()`.
fn reveal_label() -> &'static str {
    if cfg!(target_os = "macos") {
        "Open in Finder"
    } else if cfg!(target_os = "windows") {
        "Open in File Explorer"
    } else {
        "Reveal in file manager"
    }
}

/// Opens a menu at the pointer for `path`.
pub fn open<S: EditorHost>(s: &mut S, which: Which, p: PointerPress, path: &str) {
    which.set(s, Some(MenuAt { x: p.x, y: p.y, path: path.to_owned(), hi: None }));
}

fn close<S: EditorHost>(s: &mut S, which: Which) {
    which.set(s, None);
}

/// Runs an item, as its `onClick` does. The menu closes first.
fn run<S: EditorHost>(s: &mut S, tx: &mut Tx, which: Which, item: Item) {
    let Some(m) = which.get(s).cloned() else { return };
    close(s, which);
    match item {
        Item::Reveal => reveal(s, &m.path),
        Item::CopyPath => {
            tx.copy(absolute(&repo_root(s), &m.path));
            s.act(Action::Notice("Path copied".into()));
        }
        Item::CopyRelative => {
            tx.copy(m.path.replace('\\', "/"));
            s.act(Action::Notice("Relative path copied".into()));
        }
        Item::Close => close_tab(s, &m.path),
        Item::CloseOthers => close_others(s, &m.path),
        Item::CloseAll => close_all(s),
        Item::Sep => {}
    }
}

fn hover<S: EditorHost>(s: &mut S, which: Which, idx: usize, inside: bool) {
    let Some(mut m) = which.get(s).cloned() else { return };
    let next = if inside { Some(idx) } else if m.hi == Some(idx) { None } else { m.hi };
    if next != m.hi {
        m.hi = next;
        which.set(s, Some(m));
    }
}

/// The scrim (a press outside the menu closes it) and the menu, for the window layer.
/// `root` is the key of the element that the scrim covers.
pub fn view<S: EditorHost>(which: Which, m: &MenuAt, root: &'static str) -> (El, El) {
    let c = colors();
    let scrim = el()
        .key(format!("{}-scrim", which.at()))
        .anchored_backdrop(root)
        .w_full()
        .h_full()
        .a11y_hidden()
        .on_background_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            close(s, which);
        })
        .on_secondary_press(move |s: &mut S, _p: PointerPress, tx: &mut Tx| {
            tx.instant();
            close(s, which);
        })
        .child(el().key(which.at()).absolute(m.x, m.y).size(0.0, 0.0));

    let mut panel = col()
        .key(format!("{}-panel", which.at()))
        .role("menu")
        .label(which.label())
        .focusable(true)
        .no_focus_ring()
        .autofocus()
        .items_stretch()
        .min_w(MIN_W)
        .anchored(which.at(), Side::Bottom, Align::Start, 0.0)
        .anchored_margin(COLLISION_PAD)
        .anchored_round()
        // Rune draws the border over the padding, so the padding takes the border width too.
        .padding(1.0)
        .py(rem(0.25) + 1.0)
        .radius(radius())
        .fill(c.panel)
        .border(1.0, c.edge)
        // Tailwind `shadow-lg`: `0 10px 15px -3px`, `0 4px 6px -4px` at 10% black.
        .box_shadow(Shadow { y: 10.0, blur: 15.0, spread: -3.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .box_shadow(Shadow { y: 4.0, blur: 6.0, spread: -4.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .on_press(|_: &mut S| {})
        .escape_band(rune::EscapeBand::POPOVER)
        .on_escape(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            close(s, which);
        });
    for (i, item) in which.items().iter().copied().enumerate() {
        if item == Item::Sep {
            // `Menu.Separator`: `border-t border-edge my-1`.
            panel = panel.child(el().key(format!("sep-{i}")).role("separator").h(1.0).my(rem(0.25)).fill(c.edge));
            continue;
        }
        // `w-full text-left px-3 py-1.5 hover:bg-panel2 data-[highlighted]:bg-panel2 text-txt`.
        let mut e = el()
            .key(format!("item-{i}"))
            .role("menuitem")
            .label(item.label())
            .px(rem(0.75))
            .py(rem(0.375))
            .hover_fill(c.panel2)
            .hover_motion(fade(), fade())
            .on_hover_change(move |s: &mut S, inside: bool, _tx: &mut Tx| hover(s, which, i, inside))
            .on_press(move |s: &mut S, tx: &mut Tx| run(s, tx, which, item))
            .child(text(item.label()).key("label").font(ui(12.0, 400.0).lh(18.0)).color(c.txt).single_line());
        if m.hi == Some(i) {
            e = e.fill(c.panel2);
        }
        panel = panel.child(e);
    }
    (scrim, panel)
}
