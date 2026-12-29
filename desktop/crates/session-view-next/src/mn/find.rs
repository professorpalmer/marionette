//! Find in chat (React `TranscriptFindBar.tsx`, `useTranscriptFind.tsx`, `lib/transcriptFind.ts`):
//! Cmd/Ctrl+F opens a bar over the chat. The query matches user messages, steers and assistant
//! text (not worker previews), without case, one match for each occurrence. Enter goes to the
//! next match, Shift+Enter to the previous one, Escape closes the bar.
//!
//! [`sync`] keeps the matches for each frame. It keeps the row texts of each message and reads
//! a message again only when it changes. It searches all rows again only for a new query.

use std::collections::HashMap;
use std::hash::{Hash, Hasher};
use std::ops::Range;

use opencode_kit::model::{Message, Part, Transcript};
use rune::{Cursor, El, Icon, Key, TextHighlight, Tx, icon, row, text};
use rune_kit::TextInput;

use super::{EDGE2, FAINT, MUTED, PANEL, PANEL2, TXT, UI_11, UI_12, tone};
use crate::TimelineHost;
use crate::palette::{Pal, kit};
use crate::style::mn_rem;
use crate::table_fmt::strip_container_prefix;

/// One match (`FindMatch`): the timeline row key that holds it and the occurrence in that row.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Match {
    pub row: String,
    pub occurrence: usize,
}

/// The searchable text of one row, lowercased, with the source span of each of its bytes.
#[derive(Clone, Debug, Default)]
struct RowText {
    key: String,
    lower: String,
    /// For each byte of `lower`: the byte range of its char in the row source.
    spans: Vec<(u32, u32)>,
    /// The source range of each occurrence of the current query, one `Vec` each (the shape
    /// of `TimelineHost::find_row_hits`).
    hits: Vec<Vec<Range<usize>>>,
}

/// The rows of one message and the stamp they were read at.
#[derive(Debug, Default)]
struct MsgRows {
    id: String,
    stamp: u64,
    rows: Vec<RowText>,
}

/// The state of the bar.
#[derive(Default)]
pub struct Find {
    pub open: bool,
    pub(crate) query: rune::TextEdit,
    /// `active`: -1 when no match is current.
    pub(crate) active: i64,
    /// The session of the bar. A switch to another session closes it.
    session: String,
    /// The focused element before the bar opened, to give the focus back on close.
    before: Option<String>,
    /// The query of the current hits.
    searched: String,
    /// The transcript stamp of the last sync.
    seen: u64,
    /// `Transcript::structural_rev` of the last sync: while it stays, only the open reply and
    /// the messages after it can change.
    rev: u64,
    msgs: Vec<MsgRows>,
    matches: Vec<Match>,
    /// Row key to `(message, row)` in `msgs`, for the rows with hits.
    index: HashMap<String, (usize, usize)>,
    /// The match that the view last scrolled to.
    target: Option<(String, usize)>,
    /// Changes for each new query, open and close: part of the find stamp of each row.
    generation: u64,
}

/// `occurrences`: non-overlapping, from the left.
pub fn occurrences(haystack: &str, needle: &str) -> usize {
    if needle.is_empty() { 0 } else { haystack.matches(needle).count() }
}

/// `findMatches` over `(row key, text)` pairs.
pub fn find_matches<'a>(rows: impl IntoIterator<Item = (String, &'a str)>, query: &str) -> Vec<Match> {
    let needle = query.trim().to_lowercase();
    if needle.is_empty() {
        return Vec::new();
    }
    let mut out = Vec::new();
    for (row, body) in rows {
        let n = occurrences(&body.to_lowercase(), &needle);
        out.extend((0..n).map(|occurrence| Match { row: row.clone(), occurrence }));
    }
    out
}

/// `stepMatch`.
pub fn step_match(active: i64, total: usize, delta: i64) -> i64 {
    if total == 0 {
        return -1;
    }
    let total = total as i64;
    if active < 0 {
        return if delta > 0 { 0 } else { total - 1 };
    }
    (active + delta + total).rem_euclid(total)
}

/// The active match after a new search (`setActive` in `useTranscriptFind`): the first match
/// for a new query, else the old place, clamped.
pub fn after_search(active: i64, total: usize, new_query: bool) -> i64 {
    if total == 0 {
        -1
    } else if new_query || active < 0 {
        0
    } else {
        active.min(total as i64 - 1)
    }
}

