//! The Markdown of a worker instruction (`WorkerInstruction.tsx`: `ReactMarkdown` with
//! `remarkGfm` and `skipHtml`), drawn with the `.swarm-instruction-prose` rules of `index.css`.
//!
//! This is a small GFM reader, not the full CommonMark grammar. It reads ATX and setext
//! headings, paragraphs, bullet, ordered and task lists, fenced and indented code, block
//! quotes, thematic breaks and pipe tables. Inline, it reads code spans, strong and emphasis,
//! links, images, autolinks and URL literals. Raw HTML is dropped, as with `skipHtml`.
//!
//! - A link draws as a link only when the app can open it (`MarkdownLink` with a `none` kind
//!   is plain text). A press opens it as `openAgentLink` does.
//! - An image is its alt text, or "Image reference".

use marionette_ui::links;
use marionette_ui::tokens::colors;
use marionette_ui::{Action, ShellHost};
use rune::{El, Span, Tx, col, el, row, text};
use serde_json::{Value, json};

use crate::{code, sans};

/// One block of the prose.
#[derive(Clone, Debug, PartialEq)]
pub(crate) enum Block {
    Heading(String),
    Para(String),
    Code(String),
    Quote(Vec<Block>),
    Rule,
    /// `start`: the number of the first item of an ordered list.
    List { start: Option<u64>, items: Vec<Item> },
    /// The header row, then the body rows.
    Table(Vec<Vec<String>>),
}

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Item {
    /// `[ ]` or `[x]` at the start of a GFM task item.
    pub task: Option<bool>,
    pub blocks: Vec<Block>,
}

/// The leading spaces of a line (a tab counts as up to the next stop of 4).
fn indent(line: &str) -> usize {
    let mut n = 0;
    for ch in line.chars() {
        match ch {
            ' ' => n += 1,
            '\t' => n += 4 - n % 4,
            _ => break,
        }
    }
    n
}

/// `line` less `n` columns of leading space.
fn dedent(line: &str, n: usize) -> String {
    let mut col = 0;
    for (i, ch) in line.char_indices() {
        if col >= n {
            return line[i..].to_owned();
        }
        match ch {
            ' ' => col += 1,
            '\t' => col += 4 - col % 4,
            _ => return line[i..].to_owned(),
        }
    }
    String::new()
}

fn blank(line: &str) -> bool {
    line.trim().is_empty()
}

/// A code fence: its character, its length and its indent.
fn fence(line: &str) -> Option<(char, usize, usize)> {
    let ind = indent(line);
    if ind > 3 {
        return None;
    }
    let t = line.trim_start();
    let ch = t.chars().next().filter(|c| *c == '`' || *c == '~')?;
    let n = t.chars().take_while(|c| *c == ch).count();
    // A backtick fence has no backtick in its info string.
    (n >= 3 && !(ch == '`' && t[n..].contains('`'))).then_some((ch, n, ind))
}

fn heading(line: &str) -> Option<String> {
    if indent(line) > 3 {
        return None;
    }
    let t = line.trim_start();
    let n = t.chars().take_while(|c| *c == '#').count();
    if !(1..=6).contains(&n) {
        return None;
    }
    let rest = &t[n..];
    if !rest.is_empty() && !rest.starts_with([' ', '\t']) {
        return None;
    }
    // A closing run of `#` after a space is not text.
    let body = rest.trim();
    let body = match body.trim_end_matches('#') {
        b if b.is_empty() => b,
        b if b.ends_with([' ', '\t']) => b.trim_end(),
        _ => body,
    };
    Some(body.to_owned())
}

fn rule(line: &str) -> bool {
    if indent(line) > 3 {
        return false;
    }
    let t: String = line.chars().filter(|c| !c.is_whitespace()).collect();
    let Some(ch) = t.chars().next() else { return false };
    matches!(ch, '-' | '*' | '_') && t.len() >= 3 && t.chars().all(|c| c == ch)
}

fn setext(line: &str) -> bool {
    if indent(line) > 3 {
        return false;
    }
    let t = line.trim();
    !t.is_empty() && (t.chars().all(|c| c == '=') || t.chars().all(|c| c == '-'))
}

/// A list marker: its ordered start (None for a bullet), its marker char, the column of the
/// item content, and the text of the line after the marker.
fn marker(line: &str) -> Option<(Option<u64>, char, usize, String)> {
    let ind = indent(line);
    if ind > 3 {
        return None;
    }
    let t = line.trim_start();
    let (start, ch, width) = if let Some(ch) = t.chars().next().filter(|c| matches!(c, '-' | '*' | '+')) {
        (None, ch, 1)
    } else {
        let digits = t.chars().take_while(char::is_ascii_digit).count();
        let ch = t[digits..].chars().next().filter(|c| matches!(c, '.' | ')'))?;
        if !(1..=9).contains(&digits) {
            return None;
        }
        (Some(t[..digits].parse().ok()?), ch, digits + 1)
    };
    let rest = &t[width..];
    if rest.is_empty() {
        return Some((start, ch, ind + width + 1, String::new()));
    }
    let spaces = indent(rest);
    if spaces == 0 {
        return None;
    }
    // Five or more spaces: the content starts one space after the marker (code in the item).
    let gap = if spaces > 4 || blank(rest) { 1 } else { spaces };
    Some((start, ch, ind + width + gap, dedent(rest, gap)))
}

