//! The code view: the CodeMirror of `FileEditorPane.tsx` with the `okaidia` theme
//! (`@uiw/codemirror-theme-okaidia`), 13 px mono, line numbers, the active line and bracket match.
//!
//! The rune-kit `CodeEditor` draws the text. The gutter, the active line band and the vertical
//! scroll are this module's, so they have the CodeMirror metrics: the content starts 4 px below
//! the top (`.cm-content` padding), a line is 1.4 x 13 px, a line starts 6 px after the gutter
//! (`.cm-line` padding), and a line number has 5 px on its left and 3 px on its right
//! (`.cm-lineNumbers .cm-gutterElement`).

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;

use icu_properties::{CodePointMapData, props::EastAsianWidth};
use marionette_ui::tokens::{colors, hex};
use rune::{Color, Drag, El, KeyEvent, Live, ScrollPos, ScrollSpec, Tx, col, el, row, text};
use rune_kit::syntax::{Highlight, Highlighter, Paint, Syntax, SyntaxTheme};
use rune_kit::{CodeEditor, Kit};

use crate::views::scroll::dragged;
use crate::{Doc, EditorHost, ext, inline, text_key};

/// `defaultSettingsOkaidia`.
pub fn background() -> Color {
    hex("#272822")
}
fn foreground() -> Color {
    hex("#ffffff")
}
fn gutter_foreground() -> Color {
    hex("#ffffff70")
}
fn line_highlight() -> Color {
    hex("#0000003b")
}
fn selection() -> Color {
    hex("#49483e")
}

/// `fontSize: 13px`.
const FONT: f32 = 13.0;
/// `.cm-scroller { line-height: 1.4 }`.
pub const LINE: f32 = FONT * 1.4;
/// `.cm-content { padding: 4px 0 }`.
const PAD_TOP: f32 = 4.0;
/// rune-kit pads the code pane by 8 px (top) and 10 px (left); CodeMirror by 4 and 6.
const KIT_PAD_Y: f32 = 8.0;
const KIT_PAD_X: f32 = 10.0;
const LINE_PAD_X: f32 = 6.0;
/// `.cm-lineNumbers .cm-gutterElement { padding: 0 3px 0 5px; min-width: 20px }`.
const NUM_PAD_L: f32 = 5.0;
const NUM_PAD_R: f32 = 3.0;
const NUM_MIN_W: f32 = 20.0;
/// The code font. `MONO_STACK` starts with `ui-monospace` and `SFMono-Regular`; Chromium
/// skips the first and finds no face for the second, so CodeMirror draws Menlo (probed on the
/// references: 15.6 device px a character at 2x, against 15.9 for the system SF Mono).
pub(crate) const CODE_FAMILY: rune::Family = rune::Family::Named("Menlo");
/// The advance of Menlo (1233 / 2048 em) plus the body letter spacing that CodeMirror inherits.
fn char_w() -> f32 {
    FONT * 1233.0 / 2048.0 + crate::tracking()
}

/// The React scroll bar (`index.css` `::-webkit-scrollbar`): 7 px, a `#2c3036` thumb, radius 4.
const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
const BAR_MIN: f32 = 18.0;

/// The okaidia token colors (`okaidiaDarkStyle`), on the kinds of the Rune highlighter.
pub fn okaidia() -> SyntaxTheme {
    let pink = hex("#f92672");
    let yellow = hex("#e6db74");
    let purple = hex("#ae81ff");
    let blue = hex("#66d9ef");
    let orange = hex("#fd971f");
    let green = hex("#a6e22e");
    let cyan = hex("#9effff");
    let white = foreground();
    SyntaxTheme::neutral(true)
        .with(Syntax::Keyword, pink)
        .with(Syntax::String, yellow)
        .with(Syntax::Number, purple)
        .with(Syntax::Comment, hex("#8292a2"))
        .with(Syntax::Type, blue)
        .with(Syntax::Function, orange)
        .with(Syntax::Property, green)
        .with(Syntax::Punctuation, white)
        .with(Syntax::Inserted, white)
        .with(Syntax::Deleted, white)
        .with(Syntax::Parameter, orange)
        .with(Syntax::Heading, white)
        .with(Syntax::Link, white)
        .with(Syntax::Operator, white)
        .with(Syntax::Regex, blue)
        .with(Syntax::Attribute, green)
        .with(Syntax::Variable, cyan)
}

/// `getLanguageExtension`: React highlights only these files. Others are plain text.
pub fn language(path: &str) -> Option<&'static str> {
    match ext(path).as_str() {
        "ts" | "mts" | "cts" => Some("typescript"),
        "tsx" => Some("tsx"),
        "js" | "jsx" | "mjs" | "cjs" => Some("javascript"),
        "py" => Some("python"),
        "json" => Some("json"),
        "css" | "scss" => Some("css"),
        "html" | "htm" => Some("html"),
        "md" | "markdown" => Some("markdown"),
        _ => None,
    }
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

/// The rune-kit tokens of the code view: okaidia ink.
fn kit() -> Kit {
    let mut k = Kit::neutral(true);
    k.c.text_base = foreground();
    k.c.text_faint = gutter_foreground();
    k
}