/// The status text.
pub fn status(query: &str, active: i64, total: usize) -> String {
    if query.trim().is_empty() {
        String::new()
    } else if total == 0 {
        "No results".to_owned()
    } else {
        format!("{} of {total}", active + 1)
    }
}

/// The kept chars of Markdown `src` for the search (`stripMarkdownForPretext`, in part), each
/// with its source byte range: emphasis, code and heading marks go, a link keeps its text, and
/// code keeps each character. A mark that marks nothing (`*.rs`) shows, so it stays.
fn markdown_chars(src: &str, mut f: impl FnMut(char, usize, usize)) {
    let mut next = 0;
    let mut fence = None;
    for line in src.split('\n') {
        let at = next;
        next += line.len() + 1;
        if at > 0 {
            // The newline of the line before.
            f('\n', at - 1, at);
        }
        if !crate::timeline::step_fence(&mut fence, line) && let Some(open) = &fence {
            let (_, quote, code) = strip_container_prefix(line, open.quotes);
            let base = at + quote.len();
            code.char_indices().for_each(|(i, c)| f(c, base + i, base + i + c.len_utf8()));
            continue;
        }
        let text = strip_container_prefix(line, usize::MAX).2.trim_start();
        let words = text.trim_start_matches('#');
        let heading = (1..=6).contains(&(text.len() - words.len())) && (words.is_empty() || words.starts_with(char::is_whitespace));
        let body = if heading { words.trim_start() } else { text };
        let base = at + line.len() - body.len();
        let marks = emphasis_marks(body);
        let mut i = 0;
        while let Some(c) = body[i..].chars().next() {
            let start = i;
            i += c.len_utf8();
            match c {
                '`' => {
                    let ticks = body[start..].bytes().take_while(|&b| b == b'`').count();
                    i = start + ticks;
                    if let Some(len) = crate::turns::thought_fold::code_end(&body[i..], ticks) {
                        body[i..i + len].char_indices().for_each(|(k, c)| f(c, base + i + k, base + i + k + c.len_utf8()));
                        i += len + ticks;
                    }
                }
                '*' | '_' | '~' if marks.get(start) == Some(&true) => {}
                '[' if body[i..].contains("](") => {}
                ']' if body[i..].starts_with('(') => i = body[i..].find(')').map_or(body.len(), |n| i + n + 1),
                _ => f(c, base + start, base + i),
            }
        }
    }
}

/// Whether each byte of `line` is an emphasis mark with a partner (CommonMark 6.2, in part).
/// Empty when none is.
fn emphasis_marks(line: &str) -> Vec<bool> {
    let mut marks = Vec::new();
    // The runs that can start emphasis: the mark, the place, and how many marks are left.
    let mut open: Vec<(char, usize, usize)> = Vec::new();
    let mut i = 0;
    while let Some(c) = line[i..].chars().next() {
        let mut start = i;
        if !matches!(c, '*' | '_' | '~' | '`') {
            i += c.len_utf8();
            continue;
        }
        let mut run = line[start..].bytes().take_while(|&b| b == c as u8).count();
        i += run;
        let (before, after) = (&line[..start], &line[i..]);
        if c == '`' {
            i += crate::turns::thought_fold::code_end(after, run).map_or(0, |n| n + run);
            continue;
        }
        // `max_tokens` is one word.
        if c == '_' && before.ends_with(char::is_alphanumeric) && after.starts_with(char::is_alphanumeric) {
            continue;
        }
        let word = |c: char| !c.is_whitespace();
        while run > 0 && before.ends_with(word) && let Some(k) = open.iter().rposition(|o| o.0 == c) {
            open.truncate(k + 1);
            let (_, at, left) = &mut open[k];
            let n = run.min(*left).min(2);
            *left -= n;
            marks.resize(line.len(), false);
            marks[*at + *left..][..n].fill(true);
            marks[start..][..n].fill(true);
            start += n;
            run -= n;
            if *left == 0 {
                open.pop();
            }
        }
        if run > 0 && after.starts_with(word) {
            open.push((c, start, run));
        }
    }
    marks
}

/// A plain form of Markdown for the search (`stripMarkdownForPretext`, in part).
pub fn strip_markdown(src: &str) -> String {
    let mut out = String::with_capacity(src.len());
    markdown_chars(src, |c, _, _| out.push(c));
    out
}

