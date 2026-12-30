//! The groups under the provider list (React `AccountsSettingsGroups.tsx`): Stored keys
//! (credential pools), AWS Bedrock and Worker platforms.
//!
//! As in `list.rs`, a press goes to the queue of `presses.rs`, and the `settled` function of its
//! group takes the reply.

use crate::list::check_line;
use crate::presses;
use crate::parts::{self, Field, SelectLook, clear_field, error_message, field_text, note, note_of, result_line, set_field};
use marionette_ui::settings::{self, ButtonKind, Row};
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, Shell, ShellHost};
use rune::{El, Tx, col, el, row, text};
use serde_json::{Map, Value, json};
use std::collections::HashSet;

pub const POOLS: &str = "/api/auth/pools";
pub const BEDROCK: &str = "/api/bedrock";
pub const PLATFORM: &str = "/api/platform";

/// The state of a new mount (React `useState`).
pub fn mount<S: ShellHost>(s: &mut S) {
    for key in [P_NOTE, P_CHECKS, P_CONFIRM, P_ADDING, P_PROVIDER, B_NOTE, B_EDITING, B_STATUS, W_NOTE, W_ADAPTERS] {
        s.act(Action::Local(key.into(), Value::Null));
    }
    clear_field(s, P_KEY);
    clear_field(s, P_LABEL);
    for (key, _) in B_FIELDS {
        clear_field(s, key);
    }
}

fn s_of<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or("")
}

/// Shows the result line `key` of a group.
fn say<S: ShellHost>(s: &mut S, key: &str, ok: bool, t: &str) {
    s.act(Action::Local(key.into(), note(ok, t)));
}

fn local_map(shell: &Shell, key: &str) -> Map<String, Value> {
    shell.local(key).and_then(Value::as_object).cloned().unwrap_or_default()
}

/// The group description text: `text-ui-11 text-faint` (part of `settings::group`).
fn group<S: ShellHost>(key: &str, title: &str, description: &str, rows: Vec<El>) -> El {
    settings::group(key, Some(title), Some(description), rows)
}

// ------------------------------------------------------------------
// Stored keys (credential pools)
// ------------------------------------------------------------------

/// `{ok, text}` of the group (React `note`).
const P_NOTE: &str = "pools.note";
/// `{entry_id: {kind: "checked", check} | {kind: "not_checked", text}}`.
const P_CHECKS: &str = "pools.checks";
/// The entry whose Remove waits for its confirm.
const P_CONFIRM: &str = "pools.confirming";
/// The gap under the `hover:underline` line of `text-ui-10` (line 15 px). Chromium draws the line
/// 5.5 px under the cap top of the text (probed in `providers-pool-remove-hover`).
const UNDERLINE_BOTTOM: f32 = 2.5;
const P_ADDING: &str = "pools.adding";
const P_PROVIDER: &str = "pools.provider";
const P_KEY: &str = "pools.key";
const P_LABEL: &str = "pools.label";

/// `tabular-nums`.
const TNUM: [([u8; 4], u16); 1] = [(*b"tnum", 1)];

const STRATEGIES:[(&str, &str); 4] = [("fill_first", "First key until it fails"), ("round_robin", "Take turns"), ("least_used", "Least used first"), ("random", "Random")];

fn strategy_text(s: &str) -> String {
    STRATEGIES.iter().find(|(k, _)| *k == s).map_or(s, |(_, t)| t).to_owned()
}

/// React `entryState`.
fn entry_state(e: &Value) -> &'static str {
    if e["first"].as_bool().unwrap_or(false) {
        return "in_use";
    }
    if e["usable"].as_bool().unwrap_or(false) {
        return "ready";
    }
    let code = e["last_error_code"].as_i64().unwrap_or(0);
    if s_of(e, "last_status") == "dead" || code == 401 || code == 403 { "rejected" } else { "limited" }
}

fn entry_state_text(state: &str) -> &'static str {
    match state {
        "in_use" => "In use",
        "ready" => "Ready",
        "rejected" => "Rejected",
        _ => "Limit reached",
    }
}

fn entry_tone(state: &str) -> rune::Color {
    let c = colors();
    match state {
        "in_use" => c.good,
        "ready" => c.faint,
        "rejected" => c.risk,
        _ => c.warn,
    }
}

/// React `entryName`.
fn entry_name(e: &Value, provider: &str) -> String {
    let label = s_of(e, "label");
    if label == format!("{provider}-settings") {
        return "Saved in Settings".into();
    }
    if label == "keys.json" || s_of(e, "source") == "keys.json" {
        return "From the key file".into();
    }
    if let Some(env) = label.strip_prefix("env:") {
        return format!("From the environment ({env})");
    }
    if label.is_empty() { s_of(e, "id").to_owned() } else { label.to_owned() }
}

