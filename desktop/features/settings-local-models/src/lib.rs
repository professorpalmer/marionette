//! The Local Models page of Settings (React `components/LocalModelsSettingsPage.tsx`, with
//! `ExternalSamplingEditor.tsx`, `lib/localModelParsing.ts` and `lib/localSampling.ts`).
//!
//! The app draws [`view`] in the content box of the Settings overlay while page [`PAGE`] shows.
//! While it shows, the app fetches each [`WANTS`] path when the page opens, after each
//! `Action::Post` that works, and every [`POLL_MS`].
//!
//! React reads `GET /api/local-models` once, then takes live snapshots from the event stream, or
//! from `GET /api/local-models/events?since=N` every 4 s when the stream ends. This page does the
//! same, with `since` at the highest cursor that it saw. It shows the snapshot with the highest
//! `event_cursor` (a command reply, then an event reply, then the first read, on a tie), as
//! React `shouldAcceptSnapshot`.

mod sampling;
mod select;

use marionette_ui::settings::{self, ButtonKind, Row, font};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Color, El, Icon, TextEdit, Tx, col, el, icon, row, text};
use select::{Look, select};
use serde_json::{Value, json};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "local-models";

/// `api.getLocalModels()`.
const SNAPSHOT: &str = "/api/local-models";
/// `api.getLocalModelEvents(since)`: the poll of React's fallback, without the cursor.
const EVENTS: &str = "/api/local-models/events?since=";
/// `api.localModelCommand(command)`.
const COMMAND: &str = "/api/local-models";

/// `api.watchLocalModelEvents`: the live stream. The app keeps its newest frame.
const WATCH: &str = "/api/local-models/events?watch=1&since=0";
const STREAM: &str = "settings:local-models";

/// The `GET` paths that this page reads at each poll. The events path has a cursor, so it is in
/// `shell.local[wants_key(PAGE)]`, and the page reads [`SNAPSHOT`] once when it mounts.
pub const WANTS: &[&str] = &[];

/// The poll while the page shows: React's fallback poll of the events (4 s).
pub const POLL_MS: u64 = 4000;

// `shell.local` keys and fields.
const ERROR: &str = "local_models.error";
const RAN: &str = "local_models.ran";
const CATALOG_ID: &str = "local_models.catalog_id";
const DISCOVERED: &str = "local_models.discovered";
const ACCEPT_LAN: &str = "local_models.accept_lan";
const ACCEPT_REMOTE: &str = "local_models.accept_remote";
const OPEN_EDITORS: &str = "local_models.open_editors";
const CONFIRM: &str = "local_models.confirm";
const LAST_TYPE: &str = "local_models.last_type";
/// The number of commands that `run` posted.
const SEQ: &str = "local_models.seq";
/// The last command whose reply `settle` applied.
const SETTLED: &str = "local_models.settled";
/// The number of mounts, and [`SEQ`] at the last one. The replies up to that command belong to an
/// earlier mount.
const MOUNTS: &str = "local_models.mounts";
const MOUNT_SEQ: &str = "local_models.mount_seq";
/// The last probe result (React `probe`). A later command does not clear it.
const PROBE: &str = "local_models.probe";
const F_URL: &str = "local_models.url";
const F_KEY: &str = "local_models.api_key";
const F_NAME: &str = "local_models.display_name";
const F_MODEL: &str = "local_models.model";
const F_CONTEXT: &str = "local_models.context";
const F_IDLE: &str = "local_models.idle";

const DEFAULT_URL: &str = "http://127.0.0.1:11434/v1";

/// Lucide `AlertCircle`.
static ALERT_CIRCLE: Icon = Icon {
    name: "lucide-circle-alert",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><line x1="12" x2="12" y1="8" y2="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><line x1="12" x2="12.01" y1="16" y2="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The check mark of a checked Chromium checkbox.
static CHECK: Icon = Icon {
    name: "local-models-check",
    view: 12.0,
    body: r#"<path d="M3 6.2 5.1 8.3 9.2 3.8" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

// ---- Parsing ----

fn st<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or("")
}

fn num(v: &Value, k: &str) -> Option<f64> {
    v.get(k).and_then(Value::as_f64).filter(|n| n.is_finite())
}

/// A light form of `isLocalModelsSnapshot`: the parts that this page reads have their types.
fn is_snapshot(v: &Value) -> bool {
    let managed = v.get("managed");
    managed.is_some_and(|m| m.get("runtime").is_some_and(Value::is_object) && m.get("model").is_some_and(Value::is_object) && m.get("residency").is_some_and(Value::is_string))
        && v.get("hardware").is_some_and(Value::is_object)
        && v.get("catalog").is_some_and(Value::is_object)
        && v.get("externals").is_some_and(Value::is_array)
}

/// `isProbeResult`.
fn is_probe(v: &Value) -> bool {
    v.get("vendor").is_some_and(Value::is_string) && v.get("models").is_some_and(Value::is_array)
}

fn cursor(v: &Value) -> i64 {
    v.get("event_cursor").and_then(Value::as_i64).unwrap_or(0)
}

/// The events path at cursor `since`.
fn events_path(since: i64) -> String {
    format!("{EVENTS}{since}")
}

/// The snapshot with the highest cursor of the live stream and of the event replies.
fn live_snapshot<S: ShellHost>(s: &S) -> Option<&Value> {
    let sh = s.shell();
    let frames = sh.streams.get(STREAM).into_iter().flat_map(|st| &st.frames);
    let polled = sh.get.iter().filter(|(k, _)| k.starts_with(EVENTS)).map(|(_, v)| v);
    let replies = frames.chain(polled).filter_map(|v| v.get("snapshot")).filter(|v| is_snapshot(v));
    replies.fold(None, |best: Option<&Value>, v| match best {
        Some(b) if cursor(b) >= cursor(v) => Some(b),
        _ => Some(v),
    })
}

/// The `since` of the events poll now.
fn polled_since<S: ShellHost>(s: &S) -> Option<i64> {
    let own = s.shell().local(&marionette_ui::shell::wants_key(PAGE))?.as_array()?.first()?.as_str()?;
    own.strip_prefix(EVENTS)?.parse().ok()
}

/// The key of a draft whose first value comes from the server, or whose name holds a server or a
/// model id. Each mount has its own keys, so a new mount starts from the server values.
pub(crate) fn draft_key<S: ShellHost>(s: &S, base: &str) -> String {
    match local_seq(s, MOUNTS) {
        0 | 1 => base.to_owned(),
        n => format!("{base}#{n}"),
    }
}

/// On mount: the empty state of React's `useState`, its first read and the live stream. No poll
/// runs while the stream does.
fn mount<S: ShellHost>(s: &mut S) {
    for key in [ERROR, RAN, CATALOG_ID, DISCOVERED, ACCEPT_LAN, ACCEPT_REMOTE, OPEN_EDITORS, CONFIRM, LAST_TYPE, PROBE] {
        s.act(Action::Local(key.into(), Value::Null));
    }
    for (key, first) in [(F_URL, DEFAULT_URL), (F_KEY, ""), (F_NAME, ""), (F_MODEL, ""), (F_CONTEXT, "")] {
        *s.field_mut(key) = TextEdit::new(first);
    }
    let (seq, mounts) = (local_seq(s, SEQ), local_seq(s, MOUNTS));
    s.act(Action::Local(MOUNTS.into(), json!(mounts + 1)));
    s.act(Action::Local(MOUNT_SEQ.into(), json!(seq)));
    s.act(Action::Local(SETTLED.into(), json!(seq)));
    s.act(Action::Refresh(SNAPSHOT.into()));
    s.act(Action::Local(marionette_ui::shell::wants_key(PAGE), json!([])));
    s.act(Action::Stream { tab: STREAM.into(), key: STREAM.into(), path: WATCH.into() });
}

/// A zero-size element that starts the poll when the stream ended (`startPollFallback`).
fn fall_back<S: ShellHost>(s: &S) -> Option<El> {
    let ended = s.shell().streams.get(STREAM).is_some_and(|st| st.ended.is_some());
    if !ended || polled_since(s).is_some() {
        return None;
    }
    let since = live_snapshot(s).map_or(0, cursor);
    Some(el().key("local-models-poll").size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
        s.act(Action::Local(marionette_ui::shell::wants_key(PAGE), json!([events_path(since)])));
    }))
}