/// The lowercase text of `src` (Markdown when `markdown`) with the source span of each byte.
fn row_text(key: String, src: &str, markdown: bool) -> RowText {
    let mut r = RowText { key, ..RowText::default() };
    let mut push = |c: char, start: usize, end: usize| {
        for l in c.to_lowercase() {
            let n = r.lower.len();
            r.lower.push(l);
            r.spans.extend(std::iter::repeat_n((start as u32, end as u32), r.lower.len() - n));
        }
    };
    if markdown {
        markdown_chars(src, push);
    } else {
        for (i, c) in src.char_indices() {
            push(c, i, i + c.len_utf8());
        }
    }
    r
}

/// The source range of each occurrence of `needle` (lowercase, not empty) in `r`.
fn row_hits(r: &RowText, needle: &str) -> Vec<Vec<Range<usize>>> {
    if needle.is_empty() {
        return Vec::new();
    }
    r.lower
        .match_indices(needle)
        .map(|(a, m)| {
            let b = a + m.len();
            vec![r.spans[a].0 as usize..r.spans[b - 1].1 as usize]
        })
        .collect()
}

/// The searchable rows of message `m` (`searchableRowText`), with the timeline row key of each.
fn message_rows(m: &Message) -> Vec<RowText> {
    let mut out = Vec::new();
    let prompt = |key: String, body: &str| row_text(key, &crate::quote_blocks::shown_text(body), false);
    match m {
        Message::User { id, text } => {
            text.with_str(|body| {
                if !body.trim().is_empty() {
                    out.push(prompt(format!("u-{id}"), body));
                }
            });
        }
        Message::Assistant(a) => {
            let mut texts = 0;
            for part in &a.parts {
                match part {
                    Part::Text { text } => {
                        text.with_str(|body| out.push(row_text(format!("t-{}-{texts}", a.id), body, true)));
                        texts += 1;
                    }
                    Part::Tool(tool) if tool.name == marionette_wire::STEER_TOOL => {
                        let input = tool.payload.input();
                        if let Some(body) = input["text"].as_str() {
                            out.push(prompt(format!("st-{}", tool.id), body));
                        }
                    }
                    _ => {}
                }
            }
        }
        _ => {}
    }
    out
}

/// A cheap stamp of the searchable text of `m`: a streamed word changes it.
fn message_stamp(m: &Message) -> u64 {
    let mut h = std::collections::hash_map::DefaultHasher::new();
    match m {
        Message::User { text, .. } => text.len().hash(&mut h),
        Message::Assistant(a) => {
            for part in &a.parts {
                match part {
                    Part::Text { text } => (0u8, text.len()).hash(&mut h),
                    Part::Tool(tool) if tool.name == marionette_wire::STEER_TOOL => (1u8, &*tool.id).hash(&mut h),
                    _ => {}
                }
            }
        }
        _ => {}
    }
    h.finish()
}

/// The stamp of the whole transcript for the skip test of [`Find::update`].
fn transcript_stamp(t: &Transcript, version: Option<u64>) -> u64 {
    let mut h = std::collections::hash_map::DefaultHasher::new();
    (t.session.as_str(), t.messages.len(), version).hash(&mut h);
    if let Some(m) = t.messages.last() {
        (m.id(), message_stamp(m)).hash(&mut h);
    }
    h.finish()
}

