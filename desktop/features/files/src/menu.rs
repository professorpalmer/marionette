//! The file menu: `MenuRoot` + `MenuPanel` at `pointAnchor(x, y)` with `sideOffset={0}`, on
//! `bg-panel border border-edge rounded shadow-lg text-ui-12 py-1 min-w-[160px]`.
//!
//! As the Base UI menu: a press outside it, a right press outside it, Escape and Tab close it.
//! The pointer or the arrow keys highlight an item (`data-[highlighted]`), Home and End go to
//! the ends, a typed letter goes to the next item that starts with the typed text, and Enter or
//! Space runs the highlighted item. A key highlight also gets the inset focus outline of
//! `index.css` (`:focus-visible`, 2 px accent).

use crate::tree;
use crate::{DELETE, MENU, PANEL, REVEAL, fade, post_op, radius, ui};
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Align, Color, El, Key, KeyEvent, PointerPress, Shadow, Side, Tx, col, el, row, text};
use serde_json::{Value, json};

/// The node of a menu (`contextMenu.node`). None is the empty space: the workspace root.
#[derive(Clone, Debug)]
pub struct Target {
    pub path: String,
    pub name: String,
    pub dir: bool,
}

impl Target {
    fn json(&self) -> Value {
        json!({ "path": self.path, "name": self.name, "dir": self.dir })
    }
    pub fn from(v: &Value) -> Option<Self> {
        Some(Self {
            path: v.get("path")?.as_str()?.to_owned(),
            name: v.get("name").and_then(Value::as_str).unwrap_or("").to_owned(),
            dir: v.get("dir").and_then(Value::as_bool).unwrap_or(false),
        })
    }
}

/// `min-w-[160px]`.
const MIN_W: f32 = 160.0;
/// Base UI keeps a popup 5 px inside the window (`collisionPadding`).
const COLLISION_PAD: f32 = 5.0;
/// The point anchor of the menu.
const AT: &str = "files-menu-at";
/// The `:focus-visible` outline of `index.css`: 2 px, inset.
const OUTLINE: f32 = 2.0;
/// The underline of a 12 px line on an 18 px line box sits this far above the box bottom.
const UNDERLINE_BOTTOM: f32 = 3.0;

/// The items of the menu, in their order.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Cmd {
    Open,
    Reveal,
    CopyPath,
    CopyRelative,
    NewFile,
    NewFolder,
    Rename,
    /// `Delete…`: asks the question.
    Delete,
    /// The Yes and No of the question.
    Yes,
    No,
}

impl Cmd {
    fn label(self) -> &'static str {
        match self {
            Cmd::Open => "Open",
            Cmd::Reveal => reveal_label(),
            Cmd::CopyPath => "Copy Path",
            Cmd::CopyRelative => "Copy Relative Path",
            Cmd::NewFile => "New File\u{2026}",
            Cmd::NewFolder => "New Folder\u{2026}",
            Cmd::Rename => "Rename\u{2026}",
            Cmd::Delete => "Delete\u{2026}",
            Cmd::Yes => "Yes",
            Cmd::No => "No",
        }
    }
    fn key(self) -> &'static str {
        match self {
            Cmd::Open => "files-menu-open",
            Cmd::Reveal => "files-menu-reveal",
            Cmd::CopyPath => "files-menu-copy",
            Cmd::CopyRelative => "files-menu-copy-rel",
            Cmd::NewFile => "files-menu-new-file",
            Cmd::NewFolder => "files-menu-new-folder",
            Cmd::Rename => "files-menu-rename",
            Cmd::Delete => "files-menu-delete",
            Cmd::Yes => "files-delete-yes",
            Cmd::No => "files-delete-no",
        }
    }
}

/// The open menu, as `shell.local[MENU]` holds it.
struct State {
    x: f32,
    y: f32,
    node: Option<Target>,
    confirm: bool,
    /// The highlighted item, an index in [`items`].
    hi: Option<usize>,
    /// The highlight came from a key: it shows the focus outline.
    kbd: bool,
    /// The typeahead text.
    typed: String,
}

