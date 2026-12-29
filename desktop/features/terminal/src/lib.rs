//! The Terminal card (React `components/TerminalPane.tsx`, with `terminalDims.ts` and
//! `terminalStreamPolicy.ts`): a Ghostty terminal over the backend PTY.
//!
//! The card does what the React effect does each time it mounts (the card shows, or Restart):
//!
//! 1. It makes the terminal, waits for the layout of its body (at most 2.5 s), and posts
//!    `/api/terminal/create` with the fitted grid size.
//! 2. It holds `GET /api/terminal/stream` open (`Action::Stream`) and feeds each data frame to
//!    Ghostty in order. A drop or an error attaches again after 1 s at the last offset.
//! 3. Keys go to `/api/terminal/write` with a submission id, one write at a time ([`input`]).
//!    Grid sizes go to `/api/terminal/resize`.
//! 4. An exit frame writes `[process exited -- press Restart]`, and Restart lights up.
//!
//! When the card closes, or Restart runs, the card kills the PTY, ends the stream and drops
//! the terminal, as the React cleanup does.
//!
//! The header shows words only when the user needs them (`policy::status_text`). React shows each
//! internal state ("unknown / input pending") there, and the text changes at each key.
//!
//! The model ([`Terminal`]) lives in the host ([`TerminalHost`]). Ghostty keys and IME need the
//! OpenCode surface host trait (`TerminalSurfaceHost`) on the app type, so the app calls
//! [`surface_host!`] once. The card draws the grid itself ([`grid`]), at the React metrics.

mod grid;
mod input;
#[cfg(test)]
mod lag_tests;
mod links;
mod mouse;
pub mod policy;
#[cfg(test)]
mod stream_tests;

use std::cell::Cell;

use base64::Engine as _;
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::shell::{BROWSER_URL, FOCUS_COMPOSER, OPEN_FILE, TERMINAL_RUN, TERMINAL_SELECTION};
use marionette_ui::{Action, BoardOp, Shell, ShellHost};
use rune::{Anim, Color, Curve, Drag, Easing, El, Icon, Ime, Key, KeyEvent, Phase, PointerButton, PointerEvent, TextStyle, Tx, WheelEvent, Waker, col, el, icon, row, text};
pub use rune_knobs::Knobs;
use serde_json::{Value, json};

pub use opencode_feature_terminal_surface as surface;
pub use opencode_kernel as kernel;
pub use opencode_kit as kit;
use input::{Keys, Outbox};
use policy::{Conn, Event, GapReason, Obs, OnDone};
use surface::{TerminalPane, TerminalSurfaceHost};
use terminal::{CellFlags, GhosttyKey, GridPoint, KeyInput, MouseBtn, MouseInput, MouseKind, ScrollOp, SelectionOp, TerminalSnapshot};

/// The board tab of this card.
pub const TAB: &str = "terminal";
/// The card reads no `GET` path: the PTY output comes on its stream.
pub const WANTS: &[&str] = &[];
/// No poll: the stream brings the output.
pub const POLL_MS: u64 = 0;
pub const IDLE_POLL_MS: u64 = 0;

/// `api.terminalCreate`, `terminalWrite`, `terminalResize`, `terminalKill` (`lib/api.ts`).
pub const CREATE: &str = "/api/terminal/create";
pub const WRITE: &str = "/api/terminal/write";
pub const RESIZE: &str = "/api/terminal/resize";
pub const KILL: &str = "/api/terminal/kill";

/// The session key of the Ghostty workspace. The backend PTYs do not belong to a chat session.
pub const SID: &str = "marionette";
/// The Ghostty tab id of the one terminal of the card.
const TAB_ID: &str = "t1";
/// The key of the terminal box: its last layout gives the grid size.
const BODY: &str = "terminal-host";
/// The longest wait (s) for a layout before the create (`layoutWaitRo` timeout).
const LAYOUT_WAIT_S: f64 = 2.5;
/// The wait (s) before the stream attaches again after a drop or an error.
const REATTACH_S: f64 = 1.0;

/// The host of the Terminal card: the app keeps one [`Terminal`].
pub trait TerminalHost: ShellHost + TerminalSurfaceHost {
    fn term(&self) -> &Terminal;
    fn term_mut(&mut self) -> &mut Terminal;
    fn term_shell_mut(&mut self) -> &mut Shell;
}

/// Where the create of the current mount is.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum Start {
    /// Not mounted.
    #[default]
    Idle,
    /// The terminal waits for a layout, then posts the create.
    Layout,
    /// The create is in flight.
    Creating,
    /// The create came back (with a PTY or an error).
    Done,
}

/// The state of the card: the Ghostty pane and the one backend PTY.
#[derive(Default)]
pub struct Terminal {
    pub pane: TerminalPane,
    pub knobs: Knobs,
    pub waker: Option<Waker>,
    /// The Ghostty workspace key, set when the card mounts.
    ws: String,
    handle: Option<terminal::StreamHandle>,
    start: Start,
    /// When the current mount started (s).
    mounted_at: f64,
    /// The backend PTY id (React `idRef`). Cleared when the process exits.
    pty: Option<String>,
    /// A create in flight belongs to an earlier mount: kill its PTY when it comes back.
    orphan_create: bool,
    /// The byte offset of the last frame: an attachment starts there.
    offset: u64,
    /// The attachment count: each attachment has its own stream key.
    attachment: u64,
    /// The stream key of the current attachment.
    stream: Option<String>,
    /// The attachment saw output, or an exit (`sawOutput`, `sawExit`).
    saw_exit: bool,
    /// The stream attaches again at this time (s).
    reattach_at: Option<f64>,
    /// A missing session already started a new PTY once (`autoRecoveredRef`).
    auto_recovered: bool,
    /// The shell is gone: Restart shows in the accent (`exited`).
    exited: bool,
    observation: (Obs, f64),
    /// The keys on their way from Ghostty, and the writes to the PTY.
    keys: Option<Keys>,
    outbox: Outbox,
    /// The words in the header (`policy::status_text`), from the last sync.
    status: &'static str,
    /// The Ghostty screen that the view drew last (`TabSession::generation`).
    drawn_screen: Cell<u64>,
    /// The clock of the last sync (s).
    now: Cell<f64>,
    /// Does the terminal have the keyboard?
    pub focused: Cell<bool>,
    /// When the cursor blink started again (s), and whether the block shows now.
    blink_at: Cell<f64>,
    lit: Cell<bool>,
    /// The grid that fits the box at the last view build (layout reads work only in a build).
    fit: Cell<Option<(u16, u16)>>,
    /// Wheel travel that did not make a whole row yet.
    wheel: Cell<f32>,
    /// The screen cell where a drag started.
    drag_from: Cell<(u16, u16)>,
    /// The same cell in the buffer (its column, and its row from the top of the scrollback), so
    /// a scroll or new output does not move the start of a selection.
    anchor: Cell<(u16, u32)>,
    /// The drag is past the top or the bottom edge: the rows of each scroll step, and the time of
    /// the next step (s).
    edge: Cell<Option<(isize, f64)>>,
    /// The button of a press that went to the program as a mouse report.
    reporting: Cell<Option<MouseBtn>>,
    /// The cell of the last mouse report: a move in one cell is no new report.
    reported: Cell<Option<(u16, u16)>>,
    /// The drag left the cell of its press: its release opens no link.
    drag_moved: Cell<bool>,
    /// The buffer rows (from the top of the scrollback) where the last mouse selection starts
    /// and ends. The screen shows only part of a long selection, so the label reads these.
    sel_rows: Cell<Option<(u64, u64)>>,
}

