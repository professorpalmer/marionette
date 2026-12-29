//! The first-run onboarding overlay (React `components/OnboardingOverlay.tsx`, with
//! `lib/onboardingProviders.ts` and `state/onboardingStore.ts`).
//!
//! An overlay slot of the app (`apps/desktop`, cargo feature `onboarding`). Its modal id is
//! `marionette_ui::modal::ONBOARDING`.
//!
//! - The first-run gate (React `App.tsx`): once at start, when the storage does not say that the
//!   first run is handled (`pmharness.onboarding.configured`, `.firstRunSkipped`,
//!   `pmharness.wizardSeen`), the part reads `GET /api/providers`. A provider with a key marks
//!   the first run configured. Else the overlay opens.
//! - On demand: any part opens the modal `ONBOARDING` (`modal::open_from`). The part sees the
//!   open modal in [`sync`] and loads. A parity state asks for it with the storage key
//!   `parity.onboarding` = `"1"` (React: the `harness-open-onboarding` event).
//! - Each close that is not a connect (Escape, "I'll choose a provider later", a page of
//!   Settings) marks the first run skipped. A connect marks it configured. A close with no opener
//!   gives the focus to the composer (React `finalFocus`).

mod parts;
mod providers;

use marionette_ui::modal::{self, Spec};
use marionette_ui::tokens::{colors, rem, this_machine};
use marionette_ui::{Action, ShellHost, settings, shell};
use parts::{Field, Look, button, font, label};
use providers::{Detection, OAuthKind, Provider};
use rune::{Align, Color, El, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The `GET` paths that this part reads. The part reads `/api/providers` and
/// `/api/local-models` only when it needs them (`Action::Refresh`), so a state of another part
/// makes no request for them.
pub const WANTS: &[&str] = &[];

const PROVIDERS: &str = "/api/providers";
const LOCAL_MODELS: &str = "/api/local-models";
const CLAUDE_CLI: &str = "/api/auth/claude-cli/status";
const PROVIDER_KEY: &str = "/api/providers/key";
const OAUTH_START: &str = "/api/auth/oauth/start";
const OAUTH_POLL: &str = "/api/auth/oauth/poll";
const OAUTH_COMPLETE: &str = "/api/auth/oauth/complete";
const OAUTH_CANCEL: &str = "/api/auth/oauth/cancel";

/// The parity storage key that opens the overlay on demand.
pub const PARITY_OPEN: &str = "parity.onboarding";

// `shell.local` keys.
const GATE: &str = "onboarding.gate";
const SHOWN: &str = "onboarding.shown";
const OPENER: &str = "onboarding.opener";
const LOAD: &str = "onboarding.load";
/// "1" after the skip button showed the focus during the load (`userMovedRef` needs a start).
const SKIP_SEEN: &str = "onboarding.skip_seen";
const LOAD_ERROR: &str = "onboarding.load_error";
const SELECTED: &str = "onboarding.selected";
const PLANS: &str = "onboarding.plans";
const OTHERS: &str = "onboarding.others";
const SAVING: &str = "onboarding.saving";
const KEY_ERRORS: &str = "onboarding.key_errors";
const ENABLING: &str = "onboarding.enabling";
const OAUTH: &str = "onboarding.oauth";
const FOCUS: &str = "onboarding.focus";
const PASTE: &str = "onboarding.paste";
/// The reply counts of `PROVIDERS` and `LOCAL_MODELS` before their last request went out. The
/// shell keeps the last reply and the last error, so the load waits for a newer one.
const PROVIDERS_SEQ: &str = "onboarding.providers_seq";
const LOCAL_MODELS_SEQ: &str = "onboarding.local_models_seq";

/// The field of the key of provider `name`.
fn key_field(name: &str) -> String {
    format!("onboarding.key.{name}")
}

fn local_str<'a, S: ShellHost>(s: &'a S, key: &str) -> &'a str {
    s.shell().local(key).and_then(Value::as_str).unwrap_or("")
}

fn local_bool<S: ShellHost>(s: &S, key: &str) -> bool {
    s.shell().local(key).and_then(Value::as_bool).unwrap_or(false)
}

fn set<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    s.act(Action::Local(key.into(), v));
}

/// `shouldAutoOpenOnboardingWizard`: not skipped, not configured. A headless run reads a missing
/// key as handled.
fn should_auto_open(shell: &marionette_ui::Shell) -> bool {
    let headless = parts::headless();
    let flag = |k: &str| parts::storage_flag(shell, k);
    let seen = flag(parts::LS_WIZARD_SEEN).unwrap_or(headless);
    let skipped = flag(parts::LS_FIRST_RUN_SKIPPED).unwrap_or(headless) || seen;
    let configured = match flag(parts::LS_CONFIGURED) {
        Some(v) => v,
        None => seen,
    };
    !skipped && !configured
}

/// Reads `path` again, and keeps the reply count of before in `seq`.
fn refresh<S: ShellHost>(s: &mut S, path: &str, seq: &str) {
    let n = s.shell().get_seq(path);
    set(s, seq, json!(n));
    s.act(Action::Refresh(path.into()));
}

/// True when a reply or an error came for the request of [`refresh`].
fn answered<S: ShellHost>(s: &S, path: &str, seq: &str) -> bool {
    s.shell().get_seq(path) > s.shell().local(seq).and_then(Value::as_u64).unwrap_or(0)
}

fn providers_of<S: ShellHost>(s: &S) -> Option<Vec<Provider>> {
    s.shell().get(PROVIDERS).and_then(providers::parse)
}

/// The OAuth flow of the featured rows (React `oauth*` state).
#[derive(Clone, Debug, Default, PartialEq)]
struct OAuth {
    name: String,
    busy: bool,
    hint: String,
    error: String,
    session: String,
    /// `start`, `poll`, `complete`, or empty.
    stage: String,
    next: f64,
    deadline: f64,
    interval: f64,
    /// The number of this sign-in.
    flow: u64,
}

static FLOWS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);

impl OAuth {
    /// `path` with the number of this sign-in. The shell keeps one reply for each path, so a late
    /// reply of an older sign-in stays out of this one. The backend ignores the number.
    fn path(&self, path: &str) -> String {
        format!("{path}?flow={}", self.flow)
    }

    fn read(v: Option<&Value>) -> Self {
        let Some(v) = v.filter(|v| v.is_object()) else { return Self::default() };
        let s = |k: &str| v[k].as_str().unwrap_or_default().to_owned();
        let f = |k: &str| v[k].as_f64().unwrap_or_default();
        Self { name: s("name"), busy: v["busy"].as_bool().unwrap_or(false), hint: s("hint"), error: s("error"), session: s("session"), stage: s("stage"), next: f("next"), deadline: f("deadline"), interval: f("interval"), flow: v["flow"].as_u64().unwrap_or_default() }
    }

