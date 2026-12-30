//! Dictation in the composer (React `DictationButton.tsx`, the keys and the text of
//! `lib/useDictation.ts`, `lib/dictationText.ts`): the mic button in each phase, the error line
//! under the message box, the keys, and the spoken text in the message box.
//!
//! The engine runs in `mn_access::voice` (an app poll). It keeps its state in
//! `shell.local[STATE]`. This module writes the anchor (the text before and after the caret) when
//! dictation starts, asks for a stop with [`STOP`], and writes each new spoken text into the box
//! with an `on_mount` hook (a hidden element keyed by the text count).

use super::{ACTION_H, BORDER, ComposerHost, FIELD_KEY, MIC, body, enter, hovered, inner_gap, px2, quiet, small_radius, submit, track_hover};
use crate::context_panel::LOADER;
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{El, Key, KeyEvent, Tx, el, icon, row, text};
use serde_json::{Value, json};

/// `mn_access::voice::STATE` and `STOP`. The feature crates do not depend on each other, so the
/// keys are written twice.
pub(crate) const STATE: &str = "composer.dictation";
const STOP: &str = "composer.dictation.stop";
/// The text before and after the caret when dictation started (`DictationAnchor`), and the chat it
/// is from (`session`). A send button adds `submit`: the draft goes out also with no spoken text.
const ANCHOR: &str = "composer.dictation.anchor";
/// The last text count that the message box took (`n`), the text of the box at the start or after
/// the last write (`shown`), and whether dictation wrote into the box (`wrote`,
/// `written.current !== null`).
const APPLIED: &str = "composer.dictation.applied";
/// When a Cmd+Shift+D press that started dictation went down (`heldFrom`), in seconds.
const HELD: &str = "composer.dictation.held";
/// The Electron call of "Open Microphone settings".
const OPEN_SETTINGS: &str = "/bridge/desktop/voice.openMicrophoneSettings";
/// `mn_access::voice::MODEL`: the download of the speech model.
const MODEL: &str = "voice.model";
const DOWNLOAD: &str = "/bridge/desktop/voice.download";
/// `HOLD_TO_TALK_MS`.
const HOLD_TO_TALK: f64 = 0.4;

const LABEL_TYPE: TextStyle = tokens::ui(10.5, 500.0).lh(15.75);
const ERROR_TYPE: TextStyle = tokens::ui(11.0, 400.0).lh(16.5);

/// `DictationState`.
#[derive(Clone, Debug, PartialEq)]
pub(crate) enum Phase {
    Idle,
    Starting,
    Listening { level: f32 },
    Finishing,
    Error { message: String, mic_denied: bool },
    /// This computer needs the speech model first.
    Model,
}

pub(crate) fn phase<S: ShellHost>(s: &S) -> Phase {
    let Some(v) = s.shell().local(STATE) else { return Phase::Idle };
    match v.get("phase").and_then(Value::as_str) {
        Some("starting") => Phase::Starting,
        Some("listening") => Phase::Listening { level: v.get("level").and_then(Value::as_f64).unwrap_or(0.0) as f32 },
        Some("finishing") => Phase::Finishing,
        Some("error") if v.get("model").and_then(Value::as_bool) == Some(true) => Phase::Model,
        Some("error") => Phase::Error {
            message: v.get("message").and_then(Value::as_str).unwrap_or("Dictation failed.").to_owned(),
            mic_denied: v.get("mic_denied").and_then(Value::as_bool).unwrap_or(false),
        },
        _ => Phase::Idle,
    }
}

/// True while dictation runs (`active`): the message box is read-only.
pub(crate) fn active<S: ShellHost>(s: &S) -> bool {
    matches!(phase(s), Phase::Starting | Phase::Listening { .. } | Phase::Finishing)
}

/// True while the error line shows.
pub(crate) fn shows_error<S: ShellHost>(s: &S) -> bool {
    matches!(phase(s), Phase::Error { .. } | Phase::Model)
}

/// `label(state)`: the word beside the icon while dictation runs.
fn label(p: &Phase) -> Option<&'static str> {
    match p {
        Phase::Starting => Some("Starting\u{2026}"),
        Phase::Listening { .. } => Some("Listening\u{2026}"),
        Phase::Finishing => Some("Finishing\u{2026}"),
        Phase::Idle | Phase::Error { .. } | Phase::Model => None,
    }
}

