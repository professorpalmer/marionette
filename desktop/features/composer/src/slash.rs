//! Slash commands of the composer: the command list and the menu order (`slashCommands.ts`,
//! `slashMenuPrefs.ts`), the slash menu (`ComposerDock.tsx` lines 957-1006), the classifier
//! (`composerSend.ts` `classifyLocalSlashCommand`) and the slash branch of `send`
//! (`Conversation.tsx` lines 3674-3957).
//!
//! A slash command (or `<prompt> --every <x>`) runs here when the user sends, and it does not
//! start a turn. A reply of the backend lands later: [`wait`] records it, and [`replies`] draws
//! one hidden hook for each reply that came, as the `then` of the React promise.

use crate::{ComposerHost, FIELD_KEY, body, fast, mention, tools};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, BoardOp, ShellHost, modal, settings};
use rune::tok::TextStyle;
use rune::{Color, El, Key, KeyEvent, Shadow, Tx, col, el, row, text};
use serde_json::{Value, json};
use std::collections::HashMap;

/// `api.listCommands`.
pub const COMMANDS: &str = "/api/commands";
/// `api.renderCommand`.
const RENDER: &str = "/api/commands/render";
/// `slashMenuPrefs.ts` `KEY`, kept on disk under the React key.
pub const PREFS: &str = "storage:marionette.slashMenu.v1";
/// `SLASH_MENU_LIMIT`.
pub const LIMIT: usize = 8;

/// The selected row of the menu: `{"q": <query>, "i": <index>}`. A new query starts at 0.
const SELECTED: &str = "composer.slash_selected";
/// The replies that wait (`[{id, kind, method, path, seq, session, ...}]`).
const WAITS: &str = "composer.slash_waits";
/// The count of waits, for their ids.
const WAIT_SEQ: &str = "composer.slash_wait_seq";
/// `sessionToolRequests`: `{JSON.stringify([owner, msg]): request id}`.
const TOOL_REQUESTS: &str = "composer.tool_requests";
/// The hovered control of the menu (the Expert button).
const HOVER: &str = "composer.slash_hover";

const SESSION_CACHE_POST: &str = "/api/session/cache";
const TODO: &str = "/api/session/todo";
const REFINE: &str = "/api/refine";
const IMAGES_STRIP: &str = "/api/session/images-strip";
const PRIVACY: &str = "/api/privacy";
const ADVISE: &str = "/api/session/advise";
const ROUTINE: &str = "/api/session/routine";

/// `SlashVisibility`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Vis {
    /// In the slash menu.
    Menu,
    /// In the menu only in expert mode.
    Expert,
    /// Runs when typed. The menu shows it only on an exact name.
    Typed,
}

/// One row of the menu (`SlashCommand`).
#[derive(Clone, Debug, PartialEq)]
pub struct Cmd {
    pub cmd: String,
    pub desc: String,
    pub vis: Vis,
}

/// `SLASH_COMMANDS`, in the default menu order.
const BUILTIN: &[(&str, &str, Vis)] = &[
    ("/new", "Start a new session", Vis::Menu),
    ("/compact", "Compact older history to free context", Vis::Menu),
    ("/clear", "Clear the visible transcript", Vis::Menu),
    ("/todo", "View or edit this session's task list", Vis::Menu),
    ("/advise", "Ask a second model for one opinion (no tools)", Vis::Menu),
    ("/routines", "List, pause, or edit scheduled routines", Vis::Menu),
    ("/privacy", "List or set file patterns the pilot must not read", Vis::Menu),
    ("/help", "Open the command palette (Cmd+K)", Vis::Menu),
    ("/images-strip", "Remove image attachments from session history", Vis::Menu),
    ("/advice", "Show the second opinions from this session", Vis::Menu),
    ("/model", "Open the model picker (Cmd+K)", Vis::Typed),
    ("/refine", "Propose a harness refine (internal)", Vis::Expert),
    ("/ping", "Keep the session cache warm: start, stop, or status", Vis::Expert),
    ("/swarm", "Open Jobs (Cmd+K)", Vis::Typed),
    ("/terminal", "Open Terminal (Cmd+K)", Vis::Typed),
    ("/settings", "Open Settings (Cmd+K)", Vis::Typed),
    ("/memory", "Open Memory (Cmd+K)", Vis::Typed),
    ("/mcp", "Open MCP (Cmd+K)", Vis::Typed),
    ("/files", "Open Files (Cmd+K)", Vis::Typed),
    ("/state", "Open State (Cmd+K)", Vis::Typed),
];

/// `isBuiltInSlashCommand`.
pub fn is_builtin(cmd: &str) -> bool {
    BUILTIN.iter().any(|(c, _, _)| *c == cmd)
}

/// The custom commands of `GET /api/commands`: `(name, description)`. A reply with no list
/// gives none (React keeps its last list; the shell keeps the last good reply).
pub fn custom_commands(v: Option<&Value>) -> Vec<(String, String)> {
    v.and_then(|v| v["commands"].as_array())
        .map(|a| {
            a.iter()
                .filter_map(|c| Some((c["name"].as_str()?.to_owned(), c["description"].as_str().unwrap_or_default().to_owned())))
                .collect()
        })
        .unwrap_or_default()
}

/// `mergeSlashCommands`: the built-in commands, then the custom ones as "<desc> (custom)". The
/// seeded sample command is expert only. A custom command with a built-in name cannot run
/// ([`classify`]), so it has no row.
pub fn merged(custom: &[(String, String)]) -> Vec<Cmd> {
    let mut all: Vec<Cmd> = BUILTIN.iter().map(|(c, d, v)| Cmd { cmd: (*c).into(), desc: (*d).into(), vis: *v }).collect();
    for (name, desc) in custom.iter().filter(|(n, _)| !is_builtin(&format!("/{n}"))) {
        let seed = name == "example" && desc == "Example custom command";
        all.push(Cmd { cmd: format!("/{name}"), desc: format!("{desc} (custom)"), vis: if seed { Vis::Expert } else { Vis::Menu } });
    }
    all
}

/// `SlashMenuPrefs`.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Prefs {
    pub expert: bool,
    /// Picks of each command from the menu, keyed by "/cmd".
    pub uses: HashMap<String, u64>,
}

/// `parse` of `slashMenuPrefs.ts`: a bad value gives the default.
pub fn parse_prefs(v: Option<&Value>) -> Prefs {
    let Some(o) = v.and_then(Value::as_object) else { return Prefs::default() };
    let mut uses = HashMap::new();
    if let Some(u) = o.get("uses").and_then(Value::as_object) {
        for (cmd, n) in u {
            if let Some(n) = n.as_f64().filter(|n| cmd.starts_with('/') && n.is_finite() && *n > 0.0) {
                uses.insert(cmd.clone(), n.floor() as u64);
            }
        }
    }
    Prefs { expert: o.get("expert") == Some(&Value::Bool(true)), uses }
}

