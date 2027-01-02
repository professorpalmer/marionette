//! Turns and results that this client did not start (React `chatEventsReattach.ts`,
//! `swarmPoll.ts`, `maybeRunQueuedResume` and `triggerResume` in `Conversation.tsx`,
//! `quietLocalStreamDecision` in `runnersBusy.ts`, `sessionResumeLatch.ts`).
//!
//! - A turn that runs in the backend with no local stream (after a restart, a nested wake, a
//!   schedule) gets a live watch of its event ring.
//! - Results of background jobs come from `GET /api/session/swarm-results` while jobs run.
//! - `pilot_resume` starts a turn with no prompt, so the pilot goes on with the result.
//! - A local stream that is quiet while the backend is idle ends.

use std::collections::{HashMap, HashSet};

use marionette_client::TurnMode;
use marionette_ui::shell::SESSION_STATE;
use marionette_wire::{Turn, reply_id};
use rune::Tx;
use serde_json::Value;

use crate::host::Host;
use crate::net::Cmd;

/// `usePolling(..., 2500)` of the swarm results.
const RESULTS_POLL: f64 = 2.5;
/// The poll goes on for this time after the last sign of a background job: the backend clears
/// `pending_swarms` before it gives the result.
const RESULTS_GRACE: f64 = 30.0;
/// `LOCAL_STREAM_QUIET_MS`, `LOCAL_STREAM_IDLE_SAMPLES`.
const QUIET: f64 = 8.0;
const IDLE_SAMPLES: u64 = 2;
/// The 60 ms before a queued resume starts.
const RESUME_DELAY: f64 = 0.06;
/// The delay of `armResumeKick`.
const LATCH_DELAY: f64 = 0.3;

/// `STOP_INTERRUPT_FAILED_NOTICE`.
const STOP_FAILED: &str = "Could not stop the current turn.";

/// `PILOT_LOOKING_HINT`.
pub const LOOKING_HINT: &str = "Looking\u{2026}";
/// The calls that start workers and end the turn.
const WORKER_KINDS: &[&str] = &["run_swarm", "run_implement", "run_parallel", "run_flow"];
/// Seconds: two reads of the results and one of the state.
const CARRY: f64 = 6.0;

#[derive(Default)]
pub struct Live {
    /// The stream of each session that may change its transcript. A frame of an older one is
    /// dropped (React `streamGenRef`).
    streams: HashMap<String, u64>,
    next: u64,
    /// Sessions with a watch of a backend turn in flight.
    watching: HashSet<String>,
    /// What a session needs before its `runners` word counts: a reply that was in flight when a
    /// stream ended can still say "running". The state replies of all chats (each one names all
    /// runners), and the replies of the session itself at the end, for the time that it shows.
    fence: HashMap<String, (u64, u64)>,
    /// `resumeQueuedRef`: a resume that waits for the end of the turn.
    resume: HashSet<String>,
    /// Sessions where a Stop added an end chip and has no reply yet.
    pub stop_chip: HashSet<String>,
    /// Resumes that are due, by session: the clock time.
    resume_at: HashMap<String, f64>,
    /// The last results read: the session and the time, and whether one is in flight.
    results: Option<(String, f64)>,
    results_busy: bool,
    /// The clock time until which the results of a session are read.
    results_until: HashMap<String, f64>,
    /// The clock time of the last frame of each open turn, and the state reply count then.
    heard: HashMap<String, (f64, u64)>,
    /// The resume latch read in flight: the session, the path and the reply count before it.
    latch: Option<(String, String, u64)>,
    /// `Looking…` after a resume, until the turn gives its first frame.
    looking: HashSet<String>,
    /// Sessions whose open turn started workers.
    sent_workers: HashSet<String>,
    /// The clock time until which an idle chat counts as waiting for its workers, and whether a
    /// state reply said so. It covers the time from the turn end to the first state reply, and
    /// from the end of the last worker to the turn that reads its result.
    carry: HashMap<String, (f64, bool)>,
}

/// The word of `runners` for `id` in a state reply. The backend also says "running" for a chat
/// whose turn ended and whose workers run. No turn runs then, so it reads as "idle" here: a client
/// that attached to it got the end of the last turn at once, and attached again (2026-12-28).
pub fn runner<'a>(state: &'a Value, id: &str) -> &'a str {
    match state["runners"][id].as_str().unwrap_or("") {
        "running" if owns(state, id) && state["state"] == "awaiting_swarm" => "idle",
        word => word,
    }
}

/// The part of the state reply that belongs to the pilot of the shown session: the backend gives
/// `state`, `pending_swarms`, `goal` and `resume_pending` of its active view.
fn owns(state: &Value, id: &str) -> bool {
    state["active_view_id"].as_str().is_none_or(|v| v.is_empty() || v == id)
}

impl Host {
    /// A new stream generation for `session`: frames of an older stream are dropped.
    pub fn next_stream(&mut self, session: &str) -> u64 {
        self.live.next += 1;
        self.live.streams.insert(session.to_owned(), self.live.next);
        self.live.next
    }

    pub fn stream_current(&self, session: &str, generation: u64) -> bool {
        self.live.streams.get(session) == Some(&generation)
    }

    /// The count of the state replies of `session`, on the screen or not.
    fn state_replies(&self, session: &str) -> u64 {
        self.shell.get_seq(&SESSION_STATE.replace("{session}", session))
    }

    /// The count of the state replies of all chats. The reads of the resume latch have one more
    /// parameter.
    fn all_state_replies(&self) -> u64 {
        let prefix = SESSION_STATE.trim_end_matches("{session}");
        self.shell.get_seq.iter().filter(|(p, _)| p.strip_prefix(prefix).is_some_and(|id| !id.contains('&'))).map(|(_, n)| n).sum()
    }