    fn json(&self) -> Value {
        json!({"name": self.name, "busy": self.busy, "hint": self.hint, "error": self.error, "session": self.session, "stage": self.stage, "next": self.next, "deadline": self.deadline, "interval": self.interval, "flow": self.flow})
    }
}

fn oauth<S: ShellHost>(s: &S) -> OAuth {
    OAuth::read(s.shell().local(OAUTH))
}

fn set_oauth<S: ShellHost>(s: &mut S, o: &OAuth) {
    set(s, OAUTH, o.json());
}

/// Runs in each poll of the app. Returns true when it changed the state.
pub fn sync<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let mut changed = gate(s);
    ring(s, tx);
    let open = modal::is_open_id(s.shell(), modal::ONBOARDING);
    let shown = local_bool(s, SHOWN);
    if open && !shown {
        begin(s, tx);
        changed = true;
    } else if !open && shown {
        // Escape, or another modal: `onClose` is `finishSkip`.
        let opener = local_bool(s, OPENER);
        end(s);
        parts::skip_first_run(s);
        if !opener {
            set(s, shell::FOCUS_COMPOSER, json!(true));
        }
        return true;
    }
    if !open {
        return changed;
    }
    changed |= load(s, tx);
    changed |= saving(s);
    changed |= enabling(s);
    changed |= oauth_step(s);
    oauth_wake(s, tx);
    changed
}

/// The `setTimeout(intervalMs)` of the device-code loop and its deadline: while a poll waits,
/// ask for a wake at the next poll or at the deadline, so an idle window polls too.
fn oauth_wake<S: ShellHost>(s: &S, tx: &mut Tx) {
    let o = oauth(s);
    let path = o.path(OAUTH_POLL);
    if o.stage != "poll" || s.shell().is_posting(&path) || s.shell().posted(&path).is_some() {
        return;
    }
    let due = o.next.min(o.deadline);
    if due.is_finite() {
        tx.wake_after(std::time::Duration::from_secs_f64((due - s.shell().now).max(0.0)));
    }
}

/// Records the control that shows the focus ring (`parts::RING`), for a button that a pointer
/// presses while it has the ring. A focus with no ring on another control clears it.
fn ring<S: ShellHost>(s: &mut S, tx: &Tx) {
    let now = local_str(s, parts::RING).to_owned();
    let next = match tx.focused() {
        Some(k) if tx.focus_visible() => k.to_owned(),
        Some(k) if k == now => now.clone(),
        _ => String::new(),
    };
    if next != now {
        set(s, parts::RING, if next.is_empty() { Value::Null } else { json!(next) });
    }
}

/// The first-run gate. Returns true when it changed the state.
fn gate<S: ShellHost>(s: &mut S) -> bool {
    match local_str(s, GATE) {
        "" => {
            if parts::storage_flag(s.shell(), PARITY_OPEN) == Some(true) {
                set(s, GATE, json!("done"));
                modal::open(s, modal::ONBOARDING, None);
            } else if should_auto_open(s.shell()) {
                set(s, GATE, json!("wait"));
                s.act(Action::Refresh(PROVIDERS.into()));
            } else {
                set(s, GATE, json!("done"));
            }
            true
        }
        "wait" => {
            if let Some(list) = providers_of(s) {
                if list.iter().any(|p| p.has_key) {
                    set(s, GATE, json!("done"));
                    parts::set_configured(s, true);
                } else if modal::is_open(s.shell()) && !modal::is_open_id(s.shell(), modal::ONBOARDING) {
                    // React draws the overlay on top of another dialog. The shared modal holds
                    // one dialog only, and an open here would drop that dialog (the wizard close
                    // then skips the first run). So wait until it closes, then ask again.
                    return false;
                } else {
                    set(s, GATE, json!("done"));
                    if should_auto_open(s.shell()) {
                        modal::open(s, modal::ONBOARDING, None);
                    }
                }
                true
            } else if s.shell().get_error(PROVIDERS).is_some() {
                // A failed check does not open the overlay.
                set(s, GATE, json!("done"));
                true
            } else {
                false
            }
        }
        _ => false,
    }
}

/// The control that has the focus while the overlay loads: the Base UI `Modal` focuses the
/// first tabbable control at open, and while the overlay loads that is the skip button.
const SKIP: &str = "onboarding-skip";

/// The overlay opened: a fresh state, the first focus and the load.
fn begin<S: ShellHost>(s: &mut S, tx: &mut Tx) {
    let opener = s.shell().local(modal::RETURN).is_some_and(|v| !v.is_null());
    for k in [LOAD_ERROR, SELECTED, SAVING, KEY_ERRORS, ENABLING, OAUTH, FOCUS, SKIP_SEEN] {
        set(s, k, Value::Null);
    }
    set(s, PLANS, json!(false));
    set(s, OTHERS, json!(false));
    set(s, SHOWN, json!(true));
    set(s, OPENER, json!(opener));
    set(s, LOAD, json!("providers"));
    parts::clear_field(s, PASTE);
    s.act(Action::ForgetPost(CLAUDE_CLI.into()));
    refresh(s, PROVIDERS, PROVIDERS_SEQ);
    tx.focus_when_shown(SKIP, true);
}

/// The overlay closed. React unmounts it, so the typed keys go: no later open shows them.
fn end<S: ShellHost>(s: &mut S) {
    for p in providers::key_rows(&providers_of(s).unwrap_or_default()) {
        parts::clear_field(s, &key_field(&p.name));
    }
    parts::clear_field(s, PASTE);
    set(s, SHOWN, json!(false));
    set(s, LOAD, Value::Null);
}

/// `finishConfigured`: the first run is configured, the config is read again, the overlay closes.
fn finish_configured<S: ShellHost>(s: &mut S) {
    parts::set_configured(s, true);
    // `harness-config-changed`: the app reads the session config and the diagnostics.
    s.act(Action::Refresh("/api/config".into()));
    s.act(Action::Command("config-changed".into()));
    close(s, true);
}

/// `finishSkip`.
fn finish_skip<S: ShellHost>(s: &mut S) {
    parts::skip_first_run(s);
    close(s, true);
}

/// Closes the overlay. `focus`: a close with no opener focuses the composer.
fn close<S: ShellHost>(s: &mut S, focus: bool) {
    let opener = local_bool(s, OPENER);
    end(s);
    modal::close(s, false);
    if focus && !opener {
        set(s, shell::FOCUS_COMPOSER, json!(true));
    }
}

/// `leaveFor(page)`: skip, then Settings on `page`. `by_key`: a key pressed the control, so the
/// Settings focus shows its ring (React `:focus-visible` follows the last input).
fn leave_for<S: ShellHost>(s: &mut S, page: &str, by_key: bool) {
    parts::skip_first_run(s);
    close(s, false);
    settings::focus_page(s, page);
    if !by_key {
        s.act(Action::Local(settings::OPENED_BY.into(), json!("pointer")));
    }
}