/// The built-in highlight, plus the Lezer `variableName` color on each identifier that no
/// other kind colors: CodeMirror colors every name in a script, the Rune lexers only some.
pub(crate) fn highlight(lang: Option<&str>, code: &str) -> Vec<Highlight> {
    if lang == Some("markdown") {
        return markdown_marks(code);
    }
    let mut out: Vec<Highlight> = BUILTIN.with(|b| b.highlight(lang, code).to_vec());
    if matches!(lang, Some("html" | "css")) {
        return markup_marks(lang == Some("html"), code, out);
    }
    if !matches!(lang, Some("typescript" | "tsx" | "javascript" | "python")) {
        return out;
    }
    let python = lang == Some("python");
    lezer_fixes(python, code, &mut out);
    if !python {
        let mut marks = script_marks(code, &out);
        // Lezer tags the name after `const`, `let` or `var` a definition, whatever its case.
        // The lexer marks a name with a capital first letter as a type (`DEFAULT_PxORT`).
        marks.extend(declared_names(code, &out).into_iter().map(|r| (r, Syntax::Function)));
        out = force(out, marks);
    }
    let mut covered: Vec<(usize, usize)> = out.iter().map(|(r, _)| (r.start, r.end)).collect();
    covered.sort_unstable();
    let inside = |i: usize| {
        let k = covered.partition_point(|(s, _)| *s <= i);
        k > 0 && covered[k - 1].1 > i
    };
    for name in code.split(|c: char| !name_char(c)).filter(|w| !name_at(w).is_empty()) {
        let start = name.as_ptr() as usize - code.as_ptr() as usize;
        if !inside(start) {
            let kind = if python && PY_WORD_OPS.contains(&name) { Syntax::Keyword } else { Syntax::Variable };
            out.push((start..start + name.len(), Paint::Kind(kind)));
        }
    }
    out.sort_by_key(|(r, _)| r.start);
    out
}

/// The Markdown highlight of React: `markdown()` with no code languages, under okaidia. Of the
/// Lezer Markdown tags, okaidia colors only `labelName` (a `name`, `#e6db74`): the info string
/// of a code fence (`CodeInfo`). Headings, emphasis, links, inline code and the fenced code
/// stay plain text. Not done: the label of a link reference definition (`[x]: url`), also a
/// `labelName`.
fn markdown_marks(code: &str) -> Vec<Highlight> {
    let mut out = Vec::new();
    // The fence that is open: its character and its length.
    let mut open: Option<(u8, usize)> = None;
    let mut start = 0;
    for line in code.split_inclusive('\n') {
        let body = line.trim_end_matches(['\n', '\r']);
        let indent = body.len() - body.trim_start_matches(' ').len();
        let rest = &body[indent..];
        let ch = rest.as_bytes().first().copied().unwrap_or(0);
        let run = rest.bytes().take_while(|b| *b == ch).count();
        let fence = indent <= 3 && (ch == b'`' || ch == b'~') && run >= 3;
        match open {
            Some((c, n)) => {
                if fence && ch == c && run >= n && rest[run..].trim().is_empty() {
                    open = None;
                }
            }
            None if fence => {
                let info = &rest[run..];
                // A backtick fence cannot have a backtick in its info string.
                if !(ch == b'`' && info.contains('`')) {
                    open = Some((ch, run));
                    let trimmed = info.trim();
                    if !trimmed.is_empty() {
                        let at = start + indent + run + (info.len() - info.trim_start().len());
                        out.push((at..at + trimmed.len(), Paint::Kind(Syntax::String)));
                    }
                }
            }
            None => {}
        }
        start += line.len();
    }
    out
}

/// Python operators that are words: Lezer tags them `keyword`.
const PY_WORD_OPS: [&str; 5] = ["in", "not", "and", "or", "is"];

/// The Lezer HTML and CSS tags under okaidia, where the Rune lexer differs:
///
/// - `<!doctype ...>` is `documentMeta`: the comment gray.
/// - `<`, `</`, `>` and `/>` of a tag are `angleBracket`: the keyword pink, as the tag name.
/// - In CSS (a `.css` file or a `<style>` block), a number keeps the number color but its
///   unit (`px`, `em`, `%`) is the keyword pink, a keyword value (`solid`) is `atom` (the
///   number color), and a color literal (`#2f5d50`) has no okaidia rule: plain text. The lexer
///   paints `1px solid #9aa5b1` as one number.
/// - A class selector `.box`: the name is `className`, blue; an id selector is plain.
/// - In a `<script>`, a method name after `.` is `propertyName`, not a function.
fn markup_marks(html: bool, code: &str, out: Vec<Highlight>) -> Vec<Highlight> {
    let style = if html { style_blocks(code) } else { Vec::new() };
    let raw = if html { raw_blocks(code) } else { Vec::new() };
    let in_css = |at: usize| !html || style.iter().any(|r| r.contains(&at));
    let in_raw = |at: usize| raw.iter().any(|r| r.contains(&at));
    let mut fixed = Vec::with_capacity(out.len());
    for (r, paint) in out {
        let kind = match paint {
            Paint::Kind(k) => Some(k),
            _ => None,
        };
        let t = &code[r.clone()];
        if html && kind == Some(Syntax::Keyword) && t.starts_with("<!") && !t.starts_with("<!--") {
            fixed.push((r, Paint::Kind(Syntax::Comment)));
        } else if html && kind == Some(Syntax::Punctuation) && !in_raw(r.start) && t.trim_end().chars().all(|c| matches!(c, '<' | '/' | '>')) {
            fixed.push((r, Paint::Kind(Syntax::Keyword)));
        } else if let Some(end) = raw.iter().map(|b| b.end).find(|&e| html && kind == Some(Syntax::Punctuation) && r.start < e && e < r.end) {
            // The lexer joins the last mark of a block with its close tag (`;</`): the part in
            // the block keeps its mark, the `</` is a tag bracket.
            fixed.push((r.start..end, paint));
            fixed.push((end..r.end, Paint::Kind(Syntax::Keyword)));
        } else if html && kind == Some(Syntax::Function) && in_raw(r.start) && r.start > 0 && code.as_bytes()[r.start - 1] == b'.' {
            // In a `<script>`, a method after `.` is `propertyName` in Lezer: okaidia green.
            fixed.push((r, Paint::Kind(Syntax::Property)));
        } else if kind == Some(Syntax::Number) && in_css(r.start) {
            fixed.extend(css_value_marks(code, r));
        } else if kind == Some(Syntax::Attribute) && in_css(r.start) && t.starts_with('.') {
            // A class selector: `.` has no tag, the name is `className` (okaidia's later rule).
            let name = t.trim_end().len();
            fixed.push((r.start + 1..r.start + name, Paint::Kind(Syntax::Type)));
        } else if kind == Some(Syntax::Attribute) && in_css(r.start) && t.starts_with('#') {
            // An id selector is `labelName`: no okaidia rule.
        } else {
            fixed.push((r, paint));
        }
    }
    fixed
}

