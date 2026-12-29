//! The Providers group: one row for each provider (React `AccountsList.tsx`), and the sign-in
//! flows that `AccountsSettingsPage.tsx` runs for the device-code and CLI rows.
//!
//! A press goes to the queue of `presses.rs`. [`settled`] takes each of its replies and puts the
//! result in [`RESULTS`], [`ROWS`], [`CLAUDE`], [`KEY_FOR`] and [`FLOW`].

use crate::parts::{self, Field, clear_field, error_message, field_text, note, note_of};
use crate::presses;
use marionette_ui::settings::{self, ButtonKind};
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, Shell, ShellHost};
use rune::{El, Tx, col, el, row, text};
use serde_json::{Map, Value, json};

pub const ACCOUNTS: &str = "/api/accounts";
/// The app settings. Its `repo` is the workspace of a CLI sign-in.
pub const SETTINGS: &str = "/api/settings";
const PROBE: &str = "/api/accounts/probe";
const SIGN_OUT: &str = "/api/accounts/sign-out";
pub const KEY: &str = "/api/providers/key";
pub const OAUTH_START: &str = "/api/auth/oauth/start";
const OAUTH_POLL: &str = "/api/auth/oauth/poll";
const OAUTH_COMPLETE: &str = "/api/auth/oauth/complete";
const OAUTH_CANCEL: &str = "/api/auth/oauth/cancel";
const CURSOR_STATUS: &str = "/api/auth/cursor-cli/status";

/// `shell.local` key: the result line of each row, `{provider: {ok, text}}`.
const RESULTS: &str = "accounts.results";
/// `shell.local` key: rows from a probe reply (React `putRow`), `{provider: row}`.
const ROWS: &str = "accounts.rows";
/// `shell.local` key: the provider whose key form shows.
const KEY_FOR: &str = "accounts.key_for";
/// `shell.local` key: the Claude (Anthropic) sign-in session that waits for its code.
const CLAUDE: &str = "accounts.claude";
/// `shell.local` key: the device-code or CLI sign-in that runs (React `useSignInFlows`):
/// `{provider, owner, kind, started, hint, session_id, next_at, deadline, polling}`.
const FLOW: &str = "accounts.flow";

/// The text fields.
const KEY_INPUT: &str = "accounts.key_input";
const CLAUDE_CODE: &str = "accounts.claude_code";

fn s_of<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or("")
}

/// React `accountStateText`.
pub fn state_text(row: &Value) -> String {
    let account = s_of(row, "account");
    match s_of(row, "state") {
        "signed_in" if !account.is_empty() => format!("Signed in as {account}"),
        "signed_in" => "Signed in".into(),
        "api_key" if !account.is_empty() => format!("API key set ({account})"),
        "api_key" => "API key set".into(),
        "expired" => "Expired: sign in again".into(),
        "rejected" => "Key rejected: add a new key".into(),
        "limited" => "Rate limited".into(),
        "off" => "Off".into(),
        "not_set" => "Not connected".into(),
        "not_installed" => "CLI not installed".into(),
        other => other.into(),
    }
}

fn state_tone(state: &str) -> rune::Color {
    let c = colors();
    match state {
        "signed_in" | "api_key" => c.good,
        "limited" => c.warn,
        "expired" | "rejected" => c.risk,
        _ => c.faint,
    }
}

fn action_label(row: &Value) -> &'static str {
    match s_of(row, "action") {
        "sign_in" | "cli_login" if s_of(row, "state") == "expired" => "Sign in again",
        "sign_in" | "cli_login" => "Sign in",
        "add_key" => "Add key",
        "turn_on" => "Turn on",
        _ => "",
    }
}

fn methods(row: &Value) -> Vec<&str> {
    row.get("methods").and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default()
}

/// React `showDetail`.
fn show_detail(row: &Value) -> bool {
    let detail = s_of(row, "detail");
    if detail.is_empty() {
        return false;
    }
    let state = s_of(row, "state");
    state == "not_installed" || state == "limited" || (state == "signed_in" && detail.contains("without renewal"))
}

/// React `checkLine`: the one sentence for a live check. The stored keys list uses it too.
pub fn check_line(c: &Value) -> String {
    let when = parts::hour_minute(c.get("at").and_then(Value::as_f64).unwrap_or(0.0));
    let status = c.get("status").and_then(Value::as_i64).unwrap_or(0);
    if c.get("ok").and_then(Value::as_bool).unwrap_or(false) {
        let http = if status != 0 { format!(" (HTTP {status})") } else { String::new() };
        return format!("Checked {when}: the provider accepted it{http}.");
    }
    let message = s_of(c, "message");
    let why = if !message.is_empty() {
        message.to_owned()
    } else if status != 0 {
        format!("HTTP {status}")
    } else {
        "no answer".into()
    };
    let http = if status != 0 { format!("HTTP {status}, ") } else { String::new() };
    format!("Checked {when}: failed ({http}{why}).")
}

fn check_text(row: &Value) -> String {
    match row.get("check") {
        Some(c) if c.is_object() => check_line(c),
        _ => String::new(),
    }
}

// ---- Presses and their outcome ----

/// React `probeAndReport` for a probe reply. `done` names what the user did, empty for Check.
/// Gives the result line and the new row.
fn probe_report(r: &Result<Value, String>, done: &str) -> ((bool, String), Option<Value>) {
    let v = match r {
        Err(e) => return ((false, error_message(e)), None),
        Ok(v) => v,
    };
    let Some(row) = v.get("row").filter(|r| r.is_object()) else {
        let e = s_of(v, "error");
        return ((false, if e.is_empty() { "The provider did not answer.".into() } else { e.into() }), None);
    };
    let works = matches!(s_of(row, "state"), "signed_in" | "api_key");
    let said = if row.get("check").is_some_and(Value::is_object) { check_text(row) } else { format!("{}.", state_text(row)) };
    let lead = if done.is_empty() {
        String::new()
    } else if works {
        format!("{done}. ")
    } else {
        format!("{done}, but it does not work. ")
    };
    ((works, format!("{lead}{said}")), Some(row.clone()))
}

