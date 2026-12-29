//! The details of a provider (React `ProviderConfigModal.tsx`, opened by a press on the name of
//! a row). Only the API key is editable. The other fields show the provider and are locked.
//!
//! The modal shows while `settings::POPOVER` is [`ID`], so the overlay Escape closes it first.

use crate::list::KEY;
use crate::parts::{self, Field, clear_field, error_message, field_text};
use crate::presses;
use marionette_ui::settings::{self, POPOVER};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Color, El, Icon, Shadow, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

pub const PROVIDERS: &str = "/api/providers";
/// The popover id of the modal.
pub const ID: &str = "accounts-details";
/// `shell.local` key: the provider name of the modal.
const DETAILS: &str = "accounts.details";
/// `shell.local` key: the error text of the last save.
const ERROR: &str = "details.error";
/// The API key field.
const FIELD: &str = "details.api_key";

/// Lucide `X`.
static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<path d="M18 6 6 18M6 6l12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

fn s_of<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or("")
}

fn provider<'a>(shell: &'a marionette_ui::Shell, name: &str) -> Option<&'a Value> {
    shell.get(PROVIDERS)?.as_array()?.iter().find(|p| s_of(p, "name") == name)
}

/// React `onOpenDetails`: opens the modal when the provider list has the provider.
pub fn open<S: ShellHost>(s: &mut S, name: &str) {
    if provider(s.shell(), name).is_none() {
        return;
    }
    clear_field(s, FIELD);
    s.act(Action::Local(ERROR.into(), Value::Null));
    s.act(Action::Local(DETAILS.into(), json!(name)));
    s.act(Action::Local(POPOVER.into(), json!(ID)));
}

/// Closes the modal. Another popover of the page stays open.
fn close<S: ShellHost>(s: &mut S) {
    if is_shown(s.shell()) {
        s.act(Action::Local(POPOVER.into(), Value::Null));
    }
    s.act(Action::Local(DETAILS.into(), Value::Null));
}

fn is_shown(shell: &marionette_ui::Shell) -> bool {
    shell.local(POPOVER).and_then(Value::as_str) == Some(ID)
}

/// The state of a new mount: closed and empty.
pub fn mount<S: ShellHost>(s: &mut S) {
    close(s);
    s.act(Action::Local(ERROR.into(), Value::Null));
    clear_field(s, FIELD);
}

/// The reply of a save. React closes the modal only after the key is stored, and shows a failure
/// in it. The modal of another provider stays as it is.
pub fn settled<S: ShellHost>(s: &mut S, p: &Value, r: &Result<Value, String>) -> bool {
    let shows = !presses::is_quiet(p) && s.shell().local(DETAILS) == p.get("id");
    match r {
        Ok(_) => {
            if shows {
                close(s);
            }
            // React `saveKey` of `AccountsSettingsPage`: `harness-config-changed`.
            presses::changed(s);
        }
        Err(e) if shows => {
            let e = Some(error_message(e)).filter(|m| !m.is_empty()).unwrap_or_else(|| "Could not save. Try again.".into());
            s.act(Action::Local(ERROR.into(), json!(e)));
        }
        Err(_) => {}
    }
    false
}

/// The changed key: typed and not the mask (React `changedProviderFields`).
fn typed_key<S: ShellHost>(s: &S, masked: &str) -> Option<String> {
    let t = field_text(s, FIELD);
    (!t.is_empty() && t != masked.trim()).then_some(t)
}

fn submit<S: ShellHost>(s: &mut S, name: &str, masked: &str) {
    let Some(key) = typed_key(s, masked) else { return };
    save(s, name, &key);
}

pub fn save<S: ShellHost>(s: &mut S, name: &str, key: &str) {
    s.act(Action::Local(ERROR.into(), Value::Null));
    presses::start(s, json!({ "group": "details", "id": name }), vec![(KEY, json!({ "provider": name, "api_key": key }))]);
}

