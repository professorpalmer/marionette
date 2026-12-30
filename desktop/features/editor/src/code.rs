//! The code view: line numbers, indent guides, the active line and the text.
//!
//! The colors come from the theme of the app: the background of the chat, and the code colors of
//! the chat ([`marionette_ui::theme::code`]). The rune-kit `CodeEditor` draws and edits the text.
//! The gutter, the guides, the active line band and the vertical scroll are this module's.

use std::cell::{Cell, RefCell};
use std::rc::Rc;

use icu_properties::{CodePointMapData, props::EastAsianWidth};
use marionette_ui::theme;
use marionette_ui::tokens::{MONO, colors};
use rune::{Color, Drag, El, KeyEvent, Live, ScrollPos, ScrollSpec, TextEdit, Tx, col, el, row, text};
use rune_kit::syntax::{Highlight, Highlighter};
use rune_kit::{CodeEditor, Kit};

use crate::views::scroll::dragged;
use crate::{Doc, EditorHost, inline, text_key};

pub(crate) fn background() -> Color {
    colors().bg
}
/// The band of the line with the caret.
pub(crate) fn line_highlight() -> Color {
    Color::WHITE.alpha(0.045)
}

const FONT: f32 = 13.0;
pub(crate) const LINE: f32 = 20.0;
pub(crate) const PAD_TOP: f32 = 8.0;
/// The padding that rune-kit gives the text.
pub(crate) const KIT_PAD_Y: f32 = 8.0;
pub(crate) const KIT_PAD_X: f32 = 10.0;
pub(crate) const LINE_PAD_X: f32 = 4.0;
pub(crate) const LINE_PAD_R: f32 = 24.0;
/// The room beside a line number. A gutter has room for three digits at least, so it keeps its
/// width while a short file grows.
const NUM_PAD_L: f32 = 12.0;
const NUM_PAD_R: f32 = 16.0;
const MIN_DIGITS: usize = 3;
/// The columns of a tab.
const TAB: usize = 4;

const BAR_W: f32 = 8.0;
const BAR_RADIUS: f32 = 4.0;
const BAR_MIN: f32 = 24.0;

pub(crate) fn code_style() -> rune::TextStyle {
    rune::TextStyle::new(FONT, 400.0).family(MONO).lh(LINE)
}

/// The advance of one character.
pub(crate) fn char_w() -> f32 {
    thread_local!(static W: f32 = rune::text::measure("0000000000", &[], code_style(), None).0 / 10.0);
    W.with(|w| *w)
}

/// The language of a file, from its name.
pub(crate) fn language(path: &str) -> Option<&'static str> {
    rune_kit::syntax::lang_for_path(path)
}

thread_local! {
    static BUILTIN: Highlighter = Highlighter::builtin();
    static KIT: Kit = kit();
    /// The scroll bars of the open code view: vertical, horizontal.
    static BAR: (Bar, Bar) = (Bar::new(true), Bar::new(false));
    /// The height of the visible code, for the jump to a line.
    static PORT_H: RefCell<f32> = const { RefCell::new(0.0) };
    /// The last scroll offset of the code view.
    static OFFSET: RefCell<[f32; 2]> = const { RefCell::new([0.0, 0.0]) };
}

fn kit() -> Kit {
    let mut k = Kit::neutral(true);
    k.c.text_base = theme::code().plain;
    k.c.text_faint = colors().faint;
    k
}

/// The color runs of `code`.
pub(crate) fn highlight(lang: Option<&str>, code: &str) -> Vec<Highlight> {
    BUILTIN.with(|b| b.highlight(lang, code).to_vec())
}

/// A code field with the look of the editor. The gutter and the line band are drawn beside it.
pub(crate) fn field(edit: &TextEdit, path: &str) -> CodeEditor {
    let t = theme::code();
    CodeEditor::new(edit)
        .label(path.to_owned())
        .plain()
        .style(code_style())
        .line_numbers(false)
        .highlight_active_line(false)
        // A field with no focus shows no caret, so no match either.
        .highlight_matching_brackets(edit.focused)
        .syntax_theme(t.syntax.clone())
        .language_opt(language(path).map(str::to_owned))
        .caret_color(colors().accent)
        .caret_style(rune::CaretStyle::default().width(CARET_W))
        .selection_color(t.selection)
        .rows(1)
}

const CARET_W: f32 = 2.0;

pub(crate) fn build(field: CodeEditor) -> El {
    KIT.with(|k| field.build(k))
}

