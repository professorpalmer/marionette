//! The open row of a job (React `SelectedInspection` with `compact`, `ExpertCost` compact,
//! `CompactSwarmDashboard`, `WorkerInstruction` and `JobCancellationControl`).

use crate::data::{self, Detail, Expert, Job, Task, View};
use crate::icons::*;
use crate::native::{self, Native};
use crate::{code, fade, local, open_dashboard, sans, set, wide, xs};
use marionette_ui::tokens::{colors, hex, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Color, Cycle, El, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The worker that the user picked, for each job.
const WORKER: &str = "jobs.worker";
/// The open instruction, for each job.
const INSTRUCTION: &str = "jobs.instruction";
/// The stop request of each job.
const STOP: &str = "jobs.stop";
/// The measured width of the dashboard box, for the `@container` rules.
const DASH_W: &str = "jobs.dash_w";
/// The open `<details>` of the cost and the savings (`ExpertCost` `costOpen`, `savingsOpen`).
const COST_OPEN: &str = "jobs.cost_open";
const SAVINGS_OPEN: &str = "jobs.savings_open";
/// The open `<details>` of the route detail and of the latest evidence.
const ROUTE_OPEN: &str = "jobs.route_open";
const EVIDENCE_OPEN: &str = "jobs.evidence_open";
/// The copy state of the open instruction: `{"id": worker, "state": "copied" | "failed"}`.
const COPY_STATE: &str = "jobs.copy";
/// The notice of the inspection (`SelectedInspection` `notice`): the copy of the job ID and the
/// native stop.
const INSP_NOTICE: &str = "jobs.insp_notice";
/// The native stop of each job: `{"phase": "posting" | "refreshing" | "done", "ack", "seq"}`.
const NATIVE_STOP: &str = "jobs.native_stop";

/// `.swarm-*` rules of `index.css`.
const PANEL_RADIUS: f32 = 12.0 - 2.0;
/// React shows a `title` as a native tooltip after the system delay.
pub(crate) const HELP_DELAY_S: f64 = 2.0;

/// Tailwind `animate-pulse`: opacity 1, 0.5 at the half, 1, each 2 s.
pub(crate) const PULSE: Cycle = Cycle {
    period: 2.0,
    phase: 0.0,
    stops: &[(0.0, 1.0), (0.1, 0.957), (0.2, 0.832), (0.3, 0.668), (0.4, 0.543), (0.5, 0.5), (0.6, 0.543), (0.7, 0.668), (0.8, 0.832), (0.9, 0.957), (1.0, 1.0)],
    still: 1.0,
    fps: Cycle::DISPLAY_RATE,
};

fn terminal(status: &str) -> bool {
    data::has(data::TERMINAL, status)
}

/// One worker of the roster (`WorkerFact`).
pub(crate) struct Worker {
    pub(crate) id: String,
    name: String,
    /// "4" of the role "task-04", else empty.
    pub(crate) number: String,
    /// The short name of its task.
    pub(crate) title: String,
    /// The time that it worked.
    pub(crate) span: String,
    pub(crate) status: String,
    model: Option<String>,
    source: String,
    kind: &'static str,
    instruction: String,
    instruction_truncated: bool,
    routing: Option<String>,
    route_detail: Option<String>,
    has_route: bool,
    evidence: Option<data::Artifact>,
    pub(crate) quality: &'static str,
}

fn short_title(role: &str, adapter: &str, instruction: &str) -> String {
    Some(data::task_title(instruction)).filter(|t| !t.is_empty()).unwrap_or_else(|| role_name(role, adapter))
}

fn number(role: &str) -> String {
    role.split_whitespace().next().and_then(|r| r.strip_prefix("task-")).filter(|n| n.bytes().all(|b| b.is_ascii_digit())).and_then(|n| n.parse::<u32>().ok()).map(|n| n.to_string()).unwrap_or_default()
}

/// The workers of a job that ended, from the PM detail, else from the native record.
pub(crate) fn ended_workers<S: ShellHost>(s: &S, view: Option<&View>, job: &Job, detail: Option<&Detail>) -> Vec<Worker> {
    if let Some((d, e)) = detail.and_then(|d| Some((d, d.current_expert().filter(|e| !e.tasks.is_empty())?))) {
        return workers(e, d, job);
    }
    let Some(native) = view.filter(|_| job.local).map(|v| native::read(s.shell(), v, job)) else { return Vec::new() };
    let tasks = native.tasks.as_ref().map(native::tasks).unwrap_or_default();
    let routes = native.routing.as_ref().map(native::routes).unwrap_or_default();
    native_workers(&tasks, &routes, None)
}

/// A worker of a task list has a number for a role ("task-07"). Its task is the first line of
/// its brief, so the row reads "07 Research the range of model 7" (React `rosterWorkerName`).
fn worker_name(role: &str, adapter: &str, instruction: &str) -> String {
    let name = role_name(role, adapter);
    let task = instruction.trim().lines().next().unwrap_or_default().trim();
    let task = task.strip_prefix("Your part:").unwrap_or(task).trim_start();
    let number = name.strip_prefix("task-").filter(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()));
    match number {
        Some(n) if !task.is_empty() => format!("{n} {}", task.chars().take(160).collect::<String>()),
        _ => name,
    }
}

/// The status that a row shows. A worker that ended and covered a part of its task is "partial".
pub(crate) fn shown_status(w: &Worker) -> &str {
    if w.quality == "partial" && matches!(w.status.as_str(), "complete" | "completed" | "done") { "partial" } else { &w.status }
}

fn role_name(role: &str, adapter: &str) -> String {
    let name = role.trim();
    if name.is_empty() {
        return "Worker".into();
    }
    let suffix = adapter.trim();
    let wrapped = format!(" ({suffix})");
    if !suffix.is_empty() && name.len() > wrapped.len() && name.to_lowercase().ends_with(&wrapped.to_lowercase()) {
        // `wrapped` is ASCII-cased equal to the end of `name`, so the cut is on a char boundary
        // when it is one; else keep the name.
        let at = name.len() - wrapped.len();
        match name.get(..at).map(str::trim) {
            Some(cut) if !cut.is_empty() => cut.to_owned(),
            _ => name.to_owned(),
        }
    } else {
        name.to_owned()
    }
}

/// `expertFact` for each expert task.
fn workers(e: &Expert, d: &Detail, job: &Job) -> Vec<Worker> {
    let routes = data::routes(e);
    e.tasks
        .iter()
        .map(|t: &Task| {
            let status = d.task_status.iter().find(|(id, _)| *id == t.id).map(|(_, s)| s.clone()).unwrap_or_else(|| d.lifecycle.clone().filter(|_| !terminal(&job.status)).unwrap_or_else(|| job.status.clone()));
            let route = routes.iter().find(|(k, _)| *k == t.id).map(|(_, a)| a);
            let model = data::worker_model(t, route);
            let routed = route.and_then(|r| r.model.as_deref()).is_some_and(|m| !m.trim().is_empty() && !data::engine_stamp(m));
            let pending = data::worker_routing(&status);
            let evidence = e
                .artifacts
                .iter()
                .filter(|a| a.task_id.as_deref() == Some(t.id.as_str()) && a.kind.to_uppercase() != "ROUTING")
                .fold(None::<&data::Artifact>, |latest, c| match latest {
                    None => Some(c),
                    Some(l) => {
                        let (a, b) = (l.created_at.as_deref().and_then(data::parse_time), c.created_at.as_deref().and_then(data::parse_time));
                        if b.is_some() && (a.is_none() || b >= a) { Some(c) } else { Some(l) }
                    }
                })
                .cloned();
            Worker {
                id: t.id.clone(),
                name: worker_name(&t.role, &t.adapter, &t.instruction),
                number: number(&t.role),
                title: short_title(&t.role, &t.adapter, &t.instruction),
                span: {
                    let at = |t: &Option<String>| t.as_deref().and_then(data::parse_time);
                    data::span(at(&t.created_at), at(&t.updated_at)).unwrap_or_default()
                },
                status: status.clone(),
                model: model.clone().or_else(|| pending.then(|| "routing…".to_owned())),
                source: if routed {
                    format!("recorded {}", route.map(|r| r.created_by.as_str()).filter(|c| !c.is_empty()).unwrap_or("route"))
                } else if model.is_some() {
                    "assigned task model".into()
                } else if pending {
                    "routing in progress".into()
                } else {
                    "No model recorded".into()
                },
                kind: if routed { "routed" } else if model.is_some() { "assigned" } else { "" },
                instruction: t.instruction.clone(),
                instruction_truncated: t.instruction_truncated,
                routing: route.map(|r| {
                    let adapter = [r.adapter.as_str(), t.adapter.as_str()].into_iter().find(|a| !a.is_empty()).unwrap_or("adapter unavailable");
                    let policy = if r.policy.is_empty() { "policy unavailable" } else { r.policy.as_str() };
                    let creator = if r.created_by.is_empty() { "creator unavailable" } else { r.created_by.as_str() };
                    format!("{policy} · {creator} · {adapter}")
                }),
                route_detail: route.map(|r| r.detail.clone()).filter(|d| !d.is_empty()),
                has_route: routed,
                evidence,
                quality: data::task_outcome(e, &t.id),
            }
        })
        .collect()
}

/// `knownModel`.
fn known_model(v: &str) -> Option<String> {
    let m = v.trim();
    (!m.is_empty() && !data::engine_stamp(m)).then(|| data::display_model(m))
}

