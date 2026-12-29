//! The Device access group (React `components/DeviceAccess.tsx` with `lib/deviceAccess.ts`).
//!
//! React keeps its state in the component: the endpoint, the device list, the draft of an
//! enrollment, the one-time credential. Here the draft and the local list changes are in
//! `shell.local`, and the reply of a post is in `shell.posted`. [`State::read`] applies a post
//! that came back to the stored state with no change of it, so the view draws the result at
//! once. The next handler stores that result ([`settle`]).

use marionette_ui::settings::{self, ButtonKind, Row};
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, Tx, col, el, row, text};
use serde_json::{Value, json};

use crate::{font, focus_reveal, mono_font, radius};

/// `settings::button` with the focus ring of the React app (`index.css`): `outline: 2px solid
/// accent; outline-offset: -2px` while the button has keyboard focus.
fn button<S: ShellHost>(key: &str, label: &str, kind: ButtonKind, disabled: bool, on_press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    // A web `<button>` presses on Return as on Space. Rune sends Return to the default button.
    settings::button::<S>(key, label, kind, disabled, on_press).focus_ring(2.0, -2.0, colors().accent).press_on_return()
}

/// `GET /api/endpoint` (`DeviceAccessClient.connect`).
pub const ENDPOINT: &str = "/api/endpoint";
/// `GET /api/devices` (`DeviceAccessClient.list`).
pub const DEVICES: &str = "/api/devices";
/// `POST /api/devices/enroll` (`DeviceAccessClient.enroll`).
const ENROLL: &str = "/api/devices/enroll";

/// `shell.local` keys.
const STORE: &str = "safety.devices";
/// The text fields.
const LABEL: &str = "safety.devices.label";
const SESSION: &str = "safety.devices.session";
const LABEL_FOCUS: &str = "safety.devices.label_focus";
const SESSION_FOCUS: &str = "safety.devices.session_focus";

/// Element keys that a handler focuses.
const REFRESH_KEY: &str = "safety-devices-refresh";
const SHOW_KEY: &str = "safety-devices-show";
const LABEL_KEY: &str = "safety-devices-label";

const LOAD_ERROR: &str = "Could not load device access. Leave this page and open it again to reconnect.";
const COPIED: &str = "Copied. Keep it in a private place.";
const COPY_FAILED: &str = "Copy is not available. Click Show credential and copy it by hand.";
const REFRESH_ERROR: &str = "Could not refresh devices. If the backend changed, leave this page and open it again.";
const ENROLL_ERROR: &str = "Enrollment outcome is unknown. Refresh the list before you try again. If the one-time credential did not arrive, revoke the new device.";
const REVOKE_ERROR: &str = "Marionette could not confirm the revocation. Refresh the list. If the device is still active, revoke it again.";

/// React `grantLabels`.
fn grant_label(op: &str) -> &'static str {
    match op {
        "endpoint.read" => "Endpoint metadata",
        "session.read" => "Session metadata",
        _ => "Retained content/events",
    }
}

fn revoke_path(id: &str) -> String {
    format!("/api/devices/{}/revoke", encode(id))
}

#[cfg(test)]
pub(crate) fn encode_for_test(s: &str) -> String {
    encode(s)
}

/// `encodeURIComponent`.
fn encode(s: &str) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || b"-_.!~*'()".contains(&b) {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

/// The state of a new mount: an empty form, no error and no credential. A reply of the last mount
/// shows nowhere.
pub(crate) fn mount<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(STORE.into(), Value::Null));
    s.act(Action::ForgetPost(ENROLL.into()));
    *s.field_mut(LABEL) = rune::TextEdit::new("");
    *s.field_mut(SESSION) = rune::TextEdit::new("");
}

/// The stored state: React's `useState` values.
#[derive(Clone, Debug, Default, PartialEq)]
struct Store {
    /// Devices that this page enrolled (React appends them to its list).
    added: Vec<Value>,
    /// Ids that this page revoked, with the revision after the revoke.
    revoked: Vec<String>,
    grants: Vec<Value>,
    secret: Option<Value>,
    shown: bool,
    copy_status: String,
    uncertain: bool,
    error: String,
    /// The list error that a Refresh shows (a later list fetch failed).
    refreshed: bool,
    /// The post in flight or back: `{"kind": "enroll"|"revoke", ...}`.
    op: Option<Value>,
    /// The enrollment form was sent and worked: the fields show empty until the next edit.
    cleared: bool,
}