/// The cells of a table row: `| a | b |` or `a | b`. A `\|` stays in its cell.
fn cells(line: &str) -> Vec<String> {
    let t = line.trim();
    let t = t.strip_prefix('|').unwrap_or(t);
    let t = if t.ends_with('|') && !t.ends_with("\\|") { &t[..t.len() - 1] } else { t };
    let mut out = vec![String::new()];
    let mut esc = false;
    for ch in t.chars() {
        match ch {
            '|' if !esc => out.push(String::new()),
            _ => {
                if let Some(last) = out.last_mut() {
                    if esc && ch != '|' {
                        last.push('\\');
                    }
                    if ch != '\\' || esc {
                        last.push(ch);
                    }
                }
            }
        }
        esc = ch == '\\' && !esc;
    }
    out.into_iter().map(|c| c.trim().to_owned()).collect()
}

fn delimiter_row(line: &str) -> Option<usize> {
    if !line.contains('-') {
        return None;
    }
    let cs = cells(line);
    cs.iter()
        .all(|c| {
            let c = c.trim_start_matches(':').trim_end_matches(':');
            !c.is_empty() && c.chars().all(|ch| ch == '-')
        })
        .then_some(cs.len())
}

/// The tags that start an HTML block with any text after them (CommonMark 4.6, type 6).
const HTML_BLOCKS: &[&str] = &[
    "address", "article", "aside", "base", "basefont", "blockquote", "body", "caption", "center", "col", "colgroup", "dd", "details", "dialog", "dir", "div", "dl",
    "dt", "fieldset", "figcaption", "figure", "footer", "form", "frame", "frameset", "h1", "h2", "h3", "h4", "h5", "h6", "head", "header", "hr", "html", "iframe",
    "legend", "li", "link", "main", "menu", "menuitem", "nav", "noframes", "ol", "optgroup", "option", "p", "param", "search", "section", "summary", "table", "tbody",
    "td", "tfoot", "th", "thead", "title", "tr", "track", "ul",
];

/// The texts that end the raw HTML block that `line` starts (`skipHtml` drops the block). With no
/// text, a blank line ends it.
fn html(line: &str) -> Option<&'static [&'static str]> {
    if indent(line) > 3 {
        return None;
    }
    let t = line.trim_start();
    let name = t.strip_prefix('<')?;
    if name.starts_with("!--") {
        return Some(&["-->"]);
    }
    if name.starts_with('?') {
        return Some(&["?>"]);
    }
    if name.starts_with("![CDATA[") {
        return Some(&["]]>"]);
    }
    if name.strip_prefix('!').is_some_and(|r| r.starts_with(|c: char| c.is_ascii_alphabetic())) {
        return Some(&[">"]);
    }
    let (open, name) = name.strip_prefix('/').map_or((true, name), |n| (false, n));
    let (name, after) = name.split_at(name.find(|c: char| !c.is_ascii_alphanumeric()).unwrap_or(name.len()));
    let name = name.to_ascii_lowercase();
    let ends = after.is_empty() || after.starts_with(|c: char| c.is_whitespace() || c == '>');
    if open && ends && matches!(name.as_str(), "script" | "pre" | "style" | "textarea") {
        return Some(&["</script>", "</pre>", "</style>", "</textarea>"]);
    }
    // Each other tag must be whole and alone on its line.
    let block = (ends || after.starts_with("/>")) && HTML_BLOCKS.contains(&name.as_str());
    (block || t[tag(t)?..].trim().is_empty()).then_some(&[])
}

/// The length of the raw HTML at byte 0 of `s` (CommonMark 6.6): a whole tag, a comment, a
/// processing instruction, a declaration or a CDATA section.
fn tag(s: &str) -> Option<usize> {
    let to = |from: usize, end: &str| s[from..].find(end).map(|e| from + e + end.len());
    if s.starts_with("<!--") {
        // `<!-->` and `<!--->` are whole comments.
        return ["<!-->", "<!--->"].iter().find(|c| s.starts_with(**c)).map(|c| c.len()).or_else(|| to(4, "-->"));
    }
    if s.starts_with("<![CDATA[") {
        return to(9, "]]>");
    }
    if s.starts_with("<?") {
        return to(2, "?>");
    }
    let b = s.as_bytes();
    let alpha = |i: usize| b.get(i).is_some_and(u8::is_ascii_alphabetic);
    if s.starts_with("<!") {
        return if alpha(2) { to(2, ">") } else { None };
    }
    let span = |from: usize, ok: fn(u8) -> bool| from + b[from.min(b.len())..].iter().take_while(|c| ok(**c)).count();
    let space = |from: usize| span(from, |c| c.is_ascii_whitespace());
    let closing = b.get(1) == Some(&b'/');
    let start = if closing { 2 } else { 1 };
    if b.first() != Some(&b'<') || !alpha(start) {
        return None;
    }
    let mut i = span(start, |c| c.is_ascii_alphanumeric() || c == b'-');
    loop {
        let at = space(i);
        match *b.get(at)? {
            b'>' => return Some(at + 1),
            b'/' if !closing => return (b.get(at + 1) == Some(&b'>')).then_some(at + 2),
            c if !closing && at > i && (c.is_ascii_alphabetic() || c == b'_' || c == b':') => {
                i = span(at, |c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'.' | b':' | b'-'));
                let eq = space(i);
                if b.get(eq) == Some(&b'=') {
                    let v = space(eq + 1);
                    let quote = *b.get(v)?;
                    i = if matches!(quote, b'"' | b'\'') {
                        v + 2 + b[v + 1..].iter().position(|c| *c == quote)?
                    } else {
                        span(v, |c| !c.is_ascii_whitespace() && !matches!(c, b'"' | b'\'' | b'=' | b'<' | b'>' | b'`'))
                    };
                    if i == v {
                        return None;
                    }
                }
            }
            _ => return None,
        }
    }
}

