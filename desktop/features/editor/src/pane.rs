//! The file pane (`components/FileEditorPane.tsx`): the header bar, the error notice, the
//! disk-conflict banner, the full-pane loading and error views, and the body.

use marionette_ui::tokens::{colors, rem};
use rune::{Align, Color, El, Icon, PointerPress, Tx, col, el, icon, row, text};

use crate::menu::{self, Which};
use crate::strip::X;
use crate::{Doc, EditorHost, Save, close_tab, code, fade, file_name, inline, load, mono, radius, reload_from_disk, revert, save, spin, ui, views};

macro_rules! lucide {
    ($id:ident, $name:literal, $body:literal) => {
        pub static $id: Icon = Icon {
            name: $name,
            view: 24.0,
            body: concat!(r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#, $body, "</g>"),
        };
    };
}

lucide!(LOADER, "lucide-loader-circle", r#"<path d="M21 12a9 9 0 1 1-6.219-8.56"/>"#);
lucide!(
    SAVE,
    "lucide-save",
    r#"<path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"/><path d="M7 3v4a1 1 0 0 0 1 1h7"/>"#
);
lucide!(ROTATE_CCW, "lucide-rotate-ccw", r#"<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>"#);

/// The underline of an 11 px line on a 16.5 px line box sits this far above the box bottom.
const UNDERLINE_BOTTOM: f32 = 2.75;

/// The pane of the active file `path`. It fills the space below the tab strip.
pub fn view<S: EditorHost>(s: &S, path: &str) -> El {
    let fallback = Doc { path: path.to_owned(), loading: true, ..Doc::default() };
    let doc = s.editor().doc(path).unwrap_or(&fallback);
    let now = s.editor().now;
    // `docPath === null && loading`: a centered spinner after 150 ms.
    if !doc.loaded && (doc.loading || doc.error.is_none()) {
        return loading_view(doc.slow(now));
    }
    // `docPath === null && notice`: the error, Try again and Close editor.
    if !doc.loaded {
        return error_view::<S>(path, doc.error.as_deref().unwrap_or(""));
    }
    let c = colors();
    let view = views::body(s, doc);
    let code_shows = view.is_none() && doc.kind.text();
    let mut pane = col().key("editor-pane").grow(1.0).w_full().h_full().min_w(0.0).min_h(0.0).fill(c.bg).clip_x().clip_y().child(header(s, doc, now, code_shows));
    if let Some(err) = &doc.error {
        pane = pane.child(notice::<S>(path, err));
    }
    if doc.conflict {
        pane = pane.child(conflict::<S>(path));
    }
    for b in inline::banners(s, path) {
        pane = pane.child(b);
    }
    let body = match view {
        Some(b) => b,
        None if code_shows => code::view(s, doc),
        None => binary_name(doc),
    };
    let mut area = el().key("editor-area").grow(1.0).w_full().min_w(0.0).min_h(0.0).clip_x().clip_y().child(body);
    if let Some(o) = inline::overlay(s, path) {
        area = area.child(o);
    }
    pane.child(area)
}

/// `flex-1 flex flex-col items-center justify-center bg-bg`, and while the read is slow
/// `Loader2 animate-spin text-accent mb-2` (24) over `Reading file...` (`text-ui-12 text-muted`).
fn loading_view(slow: bool) -> El {
    let c = colors();
    let mut v = col().key("editor-loading").grow(1.0).w_full().h_full().center().fill(c.bg);
    if slow {
        v = v
            .child(icon(&LOADER, 24.0).key("spinner").color(c.accent).looping(spin()).mb(rem(0.5)))
            .child(text("Reading file...").key("reading").font(ui(12.0, 400.0)).color(c.muted).single_line());
    }
    v
}

/// The full-pane error: `text-risk font-semibold text-ui-13 mb-2`, then Try again and
/// Close editor (`text-ui-11 text-muted hover:text-txt underline`, `gap-4`).
fn error_view<S: EditorHost>(path: &str, message: &str) -> El {
    let c = colors();
    let (p_again, p_close) = (path.to_owned(), path.to_owned());
    col()
        .key("editor-error")
        .grow(1.0)
        .w_full()
        .h_full()
        .center()
        .px(rem(1.5))
        .fill(c.bg)
        .child(text(message.to_owned()).key("message").font(ui(13.0, 600.0)).color(c.risk).wrap().align(Align::Center).mb(rem(0.5)))
        .child(
            row()
                .key("actions")
                .items_center()
                .gap(rem(1.0))
                .child(link::<S>("Try again", move |s: &mut S| {
                    let now = s.editor().now;
                    load(s, &p_again, false, now);
                }))
                .child(link::<S>("Close editor", move |s: &mut S| close_tab(s, &p_close))),
        )
}

/// An underlined text button: `text-ui-11 text-muted hover:text-txt underline`.
fn link<S: EditorHost>(label: &'static str, f: impl Fn(&mut S) + 'static) -> El {
    let c = colors();
    el().key(format!("link-{label}"))
        .role("button")
        .label(label)
        .hover_group_pointer()
        .on_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            f(s);
        })
        .child(text(label).key("label").font(ui(11.0, 400.0)).color(c.muted).group_color(c.txt).hover_motion(fade(), fade()).single_line())
        .child(el().key("underline").pin(Some(0.0), None, Some(0.0), Some(UNDERLINE_BOTTOM)).h(1.0).fill(c.muted).group_fill(c.txt))
}

/// The line over the code: the path, the place of the caret, and the actions of an edited file.
/// It has the ground of the code, so the two are one surface.
fn header<S: EditorHost>(s: &S, doc: &Doc, now: f64, code_shows: bool) -> El {
    let c = colors();
    let path = doc.path.clone();
    let p_menu = path.clone();
    let text_doc = doc.kind.text();
    // The folders are quiet, the name of the file is not. A right press opens the path menu.
    let name_at = path.rfind(['/', '\\']).map_or(0, |i| i + 1);
    let mut left = row()
        .key("left")
        .items_center()
        .gap(rem(0.5))
        .min_w(0.0)
        .shrink()
        .child(
            text(path.clone())
                .key("editor-path")
                .font(ui(12.0, 400.0))
                .color(c.muted)
                .color_spans_shared(std::rc::Rc::new([rune::ColorSpan::new(name_at as u32, path.len() as u32, c.txt)]))
                .single_line()
                .nowrap()
                .truncate()
                .shrink()
                .min_w(0.0)
                .help(path.clone())
                .on_secondary_press(move |s: &mut S, p: PointerPress, tx: &mut Tx| {
                    tx.instant();
                    menu::open(s, Which::Path, p, &p_menu);
                }),
        );
    if doc.slow(now) {
        left = left.child(icon(&LOADER, 12.0).key("editor-reading").color(c.accent).looping(spin()).shrink_by(0.0));
    }
    if doc.read_only || !text_doc {
        // `px-1.5 py-0.5 rounded bg-panel2 border border-edge text-ui-9 font-mono uppercase
        // text-muted tracking-wider`.
        left = left.child(
            el().key("editor-read-only")
                .px(rem(0.375) + 1.0)
                .py(rem(0.125) + 1.0)
                .radius(radius())
                .fill(c.panel2)
                .border(1.0, c.edge)
                .shrink_by(0.0)
                .child(text("READ-ONLY").key("label").font(mono(9.0, 400.0).tracking(9.0 * 0.05)).color(c.muted).single_line()),
        );
    }
    if !doc.read_only_reason.is_empty() {
        left = left.child(
            text(doc.read_only_reason.clone())
                .key("editor-read-only-reason")
                .font(ui(10.0, 400.0))
                .color(c.muted)
                .single_line()
                .nowrap()
                .truncate()
                .shrink()
                .min_w(0.0)
                .help(doc.read_only_reason.clone()),
        );
    }
    if doc.truncated {
        left = left.child(
            text("Exceeded 1 MB read cap; content may be incomplete.")
                .key("editor-truncated")
                .font(ui(10.0, 400.0))
                .color(c.muted)
                .single_line()
                .nowrap()
                .truncate()
                .shrink()
                .min_w(0.0)
                .help("This file exceeds the 1 MB read cap. Shown content may be incomplete."),
        );
    }

    let mut right = row().key("right").items_center().gap(rem(0.5)).shrink_by(0.0);
    if let Some(place) = code_shows.then(|| code::place(s, &path)).flatten() {
        right = right.child(text(place).key("editor-place").font(ui(11.0, 400.0)).color(c.faint).single_line().nowrap());
    }
    for b in views::header_buttons(s, doc) {
        right = right.child(b);
    }
    if text_doc {
        match doc.save {
            Save::Saving => {
                right = right.child(
                    row()
                        .key("editor-saving")
                        .items_center()
                        .gap(rem(0.25))
                        .child(icon(&LOADER, 12.0).key("spin").color(c.muted).looping(spin()))
                        .child(text("Saving...").key("label").font(ui(11.0, 400.0)).color(c.muted).single_line()),
                )
            }
            Save::Saved(_) => right = right.child(text("Saved").key("editor-saved").font(ui(11.0, 400.0)).color(c.good).single_line()),
            Save::Error => right = right.child(text("Save failed").key("editor-save-failed").font(ui(11.0, 400.0)).color(c.risk).single_line()),
            Save::Idle => {}
        }
        if doc.dirty && doc.save != Save::Saving {
            let (p_rev, p_save) = (path.clone(), path.clone());
            let revert_btn = button::<S>("editor-revert", "Revert", &ROTATE_CCW, rem(0.5), Look::Plain, "Discard unsaved changes", move |s: &mut S| revert(s, &p_rev));
            let save_btn = button::<S>("editor-save", "Save", &SAVE, rem(0.625), Look::Accent, "Save file (Cmd/Ctrl+S)", move |s: &mut S| save(s, &p_save));
            right = right.child(row().key("editor-actions").items_center().gap(rem(0.375)).child(revert_btn).child(save_btn));
        }
    } else {
        let p_close = path.clone();
        right = right.child(button::<S>("editor-close", "Close", &X, rem(0.5), Look::Plain, "Close editor", move |s: &mut S| close_tab(s, &p_close)));
    }

    row()
        .key("editor-header")
        .w_full()
        // The height does not change when the actions come.
        .h(rem(2.5))
        .items_center()
        .justify_between()
        .gap(rem(0.75))
        .pl(rem(1.0))
        // The floating tool bar of the window is over the right end.
        .pr(rem(4.25))
        .fill(c.bg)
        .shrink_by(0.0)
        .child(left)
        .child(right)
}

/// The looks of a header button.
#[derive(Clone, Copy, PartialEq)]
pub(crate) enum Look {
    /// `border-edge text-muted hover:text-txt hover:bg-panel2`.
    Plain,
    /// `bg-accent/15 border-accent/30 text-accent hover:bg-accent/25`.
    Accent,
    /// Disabled: `border-transparent text-faint cursor-not-allowed`.
    Off,
}

/// A header button: `flex items-center gap-1 px-2 py-1 rounded text-ui-11 border`, the icon at
/// 12 px. `px` is the side padding (`px-2` or `px-2.5`).
pub(crate) fn button<S: EditorHost>(key: &'static str, label: &'static str, ico: &'static Icon, px: f32, look: Look, help: &'static str, f: impl Fn(&mut S) + 'static) -> El {
    let c = colors();
    let (ink, hover_ink, border, fill, hover_fill): (Color, Color, Color, Option<Color>, Option<Color>) = match look {
        Look::Plain => (c.muted, c.txt, c.edge, None, Some(c.panel2)),
        Look::Accent => (c.accent, c.accent, c.accent.alpha(0.3), Some(c.accent.alpha(0.15)), Some(c.accent.alpha(0.25))),
        Look::Off => (c.faint, c.faint, Color::TRANSPARENT, None, None),
    };
    let mut b = row()
        .key(key)
        .role("button")
        .label(label)
        .help(help)
        .items_center()
        .gap(rem(0.25))
        .px(px + 1.0)
        .py(rem(0.25) + 1.0)
        .radius(radius())
        .border(1.0, border)
        .hover_group_pointer()
        .child(icon(ico, 12.0).key("icon").color(ink).group_color(hover_ink).hover_motion(fade(), fade()))
        .child(text(label).key("label").font(ui(11.0, 400.0)).color(ink).group_color(hover_ink).hover_motion(fade(), fade()).single_line());
    if let Some(f) = fill {
        b = b.fill(f);
    }
    if let Some(h) = hover_fill {
        b = b.hover_fill(h).hover_motion(fade(), fade());
    }
    if look != Look::Off {
        b = b.on_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            f(s);
        });
    } else {
        b = b.cursor(rune::Cursor::NotAllowed);
    }
    b
}