/// How deep each line is, and the columns of one step. The step is the smallest indent of the
/// file, so a file with two spaces and a file with four each get their own guides. An empty line
/// takes the smaller depth of the lines around it, so a guide does not stop in a block.
pub(crate) fn indents(text: &str) -> (usize, Vec<u16>) {
    let cols: Vec<Option<usize>> = text
        .split('\n')
        .map(|l| {
            let mut n = 0;
            for b in l.bytes() {
                match b {
                    b' ' => n += 1,
                    b'\t' => n += TAB,
                    b'\r' => {}
                    _ => return Some(n),
                }
            }
            None
        })
        .collect();
    // One space is the second line of a block comment, not a step.
    let step = cols.iter().flatten().copied().filter(|n| *n > 1).min().unwrap_or(TAB);
    let mut out: Vec<u16> = cols.iter().map(|c| c.map_or(u16::MAX, |n| (n / step).min(64) as u16)).collect();
    let mut i = 0;
    while i < out.len() {
        let end = (i..out.len()).find(|&k| cols[k].is_some()).unwrap_or(out.len());
        if end > i {
            let above = if i == 0 { 0 } else { out[i - 1] };
            let below = out.get(end).copied().unwrap_or(0);
            out[i..end].fill(above.min(below));
        }
        i = end + 1;
    }
    (step, out)
}

/// The indent guides of `lines` (1-based). Only the rows in view are built.
pub(crate) fn guides<S: EditorHost>(key: impl Into<String>, indents: &Rc<(usize, Vec<u16>)>, lines: std::ops::Range<usize>) -> El {
    let first = lines.start;
    let step = indents.0 as f32 * char_w();
    let version = {
        use std::hash::{Hash, Hasher};
        let mut h = std::hash::DefaultHasher::new();
        (indents.0, &indents.1[first - 1..lines.end - 1]).hash(&mut h);
        h.finish()
    };
    let depths = indents.clone();
    col()
        .key(key.into())
        .a11y_hidden()
        .growth(rune::GrowthSpec::default())
        .virtual_rows(
            lines.len(),
            LINE,
            move |_: &S, i| format!("g{}", first + i).into(),
            move |_: &S, i| {
                let n = depths.1.get(first - 1 + i).copied().unwrap_or(0);
                el().w_full().h(LINE).children((0..n).map(|d| {
                    el().pin(Some((f32::from(d) * step).round()), Some(0.0), None, Some(0.0)).w(1.0).fill(Color::WHITE.alpha(0.07))
                }))
            },
        )
        .virtual_rows_version((lines.start, version))
        .virtual_overscan(0.5, 0.25)
}

/// The number of lines of `text` (a newline at the end starts one).
pub(crate) fn line_count(text: &str) -> usize {
    text.bytes().filter(|b| *b == b'\n').count() + 1
}

/// The 1-based line of a byte offset.
fn line_of(text: &str, at: usize) -> usize {
    text.as_bytes()[..at.min(text.len())].iter().filter(|b| **b == b'\n').count() + 1
}

/// The width of the gutter with the line numbers of `lines` lines.
pub(crate) fn gutter_width(lines: usize) -> f32 {
    NUM_PAD_L + NUM_PAD_R + lines.to_string().len().max(MIN_DIGITS) as f32 * char_w()
}

/// The line numbers of `lines`, `active` brighter. Only the rows in view are built.
pub(crate) fn gutter_numbers<S: EditorHost>(key: impl Into<String>, lines: std::ops::Range<usize>, active: usize, width: f32) -> El {
    let first = lines.start;
    col()
        .key(key.into())
        .w(width)
        .growth(rune::GrowthSpec::default())
        .virtual_rows(
            lines.len(),
            LINE,
            move |_: &S, i| format!("n{}", first + i).into(),
            move |_: &S, i| {
                let c = colors();
                let ink = if first + i == active { c.txt } else { c.faint.alpha(0.55) };
                row()
                    .w_full()
                    .h(LINE)
                    .pl(NUM_PAD_L)
                    .pr(NUM_PAD_R)
                    .justify_end()
                    .child(text((first + i).to_string()).font(code_style()).color(ink))
            },
        )
        .virtual_rows_version((lines.start, lines.end, active))
        .virtual_overscan(0.5, 0.25)
}

