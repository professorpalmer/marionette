//! The live path and the cold path must give the same timeline.
//!
//! Fixtures are real captures from a Marionette backend (`/api/chat` SSE and
//! `/api/sessions/transcript`) for one turn with reasoning, one tool call and an answer.

use marionette_wire::{Turn, messages_page, sse_frames};
use opencode_kit::model::{Message, Part, ToolStatus, Transcript, parse_messages};
use serde_json::Value;

const SESSION: &str = "f3caa9860da7";

fn shape(t: &Transcript) -> Vec<String> {
    t.messages
        .iter()
        .map(|m| match m {
            Message::User { text, .. } => format!("user:{text}"),
            Message::Assistant(a) => {
                let parts: Vec<String> = a
                    .parts
                    .iter()
                    .map(|p| match p {
                        Part::Text { text } => format!("text:{}", text.len()),
                        Part::Reasoning { text, .. } => format!("reasoning:{}", text.as_cow().trim().len()),
                        Part::Tool(t) => format!("tool:{}:{:?}", &*t.name, t.status),
                    })
                    .collect();
                format!("assistant[{}]", parts.join(","))
            }
            other => format!("{other:?}").chars().take(20).collect(),
        })
        .collect()
}

fn cold() -> Transcript {
    let raw: Value = serde_json::from_str(include_str!("fixtures/transcript_tool_turn.json")).unwrap();
    let page = messages_page(SESSION, raw["display"].as_array().unwrap());
    Transcript::new(SESSION.into(), parse_messages(&page))
}

fn live() -> Transcript {
    let mut t = Transcript::new(SESSION.into(), Vec::new());
    let mut turn = Turn::new(SESSION, marionette_wire::reply_id(SESSION, 1));
    let (ty, body) = turn.prompt(&marionette_wire::user_id(SESSION, 0), "What is in this repo?", 1);
    assert!(t.apply(ty, &body, 1));
    for (i, frame) in sse_frames(include_str!("fixtures/chat_tool_turn.sse")).iter().enumerate() {
        for (ty, body) in turn.frame(frame, 2 + i as i64) {
            assert!(Transcript::may_apply(ty), "{ty} is not an OpenCode transcript event");
            t.apply(ty, &body, 2 + i as i64);
        }
    }
    assert!(turn.ended());
    t
}

#[test]
fn cold_transcript_has_reasoning_tool_and_answer() {
    let t = cold();
    let shape = shape(&t);
    assert_eq!(shape[0], "user:What is in this repo?");
    assert_eq!(shape.len(), 2, "{shape:?}");
    assert!(shape[1].contains("reasoning:"), "{shape:?}");
    assert!(shape[1].contains("tool:list:Completed"), "{shape:?}");
    assert!(shape[1].contains("text:"), "{shape:?}");
}

#[test]
fn live_stream_matches_cold_transcript() {
    let (live, cold) = (live(), cold());
    assert_eq!(shape(&live), shape(&cold));
    let Some(Message::Assistant(a)) = live.messages.last() else { panic!("no reply") };
    assert!(a.completed.get().is_some(), "reply must be settled after assistant_done");
    let tool = |t: &Transcript| {
        let Some(Message::Assistant(a)) = t.messages.last() else { panic!("no reply") };
        a.parts.iter().find_map(|p| match p { Part::Tool(t) => Some((t.status.clone(), t.title())), _ => None }).unwrap()
    };
    assert_eq!(tool(&live).0, ToolStatus::Completed);
    assert_eq!(tool(&live), tool(&cold));
    assert!(!live.busy(), "turn must not read as busy after it ends");
}