/// `toggle`. A press that starts dictation keeps the text around the caret (`anchorAt`).
fn toggle<S: ComposerHost>(s: &mut S) {
    if matches!(phase(s), Phase::Idle | Phase::Error { .. } | Phase::Model) {
        let e = s.edit();
        let (start, end) = e.range();
        let anchor = json!({"before": e.text[..start], "after": e.text[end..], "session": s.shell().active});
        let shown = e.text.clone();
        s.act(Action::Local(ANCHOR.into(), anchor));
        // A dictation that failed after a partial text left `wrote` set.
        let n = s.shell().local(APPLIED).and_then(|v| v.get("n")).and_then(Value::as_u64).unwrap_or(0);
        s.act(Action::Local(APPLIED.into(), json!({"n": n, "wrote": false, "shown": shown})));
    }
    s.act(Action::Command("dictate".into()));
}

/// Asks the engine to finish: Enter sends after it, Escape does not.
pub(crate) fn stop<S: ShellHost>(s: &mut S, send: bool) {
    let n = s.shell().local(STOP).and_then(|v| v.get("n")).and_then(Value::as_u64).unwrap_or(0) + 1;
    s.act(Action::Local(STOP.into(), json!({"n": n, "send": send})));
}

/// A press on Send, Steer or Resubmit while dictation runs: it finishes, then the draft goes out.
pub(crate) fn stop_and_submit<S: ShellHost>(s: &mut S) {
    let mut anchor = s.shell().local(ANCHOR).cloned().unwrap_or_else(|| json!({}));
    anchor["submit"] = json!(true);
    s.act(Action::Local(ANCHOR.into(), anchor));
    stop(s, true);
}

/// The key of a chord, lower case: `Key::Command` (Cmd held) or a one-character `Key::Text`.
fn chord_char(key: &KeyEvent) -> Option<char> {
    match &key.key {
        Key::Command(c) => Some(c.to_ascii_lowercase()),
        Key::Text(t) if t.chars().count() == 1 => t.chars().next().map(|c| c.to_ascii_lowercase()),
        _ => None,
    }
}

/// `isDictationShortcut`: Meta or Control, with Shift, without Alt, and the D key.
fn is_shortcut(key: &KeyEvent) -> bool {
    let m = key.mods;
    (m.cmd || m.ctrl || m.logo) && m.shift && !m.alt && chord_char(key) == Some('d')
}

/// The dictation shortcut on the whole window (the React `keydown` listener on `window`): a
/// press toggles; a press that starts dictation and is held 400 ms is hold-to-talk. The composer
/// dock runs it as its key layer, so it works where the focus is outside the composer.
pub(crate) fn on_shortcut<S: ComposerHost>(s: &mut S, key: &KeyEvent, tx: &mut Tx) -> bool {
    if !is_shortcut(key) {
        return false;
    }
    if tx.key_repeat() {
        return true;
    }
    let idle = matches!(phase(s), Phase::Idle | Phase::Error { .. });
    let at = if idle { json!(s.shell().now) } else { Value::Null };
    s.act(Action::Local(HELD.into(), at));
    toggle(s);
    true
}

/// The keys of the composer: the shortcut, and while dictation runs, Enter in the message box
/// finishes and sends, and Escape finishes (`handleKey`).
pub(crate) fn on_key<S: ComposerHost>(s: &mut S, key: &KeyEvent, tx: &mut Tx) -> bool {
    if on_shortcut(s, key, tx) {
        return true;
    }
    if !active(s) || !tx.focused().is_some_and(|k| k.ends_with(FIELD_KEY)) {
        return false;
    }
    match key.key {
        Key::Enter if !key.mods.shift => {
            stop(s, true);
            true
        }
        Key::Escape => {
            stop(s, false);
            true
        }
        _ => false,
    }
}

/// `releasesShortcut`: the release of D, Cmd, Ctrl or Shift after a hold of 400 ms finishes.
pub(crate) fn on_key_up<S: ComposerHost>(s: &mut S, key: &KeyEvent, _: &mut Tx) -> bool {
    let Some(from) = s.shell().local(HELD).and_then(Value::as_f64) else { return false };
    let release = chord_char(key) == Some('d') || matches!(key.key, Key::Modifier { .. });
    if !release {
        return false;
    }
    s.act(Action::Local(HELD.into(), Value::Null));
    if s.shell().now - from >= HOLD_TO_TALK {
        stop(s, false);
    }
    false
}