impl Find {
    /// Reads the changed messages of `t` and searches again where needed. True when the
    /// matches changed.
    fn update(&mut self, t: &Transcript, version: Option<u64>) -> bool {
        let query = self.query.text.trim().to_lowercase();
        let new_query = query != self.searched;
        let seen = transcript_stamp(t, version);
        if !new_query && seen == self.seen {
            return false;
        }
        self.seen = seen;
        let rev = t.structural_rev();
        // A streamed chunk changes the open reply only: look from it (or the last kept
        // message) to the end. A new query or a new message list looks at all messages.
        let from = if new_query || rev != self.rev {
            0
        } else {
            let tail = self.msgs.len().saturating_sub(1);
            let open = t.open_reply().and_then(|a| t.messages.iter().rposition(|m| m.id() == a.id.as_str()));
            open.map_or(tail, |o| o.min(tail))
        };
        self.rev = rev;
        self.msgs.truncate(t.messages.len());
        let mut dirty = new_query;
        for (i, m) in t.messages.iter().enumerate().skip(from) {
            let stamp = message_stamp(m);
            let same = self.msgs.get(i).is_some_and(|c| c.stamp == stamp && c.id == m.id());
            if same {
                if new_query {
                    for r in &mut self.msgs[i].rows {
                        r.hits = row_hits(r, &query);
                    }
                }
                continue;
            }
            let mut rows = message_rows(m);
            for r in &mut rows {
                r.hits = row_hits(r, &query);
            }
            let entry = MsgRows { id: m.id().to_owned(), stamp, rows };
            if i < self.msgs.len() {
                // A new word with no hit leaves the match list as it is.
                let old = &self.msgs[i].rows;
                dirty |= old.len() != entry.rows.len() || old.iter().zip(&entry.rows).any(|(a, b)| a.key != b.key || a.hits != b.hits);
                self.msgs[i] = entry;
            } else {
                dirty |= entry.rows.iter().any(|r| !r.hits.is_empty());
                self.msgs.push(entry);
            }
        }
        self.searched = query;
        if !dirty {
            return false;
        }
        self.matches.clear();
        self.index.clear();
        for (mi, m) in self.msgs.iter().enumerate() {
            for (ri, r) in m.rows.iter().enumerate() {
                if !r.hits.is_empty() {
                    self.index.insert(r.key.clone(), (mi, ri));
                    self.matches.extend((0..r.hits.len()).map(|occurrence| Match { row: r.key.clone(), occurrence }));
                }
            }
        }
        // A new query lands on its first match; new rows keep the place, clamped.
        self.active = after_search(self.active, self.matches.len(), new_query);
        if new_query {
            self.generation = self.generation.wrapping_add(1);
        }
        true
    }

    /// The active match.
    pub fn current(&self) -> Option<&Match> {
        usize::try_from(self.active).ok().and_then(|i| self.matches.get(i))
    }

    /// The matches of the last sync.
    pub fn matches(&self) -> &[Match] {
        &self.matches
    }

    /// The hits of row `key` and the occurrence of the active match in it.
    pub fn row_hits(&self, key: &str) -> Option<(&[Vec<Range<usize>>], Option<usize>)> {
        if !self.open {
            return None;
        }
        let &(mi, ri) = self.index.get(key)?;
        let hits = &self.msgs[mi].rows[ri].hits;
        let active = self.current().filter(|m| m.row == key).map(|m| m.occurrence);
        Some((hits.as_slice(), active))
    }

    /// The find stamp of row `key`: its hit count, the active occurrence in it and the query
    /// generation. A streamed chunk or a step changes it only for the rows that it touches.
    pub fn row_version(&self, key: &str) -> u64 {
        let Some((hits, active)) = self.row_hits(key) else { return self.generation };
        let mut h = std::collections::hash_map::DefaultHasher::new();
        (self.generation, hits.len(), active).hash(&mut h);
        h.finish()
    }

    fn reset(&mut self) {
        self.searched.clear();
        self.seen = 0;
        self.rev = 0;
        self.msgs.clear();
        self.matches.clear();
        self.index.clear();
        self.target = None;
        self.active = -1;
        self.generation = self.generation.wrapping_add(2);
    }
}

/// The find highlights of a row in plain text (`TimelineHost::find_text_highlights`).
pub fn text_highlights(f: &Find, p: &Pal, key: &str) -> Vec<TextHighlight> {
    f.row_hits(key).map_or_else(Vec::new, |(hits, active)| {
        hits.iter()
            .enumerate()
            .filter_map(|(i, m)| m.first().map(|r| crate::style::text_mark(p, r.clone(), i, active == Some(i))))
            .collect()
    })
}

/// The find highlights of a row in Markdown (`TimelineHost::find_markdown_highlights`).
pub fn markdown_highlights<'a>(f: &'a Find, p: &Pal, key: &str) -> Vec<(&'a [Range<usize>], rune_kit::Highlight)> {
    f.row_hits(key).map_or_else(Vec::new, |(hits, active)| {
        hits.iter().enumerate().map(|(i, m)| (m.as_slice(), crate::style::markdown_mark(p, i, active == Some(i)))).collect()
    })
}