/// React `providerMessage`: the provider's words from a stored JSON body.
fn provider_message(raw: &str) -> String {
    let t = raw.trim();
    if !t.starts_with('{') {
        return t.to_owned();
    }
    if let Ok(v) = serde_json::from_str::<Value>(t) {
        match v.get("error") {
            Some(Value::String(e)) => return e.clone(),
            Some(e) => {
                if let Some(m) = e.get("message").and_then(Value::as_str) {
                    return m.to_owned();
                }
            }
            None => {}
        }
    }
    t.to_owned()
}

fn failure_text(e: &Value) -> String {
    if e["usable"].as_bool().unwrap_or(false) {
        return String::new();
    }
    let code = e["last_error_code"].as_i64().filter(|c| *c != 0).map(|c| format!("HTTP {c}")).unwrap_or_default();
    let msg = provider_message(s_of(e, "last_error_message"));
    [code, msg].into_iter().filter(|s| !s.is_empty()).collect::<Vec<_>>().join(": ")
}

fn pool_summary(pool: &Value, entries: &[Value]) -> String {
    let count = entries.len();
    let down = entries.iter().filter(|e| !e["usable"].as_bool().unwrap_or(false)).count();
    let total = format!("{count} credential{}", if count == 1 { "" } else { "s" });
    let usable = if down > 0 { format!(", {down} not usable") } else { String::new() };
    let strategy = Some(s_of(pool, "strategy")).filter(|s| !s.is_empty()).unwrap_or("fill_first");
    let order = if count > 1 { format!(" Order: {}.", strategy_text(strategy)) } else { String::new() };
    format!("{total}{usable}.{order}")
}

/// Takes the reply of a pool press. React sends `harness-config-changed` (`changed()`) after an
/// add, a remove and a check that work. A new order only loads the list again.
pub fn pools_settled<S: ShellHost>(s: &mut S, p: &Value, r: &Result<Value, String>) -> bool {
    let show = !presses::is_quiet(p);
    let v = match r {
        Err(e) => {
            if show {
                say(s, P_NOTE, false, &error_message(e));
            }
            return false;
        }
        Ok(v) => v,
    };
    let id = s_of(p, "id");
    match s_of(p, "kind") {
        "add" => {
            if show {
                // React empties the two fields only when the add works.
                s.act(Action::Local(P_ADDING.into(), json!(false)));
                clear_field(s, P_KEY);
                clear_field(s, P_LABEL);
                say(s, P_NOTE, true, &format!("Key added to {}.", s_of(p, "provider")));
            }
        }
        "remove" => {
            if show {
                if s.shell().local(P_CONFIRM).and_then(Value::as_str) == Some(id) {
                    s.act(Action::Local(P_CONFIRM.into(), Value::Null));
                }
                say(s, P_NOTE, true, &format!("Credential removed from {}.", s_of(p, "name")));
            }
        }
        "check" => {
            if show {
                let result = match v.get("check").filter(|c| c.is_object()) {
                    Some(c) => json!({ "kind": "checked", "check": c }),
                    None => {
                        let e = s_of(v, "error");
                        json!({ "kind": "not_checked", "text": if e.is_empty() { "The provider did not answer." } else { e } })
                    }
                };
                let mut checks = local_map(s.shell(), P_CHECKS);
                checks.insert(id.to_owned(), result);
                s.act(Action::Local(P_CHECKS.into(), Value::Object(checks)));
            }
        }
        _ => return false,
    }
    presses::changed(s);
    false
}

/// React `work`: the note goes, then the request goes out.
fn pools_work<S: ShellHost>(s: &mut S, mut press: Value, path: &str, body: Value) {
    s.act(Action::Local(P_NOTE.into(), Value::Null));
    press["group"] = json!("pools");
    presses::start(s, press, vec![(path, body)]);
}