/// Reads the blocks of `src`.
pub(crate) fn parse(src: &str) -> Vec<Block> {
    let lines: Vec<&str> = src.lines().collect();
    blocks(&lines.iter().map(|l| (*l).to_owned()).collect::<Vec<_>>(), 0)
}

/// The deepest nesting of quotes, lists, links and emphasis that the reader follows. Deeper
/// text stays plain, so a hostile brief cannot exhaust the stack.
const MAX_DEPTH: usize = 24;

fn blocks(lines: &[String], depth: usize) -> Vec<Block> {
    if depth > MAX_DEPTH {
        let text = lines.join("\n");
        return if blank(&text) { Vec::new() } else { vec![Block::Para(text.trim().to_owned())] };
    }
    let mut out = Vec::new();
    let mut para: Vec<String> = Vec::new();
    let flush = |para: &mut Vec<String>, out: &mut Vec<Block>| {
        if !para.is_empty() {
            out.push(Block::Para(para.join("\n")));
            para.clear();
        }
    };
    let mut i = 0;
    while i < lines.len() {
        let line = lines[i].as_str();
        if blank(line) {
            flush(&mut para, &mut out);
            i += 1;
            continue;
        }
        // A setext underline ends the paragraph as a heading. A `---` line is a rule otherwise.
        if !para.is_empty() && setext(line) {
            out.push(Block::Heading(para.join("\n")));
            para.clear();
            i += 1;
            continue;
        }
        if let Some((ch, n, ind)) = fence(line) {
            flush(&mut para, &mut out);
            let mut body = Vec::new();
            i += 1;
            while i < lines.len() {
                let l = lines[i].as_str();
                if let Some((c2, n2, _)) = fence(l)
                    && c2 == ch
                    && n2 >= n
                    && l.trim().chars().all(|c| c == ch)
                {
                    i += 1;
                    break;
                }
                body.push(dedent(l, ind));
                i += 1;
            }
            out.push(Block::Code(body.join("\n")));
            continue;
        }
        if para.is_empty() && indent(line) >= 4 {
            let mut body = Vec::new();
            while i < lines.len() && (indent(&lines[i]) >= 4 || blank(&lines[i])) {
                body.push(dedent(&lines[i], 4));
                i += 1;
            }
            while body.last().is_some_and(|l| blank(l)) {
                body.pop();
            }
            out.push(Block::Code(body.join("\n")));
            continue;
        }
        if let Some(h) = heading(line) {
            flush(&mut para, &mut out);
            out.push(Block::Heading(h));
            i += 1;
            continue;
        }
        if rule(line) {
            flush(&mut para, &mut out);
            out.push(Block::Rule);
            i += 1;
            continue;
        }
        if indent(line) <= 3 && line.trim_start().starts_with('>') {
            flush(&mut para, &mut out);
            let mut inner = Vec::new();
            while i < lines.len() && !blank(&lines[i]) {
                let t = lines[i].trim_start();
                match t.strip_prefix('>') {
                    Some(rest) => inner.push(rest.strip_prefix(' ').unwrap_or(rest).to_owned()),
                    // A lazy line goes on with the quoted paragraph.
                    None if !inner.is_empty() && marker(&lines[i]).is_none() && !rule(&lines[i]) && fence(&lines[i]).is_none() && heading(&lines[i]).is_none() => inner.push(lines[i].clone()),
                    None => break,
                }
                i += 1;
            }
            out.push(Block::Quote(blocks(&inner, depth + 1)));
            continue;
        }
        if let Some((start, ch, _, first)) = marker(line)
            // An empty item or a number other than 1 does not break a paragraph.
            && (para.is_empty() || (!blank(&first) && start.is_none_or(|n| n == 1)))
        {
            flush(&mut para, &mut out);
            let mut items = Vec::new();
            while i < lines.len() {
                let Some((s2, c2, content, first)) = marker(&lines[i]) else { break };
                if c2 != ch || s2.is_some() != start.is_some() {
                    break;
                }
                let mut body = vec![first];
                i += 1;
                while i < lines.len() {
                    let l = &lines[i];
                    if blank(l) {
                        // A blank line ends the item when the next text is not indented into it.
                        let next = lines[i + 1..].iter().find(|l| !blank(l));
                        if next.is_some_and(|n| indent(n) >= content) {
                            body.push(String::new());
                            i += 1;
                            continue;
                        }
                        break;
                    }
                    if indent(l) >= content {
                        body.push(dedent(l, content));
                    } else if marker(l).is_none() && !rule(l) && fence(l).is_none() && heading(l).is_none() && !body.last().is_some_and(|b| blank(b)) {
                        // A lazy continuation line of the item paragraph.
                        body.push(l.trim_start().to_owned());
                    } else {
                        break;
                    }
                    i += 1;
                }
                let task = body.first().and_then(|first| {
                    let state = match first.get(..4) {
                        Some("[ ] ") => false,
                        Some("[x] " | "[X] ") => true,
                        _ => return None,
                    };
                    Some(state)
                });
                if task.is_some() {
                    body[0] = body[0][4..].to_owned();
                }
                items.push(Item { task, blocks: blocks(&body, depth + 1) });
                // A blank line between items keeps the list.
                while i < lines.len() && blank(&lines[i]) && lines[i + 1..].iter().find(|l| !blank(l)).and_then(|n| marker(n)).is_some_and(|m| m.1 == ch) {
                    i += 1;
                }
            }
            out.push(Block::List { start, items });
            continue;
        }
        if para.is_empty()
            && line.contains('|')
            && let Some(n) = lines.get(i + 1).and_then(|l| delimiter_row(l))
            && cells(line).len() == n
        {
            let mut rows = vec![cells(line)];
            i += 2;
            while i < lines.len() && !blank(&lines[i]) && lines[i].contains('|') {
                let mut r = cells(&lines[i]);
                r.resize(n, String::new());
                rows.push(r);
                i += 1;
            }
            out.push(Block::Table(rows));
            continue;
        }
        if para.is_empty()
            && let Some(ends) = html(line)
        {
            while i < lines.len() && !(ends.is_empty() && blank(&lines[i])) {
                let l = lines[i].to_ascii_lowercase();
                i += 1;
                if ends.iter().any(|e| l.contains(e)) {
                    break;
                }
            }
            continue;
        }
        para.push(line.trim_start().to_owned());
        i += 1;
    }
    flush(&mut para, &mut out);
    out
}

