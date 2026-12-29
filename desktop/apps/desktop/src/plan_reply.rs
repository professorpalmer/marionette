//! The reply of a Plan turn (React `isPlan`, `handleTranscriptExecutePlan`): it gets the button
//! "Execute this plan". The backend does not store that a turn was a Plan turn, so the app keeps
//! the text of the plan, and the row that shows this text has the button, also after a read.

use std::collections::{HashMap, HashSet};

use marionette_client::TurnMode;
use marionette_ui::shell::{MODE_AUTO, TURN_MODE};
use opencode_kit::model::{Message, Part};

use crate::host::{Host, Sent};

/// The text of the turn that carries the plan out.
const EXECUTE: &str = "Execute the following approved plan. Implement it fully, using run_implement/run_parallel as needed:\n\n";

#[derive(Default)]
pub struct Plans {
    /// The sessions whose open turn is a Plan turn.
    turns: HashSet<String>,
    /// The plan of each session that can still run.
    text: HashMap<String, String>,
    version: u64,
}

impl Host {
    /// A turn of `session` starts. A new turn takes the button of an older plan away.
    pub fn plan_turn(&mut self, session: &str, mode: TurnMode) {
        if self.plans.text.remove(session).is_some() {
            self.plans.version += 1;
        }
        if mode == TurnMode::Plan {
            self.plans.turns.insert(session.to_owned());
        } else {
            self.plans.turns.remove(session);
        }
    }

    /// A turn with no message of the user starts: its reply is no plan, and the last plan stays.
    pub fn plan_resume(&mut self, session: &str) {
        self.plans.turns.remove(session);
    }

    /// The turn of `session` ended well: the last words of a Plan turn are the plan.
    pub fn plan_ready(&mut self, session: &str) {
        if !self.plans.turns.remove(session) {
            return;
        }
        let text = self.talks.borrow().get(session).and_then(|t| {
            let Some(Message::Assistant(a)) = t.messages.iter().rev().find(|m| !m.id().contains(crate::host::LOCAL_ROW)) else { return None };
            a.parts.iter().rev().find_map(|p| match p {
                Part::Text { text } if !text.is_blank() => Some(text.with_str(|s| s.trim().to_owned())),
                _ => None,
            })
        });
        if let Some(text) = text {
            self.set_plan(session, text);
        }
    }

    pub(crate) fn set_plan(&mut self, session: &str, text: String) {
        self.plans.text.insert(session.to_owned(), text);
        self.plans.version += 1;
    }

    pub fn plan_text(&self, session: &str) -> Option<&str> {
        self.plans.text.get(session).map(String::as_str)
    }

    pub fn plans_version(&self) -> u64 {
        self.plans.version
    }

