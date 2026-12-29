//! The Advanced page of Settings (React `components/AdvancedSettingsPage.tsx`).
//!
//! Groups: Memory and skills (Agent memory and Skills and rules open under their rows), Automation
//! (Schedules), Lifecycle hooks, Wiki, Chat archive, and App (the Electron live UI switch and the
//! relaunch, only when the desktop bridge answers).

mod clock;
mod kit;
mod memory;
mod schedule_editor;
mod schedules;
mod skills;

use kit::{Field, backend_error, clear, field, field_text, flag, local, post, select, set, set_field, settle, slot};
use marionette_ui::settings::{self as ui, ButtonKind, Row, font};
use marionette_ui::shell::wants_key;
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, Tx, col, el, row, text};
use serde_json::{Value, json};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "advanced";

const HOOKS: &str = "/api/hooks";
const WIKI: &str = "/api/wiki/config";
const ARCHIVE: &str = "/api/archive/status";

/// The `GET` paths that this page reads. The open rows add theirs (`wants_key(PAGE)`).
pub const WANTS: &[&str] = &[HOOKS, WIKI, ARCHIVE];

/// The poll while the page shows (0: no timer). React reads these once per open.
pub const POLL_MS: u64 = 0;

const SELF_DEV_GET: &str = "/bridge/desktop/selfDev.get";
const SELF_DEV_SET: &str = "/bridge/desktop/selfDev.set";
const RESTART: &str = "/bridge/desktop/restart";

/// The open rows: id, label, description, the `GET` paths of the open pane.
const OPEN_ROWS: &[(&str, &str, &str, &[&str])] = &[
    ("memory", "Agent memory", "Facts and preferences that the agent keeps from one session to the next.", memory::WANTS),
    ("skills", "Skills and rules", "Approve or reject the skills and rules that the agent proposes. Approved items load in the next session.", skills::WANTS),
    ("schedules", "Schedules", "Send a prompt to the agent on a timer.", schedules::WANTS),
];

fn open_key(id: &str) -> String {
    format!("advanced.open.{id}")
}

/// `shell.local`: `pendingExpandMemory` of `lib/memoryDeepLink.ts` (JSON true). The palette command
/// `open-memory` sets it (`mn_palette::EXPAND_MEMORY`) and opens this page. The page takes it when it
/// opens, opens Agent memory under its row, and clears the key.
pub const EXPAND_MEMORY: &str = "settings.expand_memory";
/// `shell.local`: `pendingExpandSkills`, the same latch for Skills and rules (React "Review in
/// Skills" of the composer).
pub const EXPAND_SKILLS: &str = "settings.expand_skills";
/// The row of each latch.
const EXPANDS: &[(&str, &str)] = &[("memory", EXPAND_MEMORY), ("skills", EXPAND_SKILLS)];
/// `shell.local` prefix: the `Shell::now` at which a latch opened a row. The page mount keeps a
/// row open that a latch opened in the same frame (the mount handlers of one frame have no
/// fixed order).
const KEPT_AT: &str = "advanced.expanded_at.";

/// The parity storage key `parity.expand_skills` (value "1"): in a parity state it sets the real
/// latch `settings.expand_skills` once, as the React state sends `harness-expand-skills`. In the
/// app the composer sets that latch ("Review in Skills" of the memory notice).
const PARITY_EXPAND_SKILLS: &str = "parity.expand_skills";
/// Set when the parity key gave its latch, so it gives it only once in a run.
const PARITY_TAKEN: &str = "advanced.parity_expand_taken";

fn latched<S: ShellHost>(s: &S, key: &str) -> bool {
    local(s, key).is_some_and(|v| v.as_bool().unwrap_or(!v.is_null()))
}

/// `takePendingExpandMemory` and `takePendingExpandSkills`: opens the row of the latch `key`
/// and clears the latch. Nothing happens when the latch is not set (any more).
fn take_expand<S: ShellHost>(s: &mut S, id: &str, key: &str) {
    if !latched(s, key) {
        return;
    }
    s.act(Action::Local(key.into(), Value::Null));
    set(s, &open_key(id), json!(true));
    let now = s.shell().now;
    set(s, &format!("{KEPT_AT}{id}"), json!(now));
    // As the Show press: the open row fetches its paths.
    sync_wants(s);
}

/// The listeners of `harness-expand-memory` and `harness-expand-skills`: one element for each
/// set latch, which takes it when it mounts. So a latch opens its row when the page opens and
/// also while the page shows.
fn expand_takers<S: ShellHost>(s: &S) -> Vec<El> {
    let mut out: Vec<El> = EXPANDS
        .iter()
        .filter(|(_, key)| latched(s, key))
        .map(|&(id, key)| el().key(format!("advanced-expand-{id}")).size(0.0, 0.0).on_mount(move |s: &mut S, tx: &mut Tx| {
            take_expand(s, id, key);
            // A mount gets no input event, so ask for the next poll: it fetches the new paths.
            tx.wake_after(std::time::Duration::ZERO);
        }))
        .collect();
    let parity = s.shell().local(&format!("{}{PARITY_EXPAND_SKILLS}", marionette_ui::shell::STORAGE_PREFIX)).is_some_and(|v| matches!(v, Value::String(t) if t == "1") || *v == json!(1) || *v == json!(true));
    if parity && !flag(s, PARITY_TAKEN) {
        out.push(el().key("advanced-parity-expand").size(0.0, 0.0).on_mount(|s: &mut S, _tx: &mut Tx| {
            set(s, PARITY_TAKEN, json!(true));
            s.act(Action::Local(EXPAND_SKILLS.into(), json!(true)));
        }));
    }
    out
}