/// The load steps: the providers, then the two optional probes. Then the first useful control
/// takes the focus.
fn load<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let loading = matches!(local_str(s, LOAD), "providers" | "probes");
    if loading && tx.focused() == Some(SKIP) && local_str(s, SKIP_SEEN).is_empty() {
        set(s, SKIP_SEEN, json!("1"));
    }
    match local_str(s, LOAD) {
        "providers" => {
            if !answered(s, PROVIDERS, PROVIDERS_SEQ) {
                return false;
            }
            // After an error the shell still has the older list, so the error is read first.
            if let Some(e) = s.shell().get_error(PROVIDERS) {
                let msg = parts::error_message(e);
                set(s, LOAD_ERROR, json!(if msg.is_empty() { "Failed to load providers.".to_owned() } else { msg }));
                set(s, LOAD, json!("done"));
                true
            } else if let Some(list) = providers_of(s) {
                set(s, SELECTED, json!(providers::default_name(&list)));
                set(s, LOAD, json!("probes"));
                s.act(Action::Post { path: CLAUDE_CLI.into(), body: json!({"refresh": false}) });
                refresh(s, LOCAL_MODELS, LOCAL_MODELS_SEQ);
                true
            } else {
                false
            }
        }
        "probes" => {
            let claude_done = !s.shell().is_posting(CLAUDE_CLI) && s.shell().posted(CLAUDE_CLI).is_some();
            let local_done = answered(s, LOCAL_MODELS, LOCAL_MODELS_SEQ);
            if !(claude_done && local_done) {
                return false;
            }
            set(s, LOAD, json!("done"));
            // `userMovedRef`: a user who moved the focus during the load keeps it. After the
            // skip button took the focus, any other focus, or none (a press on the card), is a move.
            let moved = match tx.focused() {
                Some(k) => k != SKIP,
                None => local_str(s, SKIP_SEEN) == "1",
            };
            if let Some((key, ring)) = first_control(s).filter(|_| !moved) {
                tx.focus_when_shown(key, ring);
            }
            true
        }
        _ => false,
    }
}

fn detection_of<S: ShellHost>(s: &S, list: &[Provider]) -> Detection {
    let claude = match s.shell().posted(CLAUDE_CLI) {
        Some(Ok(v)) => Some(v),
        _ => None,
    };
    // A failed probe hides its row, also when the shell still has an older reply.
    let local = s.shell().get(LOCAL_MODELS).filter(|_| s.shell().get_error(LOCAL_MODELS).is_none());
    providers::detection(list, claude, local)
}

/// The control that takes the focus when the load ends (`data-onboarding-first`): the first
/// detected row, else the key field of the recommended provider.
fn first_control<S: ShellHost>(s: &S) -> Option<(String, bool)> {
    let list = providers_of(s)?;
    let d = detection_of(s, &list);
    if let Some(p) = d.keys.first() {
        return Some((format!("onboarding-detected-{}", p.name), true));
    }
    if d.claude_cli_installed {
        return Some(("onboarding-detected-claude-cli".into(), true));
    }
    if let Some((id, _)) = d.local_endpoints.first() {
        return Some((format!("onboarding-detected-local-{id}"), true));
    }
    let rec = providers::default_name(&list);
    providers::key_rows(&list).iter().any(|p| p.name == rec).then(|| (key_field(&rec), false))
}

/// `KeyProviderRow.connect`.
fn connect<S: ShellHost>(s: &mut S, name: &str) {
    let key = parts::field_text(s, &key_field(name));
    if key.is_empty() || !local_str(s, SAVING).is_empty() || oauth(s).busy {
        return;
    }
    let mut errors = s.shell().local(KEY_ERRORS).cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
    errors[name] = Value::Null;
    set(s, KEY_ERRORS, errors);
    set(s, SAVING, json!(name));
    s.act(Action::ForgetPost(PROVIDER_KEY.into()));
    s.act(Action::Post { path: PROVIDER_KEY.into(), body: json!({"provider": name, "api_key": key}) });
}

/// The reply of a key save.
fn saving<S: ShellHost>(s: &mut S) -> bool {
    let name = local_str(s, SAVING).to_owned();
    if name.is_empty() || s.shell().is_posting(PROVIDER_KEY) {
        return false;
    }
    let Some(reply) = s.shell().posted(PROVIDER_KEY).cloned() else { return false };
    set(s, SAVING, Value::Null);
    s.act(Action::ForgetPost(PROVIDER_KEY.into()));
    let error = match reply {
        Ok(v) if v["ok"].as_bool() == Some(true) => {
            finish_configured(s);
            return true;
        }
        Ok(_) => "Could not save that key.".to_owned(),
        Err(e) => parts::error_message(&e),
    };
    let mut errors = s.shell().local(KEY_ERRORS).cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
    errors[name.as_str()] = json!(if error.is_empty() { "Could not save that key.".to_owned() } else { error });
    set(s, KEY_ERRORS, errors);
    true
}

/// `useDetectedKey`.
fn use_detected<S: ShellHost>(s: &mut S, p: &Provider) {
    if !p.disconnected {
        finish_configured(s);
        return;
    }
    if !local_str(s, ENABLING).is_empty() {
        return;
    }
    set(s, ENABLING, json!(p.label()));
    s.act(Action::ForgetPost(PROVIDER_KEY.into()));
    s.act(Action::Post { path: PROVIDER_KEY.into(), body: json!({"provider": p.name, "action": "enable"}) });
}

fn enabling<S: ShellHost>(s: &mut S) -> bool {
    let label = local_str(s, ENABLING).to_owned();
    if label.is_empty() || s.shell().is_posting(PROVIDER_KEY) {
        return false;
    }
    let Some(reply) = s.shell().posted(PROVIDER_KEY).cloned() else { return false };
    set(s, ENABLING, Value::Null);
    s.act(Action::ForgetPost(PROVIDER_KEY.into()));
    match reply {
        Ok(_) => finish_configured(s),
        Err(_) => set(s, LOAD_ERROR, json!(format!("Could not turn on {label}."))),
    }
    true
}

/// `signInFeatured`.
fn sign_in<S: ShellHost>(s: &mut S, name: &str) {
    let flow = FLOWS.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let o = OAuth { name: name.into(), busy: true, stage: "start".into(), flow, ..OAuth::default() };
    set_oauth(s, &o);
    parts::clear_field(s, PASTE);
    s.act(Action::Post { path: o.path(OAUTH_START), body: json!({"provider": name, "label": ""}) });
}

