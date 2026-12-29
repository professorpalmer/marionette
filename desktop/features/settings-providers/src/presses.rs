//! The queue of the page's requests.
//!
//! React keeps each press in its own closure: it awaits its requests in turn, and each reply goes
//! to the press that sent it. The shell keeps one reply for each path. So each press is a record
//! in [`PRESSES`], a path carries the request of one press at a time, and a press sends its next
//! request only after the reply of the last one. [`advance`] runs at each press and at each poll
//! of the app, also while Settings is closed.
//!
//! A record is a JSON object:
//! - `group`: the part of the page that takes the replies (`list`, `details`, `pools`, `bedrock`
//!   or `platform`).
//! - `id`: the row or entry that shows the press as busy.
//! - `steps`: the requests that are left, `[{path, body}]`. The first one is the current one.
//! - `sent`: true while the first step is in flight.
//! - `quiet`: true when the page that sent the press is gone. React ignores the results of such a
//!   press, but its requests and its `harness-config-changed` go on.
//! - the fields of the group (`kind`, `done`, ...).

use crate::{groups, list, modal};
use marionette_ui::{Action, Shell, ShellHost};
use serde_json::{Value, json};
use std::collections::HashSet;

/// `shell.local` key: the presses, the oldest first.
const PRESSES: &str = "accounts.presses";

fn s_of<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or("")
}

fn presses(shell: &Shell) -> &[Value] {
    shell.local(PRESSES).and_then(Value::as_array).map(Vec::as_slice).unwrap_or(&[])
}

fn store<S: ShellHost>(s: &mut S, list: Vec<Value>) {
    s.act(Action::Local(PRESSES.into(), Value::Array(list)));
}

/// The path of the current request of press `p`.
pub fn path_of(p: &Value) -> &str {
    s_of(&p["steps"][0], "path")
}

pub fn is_quiet(p: &Value) -> bool {
    p.get("quiet").and_then(Value::as_bool).unwrap_or(false)
}

/// The ids of the presses of `group` that this mount of the page waits for.
pub fn busy_ids<'a>(shell: &'a Shell, group: &str) -> HashSet<&'a str> {
    presses(shell).iter().filter(|p| s_of(p, "group") == group && !is_quiet(p)).map(|p| s_of(p, "id")).collect()
}

/// Is a press waiting for the reply of `path`?
pub fn uses(shell: &Shell, path: &str) -> bool {
    presses(shell).iter().any(|p| p["sent"] == true && path_of(p) == path)
}

/// Adds a press with its requests, and sends the first one when its path is free.
pub fn start<S: ShellHost>(s: &mut S, mut press: Value, steps: Vec<(&str, Value)>) {
    if steps.is_empty() {
        return;
    }
    press["steps"] = steps.into_iter().map(|(path, body)| json!({ "path": path, "body": body })).collect();
    press["sent"] = json!(false);
    let mut list = presses(s.shell()).to_vec();
    list.push(press);
    store(s, list);
    advance(s);
}

/// Gives each reply that came to its press, and sends each request whose path is free. Returns
/// true when it changed the state.
pub fn advance<S: ShellHost>(s: &mut S) -> bool {
    let mut moved = false;
    // A run without a worker thread has the reply at once, so go on until nothing moves. Each
    // pass sends or ends one step, so the loop ends.
    while advance_one(s) {
        moved = true;
    }
    moved
}

fn advance_one<S: ShellHost>(s: &mut S) -> bool {
    let shell = s.shell();
    // The paths of the presses before this one: a later press waits behind them. A request that is
    // out keeps its path until its press took the reply.
    let sent = presses(shell).iter().filter(|p| p["sent"] == true).map(path_of);
    let mut held: HashSet<&str> = list::flow_poll_path(shell).into_iter().chain(sent).collect();
    let mut found = None;
    for (i, p) in presses(shell).iter().enumerate() {
        let path = path_of(p);
        let flying = shell.is_posting(path);
        if p["sent"] == true {
            if let Some(r) = shell.posted(path) {
                found = Some((i, Some(r.clone())));
                break;
            }
            if !flying {
                // Another part of the app dropped the reply: the result is not known.
                found = Some((i, Some(Err("The action failed.".to_owned()))));
                break;
            }
        } else if !flying && !held.contains(path) {
            found = Some((i, None));
            break;
        }
        held.insert(path);
    }
    match found {
        Some((i, Some(r))) => take(s, i, &r),
        Some((i, None)) => send(s, i),
        None => return false,
    }
    true
}

