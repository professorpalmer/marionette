//! The General page of Settings (React `components/GeneralSettingsPage.tsx`, with
//! `VoiceSettingsGroup.tsx` and `WindowGlassSettings.tsx`).
//!
//! The app draws [`view`] in the content box of the Settings overlay while page [`PAGE`] shows.
//! While it shows, the app fetches each [`WANTS`] path when the page opens and after each
//! `Action::Post` that works.
//!
//! The page asks Electron for the glass state and the dictation engine state when it mounts, as
//! the React effects do. Each Electron call is a post to `/bridge/desktop/<call>` with the body
//! `{"args": [...]}`, the body of the reference stub.

mod glass;
mod select;
mod voice;

use marionette_ui::settings::{self, Row};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::{El, Key, KeyEvent, Tx, text};
use serde_json::{Value, json};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "general";

/// `api.settings()`.
const SETTINGS: &str = "/api/settings";

/// The `GET` paths that this page reads.
pub const WANTS: &[&str] = &[SETTINGS];

/// The poll while the page shows (0: no timer). React reads the settings once.
pub const POLL_MS: u64 = 0;

/// `marionette_client::DESKTOP_BRIDGE`. The page crate does not depend on the client crate.
const DESKTOP_BRIDGE: &str = "/bridge/desktop/";

/// The path of Electron call `call`.
pub(crate) fn bridge(call: &str) -> String {
    format!("{DESKTOP_BRIDGE}{call}")
}

/// The reply of this client's own bridge, which has no Electron: `{"ok": false, "error": "<call>
/// is not available in this client"}`. React then has no `window.harnessIPC` method.
pub(crate) fn no_electron(v: &Value) -> bool {
    v["ok"] == false && v["error"].as_str().is_some_and(|e| e.ends_with("is not available in this client"))
}

/// Posts Electron call `call` with `args`.
pub(crate) fn call<S: ShellHost>(s: &mut S, call: &str, args: Value) {
    s.act(Action::Post { path: bridge(call), body: json!({ "args": args }) });
}

/// The space under the track of a React `SettingsSwitch`. The `<button>` is an inline box: the
/// track sits on the text baseline and the descent of the line is below it, so the row centers a
/// box that is taller than the track. Measured on the 2x references: the track is 5 to 6 device
/// px higher than a centered track.
const SWITCH_DESCENT: f32 = 5.5;
/// The box of the `focus-visible:outline outline-1` of the React button (measured on the 2x
/// references): 29 x 18 px, rounded-full, centered on the track, its top 3.25 px under the track
/// top. The track paints over the top of the outline, so only the lower arc shows.
const RING_W: f32 = 29.0;
const RING_H: f32 = 18.0;
const RING_Y: f32 = 3.25;

/// `SettingsSwitch` (`components/SettingsSwitch.tsx` with `SwitchTrack`). The shared
/// `settings::switch` has the same track, but it centers the track in the row and draws the focus
/// ring round the track. `drops_focus`: a press disables the switch while it saves, so the
/// browser drops the focus; the switch parks the focus after a press (see [`park`]).
pub(crate) fn switch<S: ShellHost>(id: &str, on: bool, label: &str, disabled: bool, drops_focus: bool, on_change: impl Fn(&mut S, bool) + 'static) -> El {
    let c = colors();
    let (w, h, knob, inset) = (tokens::rem(2.25), tokens::rem(1.25), tokens::rem(1.0), tokens::rem(0.125));
    // Painted before the track, so the track covers its top.
    let ring = rune::el().key(format!("{id}-ring")).absolute((w - RING_W) / 2.0, RING_Y).w(RING_W).h(RING_H).radius(RING_H / 2.0).focus_ring_for(id.to_owned(), 1.0, 0.0, c.accent);
    let knob_el = rune::el()
        .key(format!("{id}-knob"))
        .absolute(inset + if on { tokens::rem(1.0) } else { 0.0 }, inset)
        .w(knob)
        .h(knob)
        .radius(knob / 2.0)
        .fill(if on { c.txt } else { c.muted });
    let track = rune::el().key(format!("{id}-track")).w(w).h(h).radius(h / 2.0).fill(if on { c.accent.alpha(0.8) } else { c.edge }).child(knob_el);
    let b = rune::el()
        .key(id.to_owned())
        .role("switch")
        .label(label.to_owned())
        .checked(on)
        .focusable(!disabled)
        .disabled(disabled)
        .no_focus_ring()
        .pb(SWITCH_DESCENT)
        .child(ring)
        .child(track);
    if disabled {
        let b = b.opacity(0.3);
        return if drops_focus { parking(id, b) } else { b };
    }
    let key = id.to_owned();
    let b = b.cursor(rune::Cursor::Pointer).on_press(move |s: &mut S, tx: &mut Tx| {
        on_change(s, !on);
        if drops_focus {
            tx.focus(park_key(&key), false);
        }
    });
    if drops_focus { parking(id, b) } else { b }
}

