//! The registry wizard: add a key for workers (React `components/RegistryWizard.tsx`).
//!
//! An overlay slot of the app (`apps/desktop`, cargo feature `wizard`). Its modal id is
//! `marionette_ui::modal::WIZARD`.
//!
//! - Any part opens it with `modal::open_from(s, tx, WIZARD)` (React: "Add key" of
//!   `ProviderKeyBanner` and the board, `setShowWizard(true)`). The part sees the open modal in
//!   [`sync`] and reads `GET /api/providers`. A parity state opens it with the storage key
//!   `parity.wizard` = `"1"`.
//! - A connect posts `POST /api/providers/key` and marks the first run configured. Each other
//!   close (Escape, "I'll choose a provider later") marks it skipped (`dismissWizard`).
//!
//! The provider lists and the shared parts come from the onboarding crate files (one copy).

#[path = "../../onboarding/src/parts.rs"]
mod parts;
#[path = "../../onboarding/src/providers.rs"]
mod providers;

use marionette_ui::modal::{self, Spec};
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, ShellHost, settings};
use parts::{Field, Look, button, font, label};
use providers::Provider;
use rune::{Align, El, Tx, col, el, icon, row};
use serde_json::{Value, json};

/// The `GET` paths that this part reads. It reads `/api/providers` only while it is open
/// (`Action::Refresh`), so a state of another part makes no request for it.
pub const WANTS: &[&str] = &[];

const PROVIDERS: &str = "/api/providers";
const PROVIDER_KEY: &str = "/api/providers/key";

/// The parity storage key that opens the wizard at start.
pub const PARITY_OPEN: &str = "parity.wizard";

const GATE: &str = "wizard.gate";
const SHOWN: &str = "wizard.shown";
const LOAD: &str = "wizard.load";
const SELECTED: &str = "wizard.selected";
const SAVING: &str = "wizard.saving";
const ERROR: &str = "wizard.error";
const FOCUS: &str = "wizard.focus";
const FIELD: &str = "wizard.key";
/// The reply count of `PROVIDERS` before its last request went out. The shell keeps the last reply
/// and the last error, so the load waits for a newer one.
const PROVIDERS_SEQ: &str = "wizard.providers_seq";

fn local_str<'a, S: ShellHost>(s: &'a S, key: &str) -> &'a str {
    s.shell().local(key).and_then(Value::as_str).unwrap_or("")
}

fn local_bool<S: ShellHost>(s: &S, key: &str) -> bool {
    s.shell().local(key).and_then(Value::as_bool).unwrap_or(false)
}

fn set<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    s.act(Action::Local(key.into(), v));
}

fn tiles_of<S: ShellHost>(s: &S) -> Vec<Provider> {
    s.shell().get(PROVIDERS).and_then(providers::parse).map(|l| providers::onboardable(&l)).unwrap_or_default()
}

/// Runs in each poll of the app. Returns true when it changed the state.
pub fn sync<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let mut changed = false;
    if local_str(s, GATE).is_empty() {
        set(s, GATE, json!("done"));
        if parts::storage_flag(s.shell(), PARITY_OPEN) == Some(true) {
            modal::open(s, modal::WIZARD, None);
        }
        changed = true;
    }
    let open = modal::is_open_id(s.shell(), modal::WIZARD);
    let shown = local_bool(s, SHOWN);
    if open && !shown {
        for k in [SELECTED, SAVING, ERROR, FOCUS] {
            set(s, k, Value::Null);
        }
        parts::clear_field(s, FIELD);
        set(s, SHOWN, json!(true));
        set(s, LOAD, json!("providers"));
        let seq = s.shell().get_seq(PROVIDERS);
        set(s, PROVIDERS_SEQ, json!(seq));
        s.act(Action::Refresh(PROVIDERS.into()));
        // The Base UI `Modal` focuses the first tabbable control at open. While the wizard
        // loads that is the skip button, and the focus stays there after the load.
        tx.focus_when_shown("wizard-skip", true);
        changed = true;
    } else if !open && shown {
        // Escape, or another modal: `onClose` is `skip`.
        end(s);
        parts::skip_first_run(s);
        return true;
    }
    if !open {
        return changed;
    }
    let answered = s.shell().get_seq(PROVIDERS) > s.shell().local(PROVIDERS_SEQ).and_then(Value::as_u64).unwrap_or(0);
    if local_str(s, LOAD) == "providers" && answered {
        // After an error the shell still has the older list, so the error is read first.
        if let Some(e) = s.shell().get_error(PROVIDERS) {
            let msg = parts::error_message(e);
            set(s, ERROR, json!(if msg.is_empty() { "Failed to load providers.".to_owned() } else { msg }));
            set(s, LOAD, json!("done"));
            changed = true;
        } else if let Some(list) = s.shell().get(PROVIDERS).and_then(providers::parse) {
            set(s, SELECTED, json!(providers::default_name(&list)));
            set(s, LOAD, json!("done"));
            changed = true;
        }
    }
    changed | saving(s)
}