/// The device-code failure text (React `deviceSignIn` catch).
fn device_error(owner: &str, msg: &str) -> String {
    let low = msg.to_lowercase();
    if owner == "openai-codex" && ["device", "enabled", "access code", "chatgpt settings"].iter().any(|w| low.contains(w)) {
        format!("{msg} Turn on ChatGPT device codes for Codex, then sign in again.")
    } else {
        msg.to_owned()
    }
}

/// Takes reply `r` of the current request of press `p`. Returns true when the press goes on with
/// its next request.
pub fn settled<S: ShellHost>(s: &mut S, p: &Value, r: &Result<Value, String>) -> bool {
    let provider = s_of(p, "id");
    let done = s_of(p, "done");
    let kind = s_of(p, "kind");
    let quiet = presses::is_quiet(p);
    let say = |s: &mut S, ok: bool, t: &str| {
        if !quiet {
            announce(s, provider, ok, t);
        }
    };
    // The probe is the whole press for a check, and the last request of a save.
    if presses::path_of(p) == PROBE {
        let ((ok, t), row) = probe_report(r, done);
        if let Some(row) = row.filter(|_| !quiet) {
            let mut rows = local_map(s.shell(), ROWS);
            rows.insert(provider.to_owned(), row);
            s.act(Action::Local(ROWS.into(), Value::Object(rows)));
        }
        say(s, ok, &t);
        return false;
    }
    let v = match r {
        Ok(v) => v,
        // React ignores a failure of the status read after a Cursor sign-out.
        Err(_) if kind == "sign_out" && presses::path_of(p) == CURSOR_STATUS => &Value::Null,
        Err(e) if matches!(kind, "device" | "cli") => {
            flow_started(s, p, Err(error_message(e)));
            return false;
        }
        Err(e) => {
            say(s, false, &error_message(e));
            return false;
        }
    };
    match kind {
        "save_key" | "turn_on" => {
            // The typed key goes only when the backend stored it. A form that the user opened on
            // another row in the meantime keeps its text.
            if kind == "save_key" && !quiet && s.shell().local(KEY_FOR).and_then(Value::as_str) == Some(provider) {
                clear_field(s, KEY_INPUT);
                s.act(Action::Local(KEY_FOR.into(), Value::Null));
            }
            presses::changed(s);
            true
        }
        "sign_out" | "remove" | "turn_off" => {
            if !presses::is_last(p) {
                return true;
            }
            say(s, true, done);
            presses::changed(s);
            false
        }
        "claude_start" => {
            let (sid, url) = (s_of(v, "session_id"), s_of(v, "auth_url"));
            if sid.is_empty() || url.is_empty() {
                let e = s_of(v, "error");
                say(s, false, if e.is_empty() { "Sign-in did not start." } else { e });
                return false;
            }
            if !quiet {
                s.act(Action::Local(CLAUDE.into(), json!({ "session_id": sid })));
                clear_field(s, CLAUDE_CODE);
            }
            say(s, true, "Authorize in the browser, then paste the code here.");
            // React `startClaude`: `window.open(start.auth_url, "_blank")`.
            s.act(Action::OpenUrl(url.to_owned()));
            false
        }
        "claude_complete" => {
            if s_of(v, "status") != "done" {
                let e = s_of(v, "error");
                say(s, false, if e.is_empty() { "Sign-in did not finish." } else { e });
                return false;
            }
            if !quiet {
                s.act(Action::Local(CLAUDE.into(), Value::Null));
            }
            match v.get("row").filter(|r| r.is_object()) {
                Some(row) => {
                    let works = s_of(row, "state") == "signed_in";
                    let said = if row.get("check").is_some_and(Value::is_object) { format!(" {}", check_text(row)) } else { String::new() };
                    let lead = if works { "Sign-in finished" } else { "Sign-in finished, but it does not work" };
                    say(s, works, &format!("{lead}. {}.{said}", state_text(row)));
                }
                None => {
                    let label = s_of(v, "label");
                    say(s, false, &format!("Signed in as {}.", if label.is_empty() { "Claude account" } else { label }));
                }
            }
            presses::changed(s);
            false
        }
        "device" | "cli" => {
            flow_started(s, p, Ok(v));
            false
        }
        _ => false,
    }
}

/// The start reply of a device-code or CLI sign-in: its hint, session and timing go to [`FLOW`],
/// and the browser opens once. The reply belongs to the flow of the same press, not to the last
/// press of the page.
fn flow_started<S: ShellHost>(s: &mut S, p: &Value, r: Result<&Value, String>) {
    let mine = |f: &&Value| f.get("provider") == p.get("id") && f.get("started") == p.get("started");
    let Some(mut flow) = s.shell().local(FLOW).filter(mine).cloned() else { return };
    let provider = s_of(p, "id");
    let device = s_of(p, "kind") == "device";
    let begun = r.and_then(|v| {
        let e = s_of(v, "error");
        if device && (s_of(v, "session_id").is_empty() || s_of(v, "user_code").is_empty()) {
            return Err(if e.is_empty() { "Sign-in did not start.".into() } else { e.to_owned() });
        }
        if !device && !v.get("ok").and_then(Value::as_bool).unwrap_or(false) && !e.is_empty() {
            return Err(e.to_owned());
        }
        Ok(v)
    });
    let v = match begun {
        Err(e) => {
            announce(s, provider, false, &if device { device_error(s_of(&flow, "owner"), &e) } else { e });
            s.act(Action::Local(FLOW.into(), Value::Null));
            return;
        }
        Ok(v) => v,
    };
    let now = s.shell().now;
    let secs = |k: &str, or: f64| v.get(k).and_then(Value::as_f64).unwrap_or(or);
    let interval = if device { secs("interval", 5.0).max(1.0) } else { secs("poll_interval", 3.0).max(2.0) };
    let hint = if device { format!("Enter code {} at {}", s_of(v, "user_code"), s_of(v, "verification_uri")) } else { cli_hint(v, s_of(&flow, "owner")) };
    flow["hint"] = json!(hint);
    flow["session_id"] = v.get("session_id").cloned().unwrap_or(Value::Null);
    flow["interval"] = json!(interval);
    flow["next_at"] = json!(now + interval);
    flow["deadline"] = json!(now + secs("expires_in", 900.0));
    s.act(Action::Local(FLOW.into(), flow));
    let url = [s_of(v, "verification_uri_complete"), s_of(v, "verification_uri")].into_iter().find(|u| !u.is_empty());
    if let Some(url) = url.filter(|_| device) {
        s.act(Action::OpenUrl(url.to_owned()));
    }
}

