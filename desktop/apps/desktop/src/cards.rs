//! The host side of the Marionette cards in the timeline (`session_view_next::mn`): the plan
//! (React `PlanCard`), Undo and Redo of a turn (`TurnChangesFooter`), the secret request card,
//! the Run button of a command, and the wait line of a live turn.

use std::collections::HashMap;

use marionette_ui::shell::{BROWSER_URL, SESSION_STATE, TERMINAL_RUN};
use marionette_ui::{Action, BoardOp, ShellHost};
use rune::Tx;
use serde_json::{Value, json};
use session_view_next::mn::changes::UndoState;
use session_view_next::mn::plan::{Child, PlanData};
use session_view_next::mn::secret_card::{SecretRequest, SecretState};

use crate::host::{Host, wall_ms};

const TODO: &str = "/api/session/todo";

/// The plan of a session as the state replies give it (React `sessionTodos.ts`).
#[derive(Default)]
struct Plan {
    /// The `todos` text of the last state reply.
    raw: String,
    /// What the card shows: `raw`, a newer plan of a plan call, or nothing after a dismiss.
    shown: String,
    version: u64,
    /// The open turn, or the last turn of an idle chat, wrote it.
    written: bool,
}

#[derive(Default)]
pub struct Cards {
    plans: HashMap<String, Plan>,
    undo: HashMap<String, UndoState>,
    secrets: HashMap<String, SecretState>,
    /// Grows with each change of `undo` and `secrets`.
    version: u64,
    /// When the open turn of a session began.
    began: HashMap<String, i64>,
}

/// What a tagged post (`Pending::Card`) does with its reply.
pub enum CardPost {
    Restore { checkpoint: String, redo: bool },
    Secret { session: String, key: String, save: bool },
}

impl Host {
    /// Takes the plan of the active session from the last state reply. True when it changed.
    pub fn sync_plan(&mut self) -> bool {
        let Some(id) = self.shell.active.clone() else { return false };
        let Some(state) = self.shell.get(SESSION_STATE) else { return false };
        let raw = state.get("todos").filter(|t| t["phases"].as_array().is_some_and(|p| !p.is_empty())).map(Value::to_string).unwrap_or_default();
        let active = self.plan_active(&id);
        let plan = self.cards.plans.entry(id).or_default();
        if plan.raw == raw {
            return false;
        }
        plan.raw.clone_from(&raw);
        // The reply that follows a plan call holds the plan of `publish_plan`.
        if plan.shown == raw {
            return false;
        }
        plan.shown = raw;
        plan.version += 1;
        plan.written |= active;
        true
    }

    /// `publishSessionTodos(d.todos, d.session_id)`: a plan call gives the new plan in its
    /// result frame.
    pub fn publish_plan(&mut self, data: &Value) {
        let Some(id) = data["session_id"].as_str().map(str::trim).filter(|s| !s.is_empty()) else { return };
        if !data["todos"]["phases"].is_array() {
            return;
        }
        // `raw` stays: the cached state reply is from before this call and must not bring the old
        // plan back.
        let plan = self.cards.plans.entry(id.to_owned()).or_default();
        plan.shown = data["todos"].to_string();
        plan.version += 1;
        plan.written = true;
        // A state reply from before this call must not bring the old plan back.
        self.state_at = None;
    }

    /// The plan of `session` is from before the turn that begins now.
    pub fn plan_is_old(&mut self, session: &str) {
        if let Some(plan) = self.cards.plans.get_mut(session) {
            plan.written = false;
        }
    }

    /// The rows of the open turn of `session` hold a plan call.
    pub fn plan_is_new(&mut self, session: &str) {
        self.cards.plans.entry(session.to_owned()).or_default().written = true;
    }

    /// A turn of `session` runs. A wake is no message of the user: the turn that started the
    /// workers goes on.
    pub fn plan_active(&self, session: &str) -> bool {
        self.busy(session) || self.carries_on(session)
    }

    pub fn turn_began(&mut self, session: &str) {
        self.cards.began.insert(session.to_owned(), wall_ms());
    }

