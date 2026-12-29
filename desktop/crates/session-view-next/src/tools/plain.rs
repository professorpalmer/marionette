//! A tool's text as Desktop shows it: ANSI escapes stripped (`tools/ansi.ts`), line ends made
//! `\n`, URLs made links (`LinkedText`), and a one-line subtitle's whitespace collapsed.

use std::borrow::Cow;
use std::ops::Range;

use rune::{El, Link, LinkPaint, Span, Tx, text};

use crate::TimelineHost;
use crate::palette::Pal;

/// `text` without ANSI escapes, as Desktop's `stripAnsi` (ansi-regex 6.3) removes them: an OSC
/// sequence through its BEL, `ESC \` or 0x9c terminator, and CSI and related escapes. An `ESC ]`
/// whose terminator hasn't streamed in yet is only an escape, so the text after it stays.
pub fn strip_ansi(text: &str) -> Cow<'_, str> {
    if !text.contains(['\u{1b}', '\u{9b}']) {
        return Cow::Borrowed(text);
    }
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find(['\u{1b}', '\u{9b}']) {
        out.push_str(&rest[..at]);
        let tail = &rest[at..];
        match escape_len(tail) {
            Some(n) => rest = &tail[n..],
            None => {
                let ch = tail.chars().next().map_or(1, char::len_utf8);
                out.push_str(&tail[..ch]);
                rest = &tail[ch..];
            }
        }
    }
    out.push_str(rest);
    Cow::Owned(out)
}

/// The byte length of the escape `s` starts with, if it is one.
fn escape_len(s: &str) -> Option<usize> {
    if let Some(payload) = s.strip_prefix("\u{1b}]") {
        let stop = payload.find(['\u{7}', '\u{1b}', '\u{9c}']);
        let end = stop.and_then(|i| {
            let t = &payload[i..];
            if t.starts_with('\u{7}') {
                Some(i + 1)
            } else if t.starts_with("\u{1b}\\") {
                Some(i + 2)
            } else if t.starts_with('\u{9c}') {
                Some(i + '\u{9c}'.len_utf8())
            } else {
                None
            }
        });
        if let Some(end) = end {
            return Some(2 + end);
        }
    }
    let lead = s.chars().next()?.len_utf8();
    let b = &s.as_bytes()[lead..];
    let mut i = b.iter().take_while(|c| b"[]()#;?".contains(c)).count();
    let start = i;
    // Parameters: up to four digits, then `;` or `:` and up to four digits, repeated.
    let digits = |from: usize| b[from..].iter().take(4).take_while(|c| c.is_ascii_digit()).count();
    let n = digits(i);
    if n > 0 {
        i += n;
        while i < b.len() && (b[i] == b';' || b[i] == b':') {
            i += 1;
            i += digits(i);
        }
    }
    let fin = |c: u8| c.is_ascii_digit() || matches!(c, b'A'..=b'P' | b'R'..=b'T' | b'Z' | b'c' | b'f'..=b'n' | b'q'..=b'u' | b'y' | b'=' | b'>' | b'<' | b'~');
    if b.get(i).is_some_and(|&c| fin(c)) {
        return Some(lead + i + 1);
    }
    // The pattern backtracks: a parameter's last digit can be the final byte.
    (i > start && b[i - 1].is_ascii_digit()).then_some(lead + i)
}

/// A shell's output as Desktop shows it: no ANSI escapes, `\n` line ends. Borrowed when there
/// is nothing to change.
pub fn clean(out: &str) -> Cow<'_, str> {
    let stripped = strip_ansi(out);
    if !stripped.contains('\r') {
        return stripped;
    }
    Cow::Owned(stripped.replace("\r\n", "\n").replace('\r', "\n"))
}

/// `s` on one line, collapsing runs of collapsible Unicode whitespace to single ASCII spaces
/// while preserving non-breaking and fixed-width spaces (`U+00A0`, `U+2007`, `U+202F`), matching
/// CSS `white-space: nowrap` for one-line trigger subtitles and args
/// (`packages/session-ui/src/components/basic-tool.css:107-110, 152-155`). Rune's `truncate_fade`
/// keeps hard line breaks, so uncollapsed multi-line text stacks past its fixed-height row and
/// paints over adjacent rows.
pub fn one_line(s: &str) -> String {
    rune::text::collapse_whitespace(s).into_owned()
}

pub use opencode_kit::model::one_line_prefix;

/// Like [`one_line`], reusing `s` without allocating when it is already a single normalized line.
pub fn one_line_owned(s: String) -> String {
    rune::text::collapse_whitespace_owned(s)
}