/// `nativeFact` for each native task.
fn native_workers(tasks: &[native::Task], routes: &[(String, native::Route)], header_model: Option<&str>) -> Vec<Worker> {
    tasks
        .iter()
        .enumerate()
        .map(|(i, t)| {
            let route = t.task_id.as_ref().and_then(|id| routes.iter().find(|(k, _)| k == id)).map(|(_, r)| r);
            let routed = route.and_then(|r| known_model(&r.model));
            let assigned = (t.model_kind == "assigned").then(|| known_model(&t.model)).flatten();
            let realized = route.filter(|r| r.model_kind == "realized").and(routed.clone());
            let fallback = header_model.and_then(known_model);
            let pending = data::worker_routing(&t.status);
            let model = realized.clone().or(assigned.clone()).or(routed.clone()).or(fallback.clone()).or_else(|| pending.then(|| "routing…".to_owned()));
            let source = if realized.is_some() {
                "recorded realized route"
            } else if assigned.is_some() {
                "assigned task model"
            } else if routed.is_some() {
                "recorded route forecast"
            } else if fallback.is_some() {
                "job display model"
            } else if pending {
                "routing in progress"
            } else {
                "No model recorded"
            };
            Worker {
                id: format!("native:{}", t.task_id.clone().unwrap_or_else(|| i.to_string())),
                name: worker_name(&t.role, &t.adapter, &t.instruction),
                number: number(&t.role),
                title: short_title(&t.role, &t.adapter, &t.instruction),
                span: String::new(),
                status: if t.status.is_empty() { "unknown".into() } else { t.status.clone() },
                model,
                source: source.into(),
                kind: if realized.is_some() { "routed" } else if assigned.is_some() { "assigned" } else if routed.is_some() { "forecast" } else { "" },
                instruction: t.instruction.clone(),
                instruction_truncated: t.truncated,
                routing: route.map(|r| {
                    let policy = if r.policy.is_empty() { "policy unavailable" } else { r.policy.as_str() };
                    let creator = if r.created_by.is_empty() { "creator unavailable" } else { r.created_by.as_str() };
                    format!("{policy} · {creator} · {}", r.association)
                }),
                route_detail: route
                    .map(|r| format!("{}{}", if r.model_kind == "forecast" { format!("Forecast: {}. ", r.model) } else { String::new() }, r.detail))
                    .filter(|d| !d.is_empty()),
                has_route: routed.is_some(),
                evidence: None,
                quality: "",
            }
        })
        .collect()
}

/// The inputs of `CompactSwarmDashboard` that are not the workers.
struct Roster<'a> {
    workers: Vec<Worker>,
    lifecycle: String,
    /// `workerCount`.
    count: Option<i64>,
    /// `workerCoverage === 'complete'`.
    coverage: bool,
    expert: Option<&'a Expert>,
    /// `artifactCount` when there is no expert.
    artifacts: Option<i64>,
    /// `usage`.
    usage: Option<i64>,
    /// `routeCoverage === 'partial'`.
    routes_partial: bool,
    /// The native stop (`cancel`): `Some(disabled)`.
    stop: Option<bool>,
}

/// The metrics of the dashboard: (label, value, title).
struct Metrics {
    all_known: bool,
    values: [(&'static str, String, Option<String>); 4],
}

/// The metric strip of `CompactSwarmDashboard`.
fn metrics(r: &Roster) -> Metrics {
    let ws = &r.workers;
    let n = ws.len();
    let finished = ws.iter().filter(|w| matches!(w.status.to_lowercase().as_str(), "complete" | "completed" | "done" | "partial" | "skipped" | "failed" | "cancelled" | "stalled" | "timeout" | "timed_out" | "interrupted" | "truncated")).count();
    let all_known = r.coverage && r.expert.is_none_or(|e| e.tasks_complete) && r.count.is_none_or(|c| c == n as i64);
    let total = r.count.or(all_known.then_some(n as i64));
    let evidence = match r.expert {
        Some(e) => Some(format!("{}{}", e.artifacts.iter().filter(|a| a.kind.to_uppercase() != "ROUTING").count(), if e.artifacts_partial { "+" } else { "" })),
        None => r.artifacts.map(|a| a.to_string()),
    };
    let partial_artifacts = r.expert.is_some_and(|e| e.artifacts_partial);
    let task_usage: Vec<Option<i64>> = r.expert.map(|e| e.tasks.iter().flat_map(|t| [t.tokens_in, t.tokens_out]).collect()).unwrap_or_default();
    let known: Vec<i64> = task_usage.iter().flatten().copied().collect();
    let usage_total = r.usage.or(if known.is_empty() { None } else { Some(known.iter().sum()) });
    let usage_partial = r.usage.is_none() && (!all_known || known.len() != task_usage.len());
    let usage_text = usage_total.map_or("unknown".to_owned(), |t| format!("{}{}", data::grouped(t), if usage_partial { "+" } else { "" }));
    let usage_title = if usage_text == "unknown" {
        "Usage not reported"
    } else if usage_partial {
        "Known token usage; coverage incomplete"
    } else {
        "Reported worker tokens"
    };
    Metrics {
        all_known,
        values: [
            (
                "WORKERS",
                total.map_or(format!("{n}+"), |t| t.to_string()),
                Some(if all_known { "All worker records loaded".to_owned() } else { format!("{n} worker records loaded; coverage incomplete") }),
            ),
            ("FINISHED", total.map_or(format!("{finished}+"), |t| format!("{finished}/{t}")), Some("Terminal worker states, including failures and cancellations".to_owned())),
            ("EVIDENCE", evidence.unwrap_or_else(|| "unknown".into()), partial_artifacts.then(|| "Partial artifact coverage".to_owned())),
            ("TOKENS", usage_text, Some(usage_title.to_owned())),
        ],
    }
}

pub fn inspection<S: ShellHost>(s: &S, view: Option<&View>, job: &Job, detail: Option<&Detail>) -> El {
    let c = colors();
    let expert = detail.and_then(|d| d.current_expert()).filter(|e| !e.tasks.is_empty());
    let native = view.filter(|_| job.local).map(|v| native::read(s.shell(), v, job));
    // `costHeader`: the live economics of the expert, else the job header.
    let cost_header = detail
        .and_then(|d| d.current_expert())
        .and_then(|e| e.economics.clone())
        .or_else(|| view.and_then(|v| crate::header_of(s, v, job)).map(|h| h.raw));
    let job_id = job.pm_selection().and_then(|sel| sel.pointer("/job_ref/job_id")).and_then(Value::as_str).unwrap_or(&job.id).to_owned();
    let copy_id = job_id.clone();
    let notice_key = job_local_key(job, INSP_NOTICE);
    let mut top = col().key("jobs-insp-top").w_full().gap(rem(0.375)).pb(rem(0.5)).child(
        // `aria-label="Job {id}"`, `text-faint hover:text-muted`: a click copies the id.
        row()
            .key("jobs-insp-id")
            .role("button")
            .label(format!("Job {job_id}"))
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .self_start()
            .hover_group_pointer()
            .on_press(move |_s: &mut S, tx: &mut Tx| {
                let key = notice_key.clone();
                tx.copy_then(copy_id.clone(), move |s: &mut S, res, _tx: &mut Tx| {
                    set(s, &key, json!(if res.is_ok() { "Job ID copied." } else { "Unable to copy job ID." }));
                });
            })
            .child(text(format!("Job {job_id}")).key("jobs-insp-id-text").font(code(9.0, 400.0, rem(1.0))).color(c.faint).group_color(c.muted).single_line()),
    );
    if let Some(h) = cost_header.as_ref().filter(|h| h.is_object()) {
        top = top.child(cost::<S>(s, job, h));
    }
    let header_model = view.and_then(|v| data::header_model(crate::header_of(s, v, job).as_ref())).or_else(|| native.as_ref().and_then(|n| n.summary.as_ref()).and_then(|s| s.model.clone()));
    let native_tasks = native.as_ref().and_then(|n| n.tasks.as_ref()).map(native::tasks).unwrap_or_default();
    let adapter = expert
        .and_then(|e| e.tasks.first())
        .map(|t| t.adapter.clone())
        .filter(|a| !a.is_empty())
        .or_else(|| (!job.adapter.is_empty()).then(|| job.adapter.clone()))
        .or_else(|| native_tasks.first().map(|t| t.adapter.clone()).filter(|a| !a.is_empty()))
        .unwrap_or_default();
    if !adapter.is_empty() {
        top = top.child(text(adapter.to_lowercase()).key("jobs-insp-adapter").font(xs()).color(c.faint).single_line());
    }
    let since = native::since(native.as_ref().and_then(Native::activity_at), s.shell().now);
    if !since.is_empty() {
        top = top.child(
            row()
                .key("jobs-insp-since")
                .gap(rem(0.25))
                .center_y()
                .child(icon(&ACTIVITY, 9.0).key("jobs-insp-since-icon").color(c.accent.alpha(0.6)).cycle(PULSE))
                .child(text(since).key("jobs-insp-since-text").font(sans(9.0, 400.0, 13.5)).color(c.faint).single_line()),
        );
    }
    let mut out = col()
        .key("jobs-insp")
        .w_full()
        .px(rem(0.5))
        .pb(rem(0.5))
        .pt(rem(0.25))
        .gap(rem(0.5))
        .fill(c.panel2.alpha(0.1))
        .child(top)
        .child(el().key("jobs-insp-top-border").w_full().h(1.0).mt(-rem(0.5)).fill(c.edge.alpha(0.2)));
    let usage = cost_header.as_ref().and_then(|h| h.pointer("/usage/tokens")).and_then(Value::as_i64);
    let control = view.and_then(|v| native::control(job, v));
    let stop_state = local(s, &job_local_key(job, NATIVE_STOP)).cloned().unwrap_or(Value::Null);
    let stopping = matches!(stop_state.get("phase").and_then(Value::as_str), Some("posting" | "refreshing"));
    if let (Some(d), Some(e)) = (detail, expert) {
        let roster = Roster {
            workers: workers(e, d, job),
            lifecycle: if terminal(&job.status) { job.status.clone() } else { d.lifecycle.clone().unwrap_or_else(|| job.status.clone()) },
            count: Some(d.task_count.or(e.header.as_ref().and_then(|h| h.selected_workers)).unwrap_or(e.tasks.len() as i64)),
            coverage: e.tasks_complete,
            expert: Some(e),
            artifacts: None,
            usage,
            routes_partial: false,
            stop: None,
        };
        out = out.child(dashboard::<S>(s, job, &roster));
    } else if let Some(n) = native.as_ref().filter(|_| !native_tasks.is_empty()) {
        let summary = n.summary.as_ref();
        let routes = n.routing.as_ref().map(native::routes).unwrap_or_default();
        let lifecycle = summary.map(|s| s.lifecycle.clone()).filter(|l| !l.is_empty());
        let same_session = view.is_some_and(|v| v.session == job.session_id);
        let roster = Roster {
            workers: native_workers(&native_tasks, &routes, header_model.as_deref()),
            lifecycle: if terminal(&job.status) { job.status.clone() } else { lifecycle.clone().unwrap_or_else(|| job.status.clone()) },
            count: summary.and_then(|s| s.task_count),
            coverage: n.workers_complete(),
            expert: None,
            artifacts: summary.and_then(|s| s.artifact_count),
            usage: summary.and_then(|s| s.tokens),
            routes_partial: n.routes_complete() == Some(false),
            stop: same_session.then(|| control.is_none() || !n.fresh || lifecycle.as_deref().is_some_and(terminal) || stopping),
        };
        out = out.child(dashboard::<S>(s, job, &roster));
    }
    let job_c = job.clone();
    out = out.child(
        row().key("jobs-insp-board-row").w_full().child(
            row()
                .key("jobs-insp-board")
                .role("button")
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .px(rem(0.375))
                .py(rem(0.125))
                .hover_group_pointer()
                .on_press(move |s: &mut S, _tx: &mut Tx| open_dashboard(s, &job_c))
                .child(text("See in Puppetmaster dashboard").key("jobs-insp-board-text").font(sans(10.5, 400.0, 15.75)).color(c.muted).group_color(c.txt).single_line()),
        ),
    );
    if let Some(v) = view {
        out = out.child_if(cancel::<S>(s, v, job, detail));
    }
    if job.local && control.is_none() {
        out = out.child(text("Native stop unavailable: this identity is not supported by the current execution control API.").key("jobs-native-unavailable").font(xs()).color(c.muted).wrap().w_full());
    }
    let notice = local(s, &job_local_key(job, INSP_NOTICE)).and_then(Value::as_str).unwrap_or_default();
    let notice = match &native {
        Some(n) => native::stop_notice(n, stop_state.get("ack").and_then(Value::as_bool).unwrap_or(false), notice),
        None => notice.to_owned(),
    };
    if !notice.is_empty() {
        out = out.child(text(notice).key("jobs-insp-notice").role("status").font(xs()).color(c.muted).wrap().w_full());
    }
    // `detail?.error`: the selected PM read (or the canonical read of a native row) failed.
    if let Some(path) = view.and_then(|v| v.detail_path(job.pm_selection()?))
        && s.shell().get_error(&path).is_some()
    {
        out = out.child(
            col()
                .key("jobs-insp-detail-error")
                .w_full()
                .child(text("Selected read unavailable. Retry inspection.").key("jobs-insp-detail-error-text").role("alert").font(xs()).color(c.muted).wrap().w_full())
                .child(
                    row()
                        .key("jobs-insp-detail-retry")
                        .role("button")
                        .focusable(true)
                        .cursor(rune::Cursor::Pointer)
                        .self_start()
                        .px(rem(0.375))
                        .py(rem(0.125))
                        .hover_group_pointer()
                        .on_press(move |s: &mut S, _tx: &mut Tx| s.act(Action::Refresh(path.clone())))
                        .child(text("Retry").key("jobs-insp-detail-retry-text").font(sans(10.5, 400.0, 15.75)).color(c.muted).group_color(c.txt).single_line()),
                ),
        );
    }
    // `native?.error`: a lane read of the native row failed.
    if let (Some(v), Some(n)) = (view, native.as_ref())
        && let Some(words) = native_error(s.shell(), v, job, n)
    {
        out = out.child(text(words).key("jobs-insp-native-error").role("alert").font(xs()).color(c.muted).wrap().w_full());
    }
    if let (Some(v), Some(n)) = (view, native.as_ref()) {
        out = out.child(native_stop_watch::<S>(s, v, job, n, &stop_state));
    }
    out
}

/// The alert of a failed native lane read (`MetadataJobs.tsx`): the words depend on whether a
/// lane gave a reply before.
fn native_error(shell: &marionette_ui::Shell, view: &View, job: &Job, n: &Native) -> Option<&'static str> {
    let failed = [native::tasks_path(view, job), native::routing_path(view, job)].into_iter().flatten().any(|p| shell.get_error(&p).is_some());
    failed.then_some(if n.tasks.is_some() || n.routing.is_some() { "Selected lane is stale or unavailable. Retry inspection." } else { "Selected read unavailable. Retry inspection." })
}

/// The native stop after the press (`nativeStop`): reads the reply of the cancel post, then the
/// refresh of the `tasks` lane, and writes the notice of each step.
fn native_stop_watch<S: ShellHost>(s: &S, view: &View, job: &Job, n: &Native, state: &Value) -> El {
    let host = el().key("jobs-native-stop-watch").size(0.0, 0.0);
    let key = job_local_key(job, NATIVE_STOP);
    let notice_key = job_local_key(job, INSP_NOTICE);
    let sh = s.shell();
    let Some(tasks) = native::tasks_path(view, job) else { return host };
    let slot = cancel_slot(&key);
    match state.get("phase").and_then(Value::as_str) {
        Some("posting") if !sh.is_posting(&slot) => {
            let Some(reply) = sh.posted(&slot).cloned() else { return host };
            let seq = sh.get_seq(&tasks);
            host.child(el().key(format!("jobs-native-stop-reply:{}", job.key)).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
                let (ok, msg) = native::stop_reply(&reply);
                set(s, &notice_key, json!(msg));
                if ok {
                    set(s, &key, json!({"phase": "refreshing", "ack": true, "seq": seq}));
                    s.act(Action::Refresh(tasks.clone()));
                } else {
                    set(s, &key, json!({"phase": "done", "ack": false}));
                }
            }))
        }
        Some("refreshing") if sh.get_seq(&tasks) > state.get("seq").and_then(Value::as_u64).unwrap_or(0) => {
            let refreshed = sh.get_error(&tasks).is_none();
            let msg = native::refresh_notice(n, refreshed);
            host.child(el().key(format!("jobs-native-stop-refresh:{}", job.key)).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
                set(s, &notice_key, json!(msg));
                set(s, &key, json!({"phase": "done", "ack": true}));
            }))
        }
        _ => host,
    }
}

