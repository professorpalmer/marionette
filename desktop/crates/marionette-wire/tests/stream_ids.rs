//! Frames with a `stream_id` (dual-channel streams, React `streamEventHandler.ts`): one part for
//! each id until `stream_item_done` or a tool fence. Frames with no id keep one part at a time.

use marionette_wire::{Turn, WORKER_TOOL};
use opencode_kit::model::{Message, Part, Transcript};
use serde_json::{Value, json};

/// The kit keeps the streaming marks in one map for the process, by message id: each test
/// takes its own session, so tests on other threads do not seal its parts.
static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

fn live(frames: &[Value]) -> Transcript {
    let s = format!("sess{}", NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed));
    let s = s.as_str();
    let mut t = Transcript::new(s.into(), Vec::new());
    let mut turn = Turn::new(s, marionette_wire::reply_id(s, 1));
    let (ty, body) = turn.prompt(&marionette_wire::user_id(s, 0), "go", 1);
    t.apply(ty, &body, 1);
    for (i, f) in frames.iter().enumerate() {
        for (ty, body) in turn.frame(f, 2 + i as i64) {
            t.apply(ty, &body, 2 + i as i64);
        }
    }
    t
}

/// The parts of the reply in order: ("r", text), ("t", text) or ("tool", name).
fn parts(t: &Transcript) -> Vec<(&'static str, String)> {
    let mut out = Vec::new();
    for m in &t.messages {
        if let Message::Assistant(a) = m {
            for p in &a.parts {
                match p {
                    Part::Text { text } => out.push(("t", text.as_cow().into_owned())),
                    Part::Reasoning { text, .. } => out.push(("r", text.as_cow().into_owned())),
                    Part::Tool(tool) => out.push(("tool", tool.name.to_string())),
                }
            }
        }
    }
    out
}

fn f(kind: &str, data: Value) -> Value {
    json!({"kind": kind, "data": data})
}

fn think(id: &str, text: &str) -> Value {
    f("thinking", json!({"text": text, "delta": true, "stream_id": id}))
}

fn say(id: &str, channel: &str, text: &str) -> Value {
    f("message_delta", json!({"text": text, "stream_id": id, "channel": channel}))
}

fn p(kind: &'static str, text: &str) -> (&'static str, String) {
    (kind, text.to_owned())
}

#[test]
fn interleaved_ids_keep_one_part_for_each_stream() {
    let t = live(&[
        think("r1", "I "),
        say("m1", "progress", "Look"),
        think("r1", "think"),
        say("m1", "progress", "ing"),
        think("r1", " more"),
        say("m1", "progress", " now"),
    ]);
    assert_eq!(parts(&t), vec![p("r", "I think more"), p("t", "Looking now")]);
}

#[test]
fn stream_item_done_seals_only_its_id() {
    let t = live(&[
        say("m1", "progress", "one"),
        say("m2", "progress", "two"),
        f("stream_item_done", json!({"stream_id": "m1"})),
        say("m1", "progress", " again"),
        say("m2", "progress", " more"),
    ]);
    // m1 sealed: its next delta opens a new part. m2 stays open.
    assert_eq!(parts(&t), vec![p("t", "one"), p("t", "two more"), p("t", " again")]);
}

#[test]
fn rotated_reasoning_id_continues_the_newest_reasoning_part() {
    let t = live(&[think("r1", "a"), say("m1", "progress", "x"), think("r2", "b")]);
    assert_eq!(parts(&t), vec![p("r", "ab"), p("t", "x")]);
}

#[test]
fn a_sealed_reasoning_part_opens_again_with_its_text() {
    let t = live(&[
        think("r1", "a"),
        f("stream_item_done", json!({"stream_id": "r1"})),
        think("r1", "b"),
    ]);
    assert_eq!(parts(&t), vec![p("r", "ab")]);
}

/// Whether each reasoning part of the reply is finished (`completed` set), in order.
fn reasoning_done(t: &Transcript) -> Vec<bool> {
    let mut out = Vec::new();
    for m in &t.messages {
        if let Message::Assistant(a) = m {
            for part in &a.parts {
                if let Part::Reasoning { completed, .. } = part {
                    out.push(!completed.is_none());
                }
            }
        }
    }
    out
}

#[test]
fn a_rotated_reasoning_item_keeps_the_thought_running_until_a_fence() {
    // Codex / Luna Responses: each reasoning item ends with `stream_item_done` and the next
    // one comes with a new id.
    let frames = [
        think("r1", "a"),
        f("stream_item_done", json!({"stream_id": "r1"})),
        think("r2", "b"),
        f("stream_item_done", json!({"stream_id": "r2"})),
    ];
    let t = live(&frames);
    assert_eq!(parts(&t), vec![p("r", "ab")]);
    assert_eq!(reasoning_done(&t), vec![false]);
    // A step end with no id does not finish it either.
    let mut more = frames.to_vec();
    more.push(f("stream_item_done", json!({})));
    assert_eq!(reasoning_done(&live(&more)), vec![false]);
    // A tool is a fence: the Thought ends with its full text.
    more.push(f("action_start", json!({"id": "c1", "kind": "read_file", "goal": "x.rs"})));
    let t = live(&more);
    assert_eq!(reasoning_done(&t), vec![true]);
    assert_eq!(parts(&t)[0], p("r", "ab"));
}

