//! The frames of the 2026-12-21 parity pass: edit diffs, secret requests, worker bubbles, tool
//! prep cards and notices, on the live path and the stored path.

use marionette_wire::{DIFF_KEY, SECRET_TOOL, Turn, WORKER_TEXT_CAP, WORKER_TOOL, messages_page};
use opencode_kit::model::{Message, Part, ToolStatus, Transcript, parse_messages};
use serde_json::{Value, json};

const S: &str = "sess";

fn live(frames: &[Value]) -> (Transcript, Turn) {
    let mut t = Transcript::new(S.into(), Vec::new());
    let mut turn = Turn::new(S, marionette_wire::reply_id(S, 1));
    let (ty, body) = turn.prompt(&marionette_wire::user_id(S, 0), "go", 1);
    t.apply(ty, &body, 1);
    for (i, f) in frames.iter().enumerate() {
        for (ty, body) in turn.frame(f, 2 + i as i64) {
            t.apply(ty, &body, 2 + i as i64);
        }
    }
    (t, turn)
}

fn tools(t: &Transcript) -> Vec<(String, String, ToolStatus, Value, Value)> {
    let mut out = Vec::new();
    for m in &t.messages {
        if let Message::Assistant(a) = m {
            for p in &a.parts {
                if let Part::Tool(tool) = p {
                    out.push((tool.id.to_string(), tool.name.to_string(), tool.status.clone(), tool.payload.input(), tool.payload.metadata()));
                }
            }
        }
    }
    out
}

fn texts(t: &Transcript) -> Vec<String> {
    let mut out = Vec::new();
    for m in &t.messages {
        if let Message::Assistant(a) = m {
            for p in &a.parts {
                if let Part::Text { text } = p {
                    out.push(text.as_cow().into_owned());
                }
            }
        }
    }
    out
}

fn f(kind: &str, data: Value) -> Value {
    json!({"kind": kind, "data": data})
}

const PATCH: &str = "--- a/x.rs\n+++ b/x.rs\n@@ -1 +1 @@\n-a\n+b\n";

#[test]
fn edit_diff_reaches_live_and_stored_tool_parts() {
    let (t, _) = live(&[
        f("action_start", json!({"id": "c1", "kind": "edit_file", "goal": "x.rs"})),
        f("action_result", json!({"id": "c1", "kind": "edit_file", "diff": {"added": 1, "removed": 1, "patch": PATCH, "truncated": true}})),
    ]);
    let calls = tools(&t);
    assert_eq!(calls.len(), 1);
    let d = &calls[0].4[DIFF_KEY];
    assert_eq!(d["added"], 1.0);
    assert_eq!(d["patch"], PATCH);
    assert_eq!(d["truncated"], true);

    let display = vec![
        json!({"type": "message", "role": "user", "text": "go", "ts": 1}),
        json!({"type": "card", "kind": "write_file", "call_id": "c2", "goal": "y.rs", "ts": 2, "result": {"diff": {"added": 3, "removed": 0, "patch": "+++ b/y.rs\n"}}}),
        // A diff with no numbers is no diff (`parseEditDiff`).
        json!({"type": "card", "kind": "write_file", "call_id": "c3", "goal": "z.rs", "ts": 3, "result": {"diff": {"added": "3", "removed": 0}}}),
    ];
    let t = Transcript::new(S.into(), parse_messages(&messages_page(S, &display)));
    let calls = tools(&t);
    assert_eq!(calls[0].4[DIFF_KEY]["added"], 3.0);
    assert_eq!(calls[0].4[DIFF_KEY]["truncated"], false);
    assert!(calls[1].4.get(DIFF_KEY).is_none());
}