/// The spans of one CSS value that the lexer painted as a number: each number, then its unit.
fn css_value_marks(code: &str, r: std::ops::Range<usize>) -> Vec<Highlight> {
    let b = code.as_bytes();
    let mut marks = Vec::new();
    let mut i = r.start;
    while i < r.end {
        let c = b[i];
        if c == b'#' {
            // A color literal: no okaidia rule.
            i += 1;
            while i < r.end && b[i].is_ascii_alphanumeric() {
                i += 1;
            }
        } else if c.is_ascii_digit() || ((c == b'.' || c == b'-' || c == b'+') && b.get(i + 1).is_some_and(|n| n.is_ascii_digit() || *n == b'.')) {
            let start = i;
            i += 1;
            while i < r.end && (b[i].is_ascii_digit() || b[i] == b'.') {
                i += 1;
            }
            marks.push((start..i, Paint::Kind(Syntax::Number)));
            let unit = i;
            while i < r.end && (b[i].is_ascii_alphabetic() || b[i] == b'%') {
                i += 1;
            }
            if i > unit {
                marks.push((unit..i, Paint::Kind(Syntax::Keyword)));
            }
        } else if c.is_ascii_alphabetic() {
            // A keyword value (`solid`, `sans-serif`) is `atom`: the number color.
            let start = i;
            while i < r.end && (b[i].is_ascii_alphanumeric() || b[i] == b'-') {
                i += 1;
            }
            marks.push((start..i, Paint::Kind(Syntax::Number)));
        } else {
            i += 1;
        }
    }
    marks
}

/// The contents of each `<tag ...>...</tag>` of `name` in an HTML text.
fn blocks(code: &str, name: &str) -> Vec<std::ops::Range<usize>> {
    let lower = code.to_ascii_lowercase();
    let (open, close) = (format!("<{name}"), format!("</{name}"));
    let mut out = Vec::new();
    let mut at = 0;
    while let Some(o) = lower[at..].find(&open).map(|o| o + at) {
        let Some(gt) = lower[o..].find('>').map(|g| g + o + 1) else { break };
        let end = lower[gt..].find(&close).map_or(code.len(), |c| c + gt);
        out.push(gt..end);
        at = end;
    }
    out
}

fn style_blocks(code: &str) -> Vec<std::ops::Range<usize>> {
    blocks(code, "style")
}

/// The contents of `<style>` and `<script>`: their `<` and `>` are not tag brackets.
fn raw_blocks(code: &str) -> Vec<std::ops::Range<usize>> {
    let mut out = blocks(code, "style");
    out.extend(blocks(code, "script"));
    out
}

/// A character of a name in the Lezer grammars of JavaScript and Python: an ASCII letter, a digit,
/// `_`, `$`, or a character after U+00A0 that is no space.
fn name_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_' || c == '$' || (c > '\u{a0}' && c != '\u{feff}' && !c.is_whitespace())
}

/// The name at the start of `text`, or an empty text.
fn name_at(text: &str) -> &str {
    if text.starts_with(|c: char| c.is_ascii_digit()) {
        return "";
    }
    &text[..text.find(|c: char| !name_char(c)).unwrap_or(text.len())]
}

/// Places where the Rune lexers and the Lezer tags differ in a script:
/// - The Rune lexers paint the `:` after a parameter or a property name. Lezer gives it no tag
///   (text color).
/// - The Rune lexers paint an all-caps name as a constant. Lezer has no such tag: the name is a
///   `variableName`, or `definition(variableName)` after `const`, `let` or `var`.
/// - A Rune lexer can paint a keyword inside a longer name (`ximport`). Lezer reads the name.
/// - Python: Lezer tags a class or a parameter name as `variableName`, a call as
///   `function(variableName)`, and only a class definition as `definition(className)`.
fn lezer_fixes(python: bool, code: &str, out: &mut [Highlight]) {
    let statements = if python { Vec::new() } else { statements(code) };
    let statement = |at: usize| &statements[statements.partition_point(|s| s.start <= at) - 1];
    for (r, paint) in out.iter_mut() {
        let kind = match paint {
            Paint::Kind(k) => *k,
            _ => continue,
        };
        if matches!(kind, Syntax::String | Syntax::Comment | Syntax::Regex) {
            continue;
        }
        // A span holds its trailing blanks: read the word without them.
        let t = code[r.clone()].trim_end();
        if t.len() > 1 && t.ends_with(':') {
            r.end = r.start + t.len() - 1;
            continue;
        }
        // The `:` of a type annotation: no tag in Lezer.
        if t == ":" {
            *paint = Paint::Kind(Syntax::Punctuation);
            continue;
        }
        // A property name before `:` or `?:` declares it: `definition(propertyName)`. After a `.`
        // it is a member (`a ? o.p : 1`). A `.` on the line before can be the end of a comment.
        if !python && kind == Syntax::Property {
            let rest = code[r.end..].trim_start();
            let member = code[..r.start].trim_end_matches([' ', '\t', '#']).ends_with('.');
            if !member && (rest.starts_with(':') || rest.starts_with("?:")) {
                *paint = Paint::Kind(Syntax::Function);
            }
            continue;
        }
        let end = r.start + t.len();
        let word = &code[r.start..end];
        if name_at(word).is_empty() {
            continue;
        }
        let glued = code[..r.start].ends_with(name_char) || code[end..].starts_with(name_char);
        if glued {
            *paint = Paint::Kind(Syntax::Variable);
            continue;
        }
        // `from` is a keyword only in an import or export statement. Elsewhere Lezer reads it as
        // a name, as on a line that starts `ximport`.
        if !python && word == "from" && !matches!(statement(r.start).head, "import" | "export") {
            *paint = Paint::Kind(Syntax::Variable);
            continue;
        }
        // A name that an import statement brings in, before its `from`: Lezer tags it
        // `definition(variableName)`.
        if !python && matches!(kind, Syntax::Variable | Syntax::Type) && r.start < statement(r.start).names_end {
            *paint = Paint::Kind(Syntax::Function);
            continue;
        }
        if python && PY_WORD_OPS.contains(&word) {
            *paint = Paint::Kind(Syntax::Keyword);
            continue;
        }
        let constant = matches!(word, "true" | "false" | "null" | "True" | "False" | "None");
        if matches!(kind, Syntax::Number | Syntax::Variable) && !constant && !python {
            *paint = Paint::Kind(Syntax::Variable);
            continue;
        }
        if python && !constant && matches!(kind, Syntax::Type | Syntax::Parameter | Syntax::Number) {
            let call = code[end..].starts_with('(');
            // The word before the name, on the same line.
            let before = code[..r.start].trim_end_matches([' ', '\t']);
            let class = before.rsplit(|c: char| !(c.is_alphanumeric() || c == '_')).next() == Some("class");
            *paint = Paint::Kind(if class {
                Syntax::Type
            } else if call {
                Syntax::Function
            } else {
                Syntax::Variable
            });
        }
    }
}

