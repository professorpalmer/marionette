//! The data of the Jobs panel, read as the React job metadata store reads it
//! (`lib/jobMetadata.ts`, `lib/localJobMetadata.ts`, `lib/jobMetadataContext.tsx`).
//!
//! The panel reads `GET /api/jobs/metadata/view`, then one history snapshot of each store
//! (`/api/jobs/metadata?...&mode=snapshot`), the native history (`/api/jobs/metadata/local?...`)
//! when the view has a native incarnation, and the detail of each expanded job.

use crate::walk;
use marionette_ui::Shell;
use serde_json::{Value, json};
use std::collections::HashMap;

pub const VIEW: &str = "/api/jobs/metadata/view";

/// `pmActiveStatuses` (`jobMetadata.ts`).
pub const PM_ACTIVE: &[&str] = &["queued", "running", "stitching", "in_progress", "pending", "started"];
/// `nativeActiveStatuses` (`localJobMetadata.ts`).
pub const NATIVE_ACTIVE: &[&str] = &["registered", "queued", "pending", "running", "in_progress", "started", "stitching"];
/// `nativeAttentionStatuses`.
pub const NATIVE_ATTENTION: &[&str] = &["stalled", "failed", "timeout", "timed_out", "truncated", "partial", "unknown"];
/// `terminal` (`MetadataJobs.tsx`).
pub const TERMINAL: &[&str] = &["completed", "complete", "done", "failed", "cancelled", "timeout", "timed_out", "truncated", "partial", "interrupted"];
pub const SUCCEEDED: &[&str] = &["completed", "complete", "done"];
/// `failedOutcomeStatuses` (`MetadataOutcomeChrome.tsx`).
pub const FAILED: &[&str] = &["failed", "timeout", "timed_out", "truncated", "interrupted"];

pub fn has(list: &[&str], s: &str) -> bool {
    list.contains(&s)
}

/// `metadataOutcomeLabel`.
pub fn outcome_label(status: &str) -> &str {
    if has(FAILED, status) && status != "interrupted" { "failed" } else { status }
}

fn s(v: &Value, k: &str) -> String {
    v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned()
}

/// `URLSearchParams` encoding (`application/x-www-form-urlencoded`).
pub fn form(v: &str) -> String {
    let mut out = String::new();
    for b in v.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'*' => out.push(b as char),
            b' ' => out.push('+'),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

fn query(pairs: &[(&str, &str)]) -> String {
    pairs.iter().map(|(k, v)| format!("{k}={}", form(v))).collect::<Vec<_>>().join("&")
}

/// One store of the view.
#[derive(Clone, Debug)]
pub struct Source {
    pub source: String,
    pub state_id: String,
    pub cross_project: bool,
    /// The store had a database when the view found it.
    pub available: bool,
}

/// The reply of `GET /api/jobs/metadata/view` (`parseMetadataView`).
#[derive(Clone, Debug)]
pub struct View {
    pub session: String,
    pub repo: String,
    pub generation: String,
    pub known: bool,
    pub refreshing: bool,
    pub sources: Vec<Source>,
    /// A store of the view is not available.
    pub unavailable: bool,
    /// The native incarnation, when the view has a native store.
    pub local: Option<String>,
    /// The native store has an `active` lane.
    pub local_active: bool,
    /// An older backend refused the `workers` lane, so the native list is its `history` lane.
    pub no_workers_lane: bool,
    /// `missing`: `sources_not_refreshed` asks for a source refresh.
    pub missing: Vec<String>,
}

/// `POST {view_generation}` finds the job stores of the view (`client.refresh`).
pub const REFRESH: &str = "/api/jobs/metadata/view/refresh";

/// The pins path: the header lane of the React store (`refreshHeaders`).
pub const PINS: &str = "/api/jobs/metadata/pins";

impl View {
    /// The context of a POST (`view.context`): the view reads all scopes.
    pub fn post_context(&self) -> Value {
        json!({"session_id": self.session, "repo": self.repo, "scope": "all", "view_generation": self.generation})
    }

    /// `captureKey`: one source refresh for each view capture.
    pub fn capture_key(&self) -> String {
        json!([self.repo, self.session, self.generation, self.local]).to_string()
    }

    /// `advance` refreshes the sources once when the view has not found them yet.
    pub fn needs_sources(&self) -> bool {
        !self.refreshing && self.missing.iter().any(|m| m == "sources_not_refreshed")
    }

    /// The mark of a source refresh that is due: the view has not found its stores yet, or a store
    /// got its database after that. Each mark gets one refresh.
    pub fn refresh_due(&self, shell: &Shell) -> Option<String> {
        if self.needs_sources() {
            return Some(self.capture_key());
        }
        if self.refreshing {
            return None;
        }
        let unread = |v: &Value| v.get("missing").and_then(Value::as_array).is_some_and(|m| m.iter().any(|w| w == "sources_not_refreshed"));
        let late: Vec<&str> = self
            .sources
            .iter()
            .filter(|x| !x.available && !x.cross_project && shell.get(&self.list_path(x)).is_some_and(unread))
            .map(|x| x.state_id.as_str())
            .collect();
        (!late.is_empty()).then(|| json!([self.repo, self.session, late]).to_string())
    }

    /// The backend could not find the stores. Only a new source refresh ends this state.
    pub fn discovery_failed(&self) -> bool {
        !self.known && !self.refreshing && self.missing.iter().any(|m| m == "source_discovery_unavailable")
    }

    pub fn read(shell: &Shell) -> Option<Self> {
        let v = shell.get(VIEW)?;
        let ctx = v.get("context")?;
        let native = v.get("local").filter(|l| l.get("available").and_then(Value::as_bool) == Some(true));
        let sources = || v.get("sources").and_then(Value::as_array).into_iter().flatten();
        let mut view = Self {
            session: s(ctx, "session_id"),
            repo: s(ctx, "repo"),
            generation: s(ctx, "view_generation"),
            known: v.get("availability").and_then(Value::as_str) == Some("known"),
            refreshing: v.get("refreshing").and_then(Value::as_bool).unwrap_or(false),
            sources: sources()
                .map(|x| Source {
                    source: s(x, "source"),
                    state_id: s(x, "state_id"),
                    cross_project: x.get("cross_project").and_then(Value::as_bool).unwrap_or(false),
                    available: x.get("available").and_then(Value::as_bool) != Some(false),
                })
                .collect(),
            unavailable: sources().any(|x| x.get("available").and_then(Value::as_bool) == Some(false)),
            local: native.map(|l| s(l, "incarnation")),
            local_active: native.and_then(|l| l.get("lanes")).and_then(Value::as_array).is_some_and(|l| l.iter().any(|x| x.as_str() == Some("active"))),
            no_workers_lane: false,
            missing: v.get("missing").and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str).map(str::to_owned).collect(),
        };
        view.no_workers_lane = shell.get_error(&view.local_path()).is_some_and(|e| e.contains("HTTP 400"));
        Some(view)
    }

    /// The four context parameters, in the order of `new URLSearchParams(context)`.
    fn context(&self) -> Vec<(&str, &str)> {
        vec![("session_id", self.session.as_str()), ("repo", self.repo.as_str()), ("scope", "all"), ("view_generation", self.generation.as_str())]
    }

    /// `metadataListPath` for the history stream of `src`. A store of another project gives no
    /// history (HTTP 400), so its path is the list of its running jobs.
    pub fn list_path(&self, src: &Source) -> String {
        self.stream_path(src, src.cross_project.then_some("running"))
    }

    /// `metadataListPath` for the jobs of `src` with lifecycle `status`.
    pub fn status_path(&self, src: &Source, status: &str) -> String {
        self.stream_path(src, Some(status))
    }

    fn stream_path(&self, src: &Source, status: Option<&str>) -> String {
        let mut p = self.context();
        p.extend([("source", src.source.as_str()), ("state_id", src.state_id.as_str()), ("mode", "snapshot")]);
        p.extend(status.map(|st| ("status", st)));
        format!("/api/jobs/metadata?{}", query(&p))
    }

    /// The first pages that cover the whole history of a store (`status: null`). The list of a store
    /// with no database says when it gets one.
    pub fn history_paths(&self) -> Vec<String> {
        self.sources.iter().filter(|src| !src.cross_project).map(|src| self.list_path(src)).collect()
    }

    /// The status streams of `metadataStreams`: each active status of each store, the stores of
    /// this project first.
    pub fn status_paths(&self) -> Vec<String> {
        let of = |cross: bool| self.sources.iter().filter(move |src| src.available && src.cross_project == cross).flat_map(move |src| PM_ACTIVE.iter().map(move |st| self.status_path(src, st)));
        of(false).chain(of(true)).collect()
    }

    /// The page after `base` that starts at `cursor`.
    pub fn cursor_path(base: &str, cursor: &str) -> String {
        format!("{base}&cursor={}", form(cursor))
    }

    /// The native history with no commands, newest first.
    pub fn local_path(&self) -> String {
        let mut p = self.context();
        p.extend([("mode", "snapshot"), ("lane", if self.no_workers_lane { "history" } else { "workers" })]);
        format!("/api/jobs/metadata/local?{}", query(&p))
    }

    /// `localPath` for the native jobs that run now.
    pub fn local_active_path(&self) -> String {
        let mut p = self.context();
        p.extend([("mode", "snapshot"), ("lane", "active")]);
        format!("/api/jobs/metadata/local?{}", query(&p))
    }

    /// `client.localDetail` with `includeContext`: one lane (`tasks`, `routing`) of a native job.
    pub fn local_detail_path(&self, job_id: &str, incarnation: &str, lane: &str) -> String {
        let mut p = self.context();
        p.extend([("include_context", "true"), ("job_id", job_id), ("incarnation", incarnation), ("lane", lane)]);
        format!("/api/jobs/metadata/local/detail?{}", query(&p))
    }

    /// `/api/jobs/metadata/detail?...` for a PM selection.
    pub fn detail_path(&self, sel: &Value) -> Option<String> {
        let r = sel.get("job_ref")?;
        let version = r.get("version").and_then(Value::as_i64).unwrap_or(1).to_string();
        let mut p = self.context();
        let (source, job, state, inc) = (s(sel, "source"), s(r, "job_id"), s(r, "state_id"), s(r, "incarnation"));
        p.extend([("source", source.as_str()), ("job_id", job.as_str()), ("state_id", state.as_str()), ("version", version.as_str())]);
        if version == "2" {
            p.push(("incarnation", inc.as_str()));
        }
        Some(format!("/api/jobs/metadata/detail?{}", query(&p)))
    }
}

/// `jobRefQuery` for `/api/dashboard` and `/api/swarm/cancellation-receipt`.
pub fn job_ref_query(sel: &Value) -> Vec<(String, String)> {
    let Some(r) = sel.get("job_ref") else { return Vec::new() };
    let mut out = vec![("job_id".to_owned(), s(r, "job_id")), ("state_id".to_owned(), s(r, "state_id"))];
    if r.get("version").and_then(Value::as_i64) == Some(2) {
        out.push(("version".into(), "2".into()));
        out.push(("incarnation".into(), s(r, "incarnation")));
    }
    out
}

pub fn dashboard_path(job: &Job, repo: &str) -> String {
    let mut p: Vec<(String, String)> = Vec::new();
    let deep = job.pm_selection().and_then(|sel| sel.pointer("/job_ref/job_id")).and_then(Value::as_str).map(str::to_owned).unwrap_or_else(|| if job.id.starts_with("job_") { job.id.clone() } else { String::new() });
    if deep.starts_with("job_") {
        p.push(("job".into(), deep));
    }
    if !repo.is_empty() {
        p.push(("repo".into(), repo.to_owned()));
    }
    if let Some(sel) = job.pm_selection() {
        p.extend(job_ref_query(sel));
    }
    let q: Vec<(&str, &str)> = p.iter().map(|(k, v)| (k.as_str(), v.as_str())).collect();
    if q.is_empty() { "/api/dashboard".into() } else { format!("/api/dashboard?{}", query(&q)) }
}