pub fn pools_view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let shell = s.shell();
    let data = shell.get(POOLS);
    let busy = presses::busy_ids(shell, "pools");
    let checks = local_map(shell, P_CHECKS);
    let confirming = shell.local(P_CONFIRM).and_then(Value::as_str).unwrap_or("").to_owned();
    let adding = shell.local(P_ADDING).and_then(Value::as_bool).unwrap_or(false);
    let note = shell.local(P_NOTE).and_then(note_of).or_else(|| shell.get_error(POOLS).map(|e| (false, format!("Stored keys did not load: {}", error_message(e)))));

    let key_providers: Vec<(String, String)> = data
        .and_then(|d| d.get("key_providers"))
        .and_then(Value::as_array)
        .map(|a| a.iter().map(|p| (s_of(p, "provider").to_owned(), s_of(p, "name").to_owned())).collect())
        .unwrap_or_default();
    let chosen = shell.local(P_PROVIDER).and_then(Value::as_str).filter(|p| !p.is_empty()).map(str::to_owned);
    let add_to = chosen.or_else(|| key_providers.first().map(|p| p.0.clone())).unwrap_or_default();
    let strategies: Vec<String> = data
        .and_then(|d| d.get("strategies"))
        .and_then(Value::as_array)
        .filter(|a| !a.is_empty())
        .map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect())
        .unwrap_or_else(|| STRATEGIES.iter().map(|(k, _)| (*k).to_owned()).collect());
    let pools: Vec<&Value> = data
        .and_then(|d| d.get("pools"))
        .and_then(Value::as_array)
        .map(|a| a.iter().filter(|p| p.get("entries").and_then(Value::as_array).is_some_and(|e| !e.is_empty())).collect())
        .unwrap_or_default();

    let mut rows: Vec<El> = Vec::new();
    for pool in &pools {
        let provider = s_of(pool, "provider").to_owned();
        let pool_name = Some(s_of(pool, "name")).filter(|n| !n.is_empty()).unwrap_or(&provider).to_owned();
        let entries: Vec<Value> = pool["entries"].as_array().cloned().unwrap_or_default();
        let key = format!("pool-{provider}");
        let mut r = Row::new(&key, &pool_name).description(&pool_summary(pool, &entries));
        if entries.len() > 1 {
            let strategy = Some(s_of(pool, "strategy")).filter(|s| !s.is_empty()).unwrap_or("fill_first").to_owned();
            let p = provider.clone();
            let options = strategies.iter().map(|s| (s.clone(), strategy_text(s))).collect();
            r = r.control(parts::select::<S>(
                s,
                format!("accounts-strategy-{provider}"),
                format!("Key order for {provider}"),
                options,
                &strategy,
                busy.contains(provider.as_str()),
                SelectLook { size: 10.0, color: c.muted, py: rem(0.125) },
                move |s: &mut S, v: String| pools_work(s, json!({ "kind": "strategy", "id": p }), "/api/auth/pools/strategy", json!({ "provider": p, "strategy": v })),
            ));
        }
        let items = entries.iter().enumerate().map(|(i, entry)| pool_entry(s, pool, &provider, &pool_name, entry, i, &busy, &confirming, checks.get(s_of(entry, "id"))));
        r = r.child(col().key(format!("{key}-entries")).role("list").w_full().gap(rem(0.25)).children(items));
        rows.push(r.build());
    }

    let loaded_empty = data.is_some() && pools.is_empty();
    let description = format!(
        "{}One more key goes after the keys that the provider has. To put a key first, save it in the provider row.",
        if loaded_empty { "No provider has a stored credential. " } else { "" }
    );
    let mut add = Row::new("pool-add", "Add a key").description(&description);
    if !adding {
        add = add.control(settings::button::<S>("pool-add-open", "Add key", ButtonKind::Primary, key_providers.is_empty(), |s: &mut S, _tx: &mut Tx| {
            s.act(Action::Local(P_ADDING.into(), json!(true)));
        }));
    }
    if adding || note.is_some() {
        let mut parts_v: Vec<El> = Vec::new();
        if adding {
            let typed = field_text(s, P_KEY);
            let add_busy = busy.contains("add");
            let to = add_to.clone();
            let select = parts::select::<S>(
                s,
                "accounts-add-provider".into(),
                "Provider for the extra key".into(),
                key_providers.clone(),
                &add_to,
                false,
                SelectLook { size: 11.0, color: c.txt, py: rem(0.25) },
                |s: &mut S, v: String| s.act(Action::Local(P_PROVIDER.into(), json!(v))),
            );
            let key_field = Field::new(P_KEY, "Extra API key", "Paste the API key").secure().build(s, false).w(0.0).grow(1.0).min_w(rem(10.0));
            // React gives this field `w-36` and the `w-full` of `FIELD`. Tailwind puts `w-full`
            // later in its CSS, so the field fills its own line and the buttons wrap under it.
            let label_field = Field::new(P_LABEL, "Key name", "Name (optional)").sans().build(s, false).w_full();
            parts_v.push(
                row()
                    .key("pool-add-form")
                    .w_full()
                    .flex_wrap()
                    .items_center()
                    .gap(rem(0.5))
                    .child(select)
                    .child(key_field)
                    .child(label_field)
                    .child(settings::button::<S>("pool-add-save", if add_busy { "Adding..." } else { "Save key" }, ButtonKind::Primary, add_busy || typed.is_empty(), move |s: &mut S, _tx: &mut Tx| {
                        let value = field_text(s, P_KEY);
                        if value.is_empty() || to.is_empty() {
                            return;
                        }
                        let label = field_text(s, P_LABEL);
                        pools_work(s, json!({ "kind": "add", "id": "add", "provider": to }), "/api/auth/pools/add", json!({ "provider": to, "type": "api_key", "api_key": value, "label": label }));
                    }))
                    .child(settings::button::<S>("pool-add-cancel", "Cancel", ButtonKind::Quiet, false, |s: &mut S, _tx: &mut Tx| {
                        s.act(Action::Local(P_ADDING.into(), json!(false)));
                        clear_field(s, P_KEY);
                    })),
            );
        }
        if let Some((ok, t)) = &note {
            parts_v.push(result_line("pool-note", *ok, t));
        }
        add = add.child(col().key("pool-add-body").w_full().gap(rem(0.375)).children(parts_v));
    }
    rows.push(add.build());
    group::<S>(
        "credential-pools",
        "Stored keys",
        "Every credential that Marionette holds, one row for each provider. The pilot takes the first usable one. When a provider refuses a key, the pilot takes the next key of that provider.",
        rows,
    )
}