    pub fn plan_data(&self, session: &str) -> Option<PlanData> {
        let plan = self.cards.plans.get(session).filter(|p| !p.shown.is_empty())?;
        let state = self.shell.get(SESSION_STATE);
        let s = |v: &Value, k: &str| v[k].as_str().unwrap_or("").to_owned();
        let children = state.and_then(|v| v["nest"]["children"].as_array()).into_iter().flatten();
        Some(PlanData {
            snapshot: plan.shown.clone(),
            version: plan.version,
            active: self.plan_active(session),
            written: plan.written,
            live_owner: self.awaiting(session),
            job_labels: self.live_job_labels(session),
            children: children.map(|c| Child { id: s(c, "id"), status: s(c, "status"), title: s(c, "title"), report: s(c, "report") }).collect(),
        })
    }

    /// `liveJobTodoLabelGroups`: the goal of each running swarm that the chat shows.
    fn live_job_labels(&self, session: &str) -> Vec<Vec<String>> {
        #[cfg(feature = "jobs")]
        {
            let _ = session;
            crate::swarm_workers::running_goals(self)
        }
        #[cfg(not(feature = "jobs"))]
        {
            let _ = session;
            Vec::new()
        }
    }

    /// "Dismiss plan": the card goes now, and the backend clears the plan.
    pub fn plan_dismiss(&mut self, session: &str) {
        if let Some(plan) = self.cards.plans.get_mut(session) {
            plan.shown.clear();
            plan.version += 1;
        }
        self.act(Action::PostOnly { path: TODO.into(), body: json!({"command": "/todo clear", "session_id": session}) });
        self.act(Action::Refresh(SESSION_STATE.into()));
    }

    /// The wait line of the open turn, or a hint that no frame gives.
    pub fn wait_line(&self, session: &str) -> Option<String> {
        use opencode_kit::model::{Message, Part, ToolStatus};
        if let Some(hint) = self.live_hint(session) {
            return Some(hint.to_owned());
        }
        let turn = self.turns.get(session).filter(|t| !t.ended())?;
        let elapsed = self.cards.began.get(session).map(|at| self.now_ms - at);
        let running = self.talks.borrow().get(session).and_then(|t| t.messages.last().map(|m| matches!(m, Message::Assistant(a) if matches!(a.parts.last(), Some(Part::Tool(t)) if matches!(t.status, ToolStatus::Pending | ToolStatus::Running))))).unwrap_or(false);
        marionette_wire::wait::waiting_line(&self.driver(session), elapsed, turn.wait_hint(), turn.has_signal(), running)
    }

    /// Undo or Redo of a turn: `POST /api/checkpoints/restore`.
    pub fn restore(&mut self, checkpoint: &str, target: &str, redo: bool) {
        if self.cards.undo.get(checkpoint) == Some(&UndoState::Busy) || target.is_empty() {
            return;
        }
        self.set_undo(checkpoint, UndoState::Busy);
        self.post_card("/api/checkpoints/restore", json!({"id": target}), CardPost::Restore { checkpoint: checkpoint.to_owned(), redo });
    }

    fn set_undo(&mut self, checkpoint: &str, state: UndoState) {
        self.cards.undo.insert(checkpoint.to_owned(), state);
        self.cards.version += 1;
    }

    pub fn undo_state(&self, checkpoint: &str) -> UndoState {
        self.cards.undo.get(checkpoint).cloned().unwrap_or_default()
    }

    /// Save or Dismiss of a secret request. The value goes only into the post.
    pub fn answer_secret(&mut self, req: SecretRequest, value: Option<String>) {
        let session = if req.session_id.is_empty() { self.shell.active.clone().unwrap_or_default() } else { req.session_id };
        let mut body = json!({"session_id": session, "connector": req.connector, "field": req.field});
        let save = value.is_some();
        if let Some(v) = value {
            body["value"] = Value::String(v);
        }
        self.set_secret(&req.key, if save { "saving" } else { "declined" }, None);
        let path = if save { "/api/secrets/submit" } else { "/api/secrets/dismiss" };
        self.post_card(path, body, CardPost::Secret { session, key: req.key, save });
    }

    fn set_secret(&mut self, key: &str, status: &str, error: Option<String>) {
        self.cards.secrets.insert(key.to_owned(), SecretState { status: status.to_owned(), error });
        self.cards.version += 1;
    }

    pub fn secret_state(&self, key: &str) -> Option<SecretState> {
        self.cards.secrets.get(key).cloned()
    }

    pub fn cards_version(&self) -> u64 {
        self.cards.version
    }

