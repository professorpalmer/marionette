//! Marionette: a small table of a reply has the text that follows it on its right side, in place
//! of empty room. A block is a paragraph or a whole list, and it is never cut. A block starts there
//! only while there is good room above the end of the table, so its place does not depend on its own
//! length, and it does not move while the reply streams.

use std::ops::Range;

/// A part of a reply, as byte ranges of its source.
#[derive(Debug, PartialEq)]
pub(super) enum Part {
    Text(Range<usize>),
    /// A small table, its width, and the text on its right side.
    Side { table: Range<usize>, width: f32, text: Range<usize> },
}

/// The sizes that the plan needs. The app measures them, and a test has plain numbers.
pub(super) struct Sizes<'a> {
    pub column: f32,
    /// Between the table and the text.
    pub gap: f32,
    /// Between two blocks of text.
    pub block_gap: f32,
    /// One line of text.
    pub line: f32,
    /// The width and the height of a table, from its cells.
    pub table: &'a dyn Fn(&[Vec<&str>]) -> (f32, f32),
    /// The height of a block of text at a width.
    pub text: &'a dyn Fn(&str, f32) -> f32,
}

/// The widest table, as a part of the column, that has text on its side.
const WIDEST: f32 = 0.42;
/// A second block starts beside the table only with room for this many lines.
const LEAST_ROOM: f32 = 3.0;

/// The parts of `src`, or `None` when no table of it has text on its side.
pub(super) fn plan(src: &str, sizes: &Sizes<'_>) -> Option<Vec<Part>> {
    // A definition of a link or a footnote is for the whole reply, so the reply stays whole.
    if src.lines().any(|l| l.trim_start().starts_with('[') && l.contains("]:")) {
        return None;
    }
    let mut lines = Vec::new();
    let mut at = 0;
    for l in src.split_inclusive('\n') {
        lines.push((at..at + l.len(), l.trim_ascii_end()));
        at += l.len();
    }
    let (mut parts, mut done, mut i, mut fence) = (Vec::new(), 0, 0, None);
    while i < lines.len() {
        let line = lines[i].1;
        super::step_fence(&mut fence, line);
        let table = fence.is_none()
            && line.starts_with('|')
            && (i == 0 || !lines[i - 1].1.starts_with('|'))
            && lines.get(i + 1).is_some_and(|n| is_separator(n.1));
        if !table {
            i += 1;
            continue;
        }
        let end = (i..lines.len()).find(|&k| lines[k].1.is_empty()).unwrap_or(lines.len());
        let first = (end..lines.len()).find(|&k| !lines[k].1.is_empty()).unwrap_or(lines.len());
        let rows: Vec<Vec<&str>> = (i..end).filter(|&k| k != i + 1).map(|k| cells(lines[k].1)).collect();
        let whole = lines[i..end].iter().all(|l| l.1.starts_with('|'));
        let next = i + 1;
        i = end.max(next);
        if !whole || rows.len() < 3 || first == lines.len() {
            continue;
        }
        let (width, height) = (sizes.table)(&rows);
        if width > sizes.column * WIDEST {
            continue;
        }
        let room = sizes.column - width - sizes.gap;
        // `intro`: where a line that introduces the next block starts. The two stay together.
        let (mut k, mut used, mut intro) = (first, 0.0, None);
        while k < lines.len() && (used == 0.0 || intro.is_some() || height - used >= LEAST_ROOM * sizes.line) {
            let Some(stop) = block_end(&lines, k) else {
                k = intro.unwrap_or(k);
                break;
            };
            let text = src[lines[k].0.start..lines[stop - 1].0.end].trim_end();
            used += (sizes.text)(text, room) + sizes.block_gap;
            intro = introduces(text).then_some(k);
            k = (stop..lines.len()).find(|&n| !lines[n].1.is_empty()).unwrap_or(lines.len());
        }
        if k == first {
            continue;
        }
        let (from, to) = (lines[next - 1].0.start, lines.get(k).map_or(src.len(), |l| l.0.start));
        if !src[done..from].trim().is_empty() {
            parts.push(Part::Text(done..from));
        }
        parts.push(Part::Side { table: from..lines[end - 1].0.end, width, text: lines[first].0.start..to });
        done = to;
        i = k;
    }
    if parts.is_empty() {
        return None;
    }
    if !src[done..].trim().is_empty() {
        parts.push(Part::Text(done..src.len()));
    }
    Some(parts)
}