#[test]
fn stream_cut_before_done_settles_as_interrupted() {
    let mut t = Transcript::new(SESSION.into(), Vec::new());
    let mut turn = Turn::new(SESSION, "msg_cut");
    let frames = sse_frames(include_str!("fixtures/chat_tool_turn.sse"));
    for frame in frames.iter().take(8) {
        for (ty, body) in turn.frame(frame, 5) {
            t.apply(ty, &body, 5);
        }
    }
    assert!(t.busy());
    for (ty, body) in turn.abort(6, false) {
        t.apply(ty, &body, 6);
    }
    assert!(!t.busy());
    // `settleFromTransportEof`: the chip names the provider EOF, and the host can keep it.
    assert_eq!(turn.terminal().map(|r| r["text"].clone()), Some(serde_json::json!("Provider stream ended before a clean finish.")));
}

/// `hasPartialAssistantAnswer`: a blank text is no partial answer.
#[test]
fn a_cut_stream_is_incomplete_only_with_a_text() {
    let delta = |text: &str, id: &str| serde_json::json!({"kind": "message_delta", "data": {"text": text, "stream_id": id}});
    let tool = serde_json::json!({"kind": "action_start", "data": {"id": "c", "kind": "read_file", "goal": "x"}});
    for id in ["", "s1"] {
        for (frames, state) in [
            (vec![], "aborted"),
            (vec![delta(" \n\u{a0}", id)], "aborted"),
            (vec![delta(" ", id), tool.clone()], "aborted"),
            (vec![delta(" ", id), delta("hi", id)], "settled_incomplete"),
            (vec![delta("hi", id), tool.clone(), delta(" ", id)], "settled_incomplete"),
        ] {
            let mut turn = Turn::new(SESSION, "msg_b");
            for f in &frames {
                turn.frame(f, 5);
            }
            turn.abort(6, false);
            assert_eq!(turn.terminal().unwrap()["state"], state, "{frames:?}");
        }
    }
}

/// The live turn end chip follows React `settleFromAssistantDone`, `settleFromStreamError` and
/// `settleFromUserStop`. A clean or unnamed finish paints none.
#[test]
fn live_turn_end_chip_follows_react_settle() {
    let text = |frames: &[serde_json::Value], stop: Option<bool>| {
        let mut turn = Turn::new(SESSION, "msg_t");
        for f in frames {
            turn.frame(f, 5);
        }
        if let Some(stopped) = stop {
            turn.abort(6, stopped);
        }
        turn.terminal().and_then(|r| r["text"].as_str()).map(str::to_owned)
    };
    let done = |d: serde_json::Value| serde_json::json!({"kind": "assistant_done", "data": d});
    assert_eq!(text(&[done(serde_json::json!({"stop_cause": "natural"}))], None), None);
    assert_eq!(text(&[done(serde_json::json!({"stop_cause": "step_cap"}))], None).as_deref(), Some("Reached the investigation step limit."));
    assert_eq!(text(&[done(serde_json::json!({"stop_cause": "natural", "incomplete_reason": "max_output_tokens"}))], None).as_deref(), Some("Stopped: output length limit."));
    assert_eq!(text(&[done(serde_json::json!({"stop_cause": "mystery"}))], None), None);
    let err = serde_json::json!({"kind": "error", "data": {"error": "rate limited"}});
    assert_eq!(text(&[err], None).as_deref(), Some("[error] rate limited"));
    // The reason stays when the general end of the turn follows it.
    let refused = serde_json::json!({"kind": "error", "data": {"error": "the provider returned HTTP 400: refused", "terminal_cause": "transport_error"}});
    let end = done(serde_json::json!({"stop_cause": "transport_error"}));
    assert_eq!(text(&[refused, end], None).as_deref(), Some("[error] the provider returned HTTP 400: refused"));
    let quiet = serde_json::json!({"kind": "error", "data": {"error": "retrying", "terminal": false}});
    assert_eq!(text(&[quiet], None), None);
    assert_eq!(text(&[], Some(true)).as_deref(), Some("Stopped."));
    let halt = serde_json::json!({"kind": "auto_halt", "data": {"reason": "token ceiling"}});
    assert_eq!(text(&[halt], None).as_deref(), Some("Full-auto halted: token ceiling"));
}

