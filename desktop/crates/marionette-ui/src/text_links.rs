//! The links in plain text: paths in a terminal row, and URLs, spills and paths in the output of a
//! tool. No I/O.
//!
//! React source: `lib/clickableOutput.ts` (`tokenizeClickableOutput`, `PATH_IN_TEXT`) and
//! `lib/terminalPathLinks.ts` (`findTerminalPathMatches`).

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::ops::Range;
use std::rc::Rc;

use icu_properties::CodePointMapData;
use icu_properties::props::{GeneralCategory, Script};
use icu_properties::script::ScriptWithExtensions;

use crate::links::{is_external_url, is_spill_uri, looks_like_file_path, looks_like_shell_command};

/// One link of an output text: its bytes, and what it opens (a URL, a `spill://` address or a path).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct OutputLink {
    pub range: Range<usize>,
    pub target: String,
}

/// The texts whose links are kept. A view asks for the links of an open card in each frame.
const KEPT: usize = 64;

thread_local! {
    static LINKS: RefCell<HashMap<String, Rc<Vec<OutputLink>>>> = RefCell::default();
}

/// `tokenizeClickableOutput`: the links of `text`, in order.
pub fn output_links(text: &str) -> Rc<Vec<OutputLink>> {
    LINKS.with_borrow_mut(|kept| {
        if let Some(l) = kept.get(text) {
            return l.clone();
        }
        if kept.len() >= KEPT {
            kept.clear();
        }
        let l = Rc::new(find_output_links(text));
        kept.insert(text.to_owned(), l.clone());
        l
    })
}

fn find_output_links(text: &str) -> Vec<OutputLink> {
    let mut out = Vec::new();
    let mut at = 0;
    for line in text.split_inclusive('\n') {
        let row = line.trim_end_matches(['\n', '\r']);
        let mut found = addresses(row);
        let chars: Vec<char> = row.chars().collect();
        // The byte of each char, and the end of the row.
        let bytes: Vec<usize> = row.char_indices().map(|(i, _)| i).chain([row.len()]).collect();
        for m in path_matches(&chars) {
            let range = bytes[m.start]..bytes[m.end];
            if !in_email(&chars, m.start, m.end) && !found.iter().any(|f| range.start < f.range.end && range.end > f.range.start) {
                found.push(OutputLink { range, target: m.text });
            }
        }
        found.sort_by_key(|l| l.range.start);
        out.extend(found.into_iter().map(|l| OutputLink { range: l.range.start + at..l.range.end + at, target: l.target }));
        at += line.len();
    }
    out
}