#[test]
fn secret_request_is_one_card_for_each_pending_pair() {
    let req = json!({"connector": " GitHub ", "field": "token", "label": "GitHub token", "session_id": "s1"});
    let (t, _) = live(&[f("secret_request", req.clone()), f("secret_request", req.clone())]);
    let calls = tools(&t);
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].1, SECRET_TOOL);
    assert_eq!(calls[0].3["connector"], "github");
    assert_eq!(calls[0].3["status"], "pending");
    // A request in a later turn is a new card with its own id.
    let mut t = t;
    let mut next = Turn::new(S, marionette_wire::reply_id(S, 3));
    let (ty, body) = next.prompt(&marionette_wire::user_id(S, 2), "again", 40);
    t.apply(ty, &body, 40);
    for (ty, body) in next.frame(&f("secret_request", req.clone()), 50) {
        t.apply(ty, &body, 50);
    }
    let again = tools(&t);
    assert_eq!(again.len(), 2);
    assert_ne!(again[0].0, again[1].0);
    // Another pair is not blocked by a pending card.
    let other = json!({"connector": "github", "field": "user"});
    let (t, _) = live(&[f("secret_request", req.clone()), f("secret_request", other)]);
    assert_eq!(tools(&t).len(), 2);
    // No connector: no card.
    let (t, _) = live(&[f("secret_request", json!({"field": "token"}))]);
    assert!(tools(&t).is_empty());
    // A stored row keeps its status, and the label falls back to the field.
    let display = vec![
        json!({"type": "message", "role": "user", "text": "go", "ts": 1}),
        json!({"type": "secret_request", "connector": "slack", "field": "bot", "status": "saved", "ts": 2}),
        json!({"type": "secret_request", "connector": "slack", "field": "bot", "status": "pending", "ts": 3}),
    ];
    let t = Transcript::new(S.into(), parse_messages(&messages_page(S, &display)));
    let calls = tools(&t);
    assert_eq!(calls[0].3["status"], "saved");
    assert_eq!(calls[0].3["label"], "bot");
    // Two stored rows of one pair are two cards with two ids.
    assert_eq!(calls.len(), 2);
    assert_ne!(calls[0].0, calls[1].0);
    assert_eq!(calls[1].3["status"], "pending");
}

#[test]
fn the_workers_of_a_swarm_are_one_part_that_drops_at_its_end() {
    let big = "y".repeat(WORKER_TEXT_CAP + 10);
    let worker = |id: &str, text: &str| f("worker_delta", json!({"kind": "text", "text": text, "worker_id": id}));
    let (t, _) = live(&[
        f("action_start", json!({"id": "sw", "kind": "run_swarm", "goal": "audit"})),
        worker("w1", "hello "),
        worker("w2", "I read the files."),
        worker("w1", &big),
        worker("w2", "Both are long."),
    ]);
    let calls = tools(&t);
    let parts: Vec<_> = calls.iter().filter(|c| c.1 == WORKER_TOOL).collect();
    assert_eq!(parts.len(), 1);
    assert_eq!(parts[0].3["workers"][0].as_str().unwrap(), "y".repeat(WORKER_TEXT_CAP));
    assert_eq!(parts[0].3["workers"][1], "I read the files.\nBoth are long.");

    // A large swarm shares one limit, so a piece of text does not send megabytes.
    let (t, _) = live(&(0..300).map(|n| worker(&format!("w{n}"), &big)).chain((0..300).map(|n| worker(&format!("w{n}"), "z"))).collect::<Vec<_>>());
    let calls = tools(&t);
    let part = calls.iter().find(|c| c.1 == WORKER_TOOL).unwrap();
    assert_eq!(part.3["workers"].as_array().unwrap().len(), 300);
    assert!(part.3.to_string().len() < 100_000);

    let (t, _) = live(&[worker("w1", "x"), worker("w2", "x"), f("action_result", json!({"id": "sw", "kind": "run_swarm"}))]);
    let calls = tools(&t);
    let w = calls.iter().find(|c| c.1 == WORKER_TOOL).unwrap();
    assert_eq!(w.3["gone"], true);
    assert_eq!(w.2, ToolStatus::Completed);
}

