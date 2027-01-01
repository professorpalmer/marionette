//! Translation from the Marionette backend wire to the OpenCode (Rune) transcript model.
//!
//! The Python backend stays the source of truth. This crate has no I/O and no UI: it reads
//! `/api/sessions/transcript` display rows and `/api/chat` SSE frames, and it gives
//! OpenCode message JSON (for `opencode_kit::model::parse_messages`) and OpenCode events
//! (for `Transcript::apply`). The `session-view` timeline then draws Marionette sessions.

use serde_json::{Value, json};

pub mod quoted;
mod tools;
pub mod wait;

pub use tools::{CARD_KEY, CWD_KEY, DIFF_KEY, SUPPRESSED, edit_diff, tool_input, tool_metadata, tool_name, tool_output};

/// The tool name of a secret request card (React `secret_request`). Its input is the stored row
/// or the frame, normalized by [`secret_input`]. `session_view_next::secret_card` reads it.
pub const SECRET_TOOL: &str = "mn_secret";

/// The tool name of the live text of the workers of an inline swarm (`worker_delta`). One part
/// holds all of them: its input is `{"workers": [text, ...]}` in arrival order, or
/// `{"gone": true}` once the action ends. `session_view_next::mn::worker` reads it.
pub const WORKER_TOOL: &str = "mn_worker";

/// The most characters of text that one worker keeps: its newest. Many workers share
/// `WORKERS_TEXT_CAP`, because each new piece of text sends the whole part again.
pub const WORKER_TEXT_CAP: usize = 4000;
const WORKERS_TEXT_CAP: usize = 24_000;
const WORKER_TEXT_MIN: usize = 200;

/// The secret request of `row` (a stored row or a `secret_request` frame) as React
/// `appendSecretRequest` keeps it, or `None` with no connector or field. The status of a stored
/// row is one of the React states, else `pending`.
pub fn secret_input(row: &Value) -> Option<Value> {
    let connector = row["connector"].as_str().unwrap_or("").trim().to_lowercase();
    let field = row["field"].as_str().unwrap_or("").trim().to_owned();
    if connector.is_empty() || field.is_empty() {
        return None;
    }
    let status = match row["status"].as_str() {
        Some(s @ ("saved" | "declined" | "saving" | "error")) => s,
        _ => "pending",
    };
    let text = |k: &str| row[k].as_str().filter(|s| !s.is_empty()).map(str::to_owned);
    Some(json!({
        "id": text("id").unwrap_or_else(|| format!("{connector}::{field}")),
        "label": text("label").unwrap_or_else(|| field.clone()),
        "description": text("description").unwrap_or_default(),
        "session_id": text("session_id").unwrap_or_default(),
        "status": status,
        "connector": connector,
        "field": field,
    }))
}

/// The part id of one secret request: `at` names the request (the row index of a stored row,
/// the reply and a count on the live path), then the pair. Each request has its own id, so a
/// later request for the same pair is a new card with its own state.
pub fn secret_part_id(at: &str, input: &Value) -> String {
    format!("secret-{at}-{}::{}", input["connector"].as_str().unwrap_or(""), input["field"].as_str().unwrap_or(""))
}

/// The `connector::field` pair of a secret request input.
fn secret_pair(input: &Value) -> String {
    format!("{}::{}", input["connector"].as_str().unwrap_or(""), input["field"].as_str().unwrap_or(""))
}

/// The newest `cap` characters of `text`, cut at a character boundary.
fn tail_chars(text: &str, cap: usize) -> &str {
    let n = text.chars().count();
    if n <= cap {
        return text;
    }
    let skip = text.char_indices().nth(n - cap).map_or(0, |(i, _)| i);
    &text[skip..]
}

/// One OpenCode event: its type and its payload.
pub type Event = (&'static str, Value);

/// The id of the user message for display row `index` of session `session`.
pub fn user_id(session: &str, index: usize) -> String {
    format!("msg_{session}_{index:06}_u")
}

/// The key of the files of the stored steer at display row `index` of `session`, in the
/// `opencode_kit::model::user_files` registry. The host puts the files of the row there, and
/// the steer part names the key in `input.files` (React `SteerNote` `MessageAttachments`).
pub fn steer_files_id(session: &str, index: usize) -> String {
    format!("msg_{session}_{index:06}_s")
}

/// The key of the files of the live steer `input_id` of `session` (see [`steer_files_id`]).
pub fn steer_live_files_id(session: &str, input_id: &str) -> String {
    format!("msg_{session}_live_{input_id}_s")
}

/// The tool name of a steer part in a reply. `session_view_next::turns::STEER_TOOL` reads it.
pub const STEER_TOOL: &str = "mn_steer";

/// The tool name of a command approval card (React `command_approval`). Its input is the stored
/// row or the `command_approval_pending` frame. `session_view_next::turns::APPROVAL_TOOL` reads it.
pub const APPROVAL_TOOL: &str = "mn_approval";

/// The part id of the approval of `command_hash`: React keeps one card for each hash
/// (`appendCommandApproval`).
pub fn approval_part_id(command_hash: &str) -> String {
    format!("approval-{command_hash}")
}

/// The tool part of a command approval row or frame: a row of its own in the reply, as a steer.
fn approval_part(row: &Value) -> Value {
    json!({
        "type": "tool",
        "id": approval_part_id(row["command_hash"].as_str().unwrap_or("")),
        "name": APPROVAL_TOOL,
        "state": {"status": "completed", "input": row, "output": ""},
    })
}

/// The tool name of a nested session report (React `session_note`). Its input is the stored row
/// or the `session_note` frame. `session_view_next::turns::NOTE_TOOL` reads it.
pub const NOTE_TOOL: &str = "mn_note";

/// The part id of a report: React keeps one row for each child and time (`sessionNoteKey`).
fn note_part_id(row: &Value) -> String {
    format!("note-{}-{}", row["child_id"].as_str().unwrap_or(""), row["ts"].as_i64().unwrap_or(0))
}

/// The tool part of a report row or frame: a row of its own in the reply, as a steer.
fn note_part(row: &Value) -> Option<Value> {
    row["child_id"].as_str().filter(|c| !c.trim().is_empty())?;
    Some(json!({
        "type": "tool",
        "id": note_part_id(row),
        "name": NOTE_TOOL,
        "state": {"status": "completed", "input": row, "output": ""},
    }))
}

/// The tool name of a Marionette receipt row: a review hold, an auth failure, a turn end note,
/// a restore point, a swarm pill or result, or a verify, gate or full-auto line. Its input is the
/// row or the frame, and `receipt` names the React item kind. `session_view_next::receipts`
/// reads it and puts it in the tool fold or on a row of its own, as React `groupAgentActivity`.
pub const RECEIPT_TOOL: &str = "mn_receipt";

/// The tool part of receipt `kind` with part id `id` and input `data` plus `receipt`.
fn receipt_part(kind: &str, id: &str, data: &Value) -> Value {
    let mut input = if data.is_object() { data.clone() } else { json!({}) };
    input["receipt"] = json!(kind);
    json!({
        "type": "tool",
        "id": id,
        "name": RECEIPT_TOOL,
        "state": {"status": "completed", "input": input, "output": ""},
    })
}

/// The job ids of a swarm pill, in order, with no empty id.
fn job_ids(data: &Value) -> Vec<String> {
    let mut ids: Vec<String> = Vec::new();
    for id in data["job_ids"].as_array().into_iter().flatten().filter_map(Value::as_str).map(str::trim) {
        if !id.is_empty() && !ids.iter().any(|x| x == id) {
            ids.push(id.to_owned());
        }
    }
    ids
}

/// React `isSwarmPendingTerminalStatus` read the other way: the pill still runs or waits.
fn pill_status(data: &Value) -> &str {
    match data["status"].as_str().map(str::trim) {
        Some(s @ ("done" | "failed" | "ended" | "running" | "waiting" | "partial")) => s,
        _ if data["resolved"] == true => "done",
        _ => "running",
    }
}

/// `DIRTY_FINISH_BANNER` (`lib/turnTerminal.ts`).
const DIRTY_FINISH: &str = "Turn ended without a clean finish.";

/// `canonicalizeTerminalCause`: a backend or alias label in the client vocabulary.
fn canonical_cause(raw: &Value) -> &'static str {
    let text = raw.as_str().map(str::trim).unwrap_or("");
    let alias = |t: &str| -> Option<&'static str> {
        Some(match t {
            "natural" => "natural",
            "length" => "length",
            "incomplete" | "auto_halt" => "incomplete",
            "provider_eof" | "eof" => "provider_eof",
            "transport_error" | "transport" | "error" => "transport_error",
            "turn_budget" => "turn_budget",
            "step_cap" => "step_cap",
            "stagnation" => "stagnation",
            "invalid_tool" | "invalid-tool" => "invalid_tool",
            "interrupted" => "interrupted",
            "cancelled" | "canceled" | "user_stop" => "cancelled",
            "content_filter" => "content_filter",
            "empty_loop" => "empty_loop",
            "driver_swap" => "driver_swap",
            "context_overflow" => "context_overflow",
            "unspecified" => "unspecified",
            "tool_calls" | "intermediate" => "tool_calls",
            _ => return None,
        })
    };
    alias(text).or_else(|| alias(&text.to_lowercase())).unwrap_or("unspecified")
}

