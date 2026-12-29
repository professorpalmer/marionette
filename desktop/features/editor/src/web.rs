//! The HTML preview and the PDF view of `FileEditorPane.tsx` (the iframe branches), drawn in the
//! shared web engine (`marionette_web::Web`, through the host).
//!
//! `views.rs` calls each hook first:
//!
//! - [`loaded`] when a read of a file lands. React `loadFile` sets the text mode: an HTML file
//!   opens in Preview, unless the read is a soft reload. A PDF reads its bytes (`rawUrl`).
//! - [`header_buttons`] at the start of the right header cluster: the Code/Preview toggle of an
//!   HTML file and the Browser button of an HTML file or a PDF.
//! - [`body`] for the body in place of the code editor: the page of an HTML file in Preview
//!   (`srcDoc={content}`, so an unsaved edit shows), or the PDF.
//! - [`forget`] when the tab closes: the engine tab closes.
//! - [`sync`] in each poll: opens the engine tab of the active file and sends it the content.
//!
//! The state lives in this module ([`STATE`]), because `crate::Editor` has no field for it.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};

use marionette_client::encode;
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, BoardOp};
use rune::{El, Icon, Tx, el, icon, row, text};

use crate::pane::{Look, button};
use crate::views::{CODE_XML, EYE, GLOBE, PENDING_BROWSER_URL};
use crate::{Doc, EditorHost, Kind, fade, ui};

mod page;
mod serve;

use page::{Content, Page};

/// `bg-panel` (`tokens::colors().panel`) as CSS: the fill of the PDF frame.
const PANEL_CSS: &str = "#181a1d";
/// A headless run polls the engine at this interval while it waits for the content, and waits
/// at most [`HEADLESS_BUDGET_S`] in all for one file.
const HEADLESS_STEP_S: f64 = 0.05;
const HEADLESS_BUDGET_S: f64 = 20.0;
/// After the content shows, a headless run waits until no new frame comes for this long, and
/// at most [`SETTLE_BUDGET_S`].
/// The longest one headless poll waits for a frame of the size of the box.
const RESIZE_WAIT_S: f64 = 0.5;
/// A window looks for a frame of the size of the box at this interval while a tab waits for one.
const SIZE_POLL_S: f64 = 0.1;
const SETTLE_S: f64 = 1.5;
const SETTLE_BUDGET_S: f64 = 8.0;

/// The state of the web previews.
#[derive(Default)]
struct State {
    /// The HTML files in Code mode (`textMode === "code"`). Others are in Preview.
    code: HashSet<String>,
    /// The engine tab of each open HTML file or PDF.
    pages: HashMap<String, Page>,
    /// The wall time that a headless run waited for each file, and the hash of the content it waited for.
    waited: HashMap<String, (u64, f64)>,
    /// The laid-out size of the page box of each file, in device pixels. The content goes to the
    /// tab only when the engine paints a frame of this size: the PDF viewer picks its first zoom
    /// from the frame size at load, and a new tab opens at the size of the last laid-out tab.
    size: HashMap<String, [u32; 2]>,
}

thread_local! {
    /// The UI thread owns the editor, so the state is a thread local of that thread.
    static STATE: RefCell<State> = RefCell::new(State::default());
}

fn with<R>(f: impl FnOnce(&mut State) -> R) -> R {
    STATE.with(|s| f(&mut s.borrow_mut()))
}

/// `api.fileRawUrl(path)` without the origin and the token: the client adds them.
fn raw_path(path: &str) -> String {
    format!("/api/file/raw?path={}", encode(path))
}

fn preview(path: &str) -> bool {
    with(|st| !st.code.contains(path))
}

pub fn loaded<S: EditorHost>(s: &mut S, path: &str, soft: bool) {
    let kind = s.editor().doc(path).map(|d| d.kind).unwrap_or_default();
    if kind == Kind::Html && !soft {
        with(|st| st.code.remove(path));
    }
    if kind == Kind::Pdf {
        let req = raw_path(path);
        let shell = s.shell_mut();
        shell.bytes.remove(&req);
        shell.get_errors.remove(&req);
        s.act(Action::RefreshBytes(req));
    }
    if !matches!(kind, Kind::Html | Kind::Pdf) {
        close(s, path);
    }
}

