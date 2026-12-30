//! A turn's work as Desktop's New timeline projects it (`session-ui/src/timeline-next/projection.ts`:
//! `turnRows`, `groupContent`, `groupNotices`; `rules.ts`: `contentShows`, `contentGroup`), by
//! Settings › Preferences › Timeline detail (`detail.rs`).
//!
//! Each kind of activity stands on its own row, folds into the turn's activity group, or doesn't
//! show, a failure included. What folds gathers across a turn's steps, up to the next row of its
//! own: thoughts, tool calls, notices and, where commentary folds, the text a later tool call
//! follows. Each subagent event, a launch, a follow-up or a report, is a row of its own in
//! timeline order, never counted (anomalyco/opencode#64017). Background shells are events: where
//! their setting groups them their launch joins the group, else launches one after another share
//! one events row ("Started 2 shells"), as reports one after another do; a report right after the
//! group that launched it finishes there. The thought the model is writing stands at
//! the turn's end as Thinking; finished, it settles where thoughts go. A group names what the
//! agent did (`activity::label`); one of thoughts alone is those thoughts, without a group.
//! Thoughts one after another with nothing between read as one thought (anomalyco/opencode#66349),
//! and while the turn runs the thoughts it ends on read as Thinking until something else shows.

mod blocks;
mod labels;
pub mod codemode;
mod steer;
pub(crate) mod thought_fold;
mod view;
pub mod work;

pub use blocks::{block_row, calls, calls_row, events as events_row, file_run_head_is_card, subagent as subagent_row, thought_row, thoughts};
pub use codemode::{output_after_from_script, script_output_for_blocks, script_output_for_steps, script_placement_locs};
pub use labels::{Label, label};
pub use steer::{Waiting, view as steer_row, waiting as waiting_steers};
pub use view::{group, group_disclosure_key};

use opencode_kit::model::{Assistant, Attachment, Notice, Part, ProseText, ReasoningText, ToolFileSummary, ToolPayload, ToolStatus, ToolSummary};

use crate::activity::{events, rules};
use crate::detail::{Category, Detail, Placement};

/// One entry of a turn: a step, or a notice that folds with its work.
#[derive(Clone, Copy, Debug)]
pub enum Entry<'a> {
    Step(&'a Assistant),
    Notice(&'a Notice),
    /// A message the turn passes over without showing (a hidden notice).
    Skip,
    /// The run ended (an idle marker), unshown: a wake-up (a watch, a subagent, a job) can start
    /// another run in the same turn, and each run keeps its own answer ([`commentary`]).
    Idle,
}

/// Borrowed tool fields shared by direct (`Step::Tool`) and flattened (`Step::Synthetic`) steps.
#[derive(Clone, Copy)]
pub struct ToolRef<'a> {
    pub id: &'a str,
    pub name: &'a str,
    pub status: &'a ToolStatus,
    pub files: &'a [Attachment],
    pub payload: &'a ToolPayload,
}

impl<'a> ToolRef<'a> {
    #[inline]
    pub fn summary(&self) -> &'a ToolSummary {
        self.payload.summary()
    }
}

/// One step inside a group, or on its own row.
#[derive(Debug)]
pub enum Step<'a> {
    /// `summary`: the model sends a summary of its thoughts, not raw notes ([`thought_fold::sends_summary`]).
    Thought { msg: &'a str, index: usize, body: &'a ReasoningText, took_ms: Option<i64>, started: i64, summary: bool },
    Tool { id: &'a str, name: &'a str, status: &'a ToolStatus, files: &'a [Attachment], payload: &'a ToolPayload },
    /// A synthetic tool call or script error flattened from a Code Mode `execute` part (`opencode#67341`).
    Synthetic(std::rc::Rc<codemode::SyntheticTool>),
    Notice(&'a Notice),
    Text { body: &'a ProseText },
    Change { msg: &'a str, script: &'a str, index: usize, file: &'a ToolFileSummary, payload: &'a ToolPayload },
}

impl<'a> Step<'a> {
    fn thought(a: &'a opencode_kit::model::Assistant, index: usize, body: &'a ReasoningText, started: i64, completed: Option<i64>) -> Self {
        let took_ms = completed.filter(|_| started > 0).map(|c| (c - started).max(0));
        Step::Thought { msg: &a.id, index, body, took_ms, started, summary: thought_fold::sends_summary(a) }
    }

    /// Tool fields when `self` is either `Step::Tool` or `Step::Synthetic`.
    pub fn tool_ref(&self) -> Option<ToolRef<'_>> {
        match self {
            Step::Tool { id, name, status, files, payload } => Some(ToolRef { id, name, status, files, payload }),
            Step::Synthetic(s) => Some(ToolRef { id: &s.id, name: &s.name, status: &s.status, files: &s.files, payload: &s.payload }),
            _ => None,
        }
    }
}

/// How calls on their own row draw.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Calls {
    /// One call as itself.
    One,
    /// Plain reads sharing a line.
    Reads,
    /// Edits, writes and patches sharing a file card.
    Files,
}

/// Which sub-item inside a transcript entry/part a [`Loc`] names.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum LocKind {
    Direct,
    Notice,
    Thought(u32),
    Change(u32),
    FlattenedCall(u32),
    FlattenedError,
}

/// Where a group's step comes from so virtual rows reconstruct it without re-folding the turn.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Loc {
    pub entry: u32,
    pub part: u32,
    pub kind: LocKind,
}

