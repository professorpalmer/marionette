//! The Markdown preview: `h-full overflow-auto px-6 py-4 text-txt` around `ReactMarkdown` with
//! the component classes of `FileEditorPane.tsx`.
//!
//! This module splits the document into its top-level blocks and draws each block with the
//! margins of its React class, collapsed as CSS collapses sibling margins. rune-kit `Markdown`
//! draws the text inside a block (emphasis, inline code, links, list items), so the h1 rule, the
//! 1 px `hr` and the italic quote come out as React draws them.

use std::borrow::Cow;
use std::cell::RefCell;
use std::collections::HashMap;

use marionette_ui::Action;
use marionette_ui::tokens::{colors, rem};
use pulldown_cmark::{Event, Options, Parser, Tag, TagEnd};
use rune::{Color, El, Live, TextStyle, Tx, col, el, text};
use rune_kit::{Markdown, MarkdownStyle};

use super::scroll;
use crate::{EditorHost, mono, ui};

/// A top-level block of the document.
#[derive(Clone, Debug, PartialEq)]
enum Block {
    /// A heading: its level and its inline text.
    Heading(u8, String),
    Para(String),
    /// A list, as its Markdown source.
    List(String),
    /// A block quote, without its `>` marks.
    Quote(String),
    /// A fenced or indented code block: its text.
    Code(String),
    Rule,
}

/// Only spaces and tabs. A no-break space is text.
const BLANK: [char; 2] = [' ', '\t'];

/// The text of a heading: with no `#` marks, or with no line of `=` or `-` below it.
fn heading_text(src: &str) -> String {
    let src = src.trim_end_matches('\n');
    if let Some((lines, _)) = src.rsplit_once('\n') {
        return unindent(lines);
    }
    let t = src.trim_start_matches(BLANK).trim_start_matches('#').trim_matches(BLANK);
    // A closing run of `#` goes, but only after a space (`# C#` keeps it).
    let cut = t.trim_end_matches('#');
    if cut.is_empty() || cut.ends_with(BLANK) { cut.trim_end_matches(BLANK) } else { t }.to_owned()
}

/// `src` with no indent of its lines and no line end after it.
fn unindent(src: &str) -> String {
    let lines: Vec<&str> = src.trim_end_matches('\n').split('\n').map(|l| l.trim_start_matches(BLANK)).collect();
    lines.join("\n")
}

/// A line of a quote with no `>`. A line with no mark continues the paragraph of the quote.
fn unquote(line: &str) -> String {
    let t = line.trim_start_matches(' ');
    let indent = line.len() - t.len();
    let Some(rest) = t.strip_prefix('>').filter(|_| indent <= 3) else { return line.to_owned() };
    match rest.strip_prefix('\t') {
        // One column of the tab belongs to the mark.
        Some(rest) => " ".repeat(3 - (indent + 1) % 4) + rest,
        None => rest.strip_prefix(' ').unwrap_or(rest).to_owned(),
    }
}

/// The top-level blocks of `src`.
fn blocks(src: &str) -> Vec<Block> {
    let src = &src.replace("\r\n", "\n");
    let mut out = Vec::new();
    let (mut depth, mut code) = (0, String::new());
    for (event, at) in Parser::new_ext(src, Options::ENABLE_TABLES).into_offset_iter() {
        match event {
            Event::Start(_) => depth += 1,
            Event::Text(t) if depth == 1 => code.push_str(&t),
            Event::Rule if depth == 0 => out.push(Block::Rule),
            Event::End(end) => {
                depth -= 1;
                if depth > 0 {
                    continue;
                }
                let text = &src[at.clone()];
                out.push(match end {
                    TagEnd::Heading(level) => Block::Heading(level as u8, heading_text(text)),
                    TagEnd::CodeBlock => Block::Code(code.strip_suffix('\n').unwrap_or(&code).to_owned()),
                    TagEnd::List(_) => {
                        // With the indent of the first item, so the items keep their levels.
                        let line = src[..at.start].rfind('\n').map_or(0, |i| i + 1);
                        Block::List(src[line..at.end].trim_end_matches(['\n', ' ', '\t']).to_owned())
                    }
                    TagEnd::BlockQuote(_) => {
                        Block::Quote(text.trim_end_matches('\n').split('\n').map(unquote).collect::<Vec<_>>().join("\n"))
                    }
                    _ => Block::Para(unindent(text)),
                });
                code.clear();
            }
            _ => {}
        }
    }
    out
}