    /// A frame of the current stream of `session` came.
    pub fn stream_heard(&mut self, session: &str) {
        let seq = self.state_replies(session);
        self.live.heard.insert(session.to_owned(), (self.clock, seq));
        self.live.looking.remove(session);
    }

    /// A frame of the open turn: a turn that started workers goes on when they are done.
    pub fn carry_frame(&mut self, session: &str, frame: &Value) {
        if frame["kind"] == "action_start" && WORKER_KINDS.contains(&frame["data"]["kind"].as_str().unwrap_or("")) {
            self.live.sent_workers.insert(session.to_owned());
        } else if frame["kind"] == "swarm_result" {
            // The turn waited for them itself.
            self.live.sent_workers.remove(session);
        }
    }

    /// The turn of `session` ended.
    pub fn carry_turn_end(&mut self, session: &str) {
        if self.live.sent_workers.remove(session) && !self.user_stopped(session) {
            self.live.carry.insert(session.to_owned(), (self.clock + CARRY, false));
        }
    }

    /// The chat is idle, and it goes on by itself: its workers run, or the turn that reads their
    /// results starts soon. The timeline shows one open turn for all of it.
    pub fn carries_on(&self, session: &str) -> bool {
        !self.busy(session)
            && !self.user_stopped(session)
            && self.shell.active.as_deref() == Some(session)
            && (self.awaiting(session) || self.live.resume_at.contains_key(session) || self.live.carry.get(session).is_some_and(|(until, _)| self.clock < *until))
    }

    /// The stream of `session` ended: the state replies that are in flight do not count.
    pub fn stream_fence(&mut self, session: &str) {
        self.live.watching.remove(session);
        self.live.heard.remove(session);
        self.live.looking.remove(session);
        let need = (self.all_state_replies() + 2, self.state_replies(session));
        self.live.fence.insert(session.to_owned(), need);
        // Read the state now, so the fence opens soon.
        self.state_at = None;
    }

    /// `stop()` before a resubmit: the backend stops the open turn, and this client ends it now
    /// (`stopLocal`), so the next turn can start at once.
    pub fn stop_local(&mut self) {
        let Some(id) = self.shell.active.clone().filter(|id| self.busy(id)) else { return };
        self.input_stopped(&id);
        let _ = self.cmds.send(Cmd::Stop(id.clone()));
        self.end_local(&id);
    }

    /// `stopLocal`: the open turn of `id` ends on the screen, and its stream does not count.
    pub(crate) fn end_local(&mut self, id: &str) {
        self.next_stream(id);
        if self.turns.get(id).is_some_and(|t| !t.ended()) {
            self.live.stop_chip.insert(id.to_owned());
        }
        self.end_turn_now(id, true);
        self.stream_fence(id);
    }

    /// The backend did not stop the turn of `id`: its end chip goes, and the state poll attaches
    /// to it.
    pub(crate) fn stop_failed(&mut self, id: &str) {
        // A Stop in an idle chat added no chip: the last one is of an earlier turn.
        let own = self.live.stop_chip.contains(id);
        self.input_released(id);
        if own && let Some(list) = self.terminals.get_mut(id) {
            list.pop_if(|(at, row)| at.is_none() && row["cause"] == "cancelled");
        }
        self.rebuild_next(id);
        let _ = self.cmds.send(Cmd::Reload(id.to_owned()));
        self.state_at = None;
    }

    /// `stop()`: the button, Escape and the menu. The turn ends on the screen now (`stopLocal`),
    /// so the next Enter starts a new turn. The reply of the backend comes later
    /// (`stop_replied`).
    pub fn stop_turn(&mut self) {
        let Some(id) = self.shell.active.clone() else { return };
        // `setCompactingStatus(null)`: the composer does not wait for a compaction any more.
        if self.shell.local("composer.compact").is_some_and(|v| v["session"] == id.as_str()) {
            self.shell.local.remove("composer.compact");
        }
        if !self.busy(&id) {
            self.input_stopped(&id);
            let _ = self.cmds.send(Cmd::Stop(id));
            return;
        }
        self.stop_local();
        // An input that the backend did not take yet comes back, as React keeps it in the field.
        self.send_ended(&id);
    }

    /// Does a reply of `session` show `text` already?
    fn shows_text(&self, session: &str, text: &str) -> bool {
        use opencode_kit::model::{Message, Part};
        self.talks.borrow().get(session).is_some_and(|t| {
            t.messages.iter().any(|m| matches!(m, Message::Assistant(a) if a.parts.iter().any(|p| matches!(p, Part::Text { text: t } if t.with_str(|s| s.trim() == text)))))
        })
    }

    /// The reply of a Stop (`runStopFlow`).
    pub fn stop_replied(&mut self, id: &str, res: Result<Value, String>) {
        // A prompt after the Stop: its turn is on the screen now.
        if !self.user_stopped(id) {
            return;
        }
        match res {
            Ok(v) if v["ok"] == true => {
                self.live.stop_chip.remove(id);
                let _ = self.cmds.send(Cmd::Reload(id.to_owned()));
                if self.shell.active.as_deref() != Some(id) {
                    return;
                }
                // The messages that waited are in the queue box now.
                self.refresh_queue();
                for n in v["notices"].as_array().into_iter().flatten() {
                    // `noticeIsStopHonesty`: a command that did not end, a steer that was dropped.
                    if matches!(n["reason"].as_str(), Some("owned_command_orphan" | "steer_dropped"))
                        && let Some(text) = n["message"].as_str().map(str::trim)
                        && !self.shows_text(id, text)
                    {
                        self.say(text);
                    }
                }
            }
            _ => {
                self.notice = Some(STOP_FAILED.into());
                self.stop_failed(id);
            }
        }
    }