/// The mic button. Quiet while idle or after an error; `bg-risk/15 border-risk/40 text-risk`
/// while it runs, with a spinner (or the level dot while it listens) and the phase word.
pub(crate) fn mic<S: ComposerHost>(s: &S, words: bool) -> El {
    let c = colors();
    let p = phase(s);
    let pressed = matches!(p, Phase::Listening { .. } | Phase::Starting);
    let name = if pressed { "Finish dictating" } else { "Dictate" };
    let hot = hovered(s, "mic");
    let Some(word) = label(&p) else {
        let b = quiet("mic", name, hot)
            // The global `:focus-visible` rule of the webapp: a 2 px accent outline, offset -2 px.
            .focus_ring(2.0, -2.0, c.accent)
            .child(icon(&MIC, 10.0).color(if hot { c.muted } else { c.faint }))
            .on_key(|s: &mut S, key: &KeyEvent, tx: &mut Tx| enter(s, key, tx, toggle))
            .on_press(|s: &mut S, _: &mut Tx| toggle(s));
        return track_hover::<S>(b, "mic");
    };
    let lead = match p {
        // The level dot: `scale(0.55 + min(1, level) * 0.75)` of 7 px.
        Phase::Listening { level } => {
            let d = 7.0 * (0.55 + level.clamp(0.0, 1.0) * 0.75);
            el().w(7.0).h(7.0).center().child(el().w(d).h(d).radius(d).fill(c.risk))
        }
        // `Loader2 animate-spin`: one turn each second.
        _ => icon(&LOADER, 10.0).key("mic-spin").color(c.risk).looping(rune::LoopSpec::rotation(1.0)),
    };
    let b = row()
        .key("mic")
        .role("button")
        .label(name)
        .h(ACTION_H)
        .px(px2() + BORDER)
        .gap(inner_gap())
        .center_y()
        .radius(small_radius())
        .border(1.0, c.risk.alpha(0.4))
        .fill(c.risk.alpha(0.15))
        .child(lead)
        .children(words.then(|| text(word).font(body(LABEL_TYPE)).color(c.risk)));
    let b = if p == Phase::Finishing {
        b.opacity(0.6).disabled(true).focusable(false)
    } else {
        b.cursor(rune::Cursor::Pointer)
            .focusable(true)
            .focus_ring(2.0, -2.0, c.accent)
            .on_key(|s: &mut S, key: &KeyEvent, tx: &mut Tx| enter(s, key, tx, toggle))
            .on_press(|s: &mut S, _: &mut Tx| toggle(s))
    };
    // The hover stays with the button across phases, as CSS `:hover` does.
    track_hover::<S>(b, "mic")
}

/// A text button of the error line, with the hover color.
fn link<S: ShellHost>(s: &S, key: &'static str, word: &'static str, ink: rune::Color, hover: rune::Color, underline: bool) -> El {
    let hot = hovered(s, key);
    let color = if hot { hover } else { ink };
    let b = row()
        .key(key)
        .role("button")
        .label(if key == "dictation-dismiss" { "Dismiss dictation error" } else { word })
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(2.0, -2.0, colors().accent)
        .child(text(word).font(body(ERROR_TYPE)).color(color).nowrap())
        .children(underline.then(|| el().pin(Some(0.0), None, Some(0.0), Some(2.0)).h(1.0).fill(color).a11y_hidden()));
    track_hover::<S>(b, key)
}

