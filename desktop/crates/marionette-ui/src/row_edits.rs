//! An archive, a delete and a rename show in each session list at the press, before the backend
//! answers (React `patchSessionArchivedInCaches`, `purgeSessionFromRootCaches`,
//! `patchSessionTitleInCaches`). A list read that began before the change does not bring the old
//! row back (React `sessionListGeneration`), and a post that failed gives the old lists back.
//! In the same way, a list read that began before a session was made does not take its row away.

use serde_json::{Value, json};

use crate::shell::{SessionInfo, Shell};

pub const ARCHIVE: &str = "/api/sessions/archive";
pub const DELETE: &str = "/api/sessions/delete";
pub const RENAME: &str = "/api/sessions/rename";

/// `path` without its query. A post can name its chat there, to get its own reply.
pub fn route(path: &str) -> &str {
    path.split_once('?').map_or(path, |(route, _)| route)
}

/// How long a change that worked stays on the lists that come in: longer than a slow list read.
const KEEP_SECS: f64 = 15.0;

#[derive(Clone, Debug, PartialEq)]
enum Change {
    Archived(bool),
    Deleted,
    Title(String),
    /// The backend made it. The lists of its folder get this row when it is missing.
    Created(Box<Created>),
}

#[derive(Clone, Debug, PartialEq)]
struct Created {
    row: Value,
    /// The path of the list of its folder, when the rail has one.
    list: Option<String>,
}

/// One change of a session row.
#[derive(Clone, Debug)]
pub struct RowEdit {
    path: String,
    id: String,
    change: Change,
    /// The time when it ends. None while the post runs.
    until: Option<f64>,
    /// The lists as they were, for a post that fails.
    lists: Vec<(String, Value)>,
    sessions: Vec<SessionInfo>,
}

impl RowEdit {
    fn of(path: &str, body: &Value) -> Option<Self> {
        let id = body["session"].as_str().or_else(|| body["id"].as_str())?;
        let change = match route(path) {
            ARCHIVE => Change::Archived(body["archived"].as_bool()?),
            DELETE => Change::Deleted,
            RENAME => Change::Title(body["title"].as_str()?.to_owned()),
            _ => return None,
        };
        Some(Self { path: path.into(), id: id.into(), change, until: None, lists: Vec::new(), sessions: Vec::new() })
    }

    fn apply(&self, path: &str, rows: &mut Vec<Value>) {
        if self.change == Change::Deleted {
            let id = if is_search(path) { "session_id" } else { "id" };
            return rows.retain(|r| r[id] != self.id.as_str());
        }
        if let Change::Created(c) = &self.change {
            if c.list.as_deref() == Some(path) && !rows.iter().any(|r| r["id"] == self.id.as_str()) {
                rows.insert(0, c.row.clone());
            }
            return;
        }
        // A search hit holds the row of its session.
        let rows = rows.iter_mut().filter_map(|r| if is_search(path) { r.get_mut("session") } else { Some(r) });
        for r in rows.filter(|r| r["id"] == self.id.as_str()) {
            match &self.change {
                Change::Archived(on) => r["archived"] = json!(on),
                // The user typed it, so it shows as it is.
                Change::Title(t) => (r["title"], r["title_user"]) = (json!(t), json!(true)),
                Change::Deleted | Change::Created(_) => {}
            }
        }
    }
}

/// `GET /api/sessions?...`: a list of session rows, or a search reply. An export is none.
fn is_list(path: &str) -> bool {
    path == "/api/sessions" || path.starts_with("/api/sessions?") || is_search(path)
}

fn is_search(path: &str) -> bool {
    path.starts_with("/api/sessions/search?")
}

fn rows_of(list: &mut Value) -> Option<&mut Vec<Value>> {
    if list.is_array() { list.as_array_mut() } else { list.get_mut("sessions")?.as_array_mut() }
}

/// Gives `rows` the row `is` as it was in `was`.
fn put_back<T: Clone>(rows: &mut Vec<T>, was: &[T], is: impl Fn(&T) -> bool) {
    let Some(at) = was.iter().position(&is) else { return };
    match rows.iter().position(&is) {
        Some(i) => rows[i] = was[at].clone(),
        None => rows.insert(at.min(rows.len()), was[at].clone()),
    }
}

impl Shell {
    /// The press of an archive, a delete or a rename: each list shows it now.
    pub fn edit_row(&mut self, path: &str, body: &Value) {
        let Some(mut edit) = RowEdit::of(path, body) else { return };
        edit.sessions = self.sessions.clone();
        for (p, list) in self.get.iter_mut().filter(|(p, _)| is_list(p)) {
            edit.lists.push((p.clone(), list.clone()));
            rows_of(list).into_iter().for_each(|rows| edit.apply(p, rows));
        }
        self.row_edits.push(edit);
        let rows = std::mem::take(&mut self.sessions);
        self.sessions = self.edited_sessions(rows);
    }