/// A provider error of one Autopilot round shows its reason, and the turn goes on to `auto_halt`.
#[test]
fn an_error_of_one_round_shows_and_keeps_the_turn_open() {
    let mut turn = Turn::new(SESSION, "msg_t");
    let err = serde_json::json!({"kind": "error", "data": {"error": "refused", "terminal": false}});
    let shown = turn.frame(&err, 5);
    assert!(shown.iter().any(|(_, b)| b["input"]["text"] == "[error] refused"), "{shown:?}");
    assert!(!turn.ended() && turn.terminal().is_none());
    turn.frame(&serde_json::json!({"kind": "auto_halt", "data": {"reason": "objective met"}}), 6);
    assert!(turn.ended());
}

/// A kept chip row (`"_local": true`) takes no index: the ids of later rows do not move.
#[test]
fn a_kept_chip_does_not_move_later_ids() {
    let rows = serde_json::json!([
        {"type": "message", "role": "user", "text": "q1", "ts": 1_000},
        {"type": "message", "role": "assistant", "text": "a1", "ts": 2_000},
        {"type": "message", "role": "user", "text": "q2", "ts": 3_000},
    ]);
    let rows = rows.as_array().unwrap();
    let mut with = rows.clone();
    with.insert(2, serde_json::json!({"type": "turn_terminal", "id": "live-x", "cause": "cancelled", "state": "interrupted", "text": "Stopped.", "_local": true}));
    let ids = |d: &[serde_json::Value]| parse_messages(&messages_page(SESSION, d)).iter().map(|m| m.id().to_owned()).collect::<Vec<_>>();
    assert_eq!(ids(rows), ids(&with));
}

/// A loaded reply ends where React's "Worked for" ends the turn (`turnSpanMs`): at the final
/// answer, or at its last tool when that is later. Not at the next prompt.
#[test]
fn a_loaded_reply_ends_where_react_ends_the_turn() {
    let display = serde_json::json!([
        {"type": "message", "role": "user", "text": "q1", "ts": 1_000},
        {"type": "thinking", "text": "t", "duration_ms": 2_000, "ts": 2_000},
        {"type": "card", "kind": "run_command", "goal": "ls", "call_id": "c1", "ts": 5_000, "result": {"ok": true, "duration_ms": 30_000}},
        {"type": "message", "role": "assistant", "text": "a1", "ts": 364_000},
        {"type": "message", "role": "user", "text": "q2", "ts": 900_000},
        {"type": "message", "role": "assistant", "text": "first I look", "ts": 900_500},
        {"type": "card", "kind": "run_command", "goal": "ls", "call_id": "c2", "ts": 901_000, "result": {"ok": true, "duration_ms": 9_000}},
        {"type": "message", "role": "assistant", "text": "a2", "ts": 950_000},
        {"type": "message", "role": "user", "text": "q3", "ts": 990_000},
        {"type": "message", "role": "assistant", "text": "a3", "ts": 991_000}
    ]);
    let page = messages_page("s", display.as_array().unwrap());
    let data = page["data"].as_array().unwrap();
    assert_eq!(data[1]["time"], serde_json::json!({"created": 2_000, "completed": 364_000}));
    assert_eq!(data[3]["time"], serde_json::json!({"created": 900_500, "completed": 950_000}));
    // No tool: the last row.
    assert_eq!(data[5]["time"], serde_json::json!({"created": 991_000, "completed": 991_000}));
    // A thought keeps its time, so its row reads "Thought 2s".
    let thought = data[1]["content"].as_array().unwrap().iter().find(|p| p["type"] == "reasoning").unwrap();
    assert_eq!(thought["time"], serde_json::json!({"created": 2_000, "completed": 4_000}));
}