/// The hint of a CLI sign-in from its start reply.
fn cli_hint(v: &Value, owner: &str) -> String {
    let (app, cmd) = if owner == "claude-cli" { ("Claude", "claude auth login") } else { ("Cursor", "agent login") };
    let (hint, c) = (s_of(v, "hint"), s_of(v, "command"));
    if !hint.is_empty() {
        hint.to_owned()
    } else if v.get("launched").and_then(Value::as_bool).unwrap_or(false) {
        format!("Finish the {app} login in the window that opened.")
    } else {
        format!("Run `{}` in a terminal.", if c.is_empty() { cmd } else { c })
    }
}

fn local_map(shell: &Shell, key: &str) -> Map<String, Value> {
    shell.local(key).and_then(Value::as_object).cloned().unwrap_or_default()
}

/// React `load()` replaces all rows: the rows of the earlier checks go.
pub fn drop_rows<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(ROWS.into(), Value::Null));
}

/// The state of a new mount (React `useState`). A device-code or CLI sign-in that runs keeps its
/// row, its code and its Cancel, because its poll goes on.
pub fn mount<S: ShellHost>(s: &mut S) {
    for key in [RESULTS, ROWS, KEY_FOR, CLAUDE] {
        s.act(Action::Local(key.into(), Value::Null));
    }
    clear_field(s, KEY_INPUT);
    clear_field(s, CLAUDE_CODE);
}

/// Starts a press of row `provider`: `steps` go out in order, each after the reply of the last.
fn start<S: ShellHost>(s: &mut S, kind: &str, provider: &str, done: &str, steps: Vec<(&str, Value)>) {
    presses::start(s, json!({ "group": "list", "id": provider, "kind": kind, "done": done }), steps);
}

fn probe_body(provider: &str) -> (&'static str, Value) {
    (PROBE, json!({ "provider": provider }))
}

/// The workspace of a CLI sign-in (React `workspaceArg`: `GET /api/settings` `repo`, which this
/// page fetches). With no repo, React sends an empty workspace.
fn workspace(shell: &Shell) -> String {
    shell.get(SETTINGS).and_then(|v| v.get("repo")).and_then(Value::as_str).map(str::trim).unwrap_or("").to_owned()
}

fn sign_in<S: ShellHost>(s: &mut S, provider: &str) {
    if provider == "anthropic" {
        start(s, "claude_start", provider, "", vec![(OAUTH_START, json!({ "provider": "anthropic", "label": "" }))]);
        return;
    }
    let (kind, owner, fallback) = match provider {
        "openai-codex" => ("device", "openai-codex", "chatgpt-codex"),
        "xai" => ("device", "xai-oauth", "xai-oauth"),
        "nous" => ("device", "nous", "nous"),
        "claude-code" => ("cli", "claude-cli", "Claude account"),
        "cursor-cli" => ("cli", "cursor-cli", "Cursor account"),
        _ => return,
    };
    // The page holds one sign-in of this kind: a second one would leave the first without its poll.
    if s.shell().local(FLOW).is_some_and(Value::is_object) {
        announce(s, provider, false, "Finish or cancel the other sign-in first.");
        return;
    }
    let now = s.shell().now;
    let ws = workspace(s.shell());
    s.act(Action::Local(FLOW.into(), json!({ "provider": provider, "owner": owner, "kind": kind, "fallback": fallback, "started": now, "workspace": ws })));
    let post = if kind == "device" {
        (OAUTH_START, json!({ "provider": owner, "label": "" }))
    } else {
        let path = if owner == "claude-cli" { "/api/auth/claude-cli/login" } else { "/api/auth/cursor-cli/login" };
        (path, json!({ "workspace": ws, "workspace_root": ws }))
    };
    presses::start(s, json!({ "group": "list", "id": provider, "kind": kind, "started": now }), vec![post]);
}

fn primary<S: ShellHost>(s: &mut S, row: &Value) {
    let provider = s_of(row, "provider").to_owned();
    match s_of(row, "action") {
        "sign_in" | "cli_login" => sign_in(s, &provider),
        "add_key" => open_key_form(s, &provider),
        "turn_on" => start(s, "turn_on", &provider, "Turned on", vec![(KEY, json!({ "provider": provider, "action": "enable" })), probe_body(&provider)]),
        _ => {}
    }
}

fn open_key_form<S: ShellHost>(s: &mut S, provider: &str) {
    s.act(Action::Local(KEY_FOR.into(), json!(provider)));
    clear_field(s, KEY_INPUT);
}

fn save_key<S: ShellHost>(s: &mut S, provider: &str) {
    let value = field_text(s, KEY_INPUT);
    if value.is_empty() {
        return;
    }
    start(s, "save_key", provider, "Key saved", vec![(KEY, json!({ "provider": provider, "api_key": value })), probe_body(provider)]);
}

/// The storage key of the catalog snapshot of the Models page (`CATALOG_SNAPSHOT_KEY`). The
/// same text is in `features/settings-models`.
const CATALOG_SNAPSHOT: &str = "storage:pmharness.models.catalogSnapshot";
/// `shell.local`: set when the Models page must read `?refresh=1` again at its next open
/// (`didForceRefreshThisSession = false`). The same text is in `features/settings-models`.
const CATALOG_RESET: &str = "models.catalog_reset";

/// React `clearCatalogSnapshot()`, which `cursorCliStatus` runs before each Cursor status
/// check: a new Cursor login can change the model list.
fn clear_catalog_snapshot<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(CATALOG_SNAPSHOT.into(), Value::Null));
    s.act(Action::Local(CATALOG_RESET.into(), json!(true)));
}

