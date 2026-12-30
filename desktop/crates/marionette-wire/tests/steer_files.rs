//! A steer names the key of its files (React `SteerNote` `MessageAttachments`), stored and live.

use marionette_wire::{STEER_TOOL, Turn, messages_page, steer_files_id, steer_live_files_id};
use opencode_kit::model::{Message, Part, Transcript};
use serde_json::{Value, json};

fn steer_inputs(page: &Value) -> Vec<Value> {
    let mut out = Vec::new();
    for m in page["data"].as_array().unwrap() {
        for p in m["content"].as_array().into_iter().flatten() {
            if p["name"] == STEER_TOOL {
                out.push(p["state"]["input"].clone());
            }
        }
    }
    out
}

#[test]
fn stored_steer_with_attachments_names_its_files_key() {
    let display = vec![
        json!({"type": "message", "role": "user", "text": "go", "ts": 1}),
        json!({"type": "message", "role": "assistant", "text": "ok", "ts": 2}),
        json!({"type": "message", "role": "user", "text": "look", "steer": true, "ts": 3,
               "attachments": [{"kind": "image", "ref": "/Users/dev/work/a.png", "name": "a.png"}]}),
        json!({"type": "message", "role": "user", "text": "plain", "steer": true, "ts": 4}),
        json!({"type": "message", "role": "user", "text": "empty", "steer": true, "ts": 5, "attachments": []}),
    ];
    let inputs = steer_inputs(&messages_page("s1", &display));
    assert_eq!(inputs.len(), 3);
    // The key uses the display index of the row, as `user_id` does for a prompt.
    assert_eq!(inputs[0]["files"], json!(steer_files_id("s1", 2)));
    assert!(inputs[1].get("files").is_none());
    assert!(inputs[2].get("files").is_none());
}

#[test]
fn live_steer_names_a_key_for_each_steer_and_session() {
    let mut turn = Turn::new("s1", marionette_wire::reply_id("s1", 1));
    let frame = json!({"kind": "steer", "data": {"text": "look", "input_id": "in3", "steer": true, "attachments": [{"kind": "image", "ref": "r", "name": "a.png"}]}});
    let ev = turn.frame(&frame, 10);
    let called = ev.iter().find(|(ty, _)| *ty == "session.tool.called").unwrap();
    assert_eq!(called.1["input"]["files"], json!(steer_live_files_id("s1", "in3")));
    assert!(turn.frame(&frame, 11).iter().all(|(ty, _)| *ty != "session.tool.called"), "one row for each input");
    assert_ne!(steer_live_files_id("s1", "a"), steer_live_files_id("s1", "b"));
    assert_ne!(steer_live_files_id("s1", "a"), steer_live_files_id("s2", "a"));
    assert_ne!(steer_files_id("s1", 3), marionette_wire::user_id("s1", 3));
}

/// The turn reads a steer between two steps: the answer to it is a block under the steer.
#[test]
fn the_answer_to_a_steer_is_under_it() {
    let mut t = Transcript::new("s".into(), Vec::new());
    let mut turn = Turn::new("s", marionette_wire::reply_id("s", 1));
    let (ty, body) = turn.prompt(&marionette_wire::user_id("s", 0), "go", 1);
    let mut events = vec![(ty, body)];
    for frame in [
        json!({"kind": "message_delta", "data": {"text": "One.", "delta": true, "stream_id": ""}}),
        json!({"kind": "steer", "data": {"text": "more", "input_id": "in1"}}),
        json!({"kind": "message_delta", "data": {"text": "Two.", "delta": true, "stream_id": ""}}),
    ] {
        events.extend(turn.frame(&frame, 5));
    }
    for (ty, body) in events {
        t.apply(ty, &body, 5);
    }
    let mut got = Vec::new();
    for m in &t.messages {
        if let Message::Assistant(a) = m {
            for p in &a.parts {
                match p {
                    Part::Text { text } => got.push(text.as_cow().into_owned()),
                    Part::Tool(tool) => got.push(tool.name.to_string()),
                    _ => {}
                }
            }
        }
    }
    assert_eq!(got, ["One.", STEER_TOOL, "Two."]);
}
