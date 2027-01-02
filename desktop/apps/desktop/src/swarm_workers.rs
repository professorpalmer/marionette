//! The workers of a swarm under its transcript pill or result card (React `useSwarmWorkers`,
//! `lib/swarmWorkers.ts`). The rows come from the job metadata that the Jobs card reads: the
//! view, the history list of each store and the detail of the job. The timeline asks for the
//! rows of a job id ([`read`]), and [`Host::poll_swarm_workers`] fetches what they need. It also
//! keeps the data of the Jobs card warm while the card is shut, so the card opens with its rows and
//! its numbers, and the live dot counts the same rows.

use std::collections::{BTreeSet, HashMap};

use marionette_ui::{Action, Shell, ShellHost};
use mn_jobs::data::{self, Detail, Job, Lists, View};
use serde_json::json;
use session_view_next::receipts::{SwarmWorkers, WorkerRow};

use crate::host::Host;
use crate::net::Cmd;

/// `ACTION_MAX` (`swarmWorkers.ts`).
const ACTION_MAX: usize = 120;
/// `FINISHED`: a finished worker shows no instruction as its last action.
const FINISHED: &[&str] = &[
    "complete", "completed", "done", "failed", "error", "cancelled", "canceled", "interrupted", "partial",
    "skipped", "timeout", "timed_out", "truncated", "stalled",
];

fn finished(status: &str) -> bool {
    FINISHED.contains(&status.to_lowercase().as_str())
}

/// The detail cadence of a running swarm (the Jobs card `POLL_MS`).
const POLL_S: f64 = 2.0;
/// The cadence while a chat works and no worker runs yet, and while nothing works.
const POLL_BUSY_S: f64 = 4.0;
const POLL_IDLE_S: f64 = 10.0;
/// The status streams of one turn.
const STATUS_STEP: usize = 4;
/// The metadata paths: their reply count is the version of the rows.
const METADATA: &str = "/api/jobs/metadata";

/// `oneLine`: the first line with text, cut to `ACTION_MAX` characters.
fn one_line(text: &str) -> String {
    let line = text.lines().map(str::trim).find(|l| !l.is_empty()).unwrap_or("");
    if line.chars().count() > ACTION_MAX { format!("{}\u{2026}", line.chars().take(ACTION_MAX - 1).collect::<String>()) } else { line.to_owned() }
}

/// `displayModelId`: the model with no `agentic/` or `native/` engine part, empty when it is
/// only an engine name.
fn display_model(model: &str) -> String {
    let mut mid = model.trim();
    while let Some((head, rest)) = mid.split_once('/') {
        if matches!(head.to_lowercase().as_str(), "agentic" | "native") && !rest.is_empty() {
            mid = rest;
        } else {
            break;
        }
    }
    if matches!(mid.to_lowercase().as_str(), "" | "agentic" | "native") { String::new() } else { mid.to_owned() }
}

/// The PM job behind a transcript swarm id (`resolveSwarmSelection`): a job of the open view
/// with that id, or the job that took the place of that `local-` id.
fn job<'a>(jobs: &'a [Job], key: &str) -> Option<&'a Job> {
    jobs.iter().find(|j| !j.local && named(j, key) && j.selection.is_some())
}

fn named(job: &Job, key: &str) -> bool {
    job.id == key || job.aliases.iter().any(|a| a == key)
}