/// `URL_IN_TEXT` with `trimUrl`, and `SPILL_IN_TEXT`.
fn addresses(row: &str) -> Vec<OutputLink> {
    let mut out = Vec::new();
    let mut i = 0;
    while let Some(sep) = row[i..].find("://").map(|p| i + p) {
        let scheme = ["https", "http", "spill"].iter().find(|s| {
            let from = sep.wrapping_sub(s.len());
            row.get(from..sep).is_some_and(|got| if **s == "spill" { got == **s } else { got.eq_ignore_ascii_case(s) })
        });
        i = sep + 3;
        let Some(scheme) = scheme else { continue };
        let start = sep - scheme.len();
        let tail = &row[i..];
        let target = if *scheme == "spill" {
            let run = tail.find(|c: char| !(c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-' | '/'))).unwrap_or(tail.len());
            // The period at the end of a sentence is not a part of the address.
            let uri = row[start..i + run].trim_end_matches('.');
            is_spill_uri(uri).then_some(uri)
        } else {
            let run = tail.find(|c: char| c.is_whitespace() || "<>\"'`]".contains(c)).unwrap_or(tail.len());
            let url = trim_url(&row[start..i + run]);
            (url.len() > i - start && is_external_url(url)).then_some(url)
        };
        if let Some(t) = target {
            i = start + t.len();
            out.push(OutputLink { range: start..i, target: t.to_owned() });
        }
    }
    out
}

/// `trimUrl`: the address with no period and no `)` of the text around it. `Foo_(bar)` keeps its `)`.
fn trim_url(url: &str) -> &str {
    let mut u = url;
    loop {
        let closes = |head: &str| head.chars().fold(0_u32, |d, c| if c == '(' { d + 1 } else if c == ')' { d.saturating_sub(1) } else { d }) > 0;
        let cut = match u.chars().last() {
            Some(')') => !closes(&u[..u.len() - 1]),
            Some(c) => ".,;:!?".contains(c),
            None => false,
        };
        if !cut {
            return u;
        }
        u = &u[..u.len() - 1];
    }
}

/// `inEmail`: is the match a part of an address such as `john.doe+tag@example.com`?
fn in_email(row: &[char], start: usize, end: usize) -> bool {
    let part = |c: &char| word(*c) || matches!(c, '.' | '%' | '+' | '@' | '-');
    let from = start - row[..start].iter().rev().take_while(|c| part(c)).count();
    let to = end + row[end..].iter().take_while(|c| part(c)).count();
    let s: String = row[from..to].iter().collect();
    let two = s.split_once('@').is_some_and(|(a, b)| !a.is_empty() && !b.is_empty() && !b.contains('@') && !a.contains(['/', '\\']));
    two && !scaled_image(s.trim_end_matches(['.', '_', '-']))
}

/// `SCALED_IMAGE` (`logo@2x.png`).
fn scaled_image(s: &str) -> bool {
    let Some((_, tail)) = s.rsplit_once('@') else { return false };
    let (b, tail) = (tail.as_bytes(), strip_line_tail(tail));
    b.len() > 3
        && b[0].is_ascii_digit()
        && &b[1..3] == b"x."
        && tail.get(3..).is_some_and(|e| ["png", "jpg", "jpeg", "webp", "gif", "avif", "heic"].iter().any(|x| e.eq_ignore_ascii_case(x)))
}

/// `TerminalPathMatch`: the path, and its place in the row.
#[derive(Debug, PartialEq, Eq)]
pub struct PathMatch {
    pub text: String,
    pub start: usize,
    pub end: usize,
}

/// The part of a row that the path search reads. The matcher calls itself for each char, so this
/// also bounds its stack.
const PATH_ROW: usize = 512;

/// `findTerminalPathMatches`.
pub fn path_matches(line: &[char]) -> Vec<PathMatch> {
    // A long row ends before the word at the limit, so no link has only the first half of a path.
    let line = match line.get(..=PATH_ROW) {
        Some(head) => &head[..head.iter().rposition(|&c| !word_plus(c) && !matches!(c, '.' | '@' | ':' | '/' | '\\' | '~')).unwrap_or(0)],
        None => line,
    };
    let forms = path_in_text();
    let run = Run { s: line, steps: Cell::new(0) };
    let mut out: Vec<PathMatch> = Vec::new();
    let mut i = 0;
    while i < line.len() && run.steps.get() <= STEP_LIMIT {
        let mut found = None;
        let hit = forms.m(&run, i, &mut |end| {
            found = Some(end);
            true
        });
        let Some(end) = found.filter(|_| hit) else {
            i += 1;
            continue;
        };
        let (mut a, mut b) = (i, end);
        i = end;
        if matches!(line[a], '"' | '\'') {
            // The link is the path between the quotes, also between two different ones.
            a += 1;
            b -= 1;
        } else if no_ends(line, a, b) {
            continue;
        }
        let token: String = line[a..b].iter().collect();
        let bare = strip_line_tail(&token);
        if bare.is_empty() || looks_like_shell_command(bare) || !looks_like_file_path(bare) {
            continue;
        }
        // The pattern leaves out the first `/` signs of `file:///a/b.ts`, and the scheme.
        while a > 0 && line[a - 1] == '/' {
            a -= 1;
        }
        if ends_with_file_scheme(&line[..a]) {
            a -= 5;
        }
        let text: String = line[a..b].iter().collect();
        if looks_like_file_path(&text) && !out.iter().any(|k| a < k.end && b > k.start) {
            out.push(PathMatch { text, start: a, end: b });
        }
    }
    out
}

/// A character of a script that joins its words, or joins them to a name: Chinese, Japanese and
/// Korean, Yi, Thai, Lao, Burmese and Khmer. The extensions give `ー` to Japanese.
fn unspaced(c: char) -> bool {
    type S = Script;
    let scripts = [S::Han, S::Hiragana, S::Katakana, S::Hangul, S::Bopomofo, S::Yi, S::Thai, S::Lao, S::Myanmar, S::Khmer];
    !c.is_ascii() && scripts.iter().any(|s| ScriptWithExtensions::new().has_script(c, *s))
}

fn sep(c: char) -> bool {
    matches!(c, '/' | '\\')
}

/// `file:`, in any case.
fn ends_with_file_scheme(s: &[char]) -> bool {
    s.last_chunk::<5>().is_some_and(|c| c.iter().collect::<String>().eq_ignore_ascii_case("file:"))
}

/// In `修改了a.rs和b.rs` nothing tells where a name starts or ends, so text with such letters gives
/// no link. A path from the root, with a space around it and its period at the end, is clear.
fn no_ends(line: &[char], a: usize, b: usize) -> bool {
    let part = |c: &char| word_plus(*c) || matches!(c, '.' | '@' | '~') || sep(*c);
    // A `file:` address has more of these before its path.
    let slash = a - line[..a].iter().rev().take_while(|c| **c == '/').count();
    let start = if ends_with_file_scheme(&line[..slash]) { slash } else { a };
    let from = a - line[..a].iter().rev().take_while(|c| part(c)).count();
    let mut to = b + line[b..].iter().take_while(|c| part(c)).count();
    while to > b && line[to - 1] == '.' {
        to -= 1;
    }
    let Some(last) = line[from..to].iter().rposition(|&c| unspaced(c)).map(|p| p + from) else { return false };
    let root = sep(line[a]) || line[a..].starts_with(&['~', '/']) || line.get(a + 1) == Some(&':');
    // The end of a name comes after its period: `/a/b.rs和c.rs`.
    let ended = line[a.min(last)..last].split(|&c| sep(c)).any(|name| name.iter().position(|&c| c == '.').is_some_and(|p| name[p..].iter().any(|&c| unspaced(c))))
        || line[a.min(last)..last].iter().rposition(|&c| sep(c) || c == '.').is_some_and(|p| line[a.min(last) + p] == '.');
    // `/a/b에서 c.rs`: a word of the sentence on a name, or a folder with a space. Nobody can tell.
    let part = &line[a..b];
    let mixed = (1..part.len()).any(|i| part[i] == ' ' && unspaced(part[i - 1]) && part[..i].iter().rev().find(|c| !unspaced(**c)).is_some_and(|c| c.is_ascii_alphanumeric()));
    !root || (from, to) != (start, b) || ended || mixed
}

/// Removes `(?::\d+){1,2}$`.
fn strip_line_tail(s: &str) -> &str {
    let mut bare = s;
    for _ in 0..2 {
        match bare.rsplit_once(':') {
            Some((head, n)) if !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit()) => bare = head,
            _ => break,
        }
    }
    bare
}

// ---- `PATH_IN_TEXT` ----

/// A node of the pattern. [`Pat::m`] matches it as JavaScript does: alternatives in order and
/// greedy repeats with backtracking, so the same text gives the same link.
enum Pat {
    Set(fn(char) -> bool),
    Seq(Vec<Pat>),
    Alt(Vec<Pat>),
    Rep(Box<Pat>, usize, usize),
    /// `(?:^|(?<=[\s(\[{]))`.
    Boundary,
    /// `(?=[^\n]* )`: the rest of the row holds a space.
    SpaceAhead,
    /// `(?!\w)`.
    NoWordAhead,
}

/// The work limit of one press. The search of a row that needs more ends with the links so far,
/// so a hostile row cannot stall a frame.
const STEP_LIMIT: usize = 500_000;

struct Run<'a> {
    s: &'a [char],
    steps: Cell<usize>,
}

