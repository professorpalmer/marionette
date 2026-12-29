//! The Encrypted sessions group (React `components/EncryptedSessions.tsx`).
//!
//! React reads two things at mount: the key state from the desktop bridge
//! (`harnessIPC.seal.status`) and the backend state (`GET /api/seal/status`). Each change
//! (`enable`, `disable`, `setStrict`, `recover`) is a bridge call, then both reads again. Here each bridge
//! call is a post to `/bridge/desktop/seal.<call>`, and the reply is in `shell.posted`. The
//! status post goes after the change post, in the same lane of the app, so it reads the result.
//! The app fetches [`STATUS`] again after each post that works.

use marionette_ui::settings::{self, ButtonKind, Row};
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, TextEdit, Tx, col, el, row, text};
use serde_json::{Value, json};

use crate::{font, focus_reveal, mono_font, radius};

/// `GET /api/seal/status`: `{configured, enabled, unlocked, credentials_sealed, credentials_locked}`.
pub const STATUS: &str = "/api/seal/status";

/// `marionette_client::DESKTOP_BRIDGE`. The page crate does not depend on the client crate.
fn bridge(call: &str) -> String {
    format!("/bridge/desktop/seal.{call}")
}

/// `shell.local` keys.
const CODE: &str = "safety.seal.code";
const CODE_FOCUS: &str = "safety.seal.code_focus";
const COPIED: &str = "safety.seal.copied";
/// The last change call ([`CHANGES`]), for its error line.
const LAST: &str = "safety.seal.last";

const CODE_KEY: &str = "safety-seal-code";
/// The disc of a `list-disc` item at 10 px.
const DISC: f32 = 3.5;
const SWITCH_KEY: &str = "safety-seal-switch";
const STRICT_KEY: &str = "safety-seal-strict-switch";
const CHANGES: [&str; 4] = ["enable", "disable", "setStrict", "recover"];

const DESCRIPTION: &str = "New sessions are encrypted on disk with a key in your OS key store. Existing sessions do not change.";
const FAILED: &str = "The request failed. Try again.";
const READ_FAILED: &str = "Could not read the encryption status.";

const ENCRYPTED: [&str; 4] = [
    "Encrypted: transcripts, titles, drafts, attachments, tool output, search index, todos, goal, scratch, and memory that encrypted sessions save.",
    "Not encrypted: your workspace files, and what providers and MCP servers receive.",
    "Not encrypted unless strict: worker jobs, flows, the browser profile, the history of CLI pilots, and wiki pages.",
    "Deleting an encrypted session destroys its key.",
];

fn post<S: ShellHost>(s: &mut S, call: &str, args: Value) {
    s.act(Action::Post { path: bridge(call), body: json!({ "args": args }) });
}

/// `load()`: the key state again. The backend state follows the post (`WANTS`).
fn load<S: ShellHost>(s: &mut S) {
    post(s, "status", json!([]));
}

/// The state of a mount: no error, no recovery code, an empty field.
pub(crate) fn mount<S: ShellHost>(s: &mut S) {
    for call in CHANGES.into_iter().chain(["status"]) {
        s.act(Action::ForgetPost(bridge(call)));
    }
    s.act(Action::Local(LAST.into(), Value::Null));
    s.act(Action::Local(COPIED.into(), Value::Null));
    *s.field_mut(CODE) = TextEdit::new("");
    load(s);
}

/// `run(action)`: the change, then the reads.
fn run<S: ShellHost>(s: &mut S, call: &'static str, args: Value) {
    s.act(Action::ForgetPost(bridge(call)));
    s.act(Action::Local(LAST.into(), json!(call)));
    post(s, call, args);
    load(s);
}

fn busy(shell: &marionette_ui::Shell) -> bool {
    CHANGES.iter().any(|c| shell.is_posting(&bridge(c)))
}

/// The error line: the error of the last change, else of the status read.
fn error_text(shell: &marionette_ui::Shell) -> Option<String> {
    let from = |call: &str| match shell.posted(&bridge(call)) {
        Some(Ok(v)) if v["ok"] == false => Some(v["error"].as_str().unwrap_or(FAILED).to_owned()),
        Some(Err(_)) => Some(FAILED.to_owned()),
        _ => None,
    };
    // React `run`: the error of the change, then `load()` sets the error of the status read.
    if let Some(last) = shell.local(LAST).and_then(Value::as_str)
        && shell.is_posting(&bridge(last))
    {
        return None;
    }
    if let Some(Ok(v)) = shell.posted(&bridge("status"))
        && v["ok"] == false
    {
        return Some(v["error"].as_str().unwrap_or(FAILED).to_owned());
    }
    if shell.get(STATUS).is_none() && shell.get_error(STATUS).is_some() {
        return Some(READ_FAILED.to_owned());
    }
    shell.local(LAST).and_then(Value::as_str).and_then(from)
}