    /// `pilot_resume`: a background job gave its result, and the pilot must go on. It starts now
    /// in an idle chat, else when the stream of the open turn closes. A Stop drops it.
    pub fn pilot_resume(&mut self, session: &str) {
        if self.user_stopped(session) {
            self.live.resume.remove(session);
        } else if self.turns.contains_key(session) || self.draining(session) {
            self.live.resume.insert(session.to_owned());
        } else {
            self.live.resume_at.entry(session.to_owned()).or_insert(self.clock);
        }
    }

    /// The turn of `session` ended: true when a resume follows it (then no queued prompt runs). The
    /// resume of a chat in the background starts when the chat shows.
    pub fn resume_follows(&mut self, session: &str) -> bool {
        if !self.live.resume.remove(session) || self.user_stopped(session) {
            return false;
        }
        self.live.resume_at.insert(session.to_owned(), self.clock + RESUME_DELAY);
        self.shell.active.as_deref() == Some(session)
    }

    #[cfg(test)]
    pub fn resume_waits(&self, session: &str) -> bool {
        self.live.resume_at.contains_key(session) || self.live.resume.contains(session)
    }

    /// `userStoppedRef`: a Stop ends each resume that waits.
    pub fn resume_dropped(&mut self, session: &str) {
        self.live.resume.remove(session);
        self.live.resume_at.remove(session);
        self.live.looking.remove(session);
        self.live.carry.remove(session);
        self.live.sent_workers.remove(session);
    }

    /// `executeSend("", false, false, true)`: a turn with no prompt row.
    fn start_resume(&mut self, id: &str) {
        self.plan_resume(id);
        self.begin_bare_turn(id);
        if let Some(turn) = self.turns.get(id) {
            self.notify.turn_began(turn.reply());
        }
        self.live.looking.insert(id.to_owned());
        let generation = self.next_stream(id);
        self.live.heard.insert(id.to_owned(), (self.clock, self.state_replies(id)));
        let _ = self.cmds.send(Cmd::Send { session: id.to_owned(), generation, mode: TurnMode::Resume, text: String::new(), literal: None, images: Vec::new(), documents: Vec::new(), retry_key: String::new() });
    }

    /// Opens a live turn whose reply follows the loaded rows, with no prompt row. The next read
    /// replaces the live rows.
    fn begin_bare_turn(&mut self, id: &str) {
        let at = self.rows.get(id).copied().unwrap_or(0);
        self.rows.insert(id.to_owned(), at + 1);
        self.rebuild_next(id);
        let turn = Turn::new(id, reply_id(id, at)).with_model(self.driver(id)).with_cards(self.shown_cards(id)).with_open_cards(self.open_cards(id));
        self.turns.insert(id.to_owned(), turn);
        #[cfg(feature = "timeline")]
        self.turn_began(id);
    }

    /// The cards of the newest reply that still run (card id, message id).
    fn open_cards(&self, id: &str) -> Vec<(String, String)> {
        use opencode_kit::model::{Message, Part, ToolStatus};
        let talks = self.talks.borrow();
        let reply = talks.get(id).and_then(|t| t.messages.iter().rev().find_map(|m| if let Message::Assistant(a) = m { Some(a) } else { None }));
        let Some(a) = reply else { return Vec::new() };
        a.parts
            .iter()
            .filter_map(|p| if let Part::Tool(t) = p { Some(t) } else { None })
            .filter(|t| matches!(t.status, ToolStatus::Pending | ToolStatus::Running))
            .map(|t| (t.id.to_string(), a.id.to_string()))
            .collect()
    }

    /// The rows of a turn that the backend runs came (`Cmd::Watch`): show them and open the turn.
    pub fn attached(&mut self, id: &str, rows: &[Value]) {
        #[cfg(feature = "timeline")]
        if !self.plan_active(id) {
            self.plan_is_old(id);
        }
        // A watch that starts again replaces its own turn.
        self.drop_turn(id);
        self.load(id, rows);
        #[cfg(feature = "timeline")]
        {
            let prompt = rows.iter().rposition(|r| r["type"] == "message" && r["role"] == "user" && r["steer"] != true).unwrap_or(0);
            if rows[prompt..].iter().any(|r| r["type"] == "card" && r["kind"] == "todo") {
                self.plan_is_new(id);
            }
        }
        self.begin_bare_turn(id);
        self.stream_heard(id);
    }

    /// A watch ended with no terminal frame: the turn row closes with no chip, and the state poll
    /// decides whether the backend still runs it.
    pub fn detached(&mut self, id: &str) {
        self.drop_turn(id);
        self.stream_fence(id);
        self.rebuild_next(id);
        let _ = self.cmds.send(Cmd::Reload(id.to_owned()));
    }

