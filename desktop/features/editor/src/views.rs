//! The views of `FileEditorPane.tsx` other than the code editor: the Code/Preview toggle, the
//! Markdown preview, the image view, the binary panel and the Browser button.
//!
//! The HTML preview and the PDF view (iframes in React) are in `web.rs` (feature `web`). Each
//! function here asks `web.rs` first. With the feature off, or when `web.rs` gives none, an HTML
//! file opens in the code view with no toggle, and a PDF shows the binary panel.

use std::collections::{HashMap, HashSet};

use marionette_client::encode;
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, BoardOp};
use rune::{El, Icon, Tx, icon, row, text};

use crate::pane::{Look, button};
use crate::{Doc, EditorHost, Kind, fade, ui};

mod binary;
mod image;
mod markdown;
mod scroll;

macro_rules! lucide {
    ($id:ident, $name:literal, $body:literal) => {
        pub(crate) static $id: Icon = Icon {
            name: $name,
            view: 24.0,
            body: concat!(r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#, $body, "</g>"),
        };
    };
}

lucide!(CODE_XML, "lucide-code-xml", r#"<path d="m18 16 4-4-4-4"/><path d="m6 8-4 4 4 4"/><path d="m14.5 4-5 16"/>"#);
lucide!(
    EYE,
    "lucide-eye",
    r#"<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/>"#
);
lucide!(GLOBE, "lucide-globe", r#"<circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/>"#);

/// The `shell.local` key of the URL that the Browser button sends to the browser card (React
/// `window.__pmPendingBrowserUrl`). The browser card reads it when it exists (wave 6).
pub const PENDING_BROWSER_URL: &str = marionette_ui::shell::BROWSER_URL;

/// The state of the views, kept in [`crate::Editor::views`].
#[derive(Clone, Debug, Default)]
pub struct State {
    /// The paths in Preview mode (`textMode === "preview"`). Others are in Code mode.
    preview: HashSet<String>,
    /// The image of each open image file.
    images: HashMap<String, image::Img>,
}

/// `api.fileRawUrl(path)` without the origin and the token: the client adds them.
fn raw_path(path: &str) -> String {
    format!("/api/file/raw?path={}", encode(path))
}

/// A read of `path` landed (`loadFile`). React sets the text mode here: Preview for a
/// read-only Markdown file that is not a soft reload, else Code (`setTextMode`). An image reads
/// its bytes (`<img src={rawUrl}>`).
pub fn loaded<S: EditorHost>(s: &mut S, path: &str, soft: bool, read_only: bool) {
    #[cfg(feature = "web")]
    crate::web::loaded(s, path, soft);
    let kind = s.editor().doc(path).map(|d| d.kind).unwrap_or_default();
    let views = &mut s.editor_mut().views;
    if !soft {
        if read_only && kind == Kind::Markdown {
            views.preview.insert(path.to_owned());
        } else {
            views.preview.remove(path);
        }
    }
    if kind == Kind::Image {
        let req = raw_path(path);
        views.images.insert(path.to_owned(), image::Img::new(&req));
        let shell = s.shell_mut();
        shell.bytes.remove(&req);
        shell.get_errors.remove(&req);
        s.act(Action::RefreshBytes(req));
    } else {
        views.images.remove(path);
    }
}

/// The buttons at the start of the right header cluster: the Code/Preview toggle of a Markdown
/// file and the Browser button of an image.
pub fn header_buttons<S: EditorHost>(s: &S, doc: &Doc) -> Vec<El> {
    let mut out = Vec::new();
    #[cfg(feature = "web")]
    out.extend(crate::web::header_buttons(s, doc));
    if doc.kind == Kind::Markdown {
        out.push(toggle::<S>(&doc.path, s.editor().views.preview.contains(&doc.path)));
    }
    if doc.kind == Kind::Image {
        let url = raw_path(&doc.path);
        out.push(button::<S>("editor-browser", "Browser", &GLOBE, rem(0.5), Look::Plain, "", move |s: &mut S| {
            s.act(Action::Local(PENDING_BROWSER_URL.into(), serde_json::Value::String(url.clone())));
            s.act(Action::Board(BoardOp::Open("browser".into())));
        }));
    }
    out
}

/// `flex items-center rounded border border-edge overflow-hidden`: Code, then Preview with
/// `border-l border-edge`.
fn toggle<S: EditorHost>(path: &str, preview: bool) -> El {
    let c = colors();
    row()
        .key("editor-mode")
        .items_center()
        .radius(crate::radius())
        .border(1.0, c.edge)
        .padding(1.0)
        .clip_x()
        .clip_y()
        .shrink_by(0.0)
        .child(mode_button::<S>("editor-mode-code", "Code", &CODE_XML, !preview, false, path, false))
        .child(mode_button::<S>("editor-mode-preview", "Preview", &EYE, preview, true, path, true))
}

/// One button of the toggle: `flex items-center gap-1 px-2 py-1 text-ui-11`, selected
/// `bg-panel2 text-txt`, else `text-muted hover:text-txt`.
#[allow(clippy::too_many_arguments)]
fn mode_button<S: EditorHost>(key: &'static str, label: &'static str, ico: &'static Icon, on: bool, left_rule: bool, path: &str, to_preview: bool) -> El {
    let c = colors();
    let ink = if on { c.txt } else { c.muted };
    let p = path.to_owned();
    let mut b = row()
        .key(key)
        .role("button")
        .label(label)
        .items_center()
        .gap(rem(0.25))
        .px(rem(0.5))
        .py(rem(0.25))
        .hover_group_pointer()
        .on_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            let views = &mut s.editor_mut().views;
            if to_preview {
                views.preview.insert(p.clone());
            } else {
                views.preview.remove(&p);
            }
        })
        .child(icon(ico, 12.0).key("icon").color(ink).group_color(c.txt).hover_motion(fade(), fade()))
        .child(text(label).key("label").font(ui(11.0, 400.0)).color(ink).group_color(c.txt).hover_motion(fade(), fade()).single_line());
    if on {
        b = b.fill(c.panel2);
    }
    if left_rule {
        b = b.border_sides([0.0, 0.0, 0.0, 1.0], c.edge).pl(rem(0.5) + 1.0);
    }
    b
}

/// A body that replaces the code editor, or none to keep it (a text file in Code mode): the
/// Markdown preview, the image, or the binary panel.
pub fn body<S: EditorHost>(s: &S, doc: &Doc) -> Option<El> {
    #[cfg(feature = "web")]
    if let Some(b) = crate::web::body(s, doc) {
        return Some(b);
    }
    match doc.kind {
        Kind::Markdown if s.editor().views.preview.contains(&doc.path) => {
            let src = s.field(&crate::text_key(&doc.path)).map(|f| f.text.as_str()).unwrap_or("");
            Some(markdown::view::<S>(&doc.path, src))
        }
        Kind::Image => Some(image::view(s.editor().views.images.get(&doc.path))),
        Kind::Binary | Kind::Pdf => Some(binary::view::<S>(doc)),
        _ => None,
    }
}

/// The tab of `path` closed: drop its text mode and its image.
pub fn forget<S: EditorHost>(s: &mut S, path: &str) {
    #[cfg(feature = "web")]
    crate::web::forget(s, path);
    let views = &mut s.editor_mut().views;
    views.preview.remove(path);
    views.images.remove(path);
}

/// Runs in each poll after the core sync: decodes the bytes of an image once they came.
pub fn sync<S: EditorHost>(s: &mut S, _now: f64, _tx: &mut Tx) {
    #[cfg(feature = "web")]
    crate::web::sync(s, _now, _tx);
    let pending: Vec<(String, String)> = s.editor().views.images.iter().filter(|(_, i)| i.waiting()).map(|(p, i)| (p.clone(), i.req.clone())).collect();
    for (path, req) in pending {
        let bytes = s.shell().bytes(&req).map(|b| b.data.clone());
        let failed = s.shell().get_error(&req).is_some();
        if let Some(img) = s.editor_mut().views.images.get_mut(&path) {
            match bytes {
                Some(data) => img.decode(&data),
                None if failed => img.fail(),
                None => {}
            }
        }
    }
}