/// One job row of the tracker (`Job` from `metadataJobs`).
#[derive(Clone, Debug, Default)]
pub struct Job {
    pub key: String,
    pub id: String,
    pub status: String,
    pub goal: String,
    pub session_id: String,
    pub cross_project: bool,
    pub local: bool,
    pub job_kind: String,
    pub adapter: String,
    /// The PM selection (`row.selection`).
    pub selection: Option<Value>,
    /// The native `created_at` (seconds, as React keeps it).
    pub created_at: Option<f64>,
    /// The time of the last change of a native job (seconds). For a job that ended, its end.
    pub ended_at: Option<f64>,
    /// The number of workers that the list names (`task_count`).
    pub workers: Option<i64>,
    /// A native job: the PM selection of its `canonical` ref (`canonicalExpertSelection`).
    pub canonical: Option<Value>,
    /// A PM job: the ids of the native rows that it replaces (`canonical_aliases`).
    pub aliases: Vec<String>,
    /// A native worker of one `run_parallel` call: the id of its wave row.
    pub wave: String,
    /// The words that the tasks of the wave share (`goal_preview` of the wave row), if any.
    pub wave_title: String,
}

impl Job {
    /// The PM selection of the job: its own, else its canonical ref (`expertLookupKey`,
    /// `authorizedJob`, `popOutBoard`).
    pub fn pm_selection(&self) -> Option<&Value> {
        self.selection.as_ref().or(self.canonical.as_ref())
    }
    /// `isActive`.
    pub fn active(&self) -> bool {
        has(if self.local { NATIVE_ACTIVE } else { PM_ACTIVE }, &self.status)
    }
    /// `isFinished`: PM stalled is terminal for liveness.
    pub fn finished(&self) -> bool {
        has(TERMINAL, &self.status) || (!self.local && self.status == "stalled")
    }
    /// `isNativeActivity`.
    pub fn native_activity(&self) -> bool {
        self.local && matches!(self.job_kind.as_str(), "run_command" | "run_command_batch" | "parallel_wave")
    }
    /// `isSwarmTrackerJob` (`jobClassification.ts`).
    pub fn tracker(&self) -> bool {
        let id = self.id.trim().to_lowercase();
        let (kind, adapter) = (self.job_kind.trim().to_lowercase(), self.adapter.trim().to_lowercase());
        let excluded = |v: &str| matches!(v, "command" | "command_batch" | "parallel_wave");
        if id.starts_with("local-wave-") || kind == "parallel_wave" || adapter == "parallel_wave" {
            return false;
        }
        if matches!(kind.as_str(), "run_command" | "run_command_batch") || id.starts_with("local-cmd-") || id.starts_with("local-cmdbatch-") {
            return false;
        }
        let hire = matches!(kind.as_str(), "run_swarm" | "run_implement") || self.id.trim().starts_with("job_") || id.starts_with("local-swarm-") || id.starts_with("local-impl-");
        hire || !(excluded(&kind) || excluded(&adapter))
    }
}

/// `metadataSelectionKey`.
pub fn selection_key(sel: &Value) -> String {
    let r = sel.get("job_ref").cloned().unwrap_or(Value::Null);
    let mut parts = vec![json!(s(sel, "source")), json!(s(&r, "state_id")), json!(s(&r, "job_id")), json!(s(sel, "session_id")), json!(s(sel, "repo"))];
    if r.get("version").and_then(Value::as_i64) == Some(2) {
        parts.push(json!(2));
        parts.push(json!(s(&r, "incarnation")));
    }
    Value::Array(parts).to_string()
}

/// What the stores gave.
pub enum Lists {
    /// No view yet, or the view finds no store yet.
    Pending,
    /// A read gave a reply that does not parse, or no list has a reply and a read failed (React
    /// `state.error`).
    Failed,
    /// `limited`: the lists hold more jobs than the panel keeps (`displayLimited`).
    Ready { jobs: Vec<Job>, settled: bool, limited: bool },
}

/// `mergeMetadataRows`: the panel keeps 200 PM rows and 100 native rows.
pub const PM_MAX: usize = 200;
pub const LOCAL_MAX: usize = 100;

/// One list row and whether the last read of its list failed.
#[derive(Clone, Copy)]
pub struct Listed<'a> {
    pub row: &'a Value,
    pub stale: bool,
}

/// The rows of `pages` with one row for each key. The highest revision wins, then a fresh row,
/// then the first one. Deleted rows go after that, so a removal hides an older row. Over `max`
/// rows, the rows that can still change stay first, then the newest rows. The flag says that rows
/// were cut.
fn merge<'a>(pages: Vec<Listed<'a>>, key: impl Fn(&Value) -> Option<String>, max: usize) -> (Vec<Listed<'a>>, bool) {
    let revision = |r: &Value| r.get("revision").and_then(Value::as_i64).unwrap_or(0);
    let mut at: HashMap<String, usize> = HashMap::new();
    let mut out: Vec<Listed<'a>> = Vec::new();
    for l in pages {
        let Some(k) = key(l.row) else { continue };
        let Some(i) = at.get(&k).copied() else {
            at.insert(k, out.len());
            out.push(l);
            continue;
        };
        let (was, is) = (revision(out[i].row), revision(l.row));
        if is > was || (is == was && out[i].stale && !l.stale) {
            out[i] = l;
        }
    }
    out.retain(|l| l.row.get("deleted").and_then(Value::as_bool) != Some(true));
    let cut = out.len() > max;
    if cut {
        let ended = |l: &Listed| !l.row.get("lifecycle").and_then(Value::as_str).is_some_and(|s| has(NATIVE_ACTIVE, s));
        let created = |l: &Listed| l.row.get("created_at").and_then(Value::as_f64).unwrap_or(0.0);
        out.sort_by(|a, b| ended(a).cmp(&ended(b)).then(created(b).total_cmp(&created(a))));
        out.truncate(max);
    }
    (out, cut)
}

/// The rows of the stored reply of `path`.
fn listed<'a>(shell: &'a Shell, path: &str, out: &mut Vec<Listed<'a>>) {
    let stale = shell.get_error(path).is_some();
    if let Some(v) = shell.get.get(path).filter(|v| list_ok(v)) {
        out.extend(v.get("rows").and_then(Value::as_array).into_iter().flatten().map(|row| Listed { row, stale }));
    }
}

/// The rows of the older pages of `path` (see `walk`).
fn older<'a>(shell: &'a Shell, path: &str, out: &mut Vec<Listed<'a>>) {
    let stale = shell.get_error(path).is_some();
    out.extend(walk::rows(shell.local(walk::OLDER).and_then(|o| o.get(path))).map(|row| Listed { row, stale }));
}

/// The PM rows of all lists of the view: the history, its older pages and the status lists.
pub fn pm_rows<'a>(shell: &'a Shell, view: &View) -> (Vec<Listed<'a>>, bool) {
    let mut all = Vec::new();
    for p in view.history_paths() {
        listed(shell, &p, &mut all);
        older(shell, &p, &mut all);
    }
    for p in view.status_paths() {
        listed(shell, &p, &mut all);
    }
    merge(all, |r| r.get("selection").map(selection_key), PM_MAX)
}

/// The native rows of the history, its older pages and the active lane.
fn local_rows<'a>(shell: &'a Shell, view: &View) -> (Vec<Listed<'a>>, bool) {
    let Some(inc) = &view.local else { return (Vec::new(), false) };
    let mut all = Vec::new();
    listed(shell, &view.local_path(), &mut all);
    older(shell, &view.local_path(), &mut all);
    if view.local_active {
        listed(shell, &view.local_active_path(), &mut all);
    }
    let key = |r: &Value| {
        // The panel shows no command, so a command takes no place of a worker.
        if matches!(r.get("kind").and_then(Value::as_str), Some("run_command" | "run_command_batch")) {
            return None;
        }
        let (id, incarnation) = (s(r.get("local_ref")?, "job_id"), s(r.get("local_ref")?, "incarnation"));
        (!id.is_empty() && incarnation == *inc).then_some(id)
    };
    merge(all, key, LOCAL_MAX)
}

/// `parseMetadataList` accepts a page with `rows` and a `page`.
fn list_ok(v: &Value) -> bool {
    v.get("rows").is_some_and(Value::is_array) && v.get("page").is_some_and(Value::is_object) && v.get("error").is_none()
}

/// One PM row of the lists (`MetadataObservation`). A row is stale when the last read of its
/// list failed and the panel shows the older reply (`freshness: 'stale'`).
#[derive(Clone, Debug)]
pub struct Observed {
    pub sel: Value,
    pub lifecycle: Option<String>,
    pub origin: String,
    pub owner: String,
    pub stale: bool,
    pub revision: i64,
    pub goal: Option<String>,
}

/// `display.goal_preview` when `display.kind` is `available`.
fn display_goal(v: &Value) -> Option<String> {
    v.get("display")
        .filter(|d| d.get("kind").and_then(Value::as_str) == Some("available"))
        .map(|d| s(d, "goal_preview"))
        .filter(|g| !g.is_empty())
}

/// `canonical` of `localJobMetadata.ts`: the canonical PM ref of a native row. `Ok(None)` when
/// the row has none, `Err` when the ref does not parse (React then fails the whole list).
pub fn parse_canonical(v: Option<&Value>, session_id: &str) -> Result<Option<Value>, ()> {
    let Some(c) = v else { return Ok(None) };
    let keys = |o: &Value| -> Option<Vec<String>> {
        let mut k: Vec<String> = o.as_object()?.keys().cloned().collect();
        k.sort();
        Some(k)
    };
    let r = c.get("job_ref").ok_or(())?;
    let text = |o: &Value, k: &str| o.get(k).and_then(Value::as_str).filter(|t| t.chars().count() <= 256).map(str::to_owned).ok_or(());
    if keys(c).ok_or(())? != ["dispatch_id", "job_ref", "session_id", "source"]
        || keys(r).ok_or(())? != ["incarnation", "job_id", "state_id", "version"]
        || c.get("source").and_then(Value::as_str) != Some("harness")
        || c.get("session_id").and_then(Value::as_str) != Some(session_id)
        || r.get("version").and_then(Value::as_i64) != Some(2)
    {
        return Err(());
    }
    text(c, "dispatch_id")?;
    let job_ref = json!({"job_id": text(r, "job_id")?, "state_id": text(r, "state_id")?, "version": 2, "incarnation": text(r, "incarnation")?});
    Ok(Some(json!({"source": "harness", "job_ref": job_ref, "session_id": session_id})))
}

/// `canonicalExpertSelection`: the canonical ref as a PM selection of `repo`.
pub fn canonical_selection(canonical: &Value, repo: &str) -> Value {
    let mut sel = canonical.clone();
    sel["repo"] = json!(repo);
    sel
}

/// `canonicalPMReplacesLocal`: the PM row `pm` is the canonical row of a native row of
/// session `local_session` with the canonical ref `canonical`.
pub fn replaces(canonical: &Value, local_session: &str, pm: &Observed) -> bool {
    let Some(session) = canonical.get("session_id").and_then(Value::as_str) else { return false };
    if session != local_session {
        return false;
    }
    let (got, want) = (pm.sel.get("job_ref"), canonical.get("job_ref"));
    let same = |k: &str| {
        let w = want.and_then(|r| r.get(k));
        w.is_some() && got.and_then(|r| r.get(k)) == w
    };
    // A stale row with a known lifecycle keeps its place, so a stale read does not bring the
    // alias back (the swarm would show twice).
    (!pm.stale || pm.lifecycle.is_some())
        && pm.sel.get("source").is_some()
        && pm.sel.get("source") == canonical.get("source")
        && ["job_id", "state_id", "version", "incarnation"].iter().all(|k| same(k))
        && pm.origin == "marionette"
        && pm.owner == session
}