pub use terminal::TerminalTheme as Theme;

/// The xterm colors of the React card. The surface paints each terminal again with this theme.
pub fn xterm_theme() -> Theme {
    grid::theme()
}

impl Terminal {
    /// The app calls this in its setup.
    pub fn setup(&mut self, waker: Waker) {
        self.waker = Some(waker);
    }
}

/// Implements the OpenCode surface host traits for the app type `$t`, which implements
/// [`TerminalHost`]. Each method calls into this crate, so the card changes them here.
#[macro_export]
macro_rules! surface_host {
    ($t:ty) => {
        impl $crate::kernel::AppEnv for $t {
            fn waker(&self) -> Option<rune::Waker> {
                $crate::TerminalHost::term(self).waker.clone()
            }
            fn active_session_id(&self) -> Option<&str> {
                Some($crate::SID)
            }
        }
        impl $crate::kernel::AppFeedback for $t {}
        impl $crate::kernel::AppOverlays for $t {}
        impl $crate::surface::TerminalSurfaceHost for $t {
            fn terminal(&self) -> &$crate::surface::TerminalPane {
                &$crate::TerminalHost::term(self).pane
            }
            fn terminal_mut(&mut self) -> &mut $crate::surface::TerminalPane {
                &mut $crate::TerminalHost::term_mut(self).pane
            }
            fn session_directory(&self, _sid: &str) -> Option<&str> {
                None
            }
            fn live_server(&self) -> Option<&$crate::kit::client::Server> {
                None
            }
            fn knobs(&self) -> &$crate::Knobs {
                &$crate::TerminalHost::term(self).knobs
            }
            fn keeping_keyboard(&mut self, f: &mut dyn FnMut(&mut dyn $crate::surface::TerminalSurfaceHost)) {
                f(self)
            }
            fn terminal_dark_default(&self) -> bool {
                true
            }
            fn terminal_theme(&self, _dark: bool) -> $crate::Theme {
                $crate::xterm_theme()
            }
            fn is_side_focused(&self) -> bool {
                $crate::TerminalHost::term(self).focused.get()
            }
            fn focused_pane_shown_tab(&self) -> Option<String> {
                $crate::shown_tab(self)
            }
            // Cmd+V and Edit > Paste (the menu item sends the Cmd+V key to the view).
            fn read_clipboard_for_paste(&mut self, _ws_key: String, _tab_id: String, tx: &mut rune::Tx) {
                $crate::read_clipboard_for_paste::<$t>(tx);
            }
            fn intercept_terminal_key(&mut self, ev: &rune::KeyEvent, _tx: &mut rune::Tx) -> $crate::surface::TerminalKeyIntercept {
                $crate::intercept_key(ev)
            }
        }
    };
}

/// What the terminal does with a key before OpenCode reads it as one of its own shortcuts.
pub fn intercept_key(ev: &KeyEvent) -> surface::TerminalKeyIntercept {
    key_route(cfg!(target_os = "macos"), ev)
}

/// - Cmd+W goes past the terminal, so the app closes the card (React: xterm does not take a Cmd
///   chord, and the `window` listener of `App.tsx` closes the focused card).
/// - OpenCode opens a find field that this card does not draw. Its find keys go past the
///   terminal: Cmd+F, and Shift with the find key.
/// - Off macOS, Ctrl+W, Ctrl+F, Ctrl+Up, Ctrl+Down and the letters of the app hotkeys are keys of
///   the shell, as in xterm. On macOS OpenCode gives the Ctrl keys to the shell itself.
fn key_route(mac: bool, ev: &KeyEvent) -> surface::TerminalKeyIntercept {
    use surface::TerminalKeyIntercept::{Pass, SendToTerminal, SkipTerminal};
    let (m, key) = (ev.mods, key_char(ev).map(|c| c.to_ascii_lowercase()));
    if policy::closes_card(m.logo, m.ctrl, m.alt, m.shift, key) {
        return SkipTerminal;
    }
    let primary = if mac { m.logo && !m.ctrl } else { (m.ctrl || m.cmd) && !m.logo };
    if !primary || m.alt {
        return Pass;
    }
    if key == Some('f') && (mac || m.shift) {
        return SkipTerminal;
    }
    let shell_key = matches!(key, Some('w' | 'f' | 'b' | 'i' | 'j' | 'l' | 'n' | 'r')) || matches!(ev.key, Key::Up | Key::Down);
    if !mac && !m.shift && shell_key { SendToTerminal } else { Pass }
}

/// xterm `paste`: reads the clipboard and gives its text to the terminal, which brackets it
/// when the program asked for that. There is no question first, as in xterm.
pub fn read_clipboard_for_paste<S: TerminalHost + 'static>(tx: &mut Tx) {
    tx.read_clipboard(|s: &mut S, content, _tx| {
        paste(s, content.text());
    });
}

/// Gives `text` to the terminal as one paste. Its bytes go to the PTY with the next keys.
fn paste<S: TerminalHost>(s: &mut S, text: &str) -> bool {
    let text = policy::prepare_paste(text);
    if text.is_empty() {
        return false;
    }
    {
        let t = s.term();
        let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return false };
        tab.session.paste(text);
        kick(t);
    }
    restart_blink(s);
    true
}

/// The panel tab key that the keyboard reaches (`terminal:<tab id>`), while the card shows.
pub fn shown_tab<S: TerminalHost>(s: &S) -> Option<String> {
    s.shell().board.shows(TAB).then(|| format!("terminal:{TAB_ID}"))
}

// The lifecycle.

/// Runs in each app poll: mounts and unmounts the terminal with the card, creates the PTY,
/// feeds the stream frames to Ghostty in order, and sends keys and grid sizes to the backend.
pub fn sync<S: TerminalHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    s.term().now.set(now);
    let shows = s.shell().board.shows(TAB);
    let mut changed = false;
    if !shows {
        if s.term().start != Start::Idle {
            unmount(s);
            changed = true;
        }
        // A closed card unmounts `TerminalPane`: the next mount has a new `autoRecoveredRef`.
        s.term_mut().auto_recovered = false;
        settle_orphan(s);
        return changed | surface::poll_panel(s, tx);
    }
    if s.term().start == Start::Idle {
        changed |= mount(s, now);
    }
    changed |= create(s, now, tx);
    changed |= run_command(s);
    changed |= take_frames(s, now);
    changed |= attach(s, now, tx);
    // The receipt first: the keys that waited for it go out in the same sync.
    receipt(s);
    send_input(s, now);
    changed |= status(s, now, tx);
    changed |= blink(s, now, tx);
    edge_scroll(s, now, tx);
    changed |= surface::poll_panel(s, tx);
    changed | new_screen(s)
}

