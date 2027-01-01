//! Native jobs: jobs that run in Marionette with no Puppetmaster job behind them. React
//! `SelectedInspection` of `MetadataJobs.tsx` reads `/api/jobs/metadata/local/detail` (the
//! `tasks` lane, then the `routing` lane), fills the worker roster from it (`nativeFact` of
//! `CompactSwarmDashboard.tsx`) and stops the job with `api.swarmCancel` (`nativeStop`).

use crate::data::{self, Job, View};
use marionette_ui::Shell;
use serde_json::{Value, json};

/// `nativeActiveStatuses`.
fn active(status: &str) -> bool {
    data::has(data::NATIVE_ACTIVE, status)
}

/// The summary of a native job (`LocalSummary`).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Summary {
    pub lifecycle: String,
    pub revision: i64,
    pub task_count: Option<i64>,
    pub artifact_count: Option<i64>,
    /// `usage.tokens` when `usage.kind` is `reported`.
    pub tokens: Option<i64>,
    pub created_at: Option<f64>,
    pub updated_at: Option<f64>,
    /// `display.model`.
    pub model: Option<String>,
}

fn summary(v: &Value) -> Option<Summary> {
    if !v.is_object() || v.get("deleted").and_then(Value::as_bool) == Some(true) {
        return None;
    }
    Some(Summary {
        lifecycle: v.get("lifecycle").and_then(Value::as_str).unwrap_or_default().to_owned(),
        revision: v.get("revision").and_then(Value::as_i64).unwrap_or(0),
        task_count: v.get("task_count").and_then(Value::as_i64),
        artifact_count: v.get("artifact_count").and_then(Value::as_i64),
        tokens: (v.pointer("/usage/kind").and_then(Value::as_str) == Some("reported")).then(|| v.pointer("/usage/tokens").and_then(Value::as_i64)).flatten(),
        created_at: v.get("created_at").and_then(Value::as_f64),
        updated_at: v.get("updated_at").and_then(Value::as_f64),
        model: v.pointer("/display/model").and_then(Value::as_str).map(str::trim).filter(|m| !m.is_empty()).map(str::to_owned),
    })
}

/// One task row of the `tasks` lane.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Task {
    pub task_id: Option<String>,
    pub role: String,
    pub instruction: String,
    pub status: String,
    pub adapter: String,
    pub model: String,
    pub model_kind: String,
    pub truncated: bool,
}

/// One route row of the `routing` lane.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Route {
    pub task_id: Option<String>,
    pub association: String,
    pub model: String,
    pub model_kind: String,
    pub policy: String,
    pub created_by: String,
    pub detail: String,
}

/// One lane reply (`LocalDetail`), when its page is `complete` or `partial`.
#[derive(Clone, Debug, Default)]
pub struct Lane {
    pub revision: i64,
    pub complete: bool,
    pub summary: Option<Summary>,
    pub rows: Vec<Value>,
    pub missing: Vec<String>,
    /// Why the worker failed (`selected_context.failure`), or nothing.
    pub failure: String,
}

/// `parseLocalDetail` (the checks that change what the view shows): the lane name, the job and
/// an observed page.
pub fn lane(v: &Value, want: &str, job_id: &str) -> Option<Lane> {
    if v.get("lane").and_then(Value::as_str) != Some(want) || v.pointer("/local_ref/job_id").and_then(Value::as_str) != Some(job_id) {
        return None;
    }
    let outcome = v.pointer("/page/outcome").and_then(Value::as_str)?;
    if !matches!(outcome, "complete" | "partial") {
        return None;
    }
    Some(Lane {
        revision: v.pointer("/page/revision").and_then(Value::as_i64).unwrap_or(0),
        complete: outcome == "complete",
        summary: v.get("summary").and_then(summary),
        rows: v.get("rows").and_then(Value::as_array).cloned().unwrap_or_default(),
        missing: v.get("missing").and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str).map(str::to_owned).collect(),
        failure: v.pointer("/selected_context/failure/text").and_then(Value::as_str).unwrap_or_default().to_owned(),
    })
}

fn st(v: &Value, k: &str) -> String {
    v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned()
}

fn task_id(v: &Value) -> Option<String> {
    v.get("task_id").and_then(Value::as_str).filter(|t| !t.is_empty()).map(str::to_owned)
}

