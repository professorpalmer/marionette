//! The turn-end effects and the notification permission (React `Conversation.tsx`
//! `triggerCompletionEffects`, `completionNotify.ts` and the mount request).
//!
//! - At start and at each window focus, the app reads the system permission (`rune_notify::permission`). The
//!   next [`sync`] puts it in the app fact `notification_permission` and, when the notify
//!   preference is on and the permission is `default`, asks for it one time (React mount effect).
//! - [`take_post`] answers the desktop call `notification.requestPermission` with the browser
//!   words `granted`, `denied` or `default`.
//! - [`Notifier::turn_end`] runs the effects of one turn end: a notification "Marionette" /
//!   "Run complete" when the window is not in front, and the React tone when the sound is on.
//!   [`Gate::decide`] is the pure decision: one effect for each turn.
//!
//! A parity run (`MARIONETTE_FIXTURES`) or a headless run (`--snap` and the like) is off: it reads
//! no permission, shows no notification and plays no sound. In a parity run the fixtures answer
//! the desktop call. `MARIONETTE_NOTIFY=on` turns a headless run on (not a parity run), so a live
//! test can drive a turn end with `--async --send`. Each step writes a `notify:` line to stderr.
//!
//! macOS: only a bundled `.app` with a bundle id can use `UNUserNotificationCenter`. A bare cargo
//! binary gets `Unavailable`, which is the fact `unsupported` (React: no `Notification`). Nothing
//! then shows, and nothing crashes.

use std::collections::VecDeque;
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};

use marionette_ui::Shell;
use rune::Waker;
use serde_json::Value;

use crate::net::Ev;

/// The desktop call that asks for the system permission.
pub const REQUEST: &str = "/bridge/desktop/notification.requestPermission";
/// The title and body of the turn-end notification (React `new Notification(...)`).
pub const TITLE: &str = "Marionette";
pub const BODY: &str = "Run complete";

/// The system permission, in the words of the browser `Notification.permission`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Perm {
    Default,
    Granted,
    Denied,
    /// No notification API for this process (React: `typeof Notification === "undefined"`).
    Unsupported,
}

impl Perm {
    /// The word of the app fact `notification_permission`.
    pub fn word(self) -> &'static str {
        match self {
            Perm::Default => "default",
            Perm::Granted => "granted",
            Perm::Denied => "denied",
            Perm::Unsupported => "unsupported",
        }
    }

    /// The reply of `notification.requestPermission`. The browser call answers only `granted`,
    /// `denied` or `default`. A process that cannot notify answers `denied`.
    pub fn request_word(self) -> &'static str {
        match self {
            Perm::Unsupported => "denied",
            p => p.word(),
        }
    }

    fn from_os(p: rune_notify::Permission) -> Self {
        match p {
            rune_notify::Permission::Allowed | rune_notify::Permission::Provisional => Perm::Granted,
            rune_notify::Permission::NotDetermined => Perm::Default,
            rune_notify::Permission::Denied => Perm::Denied,
            _ => Perm::Unsupported,
        }
    }
}

/// How one turn ended (React `status`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum End {
    /// `assistant_done`: status `done`.
    Done,
    /// An `error` or `turn_error` frame, or a stream that failed: status `error`.
    Error,
}

/// The state that the decision reads at a turn end.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Context {
    /// React `notifyPrefEnabled`.
    pub notify: bool,
    /// React `soundPrefEnabled`.
    pub sound: bool,
    /// The window is in front and has the focus (React `!document.hidden && document.hasFocus()`).
    pub focused: bool,
    pub permission: Perm,
}

/// What to do with the notification at a turn end.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Notice {
    None,
    /// The permission is `granted`: show it.
    Show,
    /// The permission is `default`: ask, then show it when the reply is `granted`.
    AskThenShow,
}

/// The effects of one turn end.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Effects {
    pub notice: Notice,
    pub sound: bool,
}

/// The pure turn-end decision. It keeps the ids of the last turns that ended, so each turn gets
/// its effects one time, also when its end comes again (a replayed `assistant_done`).
#[derive(Debug, Default)]
pub struct Gate {
    seen: VecDeque<String>,
}

/// The number of turn ids that the gate keeps.
const SEEN: usize = 64;

impl Gate {
    /// The effects of the end of turn `turn`, or `None` when that turn ended before.
    pub fn decide(&mut self, turn: &str, end: End, cx: Context) -> Option<Effects> {
        if self.seen.iter().any(|t| t == turn) {
            return None;
        }
        if self.seen.len() == SEEN {
            self.seen.pop_front();
        }
        self.seen.push_back(turn.to_owned());
        // React runs the same effects for `done` and `error`.
        let _ = end;
        // `shouldShowCompletionNotification`: notify on and the window hidden or not focused.
        let notice = if !cx.notify || cx.focused {
            Notice::None
        } else {
            match cx.permission {
                Perm::Granted => Notice::Show,
                Perm::Default => Notice::AskThenShow,
                Perm::Denied | Perm::Unsupported => Notice::None,
            }
        };
        Some(Effects { notice, sound: cx.sound })
    }

