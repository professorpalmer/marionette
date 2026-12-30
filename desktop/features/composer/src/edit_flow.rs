//! The "Edit message" flow of the composer, as one state machine (React `Conversation.tsx`:
//! `handleEditMessage`, `handleRevertEdit`, `handleCancelEdit`, and the state `editingIndex`,
//! `canRevertEdit`, `editBusy`, `editNotice`; `composerSend.ts` `runEditMessageFlow`).
//!
//! The React state is four values. Their valid combinations are the variants of [`EditState`].
//! [`step`] changes the state and returns the effects. The host carries the effects out (posts,
//! transcript cut, draft changes) and feeds each reply back as an event with its [`Attempt`]. A
//! reply whose attempt the state no longer holds changes nothing.

use rune::machine::{Attempt, Effects, Seq};

/// `EDIT_BUSY_PROGRESS_NOTICE` (`composerSend.ts`).
pub const EDIT_BUSY_PROGRESS_NOTICE: &str = "Sending will stop and revert to this message\u{2026}";
/// `STOP_INTERRUPT_FAILED_NOTICE` (`composerSend.ts`).
pub const STOP_INTERRUPT_FAILED_NOTICE: &str = "Could not stop the current turn.";
/// The default notice of a rewind that works (`runEditMessageFlow`).
pub const EDITING_NOTICE: &str = "Editing \u{2014} resubmit, or Revert to restore.";
/// The notice of a rewind reply with `ok: false` and no `error`.
pub const REWIND_FAILED_NOTICE: &str = "Could not rewind transcript for edit.";
/// The notice of a rewind call that failed (network or HTTP error with no message).
pub const REWIND_ERROR_NOTICE: &str = "Rewind failed.";
/// The notice of a restore reply with `ok: false` and no `error`.
pub const NOTHING_TO_REVERT: &str = "Nothing to revert.";
/// The notice of a restore call that failed with no message.
pub const REVERT_FAILED: &str = "Revert failed.";

/// `POST /api/session/rewind` (`api.rewindSession`).
pub const REWIND_PATH: &str = "/api/session/rewind";
/// `POST /api/session/rewind/restore` (`api.restoreRewind`).
pub const RESTORE_PATH: &str = "/api/session/rewind/restore";
/// `POST /api/session/interrupt` (`api.interruptSession`).
pub const INTERRUPT_PATH: &str = "/api/session/interrupt";

/// The state of the edit flow. Each variant holds only the data that is valid in it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum EditState {
    /// No edit. A notice can show alone (React `editNotice` with `editingIndex === null` and
    /// `canRevertEdit === false`): the bar then shows the notice and a dismiss button.
    Idle { notice: Option<String> },
    /// The transcript is cut back to message `index` (zero based). The bar shows "Editing
    /// message #N" (or the notice), Resubmit and Cancel. A revert is possible.
    Editing { index: usize, notice: String },
    /// The edit chrome is gone but the prior turns stay set aside: the bar shows "Prior turns
    /// set aside" (or the notice), Revert? and Dismiss.
    SetAside { notice: Option<String> },
    /// A busy edit waits for the interrupt of the open turn, then rewinds.
    Stopping { attempt: Attempt, target: Target, back: Box<EditState> },
    /// The rewind post is in flight.
    Rewinding { attempt: Attempt, target: Target, back: Box<EditState> },
    /// The restore post is in flight (Revert? or Cancel).
    Reverting { attempt: Attempt, back: Box<EditState> },
}

/// The state with no edit and no notice.
pub static IDLE: EditState = EditState::Idle { notice: None };

impl Default for EditState {
    fn default() -> Self {
        Self::Idle { notice: None }
    }
}

/// The message that an edit goes back to.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Target {
    /// The index of the message in the transcript rows (React `idx`).
    pub index: usize,
    /// The count of user messages before it (`userOrdinalBeforeIndex`).
    pub user_ordinal: usize,
    /// The text of the message (`originalText`).
    pub text: String,
    /// The id of the clicked row, when it has one (`messageId`).
    pub message_id: Option<String>,
}

/// The reply of `POST /api/session/rewind`. `Err` is a failed call.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct RewindReply {
    pub ok: bool,
    pub prefill: Option<String>,
    pub notice: Option<String>,
    pub error: Option<String>,
    pub workspace_restored: bool,
}