/// One statement of a script, up to the start of the next one.
struct Statement<'a> {
    start: usize,
    /// Its first word.
    head: &'a str,
    /// In an import, the end of its last `from`, or of the statement. Else 0.
    names_end: usize,
}

/// The statements of a script. A statement starts on a line that has no indent and does not start
/// with `}`, `)` or `,` (the end of a list that wraps). An empty line starts none.
fn statements(code: &str) -> Vec<Statement<'_>> {
    let wraps = |i: usize| matches!(code.as_bytes().get(i), Some(b' ' | b'\t' | b'}' | b')' | b',' | b'\r' | b'\n'));
    let mut starts = vec![0];
    starts.extend(code.match_indices('\n').map(|(i, _)| i + 1).filter(|&i| !wraps(i)));
    let mut out = Vec::with_capacity(starts.len());
    for (k, &start) in starts.iter().enumerate() {
        let end = starts.get(k + 1).copied().unwrap_or(code.len());
        let body = &code[start..end];
        let head = name_at(body);
        // `import(...)` and `import.meta` are values.
        let names_end = if head == "import" && !body[head.len()..].trim_start().starts_with(['(', '.']) {
            // A `from` in a comment or a string is no keyword.
            let spans = BUILTIN.with(|b| b.highlight(Some("typescript"), body).to_vec());
            let quoted = |i: usize| spans.iter().any(|(r, p)| r.contains(&i) && matches!(p, Paint::Kind(Syntax::Comment | Syntax::String)));
            let words = body.split(|c: char| !name_char(c)).filter(|w| *w == "from").map(|w| w.as_ptr() as usize - body.as_ptr() as usize);
            words.filter(|&i| !quoted(i)).last().map_or(end, |i| start + i + "from".len())
        } else {
            0
        };
        out.push(Statement { start, head, names_end });
    }
    out
}

/// The Lezer tags that a token span of the Rune lexer cannot give, in a script with JSX (React
/// opens each `.ts`, `.tsx`, `.js` and `.jsx` file with `javascript({ jsx: true, typescript: true })`):
/// - the `<`, `</`, `>` and `/>` of a JSX tag: `angleBracket` inside a tag, pink in okaidia;
/// - the `${` and `}` of a template interpolation: no tag of their own, so the string color.
///
/// `spans` gives the regular expressions: a quote in one starts no string.
fn script_marks(code: &str, spans: &[Highlight]) -> Vec<(std::ops::Range<usize>, Syntax)> {
    /// What is open around a place of the code.
    enum Open {
        Brace,
        /// A `${` of a template.
        Hole,
        Template,
        /// A JSX tag up to its `>`. `text`: its text and its close tag follow. `args`: the count of
        /// its open type arguments (`<List<T>`).
        Tag { text: bool, args: usize },
        /// The text between a tag and its close tag.
        Text,
    }
    let b = code.as_bytes();
    // The last close tag of each name. A `<T>` with no close tag after it is a type parameter.
    let closes: HashMap<&str, usize> = code.match_indices("</").map(|(i, _)| (tag_name(&code[i + 2..]), i)).collect();
    let regexes: HashMap<usize, usize> = spans.iter().filter(|(_, p)| *p == Paint::Kind(Syntax::Regex)).map(|(r, _)| (r.start, r.end)).collect();
    let mut marks = Vec::new();
    let mut open: Vec<Open> = Vec::new();
    let mut i = 0;
    while i < b.len() {
        let c = b[i];
        let next = b.get(i + 1).copied();
        let in_text = matches!(open.last(), Some(Open::Text));
        match open.last_mut() {
            Some(Open::Template) => match c {
                b'\\' => i += 1,
                b'`' => {
                    open.pop();
                }
                b'$' if next == Some(b'{') => {
                    marks.push((i..i + 2, Syntax::String));
                    open.push(Open::Hole);
                    i += 1;
                }
                _ => {}
            },
            Some(Open::Tag { text, args }) => match c {
                b'/' if matches!(next, Some(b'/' | b'*')) => i = comment_end(code, i),
                // The value of an attribute has no escapes and can have more than one line.
                b'"' | b'\'' => i += code[i + 1..].find(c as char).map_or(0, |n| n + 1),
                b'{' => open.push(Open::Brace),
                b'<' if code[..i].ends_with(name_char) => *args += 1,
                b'<' => {
                    // The open one is no tag: read this `<` again without it.
                    open.pop();
                    continue;
                }
                b'>' if *args > 0 => *args -= usize::from(b[i - 1] != b'='),
                b'>' => {
                    // The `/` of `</>` is a part of the mark before.
                    let empty = b[i - 1] == b'/' && marks.last().is_some_and(|(r, _)| r.end < i);
                    let text = *text && !empty;
                    marks.push((i - usize::from(empty)..i + 1, Syntax::Keyword));
                    open.pop();
                    if text {
                        open.push(Open::Text);
                    }
                }
                _ => {}
            },
            _ => match c {
                b'{' => open.push(Open::Brace),
                b'<' if tag_follows(code, i) && (in_text || no_value_before(code, i)) => {
                    let close = next == Some(b'/');
                    if close && in_text {
                        open.pop();
                    }
                    let text = !close && closes.get(tag_name(&code[i + 1..])).is_some_and(|&at| at > i);
                    open.push(Open::Tag { text, args: 0 });
                    marks.push((i..i + 1 + usize::from(close), Syntax::Keyword));
                    i += usize::from(close);
                }
                // Quotes, comments and `}` are only text here.
                _ if in_text => {}
                b'/' if matches!(next, Some(b'/' | b'*')) => i = comment_end(code, i),
                b'/' => i = regexes.get(&i).map_or(i, |end| end - 1),
                b'"' | b'\'' => i = string_end(b, i),
                b'`' => open.push(Open::Template),
                b'}' => {
                    if let Some(Open::Hole) = open.pop() {
                        marks.push((i..i + 1, Syntax::String));
                    }
                }
                _ => {}
            },
        }
        i += 1;
    }
    marks
}