/// The recovery code of the last `enable`, until the user dismisses it.
fn recovery_code(shell: &marionette_ui::Shell) -> Option<String> {
    match shell.posted(&bridge("enable")) {
        Some(Ok(v)) if v["ok"] == true => v["recoveryCode"].as_str().filter(|c| !c.is_empty()).map(str::to_owned),
        _ => None,
    }
}

fn small(key: &str, words: &str, color: rune::Color) -> El {
    text(words.to_owned()).key(key.to_owned()).font(font(10.0, 400.0)).color(color).wrap()
}

fn button<S: ShellHost>(key: &str, label: &str, kind: ButtonKind, disabled: bool, on_press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    settings::button::<S>(key, label, kind, disabled, on_press).focus_ring(2.0, -2.0, colors().accent).press_on_return().on_focus_change(focus_reveal::<S>(key))
}

fn unlock<S: ShellHost>(s: &mut S) {
    let code = s.field(CODE).map(|f| f.text.to_string()).unwrap_or_default();
    if busy(s.shell()) || code.trim().is_empty() {
        return;
    }
    run(s, "recover", json!([code]));
}

/// The box with the new recovery code.
fn recovery_box<S: ShellHost>(s: &S, code: &str) -> El {
    let c = colors();
    let copied = s.shell().local(COPIED).and_then(Value::as_bool).unwrap_or(false);
    let copy_text = code.to_owned();
    let buttons = row()
        .key("safety-seal-code-buttons")
        .gap(rem(0.75))
        .child(button::<S>("safety-seal-copy", if copied { "Copied" } else { "Copy" }, ButtonKind::Primary, false, move |_s: &mut S, tx: &mut Tx| {
            tx.copy_then(copy_text.clone(), |s: &mut S, res, _tx: &mut Tx| s.act(Action::Local(COPIED.into(), json!(res.is_ok()))));
        }))
        .child(button::<S>("safety-seal-saved", "I saved the code", ButtonKind::Quiet, false, |s: &mut S, _tx: &mut Tx| {
            s.act(Action::ForgetPost(bridge("enable")));
            s.act(Action::Local(COPIED.into(), Value::Null));
        }));
    col()
        .key("safety-seal-recovery")
        .w_full()
        .gap(rem(0.5))
        .padding(rem(0.625) + 1.0)
        .radius(settings::radius_md())
        .border(1.0, c.warn.alpha(0.6))
        .child(
            text("Save this recovery code now. It shows one time only. Without it, a lost OS key store makes encrypted sessions unreadable.".to_owned())
                .key("safety-seal-recovery-text")
                .font(font(11.0, 400.0))
                .color(c.txt)
                .wrap(),
        )
        .child(text(code.to_owned()).key("safety-seal-recovery-code").font(mono_font(13.0)).color(c.txt).wrap().selectable(true))
        .child(buttons)
}

/// The form that unlocks with the recovery code.
fn unlock_form<S: ShellHost>(s: &S, busy: bool) -> El {
    let c = colors();
    let edit = s.field(CODE).cloned().unwrap_or_default();
    let empty = edit.text.to_string().trim().is_empty();
    let focused = s.shell().local(CODE_FOCUS).and_then(Value::as_bool).unwrap_or(false);
    let input = rune::text_input(&edit, mono_font(11.0))
        .key(CODE_KEY)
        .label("Recovery code".to_owned())
        .single_line()
        .spellcheck(false)
        .grow(1.0)
        .min_w(0.0)
        .px(rem(0.5))
        .py(rem(0.125))
        .radius(radius())
        .fill(c.panel)
        .border(1.0, if focused { c.accent } else { c.edge })
        .border_layout()
        .color(c.txt)
        .caret(c.txt, c.shell_selection)
        .no_focus_ring()
        .on_edit(|s: &mut S| s.field_mut(CODE))
        .on_submit(|s: &mut S, _tx: &mut Tx| unlock(s))
        .on_focus_change(|s: &mut S, on: bool, tx: &mut Tx| {
            s.act(Action::Local(CODE_FOCUS.into(), json!(on)));
            if on {
                crate::reveal::<S>(tx, CODE_KEY);
            }
        });
    col()
        .key("safety-seal-form")
        .w_full()
        .gap(rem(0.375))
        .child(small(
            "safety-seal-locked",
            "Encrypted sessions are locked: the OS key store did not give the key. Enter your recovery code to unlock them.",
            c.warn,
        ))
        .child(
            row()
                .key("safety-seal-form-row")
                .w_full()
                .items_center()
                .gap(rem(0.5))
                .child(input)
                .child(button::<S>("safety-seal-unlock", "Unlock", ButtonKind::Primary, busy || empty, |s: &mut S, _tx: &mut Tx| unlock(s))),
        )
}

