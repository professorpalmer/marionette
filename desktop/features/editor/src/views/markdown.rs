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

/// The fence of a line (` ``` ` or `~~~`, at most 3 spaces in): its mark and its length.
fn fence(line: &str) -> Option<(char, usize)> {
    let t = line.trim_start_matches(' ');
    if line.len() - t.len() > 3 {
        return None;
    }
    let ch = t.chars().next().filter(|c| *c == '`' || *c == '~')?;
    let n = t.chars().take_while(|c| *c == ch).count();
    // A backtick after the mark makes the line inline code.
    (n >= 3 && !(ch == '`' && t[n..].contains('`'))).then_some((ch, n))
}

fn heading(line: &str) -> Option<(u8, String)> {
    let t = line.trim_start_matches(' ');
    if line.len() - t.len() > 3 {
        return None;
    }
    let n = t.chars().take_while(|c| *c == '#').count();
    if n == 0 || n > 6 {
        return None;
    }
    let rest = &t[n..];
    if !rest.is_empty() && !rest.starts_with([' ', '\t']) {
        return None;
    }
    // A closing run of `#` goes, but only after a space (`# C#` keeps it).
    let rest = rest.trim();
    let cut = rest.trim_end_matches('#');
    let rest = if cut.is_empty() || cut.ends_with([' ', '\t']) { cut.trim_end() } else { rest };
    Some((n as u8, rest.to_owned()))
}

fn is_rule(line: &str) -> bool {
    let t = line.trim();
    let Some(ch) = t.chars().next().filter(|c| matches!(c, '-' | '*' | '_')) else { return false };
    line.len() - line.trim_start_matches(' ').len() <= 3 && t.chars().all(|c| c == ch || c == ' ' || c == '\t') && t.chars().filter(|c| *c == ch).count() >= 3
}

/// The marker of a list item (`-`, `*`, `+`, or the `.` / `)` after a number) when the line
/// starts one: a marker, then a space or the line end.
fn item_mark(line: &str) -> Option<char> {
    let t = line.trim_start_matches(' ');
    if line.len() - t.len() > 3 {
        return None;
    }
    let after = |rest: &str| rest.is_empty() || rest.starts_with([' ', '\t']);
    let first = t.chars().next()?;
    if matches!(first, '-' | '*' | '+') {
        return after(&t[1..]).then_some(first);
    }
    let digits = t.chars().take_while(char::is_ascii_digit).count();
    let mark = t[digits..].chars().next().filter(|c| matches!(c, '.' | ')'))?;
    ((1..=9).contains(&digits) && after(&t[digits + 1..])).then_some(mark)
}

fn is_item(line: &str) -> bool {
    item_mark(line).is_some()
}

fn is_quote(line: &str) -> bool {
    let t = line.trim_start_matches(' ');
    line.len() - t.len() <= 3 && t.starts_with('>')
}

fn blank(line: &str) -> bool {
    line.trim().is_empty()
}

/// A line that starts a block of its own and so ends a paragraph.
fn interrupts(line: &str) -> bool {
    fence(line).is_some() || heading(line).is_some() || is_quote(line) || is_rule(line) || is_item(line)
}