impl Loc {
    pub fn step<'a>(self, messages: &'a [opencode_kit::model::Message], script_diffs: bool) -> Option<Step<'a>> {
        use opencode_kit::model::Message;
        let m = messages.get(self.entry as usize)?;
        if self.kind == LocKind::Notice {
            return match m {
                Message::Notice(n) => Some(Step::Notice(n)),
                _ => None,
            };
        }
        let a = match m {
            Message::Assistant(a) => a,
            Message::Note { step, .. } => &**step,
            _ => return None,
        };
        Some(match (a.parts.get(self.part as usize)?, self.kind) {
            (Part::Text { text }, _) => Step::Text { body: text },
            (Part::Reasoning { text, started, completed }, LocKind::Thought(n)) => Step::thought(a, n as usize, text, *started, completed.get()),
            (Part::Tool(t), LocKind::Change(idx)) => {
                Step::Change { msg: &a.id, script: &t.id, index: idx as usize, file: rules::script_change_summary_at(&t.name, &t.status, t.payload.summary(), idx as usize)?, payload: &t.payload }
            }
            (Part::Tool(t), LocKind::FlattenedCall(idx)) => {
                Step::Synthetic(codemode::resolve_shared_part(&t.id, &t.status, &t.payload, t.files(), Some(idx), script_diffs)?)
            }
            (Part::Tool(t), LocKind::FlattenedError) => {
                Step::Synthetic(codemode::resolve_shared_part(&t.id, &t.status, &t.payload, t.files(), None, script_diffs)?)
            }
            (Part::Tool(t), _) => Step::Tool { id: &t.id, name: &t.name, status: &t.status, files: t.files(), payload: &t.payload },
            _ => return None,
        })
    }
}

/// The tool name of a steer part (`marionette_wire::STEER_TOOL`): a prompt sent while the turn
/// worked, which stays inside its turn (React `SteerItem`).
pub const STEER_TOOL: &str = "mn_steer";

/// The tool name of a command approval part (`marionette_wire::APPROVAL_TOOL`). React treats it
/// as a steer (`groupAgentActivity`): a row of its own at its place in the stream.
pub const APPROVAL_TOOL: &str = "mn_approval";

/// The tool name of a nested session report (`marionette_wire::NOTE_TOOL`). React keeps it out
/// of a fold (`groupAgentActivity`): a row of its own, as a steer.
pub const NOTE_TOOL: &str = "mn_note";

/// The tool name of a secret request (`marionette_wire::SECRET_TOOL`): a card of its own.
pub const SECRET_TOOL: &str = "mn_secret";
/// The tool name of a worker token stream (`marionette_wire::WORKER_TOOL`): a bubble of its own
/// while the swarm action runs.
pub const WORKER_TOOL: &str = "mn_worker";

/// The input is `{"gone": true}`. It compares the stored hash, because a read of the input
/// unpacks it, and this runs for each tool row.
fn gone(payload: &ToolPayload) -> bool {
    static GONE: std::sync::OnceLock<u64> = std::sync::OnceLock::new();
    let hash = |p: &ToolPayload| p.summary().input.input_hash;
    hash(payload) == *GONE.get_or_init(|| hash(&ToolPayload::new(WORKER_TOOL, serde_json::json!({"gone": true}), serde_json::Value::Null)))
}
/// The key prefix of the steer row that draws a secret request card.
pub(crate) const SECRET_KEY: &str = "sr-";
/// The key prefix of the steer row that draws a worker bubble.
pub(crate) const WORKER_KEY: &str = "wk-";

/// The key prefix of the steer row that draws an approval card.
pub(crate) const APPROVAL_KEY: &str = "ap-";
/// The key prefix of the steer row that draws a nested session report.
pub(crate) const NOTE_KEY: &str = "sn-";

/// The tool name of a Marionette receipt (`marionette_wire::RECEIPT_TOOL`). A receipt that React
/// keeps out of the fold ([`crate::receipts::top_level`]) is a row of its own; the others are
/// steps of the tool fold.
pub const RECEIPT_TOOL: &str = "mn_receipt";
/// The key prefix of a receipt on a row of its own.
pub(crate) const RECEIPT_KEY: &str = "rc-";

/// Whether `step` is a receipt in the fold: it is not a tool call, so no headline counts it.
pub(crate) fn is_receipt(step: &Step) -> bool {
    step.tool_ref().is_some_and(|t| t.name == RECEIPT_TOOL)
}

