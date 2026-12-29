//! The Plugins page of Settings (React `components/PluginsPane.tsx`).
//!
//! The page lists the installed agent plugins (`GET /api/plugins`, every 5 s while it shows),
//! turns one on or off (`POST /api/plugins/enable` / `disable`), and installs a new one from a
//! source (`POST /api/plugins/install`). A new plugin stays off until the user turns it on.

mod source;

use marionette_ui::settings::{self as ui, ButtonKind, Row, font, radius};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, Tx, col, el, row, text};
use serde_json::{Value, json};

pub use source::{SourceError, install_payload, resolve};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "plugins";

const LIST: &str = "/api/plugins";
const ENABLE: &str = "/api/plugins/enable";
const DISABLE: &str = "/api/plugins/disable";
const INSTALL: &str = "/api/plugins/install";

/// The `GET` paths that this page reads.
pub const WANTS: &[&str] = &[LIST];

/// The poll while the page shows: React `usePolling(refresh, 5000)`.
pub const POLL_MS: u64 = 5000;

/// The result line: `{"ok": bool, "text": str}` (React `message` / `error`).
const RESULT: &str = "plugins.result";
/// React `busy`: the plugin id of the newest action, or `"install"`. The end of any action
/// clears it.
const BUSY: &str = "plugins.busy";
/// The posts of each path with no result yet, oldest first (`queue_key`):
/// `{"name", "body", "seq"}`. The first one is in flight, and the others wait: the client keeps
/// one reply for each path.
const QUEUE: &str = "plugins.queue";
/// A count that makes the settle key of each post new.
const SEQ: &str = "plugins.seq";
/// The post paths.
const POSTS: [&str; 3] = [ENABLE, DISABLE, INSTALL];
/// The install form: `{"force": bool}` while it is open, else no value.
const FORM: &str = "plugins.form";
/// The source field of the install form.
const SOURCE: &str = "plugins.source";
const SOURCE_FOCUS: &str = "plugins.source_focus";

/// The backend `error` field at the end of a client error text (`"<path>: HTTP 500: <error>"`).
fn backend_error(e: &str) -> String {
    match e.rfind(": HTTP ") {
        Some(i) => {
            let rest = &e[i + 7..];
            rest.find(": ").map(|j| rest[j + 2..].trim().to_owned()).unwrap_or_else(|| rest.trim().to_owned())
        }
        None => e.trim().to_owned(),
    }
}

fn plural(n: i64, word: &str) -> String {
    format!("{n} {word}{}", if n == 1 { "" } else { "s" })
}

/// `pluginStateText`: on or off, then what the plugin adds.
pub fn state_text(p: &Value) -> String {
    if let Some(e) = p["error"].as_str().filter(|e| !e.is_empty()) {
        return format!("Error: {e}");
    }
    let adds = format!("{}, {}", plural(p["skill_count"].as_i64().unwrap_or(0), "skill"), plural(p["mcp_count"].as_i64().unwrap_or(0), "MCP server"));
    format!("{} · {adds}", if p["enabled"].as_bool().unwrap_or(false) { "On" } else { "Off" })
}

fn local<'a, S: ShellHost>(s: &'a S, key: &str) -> Option<&'a Value> {
    s.shell().local(key).filter(|v| !v.is_null())
}

fn set<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    s.act(Action::Local(key.into(), v));
}

fn now() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

/// Sets the result line. An error line has its time: React clears `error` at the next poll of
/// the list (`setError(res.error || "")`), so the page stops showing it at the first redraw one
/// poll or more after it. The page redraws at each poll.
fn result<S: ShellHost>(s: &mut S, ok: bool, text: &str) {
    set(s, RESULT, json!({"ok": ok, "text": text, "at": now()}));
}

/// The result line, without an error line that a later poll replaced.
fn live_result<S: ShellHost>(s: &S) -> Option<Value> {
    let l = local(s, RESULT)?;
    let stale = l["ok"].as_bool() == Some(false) && l["at"].as_f64().is_some_and(|at| now() - at >= POLL_MS as f64 / 1000.0);
    (!stale).then(|| l.clone())
}