/// The top-level blocks of `src`.
fn blocks(src: &str) -> Vec<Block> {
    let lines: Vec<&str> = src.lines().collect();
    let mut out = Vec::new();
    let mut i = 0;
    while i < lines.len() {
        let line = lines[i];
        if blank(line) {
            i += 1;
            continue;
        }
        if let Some((ch, n)) = fence(line) {
            let indent = line.len() - line.trim_start_matches(' ').len();
            let mut body = Vec::new();
            i += 1;
            while i < lines.len() {
                if let Some((c2, n2)) = fence(lines[i])
                    && c2 == ch
                    && n2 >= n
                    && lines[i].trim().chars().all(|c| c == ch)
                {
                    i += 1;
                    break;
                }
                let l = lines[i];
                let strip = l.len() - l.trim_start_matches(' ').len();
                body.push(&l[strip.min(indent)..]);
                i += 1;
            }
            out.push(Block::Code(body.join("\n")));
            continue;
        }
        if let Some((level, t)) = heading(line) {
            out.push(Block::Heading(level, t));
            i += 1;
            continue;
        }
        if is_rule(line) {
            out.push(Block::Rule);
            i += 1;
            continue;
        }
        if line.starts_with("    ") || line.starts_with('\t') {
            let mut body = Vec::new();
            while i < lines.len() && (lines[i].starts_with("    ") || lines[i].starts_with('\t') || blank(lines[i])) {
                body.push(lines[i].strip_prefix("    ").or_else(|| lines[i].strip_prefix('\t')).unwrap_or(""));
                i += 1;
            }
            while body.last().is_some_and(|l| l.trim().is_empty()) {
                body.pop();
            }
            out.push(Block::Code(body.join("\n")));
            continue;
        }
        if is_quote(line) {
            let mut body = Vec::new();
            while i < lines.len() && !blank(lines[i]) {
                let t = lines[i].trim_start_matches(' ');
                match t.strip_prefix('>') {
                    Some(rest) => body.push(rest.strip_prefix(' ').unwrap_or(rest)),
                    // A lazy line continues the paragraph of the quote.
                    None if !interrupts(lines[i]) => body.push(lines[i]),
                    None => break,
                }
                i += 1;
            }
            out.push(Block::Quote(body.join("\n")));
            continue;
        }
        if let Some(mark) = item_mark(line) {
            // An item with another marker starts a new list.
            let same = |l: &str| item_mark(l) == Some(mark);
            let mut body = Vec::new();
            while i < lines.len() {
                let l = lines[i];
                if blank(l) {
                    // A blank line ends the list unless an item or an indented line follows.
                    let next = lines[i + 1..].iter().find(|l| !blank(l));
                    match next {
                        Some(n) if same(n) || n.starts_with([' ', '\t']) => {
                            body.push(l);
                            i += 1;
                            continue;
                        }
                        _ => break,
                    }
                }
                let indented = l.starts_with([' ', '\t']);
                if !indented && is_item(l) && !same(l) {
                    break;
                }
                if !indented && !is_item(l) && (body.last().is_some_and(|p: &&str| blank(p)) || interrupts(l)) {
                    break;
                }
                body.push(l);
                i += 1;
            }
            out.push(Block::List(body.join("\n")));
            continue;
        }
        // A paragraph, or a setext heading when a `===` or `---` line ends it.
        let mut body = vec![line.trim_start()];
        i += 1;
        let mut level = 0;
        while i < lines.len() && !blank(lines[i]) {
            let t = lines[i].trim();
            if !t.is_empty() && t.chars().all(|c| c == '=') {
                level = 1;
                i += 1;
                break;
            }
            if !t.is_empty() && t.chars().all(|c| c == '-') {
                level = 2;
                i += 1;
                break;
            }
            if interrupts(lines[i]) && !(is_item(lines[i]) && !starts_list_in_para(lines[i])) {
                break;
            }
            body.push(lines[i].trim_start());
            i += 1;
        }
        let t = body.join("\n");
        out.push(if level > 0 { Block::Heading(level, t) } else { Block::Para(t) });
    }
    out
}

/// The link definitions (`[label]: url`) of the document, one on each line. They start a
/// paragraph, and a line of text ends them.
fn definitions(bs: &[Block]) -> String {
    let is_def = |l: &&str| {
        let label = l.strip_prefix('[').filter(|l| !l.starts_with(['^', ']'])).and_then(|l| l.split_once("]:"));
        label.is_some_and(|(label, url)| !label.contains([']', '[']) && !blank(url))
    };
    let paras = bs.iter().filter_map(|b| if let Block::Para(t) = b { Some(t) } else { None });
    paras.flat_map(|t| t.lines().take_while(is_def)).collect::<Vec<_>>().join("\n")
}

/// A list item interrupts a paragraph only when it is a bullet or starts at 1 and has text.
fn starts_list_in_para(line: &str) -> bool {
    let t = line.trim_start();
    if t.starts_with(['-', '*', '+']) {
        return t.len() > 2;
    }
    t.starts_with("1.") || t.starts_with("1)")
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
    let digits = t.chars().take_while(char::is_ascii_digit).count();
    if digits > 0 && t[digits..].starts_with(['.', ')']) {
        return format!("{}\\{}", &t[..digits], &t[digits..]);
    }
    if t.starts_with(['-', '+', '*', '#', '>', '=', '_']) {
        return format!("\\{t}");
    }
    t.to_owned()
}

/// The text `t` of a block with the link definitions `defs` of the document after it, because each
/// block is parsed alone.
fn with_definitions<'a>(t: &'a str, defs: &str) -> Cow<'a, str> {
    if defs.is_empty() || !t.contains('[') { t.into() } else { format!("{t}\n\n{defs}").into() }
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
    let bs = blocks(src);
    let defs = definitions(&bs);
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
        let defs = super::definitions(&blocks("See [the docs][d].\n\n[d]: https://a.test\n[^1]: note\n\n```\n[x]: y\n```"));
        assert_eq!(super::with_definitions("See [the docs][d].", &defs), "See [the docs][d].\n\n[d]: https://a.test");
        assert_eq!(super::with_definitions("Plain", &defs), "Plain");
    }

    #[test]
    fn a_heading_keeps_a_hash_that_is_part_of_a_word() {
        assert_eq!(super::heading("# C#"), Some((1, "C#".into())));
        assert_eq!(super::heading("## Sub ##"), Some((2, "Sub".into())));
    }

    #[test]
    fn a_line_of_inline_code_opens_no_fence() {
        assert_eq!(blocks("```a``` b\n\nEnd."), vec![Block::Para("```a``` b".into()), Block::Para("End.".into())]);
    }

    #[test]
    fn setext_headings_and_rules_after_a_blank_line() {
        assert_eq!(blocks("Title\n===\n\ntext\n---\n\n***"), vec![Block::Heading(1, "Title".into()), Block::Heading(2, "text".into()), Block::Rule]);
    }
}