#[allow(clippy::too_many_arguments)]
fn pool_entry<S: ShellHost>(s: &S, _pool: &Value, provider: &str, pool_name: &str, entry: &Value, index: usize, busy: &HashSet<&str>, confirming: &str, result: Option<&Value>) -> El {
    let _ = s;
    let c = colors();
    let id = s_of(entry, "id").to_owned();
    let state = entry_state(entry);
    let name = entry_name(entry, provider);
    let masked = s_of(entry, "masked").to_owned();
    let failure = failure_text(entry);
    let is_busy = busy.contains(id.as_str());
    let key = format!("pool-entry-{id}");
    let k = |p: &str| format!("{key}-{p}");
    let f10 = parts::sans(10.0, 400.0);
    let requests = entry["request_count"].as_i64().unwrap_or(0);
    let kind = if s_of(entry, "auth_type") == "oauth" { "Sign-in" } else { "API key" };
    let mut left = row()
        .key(k("left"))
        .items_center()
        .gap(rem(0.375))
        .min_w(0.0)
        .shrink()
        .child(el().key(k("dot")).w(rem(0.375)).h(rem(0.375)).radius(rem(0.1875)).fill(entry_tone(state)))
        .child(text(format!("{}.", index + 1)).key(k("index")).font(f10).font_features(TNUM).color(c.faint).single_line())
        .child(text(name).key(k("name")).font(f10).color(c.txt).truncate().shrink());
    if !masked.is_empty() {
        left = left.child(text(masked).key(k("masked")).font(parts::mono(10.0, 400.0)).color(c.faint).single_line());
    }
    left = left
        .child(text(entry_state_text(state)).key(k("state")).font(f10).color(if state == "rejected" { c.risk } else { c.muted }).single_line())
        .child(text(format!("{kind}, {requests} request{}", if requests == 1 { "" } else { "s" })).key(k("kind")).font(f10).font_features(TNUM).color(c.faint).single_line());
    let (p1, i1, n1) = (provider.to_owned(), id.clone(), pool_name.to_owned());
    let i2 = id.clone();
    let right = row()
        .key(k("right"))
        .items_center()
        .gap(rem(0.75))
        .child(settings::button::<S>(&k("check"), if is_busy && confirming != id { "Checking..." } else { "Check" }, ButtonKind::Quiet, is_busy, move |s: &mut S, _tx: &mut Tx| {
            pools_work(s, json!({ "kind": "check", "id": i1, "name": n1 }), "/api/auth/pools/check", json!({ "provider": p1, "entry_id": i1 }))
        }))
        .child(settings::button::<S>(&k("remove"), "Remove", ButtonKind::Quiet, is_busy || confirming == id, move |s: &mut S, _tx: &mut Tx| {
            s.act(Action::Local(P_CONFIRM.into(), json!(i2)))
        }));
    let mut body = vec![row().key(k("line")).w_full().items_center().justify_between().gap(rem(0.5)).child(left).child(right)];
    if !failure.is_empty() && result.is_none() {
        body.push(text(failure).key(k("failure")).font(f10).color(c.risk).wrap_anywhere().mt(rem(0.125)));
    }
    if let Some(r) = result {
        let (bad, t) = if s_of(r, "kind") == "checked" {
            (!r["check"]["ok"].as_bool().unwrap_or(false), check_line(&r["check"]))
        } else {
            (false, s_of(r, "text").to_owned())
        };
        body.push(text(t).key(k("result")).role(if bad { "alert" } else { "status" }).font(f10).color(if bad { c.risk } else { c.muted }).wrap_anywhere().mt(rem(0.125)));
    }
    if confirming == id {
        let (p2, i3, n2) = (provider.to_owned(), id.clone(), pool_name.to_owned());
        let confirm = row()
            .key(k("confirm-yes"))
            .role("button")
            .label("Remove it")
            .focusable(!is_busy)
            .cursor(rune::Cursor::Pointer)
            .opacity(if is_busy { 0.3 } else { 1.0 })
            .on_press(move |s: &mut S, _tx: &mut Tx| {
                if presses::busy_ids(s.shell(), "pools").contains(i3.as_str()) {
                    return;
                }
                pools_work(s, json!({ "kind": "remove", "id": i3, "name": n2 }), "/api/auth/pools/remove", json!({ "provider": p2, "entry_id": i3 }))
            })
            // React `hover:underline`: a 1 px line under the text shows while the pointer is on it
            // (the build of the Rune kit `Link`).
            .hover_group()
            .child(
                el().child(text("Remove it").font(f10).color(c.risk).single_line()).child(
                    el().key(k("confirm-underline")).pin(Some(0.0), None, Some(0.0), Some(UNDERLINE_BOTTOM)).h(1.0).fill(c.risk).a11y_hidden().group_opacity(0.0, 1.0),
                ),
            );
        body.push(
            row()
                .key(k("confirm"))
                .w_full()
                .flex_wrap()
                .items_center()
                .gap(rem(0.75))
                .mt(rem(0.125))
                .child(text("Remove this credential from Marionette? It stays valid at the provider.").key(k("confirm-text")).font(f10).color(c.muted).wrap())
                .child(confirm)
                .child(settings::button::<S>(&k("confirm-cancel"), "Cancel", ButtonKind::Quiet, false, |s: &mut S, _tx: &mut Tx| {
                    s.act(Action::Local(P_CONFIRM.into(), Value::Null))
                })),
        );
    }
    col().key(key).role("listitem").w_full().children(body)
}

