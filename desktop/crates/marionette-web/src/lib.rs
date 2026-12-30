//! The one web engine of the app: Chromium through CEF (`browser_pane::BrowserHost`).
//!
//! CEF is one engine for the whole app, so the app keeps one [`Web`] and gives it to each part
//! that draws a page (the Browser card, the HTML and PDF previews of the editor) through
//! [`WebHost`]. Those parts depend on this crate, never on each other.
//!
//! A part opens a tab with [`Web::open_tab`] and draws it with [`Web::surface`]. The engine
//! renders and takes input only for the tabs that the host names as visible, so `surface`
//! records each tab that the view draws, and [`Web::poll`] sends that set to the engine.
//!
//! A page follows the size of its box live. While the box grows, the page is a little taller than
//! the box ([`LEAD`]), so no empty strip trembles under it.
//!
//! With no engine (no `OPENCODE_BROWSER_ENGINE_APP` in a debug build, no download source in a
//! release build), [`Web::setup`] does nothing, `open_tab` gives none and `surface` draws an
//! empty box.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

pub use browser_pane::profile::PROFILE_ENV;
pub use browser_pane::{BrowserHost, BrowserTab, ContextMenuCommand, DialogKind, PageContextMenu, PageDialog, PermissionKind, PermissionPrompt, tools};
use browser_pane::{DownloadSaveRequest, EngineStatus, PermissionDecision};
use rune::time::Instant;
use rune::{El, FileDialogOptions, FileDialogResult, Tx, Waker, el};

/// A page asked for a new window (`window.open`, `target=_blank`, Cmd+click).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Popup {
    /// The engine tab of the page that asked.
    pub opener: u64,
    pub url: String,
    /// Cmd+click: a tab behind the others.
    pub background: bool,
}

/// The most pop-ups that wait for a part to take them. A part that never takes them (an editor
/// preview) loses the oldest.
const POPUP_CAP: usize = 16;

/// The page answers a new size 2 to 5 frames late (measured 2026-12-22, a drag of 7 points a frame).
/// A box that grows would show an empty strip under the page for that time, and the strip changes
/// its height at each frame. So the page gets the growth of this many frames ahead. The box clips
/// what is too much.
const LEAD: f32 = 7.0;
/// The most that a page is taller than its box (points).
const LEAD_MAX: f32 = 200.0;
/// How long the box must keep its size before the page has exactly that size again.
const REST: Duration = Duration::from_millis(100);

/// What the app does when the engine ended by itself.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Restart {
    /// Start it again as it was.
    Same,
    /// Start it again without the graphics card: it draws its frames in memory (`--cpu-frames`).
    Software,
    /// It ended without the graphics card too. The pages stay empty.
    Stop,
}

/// The ends of the engine. A second end soon after the first is most often its graphics process
/// (a virtual machine, an old graphics card), so the engine then starts without it.
#[derive(Debug, Default)]
struct Ends {
    /// Was the engine ended at the last poll?
    ended: bool,
    last: Option<Instant>,
    software: bool,
}

/// Two ends within this time belong together.
const SOON: Duration = Duration::from_secs(60);

impl Ends {
    /// The status of this poll: did the engine end by itself? Gives an answer once for each end.
    fn step(&mut self, ended: bool, now: Instant) -> Option<Restart> {
        if !std::mem::replace(&mut self.ended, ended) && ended {
            let soon = self.last.replace(now).is_some_and(|t| now.saturating_duration_since(t) < SOON);
            return Some(match (soon, self.software) {
                (false, _) => Restart::Same,
                (true, false) => {
                    self.software = true;
                    Restart::Software
                }
                (true, true) => Restart::Stop,
            });
        }
        None
    }
}

/// The box of a page on the screen.
#[derive(Debug)]
struct PageBox {
    /// The height at the last layout (points).
    h: f32,
    /// How much taller than the box the page is, and until when.
    lead: f32,
    until: Instant,
    /// Did the last view draw it?
    drawn: bool,
}

/// Electron answers these page prompts itself, with no dialog (no `login` or
/// `will-prevent-unload` handler in `main.cjs`): `prompt()` gives null, a "Leave site?" keeps
/// the page, and HTTP auth is cancelled. Rune answers them the same way at once.
pub fn electron_refuses(kind: DialogKind) -> bool {
    matches!(kind, DialogKind::Prompt | DialogKind::Leave)
}

