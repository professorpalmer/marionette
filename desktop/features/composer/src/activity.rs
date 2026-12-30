//! The activity rail above the queue (`ComposerActivityRail.tsx`): the tasks panel of one swarm
//! (`ComposerTasksPanel.tsx`, `lib/composerTasks.ts`) and the status stack of Puppetmaster and
//! command jobs (`ComposerStatusStack.tsx`, `composerStatusStackData.ts`).
//!
//! The jobs come from the host ([`crate::ComposerHost::activity_jobs`], React `metadataJobs`).
//! React keeps only the rows without `metadata_only` (`ComposerActivityRail.tsx:21`). Today
//! `metadataJobs` marks every row so (`lib/jobMetadataContext.tsx:155`, `:206`), so React draws
//! no rail. This port keeps the same filter, so it draws the same.

use crate::{ComposerHost, body, fast};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, BoardOp, ShellHost};
use rune::tok::TextStyle;
use rune::{Color, El, Icon, Shadow, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The open state of each group and of the tasks panel the user set: `{<key>: bool}`.
const OPEN: &str = "composer.activity_open";
/// The expanded task row.
const EXPANDED: &str = "composer.activity_task";
/// The ids of a stop in flight (`cancelling`).
const CANCELLING: &str = "composer.activity_cancelling";
/// `api.swarmCancel(id)`.
const CANCEL: &str = "/api/swarm/cancel";

const SWARM_SUCCESS_LINGER_MS: f64 = 4_000.0;
const SWARM_FAILURE_LINGER_MS: f64 = 12_000.0;
const COMMAND_SUCCESS_LINGER_MS: f64 = 4_000.0;
const COMMAND_FAILURE_LINGER_MS: f64 = 12_000.0;

fn norm(v: &Value) -> String {
    v.as_str().map(|s| s.trim().to_lowercase()).unwrap_or_default()
}

fn s_of(v: &Value) -> String {
    match v {
        Value::String(s) => s.trim().to_owned(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    }
}

// ---- `jobClassification.ts`, `jobScope.ts` --------------------------------------------------

pub fn is_wave_coordinator(job: &Value) -> bool {
    norm(&job["id"]).starts_with("local-wave-") || ["job_kind", "role", "adapter"].iter().any(|k| norm(&job[*k]) == "parallel_wave")
}

pub fn is_command_job(job: &Value) -> bool {
    let id = norm(&job["id"]);
    matches!(norm(&job["job_kind"]).as_str(), "run_command" | "run_command_batch") || id.starts_with("local-cmd-") || id.starts_with("local-cmdbatch-")
}

fn is_tracker_hire(job: &Value) -> bool {
    let id = s_of(&job["id"]);
    let low = id.to_lowercase();
    matches!(norm(&job["job_kind"]).as_str(), "run_swarm" | "run_implement") || id.starts_with("job_") || low.starts_with("local-swarm-") || low.starts_with("local-impl-")
}

/// `isSwarmTrackerJob`.
pub fn is_tracker_job(job: &Value) -> bool {
    if is_wave_coordinator(job) || is_command_job(job) {
        return false;
    }
    if is_tracker_hire(job) {
        return true;
    }
    let excluded = |k: &str| matches!(norm(&job[k]).as_str(), "command" | "command_batch" | "parallel_wave");
    !excluded("role") && !excluded("adapter")
}

/// `jobInActiveSession`.
fn in_session(job: &Value, sid: &str) -> bool {
    let own = s_of(&job["session_id"]);
    !own.is_empty() && !sid.trim().is_empty() && own == sid.trim()
}

// ---- `composerTasks.ts` ---------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TaskState {
    Pending,
    InProgress,
    Completed,
    Failed,
    Degraded,
}

/// `taskState`.
pub fn task_state(status: &Value) -> TaskState {
    let s = norm(status);
    if s.contains("fail") || s.contains("error") || s.contains("dead") {
        return TaskState::Failed;
    }
    if s.contains("timeout") || s.contains("timed_out") || s.contains("cancel") || s.contains("truncat") {
        return TaskState::Failed;
    }
    if s.contains("partial") || s.contains("degrad") {
        return TaskState::Degraded;
    }
    if s.contains("complete") || s.contains("done") || s == "ok" || s.contains("success") {
        return TaskState::Completed;
    }
    if s.contains("run") || s.contains("progress") || s.contains("active") {
        return TaskState::InProgress;
    }
    TaskState::Pending
}

#[derive(Clone, Debug, PartialEq)]
pub struct Task {
    pub id: String,
    pub content: String,
    pub state: TaskState,
    pub summary: Option<String>,
    pub detail: Option<String>,
}

const STEM_MAX: usize = 42;

fn one_line(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// `instructionStem`. Lengths count UTF-16 units in React; this counts chars.
fn stem(instruction: &str) -> String {
    let first = instruction.split('\n').map(str::trim).find(|l| !l.is_empty()).unwrap_or("");
    if !first.is_empty() && first.chars().count() <= STEM_MAX {
        return first.to_owned();
    }
    let one = one_line(instruction);
    if one.is_empty() {
        return String::new();
    }
    // `split(/(?<=[.!?])\s/)[0]`.
    let mut sentence = one.as_str();
    let b = one.as_bytes();
    for i in 1..b.len() {
        if matches!(b[i - 1], b'.' | b'!' | b'?') && b[i] == b' ' {
            sentence = &one[..i];
            break;
        }
    }
    if sentence.chars().count() <= STEM_MAX {
        return sentence.to_owned();
    }
    let cut: String = sentence.chars().take(STEM_MAX).collect();
    let at = cut.rfind(' ').map(|b| cut[..b].chars().count());
    let head: String = match at {
        Some(n) if n > 16 => cut.chars().take(n).collect(),
        _ => cut,
    };
    format!("{}…", head.trim_end())
}

fn failed_artifact(a: &Value) -> bool {
    let result = norm(&a["result"]);
    let failure = match &a["failure"] {
        Value::Null | Value::Bool(false) => false,
        Value::String(s) => !s.is_empty(),
        Value::Number(n) => n.as_f64() != Some(0.0),
        _ => true,
    };
    failure || matches!(result.as_str(), "failed" | "blocked" | "error" | "degraded") || norm(&a["type"]) == "error"
}

fn wave_child_detail(task: &Value) -> String {
    let stage = s_of(&task["failure_stage"]);
    let mut reason = s_of(&task["failure_reason"]);
    if reason.is_empty() {
        reason = s_of(&task["error"]);
    }
    if !stage.is_empty() && !reason.is_empty() && reason.to_lowercase() != stage.to_lowercase() {
        return format!("{stage}: {reason}");
    }
    if reason.is_empty() { stage } else { reason }
}

/// `buildComposerTasks`.
pub fn build_tasks(job: &Value) -> Vec<Task> {
    let empty = Vec::new();
    let rows = job["tasks"].as_array().unwrap_or(&empty);
    let arts = job["artifacts"].as_array().unwrap_or(&empty);
    let receipt: std::collections::HashMap<String, String> = job["terminal_receipt"]["children"]
        .as_array()
        .map(|a| a.iter().filter_map(|c| Some((s_of(&c["id"]), s_of(&c["status"]))).filter(|(i, s)| !i.is_empty() && !s.is_empty())).collect())
        .unwrap_or_default();
    let briefs: std::collections::HashSet<String> = rows.iter().map(|t| one_line(t["instruction"].as_str().unwrap_or_default())).filter(|b| !b.is_empty()).collect();
    let shared = briefs.len() == 1 && rows.len() > 1;
    rows.iter()
        .enumerate()
        .map(|(i, t)| {
            let tid = s_of(&t["id"]);
            let mut state = match receipt.get(&tid) {
                Some(st) => task_state(&json!(st)),
                None => task_state(&t["status"]),
            };
            if state == TaskState::Completed && arts.iter().any(|a| s_of(&a["task_id"]) == tid && failed_artifact(a)) {
                state = TaskState::Degraded;
            }
            let role = one_line(&t["role"].as_str().unwrap_or_default().replace(['-', '_'], " "));
            let raw = t["instruction"].as_str().unwrap_or_default();
            let instruction = one_line(raw);
            let st = stem(raw);
            let content = if !role.is_empty() {
                role
            } else if !st.is_empty() {
                st.clone()
            } else if !tid.is_empty() {
                tid.clone()
            } else {
                "Task".into()
            };
            let summary = (!shared && !st.is_empty() && st != content).then(|| st.clone());
            let brief = (!instruction.is_empty() && instruction != st).then_some(instruction);
            let failure = wave_child_detail(t);
            let detail = if failure.is_empty() { brief } else { Some(failure) };
            let id = if tid.is_empty() { format!("{}-{i}", Some(s_of(&job["id"])).filter(|s| !s.is_empty()).unwrap_or_else(|| "job".into())) } else { tid };
            Task { id, content, state, summary, detail }
        })
        .collect()
}

fn remain_visible(tasks: &[Task]) -> bool {
    tasks.iter().any(|t| t.state != TaskState::Completed)
}

fn job_live(job: &Value) -> bool {
    match task_state(&job["status"]) {
        TaskState::Completed | TaskState::Failed | TaskState::Degraded => false,
        TaskState::InProgress | TaskState::Pending => true,
    }
}

fn job_rank(job: &Value) -> u8 {
    match task_state(&job["status"]) {
        TaskState::InProgress => 0,
        TaskState::Failed => 1,
        TaskState::Completed => 2,
        _ => 3,
    }
}

fn ranked<'a>(pool: &[&'a Value]) -> &'a Value {
    let stamp = |j: &Value| -> String {
        let u = s_of(&j["updated_at"]);
        if u.is_empty() { s_of(&j["created_at"]) } else { u }
    };
    let mut v = pool.to_vec();
    v.sort_by(|a, b| job_rank(a).cmp(&job_rank(b)).then_with(|| stamp(b).cmp(&stamp(a))));
    v[0]
}

