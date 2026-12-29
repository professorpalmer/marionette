//! The MCP card body (React `components/McpPane.tsx`, embedded): the summary line with the Add
//! button, the server list, the add form, and the resizable "Available tools" list.
//!
//! Each action posts and reads the reply with `Shell::posted`. The app fetches the server list
//! again after the reply, as React calls `refresh()` after each action.

use crate::kit::{self, Bar, CHECK, PLAY, PLUS, REFRESH, SQUARE, TRASH, X, code, dot, fade, flag, hline, sans, save_flag, scroller, set_flag, stored, wider};
use marionette_ui::tokens::{colors, hex, rem, viewport};
use marionette_ui::{Action, ShellHost};
use rune::{Drag, El, Key, KeyEvent, Phase,TextEdit, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// `api.mcp()`: `{servers, tools}`.
pub const LIST: &str = "/api/mcp";
/// `api.mcpCatalog()`: `{catalog: {name: {command, args, env_hint, desc}}}`.
pub const CATALOG: &str = "/api/mcp/catalog";

/// Local keys.
const ADDING: &str = "state.mcp.adding";
/// The server actions with no result yet, oldest first: `[{name, kind}, ...]`. The first one
/// of each kind is in flight, and the others of that kind wait: the client keeps one reply for each
/// path.
const RUNS: &str = "state.mcp.runs";
/// React `busy`: the server name of the newest action. The end of any action clears it.
const BUSY: &str = "state.mcp.busy";
/// React `actionError`: each start clears it, and each failure sets it.
const ERROR: &str = "state.mcp.error";
/// The server actions (`/api/mcp/<kind>`).
const KINDS: [&str; 4] = ["start", "stop", "refresh", "remove"];
/// The running or last add: `{name}`.
const ADD: &str = "state.mcp.add";
/// React `MCP_TOOLS_COLLAPSED_KEY` and `MCP_TOOLS_HEIGHT_KEY` (`localStorage`).
const TOOLS_COLLAPSED: &str = "pmharness.mcpPane.toolsCollapsed";
const TOOLS_HEIGHT_KEY: &str = "pmharness.mcpPane.toolsHeight.v1";
/// Local key: the height during a drag (React `toolsHeight` state). The end of the drag saves it.
const TOOLS_HEIGHT: &str = "state.mcp.toolsHeight";
/// Text fields of the add form.
const NAME: &str = "state.mcp.name";
const URL: &str = "state.mcp.url";
const COMMAND: &str = "state.mcp.command";
const ARGS: &str = "state.mcp.args";
const ENV: &str = "state.mcp.env";

/// `MCP_TOOLS_MIN_HEIGHT` and `MCP_TOOLS_DEFAULT_HEIGHT`.
const TOOLS_MIN: f32 = 96.0;
const TOOLS_DEFAULT: f32 = 176.0;
/// Tailwind preflight `::placeholder` color (`#9ca3af`).
const PLACEHOLDER: &str = "#9ca3af";

thread_local! {
    static SERVER_BAR: Bar = Bar::new();
    static TOOLS_BAR: Bar = Bar::new();
}

/// The server rows of `GET /api/mcp`.
pub fn servers<S: ShellHost>(s: &S) -> Vec<Value> {
    s.shell().get(LIST).and_then(|v| v.get("servers")).and_then(Value::as_array).cloned().unwrap_or_default()
}

fn tools<S: ShellHost>(s: &S) -> Vec<Value> {
    s.shell().get(LIST).and_then(|v| v.get("tools")).and_then(Value::as_array).cloned().unwrap_or_default()
}

fn str_of<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or_default()
}

/// `serverLifecycle`.
fn lifecycle(v: &Value) -> &str {
    match str_of(v, "lifecycle") {
        l @ ("running" | "idle" | "stopped" | "error") => l,
        _ if v.get("running").and_then(Value::as_bool).unwrap_or(false) => "running",
        _ if !str_of(v, "error").is_empty() => "error",
        _ => "idle",
    }
}

/// `formatMcpHeaderSummary`.
fn summary(servers: &[Value]) -> String {
    if servers.is_empty() {
        return "No servers".into();
    }
    let n = |l: &str| servers.iter().filter(|v| lifecycle(v) == l).count();
    let (running, idle, stopped, error) = (n("running"), n("idle"), n("stopped"), n("error"));
    if idle > 0 {
        let mut parts = Vec::new();
        for (count, word) in [(running, "running"), (idle, "idle"), (stopped, "stopped"), (error, "error")] {
            if count > 0 {
                parts.push(format!("{count} {word}"));
            }
        }
        return parts.join(", ");
    }
    format!("{running}/{} running", servers.len())
}

