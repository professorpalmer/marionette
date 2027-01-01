//! Session state in the rail: the runner of each session (`sessionStateFeed`), the green
//! "finished while you were away" dot, nested sessions, the CodeGraph tag and the "all session
//! slots are busy" notice.
//! React sources: `LeftRail.tsx`, `leftRailSessions.ts`, `leftRailPrimitives.tsx`
//! (`RunnerStatusDot`), `NestedSessionRows.tsx` and `lib/nestedSessions.ts`.

use marionette_ui::shell::{SESSION_STATE, STORAGE_PREFIX};
use marionette_ui::{Action, SessionInfo, Shell, ShellHost};
use serde_json::{Map, Value, json};

/// `shell.local` key of the rail notice (React `sessionActivationNotice`): `{"text": <message>}`
/// or null. The app sets it when a switch, create, open or delete gets `lease_exhausted`
/// (with [`lease_message`]). The notice Dismiss sets it to null.
pub const BLOCKED: &str = "sessions.blocked";

/// `shell.local` key: the runner states of the last `GET /api/session/state` that the rail read
/// (React `runnersPrevRef`).
const RUNNERS_PREV: &str = "rail.runners_prev";
/// `shell.local` key: `{<state path>: <reply count>}`, the last reply of each session that the
/// rail read. The shell keeps the old reply of each session, so a switch back shows an old
/// reply first. React keeps one map from the newest reply (`sessionStateFeed.ts`).
const RUNNERS_SEQ: &str = "rail.runners_seq";

/// A reply that the rail did not read yet: a newer count than the last one it read for this
/// path, and not a failed read (a failure keeps the old reply but counts).
pub fn fresh_reply(used: Option<u64>, seq: u64, failed: bool) -> bool {
    !failed && used.is_none_or(|u| seq > u)
}
/// `shell.local` key: `{id: true}` for each session that finished a turn while it was not on
/// screen (React `unreadFinishedIds`).
pub const UNREAD: &str = "rail.unread";
/// The React storage key of the open or closed choice of each parent row
/// (`marionette.nest.expanded`).
pub const NEST_EXPANDED: &str = "marionette.nest.expanded";
/// `shell.local` key: the last `nest.rev` that the rail read (React `useNestRev`).
const NEST_REV: &str = "rail.nest_rev";
/// `shell.local` key: the CodeGraph status of each folder that was the current one
/// (React `codegraphByRepoRef`).
const CODEGRAPH: &str = "rail.codegraph";

/// `SESSION_LEASE_EXHAUSTED_MESSAGE`.
const LEASE_DEFAULT: &str =
    "This session could not start \u{2014} too many sessions are busy right now. Wait a moment or stop another turn, then try again.";
/// `handleDeleteSession`: a delete that worked, with no session that could open after it.
const LEASE_AFTER_DELETE: &str =
    "Session deleted. The next session could not open because all session slots are busy. Stop another turn, then select a session.";

/// A number as JavaScript prints it in a template string.
fn js_num(v: &Value) -> Option<String> {
    let n = v.as_f64()?;
    Some(if n.fract() == 0.0 && n.abs() < 1e15 { format!("{}", n as i64) } else { format!("{n}") })
}