/// The link definitions (`[label]: url`) of the document `src`, also those in its quotes, lists and
/// footnotes, one on each line. They have no title, because the preview draws no tooltip.
fn definitions(src: &str) -> String {
    let parser = Parser::new_ext(src, Options::ENABLE_FOOTNOTES | Options::ENABLE_TABLES);
    let mut defs: Vec<_> = parser.reference_definitions().iter().filter(|(label, _)| !label.starts_with('^')).collect();
    defs.sort_by_key(|(_, def)| def.span.start);
    let lines = defs.into_iter().map(|(label, def)| {
        let url = &*def.dest;
        if url.is_empty() || url.contains(|c: char| c.is_whitespace() || matches!(c, '<' | '>' | '\\' | '(' | ')')) {
            format!("[{label}]: <{}>", url.replace('\\', "\\\\").replace('<', "\\<").replace('>', "\\>"))
        } else {
            format!("[{label}]: {url}")
        }
    });
    lines.collect::<Vec<_>>().join("\n")
}

/// The footnotes of the document: the text of each one by its label, and the labels in the order
/// of their first reference.
#[derive(Default)]
struct Notes {
    texts: HashMap<String, String>,
    order: Vec<String>,
}

impl Notes {
    /// Takes the footnote definitions out of `src`.
    fn take(&mut self, src: &str) -> String {
        let (mut out, mut from, mut depth) = (String::with_capacity(src.len()), 0, 0);
        for (event, at) in Parser::new_ext(src, Options::ENABLE_FOOTNOTES | Options::ENABLE_TABLES).into_offset_iter() {
            match event {
                Event::Start(Tag::FootnoteDefinition(label)) if depth == 0 => {
                    let note = &src[at.clone()];
                    let text = note.split_once("]:").map_or("", |(_, text)| text).trim_end().trim_start_matches(BLANK).trim_start_matches('\n');
                    let lines: Vec<&str> = text.split('\n').map(|l| l.strip_prefix("    ").or_else(|| l.strip_prefix('\t')).unwrap_or(l)).collect();
                    self.texts.entry(label.to_lowercase()).or_insert_with(|| lines.join("\n"));
                    out += &src[from..at.start];
                    // The text above and below stay two paragraphs.
                    out += "\n";
                    from = at.end;
                    depth += 1;
                }
                Event::Start(_) => depth += 1,
                Event::End(_) => depth -= 1,
                _ => {}
            }
        }
        out + &src[from..]
    }

    /// `t` with a superscript number for each reference (`[^label]`) to a footnote.
    fn mark(&mut self, t: &str) -> String {
        const DIGITS: [char; 10] = ['⁰', '¹', '²', '³', '⁴', '⁵', '⁶', '⁷', '⁸', '⁹'];
        let mut out = String::new();
        let mut rest = t;
        while let Some(at) = rest.find(['`', '\\', '[']) {
            out += &rest[..at];
            rest = &rest[at..];
            let mut used = 1;
            if rest.starts_with('\\') {
                used += rest[1..].chars().next().map_or(0, char::len_utf8);
            } else if rest.starts_with('`') {
                // Inline code stays as it is, up to a mark of the same length.
                let run = |s: &str| s.len() - s.trim_start_matches('`').len();
                used = run(rest);
                let mut end = used;
                while let Some(i) = rest[end..].find('`') {
                    let n = run(&rest[end + i..]);
                    end += i + n;
                    if n == used {
                        used = end;
                        break;
                    }
                }
            } else if let Some((label, after)) = rest.strip_prefix("[^").and_then(|r| r.split_once(']'))
                && let label = label.to_lowercase()
                && self.texts.contains_key(&label)
            {
                let n = self.order.iter().position(|l| *l == label).unwrap_or_else(|| {
                    self.order.push(label);
                    self.order.len() - 1
                });
                if out.ends_with(DIGITS) {
                    out.push('\u{2009}');
                }
                out.extend((n + 1).to_string().bytes().map(|b| DIGITS[usize::from(b - b'0')]));
                rest = after;
                continue;
            }
            out += &rest[..used];
            rest = &rest[used..];
        }
        out + rest
    }
}