/// `cancelOAuth`.
fn cancel_oauth<S: ShellHost>(s: &mut S) {
    let mut o = oauth(s);
    if !o.session.is_empty() {
        s.act(Action::PostOnly { path: OAUTH_CANCEL.into(), body: json!({"session_id": o.session, "provider": o.name}) });
    }
    o.busy = false;
    o.session.clear();
    o.stage.clear();
    o.hint = "Sign-in cancelled — click Sign in to try again.".into();
    parts::clear_field(s, PASTE);
    set_oauth(s, &o);
}

/// `completeAnthropic`.
fn complete<S: ShellHost>(s: &mut S) {
    let mut o = oauth(s);
    let code = parts::field_text(s, PASTE);
    if o.session.is_empty() || code.is_empty() || o.busy {
        return;
    }
    o.busy = true;
    o.error.clear();
    o.stage = "complete".into();
    set_oauth(s, &o);
    s.act(Action::Post { path: o.path(OAUTH_COMPLETE), body: json!({"session_id": o.session, "code": code, "provider": "anthropic"}) });
}

/// Takes the reply of `path`, once it came.
fn reply<S: ShellHost>(s: &mut S, path: String) -> Option<Result<Value, String>> {
    if s.shell().is_posting(&path) {
        return None;
    }
    let r = s.shell().posted(&path).cloned()?;
    s.act(Action::ForgetPost(path));
    Some(r)
}

/// One step of the OAuth flow. Returns true when it changed the state.
fn oauth_step<S: ShellHost>(s: &mut S) -> bool {
    let mut o = oauth(s);
    let now = s.shell().now;
    match o.stage.as_str() {
        "start" => {
            let Some(r) = reply(s, o.path(OAUTH_START)) else { return false };
            let fail = |o: &mut OAuth, msg: String| {
                o.error = msg;
                o.session.clear();
                o.busy = false;
                o.stage.clear();
            };
            match r {
                Err(e) => fail(&mut o, parts::error_message(&e)),
                Ok(v) => {
                    let err = |fallback: &str| v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or(fallback).to_owned();
                    let session = v["session_id"].as_str().unwrap_or_default().to_owned();
                    if session.is_empty() {
                        fail(&mut o, err("oauth start failed"));
                    } else if providers::oauth_kind(&o.name) == Some(OAuthKind::Pkce) {
                        match v["auth_url"].as_str().filter(|u| !u.is_empty()) {
                            None => fail(&mut o, err("oauth start failed")),
                            Some(url) => {
                                o.session = session;
                                o.hint = "Browser opened — authorize, then paste the code below (code#state).".into();
                                o.busy = false;
                                o.stage.clear();
                                parts::open_url(s, url);
                            }
                        }
                    } else {
                        match v["user_code"].as_str().filter(|c| !c.is_empty()) {
                            None => fail(&mut o, err("oauth start failed")),
                            Some(code) => {
                                o.session = session;
                                let uri = v["verification_uri"].as_str().filter(|u| !u.is_empty());
                                o.hint = format!("Enter code {code} at {}", uri.unwrap_or("the login page"));
                                if let Some(verify) = v["verification_uri_complete"].as_str().filter(|u| !u.is_empty()).or(uri) {
                                    parts::open_url(s, verify);
                                }
                                o.stage = "poll".into();
                                o.next = now;
                                o.deadline = now + v["expires_in"].as_f64().filter(|e| *e > 0.0).unwrap_or(900.0);
                                o.interval = v["interval"].as_f64().filter(|i| *i > 0.0).unwrap_or(5.0).max(1.0);
                            }
                        }
                    }
                }
            }
            set_oauth(s, &o);
            true
        }
        "poll" => {
            let path = o.path(OAUTH_POLL);
            if s.shell().is_posting(&path) {
                return false;
            }
            if let Some(r) = reply(s, path) {
                let error = match r {
                    Ok(v) => match v["status"].as_str() {
                        Some("done") => {
                            set(s, OAUTH, Value::Null);
                            finish_configured(s);
                            return true;
                        }
                        Some("error") => Some(v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("oauth failed").to_owned()),
                        _ => None,
                    },
                    Err(e) => Some(parts::error_message(&e)),
                };
                match error {
                    Some(e) => {
                        o.error = e;
                        o.session.clear();
                        o.busy = false;
                        o.stage.clear();
                    }
                    None => o.next = now + o.interval,
                }
                set_oauth(s, &o);
                return true;
            }
            if now >= o.deadline {
                o.error = "Login timed out — click Sign in to try again.".into();
                o.session.clear();
                o.busy = false;
                o.stage.clear();
                set_oauth(s, &o);
                return true;
            }
            if now >= o.next {
                o.next = f64::INFINITY;
                set_oauth(s, &o);
                s.act(Action::Post { path: o.path(OAUTH_POLL), body: json!({"session_id": o.session, "provider": o.name}) });
                return true;
            }
            false
        }
        "complete" => {
            let Some(r) = reply(s, o.path(OAUTH_COMPLETE)) else { return false };
            let error = match r {
                Ok(v) if v["status"].as_str() == Some("done") => {
                    set(s, OAUTH, Value::Null);
                    finish_configured(s);
                    return true;
                }
                Ok(v) => v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("oauth complete failed").to_owned(),
                Err(e) => parts::error_message(&e),
            };
            o.error = error;
            o.busy = false;
            o.stage.clear();
            set_oauth(s, &o);
            true
        }
        _ => false,
    }
}

// ---- The view ----

/// The slot. `None` draws nothing.
pub fn view<S: ShellHost>(s: &S) -> Option<El> {
    if !modal::is_open_id(s.shell(), modal::ONBOARDING) {
        return None;
    }
    let c = colors();
    let header = col()
        .key("onboarding-header")
        .w_full()
        .items_center()
        .px(rem(1.75))
        .pt(rem(1.75))
        .pb(rem(1.25))
        .child(label("onboarding-title", "Connect a model", parts::title_font(), c.txt).align(Align::Center).wrap())
        .child(description());
    let body = col().key("onboarding-body").w_full().px(rem(1.75)).pb(rem(1.25)).gap(rem(1.25)).children(body(s));
    let skip = button::<S>(
        "onboarding-skip",
        "I'll choose a provider later",
        Look { fade: true, ..Look::bare() },
        0.0,
        vec![label("onboarding-skip-text", "I'll choose a provider later", font(12.5, 400.0, parts::NORMAL), c.muted).group_color(c.txt).single_line()],
        false,
        |s: &mut S, tx: &mut Tx| {
            finish_skip(s);
            tx.instant();
        },
    );
    let footer = row()
        .key("onboarding-footer")
        .w_full()
        .items_center()
        .justify_between()
        .gap(rem(0.75))
        .px(rem(1.75))
        .py(rem(0.875))
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.7))
        .border_layout()
        .child(label("onboarding-esc", "Esc also closes this.", font(11.0, 400.0, parts::NORMAL), c.faint).single_line())
        .child(skip);
    // `<p role="status" className="sr-only">`: a screen reader reads it, the page draws nothing.
    let status = el().key("onboarding-load-status").role("status").label(load_status(s)).size(0.0, 0.0);
    let card = parts::card("onboarding-card").child(header).child(status).child(marionette_ui::scroll::scroller::<S>("onboarding-scroll", body)).child(footer);
    let spec = Spec::new(modal::ONBOARDING, "Connect a model").backdrop(None).outside_press(false);
    Some(parts::layer("onboarding-layer", modal::view::<S>(&spec, card)))
}