/// The key of the focus park of control `id`.
pub(crate) fn park_key(id: &str) -> String {
    format!("{id}-park")
}

/// A focus park round `control`. When a React control saves, it is disabled and the browser drops
/// its focus to the page: no ring shows, and the next Tab starts at that control. A Rune modal
/// with no focus moves it to its autofocus control (the Settings close button) with a ring. So
/// the control moves the focus to this park: it has no ring and is no Tab stop
/// (`tab_index(-1)`), and the next Tab starts from it, as in Chromium. With no focused element,
/// Chromium sends Space to the scroll box: a focused park pages the page with Space (Shift+Space
/// back). Page Up, Page Down, Home and End reach the scroll box through Rune itself.
pub(crate) fn parking(id: &str, control: El) -> El {
    let key = park_key(id);
    let own = key.clone();
    rune::el().key(key).focusable(true).tab_index(-1).no_focus_ring().child(control).on_key_any(move |ev: &KeyEvent, tx: &mut Tx| {
        let plain = !(ev.mods.cmd || ev.mods.alt || ev.mods.ctrl || ev.mods.logo);
        if tx.focused() != Some(own.as_str()) || !plain || ev.key != Key::Text(" ".into()) {
            return false;
        }
        tx.scroll_page(own.clone(), if ev.mods.shift { -1 } else { 1 });
        true
    })
}

/// `font-mono text-ui-11`. Chrome draws ui-monospace (SF Mono) at 13.3 device px for each
/// character at 2x, and Rune's system mono at 13.5 (measured on the "State folder" path). The
/// tracking takes the difference off.
pub(crate) fn mono11() -> rune::tok::TextStyle {
    tokens::mono(11.0, 400.0).lh(16.5).tracking(MONO_TRACKING)
}
const MONO_TRACKING: f32 = -0.085;

/// `SWITCHES`: key, label, help.
const SWITCHES: &[(&str, &str, &str)] = &[
    ("outputStyle", "Simplified Technical English", "The pilot and new workers write short, controlled sentences. Code, paths and quotes stay exact."),
    ("reviewEditsBeforeApply", "Review edits before they apply", "The agent holds each edit until you approve it, one hunk at a time."),
    ("autoVerify", "Check edits", "After an edit, a fast type or syntax check runs. The agent fixes errors in the same turn."),
    ("hash_edit_enabled", "Hash-anchored edits", "Experimental. The agent finds the edit place by a content hash, not by a line number."),
    ("auto_distill", "Propose skills after a task", "When a task ends, the agent proposes new skills and rules. You accept or reject each one."),
    ("jev_enabled", "Jev skill choice", "An OpenRouter Decisions call picks which skill to load. It needs an OpenRouter key."),
];

/// `RESIDUALS`: value and label.
const RESIDUALS: select::Options = &[("catalog", "Catalog"), ("hybrid", "Summary and handle index"), ("summary", "Summary")];

/// `switchOn`: the backend defaults when the key is missing.
fn switch_on(settings: &Value, key: &str) -> bool {
    if key == "outputStyle" {
        return settings["outputStyle"] == "ste";
    }
    settings[key].as_bool().unwrap_or(key == "autoVerify")
}