/// `formatLastInvocation`.
fn last_call(v: &Value) -> Option<(String, bool)> {
    let inv = v.get("last_invocation")?;
    let tool = str_of(inv, "tool");
    if tool.is_empty() {
        return None;
    }
    let at = str_of(inv, "at");
    let when = if at.is_empty() { String::new() } else { format!(" \u{b7} {at}") };
    if inv.get("ok").and_then(Value::as_bool).unwrap_or(false) {
        return Some((format!("Last call: {tool} ok{when}"), true));
    }
    let err = match str_of(inv, "error").trim() {
        "" => "failed",
        e => e,
    };
    Some((format!("Last call: {tool} failed \u{2014} {err}{when}"), false))
}

/// The error text of a post reply, if the post failed. `check_ok`: a `{ok: false}` reply is a
/// failure too (React reads `r.ok` after start, refresh and add, not after stop and remove).
fn post_error(reply: &Result<Value, String>, check_ok: bool) -> Option<String> {
    match reply {
        Ok(v) if check_ok && v.get("ok").and_then(Value::as_bool) == Some(false) => Some(str_of(v, "error").to_owned()),
        Ok(_) => None,
        // `marionette_client` puts `<path>: HTTP <status>: ` before the backend error.
        Err(e) => Some(e.rsplit_once(": HTTP ").and_then(|(_, rest)| rest.split_once(": ")).map_or(e.as_str(), |(_, m)| m).to_owned()),
    }
}

fn local_text<'a, S: ShellHost>(s: &'a S, key: &str) -> Option<&'a str> {
    s.shell().local(key).and_then(Value::as_str)
}

fn runs<S: ShellHost>(s: &S) -> Vec<Value> {
    s.shell().local(RUNS).and_then(Value::as_array).cloned().unwrap_or_default()
}

fn send<S: ShellHost>(s: &mut S, kind: &str, name: &str) {
    s.act(Action::Post { path: format!("/api/mcp/{kind}"), body: json!({"name": name}) });
}

/// Starts an action, or puts it behind the actions of its kind.
fn run<S: ShellHost>(s: &mut S, kind: &str, name: &str) {
    let mut list = runs(s);
    let first = !list.iter().any(|r| str_of(r, "kind") == kind);
    list.push(json!({"name": name, "kind": kind}));
    s.act(Action::Local(RUNS.into(), json!(list)));
    s.act(Action::Local(BUSY.into(), json!(name)));
    s.act(Action::Local(ERROR.into(), Value::Null));
    if first {
        send(s, kind, name);
    }
}

/// The end of the first action of `kind`: its error, and the start of the next one.
fn finish<S: ShellHost>(s: &mut S, kind: &str, reply: &Result<Value, String>) {
    let mut list = runs(s);
    let Some(at) = list.iter().position(|r| str_of(r, "kind") == kind) else { return };
    let done = list.remove(at);
    let next = list.iter().find(|r| str_of(r, "kind") == kind).map(|r| str_of(r, "name").to_owned());
    if let Some(e) = post_error(reply, matches!(kind, "start" | "refresh")) {
        let e = if e.trim().is_empty() { format!("Failed to {kind} {}", str_of(&done, "name")) } else { e };
        s.act(Action::Local(ERROR.into(), json!(e)));
    }
    s.act(Action::Local(BUSY.into(), Value::Null));
    s.act(Action::Local(RUNS.into(), json!(list)));
    s.act(Action::ForgetPost(format!("/api/mcp/{kind}")));
    if let Some(name) = next {
        send(s, kind, &name);
    }
}

/// Runs [`finish`] for each action whose reply is in. The app calls it on each poll, so a waiting
/// action goes out also when the card is shut. Returns true when something changed.
pub fn sync<S: ShellHost>(s: &mut S) -> bool {
    let list = runs(s);
    let mut changed = false;
    for kind in KINDS {
        let path = format!("/api/mcp/{kind}");
        if !list.iter().any(|r| str_of(r, "kind") == kind) || s.shell().is_posting(&path) {
            continue;
        }
        let Some(reply) = s.shell().posted(&path).cloned() else { continue };
        finish(s, kind, &reply);
        changed = true;
    }
    changed
}

/// The add and whether it is done. A done add whose server is not in the list failed.
struct AddState {
    ok: bool,
    /// React `fail(r.error || "failed to add")`.
    error: Option<String>,
}