/// `isLeaseExhaustedError` and `formatLeaseExhaustedMessage` (`leftRailSessions.ts`) for the JSON
/// body of a failed reply: the rail notice text, or none when the failure is not a full lease
/// table. A body with `deleted` (a delete that worked before the next open failed) gives the
/// `handleDeleteSession` text.
pub fn lease_message(body: &Value) -> Option<String> {
    let code = body.get("code").and_then(Value::as_str) == Some("lease_exhausted");
    let words = body
        .as_str()
        .or_else(|| body.get("message").and_then(Value::as_str).filter(|m| !m.is_empty()))
        .or_else(|| body.get("error").and_then(Value::as_str))
        .unwrap_or("")
        .to_lowercase();
    if !(code || words.contains("lease_exhausted") || words.contains("session runner lease exhausted")) {
        return None;
    }
    if code && body.get("deleted").and_then(Value::as_str).is_some_and(|d| !d.is_empty()) {
        return Some(LEASE_AFTER_DELETE.into());
    }
    let max = body.get("max_concurrent").filter(|v| v.is_number()).and_then(js_num);
    let active = body.get("active_count").filter(|v| v.is_number()).and_then(js_num);
    let titles: Vec<String> = body
        .get("busy_session_titles")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .map(|t| match t {
                    Value::String(s) => s.trim().to_owned(),
                    other => other.to_string().trim().to_owned(),
                })
                .filter(|t| !t.is_empty())
                .collect()
        })
        .unwrap_or_default();
    let capacity = max.map(|m| match &active {
        Some(a) => format!("{a}/{m}"),
        None => m,
    });
    let quoted = titles.iter().map(|t| format!("\"{t}\"")).collect::<Vec<_>>().join(", ");
    Some(match (titles.is_empty(), capacity) {
        (false, Some(c)) => format!("Too many sessions are busy ({c}). Stop one of: {quoted} \u{2014} then try again."),
        (false, None) => format!("Too many sessions are busy. Stop one of: {quoted} \u{2014} then try again."),
        (true, Some(c)) => {
            format!("This session could not start \u{2014} session capacity is full ({c}). Wait a moment or stop another turn, then try again.")
        }
        (true, None) => LEASE_DEFAULT.into(),
    })
}

/// The `runners` map of `GET /api/session/state` (`running`, `idle`, `attaching`, `missing`).
pub fn runners(shell: &Shell) -> Map<String, Value> {
    shell.get(SESSION_STATE).and_then(|v| v["runners"].as_object()).cloned().unwrap_or_default()
}

/// The runner state of a row: the feed state, `running` while this app runs a turn in it
/// (`busy`), else `idle`. `missing` counts as no state (`RunnerStatusDot`).
pub fn runner_of<'a>(runners: &'a Map<String, Value>, x: &SessionInfo) -> &'a str {
    if x.busy {
        return "running";
    }
    match runners.get(&x.id).and_then(Value::as_str) {
        Some(s) if s != "missing" => s,
        _ => "idle",
    }
}

/// `collectUnreadFinishedSessionIds`: sessions other than `active` that went from `running` to
/// `idle`.
pub fn finished_ids(prev: &Map<String, Value>, next: &Map<String, Value>, active: Option<&str>) -> Vec<String> {
    next.iter()
        .filter(|(id, status)| Some(id.as_str()) != active && status.as_str() == Some("idle") && prev.get(*id).and_then(Value::as_str) == Some("running"))
        .map(|(id, _)| id.clone())
        .collect()
}

/// True when `id` has the green unread dot.
pub fn unread(shell: &Shell, id: &str) -> bool {
    shell.local(UNREAD).and_then(|m| m.get(id)).and_then(Value::as_bool).unwrap_or(false)
}

/// Clears the unread dot of `id` (a press on its row).
pub fn clear_unread<S: ShellHost>(s: &mut S, id: &str) {
    if let Some(mut m) = s.shell().local(UNREAD).and_then(Value::as_object).cloned()
        && m.remove(id).is_some()
    {
        s.act(Action::Local(UNREAD.into(), Value::Object(m)));
    }
}

/// An element that runs once when it mounts.
fn once<S: ShellHost>(key: String, f: impl Fn(&mut S, &mut rune::Tx) + 'static) -> rune::El {
    rune::el().key(key).size(0.0, 0.0).on_mount(f)
}