fn sign_out<S: ShellHost>(s: &mut S, row: &Value) {
    let provider = s_of(row, "provider").to_owned();
    if provider == "cursor-cli" && methods(row).contains(&"cli_login") {
        clear_catalog_snapshot(s);
    }
    let posts = if methods(row).contains(&"cli_login") {
        match provider.as_str() {
            "claude-code" => vec![("/api/auth/claude-cli/logout", json!({}))],
            "cursor-cli" => vec![("/api/auth/cursor-cli/logout", json!({})), (CURSOR_STATUS, json!({ "refresh": true }))],
            _ => vec![],
        }
    } else {
        vec![(SIGN_OUT, json!({ "provider": provider }))]
    };
    start(s, "sign_out", &provider, "Signed out.", posts);
}

fn complete_claude<S: ShellHost>(s: &mut S, sid: &str) {
    let code = field_text(s, CLAUDE_CODE);
    start(s, "claude_complete", "anthropic", "", vec![(OAUTH_COMPLETE, json!({ "session_id": sid, "code": code, "provider": "anthropic" }))]);
}

fn cancel_claude<S: ShellHost>(s: &mut S, sid: &str) {
    s.act(Action::PostOnly { path: OAUTH_CANCEL.into(), body: json!({ "session_id": sid, "provider": "anthropic" }) });
    s.act(Action::Local(CLAUDE.into(), Value::Null));
    clear_field(s, CLAUDE_CODE);
}

/// The path that the poll of a flow of `owner` asks.
fn status_path(owner: &str) -> &'static str {
    match owner {
        "claude-cli" => "/api/auth/claude-cli/status",
        "cursor-cli" => CURSOR_STATUS,
        _ => OAUTH_POLL,
    }
}

/// The path of a flow poll in flight. A press on that path waits for it.
pub fn flow_poll_path(shell: &Shell) -> Option<&'static str> {
    let flow = shell.local(FLOW)?;
    flow.get("polling").and_then(Value::as_bool).unwrap_or(false).then(|| status_path(s_of(flow, "owner")))
}

/// React `cancel` of a flow: the device session is cancelled, the hint goes, and the sign-in
/// call returns, so the row is probed as after a sign-in. No text says that the sign-in finished.
fn cancel_flow<S: ShellHost>(s: &mut S, provider: &str) {
    let flow = s.shell().local(FLOW).cloned().unwrap_or(Value::Null);
    let owner = s_of(&flow, "owner").to_owned();
    if let Some(sid) = flow.get("session_id").and_then(Value::as_str).map(str::to_owned) {
        s.act(Action::PostOnly { path: OAUTH_CANCEL.into(), body: json!({ "session_id": sid, "provider": owner }) });
    }
    s.act(Action::Local(FLOW.into(), Value::Null));
    start(s, "probe", provider, "", vec![probe_body(provider)]);
}

/// The follow-up requests of a sign-in flow (the poll of `useSignInFlows`): the app calls it on
/// each poll. Returns true when it changed the state.
pub fn sync<S: ShellHost>(s: &mut S) -> bool {
    let Some(mut flow) = s.shell().local(FLOW).cloned().filter(Value::is_object) else { return false };
    let now = s.shell().now;
    let provider = s_of(&flow, "provider").to_owned();
    let owner = s_of(&flow, "owner").to_owned();
    let kind = s_of(&flow, "kind").to_owned();
    let status_path = status_path(&owner);
    // A poll reply.
    if flow.get("polling").and_then(Value::as_bool).unwrap_or(false) {
        let Some(r) = s.shell().posted(status_path).cloned() else { return false };
        flow["polling"] = json!(false);
        let fallback = s_of(&flow, "fallback").to_owned();
        let label = |v: &Value| Some(s_of(v, "label").to_owned()).filter(|l| !l.is_empty()).unwrap_or_else(|| fallback.clone());
        let finished = match (&r, kind.as_str()) {
            (Ok(v), "device") if s_of(v, "status") == "done" => Some(Ok(label(v))),
            (Ok(v), "device") if s_of(v, "status") == "error" => Some(Err(Some(s_of(v, "error").to_owned()).filter(|e| !e.is_empty()).unwrap_or_else(|| "Sign-in failed.".into()))),
            (Err(e), "device") => Some(Err(error_message(e))),
            (Ok(v), _) if v["authenticated"].as_bool().unwrap_or(false) => Some(Ok(label(v))),
            (Ok(v), _) if v["installed"] == json!(false) && owner == "cursor-cli" => {
                Some(Err(Some(s_of(v, "error").to_owned()).filter(|e| !e.is_empty()).unwrap_or_else(|| "Cursor Agent CLI is not installed.".into())))
            }
            _ => None,
        };
        match finished {
            Some(Ok(_)) => {
                s.act(Action::Local(FLOW.into(), Value::Null));
                // React `done()` of `useSignInFlows`: `harness-config-changed`.
                presses::changed(s);
                // React trusts the workspace after a Cursor login. The pilot passes `--trust`
                // when the trust fails, so the reply is not read.
                if owner == "cursor-cli" {
                    let ws = s_of(&flow, "workspace").to_owned();
                    s.act(Action::PostOnly { path: "/api/auth/cursor-cli/trust".into(), body: json!({ "workspace": ws, "workspace_root": ws }) });
                }
                start(s, "probe", &provider, "Sign-in finished", vec![probe_body(&provider)]);
            }
            Some(Err(msg)) => {
                let msg = if kind == "device" { device_error(&owner, &msg) } else { msg };
                announce(s, &provider, false, &msg);
                s.act(Action::Local(FLOW.into(), Value::Null));
            }
            None => s.act(Action::Local(FLOW.into(), flow)),
        }
        return true;
    }
    let next_at = flow["next_at"].as_f64().unwrap_or(f64::MAX);
    if now < next_at {
        return false;
    }
    // One reply for each path: wait for the last poll of a cancelled flow and for a sign-out.
    if s.shell().is_posting(status_path) || presses::uses(s.shell(), status_path) {
        return false;
    }
    if now >= flow["deadline"].as_f64().unwrap_or(f64::MAX) {
        let msg = match owner.as_str() {
            "claude-cli" => "Claude login timed out. Click Sign in to try again.",
            "cursor-cli" => "Login timed out. Finish agent login, then sign in again.",
            _ => "Sign-in timed out. Click Sign in to try again.",
        };
        announce(s, &provider, false, msg);
        s.act(Action::Local(FLOW.into(), Value::Null));
        return true;
    }
    let body = if kind == "device" { json!({ "session_id": flow["session_id"], "provider": owner }) } else { json!({ "refresh": true }) };
    if owner == "cursor-cli" {
        clear_catalog_snapshot(s);
    }
    flow["polling"] = json!(true);
    flow["next_at"] = json!(now + flow["interval"].as_f64().unwrap_or(5.0));
    s.act(Action::Local(FLOW.into(), flow));
    s.act(Action::ForgetPost(status_path.into()));
    s.act(Action::Post { path: status_path.into(), body });
    true
}