// ------------------------------------------------------------------
// AWS Bedrock
// ------------------------------------------------------------------

const B_NOTE: &str = "bedrock.note";
const B_EDITING: &str = "bedrock.editing";
/// The status from the last save or disconnect (React `setStatus(next)`).
const B_STATUS: &str = "bedrock.status";

/// The draft fields: field key, status key of its first value.
const B_FIELDS: [(&str, &str); 7] = [
    ("bedrock.bearer", ""),
    ("bedrock.access_key", ""),
    ("bedrock.secret_key", ""),
    ("bedrock.session_token", ""),
    ("bedrock.region", "aws_region"),
    ("bedrock.region_alt", "bedrock_region"),
    ("bedrock.model_id", "model_id"),
];

/// React `bedrockPatch`: secrets go only when typed. Region and model always go.
pub fn bedrock_patch(draft: [&str; 7], configured: bool) -> Option<Value> {
    let [bearer, access, secret, token, region, alt, model] = draft.map(str::trim);
    let mut patch = Map::new();
    for (k, v) in [("AWS_BEARER_TOKEN_BEDROCK", bearer), ("AWS_ACCESS_KEY_ID", access), ("AWS_SECRET_ACCESS_KEY", secret), ("AWS_SESSION_TOKEN", token)] {
        if !v.is_empty() {
            patch.insert(k.into(), json!(v));
        }
    }
    patch.insert("AWS_REGION".into(), json!(region));
    patch.insert("BEDROCK_REGION".into(), json!(alt));
    patch.insert("BEDROCK_MODEL_ID".into(), json!(model));
    let has_auth = !bearer.is_empty() || (!access.is_empty() && !secret.is_empty()) || configured;
    if !has_auth && region.is_empty() && alt.is_empty() && model.is_empty() {
        return None;
    }
    Some(Value::Object(patch))
}

/// Takes the reply of a Bedrock save or disconnect (React `run`).
pub fn bedrock_settled<S: ShellHost>(s: &mut S, p: &Value, r: &Result<Value, String>) -> bool {
    let show = !presses::is_quiet(p);
    match r {
        Err(e) => {
            if show {
                say(s, B_NOTE, false, &error_message(e));
            }
        }
        Ok(v) => {
            if show {
                s.act(Action::Local(B_STATUS.into(), v.clone()));
                s.act(Action::Local(B_EDITING.into(), json!(false)));
                reset_draft(s, v);
                say(s, B_NOTE, true, s_of(p, "done"));
            }
            presses::changed(s);
        }
    }
    false
}

fn bedrock_run<S: ShellHost>(s: &mut S, body: Value, done: &str) {
    s.act(Action::Local(B_NOTE.into(), Value::Null));
    presses::start(s, json!({ "group": "bedrock", "id": "bedrock", "done": done }), vec![(BEDROCK, body)]);
}

