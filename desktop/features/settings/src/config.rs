//! The config posts of the Settings pages and their `config-changed` command.
//!
//! React sends `harness-config-changed` (or `harness-accounts-changed`) after each settings save
//! that works, also when the page closed while the save ran (`GeneralSettingsPage.tsx`
//! `update`, `ModelsSettingsPage.tsx` `toggle`, `LocalModelsSettingsPage.tsx` `submit`,
//! `AccountsList` `changed()`). A page view runs only while it shows, so a page puts each such
//! post in the list [`POSTS`] of `shell.local`, and [`sync`] (which runs on each poll of the app,
//! open or closed) follows it.
//!
//! The shell keeps one reply for each path, and the app takes all its events before a sync. So two
//! posts to one path in flight at the same time give one reply that sync can see. For that
//! reason one path has one post in flight at a time: a later post to that path waits in the list
//! until the reply of the earlier post comes. Each reply then gets its own check.
//!
//! An entry is a JSON object:
//! - `path`: the post path.
//! - `body`: the body of a post that waits, or null when the post went out (`sent`).
//! - `sent`: true when the post is in flight.
//! - `need`: when the reply sends `config-changed`. Null: never. `{"ok": true}`: a reply that
//!   works. `eq: [field, value]`: also that field of the reply has that value. `keys: [...]`:
//!   also the reply has each of these fields.
//! - `after`: other paths of the same press. The check waits until none of them is in flight
//!   (React `await`s them before `changed()`).
//! - `undo`: `[key, field, value]`, or absent. When the post fails, `shell.local[key][field]` gets
//!   `value` (the `catch` of a switch that changes at once). The entry holds it, so a later post to
//!   the same path cannot hide the failure. When a later entry with the same key and field waits,
//!   that entry takes the value and nothing changes yet.

use marionette_ui::{Action, Shell, ShellHost};
use serde_json::{Value, json};
use std::collections::HashSet;

/// The `shell.local` key of the list. A page crate cannot depend on this crate, so each page
/// keeps a copy of this key and of [`push`] (search for `settings.config_posts`).
pub const POSTS: &str = "settings.config_posts";