    /// The reply of a card post.
    pub fn on_card(&mut self, post: CardPost, res: Result<Value, String>) {
        let words = |e: &str| marionette_client::error_words(e).to_owned();
        match post {
            CardPost::Restore { checkpoint, redo } => {
                let state = match &res {
                    Ok(v) if v["ok"] == false => UndoState::Error(v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("Restore failed").to_owned()),
                    Ok(_) if redo => UndoState::Idle,
                    Ok(v) => UndoState::Undone { redo: v["auto_snapshot_id"].as_str().unwrap_or("").to_owned() },
                    Err(e) => UndoState::Error(words(e)),
                };
                let changed = !matches!(state, UndoState::Error(_));
                self.set_undo(&checkpoint, state);
                if changed {
                    // Open editors, Files and Git read the files again (`notifyWorkspaceMutated`).
                    self.act(Action::Mutated(None));
                    self.fetch_wants();
                }
            }
            CardPost::Secret { session, key, save } => match &res {
                Ok(v) => {
                    self.set_secret(&key, if save { "saved" } else { "declined" }, None);
                    if save && v["resume"] == true {
                        self.pilot_resume(&session);
                    }
                }
                Err(e) => self.set_secret(&key, "error", Some(words(e))),
            },
        }
    }

    /// The Run button (`openAgentCommand(cmd, {run: true})`): the Terminal card opens and gets the
    /// command.
    pub fn run_in_terminal(&mut self, command: &str) {
        let seq = wall_ms();
        self.act(Action::Local(TERMINAL_RUN.into(), json!({"command": command, "seq": seq})));
        self.act(Action::Board(BoardOp::Open("terminal".into())));
    }