/// `pickTaskSourceJob`.
pub fn task_source<'a>(jobs: &'a [Value], sid: &str) -> Option<&'a Value> {
    let in_s: Vec<&Value> = jobs.iter().filter(|j| in_session(j, sid)).collect();
    let remaining: Vec<&Value> = in_s.iter().copied().filter(|j| j["tasks"].as_array().is_some_and(|a| !a.is_empty()) && remain_visible(&build_tasks(j))).collect();
    if remaining.is_empty() {
        return None;
    }
    let live: Vec<&Value> = remaining.iter().copied().filter(|j| job_live(j)).collect();
    let live_waves: Vec<&Value> = live.iter().copied().filter(|j| is_wave_coordinator(j)).collect();
    if !live_waves.is_empty() {
        return Some(ranked(&live_waves));
    }
    if !live.is_empty() {
        return Some(ranked(&live));
    }
    if in_s.iter().any(|j| job_live(j) && !is_wave_coordinator(j)) {
        return None;
    }
    let waves: Vec<&Value> = remaining.iter().copied().filter(|j| is_wave_coordinator(j)).collect();
    Some(ranked(if waves.is_empty() { &remaining } else { &waves }))
}

/// `taskSourceJobIds`.
fn task_source_ids(job: Option<&Value>) -> std::collections::HashSet<String> {
    let Some(job) = job else { return Default::default() };
    let mut ids = vec![s_of(&job["id"])];
    for k in [&job["child_job_ids"], &job["terminal_receipt"]["child_job_ids"]] {
        if let Some(a) = k.as_array() {
            ids.extend(a.iter().map(s_of));
        }
    }
    ids.into_iter().filter(|i| !i.is_empty()).collect()
}