/// The terminal lifecycles of `metadataTerminalProjection`.
const DETAIL_TERMINAL: &[&str] = &["complete", "completed", "done", "failed", "cancelled", "timeout", "timed_out", "truncated", "interrupted", "stalled"];

/// `metadataTerminalProjection` for one selection: the terminal lifecycle and revision of its
/// cached detail. The detail must be fresh, have no next page, and have tasks and artifacts at
/// one revision. A listed row with a newer revision drops it.
pub fn detail_terminal(shell: &Shell, view: &View, sel: &Value, listed_revision: Option<i64>) -> Option<(String, i64)> {
    let path = view.detail_path(sel)?;
    if shell.get_error(&path).is_some() {
        return None;
    }
    let d = shell.get(&path)?;
    let lifecycle = d.get("lifecycle").and_then(Value::as_str)?;
    let page = |lane: &str| d.get(lane).and_then(|l| l.get("page"));
    let (t, a) = (page("tasks")?, page("artifacts")?);
    let done = |p: &Value| matches!(p.get("outcome").and_then(Value::as_str), Some("complete" | "partial")) && p.get("next_cursor").is_none_or(Value::is_null);
    let revision = t.get("revision").and_then(Value::as_i64)?;
    if !done(t) || !done(a) || a.get("revision").and_then(Value::as_i64) != Some(revision) || !has(DETAIL_TERMINAL, lifecycle) {
        return None;
    }
    if listed_revision.is_some_and(|r| r > revision) {
        return None;
    }
    Some((lifecycle.to_owned(), revision))
}

/// The revision of the listed PM row with the selection key of `sel`, if a list holds one.
pub fn listed_revision(shell: &Shell, view: &View, sel: &Value) -> Option<i64> {
    let key = selection_key(sel);
    pm_rows(shell, view)
        .0
        .into_iter()
        .filter(|l| l.row.get("selection").is_some_and(|s| selection_key(s) == key))
        .filter_map(|l| l.row.get("revision").and_then(Value::as_i64))
        .max()
}

/// A native row before the canonical step.
struct LocalRow {
    job: Job,
    fresh: bool,
}

pub fn lists(shell: &Shell, view: &View) -> Lists {
    let mut pm: Vec<(Job, Observed)> = Vec::new();
    let mut observed: Vec<Observed> = Vec::new();
    // Only the first pages decide if the read failed. A status list that fails hides no row.
    let mut first = view.history_paths();
    if view.local.is_some() {
        first.push(view.local_path());
    }
    if first.iter().filter_map(|p| shell.get.get(p)).any(|v| !list_ok(v)) {
        return Lists::Failed;
    }
    let status = view.status_paths();
    let main = if first.is_empty() { &status } else { &first };
    let settled = main.iter().any(|p| shell.get.contains_key(p));
    let (pm_listed, pm_cut) = pm_rows(shell, view);
    let (local_listed, local_cut) = local_rows(shell, view);
    if !settled && pm_listed.is_empty() && local_listed.is_empty() && main.iter().any(|p| shell.get_error(p).is_some()) {
        return Lists::Failed;
    }
    for Listed { row, stale } in pm_listed {
        let Some(sel) = row.get("selection") else { continue };
        let owner = row.pointer("/ownership/session_id").and_then(Value::as_str).unwrap_or_default().to_owned();
        let obs = Observed {
            sel: sel.clone(),
            lifecycle: row.get("lifecycle").and_then(Value::as_str).map(str::to_owned),
            origin: row.pointer("/ownership/origin").and_then(Value::as_str).unwrap_or_default().to_owned(),
            owner: owner.clone(),
            stale,
            revision: row.get("revision").and_then(Value::as_i64).unwrap_or(0),
            goal: display_goal(row),
        };
        observed.push(obs.clone());
        if s(sel, "source") == "cli" && (row.get("stamp").and_then(Value::as_str) != Some("known") || owner.trim().is_empty()) {
            continue;
        }
        let goal = obs.goal.clone().unwrap_or_else(|| if s(sel, "source") == "cli" { "PM CLI job".into() } else { "PM harness job".into() });
        let state_id = sel.pointer("/job_ref/state_id").and_then(Value::as_str).unwrap_or_default();
        // A lifecycle that is not active stays. Else a fresh terminal detail of the same or a
        // newer revision wins (`terminalLifecycle`).
        let status = match &obs.lifecycle {
            Some(l) if !has(PM_ACTIVE, l) => l.clone(),
            l => detail_terminal(shell, view, sel, Some(obs.revision))
                .filter(|(_, rev)| *rev >= obs.revision)
                .map(|(t, _)| t)
                .or_else(|| l.clone())
                .unwrap_or_else(|| "unknown".into()),
        };
        pm.push((
            Job {
                key: selection_key(sel),
                id: sel.pointer("/job_ref/job_id").and_then(Value::as_str).unwrap_or_default().to_owned(),
                status,
                goal,
                session_id: owner,
                cross_project: view.sources.iter().find(|x| x.state_id == state_id).is_some_and(|x| x.cross_project),
                selection: Some(sel.clone()),
                workers: row.get("task_count").and_then(Value::as_i64),
                ..Default::default()
            },
            obs,
        ));
    }
    let mut locals: Vec<LocalRow> = Vec::new();
    for Listed { row, stale } in local_listed {
        let fresh = !stale;
        let r = row.get("local_ref").cloned().unwrap_or(Value::Null);
        let (id, incarnation) = (s(&r, "job_id"), s(&r, "incarnation"));
        let session_id = s(row, "session_id");
        let Ok(canonical) = parse_canonical(row.get("canonical"), &session_id) else { return Lists::Failed };
        let display = row.get("display");
        let kind = s(row, "kind");
        let goal = display
            .map(|d| s(d, "goal_preview").trim().to_owned())
            .filter(|g| !g.is_empty())
            .or_else(|| display.map(|d| {
                let model = s(d, "model");
                if model.is_empty() { s(d, "label") } else { format!("{} · {model}", s(d, "label")) }
            }))
            .unwrap_or_else(|| kind.replace('_', " "));
        locals.push(LocalRow {
            job: Job {
                key: Value::Array(vec![json!("local"), json!(incarnation), json!(id)]).to_string(),
                id: id.clone(),
                status: s(row, "lifecycle"),
                goal,
                session_id,
                local: true,
                job_kind: kind,
                adapter: display.map(|d| s(d, "adapter")).unwrap_or_default(),
                created_at: row.get("created_at").and_then(Value::as_f64),
                ended_at: row.get("updated_at").and_then(Value::as_f64),
                canonical: canonical.map(|c| canonical_selection(&c, &view.repo)),
                wave: row.get("parent_ref").map(|p| s(p, "job_id")).filter(|p| p.starts_with("local-wave-")).unwrap_or_default(),
                wave_title: display.map(|d| s(d, "goal_preview")).filter(|_| id.starts_with("local-wave-")).unwrap_or_default(),
                ..Default::default()
            },
            fresh,
        });
    }
    if view.sources.is_empty() && view.local.is_none() {
        return Lists::Pending;
    }
    let replaced = |l: &LocalRow, obs: &Observed| l.job.canonical.as_ref().is_some_and(|c| replaces(c, &l.job.session_id, obs));
    // One row for each swarm: the canonical PM row names its aliases, and while its read is
    // stale a live alias carries the lifecycle. A terminal PM lifecycle never goes back.
    for (job, obs) in pm.iter_mut() {
        let aliases: Vec<&LocalRow> = locals.iter().filter(|l| replaced(l, obs)).collect();
        job.aliases = aliases.iter().map(|l| l.job.id.clone()).collect();
        // The list of PM jobs has no time. The native row has it, so the job keeps its place
        // when its header arrives.
        job.created_at = aliases.iter().find_map(|l| l.job.created_at);
        job.ended_at = aliases.iter().find_map(|l| l.job.ended_at);
        if obs.stale
            && has(PM_ACTIVE, &job.status)
            && let Some(live) = aliases.iter().find(|l| l.fresh)
        {
            job.status = live.job.status.clone();
        }
    }
    let mut jobs: Vec<Job> = pm.into_iter().map(|(j, _)| j).collect();
    for l in locals {
        if observed.iter().any(|o| replaced(&l, o)) {
            continue;
        }
        let mut job = l.job;
        if let Some(c) = job.canonical.clone() {
            let key = selection_key(&c);
            let listed = observed.iter().find(|o| selection_key(&o.sel) == key);
            // `goalFromPm`: the canonical detail, else the listed canonical row.
            let detail_goal = view.detail_path(&c).and_then(|p| shell.get(&p)).and_then(display_goal);
            if let Some(g) = detail_goal.or_else(|| listed.and_then(|o| o.goal.clone())) {
                job.goal = g;
            }
            // `settledByDetail`: a terminal canonical detail ends a live native row.
            if let Some((t, _)) = detail_terminal(shell, view, &c, listed.map(|o| o.revision))
                && has(NATIVE_ACTIVE, &job.status)
            {
                job.status = t;
            }
        }
        jobs.push(job);
    }
    // The wave row itself is not a job of the list: it names the group of its workers.
    let titles: HashMap<String, String> = jobs.iter().filter(|j| !j.wave_title.is_empty()).map(|j| (j.id.clone(), j.wave_title.clone())).collect();
    for j in jobs.iter_mut().filter(|j| !j.wave.is_empty()) {
        j.wave_title = titles.get(&j.wave).cloned().unwrap_or_default();
    }
    Lists::Ready { jobs: jobs.into_iter().filter(Job::tracker).collect(), settled, limited: pm_cut || local_cut }
}

/// One line of the list: a job, or the workers of one `run_parallel` call (`workerWaves`).
#[derive(Clone, Copy, Debug)]
pub struct Line<'a> {
    pub first: &'a Job,
    pub wave: bool,
}

/// The workers in `jobs` of the wave of `job`; none for a job with no wave or a wave of one.
pub fn wave_workers<'a>(jobs: &'a [Job], job: &Job) -> Vec<&'a Job> {
    let all: Vec<&Job> = if job.wave.is_empty() { Vec::new() } else { jobs.iter().filter(|j| j.wave == job.wave).collect() };
    if all.len() > 1 { all } else { Vec::new() }
}

/// The lines of the active group and of the finished group. The finished workers of a wave that
/// still runs stay with it.
pub fn lines(jobs: &[Job]) -> (Vec<Line<'_>>, Vec<Line<'_>>) {
    let (mut active, mut finished) = (Vec::new(), Vec::new());
    for job in jobs.iter().filter(|j| !j.native_activity()) {
        let workers = wave_workers(jobs, job);
        if workers.first().is_some_and(|w| w.key != job.key) {
            continue;
        }
        let line = Line { first: job, wave: !workers.is_empty() };
        if job.active() || workers.iter().any(|w| w.active()) { active.push(line) } else { finished.push(line) }
    }
    (active, finished)
}

/// "Site redesign · 16 workers".
pub fn wave_title(workers: &[&Job]) -> String {
    let count = format!("{} workers", workers.len());
    match workers.first().map(|w| w.wave_title.as_str()) {
        Some(t) if !t.is_empty() => format!("{t} · {count}"),
        _ => count,
    }
}

/// The workers of a wave that ended, but not with success or by a stop.
pub fn wave_failures(workers: &[&Job]) -> usize {
    workers.iter().filter(|w| !w.active() && !has(SUCCEEDED, &w.status) && w.status != "cancelled").count()
}