/// Did Ghostty publish a screen that the view did not draw? The OpenCode poll does not ask for a
/// redraw then: it thinks that its own grid view draws the terminal, and this card has another
/// one. Without this check the echo of a key waited for the next redraw of something else.
fn new_screen<S: TerminalHost>(s: &S) -> bool {
    let t = s.term();
    t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()).is_some_and(|tab| tab.session.generation() != t.drawn_screen.get())
}

/// Sets the words of the header, and wakes when time alone changes them.
fn status<S: TerminalHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let t = s.term_mut();
    let (state, at) = t.observation;
    if let Some(due) = policy::obs_deadline(state, at, now) {
        tx.wake_at(due);
    }
    let waits = t.outbox.sent_at().map(|sent| now - sent);
    if let Some(sent) = t.outbox.sent_at().filter(|sent| now < sent + policy::LATE_S) {
        tx.wake_at(sent + policy::LATE_S);
    }
    let text = policy::status_text(connection(t, now), t.outbox.receipt(), waits);
    std::mem::replace(&mut t.status, text) != text
}

/// The connection to the shell, from the internal states.
fn connection(t: &Terminal, now: f64) -> Conn {
    let (state, at) = t.observation;
    let silent = now - at > policy::SILENT_S;
    match state {
        Obs::Exited => Conn::Ended,
        _ if t.exited => Conn::Lost,
        _ if t.pty.is_none() && silent => Conn::SlowStart,
        _ if t.pty.is_none() => Conn::Live,
        Obs::Stale => Conn::Reconnecting,
        _ if silent => Conn::Lost,
        _ => Conn::Live,
    }
}

/// Steps the cursor blink while the terminal has the keyboard, and wakes at the next edge.
/// A headless run has no focused window, so the block stays lit there, as Rune's own text
/// caret and as the xterm animation in a hidden Electron window (the React references).
fn blink<S: TerminalHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let t = s.term();
    if !t.focused.get() || rune::is_headless() {
        return false;
    }
    let lit = policy::cursor_lit(t.blink_at.get(), now);
    tx.wake_at(policy::blink_edge(t.blink_at.get(), now));
    lit != t.lit.replace(lit)
}

/// xterm draws the cursor row again: the blink starts again with the block shown.
fn restart_blink<S: TerminalHost>(s: &S) {
    let t = s.term();
    t.blink_at.set(t.now.get());
    t.lit.set(true);
}

/// The React effect body: a new Ghostty terminal, and the wait for a layout.
fn mount<S: TerminalHost>(s: &mut S, now: f64) -> bool {
    let ws = surface::terminal_workspace_key_for_session(s, SID);
    let config = terminal::TerminalConfig { theme: grid::theme(), scrollback_lines: 5000, ..terminal::TerminalConfig::default() };
    if surface::insert_stream_terminal(s, &ws, TAB_ID, "Terminal", 1, config, None, &[]).is_none() {
        return false;
    }
    let handle = s.term().pane.workspaces.get(&ws).and_then(|w| w.tabs.first()).and_then(|t| t.backend.stream().cloned());
    let t = s.term_mut();
    t.ws = ws;
    t.keys = handle.clone().map(|h| Keys::new(h, t.waker.clone()));
    t.handle = handle;
    t.start = Start::Layout;
    t.mounted_at = now;
    t.exited = false;
    t.observation = (Obs::Unknown, now);
    t.outbox.reset();
    t.status = "";
    t.drawn_screen.set(0);
    t.offset = 0;
    t.saw_exit = false;
    t.reattach_at = None;
    t.focused.set(false);
    t.edge.set(None);
    t.reporting.set(None);
    t.reported.set(None);
    true
}

/// The React cleanup: end the stream, kill the PTY, drop the terminal.
fn unmount<S: TerminalHost>(s: &mut S) {
    if let Some(key) = s.term_mut().stream.take() {
        s.act(Action::EndStream(key));
    }
    if let Some(id) = s.term_mut().pty.take() {
        s.act(Action::PostOnly { path: KILL.into(), body: json!({"id": id}) });
    }
    let t = s.term_mut();
    if t.start == Start::Creating {
        t.orphan_create = true;
    }
    t.start = Start::Idle;
    t.handle = None;
    t.keys = None;
    t.outbox.reset();
    let ws = std::mem::take(&mut t.ws);
    // Dropping the tab shuts its Ghostty worker down.
    t.pane.workspaces.remove(&ws);
    t.focused.set(false);
}

/// Restart: a clean teardown, then a new mount (`setRestartNonce`). `recovered` keeps the
/// one-time automatic recovery spent.
fn restart<S: TerminalHost>(s: &mut S, recovered: bool) {
    unmount(s);
    let t = s.term_mut();
    t.auto_recovered = recovered;
    t.exited = false;
}

/// A create that came back for an earlier mount: its PTY is not needed (`if (disposed) kill`).
fn settle_orphan<S: TerminalHost>(s: &mut S) -> bool {
    if !s.term().orphan_create || s.shell().is_posting(CREATE) {
        return false;
    }
    if let Some(Ok(v)) = s.shell().posted(CREATE).cloned()
        && let Some(id) = v["id"].as_str()
    {
        s.act(Action::PostOnly { path: KILL.into(), body: json!({"id": id}) });
    }
    s.act(Action::ForgetPost(CREATE.into()));
    s.term_mut().orphan_create = false;
    true
}

/// The width that `FitAddon` keeps for the xterm scrollbar (`viewport.scrollBarWidth`). The
/// React grid is 70 columns in a 520 px host and 53 in a 402 px host, so it is 12 to 14 px.
const SCROLLBAR_W: f32 = 14.0;
const XTERM: &str = "terminal-xterm";

/// `FitAddon.proposeDimensions`: the grid that fits the host box (`absolute inset-0 p-1.5`). It
/// reads the computed height and width of the host, which hold its padding, so the last row
/// can pass the bottom of the card, as in React. None before the first layout, and outside a
/// view build.
fn fitted() -> Option<(u16, u16)> {
    let (w, h) = rune::memo::window_layout_with(BODY, |r| (r[2], r[3]))?;
    (w > 0.0 && h > 0.0).then(|| policy::safe_dims((w - SCROLLBAR_W).max(0.0) / grid::cell_w(), h / grid::CELL_H))
}

/// Posts the create when the box has a layout, and takes its reply.
fn create<S: TerminalHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    if settle_orphan(s) {
        return true;
    }
    if s.term().orphan_create {
        return false;
    }
    match s.term().start {
        Start::Layout => {
            let fit = s.term().fit.get();
            if fit.is_none() && now < s.term().mounted_at + LAYOUT_WAIT_S {
                tx.wake_at(s.term().mounted_at + LAYOUT_WAIT_S);
                return false;
            }
            let (cols, rows) = fit.unwrap_or((80, 24));
            s.act(Action::ForgetPost(CREATE.into()));
            s.act(Action::Post { path: CREATE.into(), body: json!({"cols": cols, "rows": rows}) });
            s.term_mut().start = Start::Creating;
            true
        }
        Start::Creating => {
            let Some(reply) = s.shell().posted(CREATE).cloned() else { return false };
            if s.shell().is_posting(CREATE) {
                return false;
            }
            s.act(Action::ForgetPost(CREATE.into()));
            s.term_mut().start = Start::Done;
            match reply {
                Ok(v) => match v["id"].as_str() {
                    Some(id) => {
                        let t = s.term_mut();
                        t.pty = Some(id.to_owned());
                        // The first frame can take a second: the silence starts to count now.
                        t.observation = (Obs::Unknown, now);
                        t.reattach_at = Some(now);
                    }
                    None => start_failed(s, now, "no terminal id"),
                },
                Err(e) => start_failed(s, now, policy::error_detail(&e)),
            }
            true
        }
        Start::Idle | Start::Done => false,
    }
}

