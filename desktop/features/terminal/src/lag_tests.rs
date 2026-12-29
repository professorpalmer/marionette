//! The waits between a key and its echo on screen, without a window: `sync` runs only when Rune
//! would poll (after a key, and when the waker runs). Also the pointer on a real Ghostty screen.

use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use base64::Engine as _;
use marionette_ui::shell::Stream;
use marionette_ui::{Action, BoardOp, Shell, ShellHost};
use rune::Tx;
use serde_json::{Value, json};

/// The waker of the app, counted.
#[derive(Default)]
struct Bell(Mutex<u32>, Condvar);
impl Bell {
    /// Waits for a wake and takes it. False after `limit`.
    fn wait(&self, limit: Duration) -> bool {
        let (mut n, _) = self.1.wait_timeout_while(self.0.lock().unwrap(), limit, |n| *n == 0).unwrap();
        std::mem::take(&mut *n) > 0
    }
}

#[derive(Default)]
pub struct Host {
    shell: Shell,
    term: crate::Terminal,
    field: rune::TextEdit,
    posts: Vec<(String, Value)>,
}
impl ShellHost for Host {
    fn shell(&self) -> &Shell {
        &self.shell
    }
    fn act(&mut self, action: Action) {
        match action {
            Action::Post { path, body } => {
                self.shell.posts.remove(&path);
                self.shell.posting.insert(path.clone());
                self.posts.push((path, body));
            }
            Action::PostOnly { path, body } => self.posts.push((path, body)),
            Action::ForgetPost(path) => drop(self.shell.posts.remove(&path)),
            Action::Stream { tab, key, path } => drop(self.shell.streams.insert(key, Stream { tab, path, ..Default::default() })),
            Action::EndStream(key) => drop(self.shell.streams.remove(&key)),
            Action::Local(k, v) => drop(self.shell.local.insert(k, v)),
            _ => {}
        }
    }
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

/// An open card with a live shell `p`, and the bell of its waker.
fn open() -> (Host, Arc<Bell>) {
    let bell = Arc::new(Bell::default());
    let mut h = Host::default();
    let b = bell.clone();
    h.term.setup(Arc::new(move || {
        *b.0.lock().unwrap() += 1;
        b.1.notify_all();
    }));
    h.shell.board.apply(BoardOp::Open(crate::TAB.into()));
    poll(&mut h, 0.0);
    // No layout comes without a window: the create goes out after the wait for one.
    poll(&mut h, 3.0);
    h.shell.store_post(crate::CREATE.into(), Ok(json!({"id": "p"})));
    poll(&mut h, 3.0);
    poll(&mut h, 3.0);
    assert!(h.term.stream.is_some());
    (h, bell)
}

fn poll(h: &mut Host, now: f64) -> bool {
    crate::sync(h, now, &mut Tx::default())
}

/// Reads the screen as the view does, and gives its first row.
fn draw(h: &Host) -> String {
    h.term.drawn_screen.set(session(h).generation());
    session(h).snapshot().screen_rows[0].trimmed_text().to_string()
}

/// A key: Ghostty gets it, then Rune polls in the same frame.
fn key(h: &mut Host, k: &str, now: f64) {
    session(h).write_bytes(k.as_bytes().to_vec());
    crate::kick(&h.term);
    poll(h, now);
}

fn session(h: &Host) -> &crate::surface::TabSession {
    &h.term.pane.workspaces[&h.term.ws].tabs[0].session
}

fn writes(h: &Host) -> Vec<Value> {
    h.posts.iter().filter(|(p, _)| p == crate::WRITE).map(|(_, b)| b.clone()).collect()
}

/// Polls at each wake until `done`. False when no wake comes for a second.
fn until(h: &mut Host, bell: &Bell, now: f64, done: impl Fn(&Host) -> bool) -> bool {
    while !done(h) {
        if !bell.wait(Duration::from_secs(1)) {
            return false;
        }
        poll(h, now);
    }
    true
}

/// The backend takes all bytes of the last write.
fn accept(h: &mut Host, now: f64) {
    let w = writes(h).pop().unwrap();
    let n = w["data"].as_str().unwrap().len();
    h.shell.store_post(crate::WRITE.into(), Ok(json!({"id": "p", "submission_id": w["submission_id"], "ok": true, "accepted_bytes": n})));
    poll(h, now);
}

fn frame(h: &mut Host, frame: Value) {
    let key = h.term.stream.clone().unwrap();
    h.shell.streams.get_mut(&key).unwrap().frames.push(frame);
}

fn print(name: &str, mut times: Vec<Duration>) {
    times.sort();
    println!("{name}: p50 {:?} p95 {:?} max {:?}", times[times.len() / 2], times[times.len() * 95 / 100], times[times.len() - 1]);
}

/// Before `Keys`, no wake came for the bytes of a key: they waited for the next poll of
/// something else (200 of 200 keys in this test, 2026-12-21).
#[test]
fn a_key_reaches_the_post_with_no_other_event() {
    let (mut h, bell) = open();
    let mut times = Vec::new();
    for i in 0..200 {
        bell.wait(Duration::ZERO);
        let at = Instant::now();
        key(&mut h, "a", 4.0);
        assert!(until(&mut h, &bell, 4.0, |h| writes(h).len() == i + 1), "key {i} waits with no wake");
        times.push(at.elapsed());
        accept(&mut h, 4.0);
    }
    print("key to post", times);
}

/// Before `new_screen`, a poll after the wake of Ghostty asked for no redraw (119 of 200 echoes
/// in this test, 2026-12-21).
#[test]
fn an_echo_asks_for_a_redraw_with_no_other_event() {
    let (mut h, bell) = open();
    let mut times = Vec::new();
    for i in 0..200u32 {
        let ch = char::from(b'A' + (i % 26) as u8);
        let b64 = base64::engine::general_purpose::STANDARD.encode(format!("\r{ch}"));
        frame(&mut h, json!({"id": "p", "kind": "data", "b64": b64, "offset": i}));
        let at = Instant::now();
        loop {
            // The view draws only when the poll asks for it.
            if poll(&mut h, 5.0) && draw(&h).starts_with(ch) {
                break;
            }
            assert!(bell.wait(Duration::from_secs(1)), "echo {i} is not drawn");
        }
        times.push(at.elapsed());
    }
    print("frame to redraw", times);
}

#[test]
fn a_frame_with_no_news_asks_for_no_redraw() {
    let (mut h, _bell) = open();
    std::thread::sleep(Duration::from_millis(50));
    poll(&mut h, 3.0);
    draw(&h);
    frame(&mut h, json!({"id": "p", "kind": "observation", "state": "unknown", "offset": 0}));
    assert!(!poll(&mut h, 4.0));
}

#[test]
fn keys_and_a_run_command_keep_their_order_across_writes() {
    let (mut h, bell) = open();
    key(&mut h, "e", 4.0);
    assert!(until(&mut h, &bell, 4.0, |h| writes(h).len() == 1));
    for k in ["c", "h", "o", "\r"] {
        key(&mut h, k, 4.0);
    }
    std::thread::sleep(Duration::from_millis(30));
    h.act(Action::Local(marionette_ui::shell::TERMINAL_RUN.into(), json!({"command": "ls"})));
    poll(&mut h, 4.0);
    assert_eq!(writes(&h).len(), 1, "one write at a time");
    accept(&mut h, 4.0);
    accept(&mut h, 4.0);
    let sent: Vec<_> = writes(&h).iter().map(|w| w["data"].as_str().unwrap().to_owned()).collect();
    assert_eq!(sent, ["e", "cho\rls\r"]);
}

#[test]
fn the_header_stays_empty_while_the_user_types() {
    let (mut h, bell) = open();
    for i in 0..20 {
        let now = 3.0 + f64::from(i) * 0.2;
        key(&mut h, "a", now);
        assert_eq!(h.term.status, "");
        assert!(until(&mut h, &bell, now, |h| writes(h).len() == i as usize + 1));
        assert_eq!(h.term.status, "");
        frame(&mut h, json!({"id": "p", "kind": "observation", "state": "unknown", "offset": 0}));
        accept(&mut h, now);
        assert_eq!(h.term.status, "");
    }
}

#[test]
fn the_header_names_each_trouble() {
    let (mut h, bell) = open();
    key(&mut h, "a", 4.0);
    assert!(until(&mut h, &bell, 4.0, |h| writes(h).len() == 1));
    poll(&mut h, 5.9);
    assert_eq!(h.term.status, "");
    assert!(poll(&mut h, 6.0), "a new text asks for a redraw");
    assert_eq!(h.term.status, "Still sending...");
    h.shell.store_post(crate::WRITE.into(), Err("POST /api/terminal/write: timeout".into()));
    poll(&mut h, 6.1);
    assert_eq!(h.term.status, "The input may not have reached the shell");
    // The next key that arrives clears it.
    key(&mut h, "b", 6.2);
    assert!(until(&mut h, &bell, 6.2, |h| writes(h).len() == 2));
    accept(&mut h, 6.3);
    assert_eq!(h.term.status, "");
    // No frame for five seconds, then a drop, then a frame.
    poll(&mut h, 9.0);
    assert_eq!(h.term.status, "Not connected");
    let stream = h.term.stream.clone().unwrap();
    h.shell.streams.get_mut(&stream).unwrap().ended = Some(Some("reset".into()));
    poll(&mut h, 9.1);
    assert_eq!(h.term.status, "Reconnecting...");
    poll(&mut h, 10.2);
    frame(&mut h, json!({"id": "p", "kind": "observation", "state": "unknown", "offset": 0}));
    poll(&mut h, 10.3);
    assert_eq!(h.term.status, "");
    frame(&mut h, json!({"id": "p", "kind": "exit", "reason": "process_exit", "offset": 0}));
    assert!(poll(&mut h, 10.4));
    assert_eq!(h.term.status, "Shell ended");
}

/// Gives `text` to Ghostty as output of the shell, and waits until the screen passes `done`.
fn output(h: &mut Host, text: &str, done: impl Fn(&terminal::TerminalSnapshot) -> bool) {
    frame(h, json!({"id": "p", "kind": "data", "b64": base64::engine::general_purpose::STANDARD.encode(text), "offset": 0}));
    poll(h, 4.0);
    wait(|| done(&session(h).snapshot()));
}

/// Waits for Ghostty. A screen must be read with `snapshot`, as the view does: Ghostty publishes the
/// next one only after a read, and `peek` is no read.
fn wait(done: impl Fn() -> bool) {
    let end = Instant::now() + Duration::from_secs(5);
    while !done() {
        assert!(Instant::now() < end, "Ghostty did not answer");
        std::thread::sleep(Duration::from_millis(2));
    }
}

/// An open card with a screen of 40 columns and 10 rows.
fn small() -> (Host, Arc<Bell>) {
    let (h, bell) = open();
    let (w, ht) = crate::cell_px();
    h.term.pane.workspaces[&h.term.ws].tabs[0].ensure_fit(40, 10, w, ht);
    wait(|| (session(&h).snapshot().cols, session(&h).snapshot().rows) == (40, 10));
    (h, bell)
}

/// One step of a drag, at the middle of column `col` and at row `row`.
fn drag(h: &mut Host, phase: rune::Phase, col: f32, row: f32) {
    let mut d = rune::Drag {
        phase,
        x: (col + 0.5) * crate::grid::cell_w(),
        y: (row + 0.5) * crate::grid::CELL_H,
        w: 0.0,
        h: 0.0,
        start_x: 0.0,
        start_y: 0.0,
        dx: 0.0,
        dy: 0.0,
        data: 0.0,
        data_xy: [0.0; 2],
        data_rect: [0.0; 4],
        clicks: 1,
        cancelled: false,
        escaped: false,
        rtl: false,
        touch: false,
        window: [0.0; 2],
        screen: None,
        edge: None,
        press_mods: rune::Mods::default(),
        velocity: [0.0; 2],
        time: 0.0,
        frame_id: 0,
        telemetry: Default::default(),
    };
    crate::select(h, &mut d, &mut Tx::default());
}

#[test]
fn a_program_that_asks_for_the_mouse_gets_it() {
    let (mut h, bell) = small();
    output(&mut h, "\x1b[?1002h\x1b[?1006h", |s| s.mouse_tracking);
    drag(&mut h, rune::Phase::Down, 2.0, 3.0);
    drag(&mut h, rune::Phase::Move, 4.0, 3.0);
    drag(&mut h, rune::Phase::Up, 4.0, 3.0);
    let all = |h: &Host| writes(h).iter().map(|w| w["data"].as_str().unwrap().to_owned()).collect::<String>();
    let end = Instant::now() + Duration::from_secs(5);
    let mut accepted = 0;
    while all(&h) != "\x1b[<0;3;4M\x1b[<32;5;4M\x1b[<0;5;4m" {
        assert!(Instant::now() < end, "{:?}", all(&h));
        bell.wait(Duration::from_millis(100));
        poll(&mut h, 4.0);
        if writes(&h).len() > accepted {
            accepted += 1;
            accept(&mut h, 4.0);
        }
    }
    assert_eq!(session(&h).selected_text(), None);
}

#[test]
fn a_selection_grows_past_the_top_edge_and_keeps_its_start() {
    let (mut h, _bell) = small();
    let lines: String = (0..60).map(|i| format!("line {i:02}\r\n")).collect();
    output(&mut h, &lines, |s| s.screen_rows.get(8).is_some_and(|r| r.trimmed_text() == "line 59"));
    // The screen shows the lines 51 to 59 and an empty row.
    drag(&mut h, rune::Phase::Down, 6.0, 4.0);
    drag(&mut h, rune::Phase::Move, 6.0, -10.0);
    let first = session(&h).peek().scrollbar.offset;
    for (now, top) in [(5.0, first - 15), (6.0, first - 30), (7.0, first - 45)] {
        poll(&mut h, now);
        wait(|| session(&h).snapshot().scrollbar.offset == top);
    }
    // Three steps of 15 rows: the top row is line 06, and the start is still in line 55.
    wait(|| session(&h).selected_text().is_some_and(|t| t.starts_with("line 06\n") && t.ends_with("line 54\nline 55")));
    // The release ends the scroll.
    drag(&mut h, rune::Phase::Up, 6.0, -10.0);
    poll(&mut h, 9.0);
    std::thread::sleep(Duration::from_millis(50));
    assert!(session(&h).selected_text().is_some_and(|t| t.starts_with("line 06\n")));
    // The label names the whole selection, not the part on the screen.
    assert_eq!(h.term.sel_rows.get(), Some((first - 45, first + 4)));
}

#[test]
fn output_during_a_drag_does_not_move_its_start() {
    let (mut h, _bell) = small();
    let lines: String = (0..20).map(|i| format!("line {i:02}\r\n")).collect();
    output(&mut h, &lines, |s| s.screen_rows.get(8).is_some_and(|r| r.trimmed_text() == "line 19"));
    drag(&mut h, rune::Phase::Down, 0.0, 5.0);
    output(&mut h, "line 20\r\nline 21\r\n", |s| s.screen_rows.get(8).is_some_and(|r| r.trimmed_text() == "line 21"));
    drag(&mut h, rune::Phase::Move, 6.0, 5.0);
    wait(|| session(&h).selected_text().as_deref() == Some("line 16\nline 17\nline 18"));
}

#[test]
fn a_click_opens_a_url_that_the_screen_wrapped() {
    let (mut h, _bell) = small();
    let url = "https://a.example/a-path-that-is-longer-than-one-row/x";
    output(&mut h, url, |s| s.screen_rows.get(1).is_some_and(|r| !r.trimmed_text().is_empty()));
    drag(&mut h, rune::Phase::Down, 3.0, 1.0);
    drag(&mut h, rune::Phase::Up, 3.0, 1.0);
    assert_eq!(h.shell.local(marionette_ui::shell::BROWSER_URL), Some(&json!(url)));
}

#[test]
fn struck_text_and_wide_underlines_are_drawn() {
    let (mut h, _bell) = small();
    output(&mut h, "\x1b[9mold\x1b[0m \x1b[4m\u{6f22}\x1b[0m", |s| s.screen_rows[0].text.contains('\u{6f22}'));
    let rows = crate::grid::rows(&session(&h).peek(), 10);
    let struck: Vec<_> = rows[0].decorations().iter().map(|d| (d.start, d.end)).collect();
    assert_eq!(struck, [(0, 3)]);
    assert_eq!(rows[0].cell_extra(0).map(|x| x.decorations.len()), Some(1));
}