/// A zero-size element that moves the poll cursor to the newest live snapshot (React
/// `since = Math.max(since, snapshotCursor(res.snapshot))`).
fn advance<S: ShellHost>(s: &S) -> Option<El> {
    let since = polled_since(s)?;
    let next = live_snapshot(s).map(cursor).filter(|c| *c > since)?;
    Some(el().key(format!("local-models-since-{next}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
        s.act(Action::Local(marionette_ui::shell::wants_key(PAGE), json!([events_path(next)])));
    }))
}

/// The snapshot that shows (see the module text).
fn snapshot<S: ShellHost>(s: &S) -> Option<&Value> {
    let sh = s.shell();
    let command = match sh.posted(COMMAND) {
        Some(Ok(v)) if is_snapshot(v) => Some(v),
        _ => None,
    };
    let live = live_snapshot(s);
    let first = sh.get(SNAPSHOT).filter(|v| is_snapshot(v));
    // Highest cursor wins. On a tie the earlier candidate wins.
    [command, live, first].into_iter().flatten().fold(None, |best: Option<&Value>, v| match best {
        Some(b) if cursor(b) >= cursor(v) => Some(b),
        _ => Some(v),
    })
}

/// `formatBytes`.
fn format_bytes(value: Option<f64>) -> String {
    let Some(mut size) = value.filter(|v| *v > 0.0) else { return "0 B".into() };
    let units = ["B", "KB", "MB", "GB"];
    let mut unit = 0;
    while size >= 1024.0 && unit < units.len() - 1 {
        size /= 1024.0;
        unit += 1;
    }
    if unit == 0 { format!("{size:.0} {}", units[unit]) } else { format!("{size:.1} {}", units[unit]) }
}

/// `statusLabel`.
fn status_label(status: &str) -> &str {
    match status {
        "ready" => "Installed",
        "downloading" => "Downloading",
        "extracting" => "Extracting",
        "error" => "Error",
        "paused" => "Paused",
        "absent" => "Not installed",
        "" => "Unknown",
        other => other,
    }
}

/// `residencyLabel`.
fn residency_label(managed: &Value) -> &'static str {
    match st(managed, "residency") {
        "running" => "Running",
        "starting" => "Starting",
        "stopping" => "Stopping",
        "stopped" if st(managed, "stop_reason") == "inactivity" => "Stopped after inactivity",
        "stopped" => "Stopped",
        _ => "Status unknown",
    }
}

/// `parseIdleMinutes`.
fn parse_idle(text: &str) -> Option<u64> {
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    text.parse::<u64>().ok().filter(|m| *m <= 1440)
}

/// JS `Number.prototype.toLocaleString()` for an integer (en-US): "40,960".
fn grouped(n: f64) -> String {
    let digits = format!("{}", n.round() as i64);
    let (sign, digits) = digits.strip_prefix('-').map_or(("", digits.as_str()), |d| ("-", d));
    let mut out = String::new();
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    format!("{sign}{out}")
}

/// JS `String(n)` for a number.
fn js_number(n: f64) -> String {
    format!("{n}")
}

/// One catalog model (`catalogModels`).
#[derive(Clone, Debug, PartialEq)]
struct CatalogModel {
    id: String,
    name: String,
    facts: String,
}

fn catalog_models(snap: Option<&Value>) -> Vec<CatalogModel> {
    let Some(cat) = snap.and_then(|v| v.get("catalog")) else { return Vec::new() };
    let listed: Vec<&Value> = cat.get("models").and_then(Value::as_array).map(|a| a.iter().collect()).unwrap_or_default();
    let one = cat.get("model").filter(|m| !st(m, "id").is_empty());
    let rows: Vec<&Value> = if !listed.is_empty() { listed } else { one.into_iter().collect() };
    rows.into_iter()
        .map(|m| {
            let name = if st(m, "name").is_empty() { st(m, "id") } else { st(m, "name") };
            let mut parts = vec![name.to_owned(), format!("Size {}", format_bytes(num(m, "size")))];
            if let Some(r) = num(m, "min_ram_gb").filter(|r| *r != 0.0) {
                parts.push(format!("RAM {} GB", js_number(r)));
            }
            if let Some(d) = num(m, "min_disk_bytes").filter(|d| *d != 0.0) {
                parts.push(format!("Disk {}", format_bytes(Some(d))));
            }
            if let Some(c) = num(m, "context_length").filter(|c| *c != 0.0) {
                parts.push(format!("Context {}", js_number(c)));
            }
            parts.push(format!("Source {}", Some(st(m, "source")).filter(|x| !x.is_empty()).unwrap_or("catalog")));
            parts.push(format!("Trust {}", Some(st(m, "trust")).filter(|x| !x.is_empty()).unwrap_or("catalog")));
            CatalogModel { id: st(m, "id").to_owned(), name: name.to_owned(), facts: parts.join(" · ") }
        })
        .collect()
}

/// The `err.message` that React shows for a failed request: the backend `error` field after
/// `HTTP <status>: `. A transport error has no such part: its whole text.
fn error_message(e: &str) -> String {
    let msg = match e.find("HTTP ") {
        Some(i) => e[i..].split_once(": ").map_or(e, |(_, m)| m),
        None => e,
    };
    msg.trim().to_owned()
}

fn local_str<'a, S: ShellHost>(s: &'a S, key: &str) -> Option<&'a str> {
    s.shell().local(key).and_then(Value::as_str)
}

fn local_bool<S: ShellHost>(s: &S, key: &str) -> bool {
    s.shell().local(key).and_then(Value::as_bool).unwrap_or(false)
}

/// The text of field `key`, or `default` before its first edit.
fn field_text<S: ShellHost>(s: &S, key: &str, default: &str) -> String {
    s.field(key).map_or_else(|| default.to_owned(), |e| e.text.clone())
}

// ---- Commands ----

/// `run(command, label)`: clears the error and posts the command.
pub(crate) fn run<S: ShellHost>(s: &mut S, command: Value) {
    s.act(Action::Local(ERROR.into(), Value::Null));
    s.act(Action::Local(RAN.into(), json!(true)));
    s.act(Action::Local(LAST_TYPE.into(), command.get("type").cloned().unwrap_or(Value::Null)));
    let seq = local_seq(s, SEQ) + 1;
    s.act(Action::Local(SEQ.into(), json!(seq)));
    s.act(Action::ForgetPost(COMMAND.into()));
    let need = config_need(command.get("type").and_then(Value::as_str).unwrap_or(""));
    config_post(s, COMMAND, command, need);
}

/// React `submit`: `harness-config-changed` after an `activate`, `start` or `set_sampling`
/// command whose reply is a snapshot (the fields of [`is_snapshot`]). Other commands send none.
fn config_need(kind: &str) -> Value {
    if matches!(kind, "activate" | "start" | "set_sampling") {
        json!({ "ok": true, "keys": ["managed", "hardware", "catalog", "externals"] })
    } else {
        Value::Null
    }
}

/// The `shell.local` list of the config posts (`mn_settings::config::POSTS`).
const CONFIG_POSTS: &str = "settings.config_posts";

/// A copy of `mn_settings::config::push` (a page crate cannot depend on `mn-settings`). The
/// Settings overlay follows the post also after the page closes, and sends `config-changed`
/// when the reply meets `need`. A command waits while an earlier command is in flight.
fn config_post<S: ShellHost>(s: &mut S, path: &str, body: Value, need: Value) {
    let mut list = s.shell().local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
    let waits = list.iter().any(|e| e["path"] == path);
    if !waits {
        s.act(Action::Post { path: path.into(), body: body.clone() });
    }
    list.push(json!({ "path": path, "body": if waits { body } else { Value::Null }, "sent": !waits, "need": need, "after": [] }));
    s.act(Action::Local(CONFIG_POSTS.into(), Value::Array(list)));
}

fn local_seq<S: ShellHost>(s: &S, key: &str) -> u64 {
    s.shell().local(key).and_then(Value::as_u64).unwrap_or(0)
}