/// The elements that follow each new session state reply: the unread dots
/// (`useSessionStateFeed` in `LeftRail.tsx`), the reload of the current folder when `nest.rev`
/// moves (`useNestRev`), and the CodeGraph status of the current folder.
pub fn settle<S: ShellHost>(s: &S) -> Vec<rune::El> {
    let shell = s.shell();
    let mut out = Vec::new();
    let next = runners(shell);
    let prev = shell.local(RUNNERS_PREV).and_then(Value::as_object).cloned();
    let (path, seq) = (shell.expand(SESSION_STATE), shell.get_seq(SESSION_STATE));
    let used = shell.local(RUNNERS_SEQ).and_then(|m| m.get(&path)).and_then(Value::as_u64);
    if shell.get(SESSION_STATE).is_some_and(|v| v["runners"].is_object()) && fresh_reply(used, seq, shell.get_error(SESSION_STATE).is_some()) {
        let changed = prev.as_ref() != Some(&next);
        let active = shell.active.clone();
        let finished = if changed { finished_ids(&prev.unwrap_or_default(), &next, active.as_deref()) } else { Vec::new() };
        out.push(once::<S>(format!("rail-runners-{path}-{seq}"), move |s, _tx| {
            let mut seen = s.shell().local(RUNNERS_SEQ).and_then(Value::as_object).cloned().unwrap_or_default();
            seen.insert(path.clone(), json!(seq));
            s.act(Action::Local(RUNNERS_SEQ.into(), Value::Object(seen)));
            if changed {
                s.act(Action::Local(RUNNERS_PREV.into(), Value::Object(next.clone())));
            }
            if !finished.is_empty() {
                let mut m = s.shell().local(UNREAD).and_then(Value::as_object).cloned().unwrap_or_default();
                for id in &finished {
                    m.insert(id.clone(), Value::Bool(true));
                }
                s.act(Action::Local(UNREAD.into(), Value::Object(m)));
            }
        }));
    }
    let rev = shell.get(SESSION_STATE).and_then(|v| v["nest"]["rev"].as_f64());
    let seen = shell.local(NEST_REV).and_then(Value::as_f64);
    if let Some(rev) = rev
        && seen != Some(rev)
    {
        let current = crate::workspace(shell.get(crate::WORKSPACE), &crate::home_dir()).current;
        // The first read only records the counter. A later change reads the folder again.
        let changed = seen.is_some();
        out.push(once::<S>(format!("rail-nest-rev-{rev}"), move |s, _tx| {
            s.act(Action::Local(NEST_REV.into(), json!(rev)));
            if changed && !current.is_empty() {
                s.act(Action::Refresh(crate::folder_path(&current)));
            }
        }));
    }
    if let Some(ws) = shell.get(crate::WORKSPACE)
        && let (Some(repo), Some(status)) = (ws["repo"].as_str().filter(|r| !r.is_empty()), ws["codegraph_status"].as_str().filter(|r| !r.is_empty()))
        && shell.local(CODEGRAPH).and_then(|m| m.get(repo)).and_then(Value::as_str) != Some(status)
    {
        let (repo, status) = (repo.to_owned(), status.to_owned());
        out.push(once::<S>(format!("rail-codegraph-{repo}-{status}"), move |s, _tx| {
            let mut m = s.shell().local(CODEGRAPH).and_then(Value::as_object).cloned().unwrap_or_default();
            m.insert(repo.clone(), json!(status));
            s.act(Action::Local(CODEGRAPH.into(), Value::Object(m)));
        }));
    }
    out
}

/// `codegraphStatusFor`: the status of the current folder from the workspace read, else the last
/// status that the rail saw for that folder.
pub fn codegraph_status(shell: &Shell, repo: &str, current: bool) -> Option<String> {
    if current && let Some(s) = shell.get(crate::WORKSPACE).and_then(|w| w["codegraph_status"].as_str()).filter(|s| !s.is_empty()) {
        return Some(s.to_owned());
    }
    // Marionette: nothing reads the status of the other folders again, so "indexing" has no end there.
    shell.local(CODEGRAPH).and_then(|m| m.get(repo)).and_then(Value::as_str).filter(|s| !codegraph_busy(s)).map(str::to_owned)
}

/// Does the folder get its index now?
pub fn codegraph_busy(status: &str) -> bool {
    matches!(status, "indexing" | "pending")
}

/// The open folder gets its index: the app reads `GET /api/workspace` again until it is ready.
pub fn codegraph_waits(shell: &Shell) -> bool {
    shell.get(crate::WORKSPACE).and_then(|w| w["codegraph_status"].as_str()).is_some_and(codegraph_busy)
}

/// `codegraphAttentionLabel`: the tag text, or none for `ready`, `none` and no status.
pub fn codegraph_label(status: &str) -> Option<String> {
    match status {
        "" | "ready" | "none" => None,
        "needs_scope" => Some("scope".into()),
        "pending" => Some("indexing".into()),
        "unsupported" => Some("failed".into()),
        other => Some(other.into()),
    }
}