fn prefs_json(p: &Prefs) -> Value {
    json!({ "expert": p.expert, "uses": p.uses })
}

fn prefs<S: ShellHost>(s: &S) -> Prefs {
    parse_prefs(s.shell().local(PREFS))
}

/// `recordSlashCommandUse`.
fn record_use<S: ShellHost>(s: &mut S, cmd: &str) {
    let mut p = prefs(s);
    *p.uses.entry(cmd.to_owned()).or_default() += 1;
    s.act(Action::Local(PREFS.into(), prefs_json(&p)));
}

/// `setSlashExpertMode`.
fn set_expert<S: ShellHost>(s: &mut S, on: bool) {
    let mut p = prefs(s);
    p.expert = on;
    s.act(Action::Local(PREFS.into(), prefs_json(&p)));
}

/// `SlashMenu`.
#[derive(Clone, Debug, PartialEq)]
pub struct Menu {
    pub items: Vec<Cmd>,
    /// Listed commands that the limit left out.
    pub more: usize,
    /// Expert commands that the mode hides.
    pub internal: usize,
}

/// `slashMenu(all, query, prefs)`: with no query, the top [`LIMIT`] listed commands by use (a
/// tie keeps the default order). With a query, every listed command that starts with it, and a
/// hidden one on its exact name.
pub fn slash_menu(all: &[Cmd], query: &str, prefs: &Prefs) -> Menu {
    // `new Map(all.map(...))`: a later duplicate name takes the later index.
    let mut order: HashMap<&str, usize> = HashMap::new();
    for (i, c) in all.iter().enumerate() {
        order.insert(c.cmd.as_str(), i);
    }
    let rank = |a: &Cmd, b: &Cmd| {
        let ua = prefs.uses.get(&a.cmd).copied().unwrap_or(0);
        let ub = prefs.uses.get(&b.cmd).copied().unwrap_or(0);
        ub.cmp(&ua).then(order[a.cmd.as_str()].cmp(&order[b.cmd.as_str()]))
    };
    let listed = |c: &Cmd| c.vis == Vis::Menu || (c.vis == Vis::Expert && prefs.expert);
    let internal = if prefs.expert { 0 } else { all.iter().filter(|c| c.vis == Vis::Expert).count() };
    if query.is_empty() {
        let mut candidates: Vec<Cmd> = all.iter().filter(|c| listed(c)).cloned().collect();
        candidates.sort_by(rank);
        let more = candidates.len().saturating_sub(LIMIT);
        candidates.truncate(LIMIT);
        return Menu { items: candidates, more, internal };
    }
    let typed = format!("/{}", query.to_lowercase());
    let mut items: Vec<Cmd> = all
        .iter()
        .filter(|c| {
            let name = c.cmd.to_lowercase();
            if listed(c) { name.starts_with(&typed) } else { name == typed }
        })
        .cloned()
        .collect();
    items.sort_by(rank);
    Menu { items, more: 0, internal }
}

/// `LocalSlashAction`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Slash {
    Advise(String),
    Advice,
    Routines,
    Routine { prompt: String, every: String },
    None,
    Clear,
    New,
    Compact,
    /// `start`, `stop`, `status`, or `None` for a bad use.
    Ping(Option<&'static str>),
    ImagesStrip,
    Privacy(String),
    Refine(String),
    Todo(String),
    Model,
    Help,
    Swarm,
    Terminal,
    Settings,
    Memory,
    Mcp,
    Files,
    State,
    Custom { name: String, args: String },
}

/// The routine form `/^([\s\S]+?)\s+--every\s+(\S+)\s*$/`: `(prompt, every)`.
fn routine(msg: &str) -> Option<(String, String)> {
    let t = msg.trim_end();
    let cut = t.rfind(char::is_whitespace)?;
    let every = &t[cut..].trim_start();
    let rest = t[..cut].trim_end();
    let before = rest.strip_suffix("--every")?;
    // `\s+` before `--every`, and at least one character before that.
    let prompt_end = before.trim_end();
    if before.len() == prompt_end.len() || prompt_end.is_empty() || every.is_empty() {
        return None;
    }
    Some((prompt_end.trim().to_owned(), (*every).to_owned()))
}

/// `classifyLocalSlashCommand({message, isBuiltIn, customNames})`. `msg` is the trimmed text.
pub fn classify(msg: &str, custom: &[String]) -> Slash {
    if !msg.starts_with('/') {
        return match routine(msg) {
            Some((prompt, every)) => Slash::Routine { prompt, every },
            None => Slash::None,
        };
    }
    let parts: Vec<&str> = msg.split_whitespace().collect();
    let cmd = parts.first().copied().unwrap_or("");
    let rest = || msg[cmd.len()..].trim().to_owned();
    match cmd {
        "/advise" => Slash::Advise(rest()),
        "/advice" => Slash::Advice,
        "/routines" => Slash::Routines,
        "/clear" => Slash::Clear,
        "/new" => Slash::New,
        "/compact" => Slash::Compact,
        "/ping" => {
            let action = parts.get(1).copied().unwrap_or("status");
            let ok = parts.len() <= 2;
            Slash::Ping(match action {
                "start" if ok => Some("start"),
                "stop" if ok => Some("stop"),
                "status" if ok => Some("status"),
                _ => None,
            })
        }
        "/images-strip" => Slash::ImagesStrip,
        "/privacy" => Slash::Privacy(rest()),
        "/refine" => Slash::Refine(rest()),
        "/todo" => Slash::Todo(rest()),
        "/model" => Slash::Model,
        "/help" => Slash::Help,
        "/swarm" => Slash::Swarm,
        "/terminal" => Slash::Terminal,
        "/settings" => Slash::Settings,
        "/memory" => Slash::Memory,
        "/mcp" => Slash::Mcp,
        "/files" => Slash::Files,
        "/state" => Slash::State,
        _ if !is_builtin(cmd) => {
            let name = &cmd[1..];
            if custom.iter().any(|c| c == name) { Slash::Custom { name: name.to_owned(), args: rest() } } else { Slash::None }
        }
        _ => Slash::None,
    }
}

/// The privacy request of `/privacy <rest>`: `None` is the read (`api.getPrivacy`), else the
/// body of `api.setPrivacy`.
pub fn privacy_body(rest: &str) -> Option<Value> {
    let parts: Vec<&str> = rest.split_whitespace().collect();
    let action = parts.first().map_or("list".to_owned(), |a| a.to_lowercase());
    match action.as_str() {
        "add" | "remove" if parts.len() > 1 => Some(json!({"action": action, "pattern": parts[1..].join(" ")})),
        "set" => Some(json!({"action": "set", "patterns": parts[1..].to_vec()})),
        _ => None,
    }
}