/// The answer of one save dialog: engine tab, request, and the chosen file (none: cancel).
type SaveAnswer = (u64, u64, Option<String>);

/// The save dialogs of the downloads, one at a time. Electron shows them too, with no
/// `will-download` handler.
#[derive(Default)]
struct Saves {
    /// A dialog is open.
    open: bool,
    /// The dialog puts its answer here, and the next poll gives it to the engine.
    answers: Rc<RefCell<Vec<SaveAnswer>>>,
}

impl Saves {
    /// Takes the answers that came, so the next dialog can open.
    fn take_answers(&mut self) -> Vec<SaveAnswer> {
        let got = std::mem::take(&mut *self.answers.borrow_mut());
        self.open &= got.is_empty();
        got
    }

    /// The next request to ask for, when no dialog is open.
    fn next<T>(&mut self, pop: impl FnOnce() -> Option<T>) -> Option<T> {
        if self.open {
            return None;
        }
        let req = pop()?;
        self.open = true;
        Some(req)
    }

    /// Opens the native save dialog for `req`. It does not block: the answer comes later.
    fn ask(&self, req: DownloadSaveRequest, tx: &mut Tx) {
        let answers = self.answers.clone();
        let options = FileDialogOptions { file_name: Some(req.name), ..Default::default() };
        tx.save_file_erased(options, move |_, answer, tx| {
            answers.borrow_mut().push((req.tab_id, req.id, chosen(answer)));
            tx.wake_after(Duration::ZERO);
        });
    }
}

/// The file that the user chose. A closed dialog, or none that could show, cancels the download.
fn chosen(answer: FileDialogResult) -> Option<String> {
    answer.ok().flatten()?.to_str().map(str::to_owned)
}

/// The permission requests `(tab, request)` of tabs that no part draws a prompt for.
fn unasked(waiting: impl IntoIterator<Item = (u64, u64)>, prompts: &HashSet<u64>) -> Vec<(u64, u64)> {
    waiting.into_iter().filter(|(tab, _)| !prompts.contains(tab)).collect()
}

/// The host of the web engine: the app keeps one [`Web`].
pub trait WebHost: 'static {
    fn web(&self) -> &Web;
    fn web_mut(&mut self) -> &mut Web;
}

/// The engine and the tabs that the last view drew.
#[derive(Default)]
pub struct Web {
    host: Option<BrowserHost>,
    /// The tabs that the last view drew (`surface`), in draw order.
    drawn: RefCell<Vec<u64>>,
    /// The box of each page slot that the last view drew, by slot key.
    boxes: RefCell<HashMap<String, PageBox>>,
    /// The tabs that the engine last got as visible.
    sent: Vec<u64>,
    /// Was each tab loading at the last poll? A finished load of the wiki return page is the
    /// Electron `did-finish-load` of `wireWikiConnectNavigation`.
    loading: HashMap<u64, bool>,
    /// New windows that pages asked for, oldest first.
    popups: Vec<Popup>,
    /// The engine tabs whose page closed itself (`window.close()` of a pop-up).
    closed: Vec<u64>,
    /// The open context menu of each engine tab. The engine waits for its answer.
    menus: HashMap<u64, PageContextMenu>,
    saves: Saves,
    /// The tabs whose part draws a permission prompt ([`Web::set_prompt_tabs`]).
    prompt_tabs: HashSet<u64>,
    ends: Ends,
}

/// Set when a window finished a load of the wiki return page. The main window takes it.
static WIKI_CONNECTED: AtomicBool = AtomicBool::new(false);
/// The waker of the main window: a pop-out window wakes it after the wiki return page.
static MAIN_WAKER: OnceLock<Waker> = OnceLock::new();

/// The main window gives its waker once.
pub fn set_main_waker(waker: Waker) {
    let _ = MAIN_WAKER.set(waker);
}

/// True once after a window finished a load of the wiki return page (Electron
/// `notifyMainWikiConnected`, which always notifies the main window).
pub fn take_wiki_connected() -> bool {
    WIKI_CONNECTED.swap(false, Ordering::SeqCst)
}