/// The name of a JSX tag (`a`, `my-tag`, `Menu.Item`) at the start of `text`. A fragment has none.
fn tag_name(text: &str) -> &str {
    let text = text.trim_start();
    &text[..text.find(|c: char| !(name_char(c) || matches!(c, '-' | '.' | ':'))).unwrap_or(text.len())]
}

/// The index of the last byte of the comment that starts at `i`, or the end of the code.
fn comment_end(code: &str, i: usize) -> usize {
    let close = if code[i..].starts_with("//") { "\n" } else { "*/" };
    code[i + 2..].find(close).map_or(code.len(), |n| i + 1 + n + close.len())
}

/// The index of the closing quote of the string that starts at `i` (or the end of its line).
fn string_end(b: &[u8], i: usize) -> usize {
    let q = b[i];
    let mut j = i + 1;
    while j < b.len() && b[j] != q && b[j] != b'\n' {
        if b[j] == b'\\' {
            j += 1;
        }
        j += 1;
    }
    j.min(b.len().saturating_sub(1))
}

/// True when a name, `>` or `/` follows the `<` at `i`.
fn tag_follows(code: &str, i: usize) -> bool {
    let rest = &code[i + 1..];
    rest.starts_with(['>', '/']) || !name_at(rest).is_empty()
}

/// True when no value comes before the `<` at `i`. A value (a name, `)` or `]`) makes it a
/// comparison or a type argument, not a JSX tag.
fn no_value_before(code: &str, i: usize) -> bool {
    let before = code[..i].trim_end();
    if let Some(head) = before.strip_suffix("return")
        && !head.ends_with(name_char)
        && !head.ends_with('.')
    {
        return true;
    }
    match before.bytes().last() {
        None => true,
        Some(p) => b"(=,?:{[&|;>}".contains(&p),
    }
}

/// Paints `marks` over `spans`: a span inside a mark goes, a span across an edge keeps its part
/// outside the mark.
fn force(spans: Vec<Highlight>, mut marks: Vec<(std::ops::Range<usize>, Syntax)>) -> Vec<Highlight> {
    marks.sort_by_key(|(r, _)| r.start);
    // Where two marks meet, the later one wins.
    for k in 1..marks.len() {
        marks[k - 1].0.end = marks[k - 1].0.end.min(marks[k].0.start);
    }
    let mut out = Vec::with_capacity(spans.len() + marks.len());
    for (s, p) in spans {
        let mut at = s.start;
        let first = marks.partition_point(|(r, _)| r.end <= s.start);
        for (r, _) in marks[first..].iter().take_while(|(r, _)| r.start < s.end) {
            if at < r.start {
                out.push((at..r.start, p));
            }
            at = r.end;
        }
        if at < s.end {
            out.push((at..s.end, p));
        }
    }
    out.extend(marks.into_iter().map(|(r, kind)| (r, Paint::Kind(kind))));
    out
}

/// The ranges of the names directly after `const`, `let` or `var`: Lezer tags them
/// `definition(variableName)`, which okaidia paints orange. The word must be a keyword in `spans`,
/// so a comment, a string or the text of a tag declares nothing.
fn declared_names(code: &str, spans: &[Highlight]) -> Vec<std::ops::Range<usize>> {
    let mut out = Vec::new();
    for (k, (r, _)) in spans.iter().enumerate().filter(|(_, (_, p))| *p == Paint::Kind(Syntax::Keyword)) {
        // One span can hold more than one keyword (`export const `).
        for word in code[r.clone()].split(|c: char| !name_char(c)).filter(|w| matches!(*w, "const" | "let" | "var")) {
            let at = word.as_ptr() as usize - code.as_ptr() as usize;
            // The code before the word, with no comment at its end.
            let mut before = code[..at].trim_end();
            for (c, p) in spans[..k].iter().rev().skip_while(|(c, _)| c.start >= before.len()) {
                if *p != Paint::Kind(Syntax::Comment) || c.end < before.len() {
                    break;
                }
                before = code[..c.start].trim_end();
            }
            // `x as const` and the type parameter `<const T>` declare nothing.
            if before.ends_with(['<', ',']) || before.strip_suffix("as").is_some_and(|head| !head.ends_with(name_char)) {
                continue;
            }
            let after = at + word.len();
            let rest = code[after..].trim_start();
            let name = name_at(rest);
            if !name.is_empty() && name != "enum" {
                let start = code.len() - rest.len();
                out.push(start..start + name.len());
            }
        }
    }
    out
}

/// The number of lines of `text`, as CodeMirror counts them (a trailing newline starts one).
pub(crate) fn line_count(text: &str) -> usize {
    text.bytes().filter(|b| *b == b'\n').count() + 1
}

/// The 1-based line of a byte offset.
fn line_of(text: &str, at: usize) -> usize {
    text.as_bytes()[..at.min(text.len())].iter().filter(|b| **b == b'\n').count() + 1
}

