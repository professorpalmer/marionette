//! The in-file review: the pending hunks of the open file from `GET /api/reviews`
//! (`useInFileReview.ts`, `lib/inFileReview.ts`), the banners, and the hunk markers with Accept
//! and Reject (`inFileReviewExtension.ts`).
//!
//! CodeMirror puts each marker as a block widget before its anchor line, so the lines below it
//! move down. The rune-kit `CodeEditor` has no block widgets, so [`view`] draws the code of a file
//! with pending hunks itself: one `CodeEditor` for each run of lines between two anchors (a
//! segment), with the markers between them. The text of segment `i` is the host field
//! [`seg_key`]. The main text ([`text_key`]) stays the model: an edit in a segment writes the
//! main text again, and [`ensure`] cuts it again at the anchor lines, as CodeMirror builds the
//! decorations again on each change at the same line numbers.

use std::cell::RefCell;
use std::collections::HashMap;

use marionette_ui::Action;
use marionette_ui::tokens::{colors, hex, rem};
use rune::{Color, El, Key, KeyEvent, ScrollPos, ScrollSpec, TextEdit, Tx, col, el, row, text};
use rune_kit::syntax::Highlight;
use serde_json::{Value, json};

use super::prompt;
use crate::code::{self, Bar, KIT_PAD_X, KIT_PAD_Y, LINE, LINE_PAD_R, LINE_PAD_X, PAD_TOP, background, centered, char_w, gutter_numbers, gutter_width, line_count, line_highlight, longest_line};
use crate::{Doc, EditorHost, Kind, edited, error_text, fade, file_name, is_save, mono, radius, same_file, save, text_key, ui, views};

/// `api.getReviews`.
pub const REVIEWS: &str = "/api/reviews";
/// `api.applyReview`.
pub const APPLY: &str = "/api/reviews/apply";
/// `usePolling(.., 4000, { idleIntervalMs: IDLE_POLL_MS })`: 4 s while the app is busy (a
/// session runs a turn), 15 s (`IDLE_POLL_MS`, `lib/appActivity.ts`) when it is idle.
const POLL_S: f64 = 4.0;
const IDLE_POLL_S: f64 = 15.0;

// The hunk marker (`.cm-infile-hunk-actions`).
/// The border box: 1 + 4 + 20 (a button: 1 + 2 + 14 + 2 + 1) + 4 + 1.
const MARK_H: f32 = 30.0;
/// The room above and below a marker.
const MARK_MARGIN: f32 = 2.0;

/// The review state of the open file (`useInFileReview`).
#[derive(Clone, Debug, Default)]
pub struct Review {
    /// The path of the scope: a change of the active file clears the apply state.
    path: Option<String>,
    /// The session of the scope. Its change also drops the hunks, as in React.
    session: Option<String>,
    /// The reply count of [`REVIEWS`] at that change: the reply of then is of the old session.
    stale: Option<u64>,
    /// The clock time of the last `GET /api/reviews`.
    asked: Option<f64>,
    /// The file and the decision key of the apply in flight (`applyingKey`). A change of the
    /// scope keeps it, because its reply still says that the file changed on disk.
    applying: Option<(String, String)>,
    /// `applyError`.
    error: Option<String>,
    /// The focused segment of each file in the segmented view.
    focus: HashMap<String, usize>,
    /// The last edit in a segment, while the next one can join its undo step.
    run: Option<Run>,
}

/// A run of typed or deleted characters in one segment of `path`.
#[derive(Clone, Debug, PartialEq)]
struct Run {
    path: String,
    seg: usize,
    typed: bool,
    /// The caret and the length of the main text, and its undo steps, after the last edit.
    caret: usize,
    len: usize,
    undos: usize,
}

/// One pending hunk of the open file (`InFilePendingHunk`).
#[derive(Clone, Debug, PartialEq)]
pub struct Hunk {
    review: String,
    decision: String,
    /// `reviewHunkDecisionKey`.
    key: String,
    header: String,
    /// The 1-based line that the marker goes before (`anchorOldLine`).
    anchor: usize,
    /// The 1-based old lines of the hunk and whether each one is a delete (else context).
    lines: Vec<(usize, bool)>,
    /// The new lines, in runs: the 1-based old line that each run goes before, and its text.
    added: Vec<(usize, String)>,
}

/// What stands between two lines of the file: the marker of a hunk, or a run of its new lines.
#[derive(Clone, Copy)]
struct Block<'a> {
    /// It goes before this 1-based line. One more than the last line: at the end of the file.
    line: usize,
    hunk: &'a Hunk,
    /// The new lines, else this is the marker.
    added: Option<&'a str>,
}

impl Block<'_> {
    fn h(&self) -> f32 {
        self.added.map_or(MARK_H + 2.0 * MARK_MARGIN, |t| line_count(t) as f32 * LINE)
    }
}

/// The blocks of `hunks` in a file of `lines` lines, from the top. A marker is above its own lines.
fn blocks(hunks: &[Hunk], lines: usize) -> Vec<Block<'_>> {
    let mut out: Vec<Block> = Vec::new();
    for hunk in hunks {
        out.push(Block { line: hunk.anchor.clamp(1, lines + 1), hunk, added: None });
        out.extend(hunk.added.iter().map(|(line, text)| Block { line: (*line).clamp(1, lines + 1), hunk, added: Some(text) }));
    }
    out.sort_by_key(|b| b.line);
    out
}

/// `parseHunkHeader`: `@@ -a[,b] +c[,d] @@`.
fn parse_header(header: &str) -> Option<(usize, usize)> {
    let t = header.trim().strip_prefix("@@")?;
    let t = t.trim_start_matches(char::is_whitespace);
    let num = |t: &str| -> Option<(usize, usize, usize)> {
        let n = t.find(|c: char| !c.is_ascii_digit()).unwrap_or(t.len());
        let a: usize = t[..n].parse().ok()?;
        match t[n..].strip_prefix(',') {
            Some(rest) => {
                let m = rest.find(|c: char| !c.is_ascii_digit()).unwrap_or(rest.len());
                Some((a, rest[..m].parse().ok()?, n + 1 + m))
            }
            None => Some((a, 1, n)),
        }
    };
    let (old_start, old_count, used) = num(t.strip_prefix('-')?)?;
    let t = &t[1 + used..];
    if !t.starts_with(char::is_whitespace) {
        return None;
    }
    let t = t.trim_start_matches(char::is_whitespace);
    let (_, _, used) = num(t.strip_prefix('+')?)?;
    let t = &t[1 + used..];
    let mut chars = t.chars();
    if !chars.next().is_some_and(char::is_whitespace) || !chars.as_str().starts_with("@@") {
        return None;
    }
    Some((old_start, old_count))
}

