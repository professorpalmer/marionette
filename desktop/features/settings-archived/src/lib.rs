//! The Archived chats page of Settings (React `components/ArchivedChatsPane.tsx`).
//!
//! The page reads the archived sessions (`GET /api/sessions?all=1&limit=500&archived=1`), shows one
//! row for each, newest first, and lets the user open a chat or unarchive it
//! (`POST /api/sessions/archive`). A failed read shows the error and "Try again".

use marionette_ui::settings::{self as ui, ButtonKind, Row, font};
use marionette_ui::tokens::colors;
use marionette_ui::{Action, ShellHost};
use rune::{El, Tx, el, text};
use serde_json::{Value, json};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "archived";

/// The bank listing (`api.sessionsBank({limit: 500, archivedOnly: true})`). The bank endpoint caps
/// a listing at 500 rows.
pub const BANK: &str = "/api/sessions?all=1&limit=500&archived=1";

/// The `GET` paths that this page reads.
pub const WANTS: &[&str] = &[BANK];

/// The poll while the page shows (0: no timer). React reads the list once per open.
pub const POLL_MS: u64 = 0;

/// The start of the path of an unarchive. The id of the chat follows it: the shell keeps one reply
/// for each path, so each chat gets its own. The backend reads only the body.
const UNARCHIVE: &str = "/api/sessions/archive?session=";

fn path_of(id: &str) -> String {
    format!("{UNARCHIVE}{id}")
}

/// The backend `error` field at the end of a client error text (`"<path>: HTTP 500: <error>"`).
/// React shows `err.error`.
pub fn backend_error(e: &str) -> String {
    if let Some(i) = e.rfind(": HTTP ") {
        let rest = &e[i + 7..];
        if let Some(j) = rest.find(": ") {
            return rest[j + 2..].trim().to_owned();
        }
        return rest.trim().to_owned();
    }
    e.trim().to_owned()
}

/// `sessionAge` (`lib/sessionNav.ts`).
pub fn session_age(at: f64, now: f64) -> String {
    let seconds = (now - at).floor().max(0.0) as u64;
    if seconds < 60 {
        return "Just now".into();
    }
    let minutes = seconds / 60;
    if minutes < 60 {
        return format!("{minutes} min ago");
    }
    let hours = minutes / 60;
    if hours < 24 {
        return format!("{hours} h ago");
    }
    let days = hours / 24;
    if days == 1 { "Yesterday".into() } else { format!("{days} d ago") }
}

/// `workspaceName` (`lib/sessionNav.ts`): the folder name of a root. The Home workspace and an
/// empty root are "Home".
pub fn workspace_name(root: &str) -> String {
    let trimmed = root.trim_end_matches(['/', '\\']);
    let lower = trimmed.to_lowercase().replace('\\', "/");
    if trimmed.is_empty() || lower.ends_with("/.pmharness/home") {
        return "Home".into();
    }
    trimmed.rsplit(['/', '\\']).next().filter(|p| !p.is_empty()).unwrap_or("Home").to_owned()
}

/// `isActivityHeadlineText` (`lib/sessionTitleLock.ts`). `features/rail/src/lib.rs` has the same
/// rule: change both together.
fn activity_headline(text: &str) -> bool {
    let raw = text.trim();
    if raw.is_empty() {
        return false;
    }
    let l = raw.to_lowercase();
    if l == "stopped" || l == "stopped." {
        return true;
    }
    let line_hit = |line: &str| {
        let l = line.to_lowercase();
        const WORDS: &[&str] = &["investigating", "explored", "diagnosing", "inspecting", "planning", "assessing", "still working", "looking", "thinking", "thought", "worked for"];
        let word_end = |rest: &str| !rest.chars().next().is_some_and(|c| c.is_alphanumeric() || c == '_');
        if WORDS.iter().any(|w| l.strip_prefix(w).is_some_and(word_end)) {
            return true;
        }
        // `Working\.\.\.?\b`: a word char must come directly after the dots.
        if let Some(rest) = l.strip_prefix("working..") {
            return !word_end(rest) || rest.strip_prefix('.').is_some_and(|r| !word_end(r));
        }
        // `Ran\s+\d+\s+commands?\b`
        let mut it = l.split_whitespace();
        it.next() == Some("ran")
            && it.next().is_some_and(|n| n.chars().all(|c| c.is_ascii_digit()))
            && it.next().and_then(|w| w.strip_prefix("command")).is_some_and(|r| word_end(r.strip_prefix('s').unwrap_or(r)))
    };
    let lines: Vec<&str> = raw.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
    match lines.len() {
        0 => false,
        1 => line_hit(lines[0]),
        n => {
            let hits = lines.iter().filter(|l| line_hit(l)).count();
            hits >= 2 || (hits == 1 && hits == n)
        }
    }
}