/// Where the caret is, and the language: "Ln 12, Col 4 · rust".
pub(crate) fn place<S: EditorHost>(s: &S, path: &str) -> Option<String> {
    let edit = s.field(&text_key(path))?;
    let at = edit.focus.min(edit.text.len());
    let start = edit.text[..at].rfind('\n').map_or(0, |i| i + 1);
    let place = format!("Ln {}, Col {}", line_of(&edit.text, at), edit.text[start..at].chars().count() + 1);
    Some(match language(path).filter(|l| *l != "auto") {
        Some(lang) => format!("{place}  \u{b7}  {lang}"),
        None => place,
    })
}

/// The scroll view key of the code of `path`: each file keeps its own scroll.
fn scroll_key(path: &str) -> String {
    format!("editor-code-scroll:{path}")
}

/// The code view of a text file: fills the pane body.
pub fn view<S: EditorHost>(s: &S, doc: &Doc) -> El {
    let path = doc.path.clone();
    let key = text_key(&path);
    let empty = rune::TextEdit::default();
    let edit = s.field(&key).unwrap_or(&empty);
    let lines = line_count(&edit.text);
    let active = line_of(&edit.text, edit.focus);
    let gutter_w = gutter_width(lines);
    let content_h = lines as f32 * LINE + 2.0 * PAD_TOP;
    let band_y = PAD_TOP + (active - 1) as f32 * LINE;

    let numbers = gutter_numbers::<S>("editor-gutter-numbers", 1..lines + 1, active, gutter_w).pt(PAD_TOP);
    let gutter = el()
        .key("editor-gutter")
        .w(gutter_w)
        .shrink_by(0.0)
        .h(content_h)
        .fill(background())
        .a11y_hidden()
        .child(el().key("editor-gutter-active").pin(Some(0.0), Some(band_y), Some(0.0), None).h(LINE).fill(line_highlight()))
        .child(numbers);

    let read_only = doc.read_only || doc.loading;
    let k2 = key.clone();
    let p_change = path.clone();
    let p_key = path.clone();
    let editor = field(edit, &path)
        .read_only(read_only)
        .on_edit(move |s: &mut S| s.field_mut(&k2))
        .on_change(move |s: &mut S, _tx: &mut Tx| crate::edited(s, &p_change))
        .on_key(move |s: &mut S, ev: &KeyEvent, tx: &mut Tx| {
            if inline::on_key(s, &p_key, ev, tx) {
                return true;
            }
            if crate::is_save(ev) {
                crate::save(s, &p_key);
                tx.instant();
                return true;
            }
            false
        });
    let code = build(editor);
    let indents = Rc::new(indents(&edit.text));

    // As wide as the longest line, at least the view.
    let text_w = LINE_PAD_X + LINE_PAD_R + longest_line(&edit.text) * char_w();
    let content = el()
        .key("editor-code-content")
        .w(text_w)
        .min_w(text_w)
        .grow(1.0)
        .h(content_h)
        // The field paints its selection only while it has the focus.
        .children(if edit.focused { Vec::new() } else { selection_rects(&edit.text, edit.anchor, edit.focus) })
        .child(guides::<S>("editor-guides", &indents, 1..lines + 1).pin(Some(LINE_PAD_X), Some(PAD_TOP), Some(0.0), None))
        .child(el().key("editor-active-line").pin(Some(0.0), Some(band_y), Some(0.0), None).h(LINE).fill(line_highlight()))
        .child(el().key("editor-code").pin(Some(LINE_PAD_X - KIT_PAD_X), Some(PAD_TOP - KIT_PAD_Y), Some(0.0), None).child(code))
        .children(head_caret(&edit.text, edit.anchor, edit.focus, edit.focused && !read_only));
    // The gutter stays at the left edge when the code scrolls sideways.
    let body = row().key("editor-code-body").w_full().h(content_h).child(gutter.sticky_left(0.0)).child(content);
    scroller::<S>(&scroll_key(&path), body, [gutter_w + text_w, content_h])
}

/// The x of byte offset `at` in its line: the line padding plus the width of the text before it
/// (a tab counts as 4, as in `longest_line`).
fn col_x(text: &str, at: usize) -> f32 {
    let at = at.min(text.len());
    let start = text[..at].rfind('\n').map_or(0, |i| i + 1);
    LINE_PAD_X + rune::text::measure(&text[start..at].replace('\t', "    "), &[], code_style(), None).0
}