/// The rest of React `run` after the reply: a probe result becomes `probe`, selects its first
/// model and fills a blank context field. A save that works clears the API key. A failed
/// command changes none of these.
fn apply_reply<S: ShellHost>(s: &mut S, reply: &Value) {
    if is_probe(reply) {
        s.act(Action::Local(PROBE.into(), reply.clone()));
        let first = reply.get("models").and_then(Value::as_array).and_then(|a| a.first()).and_then(Value::as_str).unwrap_or("");
        s.act(Action::Local(DISCOVERED.into(), json!(first)));
        if let Some(ctx) = num(reply, "context_length").filter(|v| *v > 0.0)
            && field_text(s, F_CONTEXT, "").trim().is_empty()
        {
            *s.field_mut(F_CONTEXT) = TextEdit::new(&js_number(ctx));
        }
    } else if is_snapshot(reply) && local_str(s, LAST_TYPE) == Some("save_external") {
        s.field_mut(F_KEY).clear();
    }
}

/// A zero-size element that mounts once for each command reply and applies it.
fn settle<S: ShellHost>(s: &S) -> Option<El> {
    let seq = local_seq(s, SEQ);
    if seq == local_seq(s, SETTLED) || s.shell().is_posting(COMMAND) {
        return None;
    }
    let reply = s.shell().posted(COMMAND)?.clone();
    Some(el().key(format!("local-models-settle-{seq}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
        if let Ok(v) = &reply {
            apply_reply(s, v);
        }
        s.act(Action::Local(SETTLED.into(), json!(seq)));
    }))
}

/// The error of the last command of this mount.
fn posted_error<S: ShellHost>(s: &S) -> Option<String> {
    if local_seq(s, SEQ) <= local_seq(s, MOUNT_SEQ) {
        return None;
    }
    match s.shell().posted(COMMAND)? {
        Err(e) => Some(error_message(e)),
        Ok(v) if !is_probe(v) && !is_snapshot(v) => Some("Invalid local model response".to_owned()),
        Ok(_) => None,
    }
}

pub(crate) fn set_error<S: ShellHost>(s: &mut S, msg: &str) {
    s.act(Action::Local(ERROR.into(), json!(msg)));
}

// ---- Parts ----

/// `settings::button`, with a fix for the hover of a primary button. React `hover:bg-accent/25`
/// replaces the `bg-accent/15` fill. Rune paints the hover fill over the base fill, so the shared
/// `accent/25` gives about `accent/36` (measured at 2x: 96 against React 73 in red). An
/// `accent/0.1176` layer over `accent/15` gives `accent/25`: 1 - 0.75 / 0.85.
fn button<S: ShellHost>(key: &str, label: &str, kind: ButtonKind, disabled: bool, on_press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    if kind != ButtonKind::Primary {
        return settings::button(key, label, kind, disabled, on_press);
    }
    let c = colors();
    let name = label.to_owned();
    let mut words = text(label.to_owned()).key(format!("{key}-text")).font(font(10.0, 500.0)).color(c.accent).single_line();
    if !disabled {
        words = words.group_color(c.accent);
    }
    let b = row()
        .key(key.to_owned())
        .role("button")
        .label(name)
        .focusable(!disabled)
        .disabled(disabled)
        .items_center()
        .fill(c.accent.alpha(0.15))
        .child(words)
        .px(rem(0.625))
        .py(rem(0.125))
        .radius(settings::radius())
        .border(1.0, c.accent.alpha(0.3))
        .border_layout();
    if disabled {
        return b.opacity(0.3);
    }
    b.cursor(rune::Cursor::Pointer).hover(c.accent.alpha(1.0 - 0.75 / 0.85)).hover_group_pointer().hover_motion(settings::fade(), settings::fade()).on_press(on_press)
}

/// A Settings button that posts a command.
fn cmd_button<S: ShellHost>(key: &str, label: &str, kind: ButtonKind, disabled: bool, command: Value) -> El {
    button(key, label, kind, disabled, move |s: &mut S, _tx: &mut Tx| run(s, command.clone()))
}

fn quiet<S: ShellHost>(key: &str, label: &str, disabled: bool, f: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    settings::button(key, label, ButtonKind::Quiet, disabled, f)
}

/// A line of `text-ui-<size>` in `color` that wraps.
pub(crate) fn line(key: &str, words: &str, size: f32, color: Color) -> El {
    text(words.to_owned()).key(key.to_owned()).font(font(size, 400.0)).color(color).wrap()
}

/// The placeholder color of these inputs. No React input on this page sets a placeholder
/// class, so the Tailwind preflight color applies: gray-400 `#9ca3af` (measured (156,163,175)).
fn placeholder() -> Color {
    marionette_ui::tokens::hex("#9ca3af")
}

/// A text input with the shared look: `px-2 py-<py> rounded<-md> bg-<fill> border
/// border-<edge> text-ui-11 text-txt`, a 2 px accent ring on keyboard focus.
pub(crate) struct Input {
    key: String,
    label: String,
    default: String,
    placeholder: Option<String>,
    secure: bool,
    fill: Color,
    border: Color,
    radius: f32,
    py: f32,
    /// `<input type="number">`: the typed characters that Chromium keeps, and Up / Down steps.
    number: Option<Number>,
}

/// The `min`, `max` and `step` of an `<input type="number">`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct Number {
    pub min: Option<f64>,
    pub max: Option<f64>,
    /// The `step` attribute as React writes it (`"1"`, `"0.05"`): its decimals fix the rounding.
    pub step: &'static str,
}

impl Number {
    /// `min={min}` with the default step 1 and no max.
    pub fn min(min: f64) -> Self {
        Self { min: Some(min), max: None, step: "1" }
    }

    /// Chromium keeps only these typed characters in a number input.
    fn keeps(text: &str) -> bool {
        text.chars().all(|c| c.is_ascii_digit() || matches!(c, '.' | '-' | '+' | 'e' | 'E'))
    }

    /// `stepUp()` / `stepDown()` of the HTML spec, as ArrowUp / ArrowDown run it: a value that is
    /// not a number counts as 0. A value off the step grid goes to the next grid value in that
    /// direction (the base is `min`, else 0), else it moves one step. Then it is clamped to
    /// `min` and `max`. Decimals follow the step, so 0.1 + 0.05 is "0.15".
    pub fn stepped(self, value: &str, up: bool) -> String {
        let step: f64 = self.step.parse().ok().filter(|v: &f64| *v > 0.0).unwrap_or(1.0);
        let base = self.min.unwrap_or(0.0);
        let v: f64 = value.trim().parse().ok().filter(|v: &f64| v.is_finite()).unwrap_or(0.0);
        let places = self.step.split_once('.').map_or(0, |(_, d)| d.len()) as i32;
        let round = |x: f64| {
            let f = 10f64.powi(places);
            (x * f).round() / f
        };
        let units = (v - base) / step;
        let on_grid = (units - units.round()).abs() < 1e-9;
        let n = if on_grid {
            units.round() + if up { 1.0 } else { -1.0 }
        } else if up {
            units.ceil()
        } else {
            units.floor()
        };
        let mut out = round(base + n * step);
        if let Some(max) = self.max
            && out > max
        {
            // The largest grid value at or under max.
            out = round(base + ((max - base) / step + 1e-9).floor() * step);
        }
        if let Some(min) = self.min
            && out < min
        {
            out = min;
        }
        // `+ 0.0` writes -0 as "0", as JS `String(-0)` does.
        js_number(out + 0.0)
    }
}

impl Input {
    fn field(key: &str, label: &str) -> Self {
        let c = colors();
        Self {
            key: key.to_owned(),
            label: label.to_owned(),
            default: String::new(),
            placeholder: None,
            secure: false,
            fill: c.panel,
            border: c.edge,
            radius: settings::radius(),
            py: rem(0.25),
            number: None,
        }
    }

