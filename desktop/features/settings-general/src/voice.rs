//! The "Voice" group (React `VoiceSettingsGroup.tsx`, `lib/voiceSettings.ts`).
//!
//! React keeps the voice choices in `localStorage["pmharness.voice"]`. This client keeps them in
//! `shell.local[VOICE]`, a storage key: the app saves it to disk, and dictation (`mn-access`)
//! reads the same key.

use crate::select::{self, Options};
use crate::{bridge, call, no_electron};
use marionette_ui::settings::{self, ButtonKind, Row};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::{El, Tx, text};
use serde_json::{Value, json};

/// `shell.local` key (`shell::STORAGE_PREFIX`): `{"engine", "language", "sendOnPhrase"}`, or the
/// same object as JSON text.
const VOICE: &str = "storage:pmharness.voice";
/// The whisper.cpp status of the backend.
const WHISPER_STATUS: &str = "/api/voice/status";

/// The space above and below the "Open Microphone settings" button in its line box, measured on
/// the 2x references at 1280 px wide.
const MIC_LINE_TOP: f32 = 2.5;
const MIC_LINE_BOTTOM: f32 = 1.0;
const MIC_LINE_WIDTH: f32 = 1280.0;
/// React puts the inline button in a `div` whose line box takes the body font (`font-size:
/// 0.8125rem`, Tailwind `line-height: 1.5`), so its strut is 1.21875 root px tall. With the system
/// font (ascent 0.952 em, descent 0.241 em) the strut baseline is 0.898 root px below the line top.
/// The root size follows the window width (`tokens::root_font`), so the space above the button grows
/// 0.898 px and the space below it 0.321 px for each root px.
const STRUT_LINE: f32 = 1.21875;
const STRUT_BASELINE: f32 = 0.898;

/// The space above and below the button at this window width.
fn mic_line_pad() -> (f32, f32) {
    let d = tokens::root_font() - tokens::root_font_at(MIC_LINE_WIDTH);
    ((MIC_LINE_TOP + STRUT_BASELINE * d).max(0.0), (MIC_LINE_BOTTOM + (STRUT_LINE - STRUT_BASELINE) * d).max(0.0))
}

/// `VOICE_ENGINES`: value and label.
const ENGINES: Options = &[("macos", "Built in"), ("whisper", "Whisper (local)")];
/// `mn_access::voice::MODEL`: the download of the speech model.
const MODEL: &str = "voice.model";
/// The help line of each engine. `helper` is the built-in one of this computer.
fn engine_help(engine: &str, helper: Option<&str>) -> String {
    marionette_ui::tokens::this_machine(match (engine, helper) {
        ("macos", Some("macos")) => "Apple speech on this Mac. Live text while you talk.",
        ("macos", Some("local")) => "Cohere Transcribe on this Mac. Live text while you talk.",
        ("macos", _) => "Speech to text on this Mac. Live text while you talk.",
        _ => "whisper.cpp on this Mac. Most accurate, text updates about each second.",
    })
}

/// `VOICE_LANGUAGES`: value and label.
const LANGUAGES: Options = &[
    ("en-US", "English (US)"),
    ("en-GB", "English (UK)"),
    ("de-DE", "German"),
    ("es-ES", "Spanish"),
    ("fr-FR", "French"),
    ("it-IT", "Italian"),
    ("ja-JP", "Japanese"),
    ("pt-BR", "Portuguese (Brazil)"),
    ("zh-CN", "Chinese (Simplified)"),
];

/// `VoiceSettings`.
struct Voice {
    engine: &'static str,
    language: &'static str,
    send_on_phrase: bool,
}

/// `readVoiceSettings`: the stored choices, each one checked, else the defaults.
fn voice<S: ShellHost>(s: &S) -> Voice {
    let raw = match s.shell().local(VOICE) {
        Some(Value::String(text)) => serde_json::from_str(text).unwrap_or(Value::Null),
        other => other.cloned().unwrap_or(Value::Null),
    };
    let engine = ENGINES.iter().find(|(v, _)| raw["engine"] == *v).map_or("macos", |(v, _)| *v);
    let language = LANGUAGES.iter().find(|(v, _)| raw["language"] == *v).map_or("en-US", |(v, _)| *v);
    Voice { engine, language, send_on_phrase: raw["sendOnPhrase"] == true }
}

