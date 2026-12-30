//! The footer of a finished turn that wrote files (React `TurnChangesFooter`,
//! `TranscriptList.tsx:826` `turnChanges`, `closeSealedTurns`): "N files changed +A -R · Review
//! · Undo", the file list with each patch while Review is open, and "Hide changes" at its end.
//! Only the newest turn with changes offers Undo, and only while no turn runs.

use opencode_kit::model::{Message, Part, ToolStatus, Transcript};
use rune::{Cursor, El, Tx, col, row, text};

use super::edit_diff::{self, EditDiff};
use super::{ACCENT, BG, EDGE, FAINT, MUTED, RISK, TXT, UI_11, mono, tone};
use crate::TimelineHost;
use crate::style::mn_rem;

/// The Undo state of one turn (React `UndoState`).
#[derive(Clone, Debug, Default, PartialEq, Eq, Hash)]
pub enum UndoState {
    #[default]
    Idle,
    Busy,
    /// `redo`: the `auto_snapshot_id` of the restore reply ("" gives no Redo).
    Undone { redo: String },
    Error(String),
}

/// One changed file of a turn (`TurnChangedFile`).
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct ChangedFile {
    pub path: String,
    pub added: u64,
    pub removed: u64,
    /// `(patch, truncated)` of each write, in order.
    pub patches: Vec<(String, bool)>,
}

/// The changes of one turn (`TurnChangesItem` without `canUndo`).
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct TurnChanges {
    pub files: Vec<ChangedFile>,
    /// The first restore point of the turn.
    pub checkpoint: Option<String>,
}

/// `FILE_WRITE_KINDS`, as OpenCode tool names (`turns::work::react_kind`).
fn writes_file(name: &str) -> bool {
    matches!(crate::turns::work::react_kind(name).as_str(), "write_file" | "edit_file" | "hash_edit")
}

/// `patchTargetPath`: the path of the first `+++ b/<path>` line (a `\r` stays, as `.` of the
/// React regex takes it).
pub fn patch_target_path(patch: &str) -> &str {
    patch.split('\n').find_map(|l| l.strip_prefix("+++ b/")).filter(|p| !p.is_empty()).unwrap_or("")
}

/// `filesLabel`.
pub fn files_label(n: usize) -> String {
    if n == 1 { "1 file changed".to_owned() } else { format!("{n} files changed") }
}

/// The message range `[start, end)` of the turn that holds message `at` (as `tail::turn_worked`).
pub(crate) fn turn_range(t: &Transcript, at: usize) -> Option<(usize, usize)> {
    let at = at.min(t.messages.len().checked_sub(1)?);
    let start = t.messages[..=at].iter().rposition(|m| matches!(m, Message::User { .. })).map_or(0, |i| i + 1);
    let end = t.messages[at..].iter().position(|m| matches!(m, Message::User { .. })).map_or(t.messages.len(), |i| at + i);
    Some((start, end))
}

/// Adds one write with a diff to `files` (React keys the map by path, in first-seen order).
fn add(files: &mut Vec<ChangedFile>, goal: &str, d: EditDiff) {
    let path = match patch_target_path(&d.patch) {
        "" => goal.to_owned(),
        p => p.to_owned(),
    };
    let i = match files.iter().position(|f| f.path == path) {
        Some(i) => i,
        None => {
            files.push(ChangedFile { path, added: 0, removed: 0, patches: Vec::new() });
            files.len() - 1
        }
    };
    let f = &mut files[i];
    f.added += d.added;
    f.removed += d.removed;
    f.patches.push((d.patch, d.truncated));
}

/// `turnChanges` of messages `[start, end)`. `None` when no write has a diff.
pub fn turn_changes(t: &Transcript, start: usize, end: usize) -> Option<TurnChanges> {
    let mut files = Vec::new();
    let mut checkpoint = None;
    for m in &t.messages[start..end] {
        let Message::Assistant(a) = m else { continue };
        for part in &a.parts {
            let Part::Tool(tool) = part else { continue };
            if tool.name == marionette_wire::RECEIPT_TOOL {
                let input = tool.payload.input();
                if checkpoint.is_none() && input["receipt"] == "checkpoint" {
                    checkpoint = input["id"].as_str().filter(|id| !id.is_empty()).map(str::to_owned);
                }
                continue;
            }
            if !writes_file(&tool.name) || tool.status == ToolStatus::Error {
                continue;
            }
            let Some(d) = EditDiff::of_metadata(&tool.payload.metadata()) else { continue };
            add(&mut files, &crate::style::mn_tool_goal(&tool.payload.input()), d);
        }
    }
    (!files.is_empty()).then_some(TurnChanges { files, checkpoint })
}