/// "3 running", "16 done", "2 failed, 14 done" (`waveOutcome`).
pub fn wave_outcome(workers: &[&Job]) -> String {
    let running = workers.iter().filter(|w| w.active()).count();
    let done = workers.iter().filter(|w| has(SUCCEEDED, &w.status)).count();
    let stopped = workers.iter().filter(|w| w.status == "cancelled").count();
    let failed = wave_failures(workers);
    if running > 0 {
        return if failed > 0 { format!("{running} running, {failed} failed") } else { format!("{running} running") };
    }
    let parts: Vec<String> = [(failed, "failed"), (stopped, "stopped"), (done, "done")].iter().filter(|(n, _)| *n > 0).map(|(n, w)| format!("{n} {w}")).collect();
    parts.join(", ")
}

/// How a swarm ended.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Ended {
    Done,
    Partial,
    Stopped,
    Failed,
}

/// The end of a job or of a worker, and its word. A plain success has no word.
pub fn job_end(status: &str, done: Option<i64>, workers: Option<i64>, degraded: bool) -> (Ended, String) {
    if has(SUCCEEDED, status) {
        return match (done, workers) {
            (Some(d), Some(w)) if d < w => (Ended::Partial, format!("{d} of {w} done")),
            _ if degraded => (Ended::Partial, "Check failed".into()),
            _ => (Ended::Done, String::new()),
        };
    }
    match status {
        "partial" => (Ended::Partial, "Partly done".into()),
        "cancelled" => (Ended::Stopped, "Stopped".into()),
        "timeout" | "timed_out" => (Ended::Failed, "Timed out".into()),
        "truncated" | "interrupted" => (Ended::Failed, "Cut off".into()),
        _ => (Ended::Failed, "Failed".into()),
    }
}

/// The end of a `run_parallel` call.
pub fn wave_end(workers: &[&Job]) -> (Ended, String) {
    let done = workers.iter().filter(|w| has(SUCCEEDED, &w.status)).count();
    if done == workers.len() {
        (Ended::Done, String::new())
    } else if done > 0 {
        (Ended::Partial, format!("{done} of {} done", workers.len()))
    } else if workers.iter().any(|w| w.status == "partial") {
        (Ended::Partial, "Partly done".into())
    } else if wave_failures(workers) == 0 {
        (Ended::Stopped, "Stopped".into())
    } else {
        (Ended::Failed, "Failed".into())
    }
}

/// The first sentence of a task and the text after it, by the rule of `task_title` of the backend:
/// "e.g." and "i.e." end nothing, a line that goes on in lower case is one sentence, and the
/// number of a list is no part of it.
fn sentence(goal: &str) -> (String, &str) {
    let goal = goal.trim();
    let (mut end, mut number, mut from) = (goal.len(), 0, 0);
    while let Some(at) = goal[from..].find(char::is_whitespace).map(|i| from + i) {
        let (before, after) = (&goal[..at], goal[at..].trim_start());
        let gap = &goal[at..goal.len() - after.len()];
        from = goal.len() - after.len();
        let (lines, lower) = (gap.matches('\n').count(), before.to_ascii_lowercase());
        let short = lower.strip_suffix("e.g.").or_else(|| lower.strip_suffix("i.e.")).is_some_and(|b| !b.ends_with(|c: char| c.is_alphanumeric() || c == '_'));
        let stop = before.ends_with(['.', '!', '?']);
        let quoted = before.strip_suffix(['"', '\'', '\u{201d}', '\u{2019}', ')', ']']).is_some_and(|b| b.ends_with(['.', '!', '?']));
        let listed = before.strip_suffix(['.', ')']).is_some_and(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()));
        let goes_on = lines == 0 || ((!stop || gap.starts_with([' ', '\t'])) && after.starts_with(char::is_lowercase));
        if lines < 2 && listed && goes_on {
            number = from;
        } else if lines > 1 || (!short && (stop || quoted || !goes_on)) {
            end = at;
            break;
        }
    }
    let title = goal[number..end].split_whitespace().collect::<Vec<_>>().join(" ");
    (title.trim_end_matches(['.', ' ']).to_owned(), goal[end..].trim())
}

pub fn first_sentence(goal: &str) -> String {
    sentence(goal).0
}

/// The task after its first sentence, cut at a word.
pub fn more_of(goal: &str, max: usize) -> String {
    let rest = sentence(goal).1;
    let Some((cut, next)) = rest.char_indices().nth(max) else { return rest.to_owned() };
    // With the next character: a word that ends at the limit stays.
    let end = rest[..cut + next.len_utf8()].rfind(char::is_whitespace).unwrap_or(cut);
    format!("{}\u{2026}", rest[..end].trim_end().trim_end_matches([',', '.', ':', ';']))
}

/// The titles with no words that each one starts with: "Redesign, slice A" is "A".
pub fn own_words(titles: Vec<String>) -> Vec<String> {
    let words: Vec<Vec<&str>> = titles.iter().map(|t| t.split_whitespace().collect()).collect();
    let same = (0..).take_while(|&i| words.iter().all(|w| w.get(i).is_some() && w.get(i) == words[0].get(i))).take(4096).count();
    if titles.len() < 2 || words.iter().any(|w| w.len() == same) {
        return titles;
    }
    words.iter().map(|w| w[same..].join(" ")).collect()
}

/// The short name of a worker's task: the words before a colon, else the first sentence.
pub fn task_title(instruction: &str) -> String {
    let first = sentence(instruction.trim().trim_start_matches("Your part:")).0;
    let first = first.trim_end_matches(':');
    let name = first.split_once(": ").map(|(name, _)| name).filter(|n| (3..=60).contains(&n.chars().count()));
    name.unwrap_or(first).to_owned()
}

/// "45s", "3m 9s", "1h 4m" between two times in milliseconds.
pub fn span(from: Option<f64>, to: Option<f64>) -> Option<String> {
    let secs = ((to? - from?) / 1000.0).floor();
    if !(0.0..8.64e6).contains(&secs) {
        return None;
    }
    let n = secs as i64;
    Some(match n {
        0..60 => format!("{n}s"),
        60..3600 if n % 60 == 0 => format!("{}m", n / 60),
        60..3600 => format!("{}m {}s", n / 60, n % 60),
        _ => format!("{}h {}m", n / 3600, n % 3600 / 60),
    })
}

/// "now", "5m", "3h", "2d", "3w": the age of a time in milliseconds. `now` is in seconds.
pub fn age(at: Option<f64>, now: f64) -> String {
    let Some(at) = at else { return String::new() };
    let n = (now - at / 1000.0).max(0.0) as i64;
    match n {
        0..60 => "now".into(),
        60..3600 => format!("{}m", n / 60),
        3600..86_400 => format!("{}h", n / 3600),
        86_400..604_800 => format!("{}d", n / 86_400),
        _ => format!("{}w", n / 604_800),
    }
}

/// "820", "349K", "2.6M".
pub fn short(n: i64) -> String {
    match n {
        ..1000 => n.to_string(),
        1000..999_500 => format!("{}K", (n as f64 / 1e3).round()),
        _ => format!("{:.1}M", n as f64 / 1e6),
    }
}

/// A stored failure code as words: "provider_rate_limited" is "Provider rate limited".
pub fn plain_reason(reason: &str) -> String {
    let reason = reason.trim();
    if reason.contains(char::is_whitespace) {
        return reason.to_owned();
    }
    let words = reason.split(['_', '-', ':']).filter(|w| !w.is_empty()).collect::<Vec<_>>().join(" ");
    let mut chars = words.chars();
    chars.next().map(|c| c.to_uppercase().collect::<String>() + chars.as_str()).unwrap_or_default()
}

/// `followCanonicalExpansion`: an expanded native row stays expanded as the canonical PM row
/// that replaced it. The list keeps its last 8 keys. `None` when nothing moves.
pub fn follow_expansion(expanded: &[String], jobs: &[Job]) -> Option<Vec<String>> {
    let local_id = |k: &str| -> Option<String> {
        let v: Value = serde_json::from_str(k).ok()?;
        if v.get(0)?.as_str()? != "local" {
            return None;
        }
        v.get(2)?.as_str().map(str::to_owned)
    };
    let mut next = expanded.to_vec();
    let mut changed = false;
    for job in jobs.iter().filter(|j| !j.aliases.is_empty() && !j.key.is_empty()) {
        let moved: Vec<String> = next.iter().filter(|k| local_id(k).is_some_and(|id| job.aliases.contains(&id))).cloned().collect();
        if !moved.is_empty() {
            next.retain(|k| *k != job.key && !moved.contains(k));
            next.push(job.key.clone());
            changed = true;
        }
    }
    changed.then(|| next[next.len().saturating_sub(8)..].to_vec())
}

/// The scope of the list (`jobScope.ts`).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Scope {
    Session,
    Repo,
    All,
}

impl Scope {
    pub fn name(self) -> &'static str {
        match self {
            Scope::Session => "session",
            Scope::Repo => "repo",
            Scope::All => "all",
        }
    }
    pub fn parse(v: &str) -> Option<Self> {
        match v {
            "session" => Some(Scope::Session),
            "repo" => Some(Scope::Repo),
            "all" => Some(Scope::All),
            _ => None,
        }
    }
}

/// `filterJobsByScope` without pinned ids.
pub fn scoped(jobs: &[Job], scope: Scope, session: &str) -> Vec<Job> {
    jobs.iter()
        .filter(|j| !j.session_id.trim().is_empty())
        .filter(|j| match scope {
            Scope::All => true,
            Scope::Session => !session.trim().is_empty() && j.session_id.trim() == session.trim(),
            Scope::Repo => !j.cross_project,
        })
        .cloned()
        .collect()
}

/// The parts of a selected detail (`parseMetadataDetail`) that the panel shows.
#[derive(Clone, Debug, Default)]
pub struct Detail {
    pub lifecycle: Option<String>,
    pub task_status: Vec<(String, String)>,
    pub bindings: Vec<Value>,
    pub tasks_complete: bool,
    pub task_count: Option<i64>,
    pub expert: Option<Expert>,
}

#[derive(Clone, Debug, Default)]
pub struct Header {
    pub created_at: Option<String>,
    pub completed_at: Option<String>,
    pub model: Option<String>,
    pub model_provenance: Option<String>,
    pub quality: Option<String>,
    pub completed_workers: Option<i64>,
    pub selected_workers: Option<i64>,
    pub tokens: Option<i64>,
    pub usage_partial: bool,
    pub cost_usd: Option<f64>,
    pub cost_plan: bool,
    pub cost_partial: bool,
    /// The header JSON, for the cost and savings disclosures (`ExpertCost`).
    pub raw: Value,
}

#[derive(Clone, Debug, Default)]
pub struct Task {
    pub id: String,
    pub role: String,
    pub instruction: String,
    pub adapter: String,
    pub model: Option<String>,
    pub tokens_in: Option<i64>,
    pub tokens_out: Option<i64>,
    /// `instruction_truncated`: the source supplied a partial instruction.
    pub instruction_truncated: bool,
    pub created_at: Option<String>,
    pub updated_at: Option<String>,
}

#[derive(Clone, Debug, Default)]
pub struct Artifact {
    pub task_id: Option<String>,
    pub kind: String,
    pub created_by: String,
    pub created_at: Option<String>,
    pub headline: String,
    pub detail: String,
    pub adapter: String,
    pub result: String,
    pub failure: String,
    pub model: Option<String>,
    pub policy: String,
    pub role: String,
    pub check_result: String,
}

#[derive(Clone, Debug, Default)]
pub struct Expert {
    pub available: bool,
    pub header: Option<Header>,
    pub tasks: Vec<Task>,
    pub artifacts: Vec<Artifact>,
    pub tasks_complete: bool,
    pub artifacts_complete: bool,
    /// `coverage.artifacts === 'partial'` (the "+" of the Evidence metric).
    pub artifacts_partial: bool,
    pub quality: String,
    /// `live_economics ?? economics.header ?? header` (`costHeader` of `MetadataJobs.tsx`).
    pub economics: Option<Value>,
}

fn opt_s(v: &Value, k: &str) -> Option<String> {
    v.get(k).and_then(Value::as_str).map(str::to_owned)
}