/// `parseHunkGeometry`: the anchor line, the old lines with their kinds, and the new lines.
#[allow(clippy::type_complexity)]
fn geometry(hunk: &Value) -> Option<(usize, Vec<(usize, bool)>, Vec<(usize, String)>)> {
    let (old_start, old_count) = parse_header(hunk["header"].as_str().unwrap_or(""))?;
    let mut lines = Vec::new();
    let mut added: Vec<(usize, String)> = Vec::new();
    // A hunk with no old line goes after the line that its header names.
    let first = if old_count == 0 { old_start + 1 } else { old_start.max(1) };
    let mut cursor = first;
    for raw in hunk["lines"].as_array().into_iter().flatten() {
        let line = raw.as_str().unwrap_or("");
        let line = line.strip_suffix('\n').unwrap_or(line);
        if line.starts_with('\\') {
            continue;
        }
        if let Some(new) = line.strip_prefix('+') {
            let new = new.strip_suffix('\r').unwrap_or(new);
            match added.last_mut().filter(|(at, _)| *at == cursor) {
                Some((_, run)) => {
                    run.push('\n');
                    run.push_str(new);
                }
                None => added.push((cursor, new.to_owned())),
            }
            continue;
        }
        lines.push((cursor, line.starts_with('-')));
        cursor += 1;
    }
    Some((first, lines, added))
}

/// FNV-1a 64-bit (`fnv1a64Hex`), as `harness/diffreview.py` `hunk_content_fingerprint`.
fn fnv1a64(blob: &str) -> String {
    let mut h: u64 = 0xcbf29ce484222325;
    for b in blob.bytes() {
        h ^= u64::from(b);
        h = h.wrapping_mul(0x100000001b3);
    }
    format!("{h:016x}")
}

/// `resolveHunkDecisionId`: the server `decision_id`, else the content fingerprint and its
/// ordinal.
fn decision_id(hunk: &Value, path: &str, counts: &mut HashMap<String, usize>) -> String {
    if let Some(id) = hunk["decision_id"].as_str().map(str::trim).filter(|s| !s.is_empty()) {
        return id.to_owned();
    }
    let mut parts = vec![path.to_owned(), hunk["header"].as_str().unwrap_or("").to_owned()];
    for l in hunk["lines"].as_array().into_iter().flatten() {
        let l = l.as_str().map(str::to_owned).unwrap_or_else(|| l.to_string());
        parts.push(l.strip_suffix('\n').map(str::to_owned).unwrap_or(l));
    }
    let fp = fnv1a64(&parts.join("\n"));
    let n = counts.entry(fp.clone()).or_insert(0);
    let id = format!("{fp}#{n}");
    *n += 1;
    id
}

/// `collectInFilePendingHunks`: the pending hunks of `path`, by anchor line.
fn collect(reviews: &[Value], path: &str) -> Vec<Hunk> {
    let mut out = Vec::new();
    for review in reviews {
        let rid = review["id"].as_str().unwrap_or("").to_owned();
        let mut counts = HashMap::new();
        for file in review["files"].as_array().into_iter().flatten() {
            let fpath = file["path"].as_str().unwrap_or("");
            for hunk in file["hunks"].as_array().into_iter().flatten() {
                let decision = decision_id(hunk, fpath, &mut counts);
                if !same_file(fpath, path) {
                    continue;
                }
                if hunk["status"].as_str().is_some_and(|st| !st.is_empty() && st != "pending") {
                    continue;
                }
                let Some((anchor, lines, added)) = geometry(hunk) else { continue };
                out.push(Hunk {
                    key: format!("{rid}::{decision}"),
                    review: rid.clone(),
                    decision,
                    header: hunk["header"].as_str().unwrap_or("").to_owned(),
                    anchor,
                    lines,
                    added,
                });
            }
        }
    }
    out.sort_by_key(|h| h.anchor);
    out
}

/// The pending hunks of `path` in the last reply of `GET /api/reviews`.
fn hunks<S: EditorHost>(s: &S, path: &str) -> Vec<Hunk> {
    let r = &s.editor().inline.review;
    if r.stale == Some(s.shell().get_seq(REVIEWS)) || (r.path.is_some() && r.session != s.shell().active) {
        return Vec::new();
    }
    match s.shell().get(REVIEWS).and_then(Value::as_array) {
        Some(list) => collect(list, path),
        None => Vec::new(),
    }
}

/// `showCodeMirror`: a text file in the Code view.
pub fn code_shown<S: EditorHost>(s: &S, doc: &Doc) -> bool {
    doc.kind.text() && (doc.kind != Kind::Markdown || views::body(s, doc).is_none())
}

/// The segmented view of `path` is on: the code view shows and the file has pending hunks.
fn segmented<S: EditorHost>(s: &S, path: &str) -> Option<Vec<Hunk>> {
    let doc = s.editor().doc(path)?;
    if !doc.loaded || !code_shown(s, doc) {
        return None;
    }
    Some(hunks(s, path)).filter(|h| !h.is_empty())
}

// Segments.

/// The host field of segment `i` of `path`.
fn seg_key(path: &str, i: usize) -> String {
    format!("editor.inline.seg:{path}:{i}")
}

/// The byte ranges of the segments of `text`: a segment starts at line 1 and at each line with a
/// block above it, and ends before the newline in front of the next one.
fn segments(text: &str, hunks: &[Hunk]) -> Vec<(usize, usize, usize)> {
    let starts: Vec<usize> = std::iter::once(0).chain(text.match_indices('\n').map(|(i, _)| i + 1)).collect();
    let lines = starts.len();
    let mut firsts: Vec<usize> = std::iter::once(1).chain(blocks(hunks, lines).iter().map(|b| b.line).filter(|l| *l <= lines)).collect();
    firsts.dedup();
    firsts
        .iter()
        .enumerate()
        .map(|(i, &first)| {
            let a = starts[first - 1];
            let b = firsts.get(i + 1).map_or(text.len(), |&next| starts[next - 1] - 1);
            (first, a, b)
        })
        .collect()
}