/// Whether message `m` holds a write with a diff.
fn has_change(m: &Message) -> bool {
    let Message::Assistant(a) = m else { return false };
    a.parts.iter().any(|p| {
        matches!(p, Part::Tool(tool) if writes_file(&tool.name)
            && tool.status != ToolStatus::Error
            && EditDiff::of_metadata(&tool.payload.metadata()).is_some())
    })
}

/// Whether the turn that holds message `at` has changed files.
pub(crate) fn changed(t: &Transcript, at: usize) -> bool {
    turn_range(t, at).is_some_and(|(start, end)| t.messages[start..end].iter().any(has_change))
}

thread_local! {
    /// `(session, transcript version, message count)` and the index of the newest message
    /// with a change. One scan for each transcript version, not one for each footer and frame.
    static NEWEST: std::cell::RefCell<Option<((String, u64, usize), Option<usize>)>> = const { std::cell::RefCell::new(None) };
}

/// The index of the newest message with a change (a write with a diff).
pub fn newest_change<S: TimelineHost>(s: &S, t: &Transcript) -> Option<usize> {
    let scan = || t.messages.iter().rposition(has_change);
    // A transcript of streaming text has no version here: scan it each time.
    let Some(version) = s.transcript_version(&t.session) else { return scan() };
    let id = (t.session.clone(), version, t.messages.len());
    NEWEST.with_borrow_mut(|c| match c {
        Some((k, n)) if *k == id => *n,
        _ => {
            let n = scan();
            *c = Some((id, n));
            n
        }
    })
}

/// Whether the turn that holds `at` offers Undo: no turn runs, and no later turn has changes.
fn offers_undo<S: TimelineHost>(s: &S, t: &Transcript, at: usize, busy: bool) -> bool {
    !busy && turn_range(t, at).is_some_and(|(_, end)| newest_change(s, t).is_none_or(|n| n < end))
}

/// The footer of the turn that holds message `at`, or `None` when it wrote no file with a
/// diff. `busy`: a turn runs, so no footer offers Undo.
pub fn footer<S: TimelineHost>(s: &S, t: &Transcript, at: usize, busy: bool) -> Option<El> {
    let (start, end) = turn_range(t, at)?;
    let changes = turn_changes(t, start, end)?;
    let can_undo = offers_undo(s, t, at, busy);
    let key = format!("tc-{}", t.messages[start.saturating_sub(1)].id());
    Some(view(s, &key, &changes, can_undo))
}

/// What the footer of the turn that holds `at` draws beside the transcript: Undo is on offer.
/// For the memo key and the cache signature of the footer row.
pub fn footer_stamp<S: TimelineHost>(s: &S, t: &Transcript, at: usize) -> bool {
    offers_undo(s, t, at, s.timeline_busy(t))
}

/// The key of the Review list of the turn whose footer is `key`.
pub fn review_key(key: &str) -> String {
    format!("{key}:review")
}

/// `LINK_BUTTON`: `text-ui-11 text-muted hover:text-txt hover:underline`, faded while busy.
fn link<S: TimelineHost>(key: &'static str, words: &'static str, enabled: bool, on: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let b = row()
        .key(key)
        .role("button")
        .label(words)
        .hover_group_pointer()
        .child(text(words).font(UI_11).color(tone(MUTED, 1.0)).group_color(tone(TXT, 1.0)).single_line());
    if enabled {
        b.cursor(Cursor::Pointer).on_press(move |s: &mut S, tx: &mut Tx| on(s, tx))
    } else {
        b.opacity(0.5)
    }
}

fn dot() -> El {
    text("\u{b7}").font(UI_11).color(tone(FAINT, 1.0))
}