/// The text of a privacy reply.
pub fn privacy_reply(res: &Result<Value, String>) -> String {
    match res {
        Err(_) => "Could not update privacy.".into(),
        Ok(v) if v["ok"] != true => truthy(&v["error"]).unwrap_or("Could not update privacy.").to_owned(),
        Ok(v) => {
            let patterns: Vec<&str> = v["forbidden_patterns"].as_array().map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
            if patterns.is_empty() {
                "No forbidden patterns. Add one with /privacy add .env".into()
            } else {
                format!("Forbidden patterns:\n{}", patterns.iter().map(|p| format!("- {p}")).collect::<Vec<_>>().join("\n"))
            }
        }
    }
}

/// The text of a `/todo` reply.
pub fn todo_reply(res: &Result<Value, String>) -> String {
    match res {
        Err(_) => "Could not run /todo.".into(),
        Ok(v) if v["ok"] != true => ["error", "usage"].iter().find_map(|k| truthy(&v[*k])).unwrap_or("Could not run /todo.").to_owned(),
        Ok(v) => ["notice", "tree", "markdown"].iter().find_map(|k| truthy(&v[*k])).unwrap_or("No todos.").to_owned(),
    }
}

/// The text of an `/images-strip` reply.
pub fn images_reply(res: &Result<Value, String>) -> String {
    match res {
        Err(_) => "Could not strip images.".into(),
        Ok(v) if v["ok"] != true => truthy(&v["error"]).unwrap_or("Could not strip images.").to_owned(),
        Ok(v) => {
            let n = v["stripped"].as_f64().unwrap_or(0.0);
            if n == 0.0 || n.is_nan() {
                "No image attachments in history.".into()
            } else {
                format!("Removed image attachments from {} history row{}.", js_num(n), if n == 1.0 { "" } else { "s" })
            }
        }
    }
}

/// The text of a `/ping` reply (`parseSessionCache`, then the React line).
pub fn ping_reply(res: &Result<Value, String>, session: &str) -> String {
    const UNAVAILABLE: &str = "Cache controls are unavailable for this session.";
    let Ok(v) = res else { return UNAVAILABLE.into() };
    let num = |k: &str| v[k].as_f64();
    let state_ok = matches!(v["state"].as_str(), Some("off" | "cold" | "warming" | "warm" | "error" | "unsupported"));
    let valid = v["session_id"].as_str() == Some(session)
        && state_ok
        && v["enabled"].is_boolean()
        && v["retain_reasoning"].is_boolean()
        && v["reason"].is_string()
        && ["refreshes", "max_refreshes", "idle_seconds", "max_spend_usd", "reserved_usd"].iter().all(|k| num(k).is_some());
    if !valid {
        return UNAVAILABLE.into();
    }
    format!(
        "Cache {}: {} {}/{} refreshes; ${:.2} reserved of ${:.2}. Idle limit: {} minutes.",
        v["state"].as_str().unwrap_or_default(),
        v["reason"].as_str().unwrap_or_default(),
        js_num(num("refreshes").unwrap_or(0.0)),
        js_num(num("max_refreshes").unwrap_or(0.0)),
        num("reserved_usd").unwrap_or(0.0),
        num("max_spend_usd").unwrap_or(0.0),
        js_num(num("idle_seconds").unwrap_or(0.0) / 60.0),
    )
}

/// A JavaScript `||` on a string field: the text when it is a non-empty string.
fn truthy(v: &Value) -> Option<&str> {
    v.as_str().filter(|s| !s.is_empty())
}

/// A number as JavaScript prints it (`5`, `1.5`).
pub(crate) fn js_num(n: f64) -> String {
    if n.fract() == 0.0 && n.abs() < 1e15 { format!("{}", n as i64) } else { format!("{n}") }
}

/// The words of the backend in an error text (`marionette_client::error_words`): the part after
/// `HTTP <status>: `, else all of it.
pub(crate) fn error_words(err: &str) -> &str {
    err.split_once("HTTP ").and_then(|(_, r)| r.split_once(": ")).map_or(err, |(_, m)| m).trim()
}

/// `formatRenderCommandErrorMessage`. The render route has no input failure code, so the text is
/// the fixed one.
const RENDER_FAILED: &str = "[error] Render failed. Please try again.";

// ---- Running a command ------------------------------------------------------------------

/// The active session, none when there is none.
fn session<S: ShellHost>(s: &S) -> Option<String> {
    s.shell().active.clone().filter(|a| !a.is_empty())
}

/// `setInput("")`.
fn clear_field<S: ComposerHost>(s: &mut S) {
    let e = s.edit_mut();
    e.replace_text(String::new());
    e.set_caret(0);
}

/// `setEditingIndex(null)`: the open edit ends, its revert stays.
fn end_edit<S: ComposerHost>(s: &mut S, tx: &mut Tx) {
    s.edit_event(crate::edit_flow::Event::EndEdit, tx);
}