const ADD_PATH: &str = "/api/mcp/add";

fn add_state<S: ShellHost>(s: &S) -> Option<AddState> {
    s.shell().local(ADD).filter(|v| !v.is_null())?;
    if s.shell().is_posting(ADD_PATH) {
        return None;
    }
    let error = post_error(s.shell().posted(ADD_PATH)?, true).map(|e| if e.trim().is_empty() { "failed to add".to_owned() } else { e });
    Some(AddState { ok: error.is_none(), error })
}

fn add_running<S: ShellHost>(s: &S) -> bool {
    s.shell().local(ADD).is_some_and(|v| !v.is_null()) && add_state(s).is_none()
}

/// The form is open: the user opened it, and no add closed it.
fn adding<S: ShellHost>(s: &S) -> bool {
    s.shell().local(ADDING).and_then(Value::as_bool).unwrap_or(false) && !add_state(s).is_some_and(|a| a.ok)
}

/// The pane: summary line, servers, tools.
pub fn pane<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let list = servers(s);
    let open = adding(s);
    let plus = el()
        .key("state-mcp-add")
        .role("button")
        .label(if open { "Cancel add" } else { "Add MCP server" })
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .size(14.0, 14.0)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            if open {
                set_flag(s, ADDING, false);
            } else {
                open_form(s);
            }
        })
        .child(icon(&PLUS, 14.0).key("glyph").color(c.muted).group_color(c.txt));
    let head = row()
        .key("state-mcp-head")
        .w_full()
        .px(rem(0.5))
        .py(rem(0.25))
        .center_y()
        .justify_between()
        .child(text(summary(&list)).key("summary").font(sans(9.0, 400.0, 13.5)).color(c.faint).single_line())
        .child(plus);

    let mut body = col().key("state-mcp-servers").w_full().padding(rem(0.5)).gap(rem(0.375));
    if let Some(err) = local_text(s, ERROR) {
        body = body.child(
            row()
                .key("state-mcp-error")
                .role("alert")
                .w_full()
                .px(rem(0.5) + 1.0)
                .py(rem(0.375) + 1.0)
                .radius(rem(0.25))
                .fill(c.risk.alpha(0.1))
                .border(1.0, c.risk.alpha(0.35))
                .child(text(format!("Action failed: {err}")).key("text").font(sans(10.0, 400.0, 13.75)).color(c.risk).wrap().w_full()),
        );
    }
    if list.is_empty() && !open {
        body = body.child(
            text("No MCP servers yet. Add github, aws, vercel, a browser controller, or a Docker HTTP URL (e.g. http://localhost:8085/mcp). Discord bot recipe (optional, not built-in): docs/features/discord-mcp.md in the Marionette repo.")
                .key("state-mcp-empty")
                .font(sans(11.0, 400.0, 17.875))
                .color(c.faint)
                .align(rune::Align::Center)
                .wrap()
                .w_full()
                .px(rem(0.75))
                .mt(rem(0.5)),
        );
    }
    let busy_name = local_text(s, BUSY);
    for (i, v) in list.iter().enumerate() {
        body = body.child(server_row::<S>(i, v, busy_name == Some(str_of(v, "name"))));
    }
    if open {
        body = body.child(add_form::<S>(s));
    }
    let servers_box = SERVER_BAR.with(|b| scroller::<S>("state-mcp-scroll", b, body)).min_h(rem(1.0));
    let mut pane = col().key("state-mcp-pane").w_full().grow(1.0).min_h(0.0).child(head).child(servers_box);
    let t = tools(s);
    if !t.is_empty() {
        pane = pane.child(tools_section::<S>(s, &t));
    }
    pane
}

/// Opens the add form empty, as a new React `AddForm` mounts.
fn open_form<S: ShellHost>(s: &mut S) {
    for (k, v) in [(NAME, ""), (URL, ""), (COMMAND, "npx"), (ARGS, ""), (ENV, "")] {
        *s.field_mut(k) = TextEdit::new(v);
    }
    s.act(Action::Local(ADD.into(), Value::Null));
    s.act(Action::ForgetPost(ADD_PATH.into()));
    set_flag(s, ADDING, true);
}