    /// Turn `turn` starts: an ended turn that an edit or a failed send took away can have had its id.
    pub fn begin(&mut self, turn: &str) {
        self.seen.retain(|t| t != turn);
    }
}

/// The permission that the OS callbacks write and [`sync`] publishes.
#[derive(Debug, Default)]
struct Known {
    perm: Option<Perm>,
    /// The value in the app fact.
    published: Option<Perm>,
}

/// The notification state of the app.
#[derive(Default)]
pub struct Notifier {
    /// Off in a parity or headless run.
    on: bool,
    gate: Gate,
    known: Arc<Mutex<Known>>,
    /// The mount request ran.
    asked: bool,
    waker: Option<Waker>,
}

/// True in a parity run: the fixtures answer and no OS call goes out.
fn parity() -> bool {
    std::env::var_os("MARIONETTE_FIXTURES").is_some()
}

impl Notifier {
    /// Turns the effects on (a window run) and reads the system permission. A headless run with
    /// `MARIONETTE_NOTIFY=on` is on too, for a live test of a turn end (`--async --send`).
    pub fn start(&mut self, headless: bool, waker: Waker) {
        let forced = std::env::var("MARIONETTE_NOTIFY").is_ok_and(|v| v == "on");
        self.on = (!headless || forced) && !parity();
        self.waker = Some(waker);
        self.read_permission();
    }

    /// Reads the system permission: at the start, and at each window focus, because the user can
    /// change it in the system settings.
    pub fn read_permission(&self) {
        if !self.on {
            return;
        }
        let (known, wake) = (self.known.clone(), self.waker.clone());
        rune_notify::permission(move |p| {
            let perm = Perm::from_os(p);
            if lock(&known).perm.replace(perm) == Some(perm) {
                return;
            }
            eprintln!("notify: system permission {}", perm.word());
            if let Some(w) = wake {
                w();
            }
        });
    }

    /// A new turn with the reply id `turn` starts.
    pub fn turn_began(&mut self, turn: &str) {
        self.gate.begin(turn);
    }

    /// The permission that the last OS reply gave, else the app fact.
    fn permission(&self, shell: &Shell) -> Perm {
        if let Some(p) = lock(&self.known).perm {
            return p;
        }
        match shell.facts.notification_permission.as_str() {
            "granted" => Perm::Granted,
            "denied" => Perm::Denied,
            "unsupported" => Perm::Unsupported,
            _ => Perm::Default,
        }
    }

    /// Runs the effects of the end of turn `turn` (React `triggerCompletionEffects`). Call it on
    /// the UI thread: it reads the window focus.
    pub fn turn_end(&mut self, shell: &Shell, turn: &str, end: End) {
        if !self.on {
            return;
        }
        let (notify, sound) = prefs(shell);
        let cx = Context { notify, sound, focused: rune_notify::app_focused(), permission: self.permission(shell) };
        let Some(fx) = self.gate.decide(turn, end, cx) else {
            return;
        };
        eprintln!("notify: turn end {turn} {end:?} {cx:?} -> {fx:?}");
        match fx.notice {
            Notice::None => {}
            Notice::Show => show(turn),
            Notice::AskThenShow => {
                let (known, wake, turn) = (self.known.clone(), self.waker.clone(), turn.to_owned());
                eprintln!("notify: request permission (rune_notify::request_permission)");
                rune_notify::request_permission(move |p| {
                    let perm = Perm::from_os(p);
                    lock(&known).perm = Some(perm);
                    if perm == Perm::Granted {
                        show(&turn);
                    }
                    if let Some(w) = wake {
                        w();
                    }
                });
            }
        }
        if fx.sound {
            tone();
        }
    }
}

/// Publishes a new permission in the app fact, and runs the mount request one time (React: notify
/// on and the permission `default`). True when the fact changed.
pub fn sync(n: &mut Notifier, shell: &mut Shell, evs: &Sender<Ev>) -> bool {
    if !n.on {
        return false;
    }
    let perm = {
        let mut k = lock(&n.known);
        let Some(perm) = k.perm else { return false };
        if k.published == Some(perm) {
            return false;
        }
        k.published = Some(perm);
        perm
    };
    shell.facts.notification_permission = perm.word().into();
    // The Settings page shows the reply of the last request before the fact.
    shell.posts.remove(REQUEST);
    if !n.asked {
        n.asked = true;
        if prefs(shell).0 && perm == Perm::Default {
            eprintln!("notify: mount request (notify on, permission default)");
            request(n, None, evs);
        }
    }
    true
}