/// The press of "Stop selected workers" of a native job (`nativeStop`).
fn native_stop<S: ShellHost>(s: &mut S, job: &Job) {
    let Some(view) = View::read(s.shell()) else { return };
    let Some(selection) = native::control(job, &view) else { return };
    set(s, &job_local_key(job, NATIVE_STOP), json!({"phase": "posting", "ack": false}));
    set(s, &job_local_key(job, INSP_NOTICE), json!("Awaiting stop acknowledgement."));
    // The slot of this control only: a reply of an older press must not end this one.
    let slot = cancel_slot(&job_local_key(job, NATIVE_STOP));
    s.act(Action::ForgetPost(slot.clone()));
    s.act(Action::Post { path: slot, body: json!({"selection": selection}) });
}

/// "Stop all workers" of a wave. The list shows the end of each worker.
pub(crate) fn stop_wave<S: ShellHost>(s: &mut S, wave: &str, selection: &Value) {
    let slot = cancel_slot(wave);
    s.act(Action::ForgetPost(slot.clone()));
    s.act(Action::Post { path: slot, body: json!({"selection": selection}) });
}

trait ChildIf {
    fn child_if(self, c: Option<El>) -> Self;
}

impl ChildIf for El {
    fn child_if(self, c: Option<El>) -> Self {
        match c {
            Some(c) => self.child(c),
            None => self,
        }
    }
}

/// The text of a JSX child: a number as `String(n)`, a string as it is, and nothing for a
/// missing value, `null` or a boolean.
fn js_count(v: Option<&Value>) -> String {
    match v {
        Some(Value::Number(n)) => match (n.as_i64(), n.as_f64()) {
            (Some(i), _) => i.to_string(),
            (None, Some(f)) if f.fract() == 0.0 && f.abs() < 1e21 => format!("{f:.0}"),
            _ => n.to_string(),
        },
        Some(Value::String(t)) => t.clone(),
        _ => String::new(),
    }
}

/// The lines of the open cost (`ExpertCost` `costOpen`).
fn cost_lines(h: &Value) -> Vec<String> {
    let live = h.get("usage").is_some_and(|u| !u.is_null());
    let mut out = Vec::new();
    if let Some(v) = h.pointer("/cost/measured_cost_usd").and_then(Value::as_f64) {
        out.push(format!("Measured {}", data::dollars(v)));
    }
    if let Some(v) = h.pointer("/cost/estimated_cost_usd").and_then(Value::as_f64) {
        out.push(format!("Estimated {}", data::dollars(v)));
    }
    let plan = h.pointer("/cost/plan_workers").and_then(Value::as_i64).unwrap_or(0);
    if live && plan > 0 {
        out.push(format!("{plan} plan-billed workers"));
    }
    let source = if h.pointer("/cost/source").and_then(Value::as_str) == Some("terminal_cost_receipt") { "terminal cost receipt" } else { "selected current records" };
    out.push(format!("Source: {source}"));
    if live {
        out.push(format!("Cost coverage: {}/{} selected workers", js_count(h.pointer("/usage/cost_known_workers")), js_count(h.pointer("/usage/selected_workers"))));
    }
    let text = |k: &str| h.get(k).and_then(Value::as_str).filter(|t| !t.is_empty());
    if live && let Some(t) = text("updated_at") {
        out.push(format!("Job updated {t}"));
    }
    if live && let Some(t) = text("latest_task_updated_at") {
        out.push(format!("Latest selected task update {t}"));
    }
    if let Some(t) = text("completed_at") {
        out.push(format!("Completed {t}"));
    }
    out
}