/// `terminalCauseCopy`.
fn cause_copy(cause: &str) -> &'static str {
    match cause {
        "natural" => "",
        "length" => "Stopped: output length limit.",
        "incomplete" => "Reply incomplete.",
        "provider_eof" => "Provider stream ended before a clean finish.",
        "transport_error" => "Connection lost before the turn finished.",
        "turn_budget" => "Reached the output token budget for this turn.",
        "step_cap" => "Reached the investigation step limit.",
        "stagnation" => "Stopped: no new progress.",
        "invalid_tool" => "Stopped: invalid tool call.",
        "interrupted" => "Interrupted.",
        "cancelled" => "Stopped.",
        "content_filter" => "The provider's safety filter refused this request. Saved memory, rules, or workspace files in the prompt can cause this.",
        "empty_loop" => "No productive reply this turn.",
        "driver_swap" => "Turn ended for a driver change.",
        "context_overflow" => "Stopped: context overflow.",
        "tool_calls" => "Turn ended during tool use.",
        _ => DIRTY_FINISH,
    }
}

/// `dirtyFinishExplanation`: an unnamed cause paints nothing.
fn dirty_finish(cause: &str) -> Option<String> {
    (cause != "unspecified").then(|| cause_copy(cause)).filter(|c| !c.is_empty()).map(str::to_owned)
}

/// `causeFromIncompleteReason`.
fn incomplete_cause(raw: &Value) -> Option<&'static str> {
    let text = raw.as_str().map(str::trim).filter(|t| !t.is_empty())?;
    let lower = text.to_lowercase();
    Some(match lower.as_str() {
        "max_output_tokens" | "length" | "max_tokens" => "length",
        "content_filter" | "content_filtered" => "content_filter",
        _ => match canonical_cause(raw) {
            "unspecified" | "natural" => "incomplete",
            c => c,
        },
    })
}

/// `inputFailureMessage`: the text of an input failure code, or none when the code says nothing
/// about the input.
pub fn input_failure(code: &str) -> Option<&'static str> {
    Some(match code {
        "input_stopped" => "Stop cancelled this input. Review your draft before sending again.",
        "input_session_changed" => "The active session changed. Return to the intended session and review your draft before sending.",
        "input_stash_expired" => "Input staging expired. Review your draft and send it again.",
        "input_attachment_limit" => "Attachment limits exceeded. Reduce the attachments in your draft before sending.",
        "input_invalid" | "input_attachment_invalid" => "The input could not be accepted. Check your draft and attachments before sending.",
        "input_attachment_corrupt" => "An attachment no longer matches its saved original. Remove or re-attach the file, then review your draft before sending.",
        "input_attachment_unavailable" | "input_attachment_unknown" => "An attachment is missing or unavailable. Re-attach the file and review your draft before sending.",
        "input_commit_uncertain" | "input_delivery_uncertain" | "input_stop_uncertain" | "input_publication_conflict" => "Input delivery could not be confirmed. Review your draft before sending again.",
        "input_held" | "input_already_attempted" | "input_handoff_conflict" | "input_terminal" => "This input is held or has already been attempted. Review your draft before sending again.",
        "input_retry_conflict" | "input_id_conflict" => "This input identity belongs to a different submission. Review your draft before sending again.",
        "input_document_missing" => "Saved input originals are missing and could not be restored. Review your draft, then send again from an open project session.",
        "input_lock_failed" | "input_storage_unavailable" => "Input storage is temporarily unavailable. Keep your draft and try again in a moment.",
        "input_owner_required" | "input_owner_invalid" | "queue_session_unbound" => "Open a workspace or pick a project session before sending. Your draft is retained.",
        "pilot_not_ready" => "No project session is ready yet. Open a workspace or pick a project session, then review your draft before sending.",
        "input_corrupt" | "input_read_failed" => "Input originals could not be verified. Evidence was left unchanged \u{2014} review your draft before sending again.",
        "input_archive_unavailable" | "input_archive_stale" => "Archived input originals could not be restored. Keep your draft and send again from the intended session.",
        "input_evidence_missing" | "input_evidence_unreadable" | "input_transcript_unreadable" => "Input evidence could not be read. Keep your draft and review it before sending again.",
        "input_restore_conflict" | "input_restore_required" => "Input restore could not complete safely. Keep your draft and review it before sending again.",
        "input_transition_invalid" | "input_unknown" => "This turn's input delivery was interrupted. Continue or Retry to send a fresh attempt.",
        c if c.starts_with("input_") => "The input needs review. Review your draft before sending again.",
        _ => return None,
    })
}

/// The turn end chip of an `assistant_done` frame (`settleFromAssistantDone`): `(cause, state,
/// text)`, or `None` for a clean finish. `live_jobs`: a background swarm still runs.
fn done_settle(d: &Value, live_jobs: bool) -> Option<(&'static str, &'static str, String)> {
    let cause = canonical_cause(&d["stop_cause"]);
    if live_jobs {
        return dirty_finish(cause).map(|t| (cause, "awaiting_swarm", t));
    }
    if let Some(inc) = incomplete_cause(&d["incomplete_reason"]) {
        let settled = if matches!(cause, "natural" | "unspecified") { inc } else { cause };
        let text = dirty_finish(settled).unwrap_or_else(|| cause_copy(settled).to_owned());
        return (!text.is_empty()).then_some((settled, "settled_incomplete", text));
    }
    if cause == "natural" {
        return None;
    }
    dirty_finish(cause).map(|t| (cause, "settled_incomplete", t))
}

/// The turn end chip of an `error` frame (`settleFromStreamError`).
fn error_settle(d: &Value) -> (&'static str, &'static str, String) {
    let named = canonical_cause(&d["terminal_cause"]);
    if matches!(named, "length" | "incomplete" | "content_filter" | "provider_eof") {
        return (named, "settled_incomplete", cause_copy(named).to_owned());
    }
    let cause = if named == "unspecified" { "transport_error" } else { named };
    let code = d.get("body").filter(|b| b.is_object()).unwrap_or(d)["code"].as_str().unwrap_or("");
    if let Some(msg) = input_failure(code) {
        return (cause, "error", format!("[error] {msg}"));
    }
    let raw = [&d["error"], &d["message"]].into_iter().filter_map(Value::as_str).map(str::trim).find(|t| !t.is_empty()).unwrap_or("");
    let text = if raw.is_empty() {
        cause_copy(cause).to_owned()
    } else if raw.starts_with("[error]") || raw.starts_with("[aborted]") {
        raw.to_owned()
    } else {
        format!("[error] {raw}")
    };
    (cause, "error", text)
}

/// The turn end chip of an `auto_halt` frame (`settleFromAutoHalt`): none when the objective is
/// met, because the halt row says so. Each other end is not a success.
fn halt_settle(d: &Value) -> Option<(&'static str, &'static str, String)> {
    let reason = d["reason"].as_str().unwrap_or("").trim();
    let label = halt_label(reason);
    if label == HALT_MET {
        return None;
    }
    let cause = match canonical_cause(&d["reason"]) {
        "natural" | "unspecified" => "incomplete",
        c => c,
    };
    // A limit names itself: "Full-auto halted: token ceiling reached (...)".
    let text = if cause == "incomplete" && !reason.is_empty() { format!("{label}: {reason}") } else { cause_copy(cause).to_owned() };
    Some((cause, "settled_incomplete", text))
}

/// The label of an Autopilot run that did what it had to do.
pub const HALT_MET: &str = "Full-auto finished";

/// The label of the end of an Autopilot run (`autoHaltPresentation`, `lib/autoReceipts.ts`).
pub fn halt_label(reason: &str) -> &'static str {
    let low = reason.to_lowercase();
    if low.contains("objective met") {
        HALT_MET
    } else if low.split(|c: char| !c.is_alphanumeric()).any(|w| matches!(w, "cancel" | "cancelled" | "canceled")) {
        "Full-auto cancelled"
    } else if ["ceiling", "stall", "killswitch", "token", "swarm", "idle", "seconds"].iter().any(|w| low.contains(w)) {
        "Full-auto halted"
    } else {
        "Full-auto stopped"
    }
}

/// `suppressUnspecifiedDirtyFinish` (`lib/turnTerminal.ts`): an unnamed dirty finish shows nothing.
fn quiet_terminal(row: &Value) -> bool {
    let cause = row["cause"].as_str().unwrap_or("").trim();
    (cause.is_empty() || cause == "unspecified") && row["text"].as_str().unwrap_or("").trim() == "Turn ended without a clean finish."
}

/// Whether display row `row` is a steer: a prompt sent while the turn worked.
fn is_steer(row: &Value) -> bool {
    row["type"] == "message" && row["role"] == "user" && row["steer"] == true
}

/// The id of the assistant reply that starts at display row `index` of session `session`.
pub fn reply_id(session: &str, index: usize) -> String {
    format!("msg_{session}_{index:06}_a")
}

