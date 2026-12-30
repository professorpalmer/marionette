//! A settled tool group (React `ActivityGroup`, `TranscriptList.tsx`). A finished turn keeps the
//! stream order of the live turn: each message of the pilot is its own row, and the tool calls
//! between two messages are one closed group under its headline ("Explored 1 file, 1 step"). A
//! group of one tool call is the row of that call (React `loneCard`).

use rune::{El, col, row};

use super::Step;
use crate::TimelineHost;
use crate::palette::Pal;
use crate::style::{mn_fold_chevron, mn_fold_words, mn_rem};

/// React `normalizeToolKind` on the Marionette kind that the wire maps to OpenCode tool `name`
/// (`marionette_wire::tools::tool_name`).
pub(crate) fn react_kind(name: &str) -> String {
    let k = match name {
        "read" => "read_file",
        "list" => "list_dir",
        "grep" => "search_files",
        "glob" => "glob_files",
        "bash" => "run_command",
        "edit" => "edit_file",
        "write" => "write_file",
        "webfetch" => "web_fetch",
        "websearch" => "web_search",
        "todowrite" => "todo",
        other => other,
    };
    k.to_lowercase().replace('-', "_")
}

/// The buckets of React `explorationBucket`, in `BUCKET_ORDER`.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Bucket {
    Files,
    Searches,
    Commands,
    Edits,
    Wiki,
    Fetches,
    Other,
    Swarms,
}

const BUCKET_ORDER: [Bucket; 8] = [Bucket::Files, Bucket::Searches, Bucket::Commands, Bucket::Edits, Bucket::Wiki, Bucket::Fetches, Bucket::Other, Bucket::Swarms];

/// React `explorationBucket`.
fn bucket(kind: &str) -> Bucket {
    let k = kind;
    if k == "read_file" || k == "read" || k == "view_image" || k == "open_project" || k.starts_with("read_") {
        return Bucket::Files;
    }
    if matches!(k, "write_file" | "edit_file" | "hash_edit" | "apply_hashline" | "delete" | "move") || k.starts_with("write_") || k.starts_with("edit_") {
        return Bucket::Edits;
    }
    if k == "grep" || k == "search" || k == "glob" || k.contains("grep") || k.contains("search") || k.contains("codegraph") {
        return Bucket::Searches;
    }
    if matches!(k, "run_swarm" | "run_parallel" | "run_implement" | "run_flow" | "flow_control") || k.contains("swarm") {
        return Bucket::Swarms;
    }
    if matches!(k, "run_command" | "run_terminal" | "execute" | "shell") || k.contains("command") || k.contains("terminal") || k.starts_with("run_") {
        return Bucket::Commands;
    }
    if k.contains("wiki") {
        return Bucket::Wiki;
    }
    if k.contains("fetch") || k == "web_fetch" {
        return Bucket::Fetches;
    }
    Bucket::Other
}

fn bucket_words(b: Bucket) -> (&'static str, &'static str) {
    match b {
        Bucket::Files | Bucket::Edits => ("file", "files"),
        Bucket::Searches => ("search", "searches"),
        Bucket::Commands => ("command", "commands"),
        Bucket::Wiki => ("wiki query", "wiki queries"),
        Bucket::Fetches => ("fetch", "fetches"),
        Bucket::Swarms => ("swarm", "swarms"),
        Bucket::Other => ("step", "steps"),
    }
}