impl Store {
    fn load(shell: &marionette_ui::Shell) -> Self {
        let v = shell.local(STORE).cloned().unwrap_or(Value::Null);
        let list = |k: &str| v.get(k).and_then(Value::as_array).cloned().unwrap_or_default();
        Self {
            added: list("added"),
            revoked: list("revoked").iter().filter_map(|x| x.as_str().map(str::to_owned)).collect(),
            grants: list("grants"),
            secret: v.get("secret").filter(|x| x.is_object()).cloned(),
            shown: v["shown"].as_bool().unwrap_or(false),
            copy_status: v["copy_status"].as_str().unwrap_or("").to_owned(),
            uncertain: v["uncertain"].as_bool().unwrap_or(false),
            error: v["error"].as_str().unwrap_or("").to_owned(),
            refreshed: v["refreshed"].as_bool().unwrap_or(false),
            op: v.get("op").filter(|x| x.is_object()).cloned(),
            cleared: v["cleared"].as_bool().unwrap_or(false),
        }
    }

    fn to_value(&self) -> Value {
        json!({
            "added": self.added,
            "revoked": self.revoked,
            "grants": self.grants,
            "secret": self.secret,
            "shown": self.shown,
            "copy_status": self.copy_status,
            "uncertain": self.uncertain,
            "error": self.error,
            "refreshed": self.refreshed,
            "op": self.op,
            "cleared": self.cleared,
        })
    }

    /// Applies the reply of the post in `op` when it came back. Returns the path to forget.
    fn apply(&mut self, shell: &marionette_ui::Shell) -> Option<String> {
        let op = self.op.clone()?;
        let path = op["path"].as_str()?.to_owned();
        let reply = shell.posted(&path)?;
        let ok = matches!(reply, Ok(v) if v["ok"] == true);
        match op["kind"].as_str() {
            Some("enroll") => {
                let cred = reply.as_ref().ok().filter(|v| v["device_id"].is_string() && v["credential"].as_str().is_some_and(|c| !c.is_empty()));
                match (ok, cred) {
                    (true, Some(v)) => {
                        let id = v["device_id"].clone();
                        self.secret = Some(json!({ "device_id": id, "credential": v["credential"] }));
                        self.shown = false;
                        self.copy_status.clear();
                        self.added.push(json!({
                            "device_id": id,
                            "label": op["label"],
                            "grants": op["grants"],
                            "created_at": shell.now,
                            "revoked_at": null,
                            "grants_revision": 1,
                        }));
                        self.grants.clear();
                        self.cleared = true;
                    }
                    _ => {
                        self.uncertain = true;
                        self.error = ENROLL_ERROR.into();
                    }
                }
            }
            Some("revoke") => {
                let id = op["id"].as_str().unwrap_or("").to_owned();
                if ok {
                    if !self.revoked.contains(&id) {
                        self.revoked.push(id.clone());
                    }
                    if self.secret.as_ref().is_some_and(|s| s["device_id"] == id.as_str()) {
                        self.secret = None;
                        self.shown = false;
                        self.copy_status.clear();
                    }
                } else {
                    self.error = REVOKE_ERROR.into();
                }
            }
            _ => {}
        }
        self.op = None;
        Some(path)
    }
}

/// The state that the view draws: the stored state with a finished post applied.
pub(crate) struct State {
    store: Store,
    endpoint: Option<(String, String, bool)>,
    pub(crate) devices: Vec<Value>,
    busy: bool,
    error: String,
    /// A revoke reply that came back and is not stored yet: the device id, and true when it
    /// worked.
    revoked: Option<(String, bool)>,
}