/// Electron `isLoopbackWikiConnectUrl`: the wiki return page on this machine
/// (`http://127.0.0.1:PORT/api/wiki/connect?nonce=...`), with a nonce. Only a port can follow the
/// host, so `127.0.0.1.example.com` is not loopback.
pub fn is_loopback_wiki_connect(url: &str) -> bool {
    let lower = url.to_ascii_lowercase();
    let Some(rest) = lower.strip_prefix("http://").or_else(|| lower.strip_prefix("https://")) else { return false };
    // Only a port can follow the host: in `127.0.0.1:80@example.com` the host is `example.com`.
    let authority = rest.split(['/', '\\', '?', '#']).next().unwrap_or("");
    let host_ok = ["127.0.0.1", "localhost", "[::1]"].iter().any(|h| {
        authority.strip_prefix(h).is_some_and(|r| r.is_empty() || r.strip_prefix(':').is_some_and(|p| p.bytes().all(|b| b.is_ascii_digit())))
    });
    if !host_ok {
        return false;
    }
    let before_fragment = url.split('#').next().unwrap_or("");
    let (path, query) = before_fragment.split_once('?').unwrap_or((before_fragment, ""));
    if !path.to_ascii_lowercase().ends_with("/api/wiki/connect") {
        return false;
    }
    // The first one counts, as in `searchParams.get`.
    query.split('&').filter_map(|pair| pair.split_once('=')).find(|(k, _)| *k == "nonce").is_some_and(|(_, v)| !v.is_empty())
}

impl Web {
    /// Starts the engine client with the app waker. Does nothing when this build has no engine.
    /// The engine's profile folder comes from [`PROFILE_ENV`], which `main` sets.
    pub fn setup(&mut self, waker: Waker) {
        if !BrowserHost::engine_configured() {
            return;
        }
        let mut host = BrowserHost::new();
        host.set_waker(waker);
        // Electron sets `nativeTheme.themeSource = "dark"`, so each page gets
        // `prefers-color-scheme: dark` whatever the system theme is.
        host.set_color_scheme(true);
        self.host = Some(host);
    }

    /// Is there an engine?
    pub fn ready(&self) -> bool {
        self.host.is_some()
    }

    /// The engine client, for calls that this crate does not wrap (navigation, DevTools).
    pub fn host(&self) -> Option<&BrowserHost> {
        self.host.as_ref()
    }

    pub fn host_mut(&mut self) -> Option<&mut BrowserHost> {
        self.host.as_mut()
    }

    /// The address to show for `url`. The engine names a blank pop-up with an address of its own
    /// (`BLANK` in `tools/parts/engine-popup.patch`).
    pub fn shown_url(url: &str) -> &str {
        if url.starts_with("https://blank-popup.invalid/") { "about:blank" } else { url }
    }

    /// Opens a tab at `url`. None when there is no engine.
    pub fn open_tab(&mut self, url: &str) -> Option<u64> {
        self.host.as_mut().map(|h| h.open_tab(url))
    }

    pub fn close_tab(&mut self, tab: u64) {
        if let Some(h) = self.host.as_mut() {
            h.close_tab(tab);
        }
    }

    /// The state of `tab` (URL, title, loading).
    pub fn tab(&self, tab: u64) -> Option<&BrowserTab> {
        self.host.as_ref()?.tab(tab)
    }

    /// The app calls this at the start of each view: the view then names the tabs it draws.
    pub fn frame_start(&self) {
        self.drawn.borrow_mut().clear();
        for b in self.boxes.borrow_mut().values_mut() {
            b.drawn = false;
        }
    }

    /// `page` in a box that grows to fill its parent and clips it. The page fills the box, and is
    /// taller while the box grows ([`LEAD`]).
    fn boxed<S: WebHost>(&self, key: &str, page: El) -> El {
        let lead = self.boxes.borrow_mut().get_mut(key).map_or(0.0, |b| {
            b.drawn = true;
            b.lead
        });
        let slot = key.to_owned();
        el().key(format!("{key}-box"))
            .grow(1.0)
            .w_full()
            .min_w(0.0)
            .min_h(0.0)
            .clip_x()
            .clip_y()
            .on_layout_tx(move |s: &mut S, [_, _, _, h], tx| {
                if s.web().box_laid_out(&slot, h, Instant::now()) {
                    tx.wake_after(REST);
                }
                tx.live_only();
            })
            .child(page.pin(Some(0.0), Some(0.0), Some(0.0), Some(-lead)))
    }