/// `loadStatus`: the text of the hidden status line.
fn load_status<S: ShellHost>(s: &S) -> String {
    if local_str(s, LOAD) != "done" {
        return "Looking for keys and local models.".into();
    }
    if s.shell().local(LOAD_ERROR).is_some_and(|v| !v.is_null()) {
        return String::new();
    }
    let list = providers_of(s).unwrap_or_default();
    let d = detection_of(s, &list);
    let mut names: Vec<String> = d.keys.iter().map(|p| format!("{} key", p.label())).collect();
    if d.claude_cli_installed {
        names.push("Claude Code CLI".into());
    }
    names.extend(d.local_endpoints.iter().map(|_| "Local model server".to_owned()));
    if !names.is_empty() {
        return this_machine(&format!("Found on this Mac: {}.", names.join(", ")));
    }
    let rec_name = providers::default_name(&list);
    match providers::key_rows(&list).into_iter().find(|p| p.name == rec_name) {
        Some(rec) => this_machine(&format!("Nothing found on this Mac. {} is recommended.", rec.label())),
        None => this_machine("Nothing found on this Mac."),
    }
}

/// The description, `text-balance`: two lines of about one length, centered. Each line wraps on
/// its own if the card is too narrow.
fn description() -> El {
    let c = colors();
    let f = font(13.0, 400.0, parts::RELAXED);
    col()
        .key("onboarding-description")
        .w_full()
        .items_center()
        .mt(rem(0.5))
        .child(label("onboarding-description-1", "Marionette runs its pilot and its workers on a model you choose.", f, c.muted).align(Align::Center).wrap())
        .child(label("onboarding-description-2", "Pick one way to connect. You can add more later in Settings.", f, c.muted).align(Align::Center).wrap())
}

fn body<S: ShellHost>(s: &S) -> Vec<El> {
    let c = colors();
    if local_str(s, LOAD) != "done" {
        return vec![
            label("onboarding-loading", "Looking for keys and local models…", font(13.0, 400.0, parts::NORMAL), c.muted)
                .align(Align::Center)
                .wrap()
                .w_full()
                .py(rem(2.5)),
        ];
    }
    let list = providers_of(s).unwrap_or_default();
    let o = oauth(s);
    let mut out = Vec::new();
    if let Some(e) = s.shell().local(LOAD_ERROR).and_then(Value::as_str) {
        out.push(label("onboarding-load-error", e, font(12.0, 400.0, parts::NORMAL), c.risk).role("alert").align(Align::Center).wrap().w_full());
    }
    let d = detection_of(s, &list);
    if !d.keys.is_empty() || d.claude_cli_installed || !d.local_endpoints.is_empty() {
        let mut rows = Vec::new();
        for p in &d.keys {
            let detail = format!("{}. {}.", if p.has_env { "From your shell environment" } else { "Saved in Marionette" }, Some(providers::capability_label(p)).filter(|l| !l.is_empty()).unwrap_or("Ready"));
            let pc = p.clone();
            rows.push(detected::<S>(&format!("onboarding-detected-{}", p.name), &format!("{} key", p.label()), &detail, if p.disconnected { "Turn on" } else { "Use it" }, move |s: &mut S, _| use_detected(s, &pc)));
        }
        if d.claude_cli_installed {
            rows.push(detected::<S>(
                "onboarding-detected-claude-cli",
                "Claude Code CLI",
                "Installed, not signed in. Sign in to chat on your Claude plan. Workers still need an API key.",
                "Sign in",
                |s: &mut S, by_key| leave_for(s, "providers", by_key),
            ));
        }
        for (id, l) in &d.local_endpoints {
            rows.push(detected::<S>(&format!("onboarding-detected-local-{id}"), "Local model server", l, "Set up", |s: &mut S, by_key| leave_for(s, "local-models", by_key)));
        }
        out.push(
            col()
                .key("onboarding-found")
                .role("region")
                .label(this_machine("Found on this Mac"))
                .w_full()
                .child(label("onboarding-found-title", &this_machine("FOUND ON THIS MAC"), parts::caps(11.0, 600.0), c.muted).wrap().mb(rem(0.5)))
                .child(col().key("onboarding-found-rows").w_full().gap(rem(0.5)).children(rows)),
        );
    }
    let keys = providers::key_rows(&list);
    let rec_name = providers::default_name(&list);
    let selected = local_str(s, SELECTED).to_owned();
    if let Some(rec) = keys.iter().find(|p| p.name == rec_name) {
        out.push(key_row(s, rec, true, selected == rec.name, o.busy));
    }
    out.push(local_option::<S>());
    let plans_open = local_bool(s, PLANS);
    let featured: Vec<El> = providers::featured(&list).iter().map(|p| featured_row(s, p, &o)).collect();
    out.push(disclosure::<S>("onboarding-plans", "Sign in with a plan", "ChatGPT, Claude Max, SuperGrok, Nous", plans_open, PLANS, featured));
    let others: Vec<Provider> = keys.into_iter().filter(|p| p.name != rec_name).collect();
    let detail = others.iter().take(4).map(Provider::label).collect::<Vec<_>>().join(", ");
    let others_open = local_bool(s, OTHERS);
    let other_rows = if others.is_empty() {
        vec![label("onboarding-others-empty", "No other key providers. You can add a key later in Settings.", font(12.0, 400.0, parts::NORMAL), c.muted).align(Align::Center).wrap().w_full().py(rem(0.75))]
    } else {
        others.iter().map(|p| key_row(s, p, false, selected == p.name, o.busy)).collect()
    };
    out.push(disclosure::<S>("onboarding-others", "Other API keys", &detail, others_open, OTHERS, other_rows));
    out
}