    /// The press on the button: Autopilot goes on, and its turn carries the plan out.
    pub fn run_plan(&mut self, session: &str) {
        if self.busy(session) || self.draining(session) {
            return;
        }
        let Some(plan) = self.plans.text.remove(session) else { return };
        self.plans.version += 1;
        self.shell.local.insert(TURN_MODE.into(), MODE_AUTO.into());
        self.input_released(session);
        self.start_turn_images(session, TurnMode::Auto, &format!("{EXECUTE}{plan}"), None, Sent::default(), String::new());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::{Action, ShellHost};
    use serde_json::json;

    fn host() -> (Host, std::sync::mpsc::Receiver<crate::net::Cmd>) {
        let mut h = Host::new();
        h.shell.active = Some("s".into());
        h.parked = None;
        let (tx, rx) = std::sync::mpsc::channel();
        h.cmds = tx;
        (h, rx)
    }

    fn mode_of(rx: &std::sync::mpsc::Receiver<crate::net::Cmd>) -> Option<TurnMode> {
        rx.try_iter().find_map(|c| if let crate::net::Cmd::Send { mode, .. } = c { Some(mode) } else { None })
    }

    /// `onSetAuto` and `onSetPlan`: one mode at a time, and a second press ends the mode.
    #[test]
    fn the_mode_buttons_exclude_each_other() {
        let (mut h, _rx) = host();
        h.act(Action::Command("toggle-autopilot".into()));
        assert_eq!(h.turn_mode(), TurnMode::Auto);
        h.act(Action::Command("toggle-plan-mode".into()));
        assert_eq!(h.turn_mode(), TurnMode::Plan);
        h.act(Action::Command("toggle-plan-mode".into()));
        assert_eq!(h.turn_mode(), TurnMode::Chat);
        assert!(h.notice.is_none());
    }

    /// The plan of a Plan turn gets the button. A usual turn gives none, and the run of the plan
    /// is an autopilot turn.
    #[test]
    fn the_reply_of_a_plan_turn_can_run() {
        let (mut h, rx) = host();
        for (mode, plan) in [(TurnMode::Chat, None), (TurnMode::Plan, Some("1. Do it"))] {
            h.start_turn_images("s", mode, "make a plan", None, Sent::default(), String::new());
            assert_eq!(mode_of(&rx), Some(mode));
            h.frame("s", &json!({"kind": "message_delta", "data": {"text": "1. Do it"}}));
            h.frame("s", &json!({"kind": "assistant_done", "data": {"text": "1. Do it"}}));
            assert_eq!(h.plan_text("s"), plan);
            h.stream_end("s", None);
            // The queue read after the turn found nothing.
            h.loaded("s");
            h.on_drained("s", None);
        }
        h.run_plan("s");
        assert_eq!((mode_of(&rx), h.turn_mode(), h.plan_text("s")), (Some(TurnMode::Auto), TurnMode::Auto, None));
    }

    /// Regenerate sends the last prompt again. The draft in the composer stays.
    #[test]
    fn regenerate_sends_the_last_prompt_and_keeps_the_draft() {
        use crate::sv::TimelineHost;
        let (mut h, rx) = host();
        let row = |ts: i64, role: &str, text: &str| json!({"type": "message", "role": role, "text": text, "ts": ts});
        // The row of q2 shows its literal text. The model got another one.
        let mut q2 = row(3, "user", "the long output");
        q2["literal"] = "q2".into();
        h.load("s", &[row(1, "user", "q1"), row(2, "assistant", "a1"), q2, row(4, "assistant", "a2")]);
        let ids: Vec<String> = h.talks.borrow()["s"].messages.iter().filter(|m| matches!(m, Message::User { .. })).map(|m| m.id().to_owned()).collect();
        h.edit.text = "draft".into();
        let tx = &mut rune::Tx::default();
        h.regenerate_reply("s", &ids[0], "q1", tx);
        assert_eq!(mode_of(&rx), None);
        h.regenerate_reply("s", &ids[1], "q2", tx);
        let sent = rx.try_iter().find_map(|c| if let crate::net::Cmd::Send { text, literal, .. } = c { Some((text, literal)) } else { None });
        assert_eq!((sent, h.edit.text.as_str()), (Some(("the long output".into(), Some("q2".into()))), "draft"));
        let last = h.talks.borrow()["s"].messages.iter().rev().find(|m| matches!(m, Message::User { .. })).unwrap().id().to_owned();
        assert!(h.user_glow_at(&last).is_some(), "the new prompt glows");
    }

    #[test]
    fn a_send_that_the_backend_did_not_take_gives_the_plan_back() {
        use session_view_next::composer::ComposerHost;
        let (mut h, _rx) = host();
        h.set_plan("s", "1. Do it".into());
        h.edit.text = "wait".into();
        h.composer_send(&mut rune::Tx::default());
        assert_eq!(h.plan_text("s"), None);
        h.stream_end("s", Some("connection refused".into()));
        assert_eq!((h.plan_text("s"), h.edit.text.as_str()), (Some("1. Do it"), "wait"));
    }

    #[test]
    fn a_queued_prompt_after_a_plan_turn_gives_no_plan() {
        let (mut h, _rx) = host();
        h.plans.text.insert("s".into(), "old plan".into());
        h.start_turn_images("s", TurnMode::Plan, "make a plan", None, Sent::default(), String::new());
        assert_eq!(h.plan_text("s"), None, "a new turn takes the old button away");
        // The Plan turn ends with no plan.
        h.stream_end("s", None);
        h.on_drained("s", Some(Ok(json!({"id": "q1", "text": "hi"}))));
        h.frame("s", &json!({"kind": "message_delta", "data": {"text": "hello"}}));
        h.frame("s", &json!({"kind": "assistant_done", "data": {"text": "hello"}}));
        assert_eq!(h.plan_text("s"), None);
    }
}
