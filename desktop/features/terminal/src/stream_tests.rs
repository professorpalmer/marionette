//! The terminal's input reaches the host. Marionette's PTY is in the backend, so `send_input`
//! reads the keys and grid sizes from `StreamHandle` (the hooks in `vendor/terminal`). Upstream
//! removed these hooks once; this test fails if an update loses them again.

use std::sync::Arc;
use std::time::{Duration, Instant};

use terminal::{StreamHandle, TerminalConfig, TerminalSession};

/// Reads the handle until `done` holds for what it gave, or two seconds pass.
fn collect(h: &StreamHandle, done: impl Fn(&[u8], &[(u16, u16)]) -> bool) -> (Vec<u8>, Vec<(u16, u16)>) {
    let (mut written, mut resizes) = (Vec::new(), Vec::new());
    let end = Instant::now() + Duration::from_secs(2);
    while !done(&written, &resizes) && Instant::now() < end {
        written.extend(h.take_written());
        resizes.extend(h.take_resizes());
        std::thread::sleep(Duration::from_millis(5));
    }
    (written, resizes)
}

#[test]
fn typed_keys_resizes_and_replies_reach_the_host() {
    let waker: rune::Waker = Arc::new(|| {});
    let (session, h) = TerminalSession::spawn_stream(TerminalConfig::default(), None, waker).expect("stream terminal");

    session.write_bytes(b"ls\r".to_vec());
    session.resize(100, 30, 8, 16);
    // The program asks where the cursor is; the terminal's answer goes to the PTY too.
    h.feed(b"\x1b[6n");

    let contains = |hay: &[u8], needle: &[u8]| hay.windows(needle.len()).any(|w| w == needle);
    let (written, resizes) = collect(&h, |w, r| contains(w, b"ls\r") && contains(w, b"R") && !r.is_empty());
    assert!(contains(&written, b"ls\r"), "typed keys: {written:?}");
    assert!(contains(&written, b"\x1b[") && contains(&written, b"R"), "cursor position reply: {written:?}");
    assert_eq!(resizes.last(), Some(&(100, 30)));
}

#[test]
fn a_zero_resize_reports_the_grid_that_the_terminal_keeps() {
    let waker: rune::Waker = Arc::new(|| {});
    let (session, h) = TerminalSession::spawn_stream(TerminalConfig::default(), None, waker).expect("stream terminal");
    session.resize(0, 0, 8, 16);
    let (_, resizes) = collect(&h, |_, r| !r.is_empty());
    assert_eq!(resizes.last(), Some(&(1, 1)));
}

/// One `paste` call gives its bytes to the PTY one time, with xterm's line breaks and the
/// bracket markers when the program asked for them. That Cmd+V and Edit > Paste make one call
/// each is in Rune (`standard_macos::perform` sends one `keyDown:`), not tested here.
#[test]
fn a_paste_reaches_the_pty_once_as_xterm_sends_it() {
    let waker: rune::Waker = Arc::new(|| {});
    let (session, h) = TerminalSession::spawn_stream(TerminalConfig::default(), None, waker).expect("stream terminal");
    session.paste(crate::policy::prepare_paste("echo a\nb"));
    let (written, _) = collect(&h, |w, _| w.ends_with(b"b"));
    // Give a second copy time to come.
    std::thread::sleep(Duration::from_millis(100));
    let mut all = written;
    all.extend(h.take_written());
    assert_eq!(all, b"echo a\rb", "unbracketed paste: {all:?}");

    // A program that asked for bracketed paste gets the markers around the text.
    h.feed(b"\x1b[?2004h");
    std::thread::sleep(Duration::from_millis(50));
    let _ = h.take_written();
    session.paste("x");
    let (written, _) = collect(&h, |w, _| w.ends_with(b"\x1b[201~"));
    assert_eq!(written, b"\x1b[200~x\x1b[201~");
}

/// The app expands `surface_host!`: this host expands it here, so a change of the OpenCode
/// trait fails this crate's build, not only the app's.
#[allow(dead_code)]
mod host_macro {
    use marionette_ui::{Action, Shell, ShellHost};

    #[derive(Default)]
    pub struct Host {
        shell: Shell,
        term: crate::Terminal,
        field: rune::TextEdit,
    }

    impl ShellHost for Host {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, _action: Action) {}
        fn field(&self, _key: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _key: &str) -> &mut rune::TextEdit {
            &mut self.field
        }
    }

    impl crate::TerminalHost for Host {
        fn term(&self) -> &crate::Terminal {
            &self.term
        }
        fn term_mut(&mut self) -> &mut crate::Terminal {
            &mut self.term
        }
        fn term_shell_mut(&mut self) -> &mut Shell {
            &mut self.shell
        }
    }

    crate::surface_host!(Host);

    #[test]
    fn cmd_w_skips_the_terminal_and_other_keys_pass() {
        use crate::surface::{TerminalKeyIntercept, TerminalSurfaceHost};
        use rune::{Key, KeyEvent, Mods};
        let mut h = Host::default();
        let mut tx = rune::Tx::default();
        let cmd_w = KeyEvent { key: Key::Command('w'), mods: Mods { cmd: true, logo: true, ..Mods::NONE } };
        assert!(matches!(h.intercept_terminal_key(&cmd_w, &mut tx), TerminalKeyIntercept::SkipTerminal));
        let ctrl_w = KeyEvent { key: Key::Text("w".into()), mods: Mods { ctrl: true, ..Mods::NONE } };
        assert!(matches!(h.intercept_terminal_key(&ctrl_w, &mut tx), TerminalKeyIntercept::Pass));
    }
}
