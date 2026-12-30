//! How a turn's folded activity group draws: its header, and its rows when it is open.
//! Standalone block renderers live in [`super::blocks`].

use rune::{El, col};

use super::blocks::{thought_foot, thoughts_in_row};
use super::Step;
use crate::TimelineHost;
use crate::activity::{event_row, events, label as activity};
use crate::mn::tool_card;
use crate::palette::Pal;

/// Between an open group's label and its first step, and between items inside an open group:
/// 16 from text to text (`--tool-content-gap: var(--timeline-gap-s)`,
/// `context-tool-group-list { gap: var(--timeline-gap-s) }`, `timeline-next.css:416,426-427,475-486`,
/// `opencode#67760`).
const GROUP_GAP: f32 = crate::timeline::rhythm::S;
/// A 28 pt trigger's empty vertical overhang on each side of its 16 pt line
/// (`timeline-next.css:402` uses `padding-block: 6px; margin-block: -6px`; Rune keeps the 28 pt
/// box and subtracts each row's overhang from the gap between rows).
pub(super) const TRIGGER_INSET: f32 = 6.0;
/// Conservative minimum vertical stride of one planned row inside an open group: a 28 pt trigger
/// plus its 4 pt inter-row gap (`GROUP_GAP - 2 * TRIGGER_INSET`, 16 pt text-to-text). Used both
/// for the pinned-end tall-open tail glide and as the collapse sweep fallback.
pub(super) const ROW_MIN_H: f32 = 28.0 + (GROUP_GAP - 2.0 * TRIGGER_INSET);

/// The folded row of a group of work. A group of thoughts alone is one thought row, and one of
/// shell reports alone is the events row it is. Any other group is a React `ActivityGroup` under
/// its headline ("Ran 2 commands, explored 1 file"). A running turn draws it the same way (owner
/// change 2026-12-21), so nothing moves or changes color when the turn ends. `live`: the turn
/// runs, so a step under way reads "Searching" and not "Searched".
#[allow(clippy::too_many_arguments)]
pub fn group<S: TimelineHost>(
    s: &S,
    p: &Pal,
    session: &str,
    key: &str,
    steps: &[Step],
    live: bool,
    fade: f32,
) -> El {
    if steps.iter().all(|st| matches!(st, Step::Thought { .. })) {
        let foot = thought_foot(s, steps);
        return thoughts_in_row(s, p, steps, live, false, fade, crate::style::sticky_top(), Some(key)).pb((TRIGGER_INSET - foot).max(0.0));
    }
    let work = activity::work_events(steps);
    let work_only = !work.is_empty() && steps.iter().all(is_work);
    if work_only {
        // Work alone folds by its events key, while its timeline row and scroll hold live on `key`.
        let disclosure = group_disclosure_key(key, steps);
        let hint = run_events(steps).iter().filter(|e| e.title.is_some()).count() as f32 * ROW_MIN_H;
        let (rk, hk, dk) = (key.to_owned(), format!("{key}/trigger"), disclosure.clone());
        let (rk2, hk2, dk2) = (rk.clone(), hk.clone(), disclosure.clone());
        return event_row::view(
            s,
            p,
            session,
            &disclosure,
            &work,
            s.expanded().contains(&disclosure),
            move |s: &mut S, tx: &mut rune::Tx| {
                crate::disclosure::press_fold(s, tx, &dk, &rk, &hk, hint);
            },
            move |s: &mut S, tx: &mut rune::Tx| {
                if s.expanded().contains(&dk2) && !crate::disclosure::is_shutting(s, &dk2) {
                    crate::disclosure::press_fold(s, tx, &dk2, &rk2, &hk2, 0.0);
                }
            },
        );
    }
    super::work::sealed_group(s, p, key, steps, live)
}