/// `DictationError`: one line under the message box, `text-ui-11 text-risk px-3 pt-1`, with
/// "Open Microphone settings" when the microphone is off, and "Dismiss".
/// The model line has the same place: the offer, the progress, and the end of the download.
pub(crate) fn error_line<S: ComposerHost>(s: &S) -> Option<El> {
    let c = colors();
    let (message, mic_denied, ink, step) = match phase(s) {
        Phase::Error { message, mic_denied } => (message, mic_denied, c.risk, None),
        Phase::Model => {
            let (message, failed, step) = model_line(s.shell().local(MODEL));
            (message, false, if failed { c.risk } else { c.muted }, step)
        }
        _ => return None,
    };
    let step = step.map(|(word, loads)| {
        let act = if loads { download::<S> } else { toggle::<S> };
        link(s, "dictation-model", word, c.txt, c.accent, true)
            .on_key(move |s: &mut S, key: &KeyEvent, tx: &mut Tx| enter(s, key, tx, act))
            .on_press(move |s: &mut S, _: &mut Tx| act(s))
    });
    // The link opens a macOS page. On the other systems the message names the settings.
    let open = (mic_denied && s.shell().facts.platform == "darwin").then(|| {
        link(s, "dictation-open-settings", "Open Microphone settings", c.risk, c.txt, true)
            .on_key(|s: &mut S, key: &KeyEvent, tx: &mut Tx| enter(s, key, tx, open_settings))
            .on_press(|s: &mut S, _: &mut Tx| open_settings(s))
    });
    let dismiss = link(s, "dictation-dismiss", "Dismiss", c.faint, c.muted, false)
        .on_key(|s: &mut S, key: &KeyEvent, tx: &mut Tx| enter(s, key, tx, dismiss))
        .on_press(|s: &mut S, _: &mut Tx| dismiss(s));
    Some(
        row()
            .key("dictation-error")
            .role("alert")
            .w_full()
            .px(tokens::rem(0.75))
            .pt(tokens::rem(0.25))
            .gap(tokens::rem(0.5))
            .center_y()
            .child(text(message).font(body(ERROR_TYPE)).color(ink).wrap().shrink())
            .children(open)
            .children(step)
            .child(dismiss),
    )
}