impl State {
    fn read(m: &Value) -> Self {
        Self {
            x: m.get("x").and_then(Value::as_f64).unwrap_or(0.0) as f32,
            y: m.get("y").and_then(Value::as_f64).unwrap_or(0.0) as f32,
            node: m.get("node").and_then(Target::from),
            confirm: m.get("confirm").and_then(Value::as_bool).unwrap_or(false),
            hi: m.get("hi").and_then(Value::as_u64).map(|i| i as usize),
            kbd: m.get("kbd").and_then(Value::as_bool).unwrap_or(false),
            typed: m.get("typed").and_then(Value::as_str).unwrap_or("").to_owned(),
        }
    }
    fn of<S: ShellHost>(s: &S) -> Option<Self> {
        s.shell().local(MENU).filter(|m| m.is_object()).map(Self::read)
    }
    fn save<S: ShellHost>(&self, s: &mut S) {
        let node = self.node.as_ref().map_or(Value::Null, Target::json);
        let v = json!({ "x": self.x, "y": self.y, "node": node, "confirm": self.confirm, "hi": self.hi, "kbd": self.kbd, "typed": self.typed });
        s.act(Action::Local(MENU.into(), v));
    }
    /// The items that the menu shows, in order.
    fn items(&self) -> Vec<Cmd> {
        let mut out = Vec::new();
        if let Some(n) = &self.node {
            if !n.dir {
                out.push(Cmd::Open);
            }
            out.extend([Cmd::Reveal, Cmd::CopyPath, Cmd::CopyRelative]);
        }
        out.extend([Cmd::NewFile, Cmd::NewFolder]);
        if self.node.is_some() {
            out.push(Cmd::Rename);
            if self.confirm {
                out.extend([Cmd::Yes, Cmd::No]);
            } else {
                out.push(Cmd::Delete);
            }
        }
        out
    }
}

/// `openContextMenu`: the menu at the pointer, with no delete question.
pub fn open<S: ShellHost>(s: &mut S, p: PointerPress, node: Option<Target>) {
    State { x: p.x, y: p.y, node, confirm: false, hi: None, kbd: false, typed: String::new() }.save(s);
}

/// `closeMenu`.
fn close<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(MENU.into(), Value::Null));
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

/// Runs an item, as its `onClick` does.
fn run<S: ShellHost>(s: &mut S, tx: &mut Tx, cmd: Cmd) {
    let Some(mut st) = State::of(s) else { return };
    let node = st.node.clone();
    match cmd {
        Cmd::Delete => {
            // `closeOnClick={false}`: the item turns into the question, and the highlight goes to
            // Yes, the item that takes its place. A click or a key on Delete highlights it first,
            // so the highlight is always there.
            st.confirm = true;
            st.hi = st.items().iter().position(|c| *c == Cmd::Yes);
            return st.save(s);
        }
        Cmd::No => {
            st.confirm = false;
            st.hi = st.items().iter().position(|c| *c == Cmd::Delete);
            return st.save(s);
        }
        _ => {}
    }
    close(s);
    let path = node.as_ref().map(|n| n.path.clone()).unwrap_or_default();
    match cmd {
        Cmd::Open => crate::select_file(s, &path),
        Cmd::Reveal => reveal(s, &path),
        Cmd::CopyPath => {
            let root = crate::repo_root(s).unwrap_or_default();
            tx.copy(tree::absolute(&root, &path));
            s.act(Action::Notice("Path copied".into()));
        }
        Cmd::CopyRelative => {
            tx.copy(path.replace('\\', "/"));
            s.act(Action::Notice("Relative path copied".into()));
        }
        Cmd::NewFile => crate::prompt::open(s, "new-file", node.as_ref()),
        Cmd::NewFolder => crate::prompt::open(s, "new-folder", node.as_ref()),
        Cmd::Rename => crate::prompt::open(s, "rename", node.as_ref()),
        Cmd::Yes => delete(s, &path),
        Cmd::Delete | Cmd::No => {}
    }
}