/// `scroll-mt-3` of the footer root (0.75rem).
const SCROLL_MT: f32 = 12.0;

/// React `hideReview`: when the bar is stuck below the start of the footer (a long review
/// scrolled the footer out of view), scroll the footer back into view, then close the list.
/// `review`: the [`review_key`] of the footer.
fn hide_review<S: TimelineHost>(review: &str, tx: &mut Tx) {
    let review = review.to_owned();
    tx.read_elements(move |s: &mut S, elements, tx| {
        let root = review.strip_suffix(":review").map(|k| format!("{k}-changes")).unwrap_or_default();
        if bar_stuck(elements.iter().map(|e| (e.key.as_deref(), e.path.as_str(), e.stuck_xy[1])), &root) {
            tx.scroll_key_to(root, SCROLL_MT);
        }
        s.mn_mut().reviews.remove(&review);
        s.mn_mut().bump();
    });
}

/// Whether the bar of footer root `root` is moved more than 1 point by its sticky rule.
fn bar_stuck<'a>(mut elements: impl Iterator<Item = (Option<&'a str>, &'a str, f32)>, root: &str) -> bool {
    !root.is_empty() && elements.any(|(key, path, dy)| key == Some("bar") && path.contains(root) && dy > 1.0)
}

/// The footer of a turn. `key`: a key of the turn, `can_undo`: the newest turn with changes
/// while no turn runs.
pub fn view<S: TimelineHost>(s: &S, key: &str, changes: &TurnChanges, can_undo: bool) -> El {
    let review = review_key(key);
    let open = s.mn().reviews.contains(&review);
    let undo_id = changes.checkpoint.clone().filter(|_| can_undo);
    let state = undo_id.as_deref().map_or(UndoState::Idle, |id| s.turn_undo(id));
    let (added, removed) = changes.files.iter().fold((0, 0), |(a, r), f| (a + f.added, r + f.removed));
    let toggle = review.clone();
    let mut bar = row()
        .key("bar")
        .w_full()
        .gap(mn_rem(0.5))
        .pt(mn_rem(0.25))
        .center_y()
        .child(text(files_label(changes.files.len())).key("label").font(UI_11).color(tone(MUTED, 1.0)).single_line())
        .children(edit_diff::counts(added, removed))
        .child(dot())
        .child(link::<S>("review", if open { "Hide" } else { "Review" }, true, move |s, tx| {
            if s.mn().reviews.contains(&toggle) {
                hide_review::<S>(&toggle, tx);
            } else {
                s.mn_mut().reviews.insert(toggle.clone());
                s.mn_mut().bump();
            }
        }));
    // One state key for the turn: its first restore point. Undo restores that point, Redo
    // restores the snapshot of the Undo reply.
    if let Some(id) = undo_id.clone()
        && !matches!(state, UndoState::Undone { .. })
    {
        bar = bar.child(dot()).child(
            link::<S>("undo", "Undo", state != UndoState::Busy, move |s, tx| s.restore_turn(&id, &id, false, tx))
                .help("Put the files back as they were before this turn"),
        );
    }
    if let (UndoState::Undone { redo }, Some(id)) = (&state, undo_id.clone()) {
        bar = bar.child(dot()).child(text("Changes undone").key("undone").font(UI_11).color(tone(MUTED, 1.0)));
        if !redo.is_empty() {
            let redo = redo.clone();
            bar = bar.child(link::<S>("redo", "Redo", true, move |s, tx| s.restore_turn(&id, &redo, true, tx)));
        }
    }
    if let UndoState::Error(msg) = &state {
        let msg = if msg.is_empty() { "Restore failed".to_owned() } else { msg.clone() };
        bar = bar.child(text(msg).key("error").font(UI_11).color(tone(RISK, 0.85)));
    }
    if open {
        // `sticky top-0 bg-bg pb-1 border-b border-edge/40`.
        bar = bar
            .pb(mn_rem(0.25))
            .fill(tone(BG, 1.0))
            .border_sides([0.0, 0.0, 1.0, 0.0], tone(EDGE, 0.4))
            .border_layout()
            .sticky_top(crate::style::sticky_top());
    }
    let mut c = col().key(format!("{key}-changes")).w_full().pb(mn_rem(0.25)).child(bar);
    if open {
        let files = changes.files.iter().enumerate().map(|(i, f)| {
            let path = f.path.clone();
            let name = row()
                .key("name")
                .gap(mn_rem(0.5))
                .center_y()
                .min_w(0.0)
                .child(
                    row()
                        .key("path")
                        .role("button")
                        .label(format!("Open {}", f.path))
                        .help(format!("Open {}", f.path))
                        .cursor(Cursor::Pointer)
                        .hover_group_pointer()
                        .shrink()
                        .min_w(0.0)
                        .child(text(f.path.clone()).font(mono(11.0)).color(tone(TXT, 0.8)).group_color(tone(ACCENT, 0.85)).single_line().truncate())
                        .on_press(move |s: &mut S, tx: &mut Tx| s.open_goal("", "edit_file", &path, tx)),
                )
                .children(edit_diff::counts(f.added, f.removed));
            col()
                .key(format!("f{i}"))
                .w_full()
                .min_w(0.0)
                .child(name)
                .children(f.patches.iter().enumerate().filter(|(_, (p, _))| !p.is_empty()).map(|(j, (p, cut))| edit_diff::patch(&format!("p{j}"), p, *cut)))
        });
        let hide = review.clone();
        let list = col()
            .key("files")
            .w_full()
            .mt(mn_rem(0.25))
            .ml(mn_rem(0.25))
            .pl(mn_rem(0.75))
            .gap(mn_rem(0.375))
            .border_sides([0.0, 0.0, 0.0, 1.0], tone(EDGE, 0.5))
            .border_layout()
            .children(files)
            .child(link::<S>("hide-end", "Hide changes", true, move |_s, tx| hide_review::<S>(&hide, tx)));
        c = c.child(list);
    }
    c
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn target_path_from_patch() {
        assert_eq!(patch_target_path("--- a/x\n+++ b/src/a.rs\n@@\n"), "src/a.rs");
        assert_eq!(patch_target_path("+++ b/a\r\n"), "a\r");
        assert_eq!(patch_target_path("@@ -1 +1 @@\n"), "");
        assert_eq!(patch_target_path("+++ b/\n"), "");
    }

    #[test]
    fn labels() {
        assert_eq!(files_label(1), "1 file changed");
        assert_eq!(files_label(3), "3 files changed");
    }

    #[test]
    fn writes_to_one_path_sum_in_first_seen_order() {
        let mut files = Vec::new();
        let d = |a, r, p: &str| EditDiff { added: a, removed: r, patch: p.to_owned(), truncated: false };
        add(&mut files, "/Users/dev/work/b.rs", d(2, 1, "+++ b/b.rs\n+x\n"));
        add(&mut files, "/Users/dev/work/a.rs", d(1, 0, ""));
        add(&mut files, "ignored", d(3, 2, "+++ b/b.rs\n+y\n"));
        assert_eq!(files.len(), 2);
        assert_eq!((files[0].path.as_str(), files[0].added, files[0].removed, files[0].patches.len()), ("b.rs", 5, 3, 2));
        // No `+++ b/` line: the goal is the path.
        assert_eq!(files[1].path, "/Users/dev/work/a.rs");
    }

    #[test]
    fn hide_scrolls_only_when_the_bar_is_stuck() {
        let root = "tc-m1-changes";
        assert!(bar_stuck([(Some("bar"), "x/tc-m1-changes/bar", 40.0)].into_iter(), root));
        assert!(!bar_stuck([(Some("bar"), "x/tc-m1-changes/bar", 0.5)].into_iter(), root));
        // The bar of another footer does not count.
        assert!(!bar_stuck([(Some("bar"), "x/tc-m2-changes/bar", 40.0)].into_iter(), root));
        assert!(!bar_stuck([(Some("bar"), "x/tc-m1-changes/bar", 40.0)].into_iter(), ""));
    }

    #[test]
    fn write_kinds() {
        assert!(writes_file("write"));
        assert!(writes_file("edit"));
        assert!(!writes_file("read"));
        assert!(!writes_file("bash"));
    }
}