/// The text of the model line, whether it is a failure, and its button (true: it starts a download).
fn model_line(model: Option<&Value>) -> (String, bool, Option<(&'static str, bool)>) {
    let get = |k: &str| model.and_then(|m| m.get(k));
    match get("state").and_then(Value::as_str) {
        Some("loading") => (format!("Downloading the speech model: {}%", get("percent").and_then(Value::as_u64).unwrap_or(0)), false, None),
        Some("ready") => ("Dictation is ready.".into(), false, Some(("Start", false))),
        Some("failed") => (format!("The speech model did not download. {}", get("error").and_then(Value::as_str).unwrap_or("")), true, Some(("Try again", true))),
        _ => ("Dictation needs one download of 335 MB. Your voice stays on this computer.".into(), false, Some(("Download", true))),
    }
}

fn download<S: ShellHost>(s: &mut S) {
    s.act(Action::PostOnly { path: DOWNLOAD.into(), body: json!({"args": []}) });
}

fn open_settings<S: ShellHost>(s: &mut S) {
    s.act(Action::Post { path: OPEN_SETTINGS.into(), body: json!({"args": []}) });
}

/// `dismiss`: the error goes; the counts stay.
fn dismiss<S: ShellHost>(s: &mut S) {
    let mut v = s.shell().local(STATE).cloned().unwrap_or_else(|| json!({}));
    v["phase"] = json!("idle");
    s.act(Action::Local(STATE.into(), v));
}

/// `spliceDictation`: the message with the spoken text at the anchor, a space on each side where
/// a word touches it, and the caret after the spoken text (a byte index).
pub(crate) fn splice(before: &str, after: &str, spoken: &str) -> (String, usize) {
    let text = spoken.trim();
    if text.is_empty() {
        return (format!("{before}{after}"), before.len());
    }
    let lead = if !before.is_empty() && !before.ends_with(char::is_whitespace) { " " } else { "" };
    let tail = if !after.is_empty() && !after.starts_with(|c: char| c.is_whitespace() || ".,;:!?)".contains(c)) { " " } else { "" };
    let head = format!("{before}{lead}{text}");
    let caret = head.len();
    (format!("{head}{tail}{after}"), caret)
}

/// True when the anchor is from the active chat. The text of another chat must not go into this
/// message box.
fn belongs(anchor: &Value, active: Option<&str>) -> bool {
    anchor.get("session").is_none_or(|v| v.as_str() == active)
}

/// A spoken text for the message box: its count, and what the last text of a dictation does.
struct Spoken {
    n: u64,
    text: String,
    write: bool,
    last: bool,
    send: bool,
}

/// Writes a spoken text at the anchor (`write`), and at the end focuses the box and sends.
fn apply<S: ComposerHost>(s: &mut S, new: &Spoken, tx: &mut Tx) {
    let applied = s.shell().local(APPLIED).cloned().unwrap_or_else(|| json!({}));
    if applied.get("n").and_then(Value::as_u64).unwrap_or(0) >= new.n {
        return;
    }
    let mut anchor = s.shell().local(ANCHOR).cloned().unwrap_or_else(|| json!({}));
    if !belongs(&anchor, s.shell().active.as_deref()) {
        s.act(Action::Local(APPLIED.into(), json!({"n": new.n, "wrote": false})));
        return;
    }
    let pressed = anchor.get("submit").and_then(Value::as_bool) == Some(true);
    let mut shown = applied.get("shown").and_then(Value::as_str).map(str::to_owned);
    let mut wrote = applied.get("wrote").and_then(Value::as_bool) == Some(true) && applied.get("n").is_some();
    if new.write {
        let before = anchor.get("before").and_then(Value::as_str).unwrap_or("").to_owned();
        let mut after = anchor.get("after").and_then(Value::as_str).unwrap_or("").to_owned();
        // Text that came in at the end since the last write (a dropped file, a terminal selection)
        // stays there.
        let now = &s.edit().text;
        let added = shown.as_ref().filter(|t| *t != now).and_then(|t| now.strip_prefix(t.trim_end())).map(str::to_owned);
        if let Some(added) = added {
            after = format!("{}{added}", after.trim_end());
            anchor["after"] = json!(after);
            s.act(Action::Local(ANCHOR.into(), anchor));
        }
        let (value, caret) = splice(&before, &after, &new.text);
        let e = s.edit_mut();
        e.replace_text(value.clone());
        e.set_caret(caret);
        shown = Some(value);
        wrote = true;
    }
    // A new dictation starts with nothing written (`written.current = null`).
    s.act(Action::Local(APPLIED.into(), json!({"n": new.n, "wrote": wrote && !new.last, "shown": shown})));
    if new.last {
        tx.focus(FIELD_KEY, false);
        if new.send && (wrote || pressed) {
            submit(s, tx);
        }
    }
}

/// The hook that writes a new spoken text into the message box: a hidden element keyed by the
/// text count, so its `on_mount` runs once for each text (`write`, and at the end `focus` and
/// `send`).
pub(crate) fn apply_hook<S: ComposerHost>(s: &S) -> Option<El> {
    let v = s.shell().local(STATE)?;
    let n = v.get("n").and_then(Value::as_u64)?;
    let applied = s.shell().local(APPLIED).and_then(|a| a.get("n")).and_then(Value::as_u64).unwrap_or(0);
    if n <= applied {
        return None;
    }
    let text = v.get("text").and_then(Value::as_str).unwrap_or("").to_owned();
    let last = v.get("final").and_then(Value::as_bool) == Some(true);
    let write = !last || v.get("write").and_then(Value::as_bool) == Some(true);
    let send = last && v.get("send").and_then(Value::as_bool) == Some(true);
    let new = Spoken { n, text, write, last, send };
    Some(
        el().key(format!("dictation-apply-{n}"))
            .pin(Some(0.0), Some(0.0), None, None)
            .w(0.0)
            .h(0.0)
            .a11y_hidden()
            .on_mount(move |s: &mut S, tx: &mut Tx| apply(s, &new, tx)),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A host that applies `Local` and counts the sends and the steers.
    #[derive(Default)]
    struct Rec {
        shell: marionette_ui::Shell,
        edit: rune::TextEdit,
        spare: rune::TextEdit,
        busy: bool,
        sends: usize,
        steers: usize,
    }

    impl ShellHost for Rec {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            if let Action::Local(k, v) = action {
                self.shell.local.insert(k, v);
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.spare
        }
    }

    impl ComposerHost for Rec {
        fn edit(&self) -> &rune::TextEdit {
            &self.edit
        }
        fn edit_mut(&mut self) -> &mut rune::TextEdit {
            &mut self.edit
        }
        fn busy(&self) -> bool {
            self.busy
        }
        fn send(&mut self, _: &mut Tx) {
            self.sends += 1;
        }
        fn steer(&mut self, _: bool, _: &mut Tx) {
            self.steers += 1;
        }
        fn stop(&mut self, _: &mut Tx) {}
    }

    fn dictating(session: &str, draft: &str) -> Rec {
        let mut s = Rec { edit: rune::TextEdit::new(draft), ..Rec::default() };
        s.shell.active = Some(session.into());
        let end = draft.len();
        s.edit.set_selection(end, end);
        toggle(&mut s);
        s
    }

    fn last_text() -> Spoken {
        Spoken { n: 1, text: "the bug".into(), write: true, last: true, send: true }
    }

    #[test]
    fn enter_in_a_dictation_sends_or_steers() {
        let mut s = dictating("a", "fix");
        apply(&mut s, &last_text(), &mut Tx::default());
        assert_eq!((s.edit.text.as_str(), s.sends, s.steers), ("fix the bug", 1, 0));
        // The same text does not go out again.
        apply(&mut s, &last_text(), &mut Tx::default());
        assert_eq!(s.sends, 1);

        let mut s = dictating("a", "fix");
        s.busy = true;
        apply(&mut s, &last_text(), &mut Tx::default());
        assert_eq!((s.edit.text.as_str(), s.sends, s.steers), ("fix the bug", 0, 1));
    }

    #[test]
    fn a_spoken_text_stays_out_of_another_chat() {
        let mut s = dictating("a", "fix");
        s.shell.active = Some("b".into());
        s.edit = rune::TextEdit::new("the draft of b");
        apply(&mut s, &last_text(), &mut Tx::default());
        assert_eq!((s.edit.text.as_str(), s.sends, s.steers), ("the draft of b", 0, 0));
        // It is taken, so it does not come back in chat a.
        s.shell.active = Some("a".into());
        apply(&mut s, &last_text(), &mut Tx::default());
        assert_eq!(s.edit.text, "the draft of b");
    }

    #[test]
    fn a_dictation_that_wrote_nothing_does_not_send() {
        let mut s = dictating("a", "fix");
        apply(&mut s, &Spoken { n: 1, text: "the".into(), write: true, last: false, send: false }, &mut Tx::default());
        // It fails with no last text. Enter ends the next one before a word.
        toggle(&mut s);
        apply(&mut s, &Spoken { n: 2, text: String::new(), write: false, last: true, send: true }, &mut Tx::default());
        assert_eq!((s.edit.text.as_str(), s.sends), ("fix the", 0));
        // A press on Send asks for the draft itself.
        toggle(&mut s);
        stop_and_submit(&mut s);
        apply(&mut s, &Spoken { n: 3, text: String::new(), write: false, last: true, send: true }, &mut Tx::default());
        assert_eq!((s.edit.text.as_str(), s.sends), ("fix the", 1));
    }

    #[test]
    fn a_dictation_replaces_the_selected_end_of_the_draft() {
        let mut s = Rec { edit: rune::TextEdit::new("fix the typo"), ..Rec::default() };
        s.edit.set_selection(8, 12);
        toggle(&mut s);
        apply(&mut s, &Spoken { n: 1, text: "bug".into(), write: true, last: false, send: false }, &mut Tx::default());
        assert_eq!(s.edit.text, "fix the bug");
    }

    #[test]
    fn text_added_during_a_dictation_stays() {
        let mut s = dictating("a", "fix");
        s.edit = rune::TextEdit::new("fix @a.rs ");
        apply(&mut s, &Spoken { n: 1, text: "the".into(), write: true, last: false, send: false }, &mut Tx::default());
        assert_eq!(s.edit.text, "fix the @a.rs ");
        s.edit = rune::TextEdit::new("fix the @a.rs @b.rs ");
        apply(&mut s, &Spoken { n: 2, ..last_text() }, &mut Tx::default());
        assert_eq!(s.edit.text, "fix the bug @a.rs @b.rs ");
    }

    #[test]
    fn splice_matches_react() {
        assert_eq!(splice("", "", "hello"), ("hello".into(), 5));
        assert_eq!(splice("fix", "", " the bug "), ("fix the bug".into(), 11));
        assert_eq!(splice("a ", "b", "x"), ("a x b".into(), 3));
        assert_eq!(splice("a", ".", "x"), ("a x.".into(), 3));
        assert_eq!(splice("keep", " me", "  "), ("keep me".into(), 4));
    }

    #[test]
    fn the_shortcut_is_cmd_shift_d() {
        let ev = |shift: bool, alt: bool| KeyEvent { key: Key::Command('d'), mods: rune::Mods { shift, alt, cmd: true, ..Default::default() } };
        assert!(is_shortcut(&ev(true, false)));
        assert!(!is_shortcut(&ev(false, false)));
        assert!(!is_shortcut(&ev(true, true)));
        // Ctrl+Shift+D (React reads `ctrlKey` too), with the key as text.
        let ctrl = KeyEvent { key: Key::Text("D".into()), mods: rune::Mods { shift: true, ctrl: true, ..Default::default() } };
        assert!(is_shortcut(&ctrl));
        let plain = KeyEvent { key: Key::Text("D".into()), mods: rune::Mods { shift: true, ..Default::default() } };
        assert!(!is_shortcut(&plain));
    }
}