/// Characters that terminate a bare URL in prose: whitespace, control characters, ASCII
/// delimiters, CJK / fullwidth sentence punctuation and brackets, typographic quotes, guillemets,
/// horizontal ellipsis, and em dash. Stops before CJK punctuation (e.g. `https://example.com。下一句`)
/// while preserving non-ASCII IRI path characters (e.g. `https://zh.wikipedia.org/wiki/中文`).
fn url_stop(c: char) -> bool {
    c.is_whitespace()
        || c.is_control()
        || matches!(
            c,
            '<' | '>'
                | '"'
                | '\''
                | '`'
                | '\u{00AB}'
                | '\u{00BB}'
                | '\u{2014}'
                | '\u{2018}'..='\u{201F}'
                | '\u{2026}'
                | '\u{2039}'
                | '\u{203A}'
                | '\u{3001}'
                | '\u{3002}'
                | '\u{3008}'..='\u{3011}'
                | '\u{3014}'..='\u{301F}'
                | '\u{FE50}'..='\u{FE6B}'
                | '\u{FF01}'..='\u{FF0F}'
                | '\u{FF1A}'..='\u{FF20}'
                | '\u{FF3B}'..='\u{FF40}'
                | '\u{FF5B}'..='\u{FF65}'
        )
}

/// Strips trailing ASCII sentence punctuation and unmatched closing brackets from a scanned URL.
fn trim_url_end(s: &str, scheme: usize) -> &str {
    let mut url = s;
    while url.len() > scheme {
        let Some(last) = url.chars().next_back() else { break };
        let drop = match last {
            ',' | '.' | ';' | ':' | '!' | '?' => true,
            ')' => {
                let body = &url[scheme..];
                body.bytes().filter(|&b| b == b')').count() > body.bytes().filter(|&b| b == b'(').count()
            }
            ']' => {
                let body = &url[scheme..];
                body.bytes().filter(|&b| b == b']').count() > body.bytes().filter(|&b| b == b'[').count()
            }
            _ => false,
        };
        if !drop {
            break;
        }
        url = &url[..url.len() - last.len_utf8()];
    }
    url
}

/// The byte ranges of the http(s) URLs in `text`, without the sentence punctuation or closing
/// brackets after them (Desktop's `packages/session-ui/src/components/link-segments.ts`, extended
/// to stop at CJK and fullwidth sentence punctuation).
pub fn urls(text: &str) -> Vec<Range<usize>> {
    let mut out = Vec::new();
    let mut from = 0;
    // The scheme can be in capitals.
    let low = text.to_ascii_lowercase();
    while let Some(at) = low[from..].find("http").map(|i| from + i) {
        let tail = &text[at..];
        let scheme = if low[at..].starts_with("https://") { 8 } else if low[at..].starts_with("http://") { 7 } else { 0 };
        if scheme == 0 {
            from = at + 4;
            continue;
        }
        let end = tail.find(url_stop).unwrap_or(tail.len());
        let url = trim_url_end(&tail[..end], scheme);
        let rest = &url[scheme..];
        if !rest.is_empty() && !matches!(rest.as_bytes()[0], b'/' | b'?' | b'#' | b':') {
            out.push(at..at + url.len());
        }
        from = at + end.max(scheme);
    }
    out
}

/// The spill URIs in `text`: Marionette's `SPILL_IN_TEXT`
/// (`spill://[A-Za-z0-9._-]+/[A-Za-z0-9._-]+`, `lib/clickableOutput.ts`).
pub fn spills(text: &str) -> Vec<Range<usize>> {
    let ok = |b: u8| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-');
    let bytes = text.as_bytes();
    let run = |from: usize| (from..bytes.len()).find(|&i| !ok(bytes[i])).unwrap_or(bytes.len());
    let mut out = Vec::new();
    let mut from = 0;
    while let Some(at) = text[from..].find("spill://").map(|i| from + i) {
        let a = at + 8;
        let i = run(a);
        if i > a && bytes.get(i) == Some(&b'/') {
            let all = run(i + 1);
            let j = i + 1 + text[i + 1..all].trim_end_matches('.').len();
            // `spill://a/b/c` is no spill address, and neither is its start.
            if j > i + 1 && bytes.get(all) != Some(&b'/') {
                out.push(at..j);
                from = j;
                continue;
            }
        }
        from = a;
    }
    out
}

/// The links of one output text: its URLs, spill URIs and file paths (React
/// `tokenizeClickableOutput`), each a byte range.
#[derive(Default)]
struct Links {
    urls: Vec<Range<usize>>,
    spills: Vec<Range<usize>>,
    files: Vec<(Range<usize>, String)>,
}

/// The most texts [`links`] keeps. The cache clears when it is full.
const LINKS_CACHE: usize = 512;