/// One timeline row of a turn's assistant work.
#[derive(Debug)]
pub enum Block<'a> {
    /// Folded thoughts, tool calls, notices and commentary; `at`: each step's [`Loc`].
    Group { key: String, steps: Vec<Step<'a>>, at: Vec<Loc> },
    Text { key: String, body: &'a ProseText, msg: usize, part: usize, live: bool },
    /// Background shells started together, or reporting back one after another, as one events
    /// row (`groupContent`'s `events`, `groupNotices`): "Started 2 shells".
    Events { key: String, steps: Vec<Step<'a>>, at: Vec<Loc> },
    /// One subagent event, a call or a report, on a row of its own (`groupContent`'s
    /// `subagent`, anomalyco/opencode#64017); `at` locates its step directly inside the turn.
    Subagent { key: String, step: Step<'a>, at: Loc },
    /// A question call, once answered, dismissed or failed (`question_row`).
    Question { id: &'a str, status: &'a ToolStatus, payload: &'a ToolPayload, at: Loc },
    /// Thoughts on a row of their own, one after another with nothing between (`groupContent`'s
    /// `thought`): Thinking separately, or (`live`) the row that stands at the end of a running
    /// turn in place of the status line (`TimelineRow.Thinking`): the thought the model is
    /// writing after the finished ones it follows (`before`), or the finished thoughts the turn
    /// ends on. Its key is its first thought's, so a thought joining it keeps the row.
    Thought { key: String, steps: Vec<Step<'a>>, at: Vec<Loc>, live: bool },
    /// Calls on their own row (their kind shows separately).
    Calls { key: String, kind: Calls, steps: Vec<Step<'a>>, at: Vec<Loc> },
    /// A steer: a prompt sent while the turn worked (React `SteerNote`), on a row of its own.
    /// A key that starts with [`APPROVAL_KEY`] draws a command approval card in its place.
    Steer { key: String, payload: &'a ToolPayload, at: Loc },
}

/// Whether every step is a thought: a notice never merges into a preceding run of thoughts
/// alone (`projection.ts`'s `joins`), though thoughts after a notice still join it.
pub(crate) fn all_thoughts(group: &[Step]) -> bool {
    !group.is_empty() && group.iter().all(|s| matches!(s, Step::Thought { .. }))
}

/// The row key of a notice, delivered or still waiting ("`PendingNotice`"): a subagent's
/// report on the row its call made, a background shell's in the events that report, else the
/// notice's own, or the activity group's it opens when notices fold into one (`fold_with`). A
/// waiting notice becomes the delivered row under the same key, so delivery keeps its row.
pub fn notice_row_key(n: &Notice, detail: &Detail) -> String {
    match events::notice_event(n) {
        Some(ev) if ev.kind == events::Kind::Subagent => format!("a-{}", n.id),
        Some(_) => format!("c-ev-{}", n.id),
        None if crate::detail::notice_folds(n, detail) => format!("c-{}", n.id),
        None => format!("n-{}", n.id),
    }
}

/// The finished thoughts the rows so far end on, at or after `tail_floor`, with nothing after
/// them, taken off: the open group's last steps, or the row of thoughts last pushed
/// (`trailingThoughts`, `projection.ts:632-637`), and the key they stood under. A live thought row
/// keeps the activity group's key (`c-`) it becomes when a call follows, and the group keeps it.
fn take_tail<'a>(out: &mut Vec<Block<'a>>, group: &mut Vec<Step<'a>>, at: &mut Vec<Loc>, key: &mut Option<String>, tail_floor: u32) -> (Vec<Step<'a>>, Vec<Loc>, Option<String>) {
    if group.is_empty() {
        if !matches!(out.last(), Some(Block::Thought { live: false, at: locs, .. }) if locs.last().is_some_and(|l| l.entry >= tail_floor)) {
            return (Vec::new(), Vec::new(), key.take());
        }
        return match out.pop() {
            Some(Block::Thought { key: k, steps, at: locs, .. }) => (steps, locs, Some(k)),
            _ => (Vec::new(), Vec::new(), key.take()),
        };
    }
    let from = group.iter().zip(at.iter()).rposition(|(s, loc)| !matches!(s, Step::Thought { .. }) || loc.entry < tail_floor).map_or(0, |i| i + 1);
    let tail_at = at.split_off(from);
    let tail = group.split_off(from);
    // Only a group of thoughts alone hands its key on; one a call remains in keeps it.
    let kept = if from == 0 { key.take() } else { None };
    (tail, tail_at, kept)
}

/// Whether a live thought row stands at the end of a running turn in place of the status line
/// (`timeline-next/rules.ts`'s `liveThinkingShows`): wherever thinking isn't hidden, so the user
/// sees the streaming thought summary and can open the thought live even when settled thoughts
/// fold into the activity group.
pub fn live_thinking_shows(detail: &Detail) -> bool {
    detail.placement(Category::Thinking) != Placement::Hidden
}

/// Whether step `a` halted on an error, pending retry, or user interruption.
pub(crate) fn step_halted(a: &Assistant) -> bool {
    a.has_error() || a.retry().is_some() || a.failure().is_some_and(|f| crate::timeline::interrupted(&f.kind))
}

/// Whether the active run at the end of `messages` ends in thoughts (`projection.ts`'s `quietTail`
/// and `trailingThoughts`): its last part since the last `Idle` marker is a thought, with only empty
/// words or hidden notices/calls after it.
pub fn ends_in_thought(messages: &[opencode_kit::model::Message], detail: &Detail, executing: bool) -> bool {
    crate::working::walk_trailing_thoughts(messages, detail, executing, |_, _, _, _| false)
}

/// A row of thoughts' key: its first thought's, with a deterministic `(session, loc)` fallback.
fn thought_row_key(steps: &[Step], locs: &[Loc], scope: (&str, usize)) -> String {
    match steps.first() {
        Some(Step::Thought { msg, index, .. }) if !msg.is_empty() => format!("th-{msg}-{index}"),
        _ => {
            let loc = locs.first().copied().unwrap_or(Loc { entry: 0, part: 0, kind: LocKind::Thought(0) });
            format!("th-{}", fallback_step_id(scope, loc))
        }
    }
}

fn fallback_step_id((session, entry_base): (&str, usize), loc: Loc) -> String {
    let entry = entry_base + loc.entry as usize;
    let tag = match loc.kind {
        LocKind::Direct => format!("{entry}-{}", loc.part),
        LocKind::Notice => format!("n{entry}-{}", loc.part),
        LocKind::Thought(n) => format!("{entry}-{}-th{n}", loc.part),
        LocKind::Change(n) => format!("{entry}-{}-ch{n}", loc.part),
        LocKind::FlattenedCall(n) => format!("{entry}-{}-fc{n}", loc.part),
        LocKind::FlattenedError => format!("{entry}-{}-fe", loc.part),
    };
    if session.is_empty() { tag } else { format!("{session}:{tag}") }
}

fn flush_group<'a>(scope: (&str, usize), out: &mut Vec<Block<'a>>, group: &mut Vec<Step<'a>>, at: &mut Vec<Loc>, key: &mut Option<String>) {
    let seeded = key.take().filter(|k| k.len() > 2);
    if !group.is_empty() {
        let loc = at.first().copied().unwrap_or(Loc { entry: 0, part: 0, kind: LocKind::Direct });
        let key = seeded.unwrap_or_else(|| format!("c-{}", fallback_step_id(scope, loc)));
        out.push(Block::Group { key, steps: std::mem::take(group), at: std::mem::take(at) });
    }
}

/// Folds consecutive assistant messages (a turn's steps) as Desktop's timeline does, by the
/// default Timeline detail. `live`: the last one is still streaming.
pub fn fold<'a>(steps: &[&'a Assistant], live: bool) -> Vec<Block<'a>> {
    let entries: Vec<Entry<'a>> = steps.iter().map(|a| Entry::Step(a)).collect();
    fold_with(&entries, live, &Detail::default())
}

/// The place of a tool call in the last turn of a chat: the group that has it and its number there.
type Places = std::collections::HashMap<String, (String, usize)>;

fn call_places(messages: &[opencode_kit::model::Message], detail: &Detail) -> Places {
    use opencode_kit::model::Message;
    let from = messages.iter().rposition(|m| matches!(m, Message::User { .. })).map_or(0, |i| i + 1);
    let entries: Vec<Entry> = messages[from..].iter().filter_map(|m| if let Message::Assistant(a) = m { Some(Entry::Step(a)) } else { None }).collect();
    let mut out = Places::new();
    for block in fold_with(&entries, false, detail) {
        let Block::Group { key, steps, .. } = block else { continue };
        out.extend(steps.iter().enumerate().filter_map(|(i, st)| st.tool_ref().map(|t| (t.id.to_owned(), (key.clone(), i)))));
    }
    out
}

/// The open folds of the last turn, by the tool calls in them. The key of a group is its first
/// step, and a stored turn can start with another step than the live one (a thought with no words
/// is not stored). So the folds of the user follow their calls when the chat loads again.
pub struct OpenFolds(Vec<(String, bool, bool)>);

/// The open folds of `messages`. `None` when no fold of them is open.
pub fn open_folds<S: crate::TimelineHost>(s: &S, messages: &[opencode_kit::model::Message]) -> Option<OpenFolds> {
    if s.expanded().is_empty() && s.mn().cards.is_empty() {
        return None;
    }
    let open: Vec<_> = call_places(messages, &s.timeline_detail())
        .into_iter()
        .map(|(id, (key, at))| (id, s.expanded().contains(&key), s.mn().cards.contains(&format!("{key}:w{at}"))))
        .filter(|(_, fold, card)| *fold || *card)
        .collect();
    (!open.is_empty()).then_some(OpenFolds(open))
}

impl OpenFolds {
    /// Gives the calls the ids that the stored turn has. A live call can have another one.
    pub fn rename(&mut self, stored: &std::collections::HashMap<String, String>) {
        for (id, ..) in &mut self.0 {
            if let Some(card) = stored.get(id) {
                id.clone_from(card);
            }
        }
    }
}

/// The keys of `open` in `messages`: a fold (`true`) or the card of a call.
pub fn fold_keys<S: crate::TimelineHost>(s: &S, open: &OpenFolds, messages: &[opencode_kit::model::Message]) -> Vec<(bool, String)> {
    let places = call_places(messages, &s.timeline_detail());
    let mut out = Vec::new();
    for (id, fold, card) in &open.0 {
        let Some((key, at)) = places.get(id) else { continue };
        out.extend(fold.then(|| (true, key.clone())));
        out.extend(card.then(|| (false, format!("{key}:w{at}"))));
    }
    out
}

/// Opens the folds and the cards of `keys` that are shut.
pub fn open_keys<S: crate::TimelineHost>(s: &mut S, keys: Vec<(bool, String)>) {
    for (fold, key) in keys {
        if fold && !s.expanded().contains(&key) {
            s.expanded_mut().insert(key);
        } else if !fold && s.mn_mut().cards.insert(key) {
            s.mn_mut().bump_tools();
        }
    }
}

/// Whether an events block holds only reports (notices), or only launches (calls): the two never
/// share a row (`projection.ts`'s `joins`, `groupContent`).
fn events_of_notices(steps: &[Step]) -> bool {
    steps.iter().all(|s| matches!(s, Step::Notice(_)))
}

/// Whether the open activity group started the work `e` is about (`launches`).
fn launched(group: &[Step], e: &events::Event) -> bool {
    let Some(key) = events::work_key(e) else { return false };
    group.iter().any(|st| st.tool_ref().is_some() && crate::activity::label::step_event(st).is_some_and(|l| events::work_key(&l) == Some(key)))
}

/// A turn's `entries` as rows, by `detail`. `live`: the last step is still streaming. A block's
/// `msg` is its entry's index.
pub fn fold_with<'a>(entries: &[Entry<'a>], live: bool, detail: &Detail) -> Vec<Block<'a>> {
    fold_with_flags(("", 0), entries, live, detail, false, false)
}