    fn build<S: ShellHost>(self, s: &S) -> El {
        let c = colors();
        let edit = s.field(&self.key).cloned().unwrap_or_else(|| TextEdit::new(&self.default));
        let (k, default) = (self.key.clone(), self.default.clone());
        let mut input = rune::text_input(&edit, font(11.0, 400.0))
            .key(self.key.clone())
            .label(self.label.clone())
            .single_line()
            .color(c.txt)
            .caret(c.txt, tokens::hex("#3e5c8b"))
            .on_edit(move |s: &mut S| {
                let fresh = s.field(&k).is_none();
                let e = s.field_mut(&k);
                if fresh && !default.is_empty() {
                    *e = TextEdit::new(&default);
                }
                e
            })
            .w_full()
            .px(rem(0.5))
            .py(self.py)
            .radius(self.radius)
            .fill(self.fill)
            .border(1.0, self.border)
            .border_layout()
            // Chrome matches `:focus-visible` on a text input after a click too.
            .focus_ring(2.0, 0.0, c.accent)
            .focus_ring_always();
        if let Some(p) = &self.placeholder {
            input = input.placeholder(p.clone(), placeholder());
        }
        if let Some(num) = self.number {
            let (k, default) = (self.key.clone(), self.default.clone());
            input = input.on_key_preview(move |s: &mut S, ev: &rune::KeyEvent, tx: &mut Tx| {
                if ev.mods.cmd || ev.mods.ctrl || ev.mods.alt {
                    return false;
                }
                let up = match &ev.key {
                    rune::Key::Up => true,
                    rune::Key::Down => false,
                    // A character that Chromium refuses does not reach the field.
                    rune::Key::Text(t) => return !Number::keeps(t),
                    _ => return false,
                };
                let current = s.field(&k).map_or_else(|| default.clone(), |e| e.text.clone());
                let next = num.stepped(&current, up);
                let e = s.field_mut(&k);
                let focused = e.focused;
                *e = TextEdit::new(next.clone());
                e.set_caret(next.len());
                e.focused = focused;
                tx.instant();
                true
            });
        }
        if self.secure { input.secure() } else { input }
    }
}

/// A Chromium checkbox with its label: `flex items-center gap-2 text-ui-11 text-txt`.
fn checkbox<S: ShellHost>(key: &'static str, label: &str, on: bool) -> El {
    let c = colors();
    let size = 13.0;
    let mut box_el = el()
        .key(format!("{key}-box"))
        .w(size)
        .h(size)
        .radius(2.5)
        .shrink_by(0.0);
    box_el = if on {
        box_el.fill(c.accent).child(icon(&CHECK, size).color(tokens::hex("#000000")))
    } else {
        box_el.fill(tokens::hex("#3b3b3b")).border(1.0, tokens::hex("#858585")).border_layout()
    };
    row()
        .key(key.to_owned())
        .role("checkbox")
        .label(label.to_owned())
        .checked(on)
        .focusable(true)
        .items_center()
        .gap(rem(0.5))
        .cursor(rune::Cursor::Default)
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            let now = local_bool(s, key);
            s.act(Action::Local(key.into(), json!(!now)));
        })
        .child(box_el)
        .child(line(&format!("{key}-label"), label, 11.0, c.txt))
}

/// `LABEL` around a `FIELD`: `block text-ui-10 text-muted`, the input `mt-0.5`.
fn labeled(key: &str, label: &str, input: El) -> El {
    col().key(key.to_owned()).w(0.0).grow(1.0).min_w(0.0).child(line(&format!("{key}-label"), label, 10.0, colors().muted)).child(el().w_full().mt(rem(0.125)).child(input))
}

// ---- The page ----

const TITLE: &str = "Local Models";
const PURPOSE: &str = "Run a model on this machine, or connect a model server that you already run.";