/// `Failed to start terminal (<error>) -- press Restart.` in red.
fn start_failed<S: TerminalHost>(s: &mut S, now: f64, detail: &str) {
    let detail = if detail.is_empty() { String::new() } else { format!(" ({detail})") };
    write_local(s, &format!("\r\n\x1b[31mFailed to start terminal{detail} -- press Restart.\x1b[0m\r\n"));
    let t = s.term_mut();
    t.observation = (Obs::Stale, now);
    t.exited = true;
}

/// Gives program output to Ghostty. A query in it makes Ghostty write an answer.
fn feed(t: &Terminal, bytes: &[u8]) {
    if let Some(h) = &t.handle {
        h.feed(bytes);
    }
    kick(t);
}

/// Ghostty got a key, a paste or output: watch for the bytes that it encodes.
fn kick(t: &Terminal) {
    if let Some(k) = &t.keys {
        k.kick();
    }
}

/// Writes text into the terminal screen (React `term.write`), not to the shell.
fn write_local<S: TerminalHost>(s: &S, text: &str) {
    feed(s.term(), text.as_bytes());
}

/// Opens the stream when an attachment is due.
fn attach<S: TerminalHost>(s: &mut S, now: f64, tx: &mut Tx) -> bool {
    let Some(at) = s.term().reattach_at else { return false };
    if now < at {
        tx.wake_at(at);
        return false;
    }
    s.term_mut().reattach_at = None;
    let Some(id) = s.term().pty.clone() else { return false };
    if let Some(old) = s.term_mut().stream.take() {
        s.act(Action::EndStream(old));
    }
    let t = s.term_mut();
    t.attachment += 1;
    t.saw_exit = false;
    let key = format!("{TAB}:{id}:{}", t.attachment);
    t.stream = Some(key.clone());
    let path = policy::stream_path(&id, t.offset);
    s.act(Action::Stream { tab: TAB.into(), key, path });
    true
}

/// Takes the frames of the current attachment, in order, and its end.
fn take_frames<S: TerminalHost>(s: &mut S, now: f64) -> bool {
    let Some(key) = s.term().stream.clone() else { return false };
    let frames = s.term_shell_mut().take_frames(&key);
    // The output itself asks for no redraw here: Ghostty does not have it on its screen yet
    // (`new_screen`). The words of the header follow in `status`.
    let before = s.term().exited;
    for f in &frames {
        // A frame can end the attachment (a missing session restarts the card).
        if s.term().stream.as_deref() != Some(key.as_str()) {
            return true;
        }
        frame(s, f, now);
    }
    let mut changed = before != s.term().exited;
    if s.term().stream.as_deref() != Some(key.as_str()) {
        return true;
    }
    let ended = s.shell().streams.get(&key).and_then(|st| st.ended.clone());
    if let Some(end) = ended {
        changed = true;
        s.act(Action::EndStream(key));
        s.term_mut().stream = None;
        let has_session = s.term().pty.is_some();
        match end {
            // `onError`: a broken stream attaches again.
            Some(_) => {
                let t = s.term_mut();
                t.observation = (Obs::Stale, now);
                if has_session {
                    t.reattach_at = Some(now + REATTACH_S);
                }
            }
            // A bare end: a drop does not prove that the process exited.
            None => match policy::on_done(s.term().saw_exit, has_session) {
                OnDone::Reattach => {
                    let t = s.term_mut();
                    t.observation = (Obs::Stale, now);
                    t.reattach_at = Some(now + REATTACH_S);
                }
                OnDone::MarkExited => s.term_mut().exited = true,
            },
        }
    }
    changed
}

/// One stream frame (the `stream` callback of `attachStream`).
fn frame<S: TerminalHost>(s: &mut S, raw: &Value, now: f64) {
    let Some(id) = s.term().pty.clone() else { return };
    if !policy::is_current(raw, &id) {
        return;
    }
    let ev = policy::decode(raw);
    if matches!(ev, Event::Observation { .. }) {
        s.term_mut().observation = (Obs::Unknown, now);
    }
    if let Event::Gap { offset, reason } = &ev {
        s.term_mut().offset = *offset;
        write_local(
            s,
            if *reason == GapReason::Trimmed {
                "\r\n[earlier terminal output trimmed]\r\n"
            } else {
                "\r\n[terminal cursor reset; replaying retained output]\r\n"
            },
        );
    } else if let Some(off) = ev.offset() {
        let t = s.term_mut();
        t.offset = t.offset.max(off);
    }
    match ev {
        Event::Data { b64, .. } => {
            s.term_mut().observation = (Obs::ActiveOutput, now);
            restart_blink(s);
            if let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(b64) {
                feed(s.term(), &bytes);
            }
        }
        Event::ProcessExit { .. } | Event::LegacyExit { .. } => {
            if s.term().saw_exit {
                return;
            }
            let t = s.term_mut();
            t.saw_exit = true;
            t.observation = (Obs::Exited, now);
            t.pty = None;
            t.exited = true;
            write_local(s, "\r\n\x1b[90m[process exited -- press Restart]\x1b[0m\r\n");
        }
        Event::MissingSession { error, .. } => {
            if s.term().saw_exit {
                return;
            }
            s.term_mut().observation = (Obs::Stale, now);
            if !s.term().auto_recovered {
                // `auto_recover`: kill the old id and start a new PTY once.
                s.term_mut().pty = None;
                s.act(Action::PostOnly { path: KILL.into(), body: json!({"id": id}) });
                restart(s, true);
            } else {
                let t = s.term_mut();
                t.saw_exit = true;
                t.pty = None;
                t.exited = true;
                let note = policy::notice(error.as_deref());
                let note = if note.is_empty() { String::new() } else { format!(": {note}") };
                write_local(s, &format!("\r\n\x1b[90m[session unavailable{note} -- press Restart]\x1b[0m\r\n"));
            }
        }
        Event::StreamError { .. } => {
            if !s.term().saw_exit {
                s.term_mut().observation = (Obs::Stale, now);
            }
        }
        Event::Gap { .. } | Event::Observation { .. } | Event::Unknown { .. } => {}
    }
}

/// Sends the grid sizes that Ghostty fitted and the keys that it encoded.
fn send_input<S: TerminalHost>(s: &mut S, now: f64) {
    let Some(h) = s.term().handle.clone() else { return };
    collect_keys(s);
    let Some(id) = s.term().pty.clone() else {
        // `term.onData`: keys typed before the PTY exists go nowhere, as in React.
        s.term_mut().outbox.reset();
        return;
    };
    // A size from before the PTY waits in the handle until the PTY is there.
    if let Some(&(cols, rows)) = h.take_resizes().last() {
        let (cols, rows) = policy::safe_dims(f32::from(cols), f32::from(rows));
        s.act(Action::PostOnly { path: RESIZE.into(), body: json!({"id": id, "cols": cols, "rows": rows}) });
    }
    // A write with a reply, as React `postJSON`: the reply is the input receipt.
    if let Some(w) = s.term_mut().outbox.next(&id, now) {
        s.act(Action::Post { path: WRITE.into(), body: json!({"id": id, "data": w.data, "submission_id": w.id}) });
    }
}