fn announce<S: ShellHost>(s: &mut S, provider: &str, ok: bool, text: &str) {
    let mut results = local_map(s.shell(), RESULTS);
    results.insert(provider.to_owned(), note(ok, text));
    s.act(Action::Local(RESULTS.into(), Value::Object(results)));
}

// ---- The view ----

/// The rows of `GET /api/accounts`, with the rows of the checks over them, in the React order.
fn rows(shell: &Shell) -> Option<Vec<Value>> {
    let list = shell.get(ACCOUNTS)?.get("accounts")?.as_array()?;
    let puts = local_map(shell, ROWS);
    let mut rows: Vec<Value> = list.iter().map(|r| puts.get(s_of(r, "provider")).cloned().unwrap_or_else(|| r.clone())).collect();
    // Rows that work or that need attention first; untouched providers after (stable).
    rows.sort_by_key(|r| u8::from(matches!(s_of(r, "state"), "not_set" | "not_installed")));
    Some(rows)
}

/// The Providers list (React `AccountsList`). `on_details` opens the details of a provider.
pub fn view<S: ShellHost>(s: &S, on_details: fn(&mut S, &str)) -> Option<El> {
    let c = colors();
    let shell = s.shell();
    if let Some(e) = shell.get_error(ACCOUNTS) {
        return Some(text(format!("Accounts did not load: {}", error_message(e))).key("accounts-error").role("alert").font(parts::sans(10.0, 400.0)).color(c.risk).wrap());
    }
    let Some(rows) = rows(shell) else {
        return Some(text("Loading accounts...").key("accounts-loading").font(parts::sans(10.0, 400.0)).color(c.faint).wrap());
    };
    if rows.is_empty() {
        return None;
    }
    let results = local_map(shell, RESULTS);
    let busy = presses::busy_ids(shell, "list");
    let flow = shell.local(FLOW).filter(|f| f.is_object());
    let key_for = shell.local(KEY_FOR).and_then(Value::as_str);
    let claude = shell.local(CLAUDE).map(|c| s_of(c, "session_id").to_owned()).filter(|s| !s.is_empty());
    let items = rows.iter().map(|row| {
        let provider = s_of(row, "provider").to_owned();
        let flow_here = flow.is_some_and(|f| s_of(f, "provider") == provider);
        let is_busy = busy.contains(provider.as_str()) || flow_here;
        let note = results.get(&provider).and_then(note_of);
        let hint = flow.filter(|_| flow_here).map(|f| s_of(f, "hint").to_owned());
        account_row(s, row, RowState { is_busy, flow_here, note, hint, key_open: key_for == Some(provider.as_str()), claude: if provider == "anthropic" { claude.clone() } else { None } }, on_details)
    });
    Some(col().key("accounts-list").role("list").w_full().gap(rem(0.375)).children(items))
}

struct RowState {
    is_busy: bool,
    flow_here: bool,
    note: Option<(bool, String)>,
    hint: Option<String>,
    key_open: bool,
    claude: Option<String>,
}