#[test]
fn the_answer_finishes_a_sealed_thought_at_once() {
    let head = [
        think("r1", "a"),
        f("stream_item_done", json!({"stream_id": "r1"})),
        say("p1", "progress", "Looking"),
    ];
    // Progress text does not end it: a rotated reasoning item can still continue it.
    assert_eq!(reasoning_done(&live(&head)), vec![false]);
    // The first answer delta ends it, before the answer finishes.
    let mut frames = head.to_vec();
    frames.push(say("m1", "answer", "Do"));
    assert_eq!(reasoning_done(&live(&frames)), vec![true]);
    frames.extend([
        say("m1", "answer", "ne"),
        f("stream_item_done", json!({})),
        f("message", json!({"role": "assistant", "text": "Done"})),
        f("assistant_done", json!({})),
    ]);
    let t = live(&frames);
    assert_eq!(reasoning_done(&t), vec![true]);
    assert_eq!(parts(&t), vec![p("r", "a"), p("t", "Looking"), p("t", "Done")]);
}

#[test]
fn reasoning_after_an_ended_thought_starts_a_new_part() {
    let t = live(&[
        think("r1", "a"),
        f("stream_item_done", json!({"stream_id": "r1"})),
        say("m1", "answer", "x"),
        think("r2", "b"),
    ]);
    assert_eq!(parts(&t), vec![p("r", "a"), p("t", "x"), p("r", "b")]);
    assert_eq!(reasoning_done(&t), vec![true, false]);
}

#[test]
fn a_thought_that_still_streams_stays_open_beside_the_answer() {
    // Not sealed: dual channels stay open together until a fence or the end.
    let frames = [think("r1", "a"), say("m1", "answer", "x"), think("r1", "b")];
    let t = live(&frames);
    assert_eq!(reasoning_done(&t), vec![false]);
    assert_eq!(parts(&t), vec![p("r", "ab"), p("t", "x")]);
    let mut done = frames.to_vec();
    done.push(f("assistant_done", json!({})));
    assert_eq!(reasoning_done(&live(&done)), vec![true]);
}

#[test]
fn a_tool_is_a_fence_for_every_stream() {
    let t = live(&[
        think("r1", "a"),
        say("m1", "progress", "x"),
        f("action_start", json!({"id": "c1", "kind": "read_file", "goal": "x.rs"})),
        f("action_result", json!({"id": "c1", "kind": "read_file", "ok": true, "output": ""})),
        think("r1", "b"),
        say("m1", "progress", "y"),
    ]);
    let kinds: Vec<_> = parts(&t).into_iter().map(|(k, v)| (k, if k == "tool" { String::new() } else { v })).collect();
    assert_eq!(kinds, vec![p("r", "a"), p("t", "x"), p("tool", ""), p("r", "b"), p("t", "y")]);
}

#[test]
fn answer_channel_seals_progress_of_other_ids() {
    let t = live(&[
        say("m1", "progress", "Checking"),
        say("m2", "answer", "Done"),
        say("m1", "progress", " later"),
    ]);
    assert_eq!(parts(&t), vec![p("t", "Checking"), p("t", "Done"), p("t", " later")]);
}

#[test]
fn final_message_replaces_the_sealed_answer_and_adds_no_copy() {
    let t = live(&[
        think("r1", "hm"),
        say("m1", "answer", "The ans"),
        f("stream_item_done", json!({})),
        f("message", json!({"role": "assistant", "text": "The answer."})),
        f("message", json!({"role": "assistant", "text": "The answer."})),
        f("assistant_done", json!({})),
    ]);
    assert_eq!(parts(&t), vec![p("r", "hm"), p("t", "The answer.")]);
}

#[test]
fn final_message_equal_to_an_earlier_part_is_a_no_op() {
    let t = live(&[
        say("m1", "answer", "Same"),
        f("stream_item_done", json!({})),
        think("r9", "late"),
        f("message", json!({"role": "assistant", "text": "Same"})),
    ]);
    assert_eq!(parts(&t), vec![p("t", "Same"), p("r", "late")]);
}

#[test]
fn frames_with_no_id_keep_one_part_at_a_time() {
    let t = live(&[
        f("thinking", json!({"text": "a", "delta": true})),
        f("message_delta", json!({"text": "x"})),
        f("thinking", json!({"text": "b", "delta": true})),
        f("stream_item_done", json!({})),
        f("message_delta", json!({"text": "y"})),
        f("message_delta", json!({"text": "z"})),
    ]);
    // A change of channel starts a new part, and the step end does not seal plain text.
    assert_eq!(parts(&t), vec![p("r", "a"), p("t", "x"), p("r", "b"), p("t", "yz")]);
}

#[test]
fn swarm_result_with_a_job_drops_the_worker_bubbles() {
    let worker = |id: &str| f("worker_delta", json!({"kind": "text", "text": "w", "worker_id": id}));
    let shown = |t: &Transcript| {
        let mut n = 0;
        for m in &t.messages {
            if let Message::Assistant(a) = m {
                for part in &a.parts {
                    if let Part::Tool(tool) = part
                        && tool.name.as_ref() == WORKER_TOOL
                        && tool.payload.input()["gone"] != true
                    {
                        n += 1;
                    }
                }
            }
        }
        n
    };
    let t = live(&[worker("w1"), f("swarm_result", json!({"job_id": "j1", "summary": "ok"}))]);
    assert_eq!(shown(&t), 0);
    // `applySwarmResultToItems` returns early with no job id: the bubble stays.
    let t = live(&[worker("w1"), f("swarm_result", json!({"summary": "ok"}))]);
    assert_eq!(shown(&t), 1);
}
