//! The Safety page of Settings (React `components/SafetySettingsPage.tsx`, with
//! `EncryptedSessions.tsx` and `DeviceAccess.tsx`).
//!
//! The app draws [`view`] in the content box of the Settings overlay while page [`PAGE`] shows.
//! While it shows, the app fetches each [`WANTS`] path when the page opens and after each
//! `Action::Post` that works.
//!
//! Each row of the first four groups reads and writes one key of `/api/settings`. A save posts
//! the one key. The row shows "Saved" for 2 s, or the error under the row.

mod commands;
mod devices;
mod seal;

use marionette_ui::settings::{self, Row};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{El, Icon, Key, KeyEvent, OverlayTarget, Side, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "safety";

/// `GET /api/settings` (`api.settings`); `POST` saves a part (`api.updateSettings`).
const SETTINGS: &str = "/api/settings";

/// The `GET` paths that this page reads.
pub const WANTS: &[&str] = &[SETTINGS, commands::LIST, devices::ENDPOINT, devices::DEVICES, seal::STATUS];

/// The poll while the page shows (0: no timer).
pub const POLL_MS: u64 = 0;

/// `shell.local` key: the last save, `{"key", "at", "invalid"}` (React `result`).
const RESULT: &str = "safety.result";
/// `shell.local` key: the limit field that has the focus.
const EDITING: &str = "safety.editing";
/// `shell.local` key: true while the menu of the Worker reasoning select shows.
const MENU: &str = "safety.effort_menu";
/// The id of that menu in `settings::POPOVER`.
const MENU_POPOVER: &str = "safety-effort";
const MENUS: OverlayTarget = OverlayTarget::new("marionette.settings.safety.menus");

/// How long "Saved" shows (React `setTimeout(..., 2000)`).
const SAVED_SECONDS: f64 = 2.0;

/// A text setting that takes a number, or 0 for no limit.
struct Limit {
    key: &'static str,
    label: &'static str,
    help: &'static str,
    fallback: &'static str,
}

static FULL_AUTO_LIMIT: Limit = Limit {
    key: "autoMaxTokens",
    label: "Full-auto token limit",
    help: "A full-auto run stops at this number of tokens. Enter 0 for no limit.",
    fallback: "500000",
};

static TURN_LIMITS: [Limit; 4] = [
    Limit {
        key: "commandTimeout",
        label: "Command timeout (seconds)",
        help: "Stops a shell command after this time. Enter 0 for no limit. A 15-minute ceiling still applies.",
        fallback: "120",
    },
    Limit {
        key: "maxPilotSteps",
        label: "Model steps per message",
        help: "The pilot stops after this number of model rounds. Enter 0 for no limit.",
        fallback: "0",
    },
    Limit {
        key: "pilotToolBudget",
        label: "Tool calls per turn",
        help: "The pilot stops after this number of tool calls in one turn. Enter 0 for no limit.",
        fallback: "0",
    },
    Limit {
        key: "maxOutputTokens",
        label: "Reply length limit",
        help: "The maximum output tokens for one reply. Enter unlimited to let the provider decide.",
        fallback: "unlimited",
    },
];

static WORKER_LIMIT: Limit = Limit {
    key: "workerTokenBudget",
    label: "Worker token limit",
    help: "One worker run stops at this number of tokens. Enter 0 for no limit. A value below 40000 changes to 250000.",
    fallback: "250000",
};

/// `WORKER_EFFORT_CHOICES` (`lib/reasoningSupport.ts`): value and label. On Auto the pilot picks.
const LEVELS: &[(&str, &str)] = &[("auto", "Auto"), ("none", "None"), ("low", "Low"), ("medium", "Medium"), ("high", "High"), ("xhigh", "Ultra"), ("max", "Max")];

/// `text-ui-<size>` with the body line height and tracking.
pub(crate) fn font(size: f32, weight: f32) -> TextStyle {
    settings::font(size, weight)
}

/// The Rune system mono face advances wider than Chrome's `ui-monospace` at 11 px. Measured
/// on the credential (41 characters): React 265 CSS px, Rune 272.5 px with the body tracking
/// only. `features/git` uses the same value.
const MONO_WIDTH_FIX: f32 = -0.175;

/// `font-mono text-ui-<size>`.
pub(crate) fn mono_font(size: f32) -> TextStyle {
    tokens::mono(size, 400.0).lh(size * 1.5).tracking(settings::body_tracking() + MONO_WIDTH_FIX)
}

/// `rounded`.
pub(crate) fn radius() -> f32 {
    settings::radius()
}

/// The scroll box of the Settings content (`features/settings` `content_box`).
pub(crate) const CONTENT: &str = "settings-content";

/// Scrolls a focused element as Chrome does (`ScrollAlignment::CenterIfNeeded`): no scroll
/// when it is fully visible in the content box, the nearest edge when it is partly visible,
/// the center when it is hidden.
pub(crate) fn reveal<S: ShellHost + 'static>(tx: &mut Tx, key: &str) {
    // A scroll request on the content box in a focus handler stops the Rune focus reveal
    // (nearest edge), so the reads below see the layout before any scroll.
    tx.stop_scroll(CONTENT);
    let key = key.to_owned();
    tx.read_layout(CONTENT, move |_s: &mut S, view: Option<[f32; 4]>, tx: &mut Tx| {
        let Some(view) = view else { return };
        tx.read_layout(key.clone(), move |_s: &mut S, rect: Option<[f32; 4]>, tx: &mut Tx| {
            let Some(r) = rect else { return };
            let (top, bottom) = (view[1], view[1] + view[3]);
            let (y0, y1) = (r[1], r[1] + r[3]);
            if y0 >= top && y1 <= bottom {
                return;
            }
            if y1 > top && y0 < bottom {
                tx.scroll_into_view_in(CONTENT, key.clone());
            } else {
                tx.scroll_center_in_instant(CONTENT, key.clone());
            }
        });
    });
}

