//! The inline edit of `FileEditorPane.tsx`: Cmd+K (`Mod-k`) takes the selection, or the caret
//! line when the selection is empty, and opens a popover with an instruction field. Enter posts
//! `POST /api/inline-edit` (`api.inlineEdit`). The reply replaces the range, selects it, and
//! the tab is dirty.

use std::rc::Rc;

use marionette_ui::Action;
use marionette_ui::tokens::{self, RADIUS_MD, colors, rem};
use rune::{Color, Cycle, El, Icon, KeyEvent, Shadow, TextEdit, Tx, col, el, icon, row, text};
use serde_json::json;

use super::review;
use crate::pane::LOADER;
use crate::{EditorHost, edited, error_text, ext, fade, radius, spin, text_key, ui};

/// `api.inlineEdit`. Each request adds its number (`?n=<count>`, which the backend ignores), so a
/// reply belongs to one popover, as each React call keeps its own range.
pub const INLINE: &str = "/api/inline-edit";
/// The host field of the instruction (`inlineInstruction`).
const FIELD: &str = "editor.inline.instruction";
/// `prefix` and `suffix` hold up to this many characters around the range.
const CONTEXT: usize = 2000;

/// `Wand2` (lucide `wand-sparkles`).
static WAND: Icon = Icon {
    name: "lucide-wand-sparkles",
    view: 24.0,
    body: concat!(
        r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#,
        r#"<path d="m21.64 3.64-1.28-1.28a1.21 1.21 0 0 0-1.72 0L2.36 18.64a1.21 1.21 0 0 0 0 1.72l1.28 1.28a1.2 1.2 0 0 0 1.72 0L21.64 5.36a1.2 1.2 0 0 0 0-1.72"/>"#,
        r#"<path d="m14 7 3 3"/><path d="M5 6v4"/><path d="M19 14v4"/><path d="M10 2v2"/><path d="M7 8H3"/><path d="M21 16h-4"/><path d="M11 3H9"/></g>"#
    ),
};

/// The open popover (`showInlinePrompt`, `inlineRange`, `inlineLoading`, `inlineError`).
#[derive(Clone, Debug)]
pub struct Prompt {
    pub path: String,
    /// The byte range of the main text that the reply replaces.
    from: usize,
    to: usize,
    /// The main text at open: the range is only right in this text.
    text: Rc<str>,
    /// The post in flight.
    post: Option<String>,
    error: Option<String>,
    /// The instruction field has focus (`focus:border-accent`).
    focus: bool,
}

/// `Mod-k`: Cmd+K on macOS, Ctrl+K elsewhere, with no Shift and no Alt.
pub fn is_mod_k(ev: &KeyEvent) -> bool {
    ev.is_command('k') && !ev.mods.shift && !ev.mods.alt
}

/// The `Mod-k` command: a read-only file takes the key and opens nothing.
pub fn open<S: EditorHost>(s: &mut S, path: &str, from: usize, to: usize) {
    let Some(doc) = s.editor().doc(path) else { return };
    // As in the code view: a file that loads again has no edits.
    if doc.read_only || doc.loading || !doc.kind.text() {
        return;
    }
    let text = s.field(&text_key(path)).map(|f| f.text.as_str()).unwrap_or("");
    let (mut from, mut to) = (from.min(text.len()), to.min(text.len()));
    if from == to {
        // `doc.lineAt(from)`: the whole caret line, without its newline.
        from = text[..from].rfind('\n').map_or(0, |i| i + 1);
        to = text[to..].find('\n').map_or(text.len(), |i| to + i);
    }
    let text = Rc::from(text);
    *s.field_mut(FIELD) = TextEdit::default();
    s.field_mut(FIELD).focused = true;
    s.field_mut(&text_key(path)).focused = false;
    review::blur(s, path);
    s.editor_mut().inline.prompt = Some(Prompt { path: path.to_owned(), from, to, text, post: None, error: None, focus: true });
}

/// `closeInlinePrompt`. The editor gets the focus back, as Base UI gives it back on close. The
/// reply of a post in flight stays at its own path, where no later popover reads it.
fn close<S: EditorHost>(s: &mut S) {
    let Some(p) = s.editor_mut().inline.prompt.take() else { return };
    s.field_mut(FIELD).focused = false;
    review::focus_editor(s, &p.path);
}