    /// The backend made the session of `row`. Its folder list (`list`) and the list of the app hold
    /// it from now on, also when a read that began earlier comes in later.
    pub fn session_created(&mut self, row: &Value, list: Option<String>) {
        let Some(id) = row["id"].as_str() else { return };
        let change = Change::Created(Box::new(Created { row: row.clone(), list }));
        self.row_edits.push(RowEdit {
            path: String::new(),
            id: id.into(),
            change,
            until: Some(self.now + KEEP_SECS),
            lists: Vec::new(),
            sessions: Vec::new(),
        });
    }

    /// The oldest running post to `path`. The replies come in the order of the posts.
    fn running_edit(&self, path: &str) -> Option<usize> {
        self.row_edits.iter().position(|e| e.path == path && e.until.is_none())
    }

    /// The reply of the oldest running post to `path`.
    pub(crate) fn settle_row_edit(&mut self, path: &str, ok: bool) {
        let Some(at) = self.running_edit(path) else { return };
        if ok {
            let edit = &mut self.row_edits[at];
            edit.until = Some(self.now + KEEP_SECS);
            (edit.lists, edit.sessions) = (Vec::new(), Vec::new());
            return;
        }
        let mut old = self.row_edits.remove(at);
        // The later changes that still run saved their lists with this one in them.
        for next in self.row_edits[at..].iter_mut().filter(|e| e.until.is_none()) {
            for (p, list) in &mut next.lists {
                let was = old.lists.iter_mut().find(|(q, _)| q == p).and_then(|(_, l)| rows_of(l));
                if let (Some(rows), Some(was)) = (rows_of(list), was) {
                    let key = if is_search(p) { "session_id" } else { "id" };
                    put_back(rows, was, |r| r[key] == old.id.as_str());
                }
            }
            put_back(&mut next.sessions, &old.sessions, |r| r.id == old.id);
        }
        for (p, mut list) in old.lists {
            self.edit_list(&p, &mut list);
            self.get.insert(p, list);
        }
        self.sessions = self.edited_sessions(old.sessions);
    }

    /// A list that came in, with the changes that it can miss.
    pub(crate) fn edit_list(&mut self, path: &str, list: &mut Value) {
        let now = self.now;
        self.row_edits.retain(|e| e.until.is_none_or(|t| now < t));
        if !is_list(path) {
            return;
        }
        if let Some(rows) = rows_of(list) {
            self.row_edits.iter().for_each(|e| e.apply(path, rows));
        }
    }