#[test]
fn tool_prep_opens_the_card_that_action_start_fills() {
    let (t, turn) = live(&[
        f("tool_prep", json!({"name": "write_file", "id": "c1", "goal": "a.py"})),
        f("action_start", json!({"id": "c1", "kind": "write_file", "goal": "b.py"})),
    ]);
    let calls = tools(&t);
    assert_eq!(calls.len(), 1, "{calls:?}");
    assert_eq!(calls[0].1, "write");
    assert_eq!(calls[0].3["filePath"], "b.py");
    assert!(turn.has_signal());
    // A plan prep adds nothing.
    let (t, _) = live(&[f("tool_prep", json!({"name": "todo", "id": "c1"})), f("tool_prep", json!({"name": "todo"}))]);
    assert!(tools(&t).is_empty());
}

/// Each Autopilot round ends with an `assistant_done` that has `terminal: false`. The run is one turn.
#[test]
fn an_autopilot_round_does_not_end_the_turn() {
    let round = |text: &str| [f("message", json!({"role": "assistant", "text": text})), f("assistant_done", json!({"stop_cause": "natural", "terminal": false}))];
    let (_, turn) = live(&round("One."));
    assert!(!turn.ended());
    let mut frames: Vec<Value> = round("One.").into_iter().chain(round("Two.")).collect();
    frames.push(f("auto_halt", json!({"reason": "pilot reports objective met (no further investigation)", "snapshot": {}})));
    let (t, turn) = live(&frames);
    assert_eq!(texts(&t), ["One.", "Two."]);
    assert!(turn.ended() && turn.terminal().is_none(), "the row says that the run finished");
    let (_, turn) = live(&[f("auto_halt", json!({"reason": "token ceiling reached", "snapshot": {}}))]);
    assert!(turn.ended() && turn.terminal().is_some());
}

/// A refused or repeated call has no `action_start`: its result names the row.
#[test]
fn a_result_with_no_start_opens_its_card() {
    let (t, _) = live(&[f("action_result", json!({"id": "c1", "kind": "read_file", "goal": "a.txt", "types": ["cached"]}))]);
    let calls = tools(&t);
    assert_eq!((calls.len(), calls[0].1.as_str()), (1, "read"));
}

/// Gemini gives only the name of a call that it builds: the next action of that kind fills the card.
#[test]
fn a_tool_prep_with_no_id_opens_a_card() {
    let prep = |kind: &str| f("tool_prep", json!({"name": kind}));
    let start = |id: &str, goal: &str| f("action_start", json!({"id": id, "kind": "run_command", "goal": goal}));
    let (t, turn) = live(&[prep("run_command"), prep("run_command"), start("c1", "ls"), start("c2", "pwd")]);
    let calls = tools(&t);
    assert_eq!(calls.iter().map(|c| c.3["command"].as_str().unwrap()).collect::<Vec<_>>(), ["ls", "pwd"]);
    assert_eq!((turn.card_of(&calls[0].0), turn.card_of(&calls[1].0)), ("c1", "c2"));
    let (t, _) = live(&[prep("read_file"), start("c1", "ls")]);
    assert_eq!(tools(&t).len(), 2, "a card of another kind stays");
}

/// "Send now" cuts a step. The call that the model still wrote never runs, so its row goes.
#[test]
fn a_steer_takes_the_row_of_a_cut_call_away() {
    let prep = |id: &str| f("tool_prep", json!({"name": "run_parallel", "id": id}));
    let steer = f("steer", json!({"text": "wrong room", "input_id": "s1"}));
    let start = f("action_start", json!({"id": "c1", "kind": "run_command", "goal": "ls"}));
    let rows = |frames: &[Value]| {
        let shown: Vec<_> = tools(&live(frames).0).into_iter().filter(|c| c.3["gone"] != true).collect();
        shown.into_iter().map(|c| c.0).collect::<Vec<_>>()
    };
    assert_eq!(rows(&[start.clone(), prep("p1"), prep(""), steer.clone()]), ["c1", "steer-live-s1"]);
    // The same call again, in the next step, is a new row. So is one of a CLI that ran its tool.
    assert_eq!(rows(&[prep(""), steer.clone(), prep("")]).len(), 2);
    let ran = f("tool_prep", json!({"name": "run_command", "id": "x1", "status": "completed"}));
    assert_eq!(rows(&[ran, steer]), ["x1", "steer-live-s1"]);
}