fn is_separator(line: &str) -> bool {
    line.starts_with('|') && line.contains('-') && line.bytes().all(|b| matches!(b, b'|' | b'-' | b':' | b' '))
}

fn cells(line: &str) -> Vec<&str> {
    let mut cells = Vec::new();
    crate::table_fmt::cell_ranges_into(line, 0, &mut cells);
    cells.into_iter().map(|cell| &line[cell]).collect()
}

/// The length of a list marker at the start of `line`.
fn marker(line: &str) -> Option<usize> {
    if ["- ", "* ", "+ "].iter().any(|m| line.starts_with(m)) {
        return Some(2);
    }
    let digits = line.bytes().take_while(u8::is_ascii_digit).count();
    let rest = &line[digits..];
    ((1..=9).contains(&digits) && (rest.starts_with(". ") || rest.starts_with(") "))).then_some(digits + 2)
}

/// A line such as "Notes:" or "**Notes**".
fn introduces(text: &str) -> bool {
    !text.contains('\n')
        && marker(text).is_none()
        && (text.trim_end_matches('*').ends_with(':') || (text.len() > 4 && text.starts_with("**") && text.ends_with("**") && text.matches("**").count() == 2))
}

/// The line after the paragraph or the list that starts at line `k`. `None` for each other block: a
/// heading, code, a quote, a table, a rule, a picture, HTML or math keeps the full width.
fn block_end(lines: &[(Range<usize>, &str)], k: usize) -> Option<usize> {
    use pulldown_cmark::{Event, Options, Parser, Tag};
    use super::row_height::{table_cell_count, table_separator_cells};
    if lines[k].1.starts_with("\\[") {
        return None;
    }
    // Rune starts math, a picture, a numbered list and a table also inside a paragraph.
    let mut rest: String = lines[k..].iter().take_while(|l| !["$$", "\\[", "!["].iter().any(|m| l.1.starts_with(m))).flat_map(|l| [l.1, "\n"]).collect();
    // The reply can end in the middle of a list marker: a "-" there is not yet the line under a heading.
    if lines.last().is_some_and(|l| l.1 == "-") && rest.ends_with("\n-\n") {
        rest.insert_str(rest.len() - 1, " x");
    }
    let mut events = Parser::new_ext(&rest, Options::ENABLE_TABLES).into_offset_iter();
    let (block, at) = events.next()?;
    let list = matches!(block, Event::Start(Tag::List(_)));
    let ordered = matches!(block, Event::Start(Tag::List(Some(_))));
    let words = matches!(block, Event::Start(Tag::Paragraph)) && !matches!(events.next(), Some((Event::Start(Tag::Image { .. }) | Event::InlineHtml(_), _)));
    if !list && !words {
        return None;
    }
    let end = k + rest[..at.end].trim_end().matches('\n').count() + 1;
    if list {
        // "3" and then "3.": the number of the next item.
        let grows = ordered && lines[end..].iter().all(|l| l.1.len() < 4 && l.1.bytes().all(|b| b.is_ascii_digit()));
        return Some(if grows { lines.len() } else { end });
    }
    let table = |n: usize| table_cell_count(lines[n].1) > 0 && lines.get(n + 1).is_some_and(|l| table_separator_cells(l.1) == table_cell_count(lines[n].1));
    (k + 1..end).find(|&n| marker(lines[n].1).is_some() || table(n)).or(Some(end))
}

#[cfg(test)]
mod tests {
    use super::*;

    const TABLE: &str = "| Severity | Count |\n|---|---|\n| High | 3 |\n| Low | 1 |\n";

    /// Each row is 10 high, and each 10 characters of text are one line of 10.
    fn parts(src: &str) -> Vec<String> {
        let sizes = Sizes {
            column: 100.0,
            gap: 5.0,
            block_gap: 5.0,
            line: 10.0,
            table: &|rows| (rows[0].len() as f32 * 15.0, rows.len() as f32 * 10.0),
            text: &|t, _| (t.len() as f32 / 10.0).ceil() * 10.0,
        };
        plan(src, &sizes)
            .unwrap_or_default()
            .into_iter()
            .map(|p| match p {
                Part::Text(r) => src[r].trim().to_owned(),
                Part::Side { text, .. } => format!("side: {}", src[text].trim()),
            })
            .collect()
    }