/// The segment that holds byte `at` of the main text.
fn seg_of(segs: &[(usize, usize, usize)], at: usize) -> usize {
    segs.iter().rposition(|s| s.1 <= at).unwrap_or(0)
}

/// Cuts the main text of `path` into the segment fields again where they differ, and gives the
/// focus to the segment that holds the main caret when the main editor has it or a segment
/// changed under the focused one.
pub fn ensure<S: EditorHost>(s: &mut S, path: &str) {
    let Some(hunks) = segmented(s, path) else { return };
    let main = s.field(&text_key(path)).cloned().unwrap_or_default();
    let segs = segments(&main.text, &hunks);
    let held = s.editor().inline.review.focus.get(path).copied();
    let mut moved = false;
    for (i, &(_, a, b)) in segs.iter().enumerate() {
        let f = s.field_mut(&seg_key(path, i));
        if f.text != main.text[a..b] {
            *f = TextEdit::new(&main.text[a..b]);
            moved |= held.is_some();
        }
    }
    let focus = if main.focused || moved { Some(seg_of(&segs, main.focus)) } else { held.filter(|&i| i < segs.len()) };
    if main.focused || moved {
        s.field_mut(&text_key(path)).focused = false;
    }
    for (i, &(_, a, b)) in segs.iter().enumerate() {
        let f = s.field_mut(&seg_key(path, i));
        let on = focus == Some(i);
        if on && (main.focused || moved) {
            let local = |x: usize| x.clamp(a, b) - a;
            f.set_selection(local(main.anchor), local(main.focus));
        }
        f.focused = on;
    }
    let r = &mut s.editor_mut().inline.review;
    match focus {
        Some(i) => r.focus.insert(path.to_owned(), i),
        None => r.focus.remove(path),
    };
}

/// The editor of `path` gets the focus: the segment of the main caret in the segmented view,
/// else the main editor.
pub fn focus_editor<S: EditorHost>(s: &mut S, path: &str) {
    s.field_mut(&text_key(path)).focused = true;
    ensure(s, path);
}

/// The tab of `path` closed: drop its segments, and its apply state when it is the scope.
pub fn forget<S: EditorHost>(s: &mut S, path: &str) {
    blur(s, path);
    for key in (0..).map(|i| seg_key(path, i)) {
        if s.field(&key).is_none() {
            break;
        }
        *s.field_mut(&key) = TextEdit::default();
    }
    let r = &mut s.editor_mut().inline.review;
    if r.path.as_deref() == Some(path) {
        *r = Review { focus: std::mem::take(&mut r.focus), applying: r.applying.take(), ..Review::default() };
    }
}

/// No segment of `path` has the focus.
pub fn blur<S: EditorHost>(s: &mut S, path: &str) {
    if let Some(i) = s.editor_mut().inline.review.focus.remove(path) {
        s.field_mut(&seg_key(path, i)).focused = false;
    }
}

/// The byte start of each segment, from the segment fields.
fn seg_starts<S: EditorHost>(s: &S, path: &str, n: usize) -> Vec<usize> {
    let mut at = 0;
    (0..n)
        .map(|i| {
            let start = at;
            at += s.field(&seg_key(path, i)).map_or(0, |f| f.text.len()) + 1;
            start
        })
        .collect()
}

/// The number of segments of `path` now.
fn seg_count<S: EditorHost>(s: &S, path: &str) -> usize {
    let Some(hunks) = segmented(s, path) else { return 0 };
    let text = s.field(&text_key(path)).map(|f| f.text.as_str()).unwrap_or("");
    segments(text, &hunks).len()
}

/// Segment `i` changed: the main text is the segments again, with the caret of the segment. The
/// change goes in as one edit of the changed bytes, so the main text has the undo history. An edit
/// of one character next to the last one joins its undo step, as in the field itself.
fn changed<S: EditorHost>(s: &mut S, path: &str, i: usize) {
    let run = s.editor_mut().inline.review.run.take();
    let n = seg_count(s, path);
    let texts: Vec<String> = (0..n).map(|j| s.field(&seg_key(path, j)).map(|f| f.text.clone()).unwrap_or_default()).collect();
    let off = seg_starts(s, path, n)[i.min(n.saturating_sub(1))];
    let (a, f) = s.field(&seg_key(path, i)).map_or((0, 0), |f| (f.anchor, f.focus));
    let main = s.field_mut(&text_key(path));
    let new = texts.join("\n");
    let same = |a: &mut dyn Iterator<Item = (char, char)>| a.take_while(|(x, y)| x == y).map(|(x, _)| x.len_utf8()).sum::<usize>();
    let head = same(&mut main.text.chars().zip(new.chars()));
    let tail = same(&mut main.text[head..].chars().rev().zip(new[head..].chars().rev()));
    let mut next = None;
    if new != main.text {
        let (old, put) = (&main.text[head..main.text.len() - tail], &new[head..new.len() - tail]);
        let one = |t: &str| t != "\n" && t.chars().count() == 1;
        let (typed, single) = (!put.is_empty(), if put.is_empty() { one(old) } else { one(put) });
        // The place of the caret, and not `head`, tells where the edit is: in "aaa" each "a" is the same.
        let joins = |r: &Run| {
            let place = if typed { old.is_empty() && off + f == r.caret + put.len() } else { off + f == r.caret || off + f + old.len() == r.caret };
            single && place && r.path == path && r.seg == i && r.typed == typed && r.len == main.text.len() && r.undos == main.history_len().0
        };
        let (mut head, mut tail) = (head, tail);
        if run.as_ref().is_some_and(joins) {
            // One step for the whole run, with the caret at its end.
            main.undo();
            head = same(&mut main.text.chars().zip(new.chars()));
            tail = same(&mut main.text[head..].chars().rev().zip(new[head..].chars().rev()));
        }
        let put = new[head..new.len() - tail].to_owned();
        main.set_selection(head, main.text.len() - tail);
        main.insert(&put);
        next = single.then(|| Run { path: path.to_owned(), seg: i, typed, caret: off + f, len: main.text.len(), undos: main.history_len().0 });
    }
    main.set_selection(off + a, off + f);
    main.focused = false;
    edited(s, path);
    let r = &mut s.editor_mut().inline.review;
    r.run = next;
    r.focus.insert(path.to_owned(), i);
    ensure(s, path);
}