/// Builds the `{"data": [...]}` page that `parse_messages` reads from the display rows of
/// `/api/sessions/transcript`. Rows between two user messages make one assistant reply.
///
/// A reply is `completed` where React's "Worked for" ends the turn ([`reply_end`]), so the turn
/// time counts from the prompt to that point. It is not the time of the next prompt. React shows
/// the larger of that span and the summed work of the turn ([`work_ms`]), so a reply also ends
/// no earlier than its prompt plus that sum.
pub fn messages_page(session: &str, display: &[Value]) -> Value {
    let mut data: Vec<Value> = Vec::new();
    // The open reply: its id, start, parts and display rows.
    let mut reply: Option<(String, i64, Vec<Value>, Vec<&Value>)> = None;
    // The time of the prompt above the open reply.
    let mut prompt: Option<i64> = None;
    // The model of the last prompt that names one (React `insertModelSwitches`).
    let mut model = String::new();
    let close = |reply: &mut Option<(String, i64, Vec<Value>, Vec<&Value>)>, data: &mut Vec<Value>, prompt: Option<i64>, model: &str| {
        if let Some((id, created, content, rows)) = reply.take() {
            let worked = prompt.filter(|&p| p > 0).map_or(0, |p| p + work_ms(&rows));
            data.push(json!({
                "model": model_ref(model),
                "id": id, "type": "assistant",
                "time": {"created": created, "completed": reply_end(&rows).max(worked).max(created)},
                "content": content,
            }));
        }
    };
    // A stored approval row has no `ts`: it takes the time of the row before it.
    let mut last_ts = 0;
    // `groupAgentActivity`: a finished pill whose jobs all have a result card is that result.
    let results: std::collections::HashSet<&str> = display
        .iter()
        .filter(|r| r["type"] == "swarm_result")
        .filter_map(|r| r["job_id"].as_str())
        .collect();
    // A row the client keeps (`"_local": true`, a turn end chip) takes no index: the ids of the
    // backend rows stay the ids the live turn gave them.
    let mut next = 0usize;
    for row in display {
        let index = next;
        if row["_local"] != true {
            next += 1;
        }
        let ts = row["ts"].as_i64().unwrap_or(last_ts);
        last_ts = ts;
        match (row["type"].as_str(), row["role"].as_str()) {
            // A steer (a prompt sent while the turn worked) does not start a turn: React
            // (`transcriptItems.ts` `m.steer === true`, `wrapTurnSpan`) keeps one fold and paints
            // the steer after it. It goes into the open reply as a `STEER_TOOL` part.
            (Some("message"), Some("user")) if is_steer(row) => {
                let r = reply.get_or_insert_with(|| (reply_id(session, index), ts, Vec::new(), Vec::new()));
                r.3.push(row);
                let mut input = json!({"text": shown_text(row)});
                if row["attachments"].as_array().is_some_and(|l| !l.is_empty()) {
                    input["files"] = steer_files_id(session, index).into();
                }
                r.2.push(json!({
                    "type": "tool",
                    "id": format!("steer-{index}"),
                    "name": STEER_TOOL,
                    "state": {"status": "completed", "input": input, "output": ""},
                }));
            }
            (Some("message"), Some("user")) => {
                close(&mut reply, &mut data, prompt, &model);
                prompt = Some(ts);
                if let Some(switch) = model_switch(&mut model, model_switch_id(session, index), row) {
                    data.push(switch);
                }
                // A local row keeps its own id: its index is the index of the next stored row.
                let id = row["id"].as_str().filter(|_| row["_local"] == true).map_or_else(|| user_id(session, index), str::to_owned);
                data.push(json!({
                    "id": id, "type": "user",
                    "time": {"created": ts}, "text": shown_text(row),
                }));
            }
            (Some("swarm_pending"), _)
                if pill_status(row) != "running" && pill_status(row) != "waiting"
                    && (prompt.is_none() || job_ids(row).iter().all(|j| results.contains(j.as_str()))) => {}
            (Some(kind), _) => {
                let Some(mut part) = display_part(kind, row, index) else { continue };
                // A local reply keeps its own id too, so two in a row stay two messages.
                let own = row["id"].as_str().filter(|_| row["_local"] == true && kind == "message");
                let r = reply.get_or_insert_with(|| (own.map_or_else(|| reply_id(session, index), str::to_owned), ts, Vec::new(), Vec::new()));
                if kind == "command_approval" && r.2.iter().any(|p| p["id"] == part["id"]) {
                    // The pilot asked for the same command again after a decision.
                    part["id"] = format!("approval-{}", row["approval_id"].as_str().unwrap_or("")).into();
                }
                r.2.push(part);
                r.3.push(row);
            }
            _ => {}
        }
    }
    close(&mut reply, &mut data, prompt, &model);
    json!({ "data": data })
}

/// The text of a user row as the timeline shows it: the literal text with its quote marks when
/// the row has one (React `literal ?? text`), else the model text.
pub fn shown_text(row: &Value) -> Value {
    match row["literal"].as_str() {
        Some(l) if !l.is_empty() => Value::from(l),
        _ => row["text"].clone(),
    }
}

/// The id of the model switch before the prompt of display row `index`. `parse_messages` sorts
/// a page by time, then by id: the switch has the time of its prompt and sorts just before it.
pub fn model_switch_id(session: &str, index: usize) -> String {
    format!("msg_{session}_{index:06}_m")
}

/// A pilot spec (`provider:model`) as an OpenCode model reference.
pub fn model_ref(spec: &str) -> Value {
    let (provider, id) = spec.split_once(':').unwrap_or(("", spec));
    json!({"providerID": provider, "id": id})
}

/// React `insertModelSwitches`: a prompt whose `model` is not the model of the last prompt that
/// named one gets a "Model switched" row before it. `last` keeps that model.
pub fn model_switch(last: &mut String, id: String, row: &Value) -> Option<Value> {
    let model = row["model"].as_str().filter(|m| !m.is_empty())?;
    let out = (!last.is_empty() && last != model).then(|| {
        json!({"id": id, "type": "model-switched", "time": {"created": row["ts"]}, "model": model_ref(model), "previous": model_ref(last)})
    });
    model.clone_into(last);
    out
}

/// The model of the last prompt in `display` that names one: the model a new prompt switches
/// from.
pub fn last_model(display: &[Value]) -> String {
    let mut last = String::new();
    for row in display.iter().filter(|r| r["type"] == "message" && r["role"] == "user" && !is_steer(r)) {
        model_switch(&mut last, String::new(), row);
    }
    last
}

/// The summed work of a saved turn (React `activityWorkDurationMs`): each thought's
/// `duration_ms`, each tool's `result.duration_ms` and each of its `actions[].duration_ms`. Plan
/// calls are not rows in React, so they add nothing.
fn work_ms(rows: &[&Value]) -> i64 {
    let ms = |v: &Value| v.as_i64().unwrap_or(0).max(0);
    rows.iter()
        .map(|r| match r["type"].as_str() {
            Some("thinking") => ms(&r["duration_ms"]),
            Some("card") if r["kind"] != PLAN_TOOL_KIND => {
                let actions = r["actions"].as_array().map_or(0, |a| a.iter().map(|x| ms(&x["duration_ms"])).sum());
                ms(&r["result"]["duration_ms"]) + actions
            }
            _ => 0,
        })
        .sum()
}

/// Where React's "Worked for" ends a saved turn (`turnDurationRow`, `turnSpanMs`): the end of the
/// last tool (`ts` + `result.duration_ms`) or the last text of the pilot, the later one. A turn
/// with neither ends at its last row.
fn reply_end(rows: &[&Value]) -> i64 {
    let ts = |r: &Value| r["ts"].as_i64().unwrap_or(0);
    rows.iter()
        .filter_map(|r| match r["type"].as_str() {
            Some("card") if r["kind"] != PLAN_TOOL_KIND => Some(ts(r) + r["result"]["duration_ms"].as_i64().unwrap_or(0).max(0)),
            Some("message") if !is_steer(r) => Some(ts(r)),
            _ => None,
        })
        .max()
        .unwrap_or_else(|| rows.iter().map(|r| ts(r)).max().unwrap_or(0))
}