/// Sets the extra `GET` paths to the paths of the open panes.
fn sync_wants<S: ShellHost>(s: &mut S) {
    let paths: Vec<&str> = OPEN_ROWS.iter().filter(|(id, ..)| flag(s, &open_key(id))).flat_map(|(.., w)| w.iter().copied()).collect();
    set(s, &wants_key(PAGE), json!(paths));
}

/// The poll of each open pane (s): `MemoryPane` `usePolling(refresh, 15000)`, `SkillsPane`
/// `usePolling(refresh, 5000)`, `SchedulesPane` `usePolling(..., 10_000)`.
const ROW_POLLS: &[(&str, f32)] = &[("memory", 15.0), ("skills", 5.0), ("schedules", 10.0)];

/// The poll of the open pane `id`: it fetches the `GET` paths of the pane again. Schedules skip a
/// tick while a change waits for its reply (React `busy.current`).
fn row_poll<S: ShellHost>(s: &S, id: &'static str) -> Option<El> {
    let secs = ROW_POLLS.iter().find(|(r, _)| *r == id)?.1;
    let wants = OPEN_ROWS.iter().find(|(r, ..)| *r == id)?.3;
    Some(kit::every::<S>(id, secs, s, move |s: &mut S| {
        if id == "schedules" {
            if !schedules::busy(s) {
                schedules::load(s);
            }
            return;
        }
        for p in wants {
            s.act(Action::Refresh((*p).into()));
        }
    }))
}

/// `OpenRow`: a row whose content opens under it.
fn open_row<S: ShellHost>(s: &S, id: &'static str, label: &str, description: &str, body: impl FnOnce() -> El) -> El {
    let open = flag(s, &open_key(id));
    let button = ui::button(&format!("advanced-{id}-toggle"), if open { "Hide" } else { "Show" }, ButtonKind::Quiet, false, move |s: &mut S, _tx: &mut Tx| {
        let now = flag(s, &open_key(id));
        set(s, &open_key(id), json!(!now));
        sync_wants(s);
        // `SchedulesPane` mount: `load()` shows "Loading schedules..." until the reply.
        if id == "schedules" && !now {
            schedules::load(s);
        }
    });
    let mut r = Row::new(&format!("advanced-{id}"), label).description(description).control(button);
    if open {
        // A row takes one child: the timer sits in it with the pane.
        r = r.child(rune::col().key(format!("advanced-{id}-pane")).w_full().child(body()).children(row_poll(s, id)));
    }
    r.build()
}

// ---- Lifecycle hooks ----

const HOOK_LIST: &str = "advanced.hooks";
const HOOK_EVENT: &str = "advanced.event";
const HOOK_COMMAND: &str = "advanced.hook_command";
const HOOK_RESULT: &str = "advanced.hook_result";
/// The base of the pending key of each hook post (`kit::slot`).
const HOOK_POST: &str = "advanced.hook_post";
const HOOK_UPDATE: &str = "/api/hooks/update";
const HOOK_REMOVE: &str = "/api/hooks/remove";
const HOOK_ADD: &str = "/api/hooks/add";

/// Starts a hook post. Each path has its own pending key, so no action drops another result.
fn post_hook<S: ShellHost>(s: &mut S, path: &str, body: Value, extra: Value) {
    clear(s, HOOK_RESULT);
    post(s, &slot(HOOK_POST, path), path, body, extra);
}

/// `hookCommandText`: a list command is its parts with spaces.
pub fn hook_command_text(c: &Value) -> String {
    match c {
        Value::Array(a) => a.iter().map(|p| p.as_str().map(str::to_owned).unwrap_or_else(|| p.to_string())).collect::<Vec<_>>().join(" "),
        Value::String(s) => s.clone(),
        _ => String::new(),
    }
}

/// The hooks: the local list after a change, else the loaded list.
fn hooks<S: ShellHost>(s: &S) -> Vec<Value> {
    local(s, HOOK_LIST).and_then(Value::as_array).cloned().or_else(|| s.shell().get(HOOKS).and_then(|v| v["hooks"].as_array()).cloned()).unwrap_or_default()
}

fn events<S: ShellHost>(s: &S) -> Vec<String> {
    s.shell().get(HOOKS).and_then(|v| v["events"].as_array()).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default()
}

fn event<S: ShellHost>(s: &S) -> String {
    local(s, HOOK_EVENT).and_then(Value::as_str).map(str::to_owned).unwrap_or_else(|| events(s).first().cloned().unwrap_or_default())
}