/// `switchPatch`.
fn switch_patch(key: &str, next: bool) -> Value {
    if key == "outputStyle" {
        return json!({"outputStyle": if next { "ste" } else { "off" }});
    }
    json!({ key: next })
}

/// The settings that show: the reply of the last save (React `setSettings(next)`), else the
/// last read.
fn current<S: ShellHost>(s: &S) -> Option<&Value> {
    match s.shell().posted(SETTINGS) {
        Some(Ok(v)) if v.is_object() => Some(v),
        _ => s.shell().get(SETTINGS).filter(|v| v.is_object()),
    }
}

/// `update(partial)`: `api.updateSettings`. The app reads the settings again after it works.
fn update<S: ShellHost>(s: &mut S, partial: Value) {
    config_post(s, SETTINGS, partial);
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

/// The error line: a failed save (`err.error`, else "The change did not save."), else a failed
/// first read with no settings.
fn error_text<S: ShellHost>(s: &S) -> Option<String> {
    if s.shell().is_posting(SETTINGS) {
        return None;
    }
    if let Some(Err(e)) = s.shell().posted(SETTINGS) {
        return Some(backend_error(e).unwrap_or("The change did not save.").to_owned());
    }
    (current(s).is_none() && s.shell().get_error(SETTINGS).is_some()).then(|| "Settings did not load.".to_owned())
}

/// The `error` field of a backend reply in a client error (`<path>: HTTP <code>: <error>`).
fn backend_error(e: &str) -> Option<&str> {
    let (_, rest) = e.split_once(": HTTP ")?;
    let (_, msg) = rest.split_once(": ")?;
    (!msg.is_empty()).then_some(msg)
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let mut body: Vec<El> = Vec::new();
    let error = error_text(s);
    if let Some(e) = &error {
        body.push(text(e.clone()).key("general-error").role("alert").font(settings::font(11.0, 400.0)).color(c.risk).wrap());
    }
    match current(s) {
        None if error.is_none() => body.push(text("Loading settings...").key("general-loading").font(settings::font(11.0, 400.0)).color(c.faint).wrap()),
        None => {}
        Some(cfg) => {
            let saving = s.shell().is_posting(SETTINGS);
            body.push(chat_group(s));
            body.push(agent_group::<S>(cfg, saving));
            body.push(compaction_group(s, cfg, saving));
            body.push(voice::group(s));
            body.extend(glass::group(s));
            body.push(app_group(cfg));
        }
    }
    settings::page("settings-page-general", "General", Some("How the agent writes and edits, voice dictation, and how the window looks."), body).on_mount(|s: &mut S, _tx: &mut Tx| {
        // A new mount reads again, as React mounts a new page: the last save reply and the last
        // glass change do not hold over.
        s.act(Action::ForgetPost(SETTINGS.into()));
        glass::mount(s);
        voice::mount(s);
    })
}

/// The "Chat" group: how the work of the pilot shows. This app keeps the choice, so the change
/// shows at once. The React app has no such row.
fn chat_group<S: ShellHost>(s: &S) -> El {
    use marionette_ui::chat_work::{ChatWork, KEY, OPTIONS};
    let value = ChatWork::of(s.shell()).id();
    let control = select::select(s, "general-chat-work", "Work in the chat", OPTIONS, value, false, false, |s: &mut S, v| s.act(Action::Local(KEY.into(), Value::from(v))));
    let row = Row::new("general-row-chat-work", "Work in the chat")
        .description("How thoughts, commands and file reads show between the texts of the pilot.")
        .control(control)
        .build();
    settings::group("general-chat", Some("Chat"), None, vec![row])
}

/// The "Agent" group: one switch for each boolean setting.
fn agent_group<S: ShellHost>(cfg: &Value, saving: bool) -> El {
    let rows = SWITCHES
        .iter()
        .map(|&(key, label, help)| {
            let on = switch_on(cfg, key);
            let idle = key == "jev_enabled" && on && cfg["jev_ready"] == false;
            let mut row = Row::new(&format!("general-row-{key}"), label).description(help);
            if idle {
                row = row.state("Idle: no OpenRouter key");
            }
            row.control(switch::<S>(&format!("general-switch-{key}"), on, label, saving, true, move |s, next| update(s, switch_patch(key, next)))).build()
        })
        .collect();
    settings::group("general-agent", Some("Agent"), None, rows)
}

/// The "Compaction" group.
fn compaction_group<S: ShellHost>(s: &S, cfg: &Value, saving: bool) -> El {
    let value = cfg["compactionResidual"].as_str().filter(|v| !v.is_empty()).unwrap_or("catalog");
    let control = select::select(s, "general-residual", "Keep after compact", RESIDUALS, value, saving, true, |s: &mut S, v| update(s, json!({"compactionResidual": v})));
    let row = Row::new("general-row-compactionResidual", "Keep after compact")
        .description_el(
            text("Catalog keeps files, decisions and the latest story, and finds old slices on demand. The summary choices use a cheaper summarizer when one is set.")
                .key("general-row-compactionResidual-description")
                .font(settings::font(11.0, 400.0))
                .color(colors().faint)
                .wrap()
                // At 1024x700 Chrome fits "summarizer" on line 2 with less than 1 px to spare,
                // and Rune breaks the line before it. The line may use 1 px of the row gap.
                .mr(-1.0),
        )
        .control(control)
        .build();
    settings::group("general-compaction", Some("Compaction"), None, vec![row])
}

/// The "This app" group: the project folder and the state folder.
fn app_group(cfg: &Value) -> El {
    let path = |key: &str, empty: &str| {
        let v = cfg[key].as_str().filter(|v| !v.is_empty()).unwrap_or(empty).to_owned();
        // `font-mono select-all break-all` in the `text-ui-11 text-faint` help line.
        text(v).key(format!("general-path-{key}")).font(crate::mono11()).color(colors().faint).selectable(true).wrap()
    };
    let rows = vec![
        Row::new("general-row-repo", "Project folder").description_el(path("repo", "None")).build(),
        Row::new("general-row-state_dir", "State folder").description_el(path("state_dir", "Temporary, for this session only")).build(),
    ];
    settings::group("general-app", Some("This app"), None, rows)
}

#[cfg(test)]
mod park_tests;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn switches_read_the_backend_defaults() {
        let empty = json!({});
        assert!(switch_on(&empty, "autoVerify"));
        assert!(!switch_on(&empty, "auto_distill"));
        assert!(switch_on(&json!({"outputStyle": "ste"}), "outputStyle"));
        assert!(!switch_on(&json!({"outputStyle": "off"}), "outputStyle"));
        assert_eq!(switch_patch("outputStyle", true), json!({"outputStyle": "ste"}));
        assert_eq!(switch_patch("autoVerify", false), json!({"autoVerify": false}));
    }

    #[test]
    fn a_save_error_shows_the_backend_error() {
        assert_eq!(backend_error("/api/settings: HTTP 500: The config file is read-only."), Some("The config file is read-only."));
        assert_eq!(backend_error("POST /api/settings: connection refused"), None);
    }

    #[derive(Default)]
    struct H {
        shell: marionette_ui::Shell,
        posts: Vec<Value>,
        field: rune::TextEdit,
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
                Action::Post { body, .. } => self.posts.push(body),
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

    /// Each save goes to the config list of the overlay, which sends `config-changed` when it
    /// works. A second save waits there while the first is in flight.
    #[test]
    fn each_save_goes_to_the_config_list() {
        let mut h = H::default();
        update(&mut h, json!({ "autoVerify": false }));
        update(&mut h, json!({ "auto_distill": true }));
        assert_eq!(h.posts, [json!({ "autoVerify": false })]);
        let list = h.shell.local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
        assert_eq!(list.len(), 2);
        assert!(list.iter().all(|e| e["path"] == SETTINGS && e["need"]["ok"] == true));
        assert_eq!((list[0]["sent"].clone(), list[1]["sent"].clone()), (json!(true), json!(false)));
        assert_eq!(list[1]["body"], json!({ "auto_distill": true }));
    }
}