fn source_text<S: ShellHost>(s: &S) -> String {
    s.field(SOURCE).map(|f| f.text.clone()).unwrap_or_default()
}

fn queue_key(path: &str) -> String {
    format!("{QUEUE}:{path}")
}

fn queue<S: ShellHost>(s: &S, path: &str) -> Vec<Value> {
    local(s, &queue_key(path)).and_then(Value::as_array).cloned().unwrap_or_default()
}

/// Starts the post of an action, or puts it behind the posts of its path. `busy`: React
/// `setBusy`. `action`: the fields that the result line needs.
fn start<S: ShellHost>(s: &mut S, path: &str, busy: &str, body: Value, mut action: Value) {
    set(s, BUSY, json!(busy));
    set(s, RESULT, Value::Null);
    let seq = local(s, SEQ).and_then(Value::as_u64).unwrap_or(0) + 1;
    set(s, SEQ, json!(seq));
    action["seq"] = json!(seq);
    action["body"] = body.clone();
    let mut posts = queue(s, path);
    posts.push(action);
    let first = posts.len() == 1;
    set(s, &queue_key(path), json!(posts));
    if first {
        s.act(Action::Post { path: path.into(), body });
    }
}

fn toggle<S: ShellHost>(s: &mut S, p: &Value) {
    let id = p["id"].as_str().unwrap_or("").to_owned();
    let enabled = p["enabled"].as_bool().unwrap_or(false);
    let path = if enabled { DISABLE } else { ENABLE };
    start(s, path, &id, json!({"id": id}), json!({"name": p["name"]}));
}

fn install<S: ShellHost>(s: &mut S) {
    let Some(form) = local(s, FORM).cloned() else { return };
    let raw = source_text(s).trim().to_owned();
    let payload = match install_payload(&raw) {
        Ok(p) => p,
        Err(e) => return result(s, false, &e.0),
    };
    let mut body = payload;
    body["force"] = json!(form["force"].as_bool().unwrap_or(false));
    start(s, INSTALL, "install", body, json!({}));
}