/// A refused call has a result and no start. A later steer keeps its card.
#[test]
fn a_steer_keeps_the_card_of_a_refused_call() {
    let (t, _) = live(&[
        f("tool_prep", json!({"name": "run_parallel", "id": "p1"})),
        f("action_result", json!({"id": "p1", "kind": "run_parallel", "error": "no goals"})),
        f("steer", json!({"text": "go on", "input_id": "s1"})),
    ]);
    let calls = tools(&t);
    assert_eq!((calls[0].0.as_str(), &calls[0].2), ("p1", &ToolStatus::Error));
}

/// A model can use the call id of its plan call again: the backend names the new card `call_1~2`.
#[test]
fn a_plan_call_does_not_hide_the_result_of_a_later_call() {
    let (t, _) = live(&[
        f("action_start", json!({"id": "call_1", "call_id": "call_1", "kind": "todo"})),
        f("action_result", json!({"id": "call_1", "call_id": "call_1", "kind": "todo", "ok": true})),
        f("action_start", json!({"id": "call_1~2", "call_id": "call_1", "kind": "read_file", "goal": "a.txt"})),
        f("action_result", json!({"id": "call_1~2", "call_id": "call_1", "kind": "read_file", "ok": true})),
    ]);
    let calls = tools(&t);
    assert_eq!((calls.len(), &calls[0].2), (1, &ToolStatus::Completed));
}

/// `finalizePilotMessage`: the text before a tool, sent again as the final message, is one row.
#[test]
fn a_repeated_text_adds_no_row() {
    let say = |text: &str| f("message", json!({"role": "assistant", "text": text}));
    let act = f("action_start", json!({"id": "c1", "kind": "run_command", "goal": "ls"}));
    let (t, _) = live(&[f("message_delta", json!({"text": "I look."})), act.clone(), say("I look."), say("Done.")]);
    assert_eq!(texts(&t), ["I look.", "Done."]);
    let (t, _) = live(&[f("message_delta", json!({"text": "I look.", "stream_id": "m1"})), act, say("I look."), say("Done.")]);
    assert_eq!(texts(&t), ["I look.", "Done."]);
}

#[test]
fn notices_set_the_hint_or_add_a_row() {
    let (_, turn) = live(&[f("notice", json!({"kind": "wait", "message": "rate limited, retry in 20s"}))]);
    assert_eq!(turn.wait_hint(), Some("rate limited, retry in 20s"));
    // Progress clears it.
    let (_, turn) = live(&[f("notice", json!({"kind": "wait", "message": "slow"})), f("message_delta", json!({"text": "hi"}))]);
    assert_eq!(turn.wait_hint(), None);
    // Another kind, and an unverified land, set nothing.
    let (_, turn) = live(&[f("notice", json!({"kind": "info", "message": "x"})), f("notice", json!({"reason": "implement_unverified", "message": "y"}))]);
    assert_eq!(turn.wait_hint(), None);
    // A Stop notice is a row, once for each text.
    let stop = json!({"reason": "steer_dropped", "message": "Stop dropped your steer."});
    let (t, turn) = live(&[f("notice", stop.clone()), f("notice", stop)]);
    assert_eq!(texts(&t), vec!["Stop dropped your steer.".to_owned()]);
    assert_eq!(turn.wait_hint(), None);
    // An open answer keeps its text beside the notice.
    let late = f("notice", json!({"reason": "steer_dropped", "message": "Stop dropped your steer."}));
    let (t, _) = live(&[f("message_delta", json!({"text": "Hello"})), late]);
    assert_eq!(texts(&t), ["Hello", "Stop dropped your steer."]);
    // A Stop notice after the end is still a row.
    let (t, _) = live(&[f("assistant_done", json!({"stop_cause": "natural"})), f("notice", json!({"reason": "owned_command_orphan", "message": "A command still runs."}))]);
    assert_eq!(texts(&t), vec!["A command still runs.".to_owned()]);
    // The end clears a plain hint.
    let (_, turn) = live(&[f("notice", json!({"kind": "wait", "message": "slow"})), f("assistant_done", json!({"stop_cause": "natural"}))]);
    assert_eq!(turn.wait_hint(), None);
}