/// React `activityHeadline(steps, false)` of a sealed group: "Ran 2 commands, explored 1 file".
/// `None` when the steps hold no tool call.
pub fn headline(steps: &[Step]) -> Option<String> {
    let mut counts = [0usize; 8];
    let mut targets: Vec<String> = Vec::new();
    let mut anonymous = 0;
    let mut any = false;
    let mut skipped = 0;
    for st in steps {
        let Some(t) = st.tool_ref() else { continue };
        if t.name == super::RECEIPT_TOOL {
            continue;
        }
        any = true;
        // A guard refused this call, so it is no edit and no command.
        if crate::mn::tool_card::skipped(&t) {
            skipped += 1;
            continue;
        }
        let b = bucket(&react_kind(t.name));
        if b == Bucket::Edits {
            let target = crate::style::mn_tool_goal(&t.payload.input()).trim().to_owned();
            if target.is_empty() {
                anonymous += 1;
            } else if !targets.contains(&target) {
                targets.push(target);
            }
            continue;
        }
        counts[BUCKET_ORDER.iter().position(|x| *x == b).unwrap_or(6)] += 1;
    }
    if !any {
        return None;
    }
    counts[3] = targets.len() + anonymous;
    // `HEADLINE_GROUP_ORDER`: edit, run, explore.
    let group = |b: Bucket| match b {
        Bucket::Edits => 0,
        Bucket::Commands | Bucket::Swarms => 1,
        _ => 2,
    };
    let mut phrases: [Vec<String>; 3] = [Vec::new(), Vec::new(), Vec::new()];
    for (i, b) in BUCKET_ORDER.iter().enumerate() {
        let n = counts[i];
        if n == 0 {
            continue;
        }
        let (one, many) = bucket_words(*b);
        phrases[group(*b)].push(format!("{n} {}", if n == 1 { one } else { many }));
    }
    let verbs = ["Edited", "Ran", "Explored"];
    let mut parts: Vec<String> = Vec::new();
    for g in 0..3 {
        if phrases[g].is_empty() {
            continue;
        }
        let verb = if parts.is_empty() { verbs[g].to_owned() } else { verbs[g].to_lowercase() };
        parts.push(format!("{verb} {}", phrases[g].join(", ")));
    }
    if skipped > 0 {
        parts.push(format!("{} {skipped} {}", if parts.is_empty() { "Skipped" } else { "skipped" }, if skipped == 1 { "step" } else { "steps" }));
    }
    Some(if parts.is_empty() { "Explored".to_owned() } else { parts.join(", ") })
}

/// React `splitFoldLabel`: the verb, and the rest after it.
pub fn split_label(label: &str) -> (&str, &str) {
    let text = label.trim();
    for lead in ["Worked for", "Exploring", "Explored", "Editing", "Edited", "Running", "Ran", "Skipped", "Thought", "Worked"] {
        if let Some(rest) = text.strip_prefix(lead)
            && rest.starts_with(char::is_whitespace)
        {
            return (lead, rest.trim_start());
        }
    }
    (text, "")
}

/// A React `FoldHeader`: `py-0.5`, the words, `gap-1`, the 11 px chevron. `key` is the
/// disclosure it opens. It is as wide as its words (`w-fit`).
fn fold_header<S: TimelineHost>(key: &str, lead: &str, rest: &str, open: bool, press: impl Fn(&mut S, &mut rune::Tx) + 'static) -> El {
    row()
        .key(format!("{key}/trigger"))
        .role("button")
        .label(format!("{lead} {rest}").trim_end().to_owned())
        .expanded(open)
        .self_start()
        .min_w(0.0)
        .h(18.0 + mn_rem(0.25))
        .gap(mn_rem(0.25))
        .center_y()
        .cursor(rune::Cursor::Pointer)
        .hover_group_pointer()
        .on_press(press)
        .child(mn_fold_words(lead, rest))
        .child(mn_fold_chevron(open))
}