/// React `!snapshot && !loadError`: "Loading hardware and install state..." in place of the page.
fn loading<S: ShellHost>(s: &S) -> bool {
    snapshot(s).is_none() && s.shell().get_error(SNAPSHOT).is_none()
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let sh = s.shell();
    let c = colors();
    let snap = snapshot(s);
    let load_error = sh.get_error(SNAPSHOT);
    if loading(s) {
        return wrap(s, settings::page("settings-page-local-models", TITLE, Some(PURPOSE), vec![line("local-models-loading", "Loading hardware and install state...", 12.0, c.faint)]));
    }
    let null = Value::Null;
    let hardware = snap.and_then(|v| v.get("hardware")).unwrap_or(&null);
    let managed = snap.and_then(|v| v.get("managed"));
    let m = managed.unwrap_or(&null);
    let runtime_status = Some(s_path(m, &["runtime", "status"])).filter(|x| !x.is_empty()).unwrap_or("absent");
    let model_status = Some(s_path(m, &["model", "status"])).filter(|x| !x.is_empty()).unwrap_or("absent");

    // The alert: the page error, then a background install error.
    let local_error = local_str(s, ERROR).filter(|e| !e.is_empty()).map(str::to_owned);
    let ran = local_bool(s, RAN);
    let first_error = (!ran && snap.is_none()).then(|| load_error.map(error_message)).flatten();
    let background = [s_path(m, &["runtime", "error"]), s_path(m, &["model", "error"])].into_iter().find(|t| !t.trim().is_empty()).map(str::to_owned);
    let alert_text = local_error.or_else(|| posted_error(s)).or(first_error).or(background);

    let process = m.get("process").filter(|p| p.is_object());
    let installing = ["downloading", "extracting"].contains(&runtime_status) || ["downloading", "extracting"].contains(&model_status);
    let downloading = runtime_status == "downloading" || model_status == "downloading";
    let paused = runtime_status == "paused" || model_status == "paused";
    let installed = runtime_status == "ready" && model_status == "ready";
    let residency = st(m, "residency");
    let running = residency == "running";
    let lifecycle_busy = residency == "starting" || residency == "stopping";
    let idle_default = num(m, "idle_timeout_minutes").map_or("0".to_owned(), js_number);
    let idle_key = draft_key(s, F_IDLE);
    let idle_text = field_text(s, &idle_key, &idle_default);
    let idle_minutes = parse_idle(&idle_text);
    let downloads = m.get("downloads");
    let download = downloads.and_then(|d| d.get("model")).or_else(|| downloads.and_then(|d| d.get("runtime"))).filter(|d| d.is_object());
    let progress = download.and_then(|d| num(d, "total").filter(|t| *t != 0.0).map(|t| ((num(d, "bytes").unwrap_or(0.0) / t) * 100.0).round().min(100.0))).unwrap_or(0.0);
    let spec = st(m, "spec").to_owned();
    let active = snap.map_or("", |v| st(v, "active_spec")).to_owned();
    let models = catalog_models(snap);
    let selected_id = local_str(s, CATALOG_ID).map(str::to_owned);
    let selected = selected_id.as_deref().and_then(|id| models.iter().find(|x| x.id == id)).or(models.first()).cloned();
    let supported = hardware.get("supported").and_then(Value::as_bool).unwrap_or(false);
    let off = sh.is_posting(COMMAND);
    let model_present = model_status != "absent";
    let runtime_present = runtime_status != "absent";
    let externals: Vec<Value> = snap.and_then(|v| v.get("externals")).and_then(Value::as_array).cloned().unwrap_or_default();
    let confirm = sh.local(CONFIRM).cloned().filter(Value::is_object);
    let confirm_key = confirm.as_ref().map_or("", |c| st(c, "key")).to_owned();

    let mut children = Vec::new();
    if let Some(t) = alert_text {
        children.push(
            row()
                .key("local-models-error")
                .role("alert")
                .w_full()
                .items_start()
                .gap(rem(0.5))
                .radius(settings::radius_md())
                .border(1.0, c.edge.alpha(0.5))
                .border_layout()
                .fill(c.panel2)
                .px(rem(0.75))
                .py(rem(0.5))
                .child(icon(&ALERT_CIRCLE, 14.0).color(c.faint).mt(rem(0.125)).shrink_by(0.0))
                .child(el().grow(1.0).min_w(0.0).child(line("local-models-error-text", &t, 12.0, c.txt))),
        );
    }

    // This machine.
    let hardware_line = [
        Some(st(hardware, "platform_key")).filter(|x| !x.is_empty()).unwrap_or("unknown").to_owned(),
        Some(st(hardware, "accelerator")).filter(|x| !x.is_empty()).unwrap_or("cpu").to_owned(),
        num(hardware, "ram_bytes").filter(|v| *v != 0.0).map_or(String::new(), |v| format!("{} RAM", format_bytes(Some(v)))),
        num(hardware, "disk_free_bytes").filter(|v| *v != 0.0).map_or(String::new(), |v| format!("{} free", format_bytes(Some(v)))),
    ]
    .into_iter()
    .filter(|x| !x.is_empty())
    .collect::<Vec<_>>()
    .join(" · ");
    let mut hw = Row::new("local-models-hardware-row", "Hardware").description(&hardware_line).state(if supported { "Managed install available" } else { "No managed install" });
    if !supported {
        let reason = Some(st(hardware, "unsupported_reason")).filter(|x| !x.is_empty()).unwrap_or("Managed install is not available on this machine.");
        hw = hw.child(line("local-models-unsupported", reason, 11.0, c.muted));
    }
    children.push(settings::group("local-models-hardware", Some("This machine"), None, vec![hw.build()]));

    // Managed llama.cpp.
    let mut managed_rows = Vec::new();
    let mut model_row = Row::new("local-models-catalog-facts", "Model").description(if models.is_empty() { "No catalog model is in this build." } else { selected.as_ref().map_or("", |x| x.facts.as_str()) });
    if !models.is_empty() {
        let opts = models.iter().map(|x| (x.id.clone(), x.name.clone())).collect();
        model_row = model_row.control(select(s, "local-models-catalog-select", "Catalog model", opts, selected.as_ref().map_or("", |x| x.id.as_str()), Look::Catalog, CATALOG_ID));
    }
    managed_rows.push(model_row.build());

    let install_cmd = json!({"type": "install", "target": "all", "model_id": selected.as_ref().map_or("", |x| x.id.as_str())});
    let no_install = off || !supported || selected.is_none();
    let lifecycle: Option<El> = if downloading {
        Some(cmd_button::<S>("local-models-cancel", "Cancel", ButtonKind::Quiet, off, json!({"type": "cancel", "target": "all"})))
    } else if paused {
        Some(cmd_button::<S>("local-models-resume", "Resume", ButtonKind::Primary, no_install, install_cmd))
    } else if !installed && !installing {
        Some(cmd_button::<S>("local-models-install", "Install", ButtonKind::Primary, no_install, install_cmd))
    } else if installed && running {
        Some(
            row()
                .items_center()
                .gap(rem(0.5))
                .child(cmd_button::<S>("local-models-restart", "Restart", ButtonKind::Quiet, off, json!({"type": "restart"})))
                .child(cmd_button::<S>("local-models-stop", "Stop", ButtonKind::Primary, off, json!({"type": "stop"}))),
        )
    } else if installed && !lifecycle_busy {
        Some(cmd_button::<S>("local-models-start", "Start", ButtonKind::Primary, off, json!({"type": "start"})))
    } else {
        None
    };
    let server_desc = [
        format!("Runtime {}", status_label(runtime_status)),
        format!("Model {}", status_label(model_status)),
        format!("Server {}", if managed.is_some() { residency_label(m) } else { "Status unknown" }),
        process.and_then(|p| num(p, "context_length")).filter(|v| *v != 0.0).map_or(String::new(), |v| format!("{} context", js_number(v))),
    ]
    .into_iter()
    .filter(|x| !x.is_empty())
    .collect::<Vec<_>>()
    .join(" · ");
    let mut server_row = Row::new("local-models-managed-status", "Server").description(&server_desc);
    if let Some(l) = lifecycle {
        server_row = server_row.control(l);
    }
    let mut server_extra = Vec::new();
    if residency == "stopped" && st(m, "stop_reason") == "inactivity" {
        server_extra.push(line("local-models-start-hint", "Start to use this model.", 11.0, c.muted));
    }
    if let Some(d) = download.filter(|_| installing || paused) {
        let bar = el()
            .key("local-models-progress-bar")
            .w_full()
            .h(rem(0.375))
            .radius(settings::radius())
            .fill(c.panel)
            .clip_x()
            .child(el().w_frac((progress / 100.0) as f32).h_full().fill(c.accent));
        let words = format!("{} · {} / {}", Some(st(d, "phase")).filter(|x| !x.is_empty()).unwrap_or("download"), format_bytes(num(d, "bytes")), format_bytes(num(d, "total")));
        server_extra.push(col().key("local-models-progress").w_full().gap(rem(0.25)).child(bar).child(line("local-models-progress-text", &words, 11.0, c.muted)));
    }
    // React passes two expressions as the children of this row. That array is truthy when both
    // are null, so React always draws the `mt-1.5` box, empty or not.
    server_row = server_row.child(col().w_full().children(server_extra));
    managed_rows.push(server_row.build());

    if running {
        let is_active = active == spec;
        managed_rows.push(
            Row::new("local-models-pilot", "Pilot picker")
                .description("Make this model the pilot model.")
                .state(if is_active { "Active" } else { "Not active" })
                .control(cmd_button::<S>("local-models-activate", if is_active { "Active in picker" } else { "Activate" }, ButtonKind::Primary, off || spec.is_empty(), json!({"type": "activate", "spec": spec})))
                .build(),
        );
    }
    if installed {
        let mut idle = Input::field(&idle_key, "Unload after inactivity, in minutes");
        idle.default = idle_default.clone();
        idle.py = rem(0.125);
        // `type="number" min={0} max={1440} step={1}`.
        idle.number = Some(Number { min: Some(0.0), max: Some(1440.0), step: "1" });
        let idle_input = el().w(rem(5.0)).child(idle.build(s));
        let apply = button("local-models-idle-apply", "Apply", ButtonKind::Primary, off || lifecycle_busy || idle_minutes.is_none(), move |s: &mut S, _tx: &mut Tx| {
            if let Some(m) = idle_minutes {
                run(s, json!({"type": "set_policy", "idle_timeout_minutes": m}));
            }
        });
        managed_rows.push(
            Row::new("local-models-idle-policy", "Unload after inactivity")
                .description("Minutes without a request. 0 keeps the server loaded. Only Marionette requests count. Keep auto-stop off when shared external clients use this server.")
                .control(row().items_center().gap(rem(0.5)).child(idle_input).child(apply))
                .build(),
        );
    }
    if model_present || runtime_present {
        let control = if confirm_key == "downloads" {
            remove_confirm::<S>(confirm.as_ref(), off)
        } else {
            let ask = |what: &'static str, q: &'static str| {
                move |s: &mut S, _tx: &mut Tx| {
                    s.act(Action::Local(CONFIRM.into(), json!({"key": "downloads", "question": q, "command": {"type": "remove", "target": what}})));
                }
            };
            let mut r = row().items_center().gap(rem(0.5));
            if model_present {
                r = r.child(quiet::<S>("local-models-remove-model", "Remove model", off, ask("model", "Delete the model file? A new download is necessary to use it again.")));
            }
            if runtime_present {
                r = r.child(quiet::<S>("local-models-remove-runtime", "Remove runtime", off, ask("runtime", "Delete the runtime? A new download is necessary to use it again.")));
            }
            if model_present && runtime_present {
                r = r.child(quiet::<S>("local-models-remove-all", "Remove all", off, ask("all", "Delete the model file and the runtime? A new download is necessary to use them again.")));
            }
            r
        };
        managed_rows.push(Row::new("local-models-downloads", "Downloaded files").description("Delete the model file, the runtime, or both.").control(control).build());
    }
    children.push(settings::group(
        "local-models-managed",
        Some("Managed llama.cpp"),
        Some("Marionette downloads a pinned llama.cpp runtime and one catalog model, then runs the server."),
        managed_rows,
    ));

    // Saved servers.
    let open_editors = sh.local(OPEN_EDITORS).cloned().unwrap_or(Value::Null);
    let saved_rows: Vec<El> = if externals.is_empty() {
        vec![Row::new("local-models-empty-external", "No saved servers").description("Probe a URL below, or save one with a model id.").build()]
    } else {
        externals.iter().map(|e| external_row(s, e, &active, off, &open_editors, confirm.as_ref(), &confirm_key)).collect()
    };
    children.push(settings::group(
        "local-models-external",
        Some("Saved servers"),
        Some("Activate a server to use it as the pilot. Test tool calling sends one request that asks for a tool call and records the answer. It does not run tools or enroll the model as a Puppetmaster swarm worker."),
        saved_rows,
    ));

    children.push(add_server(s, off));
    wrap(s, settings::page("settings-page-local-models", TITLE, Some(PURPOSE), children))
}