impl State {
    pub(crate) fn read(shell: &marionette_ui::Shell) -> Self {
        let mut store = Store::load(shell);
        let op = store.op.clone().unwrap_or(Value::Null);
        let revoked = store.apply(shell).and_then(|path| {
            let id = op["id"].as_str().unwrap_or("").to_owned();
            (op["kind"] == "revoke").then(|| (id, matches!(shell.posted(&path), Some(Ok(v)) if v["ok"] == true)))
        });
        let mut error = store.error.clone();
        let busy_post = store.op.as_ref().and_then(|op| op["path"].as_str()).is_some_and(|p| shell.is_posting(p));
        let endpoint = match (shell.get(ENDPOINT), shell.get_error(ENDPOINT)) {
            (_, Some(_)) => None,
            (Some(v), None) => parse_endpoint(v),
            (None, None) => None,
        };
        let endpoint_failed = shell.get_error(ENDPOINT).is_some() || (shell.get(ENDPOINT).is_some() && endpoint.is_none());
        let mut loading = !endpoint_failed && endpoint.is_none();
        let mut devices = Vec::new();
        if endpoint_failed && error.is_empty() {
            error = LOAD_ERROR.into();
        }
        if let Some((_, _, true)) = &endpoint {
            match (shell.get(DEVICES), shell.get_error(DEVICES)) {
                (last, Some(_)) => {
                    devices = last.and_then(parse_devices).unwrap_or_default();
                    if error.is_empty() {
                        error = if store.refreshed { REFRESH_ERROR } else { LOAD_ERROR }.into();
                    }
                }
                (Some(v), None) => match parse_devices(v) {
                    Some(list) => devices = list,
                    None if error.is_empty() => error = if store.refreshed { REFRESH_ERROR } else { LOAD_ERROR }.into(),
                    None => {}
                },
                (None, None) => loading = true,
            }
        }
        // The devices that this page enrolled and revoked.
        for d in &store.added {
            if !devices.iter().any(|x| x["device_id"] == d["device_id"]) {
                devices.push(d.clone());
            }
        }
        for d in &mut devices {
            let id = d["device_id"].as_str().unwrap_or("").to_owned();
            if store.revoked.contains(&id) && d["revoked_at"].is_null() {
                d["revoked_at"] = json!(shell.now);
                d["grants_revision"] = json!(d["grants_revision"].as_f64().unwrap_or(0.0) + 1.0);
            }
        }
        Self { store, endpoint, devices, busy: busy_post || loading, error, revoked }
    }
}

/// `DeviceAccessClient.connect`: the reply must name protocol 1, an endpoint, a boot and the
/// fence capability.
fn parse_endpoint(v: &Value) -> Option<(String, String, bool)> {
    let id = v["endpoint_id"].as_str().filter(|s| !s.is_empty())?;
    let boot = v["boot_id"].as_str().filter(|s| !s.is_empty())?;
    let caps = v["capabilities"].as_array()?;
    if v["ok"] != true || v["protocol_version"] != 1 || !caps.iter().any(|c| c == "endpoint_fence_v1") {
        return None;
    }
    Some((id.to_owned(), boot.to_owned(), v["device_auth"] == "bounded_read_v1"))
}

/// `DeviceAccessClient.list` with `isDevice` on each row.
fn parse_devices(v: &Value) -> Option<Vec<Value>> {
    if v["ok"] != true {
        return None;
    }
    let list = v["devices"].as_array()?;
    let grant_ok = |g: &Value| ["endpoint.read", "session.read", "session.events.read"].contains(&g["operation"].as_str().unwrap_or("")) && g["resource_id"].is_string();
    let ok = list.iter().all(|d| {
        d["device_id"].is_string()
            && d["label"].is_string()
            && d["created_at"].is_number()
            && (d["revoked_at"].is_null() || d["revoked_at"].is_number())
            && d["grants_revision"].is_number()
            && d["grants"].as_array().is_some_and(|g| g.iter().all(grant_ok))
    });
    ok.then(|| list.clone())
}

/// Stores the result of a post that came back, and runs `f` on the stored state.
fn update<S: ShellHost>(s: &mut S, f: impl FnOnce(&mut S, &mut Store)) {
    let mut store = Store::load(s.shell());
    if let Some(path) = store.apply(s.shell()) {
        s.act(Action::ForgetPost(path));
    }
    if store.cleared {
        *s.field_mut(LABEL) = rune::TextEdit::new("");
        *s.field_mut(SESSION) = rune::TextEdit::new("");
        store.cleared = false;
    }
    f(s, &mut store);
    s.act(Action::Local(STORE.into(), store.to_value()));
}