/// The text of one inline run, its style marks and its link ranges (byte ranges of `text`).
#[derive(Debug, Default, PartialEq)]
pub(crate) struct Inline {
    pub text: String,
    pub marks: Vec<(usize, usize, Mark)>,
    pub links: Vec<(usize, usize, String)>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) enum Mark {
    Strong,
    Em,
    Code,
}

/// ASCII punctuation, which a backslash makes literal.
fn punct(c: char) -> bool {
    c.is_ascii_punctuation()
}

/// The end of a URL literal of GFM (`https://`, `http://`, `www.`): no trailing punctuation and
/// no `)` without its `(`.
fn url_end(s: &str) -> usize {
    let mut end = s.find(|c: char| c.is_whitespace() || c == '<').unwrap_or(s.len());
    loop {
        let t = &s[..end];
        match t.chars().last() {
            Some('?' | '!' | '.' | ',' | ':' | '*' | '_' | '~' | '\'' | '"' | ';') => end -= 1,
            Some(')') if t.matches(')').count() > t.matches('(').count() => end -= 1,
            _ => return end,
        }
    }
}

/// The destination of `(dest "title")` after a `]`, and the bytes it takes.
fn destination(s: &str) -> Option<(String, usize)> {
    let rest = s.strip_prefix('(')?;
    let body = rest.trim_start();
    let lead = rest.len() - body.len();
    let (dest, used) = if let Some(b) = body.strip_prefix('<') {
        let end = b.find('>')?;
        (b[..end].to_owned(), end + 2)
    } else {
        let mut depth = 0;
        let mut end = body.len();
        for (i, c) in body.char_indices() {
            match c {
                '(' => depth += 1,
                ')' if depth == 0 => {
                    end = i;
                    break;
                }
                ')' => depth -= 1,
                c if c.is_whitespace() => {
                    end = i;
                    break;
                }
                _ => {}
            }
        }
        (body[..end].to_owned(), end)
    };
    let after = &body[used..];
    let trimmed = after.trim_start();
    let close = if let Some(q) = trimmed.chars().next().filter(|c| matches!(c, '"' | '\'' | '(')) {
        let shut = if q == '(' { ')' } else { q };
        let t = &trimmed[1..];
        let e = t.find(shut)?;
        let tail = t[e + 1..].trim_start();
        tail.strip_prefix(')')?;
        after.len() - tail.len() + 1
    } else {
        trimmed.strip_prefix(')')?;
        after.len() - trimmed.len() + 1
    };
    Some((dest, 1 + lead + used + close))
}

/// The `]` that closes the `[` at byte 0 of `s`, past code spans and escapes.
fn close_bracket(s: &str) -> Option<usize> {
    let b = s.as_bytes();
    let (mut depth, mut i) = (0usize, 0);
    while i < b.len() {
        match b[i] {
            b'\\' => i += 1,
            b'`' => {
                let n = b[i..].iter().take_while(|c| **c == b'`').count();
                let run = "`".repeat(n);
                if let Some(e) = s[i + n..].find(&run) {
                    i += n + e + n - 1;
                } else {
                    i += n - 1;
                }
            }
            b'[' => depth += 1,
            b']' => {
                depth -= 1;
                if depth == 0 {
                    return Some(i);
                }
            }
            _ => {}
        }
        i += 1;
    }
    None
}

/// Can a run of `ch` at `at` open emphasis (left-flanking, and for `_` not inside a word)?
fn opens(s: &str, at: usize, n: usize, ch: char) -> bool {
    let before = s[..at].chars().last();
    let after = s[at + n..].chars().next();
    let left = after.is_some_and(|a| !a.is_whitespace()) && (!after.is_some_and(punct) || before.is_none_or(|b| b.is_whitespace() || punct(b)));
    left && (ch == '*' || before.is_none_or(|b| !b.is_alphanumeric()))
}

fn closes(s: &str, at: usize, n: usize, ch: char) -> bool {
    let before = s[..at].chars().last();
    let after = s[at + n..].chars().next();
    let right = before.is_some_and(|b| !b.is_whitespace()) && (!before.is_some_and(punct) || after.is_none_or(|a| a.is_whitespace() || punct(a)));
    right && (ch == '*' || after.is_none_or(|a| !a.is_alphanumeric()))
}

/// The closer of a `n`-long run of `ch` that opens at byte 0 of `s`.
fn find_closer(s: &str, ch: char, n: usize) -> Option<usize> {
    let b = s.as_bytes();
    let mut i = n;
    while i < b.len() {
        match b[i] {
            b'\\' => i += 2,
            b'`' => {
                let k = b[i..].iter().take_while(|c| **c == b'`').count();
                let run = "`".repeat(k);
                i += s[i + k..].find(&run).map_or(k, |e| k + e + k);
            }
            c if c as char == ch => {
                let k = b[i..].iter().take_while(|c| **c as char == ch).count();
                if k >= n && closes(s, i, n, ch) && i > n {
                    return Some(i);
                }
                i += k;
            }
            _ => i += 1,
        }
    }
    None
}