/// One top-level row and its nested children (`SessionTreeNode`).
pub struct Node {
    pub row: SessionInfo,
    pub children: Vec<SessionInfo>,
}

/// The parent id of a nested session row.
pub fn parent_of(x: &SessionInfo) -> Option<&str> {
    x.raw["nest"]["parent_id"].as_str().filter(|p| !p.is_empty())
}

/// `buildSessionTree`: children go under their parent when the parent is in the same list, oldest
/// first. A child whose parent is not listed stays at the top. The order of the rows holds.
pub fn session_tree(rows: &[SessionInfo]) -> Vec<Node> {
    let listed = |id: &str| rows.iter().any(|r| r.id == id);
    rows.iter()
        .filter(|r| !parent_of(r).is_some_and(listed))
        .map(|r| {
            let mut children: Vec<SessionInfo> = rows.iter().filter(|c| parent_of(c) == Some(r.id.as_str())).cloned().collect();
            children.sort_by(|a, b| a.created.total_cmp(&b.created));
            Node { row: r.clone(), children }
        })
        .collect()
}

/// `nestStatus`: a running or attaching runner is `working`, else the stored status, else `done`.
pub fn nest_status(x: &SessionInfo, runners: &Map<String, Value>) -> String {
    match runners.get(&x.id).and_then(Value::as_str) {
        Some("running" | "attaching") => "working".into(),
        _ if x.busy => "working".into(),
        _ => x.raw["nest"]["status"].as_str().filter(|s| !s.is_empty()).unwrap_or("done").to_owned(),
    }
}

/// `nestStatusLabel`.
pub fn nest_label(status: &str) -> &'static str {
    match status {
        "working" => "Working",
        "failed" => "Failed",
        "stopped" => "Stopped",
        _ => "Done",
    }
}

/// `nestedSessionsLabel`.
pub fn nested_label(n: usize) -> String {
    if n == 1 { "1 nested session".into() } else { format!("{n} nested sessions") }
}

/// `isNestExpanded`: the stored choice of the parent, else open when the parent or a child is on
/// screen or a child runs.
pub fn nest_expanded(shell: &Shell, parent: &SessionInfo, children: &[SessionInfo], runners: &Map<String, Value>) -> bool {
    let stored = shell.local(&format!("{STORAGE_PREFIX}{NEST_EXPANDED}")).and_then(|m| m.get(&parent.id)).and_then(Value::as_bool);
    stored.unwrap_or_else(|| {
        let active = shell.active.as_deref();
        active == Some(parent.id.as_str())
            || children.iter().any(|c| active == Some(c.id.as_str()) || runners.get(&c.id).and_then(Value::as_str) == Some("running") || c.busy)
    })
}