/// Stores a finished post with no other change (before an edit of a field).
fn settle<S: ShellHost>(s: &mut S) {
    let store = Store::load(s.shell());
    let mut next = store.clone();
    let done = next.apply(s.shell()).is_some();
    if done || store.cleared {
        update(s, |_, _| {});
    }
}

fn field_text<S: ShellHost>(s: &S, key: &str, cleared: bool) -> String {
    if cleared { String::new() } else { s.field(key).map(|f| f.text.to_string()).unwrap_or_default() }
}

fn has_grant(grants: &[Value], op: &str, id: &str) -> bool {
    grants.iter().any(|g| g["operation"] == op && g["resource_id"] == id)
}

/// React `toggle`.
fn toggle<S: ShellHost>(s: &mut S, op: &str, id: &str) {
    let (op, id) = (op.to_owned(), id.to_owned());
    update(s, move |_, st| {
        if has_grant(&st.grants, &op, &id) {
            st.grants.retain(|g| g["operation"] != op.as_str() || g["resource_id"] != id.as_str());
        } else {
            st.grants.push(json!({ "operation": op, "resource_id": id }));
        }
    });
}

/// React `enroll`: the post, then the credential (or the unknown outcome).
fn enroll<S: ShellHost>(s: &mut S, tx: &mut Tx) {
    let state = State::read(s.shell());
    let label = field_text(s, LABEL, state.store.cleared);
    let n = state.store.grants.len();
    if state.busy || label.trim().is_empty() || label.chars().count() > 100 || !(1..=64).contains(&n) {
        return;
    }
    let grants = state.store.grants.clone();
    update(s, |s, st| {
        st.error.clear();
        st.op = Some(json!({ "kind": "enroll", "path": ENROLL, "label": label, "grants": grants }));
        s.act(Action::ForgetPost(ENROLL.into()));
        s.act(Action::Post { path: ENROLL.into(), body: json!({ "label": label, "grants": grants }) });
    });
    tx.focus_when_shown(SHOW_KEY, tx.focus_visible());
}

/// React `revoke`.
fn revoke<S: ShellHost>(s: &mut S, id: &str) {
    if State::read(s.shell()).busy {
        return;
    }
    let path = revoke_path(id);
    let id = id.to_owned();
    update(s, |s, st| {
        st.error.clear();
        st.op = Some(json!({ "kind": "revoke", "path": path, "id": id }));
        s.act(Action::ForgetPost(path.clone()));
        s.act(Action::Post { path, body: json!({}) });
    });
}

/// React `returnToRefresh`: after a revoke that worked, the focus goes to Refresh. After a
/// failed one, Chrome puts the focus on the body with no ring, and Tab goes on after the Revoke
/// button. Rune keeps it on that button with no ring (a blur in the modal gives it to the close
/// button). Then stores the reply.
fn revoke_done<S: ShellHost>(id: String, ok: bool) -> El {
    el().key("safety-revoke-done").on_mount(move |s: &mut S, tx: &mut Tx| {
        if ok {
            tx.focus(REFRESH_KEY, tx.focus_visible());
        } else {
            tx.focus(format!("safety-device-{id}-revoke"), false);
        }
        update(s, |_, _| {});
    })
}

/// React `refresh`. The local changes stay: a read that fails gives a list without them.
fn refresh<S: ShellHost>(s: &mut S) {
    if State::read(s.shell()).busy {
        return;
    }
    update(s, |s, st| {
        st.error.clear();
        st.refreshed = true;
        s.act(Action::Refresh(DEVICES.into()));
    });
}

/// A `text-ui-10` line.
fn small(key: &str, words: &str, color: rune::Color) -> El {
    text(words.to_owned()).key(key.to_owned()).font(font(10.0, 400.0)).color(color).wrap()
}