/// `swarmWorkerRows`.
fn rows(detail: &Detail) -> Option<Vec<WorkerRow>> {
    let e = detail.current_expert()?;
    Some(
        e.tasks
            .iter()
            .map(|t| {
                let status = detail.task_status.iter().find(|(id, _)| *id == t.id).map_or("unknown", |(_, s)| s.as_str()).to_owned();
                // `workerLastAction`: its failure, else its newest non-routing artifact, else
                // (while it runs) its task.
                let own: Vec<_> = e.artifacts.iter().filter(|a| a.task_id.as_deref() == Some(t.id.as_str()) && a.kind.to_lowercase() != "routing").collect();
                let last_action = if let Some(f) = own.iter().rev().map(|a| a.failure.as_str()).find(|f| !f.is_empty()) {
                    one_line(f)
                } else if let Some(h) = own.last().map(|a| a.headline.as_str()).filter(|h| !h.is_empty()) {
                    one_line(h)
                } else if finished(&status) {
                    String::new()
                } else {
                    one_line(&t.instruction)
                };
                let tokens = t.tokens_in.unwrap_or(0) + t.tokens_out.unwrap_or(0);
                WorkerRow {
                    task_id: t.id.clone(),
                    role: if t.role.is_empty() { "worker".into() } else { t.role.clone() },
                    model: t.model.as_deref().map(display_model).unwrap_or_default(),
                    status,
                    tokens: (tokens > 0).then_some(tokens),
                    last_action,
                }
            })
            .collect(),
    )
}

/// The workers of swarm `key`, when the metadata of its job is here.
pub fn read(shell: &Shell, key: &str) -> Option<SwarmWorkers> {
    let view = View::read(shell)?;
    let Lists::Ready { jobs, .. } = data::lists(shell, &view) else { return None };
    let job = job(&jobs, key)?;
    let detail = data::job_detail(shell, &view, job)?;
    Some(SwarmWorkers { job_id: job.id.clone(), rows: rows(&detail)? })
}

/// The swarms whose row said that they run and whose job has not ended. The row of a swarm in a
/// closed group is not drawn again, so the row alone does not tell the end. A `local-` id can be a
/// local row, or an alias of the job that took its place. An id with no row holds nothing.
fn running_keys(shell: &Shell, wants: &HashMap<String, bool>) -> Vec<String> {
    let mut keys: Vec<String> = wants.iter().filter(|(_, runs)| **runs).map(|(k, _)| k.clone()).collect();
    if !keys.is_empty()
        && let Some(view) = View::read(shell)
        && let Lists::Ready { jobs, .. } = data::lists(shell, &view)
    {
        keys.retain(|k| jobs.iter().any(|j| named(j, k) && !finished(&j.status)));
    }
    keys
}

/// The goal and the task of each running worker of the running swarms that the timeline drew, or
/// the goal alone while no task runs (`liveJobTodoLabelGroups`).
pub fn running_goals(h: &Host) -> Vec<Vec<String>> {
    let keys = running_keys(&h.shell, &h.swarm_wants.borrow());
    if keys.is_empty() {
        return Vec::new();
    }
    let Some(view) = View::read(&h.shell) else { return Vec::new() };
    let Lists::Ready { jobs, .. } = data::lists(&h.shell, &view) else { return Vec::new() };
    let mut out = Vec::new();
    // One entry for each job, also when two ids name it.
    for job in jobs.iter().filter(|j| !j.finished() && keys.iter().any(|k| named(j, k))) {
        let detail = data::job_detail(&h.shell, &view, job);
        let running = |id: &str| detail.as_ref().is_some_and(|d| d.task_status.iter().any(|(t, s)| t == id && !finished(s) && s != "pending"));
        let tasks: Vec<Vec<String>> = detail.as_ref().and_then(Detail::current_expert).map(|e| e.tasks.iter().filter(|t| running(&t.id)).map(|t| vec![job.goal.clone(), t.instruction.clone()]).collect()).unwrap_or_default();
        if tasks.is_empty() { out.push(vec![job.goal.clone()]) } else { out.extend(tasks) }
    }
    out
}

/// The version of every row: the count of metadata replies.
pub fn version(shell: &Shell) -> u64 {
    shell.get_seq.iter().filter(|(p, _)| p.starts_with(METADATA)).map(|(_, n)| *n).sum()
}