/// Runs the composer text as a local command when it is one (the slash branch of `send`). True:
/// the text was a command (or a refused one), so no turn starts. Enter, Send, Steer and
/// Interrupt all come here first, as each calls React `send`.
pub fn run<S: ComposerHost>(s: &mut S, tx: &mut Tx) -> bool {
    if s.edit_flow().busy() {
        // `if (editBusy) return`: the caller does nothing either.
        return true;
    }
    let raw = s.edit().text.clone();
    let msg = mention::model_text(s.shell(), &raw);
    let custom: Vec<String> = custom_commands(s.shell().get(COMMANDS)).into_iter().map(|(n, _)| n).collect();
    let slash = classify(msg.trim(), &custom);
    let owner = session(s);
    match slash {
        Slash::None => return false,
        Slash::Ping(action) => {
            let Some(sid) = owner else { return true };
            clear_field(s);
            end_edit(s, tx);
            match action {
                None => s.act(Action::Say("Use /ping start, /ping stop, or /ping status.".into())),
                Some("status") => {
                    let path = format!("/api/session/cache?session_id={}", crate::encode(&sid));
                    wait(s, "ping", Method::Get, &path, json!({"session": sid}));
                    s.act(Action::Refresh(path));
                }
                Some(a) => {
                    s.act(Action::Post { path: SESSION_CACHE_POST.into(), body: json!({"session_id": sid, "action": a}) });
                    wait(s, "ping", Method::Post, SESSION_CACHE_POST, json!({"session": sid}));
                }
            }
        }
        Slash::Advise(_) | Slash::Advice | Slash::Routine { .. } | Slash::Routines => {
            let Some(owner) = owner else {
                s.edit_event(crate::edit_flow::Event::Notice(Some("Choose a session before using advice or routines.".into())), tx);
                return true;
            };
            if !s.images().is_empty() {
                s.edit_event(crate::edit_flow::Event::Notice(Some("Remove attachments before using advice or routine commands.".into())), tx);
                return true;
            }
            let kind = if matches!(slash, Slash::Advise(_) | Slash::Advice) { "advice" } else { "routines" };
            tools::show(s, tx, kind, &owner, "");
            let (path, body) = match &slash {
                Slash::Advice | Slash::Routines => {
                    clear_field(s);
                    return true;
                }
                Slash::Advise(q) => (ADVISE, json!({"session_id": owner, "question": q})),
                Slash::Routine { prompt, every } => (ROUTINE, json!({"session_id": owner, "prompt": prompt, "every": every})),
                _ => return true,
            };
            let key = json!([owner, msg]).to_string();
            let mut requests = s.shell().local(TOOL_REQUESTS).filter(|v| v.is_object()).cloned().unwrap_or_else(|| json!({}));
            let id = requests[key.as_str()].as_str().map(str::to_owned).unwrap_or_else(|| request_id(s));
            requests[key.as_str()] = json!(id);
            s.act(Action::Local(TOOL_REQUESTS.into(), requests));
            let mut body = body;
            body["request_id"] = json!(id);
            s.act(Action::Post { path: path.into(), body });
            wait(s, kind, Method::Post, path, json!({"session": owner, "raw": raw, "key": key}));
        }
        Slash::Clear => {
            clear_field(s);
            end_edit(s, tx);
            for i in (0..s.quotes().len()).rev() {
                s.remove_quote(i);
            }
            s.act(Action::Command("clear-transcript".into()));
        }
        Slash::New => {
            clear_field(s);
            end_edit(s, tx);
            s.act(Action::NewSession);
        }
        Slash::Todo(text) => {
            let command = if msg.starts_with('/') { msg.clone() } else { format!("/todo {text}").trim().to_owned() };
            clear_field(s);
            end_edit(s, tx);
            let mut body = json!({"command": command});
            if let Some(sid) = &owner {
                body["session_id"] = json!(sid);
            }
            s.act(Action::Post { path: TODO.into(), body });
            wait(s, "todo", Method::Post, TODO, json!({"session": owner, "typed": msg}));
        }
        Slash::Refine(text) => {
            clear_field(s);
            end_edit(s, tx);
            if text.is_empty() {
                s.local_exchange(&msg, Some("Usage: /refine <memory|rule|skill|role text>. Accept/dismiss/rollback stay on the existing refine cards.".into()));
                return true;
            }
            let command = if msg.starts_with('/') { msg.clone() } else { format!("/refine {text}") };
            s.act(Action::Post { path: REFINE.into(), body: json!({"command": command, "text": text}) });
            wait(s, "refine", Method::Post, REFINE, json!({"session": owner}));
            s.local_exchange(&msg, Some("Queued refine proposal on the existing controller.".into()));
        }
        Slash::Compact => {
            // The typed command shows as a user row, then the compaction runs.
            clear_field(s);
            end_edit(s, tx);
            s.local_exchange(&msg, None);
            s.act(Action::Command("compact-now".into()));
        }
        Slash::ImagesStrip => {
            clear_field(s);
            end_edit(s, tx);
            s.act(Action::Post { path: IMAGES_STRIP.into(), body: json!({}) });
            wait(s, "images", Method::Post, IMAGES_STRIP, json!({"session": owner, "typed": msg}));
        }
        Slash::Privacy(rest) => {
            clear_field(s);
            end_edit(s, tx);
            match privacy_body(&rest) {
                Some(body) => {
                    s.act(Action::Post { path: PRIVACY.into(), body });
                    wait(s, "privacy", Method::Post, PRIVACY, json!({"session": owner, "typed": msg}));
                }
                None => {
                    wait(s, "privacy", Method::Get, PRIVACY, json!({"session": owner, "typed": msg}));
                    s.act(Action::Refresh(PRIVACY.into()));
                }
            }
        }
        Slash::Model => {
            clear_field(s);
            end_edit(s, tx);
            s.act(Action::Local(marionette_ui::shell::OPEN_MODEL_PICKER.into(), json!(true)));
        }
        Slash::Help => {
            clear_field(s);
            end_edit(s, tx);
            modal::open_from(s, tx, modal::PALETTE);
        }
        Slash::Swarm | Slash::Terminal | Slash::Files | Slash::State => {
            clear_field(s);
            end_edit(s, tx);
            let tab = match slash {
                Slash::Swarm => "swarm",
                Slash::Terminal => "terminal",
                Slash::Files => "files",
                _ => "state",
            };
            s.act(Action::Board(BoardOp::Open(tab.into())));
        }
        Slash::Mcp => {
            // `harness-focus-tab` "mcp": the State card shows and opens its MCP section.
            clear_field(s);
            end_edit(s, tx);
            s.act(Action::Local(marionette_ui::shell::REVEAL_STATE.into(), json!("mcp")));
            s.act(Action::Board(BoardOp::Open("state".into())));
        }
        Slash::Settings => {
            clear_field(s);
            end_edit(s, tx);
            settings::open(s);
        }
        Slash::Memory => {
            // `open-memory`: Settings on Advanced with Agent Memory open (`expandAgentMemory`).
            clear_field(s);
            end_edit(s, tx);
            s.act(Action::Local(EXPAND_MEMORY.into(), json!(true)));
            settings::focus_page(s, "advanced");
        }
        Slash::Custom { name, args } => {
            s.act(Action::Post { path: RENDER.into(), body: json!({"name": name, "args": args}) });
            wait(s, "render", Method::Post, RENDER, json!({"session": owner, "raw": raw}));
        }
    }
    true
}

/// The latch of the Advanced page that opens Agent Memory (`mn_settings_advanced::EXPAND_MEMORY`).
const EXPAND_MEMORY: &str = "settings.expand_memory";

/// A request id for an advice or routine post (React `crypto.randomUUID()`): a version 4 UUID
/// from the clock, a count and the hasher seed of the process.
fn request_id<S: ShellHost>(s: &mut S) -> String {
    use std::hash::{BuildHasher, Hasher};
    let n = s.shell().local(WAIT_SEQ).and_then(Value::as_u64).unwrap_or(0);
    let mut words = [0u64; 2];
    for (i, w) in words.iter_mut().enumerate() {
        let mut h = std::collections::hash_map::RandomState::new().build_hasher();
        h.write_u64(n);
        h.write_u64(i as u64);
        h.write_u128(std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos()));
        *w = h.finish();
    }
    let b: Vec<u8> = words.iter().flat_map(|w| w.to_be_bytes()).collect();
    let hex = |r: std::ops::Range<usize>| b[r].iter().map(|x| format!("{x:02x}")).collect::<String>();
    format!("{}-{}-4{}-{:x}{}-{}", hex(0..4), hex(4..6), &hex(6..8)[1..], 8 | (b[8] & 3), &hex(8..10)[1..], hex(10..16))
}

// ---- Replies --------------------------------------------------------------------------------

#[derive(Clone, Copy)]
enum Method {
    Get,
    Post,
}