/// One job header (`parseExpertHeader`): the `header` of a detail or of a pins row.
pub fn header(h: &Value) -> Header {
    let usage = h.get("usage");
    let tokens = usage.and_then(|u| u.get("tokens")).and_then(Value::as_i64);
    let u_complete = usage.and_then(|u| u.get("complete")).and_then(Value::as_bool).unwrap_or(false);
    let known = usage.and_then(|u| u.get("tokens_known_workers")).and_then(Value::as_i64);
    let selected = usage.and_then(|u| u.get("selected_workers")).and_then(Value::as_i64);
    let live = usage.is_some();
    Header {
        created_at: opt_s(h, "created_at"),
        completed_at: opt_s(h, "completed_at"),
        model: opt_s(h, "model"),
        model_provenance: opt_s(h, "model_provenance"),
        quality: opt_s(h, "quality"),
        completed_workers: h.get("completed_workers").and_then(Value::as_i64),
        selected_workers: h.get("selected_workers").and_then(Value::as_i64),
        tokens: if live { tokens } else { None },
        usage_partial: !u_complete || known != selected,
        cost_usd: h.pointer("/cost/selected_usd").and_then(Value::as_f64),
        cost_plan: h.pointer("/cost/basis").and_then(Value::as_str) == Some("plan"),
        cost_partial: live && h.pointer("/cost/complete").and_then(Value::as_bool) != Some(true),
        raw: h.clone(),
    }
}

/// The usage of a task: the live one when the reply has it.
fn usage<'a>(expert: &'a Value, task: &'a Value) -> Option<&'a Value> {
    let live = expert.pointer("/economics/tasks").zip(task.get("id").and_then(Value::as_str)).and_then(|(tasks, id)| tasks.get(id));
    live.or_else(|| task.get("usage"))
}

pub fn detail(v: &Value) -> Option<Detail> {
    if v.get("selection").is_none() || v.get("tasks").is_none() {
        return None;
    }
    let rows = v.pointer("/tasks/rows").and_then(Value::as_array).cloned().unwrap_or_default();
    // `/header` alone has no worker counts.
    let economics = |e: &Value| ["/live_economics", "/economics/header", "/header"].iter().filter_map(|p| e.pointer(p)).find(|h| h.is_object()).cloned();
    let expert = v.get("expert").filter(|e| e.get("kind").and_then(Value::as_str) != Some("unavailable")).map(|e| Expert {
        available: e.get("kind").and_then(Value::as_str) == Some("available"),
        header: economics(e).as_ref().map(header),
        tasks: e
            .get("tasks")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .map(|t| Task {
                id: s(t, "id"),
                role: s(t, "role"),
                instruction: s(t, "instruction"),
                adapter: s(t, "adapter"),
                model: opt_s(t, "model"),
                tokens_in: usage(e, t).and_then(|u| u.get("tokens_in")?.as_i64()),
                tokens_out: usage(e, t).and_then(|u| u.get("tokens_out")?.as_i64()),
                instruction_truncated: t.get("instruction_truncated").and_then(Value::as_bool).unwrap_or(false),
                created_at: opt_s(t, "created_at"),
                updated_at: opt_s(t, "updated_at"),
            })
            .collect(),
        artifacts: e
            .get("artifacts")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .map(|a| Artifact {
                task_id: opt_s(a, "task_id"),
                kind: s(a, "type"),
                created_by: s(a, "created_by"),
                created_at: opt_s(a, "created_at"),
                headline: s(a, "headline"),
                detail: s(a, "detail"),
                adapter: s(a, "adapter"),
                result: s(a, "result"),
                failure: s(a, "failure"),
                model: opt_s(a, "model"),
                policy: s(a, "policy"),
                role: s(a, "role"),
                check_result: s(a, "check_result"),
            })
            .collect(),
        tasks_complete: e.pointer("/coverage/tasks").and_then(Value::as_str) == Some("complete"),
        artifacts_complete: e.pointer("/coverage/artifacts").and_then(Value::as_str) == Some("complete"),
        artifacts_partial: e.pointer("/coverage/artifacts").and_then(Value::as_str) == Some("partial"),
        quality: s(e, "quality"),
        economics: economics(e),
    });
    Some(Detail {
        lifecycle: opt_s(v, "lifecycle"),
        task_status: rows.iter().map(|t| (s(t, "id"), t.get("status").and_then(Value::as_str).unwrap_or("unknown").to_owned())).collect(),
        bindings: rows.iter().filter_map(|t| t.get("binding").filter(|b| b.is_object()).cloned()).collect(),
        tasks_complete: v.pointer("/tasks/page/outcome").and_then(Value::as_str) == Some("complete") && v.pointer("/tasks/page/next_cursor").is_none_or(Value::is_null),
        task_count: v.get("task_count").and_then(Value::as_i64),
        expert,
    })
}

/// The cached detail of a PM job, or of the canonical PM job of a native row (React
/// `detailCache`, `expertLookupKey`).
pub fn job_detail(shell: &Shell, view: &View, job: &Job) -> Option<Detail> {
    let path = view.detail_path(job.pm_selection()?)?;
    let v = shell.get.get(&path)?;
    match carried(v, kept_expert(shell, &path)) {
        Some(v) => detail(&v),
        None => detail(v),
    }
}

/// `shell.local`: `[[detail path, expert], ..]`, the last expert that each open detail gave.
pub const EXPERTS: &str = "jobs.experts";
/// React keeps 8 details (`detailCache`).
const EXPERTS_MAX: usize = 8;
/// `transientExpert`: a live job can miss its expert for one read.
const TRANSIENT: &[&str] = &["selection_changed", "deadline", "lane_revision_skew", "read_snapshot_unavailable"];

fn kept_expert<'a>(shell: &'a Shell, path: &str) -> Option<&'a Value> {
    shell.local(EXPERTS)?.as_array()?.iter().find(|e| e.get(0).and_then(Value::as_str) == Some(path))?.get(1)
}

/// `carryExpert`: the detail with the last expert, when its own expert is missing for a reason
/// that goes away with the next read.
fn carried(v: &Value, prior: Option<&Value>) -> Option<Value> {
    let e = v.get("expert")?;
    if !unavailable(e) || !has(TRANSIENT, e.get("reason").and_then(Value::as_str).unwrap_or_default()) {
        return None;
    }
    let mut out = v.clone();
    out["expert"] = prior?.clone();
    Some(out)
}

fn unavailable(expert: &Value) -> bool {
    expert.get("kind").and_then(Value::as_str) == Some("unavailable")
}

/// The new value of [`EXPERTS`] after the detail at `path` came, or `None` when it stays.
pub fn keep_expert(shell: &Shell, path: &str) -> Option<Value> {
    let e = shell.get.get(path)?.get("expert").filter(|e| e.is_object() && !unavailable(e))?;
    if kept_expert(shell, path) == Some(e) {
        return None;
    }
    let mut all: Vec<Value> = shell.local(EXPERTS).and_then(Value::as_array).cloned().unwrap_or_default();
    all.retain(|x| x.get(0).and_then(Value::as_str) != Some(path));
    all.push(json!([path, e]));
    Some(json!(all[all.len().saturating_sub(EXPERTS_MAX)..]))
}

impl Detail {
    /// `currentExpert`: an expert with tasks.
    pub fn current_expert(&self) -> Option<&Expert> {
        self.expert.as_ref()
    }
    /// `currentHeader`.
    pub fn header(&self) -> Option<&Header> {
        self.expert.as_ref().and_then(|e| e.header.as_ref())
    }
}

pub fn engine_stamp(v: &str) -> bool {
    matches!(display_model(v).to_lowercase().as_str(), "" | "agentic" | "native" | "codex" | "cursor" | "claude" | "claude-code" | "default" | "auto")
}

/// `isExpertFailure`.
pub fn failure(a: &Artifact) -> bool {
    a.check_result == "failed" || !a.failure.trim().is_empty() || matches!(a.result.trim().to_lowercase().as_str(), "failed" | "blocked" | "error" | "degraded") || a.kind.to_lowercase() == "error"
}

fn check(a: &Artifact) -> bool {
    matches!(a.kind.to_lowercase().as_str(), "verification" | "gate" | "check" | "test")
}

/// `expertTaskOutcome`.
pub fn task_outcome(e: &Expert, id: &str) -> &'static str {
    if !e.tasks.iter().any(|t| t.id == id) {
        return "unverified";
    }
    if e.artifacts.iter().any(|a| a.task_id.as_deref() == Some(id) && failure(a)) {
        return "degraded";
    }
    let checks: Vec<_> = e.artifacts.iter().filter(|a| a.task_id.as_deref() == Some(id) && check(a)).collect();
    if checks.iter().any(|a| a.check_result == "partial") {
        return "partial";
    }
    if e.artifacts_complete && !checks.is_empty() && checks.iter().all(|a| a.check_result == "passed") { "ok" } else { "unverified" }
}

/// `expertJobQuality`.
pub fn job_quality(e: &Expert) -> &'static str {
    if e.quality == "degraded" || e.artifacts.iter().any(failure) {
        return "degraded";
    }
    let checks: Vec<_> = e.artifacts.iter().filter(|a| check(a)).collect();
    if e.available && e.tasks_complete && e.artifacts_complete && !checks.is_empty() && checks.iter().all(|a| a.check_result == "passed") && e.tasks.iter().all(|t| task_outcome(e, &t.id) == "ok") {
        "ok"
    } else {
        "unverified"
    }
}

/// `expertHeaderModel`.
pub fn header_model(h: Option<&Header>) -> Option<String> {
    let h = h?;
    let model = h.model.clone()?;
    let prov = h.model_provenance.as_deref()?;
    (prov != "unknown" && !engine_stamp(&model)).then(|| display_model(&model))
}

/// `expertJobModel`: the final unscoped route of a zero-worker job.
pub fn job_model(e: &Expert) -> Option<String> {
    if !e.tasks_complete || !e.tasks.is_empty() {
        return None;
    }
    let mut last: Option<&Artifact> = None;
    for a in &e.artifacts {
        if a.kind.to_uppercase() != "ROUTING" || a.task_id.is_some() || !a.role.trim().is_empty() || a.model.as_deref().is_none_or(engine_stamp) {
            continue;
        }
        if last.is_none_or(|l| later(a, l)) {
            last = Some(a);
        }
    }
    last.and_then(|a| a.model.as_deref()).map(display_model)
}

fn rank(a: &Artifact) -> i32 {
    match a.created_by.as_str() {
        "router-escalation" => 3,
        "router-fallback" => 2,
        "router" => 1,
        _ => 0,
    }
}

/// ISO 8601 time to ms (`Date.parse` for the `...Z` and `...+00:00` stamps the backend writes).
pub fn parse_time(v: &str) -> Option<f64> {
    let v = v.trim();
    let (date, time) = v.split_once('T')?;
    let mut d = date.split('-').map(|x| x.parse::<i64>().ok());
    let (y, m, day) = (d.next()??, d.next()??, d.next()??);
    let (time, offset) = match time.find(['+', '-']) {
        Some(i) => {
            let (h, m) = time[i + 1..].split_once(':')?;
            let secs = h.parse::<i64>().ok()? * 3600 + m.parse::<i64>().ok()? * 60;
            (&time[..i], if time[i..].starts_with('-') { -secs } else { secs })
        }
        None => (time.trim_end_matches('Z'), 0),
    };
    let mut t = time.split(':');
    let (hh, mm) = (t.next()?.parse::<i64>().ok()?, t.next()?.parse::<i64>().ok()?);
    let ss = t.next().and_then(|x| x.parse::<f64>().ok()).unwrap_or(0.0);
    // Days from the civil date (Howard Hinnant's algorithm).
    let y2 = if m <= 2 { y - 1 } else { y };
    let era = y2.div_euclid(400);
    let yoe = y2 - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146097 + doe - 719468;
    Some(((days * 86400 + hh * 3600 + mm * 60 - offset) as f64 + ss) * 1000.0)
}