/// Puts the bytes that Ghostty encoded behind the input that waits.
fn collect_keys<S: TerminalHost>(s: &mut S) {
    let t = s.term_mut();
    let new = t.keys.as_ref().map(Keys::take).unwrap_or_default();
    if !new.is_empty() {
        t.outbox.push(&new);
        restart_blink(s);
    }
}

/// `harness-run-command` (the Run button of a command row): writes the command with a Return to
/// the live shell, or says that there is none. A command that comes while the card makes its
/// PTY waits for the create, so the first Run of a closed card reaches the new shell.
fn run_command<S: TerminalHost>(s: &mut S) -> bool {
    let Some(req) = s.shell().local(TERMINAL_RUN).filter(|v| !v.is_null()).cloned() else { return false };
    if matches!(s.term().start, Start::Layout | Start::Creating) {
        return false;
    }
    s.act(Action::Local(TERMINAL_RUN.into(), Value::Null));
    let cmd = req["command"].as_str().unwrap_or_default().trim().to_owned();
    if cmd.is_empty() {
        return true;
    }
    match s.term().pty.clone() {
        // The keys typed before it go first. `send_input` posts it in this sync.
        Some(_) => {
            collect_keys(s);
            s.term_mut().outbox.push(format!("{cmd}\r").as_bytes());
            restart_blink(s);
        }
        // `termRef.current?.writeln(...)`: the text, then a line end.
        None => write_local(s, "\r\n\x1b[90m[no live shell -- press Restart, then Run again]\x1b[0m\r\n"),
    }
    true
}

// Add to chat (`TerminalPane.tsx` `addSelectionToChat`, `lib/terminalSelection.ts`).

/// The live selection text of the terminal (`readLiveTerminalSelection`).
fn selection_text<S: TerminalHost>(s: &S) -> String {
    let t = s.term();
    t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()).and_then(|tab| tab.session.selected_text()).unwrap_or_default()
}

/// Does the terminal hold a selection that Cmd/Ctrl+L adds to the chat? Text that is only
/// spaces is not one (React `readLiveTerminalSelection(term).trim()`). The focus does not
/// matter: React listens on the window. The app calls this before its own Cmd/Ctrl+L.
pub fn has_selection<S: TerminalHost>(s: &S) -> bool {
    !selection_text(s).trim().is_empty()
}

/// The selected viewport rows: the first, the last, and the first selected column of the last.
fn selected_rows(snap: &TerminalSnapshot) -> Option<(usize, usize, u16)> {
    let mut first = None;
    let mut last = None;
    for (i, r) in snap.screen_rows.iter().enumerate() {
        let start = r.bg_spans.iter().filter(|b| b.selected).map(|b| b.start_col).min().or_else(|| r.cells.iter().position(|c| c.selected).map(|c| c as u16));
        if let Some(c) = start {
            first.get_or_insert(i);
            last = Some((i, c));
        }
    }
    let (l, c) = last?;
    Some((first?, l, c))
}

/// `addSelectionToChat(term, "term")`: puts the selection and its label in
/// `shell::TERMINAL_SELECTION`, asks for the composer focus, and clears the selection. False
/// when there is no selection text.
fn add_selection<S: TerminalHost>(s: &mut S) -> bool {
    let text = selection_text(s);
    if text.trim().is_empty() {
        return false;
    }
    let label = {
        let t = s.term();
        let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return false };
        let snap = tab.session.peek();
        // xterm `getSelectionPosition`: rows of the whole buffer from its top.
        let shown = selected_rows(&snap).map(|(a, b, _)| (snap.scrollbar.offset + a as u64, snap.scrollbar.offset + b as u64));
        let rows = policy::selection_rows(t.sel_rows.get(), shown);
        tab.session.select(SelectionOp::Clear);
        t.sel_rows.set(None);
        policy::selection_label(&text, "term", rows)
    };
    s.act(Action::Local(TERMINAL_SELECTION.into(), json!({"label": label, "text": text.trim()})));
    s.act(Action::Local(FOCUS_COMPOSER.into(), json!(true)));
    true
}

/// The char of a key press for a shortcut.
fn key_char(ev: &KeyEvent) -> Option<char> {
    match &ev.key {
        Key::Command(c) => Some(*c),
        Key::Text(t) => {
            let mut it = t.chars();
            let c = it.next()?;
            it.next().is_none().then_some(c)
        }
        _ => None,
    }
}

/// Cmd/Ctrl+L adds the selection to the chat. With no selection Ctrl+L goes to the shell, and
/// Cmd+L gives the composer the focus.
fn add_shortcut<S: TerminalHost>(s: &mut S, ev: &KeyEvent) -> bool {
    policy::is_add_selection_shortcut(ev.mods.cmd, ev.mods.shift, key_char(ev)) && add_selection(s)
}

/// The rows of the screen for the link search.
fn screen_rows(snap: &terminal::TerminalSnapshot) -> Vec<links::ScreenRow> {
    snap.screen_rows
        .iter()
        .map(|r| {
            let mut cells: Vec<String> = r
                .cells
                .iter()
                .map(|c| match r.cell_string(c) {
                    _ if c.flags.contains(CellFlags::WIDE_SPACER_TAIL) => String::new(),
                    blank if blank.is_empty() => " ".into(),
                    text => text,
                })
                .collect();
            // The snapshot cuts the blank end of a row. A row that wraps is full.
            if r.wrapped {
                cells.resize(usize::from(snap.cols), " ".into());
            }
            links::ScreenRow { cells, wraps: r.wrapped }
        })
        .collect()
}

/// Opens the link under a press (`attachTerminalLinkHandlers`): a URL in the Browser card, a path
/// in the editor.
fn open_link_at<S: TerminalHost>(s: &mut S, col: u16, row: u16, tx: &mut Tx) {
    let link = {
        let t = s.term();
        let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return };
        let snap = tab.session.peek();
        let rows = screen_rows(&snap);
        links::link_at(&rows, usize::from(row), usize::from(col))
    };
    match link {
        Some(links::Link::Url(url)) => {
            tx.instant();
            s.act(Action::Local(BROWSER_URL.into(), Value::String(url)));
            s.act(Action::Board(BoardOp::Open("browser".into())));
        }
        Some(links::Link::Path(p)) => {
            if let Some(req) = marionette_ui::links::open_request(&p) {
                tx.instant();
                s.act(Action::Local(OPEN_FILE.into(), req));
            }
        }
        None => {}
    }
}

/// Takes the reply of the write in flight (`writeInput`).
fn receipt<S: TerminalHost>(s: &mut S) {
    if let Some(reply) = s.shell().posted(WRITE).cloned() {
        s.term_mut().outbox.reply(&reply);
        s.act(Action::ForgetPost(WRITE.into()));
    }
}

// The view.