/// The savings of a live header when they are above zero, and the open lines.
fn savings(h: &Value) -> Option<(f64, Vec<String>)> {
    h.get("usage").filter(|u| !u.is_null())?;
    let sv = h.get("savings")?;
    let total = sv.get("selected_usd").and_then(Value::as_f64).filter(|v| *v > 0.0)?;
    let mut lines = vec!["Selected list-price value; not billed savings. Missing components are excluded.".to_owned()];
    for (k, label) in [("routing_usd", "Routing"), ("cache_usd", "Cache"), ("compaction_usd", "Compaction")] {
        if let Some(v) = sv.get(k).and_then(Value::as_f64) {
            lines.push(format!("{label} ~${v:.4}"));
        }
    }
    Some((total, lines))
}

/// `ExpertCost` compact: tokens, the cost button and the savings button, `text-ui-10
/// text-muted`. A button is `text-ui-10 text-faint hover:text-muted` and opens its lines.
fn cost<S: ShellHost>(s: &S, job: &Job, raw: &Value) -> El {
    let c = colors();
    let h = data::header(raw);
    let mut r = row().key("jobs-insp-cost").w_full().gap(rem(0.25)).flex_wrap().items_start();
    if let Some(t) = h.tokens {
        r = r.child(text(format!("{}t{}", data::grouped(t), if h.usage_partial { " (partial)" } else { "" })).key("jobs-insp-tokens").font(sans(10.0, 400.0, 15.0)).color(c.faint).single_line());
    }
    let disclosure = |key: &'static str, open_key: &'static str, aria: &'static str, label: String, lines: Vec<String>| -> El {
        let k = job_local_key(job, open_key);
        let open = local(s, &k).and_then(Value::as_bool).unwrap_or(false);
        let mut d = col().key(key).min_w(0.0).child(
            row()
                .key(format!("{key}-btn"))
                .role("button")
                .label(aria)
                .expanded(open)
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .self_start()
                .hover_group_pointer()
                .on_press(move |s: &mut S, _tx: &mut Tx| set(s, &k, json!(!open)))
                .child(text(label).key(format!("{key}-text")).font(sans(10.0, 400.0, 15.0)).color(c.faint).group_color(c.muted).single_line()),
        );
        if open {
            for (i, line) in lines.into_iter().enumerate() {
                d = d.child(text(line).key(format!("{key}-line-{i}")).font(sans(10.0, 400.0, 15.0)).color(c.muted).wrap().w_full());
            }
        }
        d
    };
    if let Some(usd) = h.cost_usd {
        let label = if h.cost_plan { "Plan-billed".to_owned() } else { data::dollars(usd) };
        r = r.child(disclosure("jobs-insp-usd", COST_OPEN, "Job cost", format!("{label}{} >", if h.cost_partial { " (partial)" } else { "" }), cost_lines(raw)));
    }
    if let Some((total, lines)) = savings(raw) {
        let label = format!("Estimated savings ~${total:.4} >");
        r = r.child(disclosure("jobs-insp-savings", SAVINGS_OPEN, "Estimated savings", label, lines));
    }
    r
}

fn status_icon(status: &str, key: &'static str) -> El {
    let c = colors();
    let s = status.to_lowercase();
    let (glyph, color): (&'static rune::Icon, Color) = match s.as_str() {
        "running" | "in_progress" | "started" | "stitching" => (&LOADER, c.accent),
        "complete" | "completed" | "done" => (&CHECK_CIRCLE, c.good),
        "failed" | "stalled" | "timeout" | "timed_out" | "truncated" | "interrupted" => (&X_CIRCLE, c.risk),
        "partial" => (&ALERT, c.warn),
        "cancelled" => (&X_CIRCLE, c.faint),
        _ => (&CIRCLE, c.faint),
    };
    let i = icon(glyph, 12.0).key(key).color(color);
    // `.swarm-worker-icon-active`: `spin 1.1s linear infinite`.
    if std::ptr::eq(glyph, &LOADER) { i.looping(rune::LoopSpec::rotation(1.1)) } else { i }
}

/// `.swarm-overview-status` and `.swarm-worker-status`.
/// `.swarm-overview-status` has no status colors. `.swarm-worker-status` has them (`worker`).
fn pill(key: &'static str, status: &str, worker: bool) -> El {
    let c = colors();
    let (tone, border) = match if worker { status } else { "" } {
        "complete" | "completed" => (c.good, c.good.alpha(0.25)),
        "failed" => (c.risk, c.risk.alpha(0.25)),
        "partial" => (c.warn, c.warn.alpha(0.25)),
        "queued" | "cancelled" => (c.muted, c.edge),
        _ => (c.accent, c.accent.alpha(0.36)),
    };
    // The user stopped this worker.
    let label = if worker && status == "cancelled" { "stopped" } else { status };
    row()
        .key(key)
        .h(18.0)
        .px(6.0)
        .center_y()
        .radius(999.0)
        .border(1.0, border)
        .child(text(if label.is_empty() { "unknown".to_owned() } else { label.to_owned() }).key("jobs-pill-text").font(sans(10.0, 400.0, 10.0)).color(tone).single_line())
}

fn job_local_key(job: &Job, base: &str) -> String {
    format!("{base}:{}", job.key)
}

/// A part of the caption, when there is something to count.
fn note(count: usize, what: &str) -> String {
    if count > 0 { format!(" · {count} {what}") } else { String::new() }
}