/// React shows the larger of the turn span and the summed work (`activityWorkDurationMs`): tools
/// that ran at the same time can sum to more than the span.
#[test]
fn a_loaded_reply_ends_no_earlier_than_its_summed_work() {
    let display = serde_json::json!([
        {"type": "message", "role": "user", "text": "q", "ts": 1_000},
        {"type": "thinking", "text": "t", "duration_ms": 500, "ts": 1_100},
        {"type": "card", "kind": "run_command", "goal": "a", "call_id": "c1", "ts": 1_200, "result": {"ok": true, "duration_ms": 400}},
        {"type": "card", "kind": "run_command", "goal": "b", "call_id": "c2", "ts": 1_200, "result": {"ok": true, "duration_ms": 400},
         "actions": [{"duration_ms": 3_000}, {"duration_ms": 700}]},
        {"type": "card", "kind": "todo", "goal": "plan", "call_id": "p1", "ts": 1_300, "result": {"ok": true, "duration_ms": 90_000}}
    ]);
    let page = messages_page("s", display.as_array().unwrap());
    // 1_000 + 500 + 400 + 400 + 3_000 + 700; the plan call adds nothing.
    assert_eq!(page["data"][1]["time"]["completed"], 6_000);
}

/// Plan calls (`todo`) are not transcript rows (React `groupAgentActivity`), so they add no tool
/// part and do not move the end of the turn, saved or live.
#[test]
fn plan_calls_are_not_rows() {
    let display = serde_json::json!([
        {"type": "message", "role": "user", "text": "q", "ts": 1_000},
        {"type": "card", "kind": "run_command", "goal": "ls", "call_id": "c1", "ts": 2_000, "result": {"ok": true, "duration_ms": 1_000}},
        {"type": "card", "kind": "todo", "goal": "plan", "call_id": "p1", "ts": 50_000, "result": {"ok": true, "duration_ms": 1}},
        {"type": "message", "role": "assistant", "text": "a", "ts": 4_000}
    ]);
    let page = messages_page("s", display.as_array().unwrap());
    let reply = &page["data"][1];
    assert_eq!(reply["time"]["completed"], 4_000);
    assert_eq!(reply["content"].as_array().unwrap().iter().filter(|p| p["type"] == "tool").count(), 1);
    let mut turn = Turn::new("s", "r");
    let start = serde_json::json!({"kind": "action_start", "data": {"kind": "todo", "call_id": "p1", "goal": "plan"}});
    let done = serde_json::json!({"kind": "action_result", "data": {"call_id": "p1", "ok": true}});
    assert!(turn.frame(&start, 1).is_empty());
    assert!(turn.frame(&done, 2).is_empty());
}

/// A steer (`steer: true`) stays inside the turn as a steer part, so the turn keeps one reply.
#[test]
fn a_steer_stays_in_its_turn() {
    let display = serde_json::json!([
        {"type": "message", "role": "user", "text": "q", "ts": 1_000},
        {"type": "card", "kind": "run_command", "goal": "ls", "call_id": "c1", "ts": 2_000, "result": {"ok": true, "duration_ms": 1_000}},
        {"type": "message", "role": "user", "text": "also check y", "steer": true, "ts": 3_000},
        {"type": "card", "kind": "run_command", "goal": "ls y", "call_id": "c2", "ts": 4_000, "result": {"ok": true, "duration_ms": 1_000}},
        {"type": "message", "role": "assistant", "text": "done", "ts": 6_000}
    ]);
    let page = messages_page("s", display.as_array().unwrap());
    let data = page["data"].as_array().unwrap();
    assert_eq!(data.len(), 2);
    let parts = data[1]["content"].as_array().unwrap();
    let names: Vec<&str> = parts.iter().map(|p| p["name"].as_str().unwrap_or(p["type"].as_str().unwrap())).collect();
    assert_eq!(names, ["bash", marionette_wire::STEER_TOOL, "bash", "text"]);
    assert_eq!(parts[1]["state"]["input"]["text"], "also check y");
    assert_eq!(data[1]["time"]["completed"], 6_000);
}