/// The seam in `Host::act` (`Action::Post`): answers `notification.requestPermission` from the
/// system. True when it took the post. The reply comes as `Ev::Posted`.
pub fn take_post(h: &mut crate::host::Host, path: &str) -> bool {
    if path != REQUEST || !h.notify.on {
        return false;
    }
    h.shell.posting.insert(path.to_owned());
    let evs = h.ev_tx.clone();
    request(&h.notify, Some(path.to_owned()), &evs);
    true
}

/// Asks the system for the permission. The reply updates the known permission and, for a
/// desktop call, comes back as `Ev::Posted(path, ...)`.
fn request(n: &Notifier, path: Option<String>, evs: &Sender<Ev>) {
    let (known, wake, evs) = (n.known.clone(), n.waker.clone(), evs.clone());
    rune_notify::request_permission(move |p| {
        let perm = Perm::from_os(p);
        eprintln!("notify: request reply {}", perm.word());
        lock(&known).perm = Some(perm);
        if let Some(path) = path {
            let _ = evs.send(Ev::Posted(path, Ok(Value::String(perm.request_word().into()))));
        }
        if let Some(w) = wake {
            w();
        }
    });
}

/// The two preferences of Settings > Notifications: (notify, sound).
fn prefs(shell: &Shell) -> (bool, bool) {
    #[cfg(feature = "settings-notifications")]
    {
        (mn_settings_notifications::notify_enabled(shell), mn_settings_notifications::sound_enabled(shell))
    }
    // A build without the page keeps the React defaults: notify on, sound off.
    #[cfg(not(feature = "settings-notifications"))]
    {
        let _ = shell;
        (true, false)
    }
}

fn lock(m: &Mutex<Known>) -> std::sync::MutexGuard<'_, Known> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// Posts the turn-end notification.
fn show(turn: &str) {
    let n = rune_notify::Notification::new(format!("turn-end-{turn}"), TITLE).body(BODY);
    let posted = rune_notify::post(&n);
    eprintln!("notify: post {TITLE:?} {BODY:?} available={} posted={posted}", rune_notify::available());
}

/// The sample rate of the tone.
const RATE: u32 = 48_000;
/// React: `osc.frequency` 587.33 Hz, gain 0.08 with an exponential fall to 0.00001 over 0.15 s.
const FREQ: f32 = 587.33;
const GAIN: f32 = 0.08;
const FLOOR: f32 = 0.000_01;
const SECONDS: f32 = 0.15;

/// The samples of the React tone (mono `f32`).
pub fn tone_samples(rate: u32) -> Vec<f32> {
    let n = (rate as f32 * SECONDS).round() as usize;
    let fall = (FLOOR / GAIN).ln() / SECONDS;
    (0..n)
        .map(|i| {
            let t = i as f32 / rate as f32;
            GAIN * (fall * t).exp() * (std::f32::consts::TAU * FREQ * t).sin()
        })
        .collect()
}

