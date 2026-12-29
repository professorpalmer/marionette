//! The links of the terminal screen: http(s) URLs (`WebLinksAddon`) and file paths
//! (`lib/terminalPathLinks.ts` with `PATH_IN_TEXT` of `lib/clickableOutput.ts`). The path search is in `marionette_ui::text_links`. No I/O.

use marionette_ui::text_links::path_matches;

/// What a press on a terminal cell opens.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Link {
    /// An http(s) URL: the Browser card (`openAgentUrl`).
    Url(String),
    /// A file path, as `openAgentFile` reads it.
    Path(String),
}

/// One row of the screen.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ScreenRow {
    /// The text of each cell. The second cell of a wide character is empty.
    pub cells: Vec<String>,
    /// The next row continues this one: the terminal broke the line, not the program.
    pub wraps: bool,
}

impl ScreenRow {
    /// `translateToString(true)`: the text with no spaces at its end.
    fn text(&self) -> Vec<char> {
        let mut out: Vec<char> = self.cells.iter().flat_map(|c| c.chars()).collect();
        while out.last() == Some(&' ') {
            out.pop();
        }
        out
    }

    /// The text for a joined line: a row that wraps is full, so its last spaces are text.
    fn part(&self) -> Vec<char> {
        if self.wraps { self.cells.iter().flat_map(|c| c.chars()).collect() } else { self.text() }
    }

    /// The index in `text` of the char at column `col`.
    fn index(&self, col: usize) -> Option<usize> {
        let first = self.cells.get(..=col)?.iter().rposition(|c| !c.is_empty())?;
        let at = self.cells[..first].iter().map(|c| c.chars().count()).sum();
        (at < self.text().len()).then_some(at)
    }
}

/// The longest text that a URL search adds on each side (`_getWindowedLineStrings`).
const WINDOW: usize = 2048;

/// The link at column `col` of `rows[row]`, or none. A URL goes on over wrapped rows. A path is
/// in one row, as in React.
pub fn link_at(rows: &[ScreenRow], row: usize, col: usize) -> Option<Link> {
    let pressed = rows.get(row)?;
    let at = pressed.index(col)?;
    let (line, before) = joined(rows, row);
    if let Some(u) = url_at(&line, before + at) {
        return Some(Link::Url(u));
    }
    path_matches(&pressed.text()).into_iter().find(|m| (m.start..m.end).contains(&at)).map(|m| Link::Path(m.text))
}

/// `_getWindowedLineStrings`: the text of `rows[row]` with its wrapped neighbours, and the length
/// of the text before that row. Each side ends after a row with a space in it.
fn joined(rows: &[ScreenRow], row: usize) -> (Vec<char>, usize) {
    let mut line = rows[row].part();
    let mut before = 0;
    let mut top = row;
    if line.first() != Some(&' ') {
        while top > 0 && rows[top - 1].wraps && before < WINDOW {
            top -= 1;
            let mut text = rows[top].part();
            let end = text.contains(&' ');
            before += text.len();
            text.append(&mut line);
            line = text;
            if end {
                break;
            }
        }
    }
    let mut after = 0;
    let mut last = row;
    while rows[last].wraps && last + 1 < rows.len() && after < WINDOW {
        last += 1;
        let mut text = rows[last].part();
        let end = text.contains(&' ');
        after += text.len();
        line.append(&mut text);
        if end {
            break;
        }
    }
    (line, before)
}