pub fn header_buttons<S: EditorHost>(_s: &S, doc: &Doc) -> Vec<El> {
    let mut out = Vec::new();
    if doc.kind == Kind::Html {
        out.push(toggle::<S>(&doc.path, preview(&doc.path)));
    }
    if matches!(doc.kind, Kind::Html | Kind::Pdf) {
        let path = raw_path(&doc.path);
        // The same button as the Browser button of an image in `views.rs`. React gives it the
        // `title` "Open in browser panel": a native tooltip, not in the page (see `strip.rs`).
        out.push(button::<S>("editor-browser", "Browser", &GLOBE, rem(0.5), Look::Plain, "", move |s: &mut S| {
            // `openInBrowserPanel`: `api.fileRawUrl` with the backend origin, and no token.
            let url = marionette_client::Backend::discover().map_or_else(|_| path.clone(), |b| format!("{}{path}", b.base));
            s.act(Action::Local(PENDING_BROWSER_URL.into(), serde_json::Value::String(url)));
            s.act(Action::Board(BoardOp::Open("browser".into())));
        }));
    }
    out
}

/// `flex items-center rounded border border-edge overflow-hidden`: Code, then Preview with
/// `border-l border-edge`. The same toggle as the Markdown one of `views.rs`.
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
        .on_press(move |_s: &mut S, tx: &mut Tx| {
            tx.instant();
            with(|st| {
                if to_preview {
                    st.code.remove(&p);
                } else {
                    st.code.insert(p.clone());
                }
            });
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

/// The page of an HTML file in Preview (`w-full h-full border-0 bg-white`) or of a PDF
/// (`w-full h-full border-0 bg-panel`). None for an HTML file in Code mode.
pub fn body<S: EditorHost>(s: &S, doc: &Doc) -> Option<El> {
    let fill = match doc.kind {
        Kind::Html if preview(&doc.path) => rune::Color::WHITE,
        Kind::Pdf => colors().panel,
        _ => return None,
    };
    let tab = with(|st| st.pages.get(&doc.path).and_then(|p| p.tab));
    let page = match tab {
        Some(tab) => s.web().surface::<S>("editor-web-page", tab),
        None => el().key("editor-web-page").grow(1.0).w_full().h_full(),
    };
    let path = doc.path.clone();
    Some(
        el().key("editor-web")
            .w_full()
            .h_full()
            .min_w(0.0)
            .min_h(0.0)
            .fill(fill)
            .on_layout_tx(move |_s: &mut S, [_, _, w, h], tx| {
                let sc = tx.scale();
                with(|st| st.size.insert(path.clone(), [(w * sc).round() as u32, (h * sc).round() as u32]));
                tx.live_only();
            })
            .child(page),
    )
}

pub fn forget<S: EditorHost>(s: &mut S, path: &str) {
    close(s, path);
    with(|st| {
        st.code.remove(path);
        st.waited.remove(path);
        st.size.remove(path);
    });
}

/// Closes the engine tab of `path` and stops the serving of its PDF bytes.
fn close<S: EditorHost>(s: &mut S, path: &str) {
    if let Some(mut p) = with(|st| st.pages.remove(path)) {
        p.close(s.web_mut());
    }
    serve::forget(path);
}

/// What the active file shows in the engine: the editor text of an HTML file in Preview, or the
/// bytes of a PDF once they came.
fn content<S: EditorHost>(s: &S) -> Option<(String, Content)> {
    let doc = s.editor().active_doc()?;
    if !doc.loaded {
        return None;
    }
    match doc.kind {
        Kind::Html if preview(&doc.path) => {
            let text = s.field(&crate::text_key(&doc.path)).map(|f| f.text.clone()).unwrap_or_default();
            Some((doc.path.clone(), Content::Html(text)))
        }
        Kind::Pdf => {
            let bytes = s.shell().bytes(&raw_path(&doc.path))?;
            Some((doc.path.clone(), Content::Pdf(serve::url(&doc.path, &bytes.data)?)))
        }
        _ => None,
    }
}

/// The active file when it shows a page: an HTML file in Preview, or a PDF.
fn shown_path<S: EditorHost>(s: &S) -> Option<String> {
    let doc = s.editor().active_doc()?;
    match doc.kind {
        Kind::Html if preview(&doc.path) => Some(doc.path.clone()),
        Kind::Pdf => Some(doc.path.clone()),
        _ => None,
    }
}

pub fn sync<S: EditorHost>(s: &mut S, now: f64, tx: &mut Tx) {
    // React unmounts the iframe when the file is in Code, is not the active tab, or the Chat tab
    // shows: close the engine tab of each such file.
    let keep = shown_path(s);
    let hidden: Vec<String> = with(|st| st.pages.keys().filter(|p| keep.as_ref() != Some(*p)).cloned().collect());
    for p in hidden {
        close(s, &p);
        with(|st| st.waited.remove(&p));
    }
    let Some((path, c)) = content(s) else { return };
    let mut page = with(|st| st.pages.remove(&path)).unwrap_or_default();
    let want = with(|st| st.size.get(&path).copied());
    if page.step(s.web_mut(), &c, PANEL_CSS, want) {
        tx.wake_at(0.0);
    } else if page.waits_for_size() {
        // Look again for a frame of the size of the box, and at the end of the wait.
        tx.wake_at(now + SIZE_POLL_S);
    }
    // A headless snapshot runs on a clock faster than the wall clock, and it can end before a
    // busy engine starts. The engine answers on the wall clock, so a headless run waits here, in
    // one poll, until the engine shows the content.
    if !s.can_dialog() && page.tab.is_some() && !page.shown(s.web()) && want.is_none() {
        // No layout of the page box yet: wait for the next view.
        tx.wake_at(0.0);
    } else if !s.can_dialog() && page.tab.is_some() && !page.shown(s.web()) {
        let h = page::hash(&c);
        let mut waited = with(|st| st.waited.get(&path).filter(|w| w.0 == h).map_or(0.0, |w| w.1));
        // The engine renders only the tabs that the last view drew, and no view runs in this
        // loop. Name the tab as drawn, so `poll` sends it as visible.
        if let Some(tab) = page.tab {
            let _ = s.web().surface::<S>("editor-web-page", tab);
        }
        // The engine gets the size of the box only from the layout of a view. While the frames
        // have another size, give a view the chance to run after `RESIZE_WAIT_S`.
        let mut off_size = 0.0;
        while waited < HEADLESS_BUDGET_S && !page.shown(s.web()) && off_size < RESIZE_WAIT_S {
            std::thread::sleep(std::time::Duration::from_secs_f64(HEADLESS_STEP_S));
            waited += HEADLESS_STEP_S;
            let _ = s.web_mut().poll(tx);
            page.step(s.web_mut(), &c, PANEL_CSS, want);
            let framed = page.tab.is_some_and(|t| page::frame_id(s.web(), t).is_some());
            if framed && !page.tab.is_some_and(|t| page::sized(s.web(), t, want)) {
                off_size += HEADLESS_STEP_S;
            }
        }
        // The PDF viewer paints after the first frame of the page. Wait until the frames stop:
        // no new frame for `SETTLE_S`.
        if let (true, Some(tab)) = (page.shown(s.web()), page.tab) {
            let (mut last, mut still) = (page::frame_id(s.web(), tab), 0.0);
            let mut settled = 0.0;
            while still < SETTLE_S && settled < SETTLE_BUDGET_S {
                std::thread::sleep(std::time::Duration::from_secs_f64(HEADLESS_STEP_S));
                settled += HEADLESS_STEP_S;
                let _ = s.web_mut().poll(tx);
                let now = page::frame_id(s.web(), tab);
                if now == last {
                    still += HEADLESS_STEP_S;
                } else {
                    (last, still) = (now, 0.0);
                }
            }
            waited += settled;
        }
        with(|st| st.waited.insert(path.clone(), (h, waited)));
        tx.wake_at(0.0);
    }
    with(|st| st.pages.insert(path, page));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn raw_path_encodes_the_path() {
        assert_eq!(raw_path("docs/a b.pdf"), format!("/api/file/raw?path={}", encode("docs/a b.pdf")));
    }
}