fn display_part(kind: &str, row: &Value, index: usize) -> Option<Value> {
    match kind {
        "message" => Some(json!({"type": "text", "text": row["text"]})),
        "command_approval" => Some(approval_part(row)),
        // `transcriptItems.ts`: a stored secret request row.
        "secret_request" => secret_input(row).map(|input| {
            json!({"type": "tool", "id": secret_part_id(&index.to_string(), &input), "name": SECRET_TOOL, "state": {"status": "completed", "input": input, "output": ""}})
        }),
        "session_note" => note_part(row),
        // `transcriptItems.ts`: the stored receipt rows.
        "checkpoint" => Some(receipt_part("checkpoint", &format!("ckpt-{}", row["id"].as_str().unwrap_or("")), row)),
        "swarm_result" => Some(receipt_part("swarm_result", &format!("swr-{}", row["job_id"].as_str().unwrap_or("")), row)),
        "swarm_pending" => {
            let ids = job_ids(row);
            (!ids.is_empty()).then(|| {
                let mut data = row.clone();
                data["job_ids"] = json!(ids);
                data["status"] = json!(pill_status(row));
                receipt_part("swarm_pending", &format!("swp-{}", ids.join("_")), &data)
            })
        }
        // `settleFromStoredEnd`: the row keeps the end frame of its turn.
        "turn_terminal" if row["end"].is_string() => {
            let data = &row["data"];
            let (cause, state, text) = match row["end"].as_str().unwrap_or("") {
                "error" => error_settle(data),
                "interrupted" => ("interrupted", "interrupted", cause_copy("interrupted").to_owned()),
                "auto_halt" => halt_settle(data)?,
                _ => done_settle(data, false)?,
            };
            let row = json!({"id": row["id"], "ts": row["ts"], "type": "turn_terminal", "cause": cause, "state": state, "text": text.trim()});
            display_part(kind, &row, index)
        }
        "turn_terminal" => {
            let text = row["text"].as_str().unwrap_or("").trim();
            (!text.is_empty() && !quiet_terminal(row)).then(|| {
                let id = row["id"].as_str().map(str::trim).filter(|i| !i.is_empty()).map_or_else(
                    || format!("{}-{}-{}", row["cause"].as_str().unwrap_or("unspecified"), row["state"].as_str().unwrap_or("settled_incomplete"), text.len()),
                    str::to_owned,
                );
                receipt_part("turn_terminal", &format!("term-{id}"), row)
            })
        }
        "thinking" => {
            let start = row["ts"].as_i64().unwrap_or(0);
            let end = start + row["duration_ms"].as_i64().unwrap_or(0);
            // The keys that the OpenCode part reader takes (`time.created`, `time.completed`).
            Some(json!({"type": "reasoning", "text": row["text"], "time": {"created": start, "completed": end}}))
        }
        // React `groupAgentActivity` drops plan calls: they are not transcript rows.
        "card" if row["kind"] == PLAN_TOOL_KIND => None,
        "card" => {
            let name = row["kind"].as_str().unwrap_or("tool");
            let result = &row["result"];
            let failed = result["error"].is_string() || result["ok"] == false;
            let status = if result.is_null() { "running" } else if failed { "error" } else { "completed" };
            // The metadata carries the line diff of a file write (React `parseEditDiff`).
            let mut state = json!({
                "status": status,
                "input": tool_input(name, row),
                "output": tool_output(result),
                "metadata": tool_metadata(result),
            });
            if failed {
                state["error"] = result["error"].clone();
            }
            Some(json!({
                "type": "tool",
                // The card id is unique in the session. A model can give a call id again in a later turn.
                "id": card_id(row),
                "name": tool_name(name),
                "state": state,
            }))
        }
        _ => None,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Open {
    None,
    Reasoning,
    Text,
}

/// A text or reasoning part of a frame with a `stream_id` (React dual-channel streams,
/// `streamEventHandler.ts`): it stays open until `stream_item_done` of its id or a tool fence.
#[derive(Debug)]
struct Stream {
    id: String,
    text: bool,
    ordinal: usize,
    channel: String,
    buf: String,
    /// The turn still adds deltas to it.
    open: bool,
    /// The kit still shows it as streaming: no end event went out yet. A reasoning part stays
    /// live after `stream_item_done` until a fence, so a later delta (a rotated output-item
    /// id) continues a running Thought, as React `upsertStreamingThinking` sets
    /// `streaming: true` again.
    live: bool,
}

/// The `stream_id` of a frame as React reads it (`String(d.stream_id)`, trimmed), or "".
fn stream_id(data: &Value) -> String {
    match &data["stream_id"] {
        Value::Null => String::new(),
        Value::String(s) => s.trim().to_owned(),
        other => other.to_string(),
    }
}

/// Turns the SSE frames of one live turn into OpenCode events, in order.
///
/// One `Turn` follows one `/api/chat` stream. It opens the reply step on the first model frame,
/// keeps the ordinal of each text and reasoning part, and closes the step at `assistant_done`.
#[derive(Debug)]
pub struct Turn {
    /// The pilot spec that runs this turn (`provider:model`).
    model: String,
    session: String,
    reply: String,
    started: bool,
    open: Open,
    texts: usize,
    reasonings: usize,
    text_buf: String,
    reasoning_buf: String,
    ended: bool,
    /// A `compacting` frame came and its `compaction` frame did not yet.
    compacting: bool,
    /// The compactions of this turn, for their ids.
    compactions: usize,
    /// The call ids of plan calls (`PLAN_TOOL_KIND`), whose result frames are dropped too.
    plans: std::collections::HashSet<String>,
    /// The card ids of the session before this turn and in it.
    cards: std::collections::HashSet<String>,
    /// The cards in preparation, by call id: `tool_prep` has no card id yet.
    preps: std::collections::HashMap<String, String>,
    /// The keys of `preps` whose call did not start. A frame with a status comes from a CLI that
    /// runs its tools itself.
    unstarted: std::collections::HashSet<String>,
    /// The part of each card of this turn, by card id. They differ only when a card took another
    /// id than the one its preparation expected.
    parts: std::collections::HashMap<String, String>,
    /// The stored reply of each card that ran when the app opened the chat, by card id.
    owners: std::collections::HashMap<String, String>,
    /// The command hash and the approval id of each approval request of this turn. The
    /// report rows of nested sessions go in it too, by their part id.
    approvals: std::collections::HashSet<String>,
    /// The receipt rows of this turn, for the ids of the kinds that have none of their own.
    receipts: usize,
    /// The time (ms) each receipt id first came: a receipt that updates in place keeps it, so
    /// a fold of receipts can show how long its work ran.
    receipt_at: std::collections::HashMap<String, i64>,
    /// The swarm pills of the turn (part id, data), and the jobs a result covers: React drops a
    /// done pill whose jobs all have a result card (`groupAgentActivity`).
    pills: Vec<(String, Value)>,
    results: std::collections::HashSet<String>,
    /// The turn end chip of this turn (a `turn_terminal` display row), for the host to keep:
    /// the backend does not store it (React `mergeLocalTurnTerminals`).
    terminal: Option<Value>,
    /// The wait hint of the last `notice` of kind wait, stagnation or resume_cap (React
    /// `waitHint`), until progress or the end of the turn clears it.
    wait_hint: Option<String>,
    /// The turn shows reasoning, a tool, a tool card in preparation or answer text (React
    /// `turnHasLiveProgressSignal`).
    signal: bool,
    /// The live text of each inline swarm worker, by worker id, in arrival order.
    workers: Vec<(String, String)>,
    /// The Stop notices this turn added as rows, one for each text.
    notices: std::collections::HashSet<String>,
    /// The `connector::field` pairs of the secret cards of this turn.
    secrets: std::collections::HashSet<String>,
    /// The stream-id parts since the last tool fence, in start order.
    streams: Vec<Stream>,
    /// The sealed texts of the turn: a `message` that repeats one adds no row.
    said: std::collections::HashSet<String>,
    /// The newest stream-id part started since the last tool fence: (text, ordinal).
    last_stream: Option<(bool, usize)>,
}

impl Turn {
    /// The pilot spec of this turn: the thought rows of the reply read it.
    pub fn with_model(mut self, spec: impl Into<String>) -> Self {
        self.model = spec.into();
        self
    }

    /// The cards that run now in a stored reply (card id, message id): their results go there.
    pub fn with_open_cards(mut self, cards: impl IntoIterator<Item = (String, String)>) -> Self {
        self.owners.extend(cards);
        self
    }

    /// The card ids that the session has already (`card_ids` of its stored rows).
    pub fn with_cards(mut self, ids: impl IntoIterator<Item = String>) -> Self {
        self.cards.extend(ids);
        self
    }

    /// The card id of the tool row `part`: a card that had a preparation can have another id.
    pub fn card_of<'a>(&'a self, part: &'a str) -> &'a str {
        self.parts.iter().find(|(_, p)| *p == part).map_or(part, |(card, _)| card)
    }

    /// The card id of each tool row that has another id (part, card). The stored rows have the
    /// card ids.
    pub fn renamed(&self) -> impl Iterator<Item = (String, String)> + '_ {
        self.parts.iter().filter(|(card, part)| card != part).map(|(card, part)| (part.clone(), card.clone()))
    }

    /// The part of a call in preparation: the card id that the backend will give it, the first
    /// free one of `id`, `id~2`, `id~3` (`_session_action_id`).
    fn prep_part(&mut self, call: &str) -> String {
        if let Some(part) = self.preps.get(call) {
            return part.clone();
        }
        let mut part = call.to_owned();
        let mut n = 1;
        while self.cards.contains(&part) {
            n += 1;
            part = format!("{call}~{n}");
        }
        self.cards.insert(part.clone());
        self.preps.insert(call.to_owned(), part.clone());
        part
    }

    /// The part of a call that starts: its prepared card, else a new one with its card id.
    fn start_part(&mut self, data: &Value) -> String {
        let card = card_id(data).to_owned();
        let kind = kind_prep(data["kind"].as_str().unwrap_or("tool"));
        let part = self.preps.remove(&call_id(data)).or_else(|| self.preps.remove(&kind)).unwrap_or_else(|| card.clone());
        self.cards.insert(card.clone());
        self.parts.insert(card, part.clone());
        part
    }

    /// A turn for `session` whose reply gets the id `reply`.
    pub fn new(session: impl Into<String>, reply: impl Into<String>) -> Self {
        Self {
            model: String::new(),
            session: session.into(),
            reply: reply.into(),
            started: false,
            open: Open::None,
            texts: 0,
            reasonings: 0,
            text_buf: String::new(),
            reasoning_buf: String::new(),
            ended: false,
            compacting: false,
            compactions: 0,
            plans: Default::default(),
            cards: Default::default(),
            preps: Default::default(),
            unstarted: Default::default(),
            parts: Default::default(),
            owners: Default::default(),
            approvals: Default::default(),
            receipts: 0,
            receipt_at: std::collections::HashMap::new(),
            pills: Vec::new(),
            results: std::collections::HashSet::new(),
            terminal: None,
            wait_hint: None,
            signal: false,
            workers: Vec::new(),
            notices: std::collections::HashSet::new(),
            secrets: std::collections::HashSet::new(),
            streams: Vec::new(),
            said: Default::default(),
            last_stream: None,
        }
    }

    /// The id of the reply of this turn.
    pub fn reply(&self) -> &str {
        &self.reply
    }

    /// Whether `assistant_done` (or a stream error) ended this turn.
    pub fn ended(&self) -> bool {
        self.ended
    }

    /// The event that adds the user's prompt `text` as message `id`.
    pub fn prompt(&self, id: &str, text: &str, now: i64) -> Event {
        ("session.user.message", json!({
            "sessionID": self.session, "messageID": id, "text": text, "time": {"created": now},
        }))
    }

    /// The events for one parsed SSE frame (`{"kind": ..., "data": ...}`).
    pub fn frame(&mut self, frame: &Value, now: i64) -> Vec<Event> {
        let mut out = Vec::new();
        let data = &frame["data"];
        let kind = frame["kind"].as_str().unwrap_or("");
        // `clearWaitHintOnProgress`: model and tool progress clears the wait hint.
        if wait::is_progress(kind, data) {
            self.wait_hint = None;
        }
        if wait::is_signal(kind, data) {
            self.signal = true;
        }
        match kind {
            // `notice` (`streamEventHandler.ts`): an unverified land is dropped, a Stop notice is a
            // row that stays, and a wait, stagnation or resume_cap notice is the wait hint.
            "notice" if data["reason"] == "implement_unverified" => {}
            "notice" if wait::is_stop_notice(data["reason"].as_str()) => {
                let text = data["message"].as_str().unwrap_or("").trim();
                // No busy check: the operator must still see the sentence after the end.
                if !text.is_empty() && self.notices.insert(text.to_owned()) {
                    // Its own row: the open text of the answer ends first.
                    self.close(&mut out);
                    self.part(Open::Text, now, &mut out);
                    self.text_buf = text.to_owned();
                    out.push(self.ev("session.text.delta", json!({"delta": text, "ordinal": self.texts - 1})));
                    self.close(&mut out);
                }
            }
            "notice" if wait::shows_wait_hint(data["kind"].as_str()) => {
                if !self.ended
                    && let Some(hint) = wait::truncate_hint(data["message"].as_str().unwrap_or(""))
                    && wait::should_latch(&hint, self.signal, self.ended)
                {
                    self.wait_hint = Some(hint);
                }
            }
            // `secret_request`: a new card with its own id. The backend ends the turn at each
            // request (`send_loop_phases.py` `"ends_turn": True`), so the card of this turn is
            // still pending when the same pair comes again: that frame is a repeat and adds
            // nothing. A request in a later turn is a new card. The timeline hides it while an
            // earlier card for the pair is pending (`session_view_next::mn::secret_card::shadowed`).
            "secret_request" => {
                if let Some(input) = secret_input(data).filter(|_| !self.ended) {
                    let pair = secret_pair(&input);
                    if self.secrets.insert(pair) {
                        let id = secret_part_id(&format!("{}.{}", self.reply, self.secrets.len()), &input);
                        self.step(now, &mut out);
                        self.close(&mut out);
                        out.push(self.ev("session.tool.called", json!({"id": id, "name": SECRET_TOOL, "input": input})));
                        out.push(self.ev("session.tool.success", json!({
                            "id": id, "metadata": {"output": ""}, "content": [{"type": "text", "text": ""}],
                        })));
                    }
                }
            }
            // `worker_delta`: the live text of one inline swarm worker, in its own capped bubble.
            "worker_delta" if data["kind"] == "text" && data["text"].as_str().is_some_and(|t| !t.is_empty()) && !self.ended => {
                let worker = data["worker_id"].as_str().unwrap_or("").trim().to_owned();
                let chunk = data["text"].as_str().unwrap_or("");
                let at = match self.workers.iter().position(|(w, _)| *w == worker) {
                    Some(i) => i,
                    None => {
                        if self.workers.is_empty() {
                            self.step(now, &mut out);
                            self.close(&mut out);
                        }
                        self.workers.push((worker, String::new()));
                        self.workers.len() - 1
                    }
                };
                let cap = (WORKERS_TEXT_CAP / self.workers.len()).clamp(WORKER_TEXT_MIN, WORKER_TEXT_CAP);
                let buf = &mut self.workers[at].1;
                // A worker starts a new reply after each tool call, with no space before it.
                if buf.ends_with(['.', '!', '?', ':']) && chunk.starts_with(char::is_uppercase) {
                    buf.push('\n');
                }
                buf.push_str(chunk);
                let keep = tail_chars(buf, cap).len();
                if keep < buf.len() {
                    buf.drain(..buf.len() - keep);
                }
                let texts: Vec<&str> = self.workers.iter().map(|(_, t)| t.as_str()).collect();
                let body = json!({"id": worker_part_id(&self.workers[0].0), "name": WORKER_TOOL, "input": {"workers": texts}});
                out.push(self.ev("session.tool.called", body));
            }
            // `tool_prep`: the card of a tool call whose arguments still stream ("Writing x.py").
            // The `action_start` of the same id fills it. A provider can give the name only: that
            // card waits for the next `action_start` of its kind.
            "tool_prep" => {
                let name = data["name"].as_str().unwrap_or("").trim();
                let call = data["id"].as_str().unwrap_or("").trim();
                if !(call.is_empty() && name.is_empty()) && !self.ended && name != PLAN_TOOL_KIND {
                    let name = if name.is_empty() { "tool_call" } else { name };
                    let kind = kind_prep(name);
                    let id = if call.is_empty() { &kind } else { call };
                    self.step(now, &mut out);
                    self.close(&mut out);
                    let goal = json!({"goal": data["goal"].as_str().unwrap_or(""), "note": data["note"].as_str().unwrap_or("")});
                    let part = self.prep_part(id);
                    if data["status"].as_str().is_none_or(str::is_empty) {
                        self.unstarted.insert(id.to_owned());
                    } else {
                        self.unstarted.remove(id);
                    }
                    out.push(self.ev("session.tool.called", json!({
                        "id": part, "name": tool_name(name), "input": tool_input(name, &goal),
                    })));
                }
            }
            "thinking" if !wait::paints_thinking(data) => {}
            "thinking" | "message_delta" if !stream_id(data).is_empty() => {
                let delta = data["text"].as_str().unwrap_or("");
                if !delta.is_empty() {
                    let channel = data["channel"].as_str().unwrap_or("").trim();
                    self.stream_delta(kind == "message_delta", &stream_id(data), channel, delta, now, &mut out);
                }
            }
            // `stream_item_done`: seals the parts of that stream id, or each stream-id part when
            // the frame has no id (`sealOpenStreamSurfaces`). A part with no id stays as it is.
            "stream_item_done" => self.seal_streams(&stream_id(data), false, &mut out),
            "thinking" => {
                let delta = data["text"].as_str().unwrap_or("");
                if !delta.is_empty() {
                    self.part(Open::Reasoning, now, &mut out);
                    self.reasoning_buf.push_str(delta);
                    out.push(self.ev("session.reasoning.delta", json!({
                        "delta": delta, "ordinal": self.reasonings - 1,
                    })));
                }
            }
            "message_delta" => {
                let delta = data["text"].as_str().unwrap_or("");
                if !delta.is_empty() {
                    self.part(Open::Text, now, &mut out);
                    self.text_buf.push_str(delta);
                    out.push(self.ev("session.text.delta", json!({
                        "delta": delta, "ordinal": self.texts - 1,
                    })));
                }
            }
            "action_start" if data["kind"] == PLAN_TOOL_KIND => {
                self.plans.insert(card_id(data).to_owned());
            }
            "action_result" if self.plans.contains(card_id(data)) => {}
            "action_start" => {
                self.step(now, &mut out);
                self.close(&mut out);
                let name = data["kind"].as_str().unwrap_or("tool");
                let part = self.start_part(data);
                out.push(self.ev("session.tool.called", json!({
                    "id": part, "name": tool_name(name), "input": tool_input(name, data),
                })));
            }
            // React `appendCommandApproval`: one card for each hash. A repeat adds nothing, and a new
            // request for the same command replaces the card.
            "command_approval_pending" => {
                let hash = data["command_hash"].as_str().unwrap_or("");
                if !self.ended && self.approvals.insert(format!("{hash} {}", data["approval_id"].as_str().unwrap_or(""))) {
                    self.step(now, &mut out);
                    self.close(&mut out);
                    let id = approval_part_id(hash);
                    out.push(self.ev("session.tool.called", json!({"id": id, "name": APPROVAL_TOOL, "input": data})));
                    out.push(self.ev("session.tool.success", json!({
                        "id": id, "metadata": {"output": ""}, "content": [{"type": "text", "text": ""}],
                    })));
                }
            }
            // React `appendSteer`: the turn read a waiting message between two steps. The data is
            // the row that the transcript stores. A stream that attaches again sends it twice.
            "steer" => {
                let input_id = data["input_id"].as_str().unwrap_or("");
                let id = format!("steer-live-{input_id}");
                if !self.ended && (input_id.is_empty() || self.approvals.insert(id.clone())) {
                    // A call that still waits for its start was cut with its step.
                    for call in std::mem::take(&mut self.unstarted) {
                        if let Some(part) = self.preps.remove(&call) {
                            self.drop_part(&part, &mut out);
                        }
                    }
                    self.step(now, &mut out);
                    self.close(&mut out);
                    let mut input = json!({"text": shown_text(data)});
                    if data["attachments"].as_array().is_some_and(|l| !l.is_empty()) {
                        input["files"] = steer_live_files_id(&self.session, input_id).into();
                    }
                    out.push(self.ev("session.tool.called", json!({"id": id, "name": STEER_TOOL, "input": input})));
                    out.push(self.ev("session.tool.success", json!({
                        "id": id, "metadata": {"output": ""}, "content": [{"type": "text", "text": ""}],
                    })));
                }
            }
            // React `appendSessionNote`: one row for each child and time.
            "session_note" => {
                if let Some(part) = note_part(data).filter(|p| !self.ended && self.approvals.insert(p["id"].as_str().unwrap_or("").to_owned())) {
                    self.step(now, &mut out);
                    self.close(&mut out);
                    let id = part["id"].clone();
                    out.push(self.ev("session.tool.called", json!({"id": id, "name": NOTE_TOOL, "input": data})));
                    out.push(self.ev("session.tool.success", json!({
                        "id": id, "metadata": {"output": ""}, "content": [{"type": "text", "text": ""}],
                    })));
                }
            }
            // `streamEventHandler.ts`: the receipt frames.
            "swarm_auth_failure" => {
                let id = data["id"].as_str().unwrap_or("").to_owned();
                self.receipt("auth_failure", &format!("auth-{id}"), &json!({"message": data["message"], "id": id}), true, now, &mut out);
            }
            "pending_review" => {
                let id = data["id"].as_str().unwrap_or("").trim().to_owned();
                if !id.is_empty() {
                    // `appendPendingReview` keeps one row for each id, with the newest summary.
                    self.receipt("pending_review", &format!("review-{id}"), data, false, now, &mut out);
                }
            }
            "checkpoint" => {
                let id = data["id"].as_str().unwrap_or("");
                let id = if id.is_empty() { format!("ckpt-n{}", self.receipts) } else { format!("ckpt-{id}") };
                self.receipt("checkpoint", &id, data, true, now, &mut out);
            }
            "swarm_pending" => {
                let ids = job_ids(data);
                if !ids.is_empty() {
                    // `appendSwarmPending`: a new status of the same jobs changes the pill.
                    let mut d = data.clone();
                    d["job_ids"] = json!(ids);
                    d["status"] = json!(pill_status(data));
                    let id = format!("swp-{}", ids.join("_"));
                    match self.pills.iter_mut().find(|(p, _)| *p == id) {
                        Some(p) => p.1 = d.clone(),
                        None => self.pills.push((id.clone(), d.clone())),
                    }
                    self.receipt("swarm_pending", &id, &d, false, now, &mut out);
                    self.cover(now, &mut out);
                }
            }
            "swarm_result" => {
                let job = data["job_id"].as_str().unwrap_or("");
                let id = if job.is_empty() { format!("swr-n{}", self.receipts) } else { format!("swr-{job}") };
                // `d.result || d` (`streamApply.ts`): a live frame has the outcome under `result`.
                let mut d = if data["result"].is_object() { data["result"].clone() } else { data.clone() };
                for key in ["job_id", "objective"] {
                    if data[key].as_str().is_some_and(|v| !v.is_empty()) {
                        d[key] = data[key].clone();
                    }
                }
                self.receipt("swarm_result", &id, &d, false, now, &mut out);
                if !job.is_empty() {
                    // `applySwarmResultToItems` drops each worker bubble when a result with a
                    // job id lands (`streamApply.ts` returns early with no job id).
                    self.drop_workers(&mut out);
                    self.results.insert(job.to_owned());
                    self.cover(now, &mut out);
                }
            }
            "vault_cite" if data["snippets"].as_array().is_none_or(Vec::is_empty) => {}
            kind @ ("codegraph_context" | "vault_cite" | "command_blocked" | "auto_status" | "auto_halt" | "quality_gate" | "verifying" | "auto_verify" | "verification") => {
                let id = format!("rc-{kind}-{}", self.receipts);
                self.receipt(kind, &id, data, false, now, &mut out);
                if kind == "auto_halt" {
                    if let Some(chip) = halt_settle(data) {
                        self.chip(chip, now, &mut out);
                    }
                    if !self.ended {
                        self.end(now, "session.execution.succeeded", &mut out);
                    }
                }
            }
            "action_result" if data["auth_failure"].as_str().is_some_and(|m| !m.is_empty()) => {
                // `streamEventHandler.ts`: a card that carries an auth failure raises the row too.
                let id = data["id"].as_str().unwrap_or("").to_owned();
                let msg = data["auth_failure"].clone();
                let mut plain = frame.clone();
                plain["data"]["auth_failure"] = Value::Null;
                out.extend(self.frame(&plain, now));
                self.receipt("auth_failure", &format!("auth-{id}"), &json!({"message": msg, "id": id}), true, now, &mut out);
            }
            "action_result" => {
                // A call that ran before the app opened the chat: its card is in a stored reply.
                let owner = self.owners.remove(card_id(data));
                if owner.is_none() {
                    self.step(now, &mut out);
                }
                // A refused or repeated call has no `action_start`: its result opens the card.
                if owner.is_none() && !self.ended && !self.cards.contains(card_id(data)) && let Some(name) = data["kind"].as_str() {
                    self.close(&mut out);
                    let part = self.start_part(data);
                    out.push(self.ev("session.tool.called", json!({
                        "id": part, "name": tool_name(name), "input": tool_input(name, data),
                    })));
                }
                // `dropWorkerStreamBubbles`: a sync swarm that ends drops each worker bubble.
                if data["kind"] == "run_swarm" {
                    self.drop_workers(&mut out);
                }
                let failed = data["error"].is_string() || data["ok"] == false;
                let output = tool_output(data);
                let part = self.parts.get(card_id(data)).cloned().unwrap_or_else(|| card_id(data).to_owned());
                // The call is done, also when it had no start: a steer does not take its card away.
                self.preps.retain(|_, p| *p != part);
                let mut body = json!({
                    "id": part,
                    "metadata": tool_metadata(data),
                    "content": [{"type": "text", "text": output}],
                });
                if failed {
                    body["error"] = data["error"].clone();
                }
                let mut done = self.ev(if failed { "session.tool.failed" } else { "session.tool.success" }, body);
                if let Some(message) = owner {
                    done.1["assistantMessageID"] = message.into();
                }
                out.push(done);
            }
            "message" if data["role"] == "assistant" => {
                // `finalizePilotMessage` drops the worker bubbles before the pilot's own text.
                self.drop_workers(&mut out);
                // The settled answer: the full text replaces what the deltas built.
                let text = data["text"].as_str().unwrap_or("");
                if self.settle_stream_text(text, &mut out) {
                    return out;
                }
                if self.open != Open::Text {
                    // An exact copy of a text of this turn is a no-op, also after a tool.
                    if self.said.contains(text.trim()) {
                        return out;
                    }
                    self.part(Open::Text, now, &mut out);
                }
                self.text_buf = text.to_owned();
                self.close(&mut out);
            }
            "compacting" => {
                // `setCompactingStatus(d.message || "Summarizing chat context")`.
                // A second "compacting" frame of the same pass keeps the first text.
                if !self.compacting {
                    let text = data["message"].as_str().filter(|m| !m.is_empty()).unwrap_or(COMPACTING);
                    let id = compaction_id(&self.session, now, self.compactions);
                    self.compactions += 1;
                    self.compacting = true;
                    for (ty, body) in compaction_start(&self.session, &id, &json!({"compacting": text})) {
                        out.push(self.ev(ty, body));
                    }
                }
            }
            "compaction" => {
                let running = std::mem::take(&mut self.compacting);
                let id = compaction_id(&self.session, now, self.compactions);
                self.compactions += 1;
                for (ty, body) in compaction_end(&self.session, &id, &compaction_row(data), running) {
                    out.push(self.ev(ty, body));
                }
            }
            // An error or an interrupt sealed this turn: the `assistant_done` that follows must not
            // put its general text over the reason (React `turnSettledRef`). A provider EOF is
            // different: the client made that end itself, so the record of the backend replaces it.
            "assistant_done" if self.ended && self.terminal.as_ref().is_some_and(|t| t["cause"] != "provider_eof") => {}
            // The end of one Autopilot round: the run goes on until `auto_halt`.
            "assistant_done" if data["terminal"] == false => self.close(&mut out),
            "assistant_done" => {
                // `waitHintForAssistantDone`: a background swarm (not a local one) still runs.
                let live = self.pills.iter().any(|(_, d)| pill_status(d) == "running" && job_ids(d).iter().any(|j| !j.starts_with("local-swarm-") && !self.results.contains(j)));
                if let Some(chip) = done_settle(data, live) {
                    self.chip(chip, now, &mut out);
                }
                self.end(now, "session.execution.succeeded", &mut out);
            }
            "error" | "turn_error" => {
                let chip = error_settle(data);
                // `terminal: false`: the end of one Autopilot round. Its reason shows, and the
                // turn goes on until `auto_halt`.
                if data["terminal"] == false {
                    let (cause, state, text) = chip;
                    let id = format!("round-{}-{}", self.reply, self.receipts);
                    let row = json!({"type": "turn_terminal", "id": id, "cause": cause, "state": state, "text": text});
                    self.receipt("turn_terminal", &format!("term-{id}"), &row, false, now, &mut out);
                    return out;
                }
                self.chip(chip, now, &mut out);
                self.end(now, "session.execution.failed", &mut out);
            }
            "interrupted" => {
                self.chip(("interrupted", "interrupted", cause_copy("interrupted").to_owned()), now, &mut out);
                self.end(now, "session.execution.interrupted", &mut out);
            }
            _ => {}
        }
        out
    }

    /// Marks each done swarm pill whose jobs all have a result as `covered`: the part keeps its
    /// place and draws nothing, as React drops it.
    fn cover(&mut self, now: i64, out: &mut Vec<Event>) {
        let due: Vec<(String, Value)> = self
            .pills
            .iter()
            .filter(|(_, d)| d["covered"] != true && !matches!(pill_status(d), "running" | "waiting") && job_ids(d).iter().all(|j| self.results.contains(j)))
            .cloned()
            .collect();
        for (id, mut d) in due {
            d["covered"] = json!(true);
            if let Some(p) = self.pills.iter_mut().find(|(p, _)| *p == id) {
                p.1 = d.clone();
            }
            self.receipt("swarm_pending", &id, &d, false, now, out);
        }
    }

    /// The events that add receipt `kind` as part `id` with input `data`. `once`: a second frame
    /// with the same id adds nothing; otherwise it updates the part in place.
    fn receipt(&mut self, kind: &str, id: &str, data: &Value, once: bool, now: i64, out: &mut Vec<Event>) {
        if self.ended || (once && !self.approvals.insert(id.to_owned())) {
            return;
        }
        self.receipts += 1;
        self.step(now, out);
        self.close(out);
        let at = *self.receipt_at.entry(id.to_owned()).or_insert(now);
        let mut data = if data.is_object() { data.clone() } else { json!({}) };
        if data.get("ts").and_then(Value::as_i64).is_none() {
            data["ts"] = json!(at);
        }
        let part = receipt_part(kind, id, &data);
        out.push(self.ev("session.tool.called", json!({"id": id, "name": RECEIPT_TOOL, "input": part["state"]["input"]})));
        out.push(self.ev("session.tool.success", json!({
            "id": id, "metadata": {"output": ""}, "content": [{"type": "text", "text": ""}],
        })));
    }

    /// The events that end the reply as done, when the stream goes on with the next turn (a
    /// `queued_prompt` frame: the backend runs a queued prompt in the same stream).
    pub fn finish(&mut self, now: i64) -> Vec<Event> {
        let mut out = Vec::new();
        if !self.ended {
            self.end(now, "session.execution.succeeded", &mut out);
        }
        out
    }

    /// The events that settle a stream that stopped with no `assistant_done`. `stopped`: the user
    /// pressed Stop (`settleFromUserStop`, "Stopped."), else the stream closed with no end
    /// (`settleFromTransportEof`, provider EOF).
    pub fn abort(&mut self, now: i64, stopped: bool) -> Vec<Event> {
        let mut out = Vec::new();
        if !self.ended {
            let (cause, state) = match stopped {
                true => ("cancelled", "interrupted"),
                false => ("provider_eof", if self.answered() { "settled_incomplete" } else { "aborted" }),
            };
            self.chip((cause, state, cause_copy(cause).to_owned()), now, &mut out);
            self.end(now, "session.execution.interrupted", &mut out);
        }
        out
    }

    /// Does the turn have a text that is not blank (React `hasPartialAssistantAnswer`)?
    fn answered(&self) -> bool {
        let full = |t: &str| !t.trim().is_empty();
        full(&self.text_buf) || self.said.iter().any(|t| full(t)) || self.streams.iter().any(|s| s.text && full(&s.buf))
    }

    /// The turn end chip of this turn, when it has one: a `turn_terminal` display row.
    pub fn terminal(&self) -> Option<&Value> {
        self.terminal.as_ref()
    }

    /// `appendTurnTerminal`: the turn end chip, unless an unnamed dirty finish.
    fn chip(&mut self, (cause, state, text): (&str, &str, String), now: i64, out: &mut Vec<Event>) {
        let id = format!("live-{}", self.reply);
        let row = json!({"type": "turn_terminal", "id": id, "cause": cause, "state": state, "text": text.trim(), "_local": true});
        if text.trim().is_empty() || quiet_terminal(&row) {
            return;
        }
        self.receipt("turn_terminal", &format!("term-{id}"), &row, false, now, out);
        self.terminal = Some(row);
    }

    fn ev(&self, ty: &'static str, mut body: Value) -> Event {
        body["sessionID"] = self.session.clone().into();
        body["assistantMessageID"] = self.reply.clone().into();
        (ty, body)
    }

    fn step(&mut self, now: i64, out: &mut Vec<Event>) {
        if !self.started {
            self.started = true;
            out.push(self.ev("session.step.started", json!({"started": now, "model": model_ref(&self.model)})));
        }
    }

    fn part(&mut self, want: Open, now: i64, out: &mut Vec<Event>) {
        self.step(now, out);
        if self.open == want {
            return;
        }
        self.close(out);
        self.open = want;
        let (ty, ordinal) = match want {
            Open::Text => {
                self.texts += 1;
                self.text_buf.clear();
                ("session.text.started", self.texts - 1)
            }
            Open::Reasoning => {
                self.reasonings += 1;
                self.reasoning_buf.clear();
                ("session.reasoning.started", self.reasonings - 1)
            }
            Open::None => return,
        };
        out.push(self.ev(ty, json!({"ordinal": ordinal})));
    }

    /// Ends the open part with no stream id and each stream-id part: a tool fence.
    fn close(&mut self, out: &mut Vec<Event>) {
        self.close_plain(out);
        self.seal_streams("", true, out);
        self.streams.clear();
        self.last_stream = None;
    }

    /// Adds `delta` to the stream-id part of `id` (React `upsertStreamingThinking` and
    /// `appendStreamingTextToItems` with a `streamId`). Text never seals reasoning: the two
    /// channels stay open together.
    fn stream_delta(&mut self, text: bool, id: &str, channel: &str, delta: &str, now: i64, out: &mut Vec<Event>) {
        self.step(now, out);
        self.close_plain(out);
        // `channel === "answer"` seals the open progress parts of other ids.
        if text && channel == "answer" {
            let due: Vec<String> = self
                .streams
                .iter()
                .filter(|s| s.text && s.open && s.channel == "progress" && s.id != id)
                .map(|s| s.id.clone())
                .collect();
            for sid in due {
                self.seal_streams(&sid, false, out);
            }
            // A Thought whose item is done (`sealStreamById` set `streaming: false`) ends when
            // the answer starts: its time does not run on through the answer. A reasoning part
            // that still takes deltas stays open.
            let done: Vec<(usize, String)> = self
                .streams
                .iter_mut()
                .filter(|s| !s.text && !s.open && s.live)
                .map(|s| {
                    s.live = false;
                    (s.ordinal, s.buf.clone())
                })
                .collect();
            for (ordinal, buf) in done {
                out.push(self.ev("session.reasoning.ended", json!({"text": buf, "ordinal": ordinal})));
            }
        }
        // Text: only an open part of the same id (`findStreamingBubbleIdx`). Reasoning: the
        // part of the same id, else the newest reasoning part (a rotated output-item id).
        let found = if text {
            self.streams.iter().rposition(|s| s.text && s.open && s.id == id)
        } else {
            // A part that the kit already ended (`live` false) can not take more text: a new
            // reasoning part starts.
            self.streams
                .iter()
                .rposition(|s| !s.text && s.live && s.id == id)
                .or_else(|| self.streams.iter().rposition(|s| !s.text && s.live))
        };
        let at = match found {
            Some(i) => {
                let s = &mut self.streams[i];
                s.id = id.to_owned();
                // A sealed reasoning part is still live in the kit (its end event waits for
                // a fence), so the delta continues a running Thought.
                s.open = true;
                i
            }
            None => {
                let (ty, ordinal) = if text {
                    self.texts += 1;
                    ("session.text.started", self.texts - 1)
                } else {
                    self.reasonings += 1;
                    ("session.reasoning.started", self.reasonings - 1)
                };
                out.push(self.ev(ty, json!({"ordinal": ordinal})));
                self.streams.push(Stream { id: id.to_owned(), text, ordinal, channel: channel.to_owned(), buf: String::new(), open: true, live: true });
                self.last_stream = Some((text, ordinal));
                self.streams.len() - 1
            }
        };
        let s = &mut self.streams[at];
        s.buf.push_str(delta);
        let ordinal = s.ordinal;
        let ty = if text { "session.text.delta" } else { "session.reasoning.delta" };
        out.push(self.ev(ty, json!({"delta": delta, "ordinal": ordinal})));
    }

    /// Seals the stream-id parts of `id`, or every stream-id part when `id` is empty
    /// (`sealStreamById`, `sealOpenStreamSurfaces`).
    /// A text part ends at once. A reasoning part only stops: its end event goes out at a
    /// `fence` (a tool, the final answer, the end of the turn).
    fn seal_streams(&mut self, id: &str, fence: bool, out: &mut Vec<Event>) {
        let mut ended = Vec::new();
        for s in self.streams.iter_mut().filter(|s| id.is_empty() || s.id == id) {
            let end = if s.text { s.open } else { fence && s.live };
            s.open = false;
            if end {
                s.live = false;
                ended.push((s.text, s.ordinal, s.buf.clone()));
            }
        }
        for (text, ordinal, buf) in ended {
            if text && !buf.trim().is_empty() {
                self.said.insert(buf.trim().to_owned());
            }
            let ty = if text { "session.text.ended" } else { "session.reasoning.ended" };
            out.push(self.ev(ty, json!({"text": buf, "ordinal": ordinal})));
        }
    }

    /// The final assistant `message` of a turn with stream-id text (`finalizePilotMessage`):
    /// the full text replaces the newest open text part, else the sealed text part when no
    /// part came after it. Returns false when no stream-id text part takes it.
    fn settle_stream_text(&mut self, text: &str, out: &mut Vec<Event>) -> bool {
        let open = self.streams.iter().rposition(|s| s.text && s.open);
        let at = open.or_else(|| match self.last_stream {
            Some((true, k)) => self.streams.iter().position(|s| s.text && s.ordinal == k),
            _ => None,
        });
        let Some(i) = at else {
            // An exact copy of a sealed text part is a no-op (`prior === incoming`).
            let same = !text.trim().is_empty() && self.streams.iter().any(|s| s.text && s.buf.trim() == text.trim());
            if same {
                self.close(out);
            }
            return same;
        };
        if !text.is_empty() {
            self.streams[i].buf = text.to_owned();
        }
        if open.is_none() {
            // The part is sealed: its end event comes again with the full text.
            let (ordinal, buf) = (self.streams[i].ordinal, self.streams[i].buf.clone());
            self.said.insert(buf.trim().to_owned());
            out.push(self.ev("session.text.ended", json!({"text": buf, "ordinal": ordinal})));
        }
        self.close(out);
        true
    }

    /// Ends the open part with no stream id.
    fn close_plain(&mut self, out: &mut Vec<Event>) {
        if self.open == Open::Text && !self.text_buf.trim().is_empty() {
            self.said.insert(self.text_buf.trim().to_owned());
        }
        match std::mem::replace(&mut self.open, Open::None) {
            Open::Text => out.push(self.ev("session.text.ended", json!({
                "text": self.text_buf, "ordinal": self.texts - 1,
            }))),
            Open::Reasoning => out.push(self.ev("session.reasoning.ended", json!({
                "text": self.reasoning_buf, "ordinal": self.reasonings - 1,
            }))),
            Open::None => {}
        }
    }

    /// The wait hint the live line shows (React `waitHint`), while the turn runs.
    pub fn wait_hint(&self) -> Option<&str> {
        self.wait_hint.as_deref()
    }

    /// Whether the turn shows reasoning, a tool, a card in preparation or answer text (React
    /// `turnHasLiveProgressSignal`): before that, the live line waits on the model.
    pub fn has_signal(&self) -> bool {
        self.signal
    }

    /// Sets the wait hint that the app makes itself ("Still working…", "Looking…"). `None` or
    /// blank text clears it.
    pub fn set_wait_hint(&mut self, hint: Option<String>) {
        self.wait_hint = hint.filter(|h| !h.trim().is_empty());
    }

    /// The events that drop the worker text of the turn (`dropWorkerStreamBubbles`).
    fn drop_workers(&mut self, out: &mut Vec<Event>) {
        if let Some((first, _)) = std::mem::take(&mut self.workers).first() {
            self.drop_part(&worker_part_id(first), out);
        }
    }

    /// A row leaves the chat: a worker part that is gone shows nothing.
    fn drop_part(&self, id: &str, out: &mut Vec<Event>) {
        out.push(self.ev("session.tool.called", json!({"id": id, "name": WORKER_TOOL, "input": {"gone": true}})));
        out.push(self.ev("session.tool.success", json!({
            "id": id, "metadata": {"output": ""}, "content": [{"type": "text", "text": ""}],
        })));
    }

    fn end(&mut self, now: i64, ty: &'static str, out: &mut Vec<Event>) {
        // The turn settles: no worker bubble stays, and only the provider failure hint of a
        // failed turn stays on the line (`paintTurnSettle`).
        self.drop_workers(out);
        if !(ty == "session.execution.failed" && self.wait_hint.as_deref().is_some_and(wait::is_provider_failure)) {
            self.wait_hint = None;
        }
        self.close(out);
        if self.started {
            out.push(self.ev("session.step.ended", json!({})));
        }
        out.push(self.ev(ty, json!({"time": now})));
        self.ended = true;
    }
}

/// The status text of a running pass when the `compacting` frame has none (`streamEventHandler.ts`).
pub const COMPACTING: &str = "Summarizing chat context";

/// The id of the compaction number `n` of a turn of `session` at `now`.
fn compaction_id(session: &str, now: i64, n: usize) -> String {
    format!("msg_{session}_cmp_{now}_{n}")
}

fn string_list(v: &Value) -> Option<Value> {
    let list: Vec<Value> = v.as_array()?.iter().map(|x| Value::String(x.as_str().map_or_else(|| x.to_string(), str::to_owned))).collect();
    (!list.is_empty()).then_some(Value::Array(list))
}

fn trimmed(v: &Value) -> Option<String> {
    v.as_str().map(str::trim).filter(|s| !s.is_empty()).map(str::to_owned)
}

/// The Marionette compaction row of a `compaction` frame or a Compact now reply, as React
/// `appendCompaction` (`streamApply.ts`) builds its item: `before` and `after` tokens, and only
/// the fields that React keeps (`aborted`, `reason`, `message`, `mode`, `aged_results`, `kept`,
/// `dropped`, `handles`, `story`).
pub fn compaction_row(d: &Value) -> Value {
    let aborted = d["aborted"].as_bool().unwrap_or(false);
    let mut row = json!({
        "before_tokens": d["before_tokens"].as_f64().unwrap_or(0.0),
        "after_tokens": d["after_tokens"].as_f64().unwrap_or(0.0),
    });
    let mode = trimmed(&d["mode"]).filter(|m| matches!(m.as_str(), "extractive" | "llm" | "tool_result_aging"));
    let reason = trimmed(&d["reason"]);
    let message = if aborted { Some(compaction_abort_label(trimmed(&d["message"]), reason.as_deref())) } else { trimmed(&d["message"]) };
    if aborted {
        row["aborted"] = true.into();
    }
    if let Some(r) = reason {
        row["reason"] = r.into();
    }
    if let Some(m) = message {
        row["message"] = m.into();
    }
    let aged = d["aged_results"].as_f64().filter(|n| *n > 0.0 && mode.as_deref() == Some("tool_result_aging"));
    if let Some(m) = mode {
        row["mode"] = m.into();
    }
    if let Some(n) = aged {
        row["aged_results"] = (n.floor() as u64).into();
    }
    for key in ["kept", "dropped", "handles", "story"] {
        if let Some(list) = string_list(&d[key]) {
            row[key] = list;
        }
    }
    row
}

/// React `compactionAbortLabel`: the message, else the reason, else a plain label.
fn compaction_abort_label(message: Option<String>, reason: Option<&str>) -> String {
    match (message, reason) {
        (Some(m), _) => m,
        (None, Some(r)) => format!("Context compaction aborted ({r})"),
        (None, None) => "Context compaction aborted".to_owned(),
    }
}

/// The events that add running compaction `id` with the state `running` (JSON in its summary:
/// `{"compacting": text}` for a stream pass, `{"manual": true}` for Compact now).
pub fn compaction_start(session: &str, id: &str, running: &Value) -> Vec<Event> {
    vec![
        ("session.compaction.started", json!({"sessionID": session, "inputID": id})),
        ("session.compaction.delta", json!({"sessionID": session, "text": running.to_string()})),
    ]
}

/// The events that settle the running compaction with Marionette row `row`
/// ([`compaction_row`]), or that add it as compaction `id` when none runs. A done row keeps its
/// JSON in the summary. An aborted row keeps it in the error message (type `marionette`).
pub fn compaction_end(session: &str, id: &str, row: &Value, running: bool) -> Vec<Event> {
    let mut out = Vec::new();
    if !running {
        out.push(("session.compaction.started", json!({"sessionID": session, "inputID": id})));
    }
    if row["aborted"] == true {
        out.push(("session.compaction.failed", json!({"sessionID": session, "error": {"type": "marionette", "message": row.to_string()}})));
    } else {
        out.push(("session.compaction.ended", json!({"sessionID": session, "text": row.to_string()})));
    }
    out
}

/// React `COMPACT_REASON_MESSAGES` (`composerSend.ts`).
fn compact_reason_message(reason: &str) -> Option<&'static str> {
    Some(match reason {
        "no_compactable_history" => "Nothing to compact: the recent turn is already compact",
        "summary_rejected" => "Compaction summary rejected: history unchanged",
        "below_min_compactable" => "Not enough history to compact yet",
        "archive_failed" => "Compaction could not archive the old history: history unchanged",
        _ => return None,
    })
}