/// The body letter spacing, 0.0040625 rem, that every text inherits.
fn trk() -> f32 {
    rem(0.0040625)
}
/// `text-ui-10`.
fn ui10(weight: f32) -> TextStyle {
    tokens::ui(10.0, weight).lh(15.0).tracking(trk())
}
/// `transition-colors`: `duration-fast` with the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// Lucide `RotateCw`, the SVG body copied from `lucide-react`.
static ROTATE_CW: Icon = Icon {
    name: "lucide-rotate-cw",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></g>"#,
};

/// The card: the header row and the terminal.
pub fn view<S: TerminalHost>(s: &S) -> El {
    col().key("terminal-card").w_full().h_full().min_h(0.0).grow(1.0).child(header::<S>(s)).child(body::<S>(s))
}

/// The title, the status words when there are any, and Restart.
fn header<S: TerminalHost>(s: &S) -> El {
    let t = s.term();
    let c = colors();
    // `uppercase tracking-wider`: 0.05 em.
    let title = text("TERMINAL").key("label").font(tokens::ui(10.0, 500.0).lh(15.0).tracking(0.5)).color(c.faint).single_line();
    let words = (!t.status.is_empty()).then(|| text(t.status).key("terminal-status").font(ui10(400.0)).color(c.muted).truncate());
    let caption = row().w_full().center_y().gap(rem(0.5)).child(title.shrink_by(0.0)).children(words.map(|w| el().grow(1.0).min_w(0.0).child(w)));
    let (ink, hover_ink, edge, fill, hover_fill) = if t.exited {
        (c.accent, c.accent, c.accent.alpha(0.3), c.accent.alpha(0.15), c.accent.alpha(0.25))
    } else {
        (c.faint, c.muted, c.edge2, Color::TRANSPARENT, c.panel2.alpha(0.6))
    };
    let button = row()
        .key("terminal-restart")
        .role("button")
        // React `title`: the native tooltip of Electron does not show in the reference
        // pictures, so the hint is the accessible name only.
        .label("Restart terminal (kills the current shell and starts a fresh one)")
        .shrink_by(0.0)
        .center_y()
        .gap(rem(0.25))
        .px(rem(0.375))
        .py(rem(0.125))
        .radius(rem(0.25))
        .border(1.0, edge)
        .border_layout()
        .fill(fill)
        .hover_fill(hover_fill)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .cursor(rune::Cursor::Pointer)
        .child(icon(&ROTATE_CW, 11.0).key("icon").color(ink).group_color(hover_ink))
        .child(text("Restart").key("text").font(ui10(400.0)).color(ink).group_color(hover_ink))
        .on_press(|s: &mut S| restart(s, false));
    row()
        .key("terminal-head")
        .w_full()
        .shrink_by(0.0)
        .center_y()
        .justify_between()
        .gap(rem(0.5))
        .px(rem(0.75))
        .py(rem(0.5))
        .pb(rem(0.5) + 1.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge)
        .child(el().key("caption").grow(1.0).min_w(0.0).child(caption))
        .child(button)
}

/// The host box (`absolute inset-0 p-1.5`) and the xterm element in it: the xterm background,
/// as tall as its rows, and the grid.
fn body<S: TerminalHost>(s: &S) -> El {
    let t = s.term();
    let fit = fitted();
    if fit != t.fit.get() {
        t.fit.set(fit);
        // The create waits for the first layout: run the sync again.
        if t.start == Start::Layout
            && let Some(w) = &t.waker
        {
            w();
        }
    }
    let (_, rows) = fit.unwrap_or((80, 24));
    let track = f32::from(rows) * grid::CELL_H;
    let screen = screen::<S>(s);
    // The track sits at the right edge of the box, as the xterm scrollable element.
    let right = rune::memo::window_layout_with(XTERM, |r| r[2]).unwrap_or(0.0);
    let xterm = col()
        .key(XTERM)
        .w_full()
        .h(track)
        .shrink_by(0.0)
        .fill(grid::BG.to_rune())
        .child(screen)
        .children((right > SCROLLBAR_W).then(|| scrollbar(s, track).absolute(right - SCROLLBAR_W, 0.0)));
    col().key(BODY).w_full().grow(1.0).min_h(0.0).padding(rem(0.375)).clip_rounded(0.0).child(xterm).children(add_button::<S>(s))
}

/// The React button width that the fallback place and the clamp use (`terminalSelectionAnchor`).
const ADD_W: f32 = 120.0;
/// `bg-[#0f1113]`.
const ADD_FILL: &str = "#0f1113";

/// "Add to chat (Cmd+L)" while the terminal has a selection: under the last selected row, else at
/// the top right (`right: 12, top: 8`).
fn add_button<S: TerminalHost>(s: &S) -> Option<El> {
    let t = s.term();
    let tab = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first())?;
    if tab.session.selected_text().is_none_or(|x| x.trim().is_empty()) {
        return None;
    }
    let (w, h) = rune::memo::window_layout_with(BODY, |r| (r[2], r[3]))?;
    let pad = rem(0.375);
    let snap = tab.session.peek();
    let (x, y) = match selected_rows(&snap) {
        Some((_, last, c)) => policy::selection_anchor((pad + f32::from(c) * grid::cell_w(), pad + (last + 1) as f32 * grid::CELL_H), (w, h)),
        None => {
            let bw = rune::memo::window_layout_with("terminal-add-to-chat", |r| r[2]).unwrap_or(ADD_W);
            (w - 12.0 - bw, 8.0)
        }
    };
    let c = colors();
    let hint = policy::shortcut_hint();
    Some(
        row()
            .key("terminal-add-to-chat")
            .role("button")
            .label(format!("Add selection to chat ({hint})"))
            .absolute(x, y)
            .shrink_by(0.0)
            .center_y()
            .px(rem(0.375))
            .py(rem(0.125))
            .radius(rem(0.25))
            .border(1.0, c.edge2)
            .border_layout()
            .fill(tokens::hex(ADD_FILL))
            .hover_fill(c.panel2.alpha(0.8))
            .hover_group_pointer()
            .hover_motion(fade(), fade())
            .cursor(rune::Cursor::Pointer)
            .child(text("Add to chat").key("text").font(ui10(400.0)).color(c.faint).group_color(c.muted).single_line())
            .child(text(hint).key("hint").font(ui10(400.0)).color(c.faint).group_color(c.muted).opacity(0.6).ml(rem(0.25)).single_line())
            .on_press(|s: &mut S| {
                add_selection(s);
            }),
    )
}

/// The xterm scrollbar: a track of `SCROLLBAR_W` at the right edge of the box, with no fill, and
/// a slider in the foreground color at 20 % opacity (xterm `scrollbarSliderBackground`).
fn scrollbar<S: TerminalHost>(s: &S, track: f32) -> El {
    let bar = el().key("terminal-scrollbar").w(SCROLLBAR_W).h(track).shrink_by(0.0).inert();
    let t = s.term();
    let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return bar };
    let sb = tab.session.peek().scrollbar;
    match policy::slider(sb.total, sb.offset, sb.len, track) {
        Some((top, h)) => bar.child(el().absolute(0.0, top).size(SCROLLBAR_W, h).fill(grid::FG.to_rune().alpha(0.2))),
        None => bar,
    }
}