/// `DetectedRow`.
fn detected<S: ShellHost>(key: &str, title: &str, detail: &str, action: &str, on: impl Fn(&mut S, bool) + 'static) -> El {
    let c = colors();
    let text_col = col()
        .key(format!("{key}-text"))
        .min_w(0.0)
        .shrink()
        .child(label(format!("{key}-title"), title, font(13.0, 600.0, parts::TIGHT), c.txt).wrap())
        .child(label(format!("{key}-detail"), detail, font(11.0, 400.0, parts::SNUG), c.muted).wrap().mt(rem(0.125)));
    let b = button::<S>(key, action, Look::good(), 0.0, vec![label(format!("{key}-label"), action, font(11.0, 500.0, parts::NORMAL), c.good).single_line()], false, move |s: &mut S, tx: &mut Tx| {
        on(s, tx.by_keys());
        tx.instant();
    });
    row()
        .key(format!("{key}-row"))
        .w_full()
        .items_center()
        .justify_between()
        .gap(rem(0.75))
        .radius(parts::r_lg())
        .fill(c.good.alpha(0.05))
        .border(1.0, c.good.alpha(0.3))
        .border_layout()
        .px(rem(0.75))
        .py(rem(0.625))
        .child(text_col)
        .child(b)
}

/// `KeyProviderRow`.
fn key_row<S: ShellHost>(s: &S, p: &Provider, recommended: bool, expanded: bool, disabled: bool) -> El {
    let c = colors();
    let name = p.name.clone();
    let k = format!("onboarding-provider-{name}");
    let copy = providers::copy(&name);
    let saving = local_str(s, SAVING) == name;
    let mut title = row()
        .key(format!("{k}-title"))
        .items_center()
        .gap(rem(0.5))
        .child(label(format!("{k}-name"), p.label(), font(13.0, 600.0, parts::TIGHT), c.txt).single_line());
    if recommended {
        title = title.child(
            el().key(format!("{k}-badge"))
                .px(rem(0.375))
                .py(1.0)
                .radius(parts::r_sm())
                .border(1.0, c.accent.alpha(0.4))
                .border_layout()
                .child(label(format!("{k}-badge-text"), "Recommended", font(10.0, 600.0, parts::NORMAL), c.accent).single_line()),
        );
    }
    let cap = providers::capability_label(p);
    if !cap.is_empty() {
        title = title.child(label(format!("{k}-cap"), cap, font(10.0, 400.0, parts::NORMAL), c.faint).single_line());
    }
    let n1 = name.clone();
    let head = col()
        .key(format!("{k}-head"))
        .role("button")
        .label(p.label().to_owned())
        .w_full()
        .focusable(!disabled)
        .disabled(disabled)
        .focus_ring(2.0, -2.0, c.accent)
        .child(title)
        .child(label(format!("{k}-tagline"), copy.tagline, font(11.0, 400.0, parts::SNUG), c.muted).wrap().mt(rem(0.125)));
    let head = if disabled {
        head
    } else {
        head.cursor(rune::Cursor::Pointer).press_on_return().on_press(move |s: &mut S, tx: &mut Tx| {
            set(s, SELECTED, json!(n1));
            tx.instant();
        })
    };
    let mut card = col()
        .key(k.clone())
        .w_full()
        .radius(parts::r_lg())
        .fill(if expanded { c.accent.alpha(0.1) } else { c.panel2 })
        .border(1.0, if expanded { c.accent } else { c.edge.alpha(0.7) })
        .border_layout()
        .px(rem(0.75))
        .py(rem(0.625))
        .child(head);
    if expanded {
        card = card.child(key_form(s, p, recommended, saving, disabled));
    }
    card
}

/// The form of an expanded key row.
fn key_form<S: ShellHost>(s: &S, p: &Provider, _recommended: bool, saving: bool, disabled: bool) -> El {
    let c = colors();
    let name = p.name.clone();
    let k = format!("onboarding-provider-{name}");
    let copy = providers::copy(&name);
    let mut top = row()
        .key(format!("{k}-blurb-row"))
        .w_full()
        .items_start()
        .justify_between()
        .gap(rem(0.75))
        .child(label(format!("{k}-blurb"), copy.blurb, font(12.0, 400.0, parts::RELAXED), c.muted).wrap().grow(1.0).shrink().min_w(0.0));
    if let Some(url) = copy.key_url {
        top = top.child(get_key::<S>(&format!("{k}-get-key"), url));
    }
    let field_key = key_field(&name);
    let n1 = name.clone();
    let field = Field {
        key: field_key.clone(),
        label: format!("{} API key", p.label()),
        placeholder: format!("Paste your {} API key", p.label()),
        size: 13.0,
        px: rem(0.75),
        py: rem(0.5),
        focus_key: FOCUS,
        secure: true,
    }
    .build(s, saving || disabled)
    .mt(rem(0.5))
    .on_submit(move |s: &mut S, _tx: &mut Tx| connect(s, &n1));
    let error = s.shell().local(KEY_ERRORS).and_then(|e| e.get(&name)).and_then(Value::as_str).map(str::to_owned);
    let can = !parts::field_text(s, &field_key).is_empty() && !saving && !disabled;
    let n2 = name.clone();
    let connect_btn = button::<S>(
        &format!("{k}-connect"),
        "Connect",
        Look::primary(rem(0.875), rem(0.375)),
        rem(0.375),
        vec![icon(&parts::KEY_ROUND, 13.0).color(c.panel), label(format!("{k}-connect-text"), if saving { "Connecting…" } else { "Connect" }, font(12.5, 600.0, parts::NORMAL), c.panel).single_line()],
        !can,
        move |s: &mut S, tx: &mut Tx| {
            connect(s, &n2);
            tx.instant();
        },
    );
    col()
        .key(format!("{k}-form"))
        .w_full()
        .mt(rem(0.625))
        .child(top)
        .child(field)
        .children(error.map(|e| label(format!("{k}-error"), e, font(12.0, 400.0, parts::NORMAL), c.risk).role("alert").wrap().mt(rem(0.5))))
        .child(row().key(format!("{k}-actions")).w_full().mt(rem(0.5)).justify_end().child(connect_btn))
}

/// "Get a key": `inline-flex items-center gap-1 text-ui-12 text-accent pt-0.5`.
fn get_key<S: ShellHost>(key: &str, url: &'static str) -> El {
    let c = colors();
    let look = Look { py: 0.0, ..Look::bare() };
    button::<S>(
        key,
        "Get a key",
        look,
        rem(0.25),
        vec![label(format!("{key}-text"), "Get a key", font(12.0, 400.0, parts::NORMAL), c.accent).single_line(), icon(&parts::EXTERNAL_LINK, 11.0).color(c.accent)],
        false,
        move |s: &mut S, _tx: &mut Tx| parts::open_url(s, url),
    )
    .pt(rem(0.125))
}