/// React `draftFrom(status)`.
fn reset_draft<S: ShellHost>(s: &mut S, status: &Value) {
    for (f, k) in B_FIELDS {
        set_field(s, f, if k.is_empty() { "" } else { s_of(status, k) });
    }
}

pub fn bedrock_view<S: ShellHost>(s: &S) -> El {
    let shell = s.shell();
    let busy = !presses::busy_ids(shell, "bedrock").is_empty();
    let status = shell.local(B_STATUS).filter(|v| v.is_object()).or_else(|| shell.get(BEDROCK)).cloned().unwrap_or(Value::Null);
    let editing = shell.local(B_EDITING).and_then(Value::as_bool).unwrap_or(false);
    let note = shell.local(B_NOTE).and_then(note_of).or_else(|| shell.get_error(BEDROCK).map(|e| (false, format!("Bedrock status did not load: {}", error_message(e)))));
    let configured = status["configured"].as_bool().unwrap_or(false);
    let state = if configured {
        format!("Configured ({})", Some(s_of(&status, "auth_mode")).filter(|m| !m.is_empty()).unwrap_or("credentials"))
    } else {
        "Not set".into()
    };
    let mut r = Row::new("bedrock-row", "AWS Bedrock").description("A bearer token, or an access key with its secret key.").state(&state);
    if !editing {
        let st = status.clone();
        let mut ctl = row().key("bedrock-controls").items_center().gap(rem(0.5));
        if configured {
            ctl = ctl.child(settings::button::<S>("bedrock-disconnect", "Disconnect", ButtonKind::Quiet, busy, |s: &mut S, _tx: &mut Tx| {
                bedrock_run(s, json!({ "clear": true }), "Bedrock credentials removed.")
            }));
        }
        ctl = ctl.child(settings::button::<S>("bedrock-edit", if configured { "Edit" } else { "Set up" }, ButtonKind::Primary, false, move |s: &mut S, _tx: &mut Tx| {
            reset_draft(s, &st);
            s.act(Action::Local(B_EDITING.into(), json!(true)));
        }));
        r = r.control(ctl);
    }
    if editing || note.is_some() {
        let mut body: Vec<El> = Vec::new();
        if editing {
            let keep = |has: &str, name: &str| if status[has].as_bool().unwrap_or(false) { format!("{name} (empty keeps the stored value)") } else { name.to_owned() };
            let f = |key: &'static str, label: &str, ph: String, secure: bool| {
                let field = Field::new(key, label, ph);
                (if secure { field.secure() } else { field }).build(s, busy)
            };
            let cell = |e: El| e.grow(1.0).min_w(0.0);
            let st = status.clone();
            body.push(
                col()
                    .key("bedrock-form")
                    .w_full()
                    .gap(rem(0.375))
                    .child(f("bedrock.bearer", "Bedrock bearer token", keep("has_bearer", "AWS_BEARER_TOKEN_BEDROCK"), true).w_full())
                    .child(
                        row()
                            .key("bedrock-keys")
                            .w_full()
                            .gap(rem(0.375))
                            .child(cell(f("bedrock.access_key", "AWS access key id", keep("has_access_key", "AWS_ACCESS_KEY_ID"), true)))
                            .child(cell(f("bedrock.secret_key", "AWS secret access key", keep("has_access_key", "AWS_SECRET_ACCESS_KEY"), true))),
                    )
                    .child(f("bedrock.session_token", "AWS session token", keep("has_session_token", "AWS_SESSION_TOKEN (optional)"), true).w_full())
                    .child(
                        row()
                            .key("bedrock-regions")
                            .w_full()
                            .gap(rem(0.375))
                            .child(cell(f("bedrock.region", "AWS region", "AWS_REGION (us-east-1)".into(), false)))
                            .child(cell(f("bedrock.region_alt", "Bedrock region", "BEDROCK_REGION (optional)".into(), false)))
                            .child(cell(f("bedrock.model_id", "Default inference profile", "Inference profile (optional)".into(), false))),
                    )
                    .child(
                        row()
                            .key("bedrock-buttons")
                            .items_center()
                            .gap(rem(0.5))
                            .child(settings::button::<S>("bedrock-save", if busy { "Saving..." } else { "Save" }, ButtonKind::Primary, busy, move |s: &mut S, _tx: &mut Tx| {
                                let d: Vec<String> = B_FIELDS.iter().map(|(k, _)| field_text(s, k)).collect();
                                let draft: [&str; 7] = std::array::from_fn(|i| d[i].as_str());
                                let configured = st["configured"].as_bool().unwrap_or(false);
                                match bedrock_patch(draft, configured) {
                                    Some(patch) => bedrock_run(s, patch, "Bedrock credentials saved."),
                                    None => {
                                        say(s, B_NOTE, false, "Enter a bearer token, or an access key and a secret key.");
                                    }
                                }
                            }))
                            .child(settings::button::<S>("bedrock-cancel", "Cancel", ButtonKind::Quiet, false, |s: &mut S, _tx: &mut Tx| {
                                s.act(Action::Local(B_EDITING.into(), json!(false)));
                            })),
                    ),
            );
        }
        if let Some((ok, t)) = &note {
            body.push(result_line("bedrock-note", *ok, t));
        }
        r = r.child(col().key("bedrock-body").w_full().gap(rem(0.375)).children(body));
    }
    group::<S>("bedrock", "AWS Bedrock", "Workers on the agentic adapter use these credentials for Bedrock models.", vec![r.build()])
}