/// One server: dot, name, transport, status, Refresh, Start or Stop, Remove; then the command,
/// the server error and the last tool call.
fn server_row<S: ShellHost>(i: usize, v: &Value, busy: bool) -> El {
    let c = colors();
    let name = str_of(v, "name").to_owned();
    let lc = lifecycle(v);
    let fill = match lc {
        "running" => c.good,
        "error" => c.risk,
        _ => c.faint,
    };
    let status = match lc {
        "running" => format!("{} tools", v.get("tools").and_then(Value::as_i64).unwrap_or(0)),
        "idle" => "idle".into(),
        _ => "stopped".into(),
    };
    let mut title = row()
        .key("title")
        .gap(rem(0.375))
        .center_y()
        .grow(1.0)
        .min_w(0.0)
        .clip_x()
        .child(text(name.clone()).key("name").font(sans(12.0, 500.0, 18.0)).color(c.txt).single_line().shrink_by(0.0));
    let transport = str_of(v, "transport");
    if !transport.is_empty() {
        title = title.child(
            row()
                .key("transport")
                .shrink_by(0.0)
                .px(rem(0.25) + 1.0)
                .py(rem(0.125) + 1.0)
                .radius(rem(0.25))
                .fill(c.panel)
                .border(1.0, c.edge)
                .child(text(transport.to_uppercase()).key("text").font(code(8.5, 500.0, 12.75).tracking(8.5 * 0.05)).color(c.faint).single_line()),
        );
    }
    let running = v.get("running").and_then(Value::as_bool).unwrap_or(false);
    let (n1, n2, n3) = (name.clone(), name.clone(), name.clone());
    let toggle = if running {
        kit::icon_button::<S>("stop", &SQUARE, 12.0, c.warn, "Stop", busy, move |s: &mut S| run(s, "stop", &n2))
    } else {
        kit::icon_button::<S>("start", &PLAY, 12.0, c.good, "Start", busy, move |s: &mut S| run(s, "start", &n2))
    };
    let line = row()
        .key("line")
        .w_full()
        .gap(rem(0.5))
        .center_y()
        .child(dot("dot", fill))
        .child(title)
        .child(text(status).key("status").font(sans(10.0, 400.0, 15.0)).color(c.faint).single_line())
        .child(kit::icon_button::<S>("refresh", &REFRESH, 12.0, c.txt, "Refresh (reconnect and rediscover tools)", busy, move |s: &mut S| run(s, "refresh", &n1)))
        .child(toggle)
        .child(kit::icon_button::<S>("remove", &TRASH, 12.0, c.risk, "Remove", busy, move |s: &mut S| run(s, "remove", &n3)));
    let mut card = col()
        .key(format!("state-mcp-server-{i}"))
        .w_full()
        .padding(rem(0.5) + 1.0)
        .radius(rem(0.5))
        .fill(c.panel2.alpha(0.4))
        .border(1.0, c.edge)
        .child(line)
        .child(text(str_of(v, "command").to_owned()).key("command").font(code(10.0, 400.0, 15.0)).color(c.faint).single_line().truncate().w_full().mt(rem(0.125)));
    let err = str_of(v, "error");
    if !err.is_empty() {
        card = card.child(text(format!("Server: {err}")).key("error").font(sans(10.0, 400.0, 15.0)).color(c.risk).wrap().w_full().mt(rem(0.25)));
    }
    if let Some((words, ok)) = last_call(v) {
        card = card.child(
            text(words)
                .key("last")
                .font(sans(10.0, 400.0, 15.0))
                .color(if ok { c.muted } else { c.warn })
                .wrap()
                .w_full()
                .mt(rem(0.25)),
        );
    }
    card
}

/// The height of the tool list: the local drag value, else the stored React value, else 176.
fn tools_height<S: ShellHost>(s: &S) -> f32 {
    if let Some(h) = s.shell().local(TOOLS_HEIGHT).and_then(Value::as_f64) {
        return h as f32;
    }
    let n = stored(s, TOOLS_HEIGHT_KEY).as_deref().and_then(parse_int).filter(|n| *n > 0.0);
    match n {
        // `loadMcpToolsHeight`: at most half the window height.
        Some(n) => n.max(TOOLS_MIN).min(TOOLS_MIN.max((viewport().1 * 0.5).round())),
        None => TOOLS_DEFAULT,
    }
}

/// `Number.parseInt(raw, 10)`: optional space and sign, then the leading digits.
fn parse_int(raw: &str) -> Option<f32> {
    let t = raw.trim_start();
    let (sign, rest) = match t.strip_prefix('-') {
        Some(r) => (-1.0, r),
        None => (1.0, t.strip_prefix('+').unwrap_or(t)),
    };
    let digits: String = rest.chars().take_while(char::is_ascii_digit).collect();
    digits.parse::<f32>().ok().map(|n| sign * n)
}