/// What the wanted rows need: the paths to fetch, and the paths of that set that are not here.
fn needs(shell: &Shell, wants: &HashMap<String, bool>, turn: usize) -> (Vec<String>, BTreeSet<String>) {
    let mut paths = vec![data::VIEW.to_owned()];
    if let Some(view) = View::read(shell) {
        paths.extend(view.history_paths());
        if view.local.is_some() {
            paths.push(view.local_path());
        }
        if view.local_active {
            paths.push(view.local_active_path());
        }
        if let Lists::Ready { jobs, .. } = data::lists(shell, &view) {
            for key in wants.keys() {
                if let Some(p) = job(&jobs, key).and_then(|j| view.detail_path(j.selection.as_ref()?)) {
                    paths.push(p);
                }
            }
        }
    }
    paths.dedup();
    let missing = paths.iter().filter(|p| !shell.get.contains_key(*p)).cloned().collect();
    // The streams of the active jobs, a few at each turn (`metadataStreams`). One that is not here
    // asks for no read of its own.
    if let Some(view) = View::read(shell) {
        let status = view.status_paths();
        let first = turn * STATUS_STEP % status.len().max(1);
        paths.extend(status.iter().cycle().skip(first).take(STATUS_STEP.min(status.len())).cloned());
    }
    (paths, missing)
}

impl Host {
    /// Fetches the metadata of the tracker and of the swarms the timeline drew: at once when a path
    /// is not here, and every [`POLL_S`] while a worker runs. A path that stays absent after a fetch is
    /// not fetched again until the set of absent paths changes, so a job that the stores do not
    /// hold costs one read.
    pub fn poll_swarm_workers(&mut self, now: f64, tx: &mut rune::Tx) {
        if self.swarm_session != self.shell.active {
            self.swarm_session = self.shell.active.clone();
            self.forget_swarm_wants();
        }
        let open = self.shell.board.open && self.shell.board.columns.iter().flatten().any(|t| t == mn_jobs::TAB);
        let version = version(&self.shell);
        if version != self.swarm_version {
            self.swarm_version = version;
            let live = mn_jobs::live(self);
            if live != marionette_ui::jobs::live(&self.shell) {
                self.act(Action::Local(marionette_ui::jobs::LIVE.into(), json!(live)));
            }
        }
        let wants = self.swarm_wants.borrow().clone();
        // A headless run reads only what it draws.
        if self.shell.active.is_none() || (wants.is_empty() && self.sync_backend().is_some()) {
            return;
        }
        if !open && self.sync_backend().is_none() {
            mn_jobs::warm_pins(self);
        }
        // `refreshView`: the view finds its stores once for each mark.
        if let Some(view) = View::read(&self.shell)
            && let Some(due) = view.refresh_due(&self.shell)
            && self.swarm_sources != due
            && !self.shell.is_posting(data::REFRESH)
        {
            self.swarm_sources = due;
            self.act(Action::Post { path: data::REFRESH.into(), body: json!({"view_generation": view.generation}) });
        }
        let running = !running_keys(&self.shell, &wants).is_empty() || marionette_ui::jobs::live(&self.shell) > 0;
        let every = if running {
            POLL_S
        } else if self.shell.sessions.iter().any(|r| r.busy) {
            POLL_BUSY_S
        } else {
            POLL_IDLE_S
        };
        // The open card reads its lists itself.
        if open && wants.is_empty() {
            self.swarm_polled = Some(now);
            return;
        }
        let (mut paths, mut missing) = needs(&self.shell, &wants, self.swarm_turn);
        if !open {
            let details = mn_jobs::warm_details(self);
            missing.extend(details.iter().filter(|p| !self.shell.get.contains_key(*p)).cloned());
            paths.extend(details.into_iter().filter(|p| !paths.contains(p)).collect::<Vec<_>>());
        }
        let due = match self.swarm_polled {
            None => true,
            Some(last) => now - last >= every || (!missing.is_empty() && missing != self.swarm_missing),
        };
        if due {
            self.swarm_missing = missing;
            self.swarm_polled = Some(now);
            self.swarm_turn = self.swarm_turn.wrapping_add(1);
            match self.sync_backend() {
                Some(b) => {
                    for p in paths {
                        let res = b.get(&p);
                        self.shell.store_get(p, res);
                    }
                }
                None => {
                    for p in paths {
                        let _ = self.cmds.send(Cmd::Get(p));
                    }
                }
            }
        }
        if let Some(last) = self.swarm_polled {
            tx.wake_at(last + every);
        }
    }