/// The pairs of the `n`-long run of `ch` that opens at byte `at` of `s` (the delimiter stack of
/// CommonMark). `Ok((marks, close))`: the outermost pair has 1 or 2 marks and closes `close` bytes
/// after `at`. `Err(k)`: the first `k` marks have no closer.
fn emphasis(s: &str, at: usize, n: usize, ch: char) -> Result<(usize, usize), usize> {
    struct Run {
        left: usize,
        len: usize,
        both: bool,
    }
    let b = s.as_bytes();
    let mut stack = vec![Run { left: n, len: n, both: closes(s, at, n, ch) }];
    let mut i = at + n;
    while i < b.len() {
        match b[i] {
            b'\\' => i += 2,
            b'`' => {
                let k = b[i..].iter().take_while(|c| **c == b'`').count();
                let run = "`".repeat(k);
                i += s[i + k..].find(&run).map_or(k, |e| k + e + k);
            }
            c if c as char == ch => {
                let len = b[i..].iter().take_while(|c| **c as char == ch).count();
                let (open, close) = (opens(s, i, len, ch), closes(s, i, len, ch));
                let mut left = len;
                while close && left > 0 {
                    // The rule of 3 of CommonMark.
                    let fits = |r: &Run| !(r.both || open) || (r.len + len) % 3 != 0 || (r.len % 3 == 0 && len % 3 == 0);
                    let Some(k) = stack.iter().rposition(fits) else { break };
                    stack.truncate(k + 1);
                    let used = if left >= 2 && stack[k].left >= 2 { 2 } else { 1 };
                    stack[k].left -= used;
                    if stack[k].left == 0 {
                        if k == 0 {
                            return Ok((used, i + len - left - at));
                        }
                        stack.pop();
                    }
                    left -= used;
                }
                if open && left > 0 {
                    stack.push(Run { left, len, both: close });
                }
                i += len;
            }
            _ => i += 1,
        }
    }
    Err(stack[0].left)
}

/// Reads the inline Markdown of `src`.
pub(crate) fn inline(src: &str) -> Inline {
    let mut out = Inline::default();
    walk(src, &mut out, None, 0);
    out
}

fn walk(s: &str, out: &mut Inline, link: Option<&str>, depth: usize) {
    if depth > MAX_DEPTH {
        out.text.push_str(s);
        return;
    }
    let mut i = 0;
    while i < s.len() {
        let rest = &s[i..];
        let c = rest.chars().next().unwrap_or_default();
        match c {
            '\\' => {
                let next = rest[1..].chars().next();
                match next {
                    Some(n) if punct(n) => {
                        out.text.push(n);
                        i += 1 + n.len_utf8();
                    }
                    // A backslash at a line end is a hard break.
                    Some('\n') => {
                        out.text.push('\n');
                        i += 2;
                    }
                    _ => {
                        out.text.push('\\');
                        i += 1;
                    }
                }
            }
            '`' => {
                let n = rest.chars().take_while(|c| *c == '`').count();
                let run = "`".repeat(n);
                let close = rest[n..].match_indices(&run).find(|(at, _)| !rest[n + at + n..].starts_with('`') && !rest[..n + at].ends_with('`'));
                match close {
                    Some((at, _)) => {
                        let mut body = rest[n..n + at].replace('\n', " ");
                        if body.len() > 2 && body.starts_with(' ') && body.ends_with(' ') && !body.trim().is_empty() {
                            body = body[1..body.len() - 1].to_owned();
                        }
                        let start = out.text.len();
                        out.text.push_str(&body);
                        out.marks.push((start, out.text.len(), Mark::Code));
                        i += n + at + n;
                    }
                    None => {
                        out.text.push_str(&run);
                        i += n;
                    }
                }
            }
            '!' if rest.starts_with("![") => {
                if let Some(end) = close_bracket(&rest[1..]).map(|e| e + 1)
                    && let Some((_, used)) = destination(&rest[end + 1..])
                {
                    // `img: ({ alt }) => <span>{alt || 'Image reference'}</span>`.
                    let mut alt = Inline::default();
                    walk(&rest[2..end], &mut alt, Some(""), depth + 1);
                    let alt = alt.text;
                    out.text.push_str(if alt.trim().is_empty() { "Image reference" } else { &alt });
                    i += end + 1 + used;
                } else {
                    out.text.push('!');
                    i += 1;
                }
            }
            '[' => {
                if let Some(end) = close_bracket(rest)
                    && let Some((dest, used)) = destination(&rest[end + 1..])
                {
                    let start = out.text.len();
                    let href = (link.is_none() && links::link_opens(&dest)).then_some(dest);
                    walk(&rest[1..end], out, href.as_deref().or(link), depth + 1);
                    if let Some(h) = href {
                        out.links.push((start, out.text.len(), h));
                    }
                    i += end + 1 + used;
                } else {
                    out.text.push('[');
                    i += 1;
                }
            }
            '<' => {
                let end = rest.find('>');
                let inner = end.map(|e| &rest[1..e]).unwrap_or_default();
                let auto = end.is_some() && !inner.contains(char::is_whitespace) && (inner.contains("://") || inner.contains('@') && !inner.contains(':'));
                if let (true, Some(e)) = (auto, end) {
                    let href = if inner.contains("://") { inner.to_owned() } else { format!("mailto:{inner}") };
                    push_link(out, inner, &href, link);
                    i += e + 1;
                } else if let Some(n) = tag(rest) {
                    // Inline HTML: `skipHtml` drops the tag.
                    i += n;
                } else {
                    out.text.push('<');
                    i += 1;
                }
            }
            'h' | 'w'
                if link.is_none()
                    && (rest.starts_with("https://") || rest.starts_with("http://") || rest.starts_with("www."))
                    && out.text.chars().last().is_none_or(|p| p.is_whitespace() || matches!(p, '(' | '*' | '_' | '~')) =>
            {
                let end = url_end(rest);
                let url = &rest[..end];
                if url.len() > 4 && url.contains('.') {
                    let href = if url.starts_with("www.") { format!("http://{url}") } else { url.to_owned() };
                    push_link(out, url, &href, link);
                    i += end;
                } else {
                    out.text.push(c);
                    i += 1;
                }
            }
            '*' | '_' | '~' => {
                let n = rest.chars().take_while(|x| *x == c).count();
                // `~~x~~` (and `~x~`) is GFM strikethrough. Rune spans have no line through, so
                // the text stays and the marks go.
                let pair = if c == '~' {
                    let want = n.min(2);
                    find_closer(rest, c, want).filter(|_| opens(s, i, want, c)).map(|close| (want, close)).ok_or(n)
                } else if opens(s, i, n, c) {
                    emphasis(s, i, n, c)
                } else {
                    Err(n)
                };
                if let Ok((want, close)) = pair {
                    let start = out.text.len();
                    walk(&rest[want..close], out, link, depth + 1);
                    match (c, want) {
                        ('~', _) => {}
                        (_, 2) => out.marks.push((start, out.text.len(), Mark::Strong)),
                        _ => out.marks.push((start, out.text.len(), Mark::Em)),
                    }
                    i += close + want;
                } else if let Err(plain) = pair {
                    out.text.push_str(&rest[..plain]);
                    i += plain;
                }
            }
            '\n' => {
                // A soft break stays a line break (`white-space: pre-wrap`). Spaces at a line end
                // are not text.
                let trimmed = out.text.trim_end_matches(' ').len();
                out.text.truncate(trimmed);
                out.text.push('\n');
                i += 1;
                while s[i..].starts_with(' ') {
                    i += 1;
                }
            }
            _ => {
                out.text.push(c);
                i += c.len_utf8();
            }
        }
    }
}