/// `getMaxToolsHeight` from the layout of the pane.
fn tools_max() -> f32 {
    let height = |key: &str| rune::memo::window_layout_with(key, |r| (r[3] * 4.0).round() as i32).map(|h| h as f32 / 4.0);
    match (height("state-mcp-pane"), height("state-mcp-head")) {
        // React adds the heights of the server rows, without the padding of the list.
        (Some(p), Some(h)) => tools_room(p, h, height("state-mcp-servers").map_or(80.0, |c| c - 2.0 * rem(0.5))),
        _ => TOOLS_MIN.max(viewport().1 * 0.5),
    }
}

/// The room for the tool list: the pane height less its header and a strip of 40 to 80 px of the
/// server list, and never under the minimum.
fn tools_room(pane: f32, head: f32, servers: f32) -> f32 {
    TOOLS_MIN.max(pane - head - servers.clamp(40.0, 80.0))
}

/// `clampToolsHeight`: a stored or default height fits the pane too.
fn clamp_tools(height: f32, max: f32) -> f32 {
    height.max(TOOLS_MIN).min(max)
}

/// "Available tools": the drag handle, the header, and the list.
fn tools_section<S: ShellHost>(s: &S, tools: &[Value]) -> El {
    let c = colors();
    let collapsed = flag(s, TOOLS_COLLAPSED, |v| v == Some("1"));
    let chevron = icon(if collapsed { &kit::CHEVRON_RIGHT } else { &kit::CHEVRON_DOWN }, 11.0).key("chevron").color(c.muted).group_color(c.txt);
    let toggle = row()
        .key("state-mcp-tools-toggle")
        .role("button")
        .label("Available tools")
        .focusable(true)
        .no_focus_ring()
        .cursor(rune::Cursor::Pointer)
        .gap(rem(0.25))
        .center_y()
        .min_w(0.0)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| save_flag(s, TOOLS_COLLAPSED, !collapsed))
        .child(chevron)
        .child(text("AVAILABLE TOOLS").key("title").font(wider(11.0, 600.0, 16.5)).color(c.muted).group_color(c.txt).single_line().truncate().min_w(0.0).shrink())
        .child(text(format!("({})", tools.len())).key("count").font(sans(11.0, 600.0, 16.5).tracking(0.0)).color(c.faint.alpha(0.7)).single_line());
    let head = row()
        .key("state-mcp-tools-head")
        .w_full()
        .px(rem(0.5))
        .mb(rem(0.25))
        .pt(if collapsed { rem(0.625) } else { rem(0.25) })
        .mt(if collapsed { rem(0.125) } else { 0.0 })
        .child(toggle);
    let mut sec = col().key("state-mcp-tools").w_full().shrink_by(0.0).min_w(0.0).child(hline("line", c.edge.alpha(0.4)));
    if collapsed {
        return sec.child(head);
    }
    let max = tools_max();
    let height = clamp_tools(tools_height(s), max);
    let handle = row()
        .key("state-mcp-tools-handle")
        .role("separator")
        .label("Resize available MCP tools panel")
        .w_full()
        .h(rem(0.375))
        .mt(-rem(0.375))
        .mb(rem(0.125))
        .center()
        .cursor(rune::Cursor::ResizeRow)
        .hover_group_pointer()
        .on_drag(move |s: &mut S, d: &mut Drag, _tx: &mut Tx| match d.phase {
            Phase::Down => d.data = height,
            Phase::Move | Phase::Up => {
                // Drag up: a taller list.
                let next = clamp_tools(d.data - d.dy, max).round();
                s.act(Action::Local(TOOLS_HEIGHT.into(), json!(next)));
                // `finishToolsResize`: `saveMcpToolsHeight(String(Math.round(height)))`.
                if d.phase == Phase::Up {
                    kit::save_value(s, TOOLS_HEIGHT_KEY, json!(next as i64));
                }
            }
        })
        .child(el().key("grip").w(rem(2.0)).h(rem(0.125)).radius(rem(0.0625)).fill(c.edge.alpha(0.8)).group_fill(c.muted.alpha(0.8)));
    let mut rows = col().key("state-mcp-tool-rows").w_full().px(rem(0.5)).pb(rem(0.375));
    for (i, t) in tools.iter().enumerate() {
        let mut r = row()
            .key(format!("tool-{i}"))
            .w_full()
            .flex_wrap()
            .items_baseline()
            .gaps(0.0, rem(0.375))
            .py(rem(0.25))
            .min_w(0.0)
            .child(text(str_of(t, "qualified").to_owned()).key("name").font(code(11.0, 400.0, 16.5)).color(c.accent).single_line().truncate().min_w(0.0).shrink())
            .child(text(str_of(t, "description").split_whitespace().collect::<Vec<_>>().join(" ")).key("desc").font(sans(10.0, 400.0, 15.0)).color(c.faint).single_line().truncate().min_w(0.0).shrink()
                // Text measures up to 1 px wider here than in Chromium, and a row that fits in React by
                // less than that wraps here. The margin gives the wrap that slack.
                .mr(-1.0));
        if i + 1 < tools.len() {
            r = r.border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.2)).pb(rem(0.25) + 1.0);
        }
        rows = rows.child(r);
    }
    let list = TOOLS_BAR.with(|b| scroller::<S>("state-mcp-tools-scroll", b, rows));
    sec = sec.h(height).child(handle).child(head).child(list);
    sec
}

