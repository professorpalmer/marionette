//! The compaction row after Compact now (`composerSend.ts` `appendCompactResult` and
//! `appendCompactFailure`): the reply of `POST /api/session/compact` adds the same row to the
//! transcript that an automatic pass adds from the stream.
//!
//! While the post runs, the session that started it ([`COMPACT_STATE`]) gets a
//! running compaction (`{"manual": true}`): the timeline draws it as the React progress row
//! ("Compacting session context on backend..."). The reply settles that row once, and the app
//! forgets the reply (`Action::ForgetPost`), so a later Compact now adds a new row. A reply
//! that comes after a switch to another session adds no row (`shouldApplyCompactSettle`).

use marionette_ui::{Action, ShellHost};
use marionette_wire::{compact_reply_row, compaction_end, compaction_start};
use opencode_kit::model::Transcript;
use serde_json::{Value, json};

use crate::host::{Host, wall_ms};

/// `mn_composer::compact::COMPACT` (the composer is an optional feature).
const COMPACT: &str = "/api/session/compact";

/// `mn_composer::COMPACT_STATE`: `{"session"}` of the last Compact now.
const COMPACT_STATE: &str = "composer.compact";

/// `{"session", "id"}`: the running row of the Compact now in flight.
const ROW: &str = "compact.row";

/// React `shouldApplyCompactSettle`: the reply settles only in the session that is active when
/// it comes, and only when that session started the post.
fn settles(request: &str, active: Option<&str>) -> bool {
    active == Some(request)
}

/// Each sync of the window. True when it changed the transcript.
pub fn sync(host: &mut Host) -> bool {
    let posting = host.shell.is_posting(COMPACT);
    let replied = host.shell.posted(COMPACT).is_some();
    if !posting && !replied {
        return false;
    }
    let row = host.shell.local.get(ROW).cloned();
    let now = wall_ms();
    let mut events = Vec::new();
    let session = match &row {
        Some(r) => r["session"].as_str().unwrap_or("").to_owned(),
        None => {
            // The session that started the post (`compact_now`), else the active one.
            let session = host
                .shell
                .local(COMPACT_STATE)
                .and_then(|v| v["session"].as_str())
                .or(host.shell.active.as_deref())
                .unwrap_or("")
                .to_owned();
            if session.is_empty() {
                return false;
            }
            let id = format!("msg_{session}_compact_{now}");
            if posting {
                events.extend(compaction_start(&session, &id, &json!({"manual": true})));
                host.shell.local.insert(ROW.into(), json!({"session": session, "id": id}));
            } else {
                // The reply came in the same sync as the post: no progress row to settle.
                host.shell.local.insert(ROW.into(), json!({"session": session, "id": id, "settle": false}));
            }
            session
        }
    };
    if !posting {
        let Some(reply) = host.shell.posted(COMPACT).cloned() else { return false };
        let r = host.shell.local.remove(ROW).unwrap_or(Value::Null);
        let id = r["id"].as_str().unwrap_or("").to_owned();
        let running = r["settle"] != false;
        host.act(Action::ForgetPost(COMPACT.into()));
        host.context_changed(&session);
        // React `shouldApplyCompactSettle`: a reply for a session that is not active now adds
        // no row. React drops its progress row with the switch and reloads that session from
        // the backend, which keeps no Compact now row. Drop the local copy the same way: the
        // next open loads it again.
        if !settles(&session, host.shell.active.as_deref()) {
            if host.busy(&session) {
                // The live turn keeps its transcript: take out only the progress row. A
                // compaction row has no parts, so the append proofs of other rows stay valid.
                if let Some(t) = host.talks.borrow_mut().get_mut(&session) {
                    t.messages.retain(|m| m.id() != id);
                }
            } else {
                host.talks.borrow_mut().remove(&session);
            }
            return false;
        }
        let body = reply.as_ref().err().and_then(|e| marionette_client::error_body(e)).unwrap_or_default();
        events.extend(compaction_end(&session, &id, &compact_reply_row(&reply, body["reason"].as_str()), running));
    }
    if events.is_empty() {
        return false;
    }
    let mut talks = host.talks.borrow_mut();
    let t = talks.entry(session.clone()).or_insert_with(|| Transcript::new(session.clone(), Vec::new()));
    let mut changed = false;
    for (ty, body) in events {
        changed |= t.apply(ty, &body, now);
    }
    changed
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Starts a Compact now in session `a` and lets the first sync add the progress row.
    fn started() -> Host {
        let mut host = Host::new();
        host.shell.active = Some("a".into());
        host.shell.posting.insert(COMPACT.into());
        assert!(sync(&mut host));
        host
    }

    fn reply(host: &mut Host) {
        host.shell.posting.remove(COMPACT);
        host.shell.posts.insert(COMPACT.into(), Ok(json!({"ok": true, "compacted": true, "before_tokens": 9000, "after_tokens": 3000})));
    }

    fn rows(host: &Host, session: &str) -> Option<usize> {
        host.talks.borrow().get(session).map(|t| t.messages.len())
    }

    /// The reply settles the progress row in the same session, once.
    #[test]
    fn reply_settles_the_row_once() {
        let mut host = started();
        assert_eq!(rows(&host, "a"), Some(1));
        reply(&mut host);
        assert!(sync(&mut host));
        assert_eq!(rows(&host, "a"), Some(1));
        assert!(host.shell.posted(COMPACT).is_none());
        assert!(!sync(&mut host));
    }

    /// React `shouldApplyCompactSettle`: a reply after a switch to another session adds no row.
    #[test]
    fn reply_after_a_switch_adds_no_row() {
        let mut host = started();
        host.shell.active = Some("b".into());
        reply(&mut host);
        assert!(!sync(&mut host));
        assert_eq!(rows(&host, "a"), None);
        assert_eq!(rows(&host, "b"), None);
        assert!(host.shell.posted(COMPACT).is_none());
        assert!(host.shell.local.get(ROW).is_none());
    }

    /// A switch while the starting session runs a turn: the turn keeps its rows, and only the
    /// progress row goes (React drops it in every case).
    #[test]
    fn reply_after_a_switch_drops_the_row_of_a_busy_session() {
        let mut host = started();
        host.start_turn("a", "hi");
        assert!(host.busy("a"));
        assert_eq!(rows(&host, "a"), Some(2));
        host.shell.active = Some("b".into());
        reply(&mut host);
        assert!(!sync(&mut host));
        assert_eq!(rows(&host, "a"), Some(1));
        let left = host.talks.borrow()["a"].messages.iter().any(|m| matches!(m, opencode_kit::model::Message::Compaction(_)));
        assert!(!left);
        assert!(host.shell.posted(COMPACT).is_none());
    }

    #[test]
    fn settles_only_in_the_active_session() {
        assert!(settles("a", Some("a")));
        assert!(!settles("a", Some("b")));
        assert!(!settles("a", None));
    }
}