/// `writeVoiceSettings(patch)`.
fn write<S: ShellHost>(s: &mut S, patch: Value) {
    let v = voice(s);
    let mut next = json!({"engine": v.engine, "language": v.language, "sendOnPhrase": v.send_on_phrase});
    if let (Some(n), Some(p)) = (next.as_object_mut(), patch.as_object()) {
        n.extend(p.clone());
    }
    s.act(Action::Local(VOICE.into(), next));
}

/// `readEngineStatus(engine)`: asks again.
fn check<S: ShellHost>(s: &mut S, engine: &str) {
    if engine == "macos" {
        call(s, "voice.status", json!([]));
    } else {
        s.act(Action::Refresh(WHISPER_STATUS.into()));
    }
}

/// Reads the engine state when the page mounts.
pub(crate) fn mount<S: ShellHost>(s: &mut S) {
    let engine = voice(s).engine;
    check(s, engine);
}

/// `EngineStatus`.
enum Status {
    Checking,
    Ready { detail: Option<String>, mic_denied: bool },
    Unavailable(String),
    /// The speech model is not on this computer: the state of its download, and whether to offer it.
    Model { state: String, offer: bool },
}

fn status<S: ShellHost>(s: &S, engine: &str) -> Status {
    let failed = || Status::Unavailable("The engine status did not load.".into());
    if engine == "macos" {
        let path = bridge("voice.status");
        if s.shell().is_posting(&path) {
            return Status::Checking;
        }
        let model = s.shell().local(MODEL).unwrap_or(&Value::Null);
        // The reply can be older than the download.
        let missing = |v: &Value| v["model"] == "missing" && model["state"] != "ready";
        return match s.shell().posted(&path) {
            None => Status::Checking,
            Some(Err(_)) => failed(),
            Some(Ok(v)) if missing(v) => match model["state"].as_str() {
                Some("loading") => Status::Model { state: format!("Downloading: {}%", model["percent"].as_u64().unwrap_or(0)), offer: false },
                Some("failed") => Status::Model { state: format!("The download failed. {}", model["error"].as_str().unwrap_or("")), offer: true },
                _ => Status::Model { state: "Needs one download of 335 MB".into(), offer: true },
            },
            Some(Ok(v)) if no_electron(v) => Status::Unavailable("On-device dictation needs the Marionette desktop app.".into()),
            Some(Ok(v)) if v["available"] != true && v["model"] != "missing" => {
                Status::Unavailable(v["reason"].as_str().filter(|r| !r.is_empty()).map_or_else(|| marionette_ui::tokens::this_machine("Not available on this Mac."), str::to_owned))
            }
            Some(Ok(v)) => {
                let denied = v["microphone"] == "denied" || v["microphone"] == "restricted";
                Status::Ready { detail: denied.then(|| "Microphone access is off".to_owned()), mic_denied: denied }
            }
        };
    }
    if s.shell().get_error(WHISPER_STATUS).is_some() {
        return failed();
    }
    match s.shell().get(WHISPER_STATUS) {
        None => Status::Checking,
        Some(v) if v["whisper"]["available"] != true => {
            Status::Unavailable(v["whisper"]["reason"].as_str().filter(|r| !r.is_empty()).unwrap_or("whisper.cpp is not set up.").to_owned())
        }
        Some(v) => Status::Ready { detail: v["whisper"]["model"].as_str().map(str::to_owned), mic_denied: false },
    }
}

/// `DICTATION_SHORTCUT_LABEL`.
fn shortcut<S: ShellHost>(s: &S) -> &'static str {
    if s.shell().facts.platform == "darwin" { "Cmd+Shift+D" } else { "Ctrl+Shift+D" }
}