/// `waveHeaderText`.
pub fn wave_header(job: &Value) -> String {
    let children = job["terminal_receipt"]["children"].as_array().filter(|a| !a.is_empty());
    let empty = Vec::new();
    let rows = children.unwrap_or_else(|| job["tasks"].as_array().unwrap_or(&empty));
    let num = |k: &str| job[k].as_f64().filter(|n| *n != 0.0 && n.is_finite()).map(|n| n as i64);
    let total = num("child_count").or_else(|| num("task_count")).unwrap_or(rows.len() as i64);
    let (mut done, mut failed, mut applied) = (0, 0, 0);
    for r in rows {
        match task_state(&r["status"]) {
            TaskState::Completed => done += 1,
            TaskState::Failed => failed += 1,
            _ => {}
        }
        if !matches!(r["applied"], Value::Null | Value::Bool(false)) {
            applied += 1;
        }
    }
    let raw = s_of(&job["status"]);
    let status = if raw.is_empty() { "running".to_owned() } else { raw.to_lowercase().replace('_', " ") };
    let mut t = format!("Parallel wave — {status} {done}/{total} completed");
    if failed > 0 {
        t += &format!(" · {failed} failed");
    }
    if applied > 0 {
        t += &format!(" · {applied} patch{} applied", if applied == 1 { "" } else { "es" });
    }
    if job["review_required"] == true || job["terminal_receipt"]["review_required"] == true {
        t += " · review required";
    }
    t
}

// ---- `composerStatusStackData.ts` -----------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Swarm,
    Terminal,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RowState {
    Running,
    Done,
    Failed,
}

#[derive(Clone, Debug, PartialEq)]
pub struct StackRow {
    pub id: String,
    pub kind: Kind,
    pub label: String,
    pub state: RowState,
    pub updated_at: f64,
    pub command: Option<String>,
}

/// `normalizeState`.
fn normalize_state(status: &Value, empty: RowState) -> RowState {
    let s = norm(status);
    if s.is_empty() {
        return empty;
    }
    let timed_out = s.find("time").is_some_and(|i| {
        let rest = s[i + 4..].strip_prefix('d').unwrap_or(&s[i + 4..]);
        let rest = rest.strip_prefix(['-', '_', ' ']).unwrap_or(rest);
        rest.starts_with("out")
    });
    if ["fail", "error", "stall", "dead", "interrupt", "cancel", "truncat"].iter().any(|w| s.contains(w)) || timed_out {
        return RowState::Failed;
    }
    if ["run", "progress", "active", "pend", "queue"].iter().any(|w| s.contains(w)) {
        return RowState::Running;
    }
    if s.contains("complete") || s.contains("done") || s.contains("success") || s == "ok" || s.contains("finish") {
        return RowState::Done;
    }
    RowState::Running
}