    /// Forgets the swarms of the last session (a session switch).
    fn forget_swarm_wants(&mut self) {
        self.swarm_wants.borrow_mut().clear();
        self.swarm_polled = None;
        self.swarm_missing.clear();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn model_and_action_follow_react() {
        assert_eq!(display_model("agentic/native/claude-opus-5-5"), "claude-opus-5-5");
        assert_eq!(display_model("agentic"), "");
        assert_eq!(display_model("openrouter/x"), "openrouter/x");
        assert_eq!(one_line("\n  first line \nsecond"), "first line");
        // Puppetmaster ends a stopped task as "skipped".
        assert!(finished("skipped") && finished("Complete") && !finished("running") && !finished("blocked"));
        let long = "a".repeat(130);
        assert_eq!(one_line(&long).chars().count(), ACTION_MAX);
    }

    /// The tracker data comes while the card is shut, and the dot counts a worker of
    /// `run_parallel`, which `GET /api/jobs` does not list.
    #[test]
    fn the_shut_tracker_keeps_its_data_and_lights_the_dot() {
        let mut h = Host::new();
        h.shell.active = Some("s1".into());
        h.shell.store_get(
            data::VIEW.into(),
            Ok(json!({"availability": "known", "context": {"session_id": "s1", "repo": "/w", "scope": "all", "view_generation": "g1"},
                "local": {"available": true, "incarnation": "inc1", "lanes": ["active", "history"]}, "sources": [], "missing": []})),
        );
        let (paths, missing) = needs(&h.shell, &HashMap::new(), 0);
        let view = View::read(&h.shell).unwrap();
        assert!(paths.contains(&view.local_active_path()) && missing.contains(&view.local_path()), "{paths:?}");
        let row = |status: &str| json!({"rows": [{"local_ref": {"job_id": "local-1f17606a", "incarnation": "inc1"}, "kind": "provider", "lifecycle": status, "revision": 1, "created_at": 1.0,
            "ownership": {"session_id": "s1"}}], "page": {"outcome": "complete", "revision": 1, "next_cursor": null}});
        h.shell.store_get(view.local_active_path(), Ok(row("running")));
        assert_eq!(mn_jobs::live(&h), 1);
        let wants = HashMap::from([("local-1f17606a".to_owned(), true)]);
        assert_eq!(running_keys(&h.shell, &wants).len(), 1);
        h.shell.store_get(view.local_active_path(), Ok(row("completed")));
        assert_eq!(mn_jobs::live(&h), 0);
        assert!(running_keys(&h.shell, &wants).is_empty());
    }

    /// The shut tracker took the same header reply at each poll, and each take woke the app for the
    /// next poll: one core was busy all the time.
    #[test]
    fn a_header_reply_wakes_the_app_one_time() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        let wakes = std::sync::Arc::new(AtomicUsize::new(0));
        let mut h = Host::new();
        h.shell.active = Some("s1".into());
        let w = wakes.clone();
        h.waker = Some(std::sync::Arc::new(move || {
            w.fetch_add(1, Ordering::SeqCst);
        }));
        let sel = json!({"source": "harness", "job_ref": {"job_id": "job_1", "state_id": "st1"}, "session_id": "s1", "repo": "/w"});
        let reply = json!({"results": [{"selection": sel, "result": {"kind": "present", "row": {"revision": 1, "header": {"task_count": 2}}}}]});
        h.shell.posts.insert(data::PINS.into(), Ok(reply));
        let mut counts = Vec::new();
        for now in [10.0, 11.0, 12.0, 90.0] {
            h.shell.now = now;
            mn_jobs::warm_pins(&mut h);
            counts.push(wakes.load(Ordering::SeqCst));
        }
        assert!(counts[0] > 0 && counts.iter().all(|n| *n == counts[0]), "{counts:?}");
        let kept = h.shell.local.values().find_map(|v| v.as_object()?.values().find(|h| h.get("header").is_some())).expect("the header");
        assert_eq!(kept["at"], json!(10.0), "the header gets old");
    }

