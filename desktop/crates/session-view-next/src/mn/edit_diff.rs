//! The line diff of one agent file write (React `EditDiff.tsx`, server `harness/edit_diff.py`):
//! "+12 -3" beside the row, and the unified patch with one colored row for each line.

use rune::{El, col, el, row, text};
use serde_json::Value;

use super::{FAINT, GOOD, PANEL, RISK, TXT, EDGE, UI_10, UI_11, mono, tone};

/// React `EditDiffData`.
#[derive(Clone, Debug, PartialEq)]
pub struct EditDiff {
    pub added: u64,
    pub removed: u64,
    pub patch: String,
    pub truncated: bool,
}

impl EditDiff {
    /// The diff the wire put in the tool metadata (`marionette_wire::DIFF_KEY`), as React
    /// `parseEditDiff` reads `result.diff`: no numbers is no diff.
    pub fn of_metadata(meta: &Value) -> Option<EditDiff> {
        let d = meta.get(marionette_wire::DIFF_KEY)?;
        let n = |v: &Value| v.as_f64().map(|x| if x.is_finite() && x > 0.0 { x as u64 } else { 0 });
        Some(EditDiff {
            added: n(&d["added"])?,
            removed: n(&d["removed"])?,
            patch: d["patch"].as_str().unwrap_or("").to_owned(),
            truncated: d["truncated"] == true,
        })
    }
}

/// How React colors one patch line (`lineClass`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LineKind {
    /// `+++` or `---` before the first hunk: `text-faint/70`.
    Header,
    /// `+`: `text-good bg-good/10`.
    Added,
    /// `-`: `text-risk bg-risk/10`.
    Removed,
    /// `@@`: `text-faint/80`.
    Hunk,
    /// Any other line, `\ No newline at end of file` too: `text-txt/75`.
    Context,
}

/// The kind of row `at` of a patch. Only its first two rows are file headers: a later `--- x` is
/// the removed line `-- x`.
pub fn line_kind(at: usize, line: &str) -> LineKind {
    if at < 2 && (line.starts_with("+++") || line.starts_with("---")) {
        LineKind::Header
    } else if line.starts_with('+') {
        LineKind::Added
    } else if line.starts_with('-') {
        LineKind::Removed
    } else if line.starts_with("@@") {
        LineKind::Hunk
    } else {
        LineKind::Context
    }
}

/// The rows of `patch` (React `patch.replace(/\n$/, "").split("\n")`): split at `\n` only, so a
/// `\r` stays in its line, and one final newline makes no empty last row.
pub fn patch_lines(patch: &str) -> impl Iterator<Item = &str> {
    patch.strip_suffix('\n').unwrap_or(patch).split('\n')
}

/// The text of the note under a cut diff.
pub const TRUNCATED: &str = "Diff cut. Open the file for the full change.";

/// React `EditDiffCounts`: "+N" in `text-good/85` and "-M" in `text-risk/85`, `text-ui-11`,
/// 0.25 rem apart. A zero side stays out, and no change draws nothing.
pub fn counts(added: u64, removed: u64) -> Option<El> {
    if added == 0 && removed == 0 {
        return None;
    }
    Some(
        row()
            .key("edit-diff-counts")
            .gap(crate::style::mn_rem(0.25))
            .center_y()
            .children((added > 0).then(|| text(format!("+{added}")).font(UI_11).color(tone(GOOD, 0.85))))
            .children((removed > 0).then(|| text(format!("-{removed}")).font(UI_11).color(tone(RISK, 0.85)))),
    )
}

/// The most patch rows one diff draws. React draws all of them in a box of `max-h-72` that
/// scrolls; this caps the work of a very long patch and the box still scrolls.
const MAX_ROWS: usize = 2000;

/// React `EditDiffPatch`: `mt-1 max-h-72 overflow-auto font-mono text-ui-10 leading-snug
/// bg-panel/60 border border-edge/40 rounded py-1`, one `px-2` row for each line, then the cut
/// note (`mt-0.5 text-ui-10 text-faint`).
pub fn patch(key: &str, patch: &str, truncated: bool) -> El {
    let rem = crate::style::mn_rem;
    let font = mono(10.0);
    let rows = patch_lines(patch).take(MAX_ROWS).enumerate().map(|(i, line)| {
        let (ink, fill) = match line_kind(i, line) {
            LineKind::Header => (tone(FAINT, 0.7), None),
            LineKind::Added => (tone(GOOD, 1.0), Some(tone(GOOD, 0.1))),
            LineKind::Removed => (tone(RISK, 1.0), Some(tone(RISK, 0.1))),
            LineKind::Hunk => (tone(FAINT, 0.8), None),
            LineKind::Context => (tone(TXT, 0.75), None),
        };
        let shown = if line.is_empty() { " ".to_owned() } else { line.to_owned() };
        let r = el().key(format!("l{i}")).w_full().px(rem(0.5)).child(text(shown).font(font).color(ink).wrap_anywhere());
        match fill {
            Some(f) => r.fill(f),
            None => r,
        }
    });
    let boxed = col()
        .key("rows")
        .w_full()
        .max_h(rem(18.0))
        .py(rem(0.25))
        .mt(rem(0.25))
        .fill(tone(PANEL, 0.6))
        .border(1.0, tone(EDGE, 0.4))
        .radius(rem(0.25))
        .scroll(rune::ScrollSpec::default())
        .children(rows);
    col()
        .key(format!("{key}-patch"))
        .w_full()
        .child(boxed)
        .children(truncated.then(|| text(TRUNCATED).key("cut").font(UI_10).color(tone(FAINT, 1.0)).mt(rem(0.125))))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn reads_the_wire_metadata() {
        let meta = json!({"mn_diff": {"added": 2.0, "removed": 0.0, "patch": "+a\n", "truncated": true}});
        let d = EditDiff::of_metadata(&meta).unwrap();
        assert_eq!((d.added, d.removed, d.truncated), (2, 0, true));
        assert_eq!(EditDiff::of_metadata(&json!({"output": ""})), None);
        assert_eq!(EditDiff::of_metadata(&json!({"mn_diff": {"added": "2", "removed": 0}})), None);
    }

    #[test]
    fn lines_split_at_newlines_only() {
        let lines: Vec<&str> = patch_lines("@@ -1 +1 @@\r\n-a\n+b\n\\ No newline at end of file\n").collect();
        assert_eq!(lines, vec!["@@ -1 +1 @@\r", "-a", "+b", "\\ No newline at end of file"]);
        // Only one final newline goes; an empty line inside stays a row.
        let lines: Vec<&str> = patch_lines("a\n\nb\n\n").collect();
        assert_eq!(lines, vec!["a", "", "b", ""]);
    }

    #[test]
    fn line_kinds() {
        use LineKind::*;
        let patch = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n--- x\n+++i;\n-x\n+x\n\\ No newline at end of file\n";
        let kinds: Vec<LineKind> = patch_lines(patch).enumerate().map(|(i, l)| line_kind(i, l)).collect();
        assert_eq!(kinds, [Header, Header, Hunk, Removed, Added, Removed, Added, Context]);
    }
}
