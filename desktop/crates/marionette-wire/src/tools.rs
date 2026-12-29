//! Marionette tool names and arguments, in the shapes the OpenCode timeline draws.

use serde_json::{Value, json};

/// The OpenCode tool name for Marionette tool `kind`. The timeline has a row design for each
/// OpenCode name; a name it does not know gets the generic tool row.
pub fn tool_name(kind: &str) -> &str {
    match kind {
        "read_file" => "read",
        "list_dir" | "list_files" => "list",
        "search_files" => "grep",
        "glob_files" => "glob",
        "run_command" | "run_command_batch" => "bash",
        "edit_file" | "hash_edit" => "edit",
        "write_file" => "write",
        "web_fetch" => "webfetch",
        "web_search" => "websearch",
        "todo" => "todowrite",
        other => other,
    }
}

/// The OpenCode tool input for a Marionette card or `action_start` frame. Marionette puts the
/// main argument in `goal`; the OpenCode row reads it from a named field.
pub fn tool_input(kind: &str, row: &Value) -> Value {
    let goal = row["goal"].as_str().unwrap_or("");
    let mut input = match tool_name(kind) {
        "read" | "edit" | "write" => json!({"filePath": goal}),
        "list" => json!({"path": goal}),
        "grep" | "glob" => json!({"pattern": goal}),
        // The code of a Python cell shows in the console of its row, as a command does.
        // `description`: what the model wrote about the command.
        "bash" | "run_ipython" => json!({"command": goal, "description": row["note"].as_str().unwrap_or("")}),
        "webfetch" => json!({"url": goal}),
        "websearch" => json!({"query": goal}),
        _ => json!({"description": goal}),
    };
    // The folder of the call, which its opened row shows.
    if let Some(cwd) = row["cwd"].as_str().filter(|c| !c.is_empty()) {
        input[CWD_KEY] = cwd.into();
    }
    input
}

/// The input key of the folder of a call.
pub const CWD_KEY: &str = "mn_cwd";

/// The metadata key of the line diff of an agent file write (React `parseEditDiff` of
/// `result.diff`). `session_view_next::edit_diff` reads it.
pub const DIFF_KEY: &str = "mn_diff";

/// The `diff` of action result `result` as React `parseEditDiff` reads it: `added` and `removed`
/// must be numbers, `patch` is a string or empty, `truncated` is true only when it is `true`.
/// Anything else is no diff.
pub fn edit_diff(result: &Value) -> Option<Value> {
    let d = result.get("diff").filter(|d| d.is_object())?;
    let (added, removed) = (d["added"].as_f64()?, d["removed"].as_f64()?);
    Some(json!({
        "added": added,
        "removed": removed,
        "patch": d["patch"].as_str().unwrap_or(""),
        "truncated": d["truncated"] == true,
    }))
}

/// The tool metadata of result `result`: the shown output, and the line diff when it has one.
pub fn tool_metadata(result: &Value) -> Value {
    let mut meta = json!({"output": tool_output(result)});
    if let Some(d) = edit_diff(result) {
        meta[DIFF_KEY] = d;
    }
    let card = card_facts(result);
    if card.as_object().is_some_and(|c| !c.is_empty()) {
        meta[CARD_KEY] = card;
    }
    meta
}

/// The metadata key of the facts that the opened row of a call shows (React `ActionCard`).
/// `session_view_next::mn::tool_card` reads it.
pub const CARD_KEY: &str = "mn_card";

/// The start of the error of a call that a guard refused: the call did not run (React
/// `isGateSuppressed`).
pub const SUPPRESSED: &str = "(SUPPRESSED";

/// What React `ActionCard` reads of `card.result`. A field that the result does not have stays
/// out, so an old transcript gives what it has.
fn card_facts(result: &Value) -> Value {
    let mut out = serde_json::Map::new();
    let text = |k: &str| result[k].as_str().map(str::trim_end).filter(|t| !t.trim().is_empty());
    let mut put = |k: &str, v: Option<Value>| {
        if let Some(v) = v {
            out.insert(k.into(), v);
        }
    };
    put("error", text("error").map(Into::into));
    put("exit", result["exit_code"].as_i64().map(Into::into));
    put("ms", result["duration_ms"].as_f64().map(|ms| json!(ms.round() as i64)));
    put("output", text("output").or(text("output_preview")).map(Into::into));
    put("spill", text("spill_uri").map(Into::into));
    put("chars", result["output_chars"].as_u64().filter(|n| *n > 0).map(Into::into));
    put("job", text("job_id").map(Into::into));
    // `Array.isArray(result.types)` first, else the ack of a call that only started work.
    match result["types"].as_array() {
        Some(types) => {
            let names: Vec<&str> = types.iter().filter_map(Value::as_str).collect();
            put("found", Some(format!("{} artifacts \u{b7} {}", result["num"].as_u64().unwrap_or(0), names.join(", ")).into()));
        }
        None => put("status", text("message").or(text("status")).map(Into::into)),
    }
    let artifacts: Vec<Value> = result["artifacts"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|a| json!({"type": a["type"].as_str().unwrap_or(""), "headline": a["headline"].as_str().unwrap_or("")}))
        .collect();
    put("artifacts", (!artifacts.is_empty()).then_some(Value::Array(artifacts)));
    Value::Object(out)
}

/// The text a tool result shows: its artifact headlines, one on each line, or its error.
pub fn tool_output(result: &Value) -> String {
    if let Some(err) = result["error"].as_str() {
        return err.to_owned();
    }
    let lines: Vec<&str> = result["artifacts"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|a| a["headline"].as_str().or(a["text"].as_str()))
        .collect();
    lines.join("\n")
}