/// The group.
pub fn group<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let st = State::read(s.shell());
    let enabled = matches!(st.endpoint, Some((_, _, true)));
    let active = st.devices.iter().filter(|d| d["revoked_at"].is_null()).count();

    let mut head = Row::new("safety-devices-enrolled", "Enrolled devices");
    if let Some((id, boot, _)) = &st.endpoint {
        head = head.description(&format!("Endpoint {id}, boot {boot}"));
    }
    if st.busy {
        head = head.state("Loading...");
    } else if enabled {
        head = head.state(&format!("{active} active"));
    } else if st.endpoint.is_some() {
        head = head.state("Not available");
    }
    if enabled {
        head = head.control(
            button::<S>(REFRESH_KEY, "Refresh devices", ButtonKind::Quiet, st.busy, |s: &mut S, _tx: &mut Tx| refresh(s))
                .on_focus_change(focus_reveal::<S>(REFRESH_KEY)),
        );
    }
    // React renders the child `div` for any list of children, so the `mt-1.5` box is there even
    // when no line shows.
    let mut lines = Vec::new();
    if let Some((id, ok)) = st.revoked.clone() {
        lines.push(revoke_done::<S>(id, ok));
    }
    if !st.error.is_empty() {
        lines.push(small("safety-devices-error", &st.error, c.risk));
    }
    if st.endpoint.is_some() && !enabled {
        lines.push(small(
            "safety-devices-unsupported",
            "Device access is disabled or unsupported on this platform. No enrollment or access changes are available.",
            c.faint,
        ));
    }
    if enabled && st.devices.is_empty() && !st.busy && s.shell().get_error(DEVICES).is_none() {
        lines.push(small("safety-devices-none", "No devices enrolled.", c.faint));
    }
    let mut rows = vec![head.child(col().key("safety-devices-lines").w_full().children(lines)).build()];

    if enabled {
        for d in &st.devices {
            rows.push(device_row::<S>(d, st.busy));
        }
        rows.push(enroll_row(s, &st));
    }

    settings::group(
        "device-access",
        Some("Device access"),
        Some("Give a device read-only access to the data that you choose on this computer. A device cannot run commands, read files, or control a session."),
        rows,
    )
}

/// One enrolled device.
fn device_row<S: ShellHost>(d: &Value, busy: bool) -> El {
    let c = colors();
    let id = d["device_id"].as_str().unwrap_or("").to_owned();
    let label = d["label"].as_str().unwrap_or("").to_owned();
    let key = format!("safety-device-{id}");
    let revoked = !d["revoked_at"].is_null();
    let line = |k: String, words: String| text(words).key(k).font(font(11.0, 400.0)).color(c.faint).wrap();
    let mut desc = col().key(format!("{key}-description")).w_full().child(line(format!("{key}-id"), format!("Device ID: {id}")));
    for (i, g) in d["grants"].as_array().into_iter().flatten().enumerate() {
        let op = g["operation"].as_str().unwrap_or("");
        let res = g["resource_id"].as_str().unwrap_or("");
        desc = desc.child(line(format!("{key}-grant-{i}"), format!("{}: {res}", grant_label(op))));
    }
    let revision = d["grants_revision"].as_f64().unwrap_or(0.0);
    desc = desc.child(line(format!("{key}-revision"), format!("Grant revision: {revision}")));
    let button_key = format!("{key}-revoke");
    let reveal_key = button_key.clone();
    let press_id = id.clone();
    // While a post runs, the button looks disabled but keeps the focus (`revoke` ignores the
    // press). A disabled control in Rune hands its focus to the next one, and React leaves no
    // control focused after a failed revoke (`revoke_done`).
    let button = button::<S>(&button_key, if revoked { "Revoked" } else { "Revoke" }, ButtonKind::Quiet, revoked, move |s: &mut S, _tx: &mut Tx| {
        revoke(s, &press_id)
    })
    .label(format!("Revoke {label}"));
    let button = if busy && !revoked { button.opacity(0.3) } else { button }.on_focus_change(focus_reveal::<S>(&reveal_key));
    Row::new(&key, &label).description_el(desc).state(if revoked { "Revoked" } else { "Active" }).control(button).build()
}