fn account_row<S: ShellHost>(s: &S, acc: &Value, st: RowState, on_details: fn(&mut S, &str)) -> El {
    let c = colors();
    let provider = s_of(acc, "provider").to_owned();
    let state = s_of(acc, "state");
    let k = |part: &str| format!("account-{provider}-{part}");
    let works = matches!(state, "signed_in" | "api_key" | "limited");
    let ms = methods(acc);
    let sign_in_row = state == "signed_in" && ms.contains(&"sign_in");
    let cli_row = ms.contains(&"cli_login");
    let label = action_label(acc);
    let action = s_of(acc, "action");
    let other = if action == "sign_in" && ms.contains(&"api_key") {
        "Use an API key"
    } else if action == "add_key" && ms.contains(&"sign_in") {
        "Sign in instead"
    } else {
        ""
    };

    let dot = el().key(k("dot")).w(rem(0.375)).h(rem(0.375)).radius(rem(0.1875)).fill(state_tone(state));
    let p_name = provider.clone();
    let name = row()
        .key(k("name"))
        .role("button")
        .label(s_of(acc, "name").to_owned())
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .hover_group_pointer()
        .on_press(move |s: &mut S, _tx: &mut Tx| on_details(s, &p_name))
        .child(text(s_of(acc, "name").to_owned()).font(parts::sans(11.0, 500.0)).color(c.txt).group_color(c.accent).single_line());
    let state_el = text(state_text(acc)).key(k("state")).font(parts::sans(10.0, 400.0)).color(c.muted).truncate().shrink();
    let left = row().key(k("left")).items_center().gap(rem(0.5)).min_w(0.0).shrink().child(dot).child(name).child(state_el);
    let right_btn = if !label.is_empty() {
        let r = acc.clone();
        let text = if st.flow_here { "Waiting..." } else { label };
        Some(settings::button::<S>(&k("primary"), text, ButtonKind::Primary, st.is_busy || st.flow_here, move |s: &mut S, _tx: &mut Tx| primary(s, &r)))
    } else if works {
        let p = provider.clone();
        Some(settings::button::<S>(&k("check"), if st.is_busy { "Checking..." } else { "Check" }, ButtonKind::Quiet, st.is_busy, move |s: &mut S, _tx: &mut Tx| {
            start(s, "check", &p, "", vec![probe_body(&p)])
        }))
    } else {
        None
    };
    let right = row().key(k("right")).items_center().gap(rem(0.5)).children(right_btn);
    let head = row().key(k("head")).w_full().items_center().justify_between().gap(rem(0.5)).child(left).child(right);

    let line = |part: &str, t: String, color: rune::Color| text(t).key(k(part)).font(parts::sans(10.0, 400.0)).color(color).wrap().mt(rem(0.25));
    let mut body: Vec<El> = vec![head];
    if show_detail(acc) {
        body.push(line("detail", s_of(acc, "detail").to_owned(), c.faint));
    }
    let check = check_text(acc);
    if !check.is_empty() && st.note.is_none() {
        body.push(line("checked", check, c.faint));
    }
    if let Some((ok, t)) = &st.note {
        body.push(line("result", t.clone(), if *ok { c.muted } else { c.risk }).role(if *ok { "status" } else { "alert" }));
    }
    if let (true, Some(hint)) = (st.flow_here, st.hint.as_ref().filter(|h| !h.is_empty())) {
        let p = provider.clone();
        body.push(
            row()
                .key(k("flow"))
                .items_center()
                .gap(rem(0.5))
                .mt(rem(0.25))
                .child(text(hint.clone()).key(k("hint")).font(parts::mono(10.0, 400.0)).color(c.muted).wrap().shrink())
                .child(settings::button::<S>(&k("flow-cancel"), "Cancel", ButtonKind::Quiet, false, move |s: &mut S, _tx: &mut Tx| cancel_flow(s, &p))),
        );
    }
    if let Some(sid) = &st.claude {
        let code = field_text(s, CLAUDE_CODE);
        let (sid1, sid2) = (sid.clone(), sid.clone());
        let input = Field::new(CLAUDE_CODE, "Claude sign-in code", "Paste the code from the browser (code#state)").build(s, false).w(0.0).grow(1.0).min_w(0.0);
        body.push(
            row()
                .key(k("claude"))
                .w_full()
                .items_center()
                .gap(rem(0.5))
                .mt(rem(0.375))
                .child(input)
                .child(settings::button::<S>(&k("claude-finish"), "Finish sign-in", ButtonKind::Primary, st.is_busy || code.is_empty(), move |s: &mut S, _tx: &mut Tx| complete_claude(s, &sid1)))
                .child(settings::button::<S>(&k("claude-cancel"), "Cancel", ButtonKind::Quiet, false, move |s: &mut S, _tx: &mut Tx| cancel_claude(s, &sid2))),
        );
    }
    if st.key_open {
        let typed = field_text(s, KEY_INPUT);
        let p = provider.clone();
        let input = Field::new(KEY_INPUT, format!("{} API key", s_of(acc, "name")), "Paste the API key").secure().short().build(s, false).w(0.0).grow(1.0).min_w(0.0);
        body.push(
            row()
                .key(k("key"))
                .w_full()
                .items_center()
                .gap(rem(0.5))
                .mt(rem(0.375))
                .child(input)
                .child(settings::button::<S>(&k("key-save"), "Save key", ButtonKind::Primary, st.is_busy || typed.is_empty(), move |s: &mut S, _tx: &mut Tx| save_key(s, &p)))
                .child(settings::button::<S>(&k("key-cancel"), "Cancel", ButtonKind::Quiet, false, |s: &mut S, _tx: &mut Tx| s.act(Action::Local(KEY_FOR.into(), Value::Null)))),
        );
    }
    let mut actions: Vec<El> = Vec::new();
    if !other.is_empty() {
        let p = provider.clone();
        let use_key = other == "Use an API key";
        actions.push(settings::button::<S>(&k("other"), other, ButtonKind::Quiet, st.is_busy, move |s: &mut S, _tx: &mut Tx| {
            if use_key {
                open_key_form(s, &p);
            } else {
                sign_in(s, &p);
            }
        }));
    }
    if sign_in_row || (cli_row && state == "signed_in") {
        let r = acc.clone();
        actions.push(settings::button::<S>(&k("sign-out"), "Sign out", ButtonKind::Quiet, st.is_busy, move |s: &mut S, _tx: &mut Tx| sign_out(s, &r)));
    }
    if matches!(state, "api_key" | "rejected") {
        let p = provider.clone();
        actions.push(settings::button::<S>(&k("remove"), "Remove key", ButtonKind::Quiet, st.is_busy, move |s: &mut S, _tx: &mut Tx| {
            start(s, "remove", &p, "Key removed. The provider is off until you add a key or turn it on.", vec![(KEY, json!({ "provider": p, "action": "clear" }))])
        }));
    }
    if works {
        let p = provider.clone();
        actions.push(settings::button::<S>(&k("turn-off"), "Turn off", ButtonKind::Quiet, st.is_busy, move |s: &mut S, _tx: &mut Tx| {
            start(s, "turn_off", &p, "Turned off. The key stays stored.", vec![(KEY, json!({ "provider": p, "action": "disable" }))])
        }));
    }
    if !actions.is_empty() {
        body.push(row().key(k("actions")).items_center().gap(rem(0.75)).mt(rem(0.25)).children(actions));
    }
    col()
        .key(k("row"))
        .role("listitem")
        .w_full()
        .padding(rem(0.5))
        .radius(settings::radius())
        .fill(c.panel2)
        .border(1.0, c.edge.alpha(0.5))
        .border_layout()
        .children(body)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn texts() {
        assert_eq!(state_text(&json!({"state": "api_key", "account": "sk-...abcd"})), "API key set (sk-...abcd)");
        assert_eq!(state_text(&json!({"state": "signed_in", "account": ""})), "Signed in");
        let fail = check_line(&json!({"ok": false, "status": 401, "message": "No auth", "at": 0}));
        assert!(fail.ends_with(": failed (HTTP 401, No auth)."), "{fail}");
        let none = check_line(&json!({"ok": false, "status": 0, "message": "", "at": 0}));
        assert!(none.ends_with(": failed (no answer)."), "{none}");
        assert_eq!(device_error("openai-codex", "Device codes are off."), "Device codes are off. Turn on ChatGPT device codes for Codex, then sign in again.");
        assert_eq!(device_error("nous", "Device codes are off."), "Device codes are off.");
    }

    use crate::presses::fake::Fake;

    fn row_reply(provider: &str, state: &str) -> Result<Value, String> {
        Ok(json!({"row": {"provider": provider, "state": state, "account": "", "check": null}}))
    }

    fn check(s: &mut Fake, provider: &str) {
        start(s, "check", provider, "", vec![probe_body(provider)]);
    }

    fn result(s: &Fake, provider: &str) -> Option<(bool, String)> {
        local_map(&s.shell, RESULTS).get(provider).and_then(note_of)
    }

    fn accounts(s: &mut Fake, state: &str) {
        s.shell.store_get(ACCOUNTS.into(), Ok(json!({"accounts": [{"provider": "a", "state": state}, {"provider": "b", "state": state}]})));
    }

    fn type_key(s: &mut Fake, provider: &str, key: &str) {
        open_key_form(s, provider);
        parts::set_field(s, KEY_INPUT, key);
        save_key(s, provider);
    }

    /// A key save sends the probe after its own reply, so the probe tests the new key. The save
    /// sends one `config-changed`, a check sends none.
    #[test]
    fn a_probe_waits_for_the_key_save() {
        let mut s = Fake::default();
        type_key(&mut s, "a", "new-key");
        assert_eq!(s.paths(), [KEY]);
        s.reply(KEY, Ok(json!({"ok": true})));
        assert_eq!(s.paths(), [KEY, PROBE]);
        assert_eq!(s.commands, ["config-changed"]);
        assert!(presses::busy_ids(&s.shell, "list").contains("a"));
        s.reply(PROBE, row_reply("a", "rejected"));
        assert_eq!(result(&s, "a"), Some((false, "Key saved, but it does not work. Key rejected: add a new key.".into())));
        assert!(presses::busy_ids(&s.shell, "list").is_empty());
        check(&mut s, "a");
        s.reply(PROBE, row_reply("a", "api_key"));
        assert_eq!(s.commands.len(), 1);
    }

    /// The reply of a check came in the same poll as the key save before it: the probe of the save
    /// does not drop it.
    #[test]
    fn a_probe_does_not_drop_the_reply_of_a_later_check() {
        let mut s = Fake::default();
        type_key(&mut s, "a", "new-key");
        check(&mut s, "b");
        s.shell.store_post(PROBE.into(), row_reply("b", "api_key"));
        s.reply(KEY, Ok(json!({"ok": true})));
        assert_eq!(result(&s, "b"), Some((true, "API key set.".into())));
        assert_eq!(s.paths(), [KEY, PROBE, PROBE]);
    }

    #[test]
    fn a_second_sign_in_does_not_replace_the_first() {
        let mut s = Fake::default();
        sign_in(&mut s, "openai-codex");
        sign_in(&mut s, "nous");
        assert_eq!(s.shell.local[FLOW]["provider"], "openai-codex");
        assert_eq!(result(&s, "nous"), Some((false, "Finish or cancel the other sign-in first.".into())));
        assert_eq!(s.paths(), [OAUTH_START]);
    }

    /// Three quick checks: each reply goes to the row that asked.
    #[test]
    fn quick_checks_keep_their_own_results() {
        let mut s = Fake::default();
        for p in ["a", "b", "c"] {
            check(&mut s, p);
        }
        assert_eq!(presses::busy_ids(&s.shell, "list").len(), 3);
        for (p, state) in [("a", "rejected"), ("b", "api_key"), ("c", "limited")] {
            assert_eq!(s.posted.last().map(|(_, b)| b["provider"].clone()), Some(json!(p)));
            s.reply(PROBE, row_reply(p, state));
        }
        assert_eq!(result(&s, "a"), Some((false, "Key rejected: add a new key.".into())));
        assert_eq!(result(&s, "b"), Some((true, "API key set.".into())));
        assert_eq!(result(&s, "c"), Some((false, "Rate limited.".into())));
        assert_eq!(s.posted.len(), 3);
    }

    /// The typed key stays when its save fails, and goes when the save works.
    #[test]
    fn a_failed_save_keeps_the_typed_key() {
        let mut s = Fake::default();
        type_key(&mut s, "a", "typed-key");
        s.reply(KEY, Err("/api/providers/key: HTTP 400: bad key".into()));
        assert_eq!(result(&s, "a"), Some((false, "bad key".into())));
        assert_eq!(s.typed(KEY_INPUT), "typed-key");
        assert_eq!(s.shell.local[KEY_FOR], json!("a"));
        assert_eq!(s.paths(), [KEY], "no probe after a failed save");
        save_key(&mut s, "a");
        s.reply(KEY, Ok(json!({})));
        assert_eq!(s.typed(KEY_INPUT), "");
        assert!(s.shell.local[KEY_FOR].is_null());
    }

    /// The row of a check goes when a save of the details works, so the row shows the new `GET`.
    #[test]
    fn a_config_change_drops_the_checked_rows() {
        let mut s = Fake::default();
        accounts(&mut s, "api_key");
        check(&mut s, "a");
        s.reply(PROBE, row_reply("a", "rejected"));
        let state = |s: &Fake| rows(&s.shell).unwrap().iter().find(|r| r["provider"] == "a").map(|r| s_of(r, "state").to_owned());
        assert_eq!(state(&s).as_deref(), Some("rejected"));
        crate::modal::save(&mut s, "a", "good-key");
        assert_eq!(state(&s).as_deref(), Some("rejected"));
        s.reply(KEY, Ok(json!({})));
        assert_eq!(state(&s).as_deref(), Some("api_key"));
        // A new mount starts from the `GET` too.
        check(&mut s, "a");
        s.reply(PROBE, row_reply("a", "rejected"));
        crate::mount(&mut s);
        assert_eq!(state(&s).as_deref(), Some("api_key"));
    }

    /// A press on another row does not take the start reply of a sign-in.
    #[test]
    fn a_sign_in_start_survives_a_press_on_another_row() {
        let mut s = Fake::default();
        sign_in(&mut s, "openai-codex");
        check(&mut s, "b");
        s.reply(PROBE, row_reply("b", "api_key"));
        s.reply(OAUTH_START, Ok(json!({"session_id": "s1", "user_code": "AB-12", "verification_uri": "https://example.com/device", "interval": 5})));
        let flow = &s.shell.local[FLOW];
        assert_eq!((s_of(flow, "session_id"), s_of(flow, "hint")), ("s1", "Enter code AB-12 at https://example.com/device"));
        assert_eq!(s.opened, ["https://example.com/device"]);
        // The poll goes on and ends the sign-in.
        s.shell.now += 6.0;
        assert!(crate::sync(&mut s));
        s.reply(OAUTH_POLL, Ok(json!({"status": "done", "label": "dev"})));
        assert!(s.shell.local[FLOW].is_null());
        assert_eq!(s.commands, ["config-changed"]);
        assert_eq!(s.paths().last(), Some(&PROBE));
    }

    /// A failed start ends the flow and shows its reason on its own row.
    #[test]
    fn a_failed_sign_in_start_ends_the_flow() {
        let mut s = Fake::default();
        sign_in(&mut s, "claude-code");
        check(&mut s, "b");
        s.reply("/api/auth/claude-cli/login", Ok(json!({"ok": false, "error": "no CLI"})));
        assert_eq!(result(&s, "claude-code"), Some((false, "no CLI".into())));
        assert!(s.shell.local[FLOW].is_null());
    }

    /// A Cursor sign-out sends `config-changed` after its status read, also when that read fails.
    /// A Claude sign-in sends it only for `done`.
    #[test]
    fn sign_out_and_claude_changes() {
        let mut s = Fake::default();
        sign_out(&mut s, &json!({"provider": "cursor-cli", "methods": ["cli_login"]}));
        s.reply("/api/auth/cursor-cli/logout", Ok(json!({})));
        assert!(s.commands.is_empty());
        s.reply(CURSOR_STATUS, Err("no answer".into()));
        assert_eq!(s.commands, ["config-changed"]);
        assert_eq!(result(&s, "cursor-cli"), Some((true, "Signed out.".into())));
        complete_claude(&mut s, "s1");
        s.reply(OAUTH_COMPLETE, Ok(json!({"status": "error", "error": "bad code"})));
        assert_eq!(s.commands.len(), 1);
        complete_claude(&mut s, "s1");
        s.reply(OAUTH_COMPLETE, Ok(json!({"status": "done", "row": {"state": "signed_in"}})));
        assert_eq!(s.commands.len(), 2);
    }

    /// React `cursorCliStatus` runs `clearCatalogSnapshot()`: the Cursor sign-out clears the
    /// Models snapshot and its once-per-start refresh; another provider does not.
    #[test]
    fn cursor_sign_out_resets_the_models_catalog() {
        let mut s = Fake::default();
        s.shell.local.insert(CATALOG_SNAPSHOT.into(), json!({"catalog": [{"spec": "p:n"}], "savedAt": 1}));
        sign_out(&mut s, &json!({"provider": "claude-code", "methods": ["cli_login"]}));
        assert!(s.shell.local[CATALOG_SNAPSHOT]["catalog"].is_array());
        assert!(s.shell.local.get(CATALOG_RESET).is_none());
        sign_out(&mut s, &json!({"provider": "cursor-cli", "methods": ["cli_login"]}));
        assert!(s.shell.local[CATALOG_SNAPSHOT].is_null());
        assert_eq!(s.shell.local[CATALOG_RESET], json!(true));
    }

    /// React `startClaude` opens `auth_url` when the start reply arrives, and starts with an empty
    /// code.
    #[test]
    fn the_claude_start_reply_opens_the_browser_once() {
        let mut s = Fake::default();
        parts::set_field(&mut s, CLAUDE_CODE, "old#code");
        sign_in(&mut s, "anthropic");
        assert!(!crate::sync(&mut s));
        assert!(s.opened.is_empty());
        let url = "https://claude.ai/oauth/authorize?code=true";
        s.reply(OAUTH_START, Ok(json!({"session_id": "s1", "auth_url": url})));
        assert_eq!(s.opened, [url]);
        assert_eq!(s.shell.local[CLAUDE]["session_id"], "s1");
        assert_eq!(s.typed(CLAUDE_CODE), "");
        // The press is over: a later sync opens nothing more.
        assert!(!crate::sync(&mut s));
        assert_eq!(s.opened.len(), 1);
        // A failed start opens nothing and keeps the error.
        let mut s = Fake::default();
        sign_in(&mut s, "anthropic");
        s.reply(OAUTH_START, Ok(json!({"error": "no flow"})));
        assert!(s.opened.is_empty());
        assert_eq!(result(&s, "anthropic"), Some((false, "no flow".into())));
        assert!(s.shell.local.get(CLAUDE).is_none_or(Value::is_null));
    }

    /// A new mount starts empty. A save of the last mount still sends its probe and its
    /// `config-changed`, but shows no result.
    #[test]
    fn a_new_mount_starts_empty() {
        let mut s = Fake::default();
        type_key(&mut s, "a", "typed-key");
        crate::mount(&mut s);
        assert_eq!(s.typed(KEY_INPUT), "");
        assert!(s.shell.local[KEY_FOR].is_null());
        assert!(presses::busy_ids(&s.shell, "list").is_empty());
        s.reply(KEY, Ok(json!({})));
        s.reply(PROBE, row_reply("a", "rejected"));
        assert_eq!(s.commands, ["config-changed"]);
        assert_eq!(result(&s, "a"), None);
        assert!(s.shell.local[ROWS].is_null());
    }
}