/// Runs [`finish`] once the reply of the first post of `path` lands.
fn settle<S: ShellHost>(s: &S, path: &'static str) -> Option<El> {
    let seq = queue(s, path).first()?["seq"].as_u64().unwrap_or(0);
    if s.shell().is_posting(path) {
        return None;
    }
    let reply = s.shell().posted(path)?.clone();
    Some(el().key(format!("plugins-settle-{seq}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| finish(s, path, &reply)))
}

/// Applies the reply of the first post of `path` (React awaits it, then sets the line), and
/// starts the next one.
fn finish<S: ShellHost>(s: &mut S, path: &str, reply: &Result<Value, String>) {
    let mut posts = queue(s, path);
    if posts.is_empty() {
        return;
    }
    let action = posts.remove(0);
    let ok_body = reply.as_ref().ok().filter(|v| v["ok"].as_bool() == Some(true));
    if path == INSTALL {
        match (reply, ok_body.and_then(|v| v.get("plugin")).filter(|p| p.is_object())) {
            (Ok(_), Some(p)) => {
                let name = p["name"].as_str().unwrap_or("");
                set(s, FORM, Value::Null);
                result(s, true, &format!("Installed {name}. It stays off until you turn it on."));
            }
            (Ok(v), None) => result(s, false, v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("The install did not complete")),
            (Err(_), _) => result(s, false, "The install did not complete"),
        }
    } else {
        let name = action["name"].as_str().unwrap_or("");
        match (reply, ok_body) {
            (Ok(_), Some(_)) => result(s, true, &format!("Turned {} {name}.", if path == DISABLE { "off" } else { "on" })),
            (Ok(v), None) => result(s, false, v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("The change did not save")),
            (Err(_), _) => result(s, false, "The change did not save"),
        }
    }
    set(s, BUSY, Value::Null);
    s.act(Action::ForgetPost(path.into()));
    let next = posts.first().map(|p| p["body"].clone());
    set(s, &queue_key(path), json!(posts));
    if let Some(body) = next {
        s.act(Action::Post { path: path.into(), body });
    }
}

fn busy_id<S: ShellHost>(s: &S) -> Option<String> {
    local(s, BUSY).and_then(Value::as_str).map(str::to_owned)
}

fn plugin_row<S: ShellHost>(s: &S, p: &Value) -> El {
    let c = colors();
    let id = p["id"].as_str().unwrap_or("").to_owned();
    let key = format!("plugin-row-{id}");
    let enabled = p["enabled"].as_bool().unwrap_or(false);
    let mut label = row().key(format!("{key}-name")).items_baseline().min_w(0.0).child(text(p["name"].as_str().unwrap_or("").to_owned()).key(format!("{key}-name-text")).font(font(12.0, 400.0)).color(c.txt).nowrap().truncate().shrink());
    if let Some(v) = p["version"].as_str().filter(|v| !v.is_empty()) {
        label = label.child(text(format!("v{v}")).key(format!("{key}-version")).font(font(12.0, 400.0)).color(c.faint).single_line().ml(rem(0.375)));
    }
    let mut r = Row::with_label(&key, label);
    if let Some(d) = p["description"].as_str().filter(|d| !d.is_empty()) {
        r = r.description_el(text(d.to_owned()).key(format!("{key}-description")).font(font(11.0, 400.0)).color(c.faint).nowrap().truncate());
    }
    let state = text(state_text(p)).key(format!("{key}-state")).font(font(11.0, 400.0)).color(if p["error"].as_str().is_some_and(|e| !e.is_empty()) { c.risk } else { c.muted }).single_line();
    let plugin = p.clone();
    let busy = busy_id(s).as_deref() == Some(id.as_str());
    let kind = if enabled { ButtonKind::Quiet } else { ButtonKind::Primary };
    let button = ui::button(&format!("plugin-toggle-{id}"), if enabled { "Turn off" } else { "Turn on" }, kind, busy, move |s: &mut S, _tx: &mut Tx| toggle(s, &plugin));
    r.state_el(state).control(button).build()
}

/// The install form: the source field, Install, Cancel, and the force check box.
fn form<S: ShellHost>(s: &S, force: bool) -> El {
    let c = colors();
    let busy = busy_id(s).as_deref() == Some("install");
    let focused = local(s, SOURCE_FOCUS).and_then(Value::as_bool).unwrap_or(false);
    let edit = s.field(SOURCE).cloned().unwrap_or_default();
    let empty = edit.text.trim().is_empty();
    // `flex-1 bg-panel border border-edge rounded px-2 py-0.5 text-ui-11 font-mono
    // placeholder:text-faint focus:border-accent disabled:opacity-50`.
    let mut input = rune::text_input(&edit, mono(11.0, 400.0).lh(field_line()))
        .key("plugin-install-source")
        .label("Plugin source")
        .single_line()
        .color(c.txt)
        .placeholder("/absolute/path or https://github.com/owner/repo", c.faint)
        .caret(c.txt, c.accent.alpha(0.3))
        .on_edit(|s: &mut S| s.field_mut(SOURCE))
        // React submits the form only while Install is on: a source and no install in flight.
        .on_submit(|s: &mut S, _tx: &mut Tx| {
            if busy_id(s).as_deref() != Some("install") && !source_text(s).trim().is_empty() {
                install(s)
            }
        })
        .on_focus_change(|s: &mut S, on: bool, _tx: &mut Tx| set(s, SOURCE_FOCUS, json!(on)))
        // React's `autoFocus`. Rune's `autofocus` works only inside a modal, so the field asks
        // for focus when it mounts.
        .on_mount(|_s: &mut S, tx: &mut Tx| tx.focus("plugin-install-source", false))
        .grow(1.0)
        .min_w(0.0)
        .px(rem(0.5))
        .py(rem(0.125))
        .radius(radius())
        .fill(c.panel)
        .border(1.0, if focused { c.accent } else { c.edge })
        .focus_border(c.accent)
        .border_layout()
        .no_focus_ring();
    if busy {
        input = input.opacity(0.5).disabled(true);
    }
    let submit = ui::button("plugin-install-submit", if busy { "Installing..." } else { "Install" }, ButtonKind::Primary, busy || empty, |s: &mut S, _tx: &mut Tx| install(s));
    let cancel = ui::button("plugin-install-cancel", "Cancel", ButtonKind::Quiet, busy, |s: &mut S, _tx: &mut Tx| set(s, FORM, Value::Null));
    let line = row().key("plugins-install-line").w_full().items_center().gap(rem(0.5)).child(input).child(submit).child(cancel);
    let check = checkbox::<S>("plugin-install-force", force, busy);
    let mut label = row()
        .key("plugins-install-force-label")
        .role("checkbox")
        .label("Install again if it is already installed")
        .checked(force)
        .items_center()
        .gap(rem(0.5))
        .child(check)
        .child(text("Install again if it is already installed").key("plugins-install-force-text").font(font(11.0, 400.0)).color(c.muted).single_line());
    if !busy {
        label = label.cursor(rune::Cursor::Default).on_press(move |s: &mut S, _tx: &mut Tx| set(s, FORM, json!({"force": !force})));
    }
    col().key("plugins-install-form").w_full().gap(rem(0.375)).child(line).child(label)
}

/// The line height of the field: the body line of 1.5 (Tailwind's preflight gives each input
/// `line-height: inherit`). The field box is 44 to 45 px at 2x in the React references
/// `plugins-install-open` and `-invalid`: 2 px of border, 2 x 0.125 rem of padding, 16.5 px.
fn field_line() -> f32 {
    11.0 * 1.5
}

/// `font-mono` text: SF Mono with the body letter spacing. The Rune system mono advance is about
/// 0.0145 em wider than the one of Chromium (measured in `features/state/src/kit.rs`). The
/// tracking takes the difference back.
fn mono(size: f32, weight: f32) -> rune::TextStyle {
    tokens::mono(size, weight).tracking(ui::body_tracking() - 0.0145 * size)
}

/// Chromium's dark check box (13 px). Tailwind's preflight sets its margin to 0. React draws the
/// native one.
fn checkbox<S: ShellHost>(key: &str, on: bool, disabled: bool) -> El {
    let size = 13.0;
    let mut b = el().key(key.to_owned()).w(size).h(size).radius(2.5);
    if on {
        b = b.fill(tokens::hex("#99c8ff")).child(rune::icon(&CHECK, 11.0).key(format!("{key}-mark")).color(tokens::hex("#3b3b3b")).absolute(1.0, 1.0));
    } else {
        b = b.fill(tokens::hex("#3b3b3b")).border(1.0, tokens::hex("#858585"));
    }
    if disabled { b.opacity(0.5) } else { b }
}

/// Lucide `Check`, for the check box mark.
static CHECK: rune::Icon = rune::Icon {
    name: "plugins-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let mut children = Vec::new();
    // React shows the error first, then the message.
    let load_error = s.shell().get_error(LIST).map(backend_error);
    let line = live_result(s);
    let (shown, ok) = match (&line, &load_error) {
        (Some(l), _) if l["ok"].as_bool() == Some(false) => (Some(l["text"].as_str().unwrap_or("").to_owned()), false),
        (_, Some(e)) => (Some(if e.is_empty() { "Could not read plugins".into() } else { e.clone() }), false),
        (Some(l), None) => (Some(l["text"].as_str().unwrap_or("").to_owned()), true),
        (None, None) => (None, true),
    };
    let list_error = s.shell().get(LIST).and_then(|v| v["error"].as_str()).filter(|e| !e.is_empty()).map(str::to_owned);
    let (shown, ok) = match (shown, list_error) {
        (Some(t), _) => (Some(t), ok),
        (None, Some(e)) => (Some(e), false),
        (None, None) => (None, true),
    };
    if let Some(t) = shown {
        children.push(text(t).key("plugins-result").role(if ok { "status" } else { "alert" }).font(font(11.0, 400.0)).color(if ok { c.muted } else { c.risk }).wrap());
    }
    let plugins = s.shell().get(LIST).and_then(|v| v["plugins"].as_array()).cloned();
    let rows: Vec<El> = match plugins {
        None if load_error.is_some() => vec![Row::new("plugins-reading", "Reading plugins...").build()],
        None => vec![Row::new("plugins-reading", "Reading plugins...").build()],
        Some(list) if list.is_empty() => vec![Row::new("plugins-empty", "No plugins installed.").build()],
        Some(list) => list.iter().map(|p| plugin_row(s, p)).collect(),
    };
    children.push(ui::group("plugins-installed", Some("Installed"), None, rows));
    let form_state = local(s, FORM).cloned();
    let mut install_row = Row::new("plugins-install", "Install a plugin").description("From an absolute folder path, a git URL, an https URL, or a GitHub repo.");
    match form_state {
        Some(f) => install_row = install_row.child(form(s, f["force"].as_bool().unwrap_or(false))),
        None => {
            install_row = install_row.control(ui::button("plugins-install-open", "Install", ButtonKind::Primary, false, |s: &mut S, _tx: &mut Tx| {
                *s.field_mut(SOURCE) = rune::TextEdit::default();
                set(s, FORM, json!({"force": false}));
                set(s, RESULT, Value::Null);
            }))
        }
    }
    children.push(ui::group("plugins-install-group", None, None, vec![install_row.build()]));
    let page = ui::page("settings-page-plugins", "Plugins", Some("An agent plugin adds skills and MCP servers. A new plugin stays off until you turn it on."), children).on_mount(|s: &mut S, _tx: &mut Tx| {
        for k in [RESULT, BUSY, FORM].map(str::to_owned).into_iter().chain(POSTS.map(queue_key)) {
            if local(s, &k).is_some() {
                set(s, &k, Value::Null);
            }
        }
    });
    col().key("settings-page-plugins-wrap").w_full().child(page).children(POSTS.into_iter().filter_map(|p| settle(s, p)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct H {
        shell: marionette_ui::Shell,
        sent: Vec<(String, Value)>,
    }
    impl ShellHost for H {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, a: Action) {
            match a {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                Action::Post { path, body } => self.sent.push((path, body)),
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

    /// Actions in flight at one time each keep their own result, and two on one path go in order.
    #[test]
    fn each_action_keeps_its_result() {
        let mut h = H::default();
        let line = |h: &H| local(h, RESULT).and_then(|l| l["text"].as_str()).unwrap_or("").to_owned();
        toggle(&mut h, &json!({"id": "a", "name": "Alpha", "enabled": false}));
        toggle(&mut h, &json!({"id": "b", "name": "Beta", "enabled": false}));
        toggle(&mut h, &json!({"id": "c", "name": "Gamma", "enabled": true}));
        assert_eq!(h.sent, [(ENABLE.to_owned(), json!({"id": "a"})), (DISABLE.to_owned(), json!({"id": "c"}))]);
        assert_eq!(busy_id(&h).as_deref(), Some("c"));
        finish(&mut h, ENABLE, &Ok(json!({"ok": true})));
        assert_eq!((line(&h).as_str(), busy_id(&h)), ("Turned on Alpha.", None));
        assert_eq!(h.sent.last(), Some(&(ENABLE.to_owned(), json!({"id": "b"}))));
        finish(&mut h, DISABLE, &Ok(json!({"ok": true})));
        assert_eq!(line(&h), "Turned off Gamma.");
        finish(&mut h, ENABLE, &Ok(json!({"ok": false, "error": "no such plugin"})));
        assert_eq!(line(&h), "no such plugin");
        assert_eq!(h.sent.len(), 3);
        assert!(POSTS.iter().all(|p| queue(&h, p).is_empty()));
    }

    #[test]
    fn state_text_says_on_off_and_counts() {
        assert_eq!(state_text(&json!({"enabled": true, "skill_count": 3, "mcp_count": 1})), "On · 3 skills, 1 MCP server");
        assert_eq!(state_text(&json!({"enabled": false, "skill_count": 1, "mcp_count": 0})), "Off · 1 skill, 0 MCP servers");
        assert_eq!(state_text(&json!({"error": "bad"})), "Error: bad");
    }
}