/// The wizard closed. React unmounts it, so the typed key goes.
fn end<S: ShellHost>(s: &mut S) {
    set(s, SHOWN, json!(false));
    parts::clear_field(s, FIELD);
}

/// Closes the wizard. `configured`: a key was saved (`dismissWizard(true)`).
fn close<S: ShellHost>(s: &mut S, configured: bool) {
    end(s);
    if configured {
        parts::set_configured(s, true);
    } else {
        parts::skip_first_run(s);
    }
    modal::close(s, false);
}

fn connect<S: ShellHost>(s: &mut S) {
    let key = parts::field_text(s, FIELD);
    let selected = local_str(s, SELECTED).to_owned();
    if key.is_empty() || selected.is_empty() || local_bool(s, SAVING) {
        return;
    }
    set(s, ERROR, Value::Null);
    set(s, SAVING, json!(true));
    s.act(Action::ForgetPost(PROVIDER_KEY.into()));
    s.act(Action::Post { path: PROVIDER_KEY.into(), body: json!({"provider": selected, "api_key": key}) });
}

fn saving<S: ShellHost>(s: &mut S) -> bool {
    if !local_bool(s, SAVING) || s.shell().is_posting(PROVIDER_KEY) {
        return false;
    }
    let Some(reply) = s.shell().posted(PROVIDER_KEY).cloned() else { return false };
    set(s, SAVING, json!(false));
    s.act(Action::ForgetPost(PROVIDER_KEY.into()));
    let error = match reply {
        Ok(v) if v["ok"].as_bool() == Some(true) => {
            // `harness-config-changed`: the app reads the session config and the diagnostics.
            s.act(Action::Refresh("/api/config".into()));
            s.act(Action::Command("config-changed".into()));
            close(s, true);
            return true;
        }
        Ok(_) => "Could not save that key.".to_owned(),
        Err(e) => parts::error_message(&e),
    };
    set(s, ERROR, json!(if error.is_empty() { "Could not save that key.".to_owned() } else { error }));
    true
}

/// The slot. `None` draws nothing.
pub fn view<S: ShellHost>(s: &S) -> Option<El> {
    if !modal::is_open_id(s.shell(), modal::WIZARD) {
        return None;
    }
    let c = colors();
    let header = col()
        .key("wizard-header")
        .w_full()
        .items_center()
        .mb(rem(1.5))
        .child(label("wizard-title", "Let's get you set up with Marionette", parts::title_font(), c.txt).align(Align::Center).wrap())
        .child(label("wizard-description", "Connect a model provider to start chatting. One key runs chat and swarms.", font(13.0, 400.0, parts::RELAXED), c.muted).align(Align::Center).wrap().mt(rem(0.5)));
    let skip = button::<S>(
        "wizard-skip",
        "I'll choose a provider later",
        Look { fade: true, ..Look::bare() },
        0.0,
        vec![label("wizard-skip-text", "I'll choose a provider later", font(12.5, 400.0, parts::NORMAL), c.muted).group_color(c.txt).single_line()],
        false,
        |s: &mut S, tx: &mut Tx| {
            close(s, false);
            tx.instant();
        },
    );
    let inner = col()
        .key("wizard-inner")
        .w_full()
        .px(rem(1.75))
        .py(rem(2.0))
        .child(header)
        .children(body(s))
        .child(row().key("wizard-footer").w_full().mt(rem(1.5)).justify_center().child(skip));
    let card = parts::card("wizard-card").child(marionette_ui::scroll::scroller::<S>("wizard-scroll", inner));
    let spec = Spec::new(modal::WIZARD, "Let's get you set up with Marionette").backdrop(None).outside_press(false);
    Some(parts::layer("wizard-layer", modal::view::<S>(&spec, card)))
}