    /// The box of slot `key` has the height `h` now. True while the page is taller than it.
    fn box_laid_out(&self, key: &str, h: f32, now: Instant) -> bool {
        // A box with no area (a card with no room). The engine client ignores such a size too.
        if h <= 0.5 {
            return false;
        }
        let mut boxes = self.boxes.borrow_mut();
        let b = boxes.entry(key.to_owned()).or_insert(PageBox { h, lead: 0.0, until: now, drawn: true });
        let grown = h - b.h;
        if grown != 0.0 {
            b.h = h;
            // The fastest step counts: a slow step in a fast drag must not open the strip.
            b.lead = if grown > 0.0 { (grown * LEAD).min(LEAD_MAX).max(b.lead).ceil() } else { b.lead };
            b.until = now + REST;
        }
        b.lead > 0.0
    }

    /// Gives each page the exact size of its box after the box rests, and drops the boxes that the
    /// last view did not draw. True when a page changed, and the time to the next one.
    fn settle_boxes(&mut self, now: Instant) -> (bool, Option<Duration>) {
        let mut changed = false;
        let mut wake: Option<Duration> = None;
        self.boxes.get_mut().retain(|_, b| {
            if b.lead > 0.0 {
                if now >= b.until {
                    b.lead = 0.0;
                    changed = true;
                } else {
                    let left = b.until - now;
                    wake = Some(wake.map_or(left, |w| w.min(left)));
                }
            }
            b.drawn
        });
        (changed, wake)
    }

    /// The page of `tab` as an element that grows to fill its parent, keyed `key`. Without an
    /// engine or a tab: an empty box of the same shape.
    pub fn surface<S: WebHost>(&self, key: &str, tab: u64) -> El {
        let Some(host) = self.host.as_ref().filter(|h| h.tab(tab).is_some()) else {
            return el().key(key.to_owned()).grow(1.0).w_full().h_full().min_w(0.0).min_h(0.0);
        };
        self.drawn.borrow_mut().push(tab);
        // One surface id per slot key: two slots never share it, and a tab switch in one slot
        // keeps it, as the engine asks.
        let surface_id = {
            use std::hash::{Hash, Hasher};
            let mut h = std::collections::hash_map::DefaultHasher::new();
            key.hash(&mut h);
            h.finish()
        };
        let page = host.surface_el(key.to_owned(), surface_id, tab, marionette_ui::tokens::scale(), 1.0, access::<S>, |_s, _tab| {});
        self.boxed::<S>(key, page)
    }