fn push_link(out: &mut Inline, label: &str, href: &str, outer: Option<&str>) {
    let start = out.text.len();
    out.text.push_str(label);
    if outer.is_none() && links::link_opens(href) {
        out.links.push((start, out.text.len(), href.to_owned()));
    }
}

/// `openAgentLink`: a URL opens in the Browser card, a job in the Jobs card, a file in the
/// editor (the same routes as the timeline links of the app).
fn open<S: ShellHost>(s: &mut S, href: &str, tx: &mut Tx) {
    let href = href.trim();
    if links::is_external_url(href) {
        tx.instant();
        s.act(Action::Local(marionette_ui::shell::BROWSER_URL.into(), Value::String(href.to_owned())));
        s.act(Action::Board(marionette_ui::BoardOp::Open("browser".into())));
    } else if links::is_job_id(href) {
        tx.instant();
        s.act(Action::Local(marionette_ui::shell::OPEN_JOB_ARTIFACT.into(), json!(false)));
        s.act(Action::Local(marionette_ui::shell::OPEN_JOB.into(), Value::String(href.to_owned())));
        s.act(Action::Board(marionette_ui::BoardOp::Open("swarm".into())));
    } else if let Some(req) = links::file_target(href).and_then(|t| links::open_request(&t)) {
        tx.instant();
        s.act(Action::Local(marionette_ui::shell::OPEN_FILE.into(), req));
    }
}

/// `font-size: ui-12; line-height: 1.7`.
const SIZE: f32 = 12.0;
const LH: f32 = SIZE * 1.7;
/// `code, pre`: `ui-11` mono.
const CODE: f32 = 11.0;

/// One run of inline text with its marks and its links.
fn run<S: ShellHost>(key: String, src: &str, weight: f32, color: rune::Color, lh: f32) -> El {
    let c = colors();
    let ir = inline(src);
    let spans: Vec<Span> = ir
        .marks
        .iter()
        .map(|(a, b, m)| match m {
            // `strong`: the bold weight of the browser.
            Mark::Strong => Span::new(*a, *b).weight(700.0),
            Mark::Em => Span::new(*a, *b).italic(),
            // `code`: `bg-panel2`, `rounded-[3px]`, `padding: 1px 3px`.
            Mark::Code => Span::new(*a, *b).mono().size(CODE).bg(c.panel2, 2.0),
        })
        .chain(ir.links.iter().map(|(a, b, _)| Span::new(*a, *b).color(c.accent).underline(c.accent)))
        .collect();
    let mut t = text(ir.text.clone()).key(key).font(sans(SIZE, weight, lh)).color(color).spans(spans).wrap().w_full();
    for (a, b, href) in &ir.links {
        t = t.link(rune::Link::new(*a..*b, href.clone()).href(href.clone()));
    }
    if !ir.links.is_empty() {
        t = t.on_link(|s: &mut S, id: &str, tx: &mut Tx| open(s, id, tx));
    }
    t
}

