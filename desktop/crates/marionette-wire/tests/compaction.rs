//! The `compacting` and `compaction` SSE frames and the Compact now reply give the compaction
//! rows of React `appendCompaction` (`streamApply.ts`).

use marionette_wire::{Turn, compact_reply_row, compaction_end, compaction_start, reply_id, user_id};
use opencode_kit::model::{CompactionStatus, Message, Transcript};
use serde_json::{Value, json};

const SESSION: &str = "f3caa9860da7";

fn run(frames: &[Value]) -> Transcript {
    let mut t = Transcript::new(SESSION.into(), Vec::new());
    let mut turn = Turn::new(SESSION, reply_id(SESSION, 1));
    let (ty, body) = turn.prompt(&user_id(SESSION, 0), "go", 1);
    t.apply(ty, &body, 1);
    for (i, f) in frames.iter().enumerate() {
        for (ty, body) in turn.frame(f, 2 + i as i64) {
            assert!(Transcript::may_apply(ty), "{ty}");
            t.apply(ty, &body, 2 + i as i64);
        }
    }
    t
}

fn compactions(t: &Transcript) -> Vec<(CompactionStatus, Value)> {
    t.messages
        .iter()
        .filter_map(|m| match m {
            Message::Compaction(c) => {
                let text = match c.status {
                    CompactionStatus::Failed => c.error.as_ref().map(|e| e.1.clone()).unwrap_or_default(),
                    _ => c.summary.clone(),
                };
                Some((c.status, serde_json::from_str(&text).unwrap_or(Value::Null)))
            }
            _ => None,
        })
        .collect()
}

#[test]
fn compacting_then_compaction_is_one_row() {
    let t = run(&[
        json!({"kind": "compacting", "data": {"message": "Summarizing chat context"}}),
        json!({"kind": "compacting", "data": {"message": "Still summarizing"}}),
        json!({"kind": "compaction", "data": {"before_tokens": 162400, "after_tokens": 41200, "mode": "llm", "kept": ["a"], "dropped": ["b", "c"], "handles": ["h1"], "story": ["s1"]}}),
    ]);
    let rows = compactions(&t);
    assert_eq!(rows.len(), 1, "{rows:?}");
    assert_eq!(rows[0].0, CompactionStatus::Completed);
    assert_eq!(rows[0].1, json!({"before_tokens": 162400.0, "after_tokens": 41200.0, "mode": "llm", "kept": ["a"], "dropped": ["b", "c"], "handles": ["h1"], "story": ["s1"]}));
}

#[test]
fn compacting_alone_is_a_running_row_with_its_text() {
    let t = run(&[json!({"kind": "compacting", "data": {}})]);
    let rows = compactions(&t);
    assert_eq!(rows, vec![(CompactionStatus::Running, json!({"compacting": "Summarizing chat context"}))]);
}

#[test]
fn aborted_and_aging_rows() {
    let t = run(&[
        json!({"kind": "compaction", "data": {"before_tokens": 9000, "after_tokens": 9000, "aborted": true, "reason": "insufficient_reduction"}}),
        json!({"kind": "compaction", "data": {"before_tokens": 9000, "after_tokens": 8000, "mode": "tool_result_aging", "aged_results": 3.7}}),
        json!({"kind": "compaction", "data": {"before_tokens": 9000, "after_tokens": 8000, "mode": "catalog", "aged_results": 2}}),
    ]);
    let rows = compactions(&t);
    assert_eq!(rows.len(), 3, "{rows:?}");
    assert_eq!(rows[0].0, CompactionStatus::Failed);
    assert_eq!(rows[0].1["message"], "Context compaction aborted (insufficient_reduction)");
    assert_eq!(rows[1].1["aged_results"], 3);
    // React keeps only the three known modes, and aged results only with the aging mode.
    assert_eq!(rows[2].1, json!({"before_tokens": 9000.0, "after_tokens": 8000.0}));
}

#[test]
fn two_same_failures_make_two_rows() {
    let mut t = Transcript::new(SESSION.into(), Vec::new());
    let row = compact_reply_row(&Err("/api/session/compact: HTTP 409: Compaction summary was rejected; history left unchanged".into()), Some("summary_rejected"));
    assert_eq!(row["message"], "Compaction summary rejected: history unchanged");
    assert_eq!(row["reason"], "summary_rejected");
    for (n, id) in ["c1", "c2"].iter().enumerate() {
        for (ty, body) in compaction_start(SESSION, id, &json!({"manual": true})) {
            t.apply(ty, &body, n as i64);
        }
        for (ty, body) in compaction_end(SESSION, id, &row, true) {
            t.apply(ty, &body, n as i64);
        }
    }
    let rows = compactions(&t);
    assert_eq!(rows.len(), 2);
    assert!(rows.iter().all(|r| r.0 == CompactionStatus::Failed && r.1["aborted"] == true));
}

#[test]
fn compact_reply_rows() {
    let ok = compact_reply_row(&Ok(json!({"ok": true, "before_tokens": 162400, "after_tokens": 41200, "mode": "catalog", "kept": [], "dropped": [], "handles": []})), None);
    assert_eq!(ok, json!({"before_tokens": 162400.0, "after_tokens": 41200.0}));
    let other = compact_reply_row(&Err("/api/session/compact: HTTP 500: boom".into()), None);
    assert_eq!(other, json!({"before_tokens": 0.0, "after_tokens": 0.0, "aborted": true, "message": "Compaction failed. Please try again."}));
    // The general text of the backend names "rejected" for each other reason.
    let general = Err("/api/session/compact: HTTP 409: no compaction occurred (history too small or summary rejected)".into());
    let archive = compact_reply_row(&general, Some("archive_failed"));
    assert_eq!((&archive["reason"], &archive["message"]), (&json!("archive_failed"), &json!("Compaction could not archive the old history: history unchanged")));
}