/// `CompactSwarmDashboard`.
fn dashboard<S: ShellHost>(s: &S, job: &Job, r: &Roster) -> El {
    let c = colors();
    let edge = marionette_ui::tokens::panel_border();
    let workers = &r.workers;
    let active = workers.iter().filter(|w| data::has(data::NATIVE_ACTIVE, &w.status)).count();
    let issues = workers.iter().filter(|w| matches!(shown_status(w).to_lowercase().as_str(), "partial" | "failed" | "stalled" | "timeout" | "timed_out" | "interrupted" | "truncated") || (w.quality == "degraded" && w.status != "cancelled")).count();
    let stopped = workers.iter().filter(|w| w.status == "cancelled").count();
    let routed = workers.iter().filter(|w| w.has_route).count();
    let m = metrics(r);

    let width = local(s, &job_local_key(job, DASH_W)).and_then(Value::as_f64).unwrap_or(500.0) as f32;
    let heading = col()
        .key("jobs-dash-heading")
        .w_full()
        .pt(10.0)
        .px(11.0)
        .pb(8.0)
        .gap(2.0)
        .child(
            row()
                .key("jobs-dash-heading-row")
                .w_full()
                .gap(8.0)
                .center_y()
                .child(text("Worker orchestration").key("jobs-dash-title").font(sans(11.0, 600.0, 13.75)).color(c.txt).single_line().truncate().min_w(0.0).grow(1.0).self_start())
                .child(pill("jobs-dash-status", &r.lifecycle, false)),
        )
        .child(
            text(format!("{active} active{}{} · {routed}/{} routes recorded", note(issues, "with issues"), note(stopped, "stopped"), workers.len()))
                .key("jobs-dash-caption")
                .font(sans(9.0, 400.0, 13.5))
                .color(c.faint)
                .mt(4.0)
                .single_line(),
        );
    let four = width >= 390.0;
    let metric = |i: usize, label: &str, value: &str, title: Option<&String>| -> El {
        let right = if four { i < 3 } else { i % 2 == 0 };
        let mut m = col()
            .key(format!("jobs-dash-metric-{i}"))
            .grow(1.0)
            .w_frac(if four { 0.25 } else { 0.5 })
            .min_w(0.0)
            .min_h(36.0)
            .py(6.0)
            .px(10.0)
            .gap(1.0)
            .justify_center()
            .child(text(label.to_owned()).key("jobs-dash-metric-label").font(wide(9.0, 600.0, rem(1.0)).tracking(9.0 * 0.08)).color(c.faint).single_line())
            .child(text(value.to_owned()).key("jobs-dash-metric-value").font(code(10.0, 550.0, 15.0)).color(c.txt).single_line().truncate());
        if let Some(t) = title {
            m = m.help_delay(HELP_DELAY_S).help(t.clone());
        }
        if right {
            m = m.border_sides([0.0, 1.0, 0.0, 0.0], edge);
        }
        m
    };
    let mut strip = col().key("jobs-dash-metrics").w_full();
    if four {
        let mut row_el = row().key("jobs-dash-metrics-row").w_full();
        for (i, (l, v, t)) in m.values.iter().enumerate() {
            row_el = row_el.child(metric(i, l, v, t.as_ref()));
        }
        strip = strip.child(row_el);
    } else {
        for pair in 0..2 {
            let mut row_el = row().key(format!("jobs-dash-metrics-row-{pair}")).w_full();
            for i in pair * 2..pair * 2 + 2 {
                let (l, v, t) = &m.values[i];
                row_el = row_el.child(metric(i, l, v, t.as_ref()));
            }
            if pair == 0 {
                row_el = row_el.border_sides([0.0, 0.0, 1.0, 0.0], edge);
            }
            strip = strip.child(row_el);
        }
    }
    let mut progress = row().key("jobs-dash-progress").w_full().h(4.0).gap(if workers.len() < 40 { 3.0 } else { 0.0 }).px(10.0).my(8.0);
    for (i, w) in workers.iter().enumerate() {
        let color = match shown_status(w) {
            "partial" => c.warn,
            "running" | "in_progress" => c.accent,
            "complete" | "completed" if w.quality != "degraded" => c.good,
            "cancelled" => c.edge2,
            _ if w.status == "failed" || w.quality == "degraded" => c.risk,
            _ => c.edge2,
        };
        progress = progress.child(
            el().key(format!("jobs-dash-seg-{i}")).grow(1.0).w_frac(1.0).min_w(0.0).h_full().radius(2.0).fill(color).help_delay(HELP_DELAY_S).help(format!("{}: {}", w.name, shown_status(w))),
        );
    }
    let selected_id = local(s, &job_local_key(job, WORKER)).and_then(Value::as_str).filter(|id| workers.iter().any(|w| w.id == *id)).map(str::to_owned).or_else(|| workers.first().map(|w| w.id.clone()));
    // The selected worker is below the list, so a long list scrolls in its own box.
    let mut roster = col().key("jobs-dash-roster").w_full().max_h(rem(22.0)).scroll(rune::ScrollSpec::default());
    for (i, w) in workers.iter().enumerate() {
        let on = selected_id.as_deref() == Some(w.id.as_str());
        let (key, id) = (job_local_key(job, WORKER), w.id.clone());
        let model_line = row()
            .key("jobs-dash-worker-model")
            .w_full()
            .gap(3.0)
            .center_y()
            .child(icon(&CPU, 11.0).key("jobs-dash-cpu").color(c.faint))
            .child(text(w.model.clone().unwrap_or_else(|| "No model recorded".into())).key("jobs-dash-model-text").font(code(9.0, 400.0, rem(1.0))).color(c.faint).single_line().truncate().min_w(0.0).shrink())
            .child(text(w.kind).key("jobs-dash-model-kind").font(code(9.0, 400.0, rem(1.0))).color(c.faint.alpha(0.85)).ml(3.0).single_line());
        // `.swarm-worker-row` is a grid: icon, name and status on row 1, the model line on row 2
        // from column 2.
        let first = row()
            .key("jobs-dash-worker-line")
            .w_full()
            .gap(6.0)
            .center_y()
            .child(row().key("jobs-dash-worker-icon").w(14.0).child(status_icon(shown_status(w), "jobs-dash-worker-glyph")))
            .child(text(w.name.clone()).key("jobs-dash-worker-name").font(sans(11.0, 560.0, rem(1.0))).color(c.txt).single_line().truncate().min_w(0.0).grow(1.0))
            .child(pill("jobs-dash-worker-status", shown_status(w), true));
        let mut wr = col()
            .key(format!("jobs-dash-worker-{i}"))
            .role("button")
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .w_full()
            .min_h(36.0)
            .py(7.0)
            .px(10.0)
            .gap(6.0)
            .border_sides([0.0, 0.0, 1.0, 0.0], edge)
            .border_layout()
            .hover_fill(c.accent.alpha(0.09))
            .hover_motion(fade(), fade())
            .on_press(move |s: &mut S, _tx: &mut Tx| set(s, &key, json!(id)))
            .child(first)
            .child(row().key("jobs-dash-worker-model-row").w_full().pl(20.0).child(model_line));
        if on {
            wr = wr.fill(c.accent.alpha(0.09)).child(el().key("jobs-dash-worker-bar").absolute(0.0, 0.0).w(2.0).h_full().fill(c.accent));
        }
        roster = roster.child(wr);
    }
    let mut body = col().key("jobs-dash-body").w_full().child(roster);
    if let Some(w) = workers.iter().find(|w| Some(&w.id) == selected_id.as_ref()) {
        body = body.child(inspector::<S>(s, job, w, r));
    }
    let mut out = col()
        .key("jobs-dash")
        .w_full()
        .radius(PANEL_RADIUS)
        // A Rune border takes no layout space. The CSS border does, so pad by its width.
        .px(1.0)
        .py(1.0)
        .border(1.0, edge)
        .fill(c.shell_panel.alpha(0.84))
        .clip_rounded(PANEL_RADIUS)
        .on_layout({
            let key = job_local_key(job, DASH_W);
            move |s: &mut S, r: [f32; 4]| {
                let prev = local(s, &key).and_then(Value::as_f64).unwrap_or(0.0) as f32;
                if (prev - r[2]).abs() > 0.5 {
                    set(s, &key, json!(r[2]));
                }
            }
        })
        .child(heading)
        .child(el().key("jobs-dash-heading-border").w_full().h(1.0).fill(edge))
        .child(strip)
        .child(el().key("jobs-dash-metrics-border").w_full().h(1.0).fill(edge));
    // `.swarm-coverage-note`: `padding: 5px 10px`, warn, `ui-9`.
    if !m.all_known {
        out = out.child(
            row()
                .key("jobs-dash-coverage")
                .role("status")
                .w_full()
                .px(10.0)
                .py(5.0)
                .child(text(format!("{} workers loaded · partial coverage", workers.len())).key("jobs-dash-coverage-text").font(sans(9.0, 400.0, 13.5)).color(c.warn).wrap().w_full()),
        );
    }
    out.child(progress).child(body)
}

/// `.swarm-worker-inspector`: the selected worker.
fn inspector<S: ShellHost>(s: &S, job: &Job, w: &Worker, r: &Roster) -> El {
    let c = colors();
    let edge = marionette_ui::tokens::panel_border();
    let fact = |key: &'static str, label: &'static str, value: El| -> El {
        row().key(key).w_full().gap(6.0).child(text(label).key("jobs-insp-dt").font(sans(9.0, 400.0, rem(1.0))).color(c.faint).w(74.0).single_line()).child(value)
    };
    let dd = |t: String| text(t).key("jobs-insp-dd").font(sans(9.0, 400.0, rem(1.0))).color(c.muted).wrap().min_w(0.0).grow(1.0);
    // A `<details>` (one line, see `one_line`): the summary line opens and closes the prose under it (`.swarm-detail-prose`).
    let details = |key: &'static str, open_key: &'static str, t: String, color: Color, prose: String| -> El {
        let k = job_local_key(job, open_key);
        let open = local(s, &k).and_then(Value::as_bool).unwrap_or(false);
        let summary = row()
            .key(format!("{key}-summary"))
            .role("button")
            .expanded(open)
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .gap(4.0)
            .center_y()
            .w_full()
            .min_w(0.0)
            .on_press(move |s: &mut S, _tx: &mut Tx| set(s, &k, json!(!open)))
            .child(icon(if open { &DISCLOSURE_OPEN } else { &DISCLOSURE }, 6.0).key("jobs-insp-tri").color(color))
            .child(text(one_line(&t)).key("jobs-insp-summary").font(sans(9.0, 400.0, rem(1.0))).color(color).single_line().truncate().min_w(0.0).shrink());
        let mut d = col().key(key).min_w(0.0).grow(1.0).child(summary);
        if open {
            d = d.child(text(prose).key(format!("{key}-prose")).font(sans(11.0, 400.0, 11.0 * 1.65)).color(c.muted).wrap().w_full().mt(8.0));
        }
        d
    };
    let routing = match &w.model {
        Some(m) => format!("{m} · {}", w.source),
        None => w.source.clone(),
    };
    let route_detail = match (&w.routing, &w.route_detail) {
        (Some(rt), Some(detail)) => details("jobs-insp-route", ROUTE_OPEN, rt.clone(), c.muted, detail.clone()),
        (Some(rt), None) => row().key("jobs-insp-route").grow(1.0).child(dd(rt.clone())),
        (None, _) => {
            let t = if r.routes_partial { "Final route unavailable while coverage is partial." } else { "No recorded route for this worker." };
            row().key("jobs-insp-route").grow(1.0).child(dd(t.into()))
        }
    };
    let evidence = match &w.evidence {
        Some(a) => {
            let prose = [&a.detail, &a.failure].into_iter().find(|t| !t.is_empty()).cloned().unwrap_or_else(|| "No additional detail recorded.".into());
            details("jobs-insp-evidence", EVIDENCE_OPEN, format!("{} · {}", if a.headline.is_empty() { a.kind.clone() } else { a.headline.clone() }, a.check_result), c.txt, prose)
        }
        None => row().key("jobs-insp-evidence").grow(1.0).child(dd("No matched evidence recorded.".into())),
    };
    let instr = instruction_fold::<S>(s, job, w).mt(10.0).pt(8.0).border_sides([1.0, 0.0, 0.0, 0.0], edge).border_layout();
    let mut out = col()
        .key("jobs-insp-worker")
        .w_full()
        .padding(10.0)
        .fill(hex("#1f1e1e").alpha(0.69))
        .child(
            row()
                .key("jobs-insp-worker-title")
                .w_full()
                .gap(7.0)
                .center_y()
                .child(status_icon(shown_status(w), "jobs-insp-worker-glyph"))
                .child(
                    col()
                        .key("jobs-insp-worker-names")
                        .min_w(0.0)
                        .child(text("SELECTED WORKER").key("jobs-insp-worker-kicker").font(wide(9.0, 600.0, rem(1.0)).tracking(9.0 * 0.08)).color(c.faint).mb(2.0).single_line())
                        .child(text(w.name.clone()).key("jobs-insp-worker-name").font(sans(11.0, 600.0, 13.75)).color(c.txt).single_line().truncate()),
                ),
        )
        .child(
            col()
                .key("jobs-insp-facts")
                .w_full()
                .mt(9.0)
                .gap(7.0)
                .child(fact("jobs-insp-routing", "Routing", dd(routing)))
                .child(fact("jobs-insp-route-detail", "Route detail", route_detail))
                .child(fact("jobs-insp-latest", "Latest evidence", evidence)),
        )
        .child(instr);
    // `.swarm-worker-cancel`: `min-height: 32px; margin-top: 9px`, muted, `hover: risk`, `ui-10`.
    if let Some(disabled) = r.stop {
        let job_c = job.clone();
        out = out.child(
            row()
                .key("jobs-native-stop")
                .role("button")
                .label("Stop selected workers")
                .focusable(true)
                .cursor(if disabled { rune::Cursor::Default } else { rune::Cursor::Pointer })
                .self_start()
                .min_h(32.0)
                .mt(9.0)
                .center_y()
                .opacity(if disabled { 0.5 } else { 1.0 })
                .hover_group_pointer()
                .on_press(move |s: &mut S, _tx: &mut Tx| {
                    if !disabled {
                        native_stop(s, &job_c)
                    }
                })
                .child(text("Stop selected workers").key("jobs-native-stop-text").font(sans(10.0, 400.0, 15.0)).color(c.muted).group_color(if disabled { c.muted } else { c.risk }).single_line()),
        );
    }
    out
}