/// The page, its mount hook, and the zero-size elements that apply replies.
fn wrap<S: ShellHost>(s: &S, page: El) -> El {
    col()
        .key("settings-page-local-models-wrap")
        .w_full()
        .on_mount(|s: &mut S, _tx: &mut Tx| mount(s))
        .child(page)
        .children(settle(s))
        .children(advance(s))
        .children(fall_back(s))
}

fn s_path<'a>(v: &'a Value, path: &[&str]) -> &'a str {
    path.iter().try_fold(v, |v, k| v.get(*k)).and_then(Value::as_str).unwrap_or("")
}

/// `removeConfirm`: the question, "Delete it" (`text-risk`), Cancel.
fn remove_confirm<S: ShellHost>(confirm: Option<&Value>, off: bool) -> El {
    let c = colors();
    let question = confirm.map_or("", |v| st(v, "question")).to_owned();
    let command = confirm.and_then(|v| v.get("command")).cloned().unwrap_or(Value::Null);
    let body = tokens::body_size();
    let delete_label = text("Delete it").font(font(10.0, 400.0)).color(c.risk).single_line();
    let mut delete = row().key("local-models-confirm-delete").role("button").label("Delete it").focusable(!off).disabled(off).child(delete_label);
    delete = if off {
        delete.opacity(0.3)
    } else {
        delete.cursor(rune::Cursor::Pointer).on_press(move |s: &mut S, _tx: &mut Tx| {
            s.act(Action::Local(CONFIRM.into(), Value::Null));
            run(s, command.clone());
        })
    };
    row()
        .key("local-remove-confirm")
        .flex_wrap()
        .items_center()
        .gap(rem(0.75))
        .child(text(question).key("local-remove-question").font(font(body, 400.0)).color(c.muted).wrap())
        .child(delete)
        .child(quiet::<S>("local-models-confirm-cancel", "Cancel", false, |s: &mut S, _tx: &mut Tx| s.act(Action::Local(CONFIRM.into(), Value::Null))))
}

/// One saved server row.
fn external_row<S: ShellHost>(s: &S, e: &Value, active: &str, off: bool, open: &Value, confirm: Option<&Value>, confirm_key: &str) -> El {
    let c = colors();
    let id = s_path(e, &["id"]).to_owned();
    let spec = format!("local:{}/{}", id, st(e, "selected_model"));
    let name = if st(e, "name").is_empty() { id.clone() } else { st(e, "name").to_owned() };
    let is_active = active == spec;
    let healthy = e.get("healthy").and_then(Value::as_bool).unwrap_or(false);
    let editing = open.get(&id).and_then(Value::as_bool).unwrap_or(false);
    let tools = e.get("tool_calling").filter(|t| t.is_object());
    let status = match tools.map_or("", |t| st(t, "status")) {
        "verified" => "Verified",
        "unsupported" => "Unsupported",
        "error" => "Error",
        _ => "Unverified",
    };
    let reason = tools.map_or("", |t| st(t, "reason"));
    let ctx = num(e, "context_length").filter(|v| *v > 0.0).map_or("Context unknown".to_owned(), |v| format!("Context {} tokens", grouped(v)));
    let facts = format!("{ctx} · Tool calling {status}{}", if reason.is_empty() { String::new() } else { format!(": {reason}") });
    let key = format!("local-external-{id}");

    let verify = json!({"type": "verify_tool_calling", "spec": spec});
    let toggle_id = id.clone();
    let delete_q = json!({"key": format!("endpoint:{id}"), "question": "Delete this saved server from Marionette?", "command": {"type": "remove", "target": "all", "endpoint_id": id}});
    let buttons = row()
        .key(format!("{key}-buttons"))
        .flex_wrap()
        .items_center()
        .gap(rem(0.75))
        .child(cmd_button::<S>(&format!("{key}-verify"), "Test tool calling", ButtonKind::Quiet, off, verify))
        .child(quiet::<S>(&format!("{key}-toggle"), if editing { "Hide context and sampling" } else { "Context and sampling" }, false, move |s: &mut S, _tx: &mut Tx| {
            let mut map = s.shell().local(OPEN_EDITORS).cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
            let now = map.get(&toggle_id).and_then(Value::as_bool).unwrap_or(false);
            map[toggle_id.as_str()] = json!(!now);
            s.act(Action::Local(OPEN_EDITORS.into(), map));
        }))
        .child(quiet::<S>(&format!("{key}-delete"), "Delete", off, move |s: &mut S, _tx: &mut Tx| s.act(Action::Local(CONFIRM.into(), delete_q.clone()))));
    let mut body = col().key(format!("{key}-body")).w_full().gap(rem(0.375)).child(line(&format!("{key}-facts"), &facts, 11.0, c.muted)).child(buttons);
    if confirm_key == format!("endpoint:{id}") {
        body = body.child(remove_confirm::<S>(confirm, off));
    }
    if editing {
        body = body.child(editor(s, e, &id, &name, off));
    }
    Row::new(&key, &format!("{name} · {}", st(e, "vendor")))
        .description(st(e, "base_url"))
        .state(if is_active { "Active" } else if healthy { "Reachable" } else { "Saved" })
        .control(cmd_button::<S>(&format!("{key}-activate"), if is_active { "Active in picker" } else { "Activate" }, ButtonKind::Primary, off, json!({"type": "activate", "spec": spec})))
        .child(body)
        .build()
}

/// The context override and the sampling editor of a saved server.
fn editor<S: ShellHost>(s: &S, e: &Value, id: &str, name: &str, off: bool) -> El {
    let c = colors();
    let ctx_key = draft_key(s, &format!("local_models.card_context.{id}"));
    let mut ctx = Input::field(&ctx_key, &format!("Context tokens for {name}"));
    ctx.placeholder = Some("262144".into());
    ctx.py = rem(0.125);
    // `type="number" min={1}`.
    ctx.number = Some(Number::min(1.0));
    let endpoint = id.to_owned();
    let k = ctx_key.clone();
    let set = button(&format!("local-external-{id}-set"), "Set", ButtonKind::Primary, off, move |s: &mut S, _tx: &mut Tx| {
        let raw = s.field(&k).map_or(String::new(), |e| e.text.trim().to_owned());
        match leading_int(&raw).filter(|n| *n > 0) {
            Some(n) => run(s, json!({"type": "set_context", "endpoint_id": endpoint, "context_length": n})),
            None => set_error(s, "Enter a positive context token count"),
        }
    });
    let ctx_row = row()
        .flex_wrap()
        .items_center()
        .gap(rem(0.5))
        .child(el().w(rem(7.0)).child(ctx.build(s)))
        .child(set)
        .child(line(&format!("local-external-{id}-ctx-help"), "Context window override, in tokens.", 10.0, c.faint));
    let mut out = col()
        .key(format!("local-external-body-{id}"))
        .w_full()
        .gap(rem(0.5))
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.3))
        .border_layout()
        .pt(rem(0.5))
        .child(ctx_row);
    if let Some(sm) = sampling::editor(s, e, id, name, off) {
        out = out.child(sm);
    }
    out
}

/// JS `Number.parseInt(text, 10)`: the leading integer.
fn leading_int(text: &str) -> Option<i64> {
    let t = text.trim_start();
    let (sign, rest) = match t.strip_prefix('-') {
        Some(r) => (-1, r),
        None => (1, t.strip_prefix('+').unwrap_or(t)),
    };
    let digits: String = rest.chars().take_while(char::is_ascii_digit).collect();
    digits.parse::<i64>().ok().map(|n| sign * n)
}