/// The width of the line-number gutter: the digits of `maxLineNumber` (9, 99, 999, ...).
fn gutter_width(lines: usize) -> f32 {
    let mut last = 9usize;
    let mut digits = 1;
    while last < lines {
        last = last * 10 + 9;
        digits += 1;
    }
    (NUM_PAD_L + NUM_PAD_R + digits as f32 * char_w()).max(NUM_MIN_W)
}

fn code_style() -> rune::TextStyle {
    rune::TextStyle::new(FONT, 400.0).family(CODE_FAMILY).lh(LINE).tracking(crate::tracking())
}

/// The line numbers of `lines`. Only the rows in view are built.
pub(crate) fn gutter_numbers<S: EditorHost>(key: impl Into<String>, lines: std::ops::Range<usize>, width: f32) -> El {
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
                row()
                    .w_full()
                    .h(LINE)
                    .pl(NUM_PAD_L)
                    .pr(NUM_PAD_R)
                    .justify_end()
                    .child(text((first + i).to_string()).font(code_style()).color(gutter_foreground()))
            },
        )
        .virtual_rows_version((lines.start, lines.end))
        .virtual_overscan(0.5, 0.25)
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

    let numbers = gutter_numbers::<S>("editor-gutter-numbers", 1..lines + 1, gutter_w).pt(PAD_TOP);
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
    let mut editor = CodeEditor::new(edit)
        .label(path.clone())
        .plain()
        .style(code_style())
        .line_numbers(false)
        .highlight_active_line(false)
        // React shows the match only while CodeMirror has focus (an unfocused view draws
        // no selection head).
        .highlight_matching_brackets(edit.focused)
        .syntax_theme(okaidia())
        .highlight_with(highlight)
        .language_opt(language(&path).map(str::to_owned))
        .read_only(read_only)
        .caret_color(foreground())
        .selection_color(selection())
        .rows(1)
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
    editor = inline::decorate(s, &path, editor);
    let code = KIT.with(|k| editor.build(k));

    // `.cm-content`: as wide as the longest line plus the line padding, at least the view.
    let text_w = LINE_PAD_X + LINE_PAD_R + longest_line(&edit.text) * char_w();
    let content = el()
        .key("editor-code-content")
        .w(text_w)
        .min_w(text_w)
        .grow(1.0)
        .h(content_h)
        // The field paints its selection only while it has the focus.
        .children(if edit.focused { Vec::new() } else { selection_rects(&edit.text, edit.anchor, edit.focus) })
        .child(el().key("editor-active-line").pin(Some(0.0), Some(band_y), Some(0.0), None).h(LINE).fill(line_highlight()))
        .child(el().key("editor-code").pin(Some(LINE_PAD_X - KIT_PAD_X), Some(PAD_TOP - KIT_PAD_Y), Some(0.0), None).child(code))
        .children(head_caret(&edit.text, edit.anchor, edit.focus, edit.focused && !read_only));
    // The gutter stays at the left edge when the code scrolls sideways (`.cm-gutters` is sticky).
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

/// `.cm-selectionBackground` of the range: its first line, one box for the lines inside, its last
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
        el().key(key).pin(Some(x), Some(y), right, None).h(lines as f32 * LINE).fill(selection())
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

/// `.cm-cursor`: CodeMirror keeps the caret at the head of a selection (`border-left: 1.2px`,
/// `margin-left: -0.6px`). The field draws its caret only for an empty selection, so a
/// selection gets this one.
fn head_caret(text: &str, anchor: usize, focus: usize, shown: bool) -> Option<El> {
    if !shown || anchor == focus {
        return None;
    }
    let x = col_x(text, focus) - 0.6;
    let y = PAD_TOP + (line_of(text, focus) - 1) as f32 * LINE;
    Some(el().key("editor-head-caret").pin(Some(x), Some(y), None, None).w(1.2).h(LINE).fill(foreground()))
}

/// `.cm-line { padding: 0 2px 0 6px }`: the right padding.
const LINE_PAD_R: f32 = 2.0;

/// The columns of the longest line, an estimate that measures no glyph. A tab counts as 4
/// (`tabSize`). A character that Unicode calls wide (Chinese, Japanese, Korean, emoji) counts as 2.
pub(crate) fn longest_line(text: &str) -> f32 {
    let widths = CodePointMapData::<EastAsianWidth>::new();
    let cols = |c: char| match c {
        '\t' => 4,
        // A pictograph that is not an emoji by default can also have a wide glyph.
        '\u{1f000}'..='\u{1faff}' => 2,
        c if !c.is_ascii() && matches!(widths.get(c), EastAsianWidth::Wide | EastAsianWidth::Fullwidth) => 2,
        _ => 1,
    };
    text.split('\n').map(|l| l.chars().map(cols).sum::<usize>()).max().unwrap_or(0) as f32
}