/// `timestampMs`: seconds or ms numbers. A date string gives none (no date parser here).
fn timestamp_ms(v: &Value) -> Option<f64> {
    let n = v.as_f64().filter(|n| n.is_finite())?;
    Some(if n > 1e12 { n } else { n * 1000.0 })
}

fn accounting_owned(job: &Value) -> bool {
    match &job["accounting_owned"] {
        Value::Bool(b) => *b,
        _ => job["source"].as_str().filter(|s| !s.is_empty()).unwrap_or("harness").to_lowercase() != "cli",
    }
}

fn linger_allows(state: RowState, at: Option<f64>, now: f64, ok_ms: f64, fail_ms: f64) -> bool {
    if state != RowState::Running && at.is_none() {
        return false;
    }
    match (state, at) {
        (RowState::Done, Some(t)) if now - t > ok_ms => false,
        (RowState::Failed, Some(t)) if now - t > fail_ms => false,
        _ => true,
    }
}

fn updated(job: &Value) -> Option<f64> {
    let v = if job["updated_at"].is_null() { &job["created_at"] } else { &job["updated_at"] };
    timestamp_ms(v)
}

fn swarm_row(job: &Value, now: f64) -> Option<StackRow> {
    if !accounting_owned(job) || !is_tracker_job(job) {
        return None;
    }
    let state = normalize_state(&job["status"], RowState::Running);
    let at = updated(job);
    if !linger_allows(state, at, now, SWARM_SUCCESS_LINGER_MS, SWARM_FAILURE_LINGER_MS) {
        return None;
    }
    let id = s_of(&job["id"]);
    if id.is_empty() {
        return None;
    }
    let label = ["goal", "role", "id"].iter().map(|k| s_of(&job[*k])).find(|s| !s.is_empty()).unwrap_or_else(|| id.clone());
    Some(StackRow { id, kind: Kind::Swarm, label, state, updated_at: at.unwrap_or(now), command: None })
}

fn command_row(job: &Value, now: f64) -> Option<StackRow> {
    if !accounting_owned(job) || !is_command_job(job) {
        return None;
    }
    let state = normalize_state(&job["status"], RowState::Done);
    let at = updated(job);
    if !linger_allows(state, at, now, COMMAND_SUCCESS_LINGER_MS, COMMAND_FAILURE_LINGER_MS) {
        return None;
    }
    let id = s_of(&job["id"]);
    if id.is_empty() {
        return None;
    }
    let preview = s_of(&job["command_preview"]);
    let command = if preview.is_empty() { s_of(&job["goal"]) } else { preview };
    let label = Some(one_line(&command)).filter(|s| !s.is_empty()).or_else(|| Some(s_of(&job["role"])).filter(|s| !s.is_empty())).unwrap_or_else(|| id.clone());
    let command = if command.is_empty() { label.clone() } else { command };
    Some(StackRow { id, kind: Kind::Terminal, label, state, updated_at: at.unwrap_or(now), command: Some(command) })
}

/// `overlayExistingRow` (no `allowRunningOnDone`: the agent command index of React has no
/// source in this client, so no overlay comes from it).
fn overlay(existing: &mut StackRow, incoming: StackRow) {
    if incoming.state == RowState::Failed && existing.state != RowState::Failed
        || incoming.state == RowState::Done && existing.state == RowState::Running
    {
        existing.state = incoming.state;
        existing.updated_at = incoming.updated_at;
    }
    if incoming.command.as_deref().is_some_and(|c| !c.is_empty()) {
        existing.command = incoming.command;
    }
}

/// `buildComposerStatusStackRows`, without the task source rows (`ComposerStatusStack`).
pub fn stack_rows(jobs: &[Value], sid: &str, now_ms: f64) -> Vec<StackRow> {
    let mut rows: Vec<StackRow> = Vec::new();
    for job in jobs {
        if !sid.trim().is_empty() && !in_session(job, sid) {
            continue;
        }
        let Some(row) = swarm_row(job, now_ms).or_else(|| command_row(job, now_ms)) else { continue };
        if let Some(r) = rows.iter_mut().find(|r| r.id == row.id) {
            overlay(r, row);
            continue;
        }
        rows.push(row);
    }
    let rank = |s: RowState| match s {
        RowState::Running => 0,
        RowState::Failed => 1,
        RowState::Done => 2,
    };
    rows.sort_by(|a, b| {
        (a.kind != Kind::Swarm)
            .cmp(&(b.kind != Kind::Swarm))
            .then_with(|| rank(a.state).cmp(&rank(b.state)))
            .then_with(|| b.updated_at.partial_cmp(&a.updated_at).unwrap_or(std::cmp::Ordering::Equal))
    });
    rows
}