thread_local! {
    static LINKS: std::cell::RefCell<std::collections::HashMap<String, std::rc::Rc<Links>>> = Default::default();
}

/// The links of `body`, found one time for each text and then kept: a view that draws the same
/// output on each frame does not scan it again.
fn links(body: &str) -> std::rc::Rc<Links> {
    if let Some(hit) = LINKS.with(|c| c.borrow().get(body).cloned()) {
        return hit;
    }
    let urls = urls(body);
    let spills = spills(body);
    let taken: Vec<Range<usize>> = urls.iter().chain(spills.iter()).cloned().collect();
    let files = super::out_paths::files(body, &taken);
    let found = std::rc::Rc::new(Links { urls, spills, files });
    LINKS.with(|c| {
        let mut c = c.borrow_mut();
        if c.len() >= LINKS_CACHE {
            c.clear();
        }
        c.insert(body.to_owned(), found.clone());
    });
    found
}

/// The link of a file path in output: `#file/` and the path with percent escapes. The host
/// opens it as a file (`marionette_ui::links::file_target`), a bare `README.md` too, as React
/// `openAgentFile` does. A plain path link opens only a path with a folder.
pub(crate) fn file_href(path: &str) -> String {
    let mut out = String::from("#file/");
    for b in path.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'.' | b'_' | b'~' | b'/') {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

/// `body` in `font` and `ink`, wrapping anywhere, its URLs underlined links that open in the
/// browser (`linked-text-link`: an underline at 40% of the text's colour, the base text colour
/// and a full underline under the pointer). The pointer keeps the arrow over them: official's is
/// a plain `<a>`, and `packages/ui/src/styles/base.css:84` gives every `a` `cursor: default`.
/// A file path opens the file (React `ClickableProcessOutput` `kind: "file"`, `openAgentFile`).
pub fn linked<S: TimelineHost>(p: &Pal, body: &str, font: rune::TextStyle, ink: rune::Color) -> El {
    let found = links(body);
    let (ranges, spills, files) = (&found.urls, &found.spills, &found.files);
    let mut t = text(body.to_owned()).font(font).color(ink).wrap_anywhere();
    if ranges.is_empty() && spills.is_empty() && files.is_empty() {
        return t;
    }
    // A spill URI or a file path is Marionette's `ClickableProcessOutput` button:
    // `text-accent/90` with an underline under the pointer only. The title of a spill is "Open
    // spilled output", of a file "Open <path>".
    let spill_ink = p.accent.alpha(0.9);
    let spans: Vec<Span> = ranges
        .iter()
        .map(|r| Span::new(r.start, r.end).underline(ink.alpha(0.4)))
        .chain(spills.iter().map(|r| Span::new(r.start, r.end).color(spill_ink)))
        .chain(files.iter().map(|(r, _)| Span::new(r.start, r.end).color(spill_ink)))
        .collect();
    t = t.spans(spans);
    for r in ranges {
        let url = &body[r.clone()];
        t = t.link(Link::new(r.clone(), url).hover(LinkPaint::new().color(p.text).underline(p.text)).help(url));
    }
    for r in spills {
        let uri = &body[r.clone()];
        t = t.link(Link::new(r.clone(), uri).hover(LinkPaint::new().color(spill_ink).underline(spill_ink)).help("Open spilled output"));
    }
    for (r, path) in files {
        t = t.link(Link::new(r.clone(), file_href(path)).hover(LinkPaint::new().color(spill_ink).underline(spill_ink)).help(format!("Open {path}")));
    }
    t.link_cursor(rune::Cursor::Default).on_link(|s: &mut S, url: &str, tx: &mut Tx| {
        tx.instant();
        s.open_link(url, tx);
    })
}

#[cfg(test)]
mod spill_tests {
    use super::spills;

    #[test]
    fn a_file_href_escapes_what_is_not_a_path_byte() {
        assert_eq!(super::file_href("README.md"), "#file/README.md");
        assert_eq!(super::file_href("/Users/dev/My Work/a.py:4"), "#file//Users/dev/My%20Work/a.py%3A4");
        assert_eq!(super::file_href("C:\\x\\é.rs"), "#file/C%3A%5Cx%5C%C3%A9.rs");
    }

    /// The spill URIs of a line, as `SPILL_IN_TEXT` finds them.
    #[test]
    fn finds_spill_uris() {
        let line = "saved to spill://f3caa9860da7/call_7. Next spill://x/ and spill://a/b-1.txt";
        let found: Vec<&str> = spills(line).into_iter().map(|r| &line[r]).collect();
        assert_eq!(found, ["spill://f3caa9860da7/call_7", "spill://a/b-1.txt"]);
    }
}