fn hook_result<S: ShellHost>(s: &mut S, ok: bool, text: &str) {
    set(s, HOOK_RESULT, json!({"ok": ok, "text": text}));
}

fn add_hook<S: ShellHost>(s: &mut S) {
    let text = field_text(s, HOOK_COMMAND).trim().to_owned();
    if text.is_empty() {
        return hook_result(s, false, "Enter a command.");
    }
    let ev = event(s);
    post_hook(s, HOOK_ADD, json!({"event": ev, "command": text}), json!({}));
}

/// Stores a changed list (the first change starts from the loaded list).
fn set_hooks<S: ShellHost>(s: &mut S, f: impl FnOnce(&mut Vec<Value>)) {
    let mut list = hooks(s);
    f(&mut list);
    set(s, HOOK_LIST, json!(list));
}

fn hook_settles<S: ShellHost>(s: &S) -> Vec<El> {
    let mut out = Vec::new();
    out.extend(settle(s, &slot(HOOK_POST, HOOK_UPDATE), HOOK_UPDATE, |s: &mut S, _p, r| match r {
        Ok(updated) => {
            let id = updated["id"].clone();
            set_hooks(s, |l| {
                for h in l.iter_mut() {
                    if h["id"] == id {
                        *h = updated.clone();
                    }
                }
            });
        }
        Err(e) => hook_result(s, false, &or(&backend_error(&e), "The hook did not change.")),
    }));
    out.extend(settle(s, &slot(HOOK_POST, HOOK_REMOVE), HOOK_REMOVE, |s: &mut S, p, r| match r {
        Ok(v) if v["ok"].as_bool() == Some(true) => {
            let id = p["id"].clone();
            set_hooks(s, |l| l.retain(|h| h["id"] != id));
        }
        Ok(_) => hook_result(s, false, "The hook was not removed."),
        Err(e) => hook_result(s, false, &or(&backend_error(&e), "The hook was not removed.")),
    }));
    out.extend(settle(s, &slot(HOOK_POST, HOOK_ADD), HOOK_ADD, |s: &mut S, _p, r| match r {
        Ok(added) => {
            set_hooks(s, |l| l.push(added.clone()));
            set_field(s, HOOK_COMMAND, "");
            hook_result(s, true, "Hook added.");
        }
        Err(e) => hook_result(s, false, &or(&backend_error(&e), "The hook was not added.")),
    }));
    out
}

fn or(text: &str, fallback: &str) -> String {
    if text.trim().is_empty() { fallback.to_owned() } else { text.to_owned() }
}

fn hook_row<S: ShellHost>(h: &Value) -> El {
    let c = colors();
    let id = h["id"].as_str().unwrap_or("").to_owned();
    let ev = h["event"].as_str().unwrap_or("").to_owned();
    let full = hook_command_text(&h["command"]);
    let shown = if full.chars().count() > 80 { format!("{}...", full.chars().take(80).collect::<String>()) } else { full };
    let key = format!("hook-row-{id}");
    // React puts a `font-mono` span in the sans label line. The Menlo box sits 0.5 px above the
    // sans strut, so the line is 0.5 px taller above the text (as on the Accounts platform rows).
    let label = el().pt(0.5).child(text(ev.clone()).key(format!("{key}-event")).font(kit::mono(12.0, 400.0).lh(18.0)).color(c.txt).wrap());
    // React `break-all`: a line can break after any character. Rune breaks only at spaces (or
    // inside a word that alone overflows), so a zero-width space follows each character.
    let broken: String = shown.chars().flat_map(|ch| [ch, '\u{200B}']).collect();
    let desc = text(broken).key(format!("{key}-command")).font(kit::mono(11.0, 400.0).lh(16.5)).color(c.faint).wrap();
    let on = h["enabled"].as_bool().unwrap_or(false);
    let (tid, rid) = (id.clone(), id.clone());
    let switch = ui::switch(&format!("{key}-switch"), on, &format!("Run hook {ev}"), false, move |s: &mut S, next: bool| {
        post_hook(s, HOOK_UPDATE, json!({"id": tid, "enabled": next}), json!({"id": tid}));
    });
    let remove = ui::button(&format!("{key}-remove"), "Remove", ButtonKind::Quiet, false, move |s: &mut S, _tx: &mut Tx| {
        post_hook(s, HOOK_REMOVE, json!({"id": rid}), json!({"id": rid}));
    });
    let controls = row().key(format!("{key}-controls")).items_center().gap(rem(0.5)).child(switch).child(remove);
    Row::with_label(&key, label).description_el(desc).control(controls).build()
}