/// The blocks of `src` with its footnotes as `remark-gfm` draws them: numbered over the whole
/// document, and at its end below a heading.
fn document(src: &str) -> Vec<Block> {
    if !src.contains("[^") {
        return blocks(src);
    }
    let mut notes = Notes::default();
    let mut bs = blocks(&notes.take(&src.replace("\r\n", "\n")));
    for b in &mut bs {
        if let Block::Heading(_, t) | Block::Para(t) | Block::List(t) | Block::Quote(t) = b {
            *t = notes.mark(t);
        }
    }
    // A note can have the first reference to another note.
    let mut items = Vec::new();
    while let Some(text) = notes.order.get(items.len()).map(|l| notes.texts[l].clone()) {
        let mark = format!("{}. ", items.len() + 1);
        let indent = format!("\n{}", " ".repeat(mark.len()));
        items.push(mark + &notes.mark(&text).replace('\n', &indent));
    }
    if !items.is_empty() {
        bs.push(Block::Heading(2, "Footnotes".into()));
        bs.push(Block::List(items.join("\n")));
    }
    bs
}

/// The top and bottom margins of a block, in points (`mt-*`, `mb-*`, `my-*`).
fn margins(b: &Block) -> (f32, f32) {
    match b {
        Block::Heading(1, _) => (rem(0.75), rem(0.5)),
        Block::Heading(2, _) => (rem(0.75), rem(0.375)),
        Block::Heading(3, _) => (rem(0.5), rem(0.25)),
        // h4 to h6 have no class: preflight gives them no margin.
        Block::Heading(..) => (0.0, 0.0),
        Block::Rule => (rem(0.75), rem(0.75)),
        _ => (rem(0.5), rem(0.5)),
    }
}

/// The paragraph text: `text-ui-13 leading-relaxed`.
fn body_font() -> TextStyle {
    ui(13.0, 400.0).lh(13.0 * 1.625)
}

/// The look of the text inside a block: links `text-accent/90 hover:underline`, inline code
/// `bg-panel2 px-1 py-0.5 rounded text-ui-12 font-mono text-accent/90`, bold at 700 (`bolder`).
fn style(font: TextStyle, ink: Color) -> MarkdownStyle {
    let c = colors();
    let link = c.accent.alpha(0.9);
    MarkdownStyle::neutral(true)
        .text(ink)
        // The list markers: the list's own ink.
        .muted(ink)
        .body_font(font)
        .strong_weight(700.0)
        .link(link)
        .link_underline(Color::TRANSPARENT)
        .link_hover(link)
        .inline_code_bg(c.panel2)
        .inline_code_text(c.accent.alpha(0.9))
        .inline_code_font(12.0 / font.size, 400.0)
        .inline_code_pad(rem(0.25))
        .shortcut_keycaps(false)
        .paragraph_margin(rem(0.5), rem(0.5))
        .list_margin(rem(0.5), rem(0.5))
        // `pl-5`, the markers outside, `space-y-1`.
        .list(rem(1.25), rem(0.25))
        .list_markers_outside(true)
        .syntax_highlight(false)
}

/// Inline text of a heading, escaped so that the parser does not read its start as a block
/// mark (`1. Start` is a heading, not a list).
fn escape_start(t: &str) -> String {
    let first = Parser::new_ext(t, Options::ENABLE_TABLES).into_offset_iter().next();
    if t.is_empty() || matches!(first, Some((Event::Start(Tag::Paragraph), at)) if at.start == 0) {
        return t.to_owned();
    }
    let digits = t.chars().take_while(char::is_ascii_digit).count();
    format!("{}\\{}", &t[..digits], &t[digits..])
}

/// The text `t` of a block with the link definitions `defs` of the document before it, because each
/// block is parsed alone. Before it, a definition in `t` does not win, and an open fence in `t`
/// does not take them.
fn with_definitions<'a>(t: &'a str, defs: &str) -> Cow<'a, str> {
    if defs.is_empty() || !t.contains('[') { t.into() } else { format!("{defs}\n\n{t}").into() }
}

/// Inline Markdown in `font` and `ink`; a press on a link opens it (`target="_blank"`).
fn inline<S: EditorHost>(key: &str, src: &str, defs: &str, font: TextStyle, ink: Color) -> El {
    Markdown::new(&*with_definitions(src, defs)).on_link(|s: &mut S, url: &str| s.act(Action::OpenUrl(url.to_owned()))).render(&style(font, ink)).key(key.to_owned()).w_full()
}