/// React `insertModelSwitches`: a switch row only between prompts of two models, and none for a
/// prompt with no model or a steer.
#[test]
fn a_prompt_on_another_model_gets_a_switch_row_before_it() {
    use opencode_kit::model::NoticeKind;
    let user = |text: &str, model: Option<&str>| {
        let mut r = serde_json::json!({"type": "message", "role": "user", "text": text, "ts": 1});
        if let Some(m) = model {
            r["model"] = m.into();
        }
        r
    };
    let display = vec![
        user("a", Some("anthropic:claude-opus-5-5")),
        user("b", None),
        user("c", Some("anthropic:claude-opus-5-5")),
        user("d", Some("opencode-go:deepseek-v4.1-flash")),
    ];
    let msgs = parse_messages(&messages_page("s1", &display));
    let switches: Vec<(String, String, String)> = msgs
        .iter()
        .filter_map(|m| match m {
            Message::Notice(n) => match &n.kind {
                NoticeKind::Model { model, previous } => Some((n.id.clone(), previous.as_ref().unwrap().key(), model.key())),
                _ => None,
            },
            _ => None,
        })
        .collect();
    assert_eq!(switches, vec![(
        marionette_wire::model_switch_id("s1", 3),
        "anthropic:claude-opus-5-5".to_owned(),
        "opencode-go:deepseek-v4.1-flash".to_owned(),
    )]);
    let at = msgs.iter().position(|m| matches!(m, Message::Notice(_))).unwrap();
    assert!(matches!(&msgs[at + 1], Message::User { text, .. } if text == "d"), "{:?}", msgs.iter().map(|m| m.id().to_owned()).collect::<Vec<_>>());
}

/// React `groupAgentActivity`: a command approval card is a row of its own in its turn, in stream
/// order. A stored row has no `ts`, and the live frame adds one card for each command hash.
#[test]
fn an_approval_card_stays_in_its_turn() {
    let display = serde_json::json!([
        {"type": "message", "role": "user", "text": "q", "ts": 1_000},
        {"type": "card", "kind": "run_command", "goal": "ls", "call_id": "c1", "ts": 2_000, "result": {"ok": true, "duration_ms": 1_000}},
        {"type": "command_approval", "command": "rm -rf build", "command_hash": "ab", "approval_id": "ap1", "status": "pending"},
        {"type": "message", "role": "assistant", "text": "blocked", "ts": 6_000}
    ]);
    let page = messages_page("s", display.as_array().unwrap());
    let data = page["data"].as_array().unwrap();
    assert_eq!(data.len(), 2);
    let parts = data[1]["content"].as_array().unwrap();
    let names: Vec<&str> = parts.iter().map(|p| p["name"].as_str().unwrap_or(p["type"].as_str().unwrap())).collect();
    assert_eq!(names, ["bash", marionette_wire::APPROVAL_TOOL, "text"]);
    assert_eq!(parts[1]["id"], "approval-ab");
    assert_eq!(parts[1]["state"]["input"]["command"], "rm -rf build");

    // A second question for the same command in one turn is a second card with its own id.
    let mut twice = display.as_array().unwrap().clone();
    twice[2]["status"] = "approved".into();
    let mut second = display[2].clone();
    second["approval_id"] = "ap2".into();
    twice.insert(3, second);
    let page = messages_page("s", &twice);
    let ids: Vec<&Value> = page["data"][1]["content"].as_array().unwrap().iter().filter(|p| p["name"] == marionette_wire::APPROVAL_TOOL).map(|p| &p["id"]).collect();
    assert_eq!(ids, ["approval-ab", "approval-ap2"]);

    let mut turn = Turn::new("s", "r");
    let frame = serde_json::json!({"kind": "command_approval_pending", "data": {"command": "rm -rf build", "command_hash": "ab"}});
    let first = turn.frame(&frame, 1);
    assert!(first.iter().any(|(ty, body)| *ty == "session.tool.called" && body["name"] == marionette_wire::APPROVAL_TOOL));
    assert!(turn.frame(&frame, 2).is_empty(), "a repeat adds no second card");
    let mut next = frame.clone();
    next["data"]["approval_id"] = "ap2".into();
    let again = turn.frame(&next, 3);
    assert!(again.iter().any(|(ty, body)| *ty == "session.tool.called" && body["id"] == "approval-ab" && body["input"]["approval_id"] == "ap2"));
}