    /// Runs in each app poll: reads the engine events and sends the visible tabs. True when a
    /// page changed.
    pub fn poll(&mut self, tx: &mut Tx) -> bool {
        let (resized, wake) = self.settle_boxes(Instant::now());
        if let Some(left) = wake {
            tx.wake_after(left);
        }
        let Some(host) = self.host.as_mut() else { return resized };
        let drawn = self.drawn.borrow().clone();
        if drawn != self.sent {
            host.set_visible_tabs(&drawn);
            self.sent = drawn;
        }
        let mut changed = resized | host.poll();
        let ended = matches!(host.status(), EngineStatus::Failed(f) if f.fault.is_transient());
        match self.ends.step(ended, Instant::now()) {
            None | Some(Restart::Stop) => {}
            Some(how) => {
                if how == Restart::Software {
                    eprintln!("browser engine: starts again without the graphics card");
                    host.set_render_tier(Some(rune::RenderTier::SoftwareGpu), false);
                }
                // Opens the pages again too.
                host.start_install();
                self.ends.ended = false;
                changed = true;
            }
        }
        for p in host.drain_popup_opens() {
            self.popups.push(Popup { opener: p.opener_tab_id, url: p.url, background: p.background });
        }
        self.closed.extend(host.drain_closed_tabs().map(|(tab, _)| tab));
        if self.popups.len() > POPUP_CAP {
            self.popups.drain(..self.popups.len() - POPUP_CAP);
        }
        let menus: Vec<_> = host.drain_context_menus().collect();
        for (tab, menu) in menus {
            changed = true;
            // A new menu of a tab replaces its open one: the engine gets no pick for that.
            if let Some(old) = self.menus.insert(tab, menu) {
                host.run_context_menu_action(tab, old.id, None);
            }
        }
        changed |= refuse_prompts(host);
        for (tab, id, path) in self.saves.take_answers() {
            host.answer_download_save(tab, id, path);
        }
        if let Some(req) = self.saves.next(|| host.pop_download_save_request()) {
            self.saves.ask(req, tx);
        }
        let waiting: Vec<_> = host.tabs().iter().filter_map(|t| Some((t.id, t.prompts.permission.active()?.request.id))).collect();
        for (tab, id) in unasked(waiting, &self.prompt_tabs) {
            changed |= host.answer_permission(tab, id, PermissionDecision::Dismiss);
        }
        // The buttons of a page dialog wait 500 ms before a press counts (`InputGuard`).
        let now = Instant::now();
        let (tick, wake) = host.prompt_tick_or_wake(now);
        let wake = if tick {
            let (c, w) = host.tick_prompts(now);
            changed |= c;
            w
        } else {
            wake
        };
        if let Some(at) = wake {
            tx.wake_after(at.saturating_duration_since(now));
        }
        self.menus.retain(|id, _| host.tab(*id).is_some());
        let mut connected = false;
        for tab in host.tabs() {
            let before = self.loading.insert(tab.id, tab.loading);
            connected |= !tab.loading && before != Some(false) && is_loopback_wiki_connect(&tab.url);
        }
        self.loading.retain(|id, _| host.tabs().iter().any(|t| t.id == *id));
        if connected {
            WIKI_CONNECTED.store(true, Ordering::SeqCst);
            if let Some(wake) = MAIN_WAKER.get() {
                wake();
            }
        }
        changed
    }
}

/// Answers the prompts that Electron refuses with no dialog ([`electron_refuses`]), and cancels
/// each HTTP auth challenge (the Electron `login` default). True when it answered one.
fn refuse_prompts(host: &mut BrowserHost) -> bool {
    let mut dialogs = Vec::new();
    let mut auths = Vec::new();
    for t in host.tabs() {
        if let Some(d) = t.prompts.dialog.open().filter(|d| electron_refuses(d.kind)) {
            dialogs.push((t.id, d.id));
        }
        if let Some(a) = t.prompts.auth.active() {
            auths.push((t.id, a.challenge.id));
        }
    }
    let any = !dialogs.is_empty() || !auths.is_empty();
    for (tab, id) in dialogs {
        host.answer_dialog(tab, id, false, String::new(), false);
    }
    for (tab, id) in auths {
        host.answer_auth(tab, id, None);
    }
    any
}

impl Web {
    /// Takes the pop-ups whose opener `mine` names, oldest first. The others wait. An empty URL
    /// asks for the front: the opener itself is a pop-up tab, and a click in another tab loaded a page in it.
    pub fn take_popups(&mut self, mine: impl Fn(u64) -> bool) -> Vec<Popup> {
        let (taken, rest) = std::mem::take(&mut self.popups).into_iter().partition(|p| mine(p.opener));
        self.popups = rest;
        taken
    }

    /// Did the page of engine tab `tab` close itself? True once.
    pub fn take_closed(&mut self, tab: u64) -> bool {
        let at = self.closed.iter().position(|c| *c == tab);
        at.map(|at| self.closed.swap_remove(at)).is_some()
    }

    /// The open context menu of engine tab `tab`.
    pub fn context_menu(&self, tab: u64) -> Option<&PageContextMenu> {
        self.menus.get(&tab)
    }

    /// Closes the context menu of `tab` with the pick `action` (none: dismissed). The engine runs
    /// the pick in the page.
    pub fn answer_menu(&mut self, tab: u64, action: Option<ContextMenuCommand>) {
        let Some(menu) = self.menus.remove(&tab) else { return };
        if let Some(h) = self.host.as_mut() {
            h.run_context_menu_action(tab, menu.id, action);
        }
    }

