//! The decisions on the command approval cards (React `handleCommandApproval`).
//!
//! A press on a card button posts the decision. The card shows "Applying decision" while the
//! post runs, then the result. An approval that the backend answers with a `retry_command`
//! sends one new turn that retries that command, when the session has no open turn
//! (`maybeRunApprovedCommandRetry`).

use std::collections::HashMap;

use marionette_ui::{Action, ShellHost};
use serde_json::{Value, json};
use crate::sv::approval::{ApprovalCard, ApprovalStatus, Decision};

use crate::host::Host;

pub const APPROVE: &str = "/api/commands/approve";
pub const APPROVE_AMENDMENT: &str = "/api/commands/approve-amendment";
pub const REJECT: &str = "/api/commands/reject";

/// The text of the retry turn (`maybeRunApprovedCommandRetry`).
const RETRY: &str = "The operator approved one execution of this exact command. Retry it without changing any character, then continue the objective:\n\n";

/// The text of a decision that the backend refused because the card is old.
const CHANGED: &str = "This approval changed. Refresh the conversation and review the current card.";

/// The local state of one card, over its stored row (`updateCommandApproval`).
#[derive(Clone, Debug)]
struct Local {
    status: ApprovalStatus,
    error: String,
    refresh_required: bool,
}

/// The session and the approval of a card. A second request for the same command has a new
/// approval id, so it is a new card.
type Key = (String, String);

/// A decision post that runs. Its path has a number, so each decision gets its own reply.
#[derive(Clone, Debug)]
struct Inflight {
    path: String,
    key: Key,
    approve: bool,
}

#[derive(Default)]
pub struct Approvals {
    local: HashMap<Key, Local>,
    inflight: Vec<Inflight>,
    /// The count of the decision posts.
    sent: u64,
    /// The command of an approved card for each session, until the session has no open turn.
    retry: HashMap<String, String>,
}

impl Approvals {
    /// The card in `session` with the local state over `base`.
    pub fn card(&self, session: &str, base: ApprovalCard) -> ApprovalCard {
        let mut card = base;
        if let Some(l) = self.local.get(&(session.to_owned(), card.approval_id.clone())) {
            card.status = l.status;
            card.error.clone_from(&l.error);
            card.refresh_required |= l.refresh_required;
        }
        card
    }
}

/// `commandApprovalBody`: the identity of the card that the backend checks before it applies
/// the decision.
fn body(session: &str, row: &Value) -> Value {
    let text = |k: &str| row[k].as_str().unwrap_or("");
    json!({
        "session_id": row["session_id"].as_str().filter(|s| !s.is_empty()).unwrap_or(session),
        "workspace_root": text("workspace_root"),
        "command_hash": text("command_hash"),
        "approval_protocol": row["approval_protocol"].as_i64().unwrap_or(1),
        "expected_action_id": text("action_id"),
        "expected_approval_id": text("approval_id"),
    })
}

/// A press on a decision button. A card that takes no decision, or that has no action id, does
/// nothing.
pub fn decide(h: &mut Host, session: &str, row: &Value, decision: Decision) {
    let card = h.approvals.card(session, ApprovalCard::from_row(row));
    let action = row["action_id"].as_str().unwrap_or("");
    if !card.takes_decision() || action.is_empty() {
        return;
    }
    if decision == Decision::Amendment && card.amendment.is_empty() {
        return;
    }
    let path = match decision {
        Decision::Approve => APPROVE,
        Decision::Amendment => APPROVE_AMENDMENT,
        Decision::Reject => REJECT,
    };
    let key = (session.to_owned(), card.approval_id);
    h.approvals.sent += 1;
    // The backend ignores the number.
    let path = format!("{path}?n={}", h.approvals.sent);
    h.approvals.local.insert(key.clone(), Local { status: ApprovalStatus::Approving, error: String::new(), refresh_required: false });
    h.approvals.inflight.push(Inflight { path: path.clone(), key, approve: decision != Decision::Reject });
    h.act(Action::Post { path, body: body(session, row) });
}

/// The step after the reply of each decision post. Returns true when it changed the state.
pub fn follow(h: &mut Host) -> bool {
    let done: Vec<Inflight> = h.approvals.inflight.iter().filter(|f| h.shell.posts.contains_key(&f.path)).cloned().collect();
    h.approvals.inflight.retain(|f| !h.shell.posts.contains_key(&f.path));
    let changed = !done.is_empty();
    for f in done {
        if let Some(res) = h.shell.posts.remove(&f.path) {
            decided(h, f, &res);
        }
    }
    changed
}