/// A group of work, settled or of the running turn (`live`) (React `ActivityGroup`, `my-0.5`). A group of one tool call is the row of
/// that call. A group of thoughts alone is its thought row. Other work is a closed fold under the
/// activity headline, which opens to its rows. `key`: the row and the disclosure of the group.
pub(crate) fn sealed_group<S: TimelineHost>(s: &S, p: &Pal, key: &str, steps: &[Step], live: bool) -> El {
    let wrap = col().key(key.to_owned()).w_full().min_w(0.0).my(mn_rem(0.125));
    let receipts: Vec<serde_json::Value> = steps.iter().filter(|st| super::is_receipt(st)).filter_map(|st| st.tool_ref().map(|t| t.payload.input())).collect();
    let thoughts = steps.iter().any(|st| matches!(st, Step::Thought { .. }));
    // `quietSummary`: a fold of receipts alone is named by them, not by its thoughts.
    let label = headline(steps).or_else(|| (!receipts.is_empty() && !thoughts).then(|| crate::receipts::fold_label(&receipts)));
    // Texts and thoughts with no tool call (a question or a card stands before the next call).
    let label = label.or_else(|| steps.iter().any(|st| matches!(st, Step::Text { .. })).then(|| "Worked".to_owned()));
    let Some(label) = label else {
        // Receipts between thoughts keep their rows.
        if !receipts.is_empty() {
            return wrap.child(super::view::worked_rows(s, p, steps, key, live).mt(0.0));
        }
        return wrap.child(super::thought_fold::view(s, p, &super::thought_fold::key(key, 0), steps, live));
    };
    if lone_call(steps) {
        return wrap.child(super::view::worked_rows(s, p, steps, key, live).mt(0.0));
    }
    let lone = lone_tool(steps);
    let (lead, rest) = match lone.and_then(|t| super::view::call_words(&t, live)) {
        Some(words) => words,
        None => {
            let (lead, rest) = split_label(&label);
            (lead.to_owned(), rest.to_owned())
        }
    };
    let open = s.expanded().contains(key);
    let k = key.to_owned();
    let header = fold_header::<S>(key, &lead, &rest, open, move |s: &mut S, tx: &mut rune::Tx| {
        // It opens with a glide and shuts at once: the kept body of a shutting fold has no motion
        // here, so the rows stood still for that time after the press.
        let header = format!("{k}/trigger");
        if s.expanded().contains(&k) {
            crate::disclosure::flip_in_place(s, tx, &k, &header);
        } else {
            crate::disclosure::press_fold(s, tx, &k, &k, &header, 0.0);
        }
    });
    let mut wrap = wrap.child(header);
    if open {
        let body = col().key("body").w_full().child(super::view::worked_rows(s, p, steps, key, live)).fold_glide(crate::disclosure::fold(s.knobs()));
        wrap = wrap.child(body);
    }
    wrap
}

/// Whether `steps` draw as one tool call row: one tool call, with no thought and no text.
fn lone_call(steps: &[Step]) -> bool {
    lone_tool(steps).is_some() && !steps.iter().any(|st| matches!(st, Step::Thought { .. } | Step::Text { .. }))
}

/// The one tool call of a group. A fold of thoughts and one call has the words of that call, not
/// "Ran 1 command".
fn lone_tool<'a>(steps: &'a [Step]) -> Option<super::ToolRef<'a>> {
    let mut tools = steps.iter().filter_map(|st| st.tool_ref());
    tools.next().filter(|t| tools.next().is_none() && t.name != super::RECEIPT_TOOL)
}

/// `failedRoutingFingerprint`: the error and the goal of a swarm that did not start or that failed.
fn failure_of(st: &Step) -> Option<String> {
    let Step::Tool { name, payload, .. } = st else { return None };
    let input = payload.input();
    let word = |v: &serde_json::Value| v.as_str().unwrap_or("").trim().to_owned();
    let (error, goal) = if super::is_receipt(st) {
        let good = ["applied", "held_for_review", "analysis_ok"].iter().any(|k| input[*k] == true);
        if input["receipt"] != "swarm_result" || good {
            return None;
        }
        (word(&input["error"]), word(&input["objective"]))
    } else {
        if !matches!(react_kind(name).as_str(), "run_swarm" | "run_parallel") {
            return None;
        }
        let meta = payload.metadata();
        (word(&crate::mn::tool_card::facts(&meta)["error"]), crate::style::mn_tool_goal(&input).trim().to_owned())
    };
    (!error.is_empty()).then(|| format!("{error}\n{goal}"))
}

