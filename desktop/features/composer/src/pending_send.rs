//! A send with no session, as one state machine (React `Conversation.tsx`: `send()` with
//! `pilotSetup.kind === "awaiting_session"`, `pendingInitialSendRef`, and the effect that sends
//! the draft after the pilot bind of the new session).
//!
//! When a model was picked before any session existed, a send keeps the draft, shows a notice
//! and asks for a new session. After the pilot bind of that session ends, the draft goes out once.
//! A failed bind, a failed create, another session, or a changed draft drops the send.

use rune::machine::Effects;

/// The notice of a send that waits for its session (`send()`).
pub const CREATING_NOTICE: &str = "Creating a session for the selected pilot...";
/// The toast of a failed create (`clearAfterCreateFailure`).
pub const CREATE_FAILED_TOAST: &str = "Could not create session -- try again";

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub enum PendingSend {
    /// No send waits.
    #[default]
    None,
    /// The draft waits for the new session.
    AwaitingSession { draft: String },
    /// The new session is open and its pilot bind runs.
    Binding { session: String, draft: String },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Event {
    /// A send with no active session while a pilot pick waits for one.
    Send { draft: String },
    /// The new session is the active session and its pilot bind started.
    Created { session: String },
    /// The create failed.
    CreateFailed,
    /// The active session changed (a switch, or a close).
    Active(Option<String>),
    /// The pilot bind of `session` ended. `ok`: the bind worked. `draft`: the composer text now.
    BindEnded { session: String, ok: bool, draft: String },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Effect {
    /// Show this notice in the edit bar (`setEditNotice`).
    Notice(&'static str),
    /// Clear the notice of the edit bar.
    ClearNotice,
    /// Make a new session (`harness-new-session`).
    CreateSession,
    /// Put the draft in the composer when the composer is empty (`current || pending.draft`).
    FillDraft(String),
    /// Send the composer text (`sendRef.current()`).
    Send,
}

impl PendingSend {
    pub fn waits(&self) -> bool {
        !matches!(self, Self::None)
    }
}

/// One transition of the pending send.
pub fn step(state: &mut PendingSend, event: Event) -> Effects<Effect> {
    use PendingSend as S;
    match event {
        Event::Send { draft } => {
            // A second send while one waits keeps the latest draft (React overwrites the ref).
            *state = S::AwaitingSession { draft };
            Effects::two(Effect::Notice(CREATING_NOTICE), Effect::CreateSession)
        }
        Event::Created { session } => {
            let S::AwaitingSession { draft } = state else { return Effects::none() };
            let draft = std::mem::take(draft);
            *state = S::Binding { session, draft: draft.clone() };
            Effects::one(Effect::FillDraft(draft))
        }
        Event::CreateFailed => {
            *state = S::None;
            Effects::none()
        }
        Event::Active(active) => {
            let left = match state {
                S::None => false,
                // The new chat shows with no session until its session is here.
                S::AwaitingSession { .. } => active.is_some(),
                S::Binding { session, .. } => active.as_deref() != Some(session.as_str()),
            };
            if !left {
                return Effects::none();
            }
            *state = S::None;
            Effects::one(Effect::ClearNotice)
        }
        Event::BindEnded { session, ok, draft } => {
            let S::Binding { session: s, draft: kept } = state else { return Effects::none() };
            if *s != session {
                return Effects::none();
            }
            let same = *kept == draft;
            *state = S::None;
            if ok && same { Effects::two(Effect::ClearNotice, Effect::Send) } else { Effects::none() }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(s: &mut PendingSend, e: Event) -> Vec<Effect> {
        step(s, e).into_iter().collect()
    }

    #[test]
    fn send_waits_then_goes_out_once() {
        let mut s = PendingSend::default();
        assert_eq!(run(&mut s, Event::Send { draft: "hi".into() }), vec![Effect::Notice(CREATING_NOTICE), Effect::CreateSession]);
        assert!(s.waits());
        assert_eq!(run(&mut s, Event::Created { session: "s1".into() }), vec![Effect::FillDraft("hi".into())]);
        assert!(run(&mut s, Event::Active(Some("s1".into()))).is_empty());
        assert_eq!(run(&mut s, Event::BindEnded { session: "s1".into(), ok: true, draft: "hi".into() }), vec![Effect::ClearNotice, Effect::Send]);
        assert!(!s.waits());
        assert!(run(&mut s, Event::BindEnded { session: "s1".into(), ok: true, draft: "hi".into() }).is_empty());
    }

    #[test]
    fn failed_bind_drops_the_send() {
        let mut s = PendingSend::Binding { session: "s1".into(), draft: "hi".into() };
        assert!(run(&mut s, Event::BindEnded { session: "s1".into(), ok: false, draft: "hi".into() }).is_empty());
        assert_eq!(s, PendingSend::None);
    }

    #[test]
    fn changed_draft_drops_the_send() {
        let mut s = PendingSend::Binding { session: "s1".into(), draft: "hi".into() };
        assert!(run(&mut s, Event::BindEnded { session: "s1".into(), ok: true, draft: "hi there".into() }).is_empty());
        assert_eq!(s, PendingSend::None);
    }

    #[test]
    fn other_session_drops_the_send() {
        let mut s = PendingSend::Binding { session: "s1".into(), draft: "hi".into() };
        run(&mut s, Event::Active(Some("s2".into())));
        assert_eq!(s, PendingSend::None);
        let mut s = PendingSend::AwaitingSession { draft: "hi".into() };
        assert!(run(&mut s, Event::Active(None)).is_empty());
        assert!(s.waits());
        assert_eq!(run(&mut s, Event::Active(Some("s2".into()))), vec![Effect::ClearNotice]);
        assert_eq!(s, PendingSend::None);
        let mut s = PendingSend::Binding { session: "s1".into(), draft: "hi".into() };
        assert!(run(&mut s, Event::BindEnded { session: "s2".into(), ok: true, draft: "hi".into() }).is_empty());
        assert!(s.waits());
    }

    #[test]
    fn failed_create_drops_the_send() {
        let mut s = PendingSend::AwaitingSession { draft: "hi".into() };
        run(&mut s, Event::CreateFailed);
        assert_eq!(s, PendingSend::None);
        // A create reply with nothing waiting changes nothing.
        assert!(run(&mut s, Event::Created { session: "s1".into() }).is_empty());
    }
}