/// The size of a cell in device pixels, as Ghostty gets it.
fn cell_px() -> (u32, u32) {
    let scale = tokens::scale().max(1.0);
    ((grid::cell_w() * scale).round().max(1.0) as u32, (grid::CELL_H * scale).round() as u32)
}

/// The grid at the size of the last layout of the box.
fn screen<S: TerminalHost>(s: &S) -> El {
    let t = s.term();
    let cell_w = grid::cell_w();
    let tab = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first());
    let Some(tab) = tab else { return el() };
    let (cols, rows) = t.fit.get().unwrap_or((80, 24));
    let (px_w, px_h) = cell_px();
    tab.ensure_fit(cols, rows, px_w, px_h);
    // The number before the read: a screen that comes between the two draws again.
    t.drawn_screen.set(tab.session.generation());
    let snap = tab.session.snapshot();
    let slots = usize::from(rows);
    let grid_rows = grid::rows(&snap, slots);
    let w = f32::from(cols) * cell_w;
    let h = slots as f32 * grid::CELL_H;
    let focused = t.focused.get();
    let mut g = rune::grid(snap.cols.max(1), cell_w, grid::CELL_H, grid_rows).key("terminal-grid").w(w).h(h);
    let cur = snap.cursor;
    let show_cursor = cur.visible && cur.in_viewport;
    if show_cursor {
        g = g.grid_caret(cur.col, cur.row);
    }
    let (x, y) = (f32::from(cur.col) * cell_w, f32::from(cur.row) * grid::CELL_H);
    // `blink_block`: the block in the cursor color with the glyph in the background color, then
    // for the other half of the blink only the glyph, in the cursor color.
    let lit = t.lit.get();
    let glyph = grid::cursor_text(&snap);
    let cursor = (show_cursor && focused && (lit || glyph.is_some())).then(|| {
        let (fill, ink) = if lit { (grid::CURSOR, grid::BG) } else { (grid::BG, grid::CURSOR) };
        let block = el().key("terminal-cursor").absolute(x, y).size(if cur.wide_tail { cell_w * 2.0 } else { cell_w }, grid::CELL_H).fill(fill.to_rune()).inert();
        match glyph {
            Some(ch) => block.child(text(ch).font(grid::style()).color(ink.to_rune())),
            None => block,
        }
    });
    let ime = (focused && !cur.password_input).then(|| el().key("terminal-ime").absolute(x, y).size(cell_w, grid::CELL_H).a11y_hidden().ime_cursor());
    let mut screen = el().key(surface::grid::SCREEN_KEY);
    // Only a program that asked for the mouse gets the other buttons and the moves.
    if snap.mouse_tracking {
        screen = screen.pointer_buttons([PointerButton::Middle, PointerButton::Secondary]);
    }
    if snap.mouse_motion {
        screen = screen.on_pointer_move_local(|s: &mut S, p: PointerEvent, tx: &mut Tx| hover(s, p, tx));
    }
    screen
        .w(w)
        .h(h)
        .focusable(true)
        .no_focus_ring()
        .label("Terminal input")
        .cursor(rune::Cursor::Text)
        .on_focus_change(|s: &mut S, on: bool, _tx: &mut Tx| {
            s.term().focused.set(on);
            restart_blink(s);
        })
        // The element takes the keys first, so Space goes to the shell and does not press it.
        .on_key(|s: &mut S, ev: &KeyEvent, tx: &mut Tx| add_shortcut(s, ev) || key(s, ev, tx))
        .on_drag(move |s: &mut S, d: &mut Drag, tx: &mut Tx| select(s, d, tx))
        .on_wheel(|s: &mut S, ev: WheelEvent, tx: &mut Tx| wheel(s, ev, tx))
        .child(g)
        .children(cursor)
        .children(ime)
}

/// The screen of `snap` for the pointer rules.
fn pointer_screen(snap: &TerminalSnapshot) -> mouse::Screen {
    mouse::Screen { cell: (grid::cell_w(), grid::CELL_H), px: cell_px(), cols: snap.cols, rows: snap.rows }
}

/// Sends one mouse report. Ghostty encodes it as the program asked, or drops it when the program
/// did not ask for this kind.
fn report(t: &Terminal, snap: &TerminalSnapshot, kind: MouseKind, button: MouseBtn, at: (f32, f32), mods: rune::Mods) {
    let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return };
    let screen = pointer_screen(snap);
    let cell = Some(screen.cell_at(at.0, at.1));
    if t.reported.replace(cell) == cell && kind == MouseKind::Move && !snap.mouse_sgr_pixels {
        return;
    }
    let (x_px, y_px) = screen.report_point(at.0, at.1, snap.mouse_sgr_pixels);
    tab.session.send_mouse(MouseInput { x_px, y_px, kind, button, shift: mods.shift, ctrl: mods.ctrl, alt: mods.alt, cmd: mods.logo });
    kick(t);
}

/// A move with no button, for a program that asked for each move (`?1003`).
fn hover<S: TerminalHost>(s: &mut S, p: PointerEvent, tx: &mut Tx) {
    tx.live_only();
    let (t, mods) = (s.term(), tx.mods());
    let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return };
    let snap = tab.session.peek();
    if snap.mouse_motion && !p.pressing && !mods.shift {
        report(t, &snap, MouseKind::Move, MouseBtn::None, (p.x, p.y), mods);
    }
}

/// While a program asks for the mouse, a press without Shift and its drag go to the program.
/// Else a press clears the selection, a drag selects cells, a double press a word, a triple a
/// line. In both cases a click opens the link under it, as the xterm linkifier does.
fn select<S: TerminalHost>(s: &mut S, d: &mut Drag, tx: &mut Tx) {
    tx.focus(surface::grid::SCREEN_KEY, false);
    s.term().focused.set(true);
    let t = s.term();
    let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return };
    let snap = tab.session.peek();
    let (col, row) = pointer_screen(&snap).cell_at(d.x, d.y);
    let pressed = mouse::button(tx.button());
    if d.phase == Phase::Down {
        t.drag_from.set((col, row));
        t.drag_moved.set(false);
        t.edge.set(None);
        t.reporting.set((snap.mouse_tracking && !tx.mods().shift).then_some(pressed));
    } else if t.drag_from.get() != (col, row) {
        t.drag_moved.set(true);
    }
    let click = d.phase == Phase::Up && d.clicks == 1 && !d.cancelled && !t.drag_moved.get() && pressed == MouseBtn::Left;
    if let Some(button) = t.reporting.get() {
        let kind = match d.phase {
            Phase::Down => {
                // xterm keeps no selection while a program has the mouse.
                tab.session.select(SelectionOp::Clear);
                t.sel_rows.set(None);
                MouseKind::Press
            }
            Phase::Move => MouseKind::Move,
            Phase::Up => {
                t.reporting.set(None);
                MouseKind::Release
            }
        };
        report(t, &snap, kind, button, (d.x, d.y), tx.mods());
    } else if pressed == MouseBtn::Left {
        match d.phase {
            Phase::Down => {
                let at = GridPoint::Viewport { col, row };
                // The buffer row of the pointer: the top row of the screen in the buffer, plus its row.
                let abs = snap.scrollbar.offset + u64::from(row);
                t.anchor.set((col, u32::try_from(abs).unwrap_or(u32::MAX)));
                // A word or a line is one row. A plain press clears the selection.
                t.sel_rows.set((d.clicks == 2 || d.clicks == 3).then_some((abs, abs)));
                tab.session.select(match d.clicks {
                    2 => SelectionOp::Word(at),
                    3 => SelectionOp::Line(at),
                    _ => SelectionOp::Clear,
                });
            }
            Phase::Move if d.clicks < 2 => {
                let rows = mouse::edge_rows(d.y, f32::from(snap.rows) * grid::CELL_H);
                select_to(t, &snap, snap.scrollbar.offset, rows, (col, row));
                // A drag that stays past the edge keeps the time of its next step.
                let due = t.edge.get().map_or(tx.clock() + mouse::EDGE_STEP_S, |e| e.1);
                t.edge.set((rows != 0).then_some((rows, due)));
                if rows != 0 {
                    t.drag_moved.set(true);
                    tx.wake_at(due);
                }
            }
            Phase::Move => {}
            Phase::Up => t.edge.set(None),
        }
    }
    if click {
        open_link_at(s, col, row, tx);
    }
}