/// A small bordered button of a notice row: `px-2 py-1 rounded text-ui-11 border`.
fn small_button<S: EditorHost>(key: &'static str, label: &'static str, ink: Color, border: Color, hover_ink: Color, hover_fill: Color, f: impl Fn(&mut S) + 'static) -> El {
    el().key(key)
        .role("button")
        .label(label)
        .px(rem(0.5) + 1.0)
        .py(rem(0.25) + 1.0)
        .radius(radius())
        .border(1.0, border)
        .shrink_by(0.0)
        .hover_group_pointer()
        .hover_fill(hover_fill)
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            f(s);
        })
        .child(text(label).key("label").font(ui(11.0, 400.0)).color(ink).group_color(hover_ink).hover_motion(fade(), fade()).single_line())
}

/// A banner row: `flex items-center justify-between gap-3 px-4 py-2 border-b`.
fn banner(key: &'static str, line: Color, fill: Color) -> El {
    row()
        .key(key)
        .role("status")
        .w_full()
        .items_center()
        .justify_between()
        .gap(rem(0.75))
        .px(rem(1.0))
        .py(rem(0.5))
        .pb(rem(0.5) + 1.0)
        .fill(fill)
        .border_sides([0.0, 0.0, 1.0, 0.0], line)
        .shrink_by(0.0)
}