    /// The hint on the live line of `session` that no frame gives (`setWaitHint`): "Looking…"
    /// while a resume waits for its first frame.
    pub fn live_hint(&self, session: &str) -> Option<&'static str> {
        self.live.looking.contains(session).then_some(LOOKING_HINT)
    }

    /// `sessionStateShowsAwaitingSwarm`: the chat is idle and its background jobs run.
    pub fn awaiting(&self, session: &str) -> bool {
        if self.busy(session) || self.user_stopped(session) || self.shell.active.as_deref() != Some(session) {
            return false;
        }
        self.shell.get(SESSION_STATE).is_some_and(|v| owns(v, session) && (v["state"] == "awaiting_swarm" || v["pending_swarms"] == true))
    }

    /// Does the backend run a turn of `id`, as far as the last state reply says?
    pub fn runs_elsewhere(&self, id: &str) -> bool {
        self.shell.get(SESSION_STATE).is_some_and(|v| matches!(runner(v, id), "running" | "attaching")) && self.fence_open(id) && !self.user_stopped(id)
    }

    fn fence_open(&self, id: &str) -> bool {
        self.live.fence.get(id).is_none_or(|(all, own)| {
            // The shown chat reads its own reply, which can be from before the end.
            let fresh = self.shell.active.as_deref() != Some(id) || self.state_replies(id) > *own;
            fresh && self.all_state_replies() >= *all
        })
    }

    /// Each poll of the window. True when it changed the state.
    pub fn poll_live(&mut self, now: f64, tx: &mut Tx) -> bool {
        let Some(id) = self.shell.active.clone().filter(|_| self.sync_backend().is_none()) else { return false };
        let mut changed = false;
        // The resumes that are due.
        if self.live.resume_at.get(&id).is_some_and(|at| *at <= now) && !self.inputs_wait(&id) {
            self.live.resume_at.remove(&id);
            if self.busy(&id) || self.draining(&id) {
                self.live.resume.insert(id.clone());
            } else if !self.user_stopped(&id) {
                self.start_resume(&id);
                changed = true;
            }
        }
        if let Some(at) = self.live.resume_at.get(&id) {
            tx.wake_at(at.max(now + 0.02));
        }
        let Some(state) = self.shell.get(SESSION_STATE).cloned() else { return changed };
        // A turn that runs in the backend with no local stream. An ended turn stays in `turns` until
        // its stream closes: in a long chat the backend saves first, and says "running" until then.
        if runner(&state, &id) == "running" && self.fence_open(&id) && !self.turns.contains_key(&id) && !self.user_stopped(&id) && !self.draining(&id) && !self.live.resume_at.contains_key(&id) && self.live.watching.insert(id.clone()) {
            let generation = self.next_stream(&id);
            let _ = self.cmds.send(Cmd::Watch { session: id.clone(), generation });
        }
        if self.awaiting(&id) {
            self.live.carry.insert(id.clone(), (now + CARRY, true));
        }
        if let Some((until, seen)) = self.live.carry.get(&id).copied() {
            if now < until && (seen || !self.fence_open(&id)) {
                tx.wake_at(until);
            } else {
                self.live.carry.remove(&id);
                changed = true;
            }
        }
        changed |= self.end_quiet_stream(&id, &state, now, tx);
        self.poll_results(&id, &state, now, tx);
        self.resume_latch(&id, &state, now);
        changed
    }

    /// `quietLocalStreamDecision`: an open turn with no frame for 8 s, while two state replies
    /// after that say that the runner is idle, ends as a stream that closed.
    fn end_quiet_stream(&mut self, id: &str, state: &Value, now: f64, tx: &mut Tx) -> bool {
        if !self.busy(id) || self.user_stopped(id) {
            return false;
        }
        let seq = self.state_replies(id);
        let heard = self.live.heard.entry(id.to_owned()).or_insert((now, seq));
        if now - heard.0 < QUIET || runner(state, id) != "idle" {
            // The samples count only after the quiet time and only while the runner is idle.
            if now - heard.0 >= QUIET {
                heard.1 = seq;
            } else {
                heard.1 = heard.1.max(seq);
                tx.wake_at(heard.0 + QUIET);
            }
            return false;
        }
        if seq < heard.1 + IDLE_SAMPLES {
            return false;
        }
        self.next_stream(id);
        self.stream_end(id, None);
        self.fetch_wants();
        true
    }

    /// `GET /api/session/swarm-results` each 2.5 s while background work of the chat runs.
    fn poll_results(&mut self, id: &str, state: &Value, now: f64, tx: &mut Tx) {
        let works = owns(state, id) && (state["pending_swarms"] == true || state["state"] == "awaiting_swarm") || self.commands_run();
        if works {
            self.live.results_until.insert(id.to_owned(), now + RESULTS_GRACE);
        }
        // A chat that opens reads once: a result can wait from before.
        let first = self.live.results.as_ref().is_none_or(|(s, _)| s != id);
        let until = self.live.results_until.get(id).copied().unwrap_or(0.0);
        if !first && now > until {
            return;
        }
        // The open turn of a chat takes its results itself (the pilot `wait`), and the backend
        // gives none while it is busy.
        let due = first || self.live.results.as_ref().is_some_and(|(_, at)| now - at >= RESULTS_POLL);
        if due && !self.live.results_busy && owns(state, id) {
            self.live.results = Some((id.to_owned(), now));
            self.live.results_busy = true;
            let _ = self.cmds.send(Cmd::Results(id.to_owned()));
        }
        if now <= until {
            tx.wake_at(now + RESULTS_POLL);
        }
    }

    #[cfg(feature = "processes")]
    fn commands_run(&self) -> bool {
        mn_processes::rows(&self.shell).iter().any(|r| r.running)
    }
    #[cfg(not(feature = "processes"))]
    fn commands_run(&self) -> bool {
        false
    }

    /// The reply of `Cmd::Results`. The backend stores the rows of the results before it answers,
    /// so an idle chat reads its transcript again, and an open turn takes them as frames.
    pub fn on_results(&mut self, id: &str, res: Result<Value, String>) {
        self.live.results_busy = false;
        let Ok(v) = res else { return };
        let events = v["results"].as_array().cloned().unwrap_or_default();
        if events.is_empty() || self.shell.active.as_deref() != Some(id) {
            return;
        }
        let busy = self.busy(id);
        let (mut rows, mut resume) = (false, false);
        for ev in &events {
            match ev["kind"].as_str().unwrap_or("") {
                "pilot_resume" => resume = true,
                "distilled" | "wiki_prepared" | "memory_propose" | "refine_propose" => {
                    crate::dock::on_frame(&mut self.shell, ev);
                }
                _ if busy => {
                    self.frame(id, ev);
                }
                "pending_review" => {
                    rows = true;
                    self.review_landed();
                }
                _ => rows = true,
            }
        }
        if rows {
            self.rebuild_next(id);
            let _ = self.cmds.send(Cmd::Reload(id.to_owned()));
        }
        if resume {
            self.pilot_resume(id);
            // The rows of the result load first.
            if let Some(at) = self.live.resume_at.get_mut(id) {
                *at = self.clock + RESUME_DELAY;
            }
            if rows {
                self.wait_for_load(id);
            }
        }
        self.fetch_wants();
    }

    /// `focusReviewTabAndRefresh`: the Review card opens and reads its list.
    pub fn review_landed(&mut self) {
        use marionette_ui::{Action, BoardOp, ShellHost};
        self.act(Action::Board(BoardOp::Open("review".into())));
        self.act(Action::Refresh("/api/reviews".into()));
    }

    /// `scheduleResumeIfPending` and `armResumeKick`: after a self-edit restart the backend holds
    /// a latch for its session. The client takes it one time and starts the resume.
    fn resume_latch(&mut self, id: &str, state: &Value, now: f64) {
        if let Some((session, path, before)) = &self.live.latch {
            if self.shell.get_seq(path) <= *before {
                return;
            }
            let (session, taken) = (session.clone(), self.shell.get(path).is_some_and(|v| v["resume_pending"] == true));
            let path = path.clone();
            self.live.latch = None;
            if !taken {
                return;
            }
            if session == id && !self.busy(id) && !self.user_stopped(id) {
                self.live.resume_at.insert(session, now);
            } else {
                // The user left the chat: put the latch back.
                let _ = self.cmds.send(Cmd::Get(path.replace("consume_resume=1", "rearm_resume=1")));
            }
            return;
        }
        if state["resume_pending"] == true && owns(state, id) && !self.busy(id) && !self.user_stopped(id) && !self.live.resume_at.contains_key(id) {
            let path = format!("/api/session/state?session_id={}&consume_resume=1", marionette_client::encode(id));
            self.live.latch = Some((id.to_owned(), path.clone(), self.shell.get_seq(&path)));
            let cmds = self.cmds.clone();
            std::thread::spawn(move || {
                std::thread::sleep(std::time::Duration::from_secs_f64(LATCH_DELAY));
                let _ = cmds.send(Cmd::Get(path));
            });
        }
    }
}