/// The group.
pub(crate) fn group<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let v = voice(s);
    let st = status(s, v.engine);
    let state = match &st {
        Status::Checking => "Checking...".to_owned(),
        Status::Ready { detail, .. } => detail.clone().unwrap_or_else(|| "Ready".into()),
        Status::Unavailable(_) => "Not available".to_owned(),
        Status::Model { state, .. } => state.clone(),
    };
    let engine_select = select::select(s, "voice-engine", "Dictation engine", ENGINES, v.engine, false, false, |s: &mut S, engine| {
        write(s, json!({ "engine": engine }));
        check(s, engine);
    });
    let mut engine = Row::new("voice-row-engine", "Dictation engine").state(&state).control(engine_select);
    engine = match &st {
        Status::Unavailable(reason) => engine.description_el(text(reason.clone()).key("voice-row-engine-description").font(settings::font(11.0, 400.0)).color(c.warn).wrap()),
        _ => {
            let helper = s.shell().posted(&bridge("voice.status")).and_then(|r| r.as_ref().ok()).and_then(|v| v["engine"].as_str());
            engine.description(&engine_help(v.engine, helper))
        }
    };
    if let Status::Model { offer: true, .. } = st {
        engine = engine.child(settings::button::<S>("voice-model", "Download", ButtonKind::Primary, false, |s, _tx: &mut Tx| {
            s.act(Action::PostOnly { path: bridge("voice.download"), body: json!({"args": []}) });
        }));
    }
    if let Status::Ready { mic_denied: true, .. } = st {
        let open = settings::button::<S>("voice-open-mic", "Open Microphone settings", ButtonKind::Quiet, false, |s, _tx: &mut Tx| {
            s.act(Action::PostOnly { path: bridge("voice.openMicrophoneSettings"), body: json!({"args": []}) });
        });
        // React puts the inline button in a `div`, whose line box has the taller line of the body
        // font (see `mic_line_pad`).
        let (top, bottom) = mic_line_pad();
        engine = engine.child(rune::el().key("voice-open-mic-line").pt(top).pb(bottom).child(open));
    }
    let language = Row::new("voice-row-language", "Language")
        .description("The language you speak.")
        .control(select::select(s, "voice-language", "Dictation language", LANGUAGES, v.language, false, false, |s: &mut S, language| write(s, json!({ "language": language }))))
        .build();
    let send = Row::new("voice-row-send", "Send when I say \u{201c}send\u{201d}")
        .description("End a dictation with the word \u{201c}send\u{201d} to send the message. Off: dictation only writes text.")
        .control(crate::switch::<S>("voice-switch-send", v.send_on_phrase, "Send when I say send", false, false, |s, next| write(s, json!({ "sendOnPhrase": next }))))
        .build();
    let description = format!(
        "Use the mic button next to Send, or {}: press once to start and again to finish, or hold the keys while you talk. Enter finishes and sends. Audio stays on this computer.",
        shortcut(s)
    );
    settings::group("voice-settings", Some("Voice"), Some(&description), vec![engine.build(), language, send])
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::Shell;
    use marionette_ui::shell::STORAGE_PREFIX;

    #[derive(Default)]
    struct H(Shell);
    impl ShellHost for H {
        fn shell(&self) -> &Shell {
            &self.0
        }
        fn act(&mut self, a: Action) {
            if let Action::Local(k, v) = a {
                self.0.local.insert(k, v);
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            unreachable!("no fields")
        }
    }

    /// The choices go to the key that dictation reads, and the page reads both stored forms.
    #[test]
    fn the_choices_are_in_the_dictation_storage() {
        let key = format!("{STORAGE_PREFIX}pmharness.voice");
        let mut h = H::default();
        write(&mut h, json!({"engine": "whisper"}));
        write(&mut h, json!({"language": "de-DE"}));
        assert_eq!(h.0.local.get(&key), Some(&json!({"engine": "whisper", "language": "de-DE", "sendOnPhrase": false})));

        h.0.local.insert(key.clone(), json!(r#"{"engine":"whisper","language":"fr-FR","sendOnPhrase":true}"#));
        let v = voice(&h);
        assert_eq!((v.engine, v.language, v.send_on_phrase), ("whisper", "fr-FR", true));
        // Text that is not JSON gives the defaults.
        h.0.local.insert(key, json!("{"));
        assert_eq!(voice(&h).language, "en-US");
    }
}