fn hooks_group<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let list = hooks(s);
    let mut rows: Vec<El> = list.iter().map(hook_row::<S>).collect();
    let evs = events(s);
    let ev = event(s);
    let sel = select::<S>(s, "advanced.hook_event", "Hook event", &ev, &evs, true, 11.0, rem(0.5), rem(0.125), None, c.panel, |s, v| set(s, HOOK_EVENT, json!(v)));
    let input = field(s, Field::new(HOOK_COMMAND, "Hook command", "Shell command, for example echo start"), Some(add_hook::<S>)).grow(1.0);
    let add = ui::button("advanced-hook-add", "Add hook", ButtonKind::Primary, ev.is_empty(), |s: &mut S, _tx: &mut Tx| add_hook(s));
    let line = row().key("advanced-hook-form").w_full().items_center().gap(rem(0.5)).child(sel).child(input).child(add);
    let load_failed = s.shell().get_error(HOOKS).is_some() && local(s, HOOK_RESULT).is_none();
    let result = local(s, HOOK_RESULT).cloned().or_else(|| load_failed.then(|| json!({"ok": false, "text": "Hooks did not load."})));
    let mut body = col().key("advanced-hook-add-body").w_full().child(line);
    if let Some(r) = result {
        let ok = r["ok"].as_bool() == Some(true);
        body = body.child(text(r["text"].as_str().unwrap_or("").to_owned()).key("advanced-hook-result").role(if ok { "status" } else { "alert" }).font(font(10.0, 400.0)).color(if ok { c.muted } else { c.risk }).wrap().mt(rem(0.25)));
    }
    let mut add_row = Row::new("advanced-hook-add-row", "Add a hook");
    if list.is_empty() {
        add_row = add_row.description("No hooks are set.");
    }
    rows.push(add_row.child(body).build());
    ui::group("advanced-hooks", Some("Lifecycle hooks"), Some("Run a shell command when an event occurs, for example when a session starts."), rows)
}

// ---- Wiki ----

const WIKI_CONFIG: &str = "advanced.wiki";
const WIKI_URL: &str = "advanced.wiki_url";
const WIKI_TOKEN: &str = "advanced.wiki_token";
const WIKI_ERROR: &str = "advanced.wiki_error";
const WIKI_POST: &str = "advanced.wiki_post";
/// The URL that the page put in the field from the loaded config (a string), or no value.
const WIKI_SEEDED: &str = "advanced.wiki_seeded";
const WIKI_HOME: &str = "https://portablellm.wiki";

fn wiki_config<S: ShellHost>(s: &S) -> Option<Value> {
    local(s, WIKI_CONFIG).cloned().or_else(|| s.shell().get(WIKI).cloned())
}

/// The URL that the field must take from the config (React fills the field when the config
/// loads): the first config of this open, or a later read that changed while the field still has
/// the first one. A save or a disconnect of this page does not fill the field again.
fn wiki_seed<S: ShellHost>(s: &S) -> Option<String> {
    let base = wiki_config(s)?["api_base"].as_str().unwrap_or("").to_owned();
    match local(s, WIKI_SEEDED).and_then(Value::as_str) {
        None => Some(base),
        Some(old) => (old != base && local(s, WIKI_CONFIG).is_none() && field_text(s, WIKI_URL) == old).then_some(base),
    }
}

fn seed_wiki<S: ShellHost>(s: &mut S) {
    if let Some(base) = wiki_seed(s) {
        set_field(s, WIKI_URL, &base);
        set(s, WIKI_SEEDED, json!(base));
    }
}

fn wiki_settles<S: ShellHost>(s: &S) -> Vec<El> {
    let apply = |clear_base: bool| {
        move |s: &mut S, _p: &Value, r: Result<Value, String>| match r {
            Ok(v) => {
                set(s, WIKI_CONFIG, v);
                set_field(s, WIKI_TOKEN, "");
                if clear_base {
                    set_field(s, WIKI_URL, "");
                }
            }
            Err(e) => set(s, WIKI_ERROR, json!(or(&backend_error(&e), "The wiki setting did not save."))),
        }
    };
    let mut out = Vec::new();
    out.extend(settle(s, WIKI_POST, WIKI, apply(false)));
    out.extend(settle(s, WIKI_POST, "/api/wiki/disconnect", apply(true)));
    out
}

fn wiki_save<S: ShellHost>(s: &mut S) {
    let base = field_text(s, WIKI_URL);
    let token = field_text(s, WIKI_TOKEN);
    clear(s, WIKI_ERROR);
    let mut body = json!({"api_base": base});
    if !token.is_empty() {
        body["owner_token"] = json!(token);
    }
    // React `apply`: `harness-config-changed` after a save that works (the overlay sends it).
    kit::post_config(s, WIKI_POST, WIKI, body);
}