/// A text field of the enrollment form: `flex-1 bg-panel border border-edge rounded px-2 py-0.5
/// text-ui-11 text-txt focus:border-accent`.
fn form_field<S: ShellHost>(s: &S, key: &'static str, field: &'static str, focus: &'static str, label: &str, max: usize, cleared: bool, disabled: bool) -> El {
    let c = colors();
    let edit = if cleared { rune::TextEdit::new("") } else { s.field(field).cloned().unwrap_or_default() };
    let focused = s.shell().local(focus).and_then(Value::as_bool).unwrap_or(false);
    let style = font(11.0, 400.0);
    let input = rune::text_input(&edit, style)
        .key(key)
        .label(label.to_owned())
        .single_line()
        .spellcheck(false)
        .max_len(max)
        .grow(1.0)
        .min_w(0.0)
        .px(rem(0.5))
        .py(rem(0.125))
        .radius(radius())
        .fill(c.panel)
        .border(1.0, if focused && !disabled { c.accent } else { c.edge })
        .border_layout()
        .color(c.txt)
        .caret(c.txt, c.shell_selection)
        // Chrome selects the text of a field that Tab focuses.
        .select_all_on_focus(true)
        .no_focus_ring();
    if disabled {
        if !focused {
            return input.disabled(true).focusable(false);
        }
        // Chrome: a focused field in a fieldset that becomes disabled goes to the body. It
        // keeps its selection and shows no caret, and no other control takes a ring. Rune
        // moves the focus of a disabled field to the first control of the modal, so the
        // field keeps the focus here with no edit and no caret.
        return input
            .read_only(true)
            // The selection of a field that is not focused, measured in the React reference.
            .caret(rune::Color::TRANSPARENT, marionette_ui::tokens::hex("#375475"))
            .on_focus_change(move |s: &mut S, on: bool, _tx: &mut Tx| s.act(Action::Local(focus.into(), json!(on))))
            // In Chrome the page body has the focus, so Home and End scroll the page.
            .on_key(|_s: &mut S, k: &rune::KeyEvent, tx: &mut Tx| match k.key {
                rune::Key::End => {
                    tx.scroll_to_bottom_instant(crate::CONTENT);
                    true
                }
                rune::Key::Home => {
                    tx.scroll_to(crate::CONTENT, 0.0, 0.0);
                    true
                }
                _ => false,
            });
    }
    input
        .on_edit(move |s: &mut S| {
            settle(s);
            s.field_mut(field)
        })
        .on_submit(|s: &mut S, tx: &mut Tx| enroll(s, tx))
        .on_focus_change(move |s: &mut S, on: bool, tx: &mut Tx| {
            s.act(Action::Local(focus.into(), json!(on)));
            if on {
                crate::reveal::<S>(tx, key);
            }
        })
}

/// A native checkbox of Chrome in the dark color scheme of the app: 13 px. Tailwind preflight
/// sets its margin to 0. Colors measured in the React reference: checked `#99c8ff` with a
/// `#3b3b3b` mark (`#757575` fill while disabled), unchecked `#3b3b3b` with a 1 px `#858585`
/// border (`#626262` while disabled).
fn checkbox<S: ShellHost>(key: &'static str, checked: bool, disabled: bool, on: impl Fn(&mut S) + 'static) -> El {
    let dark = marionette_ui::tokens::hex("#3b3b3b");
    let fill = match (checked, disabled) {
        (true, false) => marionette_ui::tokens::hex("#99c8ff"),
        (true, true) => marionette_ui::tokens::hex("#757575"),
        (false, _) => dark,
    };
    let edge = marionette_ui::tokens::hex(if disabled { "#626262" } else { "#858585" });
    let mut b = el()
        .key(key)
        .role("checkbox")
        .label("Read endpoint metadata")
        .checked(checked)
        .w(13.0)
        .h(13.0)
        .radius(2.0)
        .fill(fill)
        .focusable(!disabled)
        .disabled(disabled);
    if checked {
        b = b.child(rune::icon(&CHECK, 13.0).color(dark));
    } else {
        b = b.border(1.0, edge);
    }
    if disabled {
        return b;
    }
    b.cursor(rune::Cursor::Default).on_press(move |s: &mut S, _tx: &mut Tx| on(s)).on_focus_change(focus_reveal::<S>(key))
}