/// Selects from the start of the drag to the screen cell `at`, or to the end of the edge row when
/// the pointer is past an edge (`edge`: the rows of a scroll step). `top` is the buffer row at the
/// top of the screen.
fn select_to(t: &Terminal, snap: &TerminalSnapshot, top: u64, edge: isize, at: (u16, u16)) {
    let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return };
    let (col, row) = match edge {
        ..0 => (0, 0),
        0 => at,
        1.. => (snap.cols.saturating_sub(1), snap.rows.saturating_sub(1)),
    };
    let (from_col, from_row) = t.anchor.get();
    let (from, to) = (u64::from(from_row), top + u64::from(row));
    t.sel_rows.set(Some((from.min(to), from.max(to))));
    tab.session.select(SelectionOp::Range {
        start: GridPoint::Screen { col: from_col, row: from_row },
        end: GridPoint::Screen { col, row: u32::try_from(to).unwrap_or(u32::MAX) },
        rectangular: false,
    });
}

/// `_dragScroll`: while a selection drag stays past an edge, scrolls and selects to that edge.
fn edge_scroll<S: TerminalHost>(s: &S, now: f64, tx: &mut Tx) {
    let t = s.term();
    let Some((rows, mut due)) = t.edge.get() else { return };
    let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return };
    if now >= due {
        // The scroll runs on the thread of Ghostty: read the place before it.
        let snap = tab.session.peek();
        tab.session.scroll(ScrollOp::Delta(rows));
        let bar = &snap.scrollbar;
        let top = bar.offset.saturating_add_signed(rows as i64).min(bar.total.saturating_sub(bar.len));
        select_to(t, &snap, top, rows, (0, 0));
        due = now + mouse::EDGE_STEP_S;
        t.edge.set(Some((rows, due)));
    }
    tx.wake_at(due);
}

/// The wheel scrolls the scrollback a row for each 14 px. A program that asked for the mouse gets
/// one wheel report for each event that makes a row, as in xterm. On the alternate screen the
/// wheel sends arrow keys.
fn wheel<S: TerminalHost>(s: &mut S, ev: WheelEvent, tx: &mut Tx) -> bool {
    tx.instant();
    let t = s.term();
    let Some(tab) = t.pane.workspaces.get(&t.ws).and_then(|w| w.tabs.first()) else { return false };
    let acc = t.wheel.get() + ev.dy;
    let lines = (acc / grid::CELL_H).trunc() as isize;
    t.wheel.set(acc - lines as f32 * grid::CELL_H);
    if lines == 0 {
        return true;
    }
    let snap = tab.session.peek();
    if snap.mouse_tracking && !ev.mods.shift {
        let button = if lines > 0 { MouseBtn::WheelUp } else { MouseBtn::WheelDown };
        report(t, &snap, MouseKind::Press, button, (ev.x, ev.y), ev.mods);
    } else if snap.alt_screen {
        let key = if lines > 0 { GhosttyKey::ArrowUp } else { GhosttyKey::ArrowDown };
        for _ in 0..lines.unsigned_abs().min(50) {
            tab.session.send_key(KeyInput::press(key));
        }
        kick(t);
    } else {
        tab.session.scroll(ScrollOp::Delta(-lines));
    }
    true
}

/// Keys go to the terminal while it has the keyboard. Cmd/Ctrl+L with a selection adds it to
/// the chat whether or not the terminal has the keyboard (React listens on the window).
pub fn on_key<S: TerminalHost>(s: &mut S, ev: &KeyEvent, tx: &mut Tx) -> bool {
    if s.shell().board.shows(TAB) && add_shortcut(s, ev) {
        return true;
    }
    key(s, ev, tx)
}

/// Gives a key to Ghostty and watches for its bytes.
fn key<S: TerminalHost>(s: &mut S, ev: &KeyEvent, tx: &mut Tx) -> bool {
    let taken = surface::key_terminal(s, ev, tx);
    if taken {
        kick(s.term());
    }
    taken
}

/// Text input (IME) goes to the terminal while it has the keyboard.
pub fn on_ime<S: TerminalHost>(s: &mut S, ime: &Ime) -> bool {
    let taken = surface::ime_terminal(s, ime);
    if taken {
        kick(s.term());
    }
    taken
}

#[cfg(test)]
mod key_tests {
    use super::*;
    use surface::TerminalKeyIntercept::{Pass, SendToTerminal, SkipTerminal};

    fn ctrl(key: Key, shift: bool) -> KeyEvent {
        // Off macOS the primary key is Ctrl.
        KeyEvent { key, mods: rune::Mods { ctrl: true, cmd: true, shift, ..Default::default() } }
    }
    fn cmd(key: Key, shift: bool) -> KeyEvent {
        KeyEvent { key, mods: rune::Mods { logo: true, cmd: true, shift, ..Default::default() } }
    }

    #[test]
    fn the_shell_gets_its_ctrl_keys_off_macos() {
        for key in "wfbijlnr".chars().map(Key::Command).chain([Key::Up, Key::Down]) {
            assert!(matches!(key_route(false, &ctrl(key.clone(), false)), SendToTerminal), "{key:?}");
        }
        // Paste, copy and plain keys keep their rules.
        for key in [Key::Command('v'), Key::Command('c'), Key::Left] {
            assert!(matches!(key_route(false, &ctrl(key.clone(), false)), Pass), "{key:?}");
        }
        assert!(matches!(key_route(false, &KeyEvent { key: Key::Up, mods: rune::Mods::default() }), Pass));
    }

    #[test]
    fn no_key_opens_the_find_field_that_the_card_does_not_draw() {
        assert!(matches!(key_route(false, &ctrl(Key::Command('F'), true)), SkipTerminal));
        assert!(matches!(key_route(true, &cmd(Key::Command('f'), false)), SkipTerminal));
        assert!(matches!(key_route(true, &cmd(Key::Command('f'), true)), SkipTerminal));
        assert!(matches!(key_route(true, &cmd(Key::Command('w'), false)), SkipTerminal));
        assert!(matches!(key_route(true, &cmd(Key::Command('v'), false)), Pass));
    }
}