/// A focus handler that reveals the element when it takes the focus.
pub(crate) fn focus_reveal<S: ShellHost + 'static>(key: &str) -> impl Fn(&mut S, bool, &mut Tx) + 'static {
    let key = key.to_owned();
    move |_s: &mut S, on: bool, tx: &mut Tx| {
        if on {
            reveal::<S>(tx, &key);
        }
    }
}

/// The settings that the page shows: the reply of the last save, else the last `GET`.
fn current_settings(shell: &marionette_ui::Shell) -> Option<&Value> {
    match shell.posted(SETTINGS) {
        Some(Ok(v)) if v.is_object() => Some(v),
        _ => shell.get(SETTINGS).filter(|v| v.is_object()),
    }
}

/// A settings value as text (the backend sends the limits as strings).
fn value_text(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    }
}

/// The last save: its key, the time of the press, and the text for an invalid value.
fn result(shell: &marionette_ui::Shell) -> Option<(&str, f64, Option<&str>)> {
    let r = shell.local(RESULT)?;
    Some((r["key"].as_str()?, r["at"].as_f64().unwrap_or(0.0), r["invalid"].as_str()))
}

/// "Saved" for the row of `key` while it is new (React `savedState`).
fn saved_state(shell: &marionette_ui::Shell, key: &str) -> Option<&'static str> {
    let (k, at, _) = result(shell)?;
    let fresh = shell.now - at < SAVED_SECONDS + 0.5;
    (k == key && fresh && matches!(shell.posted(SETTINGS), Some(Ok(_)))).then_some("Saved")
}

/// The error of the last save of `key` (React `errorLine`).
fn error_text(shell: &marionette_ui::Shell, key: &str) -> Option<String> {
    let (k, _, invalid) = result(shell)?;
    if k != key {
        return None;
    }
    let Some(Err(e)) = shell.posted(SETTINGS) else { return None };
    let msg = match e.find("HTTP ") {
        Some(i) => e[i..].split_once(": ").map_or(e.as_str(), |(_, m)| m),
        None => e.as_str(),
    }
    .trim();
    let msg = if msg.is_empty() { "The setting did not save." } else { msg };
    Some(match invalid {
        Some(t) if msg.starts_with("Invalid ") => t.to_owned(),
        _ => msg.to_owned(),
    })
}