// ------------------------------------------------------------------
// Worker platforms
// ------------------------------------------------------------------

const W_NOTE: &str = "platform.note";
/// The adapters from the last toggle reply (React `setAdapters(res.adapters)`).
const W_ADAPTERS: &str = "platform.adapters";

fn adapters(shell: &Shell) -> Option<Vec<Value>> {
    shell.local(W_ADAPTERS).and_then(Value::as_array).cloned().or_else(|| shell.get(PLATFORM)?.get("adapters")?.as_array().cloned())
}

/// Takes the reply of a platform switch.
pub fn platform_settled<S: ShellHost>(s: &mut S, p: &Value, r: &Result<Value, String>) -> bool {
    if presses::is_quiet(p) {
        return false;
    }
    match r {
        Err(e) => {
            let t = Some(error_message(e)).filter(|m| !m.is_empty()).unwrap_or_else(|| format!("{} did not change.", s_of(p, "id")));
            say(s, W_NOTE, false, &t);
        }
        Ok(v) => {
            if let Some(a) = v.get("adapters").filter(|a| a.is_array()) {
                s.act(Action::Local(W_ADAPTERS.into(), a.clone()));
            }
        }
    }
    false
}

fn toggle<S: ShellHost>(s: &mut S, name: &str, enabled: bool) {
    s.act(Action::Local(W_NOTE.into(), Value::Null));
    presses::start(s, json!({ "group": "platform", "id": name }), vec![(PLATFORM, json!({ "name": name, "enabled": enabled }))]);
}

