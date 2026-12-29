//! The tab strip (`components/conversation/EditorTabStrip.tsx`): the Chat tab, one tab for each
//! open file with its dirty dot and close button, and the right-click tab menu.
//!
//! React gives the name and the close button a `title`. Electron shows that as a native tooltip,
//! not in the page. A Rune `help` draws in the window and covers the pane header, so the strip
//! keeps the text as the accessible label only, as the Files card does.

use marionette_ui::tokens::{colors, rem};
use rune::{El, Icon, PointerPress, Tx, el, icon, row, text};

use crate::menu::{self, Which};
use crate::{EditorHost, activate, close_tab, fade, file_name, ui};

/// Lucide `X`.
pub static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};

/// `max-w-[150px]` of the name button.
const NAME_MAX_W: f32 = 150.0;
/// `border-b-2`.
const UNDERLINE: f32 = 2.0;

/// The strip, or none when no file is open (`openTabs.length === 0`).
pub fn view<S: EditorHost>(s: &S) -> Option<El> {
    let e = s.editor();
    if e.tabs.is_empty() {
        return None;
    }
    let c = colors();
    // `h-9` holds the 1 px bottom border, so a tab is `h-full` of the rest.
    let h = rem(2.25);
    let mut tabs = row().key("editor-tabs-row").shrink_by(0.0).h(h - 1.0).items_center().gap(rem(0.25)).child(chat_tab::<S>(e.active.is_none()));
    for t in &e.tabs {
        tabs = tabs.child(file_tab::<S>(&t.path, t.dirty, e.active.as_deref() == Some(t.path.as_str())));
    }
    Some(
        el().key("editor-tabs")
            .w_full()
            .h(h)
            .shrink_by(0.0)
            .px(rem(1.0))
            .fill(c.panel)
            .border_sides([0.0, 0.0, 1.0, 0.0], c.edge)
            .scroll_x()
            .child(tabs),
    )
}

/// The look of a tab: `border-accent text-accent bg-bg/50` when active, else
/// `border-transparent text-muted hover:text-txt`.
fn tab_frame(key: String, active: bool) -> El {
    let c = colors();
    let mut e = el().key(key).h_full().shrink_by(0.0).center_y().hover_group_pointer();
    if active {
        e = e.fill(c.bg.alpha(0.5)).child(el().key("underline").pin(Some(0.0), None, Some(0.0), Some(0.0)).h(UNDERLINE).fill(c.accent));
    }
    e
}

fn tab_text(label: &str, active: bool) -> El {
    let c = colors();
    let t = text(label.to_owned()).key("label").font(ui(12.0, 500.0).lh(18.0)).single_line().nowrap().truncate();
    if active { t.color(c.accent) } else { t.color(c.muted).group_color(c.txt).hover_motion(fade(), fade()) }
}

fn chat_tab<S: EditorHost>(active: bool) -> El {
    tab_frame("editor-tab-chat".into(), active)
        .role("tab")
        .label("Chat")
        .px(rem(0.75))
        .on_press(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            let now = s.editor().now;
            activate(s, None, now);
        })
        .child(tab_text("Chat", active))
}

fn file_tab<S: EditorHost>(path: &str, dirty: bool, active: bool) -> El {
    let c = colors();
    let name = file_name(path).to_owned();
    let (p_sel, p_close, p_menu) = (path.to_owned(), path.to_owned(), path.to_owned());
    let mut button = row()
        .key("name")
        .h_full()
        .items_center()
        .gap(rem(0.375))
        .max_w(NAME_MAX_W)
        .min_w(0.0)
        .label(path.to_owned())
        .on_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            let now = s.editor().now;
            activate(s, Some(p_sel.clone()), now);
        });
    if dirty {
        // `w-1.5 h-1.5 rounded-full bg-warn`.
        let d = rem(0.375);
        button = button.child(el().key("dirty").size(d, d).radius(d / 2.0).fill(c.warn).shrink_by(0.0));
    }
    button = button.child(tab_text(&name, active).shrink().min_w(0.0));
    // `ml-2 p-0.5 rounded hover:bg-panel2 text-muted hover:text-txt opacity-60
    // group-hover:opacity-100`, the X at 10 px.
    let close = el()
        .key("close")
        .role("button")
        .label(format!("Close {name}"))
        .ml(rem(0.5))
        .padding(rem(0.125))
        .radius(rem(0.25))
        .hover_group_pointer()
        .hover_fill(c.panel2)
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            close_tab(s, &p_close);
        })
        .child(icon(&X, 10.0).key("x").color(c.muted).group_color(c.txt));
    let close = el().key("close-fade").group_opacity(0.6, 1.0).child(close);
    tab_frame(format!("editor-tab:{path}"), active)
        .role("tab")
        .label(name.clone())
        .px(rem(0.5))
        .on_secondary_press(move |s: &mut S, p: PointerPress, tx: &mut Tx| {
            tx.instant();
            menu::open(s, Which::Tab, p, &p_menu);
        })
        .child(row().key("inner").h_full().items_center().child(button).child(close))
}