impl Pat {
    fn m(&self, r: &Run, i: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
        r.steps.set(r.steps.get() + 1);
        if r.steps.get() > STEP_LIMIT {
            return false;
        }
        let next = r.s.get(i).copied();
        match self {
            Pat::Set(f) => next.is_some_and(f) && k(i + 1),
            Pat::Seq(v) => seq(v, r, i, k),
            Pat::Alt(v) => v.iter().any(|a| a.m(r, i, k)),
            Pat::Rep(p, min, max) => rep(p, *min, *max, r, i, 0, k),
            Pat::Boundary => (i == 0 || r.s[i - 1].is_whitespace() || matches!(r.s[i - 1], '(' | '[' | '{')) && k(i),
            Pat::SpaceAhead => r.s[i..].contains(&' ') && k(i),
            Pat::NoWordAhead => !next.is_some_and(word) && k(i),
        }
    }
}

fn seq(v: &[Pat], r: &Run, i: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    match v.split_first() {
        None => k(i),
        Some((first, rest)) => first.m(r, i, &mut |j| seq(rest, r, j, &mut *k)),
    }
}

fn rep(p: &Pat, min: usize, max: usize, r: &Run, i: usize, count: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    (count < max && p.m(r, i, &mut |j| j != i && rep(p, min, max, r, j, count + 1, &mut *k))) || (count >= min && k(i))
}