fn wiki_group<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let config = wiki_config(s);
    let busy = kit::pending(s, WIKI_POST);
    let has_token = config.as_ref().and_then(|v| v["has_token"].as_bool()).unwrap_or(false);
    let base = config.as_ref().and_then(|v| v["api_base"].as_str()).unwrap_or("").to_owned();
    let connected = !base.is_empty() || has_token;
    let state = config.as_ref().map(|_| if has_token { "Token set" } else if !base.is_empty() { "No token" } else { "Not connected" });
    let seed = wiki_seed(s).map(|b| el().key(format!("advanced-wiki-seed-{b}")).size(0.0, 0.0).on_mount(|s: &mut S, _tx: &mut Tx| seed_wiki(s)));
    // The description is one paragraph: the sentence, then the link (`hover:text-accent
    // hover:underline underline-offset-2`).
    let lead = "Connect from the State pane, or paste your wiki URL and owner token here. ";
    let all = format!("{lead}What is portable-llm-wiki?");
    let link = rune::Link::new(lead.len()..all.len(), WIKI_HOME).role("link").hover(rune::LinkPaint::new().color(c.accent).underline(c.accent));
    let desc = text(all)
        .key("advanced-wiki-description")
        .font(font(11.0, 400.0))
        .color(c.faint)
        .wrap()
        .link(link)
        .on_link(|s: &mut S, url: &str, _tx: &mut Tx| s.act(Action::OpenUrl(url.to_owned())));
    let url = field(s, Field::new(WIKI_URL, "Wiki URL", "https://api.portablellm.wiki/t/your-tenant"), None).grow(1.0);
    let mut token_field = Field::new(WIKI_TOKEN, "Owner token", if has_token { "Keep the current token" } else { "Owner token" });
    token_field.secret = true;
    let token = field(s, token_field, None).w(rem(10.0));
    let save = ui::button("advanced-wiki-save", if busy { "Saving..." } else { "Save" }, ButtonKind::Primary, busy, |s: &mut S, _tx: &mut Tx| wiki_save(s));
    let line = row().key("advanced-wiki-form").w_full().items_center().gap(rem(0.5)).child(url).child(token).child(save);
    let mut body = col().key("advanced-wiki-body").w_full().child(line);
    if let Some(e) = local(s, WIKI_ERROR).and_then(Value::as_str) {
        body = body.child(text(e.to_owned()).key("advanced-wiki-error").role("alert").font(font(10.0, 400.0)).color(c.risk).wrap().mt(rem(0.25)));
    }
    let mut r = Row::new("advanced-wiki", "Wiki connection").description_el(desc);
    if let Some(st) = state {
        r = r.state(st);
    }
    if connected {
        r = r.control(ui::button("advanced-wiki-disconnect", "Disconnect", ButtonKind::Quiet, busy, |s: &mut S, _tx: &mut Tx| {
            clear(s, WIKI_ERROR);
            kit::post_config(s, WIKI_POST, "/api/wiki/disconnect", json!({}));
        }));
    }
    let g = ui::group("advanced-wiki-group", Some("Wiki"), None, vec![r.child(body).build()]);
    col().key("advanced-wiki-wrap").w_full().child(g).children(seed)
}

// ---- Chat archive ----

const ARCHIVE_NOTICE: &str = "advanced.archive_notice";
const ARCHIVE_POST: &str = "advanced.archive_post";
const INGEST: &str = "/api/archive/ingest";
const PRUNE: &str = "/api/archive/prune";

fn plural(n: i64, word: &str) -> String {
    format!("{n} {word}{}", if n == 1 { "" } else { "s" })
}

/// The notice of a move (React `moveNow`).
pub fn move_notice(ingest: &Value, prune: &Value) -> String {
    let n = |v: &Value, k: &str| v[k].as_i64().unwrap_or(0);
    let mut parts = Vec::new();
    if n(ingest, "ingested") > 0 {
        parts.push(format!("Saved {} to the vault.", plural(n(ingest, "ingested"), "chat")));
    }
    if n(prune, "pruned") > 0 {
        parts.push(format!("Replaced {} with a stub.", plural(n(prune, "pruned"), "transcript")));
    }
    if n(ingest, "errors") > 0 {
        parts.push(format!("{} failed.", n(ingest, "errors")));
    }
    if parts.is_empty() { "All archived chats are already in the vault.".into() } else { parts.join(" ") }
}

fn archive_settles<S: ShellHost>(s: &S) -> Vec<El> {
    let mut out = Vec::new();
    out.extend(settle(s, ARCHIVE_POST, INGEST, |s: &mut S, _p, r| match r {
        Ok(ingest) => post(s, ARCHIVE_POST, PRUNE, json!({}), json!({"ingest": ingest})),
        Err(e) => set(s, ARCHIVE_NOTICE, json!(or(&backend_error(&e), "The move failed."))),
    }));
    out.extend(settle(s, ARCHIVE_POST, PRUNE, |s: &mut S, p, r| match r {
        Ok(prune) => {
            set(s, ARCHIVE_NOTICE, json!(move_notice(&p["ingest"], &prune)));
            s.act(Action::Refresh(ARCHIVE.into()));
        }
        Err(e) => set(s, ARCHIVE_NOTICE, json!(or(&backend_error(&e), "The move failed."))),
    }));
    out
}

fn archive_group<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let busy = kit::pending(s, ARCHIVE_POST);
    let chats = s.shell().get(ARCHIVE).map(|v| v["chats"].as_f64().map(|n| n as i64).unwrap_or(0));
    let mut r = Row::new("advanced-archive", "Archived chats in the vault")
        .description("Archive moves a chat into the vault at once. Marionette tries again at each start. Use Move now if a move failed.")
        .control(ui::button("advanced-archive-move", if busy { "Moving..." } else { "Move now" }, ButtonKind::Primary, busy, |s: &mut S, _tx: &mut Tx| {
            clear(s, ARCHIVE_NOTICE);
            post(s, ARCHIVE_POST, INGEST, json!({}), json!({}));
        }));
    if let Some(n) = chats {
        r = r.state(&plural(n, "chat"));
    }
    if let Some(n) = local(s, ARCHIVE_NOTICE).and_then(Value::as_str).filter(|n| !n.is_empty()) {
        r = r.child(text(n.to_owned()).key("advanced-archive-notice").role("status").font(font(10.0, 400.0)).color(c.muted).wrap());
    }
    ui::group("advanced-archive-group", Some("Chat archive"), None, vec![r.build()])
}