fn body<S: ShellHost>(s: &S) -> Vec<El> {
    let c = colors();
    if local_str(s, LOAD) != "done" {
        return vec![label("wizard-loading", "Loading providers…", font(13.0, 400.0, parts::NORMAL), c.muted).align(Align::Center).wrap().w_full().py(rem(2.5))];
    }
    let tiles = tiles_of(s);
    let error = s.shell().local(ERROR).and_then(Value::as_str).map(|e| label("wizard-error", e, font(12.0, 400.0, parts::NORMAL), c.risk).role("alert").wrap());
    if tiles.is_empty() {
        // A failed read of the providers says nothing about the workers.
        if let Some(error) = error {
            return vec![error.align(Align::Center).w_full().py(rem(2.0))];
        }
        return vec![label("wizard-empty", "No provider can run workers yet. Add a key later in Settings > Accounts.", font(13.0, 400.0, parts::NORMAL), c.muted).align(Align::Center).wrap().w_full().py(rem(2.0))];
    }
    let selected = local_str(s, SELECTED).to_owned();
    let grid = el()
        .key("wizard-tiles")
        .role("listbox")
        .label("Model providers")
        .w_full()
        .equal_columns(2)
        .gap(rem(0.5))
        .children(tiles.iter().map(|p| tile::<S>(p, p.name == selected)));
    let copy = providers::copy(&selected);
    let mut blurb = row()
        .key("wizard-blurb-row")
        .w_full()
        .mt(rem(1.25))
        .items_start()
        .justify_between()
        .gap(rem(0.75))
        .child(label("wizard-blurb", copy.blurb, font(12.5, 400.0, parts::RELAXED), c.muted).wrap().grow(1.0).shrink().min_w(0.0).min_h(rem(2.5)));
    if let Some(url) = copy.key_url {
        let look = Look { py: 0.0, ..Look::bare() };
        blurb = blurb.child(
            button::<S>(
                "wizard-get-key",
                "Get a key",
                look,
                rem(0.25),
                vec![label("wizard-get-key-text", "Get a key", font(12.0, 400.0, parts::NORMAL), c.accent).single_line(), icon(&parts::EXTERNAL_LINK, 11.0).color(c.accent)],
                false,
                move |s: &mut S, _tx: &mut Tx| parts::open_url(s, url),
            )
            .pt(rem(0.125)),
        );
    }
    let saving = local_bool(s, SAVING);
    let placeholder = tiles.iter().find(|p| p.name == selected).map(|p| p.env_var.clone()).filter(|e| !e.is_empty()).unwrap_or_else(|| "API key".into());
    let field = Field { key: FIELD.into(), label: "API key".into(), placeholder, size: 13.0, px: rem(0.75), py: rem(0.625), focus_key: FOCUS, secure: true }
        .build(s, saving || selected.is_empty())
        .on_submit(|s: &mut S, _tx: &mut Tx| connect(s));
    let can = !parts::field_text(s, FIELD).is_empty() && !saving && !selected.is_empty();
    let connect_btn = button::<S>(
        "wizard-connect",
        "Connect",
        Look::primary(rem(1.0), rem(0.5)),
        rem(0.375),
        vec![icon(&parts::KEY_ROUND, 14.0).color(c.panel), label("wizard-connect-text", if saving { "Connecting…" } else { "Connect" }, font(13.0, 600.0, parts::NORMAL), c.panel).single_line()],
        !can,
        |s: &mut S, tx: &mut Tx| {
            connect(s);
            tx.instant();
        },
    );
    let form = col()
        .key("wizard-form")
        .w_full()
        .mt(rem(0.75))
        .child(field)
        .children(error.map(|e| e.mt(rem(0.5))))
        .child(row().key("wizard-actions").w_full().mt(rem(0.75)).justify_end().child(connect_btn));
    vec![grid, blurb, form]
}