fn later(c: &Artifact, p: &Artifact) -> bool {
    let r = rank(c) - rank(p);
    if r != 0 {
        return r > 0;
    }
    match (c.created_at.as_deref().and_then(parse_time), p.created_at.as_deref().and_then(parse_time)) {
        (Some(a), Some(b)) if a != b => a > b,
        _ => true,
    }
}

/// `resolveExpertRouting(..).routingForTask`.
pub fn routes(e: &Expert) -> Vec<(String, Artifact)> {
    let mut out: Vec<(String, Artifact)> = Vec::new();
    let mut residual: Vec<(String, Artifact)> = Vec::new();
    for a in e.artifacts.iter().filter(|a| a.kind.to_uppercase() == "ROUTING") {
        let role = a.role.trim().to_lowercase();
        let matches: Vec<&Task> = if let Some(tid) = &a.task_id {
            e.tasks.iter().filter(|t| &t.id == tid).collect()
        } else if !role.is_empty() && e.tasks_complete {
            e.tasks.iter().filter(|t| t.role.trim().to_lowercase() == role).collect()
        } else {
            Vec::new()
        };
        let (bucket, key) = if matches.len() == 1 {
            (&mut out, matches[0].id.clone())
        } else {
            let key = match (&a.task_id, role.is_empty()) {
                (Some(t), _) => format!("task:{t}"),
                (None, false) => format!("role:{role}"),
                (None, true) => format!("model:{}", a.model.clone().unwrap_or_default().trim().to_lowercase()),
            };
            (&mut residual, key)
        };
        match bucket.iter_mut().find(|(k, _)| *k == key) {
            Some(slot) => {
                if later(a, &slot.1) {
                    slot.1 = a.clone();
                }
            }
            None => bucket.push((key, a.clone())),
        }
    }
    let remaining: Vec<&Task> = e.tasks.iter().filter(|t| !out.iter().any(|(k, _)| *k == t.id)).collect();
    let unscoped: Vec<&(String, Artifact)> = residual.iter().filter(|(_, r)| r.task_id.is_none() && r.role.trim().is_empty()).collect();
    if e.tasks_complete && remaining.len() == 1 && unscoped.len() == 1 {
        out.push((remaining[0].id.clone(), unscoped[0].1.clone()));
    }
    out
}

/// `expertWorkerModel`.
pub fn worker_model(t: &Task, route: Option<&Artifact>) -> Option<String> {
    [route.and_then(|r| r.model.clone()), t.model.clone(), Some(t.adapter.clone())]
        .into_iter()
        .flatten()
        .find(|c| !c.trim().is_empty() && !engine_stamp(c))
        .map(|c| display_model(&c))
}

/// `displayModelId`: the id with no engine in front, so each badge names a model the same way.
pub fn display_model(id: &str) -> String {
    let mut id = id.trim();
    while let Some((head, rest)) = id.split_once('/') {
        if rest.is_empty() || !matches!(head.to_lowercase().as_str(), "agentic" | "native") {
            break;
        }
        id = rest;
    }
    id.trim().to_owned()
}

/// `workerIsRouting`.
pub fn worker_routing(status: &str) -> bool {
    matches!(status.to_lowercase().as_str(), "running" | "in_progress" | "queued" | "pending" | "registered" | "started" | "stitching")
}

/// `expertDollars`.
pub fn dollars(v: f64) -> String {
    if v == 0.0 { "$0".into() } else if v < 0.01 { format!("${v:.4}") } else { format!("${v:.2}") }
}

/// `toLocaleString('en-US')` of an integer.
pub fn grouped(n: i64) -> String {
    let digits = n.unsigned_abs().to_string();
    let mut out = String::new();
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    if n < 0 { format!("-{out}") } else { out }
}

/// The rows of a pins reply, by selection key: `{"header", "revision", "at"}` with the time `at`
/// of the reply. Only present rows with a header object count.
pub fn pin_headers(reply: &Value, at: f64) -> Vec<(String, Value)> {
    let Some(results) = reply.get("results").and_then(Value::as_array) else { return Vec::new() };
    results
        .iter()
        .filter(|r| r.pointer("/result/kind").and_then(Value::as_str) == Some("present"))
        .filter_map(|r| {
            let row = r.pointer("/result/row")?;
            let h = row.get("header").filter(|h| h.is_object())?;
            Some((selection_key(r.get("selection")?), json!({"header": h, "revision": row.get("revision"), "at": at})))
        })
        .collect()
}