fn error_line(shell: &marionette_ui::Shell, key: &str) -> Option<El> {
    error_text(shell, key).map(|t| text(t).key(format!("safety-{key}-error")).role("alert").font(font(10.0, 400.0)).color(colors().risk).wrap())
}

/// The `shell.local` list of the config posts (`mn_settings::config::POSTS`).
const CONFIG_POSTS: &str = "settings.config_posts";

/// A copy of `mn_settings::config::push` (a page crate cannot depend on `mn-settings`). The
/// Settings overlay follows the post also after the page closes, and sends `config-changed`
/// when it works (React `harness-config-changed` after `api.updateSettings`). A save waits while
/// an earlier save is in flight.
fn config_post<S: ShellHost>(s: &mut S, path: &str, body: Value) {
    let mut list = s.shell().local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
    let waits = list.iter().any(|e| e["path"] == path);
    if !waits {
        s.act(Action::Post { path: path.into(), body: body.clone() });
    }
    list.push(json!({ "path": path, "body": if waits { body } else { Value::Null }, "sent": !waits, "need": { "ok": true }, "after": [] }));
    s.act(Action::Local(CONFIG_POSTS.into(), Value::Array(list)));
}

/// React `save`: post one key, then show the result on its row.
fn save<S: ShellHost>(s: &mut S, tx: &mut Tx, key: &str, value: Value, invalid: Option<String>) {
    let now = s.shell().now;
    s.act(Action::Local(RESULT.into(), json!({ "key": key, "at": now, "invalid": invalid })));
    s.act(Action::ForgetPost(SETTINGS.into()));
    let mut body = serde_json::Map::new();
    body.insert(key.to_owned(), value);
    config_post(s, SETTINGS, Value::Object(body));
    // Draw again when "Saved" goes.
    tx.wake_after(std::time::Duration::from_secs_f64(SAVED_SECONDS + 0.6));
}

fn field_key(key: &str) -> String {
    format!("safety.limit.{key}")
}

/// The text input of a limit: `w-24 bg-panel border border-edge rounded px-2 py-0.5 text-ui-11
/// text-txt text-right font-mono focus:border-accent disabled:opacity-50`. It shows the setting
/// until it takes the focus. It saves when it loses the focus with a new value (Enter blurs).
fn limit_input<S: ShellHost>(s: &S, limit: &'static Limit, current: &str, saving: bool) -> El {
    let c = colors();
    let shell = s.shell();
    let fk = field_key(limit.key);
    let editing = shell.local(EDITING).and_then(Value::as_str) == Some(limit.key);
    // After a failed save React keeps the typed text in the box.
    let failed = result(shell).is_some_and(|(k, _, _)| k == limit.key) && (matches!(shell.posted(SETTINGS), Some(Err(_))) || shell.is_posting(SETTINGS));
    let edit = if editing || failed { s.field(&fk).cloned().unwrap_or_else(|| rune::TextEdit::new(current)) } else { rune::TextEdit::new(current) };
    let key = format!("safety-{}-input", limit.key);
    let input = rune::text_input(&edit, mono_font(11.0))
        .key(key.clone())
        .label(limit.label)
        .single_line()
        .spellcheck(false)
        .align(rune::Align::End)
        .w(rem(6.0))
        .px(rem(0.5))
        .py(rem(0.125))
        .radius(radius())
        .fill(c.panel)
        .border(1.0, if editing && !saving { c.accent } else { c.edge })
        .border_layout()
        .color(c.txt)
        // Tailwind preflight: `::placeholder { color: theme(colors.gray.400) }`.
        .placeholder(limit.fallback, tokens::hex("#9ca3af"))
        .caret(c.txt, c.shell_selection)
        .no_focus_ring();
    if saving {
        return input.disabled(true).focusable(false).opacity(0.5);
    }
    let fk2 = fk.clone();
    let reveal_key = key.clone();
    let start = current.to_owned();
    let seed = current.to_owned();
    input
        .on_edit(move |s: &mut S| {
            // The box starts from the text that it shows. Rune keeps the focus in the
            // `TextEdit`, so the field is seeded here, before the press places the caret,
            // and never replaced while it has the focus.
            let editing = s.shell().local(EDITING).and_then(Value::as_str) == Some(limit.key);
            let stale = s.field(&fk).is_none_or(|f| !f.focused && !editing && !failed);
            if stale {
                *s.field_mut(&fk) = rune::TextEdit::new(&seed);
            }
            s.field_mut(&fk)
        })
        .on_submit(|_s: &mut S, tx: &mut Tx| tx.blur())
        .on_focus_change(move |s: &mut S, on: bool, tx: &mut Tx| {
            if on {
                reveal::<S>(tx, &reveal_key);
                s.act(Action::Local(EDITING.into(), json!(limit.key)));
                return;
            }
            s.act(Action::Local(EDITING.into(), Value::Null));
            let value = s.field(&fk2).map(|f| f.text.trim().to_owned()).unwrap_or_default();
            if value.is_empty() {
                *s.field_mut(&fk2) = rune::TextEdit::new(&start);
                return;
            }
            if value != start {
                let example = if limit.fallback == "unlimited" { "4096 or unlimited" } else { limit.fallback };
                save(s, tx, limit.key, json!(value), Some(format!("Enter a whole number, for example {example}.")));
            }
        })
}