pub fn platforms_view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let shell = s.shell();
    let busy = presses::busy_ids(shell, "platform");
    let note = shell.local(W_NOTE).and_then(note_of).or_else(|| shell.get_error(PLATFORM).map(|e| (false, format!("Worker platforms did not load: {}", error_message(e)))));
    let list = adapters(shell);
    let mut rows: Vec<El> = Vec::new();
    if list.is_none() && note.is_none() {
        rows.push(Row::new("platform-loading", "Loading worker platforms...").build());
    }
    for a in list.unwrap_or_default() {
        let name = s_of(&a, "name").to_owned();
        let enabled = a["enabled"].as_bool().unwrap_or(false);
        let state = if !a["available"].as_bool().unwrap_or(false) {
            "Not installed"
        } else if a["implement_capable"].as_bool().unwrap_or(false) {
            "Edits code"
        } else {
            "Analysis only"
        };
        let key = format!("platform-{name}");
        // React puts a `font-mono` span in the sans label line. The Menlo box sits 0.5 px higher
        // than the sans strut, so the line is 0.5 px taller above the text (probed 104 against
        // 103 device px for each row).
        let label = el().pt(0.5).child(text(name.clone()).key(format!("{key}-label")).font(parts::mono(12.0, 400.0)).color(c.txt).wrap());
        let is_busy = busy.contains(name.as_str());
        let n = name.clone();
        // React `aria-disabled:opacity-50` while its toggle runs; a press then does nothing.
        let sw = settings::switch_flex::<S>(&format!("{key}-switch"), enabled, &format!("Use {name} for workers"), is_busy, move |s: &mut S, on: bool| {
            let busy_now = presses::busy_ids(s.shell(), "platform").contains(n.as_str());
            if !busy_now {
                toggle(s, &n, on);
            }
        });
        let mut r = Row::with_label(&key, label).state(state).control(sw);
        let note_text = s_of(&a, "note");
        if !note_text.is_empty() {
            r = r.description(note_text);
        }
        rows.push(r.build());
    }
    if let Some((ok, t)) = &note {
        rows.push(Row::with_label("platform-note", result_line("platform-note-text", *ok, t)).build());
    }
    group::<S>(
        "worker-platforms",
        "Worker platforms",
        "Optional. Workers run on the built-in provider worker by default. Turn on a platform to send worker runs to that coding-agent CLI.",
        rows,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pool_texts() {
        let e = json!({"label": "env:OPENROUTER_API_KEY", "usable": false, "last_status": "dead", "last_error_code": 401, "last_error_message": "{\"error\": {\"message\": \"No auth credentials found\"}}"});
        assert_eq!(entry_name(&e, "openrouter"), "From the environment (OPENROUTER_API_KEY)");
        assert_eq!(entry_state(&e), "rejected");
        assert_eq!(failure_text(&e), "HTTP 401: No auth credentials found");
        let pool = json!({"strategy": "round_robin"});
        assert_eq!(pool_summary(&pool, &[e.clone(), json!({"usable": true})]), "2 credentials, 1 not usable. Order: Take turns.");
    }

    #[test]
    fn bedrock_patches() {
        assert_eq!(bedrock_patch(["", "", "", "", "", "", ""], false), None);
        let p = bedrock_patch([" tok ", "", "", "", "us-east-1", "", ""], false).unwrap();
        assert_eq!(p["AWS_BEARER_TOKEN_BEDROCK"], "tok");
        assert_eq!(p["BEDROCK_REGION"], "");
        assert!(p.get("AWS_ACCESS_KEY_ID").is_none());
        assert!(bedrock_patch(["", "", "", "", "", "", ""], true).is_some());
    }

    use crate::presses::fake::Fake;

    const CHECK: &str = "/api/auth/pools/check";

    fn check(s: &mut Fake, id: &str) {
        pools_work(s, json!({ "kind": "check", "id": id, "name": "OpenRouter" }), CHECK, json!({ "provider": "openrouter", "entry_id": id }));
    }

    /// Quick checks of two keys: each answer shows at its own key.
    #[test]
    fn quick_key_checks_keep_their_own_results() {
        let mut s = Fake::default();
        check(&mut s, "k1");
        check(&mut s, "k2");
        assert_eq!(presses::busy_ids(&s.shell, "pools").len(), 2);
        s.reply(CHECK, Ok(json!({"check": {"ok": true, "status": 200}})));
        assert_eq!(s.posted.last().map(|(_, b)| b["entry_id"].clone()), Some(json!("k2")));
        s.reply(CHECK, Ok(json!({"error": "no answer"})));
        let checks = local_map(&s.shell, P_CHECKS);
        assert_eq!(checks["k1"]["check"]["ok"], true);
        assert_eq!(checks["k2"], json!({"kind": "not_checked", "text": "no answer"}));
        assert_eq!(s.commands.len(), 2);
    }

    /// The error of the first platform switch stays when a second switch waits behind it.
    #[test]
    fn a_failed_switch_keeps_its_error() {
        let mut s = Fake::default();
        toggle(&mut s, "codex", true);
        toggle(&mut s, "fx", true);
        s.reply(PLATFORM, Err("/api/platform: HTTP 500: codex is locked".into()));
        s.reply(PLATFORM, Ok(json!({"adapters": [{"name": "fx", "enabled": true}]})));
        assert_eq!(s.shell.local(W_NOTE).and_then(note_of), Some((false, "codex is locked".into())));
        assert_eq!(adapters(&s.shell).map(|a| a.len()), Some(1));
        assert!(s.commands.is_empty());
    }

    /// A good save empties the typed secrets, a failed one keeps them, and a new mount starts
    /// empty.
    #[test]
    fn typed_secrets_go_after_a_save_and_at_a_mount() {
        let mut s = Fake::default();
        set_field(&mut s, "bedrock.bearer", "typed");
        s.act(Action::Local(B_EDITING.into(), json!(true)));
        bedrock_run(&mut s, json!({}), "Saved.");
        s.reply(BEDROCK, Err("/api/bedrock: HTTP 400: bad".into()));
        assert_eq!(s.typed("bedrock.bearer"), "typed");
        assert_eq!(s.shell.local[B_EDITING], true);
        bedrock_run(&mut s, json!({}), "Saved.");
        s.reply(BEDROCK, Ok(json!({"configured": true, "aws_region": "us-east-1"})));
        assert_eq!((s.typed("bedrock.bearer"), s.typed("bedrock.region")), (String::new(), "us-east-1".into()));
        assert_eq!(s.shell.local[B_EDITING], false);
        set_field(&mut s, P_KEY, "typed");
        crate::mount(&mut s);
        assert_eq!((s.typed(P_KEY), s.typed("bedrock.region")), (String::new(), String::new()));
        assert!(s.shell.local[B_NOTE].is_null() && s.shell.local[B_STATUS].is_null());
    }
}