fn block<S: EditorHost>(i: usize, b: &Block, defs: &str) -> El {
    let c = colors();
    let key = format!("b{i}");
    if let Block::Heading(level, t) = b {
        return heading_block::<S>(key, *level, &escape_start(t), defs);
    }
    match b {
        Block::Para(t) => inline::<S>(&key, t, defs, body_font(), c.txt),
        // `list-disc pl-5 my-2 space-y-1 text-txt/90`, items `text-ui-13 leading-relaxed`.
        Block::List(t) => inline::<S>(&key, t, defs, body_font(), c.txt.alpha(0.9)),
        // `border-l-2 border-edge pl-3 my-2 text-muted italic`.
        Block::Quote(t) => col()
            .key(key)
            .w_full()
            .pl(rem(0.75) + 2.0)
            .border_sides([0.0, 0.0, 0.0, 2.0], c.edge)
            .child(inline::<S>("text", t, defs, TextStyle { italic: true, ..body_font() }, c.muted)),
        // `bg-panel2 border border-edge rounded p-3 my-2 overflow-auto text-ui-12 font-mono`.
        // The border takes no layout space: 1 px of padding keeps the scroll box inside it. The
        // scroll bar sits under the `p-3` padding, as in Chromium.
        Block::Code(t) => {
            let code = el().key("pad").padding(rem(0.75)).child(text(t.clone()).key("code").font(mono(12.0, 400.0)).color(c.txt).nowrap());
            col()
                .key(key.clone())
                .w_full()
                .padding(1.0)
                .radius(crate::radius())
                .border(1.0, c.edge)
                .fill(c.panel2)
                .clip_x()
                .clip_y()
                .child(scroll::hscroller::<S>(&format!("editor-md-code:{key}"), code))
        }
        // `border-edge/60 my-3`: preflight gives `hr` a 1 px top border.
        Block::Rule => el().key(key).w_full().h(1.0).fill(c.edge.alpha(0.6)),
        Block::Heading(..) => unreachable!(),
    }
}

fn heading_block<S: EditorHost>(key: String, level: u8, t: &str, defs: &str) -> El {
    let c = colors();
    match level {
        // `text-base font-semibold text-txt mt-3 mb-2 border-b border-edge pb-1`.
        1 => col()
            .key(key)
            .w_full()
            // A Rune border takes no layout space: the 1 px goes in the padding.
            .pb(rem(0.25) + 1.0)
            .border_sides([0.0, 0.0, 1.0, 0.0], c.edge)
            .child(inline::<S>("text", t, defs, ui(rem(1.0), 600.0).lh(rem(1.5)), c.txt)),
        // `text-ui-13 font-semibold text-txt mt-3 mb-1.5`.
        2 => inline::<S>(&key, t, defs, ui(13.0, 600.0), c.txt),
        // `text-ui-12 font-semibold text-muted mt-2 mb-1`.
        3 => inline::<S>(&key, t, defs, ui(12.0, 600.0).lh(18.0), c.muted),
        // No class: the body text of the pane at the inherited weight.
        _ => inline::<S>(&key, t, defs, ui(rem(0.8125), 400.0).lh(rem(0.8125) * 1.5), c.txt),
    }
}

/// The line height of the text of a block, or none for a block with no wrapped text.
fn line_height(b: &Block) -> Option<f32> {
    match b {
        Block::Para(_) | Block::List(_) | Block::Quote(_) => Some(body_font().line_height),
        Block::Heading(1, _) => Some(rem(1.5)),
        Block::Heading(2, _) => Some(13.0 * 1.5),
        Block::Heading(3, _) => Some(18.0),
        Block::Heading(..) => Some(rem(0.8125) * 1.5),
        Block::Code(_) | Block::Rule => None,
    }
}

thread_local! {
    static SETTLE: RefCell<HashMap<String, Live<f32>>> = RefCell::new(HashMap::new());
}

/// `block` with the line height that the text layout rounds off. The layout puts each line on
/// whole device pixels (13 px at `leading-relaxed` is 42.25 px at 2x, drawn as 42), and
/// Chromium does not, so each line of a long preview moves 0.25 px up. A spacer under the
/// block gives the lost part back, from the laid-out height and the display scale.
fn settle(id: &str, i: usize, block: El, lh: f32) -> El {
    let gap = SETTLE.with(|m| m.borrow_mut().entry(id.to_owned()).or_insert_with(|| Live::new(0.0)).clone());
    let g = gap.clone();
    let measured = col().key("m").w_full().on_layout_any(move |[_, _, _, h], tx: &mut Tx| {
        let scale = tx.scale();
        if scale <= 0.0 || lh <= 0.0 {
            return;
        }
        let drawn = (lh * scale).round() / scale;
        let lines = (h / lh).round();
        g.set((lines * (lh - drawn)).max(0.0));
        tx.live_only();
    });
    col()
        .key(format!("s{i}"))
        .w_full()
        .child(measured.child(block))
        .child(el().key("lost").w_full().live_height(&gap))
}