/// The line "Instruction", which opens to the whole task of the worker.
pub(crate) fn instruction_fold<S: ShellHost>(s: &S, job: &Job, w: &Worker) -> El {
    let c = colors();
    let open = local(s, &job_local_key(job, INSTRUCTION)).and_then(Value::as_str) == Some(w.id.as_str());
    let (key, id) = (job_local_key(job, INSTRUCTION), w.id.clone());
    let copy_key = job_local_key(job, COPY_STATE);
    let mut instr = col()
        .key("jobs-insp-instruction")
        .w_full()
        .child(
            row()
                .key("jobs-insp-instruction-summary")
                .role("button")
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .gap(4.0)
                .center_y()
                .on_press(move |s: &mut S, _tx: &mut Tx| {
                    set(s, &key, if open { Value::Null } else { json!(id) });
                    // React mounts `WorkerInstruction` again, so its copy state starts at idle.
                    set(s, &copy_key, Value::Null);
                })
                .child(icon(if open { &DISCLOSURE_OPEN } else { &DISCLOSURE }, 7.0).key("jobs-insp-instruction-tri").color(c.muted))
                .child(text("Instruction").key("jobs-insp-instruction-text").font(sans(10.0, 560.0, rem(1.0))).color(c.muted).single_line()),
        );
    if open {
        instr = instr.child(instruction::<S>(s, job, w));
    }
    instr
}

/// `WorkerInstruction`: the "Task brief" bar with Copy, the text, and the partial note.
fn instruction<S: ShellHost>(s: &S, job: &Job, w: &Worker) -> El {
    let c = colors();
    let copy_key = job_local_key(job, COPY_STATE);
    let copy = local(s, &copy_key).filter(|v| v.get("id").and_then(Value::as_str) == Some(w.id.as_str())).and_then(|v| v.get("state")).and_then(Value::as_str).unwrap_or("idle");
    let empty = w.instruction.is_empty();
    let (text_to_copy, id) = (w.instruction.clone(), w.id.clone());
    let copy_button = row()
        .key("jobs-instr-copy")
        .role("button")
        .label("Copy instruction")
        .focusable(!empty)
        .cursor(if empty { rune::Cursor::Default } else { rune::Cursor::Pointer })
        .gap(5.0)
        .min_h(26.0)
        .px(4.0)
        .py(2.0)
        .center_y()
        .opacity(if empty { 0.5 } else { 1.0 })
        .hover_group_pointer()
        .on_press(move |_s: &mut S, tx: &mut Tx| {
            if text_to_copy.is_empty() {
                return;
            }
            let (key, id) = (copy_key.clone(), id.clone());
            tx.copy_then(text_to_copy.clone(), move |s: &mut S, res, _tx: &mut Tx| {
                set(s, &key, json!({"id": id, "state": if res.is_ok() { "copied" } else { "failed" }}));
            });
        })
        .child(icon(if copy == "copied" { &CHECK } else { &COPY }, 12.0).key("jobs-instr-copy-icon").color(c.muted).group_color(if empty { c.muted } else { c.txt }))
        .child(
            text(match copy {
                "copied" => "Copied",
                "failed" => "Copy failed",
                _ => "Copy",
            })
            .key("jobs-instr-copy-text")
            .role("status")
            .font(sans(10.0, 400.0, 15.0))
            .color(c.muted)
            .group_color(if empty { c.muted } else { c.txt })
            .single_line(),
        );
    let tools = row()
        .key("jobs-instr-tools")
        .w_full()
        .gap(10.0)
        .px(10.0)
        .py(6.0)
        .center_y()
        .justify_between()
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge)
        .border_layout()
        .child(text(format!("Task brief{}", if w.instruction_truncated { " · partial" } else { "" })).key("jobs-instr-label").font(sans(10.0, 400.0, 15.0)).color(c.faint).single_line())
        .child(copy_button);
    let body = if empty { "Instruction unavailable.".to_owned() } else { w.instruction.clone() };
    let prose = col()
        .key("jobs-instr-prose")
        .role("region")
        .label("Worker instruction")
        .w_full()
        .min_w(0.0)
        .max_h(320.0)
        .scroll(rune::ScrollSpec::default())
        .padding(12.0)
        // `ReactMarkdown` with `remarkGfm` and `skipHtml` (`WorkerInstruction.tsx`).
        .child(crate::markdown::view::<S>("jobs-insp-reader-text", &body));
    let mut reader = col().key("jobs-insp-reader").w_full().mt(8.0).radius(7.0).border(1.0, c.edge).fill(c.panel).clip_rounded(7.0).padding(1.0).child(tools).child(prose);
    if w.instruction_truncated {
        reader = reader.child(
            row()
                .key("jobs-instr-note")
                .w_full()
                .px(10.0)
                .py(6.0)
                .border_sides([1.0, 0.0, 0.0, 0.0], c.edge)
                .border_layout()
                .child(text("The source supplied a partial instruction.").key("jobs-instr-note-text").font(sans(10.0, 400.0, 15.0)).color(c.warn).wrap().w_full()),
        );
    }
    reader
}

/// `JobCancellationControl`. The request body stays in local state, so "Retry original stop
/// request" and "Refresh receipt" send the same request id. The POST reply comes from
/// `shell.posted`, the receipt read from `shell.get`, and both are checked against the request
/// (`parseCancellationResult`).
fn cancel<S: ShellHost>(s: &S, view: &View, job: &Job, detail: Option<&Detail>) -> Option<El> {
    let c = colors();
    let finished = terminal(&job.status);
    let key = job_local_key(job, STOP);
    let request = local(s, &key).cloned();
    if finished && request.is_none() {
        return None;
    }
    // A native row with a canonical PM ref stops through that ref (`authorizedJob`).
    let sel = job.pm_selection().cloned()?;
    let bindings: Vec<Value> = detail.map(|d| d.bindings.clone()).unwrap_or_default();
    let complete = detail.is_some_and(|d| d.tasks_complete && !d.bindings.is_empty() && d.bindings.len() == d.task_status.len());
    // The backend refuses a stop for a job of another session.
    let own = job.session_id == view.session;
    let selectable = complete && !finished && own;
    let attempt = request.as_ref().map(|r| attempt(s, &key, r));
    // After a refusal nothing is in flight, so the next press takes the workers of now.
    let request = request.filter(|_| !matches!(&attempt, Some(Attempt::Unknown(e)) if nothing_sent(e)));
    let busy = matches!(attempt, Some(Attempt::Pending));
    let settled = matches!(attempt, Some(Attempt::Receipt(_)));
    let fresh = json!({
        "request_id": format!("00000000-0000-4000-8000-{:012x}", (s.shell().now * 1000.0) as u64 & 0xffff_ffff_ffff),
        "selection": {
            "version": 2,
            "source": sel.get("source").cloned().unwrap_or(json!("harness")),
            "repo": view.repo,
            "session_id": view.session,
            "job_ref": sel.get("job_ref").cloned().unwrap_or(Value::Null),
            "bindings": bindings,
        }
    });
    let can_select_again = match (&attempt, &request) {
        (Some(Attempt::Receipt(r)), Some(req)) => {
            selectable
                && matches!(r.get("outcome").and_then(Value::as_str), Some("stale_binding" | "already_terminal"))
                && fresh.pointer("/selection/bindings") != req.pointer("/selection/bindings")
        }
        _ => false,
    };
    let unavailable = !selectable && request.is_none();
    let label = if settled { "Request recorded" } else if request.is_some() { "Retry original stop request" } else { "Stop selected workers" };
    let off = unavailable || busy || settled;
    let k = key.clone();
    let retained = request.clone();
    let body = fresh.clone();
    let stop = control_button("jobs-stop", label, "Stop selected workers", c.risk, off, move |s: &mut S| {
        send(s, &k, retained.clone().unwrap_or_else(|| body.clone()), Op::Request);
    });
    let mut buttons = row().key("jobs-stop-row").gap(rem(0.5)).child(stop);
    if let Some(req) = request.clone() {
        let k = key.clone();
        buttons = buttons.child(control_button("jobs-stop-receipt", "Refresh receipt", "Refresh cancellation receipt", c.muted, busy, move |s: &mut S| {
            send(s, &k, req.clone(), Op::Receipt);
        }));
    }
    if can_select_again {
        let k = key.clone();
        let body = fresh.clone();
        buttons = buttons.child(control_button("jobs-stop-again", "Stop refreshed workers", "Stop refreshed workers", c.risk, busy, move |s: &mut S| {
            send(s, &k, body.clone(), Op::Request);
        }));
    }
    let message = match &attempt {
        Some(Attempt::Receipt(r)) => cancellation_message(r),
        Some(Attempt::Unknown(m)) => format!("Stop unconfirmed. {m}"),
        Some(Attempt::Pending) => "Awaiting cancellation acknowledgement; stop is unconfirmed.".to_owned(),
        None if !own => "Stop unavailable: this job is not from this session.".to_owned(),
        None if unavailable => "Stop unavailable: missing worker bindings for this job. Refresh the task view.".to_owned(),
        None => String::new(),
    };
    let mut out = col().key("jobs-stop-control").w_full().gap(rem(0.25)).child(buttons);
    if !message.is_empty() {
        out = out.child(text(message).key("jobs-stop-message").font(sans(10.0, 400.0, 15.0)).color(c.muted).wrap().max_w(rem(20.0)));
    }
    Some(out)
}

const CANCEL: &str = "/api/swarm/cancel";