pub fn tasks(l: &Lane) -> Vec<Task> {
    l.rows
        .iter()
        .map(|r| Task {
            task_id: task_id(r),
            role: st(r, "role"),
            instruction: st(r, "instruction"),
            status: st(r, "status"),
            adapter: st(r, "adapter"),
            model: st(r, "model"),
            model_kind: st(r, "model_kind"),
            truncated: r.get("truncated").and_then(Value::as_bool).unwrap_or(false),
        })
        .collect()
}

/// `nativeRouteByTask`: the last route of each task with a known association.
pub fn routes(l: &Lane) -> Vec<(String, Route)> {
    let mut out: Vec<(String, Route)> = Vec::new();
    for r in &l.rows {
        let route = Route {
            task_id: task_id(r),
            association: st(r, "association"),
            model: st(r, "model"),
            model_kind: st(r, "model_kind"),
            policy: st(r, "policy"),
            created_by: st(r, "created_by"),
            detail: st(r, "detail"),
        };
        let Some(id) = route.task_id.clone().filter(|_| route.association != "unavailable") else { continue };
        out.retain(|(k, _)| *k != id);
        out.push((id, route));
    }
    out
}

/// What the panel knows of one native job.
#[derive(Clone, Debug, Default)]
pub struct Native {
    /// `nativeSummary`: the summary of the newest fresh lane reply, else the listed row.
    pub summary: Option<Summary>,
    /// `nativeFresh`: the last read of the summary worked. A listed row that is newer than the lane
    /// replies counts, because each step of a running job makes one.
    pub fresh: bool,
    pub tasks: Option<Lane>,
    pub routing: Option<Lane>,
}

impl Native {
    /// `workerCoverage` of a native roster.
    pub fn workers_complete(&self) -> bool {
        let rev = self.summary.as_ref().map(|s| s.revision);
        self.fresh && self.tasks.as_ref().is_some_and(|t| t.complete && Some(t.revision) == rev)
    }

    /// `nativeRouteCoverage`: `None` while the routing lane is unread.
    pub fn routes_complete(&self) -> Option<bool> {
        let r = self.routing.as_ref()?;
        let rev = self.summary.as_ref().map(|s| s.revision);
        Some(
            self.fresh
                && r.complete
                && Some(r.revision) == rev
                && self.tasks.as_ref().map(|t| t.revision) == Some(r.revision)
                && !r.missing.iter().any(|m| m == "frontend_routing_limit"),
        )
    }

    /// The activity line (`since`): the time of the last update while the job is active.
    pub fn activity_at(&self) -> Option<f64> {
        let s = self.summary.as_ref().filter(|s| active(&s.lifecycle))?;
        s.updated_at.or(s.created_at)
    }
}

/// The incarnation of a native job (the second part of its key `["local", inc, id]`).
pub fn incarnation(job: &Job) -> Option<String> {
    serde_json::from_str::<Value>(&job.key).ok()?.get(1)?.as_str().map(str::to_owned)
}

/// The row of `job` in the native history list.
fn listed(shell: &Shell, view: &View, job: &Job) -> Option<Summary> {
    let rows = shell.get(&view.local_path())?.get("rows")?.as_array()?;
    rows.iter().find(|r| r.pointer("/local_ref/job_id").and_then(Value::as_str) == Some(job.id.as_str())).and_then(summary)
}

pub fn tasks_path(view: &View, job: &Job) -> Option<String> {
    Some(view.local_detail_path(&job.id, &incarnation(job)?, "tasks"))
}

pub fn routing_path(view: &View, job: &Job) -> Option<String> {
    Some(view.local_detail_path(&job.id, &incarnation(job)?, "routing"))
}

/// The native job reads that React makes when the row opens (`initialNativeRead`,
/// `initialRoutingRead`): none for a command or a wave, the `routing` lane only after the
/// `tasks` lane.
pub fn wants(shell: &Shell, view: &View, job: &Job) -> Vec<String> {
    if !job.local || job.native_activity() || view.local.as_deref() != incarnation(job).as_deref() {
        return Vec::new();
    }
    let Some(tasks) = tasks_path(view, job) else { return Vec::new() };
    let mut out = vec![tasks];
    if read(shell, view, job).tasks.is_some()
        && let Some(r) = routing_path(view, job)
    {
        out.push(r);
    }
    out
}