/// One limit row.
fn limit_row<S: ShellHost>(s: &S, set: &Value, limit: &'static Limit, saving: bool) -> El {
    let shell = s.shell();
    let v = value_text(&set[limit.key]);
    let current = if v.is_empty() { limit.fallback.to_owned() } else { v };
    let mut r = Row::new(&format!("safety-{}", limit.key), limit.label).description(limit.help).control(limit_input(s, limit, &current, saving));
    if let Some(st) = saved_state(shell, limit.key) {
        r = r.state(st);
    }
    if let Some(e) = error_line(shell, limit.key) {
        r = r.child(e);
    }
    r.build()
}

/// A switch row of a bool setting.
fn switch_row<S: ShellHost>(s: &S, key: &'static str, label: &'static str, help: &'static str, on: bool, saving: bool) -> El {
    let shell = s.shell();
    let state = saved_state(shell, key).unwrap_or(if on { "On" } else { "Off" });
    let mut switch = settings::switch::<S>(&format!("safety-{key}-switch"), on, label, saving, |_, _| {});
    if !saving {
        // `save` needs the `Tx`, which the handler of `settings::switch` does not get.
        switch = switch.on_press(move |s: &mut S, tx: &mut Tx| save(s, tx, key, json!(!on), None));
    }
    let mut r = Row::new(&format!("safety-{key}"), label).description(help).state(state).control(switch);
    if let Some(e) = error_line(shell, key) {
        r = r.child(e);
    }
    r.build()
}

// ---- The Worker reasoning select ----

/// The select height: Chrome draws an 11 px select 20.5 px high (probed in the reference).
const SELECT_H: f32 = 20.5;
/// Chrome draws the text of a select 3 px inside its padding (measured: the ink of "Medium"
/// starts 11.5 px from the outer left edge).
const SELECT_TEXT_INSET: f32 = 3.0;
/// The width of the widest option label, "Medium", at 11 px.
const SELECT_TEXT_W: f32 = 40.5;
/// From the text end to the inner edge of the right padding: the native arrow column. The
/// padding `px-1.5` is in rem and scales with the window. At 1280x820 it is 5.5 px, so the
/// select is 2 + 11 + 3 + 40.5 + 19 = 75.5 px wide with "Medium". Measured on both sides:
/// border at device px 1478 to 1628.
const SELECT_ARROW_W: f32 = 19.0;
/// The right inset of the arrow icon (12 px box). The measured Chrome arrow has its center
/// 8.5 px from the outer right edge. An inset of 5 gave 11.5 in Rune, so 2 gives 8.5.
const SELECT_ARROW_RIGHT: f32 = 2.0;

