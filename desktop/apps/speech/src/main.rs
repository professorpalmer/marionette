//! `speech-local`: local dictation for Windows, Linux and Macs before macOS 26.
//!
//! It speaks the protocol of `native/speech-macos.swift`, so the app runs both in the same way:
//! `speech-local --model FILE --locale en-US`, 16 kHz mono 16-bit PCM on stdin, and one JSON object
//! for each line on stdout: `ready`, `partial` (the whole text so far), `done` (the last text) and
//! `error`. The end of stdin is the stop.
//!
//! The model reads whole pieces of sound, not a stream. While the user talks, the open piece is read
//! again and again. A piece that gets long is cut at its quietest moment, and the text before the cut
//! is fixed. So the wait after the stop is short, also for a long dictation.

mod pieces;

use std::io::{Read, Write};
use std::process::ExitCode;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use pieces::{LONG, RATE, cut_at, has_sound, join, limit};
use serde_json::json;
use transcribe_cpp::{CancelToken, Error, Model, RunOptions, Session};

/// The sound that came in so far.
#[derive(Default)]
struct Sound {
    samples: Vec<f32>,
    ended: bool,
}

/// The longest rest between two previews. A rest is as long as the work before it.
const REST: Duration = Duration::from_millis(700);

type Shared = Arc<(Mutex<Sound>, Condvar)>;

fn say(event: serde_json::Value) {
    let mut out = std::io::stdout().lock();
    // The app went away: nobody reads the text.
    if writeln!(out, "{event}").and_then(|()| out.flush()).is_err() {
        std::process::exit(0);
    }
}

fn fail(code: &str, message: &str) -> ExitCode {
    say(json!({"type": "error", "code": code, "message": message}));
    ExitCode::FAILURE
}

/// Collects stdin. The end of it also stops a text that is only a preview.
fn listen(shared: Shared, preview: CancelToken) {
    let mut input = std::io::stdin().lock();
    let (mut buf, mut odd) = ([0u8; 32 * 1024], None::<u8>);
    loop {
        let n = input.read(&mut buf).unwrap_or(0);
        let mut sound = shared.0.lock().unwrap_or_else(|e| e.into_inner());
        if n == 0 {
            sound.ended = true;
            preview.cancel();
            shared.1.notify_all();
            return;
        }
        for &byte in &buf[..n] {
            match odd.take() {
                Some(low) => sound.samples.push(f32::from(i16::from_le_bytes([low, byte])) / 32768.0),
                None => odd = Some(byte),
            }
        }
        shared.1.notify_all();
    }
}

/// The text of one piece. A piece without sound gives no text, because a model can invent some.
fn text_of(session: &mut Session, piece: &[f32], options: &RunOptions) -> Result<String, Error> {
    if !has_sound(piece) {
        return Ok(String::new());
    }
    match session.run(piece, options) {
        Ok(t) => Ok(t.text.trim().to_owned()),
        Err(Error::InputTooShort(_)) => Ok(String::new()),
        // The model came to its text limit, or began to repeat itself. What it has is still good.
        Err(Error::OutputTruncated { partial: Some(t), .. } | Error::OutputRepetition { partial: Some(t), .. }) => Ok(t.text.trim().to_owned()),
        Err(e) => Err(e),
    }
}

fn dictate(model: &str, locale: &str) -> Result<(), Error> {
    let shared: Shared = Arc::default();
    let preview = CancelToken::new();
    std::thread::spawn({
        let (shared, preview) = (shared.clone(), preview.clone());
        move || listen(shared, preview)
    });
    let mut session = Model::load(model)?.session()?;
    let language = locale.split(['-', '_']).next().unwrap_or("en").to_ascii_lowercase();
    let options = RunOptions { language: Some(language), ..Default::default() };
    say(json!({"type": "ready"}));

    // The fixed text, the start of the open piece, its length at the last preview, and that text.
    let (mut fixed, mut start, mut seen, mut open) = (String::new(), 0, 0, String::new());
    let (mut pause, mut shown, mut most) = (Duration::ZERO, 0, LONG);
    loop {
        let (piece, ended) = {
            let (lock, news) = &*shared;
            let sound = lock.lock().unwrap_or_else(|e| e.into_inner());
            let until = Instant::now() + pause;
            let mut sound = news.wait_while(sound, |s| !s.ended && s.samples.len() - start < seen + RATE / 2).unwrap_or_else(|e| e.into_inner());
            // Other programs need the processor too.
            while !sound.ended && Instant::now() < until {
                sound = news.wait_timeout(sound, until.saturating_duration_since(Instant::now())).unwrap_or_else(|e| e.into_inner()).0;
            }
            (sound.samples[start..].to_vec(), sound.ended)
        };
        if let Some(cut) = cut_at(&piece, most) {
            session.clear_cancel_token();
            fixed = join(&fixed, &text_of(&mut session, &piece[..cut], &options)?);
            (start, seen, open) = (start + cut, 0, String::new());
            // A slow computer cuts more than one time in a row: show that it goes on.
            if fixed.len() > shown {
                shown = fixed.len();
                say(json!({"type": "partial", "text": fixed}));
            }
            continue;
        }
        if ended {
            session.clear_cancel_token();
            // The last preview read this piece already when nothing came after it.
            if piece.len() > seen {
                open = text_of(&mut session, &piece, &options)?;
            }
            say(json!({"type": "done", "text": join(&fixed, &open)}));
            return Ok(());
        }
        session.set_cancel_token(&preview);
        let began = Instant::now();
        match text_of(&mut session, &piece, &options) {
            Ok(text) => {
                (seen, open) = (piece.len(), text);
                let text = join(&fixed, &open);
                shown = text.len();
                say(json!({"type": "partial", "text": text}));
            }
            Err(Error::Aborted { .. }) => {}
            Err(e) => return Err(e),
        }
        pause = began.elapsed().min(REST);
        // A short piece says little about the speed.
        if seen >= 2 * RATE {
            most = limit(seen, began.elapsed().as_secs_f32());
        }
    }
}

/// The engine is built for processors with AVX2 (Intel 2013, AMD 2015).
fn processor_ok() -> bool {
    #[cfg(target_arch = "x86_64")]
    return is_x86_feature_detected!("avx2") && is_x86_feature_detected!("fma") && is_x86_feature_detected!("f16c") && is_x86_feature_detected!("bmi2");
    #[cfg(not(target_arch = "x86_64"))]
    true
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let value = |name: &str| args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).map(String::as_str);
    if !processor_ok() {
        return fail("processor", "Dictation needs a newer processor (AVX2).");
    }
    let Some(model) = value("--model") else { return fail("usage", "speech-local --model FILE [--locale en-US]") };
    transcribe_cpp::disable_logging();
    match dictate(model, value("--locale").unwrap_or("en-US")) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => fail("speech_failed", &format!("Dictation failed: {e}")),
    }
}