pub fn read(shell: &Shell, view: &View, job: &Job) -> Native {
    let listed = listed(shell, view, job);
    let get = |p: Option<String>, name: &str| p.and_then(|p| shell.get(&p).cloned()).and_then(|v| lane(&v, name, &job.id));
    let tasks = get(tasks_path(view, job), "tasks");
    let routing = get(routing_path(view, job), "routing");
    let floor = listed.as_ref().map_or(0, |s| s.revision);
    let observed = [tasks.as_ref(), routing.as_ref()]
        .into_iter()
        .flatten()
        .filter_map(|l| l.summary.clone())
        .filter(|s| s.revision >= floor)
        .max_by_key(|s| s.revision);
    let fresh = observed.is_some() || (listed.is_some() && shell.get_error(&view.local_path()).is_none());
    Native { fresh, summary: observed.or(listed), tasks, routing }
}

/// `selectNativeMetadataControl`: the stop selection of a native job, or `None` when the
/// control API does not support this identity.
pub fn control(job: &Job, view: &View) -> Option<Value> {
    let inc = incarnation(job)?;
    let id_ok = job.id.len() <= 256 && job.id.strip_prefix("local-").is_some_and(|r| !r.is_empty() && r.chars().all(word));
    let inc_ok = (1..=128).contains(&inc.len()) && inc.chars().all(word);
    (id_ok && inc_ok && !view.repo.is_empty() && !view.session.is_empty()).then(|| {
        json!({"version": 1, "source": "local", "repo": view.repo, "session_id": view.session,
            "local_incarnation": inc, "job_ref": {"job_id": job.id, "state_id": null}})
    })
}

fn word(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_' || c == '-'
}

/// `relativeSince`: "12s ago", "3m ago", "2h ago". `at` is in seconds or in milliseconds.
pub fn since(at: Option<f64>, now: f64) -> String {
    let Some(t) = at.filter(|t| t.is_finite()) else { return String::new() };
    let t = if t < 1e12 { t } else { t / 1000.0 };
    let secs = (now - t).round().max(0.0) as i64;
    if secs < 60 {
        format!("{secs}s ago")
    } else if secs / 60 < 60 {
        format!("{}m ago", secs / 60)
    } else {
        format!("{}h ago", secs / 3600)
    }
}

/// The notice after the stop request was answered (`nativeStop`). `Err` is a failed request.
pub fn stop_reply(reply: &Result<Value, String>) -> (bool, String) {
    match reply {
        Err(_) => (false, "Stop outcome is unconfirmed. Inspect the job before retrying.".into()),
        Ok(v) if v.get("ok").and_then(Value::as_bool) != Some(true) => {
            (false, v.get("error").and_then(Value::as_str).filter(|e| !e.is_empty()).unwrap_or("Stop was refused.").to_owned())
        }
        Ok(_) => (true, "Stop request accepted; awaiting lifecycle observation.".into()),
    }
}

/// The notice after the refresh that follows an accepted stop (`nativeStop`).
pub fn refresh_notice(native: &Native, refreshed: bool) -> &'static str {
    match native.summary.as_ref() {
        Some(s) if refreshed && native.fresh => {
            if active(&s.lifecycle) {
                "Stop request accepted; awaiting lifecycle observation. Retry inspection to check again."
            } else {
                "Stop request accepted; selected lifecycle observation refreshed."
            }
        }
        _ => "Stop request accepted; selected refresh was not confirmed. Retry inspection to observe the outcome.",
    }
}