/// `toggleNest`: stores the other state of the parent.
pub fn toggle_nest<S: ShellHost>(s: &mut S, parent: &str, expanded: bool) {
    let key = format!("{STORAGE_PREFIX}{NEST_EXPANDED}");
    let mut m = s.shell().local(&key).and_then(Value::as_object).cloned().unwrap_or_default();
    m.insert(parent.to_owned(), Value::Bool(!expanded));
    s.act(Action::Local(key, Value::Object(m)));
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(id: &str, parent: Option<&str>, created: f64) -> SessionInfo {
        let raw = match parent {
            Some(p) => json!({"id": id, "nest": {"parent_id": p, "name": id}}),
            None => json!({"id": id}),
        };
        SessionInfo { id: id.into(), created, raw, ..Default::default() }
    }

    #[test]
    fn lease_message_follows_format_lease_exhausted_message() {
        assert_eq!(lease_message(&json!({"code": "conflict", "error": "busy"})), None);
        assert_eq!(lease_message(&json!({"code": "lease_exhausted"})).as_deref(), Some(LEASE_DEFAULT));
        let full = json!({"code": "lease_exhausted", "max_concurrent": 4, "active_count": 4, "busy_session_titles": [" Fix login ", "", "Docs"]});
        assert_eq!(lease_message(&full).unwrap(), "Too many sessions are busy (4/4). Stop one of: \"Fix login\", \"Docs\" \u{2014} then try again.");
        let titles = json!({"code": "lease_exhausted", "busy_session_titles": ["A"]});
        assert_eq!(lease_message(&titles).unwrap(), "Too many sessions are busy. Stop one of: \"A\" \u{2014} then try again.");
        let cap = json!({"code": "lease_exhausted", "max_concurrent": 3});
        assert!(lease_message(&cap).unwrap().contains("session capacity is full (3)."));
        // Older servers name the code only in the text.
        assert!(lease_message(&json!({"error": "Session runner lease exhausted"})).is_some());
        assert_eq!(lease_message(&json!({"code": "lease_exhausted", "deleted": "s1"})).as_deref(), Some(LEASE_AFTER_DELETE));
    }

    #[test]
    fn unread_ids_are_runs_that_ended_off_screen() {
        let prev = json!({"a": "running", "b": "running", "c": "idle", "d": "running"});
        let next = json!({"a": "idle", "b": "idle", "c": "idle", "d": "running"});
        let got = finished_ids(prev.as_object().unwrap(), next.as_object().unwrap(), Some("b"));
        assert_eq!(got, vec!["a".to_owned()]);
    }

    #[test]
    fn an_old_cached_reply_is_not_read_again() {
        assert!(fresh_reply(None, 1, false), "the first reply of a session");
        assert!(!fresh_reply(Some(3), 3, false), "the cached reply after a switch back");
        assert!(fresh_reply(Some(3), 4, false), "a new reply");
        assert!(!fresh_reply(Some(3), 4, true), "a failed read keeps the old reply");
    }

    #[test]
    fn runner_state_reads_the_feed_and_the_local_turn() {
        let r = json!({"a": "attaching", "b": "missing"});
        let r = r.as_object().unwrap();
        assert_eq!(runner_of(r, &row("a", None, 0.0)), "attaching");
        assert_eq!(runner_of(r, &row("b", None, 0.0)), "idle");
        let mut busy = row("c", None, 0.0);
        busy.busy = true;
        assert_eq!(runner_of(r, &busy), "running");
    }

    #[test]
    fn children_go_under_a_listed_parent_oldest_first() {
        let rows = [row("p", None, 1.0), row("c2", Some("p"), 3.0), row("c1", Some("p"), 2.0), row("o", Some("gone"), 4.0)];
        let tree = session_tree(&rows);
        assert_eq!(tree.iter().map(|n| n.row.id.as_str()).collect::<Vec<_>>(), ["p", "o"]);
        assert_eq!(tree[0].children.iter().map(|c| c.id.as_str()).collect::<Vec<_>>(), ["c1", "c2"]);
        assert!(tree[1].children.is_empty());
    }

    #[test]
    fn nest_status_and_open_state() {
        let mut c = row("c", Some("p"), 1.0);
        let none = Map::new();
        assert_eq!(nest_status(&c, &none), "done");
        c.raw["nest"]["status"] = json!("failed");
        assert_eq!(nest_status(&c, &none), "failed");
        let run = json!({"c": "running"});
        assert_eq!(nest_status(&c, run.as_object().unwrap()), "working");
        let mut shell = Shell::default();
        let p = row("p", None, 0.0);
        assert!(!nest_expanded(&shell, &p, std::slice::from_ref(&c), &none));
        assert!(nest_expanded(&shell, &p, std::slice::from_ref(&c), run.as_object().unwrap()));
        shell.active = Some("p".into());
        assert!(nest_expanded(&shell, &p, std::slice::from_ref(&c), &none));
        shell.local.insert(format!("{STORAGE_PREFIX}{NEST_EXPANDED}"), json!({"p": false}));
        assert!(!nest_expanded(&shell, &p, std::slice::from_ref(&c), &none), "the stored choice wins");
        assert_eq!(nested_label(1), "1 nested session");
        assert_eq!(nested_label(3), "3 nested sessions");
    }

    #[test]
    fn codegraph_labels() {
        assert_eq!(codegraph_label("ready"), None);
        assert_eq!(codegraph_label("none"), None);
        assert_eq!(codegraph_label("needs_scope").as_deref(), Some("scope"));
        assert_eq!(codegraph_label("pending").as_deref(), Some("indexing"));
        assert_eq!(codegraph_label("unsupported").as_deref(), Some("failed"));
        assert_eq!(codegraph_label("indexing").as_deref(), Some("indexing"));
    }
}