/// The post path of one stop control: `CANCEL` with the control key in the query. The backend
/// routes a POST by its path only, so each control gets its own reply slot in `shell.posted`,
/// and a stop of one job cannot take or clear the reply of another.
fn cancel_slot(control: &str) -> String {
    format!("{CANCEL}?stop={}", data::form(control))
}

/// The backend refused a stop before it sent one (`harness/api/jobs.py`).
fn nothing_sent(err: &str) -> bool {
    err.contains("no new stop request was sent")
}

/// Local key suffix: the last operation of a stop control (`request` or `receipt`).
const STOP_OP: &str = "jobs.stop_op";

#[derive(Clone, Copy)]
enum Op {
    Request,
    Receipt,
}

/// The state of one stop request (React `Attempt`).
enum Attempt {
    Pending,
    Receipt(Value),
    Unknown(String),
}

/// A button of the stop control (`text-ui-10`, `aria-disabled:opacity-50` on the stop button).
fn control_button<S: ShellHost>(key: &'static str, label: &'static str, aria: &'static str, color: Color, off: bool, press: impl Fn(&mut S) + 'static) -> El {
    row()
        .key(key)
        .role("button")
        .label(aria)
        .focusable(true)
        .focus_ring(1.0, 0.0, colors().accent)
        .cursor(rune::Cursor::Pointer)
        .opacity(if off && key == "jobs-stop" { 0.5 } else { 1.0 })
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            if !off {
                press(s)
            }
        })
        .child(text(label).key(format!("{key}-text")).font(sans(10.0, 400.0, 15.0)).color(color).single_line())
}

/// The receipt read of a request (`api.cancellationReceipt`).
fn receipt_path(request: &Value) -> String {
    let sel = request.get("selection").cloned().unwrap_or(Value::Null);
    let mut q = data::job_ref_query(&sel);
    for k in ["source", "repo", "session_id"] {
        q.push((k.to_owned(), sel.get(k).and_then(Value::as_str).unwrap_or_default().to_owned()));
    }
    q.push(("request_id".into(), request.get("request_id").and_then(Value::as_str).unwrap_or_default().to_owned()));
    let query: Vec<String> = q.iter().map(|(k, v)| format!("{}={}", data::form(k), data::form(v))).collect();
    format!("/api/swarm/cancellation-receipt?{}", query.join("&"))
}

fn send<S: ShellHost>(s: &mut S, key: &str, request: Value, op: Op) {
    set(s, key, request.clone());
    match op {
        Op::Request => {
            set(s, &format!("{STOP_OP}:{key}"), json!("request"));
            s.act(Action::Post { path: cancel_slot(key), body: request });
        }
        Op::Receipt => {
            set(s, &format!("{STOP_OP}:{key}"), json!("receipt"));
            s.act(Action::Refresh(receipt_path(&request)));
        }
    }
}

fn attempt<S: ShellHost>(s: &S, key: &str, request: &Value) -> Attempt {
    let shell = s.shell();
    let reply = if local(s, &format!("{STOP_OP}:{key}")).and_then(Value::as_str) == Some("receipt") {
        let path = receipt_path(request);
        if let Some(e) = shell.get_error(&path) {
            Err(e.to_owned())
        } else {
            match shell.get(&path) {
                Some(v) => Ok(v.clone()),
                None => return Attempt::Pending,
            }
        }
    } else {
        let slot = cancel_slot(key);
        if shell.is_posting(&slot) {
            return Attempt::Pending;
        }
        match shell.posted(&slot) {
            Some(r) => r.clone(),
            None => return Attempt::Pending,
        }
    };
    match reply {
        Ok(v) => match parse_cancellation(&v, request) {
            Some(r) => Attempt::Receipt(r),
            None => Attempt::Unknown("Cancellation acknowledgement does not match the selected workers. Refresh the original receipt.".into()),
        },
        Err(e) => Attempt::Unknown(e),
    }
}

/// `jobRefKey`.
fn ref_key(r: Option<&Value>) -> Option<String> {
    let r = r?;
    let id = r.get("job_id")?.as_str()?;
    let state = r.get("state_id")?.as_str()?;
    Some(json!([id, state, r.get("version").cloned().unwrap_or(Value::Null), r.get("incarnation").cloned().unwrap_or(Value::Null)]).to_string())
}

/// `followsBindings`: the same workers, each as it was or one step on (a queued one started, a
/// running one ended). Puppetmaster follows them the same way, and never to a later attempt.
fn follows_bindings(seen: Option<&Value>, used: Option<&Value>) -> bool {
    if bindings_key(seen).is_none() || bindings_key(used).is_none() {
        return false;
    }
    let (Some(seen), Some(used)) = (seen.and_then(Value::as_array), used.and_then(Value::as_array)) else { return false };
    let before: std::collections::HashMap<&str, &Value> = seen.iter().filter_map(|b| Some((b.get("task_id")?.as_str()?, b))).collect();
    let same = |a: &Value, b: &Value, k: &str| a.get(k) == b.get(k);
    seen.len() == used.len()
        && used.iter().all(|now| {
            let Some(then) = now.get("task_id").and_then(Value::as_str).and_then(|id| before.get(id)) else { return false };
            if same(then, now, "generation") && same(then, now, "lease_id") && same(then, now, "owner") {
                return true;
            }
            let count = |b: &Value| b.get("generation").and_then(Value::as_i64);
            let (Some(a), Some(b)) = (count(then), count(now)) else { return false };
            if then.get("lease_id").is_none_or(Value::is_null) { b == a || b == a + 1 } else { b == a && now.get("lease_id").is_none_or(Value::is_null) }
        })
}

/// `bindingsKey`, with the `isBindings` checks: at least one binding, distinct task ids.
fn bindings_key(v: Option<&Value>) -> Option<String> {
    let list = v?.as_array()?;
    if list.is_empty() {
        return None;
    }
    let mut rows: Vec<Value> = Vec::new();
    for b in list {
        let id = b.get("task_id")?.as_str()?;
        rows.push(json!([id, b.get("generation")?, b.get("lease_id")?, b.get("owner")?]));
    }
    rows.sort_by(|a, b| a[0].as_str().cmp(&b[0].as_str()));
    let mut ids: Vec<&str> = list.iter().filter_map(|b| b.get("task_id").and_then(Value::as_str)).collect();
    ids.sort_unstable();
    ids.dedup();
    (ids.len() == list.len()).then(|| Value::Array(rows).to_string())
}

/// `isReceipt`.
fn is_receipt(r: &Value) -> bool {
    ref_key(r.get("job_ref")).is_some()
        && r.get("request_id").is_some_and(Value::is_string)
        && bindings_key(r.get("bindings")).is_some()
        && r.get("revision").and_then(Value::as_i64).is_some_and(|n| n >= 1)
        && matches!(r.get("outcome").and_then(Value::as_str), Some("requested" | "observed_stop" | "stale_binding" | "already_terminal" | "conflict"))
        && matches!(r.get("cleanup").and_then(Value::as_str), Some("unknown" | "partial" | "local_process_exited"))
}

/// `parseCancellationResult`: the receipt when the reply matches the request, else `None`.
fn parse_cancellation(v: &Value, request: &Value) -> Option<Value> {
    let want = request.get("selection")?;
    let got = v.get("selection")?;
    let receipt = v.get("receipt")?;
    let rid = request.get("request_id")?;
    let same = |k: &str| got.get(k).is_some() && got.get(k) == want.get(k);
    let ok = v.get("ok") == Some(&json!(true))
        && got.get("version") == Some(&json!(2))
        && same("source")
        && same("repo")
        && same("session_id")
        && ref_key(got.get("job_ref")).is_some()
        && ref_key(got.get("job_ref")) == ref_key(want.get("job_ref"))
        && follows_bindings(want.get("bindings"), got.get("bindings"))
        && v.get("request_id") == Some(rid)
        && is_receipt(receipt)
        && receipt.get("request_id") == Some(rid)
        && ref_key(receipt.get("job_ref")) == ref_key(want.get("job_ref"))
        && (receipt.get("outcome").and_then(Value::as_str) == Some("conflict") || follows_bindings(want.get("bindings"), receipt.get("bindings")));
    ok.then(|| receipt.clone())
}

/// `cancellationMessage`.
fn cancellation_message(r: &Value) -> String {
    let cleanup = match r.get("cleanup").and_then(Value::as_str) {
        Some("local_process_exited") => "Local process exit recorded; descendants and remote effects remain unresolved.",
        Some("partial") => "Cleanup is partial; remaining effects are unresolved.",
        _ => "Cleanup and remote effects are unknown.",
    };
    match r.get("outcome").and_then(Value::as_str) {
        Some("requested") => format!("Stop requested; awaiting worker acknowledgement. {cleanup}"),
        Some("observed_stop") => format!("Local worker stop observed. {cleanup}"),
        Some("stale_binding") => "Selected worker generation or lease changed. Successor workers were not stopped.".into(),
        Some("already_terminal") => "Selected workers were already terminal. This request did not stop them.".into(),
        _ => "Request ID conflicts with a different set of workers. No new stop was requested.".into(),
    }
}