/// The keys of the open menu. True when the key is taken.
fn key<S: ShellHost>(s: &mut S, k: &KeyEvent, tx: &mut Tx) -> bool {
    let Some(mut st) = State::of(s) else { return false };
    let items = st.items();
    let n = items.len();
    if k.mods.cmd || k.mods.ctrl || k.mods.alt {
        return false;
    }
    let next = match &k.key {
        Key::Down => Some(st.hi.map_or(0, |i| (i + 1).min(n - 1))),
        Key::Up => Some(st.hi.map_or(n - 1, |i| i.saturating_sub(1))),
        Key::Home => Some(0),
        Key::End => Some(n - 1),
        Key::Tab => {
            close(s);
            return true;
        }
        Key::Enter => {
            if let Some(i) = st.hi {
                run(s, tx, items[i]);
            }
            return true;
        }
        Key::Text(t) if t == " " && st.typed.is_empty() => {
            if let Some(i) = st.hi {
                run(s, tx, items[i]);
            }
            return true;
        }
        Key::Text(t) => {
            // Floating UI `useTypeahead`: the typed text, else the new letter alone, picks the next
            // item whose label starts with it. No match clears the text.
            let typed = format!("{}{}", st.typed, t.to_lowercase());
            let find = |prefix: &str, from: usize| {
                (0..n).map(|d| (from + d) % n).find(|&i| items[i].label().to_lowercase().starts_with(prefix))
            };
            let from = st.hi.unwrap_or(0);
            let hit = find(&typed, from).map(|i| (i, typed.clone())).or_else(|| {
                let one = t.to_lowercase();
                find(&one, st.hi.map_or(0, |i| i + 1)).map(|i| (i, one))
            });
            match hit {
                Some((i, text)) => {
                    st.typed = text;
                    Some(i)
                }
                None => {
                    st.typed.clear();
                    st.hi
                }
            }
        }
        _ => return false,
    };
    st.hi = next;
    st.kbd = true;
    st.save(s);
    true
}

/// The pointer highlights the item under it, and clears the highlight when it leaves.
fn hover<S: ShellHost>(s: &mut S, idx: usize, cmd: Cmd, inside: bool) {
    let Some(mut st) = State::of(s) else { return };
    // Yes takes the place of Delete: the pointer that leaves the old item does not clear
    // the highlight of the new one.
    if st.items().get(idx) != Some(&cmd) {
        return;
    }
    if inside {
        if st.hi == Some(idx) && !st.kbd {
            return;
        }
        st.hi = Some(idx);
    } else if st.hi == Some(idx) {
        st.hi = None;
    } else {
        return;
    }
    st.kbd = false;
    st.typed.clear();
    st.save(s);
}

/// The scrim (a press outside the menu closes it) and the menu.
pub fn view<S: ShellHost>(_s: &S, m: &Value) -> (El, El) {
    let c = colors();
    let st = State::read(m);
    let items = st.items();

    let scrim = el()
        .key("files-menu-scrim")
        .anchored_backdrop(PANEL)
        .w_full()
        .h_full()
        .a11y_hidden()
        // Base UI blocks the hover of the page while a menu is open.
        .on_background_press(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close(s);
        })
        .on_secondary_press(|s: &mut S, _p: PointerPress, tx: &mut Tx| {
            tx.instant();
            close(s);
        })
        .child(el().key(AT).absolute(st.x, st.y).size(0.0, 0.0));

    let mut panel = col()
        .key("files-menu")
        .role("menu")
        .label("File actions")
        .focusable(true)
        .no_focus_ring()
        .autofocus()
        .items_stretch()
        .min_w(MIN_W)
        .anchored(AT, Side::Bottom, Align::Start, 0.0)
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
        .on_key(|s: &mut S, k: &KeyEvent, tx: &mut Tx| key(s, k, tx))
        .escape_band(rune::EscapeBand::POPOVER)
        .on_escape(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close(s);
        });
    let lit = |i: usize| st.hi == Some(i);
    for (i, cmd) in items.iter().copied().enumerate() {
        match cmd {
            Cmd::NewFile if i > 0 => panel = panel.child(separator("files-menu-sep-1")),
            Cmd::Rename => panel = panel.child(separator("files-menu-sep-2")),
            _ => {}
        }
        match cmd {
            Cmd::Yes => {
                let no = items.iter().position(|c| *c == Cmd::No).unwrap_or(i + 1);
                panel = panel.child(question::<S>(i, no, lit(i), lit(no), st.kbd));
            }
            Cmd::No => {}
            Cmd::Delete => panel = panel.child(item::<S>(i, cmd, c.risk, 500.0, lit(i), st.kbd)),
            _ => panel = panel.child(item::<S>(i, cmd, c.txt, 400.0, lit(i), st.kbd)),
        }
    }
    (scrim, panel)
}