/// Records a reply to wait for. A read waits for a higher reply count of `path`. A post waits
/// for the end of the post to `path` (the app removes the old reply when the post starts).
fn wait<S: ShellHost>(s: &mut S, kind: &str, method: Method, path: &str, mut extra: Value) {
    let id = s.shell().local(WAIT_SEQ).and_then(Value::as_u64).unwrap_or(0) + 1;
    s.act(Action::Local(WAIT_SEQ.into(), json!(id)));
    let path = s.shell().expand(path);
    extra["id"] = json!(id);
    extra["kind"] = json!(kind);
    extra["path"] = json!(path);
    match method {
        Method::Get => extra["seq"] = json!(s.shell().get_seq(&path)),
        Method::Post => extra["post"] = json!(true),
    }
    let mut list = s.shell().local(WAITS).and_then(Value::as_array).cloned().unwrap_or_default();
    list.push(extra);
    s.act(Action::Local(WAITS.into(), Value::Array(list)));
}

/// The reply of a wait, when it came.
fn reply_of(shell: &marionette_ui::Shell, w: &Value) -> Option<Result<Value, String>> {
    let path = w["path"].as_str()?;
    if w["post"] == true {
        if shell.is_posting(path) {
            return None;
        }
        return shell.posted(path).cloned();
    }
    let seq = w["seq"].as_u64().unwrap_or(0);
    if shell.get_seq(path) <= seq {
        return None;
    }
    Some(match shell.get_errors.get(path) {
        Some(e) => Err(e.clone()),
        None => Ok(shell.get.get(path).cloned().unwrap_or(Value::Null)),
    })
}

/// One hidden hook for each reply that came. Its mount takes the reply.
pub fn replies<S: ComposerHost>(s: &S) -> Vec<El> {
    let Some(list) = s.shell().local(WAITS).and_then(Value::as_array) else { return Vec::new() };
    list.iter()
        .filter(|w| reply_of(s.shell(), w).is_some())
        .filter_map(|w| w["id"].as_u64())
        .map(|id| {
            el().key(format!("slash-reply-{id}")).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, tx: &mut Tx| take_reply(s, id, tx))
        })
        .collect()
}

fn take_reply<S: ComposerHost>(s: &mut S, id: u64, tx: &mut Tx) {
    let mut list = s.shell().local(WAITS).and_then(Value::as_array).cloned().unwrap_or_default();
    let Some(at) = list.iter().position(|w| w["id"].as_u64() == Some(id)) else { return };
    let Some(res) = reply_of(s.shell(), &list[at]) else { return };
    let w = list.remove(at);
    s.act(Action::Local(WAITS.into(), Value::Array(list)));
    let owner = w["session"].as_str().map(str::to_owned);
    // A reply belongs to the session the command was typed in (`replyInOwningSession`).
    let here = session(s) == owner;
    // `replyInOwningSession(typed)`: the typed command and the reply go in together. A ping
    // reply has no typed row.
    let typed = w["typed"].as_str().map(str::to_owned);
    let say = |s: &mut S, t: String| {
        if !here {
            return;
        }
        match &typed {
            Some(u) => s.local_exchange(u, Some(t)),
            None => s.act(Action::Say(t)),
        }
    };
    match w["kind"].as_str().unwrap_or_default() {
        "ping" => say(s, ping_reply(&res, owner.as_deref().unwrap_or_default())),
        "todo" => {
            if res.as_ref().is_ok_and(|v| v["todos"].is_object()) {
                s.act(Action::Refresh(marionette_ui::shell::SESSION_STATE.into()));
            }
            say(s, todo_reply(&res));
        }
        "images" => say(s, images_reply(&res)),
        "privacy" => say(s, privacy_reply(&res)),
        "refine" => {
            if let Ok(v) = &res
                && v["ok"] == true
                && let Some(p) = refine_proposal(&v["proposed"])
            {
                let mut all = crate::dock::proposals(s);
                if !all.iter().any(|q| q.id == p.id) {
                    all.push(p);
                    s.act(Action::Local(crate::dock::MEMORY_PROPOSALS.into(), crate::dock::proposals_json(&all)));
                }
            }
        }
        "render" => {
            if !here {
                return;
            }
            match res {
                Ok(v) => {
                    let raw = w["raw"].as_str().unwrap_or_default();
                    if s.edit().text == raw {
                        let prompt = v["prompt"].as_str().unwrap_or_default().to_owned();
                        let end = prompt.len();
                        let e = s.edit_mut();
                        e.replace_text(prompt);
                        e.set_caret(end);
                        e.focused = true;
                    }
                    end_edit(s, tx);
                    tx.focus(FIELD_KEY, false);
                }
                Err(_) => s.act(Action::Say(RENDER_FAILED.into())),
            }
        }
        kind @ ("advice" | "routines") => {
            let owner = owner.unwrap_or_default();
            match res {
                Ok(_) => {
                    if let Some(key) = w["key"].as_str() {
                        let mut requests = s.shell().local(TOOL_REQUESTS).cloned().unwrap_or_else(|| json!({}));
                        if let Some(m) = requests.as_object_mut() {
                            m.remove(key);
                        }
                        s.act(Action::Local(TOOL_REQUESTS.into(), requests));
                    }
                    if !here {
                        return;
                    }
                    if s.edit().text == w["raw"].as_str().unwrap_or_default() {
                        clear_field(s);
                    }
                    tools::set(s, kind, &owner, "");
                }
                Err(e) => {
                    if here {
                        let words = error_words(&e);
                        let text = if words.is_empty() { "Request failed; retry uses the same request ID." } else { words };
                        tools::set(s, kind, &owner, text);
                    }
                }
            }
        }
        _ => {}
    }
}

/// The proposal of a refine reply (`prop.id && (prop.text || "").trim()`).
fn refine_proposal(p: &Value) -> Option<crate::dock::Proposal> {
    let id = p["id"].as_str().filter(|s| !s.is_empty())?;
    let text = p["text"].as_str().map(str::trim).filter(|s| !s.is_empty())?;
    let f = |k: &str, d: &str| p[k].as_str().filter(|s| !s.is_empty()).unwrap_or(d).to_owned();
    Some(crate::dock::Proposal {
        id: id.to_owned(),
        text: text.to_owned(),
        category: f("category", "general"),
        refine: Some((f("kind", "memory"), f("scope", "global"))),
    })
}

// ---- The menu -----------------------------------------------------------------------------

/// The menu of the slash query, when the trigger is a slash.
pub fn menu_of<S: ShellHost>(s: &S, query: &str) -> Menu {
    let all = merged(&custom_commands(s.shell().get(COMMANDS)));
    slash_menu(&all, query, &prefs(s))
}