/// Closes the popover with no focus change (a tab switch or a close). A reply in flight is
/// dropped, so it cannot land in another file.
pub fn dismiss<S: EditorHost>(s: &mut S) {
    if s.editor_mut().inline.prompt.take().is_some() {
        s.field_mut(FIELD).focused = false;
    }
}

/// `getLanguageFromPath`.
fn language(path: &str) -> &'static str {
    match ext(path).as_str() {
        "ts" | "tsx" => "typescript",
        "js" | "jsx" => "javascript",
        "py" => "python",
        "json" => "json",
        "css" => "css",
        "html" | "htm" => "html",
        "md" | "markdown" => "markdown",
        _ => "",
    }
}

/// The byte offset `n` characters before `at`, or the start.
fn back(text: &str, at: usize, n: usize) -> usize {
    text[..at].char_indices().rev().nth(n.saturating_sub(1)).map_or(0, |(i, _)| i)
}

/// The byte offset `n` characters after `at`, or the end.
fn ahead(text: &str, at: usize, n: usize) -> usize {
    text[at..].char_indices().nth(n).map_or(text.len(), |(i, _)| at + i)
}

/// The error when the text under the open popover changed.
const CHANGED: &str = "The file changed. Select the text again.";

/// `handleInlineEditSubmit`: posts the instruction with the range and its context.
fn submit<S: EditorHost>(s: &mut S) {
    let instruction = s.field(FIELD).map(|f| f.text.clone()).unwrap_or_default();
    let Some(p) = s.editor().inline.prompt.clone() else { return };
    if instruction.trim().is_empty() || p.post.is_some() {
        return;
    }
    if s.field(&text_key(&p.path)).is_none_or(|f| f.text != *p.text) {
        if let Some(p) = s.editor_mut().inline.prompt.as_mut() {
            p.error = Some(CHANGED.to_owned());
        }
        return;
    }
    let (text, from, to) = (&*p.text, p.from, p.to);
    let body = json!({
        "path": p.path,
        "selection": &text[from..to],
        "instruction": instruction,
        "prefix": &text[back(text, from, CONTEXT)..from],
        "suffix": &text[to..ahead(text, to, CONTEXT)],
        "language": language(&p.path),
    });
    let state = &mut s.editor_mut().inline;
    state.asked += 1;
    let post = format!("{INLINE}?n={}", state.asked);
    if let Some(p) = state.prompt.as_mut() {
        p.post = Some(post.clone());
        p.error = None;
    }
    // A disabled input loses the focus.
    s.field_mut(FIELD).focused = false;
    s.act(Action::Post { path: post, body });
}

/// The reply of the post: the edit replaces the range and is selected, else the error shows.
pub fn sync<S: EditorHost>(s: &mut S) {
    let Some(p) = s.editor().inline.prompt.clone() else { return };
    let Some(post) = p.post else { return };
    let Some(res) = s.shell().posted(&post).cloned() else { return };
    s.act(Action::ForgetPost(post));
    let error = match res {
        _ if s.field(&text_key(&p.path)).is_none_or(|f| f.text != *p.text) => CHANGED.to_owned(),
        Ok(v) if v["ok"].as_bool() == Some(true) && v["edit"].is_string() => {
            let edit = v["edit"].as_str().unwrap_or("");
            let f = s.field_mut(&text_key(&p.path));
            f.set_selection(p.from, p.to);
            f.insert(edit);
            f.set_selection(p.from, p.from + edit.len());
            edited(s, &p.path);
            s.editor_mut().inline.prompt = None;
            review::focus_editor(s, &p.path);
            return;
        }
        Ok(v) => v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("Failed to process inline edit").to_owned(),
        Err(e) => error_text(&e, "Error performing inline edit"),
    };
    if let Some(p) = s.editor_mut().inline.prompt.as_mut() {
        p.post = None;
        p.error = Some(error);
    }
}