    /// The open page dialog of `tab` that waits for the user (alert, confirm), and whether its
    /// buttons take a press yet.
    pub fn dialog(&self, tab: u64) -> Option<(&PageDialog, bool)> {
        let t = self.tab(tab)?;
        let d = t.prompts.dialog.open().filter(|d| !electron_refuses(d.kind))?;
        Some((d, t.prompts.dialog.armed()))
    }

    /// Answers dialog `id` of `tab`: OK (`accept`) or Cancel. Does nothing before the buttons
    /// take a press, or when that dialog is not the open one.
    pub fn answer_dialog(&mut self, tab: u64, id: u64, accept: bool) -> bool {
        let Some(h) = self.host.as_mut() else { return false };
        let armed = h.tab(tab).is_some_and(|t| t.prompts.dialog.armed() && t.prompts.dialog.open().is_some_and(|d| d.id == id));
        armed && h.answer_dialog(tab, id, accept, String::new(), false)
    }

    /// Names the engine tabs whose part draws the permission prompt ([`Web::permission`]) and
    /// answers it. A request of each other tab is refused at once, so no page waits forever.
    pub fn set_prompt_tabs(&mut self, tabs: impl IntoIterator<Item = u64>) {
        self.prompt_tabs.clear();
        self.prompt_tabs.extend(tabs);
    }

    /// The permission request of `tab` that waits for the user (camera, microphone, location,
    /// notifications, clipboard), and whether its buttons take a press yet.
    pub fn permission(&self, tab: u64) -> Option<(&PermissionPrompt, bool)> {
        let gate = &self.tab(tab)?.prompts.permission;
        Some((&gate.active()?.request, gate.armed()))
    }

    /// Answers permission request `id` of `tab`. The answer holds while the tab stays on the
    /// site. Does nothing before the buttons take a press, or when that request is not the open
    /// one.
    pub fn answer_permission(&mut self, tab: u64, id: u64, allow: bool) -> bool {
        if self.permission(tab).is_none_or(|(p, armed)| !armed || p.id != id) {
            return false;
        }
        let decision = if allow { PermissionDecision::AllowOnce } else { PermissionDecision::BlockOnce };
        self.host.as_mut().is_some_and(|h| h.answer_permission(tab, id, decision))
    }

    /// Does the engine read and write the clipboard through the app (Linux Wayland)?
    pub fn uses_host_clipboard(&self) -> bool {
        self.host.as_ref().is_some_and(BrowserHost::uses_host_clipboard)
    }

    /// Pastes `text` from the app clipboard into `tab`.
    pub fn paste_text(&mut self, tab: u64, text: &str) {
        if let Some(h) = self.host.as_mut() {
            h.paste_host_clipboard(tab, text);
        }
    }
}