/// The caret or the selection of segment `i` changed: the main selection follows it.
fn selected<S: EditorHost>(s: &mut S, path: &str, i: usize) {
    let n = seg_count(s, path);
    if i >= n {
        return;
    }
    let off = seg_starts(s, path, n)[i];
    let (a, f) = s.field(&seg_key(path, i)).map_or((0, 0), |f| (f.anchor, f.focus));
    let main = s.field_mut(&text_key(path));
    let len = main.text.len();
    main.set_selection((off + a).min(len), (off + f).min(len));
    let r = &mut s.editor_mut().inline.review;
    // A move of the caret ends the run.
    r.run.take_if(|r| a != f || r.caret != off + f);
    r.focus.insert(path.to_owned(), i);
}

/// Undo (false) or redo (true): Cmd+Z and Shift+Cmd+Z, with Ctrl off macOS, where Ctrl+Y is redo
/// too.
fn history_key(ev: &KeyEvent) -> Option<bool> {
    if ev.mods.alt {
        return None;
    }
    if ev.is_command('z') {
        return Some(ev.mods.shift);
    }
    (cfg!(not(target_os = "macos")) && ev.is_command('y') && !ev.mods.shift).then_some(true)
}

/// A key in segment `i`: Cmd+K and Cmd+S as in the core editor, undo and redo on the main text
/// (a new cut of the segments drops their own history), and Up on the first line or Down on the
/// last line goes on in the next segment, at the same column.
fn seg_key_press<S: EditorHost>(s: &mut S, path: &str, i: usize, ev: &KeyEvent, tx: &mut Tx) -> bool {
    let n = seg_count(s, path);
    if i >= n {
        return false;
    }
    let off = seg_starts(s, path, n)[i];
    let f = s.field(&seg_key(path, i)).cloned().unwrap_or_default();
    if prompt::is_mod_k(ev) {
        let (a, b) = f.range();
        prompt::open(s, path, off + a, off + b);
        tx.instant();
        return true;
    }
    if is_save(ev) {
        save(s, path);
        tx.instant();
        return true;
    }
    if let Some(redo) = history_key(ev) {
        let main = s.field_mut(&text_key(path));
        let (undos, redos) = main.history_len();
        let steps = if redo { redos } else { undos };
        if steps > 0 {
            if redo { main.redo() } else { main.undo() };
            // The step selects the bytes that `changed` replaced: the next key would replace them.
            main.set_caret(main.range().1);
            s.editor_mut().inline.review.run = None;
            edited(s, path);
            focus_editor(s, path);
        }
        tx.instant();
        return true;
    }
    let plain = !ev.mods.shift && !ev.mods.cmd && !ev.mods.alt && !ev.mods.ctrl;
    let line_start = f.text[..f.focus].rfind('\n').map_or(0, |p| p + 1);
    let col = f.text[line_start..f.focus].chars().count();
    let target = match ev.key {
        Key::Up if plain && i > 0 && line_start == 0 => i - 1,
        Key::Down if plain && i + 1 < n && !f.text[f.focus..].contains('\n') => i + 1,
        _ => return false,
    };
    let t = s.field(&seg_key(path, target)).cloned().unwrap_or_default();
    let start = if target < i { t.text.rfind('\n').map_or(0, |p| p + 1) } else { 0 };
    let end = t.text[start..].find('\n').map_or(t.text.len(), |p| start + p);
    let at = t.text[start..end].char_indices().nth(col).map_or(end, |(j, _)| start + j);
    s.field_mut(&seg_key(path, i)).focused = false;
    let g = s.field_mut(&seg_key(path, target));
    g.set_caret(at);
    g.focused = true;
    selected(s, path, target);
    tx.instant();
    true
}

// The reviews.

/// The reply of the apply in flight, also when another file or no file shows now. An error goes in
/// the banner of its file, or in a notice when that file is not the scope.
fn apply_reply<S: EditorHost>(s: &mut S, now: f64) {
    let Some((path, _)) = s.editor().inline.review.applying.clone() else { return };
    let Some(res) = s.shell().posted(APPLY).cloned() else { return };
    s.act(Action::ForgetPost(APPLY.into()));
    s.editor_mut().inline.review.applying = None;
    let error = match res {
        Ok(v) if v["ok"].as_bool() == Some(true) => {
            // `harness-repo-mutated`, then `harness-reviews-refresh`.
            s.editor_mut().inline.review.asked = Some(now);
            s.shell_mut().mutated(None);
            s.act(Action::Refresh(REVIEWS.into()));
            return;
        }
        Ok(v) => v["message"].as_str().filter(|m| !m.is_empty()).unwrap_or("Failed to apply").to_owned(),
        Err(e) => error_text(&e, "Error applying review"),
    };
    let (active, session) = (s.editor().active.clone(), s.shell().active.clone());
    let r = &mut s.editor_mut().inline.review;
    if active.as_ref() == Some(&path) && r.path.as_ref() == Some(&path) && r.session == session {
        r.error = Some(error);
    } else {
        s.act(Action::Notice(format!("{}: {error}", file_name(&path))));
    }
}

/// Runs in each poll: applies the reply of an apply, fetches the reviews of the active file every
/// 4 s (15 s when idle), and keeps the segments of the active file cut.
pub fn sync<S: EditorHost>(s: &mut S, now: f64, tx: &mut Tx) {
    apply_reply(s, now);
    let Some(path) = s.editor().active.clone() else { return };
    if !s.editor().doc(&path).is_some_and(|d| d.kind.text()) {
        return;
    }
    let (session, seen) = (s.shell().active.clone(), s.shell().get_seq(REVIEWS));
    let r = &mut s.editor_mut().inline.review;
    let moved = r.path.is_some() && r.session != session;
    if moved || r.path.as_deref() != Some(path.as_str()) {
        // A new scope (`setReviews([])`, `setApplyError(null)`).
        let stale = if moved { Some(seen) } else { r.stale };
        *r = Review { focus: std::mem::take(&mut r.focus), applying: r.applying.take(), path: Some(path.clone()), session, stale, ..Review::default() };
    }
    let every = if s.shell().sessions.iter().any(|r| r.busy) { POLL_S } else { IDLE_POLL_S };
    let r = &mut s.editor_mut().inline.review;
    if r.asked.is_none_or(|t| now - t >= every) {
        r.asked = Some(now);
        s.act(Action::Refresh(REVIEWS.into()));
    }
    tx.wake_at(s.editor().inline.review.asked.unwrap_or(now) + every);
    ensure(s, &path);
}