/// React `SessionNoteRow`: a nested session report is a row of its own in stream order, and the
/// live frame adds one row for each child and time. A report with no child shows nothing.
#[test]
fn a_session_note_stays_in_its_turn() {
    let display = serde_json::json!([
        {"type": "message", "role": "user", "text": "q", "ts": 1_000},
        {"type": "session_note", "child_id": "c1", "name": "Fix tests", "status": "done", "report": "All green", "ts": 2_000},
        {"type": "session_note", "child_id": "", "ts": 2_500},
        {"type": "message", "role": "assistant", "text": "ok", "ts": 3_000}
    ]);
    let page = messages_page("s", display.as_array().unwrap());
    let parts = page["data"][1]["content"].as_array().unwrap();
    let names: Vec<&str> = parts.iter().map(|p| p["name"].as_str().unwrap_or(p["type"].as_str().unwrap())).collect();
    assert_eq!(names, [marionette_wire::NOTE_TOOL, "text"]);
    assert_eq!(parts[0]["id"], "note-c1-2000");

    let mut turn = Turn::new("s", "r");
    let frame = serde_json::json!({"kind": "session_note", "data": {"child_id": "c1", "name": "Fix tests", "ts": 2_000}});
    assert!(turn.frame(&frame, 1).iter().any(|(ty, body)| *ty == "session.tool.called" && body["name"] == marionette_wire::NOTE_TOOL));
    assert!(turn.frame(&frame, 2).is_empty(), "the same report adds no second row");
}

/// React `transcriptItems.ts` and `groupAgentActivity`: stored receipt rows keep their place in
/// the turn. A finished swarm pill whose jobs all have a result card is that card, and an
/// unnamed dirty finish shows nothing.
#[test]
fn receipt_rows_keep_their_place() {
    let display = serde_json::json!([
        {"type": "message", "role": "user", "text": "q", "ts": 1_000},
        {"type": "swarm_pending", "job_ids": ["j1"], "objective": "audit", "status": "done", "ts": 1_500},
        {"type": "swarm_pending", "job_ids": ["j2"], "objective": "audit", "status": "running", "ts": 1_600},
        {"type": "swarm_result", "job_id": "j1", "applied": true, "files": ["a.rs"], "ts": 2_000},
        {"type": "checkpoint", "id": "k1", "label": "before edit", "trigger": "edit", "ts": 2_100},
        {"type": "turn_terminal", "cause": "", "state": "settled_incomplete", "text": "Turn ended without a clean finish.", "ts": 2_200},
        {"type": "turn_terminal", "cause": "max_steps", "state": "settled_incomplete", "text": "Step limit reached.", "ts": 2_300},
        {"type": "message", "role": "assistant", "text": "ok", "ts": 3_000}
    ]);
    let page = messages_page("s", display.as_array().unwrap());
    let parts = page["data"][1]["content"].as_array().unwrap();
    let ids: Vec<&str> = parts.iter().map(|p| p["id"].as_str().unwrap_or("text")).collect();
    assert_eq!(ids, ["swp-j2", "swr-j1", "ckpt-k1", "term-max_steps-settled_incomplete-19", "text"]);
    assert!(parts[..4].iter().all(|p| p["name"] == marionette_wire::RECEIPT_TOOL));
    assert_eq!(parts[0]["state"]["input"]["receipt"], "swarm_pending");
    assert_eq!(parts[1]["state"]["input"]["files"][0], "a.rs");
}