/// Adds a post to the list: posts it now when no earlier entry has the same path, else it waits.
/// The page crates have a copy of this function.
pub fn push<S: ShellHost>(s: &mut S, path: &str, body: Value, need: Value, after: &[&str]) {
    let mut list = s.shell().local(POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
    let waits = list.iter().any(|e| e["path"] == path);
    if !waits {
        s.act(Action::Post { path: path.into(), body: body.clone() });
    }
    list.push(json!({ "path": path, "body": if waits { body } else { Value::Null }, "sent": !waits, "need": need, "after": after }));
    s.act(Action::Local(POSTS.into(), Value::Array(list)));
}

/// Does reply `r` meet `need`?
fn meets(need: &Value, r: &Result<Value, String>) -> bool {
    let Ok(v) = r else { return false };
    if need.get("ok").and_then(Value::as_bool) != Some(true) {
        return false;
    }
    if let Some([field, value]) = need.get("eq").and_then(Value::as_array).map(Vec::as_slice)
        && v.get(field.as_str().unwrap_or("")) != Some(value)
    {
        return false;
    }
    let keys = need.get("keys").and_then(Value::as_array).map(Vec::as_slice).unwrap_or(&[]);
    keys.iter().all(|k| v.get(k.as_str().unwrap_or("")).is_some())
}

/// Is the check of sent entry `e` due? Its post and each `after` post are done.
fn settled(sh: &Shell, e: &Value) -> bool {
    let path = e["path"].as_str().unwrap_or("");
    let after = e["after"].as_array().map(Vec::as_slice).unwrap_or(&[]);
    !sh.is_posting(path) && after.iter().filter_map(Value::as_str).all(|p| !sh.is_posting(p))
}

/// Puts back the value of a failed post (`undo` of its entry).
fn undo<S: ShellHost>(s: &mut S, u: &Value) {
    let Some([key, field, value]) = u.as_array().map(Vec::as_slice) else { return };
    let (Some(key), Some(field)) = (key.as_str(), field.as_str()) else { return };
    let mut map = s.shell().local(key).and_then(Value::as_object).cloned().unwrap_or_default();
    map.insert(field.to_owned(), value.clone());
    s.act(Action::Local(key.to_owned(), Value::Object(map)));
}

/// Runs each poll of the app. Posts the entries that wait, checks each reply that came, and sends
/// `config-changed` once when one or more replies meet their `need`. Returns true when it changed
/// the state.
pub fn sync<S: ShellHost>(s: &mut S) -> bool {
    let Some(list) = s.shell().local(POSTS).and_then(Value::as_array).filter(|l| !l.is_empty()).cloned() else { return false };
    let mut keep = Vec::new();
    // The paths with an entry that stays: a later entry of the same path waits behind it.
    let mut held: HashSet<String> = HashSet::new();
    let mut posts = Vec::new();
    let mut undone: Vec<Value> = Vec::new();
    let mut changed = false;
    let mut tell = false;
    for mut e in list {
        let path = e["path"].as_str().unwrap_or("").to_owned();
        if held.contains(&path) {
            keep.push(e);
            continue;
        }
        if e["sent"] != true {
            posts.push((path.clone(), e["body"].take()));
            e["sent"] = json!(true);
            changed = true;
        } else if settled(s.shell(), &e) {
            // No reply: a page forgot it. Its result is not known, so it sends nothing.
            if let Some(r) = s.shell().posted(&path) {
                tell |= meets(&e["need"], r);
                if r.is_err() {
                    undone.push(e["undo"].take());
                }
            }
            changed = true;
            continue;
        }
        held.insert(path);
        keep.push(e);
    }
    // A later post of the same field that still waits takes over the value to put back.
    undone.retain(|u| {
        let later = keep.iter_mut().find(|e| u.is_array() && e["undo"][0] == u[0] && e["undo"][1] == u[1]);
        later.map(|e| e["undo"] = u.clone()).is_none()
    });
    if changed {
        s.act(Action::Local(POSTS.into(), Value::Array(keep)));
    }
    for u in &undone {
        undo(s, u);
    }
    for (path, body) in posts {
        s.act(Action::Post { path, body });
    }
    if tell {
        s.act(Action::Command("config-changed".into()));
    }
    changed
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    #[derive(Default)]
    pub(crate) struct H {
        pub(crate) shell: Shell,
        commands: Vec<String>,
        sent: Vec<Value>,
        field: rune::TextEdit,
    }
    impl ShellHost for H {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, a: Action) {
            match a {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                // As the app: a post drops the last reply of its path and is in flight.
                Action::Post { path, body } => {
                    self.shell.posts.remove(&path);
                    self.shell.posting.insert(path);
                    self.sent.push(body);
                }
                Action::Command(c) => self.commands.push(c),
                Action::ForgetPost(path) => {
                    self.shell.posts.remove(&path);
                }
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.field
        }
    }

    fn ok() -> Value {
        json!({ "ok": true })
    }

    fn reply(h: &mut H, path: &str, r: Result<Value, String>) {
        h.shell.store_post(path.into(), r);
    }

    /// A save that works sends `config-changed` once. A failed save sends nothing.
    #[test]
    fn a_reply_that_works_sends_once() {
        let mut h = H::default();
        push(&mut h, "/api/settings", json!({ "a": 1 }), ok(), &[]);
        assert_eq!(h.sent, [json!({ "a": 1 })]);
        assert!(!sync(&mut h), "in flight");
        reply(&mut h, "/api/settings", Ok(json!({})));
        assert!(sync(&mut h));
        assert!(!sync(&mut h));
        assert_eq!(h.commands, ["config-changed"]);
        push(&mut h, "/api/settings", json!({ "a": 2 }), ok(), &[]);
        reply(&mut h, "/api/settings", Err("/api/settings: HTTP 400: bad".into()));
        sync(&mut h);
        assert_eq!(h.commands.len(), 1);
        assert!(h.shell.local(POSTS).and_then(Value::as_array).is_some_and(Vec::is_empty));
    }

    /// Two quick posts to one path: the second waits for the first reply, so each reply gets its
    /// own check. The first works and the second fails: one `config-changed`.
    #[test]
    fn a_second_post_to_a_path_waits_for_the_first_reply() {
        let mut h = H::default();
        push(&mut h, "/api/models/toggle", json!({ "spec": "a" }), ok(), &[]);
        push(&mut h, "/api/models/toggle", json!({ "spec": "b" }), ok(), &[]);
        assert_eq!(h.sent.len(), 1, "b waits");
        reply(&mut h, "/api/models/toggle", Ok(json!({ "ok": true })));
        assert!(sync(&mut h));
        assert_eq!(h.commands, ["config-changed"]);
        assert_eq!(h.sent, [json!({ "spec": "a" }), json!({ "spec": "b" })], "b goes out after the reply of a");
        reply(&mut h, "/api/models/toggle", Err("/api/models/toggle: HTTP 500: no".into()));
        sync(&mut h);
        assert_eq!(h.commands, ["config-changed"]);
        // Other paths do not wait.
        push(&mut h, "/api/settings", json!({}), ok(), &[]);
        push(&mut h, "/api/models/toggle", json!({ "spec": "c" }), ok(), &[]);
        assert_eq!(h.sent.len(), 4);
    }

    /// The first of two quick switches fails while the second one waits: the first goes back, the
    /// second keeps its new value.
    #[test]
    fn a_failed_post_undoes_only_its_own_change() {
        let mut h = H::default();
        let path = "/api/models/toggle";
        h.shell.local.insert("on".into(), json!({ "a": true, "b": true }));
        push(&mut h, path, json!({ "spec": "a" }), ok(), &[]);
        push(&mut h, path, json!({ "spec": "b" }), ok(), &[]);
        let mut list = h.shell.local[POSTS].clone();
        list[0]["undo"] = json!(["on", "a", false]);
        list[1]["undo"] = json!(["on", "b", false]);
        h.shell.local.insert(POSTS.into(), list);
        reply(&mut h, path, Err("/api/models/toggle: HTTP 500: no".into()));
        sync(&mut h);
        assert_eq!(h.sent.len(), 2, "b goes out");
        assert_eq!(h.shell.local["on"], json!({ "a": false, "b": true }));
        reply(&mut h, path, Ok(json!({ "ok": true })));
        sync(&mut h);
        assert_eq!(h.shell.local["on"], json!({ "a": false, "b": true }));
    }

    /// Off, then on again, and both fail: the switch shows the value before the first press.
    #[test]
    fn two_failed_posts_of_one_switch_give_the_first_value() {
        let mut h = H::default();
        let path = "/api/models/toggle";
        h.shell.local.insert("on".into(), json!({ "a": true }));
        push(&mut h, path, json!({ "on": false }), ok(), &[]);
        push(&mut h, path, json!({ "on": true }), ok(), &[]);
        let mut list = h.shell.local[POSTS].clone();
        list[0]["undo"] = json!(["on", "a", true]);
        list[1]["undo"] = json!(["on", "a", false]);
        h.shell.local.insert(POSTS.into(), list);
        for _ in 0..2 {
            reply(&mut h, path, Err("/api/models/toggle: HTTP 500: no".into()));
            sync(&mut h);
        }
        assert_eq!(h.shell.local["on"], json!({ "a": true }));
    }

    /// `need` reads fields of the reply. A null `need` only orders the posts.
    #[test]
    fn need_reads_the_reply() {
        let done = json!({ "ok": true, "eq": ["status", "done"] });
        assert!(meets(&done, &Ok(json!({ "status": "done" }))));
        assert!(!meets(&done, &Ok(json!({ "status": "error" }))));
        let snap = json!({ "ok": true, "keys": ["managed", "catalog"] });
        assert!(meets(&snap, &Ok(json!({ "managed": {}, "catalog": {} }))));
        assert!(!meets(&snap, &Ok(json!({ "vendor": "x", "models": [] }))));
        assert!(!meets(&Value::Null, &Ok(json!({}))));
        assert!(!meets(&json!({ "ok": true }), &Err("x".into())));
    }

    /// The check waits for the other posts of the press (`after`).
    #[test]
    fn the_check_waits_for_the_after_posts() {
        let mut h = H::default();
        h.act(Action::Post { path: "/api/status".into(), body: json!({}) });
        push(&mut h, "/api/logout", json!({}), ok(), &["/api/status"]);
        reply(&mut h, "/api/logout", Ok(json!({})));
        sync(&mut h);
        assert!(h.commands.is_empty());
        reply(&mut h, "/api/status", Ok(json!({})));
        sync(&mut h);
        assert_eq!(h.commands, ["config-changed"]);
    }

    /// A reply that a page forgot sends nothing and frees the path.
    #[test]
    fn a_forgotten_reply_frees_the_path() {
        let mut h = H::default();
        push(&mut h, "/api/settings", json!({}), ok(), &[]);
        h.shell.posting.remove("/api/settings");
        assert!(sync(&mut h));
        assert!(h.commands.is_empty());
        push(&mut h, "/api/settings", json!({}), ok(), &[]);
        assert_eq!(h.sent.len(), 2);
    }
}