/// The boxes of a selection: its first line, one box for the lines inside, its last
/// line.
fn selection_rects(text: &str, anchor: usize, focus: usize) -> Vec<El> {
    let (a, b) = (anchor.min(focus).min(text.len()), anchor.max(focus).min(text.len()));
    if a == b {
        return Vec::new();
    }
    let (first, last) = (line_of(text, a), line_of(text, b));
    let (xa, xb) = (col_x(text, a), col_x(text, b));
    let rect = |key: &'static str, line: usize, lines: usize, x: f32, right: Option<f32>| {
        let y = PAD_TOP + (line - 1) as f32 * LINE;
        el().key(key).pin(Some(x), Some(y), right, None).h(lines as f32 * LINE).fill(theme::code().selection)
    };
    if first == last {
        return vec![rect("editor-selection-first", first, 1, xa, None).w(xb - xa)];
    }
    let mut out = vec![rect("editor-selection-first", first, 1, xa, Some(LINE_PAD_R))];
    if last > first + 1 {
        out.push(rect("editor-selection-inner", first + 1, last - first - 1, LINE_PAD_X, Some(LINE_PAD_R)));
    }
    out.push(rect("editor-selection-last", last, 1, LINE_PAD_X, None).w(xb - LINE_PAD_X));
    out
}

/// The caret at the head of a selection. The field draws its caret only for an empty selection.
fn head_caret(text: &str, anchor: usize, focus: usize, shown: bool) -> Option<El> {
    if !shown || anchor == focus {
        return None;
    }
    let x = col_x(text, focus) - CARET_W / 2.0;
    let y = PAD_TOP + (line_of(text, focus) - 1) as f32 * LINE;
    Some(el().key("editor-head-caret").pin(Some(x), Some(y), None, None).w(CARET_W).h(LINE).fill(colors().accent))
}

/// The columns of the longest line, an estimate that measures no glyph. A tab counts as 4. A character that Unicode calls wide (Chinese, Japanese, Korean, emoji) counts as 2.
pub(crate) fn longest_line(text: &str) -> f32 {
    let widths = CodePointMapData::<EastAsianWidth>::new();
    let cols = |c: char| match c {
        '\t' => TAB,
        // A pictograph that is not an emoji by default can also have a wide glyph.
        '\u{1f000}'..='\u{1faff}' => 2,
        c if !c.is_ascii() && matches!(widths.get(c), EastAsianWidth::Wide | EastAsianWidth::Fullwidth) => 2,
        _ => 1,
    };
    text.split('\n').map(|l| l.chars().map(cols).sum::<usize>()).max().unwrap_or(0) as f32
}

/// The scroll view with its two bars.
fn scroller<S: EditorHost>(key: &str, body: El, content: [f32; 2]) -> El {
    let (v, h) = BAR.with(|b| b.clone());
    let (v2, h2) = (v.clone(), h.clone());
    // The bars of the last laid-out view size. A scroll report comes only when the view moves,
    // and a headless snapshot gets none.
    if let Some([w, h_port]) = rune::memo::layout_size(key) {
        PORT_H.with(|p| *p.borrow_mut() = h_port);
        let at = OFFSET.with(|o| *o.borrow());
        v.set(at[1], (content[1] - h_port).max(0.0), h_port);
        h.set(at[0], (content[0] - w).max(0.0), w);
    }
    let port = col()
        .key(key.to_owned())
        .w(0.0)
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .scroll_xy()
        .on_scroll_offset(move |at: ScrollPos| {
            PORT_H.with(|p| *p.borrow_mut() = at.viewport[1]);
            OFFSET.with(|o| *o.borrow_mut() = at.offset);
            v2.set(at.offset[1], at.max[1], at.viewport[1]);
            h2.set(at.offset[0], at.max[0], at.viewport[0]);
        })
        .child(body);
    let v_rail = el().key("editor-code-bar").h_full().shrink_by(0.0).clip_y().live_width(&v.size).child(v.thumb::<S>("editor-code-thumb", key));
    let h_rail = el().key("editor-code-hbar").w_full().shrink_by(0.0).clip_x().live_height(&h.size).child(h.thumb::<S>("editor-code-hthumb", key));
    let top = row().key("editor-code-row").w_full().h(0.0).grow(1.0).min_h(0.0).child(port).child(v_rail);
    col().key("editor-code-frame").w_full().h_full().min_h(0.0).fill(background()).child(top).child(h_rail)
}

/// One scroll bar of the code view or of the segmented view: its breadth (0 when the code fits),
/// the thumb length and the thumb offset.
#[derive(Clone)]
pub(crate) struct Bar {
    pub(crate) size: Live<f32>,
    length: Live<f32>,
    at: Live<[f32; 2]>,
    /// The last scroll position, as [`dragged`] reads it.
    pos: Rc<Cell<[f32; 4]>>,
    vertical: bool,
}