fn access<S: WebHost>(s: &mut S) -> &mut BrowserHost {
    s.web_mut().host.as_mut().expect("a surface draws only with an engine")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_wiki_return_page_is_loopback_with_a_nonce() {
        assert!(is_loopback_wiki_connect("http://127.0.0.1:8899/api/wiki/connect?nonce=abc"));
        assert!(is_loopback_wiki_connect("http://localhost:1/api/wiki/connect?x=1&nonce=n#done"));
        assert!(is_loopback_wiki_connect("https://[::1]:2/API/Wiki/Connect?nonce=n"));
        assert!(!is_loopback_wiki_connect("http://127.0.0.1:8899/api/wiki/connect"));
        assert!(!is_loopback_wiki_connect("http://127.0.0.1:8899/api/wiki/connect?nonce="));
        assert!(!is_loopback_wiki_connect("http://127.0.0.1.example.com/api/wiki/connect?nonce=n"));
        assert!(!is_loopback_wiki_connect("http://127.0.0.1:80@example.com/api/wiki/connect?nonce=n"));
        assert!(!is_loopback_wiki_connect("https://portablellm.wiki/api/wiki/connect?nonce=n"));
        assert!(!is_loopback_wiki_connect("http://127.0.0.1:8899/api/wiki/connected?nonce=n"));
        assert!(!is_loopback_wiki_connect("http://127.0.0.1:8899/x#/api/wiki/connect?nonce=n"));
    }

    #[test]
    fn only_alert_and_confirm_wait_for_the_user() {
        assert!(!electron_refuses(DialogKind::Alert));
        assert!(!electron_refuses(DialogKind::Confirm));
        assert!(electron_refuses(DialogKind::Prompt));
        assert!(electron_refuses(DialogKind::Leave));
    }

    #[test]
    fn a_part_takes_only_its_own_popups() {
        let mut w = Web::default();
        for (opener, url) in [(1, "https://a.example/"), (2, "https://b.example/"), (1, "https://c.example/")] {
            w.popups.push(Popup { opener, url: url.into(), background: false });
        }
        let mine = w.take_popups(|o| o == 1);
        assert_eq!(mine.iter().map(|p| p.url.as_str()).collect::<Vec<_>>(), ["https://a.example/", "https://c.example/"]);
        assert_eq!(w.popups.len(), 1);
        assert!(w.take_popups(|o| o == 1).is_empty());
        // Without an engine, a dialog answer and a menu answer do nothing.
        assert!(!w.answer_dialog(1, 1, true));
        w.answer_menu(1, None);
        assert!(w.dialog(1).is_none() && w.context_menu(1).is_none());
    }

    #[test]
    fn one_save_dialog_is_open_at_a_time() {
        let mut saves = Saves::default();
        let mut queue = vec![2, 1];
        assert_eq!(saves.next(|| queue.pop()), Some(1));
        assert_eq!(saves.next(|| queue.pop()), None, "the first dialog is open");
        assert!(saves.take_answers().is_empty());
        assert_eq!(saves.next(|| queue.pop()), None, "no answer came yet");
        saves.answers.borrow_mut().push((7, 1, None));
        assert_eq!(saves.take_answers(), [(7, 1, None)]);
        assert_eq!(saves.next(|| queue.pop()), Some(2));
        // An empty queue opens no dialog.
        saves.answers.borrow_mut().push((7, 2, None));
        saves.take_answers();
        assert_eq!(saves.next(|| queue.pop()), None);
        assert!(!saves.open);
    }

    #[test]
    fn a_closed_save_dialog_cancels_the_download() {
        assert_eq!(chosen(Ok(Some("/Users/dev/work/a.zip".into()))).as_deref(), Some("/Users/dev/work/a.zip"));
        assert_eq!(chosen(Ok(None)), None);
    }

    #[test]
    fn a_permission_request_with_no_prompt_is_refused() {
        let prompts = HashSet::from([1, 3]);
        assert_eq!(unasked([(1, 10), (2, 11), (3, 12)], &prompts), [(2, 11)]);
        let mut w = Web::default();
        assert!(w.permission(1).is_none() && !w.answer_permission(1, 10, true));
    }

    #[test]
    fn an_engine_that_ends_twice_starts_without_the_graphics_card() {
        let (mut e, t) = (Ends::default(), Instant::now());
        assert_eq!(e.step(false, t), None);
        assert_eq!(e.step(true, t), Some(Restart::Same));
        assert_eq!(e.step(true, t), None, "one answer for one end");
        e.step(false, t);
        // Much later: a new, single end.
        let t = t + SOON;
        assert_eq!(e.step(true, t), Some(Restart::Same));
        e.step(false, t);
        assert_eq!(e.step(true, t + SOON / 2), Some(Restart::Software));
        e.step(false, t);
        assert_eq!(e.step(true, t + SOON), Some(Restart::Stop));
    }

    #[test]
    fn no_engine_gives_no_tab_and_an_empty_box() {
        let mut w = Web::default();
        assert!(!w.ready());
        assert_eq!(w.open_tab("http://127.0.0.1:5293/"), None);
        struct H(Web);
        impl WebHost for H {
            fn web(&self) -> &Web {
                &self.0
            }
            fn web_mut(&mut self) -> &mut Web {
                &mut self.0
            }
        }
        w.frame_start();
        let _ = w.surface::<H>("page", 1);
        assert!(w.drawn.borrow().is_empty());
    }

    /// A host that draws one page in a box of height `h`.
    struct Card {
        web: Web,
        h: f32,
        zoom: f32,
    }

    impl WebHost for Card {
        fn web(&self) -> &Web {
            &self.web
        }
        fn web_mut(&mut self) -> &mut Web {
            &mut self.web
        }
    }

    fn card(zoom: f32) -> rune::Runtime<Card> {
        let view = |s: &Card, cx: &mut rune::Cx<Card>| {
            cx.zoom(s.zoom);
            s.web.frame_start();
            let page = el().key("page");
            // The divider is above the page: the box moves down as it gets smaller.
            rune::col()
                .key("root")
                .w_full()
                .h_full()
                .child(el().key("top").w_full().grow(1.0))
                .child(rune::col().key("body").w_full().h(s.h).child(s.web.boxed::<Card>("page", page)))
        };
        let state = Card { web: Web::default(), h: 200.0, zoom };
        rune::Runtime::new(state, view, (400.0, 600.0), rune::Env::new(true, 1.0))
    }

    /// Two frames: the layout handlers of the first frame ran when the second one ends.
    fn frames(rt: &mut rune::Runtime<Card>, at: f64) {
        rt.frame(at);
        rt.frame(at + 0.004);
    }

    fn rect(rt: &rune::Runtime<Card>, key: &str) -> [f32; 4] {
        rt.elements().into_iter().find(|e| e.key.as_deref() == Some(key)).unwrap_or_else(|| panic!("no {key}")).rect
    }

    #[test]
    fn a_page_follows_its_box_and_leads_while_the_box_grows() {
        for zoom in [1.0, 1.25] {
            let mut rt = card(zoom);
            frames(&mut rt, 0.1);
            assert_eq!(rect(&rt, "page"), rect(&rt, "body"), "the first layout fills the box");
            // Smaller: the page has exactly the size of the box.
            for (i, h) in [190.0, 170.0, 120.0].into_iter().enumerate() {
                rt.update(|s, _| s.h = h);
                frames(&mut rt, 0.2 + 0.01 * i as f64);
                assert_eq!(rect(&rt, "page"), rect(&rt, "body"));
            }
            // Larger: the page starts at the same place and is ahead of the box.
            for (i, h) in [127.0, 134.0, 136.0, 143.0].into_iter().enumerate() {
                rt.update(|s, _| s.h = h);
                frames(&mut rt, 0.3 + 0.01 * i as f64);
                let (page, body) = (rect(&rt, "page"), rect(&rt, "body"));
                assert_eq!(page[..3], body[..3]);
                assert!(page[3] >= body[3] + 7.0 * 5.0, "{page:?} is not ahead of {body:?}");
            }
            // The box rests: the page has its exact size again.
            let (changed, wake) = rt.state.web.settle_boxes(Instant::now() + REST);
            assert!(changed && wake.is_none());
            rt.update(|_, _| {});
            frames(&mut rt, 0.5);
            assert_eq!(rect(&rt, "page"), rect(&rt, "body"));
            assert_eq!(rt.state.web.settle_boxes(Instant::now() + REST), (false, None));
        }
    }

    #[test]
    fn the_lead_ends_after_a_rest_and_has_a_limit() {
        let mut w = Web::default();
        let t = Instant::now();
        assert!(!w.box_laid_out("page", 200.0, t), "the first size has no lead");
        assert!(!w.box_laid_out("page", 190.0, t), "a smaller box needs none");
        assert!(w.box_laid_out("page", 200.0, t));
        assert_eq!(w.boxes.borrow()["page"].lead, 70.0);
        // A new size starts the rest again. The same size does not.
        assert!(w.box_laid_out("page", 201.0, t + REST / 2));
        assert!(w.box_laid_out("page", 201.0, t + REST));
        assert_eq!(w.settle_boxes(t + REST), (false, Some(REST / 2)));
        assert_eq!(w.settle_boxes(t + REST + REST / 2), (true, None));
        // A jump (a card opens or closes) has the limit, and no area does not count.
        assert!(w.box_laid_out("page", 900.0, t));
        assert_eq!(w.boxes.borrow()["page"].lead, LEAD_MAX);
        assert!(!w.box_laid_out("other", 0.0, t));
        // A view with no page drops the box.
        w.frame_start();
        w.settle_boxes(t);
        assert!(w.boxes.borrow().is_empty());
    }
}