/// Opens the bar and gives its field the keyboard (Cmd/Ctrl+F). The pilot binds the key.
pub fn open<S: TimelineHost>(s: &mut S, tx: &mut Tx) {
    let session = s.active_session_id().unwrap_or("").to_owned();
    let before = tx.focused().filter(|k| *k != "find-input").map(str::to_owned);
    let f = &mut s.mn_mut().find;
    if !f.open {
        f.before = before;
        f.reset();
    }
    f.open = true;
    f.session = session;
    // Each Cmd+F selects the query (`TranscriptFindBar.tsx`).
    f.query.set_selection(0, f.query.text.len());
    f.query.focused = true;
    tx.focus("find-input", false);
}

/// Closes the bar and gives the focus back to the element that had it before.
pub fn close<S: TimelineHost>(s: &mut S, tx: &mut Tx) {
    let f = &mut s.mn_mut().find;
    f.open = false;
    f.query.focused = false;
    let before = f.before.take();
    f.reset();
    match before {
        Some(k) => tx.focus(k, false),
        None => tx.blur(),
    }
}

/// Scrolls the active match to the middle of the chat (React centers the match), or its row to
/// the top when the viewport height is not known yet.
fn reveal<S: TimelineHost>(s: &S, session: &str, row: &str, tx: &mut Tx) {
    let mark = format!("{row}/{}", crate::style::ACTIVE_KEY);
    match s.ends().recall.marks(session).viewport_height() {
        Some(vh) => tx.scroll_key_center_at(mark, vh / 2.0),
        None => tx.scroll_key_to(mark, 0.0),
    }
}

/// Keeps the matches of the open bar for this frame, closes it on a session switch, and
/// scrolls when the active match changes. True when the view must draw again.
pub fn sync<S: TimelineHost>(s: &mut S, tx: &mut Tx) -> bool {
    if !s.mn().find.open {
        return false;
    }
    let active = s.active_session_id().map(str::to_owned);
    if active.as_deref() != Some(s.mn().find.session.as_str()) {
        // React `useEffect(() => close, [sessionId])`.
        close(s, tx);
        return true;
    }
    let session = s.mn().find.session.clone();
    let version = s.transcript_version(&session);
    let mut f = std::mem::take(&mut s.mn_mut().find);
    let changed = s.with_transcript(&session, |t| f.update(t, version)).unwrap_or(false);
    let target = f.current().map(|m| (m.row.clone(), m.occurrence));
    let moved = target.is_some() && target != f.target;
    f.target = target.clone();
    s.mn_mut().find = f;
    if moved && let Some((row, _)) = target {
        reveal(s, &session, &row, tx);
    }
    changed || moved
}

/// Goes to the next (`delta` 1) or the previous (-1) match. [`sync`] scrolls to it.
/// It does nothing while the bar is closed (React `key === "g" && open`).
pub fn step<S: TimelineHost>(s: &mut S, delta: i64, _tx: &mut Tx) {
    let f = &mut s.mn_mut().find;
    if !f.open {
        return;
    }
    f.active = step_match(f.active, f.matches.len(), delta);
}