/// `streamEventHandler.ts`: each receipt frame adds a row. A new status of the same swarm
/// changes its pill, an auth failure shows once, and an empty vault citation shows nothing.
#[test]
fn receipt_frames_add_rows() {
    let mut turn = Turn::new("s", "r");
    let called = |evs: &[(&str, serde_json::Value)]| -> Vec<String> {
        evs.iter().filter(|(ty, _)| *ty == "session.tool.called").map(|(_, b)| b["id"].as_str().unwrap().to_owned()).collect()
    };
    let f = |kind: &str, data: serde_json::Value| serde_json::json!({"kind": kind, "data": data});
    assert_eq!(called(&turn.frame(&f("swarm_pending", serde_json::json!({"job_ids": ["j1"], "status": "running"})), 1)), ["swp-j1"]);
    let again = turn.frame(&f("swarm_pending", serde_json::json!({"job_ids": ["j1"], "status": "done"})), 2);
    assert_eq!(called(&again), ["swp-j1"]);
    assert_eq!(again.iter().find(|(ty, _)| *ty == "session.tool.called").unwrap().1["input"]["status"], "done");
    assert_eq!(called(&turn.frame(&f("swarm_auth_failure", serde_json::json!({"message": "401", "id": "a"})), 3)), ["auth-a"]);
    assert!(turn.frame(&f("swarm_auth_failure", serde_json::json!({"message": "401", "id": "a"})), 4).is_empty());
    assert!(turn.frame(&f("vault_cite", serde_json::json!({"snippets": []})), 5).is_empty());
    assert_eq!(called(&turn.frame(&f("quality_gate", serde_json::json!({"outcome": "passed", "passed": true})), 6)), ["rc-quality_gate-3"]);
    let card = turn.frame(&f("action_result", serde_json::json!({"id": "c9", "ok": false, "error": "x", "auth_failure": "bad key"})), 7);
    assert!(card.iter().any(|(ty, b)| *ty == "session.tool.failed" && b["id"] == "c9"));
    assert_eq!(called(&card), ["auth-c9"]);
}

/// A done swarm pill whose jobs all have a result is marked `covered` during the turn (React
/// `groupAgentActivity` drops it). A running pill stays.
#[test]
fn a_result_covers_its_done_pill() {
    let mut turn = Turn::new(SESSION, "msg_c");
    let f = |kind: &str, data: Value| serde_json::json!({"kind": kind, "data": data});
    let mut events = Vec::new();
    events.extend(turn.frame(&f("swarm_pending", serde_json::json!({"job_ids": ["j1"], "objective": "o", "status": "running"})), 5));
    events.extend(turn.frame(&f("swarm_pending", serde_json::json!({"job_ids": ["j2"], "objective": "o", "status": "running"})), 5));
    events.extend(turn.frame(&f("swarm_pending", serde_json::json!({"job_ids": ["j1"], "objective": "o", "status": "done"})), 6));
    events.extend(turn.frame(&f("swarm_result", serde_json::json!({"job_id": "j1", "applied": true})), 7));
    events.extend(turn.frame(&f("swarm_result", serde_json::json!({"job_id": "j2", "objective": "o", "result": {"analysis_ok": true, "summary": "ok"}})), 8));
    let last = |id: &str| events.iter().rev().find(|(ty, b)| *ty == "session.tool.called" && b["id"] == id).map(|(_, b)| b["input"].clone()).unwrap();
    assert_eq!(last("swp-j1")["covered"], true);
    assert_eq!(last("swp-j2")["covered"], Value::Null, "a running pill is not covered");
    let nested = last("swr-j2");
    assert_eq!((&nested["analysis_ok"], &nested["job_id"], &nested["objective"]), (&true.into(), &"j2".into(), &"o".into()));
}