/// The jobs that the rail reads (`jobs.filter(job => !job.metadata_only)`).
pub fn body_jobs(jobs: Vec<Value>) -> Vec<Value> {
    jobs.into_iter().filter(|j| !matches!(j["metadata_only"], Value::Bool(true))).collect()
}

// ---- View -----------------------------------------------------------------------------------

static CHEVRON_DOWN: Icon = Icon {
    name: "lucide-chevron-down",
    view: 24.0,
    body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static CHEVRON_RIGHT: Icon = Icon {
    name: "lucide-chevron-right",
    view: 24.0,
    body: r#"<path d="m9 18 6-6-6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static LIST_CHECKS: Icon = Icon {
    name: "lucide-list-checks",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m3 17 2 2 4-4"/><path d="m3 7 2 2 4-4"/><path d="M13 6h8"/><path d="M13 12h8"/><path d="M13 18h8"/></g>"#,
};
static CHECK: Icon = Icon {
    name: "lucide-circle-check",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/></g>"#,
};
static X_CIRCLE: Icon = Icon {
    name: "lucide-circle-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/></g>"#,
};
static LOADER: Icon = Icon {
    name: "lucide-loader-circle",
    view: 24.0,
    body: r#"<path d="M21 12a9 9 0 1 1-6.219-8.56" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static ALERT: Icon = Icon {
    name: "lucide-triangle-alert",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></g>"#,
};
static CIRCLE: Icon = Icon {
    name: "lucide-circle",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="2"/>"#,
};

/// `text-ui-10.5 leading-4`.
const ROW_TYPE: TextStyle = tokens::ui(10.5, 400.0).lh(16.0);
const ROW_MEDIUM: TextStyle = tokens::ui(10.5, 500.0).lh(16.0);
const COUNT_TYPE: TextStyle = tokens::mono(10.5, 400.0).lh(16.0);
const NOTE_TYPE: TextStyle = tokens::ui(9.0, 400.0).lh(13.5);

fn opened<S: ShellHost>(s: &S, key: &str, default: bool) -> bool {
    s.shell().local(OPEN).and_then(|v| v[key].as_bool()).unwrap_or(default)
}

fn set_open<S: ShellHost>(s: &mut S, key: &str, on: bool) {
    let mut v = s.shell().local(OPEN).filter(|v| v.is_object()).cloned().unwrap_or_else(|| json!({}));
    v[key] = json!(on);
    s.act(Action::Local(OPEN.into(), v));
}

fn cancelling<S: ShellHost>(s: &S) -> Vec<String> {
    s.shell().local(CANCELLING).and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default()
}

/// `onCancel(ids)`: one `POST /api/swarm/cancel {job_id}` for each id. The ids stay marked
/// while the posts run.
fn cancel<S: ShellHost>(s: &mut S, ids: &[String]) {
    let mut marked = cancelling(s);
    for id in ids {
        if !marked.contains(id) {
            marked.push(id.clone());
        }
    }
    s.act(Action::Local(CANCELLING.into(), json!(marked)));
    for id in ids {
        s.act(Action::PostOnly { path: CANCEL.into(), body: json!({"job_id": id}) });
    }
}

fn hover_row(b: El) -> El {
    b.hover(colors().panel.alpha(0.25)).motion(fast()).cursor(rune::Cursor::Pointer)
}

fn x_button<S: ShellHost>(key: String, label: &str, ids: Vec<String>) -> El {
    let c = colors();
    row()
        .key(key)
        .role("button")
        .label(label.to_owned())
        .help(label.to_owned())
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent)
        .cursor(rune::Cursor::Pointer)
        .child(icon(&crate::queue::X, 11.0).color(c.faint.alpha(0.5)))
        .on_press(move |s: &mut S, _: &mut Tx| cancel(s, &ids))
}

fn state_icon(state: RowState) -> El {
    let c = colors();
    match state {
        RowState::Running => icon(&LOADER, 11.0).color(c.faint),
        RowState::Failed => icon(&X_CIRCLE, 11.0).color(c.risk),
        RowState::Done => icon(&CHECK, 11.0).color(c.good),
    }
}