/// Plays the React tone on a thread of its own: the UI thread does not wait.
fn tone() {
    let spawned = std::thread::Builder::new().name("marionette-tone".into()).spawn(|| {
        let spec = rune::AudioOutputSpec::new(rune::SampleFormat::F32, RATE, 1).app_name("Marionette").stream_name("Turn end");
        let out = match rune::AudioOutput::open(spec) {
            Ok(o) => o,
            Err(e) => {
                eprintln!("notify: tone: no audio output: {e}");
                return;
            }
        };
        let samples = tone_samples(RATE);
        if let Err(e) = out.push_f32(&samples) {
            eprintln!("notify: tone: push failed: {e:?}");
            return;
        }
        out.play();
        out.finish();
        // Keep the output until the tone ended: a drop stops it.
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
        while std::time::Instant::now() < deadline {
            match out.state() {
                rune::AudioOutputState::Ended | rune::AudioOutputState::DeviceLost(_) => break,
                _ => std::thread::sleep(std::time::Duration::from_millis(20)),
            }
        }
        eprintln!("notify: tone played ({:?}, {} frames)", out.backend(), out.heard_frames());
    });
    if let Err(e) = spawned {
        eprintln!("notify: tone: no thread: {e}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cx(notify: bool, focused: bool, permission: Perm) -> Context {
        Context { notify, sound: false, focused, permission }
    }

    #[test]
    fn notify_off_shows_nothing() {
        let mut g = Gate::default();
        let fx = g.decide("t1", End::Done, cx(false, false, Perm::Granted)).unwrap();
        assert_eq!(fx.notice, Notice::None);
    }

    #[test]
    fn focused_window_shows_nothing() {
        let mut g = Gate::default();
        let fx = g.decide("t1", End::Done, cx(true, true, Perm::Granted)).unwrap();
        assert_eq!(fx.notice, Notice::None);
    }

    #[test]
    fn unfocused_or_hidden_window_shows_with_granted() {
        // A hidden (minimized) window has no key window: `focused` is false too.
        let mut g = Gate::default();
        assert_eq!(g.decide("t1", End::Done, cx(true, false, Perm::Granted)).unwrap().notice, Notice::Show);
    }

    #[test]
    fn permission_words_pick_the_notice() {
        let mut g = Gate::default();
        assert_eq!(g.decide("a", End::Done, cx(true, false, Perm::Default)).unwrap().notice, Notice::AskThenShow);
        assert_eq!(g.decide("b", End::Done, cx(true, false, Perm::Denied)).unwrap().notice, Notice::None);
        assert_eq!(g.decide("c", End::Done, cx(true, false, Perm::Unsupported)).unwrap().notice, Notice::None);
    }

    #[test]
    fn done_and_error_get_the_same_effects() {
        let mut g = Gate::default();
        let c = Context { notify: true, sound: true, focused: false, permission: Perm::Granted };
        let done = g.decide("a", End::Done, c).unwrap();
        let err = g.decide("b", End::Error, c).unwrap();
        assert_eq!(done, err);
        assert_eq!(done, Effects { notice: Notice::Show, sound: true });
    }

    #[test]
    fn sound_follows_its_preference_only() {
        let mut g = Gate::default();
        let on = Context { notify: false, sound: true, focused: true, permission: Perm::Denied };
        assert!(g.decide("a", End::Done, on).unwrap().sound);
        assert!(!g.decide("b", End::Done, Context { sound: false, ..on }).unwrap().sound);
    }

    #[test]
    fn one_effect_per_turn_and_a_replay_gives_none() {
        let mut g = Gate::default();
        let c = Context { notify: true, sound: true, focused: false, permission: Perm::Granted };
        assert!(g.decide("t1", End::Done, c).is_some());
        // The same end again (a replayed `assistant_done` after a reload), or an error after it.
        assert!(g.decide("t1", End::Done, c).is_none());
        assert!(g.decide("t1", End::Error, c).is_none());
        assert!(g.decide("t2", End::Done, c).is_some());
        // The prompt of `t1` was edited and sent again: a new turn with the same id.
        g.begin("t1");
        assert!(g.decide("t1", End::Done, c).is_some());
    }

    #[test]
    fn a_new_permission_replaces_the_reply_of_an_old_request() {
        let (mut n, mut shell) = (Notifier { on: true, asked: true, ..Default::default() }, Shell::default());
        shell.posts.insert(REQUEST.into(), Ok("denied".into()));
        lock(&n.known).perm = Some(Perm::Granted);
        assert!(sync(&mut n, &mut shell, &std::sync::mpsc::channel().0));
        assert_eq!((shell.facts.notification_permission.as_str(), shell.posted(REQUEST)), ("granted", None));
    }

    #[test]
    fn the_gate_keeps_a_bounded_list() {
        let mut g = Gate::default();
        let c = cx(true, false, Perm::Granted);
        for i in 0..(SEEN + 10) {
            assert!(g.decide(&format!("t{i}"), End::Done, c).is_some());
        }
        assert_eq!(g.seen.len(), SEEN);
        assert!(g.decide(&format!("t{}", SEEN + 9), End::Done, c).is_none());
    }

    #[test]
    fn request_reply_uses_browser_words() {
        assert_eq!(Perm::Granted.request_word(), "granted");
        assert_eq!(Perm::Default.request_word(), "default");
        assert_eq!(Perm::Denied.request_word(), "denied");
        assert_eq!(Perm::Unsupported.request_word(), "denied");
        assert_eq!(Perm::Unsupported.word(), "unsupported");
    }

    #[test]
    fn os_permission_maps_to_words() {
        assert_eq!(Perm::from_os(rune_notify::Permission::Allowed), Perm::Granted);
        assert_eq!(Perm::from_os(rune_notify::Permission::Provisional), Perm::Granted);
        assert_eq!(Perm::from_os(rune_notify::Permission::NotDetermined), Perm::Default);
        assert_eq!(Perm::from_os(rune_notify::Permission::Denied), Perm::Denied);
        assert_eq!(Perm::from_os(rune_notify::Permission::Unavailable), Perm::Unsupported);
    }

    #[test]
    fn the_tone_is_the_react_tone() {
        let s = tone_samples(48_000);
        assert_eq!(s.len(), 7200);
        let peak = s.iter().fold(0f32, |m, x| m.max(x.abs()));
        assert!(peak <= GAIN && peak > 0.07, "peak {peak}");
        // The fall reaches about the floor at the end.
        let tail = s[s.len() - 100..].iter().fold(0f32, |m, x| m.max(x.abs()));
        assert!(tail < 0.0001, "tail {tail}");
    }
}