fn decided(h: &mut Host, f: Inflight, res: &Result<Value, String>) {
    let local = match res {
        Ok(_) => Local { status: if f.approve { ApprovalStatus::Approved } else { ApprovalStatus::Rejected }, error: String::new(), refresh_required: false },
        Err(e) => {
            let refresh = ["stale_approval", "approval_refresh_required", "unsupported_approval_protocol"].iter().any(|c| e.contains(c));
            Local { status: ApprovalStatus::Error, error: if refresh { CHANGED.to_owned() } else { e.clone() }, refresh_required: refresh }
        }
    };
    let session = f.key.0.clone();
    h.approvals.local.insert(f.key, local);
    if let Ok(v) = res
        && f.approve
        && let Some(cmd) = v["retry_command"].as_str().filter(|c| !c.is_empty())
    {
        h.approvals.retry.insert(session.clone(), cmd.to_owned());
        run_retry(h, &session);
    }
}

/// Sends the retry turn of an approved card of `session` when that session is on screen and
/// has no open turn. The stream end of a turn calls it again.
pub fn run_retry(h: &mut Host, session: &str) {
    if h.shell.active.as_deref() != Some(session) || h.busy(session) {
        return;
    }
    if let Some(cmd) = h.approvals.retry.remove(session) {
        h.start_turn_images(session, marionette_client::TurnMode::Auto, &format!("{RETRY}{cmd}"), None, crate::host::Sent::default(), String::new());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row() -> Value {
        json!({
            "type": "command_approval", "approval_protocol": 1, "approval_id": "ap1", "action_id": "act1",
            "command": "rm -rf build", "command_hash": "ab", "session_id": "s1", "workspace_root": "/w",
            "status": "pending",
        })
    }

    fn host() -> Host {
        let mut h = Host::new();
        h.shell.active = Some("s1".into());
        h
    }

    /// React `handleCommandApproval`: the card shows the decision while it posts, then the
    /// result. An approval with a `retry_command` starts the retry turn.
    #[test]
    fn an_approval_posts_then_retries_the_command() {
        let mut h = host();
        decide(&mut h, "s1", &row(), Decision::Approve);
        let path = format!("{APPROVE}?n=1");
        assert_eq!(h.shell.post_bodies[&path]["expected_approval_id"], "ap1");
        assert_eq!(h.shell.post_bodies[&path]["expected_action_id"], "act1");
        assert_eq!(h.approvals.card("s1", ApprovalCard::from_row(&row())).status, ApprovalStatus::Approving);
        assert!(!follow(&mut h), "no step before the reply");
        h.shell.store_post(path, Ok(json!({"ok": true, "retry_command": "rm -rf build"})));
        assert!(follow(&mut h));
        assert_eq!(h.approvals.card("s1", ApprovalCard::from_row(&row())).status, ApprovalStatus::Approved);
        assert!(h.busy("s1"), "the retry turn runs");
        assert!(h.approvals.retry.is_empty());
    }

    /// A stale card takes no more decisions and names the refresh.
    #[test]
    fn a_stale_card_asks_for_a_refresh() {
        let mut h = host();
        decide(&mut h, "s1", &row(), Decision::Reject);
        h.shell.store_post(format!("{REJECT}?n=1"), Err("POST /api/commands/reject: HTTP 409: {\"error\": \"stale_approval\"}".into()));
        assert!(follow(&mut h));
        let card = h.approvals.card("s1", ApprovalCard::from_row(&row()));
        assert_eq!(card.status, ApprovalStatus::Error);
        assert!(card.refresh_required && !card.takes_decision());
        assert_eq!(card.error, CHANGED);
        h.shell.posts.clear();
        decide(&mut h, "s1", &row(), Decision::Approve);
        assert!(h.approvals.inflight.is_empty(), "a stale card posts nothing");
    }

    /// A plain failure leaves the buttons, so the operator can try again. A card with no
    /// amendment posts no amendment.
    #[test]
    fn a_failure_can_be_decided_again() {
        let mut h = host();
        decide(&mut h, "s1", &row(), Decision::Amendment);
        assert!(h.approvals.inflight.is_empty());
        decide(&mut h, "s1", &row(), Decision::Approve);
        h.shell.store_post(format!("{APPROVE}?n=1"), Err("HTTP 500: no".into()));
        follow(&mut h);
        assert!(h.approvals.card("s1", ApprovalCard::from_row(&row())).takes_decision());
    }

    /// A second request for the same command is a new card, and two decisions can post at once.
    #[test]
    fn each_approval_has_its_own_decision() {
        let mut h = host();
        let mut next = row();
        next["approval_id"] = "ap2".into();
        let card = |h: &Host, r: &Value| h.approvals.card("s1", ApprovalCard::from_row(r)).status;
        decide(&mut h, "s1", &row(), Decision::Reject);
        decide(&mut h, "s1", &next, Decision::Reject);
        assert_eq!((card(&h, &row()), card(&h, &next)), (ApprovalStatus::Approving, ApprovalStatus::Approving));
        h.shell.store_post(format!("{REJECT}?n=2"), Ok(json!({"ok": true})));
        assert!(follow(&mut h));
        assert_eq!((card(&h, &row()), card(&h, &next)), (ApprovalStatus::Approving, ApprovalStatus::Rejected));
        next["approval_id"] = "ap3".into();
        assert_eq!(card(&h, &next), ApprovalStatus::Pending);
    }
}
