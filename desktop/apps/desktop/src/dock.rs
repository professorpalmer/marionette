//! The composer dock notices that come from the stream (`ComposerDock.tsx`): the wiki prepared
//! row, the memory proposal cards and the self-learning (distill) notice.
//!
//! The app writes them to `shell.local` (`composer.wiki_prepared`, `composer.memory_proposals`,
//! `composer.distill_notice`). The composer draws them (`mn_composer::dock`). Sources:
//! `streamEventHandler.ts` (`wiki_prepared`, `memory_propose`, `refine_propose`, `distilled`) and
//! `swarmPoll.ts` (`classifySwarmPollEvent`, applied in `Conversation.tsx` lines 2798-2810). The
//! poll events have the frame shape `{"kind", "data"}`, so [`on_frame`] takes them too. This
//! client does not poll `/api/session/swarm-results` yet: when it does, it gives each event to
//! [`on_frame`].

use marionette_ui::Shell;
use mn_composer::dock::{
    self as d, DISTILL_NOTICE, INFLIGHT, MEMORY_PROPOSALS, Proposal, RESOLVED, WIKI_PREPARED,
};
use serde_json::{Value, json};

/// The session whose notices the keys hold. A switch to another session clears them
/// (`useSessionSwitch.ts` lines 277-279).
const SESSION: &str = "composer.dock_session";
/// Set after the first sync copied the stored parity seeds (`storage:composer.*`).
const SEEDED: &str = "composer.dock_seeded";

/// The quiet notices clear after this time (`setSafeTimeout(.., 8000)`).
const NOTICE_SECS: f64 = 8.0;
/// "Memory saved" and "Harness refine saved" (4000 ms).
const SAVED_SECS: f64 = 4.0;
/// "Wiki: N pages ingested" (6000 ms).
const INGESTED_SECS: f64 = 6.0;

fn plural(n: usize) -> &'static str {
    if n == 1 { "" } else { "s" }
}

/// `formatDistilledNotice` (`streamApply.ts`): none when nothing was proposed.
pub fn distilled_notice(d: &Value) -> Option<String> {
    let mut parts = Vec::new();
    if d["skill"]["status"].as_str() == Some("proposed") {
        match d["skill"]["name"].as_str().filter(|n| !n.is_empty()) {
            Some(name) => parts.push(format!("proposed 1 skill (\"{name}\")")),
            None => parts.push("proposed 1 skill".to_owned()),
        }
    }
    let rules = d["rules"]["proposed"].as_array().map_or(0, Vec::len);
    if rules > 0 {
        parts.push(format!("proposed {rules} rule{}", plural(rules)));
    }
    (!parts.is_empty()).then(|| format!("{} {}", d::SELF_LEARNING_PREFIX, parts.join(", ")))
}

/// `formatWikiAutoIngestNotice`.
pub fn wiki_auto_notice(pages: usize) -> String {
    format!("Wiki: {pages} page{} auto-ingested (local orchestration)", plural(pages))
}

fn set(shell: &mut Shell, key: &str, v: Value) {
    if v.is_null() {
        shell.local.remove(key);
    } else {
        shell.local.insert(key.to_owned(), v);
    }
}

fn set_notice(shell: &mut Shell, text: &str, secs: Option<f64>) {
    let until = secs.map(|s| shell.now + s);
    set(shell, DISTILL_NOTICE, d::notice(text, until));
}

/// Adds a proposal unless the list has its id or the session resolved it (`appendMemoryProposal`).
fn add_proposal(shell: &mut Shell, p: Proposal) {
    let mut list = d::proposals_of(shell.local(MEMORY_PROPOSALS));
    let session = shell.active.clone().unwrap_or_default();
    if list.iter().any(|x| x.id == p.id) || d::is_resolved(shell.local(RESOLVED), &session, &p.id) {
        return;
    }
    list.push(p);
    set(shell, MEMORY_PROPOSALS, d::proposals_json(&list));
}