/// The Add a server group.
fn add_server<S: ShellHost>(s: &S, off: bool) -> El {
    let c = colors();
    let probe = s.shell().local(PROBE).filter(|v| is_probe(v)).cloned();
    let probe_models: Vec<String> = probe.as_ref().and_then(|p| p.get("models")).and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default();
    let probe_ctx = probe.as_ref().and_then(|p| num(p, "context_length")).filter(|v| *v > 0.0);
    let discovered = local_str(s, DISCOVERED).filter(|d| probe_models.iter().any(|m| m == d)).map(str::to_owned).or_else(|| probe_models.first().cloned()).unwrap_or_default();
    let url = field_text(s, F_URL, DEFAULT_URL);
    let manual = field_text(s, F_MODEL, "");
    let attach = if manual.trim().is_empty() { discovered.trim().to_owned() } else { manual.trim().to_owned() };
    let can_save = !url.trim().is_empty() && !attach.is_empty();

    let probe_btn = settings::button("local-models-probe-button", "Probe", ButtonKind::Quiet, off, move |s: &mut S, _tx: &mut Tx| {
        let cmd = json!({
            "type": "probe",
            "url": field_text(s, F_URL, DEFAULT_URL),
            "api_key": field_text(s, F_KEY, ""),
            "accept_lan": local_bool(s, ACCEPT_LAN),
            "accept_remote": local_bool(s, ACCEPT_REMOTE),
        });
        run(s, cmd);
    });
    let save = button("local-models-save", "Save", ButtonKind::Primary, off || !can_save, move |s: &mut S, _tx: &mut Tx| {
        let mut cmd = json!({
            "type": "save_external",
            "url": field_text(s, F_URL, DEFAULT_URL),
            "api_key": field_text(s, F_KEY, ""),
            "accept_lan": local_bool(s, ACCEPT_LAN),
            "accept_remote": local_bool(s, ACCEPT_REMOTE),
            "model": attach,
            "name": field_text(s, F_NAME, ""),
        });
        if let Some(n) = leading_int(field_text(s, F_CONTEXT, "").trim()).filter(|n| *n > 0) {
            cmd["context_length"] = json!(n);
        }
        run(s, cmd);
    });

    let mut url_in = Input::field(F_URL, "Endpoint URL");
    url_in.default = DEFAULT_URL.into();
    let name_in = Input::field(F_NAME, "Display name");
    let mut model_in = Input::field(F_MODEL, "Model id");
    model_in.placeholder = Some("Required when the server lists no models".into());
    let mut ctx_in = Input::field(F_CONTEXT, "Context tokens");
    ctx_in.placeholder = Some("262144".into());
    // `type="number" min={1}`.
    ctx_in.number = Some(Number::min(1.0));
    let mut key_in = Input::field(F_KEY, "Optional API key");
    key_in.secure = true;

    let grid = col()
        .key("local-models-fields")
        .w_full()
        .gap(rem(0.5))
        .child(row().w_full().gap(rem(0.5)).child(labeled("local-models-url", "Endpoint URL", url_in.build(s))).child(labeled("local-models-name", "Display name", name_in.build(s))))
        .child(row().w_full().gap(rem(0.5)).child(labeled("local-models-model-id", "Model id", model_in.build(s))).child(labeled("local-models-context", "Context tokens", ctx_in.build(s))))
        .child(row().w_full().child(labeled("local-models-api-key", "Optional API key", key_in.build(s))));
    let mut form = col()
        .key("local-models-form")
        .w_full()
        .gap(rem(0.5))
        .child(grid)
        .child(checkbox::<S>(ACCEPT_LAN, "This is a LAN machine I trust", local_bool(s, ACCEPT_LAN)))
        .child(checkbox::<S>(ACCEPT_REMOTE, "I trust this public HTTPS remote service (RunPod or similar)", local_bool(s, ACCEPT_REMOTE)));
    if let Some(p) = &probe {
        let n = probe_models.len();
        let mut block = col()
            .key("local-models-probe")
            .w_full()
            .gap(rem(0.25))
            .child(line("local-models-probe-detected", &format!("Detected {}. {n} model{}.", st(p, "vendor"), if n == 1 { "" } else { "s" }), 11.0, c.muted));
        if let Some(ctx) = probe_ctx {
            block = block.child(line("local-models-probe-context", &format!("Context {} tokens", grouped(ctx)), 11.0, c.muted));
        }
        block = if n > 0 {
            let opts = probe_models.iter().map(|m| (m.clone(), m.clone())).collect();
            // `labeled` is a grid cell (width 0, grow 1). In this column it takes the full width,
            // as the React block label.
            block.child(labeled("local-models-discovered", "Discovered model", select(s, "local-models-discovered-select", "Discovered model", opts, &discovered, Look::Field, DISCOVERED)).w_full())
        } else {
            block.child(line("local-models-probe-none", "The server lists no models. Enter a model id to save it.", 11.0, c.muted))
        };
        form = form.child(block);
    }
    let r = Row::new("local-models-server", "Server")
        .description("Probe reads the model list. Save stores the server with one model.")
        .control(row().items_center().gap(rem(0.5)).child(probe_btn).child(save))
        .child(form)
        .build();
    settings::group(
        "local-models-remote-copy",
        Some("Add a server"),
        Some("Ollama, LM Studio, omlx, vLLM, or llama.cpp on this machine or your LAN, or a remote OpenAI-compatible service such as RunPod. A public remote needs HTTPS and your trust confirmation."),
        vec![r],
    )
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    /// ArrowUp / ArrowDown of a Chromium number input: one step, the grid of `min`, the clamp,
    /// and the decimals of the step. Letters do not pass.
    #[test]
    fn number_inputs_step_and_refuse_letters() {
        let idle = Number { min: Some(0.0), max: Some(1440.0), step: "1" };
        assert_eq!(idle.stepped("15", true), "16");
        assert_eq!(idle.stepped("", true), "1");
        assert_eq!(idle.stepped("0", false), "0");
        assert_eq!(idle.stepped("1440", true), "1440");
        assert_eq!(idle.stepped("2.5", true), "3");
        assert_eq!(idle.stepped("2.5", false), "2");
        let temp = Number { min: Some(0.0), max: Some(2.0), step: "0.05" };
        assert_eq!(temp.stepped("0.1", true), "0.15");
        assert_eq!(temp.stepped("0.7", false), "0.65");
        assert_eq!(temp.stepped("1.98", true), "2");
        let pen = Number { min: Some(-2.0), max: Some(2.0), step: "0.05" };
        assert_eq!(pen.stepped("-2", false), "-2");
        assert_eq!(pen.stepped("0", false), "-0.05");
        let ctx = Number::min(1.0);
        // Empty counts as 0; 0 + 1 is 1, at min.
        assert_eq!(ctx.stepped("", true), "1");
        assert_eq!(ctx.stepped("262144", true), "262145");
        assert_eq!(ctx.stepped("abc", false), "1");
        assert!(Number::keeps("12.5e-3") && !Number::keeps("a") && !Number::keeps(" "));
    }
    use marionette_ui::Shell;
    use std::collections::HashMap;

    /// A host that applies `Local` and `ForgetPost`, records each post, and keeps real fields.
    #[derive(Default)]
    pub(crate) struct Fake {
        shell: Shell,
        fields: HashMap<String, TextEdit>,
        posts: Vec<Value>,
        commands: Vec<String>,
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
                Action::ForgetPost(p) => {
                    self.shell.posts.remove(&p);
                }
                Action::Post { body, .. } => self.posts.push(body),
                Action::Command(c) => self.commands.push(c),
                _ => {}
            }
        }
        fn field(&self, key: &str) -> Option<&TextEdit> {
            self.fields.get(key)
        }
        fn field_mut(&mut self, key: &str) -> &mut TextEdit {
            self.fields.entry(key.to_owned()).or_default()
        }
    }

    /// Runs `command`, then gives it `reply` and applies the reply, as `settle` does. The
    /// Settings overlay then takes the entry out of the config list.
    fn answer(s: &mut Fake, command: Value, reply: Result<Value, String>) {
        run(s, command);
        if let Ok(v) = &reply {
            apply_reply(s, v);
        }
        s.shell.posts.insert(COMMAND.into(), reply);
        s.shell.local.remove(CONFIG_POSTS);
    }

    fn snap() -> Value {
        json!({"managed": {"runtime": {}, "model": {}, "residency": "stopped"}, "hardware": {}, "catalog": {}, "externals": [], "event_cursor": 4})
    }

    /// Only an activate, start or set_sampling asks the overlay for `config-changed`, and only
    /// for a snapshot reply. A command while an earlier one is in flight waits in the list.
    #[test]
    fn config_changed_follows_the_react_command_types() {
        let snapshot = |kind: &str| config_need(kind)["keys"].as_array().is_some_and(|k| k.len() == 4);
        assert!(snapshot("activate") && snapshot("start") && snapshot("set_sampling"));
        assert!(config_need("set_context").is_null() && config_need("probe").is_null() && config_need("stop").is_null());
        let mut s = Fake::default();
        run(&mut s, json!({"type": "activate", "spec": "x"}));
        run(&mut s, json!({"type": "probe"}));
        assert_eq!(s.posts, [json!({"type": "activate", "spec": "x"})]);
        let list = s.shell.local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
        assert_eq!(list.len(), 2);
        assert_eq!(list[0]["need"]["ok"], true);
        assert!(list[1]["need"].is_null() && list[1]["sent"] == false);
        assert!(s.commands.is_empty(), "the overlay sends it, not the page");
    }

    #[test]
    fn probe_stays_after_a_later_command() {
        let mut s = Fake::default();
        answer(&mut s, json!({"type": "probe"}), Ok(json!({"vendor": "ollama", "models": ["qwen3:8b", "llama3.3:70b"], "context_length": 40960})));
        s.act(Action::Local(DISCOVERED.into(), json!("llama3.3:70b")));
        answer(&mut s, json!({"type": "test_tool_calling", "endpoint_id": "x"}), Ok(snap()));
        answer(&mut s, json!({"type": "activate", "spec": "x"}), Err("/api/local-models: HTTP 409: busy".into()));
        assert_eq!(s.shell.local(PROBE).map(|p| st(p, "vendor")), Some("ollama"));
        assert_eq!(local_str(&s, DISCOVERED), Some("llama3.3:70b"));
        // A new probe selects its own first model again.
        answer(&mut s, json!({"type": "probe"}), Ok(json!({"vendor": "vllm", "models": ["m1"]})));
        assert_eq!(local_str(&s, DISCOVERED), Some("m1"));
    }

    #[test]
    fn api_key_clears_only_after_a_save_that_works() {
        let mut s = Fake::default();
        *s.field_mut(F_KEY) = TextEdit::new("sk-test");
        answer(&mut s, json!({"type": "save_external"}), Err("/api/local-models: HTTP 400: bad url".into()));
        assert_eq!(field_text(&s, F_KEY, ""), "sk-test");
        answer(&mut s, json!({"type": "save_external"}), Ok(snap()));
        assert_eq!(field_text(&s, F_KEY, ""), "");
    }

    #[test]
    fn probed_context_fills_only_a_blank_field() {
        let mut s = Fake::default();
        let probe = json!({"vendor": "ollama", "models": [], "context_length": 40960});
        answer(&mut s, json!({"type": "probe"}), Ok(probe.clone()));
        assert_eq!(field_text(&s, F_CONTEXT, ""), "40960");
        *s.field_mut(F_CONTEXT) = TextEdit::new("8192");
        answer(&mut s, json!({"type": "probe"}), Ok(probe.clone()));
        assert_eq!(field_text(&s, F_CONTEXT, ""), "8192");
        // Edited, then made blank: the next probe fills it again (`prev.trim() ? prev : ctx`).
        *s.field_mut(F_CONTEXT) = TextEdit::new("  ");
        answer(&mut s, json!({"type": "probe"}), Ok(probe));
        assert_eq!(field_text(&s, F_CONTEXT, ""), "40960");
    }

    /// A new mount starts empty: no typed key, no draft, no result and no error of the last mount,
    /// also when the reply of an old command comes later.
    #[test]
    fn a_new_mount_starts_empty() {
        let mut s = Fake::default();
        mount(&mut s);
        for key in [F_KEY, F_URL, F_NAME] {
            *s.field_mut(key) = TextEdit::new("typed");
        }
        let idle = draft_key(&s, F_IDLE);
        *s.field_mut(&idle) = TextEdit::new("99");
        answer(&mut s, json!({"type": "probe"}), Ok(json!({"vendor": "ollama", "models": ["m1"]})));
        answer(&mut s, json!({"type": "activate", "spec": "x"}), Err("/api/local-models: HTTP 409: busy".into()));
        assert_eq!(posted_error(&s).as_deref(), Some("busy"));
        mount(&mut s);
        assert_eq!((field_text(&s, F_KEY, ""), field_text(&s, F_NAME, "")), (String::new(), String::new()));
        assert_eq!(field_text(&s, F_URL, ""), DEFAULT_URL);
        assert_eq!(field_text(&s, &draft_key(&s, F_IDLE), "15"), "15");
        assert!(s.shell.local[PROBE].is_null() && s.shell.local[DISCOVERED].is_null());
        assert_eq!(posted_error(&s), None);
        assert!(settle(&s).is_none());
        // The next command of this mount shows its error again.
        answer(&mut s, json!({"type": "stop"}), Err("/api/local-models: HTTP 409: no server".into()));
        assert_eq!(posted_error(&s).as_deref(), Some("no server"));
    }

    #[test]
    fn loading_shows_until_a_snapshot_or_a_load_error() {
        let mut s = Fake::default();
        mount(&mut s);
        assert!(loading(&s));
        // An event reply with a snapshot ends it, as React's stream does.
        s.shell.get.insert(events_path(0), json!({"snapshot": snap()}));
        assert!(!loading(&s));
        let mut s = Fake::default();
        s.shell.get_errors.insert(SNAPSHOT.into(), "HTTP 500".into());
        assert!(!loading(&s));
        let mut s = Fake::default();
        s.shell.get.insert(SNAPSHOT.into(), snap());
        assert!(!loading(&s));
    }

    /// The stream gives the snapshot and no poll runs. When it ends, the poll goes on from the
    /// newest cursor.
    #[test]
    fn the_poll_starts_when_the_stream_ends() {
        let mut s = Fake::default();
        mount(&mut s);
        assert_eq!(polled_since(&s), None);
        let mut stream = marionette_ui::shell::Stream { frames: vec![json!({"kind": "snapshot", "snapshot": snap()})], ..Default::default() };
        s.shell.streams.insert(STREAM.into(), stream.clone());
        assert_eq!(snapshot(&s).map(cursor), Some(4));
        assert!(fall_back(&s).is_none());
        stream.ended = Some(None);
        s.shell.streams.insert(STREAM.into(), stream);
        assert!(fall_back(&s).is_some());
        s.act(Action::Local(marionette_ui::shell::wants_key(PAGE), json!([events_path(3)])));
        assert!(fall_back(&s).is_none());
        assert!(advance(&s).is_some());
    }

    #[test]
    fn bytes_and_labels() {
        assert_eq!(format_bytes(None), "0 B");
        assert_eq!(format_bytes(Some(512.0)), "512 B");
        assert_eq!(format_bytes(Some(34359738368.0)), "32.0 GB");
        assert_eq!(format_bytes(Some(2497280256.0)), "2.3 GB");
        assert_eq!(format_bytes(Some(3200000000.0)), "3.0 GB");
        assert_eq!(status_label("absent"), "Not installed");
        assert_eq!(residency_label(&json!({"residency": "stopped", "stop_reason": "inactivity"})), "Stopped after inactivity");
        assert_eq!(grouped(40960.0), "40,960");
        assert_eq!(grouped(262144.0), "262,144");
        assert_eq!(grouped(512.0), "512");
        assert_eq!(parse_idle("30"), Some(30));
        assert_eq!(parse_idle("1441"), None);
        assert_eq!(parse_idle("-1"), None);
        assert_eq!(leading_int(" 4096abc"), Some(4096));
        assert_eq!(leading_int("x"), None);
        assert_eq!(error_message("/api/local-models: HTTP 409: busy now"), "busy now");
    }

    #[test]
    fn catalog_facts_match_react() {
        let snap = json!({"catalog": {"models": [{"id": "qwen3-4b", "name": "Qwen3 4B", "size": 2497280256u64, "min_ram_gb": 6, "min_disk_bytes": 3200000000u64, "context_length": 40960, "source": "Qwen/Qwen3-4B-GGUF (Apache-2.0)", "trust": "first-party"}]}});
        let m = catalog_models(Some(&snap));
        assert_eq!(m[0].facts, "Qwen3 4B · Size 2.3 GB · RAM 6 GB · Disk 3.0 GB · Context 40960 · Source Qwen/Qwen3-4B-GGUF (Apache-2.0) · Trust first-party");
        let one = json!({"catalog": {"models": [], "model": {"id": "a", "name": "", "size": 0}}});
        assert_eq!(catalog_models(Some(&one))[0].facts, "a · Size 0 B · Source catalog · Trust catalog");
    }
}