/// Like [`fold_with`], scoped to `(session, entry_base)` and gated by `script_diffs` (the server's
/// `full_codemode` flag, `opencode#66509`) and `flatten_code_mode` (`opencode#67515`): with
/// `flatten_code_mode`, scripts flatten into native rows while `script_diffs` keeps script file diff cards active.
pub fn fold_with_flags<'a>(
    scope: (&str, usize),
    entries: &[Entry<'a>],
    live: bool,
    detail: &Detail,
    script_diffs: bool,
    flatten_code_mode: bool,
) -> Vec<Block<'a>> {
    let execute_block = script_diffs && !flatten_code_mode;
    let commentary = commentary(entries, !live);
    let mut out: Vec<Block<'a>> = Vec::new();
    let mut group: Vec<Step<'a>> = Vec::new();
    let mut at: Vec<Loc> = Vec::new();
    let mut key: Option<String> = None;
    // An events block joins the one before it only while nothing came between.
    let push_event = |out: &mut Vec<Block<'a>>, key: String, step: Step<'a>, loc: Loc| {
        let notice = matches!(step, Step::Notice(_));
        match out.last_mut() {
            Some(Block::Events { steps, at: locs, .. }) if events_of_notices(steps) == notice => { steps.push(step); locs.push(loc); }
            _ => out.push(Block::Events { key, steps: vec![step], at: vec![loc] }),
        }
    };
    let last = entries.iter().rposition(|e| matches!(e, Entry::Step(_)));
    let mut ends_on_thought = false;
    let mut tail_floor: u32 = 0;
    let mut seen_thoughts: std::collections::HashSet<String> = std::collections::HashSet::new();
    for (mi, e) in entries.iter().enumerate() {
        let a = match e {
            Entry::Notice(n) => {
                ends_on_thought = false;
                // Background work reporting back (`groupNotices`): a subagent's report is a row of
                // its own; a shell's, right after the group that started it, finishes there, else
                // it is an event of its own.
                if let Some(ev) = events::notice_event(n) {
                    let loc = Loc { entry: mi as u32, part: 0, kind: LocKind::Notice };
                    if ev.kind == events::Kind::Subagent {
                        flush_group(scope, &mut out, &mut group, &mut at, &mut key);
                        let row_key = if n.id.is_empty() { format!("a-{}", fallback_step_id(scope, loc)) } else { notice_row_key(n, detail) };
                        out.push(Block::Subagent { key: row_key, step: Step::Notice(n), at: loc });
                    } else if !ev.failed && launched(&group, &ev) {
                        group.push(Step::Notice(n));
                        at.push(loc);
                    } else {
                        flush_group(scope, &mut out, &mut group, &mut at, &mut key);
                        let row_key = if n.id.is_empty() { format!("c-ev-{}", fallback_step_id(scope, loc)) } else { notice_row_key(n, detail) };
                        push_event(&mut out, row_key, Step::Notice(n), loc);
                    }
                    continue;
                }
                // Flush a preceding thought-only run so it stays its own `Thought` row. Once a
                // notice opens the group, subsequent grouped thoughts join it (unlike official's
                // `joins` in `packages/session-ui/src/timeline-next/projection.ts:952-970`) so
                // consecutive silent wakes fold into one `N Notices` row.
                if all_thoughts(&group) {
                    flush_group(scope, &mut out, &mut group, &mut at, &mut key);
                }
                if group.is_empty() {
                    let loc = Loc { entry: mi as u32, part: 0, kind: LocKind::Notice };
                    let id = if n.id.is_empty() { fallback_step_id(scope, loc) } else { n.id.clone() };
                    key = Some(format!("c-{id}"));
                }
                group.push(Step::Notice(n));
                at.push(Loc { entry: mi as u32, part: 0, kind: LocKind::Notice });
                continue;
            }
            Entry::Skip => continue,
            Entry::Idle => { ends_on_thought = false; tail_floor = mi as u32 + 1; continue; }
            Entry::Step(a) => *a,
        };
        let halted = step_halted(a);
        let live_msg = live && !halted && Some(mi) == last && a.completed.is_none();
        // Keys count each kind apart, as the server's ordinals do: a thought arriving or
        // showing up in a refetched copy doesn't re-key the answer beside it.
        let (mut texts, mut thoughts) = (0, 0);
        for (pi, part) in a.parts.iter().enumerate() {
            let is_last = live_msg && pi + 1 == a.parts.len();
            // The group's key is its first step's: only that one formats it.
            let fold_in = |group: &mut Vec<Step<'a>>, at: &mut Vec<Loc>, key: &mut Option<String>, first: &dyn Fn() -> String, step: Step<'a>, kind: LocKind| {
                if key.is_none() {
                    *key = Some(first());
                }
                group.push(step);
                at.push(Loc { entry: mi as u32, part: pi as u32, kind });
            };
            match part {
                Part::Text { text } => {
                    let n = texts;
                    texts += 1;
                    // An empty text part shows nothing, live or not: its row arrives with its
                    // first words.
                    if text.is_blank() {
                        continue;
                    }
                    ends_on_thought = false;
                    let msg_stem = if a.id.is_empty() {
                        fallback_step_id(scope, Loc { entry: mi as u32, part: pi as u32, kind: LocKind::Direct })
                    } else {
                        a.id.clone()
                    };
                    let placement = if commentary.binary_search(&(mi, pi)).is_ok() { detail.placement(Category::Commentary) } else { Placement::Separate };
                    match placement {
                        Placement::Hidden => {}
                        Placement::Grouped => fold_in(&mut group, &mut at, &mut key, &|| format!("c-{msg_stem}-t{n}"), Step::Text { body: text }, LocKind::Direct),
                        Placement::Separate => {
                            flush_group(scope, &mut out, &mut group, &mut at, &mut key);
                            out.push(Block::Text { key: format!("t-{msg_stem}-{n}"), body: text, msg: mi, part: pi, live: is_last });
                        }
                    }
                }
                Part::Reasoning { text, started, completed } => {
                    let n = thoughts;
                    thoughts += 1;
                    // Marionette: a replayed thought (the same words again in this turn) does not
                    // show again (React `groupAgentActivity`, `turnThoughts`).
                    if !text.is_blank() && !seen_thoughts.insert(text.as_cow().trim().to_owned()) {
                        continue;
                    }
                    ends_on_thought = live_thinking_shows(detail);
                    if !ends_on_thought {
                        continue;
                    }
                    let loc = Loc { entry: mi as u32, part: pi as u32, kind: LocKind::Thought(n as u32) };
                    let msg_stem = if a.id.is_empty() { fallback_step_id(scope, loc) } else { a.id.clone() };
                    let step = Step::thought(a, n, text, *started, completed.get());
                    // The thought the model is writing stands at the end of the turn, even before
                    // its first words (`textShows`, `stepEvent`'s `reasoning`), after the finished
                    // thoughts it follows with nothing between (`projection.ts:568-575`, `before`).
                    let grouped = detail.placement(Category::Thinking) == Placement::Grouped;
                    // A thought that ended with no words still ends the running turn: it reads as
                    // Thinking until the next part arrives, rather than leaving its row for a
                    // moment before that part takes it. Grouped falls through and `take_tail`
                    // peels trailing thoughts into `TurnTail`.
                    if !grouped && is_last && (completed.is_none() || text.is_blank()) {
                        let (mut steps, mut locs, _kept) = take_tail(&mut out, &mut group, &mut at, &mut key, tail_floor);
                        flush_group(scope, &mut out, &mut group, &mut at, &mut key);
                        steps.push(step);
                        locs.push(loc);
                        let key = thought_row_key(&steps, &locs, scope);
                        out.push(Block::Thought { key, steps, at: locs, live: true });
                        continue;
                    }
                    if text.is_blank() {
                        // It still seeds the activity group's key, as it did while it ran, so
                        // the group a call after it opens is the row its Thinking stood on.
                        if grouped && group.is_empty() && key.is_none() {
                            key = Some(format!("c-{msg_stem}-{n}"));
                        }
                        continue;
                    }
                    match detail.placement(Category::Thinking) {
                        Placement::Grouped => fold_in(&mut group, &mut at, &mut key, &|| format!("c-{msg_stem}-{n}"), step, LocKind::Thought(n as u32)),
                        // A thought right after a row of thoughts joins it (`projection.ts:956-988`).
                        _ if group.is_empty() && matches!(out.last(), Some(Block::Thought { live: false, at: locs, .. }) if locs.last().is_some_and(|l| l.entry >= tail_floor)) => {
                            if let Some(Block::Thought { steps, at: locs, .. }) = out.last_mut() {
                                steps.push(step);
                                locs.push(loc);
                            }
                        }
                        _ => {
                            flush_group(scope, &mut out, &mut group, &mut at, &mut key);
                            let (steps, locs) = (vec![step], vec![loc]);
                            out.push(Block::Thought { key: thought_row_key(&steps, &locs, scope), steps, at: locs, live: false });
                        }
                    }
                }
                Part::Tool(t) => {
                    let (id, name, status, files, payload) = (&*t.id, t.name.as_str(), &t.status, t.files(), &t.payload);
                    let top_receipt = name == RECEIPT_TOOL && crate::receipts::top_level(&payload.input());
                    // A call that never ran leaves the chat (`drop_part` of the wire).
                    if gone(payload) {
                        continue;
                    }
                    // A worker bubble that ended or holds no text draws nothing: no row.
                    if name == WORKER_TOOL && crate::mn::worker::shown(&payload.input()).is_none() {
                        continue;
                    }
                    if name == STEER_TOOL || name == APPROVAL_TOOL || name == NOTE_TOOL || name == SECRET_TOOL || name == WORKER_TOOL || top_receipt {
                        flush_group(scope, &mut out, &mut group, &mut at, &mut key);
                        ends_on_thought = false;
                        let loc = Loc { entry: mi as u32, part: pi as u32, kind: LocKind::Direct };
                        let key = match name {
                            APPROVAL_TOOL => format!("{APPROVAL_KEY}{id}"),
                            NOTE_TOOL => format!("{NOTE_KEY}{id}"),
                            RECEIPT_TOOL => format!("{RECEIPT_KEY}{id}"),
                            SECRET_TOOL => format!("{SECRET_KEY}{id}"),
                            WORKER_TOOL => format!("{WORKER_KEY}{id}"),
                            _ => format!("st-{id}"),
                        };
                        out.push(Block::Steer { key, payload, at: loc });
                        continue;
                    }
                    if name == "execute" && let Some(flat_parts) = codemode::shared_execute_parts(id, status, payload, files, script_diffs, execute_block) {
                        ends_on_thought = false;
                        let (calls, errors): (Vec<_>, Vec<_>) = flat_parts.iter().cloned().partition(|p| !p.id.ends_with(":error"));
                        for p in calls {
                            let loc_kind = p.id.rsplit(":call:").next().and_then(|s| s.parse::<u32>().ok()).map_or(LocKind::Direct, LocKind::FlattenedCall);
                            place_tool(scope, &mut out, &mut group, &mut at, &mut key, detail, (mi, pi), Step::Synthetic(p), loc_kind);
                        }
                        if script_diffs {
                            place_changes(scope, &mut out, &mut group, &mut at, &mut key, detail, (mi, pi), (&a.id, id, name, status, payload));
                        }
                        for p in errors {
                            place_tool(scope, &mut out, &mut group, &mut at, &mut key, detail, (mi, pi), Step::Synthetic(p), LocKind::FlattenedError);
                        }
                        continue;
                    }
                    let sum = payload.summary();
                    let rule = rules::rule_summary(name, sum);
                    if rule.hidden {
                        continue;
                    }
                    if rules::stopped_summary(status, sum) && sum.input.empty_input {
                        if script_diffs {
                            place_changes(scope, &mut out, &mut group, &mut at, &mut key, detail, (mi, pi), (&a.id, id, name, status, payload));
                        }
                        continue;
                    }
                    ends_on_thought = false;
                    if rule.alone {
                        let loc = Loc { entry: mi as u32, part: pi as u32, kind: LocKind::Direct };
                        if !matches!(status, ToolStatus::Pending | ToolStatus::Running) {
                            flush_group(scope, &mut out, &mut group, &mut at, &mut key);
                            out.push(Block::Question { id, status, payload, at: loc });
                        }
                        continue;
                    }
                    let step = Step::Tool { id, name, status, files, payload };
                    place_tool(scope, &mut out, &mut group, &mut at, &mut key, detail, (mi, pi), step, LocKind::Direct);
                    if script_diffs {
                        place_changes(scope, &mut out, &mut group, &mut at, &mut key, detail, (mi, pi), (&a.id, id, name, status, payload));
                    }
                }
            }
        }
        if halted {
            ends_on_thought = false;
            tail_floor = mi as u32 + 1;
        }
    }
    // When Thinking stands apart (Separate), the trailing thoughts read as a live Thinking row.
    // When Grouped (default), the unified status lane (`TurnTail`) owns and expands the trailing
    // thoughts in place, so they never duplicate inside the activity group above it.
    let live_thinking = live && ends_on_thought;
    let (tail, tail_at, _kept) = if live_thinking { take_tail(&mut out, &mut group, &mut at, &mut key, tail_floor) } else { (Vec::new(), Vec::new(), None) };
    flush_group(scope, &mut out, &mut group, &mut at, &mut key);
    if !tail.is_empty() && detail.placement(Category::Thinking) == Placement::Separate {
        let key = thought_row_key(&tail, &tail_at, scope);
        out.push(Block::Thought { key, steps: tail, at: tail_at, live: true });
    }
    out
}