fn times(p: Pat, min: usize, max: usize) -> Pat {
    Pat::Rep(Box::new(p), min, max)
}
fn plus(p: Pat) -> Pat {
    times(p, 1, usize::MAX)
}
fn star(p: Pat) -> Pat {
    times(p, 0, usize::MAX)
}

/// JS `\w` without the `u` flag.
fn word(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}
/// A letter of a folder or file name. JavaScript has ASCII only: a home folder can be `/home/josé`,
/// also with the accent as its own char. A variation selector is a mark too, but it is the end of
/// an emoji before the path.
fn word_dash(c: char) -> bool {
    use GeneralCategory::{NonspacingMark, SpacingMark};
    word(c)
        || c == '-'
        || !c.is_ascii()
            && (c.is_alphanumeric()
                || !matches!(c, '\u{fe00}'..='\u{fe0f}') && matches!(CodePointMapData::<GeneralCategory>::new().get(c), NonspacingMark | SpacingMark))
}
fn word_plus(c: char) -> bool {
    word_dash(c) || c == '+'
}
const SPACE: Pat = Pat::Set(|c| c == ' ');
const DOT: Pat = Pat::Set(|c| c == '.');
const SEP: Pat = Pat::Set(|c| matches!(c, '/' | '\\'));
const DIGIT: Pat = Pat::Set(|c| c.is_ascii_digit());
const QUOTE: Pat = Pat::Set(|c| matches!(c, '"' | '\''));

/// `(?:[A-Za-z]:[\\/]|~?\/|\.{1,2}[\\/])`.
fn prefix() -> Pat {
    Pat::Alt(vec![
        Pat::Seq(vec![Pat::Set(|c| c.is_ascii_alphabetic()), Pat::Set(|c| c == ':'), SEP]),
        Pat::Seq(vec![times(Pat::Set(|c| c == '~'), 0, 1), Pat::Set(|c| c == '/')]),
        Pat::Seq(vec![times(DOT, 1, 2), SEP]),
    ])
}

/// `PATH_DIR`: `[\w.@-][\w.@+-]*`.
fn dir() -> Pat {
    Pat::Seq(vec![Pat::Set(|c| word_dash(c) || matches!(c, '.' | '@')), star(Pat::Set(|c| word_plus(c) || matches!(c, '.' | '@')))])
}

/// `PATH_SEG`: `(?:[\w-]+(?: [\w-]+)+|PATH_DIR)`.
fn segment() -> Pat {
    let spaced = Pat::Seq(vec![plus(Pat::Set(word_dash)), plus(Pat::Seq(vec![SPACE, plus(Pat::Set(word_dash))]))]);
    Pat::Alt(vec![spaced, dir()])
}

/// `(?:\.[\w+-]+)*` and `SCALE` (`(?:@\dx)?`).
fn dotted_and_scale() -> [Pat; 2] {
    [
        star(Pat::Seq(vec![DOT, plus(Pat::Set(word_plus))])),
        times(Pat::Seq(vec![Pat::Set(|c| c == '@'), DIGIT, Pat::Set(|c| c == 'x')]), 0, 1),
    ]
}

/// `\.\w{1,max}`.
fn extension(max: usize) -> [Pat; 2] {
    [DOT, times(Pat::Set(word), 1, max)]
}

/// `(?::\d+){0,2}`.
fn line_tail() -> Pat {
    times(Pat::Seq(vec![Pat::Set(|c| c == ':'), plus(DIGIT)]), 0, 2)
}