// ---------------------------------------------------------------------------------------------
// Add form.

fn field_text<S: ShellHost>(s: &S, key: &str) -> String {
    s.field(key).map(|f| f.text.clone()).unwrap_or_else(|| if key == COMMAND { "npx".into() } else { String::new() })
}

/// One `bg-bg border border-edge rounded px-2 h-6 text-ui-11` input.
fn input<S: ShellHost>(s: &S, key: &'static str, hint: &'static str, mono: bool, lines: usize) -> El {
    let c = colors();
    let style = if mono { code(11.0, 400.0, 16.5) } else { sans(11.0, 400.0, 16.5) };
    let edit = s.field(key).cloned().unwrap_or_else(|| TextEdit::new(if key == COMMAND { "npx" } else { "" }));
    let mut i = rune::text_input(&edit, style)
        .key(format!("{key}-input"))
        .label(hint)
        .w_full()
        .color(c.txt)
        .placeholder(hint, hex(PLACEHOLDER))
        .caret(c.txt, c.accent.alpha(0.3))
        .on_edit(move |s: &mut S| {
            if s.field(key).is_none() {
                *s.field_mut(key) = TextEdit::new(if key == COMMAND { "npx" } else { "" });
            }
            s.field_mut(key)
        })
        .px(rem(0.5) + 1.0)
        .radius(rem(0.25))
        .fill(c.bg)
        .border(1.0, c.edge)
        .focus_border(c.accent2)
        .no_focus_ring();
    if lines > 1 {
        // Enter adds a line, except while an input method composes.
        i = i.py(rem(0.25) + 1.0).h(lines as f32 * 16.5 + 2.0 * (rem(0.25) + 1.0)).on_input_key(move |s: &mut S, ev: &KeyEvent, _tx: &mut Tx| {
            if ev.key != Key::Enter || ev.mods != Default::default() || s.field(key).is_some_and(|f| f.is_composing()) {
                return false;
            }
            s.field_mut(key).insert("\n");
            true
        });
    } else {
        i = i.single_line().py((rem(1.5) - 16.5) / 2.0).on_submit(|_s: &mut S, _tx: &mut Tx| {});
    }
    if key == URL {
        // React clears the stdio fields once a URL is typed.
        i = i.on_input_change(|s: &mut S, _tx: &mut Tx| {
            if !field_text(s, URL).trim().is_empty() {
                for k in [COMMAND, ARGS, ENV] {
                    *s.field_mut(k) = TextEdit::new("");
                }
            }
        });
    }
    i
}

/// `pickPreset`.
fn pick<S: ShellHost>(s: &mut S, key: &str) {
    let Some(p) = s.shell().get(CATALOG).and_then(|v| v.get("catalog")).and_then(|c| c.get(key)).cloned() else { return };
    let args = p.get("args").and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(" ")).unwrap_or_default();
    let env = p.get("env_hint").and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).map(|k| format!("{k}=")).collect::<Vec<_>>().join("\n")).unwrap_or_default();
    *s.field_mut(NAME) = TextEdit::new(key);
    *s.field_mut(COMMAND) = TextEdit::new(str_of(&p, "command"));
    *s.field_mut(ARGS) = TextEdit::new(&args);
    *s.field_mut(ENV) = TextEdit::new(&env);
    *s.field_mut(URL) = TextEdit::new("");
}