/// The popover of `path`, while it is open.
pub fn view<S: EditorHost>(s: &S, path: &str) -> Option<El> {
    let p = s.editor().inline.prompt.as_ref().filter(|p| p.path == path)?;
    let doc = s.editor().doc(path)?;
    if !review::code_shown(s, doc) {
        return None;
    }
    let c = colors();
    let edit = s.field(FIELD).cloned().unwrap_or_default();
    // `text-ui-11 font-semibold text-accent uppercase tracking-wider`, the wand at 12 px.
    let title = row()
        .key("title")
        .items_center()
        .gap(rem(0.25))
        .child(icon(&WAND, 12.0).key("wand").color(c.accent).cycle(PULSE))
        .child(text("INLINE EDIT").key("label").font(ui(11.0, 600.0).tracking(11.0 * 0.05)).color(c.accent).single_line());
    // `text-ui-10 text-muted hover:text-txt border border-edge rounded px-1.5 py-0.5 bg-panel`.
    let esc = el()
        .key("inline-edit-esc")
        .role("button")
        .label("Esc")
        .px(rem(0.375) + 1.0)
        .py(rem(0.125) + 1.0)
        .radius(radius())
        .fill(c.panel)
        .border(1.0, c.edge)
        .hover_group_pointer()
        .on_press(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close(s);
        })
        .child(text("Esc").key("label").font(ui(10.0, 400.0)).color(c.muted).group_color(c.txt).hover_motion(fade(), fade()).single_line());
    // `w-full bg-panel border border-edge rounded px-2.5 py-1.5 text-ui-12 text-txt
    // placeholder:text-muted focus:border-accent`.
    let input = rune::text_input(&edit, ui(12.0, 400.0))
        .key("inline-edit-input")
        .label("Inline edit instruction")
        .single_line()
        .color(c.txt)
        .placeholder("Describe the edit... (Enter to apply)", c.muted)
        .caret(c.txt, tokens::hex("#3e5c8b"))
        .on_edit(|s: &mut S| s.field_mut(FIELD))
        .on_submit(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            submit(s);
        })
        .autofocus()
        .disabled(p.post.is_some())
        .w_full()
        .px(rem(0.625))
        .py(rem(0.375))
        .radius(radius())
        .fill(c.panel)
        .border(1.0, if p.focus && p.post.is_none() { c.accent } else { c.edge })
        .border_layout()
        .no_focus_ring()
        .on_focus_change(|s: &mut S, on: bool, _tx: &mut Tx| {
            if let Some(p) = s.editor_mut().inline.prompt.as_mut() {
                p.focus = on;
            }
        });
    let mut pop = col()
        .key("inline-edit")
        .role("dialog")
        .label("Inline edit")
        // React portals the popover above the window, so it draws over the panel-bar pill.
        .anchored(AT, rune::Side::Bottom, rune::Align::End, 0.0)
        .anchored_margin(0.0)
        .w(rem(24.0))
        .focusable(true)
        .no_focus_ring()
        .on_press(|_: &mut S| {})
        // Base UI closes the popover on Escape wherever the focus is: after Enter the
        // disabled input lost it, and an error reply does not give it back.
        .escape_band(rune::EscapeBand::POPOVER)
        .on_escape(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close(s);
        })
        .padding(rem(0.75) + 1.0)
        .gap(rem(0.5))
        .radius(RADIUS_MD)
        .fill(c.panel2)
        .border(1.0, c.edge)
        // `shadow-lg`: `0 10px 15px -3px`, `0 4px 6px -4px` at 10% black.
        .box_shadow(Shadow { y: 10.0, blur: 15.0, spread: -3.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .box_shadow(Shadow { y: 4.0, blur: 6.0, spread: -4.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .child(row().key("head").w_full().items_center().justify_between().child(title).child(esc))
        .child(input);
    if p.post.is_some() {
        // `text-ui-11 text-muted flex items-center gap-1.5 py-0.5`, `Loader2 animate-spin
        // text-accent` at 12 px.
        pop = pop.child(
            row()
                .key("inline-edit-thinking")
                .items_center()
                .gap(rem(0.375))
                .py(rem(0.125))
                .child(icon(&LOADER, 12.0).key("spin").color(c.accent).looping(spin()))
                .child(text("Thinking...").key("label").font(ui(11.0, 400.0)).color(c.muted).single_line()),
        );
    }
    if let Some(err) = &p.error {
        // `text-ui-11 text-risk break-words font-medium py-0.5`.
        pop = pop.child(text(err.clone()).key("inline-edit-error").font(ui(11.0, 500.0)).color(c.risk).wrap().w_full().py(rem(0.125)));
    }
    // The anchor: `side="bottom" align="end"`, 8 px down and 16 px in from the top right.
    let at = el().key(AT).pin(None, Some(8.0), Some(16.0), None).size(0.0, 0.0).a11y_hidden();
    // Base UI's outside press (`onOpenChange(false)`): a press anywhere else closes it, and the
    // press still reaches what is under it (a click in the code moves the caret there).
    let pop = pop.on_any_press(|s: &mut S, _b: rune::PointerButton, p: rune::PointerEvent, tx: &mut Tx| {
        if p.x < 0.0 || p.y < 0.0 || p.x > p.w || p.y > p.h {
            tx.instant();
            close(s);
        }
    });
    Some(at.portal(crate::LAYER, pop))
}

/// Tailwind `animate-pulse` on the wand: opacity 1, 0.5 at the half, 1, each 2 s, on
/// `cubic-bezier(0.4, 0, 0.6, 1)`.
const PULSE: Cycle = Cycle {
    period: 2.0,
    phase: 0.0,
    stops: &[(0.0, 1.0), (0.1, 0.957), (0.2, 0.832), (0.3, 0.668), (0.4, 0.543), (0.5, 0.5), (0.6, 0.543), (0.7, 0.668), (0.8, 0.832), (0.9, 0.957), (1.0, 1.0)],
    still: 1.0,
    fps: Cycle::DISPLAY_RATE,
};

/// The key of the zero-size anchor at the top right of the editor area.
const AT: &str = "editor.inline.at";

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(not(feature = "web"))]
    use crate::inline::testing::Host;
    #[cfg(not(feature = "web"))]
    use marionette_ui::ShellHost;

    /// Asks for an edit of the bytes `from..to` of `a.rs`. The result is the path of its post.
    #[cfg(not(feature = "web"))]
    fn ask(h: &mut Host, from: usize, to: usize) -> String {
        open(h, "a.rs", from, to);
        *h.field_mut(FIELD) = TextEdit::new("change it");
        submit(h);
        h.sent.last().unwrap().0.clone()
    }

    /// The reply of a request that Escape ended changes nothing, also when it is the first one.
    #[cfg(not(feature = "web"))]
    #[test]
    fn a_cancelled_edit_does_not_reach_a_later_one() {
        let mut h = Host::with_file("a.rs", "one\ntwo");
        let first = ask(&mut h, 0, 3);
        close(&mut h);
        let second = ask(&mut h, 4, 7);
        h.shell.posts.insert(first, Ok(json!({ "ok": true, "edit": "FIRST" })));
        sync(&mut h);
        assert_eq!(h.field(&text_key("a.rs")).unwrap().text, "one\ntwo");
        assert!(h.editor.inline.prompt.is_some());
        h.shell.posts.insert(second, Ok(json!({ "ok": true, "edit": "SECOND" })));
        sync(&mut h);
        assert_eq!(h.field(&text_key("a.rs")).unwrap().text, "one\nSECOND");
        assert!(h.editor.inline.prompt.is_none());
    }

    #[cfg(not(feature = "web"))]
    #[test]
    fn a_file_that_loads_again_opens_no_edit() {
        let mut h = Host::with_file("a.rs", "one");
        h.editor.docs.get_mut("a.rs").unwrap().loading = true;
        open(&mut h, "a.rs", 0, 0);
        assert!(h.editor.inline.prompt.is_none());
    }

    /// The range is of the text at open. In another text it is other bytes, so nothing changes.
    #[cfg(not(feature = "web"))]
    #[test]
    fn an_edit_of_a_changed_file_is_refused() {
        let mut h = Host::with_file("a.rs", "one\ntwo");
        let post = ask(&mut h, 4, 7);
        *h.field_mut(&text_key("a.rs")) = TextEdit::new("zero\none\ntwo");
        h.shell.posts.insert(post, Ok(json!({ "ok": true, "edit": "TWO" })));
        sync(&mut h);
        assert_eq!(h.field(&text_key("a.rs")).unwrap().text, "zero\none\ntwo");
        assert_eq!(h.editor.inline.prompt.as_ref().unwrap().error.as_deref(), Some(CHANGED));
        submit(&mut h);
        assert_eq!(h.sent.len(), 1);
    }

    #[test]
    fn context_counts_characters() {
        assert_eq!(back("abcdef", 4, 2), 2);
        assert_eq!(back("abcdef", 4, 9), 0);
        assert_eq!(ahead("abcdef", 2, 2), 4);
        assert_eq!(ahead("abcdef", 2, 9), 6);
        assert_eq!(back("aéb", 4, 1), 3);
    }
}