/// `onAccept` / `onReject`: applies one decision with scope `selected`.
fn decide<S: EditorHost>(s: &mut S, path: &str, h: &Hunk, decision: &str) {
    let r = &mut s.editor_mut().inline.review;
    if r.applying.is_some() {
        return;
    }
    r.error = None;
    r.applying = Some((path.to_owned(), h.key.clone()));
    let mut decisions = serde_json::Map::new();
    decisions.insert(h.decision.clone(), json!(decision));
    s.act(Action::ForgetPost(APPLY.into()));
    s.act(Action::Post { path: APPLY.into(), body: json!({ "id": h.review, "decisions": decisions, "scope": "selected" }) });
}

// Views.

/// A banner row: `flex items-center gap-3 px-4 py-2 border-b`, with its border and fill.
fn banner(key: &'static str, line: Color, fill: Color, py: f32, gap: f32) -> El {
    row()
        .key(key)
        .role("status")
        .w_full()
        .items_center()
        .gap(gap)
        .px(rem(1.0))
        .pt(py)
        .pb(py + 1.0)
        .fill(fill)
        .border_sides([0.0, 0.0, 1.0, 0.0], line)
        .shrink_by(0.0)
}

/// The apply error (`infile-review-apply-error`, `border-risk/40 bg-risk/10`, the text
/// `text-ui-11 text-risk`, Dismiss) and the count banner (`infile-review-banner`,
/// `px-4 py-1.5 border-accent/30 bg-accent/5`, the text `text-ui-11 text-muted`).
pub fn banners<S: EditorHost>(s: &S, path: &str) -> Vec<El> {
    let c = colors();
    let r = &s.editor().inline.review;
    let mut out = Vec::new();
    if r.path.as_deref() == Some(path)
        && let Some(err) = &r.error
    {
        let dismiss = el()
            .key("infile-review-dismiss")
            .role("button")
            .label("Dismiss")
            .px(rem(0.5) + 1.0)
            .py(rem(0.25) + 1.0)
            .radius(radius())
            .border(1.0, c.edge)
            .shrink_by(0.0)
            .hover_group_pointer()
            .hover_fill(c.panel2)
            .hover_motion(fade(), fade())
            .on_press(|s: &mut S, tx: &mut Tx| {
                tx.instant();
                s.editor_mut().inline.review.error = None;
            })
            .child(text("Dismiss").key("label").font(ui(11.0, 400.0)).color(c.muted).group_color(c.txt).hover_motion(fade(), fade()).single_line());
        out.push(
            banner("infile-review-apply-error", c.risk.alpha(0.4), c.risk.alpha(0.1), rem(0.5), rem(0.75))
                .justify_between()
                .child(text(err.clone()).key("message").font(ui(11.0, 400.0)).color(c.risk).wrap().shrink().min_w(0.0))
                .child(dismiss),
        );
    }
    let Some(doc) = s.editor().doc(path) else { return out };
    let n = hunks(s, path).len();
    if n > 0 && code_shown(s, doc) {
        let msg = format!("{n} pending review hunk{} in this file — Accept or Reject on the hunk markers (no confirm).", if n == 1 { "" } else { "s" });
        out.push(
            banner("infile-review-banner", c.accent.alpha(0.3), c.accent.alpha(0.05), rem(0.375), rem(0.5))
                .child(text(msg).key("message").font(ui(11.0, 400.0)).color(c.muted).wrap().shrink().min_w(0.0)),
        );
    }
    out
}

thread_local! {
    /// The highlight of the whole text, for the segment editors: one entry, by text.
    static HL: RefCell<Option<(Option<String>, String, std::rc::Rc<Vec<Highlight>>)>> = const { RefCell::new(None) };
    /// The scroll bars of the segmented view: vertical, horizontal.
    static BAR: (Bar, Bar) = (Bar::new(true), Bar::new(false));
    /// The last scroll offset of the segmented view.
    static OFFSET: RefCell<[f32; 2]> = const { RefCell::new([0.0, 0.0]) };
}

/// The highlight of `full` (the main text) cut to the segment at `off` of `len` bytes, so a
/// token that starts above the segment keeps its color.
fn seg_highlight(lang: Option<&str>, full: &str, off: usize, len: usize) -> Vec<Highlight> {
    let all = HL.with(|c| {
        let mut c = c.borrow_mut();
        match &*c {
            Some((l, t, h)) if l.as_deref() == lang && t == full => h.clone(),
            _ => {
                let h = std::rc::Rc::new(crate::code::highlight(lang, full));
                *c = Some((lang.map(str::to_owned), full.to_owned(), h.clone()));
                h
            }
        }
    });
    let end = off + len;
    all.iter()
        .filter(|(r, _)| r.end > off && r.start < end)
        .map(|(r, p)| (r.start.max(off) - off..r.end.min(end) - off, p.clone()))
        .collect()
}

/// The y of the text of line `l`, below the blocks above it.
fn text_y(blocks: &[Block], l: usize) -> f32 {
    PAD_TOP + l.saturating_sub(1) as f32 * LINE + blocks.iter().take_while(|b| b.line <= l).map(Block::h).sum::<f32>()
}

fn scroll_key(path: &str) -> String {
    format!("inline-code-scroll:{path}")
}

/// Puts line `line` (1-based) of the segmented view in the middle, when that view shows.
pub fn scroll_to_line<S: EditorHost>(s: &S, tx: &mut Tx, path: &str, line: usize) {
    let Some(hunks) = segmented(s, path) else { return };
    let lines = s.field(&text_key(path)).map_or(1, |f| line_count(&f.text));
    tx.scroll_to_instant(scroll_key(path), 0.0, centered(text_y(&blocks(&hunks, lines), line)));
}