/// The CSS margins of a block (top, bottom): collapsed between siblings, 0 at the ends.
fn margins(b: &Block, in_item: bool) -> (f32, f32) {
    match b {
        Block::Para(_) if in_item => (0.0, 4.0),
        Block::Para(_) => (0.0, 12.0),
        Block::Heading(_) => (16.0, 6.0),
        Block::List { .. } => (8.0, 12.0),
        Block::Code(_) | Block::Quote(_) => (10.0, 10.0),
        // `<hr>`: 0.5em.
        Block::Rule => (6.0, 6.0),
        Block::Table(_) => (0.0, 0.0),
    }
}

/// The blocks of one container, with collapsed margins.
fn stack<S: ShellHost>(key: &str, bs: &[Block], color: rune::Color, in_item: bool) -> El {
    let mut out = col().key(key.to_owned()).w_full().min_w(0.0);
    let mut prev: Option<f32> = None;
    for (i, b) in bs.iter().enumerate() {
        let (top, bottom) = margins(b, in_item);
        let gap = prev.map_or(0.0, |p| p.max(top));
        out = out.child(block::<S>(format!("{key}-{i}"), b, color).mt(gap));
        prev = Some(bottom);
    }
    out
}

fn block<S: ShellHost>(key: String, b: &Block, color: rune::Color) -> El {
    let c = colors();
    match b {
        Block::Para(t) => run::<S>(key, t, 400.0, color, LH),
        // `h1-h4`: ui-12, weight 650, line height 1.45, `text-txt`.
        Block::Heading(t) => run::<S>(key, t, 650.0, c.txt, SIZE * 1.45),
        Block::Code(t) => col()
            .key(key.clone())
            .w_full()
            .min_w(0.0)
            .padding(9.0)
            .radius(5.0)
            .border(1.0, c.edge)
            .fill(c.bg)
            .child(text(t.clone()).key(format!("{key}-text")).font(code(CODE, 400.0, CODE * 1.7)).color(color).wrap().w_full()),
        // `border-left: 2px edge2; padding-left: 10px; text-muted`.
        Block::Quote(inner) => row()
            .key(key.clone())
            .w_full()
            .min_w(0.0)
            .child(el().key(format!("{key}-bar")).w(2.0).h_full().fill(c.edge2))
            .child(col().key(format!("{key}-body")).grow(1.0).min_w(0.0).pl(10.0).child(stack::<S>(&format!("{key}-q"), inner, c.muted, false))),
        Block::Rule => el().key(key).w_full().h(1.0).fill(c.edge),
        Block::List { start, items } => {
            let mut list = col().key(key.clone()).w_full().min_w(0.0);
            for (n, item) in items.iter().enumerate() {
                let mark = match start {
                    Some(s) => format!("{}.", s + n as u64),
                    None => "\u{2022}".to_owned(),
                };
                // `padding-left: 20px` on the list, `2px` on the item, the marker outside.
                let mut body = row().key(format!("{key}-{n}-row")).w_full().min_w(0.0).gap(6.0);
                if let Some(done) = item.task {
                    body = body.child(
                        el().key(format!("{key}-{n}-box"))
                            .size(10.0, 10.0)
                            .mt((LH - 10.0) / 2.0)
                            .radius(2.0)
                            .border(1.0, c.edge2)
                            .fill(if done { c.accent } else { rune::Color::TRANSPARENT }),
                    );
                }
                let content = stack::<S>(&format!("{key}-{n}-b"), &item.blocks, color, true);
                list = list.child(
                    row()
                        .key(format!("{key}-{n}"))
                        .w_full()
                        .min_w(0.0)
                        .mt(if n == 0 { 0.0 } else { 5.0 })
                        // `list-style: disc` stays on a task item too: the CSS does not remove it.
                        .child(row().key(format!("{key}-{n}-mark")).w(20.0).justify_end().pr(6.0).child(text(mark).key("mark").font(sans(SIZE, 400.0, LH)).color(color).single_line()))
                        .child(col().key(format!("{key}-{n}-col")).grow(1.0).min_w(0.0).pl(2.0).child(body.child(content.grow(1.0)))),
                );
            }
            list
        }
        // `th, td`: `border: 1px solid edge; padding: 5px 7px`.
        Block::Table(rows) => {
            let mut table = col().key(key.clone()).w_full().min_w(0.0).border(1.0, c.edge);
            for (r, cells) in rows.iter().enumerate() {
                let mut line = row().key(format!("{key}-r{r}")).w_full().min_w(0.0);
                for (k, cell) in cells.iter().enumerate() {
                    line = line.child(
                        col()
                            .key(format!("{key}-r{r}-c{k}"))
                            .grow(1.0)
                            .min_w(0.0)
                            .px(7.0)
                            .py(5.0)
                            .border(0.5, c.edge)
                            .child(run::<S>(format!("{key}-r{r}-c{k}-t"), cell, if r == 0 { 700.0 } else { 400.0 }, color, LH)),
                    );
                }
                table = table.child(line);
            }
            table
        }
    }
}