/// The reply of `POST /api/session/rewind/restore`. `Err` is a failed call. The display rows
/// stay with the host: it loads them when the effect [`Effect::LoadRestored`] comes.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct RestoreReply {
    pub ok: bool,
    pub error: Option<String>,
    pub workspace_restored: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Event {
    /// "Edit message" on a user message. `composer_busy`: a turn runs now.
    Edit { target: Target, composer_busy: bool },
    /// The reply of the interrupt of a busy edit. `ok` is `res.ok` of a call that worked.
    Interrupted { attempt: Attempt, ok: bool },
    Rewound { attempt: Attempt, reply: Result<RewindReply, String> },
    /// Revert? in the bar.
    Revert,
    /// Cancel in the bar, or Escape in the composer.
    Cancel,
    /// Dismiss (or the X of a notice alone).
    Dismiss,
    Restored { attempt: Attempt, reply: Result<RestoreReply, String> },
    /// A send went through (`executeSend` clears all edit chrome before it starts a turn).
    Sent,
    /// Another part of the composer sets the notice (`setEditNotice(text)`).
    Notice(Option<String>),
    /// The active session changed. The edit of the old session ends.
    SessionChanged,
    /// A local slash command ran (`setEditingIndex(null)`). Only the edit index goes: a revert
    /// stays possible and the notice stays, so an open edit becomes "set aside".
    EndEdit,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Effect {
    /// Settle the local turn chrome (`stopLocal`), then post [`INTERRUPT_PATH`].
    Interrupt(Attempt),
    /// Post [`REWIND_PATH`] with `user_ordinal`, `text` and `input_id`.
    Rewind { attempt: Attempt, user_ordinal: usize, text: String, input_id: Option<String> },
    /// Cut the transcript to its first `index` rows (`setItems(prev.slice(0, idx))`).
    Truncate(usize),
    /// Keep the unsent draft for a later Cancel (`stashPreEditDraft`). `edit_open`: an edit was
    /// open already, so the stash that exists stays.
    StashDraft { edit_open: bool },
    /// Put this text in the composer (`setInput`).
    SetDraft(String),
    /// Put the stashed draft back in the composer (`restorePreEditDraft`).
    RestoreDraft,
    /// Forget the stashed draft (`preEditDraftRef.current = null`).
    DropDraft,
    /// Post [`RESTORE_PATH`].
    Restore(Attempt),
    /// Load the display rows of the restore reply as the transcript.
    LoadRestored,
    /// The workspace files changed (`notifyWorkspaceMutated`).
    WorkspaceMutated,
    /// Give the focus to the composer field.
    FocusComposer,
}

impl EditState {
    /// True while a post of the flow is in flight (React `editBusy`).
    pub fn busy(&self) -> bool {
        matches!(self, Self::Stopping { .. } | Self::Rewinding { .. } | Self::Reverting { .. })
    }

    /// The state that the bar shows: a busy state shows the state it came from.
    pub fn shown(&self) -> &EditState {
        match self {
            Self::Stopping { back, .. } | Self::Rewinding { back, .. } | Self::Reverting { back, .. } => back.shown(),
            s => s,
        }
    }

    /// React `editingIndex`.
    pub fn editing_index(&self) -> Option<usize> {
        match self.shown() {
            Self::Editing { index, .. } => Some(*index),
            _ => None,
        }
    }

    /// React `canRevertEdit`.
    pub fn can_revert(&self) -> bool {
        matches!(self.shown(), Self::Editing { .. } | Self::SetAside { .. })
    }

    /// React `editNotice`.
    pub fn notice(&self) -> Option<&str> {
        match self.shown() {
            Self::Idle { notice } | Self::SetAside { notice } => notice.as_deref(),
            Self::Editing { notice, .. } => Some(notice),
            _ => None,
        }
    }

    /// Does the bar show (`editingIndex !== null || canRevertEdit || editNotice`)?
    pub fn bar_shows(&self) -> bool {
        !matches!(self.shown(), Self::Idle { notice: None })
    }

    /// The text of the bar (`ComposerDock`).
    pub fn bar_text(&self) -> Option<String> {
        match self.shown() {
            Self::Idle { notice } => notice.clone(),
            // `editNotice || "Editing message #N"`: the rewind notice is never empty, so React
            // shows it. An empty notice falls back to the number.
            Self::Editing { index, notice } if notice.is_empty() => Some(format!("Editing message #{}", index + 1)),
            Self::Editing { notice, .. } => Some(notice.clone()),
            Self::SetAside { notice } => Some(notice.clone().unwrap_or_else(|| "Prior turns set aside".into())),
            _ => None,
        }
    }

    /// Is an edit open (`editingIndex !== null || canRevertEdit`)?
    fn open(&self) -> bool {
        matches!(self.shown(), Self::Editing { .. } | Self::SetAside { .. })
    }

    /// A copy of the shown state with `notice` as its notice.
    fn with_notice(&self, notice: Option<String>) -> EditState {
        match self.shown().clone() {
            Self::Idle { .. } => Self::Idle { notice },
            Self::SetAside { .. } => Self::SetAside { notice },
            // No notice: the bar falls back to "Editing message #N".
            Self::Editing { index, .. } => Self::Editing { index, notice: notice.unwrap_or_default() },
            other => other,
        }
    }
}

/// One transition of the edit flow.
pub fn step(seq: &mut Seq, state: &mut EditState, event: Event) -> Effects<Effect> {
    use EditState as S;
    match event {
        Event::Edit { target, composer_busy } => {
            if state.busy() {
                return Effects::none();
            }
            let attempt = seq.next();
            if composer_busy {
                let back = Box::new(state.with_notice(Some(EDIT_BUSY_PROGRESS_NOTICE.into())));
                *state = S::Stopping { attempt, target, back };
                return Effects::one(Effect::Interrupt(attempt));
            }
            let effect = rewind(attempt, &target);
            let back = Box::new(state.shown().clone());
            *state = S::Rewinding { attempt, target, back };
            Effects::one(effect)
        }
        Event::Interrupted { attempt, ok } => {
            let S::Stopping { attempt: a, target, back } = state else { return Effects::none() };
            if *a != attempt {
                return Effects::none();
            }
            if !ok {
                *state = back.with_notice(Some(STOP_INTERRUPT_FAILED_NOTICE.into()));
                return Effects::none();
            }
            let attempt = seq.next();
            let (target, back) = (target.clone(), back.clone());
            let effect = rewind(attempt, &target);
            *state = S::Rewinding { attempt, target, back };
            Effects::one(effect)
        }
        Event::Rewound { attempt, reply } => {
            let S::Rewinding { attempt: a, target, back } = state else { return Effects::none() };
            if *a != attempt {
                return Effects::none();
            }
            let reply = match reply {
                Ok(r) if r.ok => r,
                Ok(r) => {
                    *state = back.with_notice(Some(r.error.filter(|e| !e.is_empty()).unwrap_or_else(|| REWIND_FAILED_NOTICE.into())));
                    return Effects::none();
                }
                Err(e) => {
                    *state = back.with_notice(Some(if e.is_empty() { REWIND_ERROR_NOTICE.into() } else { e }));
                    return Effects::none();
                }
            };
            let index = target.index;
            let prefill = reply.prefill.filter(|p| !p.is_empty()).unwrap_or_else(|| target.text.clone());
            let notice = reply.notice.filter(|n| !n.is_empty()).unwrap_or_else(|| EDITING_NOTICE.into());
            let edit_open = back.open();
            *state = S::Editing { index, notice };
            let mut out = Effects::none();
            out.push(Effect::Truncate(index));
            out.push(Effect::StashDraft { edit_open });
            out.push(Effect::SetDraft(prefill));
            if reply.workspace_restored {
                out.push(Effect::WorkspaceMutated);
            }
            out.push(Effect::FocusComposer);
            out
        }
        Event::Revert => {
            if state.busy() || !state.can_revert() {
                return Effects::none();
            }
            let attempt = seq.next();
            *state = S::Reverting { attempt, back: Box::new(state.clone()) };
            Effects::one(Effect::Restore(attempt))
        }
        Event::Cancel => {
            if state.busy() {
                return Effects::none();
            }
            // `handleCancelEdit`: a revert when one is possible, else the edit chrome closes
            // and the draft comes back.
            if state.can_revert() {
                return step(seq, state, Event::Revert);
            }
            if state.editing_index().is_none() {
                return Effects::none();
            }
            *state = S::Idle { notice: None };
            Effects::one(Effect::RestoreDraft)
        }
        Event::Restored { attempt, reply } => {
            let S::Reverting { attempt: a, back } = state else { return Effects::none() };
            if *a != attempt {
                return Effects::none();
            }
            match reply {
                Ok(r) if r.ok => {
                    *state = S::Idle { notice: None };
                    let mut out = Effects::two(Effect::LoadRestored, Effect::RestoreDraft);
                    if r.workspace_restored {
                        out.push(Effect::WorkspaceMutated);
                    }
                    out
                }
                Ok(r) => {
                    *state = back.with_notice(Some(r.error.filter(|e| !e.is_empty()).unwrap_or_else(|| NOTHING_TO_REVERT.into())));
                    Effects::none()
                }
                Err(e) => {
                    *state = back.with_notice(Some(if e.is_empty() { REVERT_FAILED.into() } else { e }));
                    Effects::none()
                }
            }
        }
        Event::Dismiss => {
            match state {
                // The Dismiss of Revert?: `setCanRevertEdit(false); setEditNotice(null)`.
                S::SetAside { .. } | S::Idle { .. } => *state = S::Idle { notice: None },
                _ => {}
            }
            Effects::none()
        }
        Event::Sent => {
            if state.busy() {
                return Effects::none();
            }
            *state = S::Idle { notice: None };
            Effects::one(Effect::DropDraft)
        }
        Event::Notice(notice) => {
            match state {
                S::Stopping { back, .. } | S::Rewinding { back, .. } | S::Reverting { back, .. } => **back = back.with_notice(notice),
                s => *s = s.with_notice(notice),
            }
            Effects::none()
        }
        Event::SessionChanged => {
            *state = S::Idle { notice: None };
            Effects::one(Effect::DropDraft)
        }
        Event::EndEdit => {
            if let S::Editing { notice, .. } = state {
                let notice = Some(std::mem::take(notice)).filter(|n| !n.is_empty());
                *state = S::SetAside { notice };
            }
            Effects::none()
        }
    }
}

fn rewind(attempt: Attempt, t: &Target) -> Effect {
    Effect::Rewind { attempt, user_ordinal: t.user_ordinal, text: t.text.clone(), input_id: t.message_id.clone() }
}

/// The JSON body of [`REWIND_PATH`] (`api.rewindSession`): `text` and `input_id` only when set.
pub fn rewind_body(user_ordinal: usize, text: &str, input_id: Option<&str>) -> serde_json::Value {
    let mut body = serde_json::json!({ "user_ordinal": user_ordinal });
    if !text.is_empty() {
        body["text"] = text.into();
    }
    if let Some(id) = input_id.filter(|i| !i.is_empty()) {
        body["input_id"] = id.into();
    }
    body
}

/// Reads a rewind reply.
pub fn parse_rewind(v: &serde_json::Value) -> RewindReply {
    let s = |k: &str| v[k].as_str().map(str::to_owned);
    RewindReply { ok: v["ok"].as_bool() == Some(true), prefill: s("prefill"), notice: s("notice"), error: s("error"), workspace_restored: v["workspace_restored"].as_bool() == Some(true) }
}

/// Reads a restore reply.
pub fn parse_restore(v: &serde_json::Value) -> RestoreReply {
    RestoreReply { ok: v["ok"].as_bool() == Some(true), error: v["error"].as_str().map(str::to_owned), workspace_restored: v["workspace_restored"].as_bool() == Some(true) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn target() -> Target {
        Target { index: 4, user_ordinal: 2, text: "old prompt".into(), message_id: Some("u-4".into()) }
    }

    fn run(seq: &mut Seq, s: &mut EditState, e: Event) -> Vec<Effect> {
        step(seq, s, e).into_iter().collect()
    }

    fn attempt_of(s: &EditState) -> Attempt {
        match s {
            EditState::Stopping { attempt, .. } | EditState::Rewinding { attempt, .. } | EditState::Reverting { attempt, .. } => *attempt,
            _ => panic!("not busy: {s:?}"),
        }
    }

    fn ok_rewind() -> Result<RewindReply, String> {
        Ok(RewindReply { ok: true, prefill: Some("old prompt".into()), notice: None, error: None, workspace_restored: true })
    }

    #[test]
    fn idle_edit_rewinds_then_cuts_and_prefills() {
        let (mut seq, mut s) = (Seq::new(), EditState::default());
        let fx = run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: false });
        let a = attempt_of(&s);
        assert_eq!(fx, vec![Effect::Rewind { attempt: a, user_ordinal: 2, text: "old prompt".into(), input_id: Some("u-4".into()) }]);
        assert!(s.busy());
        assert!(!s.bar_shows());
        let fx = run(&mut seq, &mut s, Event::Rewound { attempt: a, reply: ok_rewind() });
        assert_eq!(fx, vec![Effect::Truncate(4), Effect::StashDraft { edit_open: false }, Effect::SetDraft("old prompt".into()), Effect::WorkspaceMutated, Effect::FocusComposer]);
        assert_eq!(s.editing_index(), Some(4));
        assert!(s.can_revert());
        assert_eq!(s.bar_text().as_deref(), Some(EDITING_NOTICE));
    }

    /// A slash command ends the edit index only: no restore post, the revert and the notice stay.
    #[test]
    fn end_edit_keeps_the_revert_and_the_notice() {
        let (mut seq, mut s) = (Seq::new(), EditState::default());
        run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: false });
        let a = attempt_of(&s);
        run(&mut seq, &mut s, Event::Rewound { attempt: a, reply: ok_rewind() });
        assert!(run(&mut seq, &mut s, Event::EndEdit).is_empty());
        assert_eq!(s.editing_index(), None);
        assert!(s.can_revert());
        assert_eq!(s.notice(), Some(EDITING_NOTICE));
        let mut idle = EditState::default();
        assert!(run(&mut seq, &mut idle, Event::EndEdit).is_empty());
        assert_eq!(idle, EditState::default());
    }

    #[test]
    fn busy_edit_interrupts_first() {
        let (mut seq, mut s) = (Seq::new(), EditState::default());
        let fx = run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: true });
        let a = attempt_of(&s);
        assert_eq!(fx, vec![Effect::Interrupt(a)]);
        assert_eq!(s.notice(), Some(EDIT_BUSY_PROGRESS_NOTICE));
        let fx = run(&mut seq, &mut s, Event::Interrupted { attempt: a, ok: true });
        assert!(matches!(fx[..], [Effect::Rewind { .. }]));
        assert!(matches!(s, EditState::Rewinding { .. }));
    }

    #[test]
    fn failed_interrupt_shows_its_notice() {
        let (mut seq, mut s) = (Seq::new(), EditState::default());
        run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: true });
        let a = attempt_of(&s);
        assert!(run(&mut seq, &mut s, Event::Interrupted { attempt: a, ok: false }).is_empty());
        assert_eq!(s, EditState::Idle { notice: Some(STOP_INTERRUPT_FAILED_NOTICE.into()) });
    }

    #[test]
    fn failed_rewind_keeps_state_and_shows_error() {
        let (mut seq, mut s) = (Seq::new(), EditState::default());
        run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: false });
        let a = attempt_of(&s);
        run(&mut seq, &mut s, Event::Rewound { attempt: a, reply: Ok(RewindReply::default()) });
        assert_eq!(s, EditState::Idle { notice: Some(REWIND_FAILED_NOTICE.into()) });
        run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: false });
        let a = attempt_of(&s);
        run(&mut seq, &mut s, Event::Rewound { attempt: a, reply: Err(String::new()) });
        assert_eq!(s.notice(), Some(REWIND_ERROR_NOTICE));
    }

    #[test]
    fn stale_reply_changes_nothing() {
        let (mut seq, mut s) = (Seq::new(), EditState::default());
        run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: false });
        let before = s.clone();
        assert!(run(&mut seq, &mut s, Event::Rewound { attempt: Attempt(999), reply: ok_rewind() }).is_empty());
        assert_eq!(s, before);
    }

    #[test]
    fn second_edit_while_busy_is_ignored() {
        let (mut seq, mut s) = (Seq::new(), EditState::default());
        run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: false });
        let before = s.clone();
        assert!(run(&mut seq, &mut s, Event::Edit { target: target(), composer_busy: false }).is_empty());
        assert_eq!(s, before);
    }

    fn editing(seq: &mut Seq) -> EditState {
        let mut s = EditState::default();
        run(seq, &mut s, Event::Edit { target: target(), composer_busy: false });
        let a = attempt_of(&s);
        run(seq, &mut s, Event::Rewound { attempt: a, reply: ok_rewind() });
        s
    }

    #[test]
    fn resubmit_clears_all_chrome() {
        let mut seq = Seq::new();
        let mut s = editing(&mut seq);
        assert_eq!(run(&mut seq, &mut s, Event::Sent), vec![Effect::DropDraft]);
        assert_eq!(s, EditState::Idle { notice: None });
        assert!(!s.bar_shows());
    }

    #[test]
    fn cancel_reverts_and_restores_the_draft() {
        let mut seq = Seq::new();
        let mut s = editing(&mut seq);
        let fx = run(&mut seq, &mut s, Event::Cancel);
        let a = attempt_of(&s);
        assert_eq!(fx, vec![Effect::Restore(a)]);
        // The bar keeps its look while the restore runs.
        assert_eq!(s.editing_index(), Some(4));
        let fx = run(&mut seq, &mut s, Event::Restored { attempt: a, reply: Ok(RestoreReply { ok: true, error: None, workspace_restored: false }) });
        assert_eq!(fx, vec![Effect::LoadRestored, Effect::RestoreDraft]);
        assert_eq!(s, EditState::Idle { notice: None });
    }

    #[test]
    fn failed_revert_keeps_the_edit() {
        let mut seq = Seq::new();
        let mut s = editing(&mut seq);
        run(&mut seq, &mut s, Event::Revert);
        let a = attempt_of(&s);
        run(&mut seq, &mut s, Event::Restored { attempt: a, reply: Ok(RestoreReply::default()) });
        assert_eq!(s, EditState::Editing { index: 4, notice: NOTHING_TO_REVERT.into() });
        run(&mut seq, &mut s, Event::Revert);
        let a = attempt_of(&s);
        run(&mut seq, &mut s, Event::Restored { attempt: a, reply: Err(String::new()) });
        assert_eq!(s.notice(), Some(REVERT_FAILED));
    }

    #[test]
    fn set_aside_shows_revert_and_dismiss() {
        let mut seq = Seq::new();
        let mut s = EditState::SetAside { notice: None };
        assert_eq!(s.bar_text().as_deref(), Some("Prior turns set aside"));
        assert!(s.can_revert());
        assert_eq!(s.editing_index(), None);
        run(&mut seq, &mut s, Event::Dismiss);
        assert!(!s.bar_shows());
    }

    #[test]
    fn notice_alone_shows_and_dismisses() {
        let mut seq = Seq::new();
        let mut s = EditState::default();
        run(&mut seq, &mut s, Event::Notice(Some("Creating a session for the selected pilot...".into())));
        assert!(s.bar_shows());
        assert!(!s.can_revert());
        assert_eq!(s.bar_text().as_deref(), Some("Creating a session for the selected pilot..."));
        // Cancel does nothing with no edit open (React calls it only with an edit open).
        assert!(run(&mut seq, &mut s, Event::Cancel).is_empty());
        run(&mut seq, &mut s, Event::Dismiss);
        assert!(!s.bar_shows());
    }

    #[test]
    fn edit_from_open_edit_keeps_the_first_stash() {
        let mut seq = Seq::new();
        let mut s = editing(&mut seq);
        run(&mut seq, &mut s, Event::Edit { target: Target { index: 2, user_ordinal: 1, text: "first".into(), message_id: None }, composer_busy: false });
        let a = attempt_of(&s);
        let fx = run(&mut seq, &mut s, Event::Rewound { attempt: a, reply: Ok(RewindReply { ok: true, ..Default::default() }) });
        assert!(fx.contains(&Effect::StashDraft { edit_open: true }));
        assert!(fx.contains(&Effect::SetDraft("first".into())));
        assert_eq!(s.bar_text().as_deref(), Some(EDITING_NOTICE));
    }

    #[test]
    fn bodies_match_the_react_calls() {
        assert_eq!(rewind_body(2, "x", Some("u-1")), serde_json::json!({"user_ordinal": 2, "text": "x", "input_id": "u-1"}));
        assert_eq!(rewind_body(0, "", None), serde_json::json!({"user_ordinal": 0}));
        let r = parse_rewind(&serde_json::json!({"ok": true, "prefill": "p", "workspace_restored": true}));
        assert!(r.ok && r.workspace_restored);
        assert_eq!(r.prefill.as_deref(), Some("p"));
        assert!(!parse_restore(&serde_json::json!({"ok": false, "error": "no"})).ok);
    }
}