/// The closed select arrow of Chrome on macOS: a thin chevron, its center 8 px from the outer
/// right edge.
static ARROW_DOWN: Icon = Icon {
    name: "safety-select-arrow",
    view: 12.0,
    body: r#"<path d="M2.125 4 6 7.875 9.875 4" fill="none" stroke="currentColor" stroke-width="0.92" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Lucide `check`: the mark of the chosen option.
static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Local key: true from a save of the select until its focus changes.
const EFFORT_BLURRED: &str = "safety.effort_blurred";

fn choose<S: ShellHost>(s: &mut S, tx: &mut Tx, current: &str, next: &str) {
    if next != current {
        // React disables the select while it saves, and Chrome moves the focus of a disabled
        // control to the page body (no ring). Rune would hand it to the next Tab stop, so the
        // select keeps the focus and draws as blurred until the focus changes.
        s.act(Action::Local(EFFORT_BLURRED.into(), json!(true)));
        save(s, tx, "swarm_reasoning_effort", json!(next), None);
    }
}

fn set_menu<S: ShellHost>(s: &mut S, open: bool) {
    s.act(Action::Local(MENU.into(), json!(open)));
    s.act(Action::Local(settings::POPOVER.into(), if open { json!(MENU_POPOVER) } else { Value::Null }));
}

fn menu_open(shell: &marionette_ui::Shell) -> bool {
    shell.local(MENU).and_then(Value::as_bool).unwrap_or(false)
        && shell.local(settings::POPOVER).and_then(Value::as_str) == Some(MENU_POPOVER)
}

/// `<select>`: `bg-panel border border-edge rounded px-1.5 py-0.5 text-ui-11 text-txt
/// focus:border-accent disabled:opacity-50`. Up and Down pick the previous or next level, as
/// Chrome does. A press opens the option menu (the macOS popup).
fn effort_select<S: ShellHost>(s: &S, value: &str, saving: bool) -> El {
    let c = colors();
    let words = LEVELS.iter().find(|(v, _)| *v == value).map_or("Auto", |(_, l)| *l);
    let key = "safety-effort-select";
    let focused = s.shell().local("safety.effort_focus").and_then(Value::as_bool).unwrap_or(false);
    let blurred = s.shell().local(EFFORT_BLURRED).and_then(Value::as_bool).unwrap_or(false);
    let pad = rem(0.375);
    let current2 = value.to_owned();
    let mut b = row()
        .key(key)
        .role("combobox")
        .label("Worker reasoning")
        .focusable(!saving || focused)
        .disabled(saving && !focused)
        .no_focus_ring()
        .items_center()
        .w(2.0 + 2.0 * pad + SELECT_TEXT_INSET + SELECT_TEXT_W + SELECT_ARROW_W)
        .h(SELECT_H)
        .pl(pad + 1.0 + SELECT_TEXT_INSET)
        .pr(SELECT_ARROW_RIGHT)
        .radius(radius())
        .fill(c.panel)
        .border(1.0, if focused && !saving && !blurred { c.accent } else { c.edge })
        .border_layout()
        .child(text(words.to_owned()).key("safety-effort-text").font(tokens::ui(11.0, 400.0).tracking(settings::body_tracking())).color(c.txt).single_line().grow(1.0))
        .child(icon(&ARROW_DOWN, 12.0).key("safety-effort-arrow").color(c.txt))
        .on_focus_change(move |s: &mut S, on: bool, tx: &mut Tx| {
            s.act(Action::Local("safety.effort_focus".into(), json!(on)));
            s.act(Action::Local(EFFORT_BLURRED.into(), json!(false)));
            if on {
                reveal::<S>(tx, key);
            }
        });
    if saving {
        return b.opacity(0.5);
    }
    b = b
        .cursor(rune::Cursor::Default)
        // Chrome on macOS opens the popup on Up, Down, Enter and Space. The value changes
        // only when an option is picked.
        .on_key({
            let current2 = current2.clone();
            move |s: &mut S, k: &KeyEvent, tx: &mut Tx| match &k.key {
                // The page body has the focus in Chrome: the select takes no key.
                _ if s.shell().local(EFFORT_BLURRED).and_then(Value::as_bool).unwrap_or(false) => false,
                Key::Up | Key::Down | Key::Enter => {
                    let open = menu_open(s.shell());
                    set_menu(s, !open || !matches!(k.key, Key::Enter));
                    true
                }
                Key::Text(t) if t == " " => {
                    let open = menu_open(s.shell());
                    set_menu(s, !open);
                    true
                }
                // Chrome type-ahead on a closed select: a letter picks the next option whose label
                // starts with it, after the current one, and fires `change`.
                Key::Text(t) if !menu_open(s.shell()) && t.chars().count() == 1 && t.chars().all(char::is_alphanumeric) => {
                    let ch = t.to_lowercase();
                    let at = LEVELS.iter().position(|(v, _)| *v == current2).unwrap_or(0);
                    let hit = (1..=LEVELS.len()).map(|i| LEVELS[(at + i) % LEVELS.len()]).find(|(_, l)| l.to_lowercase().starts_with(&ch));
                    if let Some((next, _)) = hit {
                        choose(s, tx, &current2, next);
                    }
                    true
                }
                _ => false,
            }
        })
        .on_press(|s: &mut S, _tx: &mut Tx| {
            s.act(Action::Local(EFFORT_BLURRED.into(), json!(false)));
            let open = menu_open(s.shell());
            set_menu(s, !open);
        });
    if menu_open(s.shell()) {
        let scrim = el()
            .key("safety-effort-scrim")
            .anchored_backdrop(key)
            .w_full()
            .h_full()
            .focusable(false)
            .hover_passes_below()
            .press_focuses_below()
            .a11y_hidden()
            .on_press(|s: &mut S, _tx: &mut Tx| set_menu(s, false));
        let chosen = LEVELS.iter().position(|(v, _)| *v == current2).unwrap_or(0);
        let mut menu = col()
            .key("safety-effort-menu")
            .role("listbox")
            .label("Worker reasoning")
            .py(5.0)
            .fill(tokens::hex("#2b2b2dfa"))
            .border(1.0, rune::Color::WHITE.alpha(0.14))
            .radius(8.0)
            .shadow(16.0, 30.0, rune::Color::BLACK.alpha(0.35))
            .on_press(|_: &mut S, _tx: &mut Tx| {});
        for (v, l) in LEVELS {
            let mark = if *v == current2 { icon(&CHECK, 10.0).color(rune::Color::WHITE.alpha(0.87)) } else { el().size(10.0, 10.0) };
            let cur = current2.clone();
            menu = menu.child(
                row()
                    .key(format!("safety-effort-option-{v}"))
                    .role("option")
                    .label(*l)
                    .h(18.0)
                    .mx(5.0)
                    .pr(14.0)
                    .radius(4.0)
                    .items_center()
                    .cursor(rune::Cursor::Default)
                    .hover(tokens::hex("#0a63d6"))
                    .on_press(move |s: &mut S, tx: &mut Tx| {
                        set_menu(s, false);
                        choose(s, tx, &cur, v);
                    })
                    .child(row().w(18.0).justify_center().child(mark))
                    .child(text(l.to_string()).font(tokens::ui(11.0, 400.0)).color(rune::Color::WHITE.alpha(0.87)).single_line()),
            );
        }
        let menu = menu
            .anchored(key, Side::Bottom, rune::Align::Start, 0.0)
            .anchored_margin(0.0)
            .anchored_round()
            .offset(-(5.0 + 18.0 - (1.0 + pad + SELECT_TEXT_INSET)), -(SELECT_H / 2.0 + 5.0 + chosen as f32 * 18.0 + 9.0));
        b = b.portal(MENUS, scrim).portal(MENUS, menu);
    }
    b
}

// ---- The page ----

/// The state of a new mount (React `useState`): no save result, no edit, and new groups.
fn mount<S: ShellHost>(s: &mut S) {
    // A new mount reads again: the last save reply does not hold over.
    s.act(Action::ForgetPost(SETTINGS.into()));
    s.act(Action::Local(RESULT.into(), Value::Null));
    s.act(Action::Local(EDITING.into(), Value::Null));
    commands::mount(s);
    seal::mount(s);
    devices::mount(s);
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let shell = s.shell();
    let Some(set) = current_settings(shell) else {
        let words = if shell.get_error(SETTINGS).is_some() { "Settings did not load." } else { "Loading settings..." };
        let line = text(words.to_owned()).key("safety-loading").font(font(12.0, 400.0)).color(colors().faint).wrap();
        return settings::page("safety-settings", "Safety", None, vec![line]).on_mount(|s: &mut S, _tx: &mut Tx| mount(s));
    };
    let saving = shell.is_posting(SETTINGS);
    let guard_on = set["autoCommandGuard"].as_bool().unwrap_or(true);
    let chrome_on = set["browserRealProfile"].as_bool().unwrap_or(false);
    let effort = set["swarm_reasoning_effort"].as_str().filter(|v| !v.is_empty()).unwrap_or("auto").to_owned();

    let full_auto = settings::group(
        "safety-full-auto",
        Some("Full-auto"),
        None,
        vec![
            switch_row(
                s,
                "autoCommandGuard",
                "Block dangerous commands",
                "In full-auto, Marionette blocks rm -rf, ssh, sudo, force-push, and pipe-to-shell commands. Interactive chat does not change.",
                guard_on,
                saving,
            ),
            limit_row(s, set, &FULL_AUTO_LIMIT, saving),
        ],
    );
    let turn = settings::group("safety-turn", Some("Limits for each message"), None, TURN_LIMITS.iter().map(|l| limit_row(s, set, l, saving)).collect());

    let mut effort_row = Row::new("safety-swarm_reasoning_effort", "Worker reasoning")
        .description("Auto lets the pilot pick the effort for each job. A level here is the default for all workers.")
        .control(effort_select(s, &effort, saving));
    if let Some(st) = saved_state(shell, "swarm_reasoning_effort") {
        effort_row = effort_row.state(st);
    }
    if let Some(e) = error_line(shell, "swarm_reasoning_effort") {
        effort_row = effort_row.child(e);
    }
    let workers = settings::group("safety-workers", Some("Workers"), None, vec![limit_row(s, set, &WORKER_LIMIT, saving), effort_row.build()]);
    let browser = settings::group(
        "safety-browser",
        Some("Browser"),
        None,
        vec![switch_row(
            s,
            "browserRealProfile",
            "Use my Chrome sign-ins",
            "Copies your Chrome cookies into the agent browser, so that it is signed in. On Windows, close Chrome if the copy fails.",
            chrome_on,
            saving,
        )],
    );

    settings::page(
        "safety-settings",
        "Safety",
        Some("Limits and guards for a run, the agent browser, and the data on this computer. Changes apply on the next turn."),
        vec![full_auto, commands::group(s), turn, workers, browser, seal::group(s), devices::group(s)],
    )
    .on_mount(|s: &mut S, _tx: &mut Tx| mount(s))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct H {
        shell: marionette_ui::Shell,
        field: rune::TextEdit,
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
                Action::ForgetPost(p) => {
                    self.shell.posts.remove(&p);
                }
                Action::Post { path, body } => {
                    self.shell.posts.remove(&path);
                    self.sent.push((path, body));
                }
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.field
        }
    }

    /// Each save goes to the config list of the overlay with `need` ok. A save while an
    /// earlier one is in flight waits in the list.
    #[test]
    fn each_save_goes_to_the_config_list() {
        let mut h = H::default();
        let mut tx = Tx::default();
        save(&mut h, &mut tx, "maxSteps", json!("40"), None);
        save(&mut h, &mut tx, "maxSteps", json!("50"), None);
        let list = h.shell.local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
        assert_eq!(list.len(), 2);
        assert!(list.iter().all(|e| e["path"] == SETTINGS && e["need"]["ok"] == true));
        assert_eq!((list[0]["sent"].clone(), list[1]["sent"].clone()), (json!(true), json!(false)));
        assert_eq!(list[1]["body"], json!({ "maxSteps": "50" }));
    }

    /// A press on a switch row saves the other value, one time.
    #[test]
    fn a_switch_press_saves_once() {
        let view = |s: &H, _cx: &mut rune::Cx<H>| switch_row(s, "blockDangerous", "Block", "Help", false, false);
        let mut rt = rune::Runtime::new(H::default(), view, (600.0, 200.0), rune::Env::new(true, 1.0));
        rt.frame(0.05);
        rt.click("safety-blockDangerous-switch");
        let list = rt.state.shell.local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
        assert_eq!(list.len(), 1);
        assert_eq!(rt.state.shell.local[RESULT]["key"], "blockDangerous");
    }

    /// A failed read keeps the devices that the page has.
    /// Remove posts the id of its row.
    #[test]
    fn remove_takes_an_allowed_command_back() {
        let mut h = H::default();
        h.shell.store_get(commands::LIST.into(), Ok(json!({ "commands": [{ "id": "a1", "command": "git push --force", "workspace_root": "/w" }] })));
        let view = |s: &H, _cx: &mut rune::Cx<H>| commands::group(s);
        let mut rt = rune::Runtime::new(h, view, (600.0, 300.0), rune::Env::new(true, 1.0));
        rt.frame(0.05);
        rt.click("safety-command-a1-remove");
        assert_eq!(rt.state.sent, [("/api/commands/allowed/remove".to_owned(), json!({ "id": "a1" }))]);
    }

    #[test]
    fn a_failed_device_read_keeps_the_list() {
        let mut h = H::default();
        let endpoint = json!({ "ok": true, "protocol_version": 1, "endpoint_id": "e", "boot_id": "b", "capabilities": ["endpoint_fence_v1"], "device_auth": "bounded_read_v1" });
        let device = json!({ "device_id": "d", "label": "Phone", "created_at": 1, "revoked_at": null, "grants_revision": 1, "grants": [] });
        h.shell.store_get(devices::ENDPOINT.into(), Ok(endpoint));
        h.shell.store_get(devices::DEVICES.into(), Ok(json!({ "ok": true, "devices": [device] })));
        h.shell.store_get(devices::DEVICES.into(), Err("/api/devices: HTTP 503: busy".into()));
        assert_eq!(devices::State::read(&h.shell).devices.len(), 1);
    }

    /// A failed save of another page does not show at the limit that this page saved last.
    #[test]
    fn a_new_mount_drops_the_last_save_result() {
        let mut h = H::default();
        save(&mut h, &mut Tx::default(), "maxSteps", json!("40"), None);
        h.shell.store_post(SETTINGS.into(), Err("/api/settings: HTTP 500: other page".into()));
        assert!(error_text(&h.shell, "maxSteps").is_some());
        h.shell.local.insert(EDITING.into(), json!("maxSteps"));
        mount(&mut h);
        assert_eq!(error_text(&h.shell, "maxSteps"), None);
        assert!(h.shell.local[EDITING].is_null());
    }

    /// After a failed enrollment, a new mount gives an empty form that works again, and no
    /// credential.
    #[test]
    fn a_new_mount_unlocks_the_enrollment() {
        let mut h = H::default();
        let stored = json!({ "uncertain": true, "error": "unknown", "secret": { "device_id": "d", "credential": "x" } });
        h.shell.local.insert("safety.devices".into(), stored);
        h.shell.store_post("/api/devices/enroll".into(), Err("no answer".into()));
        h.field = rune::TextEdit::new("typed");
        mount(&mut h);
        assert!(h.shell.local["safety.devices"].is_null());
        assert!(h.shell.posted("/api/devices/enroll").is_none());
        assert_eq!(h.field.text, "");
    }

    #[test]
    fn encode_keeps_safe_characters() {
        assert_eq!(devices::encode_for_test("dev_0001"), "dev_0001");
        assert_eq!(devices::encode_for_test("a b/c"), "a%20b%2Fc");
    }

    #[test]
    fn value_text_reads_strings_and_numbers() {
        assert_eq!(value_text(&json!("120")), "120");
        assert_eq!(value_text(&json!(40)), "40");
        assert_eq!(value_text(&Value::Null), "");
    }
}