    /// "Open in-app browser".
    pub fn open_in_browser_card(&mut self, url: &str, tx: &mut Tx) {
        tx.instant();
        self.act(Action::Local(BROWSER_URL.into(), Value::String(url.to_owned())));
        self.act(Action::Board(BoardOp::Open("browser".into())));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use session_view_next::TimelineHost;

    fn host(todos: Value) -> Host {
        let mut h = Host::new();
        h.shell.active = Some("a".into());
        state(&mut h, todos);
        h
    }

    fn state(h: &mut Host, todos: Value) {
        let path = h.shell.expand(SESSION_STATE);
        h.shell.store_get(path, Ok(json!({"todos": todos, "active_view_id": "a"})));
    }

    /// The backend started the turn, and its plan call came before this client watched it.
    #[test]
    fn the_plan_of_a_turn_that_the_app_joins_is_not_old() {
        let mut h = host(json!({"phases": [{"name": "Work", "tasks": []}]}));
        h.sync_plan();
        let user = json!({"type": "message", "role": "user", "text": "go", "ts": 1});
        let todo = json!({"type": "card", "kind": "todo", "id": "c1", "ts": 2});
        h.attached("a", &[todo.clone(), user.clone()]);
        assert_eq!(h.plan_data("a").map(|p| p.written), Some(false));
        h.end_turn_now("a", false);
        h.attached("a", &[user, todo]);
        assert_eq!(h.plan_data("a").map(|p| p.written), Some(true));
    }

    #[test]
    fn the_plan_version_grows_only_with_a_new_plan() {
        let plan = |s: &str| json!({"phases": [{"name": "Work", "tasks": [{"content": "One", "status": s}]}]});
        let mut h = host(plan("pending"));
        assert!(h.sync_plan());
        assert!(!h.sync_plan());
        assert_eq!(h.plan_data("a").map(|p| p.version), Some(1));
        state(&mut h, plan("in_progress"));
        assert!(h.sync_plan());
        h.plan_dismiss("a");
        assert!(h.plan_data("a").is_none());
        // The state reply from before the clear does not bring the plan back.
        assert!(!h.sync_plan());
        assert!(h.plan_data("a").is_none());
        state(&mut h, plan("completed"));
        assert!(h.sync_plan());
        assert!(h.plan_data("a").is_some());
        // The state reply from before a plan call does not replace the plan of the call.
        h.publish_plan(&json!({"session_id": "a", "todos": plan("pending")}));
        assert!(!h.sync_plan());
        assert_eq!(h.plan_data("a").map(|p| p.snapshot), Some(plan("pending").to_string()));
        // The next reply holds that plan: nothing changes.
        state(&mut h, plan("pending"));
        assert!(!h.sync_plan());
    }

    /// The plan of a turn after a dismiss is the plan of that turn, live and settled.
    #[test]
    fn a_new_plan_after_a_dismiss_is_not_an_old_plan() {
        use session_view_next::mn::plan::{Mode, model};
        let todos = json!({"phases": [{"name": "Work", "tasks": [{"content": "One", "status": "pending"}]}]});
        let mut h = host(todos.clone());
        let mode = |h: &Host| h.plan_data("a").and_then(|d| model(&d, false)).map(|p| p.mode);
        h.sync_plan();
        assert_eq!(mode(&h), None);
        h.begin_turn("a", "go");
        assert_eq!(mode(&h), Some(Mode::Stale));
        h.stream_end("a", None);
        assert_eq!(mode(&h), None);
        h.plan_dismiss("a");
        h.begin_turn("a", "again");
        h.publish_plan(&json!({"session_id": "a", "todos": todos}));
        assert_eq!(mode(&h), Some(Mode::Live));
        h.stream_end("a", None);
        assert_eq!(mode(&h), Some(Mode::Settled));
    }

    #[test]
    fn undo_gives_a_redo_and_a_failure_keeps_its_words() {
        let mut h = host(json!({}));
        h.restore("cp1", "cp1", false);
        assert_eq!(h.undo_state("cp1"), UndoState::Busy);
        h.on_card(CardPost::Restore { checkpoint: "cp1".into(), redo: false }, Ok(json!({"ok": true, "auto_snapshot_id": "auto9"})));
        assert_eq!(h.undo_state("cp1"), UndoState::Undone { redo: "auto9".into() });
        assert_eq!(h.shell.mutations.len(), 1);
        h.on_card(CardPost::Restore { checkpoint: "cp1".into(), redo: true }, Ok(json!({"ok": true})));
        assert_eq!(h.undo_state("cp1"), UndoState::Idle);
        h.on_card(CardPost::Restore { checkpoint: "cp1".into(), redo: false }, Err("/api/checkpoints/restore: HTTP 500: no such checkpoint".into()));
        assert_eq!(h.undo_state("cp1"), UndoState::Error("no such checkpoint".into()));
        assert_eq!(h.shell.mutations.len(), 2);
    }

    /// The stored edit and write cards of a turn give its changed files.
    #[test]
    fn stored_edits_give_the_changed_files() {
        let mut h = host(json!({}));
        let card = |id: &str, kind: &str, path: &str| {
            json!({"type": "card", "id": id, "kind": kind, "goal": path, "ts": 7, "result": {"types": ["file"], "duration_ms": 0,
                "diff": {"added": 1, "removed": 0, "patch": format!("--- a/{path}\n+++ b/{path}\n@@ -1 +1,2 @@\n x\n+y\n"), "truncated": false}}})
        };
        h.load("a", &[
            json!({"type": "message", "role": "user", "text": "q", "ts": 5}),
            card("c1", "edit_file", "README.md"),
            card("c2", "write_file", "app/main.py"),
            json!({"type": "message", "role": "assistant", "text": "done", "ts": 9}),
        ]);
        let talks = h.talks.borrow();
        let t = &talks["a"];
        let c = session_view_next::mn::changes::turn_changes(t, 0, t.messages.len()).expect("changes");
        let paths: Vec<&str> = c.files.iter().map(|f| f.path.as_str()).collect();
        assert_eq!(paths, ["README.md", "app/main.py"]);
    }

    #[test]
    fn a_saved_secret_resumes_the_pilot() {
        let mut h = host(json!({}));
        let key = session_view_next::mn::secret_card::request_key("a", "k1");
        let req = SecretRequest { session_id: String::new(), connector: "github".into(), field: "token".into(), key: key.clone() };
        h.answer_secret(req, Some("value".into()));
        assert_eq!(h.secret_request_state("a", "k1").map(|s| s.status), Some("saving".into()));
        h.on_card(CardPost::Secret { session: "a".into(), key, save: true }, Ok(json!({"ok": true, "resume": true})));
        assert_eq!(h.secret_request_state("a", "k1").map(|s| s.status), Some("saved".into()));
        assert_eq!(h.secret_request_state("b", "k1"), None, "another chat can have the same part id");
        assert!(h.resume_waits("a"));
        h.on_card(CardPost::Secret { session: "a".into(), key: "k2".into(), save: true }, Err("/api/secrets/submit: HTTP 400: empty value".into()));
        assert_eq!(h.secret_state("k2").and_then(|s| s.error), Some("empty value".into()));
    }
}