// ---- App ----

const APP_BUSY: &str = "advanced.app_busy";

/// The `selfDev.get` reply, when the bridge answers with a state.
fn self_dev<S: ShellHost>(s: &S) -> Option<(bool, bool)> {
    let v = s.shell().posted(SELF_DEV_GET)?.as_ref().ok()?;
    Some((v.get("enabled")?.as_bool()?, v["viable"].as_bool().unwrap_or(false)))
}

fn app_settles<S: ShellHost>(s: &S) -> Vec<El> {
    let mut out = Vec::new();
    out.extend(settle(s, APP_BUSY, SELF_DEV_SET, |s: &mut S, _p, r| {
        s.act(Action::Post { path: SELF_DEV_GET.into(), body: json!({"args": []}) });
        // The Vite choice is read at process start, so relaunch to apply it.
        if r.is_ok_and(|v| !v.is_null() && v != json!(false) && v.get("ok") != Some(&json!(false))) {
            s.act(Action::Post { path: RESTART.into(), body: json!({"args": []}) });
        }
    }));
    out.extend(settle(s, APP_BUSY, RESTART, |_s: &mut S, _p, _r| {}));
    out
}

/// The Relaunch row (React `restart` bridge).
fn relaunch_row<S: ShellHost>(busy: bool) -> El {
    Row::new("advanced-relaunch", "Relaunch Marionette")
        .description("Quits and opens the app again, so the backend and the UI start together.")
        .control(ui::button("advanced-relaunch-button", if busy { "Relaunching..." } else { "Relaunch" }, ButtonKind::Primary, busy, |s: &mut S, _tx: &mut Tx| {
            post(s, APP_BUSY, RESTART, json!({"args": []}), json!({}));
        }))
        .build()
}

/// The App group. In Electron React always has the `selfDev` and `restart` bridges. This app has
/// no Vite switch (`selfDev.get` answers "not available"), but it can relaunch, so the group then
/// shows only the Relaunch row.
fn app_group<S: ShellHost>(s: &S) -> Option<El> {
    let c = colors();
    let busy = kit::pending(s, APP_BUSY);
    let Some((enabled, viable)) = self_dev(s) else {
        return Some(ui::group("advanced-app", Some("App"), None, vec![relaunch_row::<S>(busy)]));
    };
    let switch = ui::switch("advanced-vite-switch", enabled, "Serve the UI from Vite", busy || !viable, move |s: &mut S, next: bool| {
        post(s, APP_BUSY, SELF_DEV_SET, json!({"args": [next]}), json!({}));
    });
    let mut vite = Row::new("advanced-vite", "Serve the UI from Vite")
        .description("Edits to webapp/src load at once, with no rebuild. The app relaunches to apply the change.")
        .state(if enabled { "On" } else { "Off" })
        .control(switch);
    if !viable {
        vite = vite.child(text("The Vite dev server is not available. It needs webapp/node_modules and webapp/src.").key("advanced-vite-warn").font(font(10.0, 400.0)).color(c.warn).wrap());
    }
    Some(ui::group("advanced-app", Some("App"), None, vec![vite.build(), relaunch_row::<S>(busy)]))
}

// ---- The page ----

/// Local state that lives with the mounted React page.
const PAGE_STATE: &[&str] = &[HOOK_LIST, HOOK_EVENT, HOOK_RESULT, WIKI_CONFIG, WIKI_ERROR, WIKI_SEEDED, ARCHIVE_NOTICE];

/// The Schedules pane outside this page (React `SchedulesPane` in the session tools panel): it
/// starts with no old status or editor, reads the list when it mounts and every 10 s, and settles
/// its own posts.
pub fn routines<S: ShellHost>(s: &S) -> El {
    rune::col()
        .key("routines")
        .w_full()
        .child(rune::el().key("routines-load").size(0.0, 0.0).on_mount(|s: &mut S, _tx: &mut Tx| {
            schedules::reset(s);
            schedules::load(s);
        }))
        .children(schedules::settles(s))
        .child(schedules::view(s))
        .children(row_poll(s, "schedules"))
}