impl Bar {
    pub(crate) fn new(vertical: bool) -> Self {
        Bar { size: Live::new(0.0), length: Live::new(0.0), at: Live::new([0.0, 0.0]), pos: Rc::new(Cell::new([0.0; 4])), vertical }
    }

    /// A thumb of `port / (port + max)` of the track, at the scroll ratio.
    pub(crate) fn set(&self, offset: f32, max: f32, port: f32) {
        if max <= 0.5 || port <= 0.0 {
            self.size.set(0.0);
            self.length.set(0.0);
            self.pos.set([0.0; 4]);
            return;
        }
        let thumb = (port * port / (port + max)).max(BAR_MIN).min(port);
        let at = (offset / max).clamp(0.0, 1.0) * (port - thumb);
        self.size.set(BAR_W);
        self.length.set(thumb);
        self.at.set(if self.vertical { [0.0, at] } else { [at, 0.0] });
        self.pos.set([offset, max, port, thumb]);
    }

    /// The thumb. A drag scrolls the view `view` on the axis of this bar.
    pub(crate) fn thumb<S: EditorHost>(&self, key: &'static str, view: &str) -> El {
        let (pos, vertical, view) = (self.pos.clone(), self.vertical, view.to_owned());
        let t = el().key(key).radius(BAR_RADIUS).fill(Color::WHITE.alpha(0.14)).live_offset(&self.at).on_drag(move |_: &mut S, d: &mut Drag, tx: &mut Tx| {
            let delta = if vertical { d.dy } else { d.dx };
            match dragged(&pos, d, delta) {
                Some(y) if vertical => tx.scroll_to_y(view.clone(), y),
                Some(x) => tx.scroll_to_x(view.clone(), x),
                None => {}
            }
        });
        if vertical {
            t.pin(Some(0.0), Some(0.0), Some(0.0), None).live_height(&self.length)
        } else {
            t.pin(Some(0.0), Some(0.0), None, Some(0.0)).live_width(&self.length)
        }
    }
}

/// `scrollEditorToLine`: puts line `line` (1-based) in the middle of the view.
pub fn scroll_to_line(tx: &mut Tx, path: &str, line: usize) {
    tx.scroll_to_instant(scroll_key(path), 0.0, centered(PAD_TOP + (line.max(1) - 1) as f32 * LINE));
}

/// The scroll offset that puts the line at `y` in the middle of the view.
pub(crate) fn centered(y: f32) -> f32 {
    (y - (PORT_H.with(|p| *p.borrow()) - LINE) / 2.0).max(0.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_count() {
        assert_eq!(line_count(""), 1);
        assert_eq!(line_count("a\n"), 2);
        assert_eq!(line_of("a\nb\nc", 2), 2);
        assert_eq!(line_of("a\nb\nc", 99), 3);
    }

    #[test]
    fn guides_follow_the_indent_of_the_file() {
        assert_eq!(indents("a {\n  b {\n\n    c\n  }\n}\n"), (2, vec![0, 1, 1, 2, 1, 0, 0]));
        assert_eq!(indents("/**\n * a\n */\nif x:\n    y\n\nz"), (4, vec![0, 0, 0, 0, 1, 0, 0]));
        assert_eq!(indents("a\n\tb\r\n\r\n\tc"), (4, vec![0, 1, 1, 1]));
        assert_eq!(indents("a\n            b\n                        c"), (12, vec![0, 1, 2]));
        assert_eq!(indents(""), (4, vec![0]));
    }

    #[test]
    fn a_file_name_gives_its_colors() {
        for (path, code) in [("a/b.rs", "fn a() {}"), ("x.go", "func a() {}"), ("Dockerfile", "FROM a"), ("a.py", "def a(): pass"), ("a.tsx", "const a = 1")] {
            assert!(!highlight(language(path), code).is_empty(), "{path}");
        }
        assert!(highlight(language("notes.txt"), "fn a").is_empty());
    }

    #[test]
    fn wide_characters_have_their_room() {
        let text = "\u{4e2d}\u{6587}ab";
        let end = col_x(text, text.len()) - LINE_PAD_X;
        assert!(end > 5.0 * char_w() && end <= longest_line(text) * char_w(), "{end}");
        assert_eq!(longest_line("\u{2705}\u{274c}\u{2b50}\u{2500}"), 7.0);
        assert_eq!(longest_line("\u{fe10}\u{303f}\u{303f}"), 4.0);
        assert_eq!(longest_line("\u{2329}a\u{232a}"), 5.0);
    }
}