/// One `<li>` of `list-disc pl-4`: the disc in the padding, then the text.
fn item(i: usize, words: &str) -> El {
    let c = colors();
    let size = 10.0;
    let disc = DISC;
    row()
        .key(format!("safety-seal-li-{i}"))
        .w_full()
        .items_start()
        .child(
            el().key(format!("safety-seal-li-{i}-mark")).w(rem(1.0)).h(size * 1.5).child(
                el().absolute(rem(1.0) - 8.0 - disc, (size * 1.5 - disc) / 2.0).w(disc).h(disc).radius(disc / 2.0).fill(c.faint),
            ),
        )
        .child(text(words.to_owned()).key(format!("safety-seal-li-{i}-text")).font(font(size, 400.0)).color(c.faint).wrap().grow(1.0).min_w(0.0))
}

/// The group.
pub fn group<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let shell = s.shell();
    let keys = match shell.posted(&bridge("status")) {
        Some(Ok(v)) if v["ok"] == true => Some(v.clone()),
        _ => None,
    };
    let backend = shell.get(STATUS).filter(|v| v.is_object()).cloned();
    let error = error_text(shell);
    let (Some(keys), Some(backend)) = (keys, backend) else {
        let state = error.unwrap_or_else(|| "Loading...".to_owned());
        return settings::group(
            "encrypted-sessions",
            Some("Encrypted sessions"),
            Some(DESCRIPTION),
            vec![Row::new("safety-encrypt", "Encrypt new sessions").state(&state).build()],
        );
    };
    let busy = busy(shell);
    let no_store = keys["protection"] == "none";
    let configured = keys["configured"] == true;
    let enabled = keys["enabled"] == true;
    let locked = configured && backend["unlocked"] != true;
    let state = if no_store {
        "Not available"
    } else if locked {
        "Locked"
    } else if enabled {
        "On"
    } else {
        "Off"
    };
    let mut row_el = Row::new("safety-encrypt", "Encrypt new sessions")
        .description(if no_store {
            "This system has no OS key store (Keychain, Credential Manager, or Secret Service)."
        } else {
            "The model still gets the full conversation."
        })
        .state(state);
    // A switch that is on with no key stops each new chat, so the user can always turn it off.
    if !no_store || enabled {
        // A second "enable" drops the code box, and the next reply has no code.
        let off = busy || (!enabled && (locked || recovery_code(shell).is_some()));
        row_el = row_el.control(settings::switch::<S>(SWITCH_KEY, enabled, "Encrypt new sessions", off, |s: &mut S, on: bool| {
            run(s, if on { "enable" } else { "disable" }, json!([]));
        }).on_focus_change(focus_reveal::<S>(SWITCH_KEY)));
    }
    // React renders the child `div` for any list of children, so the box is there even when no
    // line shows.
    let mut lines = Vec::new();
    if let Some(code) = recovery_code(shell) {
        lines.push(recovery_box(s, &code));
    }
    if locked && keys["recoverable"] != false {
        lines.push(unlock_form(s, busy));
    }
    if let Some(e) = &error {
        lines.push(small("safety-seal-error", e, c.risk).role("alert"));
    }
    let first = row_el.child(col().key("safety-seal-lines").w_full().children(lines)).build();
    let mut rows = vec![first];
    if enabled && !locked && keys["recoverable"] == false && recovery_code(shell).is_none() {
        let make = button::<S>("safety-seal-make-code", "Make a code", ButtonKind::Quiet, busy, |s: &mut S, _tx: &mut Tx| run(s, "enable", json!([])));
        rows.push(
            Row::new("safety-seal-no-code", "Recovery code")
                .description("Without a code, encrypted sessions stay unreadable if this system loses its key store.")
                .state("None")
                .control(make)
                .build(),
        );
    }
    if enabled {
        let strict = settings::switch::<S>(STRICT_KEY, keys["strict"] == true, "Strict encryption", busy, |s: &mut S, on: bool| run(s, "setStrict", json!([on])));
        rows.push(
            Row::new("safety-seal-strict", "Strict encryption")
                .description("New encrypted sessions get no feature that keeps its own plain files: flows, the browser tool, CLI pilots, CLI workers, and wiki capture.")
                .control(strict.on_focus_change(focus_reveal::<S>(STRICT_KEY)))
                .build(),
        );
    }
    let (kept, how) = if backend["credentials_locked"] == true {
        ("Locked", "The OS key store did not give the key. Allow Marionette there and start it again, or enter your API keys again.")
    } else if backend["credentials_sealed"] == true {
        ("Encrypted", "Your API keys and sign-ins are encrypted with a key in your OS key store.")
    } else {
        ("Not encrypted", "Your API keys and sign-ins are in a file that only your user account can read.")
    };
    let saved_keys = Row::new("safety-seal-keys", "Saved API keys").description(how).state(kept).build();
    rows.push(saved_keys);
    let list = col().key("safety-seal-list").w_full().gap(rem(0.125)).children(ENCRYPTED.iter().enumerate().map(|(i, w)| item(i, w)).collect::<Vec<_>>());
    rows.push(Row::new("safety-seal-what", "What is encrypted").child(list).build());
    settings::group("encrypted-sessions", Some("Encrypted sessions"), Some(DESCRIPTION), rows)
}