/// The selected row for `query` (0 for a new query), clamped to `n` rows.
fn selected<S: ShellHost>(s: &S, query: &str, n: usize) -> usize {
    let v = s.shell().local(SELECTED);
    let i = v.filter(|v| v["q"].as_str() == Some(query)).and_then(|v| v["i"].as_u64()).unwrap_or(0) as usize;
    i.min(n.saturating_sub(1))
}

fn select<S: ShellHost>(s: &mut S, query: &str, i: usize) {
    let now = s.shell().local(SELECTED);
    if now.and_then(|v| v["q"].as_str()) != Some(query) || now.and_then(|v| v["i"].as_u64()) != Some(i as u64) {
        s.act(Action::Local(SELECTED.into(), json!({"q": query, "i": i})));
    }
}

/// `insertSlashCommand`: one more use, the field becomes "<cmd> " with the caret at the end.
fn insert<S: ComposerHost>(s: &mut S, cmd: &str, tx: &mut Tx) {
    record_use(s, cmd);
    let next = format!("{cmd} ");
    let end = next.len();
    let e = s.edit_mut();
    e.replace_text(next.clone());
    e.set_caret(end);
    e.focused = true;
    mention::dismiss(s, &next);
    tx.focus(FIELD_KEY, false);
}

/// The keys of an open slash menu with rows (`handleKeyDown`): the arrows move and Enter picks.
/// With no row, the keys go on (Enter sends).
pub fn on_key<S: ComposerHost>(s: &mut S, query: &str, key: &KeyEvent, tx: &mut Tx) -> bool {
    let menu = menu_of(s, query);
    let n = menu.items.len();
    if n == 0 {
        return false;
    }
    let i = selected(s, query, n);
    let mut go = |s: &mut S, i: usize| {
        select(s, query, i);
        tx.scroll_into_view_in("composer-slash-scroll", format!("slash-{}", menu.items[i].cmd));
    };
    match key.key {
        Key::Down => go(s, (i + 1) % n),
        Key::Up => go(s, (i + n - 1) % n),
        Key::Enter => {
            if !tx.key_repeat() {
                insert(s, &menu.items[i].cmd, tx);
            }
        }
        _ => return false,
    }
    true
}

const CMD_TYPE: TextStyle = tokens::mono(11.5, 600.0).lh(17.25);
const DESC_TYPE: TextStyle = tokens::ui(10.5, 400.0).lh(15.75);
const EMPTY_TYPE: TextStyle = tokens::ui(11.0, 400.0).lh(16.5);
const FOOT_TYPE: TextStyle = tokens::ui(10.0, 400.0).lh(15.0);
/// `w-[340px]`, `max-h-[260px]`.
const MENU_W: f32 = 340.0;
const LIST_MAX_H: f32 = 260.0;

/// The surface that both suggestion lists use: `bg-panel border border-edge rounded-xl
/// shadow-2xl`, above the card at `left-2 bottom-full mb-1.5`.
pub(crate) fn popup(key: &'static str) -> El {
    let c = colors();
    let radius = tokens::rem(0.75);
    col()
        .key(key)
        .padding(1.0)
        .radius(radius)
        .fill(c.panel)
        .border(1.0, c.edge)
        // `shadow-2xl`: `0 25px 50px -12px` at 25% black.
        .box_shadow(Shadow { y: 25.0, blur: 50.0, spread: -12.0, color: Color::BLACK.alpha(0.25), ..Shadow::default() })
        .clip_rounded(radius)
        .preserve_focus_on_press(true)
}

/// Places a list over the card: `absolute left-2 bottom-full mb-1.5`.
pub(crate) fn place(list: El) -> El {
    row().key("composer-suggest-place").pl(tokens::rem(0.5)).child(list).anchored("composer-card", rune::Side::Top, rune::Align::Start, tokens::rem(0.375))
}

/// The slash menu.
pub fn view<S: ComposerHost>(s: &S, query: &str) -> El {
    let c = colors();
    let p = prefs(s);
    let menu = menu_of(s, query);
    let sel = selected(s, query, menu.items.len());
    let mut list = col().key("composer-slash-list").role("listbox").label("Commands").w_full().py(tokens::rem(0.25));
    if menu.items.is_empty() {
        list = list.child(row().key("slash-no-matches").px(tokens::rem(0.75)).py(tokens::rem(0.5)).child(text("No matches").font(body(EMPTY_TYPE)).color(c.muted)));
    }
    for (i, item) in menu.items.iter().enumerate() {
        let on = i == sel;
        let q = query.to_owned();
        let cmd = item.cmd.clone();
        list = list.child(
            row()
                .key(format!("slash-{}", item.cmd))
                .role("option")
                .label(item.cmd.clone())
                .w_full()
                .gap(tokens::rem(0.5))
                .px(tokens::rem(0.75))
                .py(tokens::rem(0.375))
                .center_y()
                .fill(if on { c.panel2 } else { Color::TRANSPARENT })
                .hover(if on { Color::TRANSPARENT } else { c.panel2.alpha(0.5) })
                .motion(fast())
                .cursor(rune::Cursor::Pointer)
                .child(text(item.cmd.clone()).font(body(CMD_TYPE)).color(if on { c.accent } else { c.txt.alpha(0.9) }).nowrap())
                .child(text(item.desc.clone()).font(body(DESC_TYPE)).color(c.muted).nowrap().truncate().min_w(0.0).shrink().help(item.desc.clone()))
                .on_pointer_move(move |s: &mut S, _| select(s, &q, i))
                .on_press(move |s: &mut S, tx: &mut Tx| insert(s, &cmd, tx)),
        );
    }
    let footer_text = if menu.more > 0 { format!("{} more: type to filter", menu.more) } else { "Cmd+K for all actions".to_owned() };
    let help = if p.expert {
        "Expert mode is on: the menu shows internal commands. Click to hide them.".to_owned()
    } else {
        format!("Expert mode is off. Click to show {} internal {}.", menu.internal, if menu.internal == 1 { "command" } else { "commands" })
    };
    let hot = s.shell().local(HOVER).and_then(Value::as_str) == Some("expert");
    let (ink, edge, fill) = if p.expert {
        (c.accent, c.accent.alpha(0.4), c.accent.alpha(0.15))
    } else if hot {
        (c.muted, c.edge2, Color::TRANSPARENT)
    } else {
        (c.faint, c.edge.alpha(0.5), Color::TRANSPARENT)
    };
    let expert = row()
        .key("slash-expert")
        .role("button")
        .label("Expert")
        .help(help)
        .px(tokens::rem(0.375) + 1.0)
        .radius(999.0)
        .border(1.0, edge)
        .fill(fill)
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .child(text("Expert").font(body(FOOT_TYPE)).color(ink))
        .on_hover_change(|s: &mut S, inside: bool, _: &mut Tx| {
            s.act(Action::Local(HOVER.into(), if inside { json!("expert") } else { Value::Null }));
        })
        .on_press(|s: &mut S, _: &mut Tx| {
            let on = prefs(s).expert;
            set_expert(s, !on);
        });
    let footer = row()
        .key("slash-footer")
        .w_full()
        .gap(tokens::rem(0.5))
        .px(tokens::rem(0.75))
        .pt(tokens::rem(0.25) + 1.0)
        .pb(tokens::rem(0.25))
        .center_y()
        .justify_between()
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.4))
        .child(text(footer_text).font(body(FOOT_TYPE)).color(c.faint))
        .child(expert);
    let surface = popup("composer-slash-menu")
        .w(MENU_W.min(crate::card_max_w() - tokens::rem(1.0)))
        .child(col().key("composer-slash-scroll").w_full().max_h(LIST_MAX_H).scroll(rune::ScrollSpec::default()).child(list))
        .child(footer);
    place(surface)
}