/// `t` on one line, as CSS `white-space: nowrap` draws it. Rune gives a single-line text with line
/// breaks the height of all its lines, so an icon beside it sits far below the words.
fn one_line(t: &str) -> String {
    t.split_whitespace().collect::<Vec<_>>().join(" ")
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_summary_with_line_breaks_is_one_line() {
        assert_eq!(super::one_line("Smoke test.\n\nKeep it\n  small.\n"), "Smoke test. Keep it small.");
    }

    use super::*;
    use crate::data::Artifact;

    fn roster(workers: Vec<Worker>, expert: Option<&Expert>, count: Option<i64>, coverage: bool) -> Roster<'_> {
        Roster { workers, lifecycle: "running".into(), count, coverage, expert, artifacts: None, usage: None, routes_partial: false, stop: None }
    }

    fn worker(status: &str) -> Worker {
        native_workers(&[native::Task { status: status.into(), ..Default::default() }], &[], None).remove(0)
    }

    #[test]
    fn a_worker_that_covered_a_part_is_partial_and_not_failed() {
        let mut w = Worker { quality: "partial", ..worker("complete") };
        assert_eq!(shown_status(&w), "partial");
        w.status = "running".into();
        assert_eq!(shown_status(&w), "running");
        assert_eq!(worker_name("task-02", "agentic", "Your part: waivers and trades.\nMore."), "02 waivers and trades.");
    }

    #[test]
    fn a_role_name_drops_the_adapter_suffix() {
        assert_eq!(role_name("Builder (codex)", "codex"), "Builder");
        assert_eq!(role_name("Builder (CODEX)", "codex"), "Builder");
        assert_eq!(role_name(" (codex)", "codex"), "(codex)");
        assert_eq!(role_name("  ", "codex"), "Worker");
        assert_eq!(role_name("Builder", ""), "Builder");
        // A cut inside a multi-byte char keeps the whole name.
        assert_eq!(role_name("éé (İx)", "i̇x"), "éé (İx)");
    }

    #[test]
    fn a_native_worker_takes_the_react_model_order() {
        let task = native::Task { task_id: Some("t1".into()), status: "running".into(), model: "m-assigned".into(), model_kind: "assigned".into(), ..Default::default() };
        let forecast = native::Route { model: "m-route".into(), model_kind: "forecast".into(), detail: "cheap".into(), association: "exact".into(), ..Default::default() };
        let w = native_workers(std::slice::from_ref(&task), &[("t1".into(), forecast.clone())], Some("m-header")).remove(0);
        assert_eq!((w.model.as_deref(), w.source.as_str(), w.kind), (Some("m-assigned"), "assigned task model", "assigned"));
        assert_eq!(w.route_detail.as_deref(), Some("Forecast: m-route. cheap"));
        assert_eq!(w.routing.as_deref(), Some("policy unavailable · creator unavailable · exact"));
        assert_eq!(w.id, "native:t1");

        let realized = native::Route { model_kind: "realized".into(), ..forecast.clone() };
        let w = native_workers(std::slice::from_ref(&task), &[("t1".into(), realized)], None).remove(0);
        assert_eq!((w.model.as_deref(), w.kind), (Some("m-route"), "routed"));

        let bare = native::Task { status: "complete".into(), ..Default::default() };
        let w = native_workers(std::slice::from_ref(&bare), &[], Some("m-header")).remove(0);
        assert_eq!((w.model.as_deref(), w.source.as_str(), w.id.as_str()), (Some("m-header"), "job display model", "native:0"));
        let w = native_workers(&[bare], &[], None).remove(0);
        assert_eq!((w.model, w.source.as_str()), (None, "No model recorded"));
    }

    #[test]
    fn metrics_count_only_when_every_worker_is_known() {
        let m = metrics(&roster(vec![worker("complete"), worker("running")], None, None, true));
        assert!(m.all_known);
        assert_eq!(m.values[0].1, "2");
        assert_eq!(m.values[1].1, "1/2");

        let m = metrics(&roster(vec![worker("failed")], None, None, false));
        assert!(!m.all_known);
        assert_eq!(m.values[0].1, "1+");
        assert_eq!(m.values[1].1, "1+");

        // A reported count wins, and a count that differs from the rows is partial coverage.
        let m = metrics(&roster(vec![worker("complete")], None, Some(3), true));
        assert!(!m.all_known);
        assert_eq!(m.values[1].1, "1/3");
    }

    #[test]
    fn evidence_and_tokens_mark_partial_coverage() {
        let e = Expert {
            tasks_complete: true,
            artifacts_partial: true,
            tasks: vec![Task { tokens_in: Some(1000), tokens_out: None, ..Default::default() }],
            artifacts: vec![Artifact { kind: "ROUTING".into(), ..Default::default() }, Artifact { kind: "finding".into(), ..Default::default() }],
            ..Default::default()
        };
        let m = metrics(&roster(vec![worker("running")], Some(&e), None, true));
        assert_eq!(m.values[2].1, "1+");
        assert_eq!(m.values[3].1, "1,000+");
        let m = metrics(&roster(vec![worker("running")], Some(&Expert { tasks_complete: true, ..Default::default() }), None, true));
        assert_eq!(m.values[2].1, "0");
        assert_eq!(m.values[3].1, "unknown");
    }

    #[test]
    fn cost_lines_show_live_rows_only_for_a_live_header() {
        let live = json!({
            "usage": {"cost_known_workers": 2, "selected_workers": 3},
            "cost": {"measured_cost_usd": 1.5, "plan_workers": 1, "source": "terminal_cost_receipt"},
            "updated_at": "t1",
            "completed_at": "t2",
        });
        assert_eq!(
            cost_lines(&live),
            ["Measured $1.50", "1 plan-billed workers", "Source: terminal cost receipt", "Cost coverage: 2/3 selected workers", "Job updated t1", "Completed t2"]
        );
        let pinned = json!({"cost": {"estimated_cost_usd": 0.004, "plan_workers": 1}, "updated_at": "t1"});
        assert_eq!(cost_lines(&pinned), ["Estimated $0.0040", "Source: selected current records"]);
    }

    #[test]
    fn a_missing_coverage_count_writes_nothing() {
        let h = json!({"usage": {"selected_workers": 1200}, "cost": {}});
        assert!(cost_lines(&h).contains(&"Cost coverage: /1200 selected workers".to_owned()));
        assert_eq!(js_count(Some(&json!(null))), "");
        assert_eq!(js_count(Some(&json!(3.0))), "3");
        assert_eq!(js_count(Some(&json!(2.5))), "2.5");
    }

    #[test]
    fn each_stop_control_has_its_own_reply_slot() {
        let a = cancel_slot(&format!("{STOP}:job-a"));
        let b = cancel_slot(&format!("{STOP}:job-b"));
        let native = cancel_slot(&format!("{NATIVE_STOP}:job-a"));
        assert_ne!(a, b);
        assert_ne!(a, native);
        // The backend routes by the path before the query.
        for p in [&a, &b, &native] {
            assert_eq!(p.split('?').next(), Some(CANCEL));
        }
    }

    #[test]
    fn savings_show_only_above_zero_on_a_live_header() {
        let h = json!({"usage": {}, "savings": {"selected_usd": 0.25, "cache_usd": 0.1}});
        let (total, lines) = savings(&h).unwrap();
        assert_eq!(total, 0.25);
        assert_eq!(lines[1], "Cache ~$0.1000");
        assert_eq!(lines.len(), 2);
        assert!(savings(&json!({"usage": {}, "savings": {"selected_usd": 0}})).is_none());
        assert!(savings(&json!({"savings": {"selected_usd": 1}})).is_none());
    }

    fn binding() -> Value {
        json!([{"task_id": "t1", "generation": 1, "lease_id": "l1", "owner": "w1"}])
    }

    fn request() -> Value {
        json!({"request_id": "r1", "selection": {"version": 2, "source": "harness", "repo": "/Users/dev/work", "session_id": "s1",
            "job_ref": {"job_id": "j1", "state_id": "st", "version": 2, "incarnation": "i1"}, "bindings": binding()}})
    }

    fn reply(request_id: &str, outcome: &str) -> Value {
        let req = request();
        json!({"ok": true, "request_id": request_id, "selection": req["selection"],
            "receipt": {"job_ref": req["selection"]["job_ref"], "request_id": request_id, "bindings": binding(), "outcome": outcome, "revision": 4, "cleanup": "unknown"}})
    }

    #[test]
    fn a_matching_reply_is_a_receipt() {
        let r = parse_cancellation(&reply("r1", "requested"), &request()).expect("receipt");
        assert_eq!(cancellation_message(&r), "Stop requested; awaiting worker acknowledgement. Cleanup and remote effects are unknown.");
    }

    #[test]
    fn a_receipt_follows_the_workers_of_a_busy_swarm() {
        let b = |generation: i64, lease: Option<&str>| json!([{"task_id": "t", "generation": generation, "lease_id": lease, "owner": lease}]);
        let follows = |a: &Value, b: &Value| follows_bindings(Some(a), Some(b));
        assert!(follows(&b(3, Some("l")), &b(3, Some("l"))) && follows(&b(3, Some("l")), &b(3, None)), "it ended");
        assert!(follows(&b(3, None), &b(4, Some("n"))), "it started");
        assert!(!follows(&b(3, None), &b(5, Some("n"))) && !follows(&b(3, Some("l")), &b(3, Some("m"))), "a later attempt");
        let many: Vec<Value> = (0..1000).map(|n| json!({"task_id": format!("t{n}"), "generation": 0, "lease_id": null, "owner": null})).collect();
        assert!(follows(&json!(many), &json!(many)));
    }

    #[test]
    fn a_model_has_no_engine_in_its_name() {
        assert_eq!(known_model("agentic/native/gpt-5").as_deref(), Some("gpt-5"));
        assert_eq!(data::display_model("openai/gpt-5"), "openai/gpt-5");
    }

    #[test]
    fn a_worker_of_a_task_list_has_its_task_for_a_name() {
        assert_eq!(worker_name("task-07", "agentic", "Research the range of model 7\n\nThis is your task, 7 of 60."), "07 Research the range of model 7");
        assert_eq!(worker_name("explore", "agentic", "Look around"), "explore");
        assert_eq!(worker_name("task-07", "agentic", ""), "task-07");
    }

    #[test]
    fn another_request_id_is_a_mismatch() {
        assert!(parse_cancellation(&reply("r2", "requested"), &request()).is_none());
    }

    #[test]
    fn the_receipt_path_has_the_react_query() {
        assert_eq!(
            receipt_path(&request()),
            "/api/swarm/cancellation-receipt?job_id=j1&state_id=st&version=2&incarnation=i1&source=harness&repo=%2FUsers%2Fdev%2Fwork&session_id=s1&request_id=r1"
        );
    }
}