/// `displaySessionListTitle` (`lib/sessionTitle.ts`).
pub fn display_title(title: &str, user_titled: bool) -> String {
    let t = title.trim();
    if t.is_empty() || (!user_titled && activity_headline(t)) {
        return "Untitled".into();
    }
    t.to_owned()
}

fn now_secs() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

fn time_of(row: &Value) -> f64 {
    row.get("updated").and_then(Value::as_f64).or_else(|| row["created"].as_f64()).unwrap_or(0.0)
}

/// The archived rows, newest first, without the rows that this page unarchived. The app marks a
/// row as not archived when its post starts. The row stays ("Restoring...") until the reply.
fn rows<S: ShellHost>(s: &S) -> Option<Vec<Value>> {
    let shown = |r: &&Value| {
        let path = path_of(r["id"].as_str().unwrap_or(""));
        s.shell().is_posting(&path) || r["archived"] == true && !matches!(s.shell().posted(&path), Some(Ok(_)))
    };
    let list = s.shell().get(BANK)?.as_array()?;
    let mut out: Vec<Value> = list.iter().filter(shown).cloned().collect();
    out.sort_by(|a, b| time_of(b).partial_cmp(&time_of(a)).unwrap_or(std::cmp::Ordering::Equal));
    Some(out)
}

/// The Unarchive press. The error of an earlier press goes.
fn unarchive<S: ShellHost>(s: &mut S, id: &str) {
    let path = path_of(id);
    if s.shell().is_posting(&path) {
        return;
    }
    forget(s, Result::is_err);
    s.act(Action::Post { path, body: json!({"session": id, "archived": false}) });
}

/// Drops the replies of this page that `which` names.
fn forget<S: ShellHost>(s: &mut S, which: fn(&Result<Value, String>) -> bool) {
    let old: Vec<String> = s.shell().posts.iter().filter(|(p, r)| p.starts_with(UNARCHIVE) && which(r)).map(|(p, _)| p.clone()).collect();
    for path in old {
        s.act(Action::ForgetPost(path));
    }
}

/// The error line of an unarchive that failed.
fn row_error<S: ShellHost>(s: &S, rows: &[Value]) -> Option<String> {
    rows.iter().find_map(|r| match s.shell().posted(&path_of(r["id"].as_str()?)) {
        Some(Err(e)) => Some(format!("Could not unarchive: {}", backend_error(e))),
        _ => None,
    })
}