/// The frames of `events` that show the text in flight: the last run of text or thought deltas.
/// The stored rows hold each finished block, but not the block that the model writes now.
pub fn open_block(events: &[Value]) -> Vec<Value> {
    let delta = |e: &Value| matches!(e["kind"].as_str(), Some("message_delta" | "thinking"));
    let Some(kind) = events.last().filter(|e| delta(e)).map(|e| e["kind"].clone()) else { return Vec::new() };
    let start = events.iter().rposition(|e| e["kind"] != kind).map_or(0, |i| i + 1);
    events[start..].to_vec()
}

/// True for a frame that ends the turn (`isTerminalStreamKind`). `terminal: false` is the end of
/// one Autopilot round, or an error that the turn survives.
pub fn terminal(frame: &Value) -> bool {
    let kind = frame["kind"].as_str().unwrap_or("");
    frame["data"]["terminal"] != false && matches!(kind, "assistant_done" | "done" | "error" | "turn_error" | "auto_halt" | "interrupted")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn host(id: &str) -> Host {
        let mut h = Host::new();
        h.shell.active = Some(id.into());
        h.parked = None;
        h
    }

    fn state(h: &mut Host, v: Value) {
        let path = h.shell.expand(SESSION_STATE);
        h.shell.store_get(path, Ok(v));
    }

    #[test]
    fn a_state_reply_from_before_the_end_does_not_reattach() {
        let mut h = host("a");
        state(&mut h, json!({"runners": {"a": "running"}}));
        assert!(h.runs_elsewhere("a"));
        h.stream_fence("a");
        assert!(!h.runs_elsewhere("a"));
        // The reply that was in flight at the end.
        state(&mut h, json!({"runners": {"a": "running"}}));
        assert!(!h.runs_elsewhere("a"));
        state(&mut h, json!({"runners": {"a": "running"}}));
        assert!(h.runs_elsewhere("a"));
        h.input_stopped("a");
        assert!(!h.runs_elsewhere("a"));
    }

    #[test]
    fn a_turn_that_ended_is_not_watched_while_its_stream_is_open() {
        let mut h = host("a");
        h.attached("a", &[]);
        h.live.watching.clear();
        state(&mut h, json!({"runners": {"a": "running"}}));
        h.frame("a", &json!({"kind": "assistant_done", "data": {"stop_cause": "natural"}}));
        assert!(!h.busy("a") && h.runs_elsewhere("a"));
        h.poll_live(1.0, &mut Tx::default());
        assert!(h.live.watching.is_empty());
        // The stream closed, and two later replies still say that a turn runs: another client has it.
        h.end_turn_now("a", false);
        h.stream_fence("a");
        state(&mut h, json!({"runners": {"a": "running"}}));
        state(&mut h, json!({"runners": {"a": "running"}}));
        h.poll_live(2.0, &mut Tx::default());
        assert!(h.live.watching.contains("a"));
    }

    #[test]
    fn a_resume_waits_for_the_turn_and_a_stop_drops_it() {
        let mut h = host("a");
        h.attached("a", &[]);
        assert!(h.busy("a"));
        h.pilot_resume("a");
        assert!(h.resume_follows("a"));
        assert!(!h.resume_follows("a"));
        h.pilot_resume("a");
        h.input_stopped("a");
        assert!(!h.resume_follows("a"));
        h.pilot_resume("a");
        assert!(h.live.resume_at.is_empty() || !h.live.resume.contains("a"));
        h.set_plan("a", "old plan".into());
        h.start_resume("a");
        assert_eq!(h.plan_text("a"), Some("old plan"), "only a message of the user takes the button away");
    }

    /// The result of a worker comes after the end of the turn and before its stream closes: the
    /// resume goes before the queue drain.
    #[test]
    fn a_resume_never_starts_under_a_drain() {
        let mut h = host("a");
        h.start_turn("a", "hi");
        h.frame("a", &json!({"kind": "assistant_done", "data": {"stop_cause": "natural"}}));
        h.pilot_resume("a");
        h.stream_end("a", None);
        assert!(h.live.resume_at.contains_key("a") && !h.draining("a"));
        // A result during a drain that finds nothing.
        h.resume_dropped("a");
        h.maybe_drain("a", false);
        h.pilot_resume("a");
        assert!(h.draining("a") && h.live.resume_at.is_empty());
        h.on_drained("a", None);
        assert!(h.live.resume_at.contains_key("a"));
    }

    /// The state replies of the shown chat do not hold the fence of another chat shut.
    #[test]
    fn a_background_chat_has_its_own_state_count() {
        let mut h = host("a");
        for _ in 0..9 {
            state(&mut h, json!({"runners": {"a": "idle"}}));
        }
        h.stream_fence("b");
        h.stream_heard("b");
        h.shell.active = Some("b".into());
        for _ in 0..2 {
            state(&mut h, json!({"runners": {"b": "running"}}));
        }
        assert!(h.runs_elsewhere("b"));
        assert_eq!(h.live.heard["b"].1, 0);
    }

    #[test]
    fn the_open_block_is_the_last_run_of_one_kind() {
        let e = |k: &str, t: &str| json!({"kind": k, "data": {"text": t}});
        assert!(open_block(&[]).is_empty());
        assert!(open_block(&[e("message_delta", "a"), e("action_start", "")]).is_empty());
        let run = open_block(&[e("message_delta", "old"), e("action_result", ""), e("thinking", "t"), e("message_delta", "a"), e("message_delta", "b")]);
        assert_eq!(run.len(), 2);
        assert_eq!(run[0]["data"]["text"], "a");
    }

    #[test]
    fn results_of_an_idle_chat_read_the_transcript_and_resume() {
        let mut h = host("a");
        let (cmds, rx) = std::sync::mpsc::channel();
        h.cmds = cmds;
        h.on_results("a", Ok(json!({"results": [{"kind": "swarm_result", "data": {"job_id": "job_1"}}, {"kind": "pilot_resume", "data": {}}]})));
        assert!(rx.try_iter().any(|c| matches!(c, Cmd::Reload(s) if s == "a")));
        assert!(h.live.resume_at.contains_key("a"));
        // A result for a chat that is not on screen does nothing.
        h.on_results("b", Ok(json!({"results": [{"kind": "pilot_resume"}]})));
        assert!(!h.live.resume_at.contains_key("b"));
    }

    /// The live turn starts a fold with a thought. The stored turn has another first step.
    #[test]
    fn an_open_fold_stays_open_when_the_chat_loads_again() {
        use session_view_next::TimelineHost;
        let mut h = host("a");
        let card = |id: &str, k: &str| json!({"type": "card", "id": id, "call_id": id, "kind": k, "goal": id, "result": {"id": id, "kind": k, "ok": true, "output": "x"}, "ts": 5000});
        let mut rows = vec![json!({"type": "message", "role": "user", "text": "go", "ts": 1000}), json!({"type": "message", "role": "assistant", "text": "M1", "ts": 2500})];
        h.load("a", &rows);
        h.start_resume("a");
        h.frame("a", &json!({"kind": "thinking", "data": {"text": "T2"}}));
        for (id, kind) in [("c1", "run_command"), ("c2", "run_parallel")] {
            h.frame("a", &json!({"kind": "tool_prep", "data": {"name": kind}}));
            h.frame("a", &json!({"kind": "action_start", "data": {"id": id, "kind": kind, "goal": "ls"}}));
            h.frame("a", &json!({"kind": "action_result", "data": {"id": id, "kind": kind, "ok": true, "output": "x"}}));
        }
        let live = h.talks.borrow()["a"].messages.iter().rev().find_map(|m| Some(format!("c-{}-0", m.id())));
        h.expanded_mut().insert(live.clone().unwrap());
        h.end_turn_now("a", false);
        rows.extend([card("c1", "run_command"), card("c2", "run_parallel")]);
        h.load("a", &rows);
        assert!(h.expanded().contains("c-c1"), "{live:?}");
    }

    #[test]
    fn an_idle_chat_with_workers_stays_open_until_the_next_turn() {
        let mut h = host("a");
        // The words of the real backend: a chat with workers is "running" with no open turn.
        let state_of = |h: &mut Host, id: &str, runs: bool| {
            let (word, runner) = if runs { ("awaiting_swarm", "running") } else { ("idle", "idle") };
            state(h, json!({"active_view_id": id, "pending_swarms": runs, "state": word, "runners": {"a": runner}}));
        };
        h.attached("a", &[]);
        h.frame("a", &json!({"kind": "action_start", "data": {"id": "c", "kind": "run_implement", "goal": "x"}}));
        h.frame("a", &json!({"kind": "assistant_done", "data": {"stop_cause": "natural"}}));
        h.end_turn_now("a", false);
        h.stream_fence("a");
        // The turn ended, and no state reply came yet.
        assert!(h.carries_on("a") && !h.busy("a"));
        state_of(&mut h, "a", true);
        state_of(&mut h, "a", true);
        h.poll_live(1.0, &mut Tx::default());
        assert!(h.live.watching.is_empty() && !h.runs_elsewhere("a") && h.carries_on("a"));
        // The worker is done, and its result is not read yet.
        state_of(&mut h, "a", false);
        h.clock = 3.0;
        h.poll_live(3.0, &mut Tx::default());
        assert!(h.carries_on("a"));
        h.clock = 8.0;
        h.poll_live(8.0, &mut Tx::default());
        assert!(!h.carries_on("a"));
        // The backend looks at another chat, and a Stop ends the wait.
        state_of(&mut h, "b", true);
        assert!(!h.carries_on("a"));
        state_of(&mut h, "a", true);
        assert!(h.carries_on("a"));
        h.input_stopped("a");
        assert!(!h.carries_on("a"));
    }

    /// The pilot waited for its workers in the turn: the end is the end.
    #[test]
    fn a_turn_that_read_its_workers_ends_at_once() {
        let mut h = host("a");
        h.attached("a", &[]);
        h.frame("a", &json!({"kind": "action_start", "data": {"id": "c", "kind": "run_swarm", "goal": "x"}}));
        h.frame("a", &json!({"kind": "swarm_result", "data": {"job_id": "job_1"}}));
        h.frame("a", &json!({"kind": "assistant_done", "data": {"stop_cause": "natural"}}));
        assert!(!h.carries_on("a"));
    }

    /// `stopLocal`: Stop ends the turn on the screen, so the next Enter is a new prompt. A failed
    /// interrupt takes the mark away, and the state poll attaches to the turn again.
    #[test]
    fn a_stop_ends_the_turn_on_the_screen() {
        let mut h = host("a");
        h.start_turn("a", "hi");
        h.frame("a", &json!({"kind": "message_delta", "data": {"text": "half"}}));
        h.shell.local.insert("composer.compact".into(), json!({"session": "a"}));
        h.stop_turn();
        assert!(!h.busy("a") && h.user_stopped("a") && h.shell.local("composer.compact").is_none());
        let notice = json!({"ok": true, "notices": [{"reason": "steer_dropped", "message": "One steer was dropped."}, {"reason": "other", "message": "no"}]});
        h.stop_replied("a", Ok(notice.clone()));
        h.stop_replied("a", Ok(notice));
        assert!(h.shows_text("a", "One steer was dropped.") && !h.shows_text("a", "no"));
        assert_eq!(h.talks.borrow()["a"].messages.iter().filter(|m| m.id().contains(crate::host::LOCAL_ROW)).count(), 1);
        h.stop_replied("a", Err("no".into()));
        assert!(!h.user_stopped("a") && h.notice.as_deref() == Some(STOP_FAILED));
    }

    /// A steer that reached the backend after a Stop answers `ok` with `dropped`: the text stays.
    #[test]
    fn a_dropped_steer_keeps_its_text() {
        for (status, left) in [("dropped", "wait"), ("accepted", "")] {
            let mut h = host("a");
            h.start_turn("a", "hi");
            h.edit = rune::TextEdit::new("wait");
            h.steer_input(false);
            h.on_input(1, Ok(json!({"ok": true, "status": status})));
            assert_eq!(h.edit.text, left);
        }
    }

    /// A waiting steer shows in the chat until the stream shows it, also when an older queue read
    /// still names it. "Send now" does not start another prompt.
    #[test]
    #[cfg(feature = "timeline")]
    fn a_waiting_steer_shows_until_the_turn_read_it() {
        let mut h = host("a");
        h.start_turn("a", "hi");
        let path = h.shell.expand(marionette_ui::shell::QUEUE);
        let read = json!({"ok": true, "items": [], "steers": [{"id": "s1", "text": "wrong room"}],
            "receipts": [{"id": "s1", "original_text": "wrong room", "attachments": [{"kind": "document", "ref": "input:a:d", "name": "map.md"}]}]});
        h.shell.get.insert(path, read);
        let w = h.unread_steers("a");
        assert_eq!((w.len(), w[0].text.as_str(), w[0].files.is_some(), w[0].sending), (1, "wrong room", true, false));
        assert!(h.unread_steers("b").is_empty());
        h.queue_send_now("s1");
        assert!(h.unread_steers("a")[0].sending);
        h.on_input(1, Ok(json!({"ok": true, "steer": true, "interrupted": false})));
        assert!(h.busy("a") && !h.draining("a"));
        h.frame("a", &json!({"kind": "steer", "data": {"text": "wrong room", "input_id": "s1"}}));
        assert!(h.unread_steers("a").is_empty());
    }

    /// The X of a waiting steer: the bubble goes at once, and the text comes after the draft.
    #[test]
    #[cfg(feature = "timeline")]
    fn a_waiting_steer_goes_back_into_the_message_box() {
        let late = Some("The agent already read this message. The copy remains in your draft.");
        let failed = Some("Message was not taken back. The copy remains in your draft.");
        for (reply, rows, error) in [(Ok(json!({"ok": true})), 0, None), (Ok(json!({"ok": false})), 0, late), (Err("connection refused".into()), 1, failed)] {
            let mut h = host("a");
            h.start_turn("a", "hi");
            let path = h.shell.expand(marionette_ui::shell::QUEUE);
            let receipt = json!({"id": "s1", "original_text": "wrong room", "attachments": [{"kind": "document", "ref": "input:a:d", "name": "map.md"}]});
            h.shell.get.insert(path, json!({"ok": true, "items": [], "steers": [{"id": "s1", "text": "wrong room"}], "receipts": [receipt]}));
            h.edit = rune::TextEdit::new("wait");
            h.take_back_steer("s1", &mut rune::Tx::default());
            assert!(h.unread_steers("a").is_empty());
            assert_eq!((h.edit.text.as_str(), h.pasted.len()), ("wait\n\nwrong room", 1));
            h.on_input(1, reply);
            assert_eq!((h.unread_steers("a").len(), h.queue_error().as_deref()), (rows, error));
        }
    }

    /// The turn took the message before the press: no error line.
    #[test]
    fn a_message_that_is_gone_gives_no_error() {
        let mut h = host("a");
        h.queue_remove("q1", None);
        h.on_input(1, Ok(json!({"ok": false, "id": "q1"})));
        assert_eq!(h.queue_error(), None);
        h.queue_remove("q1", None);
        h.on_input(2, Err("/api/session/queue: connection refused".into()));
        assert_eq!(h.queue_error().as_deref(), Some("Queued prompt was not removed."));
    }

    /// The Processes card shows the output of the transcript for a command with no live record.
    #[test]
    fn a_command_card_gives_its_output() {
        let mut h = host("a");
        h.start_turn("a", "hi");
        h.frame("a", &json!({"kind": "action_start", "data": {"id": "c1", "kind": "run_command", "goal": "make"}}));
        h.frame("a", &json!({"kind": "action_result", "data": {"id": "c1", "kind": "run_command", "artifacts": [{"text": "built 3 files"}]}}));
        assert!(h.command_output("c1").contains("built 3 files"), "{:?}", h.command_output("c1"));
        assert_eq!(h.command_output("c2"), "");
    }

    /// Two steers with other words both go out. A second press on the same words does not.
    #[test]
    fn a_second_steer_goes_out_during_the_first() {
        let mut h = host("a");
        h.start_turn("a", "hi");
        for (text, sent) in [("one", 1), ("one", 1), ("two", 2)] {
            h.edit = rune::TextEdit::new(text);
            h.steer_input(false);
            assert_eq!(h.inputs_in_flight(), sent);
        }
    }

    /// Files with no text are a new steer also while the first one waits.
    #[test]
    fn a_second_steer_with_other_files_goes_out() {
        let mut h = host("a");
        h.start_turn("a", "hi");
        for (path, sent) in [("/tmp/one.txt", 1), ("/tmp/two.txt", 2)] {
            h.pasted.push(mn_composer::attach::Pasted::new(path.into(), path.into(), "text/plain".into(), std::sync::Arc::from([])));
            h.steer_input(false);
            assert_eq!((h.inputs_in_flight(), h.pasted.len()), (sent, 0));
        }
    }

    /// A Stop in an idle chat adds no end chip, so its failure takes none.
    #[test]
    fn a_failed_stop_takes_only_its_own_end_chip() {
        let mut h = host("a");
        h.start_turn("a", "hi");
        h.end_turn_now("a", false);
        h.stop_turn();
        h.stop_replied("a", Err("no".into()));
        assert_eq!(h.terminals["a"].len(), 1);
        h.start_turn("a", "again");
        h.stop_turn();
        assert_eq!(h.terminals["a"].len(), 2);
        h.stop_replied("a", Err("no".into()));
        assert_eq!(h.terminals["a"].len(), 1);
        // A second Stop, before the read that follows the first one.
        h.start_turn("a", "more");
        h.stop_turn();
        h.stop_turn();
        h.stop_replied("a", Ok(json!({"ok": true})));
        h.stop_replied("a", Err("no".into()));
        assert_eq!(h.terminals["a"].len(), 2);
    }

    /// A command that ran when the app opened the chat ends in its own card.
    #[test]
    fn a_running_card_of_an_opened_chat_ends() {
        let mut h = host("a");
        h.attached("a", &[json!({"type": "message", "role": "user", "text": "q", "ts": 1_000}), json!({"type": "card", "kind": "run_command", "goal": "make", "id": "c1", "ts": 2_000})]);
        assert_eq!(h.open_cards("a").len(), 1);
        h.frame("a", &json!({"kind": "action_result", "data": {"id": "c1", "kind": "run_command", "ok": true, "artifacts": [{"text": "built"}]}}));
        assert_eq!(h.command_output("c1"), "built");
        assert!(h.open_cards("a").is_empty());
    }

    /// The end of a turn and a compaction read the context again: the chip kept the numbers and
    /// the color of the last read of the turn.
    #[test]
    #[cfg(feature = "composer")]
    fn the_context_chip_reads_again_after_a_turn_and_a_compaction() {
        let mut h = host("a");
        h.frame("a", &json!({"kind": "compaction", "data": {"before_tokens": 9, "after_tokens": 3}}));
        assert_eq!(h.context_left, crate::host::CONTEXT_AFTER);
        h.context_left = 0;
        h.end_turn_now("a", false);
        assert_eq!(h.context_left, crate::host::CONTEXT_AFTER);
        h.context_left = 0;
        h.context_changed("b");
        assert_eq!(h.context_left, 0, "a chat in the background has no chip");
    }
}