/// The rows of an open React `ActivityGroup` (`activity-rows`): one "Thought" row for
/// each run of thoughts (React `ThinkingBlock` with `row`, which opens to its reasoning), and one
/// row for each tool call. A notice has no row, and a thought with no text draws
/// nothing. `live`: the turn still runs.
pub(super) fn worked_rows<S: TimelineHost>(s: &S, p: &Pal, steps: &[Step], key: &str, live: bool) -> El {
    // `flex flex-col gap-px mt-0.5`.
    let mut rows = col().key("worked-rows").w_full().mt(crate::style::mn_rem(0.125)).gap(1.0);
    let end = steps.len();
    let same = super::work::failure_counts(steps);
    let waves = crate::receipts::waves(steps);
    let mut i = 0;
    while i < end {
        // One swarm draws one row for all its results.
        if let Some((_, results)) = waves.iter().find(|(at, _)| *at == i) {
            let input = |at: usize| steps[at].tool_ref().map(|t| (t.id.to_owned(), t.payload.input()));
            if let Some((id, head)) = input(i).filter(|(_, v)| v["covered"] != true || !results.is_empty()) {
                let results: Vec<_> = results.iter().filter_map(|at| input(*at)).collect();
                rows = rows.child(crate::receipts::wave_card::<S>(s, &id, &head, &results));
            }
            i += 1;
            continue;
        }
        if waves.iter().any(|(_, results)| results.contains(&i)) {
            i += 1;
            continue;
        }
        if same[i] == 0 {
            i += 1;
            continue;
        }
        match &steps[i] {
            Step::Thought { .. } => {
                let n = steps[i..end].iter().take_while(|st| matches!(st, Step::Thought { .. })).count();
                rows = rows.child(super::thought_fold::view(s, p, &super::thought_fold::key(key, i), &steps[i..i + n], live));
                i += n;
                continue;
            }
            // A text of the pilot before its last one (the chat style "Only the final answer").
            Step::Text { body } => {
                let prose = crate::timeline::markdown_view::<S>(p, &body.as_cow(), 0.0, false);
                rows = rows.child(col().key(format!("{key}:t{i}")).w_full().py(crate::style::mn_rem(0.375)).child(prose));
            }
            Step::Tool { id, name, payload, .. } if *name == super::RECEIPT_TOOL => {
                rows = rows.child(crate::receipts::mark::<S>(s, id, payload, same[i]));
            }
            Step::Tool { id, name, payload, status, .. } => {
                let busy = crate::tools::busy(status, live);
                let input = payload.input();
                let meta = payload.metadata();
                let end = tool_card::end_of(&meta);
                let goal = crate::style::mn_tool_goal(&input);
                let row_key = format!("{key}:w{i}");
                let react = super::work::react_kind(name);
                let (verb, shown) = tool_words(name, &input, end, busy);
                // The opener of the goal. A Python cell shows no code in its row, so the button
                // shows it as its tooltip.
                let link = (!shown.is_empty()).then(|| crate::peek::goal_link::<S>(&row_key, id, &react, &goal, shown));
                // React `parseEditDiff(card.result?.diff)` for a file write.
                let diff = matches!(react.as_str(), "write_file" | "edit_file" | "hash_edit").then(|| crate::mn::edit_diff::EditDiff::of_metadata(&meta)).flatten();
                let counts = diff.as_ref().and_then(|d| crate::mn::edit_diff::counts(d.added, d.removed));
                // React `linkKind === "command" && goalValue`: the raw command of a run. The goal of a
                // batch is a count.
                let command = (react == "run_command").then(|| input["command"].as_str().unwrap_or(&goal).trim().to_owned()).filter(|c| !c.is_empty() && !c.starts_with("command batch ("));
                let run = command.as_deref().map(|c| crate::mn::risk::run_button(s, &row_key, c));
                let open = s.mn().cards.contains(&row_key);
                // The verb opens the card (React `ActionCard` `onToggle`).
                let toggle = row_key.clone();
                // A call with no fold around it. When a second step joins it, the fold that the
                // two get is open, so the card that the user reads stays.
                let lone = (steps.len() == 1).then(|| key.to_owned());
                let facts = if busy { None } else { tool_card::meta_text(&meta) };
                let line = crate::style::mn_tool_row(row_key.clone(), name, &verb, same[i], end, link, counts, open, facts, run)
                    .role("button")
                    .label(format!("{verb} {goal}"))
                    .expanded(open)
                    .cursor(rune::Cursor::Pointer)
                    .on_press(move |s: &mut S, tx: &mut rune::Tx| {
                        let mn = s.mn_mut();
                        let opening = !mn.cards.remove(&toggle);
                        if opening {
                            mn.cards.insert(toggle.clone());
                        }
                        mn.bump_tools();
                        match &lone {
                            Some(fold) if opening => _ = s.expanded_mut().insert(fold.clone()),
                            Some(fold) => _ = s.expanded_mut().remove(fold),
                            None => {}
                        }
                        // The card shows at once, and its row stays under the pointer.
                        tx.instant();
                        crate::disclosure::anchor(s, tx, opening, &toggle, &toggle);
                    });
                rows = rows.child(line);
                if open {
                    rows = rows.children(tool_card::body::<S>(&row_key, id, &react, &goal, &input, &meta));
                }
            }
            _ => {}
        }
        i += 1;
    }
    rows
}