    #[test]
    fn a_list_is_never_cut_and_does_not_move_while_it_grows() {
        let list = "1. one item\n2. a second one that is long\n\n3. a third\n   - inside\n4. the last";
        let src = format!("Before.\n\n{TABLE}\n{list}\n\nAfter.\n");
        assert_eq!(parts(&src), ["Before.".to_owned(), format!("side: {list}"), "After.".to_owned()]);
        for cut in src.find("1. one").unwrap() + 4..src.find("After").unwrap() {
            assert_eq!(parts(&src[..cut]).len(), 2, "{:?}", &src[..cut]);
        }
    }

    #[test]
    fn an_empty_cell_at_an_edge_counts() {
        for row in ["| a ||", "|| b |"] {
            assert_eq!(cells(row).len(), 2, "{row}");
        }
    }

    #[test]
    fn a_second_block_needs_good_room_and_an_intro_stays_with_its_list() {
        // The table is 30 high. One line is 10 and its gap is 5.
        assert_eq!(parts(&format!("{TABLE}\nShort.\n\n- a\n- b\n")), ["side: Short.", "- a\n- b"]);
        assert_eq!(parts(&format!("{TABLE}\nNotes:\n\n- a\n- b\n")), ["side: Notes:\n\n- a\n- b"]);
        assert_eq!(parts(&format!("{TABLE}\n**Notes**\n- a\n- b\n")), ["side: **Notes**\n- a\n- b"]);
        // The intro of code goes below with the code.
        assert!(parts(&format!("{TABLE}\nRun this:\n\n```\nls\n```\n")).is_empty());
    }

    #[test]
    fn a_block_is_what_markdown_reads() {
        for whole in ["***bold italic*** text", "--- dashes", "$5 is the price", "#1 is fixed", "a paragraph\n    - of lines |\nand more", "- - a\n- b"] {
            assert_eq!(parts(&format!("{TABLE}\n{whole}\n")), [format!("side: {whole}")], "{whole}");
        }
        for wide in ["A heading\n---", "A heading\n===", "A\nheading\n--\n\nText.", "***", "a | b\n--|--\n1 | 2", "![a](b.png)", "$$\nx\n$$", "<div>\nx\n</div>"] {
            assert!(parts(&format!("{TABLE}\n{wide}\n")).is_empty(), "{wide}");
        }
        // A block that ends the paragraph goes below.
        for wide in ["| a | b |\n|---|---|\n| 1 | 2 |", "a | b\n--|--\n1 | 2", "a \\| b | `c|d`\n--|--|--\n1 | 2 | 3", "![a](b.png)", "$$\nx\n$$", "\\[\nx\n\\]", "```\nx\n```"] {
            assert_eq!(parts(&format!("{TABLE}\nText\n{wide}\n")), ["side: Text", wide], "{wide}");
        }
        assert_eq!(parts(&format!("{TABLE}\n- a\n- b\n\n12\n"))[0], "side: - a\n- b");
        // The start of a list item, and not yet a heading.
        assert_eq!(parts(&format!("{TABLE}\nNotes:\n-")).len(), 1);
    }

    #[test]
    fn a_reply_stays_whole_when_nothing_can_go_beside_a_table() {
        for after in ["", "# Heading\n", "```\ncode\n```\n", "> quote\n", "| a | b |\n|---|---|\n| 1 | 2 |\n"] {
            assert!(parts(&format!("{TABLE}\n{after}")).is_empty(), "{after}");
        }
        let wide = "| a | b | c |\n|---|---|---|\n| 1 | 2 | 3 |\n| 1 | 2 | 3 |\n\nText.\n";
        assert!(parts(wide).is_empty());
        assert!(parts(&format!("```\n{TABLE}\n```\n\nText.\n")).is_empty());
        // A shorter fence does not close the block.
        assert!(parts(&format!("````markdown\n```\n{TABLE}\ndone\n```\n````\n")).is_empty());
        assert!(parts(&format!("{TABLE}\nText [a][1].\n\n[1]: https://example.com\n")).is_empty());
    }
}