/// `stopNotice`: after an accepted stop, a fresh terminal lifecycle replaces the notice.
pub fn stop_notice(native: &Native, acknowledged: bool, notice: &str) -> String {
    match native.summary.as_ref() {
        Some(s) if acknowledged && native.fresh && !active(&s.lifecycle) => format!("Stop request accepted; observed lifecycle: {}.", s.lifecycle),
        _ => notice.to_owned(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn job() -> Job {
        Job { key: json!(["local", "inc1", "local-swarm-1"]).to_string(), id: "local-swarm-1".into(), local: true, job_kind: "run_swarm".into(), ..Default::default() }
    }

    fn view() -> View {
        View { session: "s1".into(), repo: "/Users/dev/work".into(), generation: "g1".into(), known: true, refreshing: false, sources: Vec::new(), unavailable: false, local: Some("inc1".into()), local_active: false, no_workers_lane: false, missing: Vec::new() }
    }

    fn reply(lane: &str, revision: i64, lifecycle: &str, rows: Value) -> Value {
        json!({"lane": lane, "local_ref": {"job_id": "local-swarm-1", "incarnation": "inc1"}, "page": {"outcome": "complete", "revision": revision},
            "summary": {"lifecycle": lifecycle, "revision": revision, "updated_at": 100.0}, "rows": rows})
    }

    #[test]
    fn the_tasks_path_has_the_react_query() {
        assert_eq!(
            tasks_path(&view(), &job()).unwrap(),
            "/api/jobs/metadata/local/detail?session_id=s1&repo=%2FUsers%2Fdev%2Fwork&scope=all&view_generation=g1&include_context=true&job_id=local-swarm-1&incarnation=inc1&lane=tasks"
        );
    }

    #[test]
    fn routing_is_read_only_after_tasks() {
        let mut sh = Shell::default();
        assert_eq!(wants(&sh, &view(), &job()).len(), 1);
        sh.get.insert(tasks_path(&view(), &job()).unwrap(), reply("tasks", 3, "running", json!([])));
        assert_eq!(wants(&sh, &view(), &job()).len(), 2);
        let mut cmd = job();
        cmd.job_kind = "run_command".into();
        assert!(wants(&sh, &view(), &cmd).is_empty());
    }

    #[test]
    fn a_listed_row_newer_than_the_lanes_is_fresh() {
        let mut sh = Shell::default();
        sh.get.insert(view().local_path(), json!({"rows": [{"local_ref": {"job_id": "local-swarm-1", "incarnation": "inc1"}, "lifecycle": "running", "revision": 5}]}));
        sh.get.insert(tasks_path(&view(), &job()).unwrap(), reply("tasks", 3, "running", json!([])));
        let n = read(&sh, &view(), &job());
        assert!(n.fresh && !n.workers_complete());
        assert_eq!(n.summary.unwrap().revision, 5);
        sh.get_errors.insert(view().local_path(), "timeout".into());
        assert!(!read(&sh, &view(), &job()).fresh);
        sh.get.insert(tasks_path(&view(), &job()).unwrap(), reply("tasks", 5, "complete", json!([])));
        let n = read(&sh, &view(), &job());
        assert!(n.fresh && n.workers_complete());
        assert_eq!(stop_notice(&n, true, "x"), "Stop request accepted; observed lifecycle: complete.");
        assert_eq!(stop_notice(&n, false, "x"), "x");
    }

    #[test]
    fn the_last_route_of_a_task_wins_and_unassociated_routes_drop() {
        let l = lane(&reply("routing", 2, "running", json!([
            {"task_id": "t1", "association": "explicit", "model": "a", "model_kind": "forecast"},
            {"task_id": null, "association": "unavailable", "model": "b", "model_kind": "forecast"},
            {"task_id": "t1", "association": "explicit", "model": "c", "model_kind": "realized"},
        ])), "routing", "local-swarm-1").unwrap();
        let r = routes(&l);
        assert_eq!(r.len(), 1);
        assert_eq!(r[0].1.model, "c");
        assert!(lane(&reply("tasks", 2, "running", json!([])), "routing", "local-swarm-1").is_none());
    }

    #[test]
    fn control_needs_a_supported_identity() {
        let sel = control(&job(), &view()).unwrap();
        assert_eq!(sel["local_incarnation"], "inc1");
        assert_eq!(sel["job_ref"]["state_id"], Value::Null);
        let mut bad = job();
        bad.id = "job_1".into();
        assert!(control(&bad, &view()).is_none());
        let mut v = view();
        v.session.clear();
        assert!(control(&job(), &v).is_none());
    }

    #[test]
    fn stop_replies_and_refresh_notices() {
        assert_eq!(stop_reply(&Err("HTTP 500".into())).1, "Stop outcome is unconfirmed. Inspect the job before retrying.");
        assert_eq!(stop_reply(&Ok(json!({"ok": false}))), (false, "Stop was refused.".to_owned()));
        assert_eq!(stop_reply(&Ok(json!({"ok": false, "error": "no"}))).1, "no");
        assert!(stop_reply(&Ok(json!({"ok": true}))).0);
        let n = Native { fresh: true, summary: Some(Summary { lifecycle: "running".into(), ..Default::default() }), ..Default::default() };
        assert!(refresh_notice(&n, true).contains("Retry inspection to check again"));
        assert!(refresh_notice(&n, false).contains("was not confirmed"));
    }

    #[test]
    fn since_reads_seconds_and_milliseconds() {
        assert_eq!(since(Some(90.0), 100.0), "10s ago");
        assert_eq!(since(Some(100_000.0), 100_000.0 + 125.0), "2m ago");
        assert_eq!(since(Some(1_000_000_000_000.0), 1_000_000_000.0 + 7300.0), "2h ago");
        assert_eq!(since(None, 1.0), "");
    }
}