/// One provider tile (`role="option"`). The active tile has the 3 px accent bar at the right
/// edge of its padding box (`absolute inset-y-0 right-0 w-[3px] rounded-r-lg`): here a flex
/// child after the text, so the text keeps the `px-3` inset.
fn tile<S: ShellHost>(p: &Provider, active: bool) -> El {
    let c = colors();
    let name = p.name.clone();
    let k = format!("wizard-tile-{name}");
    let copy = providers::copy(&name);
    let text_col = col()
        .key(format!("{k}-text"))
        .grow(1.0)
        .min_w(0.0)
        .shrink()
        // A `<button>` centers its content block when the grid row makes it taller.
        .justify_center()
        .py(rem(0.625))
        .pr(if active { rem(0.75) - 3.0 } else { rem(0.75) })
        .child(label(format!("{k}-name"), p.label(), font(13.0, 600.0, parts::TIGHT), c.txt).wrap().pr(rem(0.5)))
        .child(label(format!("{k}-tagline"), copy.tagline, font(11.0, 400.0, parts::SNUG), c.muted).wrap().mt(rem(0.125)).pr(rem(0.5)));
    let mut t = row()
        .key(k.clone())
        .role("option")
        .label(p.label().to_owned())
        .checked(active)
        .w_full()
        .items_stretch()
        .radius(parts::r_lg())
        .fill(if active { c.accent.alpha(0.1) } else { c.panel2 })
        .border(1.0, if active { c.accent } else { c.edge.alpha(0.7) })
        .border_layout()
        .pl(rem(0.75))
        .focusable(true)
        .focus_ring(2.0, -2.0, c.accent)
        .press_on_return()
        .cursor(rune::Cursor::Pointer)
        .on_press(move |s: &mut S, tx: &mut Tx| {
            set(s, SELECTED, json!(name));
            parts::clear_field(s, FIELD);
            set(s, ERROR, Value::Null);
            tx.instant();
        })
        .child(text_col);
    if active {
        let r = parts::r_lg();
        t = t.child(el().key(format!("{k}-bar")).w(3.0).shrink_by(0.0).corners([0.0, r, r, 0.0]).fill(c.accent));
    } else {
        t = t.hover_border(c.edge2).hover_motion(settings::fade(), settings::fade());
    }
    t
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A host that applies `Local` and records the other actions.
    #[derive(Default)]
    struct Fake {
        shell: marionette_ui::Shell,
        field: rune::TextEdit,
        acts: Vec<Action>,
    }

    impl ShellHost for Fake {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                other => self.acts.push(other),
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.field
        }
    }

    fn config_changed(s: &Fake) -> bool {
        s.acts.iter().any(|a| matches!(a, Action::Command(c) if c == "config-changed"))
    }

    /// A second open waits for its own list, and each close clears the typed key.
    #[test]
    fn a_second_open_starts_clean() {
        let mut s = Fake::default();
        let mut tx = Tx::default();
        modal::open(&mut s, modal::WIZARD, None);
        sync(&mut s, &mut tx);
        s.shell.store_get(PROVIDERS.into(), Err("offline".into()));
        sync(&mut s, &mut tx);
        assert_eq!(local_str(&s, LOAD), "done");
        assert!(!local_str(&s, ERROR).is_empty());
        s.field = rune::TextEdit::new("typed-key");
        close(&mut s, false);
        assert_eq!(s.field.text, "");

        modal::open(&mut s, modal::WIZARD, None);
        sync(&mut s, &mut tx);
        assert_eq!((local_str(&s, LOAD), local_str(&s, ERROR)), ("providers", ""));
        s.shell.store_get(PROVIDERS.into(), Ok(json!([{"name": "openrouter"}])));
        sync(&mut s, &mut tx);
        assert_eq!((local_str(&s, LOAD), local_str(&s, ERROR)), ("done", ""));

        // Escape closes the modal first, and the next poll ends the wizard.
        s.field = rune::TextEdit::new("typed-key");
        modal::close(&mut s, true);
        sync(&mut s, &mut tx);
        assert_eq!(s.field.text, "");
    }

    /// A saved key asks the app to read the session config and the diagnostics again. A refused
    /// key does not, and keeps the React error text.
    #[test]
    fn saved_key_sends_config_changed() {
        let mut s = Fake::default();
        set(&mut s, SAVING, json!(true));
        s.shell.posts.insert(PROVIDER_KEY.into(), Ok(json!({"ok": true})));
        assert!(saving(&mut s));
        assert!(config_changed(&s));

        let mut s = Fake::default();
        set(&mut s, SAVING, json!(true));
        s.shell.posts.insert(PROVIDER_KEY.into(), Ok(json!({"ok": false})));
        assert!(saving(&mut s));
        assert!(!config_changed(&s));
        assert_eq!(s.shell.local(ERROR), Some(&json!("Could not save that key.")));
    }
}