fn group<S: ComposerHost>(s: &S, kind: Kind, rows: &[StackRow], collapsed: bool) -> El {
    let c = colors();
    let name = if kind == Kind::Swarm { "Puppetmaster" } else { "Terminal" };
    let key = if kind == Kind::Swarm { "swarm" } else { "terminal" };
    let running: Vec<String> = rows.iter().filter(|r| r.state == RowState::Running).map(|r| r.id.clone()).collect();
    let open = opened(s, key, !collapsed && !running.is_empty());
    let stopping = cancelling(s);
    let head = hover_row(
        row()
            .key(format!("activity-{key}-head"))
            .role("button")
            .label(name)
            .grow(1.0)
            .min_w(0.0)
            .gap(tokens::rem(0.375))
            .px(tokens::rem(0.5))
            .py(tokens::rem(0.25))
            .center_y()
            .focusable(true)
            .child(icon(if open { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, 11.0).color(c.faint))
            .child(text(name).font(body(ROW_MEDIUM)).color(c.faint))
            .child(el().grow(1.0))
            .child(text(rows.len().to_string()).font(body(COUNT_TYPE)).color(c.muted))
            .on_press(move |s: &mut S, _: &mut Tx| set_open(s, key, !open)),
    );
    let stop_all = (kind == Kind::Terminal && !running.is_empty()).then(|| {
        if running.iter().all(|id| stopping.contains(id)) {
            text("cancelling...").font(body(NOTE_TYPE).italic()).color(c.risk.alpha(0.7)).px(tokens::rem(0.375))
        } else {
            x_button::<S>("activity-stop-all".into(), "Stop all commands", running.clone()).mr(tokens::rem(0.375))
        }
    });
    let mut out = col().key(format!("activity-{key}")).w_full().child(row().w_full().center_y().child(head).children(stop_all));
    if open {
        let mut list = col().key("rows").w_full().gap(tokens::rem(0.125)).px(tokens::rem(0.5)).pb(tokens::rem(0.375));
        for r in rows {
            let id = r.id.clone();
            let swarm = r.kind == Kind::Swarm;
            let open_label = if swarm { "Open swarm" } else { "Show in Processes" };
            let button = hover_row(
                row()
                    .key(format!("open-{}", r.id))
                    .role("button")
                    .label(format!("{open_label}: {}", r.label))
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(tokens::rem(0.375))
                    .px(tokens::rem(0.375))
                    .py(tokens::rem(0.25))
                    .radius(tokens::rem(0.375))
                    .center_y()
                    .focusable(true)
                    .child(state_icon(r.state))
                    .child(text(r.label.clone()).font(body(ROW_TYPE)).color(c.txt).nowrap().truncate().min_w(0.0).shrink().grow(1.0))
                    .child(icon(&CHEVRON_RIGHT, 11.0).color(c.faint))
                    .on_press(move |s: &mut S, _: &mut Tx| {
                        if swarm {
                            s.act(Action::Local(marionette_ui::shell::OPEN_JOB.into(), json!(id)));
                            s.act(Action::Board(BoardOp::Open("swarm".into())));
                        } else {
                            s.act(Action::Board(BoardOp::Open("processes".into())));
                        }
                    }),
            );
            let local = r.id.starts_with("local-");
            let stop = ((!swarm || local) && r.state == RowState::Running).then(|| {
                if stopping.contains(&r.id) {
                    text("cancelling...").font(body(NOTE_TYPE).italic()).color(c.risk.alpha(0.7)).px(tokens::rem(0.25))
                } else {
                    x_button::<S>(format!("stop-{}", r.id), if swarm { "Stop job" } else { "Stop command" }, vec![r.id.clone()])
                }
            });
            list = list.child(row().key(format!("row-{}", r.id)).w_full().gap(tokens::rem(0.125)).center_y().child(button).children(stop));
        }
        out = out.child(list);
    }
    out
}

fn task_icon(state: TaskState) -> El {
    let c = colors();
    match state {
        TaskState::Completed => icon(&CHECK, 11.0).color(c.good),
        TaskState::Degraded => icon(&ALERT, 11.0).color(c.warn),
        TaskState::Failed => icon(&X_CIRCLE, 11.0).color(c.risk),
        TaskState::InProgress => icon(&LOADER, 11.0).color(c.accent),
        TaskState::Pending => icon(&CIRCLE, 11.0).color(c.faint),
    }
}

fn tasks_panel<S: ComposerHost>(s: &S, job: &Value) -> El {
    let c = colors();
    let tasks = build_tasks(job);
    let live = tasks.iter().any(|t| t.state == TaskState::InProgress);
    let open = opened(s, "tasks", live);
    let wave = is_wave_coordinator(job);
    let (header, tone) = if wave {
        let st = norm(&job["status"]);
        let tone = if st.contains("fail") || st.contains("timed") {
            c.risk
        } else if st == "partial" {
            c.warn
        } else if st.contains("complete") {
            c.good
        } else {
            c.txt
        };
        (wave_header(job), tone)
    } else {
        let done = tasks.iter().filter(|t| matches!(t.state, TaskState::Completed | TaskState::Degraded)).count();
        (format!("Tasks {done}/{}", tasks.len()), c.txt)
    };
    let expanded = s.shell().local(EXPANDED).and_then(Value::as_str).map(str::to_owned);
    let head = hover_row(
        row()
            .key("activity-tasks-head")
            .role("button")
            .label(header.clone())
            .w_full()
            .gap(tokens::rem(0.375))
            .px(tokens::rem(0.625))
            .py(tokens::rem(0.375))
            .center_y()
            .focusable(true)
            .child(icon(if open { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, 11.0).color(c.faint))
            .child(icon(&LIST_CHECKS, 11.0).color(c.faint))
            .child(text(header).font(body(ROW_MEDIUM)).color(tone))
            .on_press(move |s: &mut S, _: &mut Tx| set_open(s, "tasks", !open)),
    );
    let mut out = col().key("activity-tasks").w_full().child(head);
    if open {
        let mut list = col().key("tasks").w_full().gap(tokens::rem(0.125)).px(tokens::rem(0.5)).pb(tokens::rem(0.375));
        for t in tasks {
            let is_open = expanded.as_deref() == Some(t.id.as_str());
            let can = t.detail.is_some() || t.summary.is_some();
            let id = t.id.clone();
            let mut words = col().min_w(0.0).grow(1.0).child(text(t.content.clone()).font(body(ROW_TYPE)).color(if t.state == TaskState::Pending { c.faint } else { c.txt }).wrap());
            if !is_open && let Some(sum) = &t.summary {
                words = words.child(text(sum.clone()).font(body(ROW_TYPE)).color(c.faint).nowrap().truncate());
            }
            if is_open && let Some(d) = t.detail.clone().or(t.summary.clone()) {
                words = words.child(text(d).font(body(ROW_TYPE)).color(c.faint).wrap_anywhere().mt(tokens::rem(0.125)));
            }
            list = list.child(
                hover_row(
                    row()
                        .key(format!("task-{}", t.id))
                        .role("button")
                        .label(t.content.clone())
                        .w_full()
                        .gap(tokens::rem(0.375))
                        .px(tokens::rem(0.375))
                        .py(tokens::rem(0.25))
                        .radius(tokens::rem(0.375))
                        .focusable(true)
                        .child(row().mt(tokens::rem(0.125)).child(task_icon(t.state)))
                        .child(words),
                )
                .on_press(move |s: &mut S, _: &mut Tx| {
                    if can {
                        let next = if is_open { Value::Null } else { json!(id) };
                        s.act(Action::Local(EXPANDED.into(), next));
                    }
                }),
            );
        }
        out = out.child(list);
    }
    out
}

/// The rail, or none when it has nothing to show.
pub fn view<S: ComposerHost>(s: &S) -> Option<El> {
    let jobs = body_jobs(s.activity_jobs());
    if jobs.is_empty() {
        return None;
    }
    let sid = s.shell().active.clone().unwrap_or_default();
    let now = s.shell().now * 1000.0;
    let source = task_source(&jobs, &sid);
    let source_ids = task_source_ids(source);
    let rows: Vec<StackRow> = stack_rows(&jobs, &sid, now).into_iter().filter(|r| r.kind != Kind::Swarm || !source_ids.contains(&r.id)).collect();
    if source.is_none() && rows.is_empty() {
        return None;
    }
    let mut groups: Vec<(Kind, Vec<StackRow>)> = Vec::new();
    for r in rows {
        match groups.last_mut() {
            Some((k, list)) if *k == r.kind => list.push(r),
            _ => groups.push((r.kind, vec![r])),
        }
    }
    // The 1 s clock while a finished row lingers.
    let ticking = groups.iter().any(|(_, l)| l.iter().any(|r| r.state != RowState::Running));
    let tick = ticking.then(|| {
        el().key(format!("activity-tick-{}", s.shell().now.floor() as i64)).size(0.0, 0.0).a11y_hidden().on_mount(|_: &mut S, tx: &mut Tx| tx.wake_after(std::time::Duration::from_secs(1)))
    });
    let c = colors();
    let collapse_terminal = source.is_some();
    let stack = (!groups.is_empty()).then(|| col().key("activity-stack").w_full().gap(tokens::rem(0.125)).children(groups.iter().map(|(k, l)| group(s, *k, l, *k == Kind::Terminal && collapse_terminal))));
    // `bg-panel2/80 border border-edge rounded-2xl shadow-lg shadow-black/20 mb-1`.
    let radius = tokens::rem(1.0);
    Some(
        col()
            .key("composer-activity-rail")
            .w_full()
            .max_w(crate::card_max_w())
            .mb(tokens::rem(0.25))
            .padding(tokens::rem(0.125) + 1.0)
            .gap(tokens::rem(0.125))
            .radius(radius)
            .fill(c.panel2.alpha(0.8))
            .border(1.0, c.edge)
            .box_shadow(Shadow { y: 10.0, blur: 15.0, spread: -3.0, color: Color::BLACK.alpha(0.2), ..Shadow::default() })
            .box_shadow(Shadow { y: 4.0, blur: 6.0, spread: -4.0, color: Color::BLACK.alpha(0.2), ..Shadow::default() })
            .clip_rounded(radius)
            .children(source.map(|j| tasks_panel(s, j)))
            .children(stack)
            .children(tick),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn metadata_only_rows_draw_nothing() {
        let jobs = vec![json!({"id": "job_1", "metadata_only": true, "session_id": "s1", "status": "running"})];
        assert!(body_jobs(jobs).is_empty());
    }

    #[test]
    fn stack_groups_swarm_first_and_lingers_finished_rows() {
        let now = 100_000.0;
        let jobs = vec![
            json!({"id": "local-cmd-1", "job_kind": "run_command", "session_id": "s1", "status": "running", "command_preview": "cargo  test", "updated_at": 99.0}),
            json!({"id": "job_a", "session_id": "s1", "status": "running", "goal": "audit", "updated_at": 99.0}),
            json!({"id": "job_b", "session_id": "s1", "status": "completed", "goal": "old", "updated_at": 90.0}),
            json!({"id": "job_c", "session_id": "s2", "status": "running", "goal": "other"}),
            json!({"id": "job_d", "session_id": "s1", "status": "failed", "goal": "bad", "updated_at": 95.0}),
            json!({"id": "local-wave-1", "session_id": "s1", "status": "running"}),
        ];
        let rows = stack_rows(&jobs, "s1", now);
        let ids: Vec<&str> = rows.iter().map(|r| r.id.as_str()).collect();
        // job_b ended 10 s ago (over 4 s); job_d failed 5 s ago (under 12 s); the wave parent hides.
        assert_eq!(ids, vec!["job_a", "job_d", "local-cmd-1"]);
        assert_eq!(rows[2].label, "cargo test");
        assert_eq!(rows[2].kind, Kind::Terminal);
    }

    #[test]
    fn timed_out_and_blank_command_status() {
        assert_eq!(normalize_state(&json!("timed-out"), RowState::Running), RowState::Failed);
        assert_eq!(normalize_state(&json!("timeout"), RowState::Running), RowState::Failed);
        assert_eq!(normalize_state(&json!(""), RowState::Done), RowState::Done);
        assert_eq!(normalize_state(&json!("weird"), RowState::Done), RowState::Running);
    }

    #[test]
    fn task_source_prefers_a_live_wave() {
        let tasks = json!([{"id": "t1", "status": "running", "role": "build_ui"}, {"id": "t2", "status": "pending"}]);
        let jobs = vec![
            json!({"id": "job_1", "session_id": "s1", "status": "running", "tasks": tasks}),
            json!({"id": "local-wave-1", "session_id": "s1", "status": "running", "tasks": tasks}),
        ];
        assert_eq!(task_source(&jobs, "s1").map(|j| j["id"].as_str()), Some(Some("local-wave-1")));
        assert!(task_source(&jobs, "s2").is_none());
        let t = build_tasks(&jobs[0]);
        assert_eq!(t[0].content, "build ui");
        assert_eq!(t[0].state, TaskState::InProgress);
        assert_eq!(t[1].content, "t2");
    }

    #[test]
    fn a_completed_task_with_a_failed_artifact_is_degraded() {
        let job = json!({"id": "j", "tasks": [{"id": "t1", "status": "completed"}], "artifacts": [{"task_id": "t1", "result": "blocked"}]});
        assert_eq!(build_tasks(&job)[0].state, TaskState::Degraded);
    }

    #[test]
    fn wave_header_counts() {
        let job = json!({"id": "local-wave-1", "status": "running", "child_count": 3, "tasks": [{"status": "completed", "applied": true}, {"status": "failed"}, {"status": "running"}], "review_required": true});
        assert_eq!(wave_header(&job), "Parallel wave — running 1/3 completed · 1 failed · 1 patch applied · review required");
    }

    #[test]
    fn stems_cut_long_instructions() {
        assert_eq!(stem("Fix it.\nmore"), "Fix it.");
        assert_eq!(stem("Read the whole parser module. Then fix the bug."), "Read the whole parser module.");
        let long = stem("Refactor the session switching code so that the generation guard drops late events");
        assert!(long.ends_with('…') && long.chars().count() <= STEM_MAX + 1);
    }
}