/// `collapseDuplicateFailedRoutingItems`: how many equal failures the row of each step stands for.
/// 0 hides the row. The result of a swarm stands for its call, because it shows the error.
pub(super) fn failure_counts(steps: &[Step]) -> Vec<usize> {
    let mut counts = vec![1; steps.len()];
    let mut first: std::collections::HashMap<String, usize> = Default::default();
    for (i, st) in steps.iter().enumerate() {
        let Some(f) = failure_of(st) else { continue };
        let Some(at) = first.get(&f).copied() else {
            first.insert(f, i);
            continue;
        };
        let (keep, hide) = if super::is_receipt(st) && !super::is_receipt(&steps[at]) { (i, at) } else { (at, i) };
        counts[keep] = counts[at] + 1;
        counts[hide] = 0;
        first.insert(f, keep);
    }
    counts
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_label_takes_the_verb() {
        assert_eq!(split_label("Ran 2 commands, explored 1 file"), ("Ran", "2 commands, explored 1 file"));
        assert_eq!(split_label("Worked for 1m 3s"), ("Worked for", "1m 3s"));
        assert_eq!(split_label("Skipped 2 steps"), ("Skipped", "2 steps"));
        assert_eq!(split_label("Ranked"), ("Ranked", ""));
    }

    #[test]
    fn a_refused_call_is_skipped_in_the_headline() {
        use opencode_kit::model::{ToolPayload, ToolStatus};
        use serde_json::json;
        let refused = json!({"error": "(SUPPRESSED: per-turn tool-call budget exhausted)"});
        let failed = json!({"error": "no such file"});
        let calls: Vec<(ToolStatus, ToolPayload)> = [("a.md", &json!({"output": "ok"})), ("b.md", &refused), ("c.md", &failed)]
            .into_iter()
            .map(|(f, r)| {
                let status = if r["error"].is_string() { ToolStatus::Error } else { ToolStatus::Completed };
                (status, ToolPayload::new("edit", json!({"filePath": f}), marionette_wire::tool_metadata(r)))
            })
            .collect();
        let steps: Vec<Step> = calls.iter().map(|(status, payload)| Step::Tool { id: "x", name: "edit", status, files: &[], payload }).collect();
        // A failed edit stays an edit that was tried, as in React.
        assert_eq!(headline(&steps).as_deref(), Some("Edited 2 files, skipped 1 step"));
        assert_eq!(headline(&steps[1..2]).as_deref(), Some("Skipped 1 step"));
    }

    #[test]
    fn equal_swarm_failures_share_one_row() {
        use opencode_kit::model::{ToolPayload, ToolStatus};
        use serde_json::json;
        let call = |goal: &str, error: &str| ToolPayload::new("run_swarm", marionette_wire::tool_input("run_swarm", &json!({"goal": goal})), marionette_wire::tool_metadata(&json!({"error": error})));
        let receipt = |goal: &str, error: &str| ToolPayload::new(crate::turns::RECEIPT_TOOL, json!({"receipt": "swarm_result", "objective": goal, "error": error}), json!({}));
        let calls = [
            ("run_swarm", call("audit", "no model")),
            ("run_swarm", call("audit", "no model")),
            (crate::turns::RECEIPT_TOOL, receipt("audit", "no model")),
            ("run_swarm", call("other", "no model")),
            ("run_command", call("audit", "no model")),
            (crate::turns::RECEIPT_TOOL, receipt("audit", "no model")),
        ];
        let status = ToolStatus::Error;
        let steps: Vec<Step> = calls.iter().map(|(name, payload)| Step::Tool { id: "x", name, status: &status, files: &[], payload }).collect();
        assert_eq!(failure_counts(&steps), [0, 0, 4, 1, 1, 0]);
    }

    #[test]
    fn buckets_follow_react() {
        assert!(bucket(&react_kind("bash")) == Bucket::Commands);
        assert!(bucket(&react_kind("run_swarm")) == Bucket::Swarms);
        assert!(bucket(&react_kind("grep")) == Bucket::Searches);
        assert!(bucket(&react_kind("list")) == Bucket::Other);
        assert!(bucket(&react_kind("read")) == Bucket::Files);
        assert!(bucket(&react_kind("webfetch")) == Bucket::Fetches);
    }
}