/// Places one direct or flattened tool step according to `detail` (`turnRows`, `opencode#67341`).
#[allow(clippy::too_many_arguments)]
fn place_tool<'a>(
    scope: (&str, usize),
    out: &mut Vec<Block<'a>>,
    group: &mut Vec<Step<'a>>,
    at: &mut Vec<Loc>,
    key: &mut Option<String>,
    detail: &Detail,
    (mi, pi): (usize, usize),
    step: Step<'a>,
    loc_kind: LocKind,
) {
    let Some(t) = step.tool_ref() else { return };
    let sum = t.summary();
    let rule = rules::rule_summary(t.name, sum);
    if rule.hidden {
        return;
    }
    let loc = Loc { entry: mi as u32, part: pi as u32, kind: loc_kind };
    let id = if t.id.is_empty() { fallback_step_id(scope, loc) } else { t.id.to_owned() };
    let failed = rules::failed_summary(t.name, t.status, sum);
    let placement = detail.placement(rule.category);
    if rule.category == Category::Subagents {
        if placement != Placement::Hidden {
            flush_group(scope, out, group, at, key);
            out.push(Block::Subagent { key: format!("a-{id}"), step, at: loc });
        }
        return;
    }
    match placement {
        Placement::Hidden => {}
        Placement::Grouped if rule.layout != rules::Layout::Event || !failed => {
            if key.is_none() {
                *key = Some(format!("c-{id}"));
            }
            group.push(step);
            at.push(loc);
        }
        _ if rule.layout == rules::Layout::Event => {
            flush_group(scope, out, group, at, key);
            let notice = matches!(step, Step::Notice(_));
            match out.last_mut() {
                Some(Block::Events { steps, at: locs, .. }) if events_of_notices(steps) == notice => { steps.push(step); locs.push(loc); }
                _ => out.push(Block::Events { key: format!("c-ev-{id}"), steps: vec![step], at: vec![loc] }),
            }
        }
        _ => {
            flush_group(scope, out, group, at, key);
            let kind = if grouped_read(&step) {
                Calls::Reads
            } else if !failed && file_tool(&step) {
                Calls::Files
            } else {
                Calls::One
            };
            match out.last_mut() {
                Some(Block::Calls { kind: k, steps, at: locs, .. }) if *k == kind && (kind == Calls::Files || (kind == Calls::Reads && steps.first().map(source_call_id) == Some(source_call_id(&step)))) => { steps.push(step); locs.push(loc); }
                _ => out.push(Block::Calls { key: format!("p-{id}"), kind, steps: vec![step], at: vec![loc] }),
            }
        }
    }
}