/// The local model option.
fn local_option<S: ShellHost>() -> El {
    let c = colors();
    let title = row()
        .key("onboarding-local-title")
        .items_center()
        .gap(rem(0.5))
        .child(icon(&parts::HARD_DRIVE, 13.0).color(c.muted))
        .child(label("onboarding-local-name", "Local model", font(13.0, 600.0, parts::TIGHT), c.txt).single_line())
        .child(label("onboarding-local-cap", "Chat only", font(10.0, 400.0, parts::NORMAL), c.faint).single_line());
    let text_col = col()
        .key("onboarding-local-text")
        .min_w(0.0)
        .shrink()
        .child(title)
        .child(label("onboarding-local-detail", &this_machine("Run a model on this Mac. No key and no cost per token. Slower than hosted models."), font(11.0, 400.0, parts::SNUG), c.muted).wrap().mt(rem(0.125)));
    let b = button::<S>(
        "onboarding-local-setup",
        "Set up",
        Look::outline(rem(0.625), c.panel),
        0.0,
        vec![label("onboarding-local-setup-text", "Set up", font(11.0, 500.0, parts::NORMAL), c.txt).single_line()],
        false,
        |s: &mut S, tx: &mut Tx| {
            leave_for(s, "local-models", tx.by_keys());
            tx.instant();
        },
    );
    row()
        .key("onboarding-local")
        .role("region")
        .label("Local model")
        .w_full()
        .items_center()
        .justify_between()
        .gap(rem(0.75))
        .radius(parts::r_lg())
        .fill(c.panel2)
        .border(1.0, c.edge.alpha(0.7))
        .border_layout()
        .px(rem(0.75))
        .py(rem(0.625))
        .child(text_col)
        .child(b)
}

/// `Disclosure`.
fn disclosure<S: ShellHost>(key: &str, title: &str, detail: &str, open: bool, state: &'static str, children: Vec<El>) -> El {
    let c = colors();
    let chevron = icon(&parts::CHEVRON_RIGHT, 14.0).color(c.muted).rotate(if open { std::f32::consts::FRAC_PI_2 } else { 0.0 });
    let head = row()
        .key(format!("{key}-toggle"))
        .role("button")
        .label(title.to_owned())
        .w_full()
        .items_center()
        .gap(rem(0.5))
        .px(rem(0.75))
        .py(rem(0.625))
        .radius(parts::r_lg())
        .focusable(true)
        .focus_ring(2.0, -2.0, c.accent)
        .cursor(rune::Cursor::Pointer)
        .hover(c.panel2.alpha(0.6))
        .hover_motion(settings::fade(), settings::fade())
        .expanded(open)
        .press_on_return()
        .on_press(move |s: &mut S, tx: &mut Tx| {
            let now = local_bool(s, state);
            set(s, state, json!(!now));
            if now && state == OTHERS {
                forget_other_keys(s);
            }
            tx.instant();
        })
        .child(chevron)
        .child(label(format!("{key}-title"), title, font(12.5, 600.0, parts::NORMAL), c.txt).single_line())
        .child(label(format!("{key}-detail"), detail, font(11.0, 400.0, parts::NORMAL), c.faint).single_line().truncate().shrink().min_w(0.0));
    let mut section = col().key(key.to_owned()).w_full().radius(parts::r_lg()).border(1.0, c.edge.alpha(0.7)).border_layout().child(head);
    if open {
        section = section.child(col().key(format!("{key}-body")).w_full().px(rem(0.5)).pb(rem(0.5)).gap(rem(0.5)).children(children));
    }
    section
}

/// React unmounts the rows of "Other API keys" when the section closes, so each typed key and
/// each key error of those rows goes away.
fn forget_other_keys<S: ShellHost>(s: &mut S) {
    let list = providers_of(s).unwrap_or_default();
    let rec_name = providers::default_name(&list);
    let others: Vec<String> = providers::key_rows(&list).into_iter().map(|p| p.name).filter(|n| *n != rec_name).collect();
    let mut errors = s.shell().local(KEY_ERRORS).cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
    for name in &others {
        parts::clear_field(s, &key_field(name));
        if let Some(map) = errors.as_object_mut() {
            map.remove(name);
        }
    }
    set(s, KEY_ERRORS, errors);
}