/// `.cm-scroller`: the vertical scroll with the React scroll bar.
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

    /// `::-webkit-scrollbar`: a thumb of `port / (port + max)` of the track, at the scroll ratio.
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
        let t = el().key(key).radius(BAR_RADIUS).fill(colors().edge).live_offset(&self.at).on_drag(move |_: &mut S, d: &mut Drag, tx: &mut Tx| {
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
    fn gutter_fits_the_digits_of_max_line_number() {
        assert_eq!(gutter_width(1), 20.0);
        assert_eq!(gutter_width(9), 20.0);
        assert_eq!(gutter_width(10), NUM_PAD_L + NUM_PAD_R + 2.0 * char_w());
        assert_eq!(gutter_width(100), NUM_PAD_L + NUM_PAD_R + 3.0 * char_w());
    }

    #[test]
    fn lines_count_as_codemirror_counts_them() {
        assert_eq!(line_count(""), 1);
        assert_eq!(line_count("a\n"), 2);
        assert_eq!(line_of("a\nb\nc", 2), 2);
        assert_eq!(line_of("a\nb\nc", 99), 3);
    }

    #[test]
    fn spans_follow_the_lezer_tags() {
        let kind = |lang: &str, code: &str, word: &str| {
            let at = code.find(word).expect("word");
            highlight(Some(lang), code).into_iter().find(|(r, _)| r.contains(&at)).map(|(_, p)| p)
        };
        let py = "from x import y\ndef f(self, a: int) -> None:\n    return a in Path(b)\n";
        assert_eq!(kind("python", py, "from"), Some(Paint::Kind(Syntax::Keyword)));
        assert_eq!(kind("python", py, "self"), Some(Paint::Kind(Syntax::Variable)));
        assert_eq!(kind("python", py, "int"), Some(Paint::Kind(Syntax::Variable)));
        assert_eq!(kind("python", py, "None"), Some(Paint::Kind(Syntax::Number)));
        assert_eq!(kind("python", py, " in ").map(|_| ()), Some(()));
        assert_eq!(kind("python", py, "in P"), Some(Paint::Kind(Syntax::Keyword)));
        assert_eq!(kind("python", py, "Path"), Some(Paint::Kind(Syntax::Function)));
        assert_eq!(kind("python", "x = subclass\nPoint(1)\n", "Point"), Some(Paint::Kind(Syntax::Function)));
        assert_eq!(kind("python", "# my class\nPoint(1)\n", "Point"), Some(Paint::Kind(Syntax::Function)));
        assert_eq!(kind("python", "class Point:\n    pass\n", "Point"), Some(Paint::Kind(Syntax::Type)));
        let ts = "const MAX = 1;\nlet y = MAX;\nfunction f(a: string) {}\n";
        assert_eq!(kind("typescript", ts, "MAX"), Some(Paint::Kind(Syntax::Function)));
        assert_eq!(kind("typescript", ts, "MAX;"), Some(Paint::Kind(Syntax::Variable)));
        assert_eq!(kind("typescript", ts, "y ="), Some(Paint::Kind(Syntax::Function)));
        assert_eq!(kind("typescript", ts, ": string"), Some(Paint::Kind(Syntax::Punctuation)));
        let jsx = "function S() {\n  return <div className=\"s\" />;\n}\nlet p: Promise<string>;\n";
        assert_eq!(kind("tsx", jsx, "<div"), Some(Paint::Kind(Syntax::Keyword)));
        assert_eq!(kind("tsx", jsx, "/>"), Some(Paint::Kind(Syntax::Keyword)));
        assert_ne!(kind("tsx", jsx, "<string"), Some(Paint::Kind(Syntax::Keyword)));
        let tpl = "log(`on ${port}`);\n";
        assert_eq!(kind("typescript", tpl, "${"), Some(Paint::Kind(Syntax::String)));
        assert_eq!(kind("typescript", tpl, "}`"), Some(Paint::Kind(Syntax::String)));
        let from = "ximport { a } from \"b\";\nimport {\n  c,\n} from \"d\";\n";
        assert_eq!(kind("typescript", from, "from \"b"), Some(Paint::Kind(Syntax::Variable)));
        assert_eq!(kind("typescript", from, "a }"), Some(Paint::Kind(Syntax::Variable)));
        assert_eq!(kind("typescript", from, "c,"), Some(Paint::Kind(Syntax::Function)));
        assert_eq!(kind("typescript", "import { x, type T } from \"y\";\n", "T }"), Some(Paint::Kind(Syntax::Function)));
        assert_eq!(kind("typescript", from, "from \"d"), Some(Paint::Kind(Syntax::Keyword)));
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

    #[test]
    fn plain_names_get_the_variable_color() {
        let hs = highlight(Some("typescript"), "const a = foo(bar);");
        let at = |i: usize| hs.iter().find(|(r, _)| r.contains(&i)).map(|(_, p)| *p);
        assert_eq!(at(14), Some(Paint::Kind(Syntax::Variable)));
        assert!(highlight(None, "foo = bar").is_empty());
    }

    #[test]
    fn a_declared_name_is_a_definition_whatever_its_case() {
        let code = "const DEFAULT_PxORT = 8080;\nlet Foo = DEFAULT_PxORT;\n";
        let hs = highlight(Some("typescript"), code);
        let kind = |w: &str| {
            let at = code.find(w).unwrap();
            hs.iter().find(|(r, _)| r.start == at).map(|(_, p)| *p)
        };
        assert_eq!(kind("DEFAULT_PxORT"), Some(Paint::Kind(Syntax::Function)));
        assert_eq!(kind("Foo"), Some(Paint::Kind(Syntax::Function)));
        for code in ["use_it(m);\nimport(\"x\").then((m) => m);", "const a = b as const\nfoo()"] {
            let names = declared_names(code, &highlight(Some("typescript"), code));
            assert!(names.iter().all(|r| &code[r.clone()] == "a"), "{code}");
        }
        assert_eq!(declared_names("// as\nconst x = 1", &highlight(Some("typescript"), "// as\nconst x = 1")), vec![12..13]);
        let ts = |code: &str| declared_names(code, &highlight(Some("typescript"), code)).len();
        assert_eq!([ts("function f<const T, const U>(x: T) {}"), ts("// a,\nconst x = 1"), ts("a /* , */; const x = 1"), ts("x as /* y */ const")], [0, 1, 1, 0]);
        assert_eq!(statements("import {\n  // from b\n  a,\n} from './from';")[0].names_end, 32);
        assert_eq!(statements("import {\n\n  a,\n} from 'x';").len(), 1);
        assert_eq!(statements("import(\"x\").then(use_it)")[0].names_end, 0);
        assert!(!no_value_before("a.return <b", 9) && no_value_before("return <b", 7));
        let from = highlight(Some("typescript"), "const from = 1;");
        assert!(from.contains(&(6..10, Paint::Kind(Syntax::Function))), "{from:?}");
    }

    #[test]
    fn a_word_in_a_comment_or_a_string_declares_nothing() {
        for code in ["// const x\ny;", "// my const\nx;", "f('const x');"] {
            let at = code.find('x').unwrap();
            let hs = highlight(Some("typescript"), code);
            assert!(!hs.iter().any(|(r, p)| r.contains(&at) && *p == Paint::Kind(Syntax::Function)), "{code}: {hs:?}");
        }
    }

    #[test]
    fn a_name_can_have_letters_that_are_not_ascii() {
        for (lang, code, name, kind) in [
            ("typescript", "const café = 1;", "café", Syntax::Function),
            ("typescript", "let π = 1;", "π", Syntax::Function),
            ("typescript", "f(cafe\u{301}Bar);", "cafe\u{301}Bar", Syntax::Variable),
            ("typescript", "f(Éa, 1);", "Éa", Syntax::Variable),
            ("python", "naïve = 1", "naïve", Syntax::Variable),
            ("typescript", "const\u{3000}a = 1;", "a", Syntax::Function),
        ] {
            let at = code.rfind(name).unwrap();
            let hs = highlight(Some(lang), code);
            let whole = |r: &std::ops::Range<usize>| r.start == at && r.end >= at + name.len();
            assert!(hs.iter().any(|(r, p)| whole(r) && *p == Paint::Kind(kind)), "{code}: {hs:?}");
        }
    }

    #[test]
    fn a_member_before_a_colon_is_no_definition() {
        let kind = |code: &str, at: usize| highlight(Some("typescript"), code).into_iter().find(|(r, _)| r.contains(&at)).map(|(_, p)| p);
        assert_eq!(kind("a ? o.p : 1", 6), Some(Paint::Kind(Syntax::Property)));
        let code = "type T = {\n  // The name.\n  p: string;\n};\n";
        assert_eq!(kind(code, code.find("p:").unwrap()), Some(Paint::Kind(Syntax::Function)));
    }

    #[test]
    fn a_quote_in_the_text_of_a_tag_starts_no_string() {
        let marks = |code: &str| {
            let mut m = script_marks(code, &BUILTIN.with(|b| b.highlight(Some("tsx"), code).to_vec()));
            m.sort_by_key(|(r, _)| r.start);
            m.into_iter().map(|(r, _)| code[r].to_owned()).collect::<Vec<_>>().join(" ")
        };
        assert_eq!(marks("a = <p>Don't stop</p>;"), "< > </ >");
        assert_eq!(marks("a = <><b x='\\' y=\"\n\"/>`don't {f('}', `${x}`)} <i>\"</i></>;"), "< > < /> ${ } < > </ > </ >");
        assert_eq!(marks("a = <L<() => T> i={<b/>}>it's</L>;"), "< < /> > </ >");
        // A type parameter has no text.
        assert_eq!(marks("f = <T,>(a: T) => 'x'; g = `${a}`;"), "< > ${ }");
        assert_eq!(marks("a = /['\"`]/; b = <i>x</i>;"), "< > </ >");
        assert_eq!(marks("a = <p"), "<");
    }

    #[test]
    fn html_and_css_follow_the_okaidia_tags() {
        let code = "<!doctype html>\n<p class=\"a\">x</p><br/>\n<style>\n h1 { margin: 26px 0; color: #2f5d50; width: 1.5em; }\n</style>\n";
        let marks = highlight(Some("html"), code);
        let kind = |text: &str| {
            let at = code.find(text).unwrap();
            marks.iter().find(|(r, _)| r.start == at && r.end == at + text.len()).map(|(_, p)| *p)
        };
        assert_eq!(kind("<!doctype html>"), Some(Paint::Kind(Syntax::Comment)));
        assert_eq!(kind("/>"), Some(Paint::Kind(Syntax::Keyword)));
        assert_eq!(kind("26"), Some(Paint::Kind(Syntax::Number)));
        assert_eq!(kind("px"), Some(Paint::Kind(Syntax::Keyword)));
        assert_eq!(kind("em"), Some(Paint::Kind(Syntax::Keyword)));
        assert_eq!(kind("1.5"), Some(Paint::Kind(Syntax::Number)));
        let js = "<script>document.getElementById(\"a\");</script>";
        let jm = highlight(Some("html"), js);
        let at = js.find("getElementById").unwrap();
        assert!(jm.iter().any(|(r, p)| r.start == at && *p == Paint::Kind(Syntax::Property)), "{jm:?}");
        let close = js.find("</").unwrap();
        assert!(jm.iter().any(|(r, p)| *r == (close..close + 2) && *p == Paint::Kind(Syntax::Keyword)), "the `</` of `;</script>` is a tag bracket: {jm:?}");
        let hex = code.find('#').unwrap();
        assert!(!marks.iter().any(|(r, _)| r.contains(&hex)), "a color literal stays plain");
        let css = ".box { border: 1px solid #9aa5b1; font-family: Helvetica, sans-serif; }";
        let marks = highlight(Some("css"), css);
        let kind = |text: &str| {
            let at = css.find(text).unwrap();
            marks.iter().find(|(r, _)| r.start == at && r.end == at + text.len()).map(|(_, p)| *p)
        };
        assert_eq!(kind("box"), Some(Paint::Kind(Syntax::Type)));
        assert_eq!(kind("solid"), Some(Paint::Kind(Syntax::Number)));
        assert_eq!(kind("sans-serif"), Some(Paint::Kind(Syntax::Number)));
        assert_eq!(kind("px"), Some(Paint::Kind(Syntax::Keyword)));
        let hex = css.find('#').unwrap();
        assert!(!marks.iter().any(|(r, _)| r.contains(&hex)), "a color literal stays plain");
    }

    #[test]
    fn markdown_colors_only_the_fence_info() {
        let md = "# Title\n\nSee [x](https://a.b) and `code`.\n\n```ts\nconst a = 1;\n```\n\n  ~~~~ py run\nx\n~~~~\n";
        let hs = highlight(Some("markdown"), md);
        let words: Vec<&str> = hs.iter().map(|(r, _)| &md[r.clone()]).collect();
        assert_eq!(words, ["ts", "py run"]);
        assert!(hs.iter().all(|(_, p)| *p == Paint::Kind(Syntax::String)));
        // A closing fence has no info, and text inside a fence is not a new fence.
        assert!(highlight(Some("markdown"), "```\n```js\n```\n").is_empty());
    }
}