/// A script's changes, right after it, placed by the Edits setting even where the script itself
/// hides (`scriptChangeItems`, `placeScriptChange`): in the group, beside the files edited around
/// them, or not at all. `(mi, pi)`: the script's entry and part.
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn place_changes<'a>(
    scope: (&str, usize),
    out: &mut Vec<Block<'a>>,
    group: &mut Vec<Step<'a>>,
    at: &mut Vec<Loc>,
    key: &mut Option<String>,
    detail: &Detail,
    (mi, pi): (usize, usize),
    (msg, id, name, status, payload): (&'a str, &'a str, &str, &ToolStatus, &'a ToolPayload),
) {
    let placement = detail.placement(Category::Edit);
    if placement == Placement::Hidden {
        return;
    }
    for (k, file) in rules::script_change_summaries(name, status, payload.summary()) {
        let loc = Loc { entry: mi as u32, part: pi as u32, kind: LocKind::Change(k as u32) };
        let stem = if !msg.is_empty() || !id.is_empty() {
            format!("{msg}-{id}-f{k}")
        } else {
            fallback_step_id(scope, loc)
        };
        let step = Step::Change { msg, script: id, index: k, file, payload };
        if placement == Placement::Grouped {
            if group.is_empty() {
                *key = Some(format!("c-{stem}"));
            }
            group.push(step);
            at.push(loc);
            continue;
        }
        flush_group(scope, out, group, at, key);
        match out.last_mut() {
            Some(Block::Calls { kind: Calls::Files, steps, at: locs, .. }) => { steps.push(step); locs.push(loc); }
            _ => out.push(Block::Calls { key: format!("p-{stem}"), kind: Calls::Files, steps: vec![step], at: vec![loc] }),
        }
    }
}