/// One SSE frame of the active session's turn, before the timeline reads it.
pub fn on_frame(shell: &mut Shell, frame: &Value) {
    let data = &frame["data"];
    match frame["kind"].as_str().unwrap_or("") {
        "wiki_prepared" => {
            let Some(pages) = data["pages"].as_array().filter(|p| !p.is_empty()) else { return };
            if truthy(&data["auto_ingested"]) {
                let text = wiki_auto_notice(pages.len());
                set_notice(shell, &text, Some(NOTICE_SECS));
            } else {
                set(shell, WIKI_PREPARED, json!({ "pages": pages }));
            }
        }
        kind @ ("memory_propose" | "refine_propose") => {
            let mut v = json!({ "id": data["id"], "text": data["text"], "category": data["category"] });
            if kind == "refine_propose" {
                let f = |k: &str, dflt: &str| data[k].as_str().map_or_else(|| dflt.to_owned(), str::to_owned);
                v["refine"] = json!({ "kind": f("kind", "memory"), "scope": f("scope", "global") });
            }
            if let Some(p) = Proposal::parse(&v) {
                add_proposal(shell, p);
            }
        }
        "distilled" => {
            if let Some(text) = distilled_notice(data) {
                set_notice(shell, &text, Some(NOTICE_SECS));
            }
        }
        _ => {}
    }
}

/// JavaScript truth of a JSON value, for `if (d.auto_ingested)`.
fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|x| x != 0.0 && !x.is_nan()),
        Value::String(s) => !s.is_empty(),
        _ => true,
    }
}

/// Each sync of the window: the parity seeds, the session switch, the timers of the notices and
/// the replies of the posts. `shell.now` is the wall clock in seconds. True when it changed a key.
pub fn sync(shell: &mut Shell) -> bool {
    let mut changed = seed(shell);
    changed |= follow_session(shell);
    changed |= expire(shell);
    changed |= replies(shell);
    changed
}

/// A parity state seeds the keys with the storage keys of the same names, once.
fn seed(shell: &mut Shell) -> bool {
    if shell.local.contains_key(SEEDED) {
        return false;
    }
    shell.local.insert(SEEDED.into(), Value::Bool(true));
    let mut changed = false;
    for key in [WIKI_PREPARED, MEMORY_PROPOSALS] {
        if let Some(v) = shell.local(&format!("{}{key}", marionette_ui::shell::STORAGE_PREFIX)).cloned() {
            shell.local.insert(key.into(), v);
            changed = true;
        }
    }
    let stored = shell.local(&format!("{}{DISTILL_NOTICE}", marionette_ui::shell::STORAGE_PREFIX)).cloned();
    if let Some(text) = d::notice_text(stored.as_ref()) {
        // A seeded notice has no timer, as the React state that the parity eval sets.
        let until = stored.as_ref().and_then(|v| v["until"].as_f64());
        set(shell, DISTILL_NOTICE, d::notice(text, until));
        changed = true;
    }
    changed
}

/// Clears the notices when the active session changes.
fn follow_session(shell: &mut Shell) -> bool {
    let active = shell.active.clone().unwrap_or_default();
    let Some(last) = shell.local(SESSION).and_then(Value::as_str).map(str::to_owned) else {
        shell.local.insert(SESSION.into(), Value::String(active));
        return false;
    };
    if last == active {
        return false;
    }
    shell.local.insert(SESSION.into(), Value::String(active));
    let mut changed = false;
    for key in [WIKI_PREPARED, MEMORY_PROPOSALS, DISTILL_NOTICE] {
        changed |= shell.local.remove(key).is_some();
    }
    changed
}

/// The notice clears at its `until`.
fn expire(shell: &mut Shell) -> bool {
    let until = shell.local(DISTILL_NOTICE).and_then(|v| v["until"].as_f64());
    match until {
        Some(t) if shell.now >= t => shell.local.remove(DISTILL_NOTICE).is_some(),
        _ => false,
    }
}

/// Takes the inflight value of `path`.
fn take_inflight(shell: &mut Shell, path: &str) -> Value {
    let Some(map) = shell.local.get_mut(INFLIGHT).and_then(Value::as_object_mut) else { return Value::Null };
    map.remove(path).unwrap_or(Value::Null)
}

/// The reply of a post: `Ok(json)` with `ok` not false, else a failure.
fn ok(reply: &Result<Value, String>) -> bool {
    matches!(reply, Ok(v) if v.get("ok") != Some(&Value::Bool(false)))
}