/// While the menu is open, `GET /api/commands` runs again for each new query (the React effect
/// on `slashSearch`), and the list shows its selected row.
pub fn refresh_hook<S: ShellHost>(query: &str) -> El {
    let q = query.to_owned();
    el().key(format!("slash-commands-{query}")).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, tx: &mut Tx| {
        s.act(Action::Refresh(COMMANDS.into()));
        let menu = menu_of(s, &q);
        if let Some(item) = menu.items.get(selected(s, &q, menu.items.len())) {
            tx.scroll_into_view_in("composer-slash-scroll", format!("slash-{}", item.cmd));
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A host that records the actions, the exchanges and the edit events.
    #[derive(Default)]
    struct Rec {
        shell: marionette_ui::Shell,
        edit: rune::TextEdit,
        spare: rune::TextEdit,
        acts: Vec<Action>,
        exchanges: Vec<(String, Option<String>)>,
        events: Vec<crate::edit_flow::Event>,
    }

    impl ShellHost for Rec {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            if let Action::Local(k, v) = &action {
                self.shell.local.insert(k.clone(), v.clone());
            }
            self.acts.push(action);
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.spare
        }
    }

    impl ComposerHost for Rec {
        fn edit(&self) -> &rune::TextEdit {
            &self.edit
        }
        fn edit_mut(&mut self) -> &mut rune::TextEdit {
            &mut self.edit
        }
        fn busy(&self) -> bool {
            false
        }
        fn send(&mut self, _: &mut Tx) {}
        fn stop(&mut self, _: &mut Tx) {}
        fn edit_event(&mut self, event: crate::edit_flow::Event, _: &mut Tx) {
            self.events.push(event);
        }
        fn local_exchange(&mut self, user: &str, reply: Option<String>) {
            self.exchanges.push((user.to_owned(), reply));
        }
    }

    fn typed(text: &str) -> Rec {
        let mut r = Rec { edit: rune::TextEdit::new(text), ..Rec::default() };
        r.shell.active = Some("s1".into());
        r
    }

    #[test]
    fn a_command_ends_the_edit_and_echoes_the_typed_text() {
        let mut r = typed("/refine keep tests short");
        assert!(run(&mut r, &mut Tx::default()));
        assert_eq!(r.edit.text, "");
        assert_eq!(r.events, vec![crate::edit_flow::Event::EndEdit]);
        assert_eq!(r.exchanges, vec![("/refine keep tests short".to_owned(), Some("Queued refine proposal on the existing controller.".to_owned()))]);
        assert!(r.acts.iter().any(|a| matches!(a, Action::Post { path, .. } if path == REFINE)));

        let mut r = typed("/compact");
        assert!(run(&mut r, &mut Tx::default()));
        assert_eq!(r.exchanges, vec![("/compact".to_owned(), None)]);
        assert!(r.acts.iter().any(|a| matches!(a, Action::Command(c) if c == "compact-now")));
    }

    #[test]
    fn a_plain_text_is_not_a_command() {
        let mut r = typed("hello there");
        assert!(!run(&mut r, &mut Tx::default()));
        assert_eq!(r.edit.text, "hello there");
        assert!(r.events.is_empty() && r.acts.is_empty());
    }

    #[test]
    fn a_reply_shows_with_the_typed_command_in_its_session_only() {
        let mut r = typed("/privacy");
        run(&mut r, &mut Tx::default());
        // The GET reply comes: its count goes up.
        let path = r.shell.expand(PRIVACY);
        r.shell.store_get(path, Ok(json!({"ok": true, "forbidden_patterns": [".env"]})));
        let id = r.shell.local(WAITS).and_then(|v| v[0]["id"].as_u64()).expect("a wait");
        take_reply(&mut r, id, &mut Tx::default());
        assert_eq!(r.exchanges, vec![("/privacy".to_owned(), Some("Forbidden patterns:\n- .env".to_owned()))]);
    }

    #[test]
    fn a_reply_after_a_session_switch_is_dropped() {
        let mut r = typed("/privacy");
        run(&mut r, &mut Tx::default());
        r.shell.active = Some("s2".into());
        let path = r.shell.expand(PRIVACY);
        r.shell.store_get(path, Ok(json!({"ok": true, "forbidden_patterns": []})));
        let id = r.shell.local(WAITS).and_then(|v| v[0]["id"].as_u64()).expect("a wait");
        take_reply(&mut r, id, &mut Tx::default());
        assert!(r.exchanges.is_empty());
        assert!(!r.acts.iter().any(|a| matches!(a, Action::Say(_))));
    }

    fn names(m: &Menu) -> Vec<&str> {
        m.items.iter().map(|c| c.cmd.as_str()).collect()
    }

    #[test]
    fn routine_form_needs_a_prompt_and_an_interval() {
        assert_eq!(classify("check the build --every 5m", &[]), Slash::Routine { prompt: "check the build".into(), every: "5m".into() });
        assert_eq!(classify("a  --every\t1h", &[]), Slash::Routine { prompt: "a".into(), every: "1h".into() });
        assert_eq!(classify("--every 5m", &[]), Slash::None);
        assert_eq!(classify("check --every", &[]), Slash::None);
        assert_eq!(classify("check--every 5m", &[]), Slash::None);
        assert_eq!(classify("check --every 5m now", &[]), Slash::None);
        // A slash text is never a routine.
        assert_eq!(classify("/todo add x --every 5m", &[]), Slash::Todo("add x --every 5m".into()));
        assert_eq!(classify("hello", &[]), Slash::None);
    }

    #[test]
    fn commands_classify_as_react_does() {
        assert_eq!(classify("/advise is this right?", &[]), Slash::Advise("is this right?".into()));
        assert_eq!(classify("/new", &[]), Slash::New);
        assert_eq!(classify("/new and more", &[]), Slash::New);
        assert_eq!(classify("/ping", &[]), Slash::Ping(Some("status")));
        assert_eq!(classify("/ping start", &[]), Slash::Ping(Some("start")));
        assert_eq!(classify("/ping start now", &[]), Slash::Ping(None));
        assert_eq!(classify("/ping go", &[]), Slash::Ping(None));
        assert_eq!(classify("/newx", &[]), Slash::None);
        assert_eq!(classify("/review the diff", &["review".into()]), Slash::Custom { name: "review".into(), args: "the diff".into() });
        // A custom command cannot take a built-in name.
        assert_eq!(classify("/model", &["model".into()]), Slash::Model);
        assert_eq!(classify("/review", &[]), Slash::None);
    }

    #[test]
    fn empty_query_shows_top_eight_by_use() {
        let all = merged(&[]);
        assert_eq!(merged(&[("files".into(), "Mine".into())]), all, "a built-in name has one row");
        let p = Prefs::default();
        let m = slash_menu(&all, "", &p);
        assert_eq!(names(&m), ["/new", "/compact", "/clear", "/todo", "/advise", "/routines", "/privacy", "/help"]);
        assert_eq!((m.more, m.internal), (2, 2));
        let mut p = Prefs::default();
        p.uses.insert("/advice".into(), 3);
        p.uses.insert("/clear".into(), 3);
        let m = slash_menu(&all, "", &p);
        // Ties keep the default order.
        assert_eq!(names(&m)[..3], ["/clear", "/advice", "/new"]);
        p.expert = true;
        let m = slash_menu(&all, "", &p);
        assert_eq!((m.more, m.internal), (4, 0));
    }

    #[test]
    fn a_query_lists_prefix_matches_and_hidden_exact_names() {
        let all = merged(&[("review".into(), "Review a diff".into()), ("example".into(), "Example custom command".into())]);
        let p = Prefs::default();
        assert_eq!(names(&slash_menu(&all, "a", &p)), ["/advise", "/advice"]);
        assert_eq!(names(&slash_menu(&all, "mod", &p)), Vec::<&str>::new());
        assert_eq!(names(&slash_menu(&all, "MODEL", &p)), ["/model"]);
        assert_eq!(names(&slash_menu(&all, "rev", &p)), ["/review"]);
        assert_eq!(slash_menu(&all, "rev", &p).items[0].desc, "Review a diff (custom)");
        // The seeded sample is expert only.
        assert_eq!(names(&slash_menu(&all, "ex", &p)), Vec::<&str>::new());
        assert_eq!(slash_menu(&all, "", &p).internal, 3);
    }

    #[test]
    fn prefs_drop_bad_counts() {
        let p = parse_prefs(Some(&json!({"expert": true, "uses": {"/new": 2.7, "new": 4, "/x": -1, "/y": "3"}})));
        assert!(p.expert);
        assert_eq!(p.uses.len(), 1);
        assert_eq!(p.uses["/new"], 2);
        assert_eq!(parse_prefs(Some(&json!("junk"))), Prefs::default());
        assert!(!parse_prefs(Some(&json!({"expert": "yes"}))).expert);
    }

    #[test]
    fn privacy_actions() {
        assert_eq!(privacy_body(""), None);
        assert_eq!(privacy_body("list"), None);
        assert_eq!(privacy_body("add"), None);
        assert_eq!(privacy_body("ADD .env  secrets/*"), Some(json!({"action": "add", "pattern": ".env secrets/*"})));
        assert_eq!(privacy_body("remove .env"), Some(json!({"action": "remove", "pattern": ".env"})));
        assert_eq!(privacy_body("set"), Some(json!({"action": "set", "patterns": []})));
        assert_eq!(privacy_reply(&Ok(json!({"ok": true, "forbidden_patterns": [".env", "*.pem"]}))), "Forbidden patterns:\n- .env\n- *.pem");
        assert_eq!(privacy_reply(&Ok(json!({"ok": true}))), "No forbidden patterns. Add one with /privacy add .env");
        assert_eq!(privacy_reply(&Ok(json!({"ok": false, "error": ""}))), "Could not update privacy.");
        assert_eq!(privacy_reply(&Err("x".into())), "Could not update privacy.");
    }

    #[test]
    fn replies_follow_the_react_fallbacks() {
        assert_eq!(todo_reply(&Ok(json!({"ok": false, "usage": "Use /todo add"}))), "Use /todo add");
        assert_eq!(todo_reply(&Ok(json!({"ok": true, "notice": "", "tree": "- a"}))), "- a");
        assert_eq!(todo_reply(&Ok(json!({"ok": true}))), "No todos.");
        assert_eq!(todo_reply(&Err("x".into())), "Could not run /todo.");
        assert_eq!(images_reply(&Ok(json!({"ok": true, "stripped": 1}))), "Removed image attachments from 1 history row.");
        assert_eq!(images_reply(&Ok(json!({"ok": true, "stripped": 3}))), "Removed image attachments from 3 history rows.");
        assert_eq!(images_reply(&Ok(json!({"ok": true}))), "No image attachments in history.");
        assert_eq!(images_reply(&Err("HTTP 409".into())), "Could not strip images.");
    }

    #[test]
    fn ping_reply_checks_the_cache_shape() {
        let v = json!({"session_id": "s1", "state": "warm", "enabled": true, "retain_reasoning": false, "reason": "ok",
            "refreshes": 2, "max_refreshes": 10, "idle_seconds": 90, "max_spend_usd": 1, "reserved_usd": 0.125});
        assert_eq!(ping_reply(&Ok(v.clone()), "s1"), "Cache warm: ok 2/10 refreshes; $0.12 reserved of $1.00. Idle limit: 1.5 minutes.");
        assert_eq!(ping_reply(&Ok(v.clone()), "s2"), "Cache controls are unavailable for this session.");
        let mut bad = v;
        bad["state"] = json!("hot");
        assert_eq!(ping_reply(&Ok(bad), "s1"), "Cache controls are unavailable for this session.");
    }

    #[test]
    fn request_ids_are_uuid_shaped_and_differ() {
        #[derive(Default)]
        struct H {
            shell: marionette_ui::Shell,
            spare: rune::TextEdit,
        }
        impl ShellHost for H {
            fn shell(&self) -> &marionette_ui::Shell {
                &self.shell
            }
            fn act(&mut self, a: Action) {
                if let Action::Local(k, v) = a {
                    self.shell.local.insert(k, v);
                }
            }
            fn field(&self, _: &str) -> Option<&rune::TextEdit> {
                None
            }
            fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
                &mut self.spare
            }
        }
        let mut h = H::default();
        let a = request_id(&mut h);
        let b = request_id(&mut h);
        assert_ne!(a, b);
        let parts: Vec<&str> = a.split('-').collect();
        assert_eq!(parts.iter().map(|p| p.len()).collect::<Vec<_>>(), [8, 4, 4, 4, 12]);
        assert!(parts[2].starts_with('4'));
    }

    #[test]
    fn error_words_take_the_backend_text() {
        assert_eq!(error_words("/api/session/advise: HTTP 409: busy now"), "busy now");
        assert_eq!(error_words("connection refused"), "connection refused");
    }
}