/// The preview of the Markdown text `src` of `path`. Each file keeps its own scroll.
pub fn view<S: EditorHost>(path: &str, src: &str) -> El {
    let bs = document(src);
    let defs = definitions(src);
    let mut content = col().key("editor-md").w_full().px(rem(1.5)).py(rem(1.0));
    let n = bs.len();
    let mut prev_mb: Option<f32> = None;
    for (i, b) in bs.iter().enumerate() {
        let (mut mt, mut mb) = margins(b);
        // `first:mt-0 last:mb-0` of a paragraph.
        if matches!(b, Block::Para(_)) {
            if i == 0 {
                mt = 0.0;
            }
            if i + 1 == n {
                mb = 0.0;
            }
        }
        let top = match prev_mb {
            Some(p) => p.max(mt),
            None => mt,
        };
        let b_el = block::<S>(i, b, &defs);
        content = content.child(match line_height(b) {
            Some(lh) => settle(&format!("{path}#{i}"), i, b_el, lh).mt(top),
            None => b_el.mt(top),
        });
        prev_mb = Some(mb);
    }
    if let Some(mb) = prev_mb {
        content = content.child(el().key("end").h(mb));
    }
    col().key("editor-preview").w_full().h_full().child(scroll::scroller::<S>(&format!("editor-md-scroll:{path}"), content, None))
}

#[cfg(test)]
mod tests {
    use super::{Block, blocks};

    #[test]
    fn a_document_splits_into_its_top_level_blocks() {
        let src = "# Title\n\nOne **two**\nthree.\n\n## Sub\n\n- a\n- b\n\n1. x\n2. y\n\n> quote\n\n```ts\nlet a = 1;\n\nlet b = 2;\n```\n\n---\n\nEnd.\n";
        assert_eq!(
            blocks(src),
            vec![
                Block::Heading(1, "Title".into()),
                Block::Para("One **two**\nthree.".into()),
                Block::Heading(2, "Sub".into()),
                Block::List("- a\n- b".into()),
                Block::List("1. x\n2. y".into()),
                Block::Quote("quote".into()),
                Block::Code("let a = 1;\n\nlet b = 2;".into()),
                Block::Rule,
                Block::Para("End.".into()),
            ]
        );
    }

    #[test]
    fn a_heading_that_starts_with_a_number_stays_a_heading() {
        assert_eq!(super::escape_start("1. Start"), "1\\. Start");
        assert_eq!(super::escape_start("- x"), "\\- x");
        assert_eq!(super::escape_start("Plain"), "Plain");
    }

    #[test]
    fn a_link_definition_reaches_the_other_blocks() {
        let defs = super::definitions("See [the docs][d].\n\n[d]: https://a.test\n[^1]: note\n\n```\n[x]: y\n```");
        assert_eq!(super::with_definitions("See [the docs][d].", &defs), "[d]: https://a.test\n\nSee [the docs][d].");
        assert_eq!(super::with_definitions("Plain", &defs), "Plain");
        assert_eq!(super::definitions("[Note]: save the file first"), "");
    }

    #[test]
    fn a_paragraph_after_a_label_is_no_definition() {
        let defs = super::definitions;
        assert_eq!(defs("[TODO]: fix the login flow"), "");
        assert_eq!(defs("[a]: u \"T\" x"), "");
        assert_eq!(defs("[a]: u (a (b)"), "");
        assert_eq!(defs("[a\\]: /url"), "");
        assert_eq!(defs("[a]: <u v> (T)\n[b]: w 'T'"), "[a]: <u v>\n[b]: w");
    }