static UP: Icon = Icon { name: "lucide-chevron-up", view: 24.0, body: r#"<path d="m18 15-6-6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"# };
static DOWN: Icon = Icon { name: "lucide-chevron-down", view: 24.0, body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"# };
static X: Icon = Icon { name: "lucide-x", view: 24.0, body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"# };

/// `p-1 rounded text-muted hover:text-txt hover:bg-panel2`, faded and inert with no match.
fn step_button<S: TimelineHost>(key: &'static str, label: &'static str, tip: &'static str, glyph: &'static Icon, enabled: bool, on: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let b = row()
        .key(key)
        .role("button")
        .label(label)
        .help(tip)
        .padding(4.0)
        .radius(4.0)
        .hover_group_pointer()
        .child(icon(glyph, 14.0).color(tone(MUTED, 1.0)).group_color(tone(TXT, 1.0)));
    if enabled {
        b.cursor(Cursor::Pointer).hover_fill(tone(PANEL2, 1.0)).on_press(move |s: &mut S, tx: &mut Tx| on(s, tx))
    } else {
        b.opacity(0.4)
    }
}

/// The bar, while it is open. It goes over the top right of the chat.
pub fn view<S: TimelineHost>(s: &S, p: &Pal, _t: &Transcript) -> Option<El> {
    let f = &s.mn().find;
    if !f.open {
        return None;
    }
    let total = f.matches.len();
    let input = TextInput::new(&f.query)
        .placeholder("Find in chat")
        .label("Find in chat")
        .spellcheck(false)
        .width(Some(192.0))
        .height(22.0)
        .plain()
        .text_style(UI_12)
        .on_edit_opt(move |s: &mut S| Some(&mut s.mn_mut().find.query))
        .on_key(move |s: &mut S, ev, tx| match ev.key {
            Key::Enter => {
                step(s, if ev.mods.shift { -1 } else { 1 }, tx);
                true
            }
            Key::Escape => {
                close(s, tx);
                true
            }
            _ => false,
        })
        .build(&kit(p))
        .key("find-input")
        .shrink()
        .min_w(0.0);
    Some(
        row()
            .key("transcript-find")
            .role("search")
            .gap(4.0)
            .center_y()
            .px(mn_rem(0.5))
            .py(mn_rem(0.25))
            .radius(mn_rem(0.5))
            .border(1.0, tone(EDGE2, 1.0))
            .fill(tone(PANEL, 1.0))
            .child(input)
            .child(text(status(&f.query.text, f.active, total)).key("status").font(UI_11).color(tone(FAINT, 1.0)).min_w(mn_rem(4.5)).single_line())
            .child(step_button::<S>("prev", "Previous match", "Previous (Shift+Enter)", &UP, total > 0, |s, tx| step(s, -1, tx)))
            .child(step_button::<S>("next", "Next match", "Next (Enter)", &DOWN, total > 0, |s, tx| step(s, 1, tx)))
            .child(step_button::<S>("close", "Close find", "Close (Esc)", &X, true, close::<S>)),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_without_case_and_trimmed() {
        let rows = vec![("u-1".to_owned(), "Foo bar foo"), ("t-2-0".to_owned(), "nothing"), ("st-3".to_owned(), "FOOfoo")];
        let m = find_matches(rows.clone(), "  foo ");
        assert_eq!(m.len(), 4);
        assert_eq!(m[1], Match { row: "u-1".into(), occurrence: 1 });
        assert_eq!(m[3].row, "st-3");
        assert!(find_matches(rows, "   ").is_empty());
        // Non-overlapping.
        assert_eq!(occurrences("aaaa", "aa"), 2);
    }

    #[test]
    fn steps_wrap() {
        assert_eq!(step_match(-1, 3, 1), 0);
        assert_eq!(step_match(-1, 3, -1), 2);
        assert_eq!(step_match(2, 3, 1), 0);
        assert_eq!(step_match(0, 3, -1), 2);
        assert_eq!(step_match(0, 0, 1), -1);
    }

    #[test]
    fn search_lands_on_first_match() {
        assert_eq!(after_search(4, 3, true), 0);
        assert_eq!(after_search(4, 3, false), 2);
        assert_eq!(after_search(-1, 3, false), 0);
        assert_eq!(after_search(1, 0, false), -1);
    }

    #[test]
    fn status_text() {
        assert_eq!(status("  ", 0, 3), "");
        assert_eq!(status("x", -1, 0), "No results");
        assert_eq!(status("x", 1, 3), "2 of 3");
    }

    #[test]
    fn markdown_marks_go() {
        assert_eq!(strip_markdown("## Title\n**bold** `code` [link](https://example.com)"), "Title\nbold code link");
    }

    #[test]
    fn code_keeps_its_characters() {
        let src = "Set max_tokens, `__init__`, `*.rs` and ``handlers[name](x)``.\n\n````c\n#include <a>\n```\n> b_c*\n````\n# _End_";
        let text = strip_markdown(src);
        for words in ["max_tokens", "__init__", "*.rs", "handlers[name](x)", "#include <a>\n```\n> b_c*"] {
            assert!(text.contains(words), "{words} is not in {text:?}");
        }
        assert!(text.ends_with("\nEnd"));
    }

    #[test]
    fn marks_that_show_stay() {
        for same in ["#include <a>", "Match *.rs and *.py files", "2 * 3 * 4", "~/a and ~/b", "a[0] is _x"] {
            assert_eq!(strip_markdown(same), same);
        }
        assert_eq!(strip_markdown("*.rs in **bold *and*** `a*`"), "*.rs in bold and a*");
        assert_eq!(strip_markdown("> ## A **b _c_ d**"), "A b c d");
    }

    #[test]
    fn a_code_block_in_a_list_or_a_quote_ends_there() {
        assert!(strip_markdown("- ```bash\n  __ls__\n  ```\nnow **run** tests").ends_with("  __ls__\n\nnow run tests"));
        assert!(strip_markdown("- ```\n  ls\nnow **run** tests").ends_with("\nnow run tests"));
        assert_eq!(strip_markdown("> ```\n> __init__\n> ```\n**a**"), "\n__init__\n\na");
    }

    /// The bubble draws a quoted prompt in parts, so a hit is a range of the joined parts.
    #[test]
    fn a_quoted_prompt_is_searched_in_the_text_of_its_parts() {
        let t = transcript(&["> a go\n\ngo on"]);
        assert_eq!(row_hits(&message_rows(&t.messages[0])[0], "go"), [vec![2..4], vec![5..7]]);
    }

    #[test]
    fn hits_map_to_source_ranges() {
        let src = "Say **Bold** and [Bold](https://bold.example)";
        let r = row_text("t".into(), src, true);
        let hits = row_hits(&r, "bold");
        // The URL is not text, so two hits, each over the source word.
        assert_eq!(hits.len(), 2);
        assert_eq!(&src[hits[0][0].clone()], "Bold");
        assert_eq!(&src[hits[1][0].clone()], "Bold");
        // A char whose lowercase is longer maps back to the whole char.
        let r = row_text("u".into(), "xİx", false);
        let hit = &row_hits(&r, "i\u{307}")[0][0];
        assert_eq!(&"xİx"[hit.clone()], "İ");
    }

    fn transcript(texts: &[&str]) -> Transcript {
        let mut msgs = Vec::new();
        for (i, t) in texts.iter().enumerate() {
            msgs.push(serde_json::json!({"id": format!("m{i}"), "type": "user", "time": {"created": i}, "text": t}));
        }
        Transcript::new("s".into(), opencode_kit::model::parse_messages(&serde_json::json!({"data": msgs})))
    }

    #[test]
    fn new_query_lands_on_first_and_new_rows_keep_the_place() {
        let mut f = Find { open: true, ..Find::default() };
        f.query.text = "go".into();
        let t = transcript(&["go go", "no"]);
        assert!(f.update(&t, Some(1)));
        assert_eq!(f.matches().len(), 2);
        assert_eq!(f.active, 0);
        f.active = 1;
        // A new row with a match keeps the place.
        let t = transcript(&["go go", "no", "go"]);
        assert!(f.update(&t, Some(2)));
        assert_eq!((f.matches().len(), f.active), (3, 1));
        // The same transcript and query: no search.
        assert!(!f.update(&t, Some(2)));
        // A new query lands on its first match.
        f.query.text = "no".into();
        assert!(f.update(&t, Some(2)));
        assert_eq!((f.matches().len(), f.active), (1, 0));
        assert_eq!(f.row_hits("u-m1").map(|(h, a)| (h.len(), a)), Some((1, Some(0))));
        assert!(f.row_hits("u-m0").is_none());
    }

    #[test]
    fn a_step_or_a_new_word_changes_only_the_rows_it_touches() {
        let mut f = Find { open: true, ..Find::default() };
        f.query.text = "go".into();
        f.update(&transcript(&["go", "go", "x"]), Some(1));
        let (a, b, c) = (f.row_version("u-m0"), f.row_version("u-m1"), f.row_version("u-m2"));
        f.active = step_match(f.active, f.matches().len(), 1);
        assert_ne!(f.row_version("u-m0"), a);
        assert_ne!(f.row_version("u-m1"), b);
        assert_eq!(f.row_version("u-m2"), c);
        // New text with no hit: no new match list and the same stamps.
        let before = f.row_version("u-m0");
        assert!(!f.update(&transcript(&["go", "go", "x y"]), Some(2)));
        assert_eq!(f.row_version("u-m0"), before);
    }

    #[test]
    fn only_changed_messages_are_read_again() {
        let mut f = Find { open: true, ..Find::default() };
        f.query.text = "a".into();
        f.update(&transcript(&["a", "b"]), Some(1));
        // Put a marker in the kept row of message 0: a read again would drop it.
        f.msgs[0].rows[0].lower.push('#');
        f.update(&transcript(&["a", "b a"]), Some(2));
        assert!(f.msgs[0].rows[0].lower.ends_with('#'));
        assert_eq!(f.msgs[1].rows[0].lower, "b a");
        assert_eq!(f.matches().len(), 2);
    }
}