static CHECK: rune::Icon = rune::Icon {
    name: "safety-checkbox-check",
    view: 13.0,
    body: r#"<path d="M3.2 6.8 5.4 9 9.9 4.3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The enrollment row: the one-time credential, the form, the unknown outcome text.
fn enroll_row<S: ShellHost>(s: &S, st: &State) -> El {
    let c = colors();
    let store = &st.store;
    let endpoint_id = st.endpoint.as_ref().map(|e| e.0.clone()).unwrap_or_default();
    let disabled = st.busy || store.secret.is_some() || store.uncertain;
    let label = field_text(s, LABEL, store.cleared);
    let session = field_text(s, SESSION, store.cleared);
    let n = store.grants.len();
    let muted = |k: &str, w: &str| text(w.to_owned()).key(k.to_owned()).font(font(11.0, 400.0)).color(c.muted).wrap();

    let mut body = col().key("safety-enroll-body").w_full().gap(rem(0.5));
    if let Some(secret) = &store.secret {
        let id = secret["device_id"].as_str().unwrap_or("").to_owned();
        let cred = secret["credential"].as_str().unwrap_or("").to_owned();
        let shown = store.shown;
        let lead = text(format!("Device enrolled: {id}. This credential shows only now. Dismiss it or close Settings, and it is gone from this page."))
            .key("safety-cred-text")
            .font(font(11.0, 400.0))
            .color(c.txt)
            .wrap();
        let copy_text = cred.clone();
        let buttons = row()
            .key("safety-cred-buttons")
            .w_full()
            .flex_wrap()
            .gap(rem(0.75))
            .child(
                button::<S>(SHOW_KEY, if shown { "Hide credential" } else { "Show credential" }, ButtonKind::Primary, false, |s: &mut S, tx: &mut Tx| {
                    // Chrome keeps the scroll offset when the credential line shows. A Rune
                    // reveal that reached the scroll end pins the view to the bottom, and the
                    // new line then pushes the page up. Keep the button where it is.
                    tx.keep_on_screen(SHOW_KEY);
                    update(s, |_, st| st.shown = !st.shown)
                })
                .on_focus_change(focus_reveal::<S>(SHOW_KEY)),
            )
            .child(
                button::<S>("safety-cred-copy", "Copy credential", ButtonKind::Quiet, false, move |_s: &mut S, tx: &mut Tx| {
                    // React waits for `navigator.clipboard.writeText` and shows the fallback text
                    // when the write fails.
                    tx.copy_then(copy_text.clone(), |s: &mut S, res, _tx: &mut Tx| {
                        update(s, |_, st| {
                            if st.secret.is_some() {
                                st.copy_status = if res.is_ok() { COPIED } else { COPY_FAILED }.into();
                            }
                        })
                    });
                })
                .on_focus_change(focus_reveal::<S>("safety-cred-copy")),
            )
            .child(
                button::<S>("safety-cred-dismiss", "Dismiss credential", ButtonKind::Quiet, false, |s: &mut S, tx: &mut Tx| {
                    update(s, |_, st| {
                        st.secret = None;
                        st.shown = false;
                        st.copy_status.clear();
                    });
                    // React: the label field takes the focus when the credential goes.
                    tx.focus_when_shown(LABEL_KEY, tx.focus_visible());
                })
                .on_focus_change(focus_reveal::<S>("safety-cred-dismiss")),
            );
        let mut panel = col()
            .key("safety-cred")
            .role("group")
            .label("One-time credential")
            .w_full()
            .gap(rem(0.5))
            .padding(rem(0.625) + 1.0)
            .radius(settings::radius_md())
            .border(1.0, c.warn.alpha(0.6))
            .child(lead)
            .child(buttons);
        if shown {
            panel = panel.child(text(cred).key("safety-cred-value").font(mono_font(11.0)).color(c.txt).wrap().selectable(true));
        }
        if !store.copy_status.is_empty() {
            panel = panel.child(muted("safety-cred-status", &store.copy_status));
        }
        body = body.child(panel);
    }

    // The form.
    let label_row = row()
        .key("safety-enroll-label-row")
        .w_full()
        .items_center()
        .gap(rem(0.5))
        .child(muted("safety-enroll-label-text", "Device label"))
        .child(form_field(s, LABEL_KEY, LABEL, LABEL_FOCUS, "Device label", 100, store.cleared, disabled));
    let checked = has_grant(&store.grants, "endpoint.read", &endpoint_id);
    let ep = endpoint_id.clone();
    let toggle_ep = move |s: &mut S| toggle(s, "endpoint.read", &ep);
    let ep2 = endpoint_id.clone();
    let mut check_row = row()
        .key("safety-enroll-endpoint")
        .w_full()
        .items_center()
        .gap(rem(0.5))
        .child(checkbox::<S>("safety-enroll-endpoint-box", checked, disabled, toggle_ep))
        .child(muted("safety-enroll-endpoint-text", "Read endpoint metadata"));
    if !disabled {
        check_row = check_row.on_press(move |s: &mut S, _tx: &mut Tx| toggle(s, "endpoint.read", &ep2));
    }
    let session_row = row()
        .key("safety-enroll-session-row")
        .w_full()
        .items_center()
        .gap(rem(0.5))
        .child(muted("safety-enroll-session-text", "Exact session ID"))
        .child(form_field(s, "safety-devices-session", SESSION, SESSION_FOCUS, "Exact session ID", 200, store.cleared, disabled));
    let help = small(
        "safety-enroll-help",
        "Session metadata includes the title and the workspace. Retained content and events can include prompts, replies, and tool output. Events are saved copies, not a live stream. Each permission applies only to the exact session ID that you add.",
        c.faint,
    );
    let add_off = disabled || session.trim().is_empty() || session != session.trim() || n >= 64;
    let add = |key: &'static str, words: &'static str, op: &'static str| {
        let sess = session.clone();
        button::<S>(key, words, ButtonKind::Quiet, add_off, move |s: &mut S, _tx: &mut Tx| {
            let grants = Store::load(s.shell()).grants;
            if !has_grant(&grants, op, &sess) {
                toggle(s, op, &sess);
            }
        })
        .on_focus_change(focus_reveal::<S>(key))
    };
    let adds = row()
        .key("safety-enroll-adds")
        .w_full()
        .flex_wrap()
        .gap(rem(0.75))
        .child(add("safety-enroll-add-session", "Add session metadata", "session.read"))
        .child(add("safety-enroll-add-events", "Add retained content/events", "session.events.read"));
    let mut list = col().key("safety-enroll-grants").w_full().gap(rem(0.25));
    for (i, g) in store.grants.iter().enumerate() {
        let op = g["operation"].as_str().unwrap_or("").to_owned();
        let res = g["resource_id"].as_str().unwrap_or("").to_owned();
        let words = format!("{}: {res}", grant_label(&op));
        let key = format!("safety-enroll-grant-{i}");
        let bkey = format!("{key}-remove");
        let (o, r) = (op.clone(), res.clone());
        list = list.child(
            row()
                .key(key.clone())
                .w_full()
                .items_center()
                .gap(rem(0.5))
                .child(text(words).key(format!("{key}-text")).font(font(11.0, 400.0)).color(c.muted).wrap().shrink())
                .child(
                    button::<S>(&bkey, "Remove", ButtonKind::Quiet, disabled, move |s: &mut S, _tx: &mut Tx| toggle(s, &o, &r))
                        .label(format!("Remove {} for {res}", grant_label(&op)))
                        .on_focus_change(focus_reveal::<S>(&bkey)),
                ),
        );
    }
    let submit_off = disabled || label.trim().is_empty() || n == 0 || n > 64;
    let submit = button::<S>("safety-enroll-submit", "Enroll device", ButtonKind::Primary, submit_off, |s: &mut S, tx: &mut Tx| enroll(s, tx))
        .on_focus_change(focus_reveal::<S>("safety-enroll-submit"));
    let form = col()
        .key("safety-enroll-form")
        .w_full()
        .gap(rem(0.5))
        .child(label_row)
        .child(check_row)
        .child(session_row)
        .child(help)
        .child(adds)
        .child(list)
        .child(row().key("safety-enroll-submit-row").child(submit));
    body = body.child(form);
    if store.uncertain {
        body = body.child(muted(
            "safety-enroll-uncertain",
            "Look at the refreshed list and revoke each device that you do not want. Then leave this page and open it again to start a new enrollment. Your draft stays here until then.",
        ));
    }

    Row::new("safety-devices-enroll", "Enroll a device")
        .description("The device gets a one-time credential. It can read only the items that you add here.")
        .child(body)
        .build()
}