/// `submit`: posts the add, then fetches the list under a marker path.
fn submit<S: ShellHost>(s: &mut S) {
    if add_running(s) {
        return;
    }
    let name = field_text(s, NAME).trim().to_owned();
    let url = field_text(s, URL).trim().to_owned();
    let body = if !url.is_empty() {
        json!({"name": name, "url": url})
    } else {
        let args: Vec<String> = field_text(s, ARGS).split_whitespace().map(str::to_owned).collect();
        let mut env = serde_json::Map::new();
        for l in field_text(s, ENV).split('\n') {
            if let Some(i) = l.find('=').filter(|i| *i > 0) {
                env.insert(l[..i].trim().to_owned(), json!(l[i + 1..].trim()));
            }
        }
        json!({"name": name, "command": field_text(s, COMMAND).trim(), "args": args, "env": env, "confirm": true})
    };
    s.act(Action::Local(ADD.into(), json!({"name": name})));
    s.act(Action::Local(ERROR.into(), Value::Null));
    s.act(Action::Post { path: ADD_PATH.into(), body });
}

fn add_form<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let mut presets = row().key("state-mcp-presets").w_full().flex_wrap().gap(rem(0.25));
    if let Some(cat) = s.shell().get(CATALOG).and_then(|v| v.get("catalog")).and_then(Value::as_object) {
        for (i, k) in cat.keys().enumerate() {
            let key = k.clone();
            presets = presets.child(
                row()
                    .key(format!("preset-{i}"))
                    .role("button")
                    .label(k.clone())
                    .focusable(true)
                    .cursor(rune::Cursor::Pointer)
                    .px(rem(0.375) + 1.0)
                    .py(rem(0.125) + 1.0)
                    .radius(rem(0.25))
                    .fill(c.bg)
                    .border(1.0, c.edge)
                    .hover_group_pointer()
                    .hover_motion(fade(), fade())
                    .on_press(move |s: &mut S, _tx: &mut Tx| pick(s, &key))
                    .child(text(k.clone()).key("text").font(sans(10.0, 400.0, 15.0)).color(c.muted).group_color(c.txt).single_line()),
            );
        }
    }
    let url_set = !field_text(s, URL).trim().is_empty();
    let mut form = col()
        .key("state-mcp-form")
        .w_full()
        .padding(rem(0.5) + 1.0)
        .gap(rem(0.375))
        .radius(rem(0.5))
        .fill(c.panel2.alpha(0.6))
        .border(1.0, c.edge2)
        .child(presets)
        .child(input::<S>(s, NAME, "name (e.g. github)", false, 1))
        .child(input::<S>(s, URL, "URL (for HTTP, e.g. http://localhost:8000/mcp)", true, 1));
    if !url_set {
        form = form
            .child(input::<S>(s, COMMAND, "command (npx, uvx, ...)", true, 1))
            .child(input::<S>(s, ARGS, "args (space-separated)", true, 1))
            .child(input::<S>(s, ENV, "env (KEY=value per line)", true, 2));
    }
    let running = add_running(s);
    if let Some(err) = add_state(s).and_then(|a| a.error) {
        form = form.child(text(err).key("state-mcp-add-error").font(sans(10.0, 400.0, 15.0)).color(c.risk).wrap().w_full());
    }
    let off = running || field_text(s, NAME).trim().is_empty() || (!url_set && field_text(s, COMMAND).trim().is_empty());
    let ink = rune::Color::BLACK.alpha(0.9);
    let mut submit_btn = row()
        .key("state-mcp-submit")
        .role("button")
        .label("Add & start")
        .h(rem(1.5))
        .grow(1.0)
        .gap(rem(0.25))
        .center()
        .radius(rem(0.25))
        .fill(c.accent);
    submit_btn = if running {
        submit_btn.child(icon(&kit::LOADER, 11.0).key("glyph").color(ink)).child(text("Starting\u{2026}").key("text").font(sans(11.0, 600.0, 16.5)).color(ink).single_line())
    } else {
        submit_btn.child(icon(&CHECK, 11.0).key("glyph").color(ink)).child(text("Add & start").key("text").font(sans(11.0, 600.0, 16.5)).color(ink).single_line())
    };
    submit_btn = if off { submit_btn.opacity(0.4) } else { submit_btn.focusable(true).cursor(rune::Cursor::Pointer).on_press(|s: &mut S, _tx: &mut Tx| submit(s)) };
    let cancel = row()
        .key("state-mcp-cancel")
        .role("button")
        .label("Cancel")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .h(rem(1.5))
        .px(rem(0.5) + 1.0)
        .center()
        .radius(rem(0.25))
        .border(1.0, c.edge)
        // React `onDone`: the form closes, the last action error goes (`setActionError("")`) and
        // the list is read again (`refresh()`).
        .on_press(|s: &mut S, _tx: &mut Tx| {
            set_flag(s, ADDING, false);
            s.act(Action::Local(ADD.into(), Value::Null));
            s.act(Action::Local(ERROR.into(), Value::Null));
            s.act(Action::Refresh(LIST.into()));
        })
        .child(icon(&X, 11.0).key("glyph").color(c.muted));
    form.child(row().key("state-mcp-form-buttons").w_full().gap(rem(0.375)).child(submit_btn).child(cancel))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct H {
        shell: marionette_ui::Shell,
        sent: Vec<(String, String)>,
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
                Action::Post { path, body } => self.sent.push((path, str_of(&body, "name").to_owned())),
                Action::ForgetPost(path) => {
                    self.shell.posts.remove(&path);
                }
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut TextEdit {
            unreachable!("no fields")
        }
    }

    /// An action on another server runs while the first one waits, and each keeps its error. No
    /// pane is drawn here: a waiting action goes out also when the card is shut.
    #[test]
    fn server_actions_run_side_by_side() {
        let mut h = H::default();
        let sent = |h: &H| h.sent.iter().map(|(p, n)| format!("{p} {n}")).collect::<Vec<_>>();
        run(&mut h, "start", "a");
        run(&mut h, "stop", "b");
        run(&mut h, "start", "c");
        // The other kind goes at once. The same kind waits for the first reply.
        assert_eq!(sent(&h), ["/api/mcp/start a", "/api/mcp/stop b"]);
        assert_eq!(local_text(&h, BUSY), Some("c"));
        assert!(!sync(&mut h));
        h.shell.posts.insert("/api/mcp/start".into(), Ok(json!({"ok": false, "error": ""})));
        assert!(sync(&mut h));
        assert!(!sync(&mut h), "one reply ends one action");
        assert_eq!((local_text(&h, ERROR), local_text(&h, BUSY)), (Some("Failed to start a"), None));
        assert_eq!(sent(&h).last().map(String::as_str), Some("/api/mcp/start c"));
        finish(&mut h, "stop", &Err("/api/mcp/stop: HTTP 500: no process".into()));
        assert_eq!(local_text(&h, ERROR), Some("no process"));
        finish(&mut h, "start", &Ok(json!({"ok": true})));
        assert_eq!(local_text(&h, ERROR), Some("no process"));
        assert!(runs(&h).is_empty());
        run(&mut h, "remove", "a");
        assert_eq!(local_text(&h, ERROR), None);
    }

    /// The default and the stored height keep a strip of the server list in a low pane.
    #[test]
    fn the_tool_list_fits_the_pane() {
        assert_eq!(clamp_tools(TOOLS_DEFAULT, tools_room(240.0, 22.0, 300.0)), 138.0);
        assert_eq!(clamp_tools(TOOLS_DEFAULT, tools_room(240.0, 22.0, 60.0)), 158.0);
        assert_eq!(clamp_tools(TOOLS_DEFAULT, tools_room(240.0, 22.0, 0.0)), 176.0);
        assert_eq!(clamp_tools(TOOLS_DEFAULT, tools_room(100.0, 22.0, 300.0)), TOOLS_MIN);
        assert_eq!(clamp_tools(TOOLS_DEFAULT, tools_room(900.0, 22.0, 300.0)), TOOLS_DEFAULT);
    }

    #[test]
    fn tools_height_reads_as_parse_int() {
        assert_eq!(parse_int("240"), Some(240.0));
        assert_eq!(parse_int(" 240px"), Some(240.0));
        assert_eq!(parse_int("-5"), Some(-5.0));
        assert_eq!(parse_int("abc"), None);
        assert_eq!(parse_int(""), None);
    }

    #[test]
    fn summary_matches_react() {
        let s = |l: &str, r: bool| json!({"lifecycle": l, "running": r});
        assert_eq!(summary(&[]), "No servers");
        assert_eq!(summary(&[s("running", true), s("stopped", false)]), "1/2 running");
        assert_eq!(summary(&[s("running", true), s("running", true), s("idle", false), s("stopped", false), s("error", false)]), "2 running, 1 idle, 1 stopped, 1 error");
    }

    #[test]
    fn last_call_matches_react() {
        let v = json!({"last_invocation": {"tool": "t", "ok": false, "error": "", "at": "x"}});
        assert_eq!(last_call(&v), Some(("Last call: t failed \u{2014} failed \u{b7} x".into(), false)));
    }
}