/// The row of a Compact now reply: React `appendCompactResult` for a reply, and
/// `appendCompactFailure` for an error (`composerSend.ts`). `reason` is the `reason` field of the
/// failed reply: the error text of the backend can name more than one.
pub fn compact_reply_row(reply: &Result<Value, String>, reason: Option<&str>) -> Value {
    match reply {
        Ok(v) => {
            let mut d = json!({"before_tokens": v["before_tokens"], "after_tokens": v["after_tokens"], "mode": v["mode"]});
            for key in ["kept", "dropped", "handles", "story"] {
                d[key] = v[key].clone();
            }
            compaction_row(&d)
        }
        Err(_) => {
            let message = reason.and_then(compact_reason_message).unwrap_or("Compaction failed. Please try again.");
            compaction_row(&json!({"aborted": true, "reason": reason, "message": message}))
        }
    }
}

/// The kind of the plan tool (React `PLAN_TOOL_KIND`). Its calls are not transcript rows.
const PLAN_TOOL_KIND: &str = "todo";

/// The part id of the worker text of a swarm whose first worker is `worker`.
fn worker_part_id(worker: &str) -> String {
    format!("worker-{worker}")
}

/// The card ids of stored rows, for [`Turn::with_cards`].
pub fn card_ids(rows: &[Value]) -> impl Iterator<Item = String> + '_ {
    rows.iter().filter(|r| r["type"] == "card").map(|r| card_id(r).to_owned())
}

/// The id of a tool card: unique in the session, where the call id of the provider is not.
fn card_id(data: &Value) -> &str {
    data["id"].as_str().filter(|id| !id.is_empty()).or(data["call_id"].as_str()).unwrap_or("")
}

/// The preparation key of a call that came with its kind only.
fn kind_prep(kind: &str) -> String {
    format!("tool-prep:{kind}")
}

fn call_id(data: &Value) -> String {
    data["call_id"].as_str().or(data["id"].as_str()).unwrap_or("").to_owned()
}

/// Parses the `data:` lines of an SSE body into frames. Comment lines and blank data are skipped.
pub fn sse_frames(body: &str) -> Vec<Value> {
    body.lines()
        .filter_map(|l| l.strip_prefix("data:"))
        .filter_map(|d| serde_json::from_str(d.trim()).ok())
        .collect()
}