    #[test]
    fn definitions_come_after_comments_and_titles_and_in_quotes_and_lists() {
        let defs = super::definitions;
        assert_eq!(defs("<!-- links -->\n[d]: u"), "[d]: u");
        assert_eq!(defs("<!--\n[x]: y\n-->\n[d]: u"), "[d]: u");
        assert_eq!(defs("<!-->\n[d]: u"), "[d]: u");
        assert_eq!(defs("[a]: u\n  \"Title\"\n[b]: v"), "[a]: u\n[b]: v");
        assert_eq!(defs("> [q]: u\n\n1. text\n\n   [l]: v\n   - [n]: w"), "[q]: u\n[l]: v\n[n]: w");
        assert_eq!(defs("text\n[d]: u"), "");
    }

    #[test]
    fn footnotes_have_one_count_and_go_to_the_end() {
        let src = "A[^b][^1] `[^b]` [^no].\n\n[^1]: one\n    more\n[^b]: two[^c]\n[^c]: three\n[^d]: unused\n\n- x[^1]\n\n```\n[^1]: code\n```";
        assert_eq!(
            super::document(src),
            vec![
                Block::Para("A¹\u{2009}² `[^b]` [^no].".into()),
                Block::List("- x²".into()),
                Block::Code("[^1]: code".into()),
                Block::Heading(2, "Footnotes".into()),
                Block::List("1. two³\n2. one\n   more\n3. three".into()),
            ]
        );
    }

    #[test]
    fn a_heading_keeps_a_hash_that_is_part_of_a_word() {
        let heading = |src, level, text: &str| assert_eq!(blocks(src), vec![Block::Heading(level, text.into())], "{src}");
        heading("# C#", 1, "C#");
        heading("## Sub ##", 2, "Sub");
        heading("# foo\u{a0}", 1, "foo\u{a0}");
        heading("  #x\n  b\n===", 1, "#x\nb");
    }

    #[test]
    fn a_line_of_inline_code_opens_no_fence() {
        assert_eq!(blocks("```a``` b\n\nEnd."), vec![Block::Para("```a``` b".into()), Block::Para("End.".into())]);
    }

    #[test]
    fn setext_headings_and_rules_after_a_blank_line() {
        assert_eq!(blocks("Title\n===\n\ntext\n---\n\n***"), vec![Block::Heading(1, "Title".into()), Block::Heading(2, "text".into()), Block::Rule]);
    }

    #[test]
    fn a_heading_keeps_its_emphasis_and_hides_its_block_marks() {
        let esc = super::escape_start;
        assert_eq!([esc("**Bold** title"), esc("_it_ x")], ["**Bold** title", "_it_ x"]);
        assert_eq!([esc("~~~ intro"), esc("***"), esc("[a]: u")], ["\\~~~ intro", "\\***", "\\[a]: u"]);
    }

    #[test]
    fn a_rule_of_the_list_marker_ends_the_list() {
        assert_eq!(blocks("- a\n- - -\n\n- b\n\n- - -"), vec![Block::List("- a".into()), Block::Rule, Block::List("- b".into()), Block::Rule]);
    }

    #[test]
    fn an_empty_item_goes_on_with_a_paragraph() {
        for src in ["text\n1.\nmore", "text\n1)  \nmore", "text\n*  \nmore"] {
            assert!(matches!(&blocks(src)[..], [Block::Para(_)]), "{src:?}");
        }
        assert_eq!(blocks("text\n\u{a0}\nmore"), vec![Block::Para("text\n\u{a0}\nmore".into())]);
        assert_eq!(blocks("text\n1. a"), vec![Block::Para("text".into()), Block::List("1. a".into())]);
    }

    #[test]
    fn a_no_break_space_is_text_and_a_quote_keeps_its_lazy_line() {
        assert_eq!(blocks("a\n===\u{a0}"), vec![Block::Para("a\n===\u{a0}".into())]);
        assert_eq!(blocks("```\nx\n```\u{a0}\ny"), vec![Block::Code("x\n```\u{a0}\ny".into())]);
        assert_eq!(blocks("> a\nb\n    > c"), vec![Block::Quote("a\nb\n    > c".into())]);
        assert_eq!(blocks(">\tfoo"), vec![Block::Quote("  foo".into())]);
        assert_eq!(super::document("T[^1]\n\n[^1]:\n\n        code")[2], Block::List("1.     code".into()));
        assert_eq!(blocks("  - a\n  - b\r\n\r\nc"), vec![Block::List("  - a\n  - b".into()), Block::Para("c".into())]);
    }

    #[test]
    fn a_line_with_a_tab_is_no_rule() {
        assert_eq!(blocks("\t---\n\ntext\n\t---"), vec![Block::Code("---".into()), Block::Para("text\n---".into())]);
    }
}