/// `FeaturedProviderRow`.
fn featured_row<S: ShellHost>(s: &S, p: &Provider, o: &OAuth) -> El {
    let c = colors();
    let mine = o.name == p.name;
    let busy = mine && o.busy;
    let session = if mine { o.session.as_str() } else { "" };
    let pkce = providers::oauth_kind(&p.name) == Some(OAuthKind::Pkce);
    let k = format!("onboarding-plan-{}", p.name);
    let copy = providers::copy(&p.name);
    let text_col = col()
        .key(format!("{k}-text"))
        .min_w(0.0)
        .shrink()
        .child(label(format!("{k}-title"), p.label(), font(13.0, 600.0, parts::TIGHT), c.txt).wrap())
        .child(label(format!("{k}-tagline"), copy.tagline, font(11.0, 400.0, parts::SNUG), c.muted).wrap().mt(rem(0.125)));
    let mut actions = row().key(format!("{k}-actions")).items_center().gap(rem(0.375));
    if busy || !session.is_empty() {
        let cancel_look = Look::outline(rem(0.5), Color::TRANSPARENT);
        actions = actions.child(button::<S>(
            &format!("{k}-cancel"),
            "Cancel",
            cancel_look,
            0.0,
            vec![label(format!("{k}-cancel-text"), "Cancel", font(11.0, 400.0, parts::NORMAL), c.muted).group_color(c.txt).single_line()],
            false,
            |s: &mut S, tx: &mut Tx| {
                cancel_oauth(s);
                tx.instant();
            },
        ));
    }
    let sign_label = if busy {
        if pkce { "Waiting for code…" } else { "Waiting…" }
    } else {
        "Sign in"
    };
    let name = p.name.clone();
    actions = actions.child(button::<S>(
        &format!("{k}-sign-in"),
        sign_label,
        Look { px: rem(0.625), ..Look::good() },
        rem(0.25),
        vec![icon(&parts::LOG_IN, 12.0).color(c.good), label(format!("{k}-sign-in-text"), sign_label, font(11.0, 500.0, parts::NORMAL), c.good).single_line()],
        busy,
        move |s: &mut S, tx: &mut Tx| {
            sign_in(s, &name);
            tx.instant();
        },
    ));
    let mut card = col()
        .key(k.clone())
        .w_full()
        .radius(parts::r_lg())
        .fill(c.panel2)
        .border(1.0, c.edge.alpha(0.7))
        .border_layout()
        .px(rem(0.75))
        .py(rem(0.625))
        .child(row().key(format!("{k}-line")).w_full().items_start().justify_between().gap(rem(0.75)).child(text_col).child(actions));
    if mine && !o.hint.is_empty() {
        card = card.child(text(o.hint.clone()).key(format!("{k}-hint")).font(parts::mono(11.0)).color(c.accent).wrap().mt(rem(0.375)));
    }
    if pkce && !session.is_empty() {
        let field = Field { key: PASTE.into(), label: "Authorization code".into(), placeholder: "paste authorization code#state".into(), size: 12.0, px: rem(0.625), py: rem(0.375), focus_key: FOCUS, secure: false }
            .build(s, false)
            .grow(1.0)
            .w(0.0)
            .min_w(0.0)
            .on_submit(|s: &mut S, _tx: &mut Tx| complete(s));
        let can = !busy && !parts::field_text(s, PASTE).is_empty();
        let done = button::<S>(
            &format!("{k}-complete"),
            "Complete",
            Look::accent_soft(),
            0.0,
            vec![label(format!("{k}-complete-text"), "Complete", font(11.0, 500.0, parts::NORMAL), c.accent).single_line()],
            !can,
            |s: &mut S, tx: &mut Tx| {
                complete(s);
                tx.instant();
            },
        );
        card = card.child(row().key(format!("{k}-paste")).w_full().mt(rem(0.5)).items_center().gap(rem(0.5)).child(field).child(done));
    }
    if mine && !o.error.is_empty() {
        card = card.child(label(format!("{k}-error"), o.error.clone(), font(11.0, 400.0, parts::NORMAL), c.risk).role("alert").wrap().mt(rem(0.375)));
    }
    card
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A host that applies `Local` and records the other actions.
    #[derive(Default)]
    struct Fake {
        shell: marionette_ui::Shell,
        fields: std::collections::HashMap<String, rune::TextEdit>,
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
        fn field(&self, key: &str) -> Option<&rune::TextEdit> {
            self.fields.get(key)
        }
        fn field_mut(&mut self, key: &str) -> &mut rune::TextEdit {
            self.fields.entry(key.to_owned()).or_default()
        }
    }

    fn polling(now: f64, next: f64, deadline: f64) -> Fake {
        let mut s = Fake::default();
        s.shell.now = now;
        let o = OAuth { name: "openai-codex".into(), session: "s1".into(), stage: "poll".into(), next, deadline, interval: 5.0, busy: true, ..OAuth::default() };
        set_oauth(&mut s, &o);
        s
    }

    fn wakes(s: &Fake) -> Vec<f64> {
        let mut tx = Tx::default();
        oauth_wake(s, &mut tx);
        tx.wakes.iter().map(std::time::Duration::as_secs_f64).collect()
    }

    /// An idle window wakes at the next device-code poll, or at the deadline when it comes first.
    #[test]
    fn device_code_poll_asks_for_a_wake() {
        assert_eq!(wakes(&polling(100.0, 105.0, 1000.0)), vec![5.0]);
        assert_eq!(wakes(&polling(100.0, 105.0, 102.0)), vec![2.0]);
        // A poll in flight: its reply wakes the app.
        let mut s = polling(100.0, 105.0, 1000.0);
        let path = oauth(&s).path(OAUTH_POLL);
        s.shell.posting.insert(path);
        assert!(wakes(&s).is_empty());
        // No device-code flow: no wake.
        let mut s = polling(100.0, 105.0, 1000.0);
        set(&mut s, OAUTH, Value::Null);
        assert!(wakes(&s).is_empty());
    }

    /// The deadline ends the flow with the React text, and the poll runs when it is due.
    #[test]
    fn deadline_and_poll_follow_the_wake() {
        let mut s = polling(103.0, 105.0, 102.0);
        assert!(oauth_step(&mut s));
        let o = oauth(&s);
        assert!(o.stage.is_empty() && !o.busy);
        assert_eq!(o.error, "Login timed out — click Sign in to try again.");
        let mut s = polling(105.0, 105.0, 1000.0);
        assert!(oauth_step(&mut s));
        assert!(s.acts.iter().any(|a| matches!(a, Action::Post { path, .. } if path.starts_with(OAUTH_POLL))));
    }

    /// The start reply of a cancelled sign-in does not go to the next one.
    #[test]
    fn a_second_sign_in_does_not_take_the_first_reply() {
        let mut s = Fake::default();
        sign_in(&mut s, "openai-codex");
        cancel_oauth(&mut s);
        sign_in(&mut s, "nous");
        let paths: Vec<String> = s.acts.iter().filter_map(|a| if let Action::Post { path, .. } = a { Some(path.clone()) } else { None }).collect();
        for (path, session) in paths.into_iter().zip(["codex", "nous"]) {
            assert_eq!(oauth(&s).session, "");
            s.shell.store_post(path, Ok(json!({"session_id": session, "user_code": "AB-12"})));
            oauth_step(&mut s);
        }
        assert_eq!(oauth(&s).session, "nous");
    }

    fn list() -> Value {
        json!([{"name": "openrouter", "label": "OpenRouter", "worker_capability": "full_stack"}])
    }

    /// A second open waits for its own list: the error of the first open does not show.
    #[test]
    fn a_second_open_does_not_show_the_old_error() {
        let mut s = Fake::default();
        let mut tx = Tx::default();
        begin(&mut s, &mut tx);
        s.shell.store_get(PROVIDERS.into(), Err("offline".into()));
        assert!(load(&mut s, &mut tx));
        assert_eq!(local_str(&s, LOAD), "done");
        assert!(!local_str(&s, LOAD_ERROR).is_empty());
        end(&mut s);

        begin(&mut s, &mut tx);
        assert!(!load(&mut s, &mut tx));
        assert_eq!((local_str(&s, LOAD), local_str(&s, LOAD_ERROR)), ("providers", ""));
        s.shell.store_get(PROVIDERS.into(), Ok(list()));
        assert!(load(&mut s, &mut tx));
        assert_eq!((local_str(&s, LOAD), local_str(&s, LOAD_ERROR)), ("probes", ""));
        end(&mut s);

        // A new error shows, also when an older list is there.
        begin(&mut s, &mut tx);
        assert!(!load(&mut s, &mut tx));
        s.shell.store_get(PROVIDERS.into(), Err("offline".into()));
        assert!(load(&mut s, &mut tx));
        assert!(!local_str(&s, LOAD_ERROR).is_empty());
    }

    /// Each close clears the typed key and the pasted sign-in code.
    #[test]
    fn a_close_clears_the_typed_secrets() {
        let mut s = Fake::default();
        s.shell.store_get(PROVIDERS.into(), Ok(list()));
        let key = key_field("openrouter");
        *s.field_mut(&key) = rune::TextEdit::new("typed-key");
        *s.field_mut(PASTE) = rune::TextEdit::new("typed-code");
        finish_skip(&mut s);
        assert_eq!((s.fields[&key].text.as_str(), s.fields[PASTE].text.as_str()), ("", ""));
    }

    /// A finished sign-in asks the app to read the session config and the diagnostics again.
    #[test]
    fn configured_sends_config_changed() {
        let mut s = Fake::default();
        finish_configured(&mut s);
        assert!(s.acts.iter().any(|a| matches!(a, Action::Command(c) if c == "config-changed")));
    }
}
