//! Activity group summary labels and rolling odometer counts as self-verbed train cars:
//! `Read 2 files, 1 search` -> `Ran 1 command · Read 2 files, 1 search` ->
//! `Edited a.rs, b.rs · Ran 2 commands · Read 2 files, 1 search`.
//!
//! Motion grammar (one unified `SLIDE` = Motion `{ visualDuration: 0.30, bounce: 0.0 }` clock):
//! - Digits (`1 -> 2 -> 3`): vertical linear-masked `RollingText` wheels.
//! - Suffix plurals (`file -> files`, `command -> commands`): `InlineSwap::extend(true)` keeps
//!   the shared stem at 100% opacity and softly dissolves only the `s`/`es`.
//! - Trailing clauses (`, 1 search`, `, b.rs`): zero-delay soft leading reveal (`16 pt` feather +
//!   quick opacity dissolve so the comma never pops).
//! - Priority-first train cars (`Edited ... · `, `Ran ... · `): each car carries its own verb and
//!   its own trailing ` · ` separator when another car sits to its right. When a new car inserts
//!   at the front, surviving cars change ZERO children and glide right as 100% rigid blocks while
//!   the new car unrolls from `delay = 0.0` behind a `14 pt` linear edge locked to the gliding
//!   neighbour's left edge — zero gap, zero doubling, zero renames.



use super::Step;

/// The label of a group with no calls and no work that runs on (`usedLabel`):
/// `ui.messagePart.context.notice` ("{count} Notice(s)") over folded notices,
/// `ui.messagePart.tools.used` ("Used {count} {title}") over its thoughts, or "Updates" for
/// commentary alone.
#[derive(Debug, PartialEq)]
pub struct Label {
    pub count: Option<usize>,
    pub title: String,
    /// The words before the count, between it and the title, and after the title.
    pub before: String,
    pub between: String,
    pub after: String,
    /// The whole label, as its button names it.
    pub text: String,
}

impl Label {
    pub fn text(&self) -> String {
        self.text.clone()
    }

    /// `ui.messagePart.tools.used` for `count` and `title`, cut where its count and title stand.
    fn used(count: usize, title: String) -> Label {
        let text = opencode_i18n::plural!("ui.messagePart.tools.used", count, tools = title);
        let at = text.find(&title).unwrap_or(text.len());
        let before = text[..at].trim();
        let after = text.get(at + title.len()..).unwrap_or("").trim().to_owned();
        let digits = count.to_string();
        match before.find(&digits) {
            Some(n) => Label { count: Some(count), before: before[..n].trim().to_owned(), between: before[n + digits.len()..].trim().to_owned(), after, title, text },
            None => Label { count: None, before: before.to_owned(), between: String::new(), after, title, text },
        }
    }

    /// A plural string containing `{{count}}` (`ui.messagePart.context.notice`), split at `count`.
    fn counted(count: usize, text: String) -> Label {
        let digits = count.to_string();
        match text.find(&digits) {
            Some(n) => Label {
                count: Some(count),
                before: text[..n].trim().to_owned(),
                between: String::new(),
                title: text[n + digits.len()..].trim().to_owned(),
                after: String::new(),
                text,
            },
            None => Label { count: None, title: String::new(), before: text.clone(), between: String::new(), after: String::new(), text },
        }
    }
}

/// "1 Notice" / "3 Notices", "Used 2 Thoughts", or "Updates" (`usedLabel`). Unlike official's
/// `usedLabel` (`packages/session-ui/src/timeline-next/tools/activity-label.ts:170-197`), folded
/// notices take precedence over folded thoughts so silent wakes read as `N Notices`. Thoughts one
/// after another count as one, as they show (`activity-label.ts:23-25`).
pub fn label(steps: &[Step]) -> Label {
    let notices = steps.iter().filter(|s| matches!(s, Step::Notice(_))).count();
    if notices > 0 {
        return Label::counted(notices, opencode_i18n::plural!("ui.messagePart.context.notice", notices));
    }
    let is_thought = |s: &Step| matches!(s, Step::Thought { .. });
    let thoughts = steps.iter().enumerate().filter(|(i, s)| is_thought(s) && !(*i > 0 && is_thought(&steps[i - 1]))).count();
    if thoughts > 0 {
        return Label::used(thoughts, opencode_i18n::plural!("ui.messagePart.context.thought", thoughts));
    }
    let updates = opencode_i18n::t!("ui.messagePart.context.updates");
    Label { count: None, title: String::new(), before: updates.into(), between: String::new(), after: String::new(), text: updates.into() }
}