/// The prose of `src` (`.swarm-instruction-prose` content).
pub(crate) fn view<S: ShellHost>(key: &str, src: &str) -> El {
    stack::<S>(key, &parse(src), colors().txt, false)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blocks_of_a_task_brief() {
        let src = "# Goal\nFix the *parser*.\nSecond line\n\n- one\n- [x] two\n  more\n\n1. first\n2. second\n\n```rust\nlet a = 1;\n```\n\n> quoted\n\n---\n\n| a | b |\n| - | :-: |\n| 1 | 2 |\n";
        let b = parse(src);
        assert_eq!(b[0], Block::Heading("Goal".into()));
        assert_eq!(b[1], Block::Para("Fix the *parser*.\nSecond line".into()));
        let Block::List { start: None, items } = &b[2] else { panic!("{:?}", b[2]) };
        assert_eq!(items.len(), 2);
        assert_eq!(items[1].task, Some(true));
        assert_eq!(items[1].blocks, vec![Block::Para("two\nmore".into())]);
        assert!(matches!(&b[3], Block::List { start: Some(1), items } if items.len() == 2));
        assert_eq!(b[4], Block::Code("let a = 1;".into()));
        assert_eq!(b[5], Block::Quote(vec![Block::Para("quoted".into())]));
        assert_eq!(b[6], Block::Rule);
        assert_eq!(b[7], Block::Table(vec![vec!["a".into(), "b".into()], vec!["1".into(), "2".into()]]));
    }

    #[test]
    fn a_setext_heading_and_skipped_html() {
        assert_eq!(parse("Title\n=====\n\n<div>\nraw\n</div>\n\ntext"), vec![Block::Heading("Title".into()), Block::Para("text".into())]);
        assert_eq!(parse("## Head ##"), vec![Block::Heading("Head".into())]);
        assert_eq!(parse("#nohash"), vec![Block::Para("#nohash".into())]);
    }

    #[test]
    fn a_nested_list_and_a_list_after_text() {
        let b = parse("Steps:\n- a\n  - b\n- c");
        assert_eq!(b[0], Block::Para("Steps:".into()));
        let Block::List { items, .. } = &b[1] else { panic!() };
        assert_eq!(items.len(), 2);
        assert!(matches!(&items[0].blocks[1], Block::List { items, .. } if items.len() == 1));
    }

    #[test]
    fn inline_marks_and_code() {
        let i = inline("Use **bold** and _em_ with `a*b`");
        assert_eq!(i.text, "Use bold and em with a*b");
        assert_eq!(i.marks, vec![(4, 8, Mark::Strong), (13, 15, Mark::Em), (21, 24, Mark::Code)]);
        // `_` inside a word is text.
        assert_eq!(inline("snake_case_name").text, "snake_case_name");
        assert_eq!(inline(r"\*not em\*").text, "*not em*");
    }

    #[test]
    fn links_only_when_the_app_can_open_them() {
        let i = inline("See [docs](https://example.com/a) and [here](nowhere).");
        assert_eq!(i.text, "See docs and here.");
        assert_eq!(i.links, vec![(4, 8, "https://example.com/a".into())]);
        let i = inline("Go to https://example.com/x.");
        assert_eq!(i.text, "Go to https://example.com/x.");
        assert_eq!(i.links, vec![(6, 27, "https://example.com/x".into())]);
    }

    #[test]
    fn deep_nesting_stays_plain_text() {
        let quotes = ">".repeat(5000);
        assert!(!parse(&format!("{quotes} x")).is_empty());
        let lists = (0..200).map(|n| format!("{}- x", "  ".repeat(n))).collect::<Vec<_>>().join("\n");
        assert!(!parse(&lists).is_empty());
        let brackets = format!("{}x{}", "[".repeat(3000), "](https://example.com)".repeat(3000));
        assert!(inline(&brackets).text.contains('x'));
        let stars = format!("{}x{}", "*a ".repeat(3000), " a*".repeat(3000));
        assert!(inline(&stars).text.contains('x'));
    }

    #[test]
    fn a_line_that_only_looks_like_html_is_text() {
        assert_eq!(parse("<sid> is the session id\nread it"), vec![Block::Para("<sid> is the session id\nread it".into())]);
        assert_eq!(parse("</br\ntext"), vec![Block::Para("</br\ntext".into())]);
        assert_eq!(parse("<!-- a\n\nb -->\ntext"), vec![Block::Para("text".into())]);
        assert_eq!(parse("<my-tag a=\"1\">\nraw\n\ntext"), vec![Block::Para("text".into())]);
        assert_eq!(inline("Vec<u8, A> and x <y && z> w").text, "Vec<u8, A> and x <y && z> w");
        assert_eq!(inline("a <a href=\"x>y\">b</a> <!-- c --> d").text, "a b  d");
    }

    #[test]
    fn runs_of_three_and_marks_in_marks() {
        let i = inline("***never*** delete");
        assert_eq!(i.text, "never delete");
        assert!(i.marks.contains(&(0, 5, Mark::Strong)) && i.marks.contains(&(0, 5, Mark::Em)));
        let i = inline("**keep *this***");
        assert_eq!((i.text.as_str(), i.marks), ("keep this", vec![(5, 9, Mark::Em), (0, 9, Mark::Strong)]));
        let i = inline("*a **b** c*");
        assert_eq!((i.text.as_str(), i.marks), ("a b c", vec![(2, 3, Mark::Strong), (0, 5, Mark::Em)]));
        assert_eq!(inline("**a* b").text, "*a b");
        assert_eq!(inline("2 * 3 ** 4").text, "2 * 3 ** 4");
    }

    #[test]
    fn a_fence_after_a_quote_is_not_quoted() {
        assert_eq!(parse("> Important\n```\na\n\nb\n```\ntext"), vec![Block::Quote(vec![Block::Para("Important".into())]), Block::Code("a\n\nb".into()), Block::Para("text".into())]);
    }

    #[test]
    fn images_and_html_follow_the_react_parts() {
        assert_eq!(inline("![a chart](x.png)").text, "a chart");
        assert_eq!(inline("![](x.png)").text, "Image reference");
        assert_eq!(inline("a <b>bold</b> c").text, "a bold c");
        assert_eq!(inline("1 < 2").text, "1 < 2");
    }
}