/// The replies of the dock presses. Each press has its own post key (`d::post_key`) and its own
/// in-flight record, so two Saves in flight at the same time each get their own reply and card.
fn replies(shell: &mut Shell) -> bool {
    let keys: Vec<String> = shell.local(INFLIGHT).and_then(Value::as_object).map(|m| m.keys().cloned().collect()).unwrap_or_default();
    let mut changed = false;
    for key in keys {
        if shell.is_posting(&key) {
            continue;
        }
        let Some(reply) = shell.posts.remove(&key) else { continue };
        changed = true;
        let record = take_inflight(shell, &key);
        match d::route(&key) {
            path @ (d::MEMORY_ACCEPT | d::REFINE_ACCEPT) => save_reply(shell, path == d::REFINE_ACCEPT, Proposal::parse(&record), &reply),
            d::WIKI_INGEST => match reply {
                // React reads `res.ingested` of any 2xx reply.
                Ok(v) => {
                    let n = v["ingested"].as_u64().unwrap_or(0) as usize;
                    set_notice(shell, &format!("Wiki: {n} page{} ingested", plural(n)), Some(INGESTED_SECS));
                }
                Err(_) => set_notice(shell, "Wiki ingest failed", None),
            },
            // Skip: the card is gone already; the reply is not read (`/* ignore */`).
            _ => {}
        }
    }
    changed
}