/// The segmented code view of `path`, over the core code view, while the file has pending hunks.
pub fn view<S: EditorHost>(s: &S, path: &str) -> Option<El> {
    let hunks = segmented(s, path)?;
    let doc = s.editor().doc(path)?;
    let main = s.field(&text_key(path)).cloned().unwrap_or_default();
    let segs = segments(&main.text, &hunks);
    let lines = line_count(&main.text);
    let active = main.text[..main.focus.min(main.text.len())].bytes().filter(|b| *b == b'\n').count() + 1;
    let gutter_w = gutter_width(lines);
    let blocks = blocks(&hunks, lines);
    let text_y = |l: usize| text_y(&blocks, l);
    let content_h = text_y(lines + 1) + PAD_TOP;

    // The gutter: each number is beside its line.
    let mut gutter = el()
        .key("inline-gutter")
        .w(gutter_w)
        .shrink_by(0.0)
        .h(content_h)
        .fill(background())
        .a11y_hidden()
        .child(el().key("active").pin(Some(0.0), Some(text_y(active)), Some(0.0), None).h(LINE).fill(line_highlight()));
    for (i, &(first, ..)) in segs.iter().enumerate() {
        let next = segs.get(i + 1).map_or(lines + 1, |s| s.0);
        gutter = gutter.child(gutter_numbers::<S>(format!("numbers{i}"), first..next, active, gutter_w).pin(Some(0.0), Some(text_y(first)), Some(0.0), None));
    }

    // The content: line fills, the segment editors, then the markers and the new lines.
    let longest = blocks.iter().filter_map(|b| b.added).chain([main.text.as_str()]).map(longest_line).fold(0.0, f32::max);
    let text_w = LINE_PAD_X + LINE_PAD_R + longest * char_w();
    let mut content = el().key("inline-content").w(text_w).min_w(text_w).grow(1.0).h(content_h);
    let mut removed: Vec<usize> = hunks.iter().flat_map(|h| &h.lines).filter(|(l, del)| *del && (1..=lines).contains(l)).map(|(l, _)| *l).collect();
    removed.sort_unstable();
    removed.dedup();
    for l in removed {
        content = content.child(el().key(format!("fill{l}")).pin(Some(0.0), Some(text_y(l)), Some(0.0), None).h(LINE).fill(hex("#f85149").alpha(0.12)));
    }
    content = content.child(el().key("active").pin(Some(0.0), Some(text_y(active)), Some(0.0), None).h(LINE).fill(line_highlight()));
    let read_only = doc.read_only || doc.loading;
    let indents = std::rc::Rc::new(code::indents(&main.text));
    for (i, &(first, a, b)) in segs.iter().enumerate() {
        let next = segs.get(i + 1).map_or(lines + 1, |s| s.0);
        content = content.child(code::guides::<S>(format!("guides{i}"), &indents, first..next).pin(Some(LINE_PAD_X), Some(text_y(first)), Some(0.0), None));
        let key = seg_key(path, i);
        let fallback = TextEdit::new(&main.text[a..b]);
        let edit = s.field(&key).filter(|f| f.text == main.text[a..b]).unwrap_or(&fallback);
        let full = main.text.clone();
        let len = b - a;
        let (p1, p2, p3, p4, p5, k1) = (path.to_owned(), path.to_owned(), path.to_owned(), path.to_owned(), path.to_owned(), key.clone());
        let editor = code::field(edit, path)
            .highlight_with(move |lang, _code| seg_highlight(lang, &full, a, len))
            .read_only(read_only)
            .on_edit(move |s: &mut S| {
                ensure(s, &p1);
                s.field_mut(&k1)
            })
            .on_change(move |s: &mut S, _tx: &mut Tx| changed(s, &p2, i))
            .on_input_selection(move |s: &mut S, _tx: &mut Tx| selected(s, &p3, i))
            .on_focus_change(move |s: &mut S, on: bool, _tx: &mut Tx| {
                if on {
                    s.editor_mut().inline.review.focus.insert(p4.clone(), i);
                }
            })
            .on_key(move |s: &mut S, ev: &KeyEvent, tx: &mut Tx| seg_key_press(s, &p5, i, ev, tx));
        let built = code::build(editor);
        content = content.child(el().key(format!("seg{i}")).pin(Some(LINE_PAD_X - KIT_PAD_X), Some(text_y(first) - KIT_PAD_Y), Some(0.0), None).child(built));
    }
    let applying = s.editor().inline.review.applying.as_ref().map(|a| a.1.as_str());
    let mut above = 0.0;
    for (j, b) in blocks.iter().enumerate() {
        let y = PAD_TOP + (b.line - 1) as f32 * LINE + above;
        above += b.h();
        content = content.child(match b.added {
            Some(new) => added_lines(path, new).key(format!("added{j}")).pin(Some(0.0), Some(y), Some(0.0), None),
            None => marker::<S>(path, b.hunk, applying).pin(Some(0.0), Some(y + MARK_MARGIN), Some(0.0), None),
        });
    }

    let body = row().key("inline-code-body").w_full().h(content_h).child(gutter.sticky_left(0.0)).child(content);
    Some(scroller::<S>(&scroll_key(path), body, [gutter_w + text_w, content_h]).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)))
}

/// A run of new lines. They are not in the file yet, so they have no line number and no caret.
fn added_lines(path: &str, new: &str) -> El {
    let code = code::build(code::field(&TextEdit::new(new), path).read_only(true));
    el().h(line_count(new) as f32 * LINE)
        .fill(hex("#3fb950").alpha(0.12))
        .child(el().key("code").pin(Some(LINE_PAD_X - KIT_PAD_X), Some(-KIT_PAD_Y), Some(0.0), None).child(code))
}

/// A hunk marker: Accept, Reject and the header. The buttons are at the left, where neither the
/// floating tool bar nor a sideways scroll hides them.
fn marker<S: EditorHost>(path: &str, h: &Hunk, applying: Option<&str>) -> El {
    let label = Some(h.header.trim()).filter(|t| !t.is_empty()).unwrap_or("pending hunk").to_owned();
    let busy = applying == Some(h.key.as_str());
    let off = applying.is_some();
    let (ha, hr, pa, pr) = (h.clone(), h.clone(), path.to_owned(), path.to_owned());
    row()
        .key(format!("infile-hunk-actions:{}", h.key))
        .h(MARK_H)
        .items_center()
        .gap(6.0)
        .px(8.0 + 1.0)
        .radius(4.0)
        .fill(hex("#3fb950").alpha(0.08))
        .border(1.0, hex("#3fb950").alpha(0.25))
        .child(hunk_button::<S>("infile-hunk-accept", if busy { "Applying…" } else { "Accept" }, "Accept hunk", hex("#3fb950"), hex("#3fb950").alpha(0.45), off, move |s: &mut S| decide(s, &pa, &ha, "accept")))
        .child(hunk_button::<S>("infile-hunk-reject", "Reject", "Reject hunk", hex("#f85149"), hex("#f85149").alpha(0.45), off, move |s: &mut S| decide(s, &pr, &hr, "reject")))
        .child(text(label).key("label").font(mono(11.0, 400.0).lh(11.0 * 1.4)).color(colors().muted).single_line().nowrap().truncate().grow(1.0).shrink().min_w(0.0))
}