fn send<S: ShellHost>(s: &mut S, i: usize) {
    let mut list = presses(s.shell()).to_vec();
    let Some(p) = list.get_mut(i) else { return };
    let path = path_of(p).to_owned();
    // The body can hold a key: it leaves the state when it goes out.
    let body = p["steps"][0]["body"].take();
    p["sent"] = json!(true);
    store(s, list);
    s.act(Action::ForgetPost(path.clone()));
    s.act(Action::Post { path, body });
}

/// Gives reply `r` to press `i`. The press goes on with its next request when its group says so.
fn take<S: ShellHost>(s: &mut S, i: usize, r: &Result<Value, String>) {
    let mut list = presses(s.shell()).to_vec();
    if i >= list.len() {
        return;
    }
    let mut p = list.remove(i);
    store(s, list);
    let go_on = match s_of(&p, "group") {
        "details" => modal::settled(s, &p, r),
        "pools" => groups::pools_settled(s, &p, r),
        "bedrock" => groups::bedrock_settled(s, &p, r),
        "platform" => groups::platform_settled(s, &p, r),
        _ => list::settled(s, &p, r),
    };
    let rest: Vec<Value> = p["steps"].as_array().map(|a| a.iter().skip(1).cloned().collect()).unwrap_or_default();
    if go_on && !rest.is_empty() {
        p["steps"] = Value::Array(rest);
        p["sent"] = json!(false);
        let mut list = presses(s.shell()).to_vec();
        list.insert(i.min(list.len()), p);
        store(s, list);
    }
}

/// Is the current request of press `p` its last one?
pub fn is_last(p: &Value) -> bool {
    p["steps"].as_array().is_none_or(|a| a.len() <= 1)
}

/// React `changed()`: `harness-config-changed`. `AccountsList` then loads its rows again, so the
/// rows of the earlier checks go.
pub fn changed<S: ShellHost>(s: &mut S) {
    list::drop_rows(s);
    s.act(Action::Command("config-changed".into()));
}

/// The page that sent the presses is gone: their results show nowhere.
pub fn quiet_all<S: ShellHost>(s: &mut S) {
    let mut list = presses(s.shell()).to_vec();
    if list.is_empty() {
        return;
    }
    for p in &mut list {
        p["quiet"] = json!(true);
    }
    store(s, list);
}

#[cfg(test)]
pub mod fake {
    use super::*;
    use std::collections::HashMap;

    /// A host that treats posts as the app does: a post drops the last reply of its path and is in
    /// flight until [`Fake::reply`].
    #[derive(Default)]
    pub struct Fake {
        pub shell: Shell,
        pub fields: HashMap<String, rune::TextEdit>,
        pub opened: Vec<String>,
        pub posted: Vec<(String, Value)>,
        pub commands: Vec<String>,
    }

    impl Fake {
        /// The reply of the request to `path` comes, then the app polls.
        pub fn reply(&mut self, path: &str, r: Result<Value, String>) {
            assert!(self.shell.is_posting(path), "no request to {path} is in flight");
            self.shell.store_post(path.into(), r);
            crate::sync(self);
        }

        pub fn paths(&self) -> Vec<&str> {
            self.posted.iter().map(|(p, _)| p.as_str()).collect()
        }

        pub fn typed(&self, key: &str) -> String {
            crate::parts::field_text(self, key)
        }
    }

    impl ShellHost for Fake {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                Action::OpenUrl(u) => self.opened.push(u),
                Action::Command(c) => self.commands.push(c),
                Action::ForgetPost(path) => {
                    self.shell.posts.remove(&path);
                }
                Action::Post { path, body } => {
                    self.shell.posts.remove(&path);
                    self.shell.posting.insert(path.clone());
                    self.posted.push((path, body));
                }
                Action::PostOnly { path, body } => self.posted.push((path, body)),
                _ => {}
            }
        }
        fn field(&self, key: &str) -> Option<&rune::TextEdit> {
            self.fields.get(key)
        }
        fn field_mut(&mut self, key: &str) -> &mut rune::TextEdit {
            self.fields.entry(key.to_owned()).or_insert_with(|| rune::TextEdit::new(""))
        }
    }
}