/// The turn's commentary (`turnCommentary`, `session-ui/src/timeline/commentary.ts`,
/// anomalyco/opencode#64917), by entry and part, run by run: a prompt starts a turn, but wake-ups
/// from watches, subagents and jobs add idle-bounded runs to it, and each run keeps its own answer
/// out of the activity group. A run an idle marker closed is settled; the turn's last run is
/// settled once the turn is (`settled`). Sorted, for `binary_search`.
fn commentary(entries: &[Entry], settled: bool) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let mut from = 0;
    for (i, e) in entries.iter().enumerate() {
        if matches!(e, Entry::Idle) {
            run_commentary(entries, from..i, true, &mut out);
            from = i + 1;
        }
    }
    run_commentary(entries, from..entries.len(), settled, &mut out);
    out
}

/// One run's commentary (`runCommentary`): provider `native.phase` labels take precedence over
/// tool order (`commentary` always groups, `final_answer` never groups); otherwise text before
/// the run's last tool call is commentary. A `settled` run whose every visible text would be
/// commentary keeps its last as the answer, so an interrupted or tool-ending run still leaves
/// something to read.
fn run_commentary(entries: &[Entry], run: std::ops::Range<usize>, settled: bool, out: &mut Vec<(usize, usize)>) {
    use opencode_kit::model::TextPhase;
    let parts = || entries[run.clone()].iter().zip(run.clone()).flat_map(|(e, mi)| {
        let step = match e {
            Entry::Step(a) => Some(*a),
            Entry::Notice(_) | Entry::Skip | Entry::Idle => None,
        };
        step.into_iter().flat_map(move |a| a.parts.iter().enumerate().map(move |(pi, p)| ((mi, pi), p, a.text_phase(pi))))
    });
    let last_tool = parts().rfind(|(_, p, _)| matches!(p, Part::Tool(t) if t.name != STEER_TOOL)).map(|(at, _, _)| at);
    let start = out.len();
    for (at, p, phase) in parts() {
        if !matches!(p, Part::Text { .. }) {
            continue;
        }
        let is_commentary = phase == Some(TextPhase::Commentary)
            || (phase != Some(TextPhase::FinalAnswer) && last_tool.is_some_and(|lt| at < lt));
        if is_commentary {
            out.push(at);
        }
    }
    if start == out.len() {
        return;
    }
    let slice = &out[start..];
    let has_answer = parts().any(|(at, p, _)| {
        matches!(p, Part::Text { text } if !text.is_blank()) && slice.binary_search(&at).is_err()
    });
    if settled && !has_answer {
        let last_visible = parts().rfind(|(_, p, _)| matches!(p, Part::Text { text } if !text.is_blank())).map(|(at, _, _)| at);
        if let Some(answer) = last_visible
            && let Some(i) = out[start..].iter().position(|t| *t == answer)
        {
            out.remove(start + i);
        }
    }
}