/// `PATH_IN_TEXT`: a quoted path, a path with spaces, then a path or a file name with none.
fn path_in_text() -> Pat {
    let mut quoted = vec![QUOTE, prefix(), star(Pat::Seq(vec![segment(), SEP]))];
    // `PATH_FILE`.
    quoted.extend([Pat::Set(word_dash), star(Pat::Set(word_plus)), star(Pat::Seq(vec![SPACE, plus(Pat::Set(word_plus))]))]);
    quoted.extend(dotted_and_scale());
    quoted.extend(extension(8));
    quoted.extend([line_tail(), QUOTE]);

    let mut spaced = vec![Pat::Boundary, prefix(), Pat::SpaceAhead, plus(Pat::Seq(vec![segment(), SEP]))];
    spaced.extend([Pat::Set(word_dash), star(Pat::Set(word_plus))]);
    spaced.extend(dotted_and_scale());
    spaced.extend(extension(8));
    spaced.extend([Pat::NoWordAhead, line_tail()]);

    let mut classic = vec![times(prefix(), 0, 1), star(Pat::Seq(vec![dir(), SEP]))];
    classic.extend([Pat::Set(|c| word_dash(c) || c == '.'), star(Pat::Set(|c| word_plus(c) || c == '.'))]);
    let [_, scale] = dotted_and_scale();
    classic.push(scale);
    classic.extend(extension(12));
    classic.extend([Pat::NoWordAhead, line_tail()]);

    Pat::Alt([quoted, spaced, classic].into_iter().map(Pat::Seq).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn links(text: &str) -> Vec<String> {
        output_links(text).iter().map(|l| l.target.clone()).collect()
    }

    #[test]
    fn the_output_of_a_tool_has_links() {
        assert_eq!(links("see https://example.com/a_(b). Then (http://localhost:80/x)"), ["https://example.com/a_(b)", "http://localhost:80/x"]);
        assert_eq!(links("Read spill://sess/call_1.txt."), ["spill://sess/call_1.txt"]);
        assert_eq!(links("error at src/lib.rs:12:4 and /tmp/a.py"), ["src/lib.rs:12:4", "/tmp/a.py"]);
        assert_eq!(links("logo@2x.png"), ["logo@2x.png"]);
        assert_eq!(links("open \"/tmp/a b.rs' now"), ["/tmp/a b.rs"]);
        assert!(links("mail john.doe+tag@example.com now").is_empty());
        assert!(links("https:// and plain words, exit 1").is_empty());
        for path in ["/home/jos\u{e9}/project/src/a.rs", "C:\\Users\\Jose\u{301}\\proj\\a.rs"] {
            assert_eq!(links(&format!("at {path}")), [path]);
        }
        // No link has only a part of a name, or the words around it.
        for (text, want) in [
            ("在 src/a.rs 和 /tmp/b.py:3", &["src/a.rs", "/tmp/b.py:3"][..]),
            ("修改了src/a.rs和src/b.rs", &[]),
            ("项目_v2/src/a.rs", &[]),
            ("Q3报告_v2.xlsx", &[]),
            ("/home/u/v1.2版本/a.rs", &[]),
            ("已写入/tmp/out.png", &[]),
            ("/tmp/a.rs和/tmp/b.rs", &[]),
            ("report.v2最终.docx", &[]),
            ("ดูไฟล์src/a.rs", &[]),
            ("//修改了src/a.rs", &[]),
            ("\u{1b001}src/a.rs", &[]),
            ("\u{aa60}src/a.rs", &[]),
            ("データーsrc/a.rs", &[]),
            ("/home/ကျွန်တော်/a.rs", &["/home/ကျွန်တော်/a.rs"]),
            ("\u{26a0}\u{fe0f}src/a.rs", &["src/a.rs"]),
            ("/home/u/app에서 src/a.rs", &[]),
            ("/home/u/我的 文档/a.rs", &["/home/u/我的 文档/a.rs"]),
            ("file:///tmp/项目/a.rs", &["file:///tmp/项目/a.rs"]),
            ("FILE:///tmp/项目/a.rs", &["FILE:///tmp/项目/a.rs"]),
            ("\u{ffa1}\u{ffa2}src/a.rs", &[]),
            ("/home/项目/iOS开发2024/a.rs.", &["/home/项目/iOS开发2024/a.rs"]),
            ("C:\\项目\\报告.xlsx", &["C:\\项目\\报告.xlsx"]),
            ("/home/u/ข้อมูล/a.rs", &["/home/u/ข้อมูล/a.rs"]),
            ("ảnh/a.png", &["ảnh/a.png"]),
        ] {
            assert_eq!(links(text), want, "{text}");
        }
    }

    /// The search ends in a long row. A path at that point gives no link to its first half.
    #[test]
    fn a_path_at_the_end_of_the_search_is_not_cut() {
        let row = format!("{} src/config.json", "x ".repeat((PATH_ROW - 14) / 2));
        assert!(links(&row).is_empty(), "{:?}", links(&row));
    }

    #[test]
    fn a_link_names_its_bytes_in_the_whole_text() {
        let text = "h\u{e9}llo\r\n  \u{4f60} src/a.rs:3\nhttps://a.example/b";
        let found = output_links(text);
        let shown: Vec<&str> = found.iter().map(|l| &text[l.range.clone()]).collect();
        assert_eq!(shown, ["src/a.rs:3", "https://a.example/b"]);
    }
}