/// The React mount: the page starts with no state of an earlier open.
fn mount<S: ShellHost>(s: &mut S, tx: &mut Tx) {
    for k in PAGE_STATE {
        clear(s, k);
    }
    for k in [WIKI_POST, ARCHIVE_POST, APP_BUSY] {
        kit::clear_posts(s, k);
    }
    for path in [HOOK_UPDATE, HOOK_REMOVE, HOOK_ADD] {
        kit::clear_posts(s, &slot(HOOK_POST, path));
    }
    let now = s.shell().now;
    for (id, ..) in OPEN_ROWS {
        let kept = format!("{KEPT_AT}{id}");
        if local(s, &kept).and_then(Value::as_f64) != Some(now) {
            clear(s, &open_key(id));
        }
        clear(s, &kept);
    }
    for (id, key) in EXPANDS {
        take_expand(s, id, key);
    }
    // A latch can open a row here after the first fetch of the page: ask for the next poll,
    // which fetches the paths of the open rows.
    tx.wake_after(std::time::Duration::ZERO);
    for k in [HOOK_COMMAND, WIKI_TOKEN, WIKI_URL] {
        set_field(s, k, "");
    }
    // The mount handlers of one frame have no fixed order, so the page fills the URL here too
    // when the config is in the cache.
    seed_wiki(s);
    memory::reset(s);
    skills::reset(s);
    schedules::reset(s);
    sync_wants(s);
    s.act(Action::Post { path: SELF_DEV_GET.into(), body: json!({"args": []}) });
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let mut groups = Vec::new();
    let mem_rows = vec![
        open_row(s, OPEN_ROWS[0].0, OPEN_ROWS[0].1, OPEN_ROWS[0].2, || memory::view(s)),
        open_row(s, OPEN_ROWS[1].0, OPEN_ROWS[1].1, OPEN_ROWS[1].2, || skills::view(s)),
    ];
    groups.push(ui::group("advanced-memory-group", Some("Memory and skills"), None, mem_rows));
    groups.push(ui::group("advanced-automation", Some("Automation"), None, vec![open_row(s, OPEN_ROWS[2].0, OPEN_ROWS[2].1, OPEN_ROWS[2].2, || schedules::view(s))]));
    groups.push(hooks_group(s));
    groups.push(wiki_group(s));
    groups.push(archive_group(s));
    groups.extend(app_group(s));
    let page = ui::page("settings-page-advanced", "Advanced", Some("Agent memory, automation, the wiki, the chat archive, and app controls."), groups).on_mount(|s: &mut S, tx: &mut Tx| mount(s, tx));
    let mut settles = hook_settles(s);
    settles.extend(wiki_settles(s));
    settles.extend(archive_settles(s));
    settles.extend(app_settles(s));
    settles.extend(memory::settles(s));
    settles.extend(skills::settles(s));
    settles.extend(schedules::settles(s));
    settles.extend(expand_takers(s));
    col().key("settings-page-advanced-wrap").w_full().child(page).children(settles)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hook_text_and_move_notice() {
        assert_eq!(hook_command_text(&json!(["echo", "hi"])), "echo hi");
        assert_eq!(hook_command_text(&json!("ls -la")), "ls -la");
        let i = json!({"ingested": 2, "errors": 1});
        let p = json!({"pruned": 1});
        assert_eq!(move_notice(&i, &p), "Saved 2 chats to the vault. Replaced 1 transcript with a stub. 1 failed.");
        assert_eq!(move_notice(&json!({}), &json!({})), "All archived chats are already in the vault.");
    }

    /// A host that applies `Local`, holds the fields, and records each post and fetch.
    #[derive(Default)]
    pub(crate) struct H {
        pub shell: marionette_ui::Shell,
        fields: std::collections::HashMap<String, rune::TextEdit>,
        pub posts: Vec<(String, Value)>,
        pub reads: Vec<String>,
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
                Action::Post { path, body } => self.posts.push((path, body)),
                Action::Refresh(path) => self.reads.push(path),
                _ => {}
            }
        }
        fn field(&self, k: &str) -> Option<&rune::TextEdit> {
            self.fields.get(k)
        }
        fn field_mut(&mut self, k: &str) -> &mut rune::TextEdit {
            self.fields.entry(k.to_owned()).or_default()
        }
    }

    fn wiki_reply(h: &mut H, base: &str) {
        h.shell.store_get(WIKI.into(), Ok(json!({"api_base": base, "has_token": true})));
    }

    /// Each open of the page fills the wiki URL from the config, also the second one.
    #[test]
    fn each_open_fills_the_wiki_url() {
        let (one, two) = ("http://127.0.0.1:8000", "http://127.0.0.1:9000");
        let mut h = H::default();
        let mut tx = Tx::default();
        mount(&mut h, &mut tx);
        assert_eq!(wiki_seed(&h), None, "no config yet");
        wiki_reply(&mut h, one);
        seed_wiki(&mut h);
        assert_eq!(field_text(&h, WIKI_URL), one);
        set_field(&mut h, WIKI_URL, "typed");
        mount(&mut h, &mut tx);
        assert_eq!(field_text(&h, WIKI_URL), one);
        // A fresh config replaces the cached one, but not the text of the user.
        wiki_reply(&mut h, two);
        seed_wiki(&mut h);
        assert_eq!(field_text(&h, WIKI_URL), two);
        set_field(&mut h, WIKI_URL, "");
        wiki_reply(&mut h, one);
        seed_wiki(&mut h);
        assert_eq!(field_text(&h, WIKI_URL), "");
        // A disconnect leaves the field empty.
        set(&mut h, WIKI_CONFIG, json!({"api_base": "", "has_token": false}));
        assert_eq!(wiki_seed(&h), None);
    }

    /// A switch, a remove and an add in flight at one time each keep their pending record.
    #[test]
    fn hook_posts_do_not_drop_each_other() {
        let mut h = H::default();
        post_hook(&mut h, HOOK_UPDATE, json!({"id": "a", "enabled": true}), json!({"id": "a"}));
        post_hook(&mut h, HOOK_REMOVE, json!({"id": "b"}), json!({"id": "b"}));
        post_hook(&mut h, HOOK_UPDATE, json!({"id": "c", "enabled": true}), json!({"id": "c"}));
        let id = |h: &H, path| local(h, &slot(HOOK_POST, path)).map(|p| p["id"].clone());
        assert_eq!((id(&h, HOOK_UPDATE), id(&h, HOOK_REMOVE)), (Some(json!("a")), Some(json!("b"))));
        kit::finish(&mut h, &slot(HOOK_POST, HOOK_UPDATE), HOOK_UPDATE, |_| {});
        assert_eq!(id(&h, HOOK_UPDATE), Some(json!("c")));
        assert_eq!(h.posts.last().map(|(_, b)| b["id"].clone()), Some(json!("c")));
        mount(&mut h, &mut Tx::default());
        assert_eq!((id(&h, HOOK_UPDATE), id(&h, HOOK_REMOVE)), (None, None));
    }

    /// The composer pane opens with no old editor, reads the list at once and again every 10 s.
    #[test]
    fn routines_starts_clean_and_polls() {
        let mut h = H::default();
        h.shell.local.insert(schedule_editor::EDITOR.into(), json!({"kind": "create"}));
        let mut rt = rune::Runtime::new(h, |s: &H, _cx: &mut rune::Cx<H>| routines(s), (600.0, 400.0), rune::Env::new(true, 1.0));
        // `frame` takes the time since the last frame: 20 frames are 1 s.
        let run = |rt: &mut rune::Runtime<H>, secs: u32| {
            for _ in 0..secs * 20 {
                rt.frame(0.05);
            }
        };
        run(&mut rt, 1);
        assert!(!schedule_editor::is_open(&rt.state));
        assert_eq!(rt.state.reads, ["/api/schedules"]);
        run(&mut rt, 8);
        assert_eq!(rt.state.reads.len(), 1, "no read before 10 s");
        run(&mut rt, 16);
        assert_eq!(rt.state.reads, ["/api/schedules"; 3], "one read at the mount, then at 10 s and 20 s");
    }

    /// The deep link opens the row of its latch once, and clears the latch (`takePending...`).
    #[test]
    fn expand_latch_opens_its_row_once() {
        let mut h = H::default();
        h.shell.local.insert(EXPAND_MEMORY.into(), json!(true));
        take_expand(&mut h, "memory", EXPAND_MEMORY);
        assert!(flag(&h, &open_key("memory")));
        assert!(!flag(&h, &open_key("skills")));
        assert_eq!(h.shell.local.get(EXPAND_MEMORY), Some(&Value::Null));
        // Taken: a second take changes nothing.
        clear(&mut h, &open_key("memory"));
        take_expand(&mut h, "memory", EXPAND_MEMORY);
        assert!(!flag(&h, &open_key("memory")));

        let mut h = H::default();
        h.shell.local.insert(EXPAND_SKILLS.into(), json!(true));
        take_expand(&mut h, "skills", EXPAND_SKILLS);
        assert!(flag(&h, &open_key("skills")));
        assert!(!flag(&h, &open_key("memory")));
        // The open row fetches its data, as after a Show press.
        let wants = h.shell.local.get(&wants_key(PAGE)).cloned().unwrap();
        assert!(wants.as_array().unwrap().iter().any(|p| p == "/api/skills"));

        // No latch: nothing opens, and no taker element is drawn.
        let mut h = H::default();
        take_expand(&mut h, "memory", EXPAND_MEMORY);
        assert!(!flag(&h, &open_key("memory")));
        assert!(expand_takers(&h).is_empty());
        h.shell.local.insert(EXPAND_SKILLS.into(), json!(true));
        assert_eq!(expand_takers(&h).len(), 1);
    }

    /// A wiki save and a disconnect go to the config list of the overlay (`need` ok), so
    /// `config-changed` goes out also when the page closed. The settle of the page keeps its
    /// pending record.
    #[test]
    fn wiki_posts_go_to_the_config_list() {
        let mut h = H::default();
        *h.field_mut(WIKI_URL) = rune::TextEdit::new("http://127.0.0.1:8000");
        wiki_save(&mut h);
        kit::post_config(&mut h, WIKI_POST, "/api/wiki/disconnect", json!({}));
        let list = h.shell.local(kit::CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
        let paths: Vec<&str> = list.iter().filter_map(|e| e["path"].as_str()).collect();
        assert_eq!(paths, [WIKI, "/api/wiki/disconnect"]);
        assert!(list.iter().all(|e| e["need"]["ok"] == true && e["sent"] == true));
        assert_eq!(local(&h, WIKI_POST).and_then(|p| p["path"].as_str()), Some("/api/wiki/disconnect"));
    }
}