    /// The timeline drew the swarm under its `local-` id, and the PM job took its place.
    #[test]
    fn a_swarm_with_a_local_id_gives_the_goal_of_its_job() {
        let mut h = Host::new();
        h.shell.active = Some("s1".into());
        h.shell.store_get(
            data::VIEW.into(),
            Ok(json!({"availability": "known", "context": {"session_id": "s1", "repo": "/w", "scope": "all", "view_generation": "g1"},
                "local": {"available": true, "incarnation": "inc1", "lanes": ["active", "history"]}, "sources": [{"source": "harness", "state_id": "st1"}], "missing": []})),
        );
        let view = View::read(&h.shell).unwrap();
        let job_ref = json!({"job_id": "job_1", "state_id": "st1", "version": 2, "incarnation": "i1"});
        let pm = json!({"deleted": false, "revision": 3, "lifecycle": "running", "ownership": {"origin": "marionette", "session_id": "s1"},
            "selection": {"source": "harness", "job_ref": job_ref, "session_id": "s1", "repo": "/w"}, "display": {"kind": "available", "goal_preview": "Audit the parser"}});
        let local = json!({"deleted": false, "local_ref": {"job_id": "local-swarm-a", "incarnation": "inc1"}, "session_id": "s1", "lifecycle": "running", "kind": "provider",
            "canonical": {"source": "harness", "job_ref": job_ref, "session_id": "s1", "dispatch_id": "d1"}});
        let page = |row| json!({"rows": [row], "page": {"outcome": "complete"}});
        h.shell.store_get(view.list_path(&view.sources[0]), Ok(page(pm)));
        h.shell.store_get(view.local_path(), Ok(page(local)));
        for id in ["local-swarm-a", "job_1"] {
            h.swarm_wants.borrow_mut().insert(id.to_owned(), true);
            assert_eq!(running_goals(&h), [["Audit the parser"]], "the two ids name one job");
        }
        let Lists::Ready { jobs, .. } = data::lists(&h.shell, &view) else { panic!() };
        let detail = view.detail_path(jobs[0].selection.as_ref().unwrap()).unwrap();
        let wants = HashMap::from([("local-swarm-a".to_owned(), true)]);
        assert!(needs(&h.shell, &wants, 0).0.contains(&detail));
    }

    /// The row of a swarm in a closed group never says that the swarm ended.
    #[test]
    fn a_job_that_ended_is_not_a_running_swarm() {
        let mut sh = Shell { active: Some("s1".into()), ..Shell::default() };
        sh.store_get(
            data::VIEW.into(),
            Ok(json!({"availability": "known", "context": {"session_id": "s1", "repo": "/w", "scope": "all", "view_generation": "g1"},
                "sources": [{"source": "harness", "state_id": "st1"}], "missing": []})),
        );
        let view = View::read(&sh).unwrap();
        let wants = HashMap::from([("j1".to_owned(), true)]);
        for (status, running) in [("running", 1), ("completed", 0)] {
            let row = json!({"deleted": false, "revision": 3, "lifecycle": status, "ownership": {"origin": "marionette", "session_id": "s1"},
                "selection": {"source": "harness", "job_ref": {"job_id": "j1", "state_id": "st1", "version": 2, "incarnation": "i1"}, "session_id": "s1", "repo": "/w"}});
            sh.store_get(view.list_path(&view.sources[0]), Ok(json!({"rows": [row], "page": {"outcome": "complete"}})));
            assert_eq!(running_keys(&sh, &wants).len(), running, "{status}");
        }
    }
}