/// A model can give a call id again in a later turn. Each card keeps its own part: the backend
/// names it `id~2`, and the card in preparation takes the same name.
#[test]
fn a_call_id_that_comes_again_gets_its_own_part() {
    use serde_json::json;
    let rows = [
        json!({"type": "message", "role": "user", "text": "one"}),
        json!({"type": "card", "kind": "run_command", "id": "call_1", "call_id": "call_1", "result": {"ok": true, "output": "a"}}),
        json!({"type": "message", "role": "user", "text": "two"}),
        json!({"type": "card", "kind": "run_command", "id": "call_1~2", "call_id": "call_1", "result": {"ok": true, "output": "b"}}),
    ];
    let ids: Vec<String> = marionette_wire::card_ids(&rows).collect();
    assert_eq!(ids, ["call_1", "call_1~2"]);

    let mut turn = Turn::new("s", "r").with_cards(ids);
    let mut called = Vec::new();
    for f in [
        json!({"kind": "tool_prep", "data": {"name": "run_command", "id": "call_1"}}),
        json!({"kind": "tool_prep", "data": {"name": "run_command", "id": "call_1", "goal": "ls"}}),
        json!({"kind": "action_start", "data": {"kind": "run_command", "id": "call_1~3", "call_id": "call_1", "goal": "ls"}}),
        json!({"kind": "action_result", "data": {"kind": "run_command", "id": "call_1~3", "call_id": "call_1", "ok": true}}),
        json!({"kind": "action_start", "data": {"kind": "run_command", "id": "call_1~4", "call_id": "call_1", "goal": "pwd"}}),
        json!({"kind": "action_result", "data": {"kind": "run_command", "id": "call_1~4", "call_id": "call_1", "ok": true}}),
    ] {
        called.extend(turn.frame(&f, 1).into_iter().filter(|(ty, _)| ty.starts_with("session.tool")).map(|(_, b)| b["id"].as_str().unwrap_or("").to_owned()));
    }
    assert_eq!(called, ["call_1~3", "call_1~3", "call_1~3", "call_1~3", "call_1~4", "call_1~4"]);
}

/// Two local replies in a row (`/help`) are two messages: each keeps its own id.
#[test]
fn a_local_reply_keeps_its_id() {
    let row = |role: &str, id: &str| serde_json::json!({"type": "message", "role": role, "text": id, "ts": 5, "id": id, "_local": true});
    let rows = [row("user", "say_1"), row("assistant", "say_2"), row("user", "say_3"), row("assistant", "say_4")];
    let page = messages_page(SESSION, &rows);
    let ids: Vec<&str> = page["data"].as_array().unwrap().iter().filter_map(|m| m["id"].as_str()).collect();
    assert_eq!(ids, ["say_1", "say_2", "say_3", "say_4"]);
}

/// A stored end frame draws the note of the live turn (`settleFromStoredEnd`).
#[test]
fn a_stored_end_frame_draws_the_note_of_the_live_turn() {
    use serde_json::json;
    let note = |end: &str, data: serde_json::Value| {
        let rows = [
            json!({"type": "message", "role": "user", "text": "go", "ts": 1}),
            json!({"type": "message", "role": "assistant", "text": "half", "ts": 2}),
            json!({"type": "turn_terminal", "id": "end-2", "end": end, "data": data.clone(), "ts": 3}),
        ];
        let page = marionette_wire::messages_page(SESSION, &rows).to_string();
        let mut turn = Turn::new(SESSION, "msg_t");
        turn.frame(&json!({"kind": end, "data": data}), 5);
        let live = turn.terminal().and_then(|r| r["text"].as_str()).map(str::to_owned);
        assert_eq!(page.contains("turn_terminal"), live.is_some(), "{end}");
        if let Some(text) = &live {
            assert!(page.contains(&json!(text).to_string()), "{page}");
        }
        live
    };
    assert_eq!(note("assistant_done", json!({"stop_cause": "cancelled"})).as_deref(), Some("Stopped."));
    assert_eq!(note("interrupted", json!({})).as_deref(), Some("Interrupted."));
    assert_eq!(note("error", json!({"error": "no key"})).as_deref(), Some("[error] no key"));
    assert_eq!(note("error", json!({"error": "x", "terminal_cause": "length"})).as_deref(), Some("Stopped: output length limit."));
    assert_eq!(note("auto_halt", json!({"reason": "token ceiling"})).as_deref(), Some("Full-auto halted: token ceiling"));
    assert_eq!(note("auto_halt", json!({})).as_deref(), Some("Reply incomplete."));
    assert_eq!(note("auto_halt", json!({"reason": "cancelled"})).as_deref(), Some("Stopped."));
    assert_eq!(note("auto_halt", json!({"reason": "objective met"})), None);
    assert_eq!(note("assistant_done", json!({"stop_cause": "natural"})), None);
}