/// `.cm-infile-hunk-btn`: `border-radius: 3px; padding: 2px 8px; font-size: 10px;
/// font-weight: 600`, disabled at 45% opacity. React's `title` ("Accept hunk") is a native
/// tooltip outside the page, so it is the accessible label here and no tooltip is drawn (as in
/// `strip.rs`).
fn hunk_button<S: EditorHost>(key: &'static str, label: &'static str, help: &'static str, ink: Color, border: Color, off: bool, f: impl Fn(&mut S) + 'static) -> El {
    let mut b = el()
        .key(key)
        .role("button")
        .label(help)
        .shrink_by(0.0)
        .px(8.0 + 1.0)
        .py(2.0 + 1.0)
        .radius(3.0)
        .border(1.0, border)
        .child(text(label).key("label").font(mono(10.0, 600.0).lh(14.0)).color(ink).single_line());
    if off {
        b = b.opacity(0.45).cursor(rune::Cursor::NotAllowed);
    } else {
        b = b.on_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            f(s);
        });
    }
    b
}

/// `.cm-scroller`: the scroll view with the React scroll bars.
fn scroller<S: EditorHost>(key: &str, body: El, content: [f32; 2]) -> El {
    let (v, h) = BAR.with(|b| b.clone());
    let (v2, h2) = (v.clone(), h.clone());
    if let Some([w, h_port]) = rune::memo::layout_size(key) {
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
            OFFSET.with(|o| *o.borrow_mut() = at.offset);
            v2.set(at.offset[1], at.max[1], at.viewport[1]);
            h2.set(at.offset[0], at.max[0], at.viewport[0]);
        })
        .child(body);
    let v_rail = el().key("inline-code-bar").h_full().shrink_by(0.0).clip_y().live_width(&v.size).child(v.thumb::<S>("thumb", key));
    let h_rail = el().key("inline-code-hbar").w_full().shrink_by(0.0).clip_x().live_height(&h.size).child(h.thumb::<S>("hthumb", key));
    let top = row().key("inline-code-row").w_full().h(0.0).grow(1.0).min_h(0.0).child(port).child(v_rail);
    col().key("inline-code-frame").w_full().h_full().min_h(0.0).fill(background()).child(top).child(h_rail)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The marks of a chat go away at once on a switch, and only a new reply brings marks back.
    #[cfg(not(feature = "web"))]
    #[test]
    fn a_session_switch_drops_the_marks() {
        let reads = |h: &crate::inline::testing::Host| h.sent.iter().filter(|(p, _)| p == REVIEWS).count();
        let list = json!([{ "id": "r1", "files": [{ "path": "a.rs", "hunks": [hunk("@@ -1 +1 @@", &["-one", "+1"])] }] }]);
        let mut h = crate::inline::testing::Host::with_file("a.rs", "one");
        h.shell.active = Some("s1".into());
        let mut tx = Tx::default();
        sync(&mut h, 1.0, &mut tx);
        h.shell.store_get(REVIEWS.into(), Ok(list.clone()));
        sync(&mut h, 1.1, &mut tx);
        assert_eq!((hunks(&h, "a.rs").len(), reads(&h)), (1, 1));
        h.editor.inline.review.applying = Some(("a.rs".into(), "r1::x".into()));
        h.shell.active = Some("s2".into());
        assert!(hunks(&h, "a.rs").is_empty());
        sync(&mut h, 1.2, &mut tx);
        sync(&mut h, 1.3, &mut tx);
        assert_eq!((hunks(&h, "a.rs").len(), reads(&h)), (0, 2));
        // The apply of the old chat still changed the disk: its reply counts.
        let seen = h.shell.mutations.last().map(|m| m.seq);
        h.shell.posts.insert(APPLY.into(), Ok(json!({ "ok": true })));
        sync(&mut h, 1.4, &mut tx);
        assert!(h.editor.inline.review.applying.is_none());
        assert_ne!(h.shell.mutations.last().map(|m| m.seq), seen);
        h.shell.store_get(REVIEWS.into(), Ok(list));
        assert_eq!(hunks(&h, "a.rs").len(), 1);
    }

    /// An edit that moves the cut of the segments keeps the undo history.
    #[cfg(not(feature = "web"))]
    #[test]
    fn undo_works_after_the_segments_move() {
        use marionette_ui::ShellHost;
        let mut h = crate::inline::testing::Host::with_file("a.rs", "a\nb\nc\nd");
        let list = json!([{ "id": "r1", "files": [{ "path": "a.rs", "hunks": [hunk("@@ -3 +3 @@", &["-c", "+C"])] }] }]);
        h.shell.store_get(REVIEWS.into(), Ok(list));
        focus_editor(&mut h, "a.rs");
        // Deletes the line "a" in the first segment.
        let seg = h.field_mut(&seg_key("a.rs", 0));
        seg.set_selection(0, 2);
        seg.insert("");
        changed(&mut h, "a.rs", 0);
        assert_eq!(h.field(&text_key("a.rs")).unwrap().text, "b\nc\nd");
        let mut key = KeyEvent { key: Key::Command('z'), mods: rune::Mods { cmd: true, ..rune::Mods::default() } };
        assert!(seg_key_press(&mut h, "a.rs", 0, &key, &mut Tx::default()));
        assert_eq!(h.field(&text_key("a.rs")).unwrap().text, "a\nb\nc\nd");
        assert_eq!(h.field(&seg_key("a.rs", 0)).unwrap().text, "a\nb");
        key.mods.shift = true;
        assert!(seg_key_press(&mut h, "a.rs", 0, &key, &mut Tx::default()));
        assert_eq!(h.field(&text_key("a.rs")).unwrap().text, "b\nc\nd");
        // A closed tab keeps no text.
        forget(&mut h, "a.rs");
        assert!((0..2).all(|i| h.field(&seg_key("a.rs", i)).unwrap().text.is_empty()));
    }

    /// One undo takes a run of typed or deleted characters away, and it selects nothing.
    #[cfg(not(feature = "web"))]
    #[test]
    fn undo_takes_a_run_of_typing_in_one_step() {
        use marionette_ui::ShellHost;
        let mut h = crate::inline::testing::Host::with_file("a.rs", "a\nb\nc\nd");
        let list = json!([{ "id": "r1", "files": [{ "path": "a.rs", "hunks": [hunk("@@ -3 +3 @@", &["-c", "+C"])] }] }]);
        h.shell.store_get(REVIEWS.into(), Ok(list));
        focus_editor(&mut h, "a.rs");
        let key = KeyEvent { key: Key::Command('z'), mods: rune::Mods { cmd: true, ..rune::Mods::default() } };
        let seg = seg_key("a.rs", 0);
        let edit = |h: &mut crate::inline::testing::Host, from: usize, to: usize, t: &str| {
            let f = h.field_mut(&seg);
            f.set_selection(from, to);
            f.insert(t);
            changed(h, "a.rs", 0);
        };
        h.field_mut(&seg).set_caret(1);
        selected(&mut h, "a.rs", 0);
        for i in 1..4 {
            edit(&mut h, i, i, "a");
        }
        edit(&mut h, 3, 4, "");
        edit(&mut h, 2, 3, "");
        let undo = |h: &mut crate::inline::testing::Host| {
            assert!(seg_key_press(h, "a.rs", 0, &key, &mut Tx::default()));
            let f = h.field(&seg).unwrap();
            (f.text.clone(), f.anchor, f.focus)
        };
        assert_eq!(undo(&mut h), ("aaaa\nb".into(), 4, 4));
        assert_eq!(undo(&mut h), ("a\nb".into(), 1, 1));
        let mut redo = key.clone();
        redo.mods.shift = true;
        assert!(seg_key_press(&mut h, "a.rs", 0, &redo, &mut Tx::default()));
        assert_eq!((h.field(&seg).unwrap().text.as_str(), h.field(&seg).unwrap().focus), ("aaaa\nb", 4));
    }

    fn hunk(header: &str, lines: &[&str]) -> Value {
        json!({ "header": header, "lines": lines })
    }

    #[test]
    fn headers_parse_as_the_react_pattern() {
        assert_eq!(parse_header("@@ -20,3 +20,4 @@ class Queue:"), Some((20, 3)));
        assert_eq!(parse_header("@@ -8 +8 @@"), Some((8, 1)));
        assert_eq!(parse_header("@@ -29,0 +30,2 @@"), Some((29, 0)));
        assert_eq!(parse_header("@@ -1,2 +1,2@@"), None);
        assert_eq!(parse_header("not a hunk"), None);
    }

    #[test]
    fn geometry_anchors_on_the_first_old_line() {
        let (anchor, lines, added) = geometry(&hunk("@@ -20,3 +20,4 @@", &[" a", "-b", "+c\r", "+d", " "])).unwrap();
        assert_eq!(anchor, 20);
        assert_eq!(lines, vec![(20, false), (21, true), (22, false)]);
        assert_eq!(added, vec![(22, "c\nd".to_owned())]);
        // A pure insert goes after the line that it names.
        assert_eq!(geometry(&hunk("@@ -29,0 +30,2 @@", &["+x", "+y"])).unwrap(), (30, vec![], vec![(30, "x\ny".to_owned())]));
    }

    /// The new lines have their own room, also after the last line of the file.
    #[test]
    fn new_lines_move_the_lines_below_them() {
        let list = [json!({ "id": "r", "files": [{ "path": "a.rs", "hunks": [
            hunk("@@ -1,2 +1,3 @@", &[" a", "-b", "+B", "+B2"]),
            hunk("@@ -4 +5 @@", &["-d", "+D"]),
        ] }] })];
        let hs = collect(&list, "a.rs");
        let bs = blocks(&hs, 4);
        let mark = MARK_H + 2.0 * MARK_MARGIN;
        assert_eq!(bs.iter().map(|b| (b.line, b.added)).collect::<Vec<_>>(), [(1, None), (3, Some("B\nB2")), (4, None), (5, Some("D"))]);
        assert_eq!([1, 2, 3, 4, 5].map(|l| text_y(&bs, l) - PAD_TOP), [mark, mark + LINE, mark + 4.0 * LINE, 2.0 * mark + 5.0 * LINE, 2.0 * mark + 7.0 * LINE]);
        assert_eq!(segments("a\nb\nc\nd", &hs).iter().map(|s| s.0).collect::<Vec<_>>(), [1, 3, 4]);
    }

    #[test]
    fn only_pending_hunks_of_the_file_count() {
        let reviews = vec![json!({
            "id": "r",
            "files": [
                { "path": "main.py", "hunks": [
                    { "decision_id": "a", "header": "@@ -9,1 +9,1 @@", "lines": ["-x", "+y"], "status": "pending" },
                    { "decision_id": "b", "header": "@@ -2,1 +2,1 @@", "lines": ["-x", "+y"], "status": "accept" },
                    { "header": "@@ -4,1 +4,1 @@", "lines": ["-x", "+y"] }
                ]},
                { "path": "app.ts", "hunks": [{ "decision_id": "c", "header": "@@ -1 +1 @@", "lines": ["-x"] }] }
            ]
        })];
        let hs = collect(&reviews, "/Users/dev/work/main.py");
        assert_eq!(hs.iter().map(|h| h.anchor).collect::<Vec<_>>(), vec![4, 9]);
        assert_eq!(hs[1].key, "r::a");
        assert!(hs[0].decision.ends_with("#0") && hs[0].decision.len() == 18);
    }

    #[test]
    fn segments_cut_at_anchor_lines() {
        let h = |anchor| Hunk { review: String::new(), decision: String::new(), key: String::new(), header: String::new(), anchor, lines: vec![], added: vec![] };
        let text = "a\nb\nc\nd";
        assert_eq!(segments(text, &[h(3)]), vec![(1, 0, 3), (3, 4, 7)]);
        assert_eq!(segments(text, &[h(1), h(3), h(3)]), vec![(1, 0, 3), (3, 4, 7)]);
        assert_eq!(seg_of(&segments(text, &[h(3)]), 5), 1);
    }

    #[test]
    fn fingerprint_is_fnv1a64() {
        assert_eq!(fnv1a64(""), "cbf29ce484222325");
        assert_eq!(fnv1a64("a"), "af63dc4c8601ec8c");
    }
}