fn chat_row<S: ShellHost>(s: &S, row: &Value, now: f64) -> El {
    let c = colors();
    let id = row["id"].as_str().unwrap_or("").to_owned();
    let busy = s.shell().is_posting(&path_of(&id));
    let title = display_title(row["title"].as_str().unwrap_or(""), row["title_user"].as_bool().unwrap_or(false));
    let key = format!("archived-row-{id}");
    let t = text(title.clone()).key(format!("{key}-title-text")).font(font(12.0, 400.0)).color(c.txt).nowrap().truncate();
    let open_id = id.clone();
    let mut label = el().key(format!("{key}-title")).role("button").label(title).min_w(0.0).shrink().child(if busy { t } else { t.group_color(c.accent) });
    if busy {
        label = label.opacity(0.5);
    } else {
        label = label.focusable(true).cursor(rune::Cursor::Pointer).hover_group_pointer().on_press(move |s: &mut S, _tx: &mut Tx| {
            s.act(Action::OpenSession(open_id.clone()));
            ui::close(s);
        });
    }
    let parts: Vec<String> = [workspace_name(row["workspace_root"].as_str().unwrap_or("")), session_age(time_of(row), now)].into_iter().filter(|p| !p.is_empty()).collect();
    let desc = text(parts.join(" · ")).key(format!("{key}-meta")).font(font(11.0, 400.0)).color(c.faint).nowrap().truncate();
    let un_id = id.clone();
    let button = ui::button(&format!("{key}-unarchive"), if busy { "Restoring..." } else { "Unarchive" }, ButtonKind::Primary, busy, move |s: &mut S, _tx: &mut Tx| unarchive(s, &un_id));
    Row::with_label(&key, label).description_el(desc).control(button).build()
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let mut children = Vec::new();
    let rows = rows(s);
    if let Some(e) = rows.as_deref().and_then(|r| row_error(s, r)) {
        children.push(text(e).key("archived-row-error").role("alert").font(font(11.0, 400.0)).color(c.risk).wrap());
    }
    let mut list = Vec::new();
    match (rows, s.shell().get_error(BANK)) {
        (_, Some(err)) => {
            let label = text(format!("Could not read sessions: {}", backend_error(err))).key("archived-error-text").font(font(12.0, 400.0)).color(c.risk).wrap();
            let retry = ui::button("archived-retry", "Try again", ButtonKind::Quiet, false, |s: &mut S, _tx: &mut Tx| s.act(Action::Refresh(BANK.into())));
            list.push(Row::with_label("archived-error", label).control(retry).build());
        }
        (None, None) => list.push(Row::new("archived-loading", "Reading archived chats...").build()),
        (Some(rows), None) if rows.is_empty() => list.push(Row::new("archived-chats-empty", "No archived chats.").build()),
        (Some(rows), None) => {
            let now = now_secs();
            list.extend(rows.iter().map(|r| chat_row(s, r, now)));
        }
    }
    children.push(ui::group("archived-list", None, None, list));
    // A new open of the page shows the list again from the backend (React state lives with the
    // mounted page).
    ui::page(
        "settings-page-archived",
        "Archived chats",
        Some("An archived chat stays in the vault and not in the session list. Click a chat to open it, or unarchive it to put it back in the list."),
        children,
    )
    .on_mount(|s: &mut S, _tx: &mut Tx| forget(s, |_| true))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct H {
        shell: marionette_ui::Shell,
        sent: Vec<String>,
    }
    /// As the app: a post drops the last reply of its path and marks its row at once.
    impl ShellHost for H {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, a: Action) {
            match a {
                Action::ForgetPost(path) => {
                    self.shell.posts.remove(&path);
                }
                Action::Post { path, body } => {
                    self.shell.posts.remove(&path);
                    self.shell.edit_row(&path, &body);
                    self.shell.posting.insert(path.clone());
                    self.sent.push(path);
                }
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            unreachable!("no fields")
        }
    }

    /// Two fast presses go out at once, and each one gets its own result.
    #[test]
    fn two_unarchives_go_out_at_once_and_keep_both_results() {
        let mut h = H::default();
        let ids = |h: &H| rows(h).unwrap().iter().map(|r| r["id"].as_str().unwrap().to_owned()).collect::<Vec<_>>();
        h.shell.store_get(BANK.into(), Ok(json!([{"id": "a", "archived": true, "updated": 2}, {"id": "b", "archived": true, "updated": 1}])));
        for id in ["a", "b", "a"] {
            unarchive(&mut h, id);
        }
        assert_eq!(h.sent, [path_of("a"), path_of("b")]);
        // The rows stay until the replies.
        assert_eq!(ids(&h), ["a", "b"]);
        // The reply of another archive post is no result of this page.
        h.shell.store_post("/api/sessions/archive".into(), Ok(json!({"ok": true})));
        assert_eq!(ids(&h), ["a", "b"]);
        h.shell.store_post(path_of("a"), Ok(json!({"ok": true})));
        assert_eq!(ids(&h), ["b"]);
        h.shell.store_post(path_of("b"), Err(format!("{}: HTTP 500: store busy", path_of("b"))));
        assert_eq!(ids(&h), ["b"]);
        assert_eq!(row_error(&h, &rows(&h).unwrap()).as_deref(), Some("Could not unarchive: store busy"));
        unarchive(&mut h, "b");
        assert_eq!(row_error(&h, &rows(&h).unwrap()), None);
    }

    #[test]
    fn ages_and_names_match_session_nav() {
        assert_eq!(session_age(100.0, 130.0), "Just now");
        assert_eq!(session_age(200.0, 100.0), "Just now");
        assert_eq!(session_age(0.0, 125.0), "2 min ago");
        assert_eq!(session_age(0.0, 7300.0), "2 h ago");
        assert_eq!(session_age(0.0, 90000.0), "Yesterday");
        assert_eq!(session_age(0.0, 3.0 * 86400.0), "3 d ago");
        assert_eq!(workspace_name("/Users/dev/work/"), "work");
        assert_eq!(workspace_name(""), "Home");
        assert_eq!(workspace_name("/Users/dev/.pmharness/home"), "Home");
        assert_eq!(workspace_name("C:\\dev\\site"), "site");
    }

    #[test]
    fn titles_follow_the_list_rule() {
        assert_eq!(display_title("  ", false), "Untitled");
        assert_eq!(display_title("Investigating the flaky checkpoint test", false), "Untitled");
        assert_eq!(display_title("Planning Q4 launch", true), "Planning Q4 launch");
        assert_eq!(display_title("Ran 3 commands", false), "Untitled");
        assert_eq!(display_title("Ran 3 commanders", false), "Ran 3 commanders");
        assert_eq!(display_title("Refactor the session store", false), "Refactor the session store");
        assert_eq!(display_title("Lookingglass notes", false), "Lookingglass notes");
    }

    #[test]
    fn backend_error_is_the_last_field() {
        assert_eq!(backend_error("/api/x: HTTP 500: store busy"), "store busy");
        assert_eq!(backend_error("plain"), "plain");
    }
}