/// A tool's name in a group's label (`toolTitle`).
pub fn tool_title(name: &str) -> &str {
    use opencode_i18n::t;
    match name {
        "read" => t!("ui.tool.read"),
        "list" => t!("ui.tool.list"),
        "glob" => t!("ui.tool.glob"),
        "grep" => t!("ui.tool.grep"),
        "browser" => t!("ui.tool.browser"),
        "webfetch" => t!("ui.tool.webfetch"),
        "websearch" => t!("ui.tool.websearch"),
        "subagent" | "task" => t!("ui.tool.agent.default"),
        "shell" | "bash" => t!("ui.tool.shell"),
        "execute" => t!("ui.tool.execute"),
        "edit" => t!("ui.messagePart.title.edit"),
        "write" => t!("ui.messagePart.title.write"),
        "patch" | "apply_patch" => t!("ui.tool.patch"),
        "question" => t!("ui.tool.questions"),
        "skill" => t!("ui.tool.skill"),
        _ => name,
    }
}

/// How long something took, as Desktop counts it (`ui.message.duration.*`): "3s",
/// "1m 5s", "1h 2m".
pub fn elapsed(ms: i64) -> String {
    use opencode_i18n::{integer, t};
    let total = (ms / 1000).max(0);
    if total < 60 {
        return t!("ui.message.duration.seconds", count = integer(total));
    }
    if total < 3600 {
        return t!("ui.message.duration.minutesSeconds", minutes = integer(total / 60), seconds = integer(total % 60));
    }
    t!("ui.message.duration.hoursMinutes", hours = integer(total / 3600), minutes = integer(total / 60 % 60))
}

fn call<'a>(st: &'a Step<'a>) -> Option<crate::tools::Call<'a>> {
    let t = st.tool_ref()?;
    Some(crate::tools::Call::from_payload(t.id, t.name, t.status, t.payload))
}

/// Plain read sharing a line (`facts.ts:220-225`, `opencode#67341`): not failed, not image, no loaded instructions, not repeated.
fn grouped_read(st: &Step) -> bool {
    let Some(t) = st.tool_ref().filter(|t| t.name == "read") else { return false };
    let sum = t.summary();
    let image = crate::images::shows(t.files) || sum.input.path().is_some_and(|p| {
        let p = p.to_ascii_lowercase();
        [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif", ".bmp", ".ico"].iter().any(|e| p.ends_with(e))
    });
    *t.status != ToolStatus::Error && !image && sum.loaded().is_empty() && sum.repeat_count().is_none()
}

/// An edit, write or patch that didn't fail: it joins the file card of the steps beside it.
fn file_tool(st: &Step) -> bool {
    st.tool_ref().is_some_and(|t| *t.status != ToolStatus::Error && matches!(t.name, "edit" | "multiedit" | "write" | "patch" | "apply_patch"))
}

/// A change a script made, which shows with the files edited beside it.
fn script_change(st: &Step) -> bool { matches!(st, Step::Change { .. }) }

fn source_call_id<'a>(st: &'a Step<'a>) -> Option<&'a str> {
    st.tool_ref().and_then(|t| t.summary().source_call_id())
}


#[cfg(test)]
mod tests {
    use super::*;
    use opencode_kit::model::parse_messages;
    use serde_json::json;

    /// The blocks of one finished turn: a thought, a command, a thought, a file read, a text, a
    /// thought, a command, and the last text.
    fn blocks(steps: bool, answer: bool) -> Vec<String> {
        let card = |id: &str, kind: &str| json!({"type": "card", "id": id, "kind": kind, "goal": "x", "status": "done", "result": {"output": "ok"}});
        let display = [
            json!({"type": "message", "role": "user", "text": "go"}),
            json!({"type": "thinking", "text": "First I look.", "duration_ms": 1000}),
            card("c1", "run_command"),
            json!({"type": "thinking", "text": "Now the file.", "duration_ms": 1000}),
            card("c2", "read_file"),
            json!({"type": "message", "role": "assistant", "text": "I found it."}),
            json!({"type": "thinking", "text": "One more check.", "duration_ms": 1000}),
            card("c3", "run_command"),
            json!({"type": "message", "role": "assistant", "text": "All done."}),
        ];
        let messages = parse_messages(&marionette_wire::messages_page("s", &display));
        let detail = crate::work_detail(steps, answer);
        let turn = &messages[1..];
        let entries = crate::timeline::entries_in(&messages, turn, &detail);
        let word = |st: &Step| match st {
            Step::Thought { .. } => "thought",
            Step::Text { .. } => "text",
            _ => "call",
        };
        fold_with(&entries, false, &detail)
            .iter()
            .map(|b| match b {
                Block::Text { body, .. } => body.as_cow().into_owned(),
                Block::Group { steps, .. } => steps.iter().map(word).collect::<Vec<_>>().join("+"),
                Block::Thought { .. } => "Thought".into(),
                _ => "other".into(),
            })
            .collect()
    }

    /// "Send now" takes the row of a call that the model still wrote away, under any tool name.
    #[test]
    fn a_call_that_never_ran_has_no_row() {
        let tool = |input: serde_json::Value| ToolPayload::new("run_parallel", input, json!({"output": ""}));
        assert!(gone(&tool(json!({"gone": true}))));
        assert!(!gone(&tool(json!({"goals": []}))) && !gone(&ToolPayload::default()));
    }

    #[test]
    fn each_chat_style_folds_its_own_rows() {
        assert_eq!(blocks(true, false), ["Thought", "call", "Thought", "call", "I found it.", "Thought", "call", "All done."]);
        assert_eq!(blocks(false, false), ["thought+call+thought+call", "I found it.", "thought+call", "All done."]);
        assert_eq!(blocks(false, true), ["thought+call+thought+call+text+thought+call", "All done."]);
    }
}