/// The verb and the goal text of a tool call.
fn tool_words(name: &str, input: &serde_json::Value, end: tool_card::End, busy: bool) -> (String, String) {
    let goal = crate::style::mn_tool_goal(input);
    let react = super::work::react_kind(name);
    let note = input["description"].as_str().unwrap_or("");
    if end == tool_card::End::Skipped { skipped_words(&react, name, &goal, note) } else { row_words(&react, name, &goal, note, busy) }
}

/// The words of a call for a fold that holds only this call and thoughts. `None` with no words.
pub(super) fn call_words(t: &super::ToolRef, live: bool) -> Option<(String, String)> {
    let words = tool_words(t.name, &t.payload.input(), tool_card::end_of(&t.payload.metadata()), crate::tools::busy(t.status, live));
    (!words.0.trim().is_empty()).then_some(words)
}

/// The verb and the goal text of a row, as React `ActionCard` words them. A command shows the note
/// of the model, and its card holds the exact text.
fn row_words(react: &str, name: &str, goal: &str, note: &str, busy: bool) -> (String, String) {
    let shorten = || if crate::peek::redundant_goal(name, goal) { String::new() } else { crate::style::mn_shorten_goal(goal, 72, react) };
    match react {
        "run_command" => {
            let t = command_title::title(goal, note, busy);
            return (t.verb, t.rest);
        }
        "view_image" => {}
        k => {
            if let Some(t) = command_title::tool(k) {
                let verb = if busy { t.1 } else { t.0 }.to_owned();
                let plain = k == "run_ipython" || goal.trim().is_empty();
                return (verb, if plain { t.2.to_owned() } else { format!("{}: {}", t.2, crate::style::mn_shorten_goal(goal, 72, k)) });
            }
        }
    }
    (crate::style::mn_tool_verb(name), shorten())
}

/// The words of a call that a guard refused. It did not run, so the row does not say "Ran" or
/// "Edited" (React `skippedRowTitle`).
fn skipped_words(react: &str, name: &str, goal: &str, note: &str) -> (String, String) {
    if react == "run_command" {
        let t = command_title::title(goal, note, true);
        return ("Skipped".into(), if note.trim().is_empty() { t.rest } else { t.text() });
    }
    if react != "view_image" && let Some((_, now, object)) = command_title::tool(react) {
        return ("Skipped".into(), format!("{} {object}", now.to_lowercase()));
    }
    let shown = if crate::peek::redundant_goal(name, goal) { String::new() } else { crate::style::mn_shorten_goal(goal, 72, react) };
    (format!("Skipped {}", crate::style::react_row_label(react).to_lowercase()), shown)
}

/// A step that is work running on, in an opened group: a background shell reporting back
/// (`ContextGroup`'s `WorkRun`). Subagents never join a group.
fn is_work(st: &Step) -> bool {
    matches!(st, Step::Notice(n) if events::notice_event(n).is_some())
}

/// The disclosure a group folds by, which its row's clip watches (`timeline::wrap`): a group of
/// thoughts alone opens by its first thought's row (`r-{msg}-{index}`), work alone by the events
/// row it is (`{key}:events:{work}`), and anything else by the group's own key (`c-`).
pub fn group_disclosure_key(key: &str, steps: &[Step]) -> String {
    if let Some(Step::Thought { msg, index, .. }) = steps.first()
        && steps.iter().all(|st| matches!(st, Step::Thought { .. }))
    {
        return format!("r-{msg}-{index}");
    }
    if let Some(first) = steps.first().filter(|st| is_work(st))
        && steps.iter().all(is_work)
    {
        return format!("{key}:events:{}", work_key(first));
    }
    key.to_owned()
}

/// A run of work's key: its first report's.
fn work_key(st: &Step) -> String {
    match st {
        Step::Notice(n) => format!("work-{}", n.id),
        _ => String::from("work-"),
    }
}

/// Events in a run of work (`ContextGroup`'s `items`): shells reporting back, in order.
fn run_events(steps: &[Step]) -> Vec<events::Event> {
    steps.iter().filter_map(activity::step_event).collect()
}