    /// The session list of the app with the changes that it can miss.
    pub fn edited_sessions(&mut self, mut rows: Vec<SessionInfo>) -> Vec<SessionInfo> {
        let now = self.now;
        for e in self.row_edits.iter().filter(|e| e.until.is_none_or(|t| now < t)) {
            if let Change::Created(c) = &e.change
                && !rows.iter().any(|r| r.id == e.id)
            {
                rows.splice(0..0, SessionInfo::from_api(&c.row));
            }
        }
        rows.into_iter()
            .filter_map(|x| {
                let mut raw = json!([x.raw]);
                self.edit_list("/api/sessions", &mut raw);
                let info = SessionInfo::from_api(raw.get(0)?)?;
                Some(SessionInfo { busy: x.busy, ..info })
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const LIST: &str = "/api/sessions?repo=%2Fw";

    fn rows() -> Value {
        json!([{"id": "a", "title": "A", "repo": "/w"}, {"id": "b", "title": "B", "repo": "/w"}])
    }

    fn shell() -> Shell {
        let mut s = Shell { now: 100.0, ..Shell::default() };
        s.store_get(LIST.into(), Ok(rows()));
        s.sessions = rows().as_array().unwrap().iter().filter_map(SessionInfo::from_api).collect();
        s.sessions[1].busy = true;
        s
    }

    #[test]
    fn a_change_shows_at_the_press_and_a_late_list_does_not_undo_it() {
        let mut s = shell();
        s.edit_row(ARCHIVE, &json!({"session": "a", "archived": true}));
        s.edit_row(RENAME, &json!({"session": "b", "title": "New"}));
        let shown = |s: &Shell| {
            let l = s.get(LIST).unwrap();
            assert_eq!((l[0]["archived"].as_bool(), l[1]["title"].as_str()), (Some(true), Some("New")));
            assert_eq!((s.sessions[0].raw["archived"].as_bool(), s.sessions[1].title.as_str(), s.sessions[1].busy), (Some(true), "New", true));
        };
        shown(&s);
        s.store_get(LIST.into(), Ok(rows()));
        shown(&s);
        s.store_post(ARCHIVE.into(), Ok(json!({"ok": true})));
        s.store_post(RENAME.into(), Ok(json!({"ok": true})));
        s.now += 5.0;
        s.store_get(LIST.into(), Ok(rows()));
        shown(&s);
        // Later the backend alone decides.
        s.now += KEEP_SECS;
        s.store_get(LIST.into(), Ok(rows()));
        assert_eq!(s.get(LIST), Some(&rows()));
    }

    #[test]
    fn a_list_from_before_the_create_keeps_the_new_row() {
        let mut s = shell();
        let new = json!({"id": "n", "title": "New session", "repo": "/w", "active": true});
        s.session_created(&new, Some(LIST.into()));
        let ids = |s: &Shell, path: &str| s.get(path).unwrap().as_array().unwrap().iter().map(|r| r["id"].as_str().unwrap().to_owned()).collect::<Vec<_>>();
        let old = || rows().as_array().unwrap().iter().filter_map(SessionInfo::from_api).collect::<Vec<_>>();
        s.store_get(LIST.into(), Ok(rows()));
        assert_eq!(ids(&s, LIST), ["n", "a", "b"]);
        assert_eq!(s.edited_sessions(old()).iter().map(|r| r.id.as_str()).collect::<Vec<_>>(), ["n", "a", "b"]);
        // The list of another folder does not get it, and a newer list has it one time.
        s.store_get("/api/sessions?repo=%2Fx".into(), Ok(rows()));
        assert_eq!(ids(&s, "/api/sessions?repo=%2Fx"), ["a", "b"]);
        s.store_get(LIST.into(), Ok(json!([{"id": "a"}, {"id": "n", "title": "Named"}])));
        assert_eq!(ids(&s, LIST), ["a", "n"]);
        // A delete after the create wins.
        s.edit_row(DELETE, &json!({"id": "n"}));
        s.store_get(LIST.into(), Ok(rows()));
        assert_eq!(ids(&s, LIST), ["a", "b"]);
        assert_eq!(s.edited_sessions(old()).len(), 2);
        // Later the backend alone decides.
        let mut s = shell();
        s.session_created(&new, Some(LIST.into()));
        s.now += KEEP_SECS;
        s.store_get(LIST.into(), Ok(rows()));
        assert_eq!(ids(&s, LIST), ["a", "b"]);
        assert_eq!(s.edited_sessions(old()).len(), 2);
    }

    #[test]
    fn a_failed_delete_gives_the_row_back_and_keeps_the_other_change() {
        let mut s = shell();
        s.edit_row(DELETE, &json!({"id": "a"}));
        s.edit_row(RENAME, &json!({"session": "b", "title": "New"}));
        assert_eq!((s.get(LIST).unwrap().as_array().unwrap().len(), s.sessions.len()), (1, 1));
        s.store_post(DELETE.into(), Err("HTTP 500: no".into()));
        let l = s.get(LIST).unwrap();
        assert_eq!((l[0]["id"].as_str(), l[1]["title"].as_str()), (Some("a"), Some("New")));
        assert_eq!((s.sessions.len(), s.sessions[1].title.as_str()), (2, "New"));
    }

    #[test]
    fn changes_that_fail_in_a_row_all_go_back() {
        for path in [ARCHIVE, DELETE] {
            let mut s = shell();
            for id in ["a", "b"] {
                s.edit_row(path, &json!({"session": id, "archived": true}));
            }
            s.edit_row(RENAME, &json!({"session": "b", "title": "New"}));
            for p in [path, path, RENAME] {
                s.store_post(p.into(), Err("HTTP 500: no".into()));
            }
            assert_eq!(s.get(LIST), Some(&rows()), "{path}");
            assert_eq!(s.sessions.iter().map(|r| &r.raw).collect::<Vec<_>>(), rows().as_array().unwrap().iter().collect::<Vec<_>>());
        }
    }

    #[test]
    fn an_undo_wins_and_other_posts_change_nothing() {
        let mut s = shell();
        s.edit_row(ARCHIVE, &json!({"session": "a", "archived": true}));
        s.edit_row(ARCHIVE, &json!({"session": "a", "archived": false}));
        s.edit_row("/api/sessions/switch", &json!({"session": "b"}));
        assert_eq!(s.get(LIST).unwrap()[0]["archived"], json!(false));
        assert_eq!(s.row_edits.len(), 2);
    }

    #[test]
    fn a_search_reply_follows_a_delete_and_a_rename() {
        const SEARCH: &str = "/api/sessions/search?q=a";
        let hits = || json!([{"session_id": "a", "session": {"id": "a", "title": "A"}}, {"session_id": "b", "session": {"id": "b", "title": "B"}}]);
        let mut s = shell();
        s.store_get(SEARCH.into(), Ok(hits()));
        s.edit_row(RENAME, &json!({"session": "b", "title": "New"}));
        s.edit_row(DELETE, &json!({"id": "a"}));
        let left = json!([{"session_id": "b", "session": {"id": "b", "title": "New", "title_user": true}}]);
        assert_eq!(s.get(SEARCH), Some(&left));
        // A reply from before the delete does not bring the hit back. A failed delete does.
        s.store_get(SEARCH.into(), Ok(hits()));
        assert_eq!(s.get(SEARCH), Some(&left));
        s.store_post(DELETE.into(), Err("HTTP 500: no".into()));
        assert_eq!(s.get(SEARCH).unwrap().as_array().unwrap().len(), 2);
    }
}