/// The modal layer, or none while it is closed. `anchor` is the key of an element of the page.
pub fn view<S: ShellHost>(s: &S, anchor: &str) -> Option<El> {
    let shell = s.shell();
    if !is_shown(shell) {
        return None;
    }
    let name = shell.local(DETAILS).and_then(Value::as_str)?.to_owned();
    let info = provider(shell, &name)?.clone();
    // React `savingKey`: one save at a time for the page.
    let busy = !presses::busy_ids(shell, "details").is_empty();
    let error = shell.local(ERROR).and_then(Value::as_str).map(str::to_owned);
    let c = colors();
    let has_key = info["has_key"].as_bool().unwrap_or(false);
    let masked = s_of(&info, "masked").to_owned();
    let display = Some(s_of(&info, "display_name")).filter(|d| !d.is_empty()).unwrap_or(&name).to_owned();
    let title = format!("Configure {display}");

    // React `<label class="block">` with an inline `<span class="text-ui-11">`: the span sits in a
    // line box of the body font (0.8125rem, line-height 1.5), which is taller than the span.
    let label_text = |k: &str, t: &str| {
        row()
            .key(format!("details-{k}-label"))
            .h(rem(0.8125) * 1.5)
            .items_center()
            .child(text(t.to_owned()).font(parts::sans(11.0, 400.0)).color(c.muted).single_line())
    };
    let locked = |k: &'static str, t: &str, v: &str| {
        col().key(format!("details-{k}")).w_full().gap(rem(0.25)).child(label_text(k, t)).child(Field::new(k, t, t).fill(c.panel2).locked(v).build(s, false).w_full())
    };
    let fieldset = |k: &str, legend: &str, fields: Vec<El>| {
        col()
            .key(format!("details-group-{k}"))
            .role("group")
            .label(legend.to_owned())
            .w_full()
            .gap(rem(0.5))
            .child(text(legend.to_uppercase()).key(format!("details-group-{k}-legend")).font(settings::caps(10.0, 500.0, 0.025)).color(c.muted).single_line())
            .children(fields)
    };
    let mut groups: Vec<El> = Vec::new();
    let identity: Vec<El> = [("name", "Provider", name.clone()), ("display_name", "Display name", s_of(&info, "display_name").to_owned())]
        .into_iter()
        .filter(|(_, _, v)| !v.is_empty())
        .map(|(k, t, v)| locked(if k == "name" { "details.name" } else { "details.display_name" }, t, &v))
        .collect();
    if !identity.is_empty() {
        groups.push(fieldset("identity", "Identity", identity));
    }
    let placeholder = if has_key { Some(masked.as_str()).filter(|m| !m.is_empty()).unwrap_or("Retype to replace").to_owned() } else { "API key".to_owned() };
    let (n1, m1) = (name.clone(), masked.clone());
    let key_input = Field::new(FIELD, "API key", placeholder).secure().fill(c.panel2).autofocus().build(s, busy).w_full().on_submit(move |s: &mut S, _tx: &mut Tx| submit(s, &n1, &m1));
    let mut cred = vec![col().key("details-api-key").w_full().gap(rem(0.25)).child(label_text("api_key", "API key")).child(key_input)];
    if has_key {
        cred.push(text("Leave blank to keep the current key. Retype to replace.").key("details-api-key-help").font(parts::sans(10.0, 400.0)).color(c.faint).wrap());
    }
    groups.push(fieldset("credentials", "Credentials", cred));
    let conn: Vec<El> = [("details.base_url", "Base URL", s_of(&info, "base_url")), ("details.api_mode", "API mode", s_of(&info, "api_mode"))]
        .into_iter()
        .filter(|(_, _, v)| !v.is_empty())
        .map(|(k, t, v)| locked(k, t, v))
        .collect();
    if !conn.is_empty() {
        groups.push(fieldset("connection", "Connection", conn));
    }

    let can_submit = typed_key(s, &masked).is_some() && !busy;
    let close_btn = row()
        .key("details-close")
        .role("button")
        .label("Close")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .padding(rem(0.25))
        .radius(settings::radius_md())
        .hover(c.panel2)
        .hover_group_pointer()
        .on_press(|s: &mut S, _tx: &mut Tx| close(s))
        .child(icon(&X, 14.0).color(c.muted).group_color(c.txt));
    let head = row()
        .key("details-head")
        .w_full()
        .items_center()
        .justify_between()
        .px(rem(1.0))
        .py(rem(0.75))
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.4))
        .border_layout()
        .child(text(title.clone()).key("details-title").font(parts::sans(13.0, 600.0)).color(c.txt).single_line())
        .child(close_btn);
    let body = col().key("details-body").w_full().px(rem(1.0)).py(rem(0.75)).gap(rem(1.0)).children(groups);
    let cancel = row()
        .key("details-cancel")
        .role("button")
        .label("Cancel")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .px(rem(0.625))
        .py(rem(0.25))
        .radius(settings::radius())
        .border(1.0, c.edge)
        .border_layout()
        .hover_group_pointer()
        .on_press(|s: &mut S, _tx: &mut Tx| close(s))
        .child(text("Cancel").font(parts::sans(11.0, 400.0)).color(c.muted).group_color(c.txt).single_line());
    let (n2, m2) = (name.clone(), masked.clone());
    let save_label = text("Save").font(parts::sans(11.0, 500.0)).color(c.accent).single_line();
    let mut save = row()
        .key("details-save")
        .role("button")
        .label("Save")
        .focusable(can_submit)
        .disabled(!can_submit)
        .px(rem(0.625))
        .py(rem(0.25))
        .radius(settings::radius())
        .fill(c.accent.alpha(0.15))
        .border(1.0, c.accent.alpha(0.3))
        .border_layout()
        .child(save_label);
    save = if can_submit {
        save.cursor(rune::Cursor::Pointer).hover(c.accent.alpha(0.25)).on_press(move |s: &mut S, _tx: &mut Tx| submit(s, &n2, &m2))
    } else {
        save.opacity(0.3)
    };
    let foot = row()
        .key("details-foot")
        .w_full()
        .items_center()
        .justify_end()
        .gap(rem(0.5))
        .px(rem(1.0))
        .py(rem(0.75))
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.4))
        .border_layout()
        .child(cancel)
        .child(save);
    let (vw, vh) = tokens::viewport();
    let dialog = col()
        .key("details-dialog")
        .role("dialog")
        .label(title)
        .modal(true, |s: &mut S| close(s))
        .w((rem(28.0)).min(vw - 2.0 * rem(1.0)))
        .max_h(vh - 2.0 * rem(1.0))
        .radius(tokens::RADIUS_LG)
        .fill(c.bg)
        .border(1.0, c.edge)
        .border_layout()
        // Tailwind `shadow-xl`: `0 20px 25px -5px`, `0 8px 10px -6px` at 10% black.
        .box_shadow(Shadow { y: 20.0, blur: 25.0, spread: -5.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .box_shadow(Shadow { y: 8.0, blur: 10.0, spread: -6.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .on_press(|_: &mut S| {})
        .child(head)
        .child(body)
        .children(error.map(|e| text(e).key("details-error").role("alert").font(parts::sans(11.0, 400.0)).color(c.risk).wrap().px(rem(1.0)).pb(rem(0.5))))
        .child(foot);
    // The React backdrop (`bg-black/50`) does not paint in the reference: the Settings overlay
    // sits above it. Only the press outside closes.
    Some(
        el().key("details-backdrop")
            .anchored_backdrop(anchor.to_owned())
            .w_full()
            .h_full()
            .padding(rem(1.0))
            .center()
            .on_press(|s: &mut S, _tx: &mut Tx| close(s))
            .child(dialog),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::presses::fake::Fake;

    fn opened(name: &str) -> Fake {
        let mut s = Fake::default();
        s.shell.store_get(PROVIDERS.into(), Ok(json!([{"name": "a"}, {"name": "b"}])));
        open(&mut s, name);
        assert!(is_shown(&s.shell));
        s
    }

    /// A save that works closes the modal and frees the popover, so the next Escape goes to the
    /// overlay.
    #[test]
    fn a_good_save_frees_the_popover() {
        let mut s = opened("a");
        save(&mut s, "a", "good-key");
        assert!(is_shown(&s.shell));
        s.reply(KEY, Ok(json!({})));
        assert!(s.shell.local[POPOVER].is_null());
        assert!(s.shell.local[DETAILS].is_null());
        assert_eq!(s.commands, ["config-changed"]);
    }

    /// A failed save keeps the modal and its key.
    #[test]
    fn a_failed_save_shows_its_error() {
        let mut s = opened("a");
        parts::set_field(&mut s, FIELD, "bad-key");
        submit(&mut s, "a", "");
        s.reply(KEY, Err("/api/providers/key: HTTP 400: bad key".into()));
        assert!(is_shown(&s.shell));
        assert_eq!(s.shell.local[ERROR], json!("bad key"));
        assert_eq!(s.typed(FIELD), "bad-key");
        assert!(s.commands.is_empty());
    }

    /// The reply of a save does not close the details of another provider.
    #[test]
    fn a_late_reply_keeps_another_modal() {
        let mut s = opened("a");
        save(&mut s, "a", "good-key");
        close(&mut s);
        open(&mut s, "b");
        s.reply(KEY, Ok(json!({})));
        assert!(is_shown(&s.shell));
        assert_eq!(s.shell.local[DETAILS], json!("b"));
    }
}