/// `SessionWorkerUsage`: the totals of the session, or why they are partial.
#[derive(Clone, Debug, PartialEq)]
pub enum Usage {
    Partial(&'static str),
    Complete {
        jobs: usize,
        workers: i64,
        tokens: Option<i64>,
        cost: Option<f64>,
        measured: Option<f64>,
        estimated: Option<f64>,
        routing: Option<f64>,
        cache: Option<f64>,
        compaction: Option<f64>,
    },
}

/// The gaps that do not stop a complete list (`sessionWorkerUsage`).
const HARMLESS: &[&str] = &["legacy_ownership", "display", "economics"];
/// A header is current for one minute.
const HEADER_AGE: f64 = 60.0;

/// Each stream of the stores of this project was read to its end.
fn streams_complete(shell: &Shell, view: &View) -> bool {
    let whole = |p: &String, history: bool| {
        shell.get.get(p).is_some_and(|v| {
            let missing = v.get("missing").and_then(Value::as_array).into_iter().flatten();
            let older = shell.local(walk::OLDER).and_then(|o| o.get(p.as_str())).filter(|_| history);
            list_ok(v) && walk::complete(v, older) && missing.filter_map(Value::as_str).all(|m| has(HARMLESS, m))
        })
    };
    view.history_paths().iter().all(|p| whole(p, true)) && view.status_paths().iter().all(|p| whole(p, false))
}

/// `sessionWorkerUsage`: the totals count only when all jobs of the session are listed and each
/// one has a current header. `headers` holds the rows of [`pin_headers`].
pub fn session_usage(shell: &Shell, view: &View, headers: Option<&Value>) -> Usage {
    let failed = view.history_paths().iter().chain(&view.status_paths()).any(|p| shell.get_error(p).is_some());
    if view.refreshing || failed || shell.get_error(VIEW).is_some() {
        return Usage::Partial("Current source context unavailable");
    }
    if !view.known || !view.missing.is_empty() || view.unavailable {
        return Usage::Partial("Source enumeration incomplete");
    }
    if view.sources.iter().any(|x| x.cross_project) {
        return Usage::Partial("Sibling stores expose active jobs only");
    }
    let (rows, cut) = pm_rows(shell, view);
    if cut {
        return Usage::Partial("Membership exceeds the retained display window");
    }
    if !streams_complete(shell, view) {
        return Usage::Partial("Session membership is still being read");
    }
    let mut own: Vec<&Value> = Vec::new();
    for Listed { row, stale } in rows {
        if row.pointer("/ownership/session_id").and_then(Value::as_str) != Some(view.session.as_str()) {
            continue;
        }
        let sel = row.get("selection").unwrap_or(&Value::Null);
        let pin = headers.and_then(|h| h.get(selection_key(sel)));
        let age = pin.and_then(|p| p.get("at")).and_then(Value::as_f64).map_or(f64::INFINITY, |at| shell.now - at);
        let same = pin.and_then(|p| p.get("revision")).is_some_and(|r| r.is_i64() && Some(r) == row.get("revision"));
        let Some(h) = pin.and_then(|p| p.get("header")).filter(|_| !stale && same && (0.0..HEADER_AGE).contains(&age) && s(sel, "session_id") == view.session && s(sel, "repo") == view.repo) else {
            return Usage::Partial("Current job headers are pending or stale");
        };
        let yes = |p: &str| h.pointer(p).and_then(Value::as_bool) == Some(true);
        if !yes("/workers_complete") || !yes("/usage/complete") || h.pointer("/cost/source").and_then(Value::as_str) != Some("selected_current_records") {
            return Usage::Partial("Current worker coverage incomplete");
        }
        own.push(h);
    }
    let int = |h: &Value, p: &str| h.pointer(p).and_then(Value::as_i64);
    let Some(workers) = own.iter().map(|h| int(h, "/selected_workers")).sum::<Option<i64>>() else {
        return Usage::Partial("Worker count unavailable");
    };
    let known = |h: &Value, p: &str| int(h, p).is_some() && int(h, p) == int(h, "/selected_workers");
    let covered = own.iter().all(|h| h.pointer("/cost/complete").and_then(Value::as_bool) == Some(true) && known(h, "/usage/cost_known_workers"));
    let sum = |p: &str| own.iter().map(|h| h.pointer(p).and_then(Value::as_f64)).sum::<Option<f64>>().filter(|_| covered);
    Usage::Complete {
        jobs: own.len(),
        workers,
        tokens: own.iter().map(|h| int(h, "/usage/tokens").filter(|_| known(h, "/usage/tokens_known_workers"))).sum(),
        cost: sum("/cost/selected_usd"),
        measured: sum("/cost/measured_cost_usd"),
        estimated: sum("/cost/estimated_cost_usd"),
        routing: sum("/savings/routing_usd"),
        cache: sum("/savings/cache_usd"),
        compaction: sum("/savings/compaction_usd"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn view() -> View {
        View {
            session: "s1".into(),
            repo: "/Users/dev/work".into(),
            generation: "g1".into(),
            known: true,
            refreshing: false,
            sources: vec![Source { source: "harness".into(), state_id: "st1".into(), cross_project: false, available: true }],
            unavailable: false,
            local: Some("inc1".into()),
            local_active: true,
            no_workers_lane: false,
            missing: Vec::new(),
        }
    }

    fn job_ref(job: &str) -> Value {
        json!({"job_id": job, "state_id": "st1", "version": 2, "incarnation": "i1"})
    }

    fn pm_row(job: &str, lifecycle: &str, origin: &str, owner: &str) -> Value {
        json!({"deleted": false, "revision": 3, "lifecycle": lifecycle,
            "selection": {"source": "harness", "job_ref": job_ref(job), "session_id": "s1", "repo": "/Users/dev/work"},
            "ownership": {"origin": origin, "session_id": owner},
            "display": {"kind": "available", "goal_preview": "Audit the parser"}})
    }

    fn local_row(id: &str, lifecycle: &str, canonical_job: Option<&str>) -> Value {
        let mut r = json!({"deleted": false, "local_ref": {"job_id": id, "incarnation": "inc1"}, "session_id": "s1",
            "lifecycle": lifecycle, "kind": "provider", "display": {"label": "swarm", "goal_preview": "native goal"}});
        if let Some(j) = canonical_job {
            r["canonical"] = json!({"source": "harness", "job_ref": job_ref(j), "session_id": "s1", "dispatch_id": "d1"});
        }
        r
    }

    fn page(rows: Vec<Value>) -> Value {
        json!({"rows": rows, "page": {"outcome": "complete"}})
    }

    fn shell(pm: Vec<Value>, local: Vec<Value>) -> Shell {
        let v = view();
        let mut sh = Shell::default();
        sh.get.insert(v.list_path(&v.sources[0]), page(pm));
        sh.get.insert(v.local_path(), page(local));
        sh
    }

    fn jobs(sh: &Shell) -> Vec<Job> {
        match lists(sh, &view()) {
            Lists::Ready { jobs, .. } => jobs,
            _ => panic!("lists not ready"),
        }
    }

    #[test]
    fn a_swarm_that_ended_reads_as_one_short_line() {
        let goal = "Review the site (docs/). Each worker reads one page. Report three findings.";
        assert_eq!(first_sentence(goal), "Review the site (docs/)");
        assert_eq!(more_of(goal, 400), "Each worker reads one page. Report three findings.");
        assert_eq!(more_of(goal, 30), "Each worker reads one page\u{2026}");
        assert_eq!(more_of("One task.", 30), "");
        assert_eq!(more_of("One.\r\n.gitignore is next", 30), ".gitignore is next");
        assert_eq!((more_of("One. aa bb cc", 5), more_of("One. aa bb cc", 4)), ("aa bb\u{2026}".into(), "aa\u{2026}".into()));
        assert_eq!(["Is it old? Check.", "Use e.g. rg. Then stop.", "1. Fix it. Now."].map(first_sentence), ["Is it old?", "Use e.g. rg", "Fix it"]);
        assert_eq!(["Fix the\nbug. Now.", "Say \"go.\" Then stop.", "Fix\n\nthe bug"].map(first_sentence), ["Fix the bug", "Say \"go.\"", "Fix"]);
        // No text is lost, and no cut is inside a character.
        let parts = ["a", " ", ".", "?", "\r\n", "e.g.", "\u{a0}", ":", "1."];
        for n in 0..parts.len().pow(5) {
            let t: String = (0..5).map(|k| parts[n / parts.len().pow(k) % parts.len()]).collect();
            let words = |t: &str| t.chars().filter(|c| c.is_alphabetic() || *c == '?').collect::<String>();
            assert_eq!(words(&format!("{}{}", first_sentence(&t), more_of(&t, 99))), words(&t), "{t:?}");
            let (a, b) = t.split_at(t.char_indices().nth(t.chars().count() / 2).map_or(0, |(i, _)| i));
            assert!(more_of(&t, 2).chars().count() <= 3 && task_title(&t).len() <= t.len());
            assert_eq!(own_words(vec![a.to_owned(), b.to_owned()]).len(), 2);
        }
        assert_eq!(task_title("Your part: Shop page: review src/shop.tsx. Be short."), "Shop page");
        assert_eq!(task_title("Your part: Shop page:\nReview it."), "Shop page");
        assert_eq!(task_title("Find each caller of run().\nThen stop."), "Find each caller of run()");
        let words = |t: &[&str]| own_words(t.iter().map(|t| t.to_string()).collect());
        assert_eq!(words(&["Redesign, slice A", "Redesign, slice AB"]), ["A", "AB"]);
        assert_eq!(words(&["Same", "Same"]), ["Same", "Same"]);
        assert_eq!(words(&["Fix bug", "Fix bug now"]), ["Fix bug", "Fix bug now"]);
        assert_eq!(words(&["Prüfe a", "Prüfe"]), ["Prüfe a", "Prüfe"]);
        assert_eq!(job_end("complete", Some(7), Some(10), true), (Ended::Partial, "7 of 10 done".into()));
        assert_eq!(job_end("completed", None, None, false), (Ended::Done, String::new()));
        let job = |status: &str| Job { status: status.into(), ..Default::default() };
        let (done, failed, stopped) = (job("completed"), job("failed"), job("cancelled"));
        assert_eq!(wave_end(&[&done, &failed, &stopped]), (Ended::Partial, "1 of 3 done".into()));
        assert_eq!(wave_end(&[&failed, &stopped]).0, Ended::Failed);
        assert_eq!(wave_end(&[&stopped]).0, Ended::Stopped);
        assert_eq!(wave_end(&[&job("partial"), &failed]).1, "Partly done");
        assert_eq!([0.4, 60.0, 189.0, 3840.0].map(|t| span(Some(1000.0), Some(1000.0 + t * 1000.0)).unwrap()), ["0s", "1m", "3m 9s", "1h 4m"]);
        assert_eq!(span(Some(2000.0), Some(1000.0)), None);
        assert_eq!([5.0, 300.0, 7300.0, 200_000.0].map(|t| age(Some(1e12), 1e9 + t)), ["now", "5m", "2h", "2d"]);
        assert_eq!([820, 349_400, 999_600, 2_564_819].map(short), ["820", "349K", "1.0M", "2.6M"]);
        assert_eq!(plain_reason("http_status:400"), "Http status 400");
    }

    #[test]
    fn a_listed_canonical_row_replaces_its_native_alias() {
        let sh = shell(vec![pm_row("job_1", "running", "marionette", "s1")], vec![local_row("local-swarm-a", "running", Some("job_1"))]);
        let all = jobs(&sh);
        assert_eq!(all.len(), 1, "one row for each swarm");
        assert_eq!(all[0].id, "job_1");
        assert_eq!(all[0].aliases, vec!["local-swarm-a".to_owned()]);
        assert_eq!(all.iter().filter(|j| j.active()).count(), 1, "the active count is single");
    }

    #[test]
    fn a_canonical_ref_to_a_row_that_is_not_listed_keeps_the_native_row() {
        let sh = shell(vec![pm_row("job_2", "running", "marionette", "s1")], vec![local_row("local-swarm-a", "running", Some("job_1"))]);
        let all = jobs(&sh);
        assert_eq!(all.len(), 2);
        let native = all.iter().find(|j| j.local).expect("native row stays");
        assert_eq!(native.canonical.as_ref().and_then(|c| c.pointer("/job_ref/job_id")).and_then(Value::as_str), Some("job_1"));
        assert_eq!(native.canonical.as_ref().and_then(|c| c.get("repo")).and_then(Value::as_str), Some("/Users/dev/work"));
    }

    #[test]
    fn another_session_or_origin_does_not_replace() {
        for (origin, owner) in [("marionette", "s2"), ("cli", "s1")] {
            let sh = shell(vec![pm_row("job_1", "running", origin, owner)], vec![local_row("local-swarm-a", "running", Some("job_1"))]);
            assert_eq!(jobs(&sh).len(), 2, "{origin} {owner}");
        }
        // The canonical session must be the session of the native row.
        let canonical = json!({"source": "harness", "job_ref": job_ref("job_1"), "session_id": "s1"});
        let obs = Observed { sel: json!({"source": "harness", "job_ref": job_ref("job_1")}), lifecycle: Some("running".into()), origin: "marionette".into(), owner: "s1".into(), stale: false, revision: 1, goal: None };
        assert!(replaces(&canonical, "s1", &obs));
        assert!(!replaces(&canonical, "s2", &obs));
        let mut other = obs.clone();
        other.sel["job_ref"]["incarnation"] = json!("i2");
        assert!(!replaces(&canonical, "s1", &other));
    }

    #[test]
    fn a_stale_row_without_a_lifecycle_lets_the_alias_show() {
        let canonical = json!({"source": "harness", "job_ref": job_ref("job_1"), "session_id": "s1"});
        let mut obs = Observed { sel: json!({"source": "harness", "job_ref": job_ref("job_1")}), lifecycle: None, origin: "marionette".into(), owner: "s1".into(), stale: true, revision: 1, goal: None };
        assert!(!replaces(&canonical, "s1", &obs));
        obs.lifecycle = Some("running".into());
        assert!(replaces(&canonical, "s1", &obs));
    }

    #[test]
    fn a_live_alias_carries_its_lifecycle_while_the_pm_read_is_stale() {
        let v = view();
        let mut sh = shell(vec![pm_row("job_1", "queued", "marionette", "s1")], vec![local_row("local-swarm-a", "running", Some("job_1"))]);
        assert_eq!(jobs(&sh)[0].status, "queued");
        sh.get_errors.insert(v.list_path(&v.sources[0]), "timeout".into());
        let all = jobs(&sh);
        assert_eq!(all.len(), 1);
        assert_eq!(all[0].status, "running");
        // A terminal PM lifecycle never goes back to the alias.
        let mut sh = shell(vec![pm_row("job_1", "completed", "marionette", "s1")], vec![local_row("local-swarm-a", "running", Some("job_1"))]);
        sh.get_errors.insert(v.list_path(&v.sources[0]), "timeout".into());
        assert_eq!(jobs(&sh)[0].status, "completed");
    }

    #[test]
    fn a_canonical_ref_that_does_not_parse_fails_the_list() {
        let mut bad = local_row("local-swarm-a", "running", Some("job_1"));
        bad["canonical"]["session_id"] = json!("s2");
        assert!(matches!(lists(&shell(Vec::new(), vec![bad.clone()]), &view()), Lists::Failed));
        bad["canonical"]["session_id"] = json!("s1");
        bad["canonical"]["extra"] = json!(1);
        assert!(matches!(lists(&shell(Vec::new(), vec![bad]), &view()), Lists::Failed));
        assert_eq!(parse_canonical(None, "s1"), Ok(None));
    }

    #[test]
    fn stop_and_dashboard_use_the_canonical_selection() {
        let sh = shell(Vec::new(), vec![local_row("local-swarm-a", "running", Some("job_1"))]);
        let native = jobs(&sh).into_iter().find(|j| j.local).expect("native row");
        assert_eq!(native.pm_selection().and_then(|s| s.pointer("/job_ref/job_id")).and_then(Value::as_str), Some("job_1"));
        let path = dashboard_path(&native, "/Users/dev/work");
        assert!(path.starts_with("/api/dashboard?job=job_1&repo="), "{path}");
        assert!(path.contains("state_id=st1") && path.contains("incarnation=i1"), "{path}");
        assert_eq!(view().detail_path(native.pm_selection().unwrap()), view().detail_path(&canonical_selection(&json!({"source": "harness", "job_ref": job_ref("job_1"), "session_id": "s1"}), "/Users/dev/work")));
    }

    #[test]
    fn a_terminal_canonical_detail_settles_a_live_native_row_and_names_it() {
        let v = view();
        let mut sh = shell(Vec::new(), vec![local_row("local-swarm-a", "running", Some("job_1"))]);
        let sel = canonical_selection(&json!({"source": "harness", "job_ref": job_ref("job_1"), "session_id": "s1"}), &v.repo);
        let path = v.detail_path(&sel).unwrap();
        sh.get.insert(path.clone(), json!({"lifecycle": "completed", "display": {"kind": "available", "goal_preview": "PM goal"},
            "tasks": {"page": {"outcome": "complete", "revision": 5, "next_cursor": null}},
            "artifacts": {"page": {"outcome": "partial", "revision": 5, "next_cursor": null}}}));
        let all = jobs(&sh);
        assert_eq!(all[0].status, "completed");
        assert_eq!(all[0].goal, "PM goal");
        // A failed read of that detail is not fresh.
        sh.get_errors.insert(path, "timeout".into());
        assert_eq!(jobs(&sh)[0].status, "running");
    }

    #[test]
    fn the_status_lists_and_older_pages_add_their_jobs() {
        let v = view();
        let mut sh = shell(vec![pm_row("job_1", "completed", "marionette", "s1")], Vec::new());
        // An old job that still runs is not in the first history page.
        sh.get.insert(v.status_path(&v.sources[0], "running"), page(vec![pm_row("job_9", "running", "marionette", "s1")]));
        let base = v.list_path(&v.sources[0]);
        sh.local.insert(walk::OLDER.into(), json!({base: {"rows": [pm_row("job_5", "failed", "marionette", "s1")], "cursor": null}}));
        sh.get.insert(v.local_active_path(), page(vec![local_row("local-swarm-z", "running", None)]));
        let mut ids: Vec<String> = jobs(&sh).into_iter().map(|j| j.id).collect();
        ids.sort();
        assert_eq!(ids, ["job_1", "job_5", "job_9", "local-swarm-z"]);
        // A status list that fails hides nothing.
        sh.get_errors.insert(v.status_path(&v.sources[0], "queued"), "HTTP 500: {}".into());
        assert_eq!(jobs(&sh).len(), 4);
    }

    #[test]
    fn the_highest_revision_of_a_job_wins() {
        let v = view();
        let mut old = pm_row("job_1", "running", "marionette", "s1");
        old["revision"] = json!(2);
        let mut sh = shell(vec![pm_row("job_1", "completed", "marionette", "s1")], Vec::new());
        sh.get.insert(v.status_path(&v.sources[0], "running"), page(vec![old.clone()]));
        let all = jobs(&sh);
        assert_eq!((all.len(), all[0].status.as_str()), (1, "completed"));
        old["revision"] = json!(9);
        sh.get.insert(v.status_path(&v.sources[0], "running"), page(vec![old]));
        assert_eq!(jobs(&sh)[0].status, "running");
    }

    #[test]
    fn over_the_limit_the_active_jobs_stay() {
        let mut rows: Vec<Value> = (0..PM_MAX + 5).map(|i| pm_row(&format!("job_{i}"), "completed", "marionette", "s1")).collect();
        rows.push(pm_row("job_live", "running", "marionette", "s1"));
        let sh = shell(rows, Vec::new());
        let (kept, cut) = pm_rows(&sh, &view());
        assert!(cut);
        assert_eq!(kept.len(), PM_MAX);
        assert_eq!(kept[0].row.pointer("/selection/job_ref/job_id").and_then(Value::as_str), Some("job_live"));
    }

    #[test]
    fn commands_take_no_place_and_the_newest_workers_stay() {
        let native = |id: String, kind: &str, at: usize| {
            let mut r = local_row(&id, "completed", None);
            r["kind"] = json!(kind);
            r["created_at"] = json!(at);
            r
        };
        let mut rows: Vec<Value> = (0..LOCAL_MAX).map(|i| native(format!("local-cmd-{i}"), "run_command", 500)).collect();
        rows.extend((0..LOCAL_MAX + 5).map(|i| native(format!("local-f{i}"), "provider", i)));
        let all = jobs(&shell(Vec::new(), rows));
        assert_eq!((all.len(), all[0].id.as_str(), all[LOCAL_MAX - 1].id.as_str()), (LOCAL_MAX, "local-f104", "local-f5"));
    }

    #[test]
    fn a_store_that_gets_its_database_late_asks_for_one_refresh() {
        let mut sh = Shell::default();
        sh.get.insert(VIEW.into(), json!({"context": {"session_id": "s1", "repo": "/w", "view_generation": "g1"}, "availability": "known",
            "sources": [{"source": "harness", "state_id": "st1", "available": false}], "missing": []}));
        let v = View::read(&sh).unwrap();
        assert!(v.status_paths().is_empty());
        let reply = |missing: &str| json!({"rows": [], "page": {"outcome": "unavailable"}, "missing": [missing]});
        sh.get.insert(v.history_paths()[0].clone(), reply("store_not_created"));
        assert_eq!(v.refresh_due(&sh), None);
        sh.get.insert(v.history_paths()[0].clone(), reply("sources_not_refreshed"));
        let mark = v.refresh_due(&sh);
        assert!(mark.is_some());
        // The next generation gives the same mark, so a store that stays late does not loop.
        let next = View { generation: "g2".into(), ..v };
        sh.get.insert(next.history_paths()[0].clone(), reply("sources_not_refreshed"));
        assert_eq!(next.refresh_due(&sh), mark);
    }

    #[test]
    fn a_time_with_an_offset_keeps_its_seconds() {
        let utc = parse_time("2026-09-08T05:25:32.5Z");
        assert_eq!(utc.map(|t| t % 60_000.0), Some(32_500.0));
        assert_eq!(parse_time("2026-09-08T05:25:32.5+00:00"), utc);
        assert_eq!(parse_time("2026-09-08T07:55:32.5+02:30"), utc);
        assert_eq!(parse_time("2026-09-08T00:25:32.5-05:00"), utc);
    }

    #[test]
    fn the_detail_header_has_the_worker_counts() {
        let d = detail(&json!({"selection": {}, "tasks": {"rows": []}, "expert": {"kind": "available", "header": {"created_at": "t"},
            "economics": {"header": {"created_at": "t", "completed_workers": 3, "selected_workers": 16}}}})).unwrap();
        let h = d.header().unwrap();
        assert_eq!((h.completed_workers, h.selected_workers), (Some(3), Some(16)));
    }

    #[test]
    fn a_store_of_another_project_is_read_by_status_only() {
        let mut v = view();
        v.sources.push(Source { source: "cli".into(), state_id: "st2".into(), cross_project: true, available: true });
        assert_eq!(v.history_paths().len(), 1);
        assert_eq!(v.status_paths().len(), 2 * PM_ACTIVE.len());
        assert!(v.list_path(&v.sources[1]).ends_with("state_id=st2&mode=snapshot&status=running"));
        assert!(v.status_paths()[0].contains("state_id=st1"));
        assert!(View::cursor_path("/p?a=1", "x y").ends_with("&cursor=x+y"));
    }

    #[test]
    fn a_first_read_that_fails_is_a_failure() {
        let v = view();
        let mut sh = Shell::default();
        assert!(matches!(lists(&sh, &v), Lists::Ready { settled: false, .. }));
        sh.get_errors.insert(v.local_path(), "HTTP 500: {}".into());
        assert!(matches!(lists(&sh, &v), Lists::Failed));
        // One list with a reply is enough to show jobs.
        sh.get.insert(v.list_path(&v.sources[0]), page(vec![pm_row("job_1", "running", "marionette", "s1")]));
        assert_eq!(jobs(&sh).len(), 1);
    }

    #[test]
    fn a_backend_with_no_workers_lane_gives_its_history() {
        let mut sh = Shell::default();
        sh.get.insert(VIEW.into(), json!({"context": {"session_id": "s1", "repo": "/w", "view_generation": "g1"}, "local": {"available": true, "incarnation": "inc1"}}));
        let path = View::read(&sh).unwrap().local_path();
        assert!(path.ends_with("lane=workers"));
        sh.get_errors.insert(path.clone(), format!("{path}: HTTP 503: store_unavailable"));
        assert_eq!(View::read(&sh).unwrap().local_path(), path);
        sh.get_errors.insert(path.clone(), format!("{path}: HTTP 400: invalid_read_request"));
        assert!(View::read(&sh).unwrap().local_path().ends_with("lane=history"));
    }

    #[test]
    fn a_missed_expert_keeps_the_last_roster() {
        let v = view();
        let job = Job { selection: Some(pm_row("job_1", "running", "marionette", "s1")["selection"].clone()), ..Default::default() };
        let path = v.detail_path(job.selection.as_ref().unwrap()).unwrap();
        let reply = |expert: Value| json!({"selection": {}, "tasks": {"rows": []}, "expert": expert});
        let good = json!({"kind": "available", "tasks": [{"id": "t1", "role": "explore"}]});
        let mut sh = Shell::default();
        sh.get.insert(path.clone(), reply(good));
        let kept = keep_expert(&sh, &path).unwrap();
        sh.local.insert(EXPERTS.into(), kept);
        assert!(keep_expert(&sh, &path).is_none(), "the same expert is stored once");
        let shown = |sh: &Shell| job_detail(sh, &v, &job).and_then(|d| d.expert).map(|e| e.tasks.len());
        sh.get.insert(path.clone(), reply(json!({"kind": "unavailable", "reason": "selection_changed"})));
        assert!(keep_expert(&sh, &path).is_none());
        assert_eq!(shown(&sh), Some(1));
        sh.get.insert(path, reply(json!({"kind": "unavailable", "reason": "store_unavailable"})));
        assert_eq!(shown(&sh), None);
    }

    #[test]
    fn the_session_totals_need_current_headers_of_each_job() {
        let mut v = view();
        v.sources[0].cross_project = false;
        let row = pm_row("job_1", "completed", "marionette", "s1");
        let mut sh = shell(vec![row.clone()], Vec::new());
        sh.now = 1000.0;
        let partial = |sh: &Shell, v: &View, h: Option<&Value>| match session_usage(sh, v, h) {
            Usage::Partial(why) => why,
            Usage::Complete { .. } => "complete",
        };
        assert_eq!(partial(&sh, &v, None), "Session membership is still being read");
        for p in v.status_paths() {
            sh.get.insert(p, page(Vec::new()));
        }
        assert_eq!(partial(&sh, &v, None), "Current job headers are pending or stale");
        let header = json!({"selected_workers": 2, "workers_complete": true,
            "usage": {"complete": true, "tokens": 1500, "tokens_known_workers": 2, "cost_known_workers": 2},
            "cost": {"complete": true, "source": "selected_current_records", "selected_usd": 0.5, "measured_cost_usd": 0.5}, "savings": {"routing_usd": 0.25}});
        let reply = json!({"results": [{"selection": row["selection"], "result": {"kind": "present", "row": {"revision": 3, "header": header}}}]});
        let pins = |reply: &Value, at: f64| Value::Object(pin_headers(reply, at).into_iter().collect());
        let good = pins(&reply, 990.0);
        assert_eq!(
            session_usage(&sh, &v, Some(&good)),
            Usage::Complete { jobs: 1, workers: 2, tokens: Some(1500), cost: Some(0.5), measured: Some(0.5), estimated: None, routing: Some(0.25), cache: None, compaction: None }
        );
        assert_eq!(partial(&sh, &v, Some(&pins(&reply, 900.0))), "Current job headers are pending or stale");
        let mut other = reply.clone();
        other["results"][0]["result"]["row"]["revision"] = json!(2);
        assert_eq!(partial(&sh, &v, Some(&pins(&other, 990.0))), "Current job headers are pending or stale");
        let mut open = reply.clone();
        open["results"][0]["result"]["row"]["header"]["workers_complete"] = json!(false);
        assert_eq!(partial(&sh, &v, Some(&pins(&open, 990.0))), "Current worker coverage incomplete");
        v.missing.push("sources_not_refreshed".into());
        assert_eq!(partial(&sh, &v, Some(&good)), "Source enumeration incomplete");
        v.missing.clear();
        v.sources[0].cross_project = true;
        assert_eq!(partial(&sh, &v, Some(&good)), "Sibling stores expose active jobs only");
    }

    #[test]
    fn the_workers_of_one_call_are_one_line() {
        let job = |id: &str, status: &str, wave: &str| Job { key: id.into(), id: id.into(), status: status.into(), local: true, wave: wave.into(), wave_title: "Site redesign".into(), ..Default::default() };
        let jobs = [job("a", "failed", "local-wave-1"), job("solo", "completed", "local-wave-2"), job("b", "running", "local-wave-1"), job("c", "completed", "")];
        let ids = |l: &[Line]| l.iter().map(|l| (l.first.id.clone(), l.wave)).collect::<Vec<_>>();
        let (active, finished) = lines(&jobs);
        assert_eq!(ids(&active), [("a".to_owned(), true)]);
        assert_eq!(ids(&finished), [("solo".to_owned(), false), ("c".to_owned(), false)]);
        let workers = wave_workers(&jobs, &jobs[0]);
        assert_eq!((wave_title(&workers), wave_outcome(&workers)), ("Site redesign · 2 workers".into(), "1 running, 1 failed".into()));
        let ended = [job("a", "failed", "w"), job("b", "completed", "w"), job("c", "cancelled", "w")];
        assert_eq!(wave_outcome(&ended.iter().collect::<Vec<_>>()), "1 failed, 1 stopped, 1 done");
        // The icon of the row counts the workers that its words count.
        assert_eq!(wave_failures(&[&job("a", "partial", "w"), &job("b", "stalled", "w"), &ended[2]]), 2);
    }

    #[test]
    fn an_expanded_alias_moves_to_its_canonical_row() {
        let pm = Job { key: "pm-key".into(), aliases: vec!["local-swarm-a".into()], ..Default::default() };
        let alias = json!(["local", "inc1", "local-swarm-a"]).to_string();
        let other = json!(["local", "inc1", "local-swarm-b"]).to_string();
        assert_eq!(follow_expansion(&[alias, other.clone()], &[pm.clone()]), Some(vec![other.clone(), "pm-key".into()]));
        assert_eq!(follow_expansion(&[other], &[pm]), None);
    }
}