/// `menuItemClass`: `w-full text-left px-3 py-1.5 hover:bg-panel2 data-[highlighted]:bg-panel2
/// text-txt transition-colors`.
fn item<S: ShellHost>(idx: usize, cmd: Cmd, color: Color, weight: f32, lit: bool, kbd: bool) -> El {
    let c = colors();
    let mut e = el()
        .key(cmd.key())
        .role("menuitem")
        .label(cmd.label())
        .px(rem(0.75))
        .py(rem(0.375))
        .hover_fill(c.panel2)
        .hover_motion(fade(), fade())
        .on_hover_change(move |s: &mut S, inside: bool, _tx: &mut Tx| hover(s, idx, cmd, inside))
        .on_press(move |s: &mut S, tx: &mut Tx| run(s, tx, cmd))
        .child(text(cmd.label()).key("label").font(ui(12.0, weight).lh(18.0)).color(color).single_line());
    if lit {
        e = e.fill(c.panel2);
        if kbd {
            e = e.border(OUTLINE, c.accent);
        }
    }
    e
}

/// `Menu.Separator`: `border-t border-edge my-1`.
fn separator(key: &'static str) -> El {
    el().key(key).role("separator").h(1.0).my(rem(0.25)).fill(colors().edge)
}

/// The delete question: `px-3 py-1.5 flex items-center justify-between gap-2 bg-panel2/50`,
/// `Delete?` and the Yes and No links.
fn question<S: ShellHost>(yes: usize, no: usize, yes_lit: bool, no_lit: bool, kbd: bool) -> El {
    let c = colors();
    row()
        .key("files-delete-confirm")
        .px(rem(0.75))
        .py(rem(0.375))
        .items_center()
        .justify_between()
        .gap(rem(0.5))
        .fill(c.panel2.alpha(0.5))
        .child(text("Delete?").key("ask").font(ui(12.0, 500.0).lh(18.0)).color(c.muted).single_line())
        .child(
            row()
                .key("links")
                .gap(rem(0.5))
                .child(link::<S>(yes, Cmd::Yes, c.risk, 700.0, yes_lit, kbd))
                .child(link::<S>(no, Cmd::No, c.muted, 400.0, no_lit, kbd)),
        )
}

/// A link of the question: `hover:underline data-[highlighted]:underline`.
fn link<S: ShellHost>(idx: usize, cmd: Cmd, color: Color, weight: f32, lit: bool, kbd: bool) -> El {
    let line = el().key("underline").pin(Some(0.0), None, Some(0.0), Some(UNDERLINE_BOTTOM)).h(1.0).fill(color);
    let mut e = el()
        .key(cmd.key())
        .role("menuitem")
        .label(cmd.label())
        .hover_group_pointer()
        .on_hover_change(move |s: &mut S, inside: bool, _tx: &mut Tx| hover(s, idx, cmd, inside))
        .on_press(move |s: &mut S, tx: &mut Tx| run(s, tx, cmd))
        .child(text(cmd.label()).key("label").font(ui(12.0, weight).lh(18.0)).color(color).single_line())
        .child(if lit { line } else { line.group_opacity(0.0, 1.0) });
    if lit && kbd {
        e = e.border(OUTLINE, colors().accent);
    }
    e
}

/// `handleReveal` through the HTTP path of `revealWorkspacePath`: `POST /api/file/reveal`
/// with the workspace-relative path.
fn reveal<S: ShellHost>(s: &mut S, path: &str) {
    if crate::repo_root(s).unwrap_or_default().is_empty() {
        s.act(Action::Notice("No open workspace".into()));
        return;
    }
    let rel = path.replace('\\', "/");
    let rel = if rel.is_empty() { ".".to_owned() } else { rel };
    let mut op = serde_json::Map::new();
    op.insert("kind".into(), json!("reveal"));
    post_op(s, REVEAL, json!({ "path": rel }), op);
}

/// `handleDeleteConfirmed`: `POST /api/file/delete`.
fn delete<S: ShellHost>(s: &mut S, path: &str) {
    let mut op = serde_json::Map::new();
    op.insert("kind".into(), json!("delete"));
    op.insert("path".into(), json!(path));
    post_op(s, DELETE, json!({ "path": path }), op);
}