/// `WebLinksAddon` `strictUrlRegex`:
/// `(https?|HTTPS?):[/]{2}[^\s"'!*(){}|\\\^<>`]*[^\s"':,.!?{}|\\\^~\[\]`()<>]`.
fn url_at(line: &[char], col: usize) -> Option<String> {
    let mid = |c: char| !c.is_whitespace() && !"\"'!*(){}|\\^<>`".contains(c);
    let last = |c: char| !c.is_whitespace() && !"\"':,.!?{}|\\^~[]`()<>".contains(c);
    let mut i = 0;
    while i < line.len() {
        let scheme = ["https://", "http://", "HTTPS://", "HTTP://"].iter().find(|p| {
            let p: Vec<char> = p.chars().collect();
            line[i..].starts_with(&p)
        });
        let Some(scheme) = scheme else {
            i += 1;
            continue;
        };
        let body = i + scheme.len();
        let run = line[body..].iter().take_while(|c| mid(**c)).count();
        // Greedy middle, then one last char: back off until the last char fits.
        let end = (0..=run).rev().find(|k| line.get(body + k).is_some_and(|c| last(*c))).map(|k| body + k + 1);
        if let Some(end) = end {
            if (i..end).contains(&col) {
                return Some(line[i..end].iter().collect());
            }
            i = end;
        } else {
            i = body;
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(s: &str, wraps: bool) -> ScreenRow {
        ScreenRow { cells: s.chars().map(String::from).collect(), wraps }
    }

    /// The link at `col` of a screen with the one row `s`.
    fn at(s: &str, col: usize) -> Option<Link> {
        link_at(&[row(s, false)], 0, col)
    }

    fn path(s: &str) -> Option<Link> {
        Some(Link::Path(s.into()))
    }

    #[test]
    fn urls_open_where_they_are_pressed() {
        let l = "see https://example.com/a?b=1. next";
        assert_eq!(at(l, 6), Some(Link::Url("https://example.com/a?b=1".into())));
        // The trailing dot is not part of it, and text outside is not a link.
        assert_eq!(at(l, 29), None);
        assert_eq!(at(l, 1), None);
        assert_eq!(at("(http://localhost:8080/x)", 3), Some(Link::Url("http://localhost:8080/x".into())));
        assert_eq!(at("x", 5), None);
        assert_eq!(link_at(&[], 0, 0), None);
    }

    #[test]
    fn a_wrapped_url_opens_whole_from_each_of_its_rows() {
        let rows = [row("go https://ex", true), row("ample.com/lon", true), row("g/path?q=1 ok", false), row("other", false)];
        let url = Some(Link::Url("https://example.com/long/path?q=1".into()));
        assert_eq!(link_at(&rows, 0, 5), url);
        assert_eq!(link_at(&rows, 1, 0), url);
        assert_eq!(link_at(&rows, 2, 9), url);
        assert_eq!(link_at(&rows, 2, 11), None);
        assert_eq!(link_at(&rows, 0, 1), None);
        // A space in the last column ends the URL.
        let rows = [row("https://a.example/b ", true), row("and more", false)];
        assert_eq!(link_at(&rows, 0, 3), Some(Link::Url("https://a.example/b".into())));
        assert_eq!(link_at(&rows, 1, 0), None);
        // The program ended the first line itself: two lines, no join.
        let rows = [row("https://a.example/b", false), row("c/d", false)];
        assert_eq!(link_at(&rows, 0, 3), Some(Link::Url("https://a.example/b".into())));
        assert_eq!(link_at(&rows, 1, 0), None);
    }

    #[test]
    fn a_wide_character_counts_two_columns() {
        let mut cells = vec!["\u{6f22}".to_owned(), String::new()];
        cells.extend(" https://a.example/b".chars().map(String::from));
        let rows = [ScreenRow { cells, wraps: false }];
        let url = Some(Link::Url("https://a.example/b".into()));
        assert_eq!(link_at(&rows, 0, 1), None);
        assert_eq!(link_at(&rows, 0, 2), None);
        assert_eq!(link_at(&rows, 0, 3), url);
        assert_eq!(link_at(&rows, 0, 21), url);
    }

    #[test]
    fn paths_open_with_their_line_tail() {
        assert_eq!(at("error: src/main.rs:12:4: bad", 9), path("src/main.rs:12:4"));
        assert_eq!(at("wrote /Users/dev/work/out.json.", 10), path("/Users/dev/work/out.json"));
        assert_eq!(at("open file:///Users/dev/work/a.ts now", 8), path("file:///Users/dev/work/a.ts"));
        // No extension, a version, or a plain word: no link.
        assert_eq!(at("cd /Users/dev/work", 5), None);
        assert_eq!(at("tar@6.2.1 ok", 5), None);
        assert_eq!(at("hello world", 2), None);
    }

    #[test]
    fn paths_keep_signs_spaces_and_quotes() {
        assert_eq!(at("see node_modules/@types/node/index.d.ts:3", 24), path("node_modules/@types/node/index.d.ts:3"));
        assert_eq!(at("new logo@2x.png", 5), path("logo@2x.png"));
        assert_eq!(at("src/c++/a+b.cc", 9), path("src/c++/a+b.cc"));
        assert_eq!(at("in \"/Users/dev/My Projects/my file.ts\" line", 15), path("/Users/dev/My Projects/my file.ts"));
        assert_eq!(at("in /Users/dev/My Projects/app.ts:7 now", 18), path("/Users/dev/My Projects/app.ts:7"));
        // The quotes are not part of the link.
        assert_eq!(at("'./a.ts'", 0), None);
        assert_eq!(at("'./a.ts'", 1), path("./a.ts"));
    }

    #[test]
    fn a_long_row_ends_the_search() {
        let l = format!("/{}", "a b/".repeat(2000));
        assert_eq!(at(&l, 3), None);
        assert_eq!(at(&"\u{e9}\u{6f22}".repeat(300), 3), None);
    }
}