/// The reply of one Save press.
fn save_reply(shell: &mut Shell, refine: bool, prop: Option<Proposal>, reply: &Result<Value, String>) {
    if ok(reply) {
        let text = if refine { "Harness refine saved" } else { "Memory saved" };
        set_notice(shell, text, Some(SAVED_SECS));
        return;
    }
    if let Some(p) = prop {
        // `forgetResolvedMemoryProposal`, then the card comes back at the end.
        let session = shell.active.clone().unwrap_or_default();
        let resolved = d::resolved_with(shell.local(RESOLVED), &session, &p.id, false);
        shell.local.insert(RESOLVED.into(), resolved);
        let mut list = d::proposals_of(shell.local(MEMORY_PROPOSALS));
        if !list.iter().any(|x| x.id == p.id) {
            list.push(p);
            set(shell, MEMORY_PROPOSALS, d::proposals_json(&list));
        }
    }
    let text = if refine { "Refine save failed" } else { "Memory save failed" };
    set_notice(shell, text, None);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shell() -> Shell {
        let mut s = Shell { active: Some("s1".into()), now: 100.0, ..Shell::default() };
        sync(&mut s);
        s
    }

    fn frame(kind: &str, data: Value) -> Value {
        json!({ "kind": kind, "data": data })
    }

    fn notice(s: &Shell) -> Option<&str> {
        d::notice_text(s.local(DISTILL_NOTICE))
    }

    #[test]
    fn wiki_prepared_shows_the_row_or_the_auto_notice() {
        let mut s = shell();
        on_frame(&mut s, &frame("wiki_prepared", json!({ "pages": [] })));
        assert!(s.local(WIKI_PREPARED).is_none());
        on_frame(&mut s, &frame("wiki_prepared", json!({ "pages": [{ "kind": "decision" }] })));
        assert_eq!(d::wiki_pages(s.local(WIKI_PREPARED)).map(Vec::len), Some(1));
        on_frame(&mut s, &frame("wiki_prepared", json!({ "pages": [{}, {}], "auto_ingested": true })));
        assert_eq!(notice(&s), Some("Wiki: 2 pages auto-ingested (local orchestration)"));
        assert_eq!(s.local(DISTILL_NOTICE).unwrap()["until"], json!(108.0));
    }

    #[test]
    fn proposals_dedupe_and_skip_resolved_and_blank() {
        let mut s = shell();
        on_frame(&mut s, &frame("memory_propose", json!({ "id": "m1", "text": "  use uv  " })));
        on_frame(&mut s, &frame("memory_propose", json!({ "id": "m1", "text": "again" })));
        on_frame(&mut s, &frame("memory_propose", json!({ "id": "m2", "text": "   " })));
        on_frame(&mut s, &frame("refine_propose", json!({ "id": "r1", "text": "rule", "category": "style" })));
        let list = d::proposals_of(s.local(MEMORY_PROPOSALS));
        assert_eq!(list.len(), 2);
        assert_eq!((list[0].text.as_str(), list[0].category.as_str()), ("use uv", "general"));
        assert_eq!(list[1].refine, Some(("memory".into(), "global".into())));
        s.local.insert(RESOLVED.into(), d::resolved_with(None, "s1", "m3", true));
        on_frame(&mut s, &frame("memory_propose", json!({ "id": "m3", "text": "x" })));
        assert_eq!(d::proposals_of(s.local(MEMORY_PROPOSALS)).len(), 2);
    }

    #[test]
    fn distilled_notice_only_for_proposals_and_clears_after_8_s() {
        let mut s = shell();
        on_frame(&mut s, &frame("distilled", json!({ "skill": { "status": "skipped" }, "rules": { "proposed": [] } })));
        assert_eq!(notice(&s), None);
        on_frame(&mut s, &frame("distilled", json!({ "skill": { "status": "proposed", "name": "fmt" }, "rules": { "proposed": [1, 2] } })));
        assert_eq!(notice(&s), Some("Self-learning: proposed 1 skill (\"fmt\"), proposed 2 rules"));
        s.now = 107.9;
        assert!(!sync(&mut s));
        s.now = 108.0;
        assert!(sync(&mut s));
        assert_eq!(notice(&s), None);
    }

    #[test]
    fn session_switch_clears_the_keys() {
        let mut s = shell();
        on_frame(&mut s, &frame("memory_propose", json!({ "id": "m1", "text": "a" })));
        on_frame(&mut s, &frame("wiki_prepared", json!({ "pages": [{}] })));
        assert!(!sync(&mut s));
        s.active = Some("s2".into());
        assert!(sync(&mut s));
        assert!(s.local(MEMORY_PROPOSALS).is_none() && s.local(WIKI_PREPARED).is_none());
    }

    #[test]
    fn stored_seed_loads_once() {
        let mut s = Shell { active: Some("s1".into()), ..Shell::default() };
        s.local.insert("storage:composer.distill_notice".into(), json!("Self-learning: proposed 1 rule"));
        s.local.insert("storage:composer.memory_proposals".into(), json!([{ "id": "m1", "text": "a" }]));
        assert!(sync(&mut s));
        assert_eq!(notice(&s), Some("Self-learning: proposed 1 rule"));
        s.local.remove(DISTILL_NOTICE);
        assert!(!sync(&mut s));
        assert_eq!(notice(&s), None);
    }

    /// Records one press in flight and its reply.
    fn press(s: &mut Shell, path: &str, id: &str, record: Value, reply: Result<Value, String>) -> String {
        let key = d::post_key(path, id);
        let mut map = s.local(INFLIGHT).cloned().unwrap_or_else(|| json!({}));
        map[&key] = record;
        s.local.insert(INFLIGHT.into(), map);
        s.posts.insert(key.clone(), reply);
        key
    }

    #[test]
    fn save_reply_notice_and_failure_brings_the_card_back() {
        let mut s = shell();
        let p = json!({ "id": "m1", "text": "a", "category": "general" });
        s.local.insert(RESOLVED.into(), d::resolved_with(None, "s1", "m1", true));
        press(&mut s, d::MEMORY_ACCEPT, "m1", p, Ok(json!({ "ok": false, "error": "x" })));
        assert!(sync(&mut s));
        assert_eq!(notice(&s), Some("Memory save failed"));
        assert_eq!(d::proposals_of(s.local(MEMORY_PROPOSALS)).len(), 1);
        assert!(!d::is_resolved(s.local(RESOLVED), "s1", "m1"));
        press(&mut s, d::REFINE_ACCEPT, "r1", json!({ "id": "r1", "text": "b" }), Ok(json!({ "ok": true })));
        sync(&mut s);
        assert_eq!(notice(&s), Some("Harness refine saved"));
        assert_eq!(s.local(DISTILL_NOTICE).unwrap()["until"], json!(104.0));
        press(&mut s, d::WIKI_INGEST, "1", json!([{}]), Ok(json!({ "ok": true, "ingested": 1 })));
        sync(&mut s);
        assert_eq!(notice(&s), Some("Wiki: 1 page ingested"));
        let key = press(&mut s, d::MEMORY_DISMISS, "m2", Value::Null, Err("HTTP 500".into()));
        assert!(sync(&mut s));
        assert!(s.posted(&key).is_none());
        assert_eq!(s.local(INFLIGHT), Some(&json!({})));
    }

    #[test]
    fn two_saves_in_flight_each_bring_back_their_own_card() {
        let mut s = shell();
        let a = press(&mut s, d::MEMORY_ACCEPT, "m1", json!({ "id": "m1", "text": "first" }), Ok(json!({ "ok": true })));
        let b = press(&mut s, d::MEMORY_ACCEPT, "m2", json!({ "id": "m2", "text": "second" }), Err("HTTP 500".into()));
        assert_ne!(a, b);
        assert_eq!(d::route(&a), d::MEMORY_ACCEPT);
        sync(&mut s);
        let list = d::proposals_of(s.local(MEMORY_PROPOSALS));
        assert_eq!(list.iter().map(|p| p.id.as_str()).collect::<Vec<_>>(), ["m2"]);
    }
}