/// The error notice (`editor-notice`): `border-risk/40 bg-risk/10`, the text `text-ui-11
/// text-risk`, and Dismiss.
fn notice<S: EditorHost>(path: &str, message: &str) -> El {
    let c = colors();
    let p = path.to_owned();
    banner("editor-notice", c.risk.alpha(0.4), c.risk.alpha(0.1))
        .child(text(message.to_owned()).key("message").font(ui(11.0, 400.0)).color(c.risk).wrap().shrink().min_w(0.0))
        .child(small_button::<S>("editor-dismiss", "Dismiss", c.muted, c.edge, c.txt, c.panel2, move |s: &mut S| {
            if let Some(d) = s.editor_mut().docs.get_mut(&p) {
                d.error = None;
            }
        }))
}

/// The disk-conflict banner: `border-warn/40 bg-warn/10`, the text `text-ui-11 text-txt`,
/// Reload from disk (`border-warn/40 text-txt hover:bg-warn/20`) and Keep mine.
fn conflict<S: EditorHost>(path: &str) -> El {
    let c = colors();
    let (p_reload, p_keep) = (path.to_owned(), path.to_owned());
    banner("editor-conflict", c.warn.alpha(0.4), c.warn.alpha(0.1))
        .child(text("This file changed on disk while you have unsaved edits.").key("message").font(ui(11.0, 400.0)).color(c.txt).wrap().shrink().min_w(0.0))
        .child(
            row()
                .key("actions")
                .items_center()
                .gap(rem(0.375))
                .shrink_by(0.0)
                .child(small_button::<S>("editor-conflict-reload", "Reload from disk", c.txt, c.warn.alpha(0.4), c.txt, c.warn.alpha(0.2), move |s: &mut S| reload_from_disk(s, &p_reload)))
                .child(small_button::<S>("editor-conflict-keep", "Keep mine", c.muted, c.edge, c.txt, c.panel2, move |s: &mut S| {
                    if let Some(d) = s.editor_mut().docs.get_mut(&p_keep) {
                        d.conflict = false;
                    }
                })),
        )
}

/// A file that is not text, until the `views` hooks draw it: its name (the first line of the
/// binary panel, `text-ui-13 font-medium text-txt`).
fn binary_name(doc: &Doc) -> El {
    let c = colors();
    let name = doc.binary.as_ref().and_then(|b| b["name"].as_str()).map(str::to_owned).unwrap_or_else(|| file_name(&doc.path).to_owned());
    col().key("editor-binary-name").w_full().h_full().center().child(text(name).key("name").font(ui(13.0, 500.0)).color(c.txt).single_line())
}
