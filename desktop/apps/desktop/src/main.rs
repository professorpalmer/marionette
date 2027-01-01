//! Marionette on Rune: a native GPU client for the Marionette Python backend.
//!
//! Run against the backend that the Electron app (or `harness.cli gui`) started:
//!   cargo run -p marionette-desktop
//! Headless proof against a live backend (loads before the first frame):
//!   cargo run -p marionette-desktop -- --snap out.png --size 1280x820 --scale 2
//!   cargo run -p marionette-desktop -- --send "hello" --snap out.png
// A release build on Windows is a window program: no console opens beside it.
#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

#[cfg(feature = "browser")]
mod agent_browser;
#[cfg(feature = "timeline")]
mod approval;
#[cfg(feature = "browser")]
mod computer;
#[cfg(feature = "browser")]
mod popout;
mod bundle;
mod guard;
#[cfg(feature = "timeline")]
mod cards;
mod update;
mod window_state;
mod compact;
mod drafts;
mod failures;
mod glass;
#[cfg(feature = "composer")]
mod dock;
/// With no composer, nothing draws the dock notices: the hooks do nothing.
#[cfg(not(feature = "composer"))]
mod dock {
    pub fn on_frame(_shell: &mut marionette_ui::Shell, _frame: &serde_json::Value) {}
    pub fn sync(_shell: &mut marionette_ui::Shell) -> bool {
        false
    }
}
mod edit;
mod host;
#[cfg(all(feature = "jobs", feature = "timeline"))]
mod swarm_workers;
mod input_failure;
mod inputs;
mod keys;
mod launch;
mod lanes;
mod plan_reply;
mod live;
mod native;
mod net;
mod notify;
mod old_app;
mod probe;
mod quote_card;
mod quotes;
mod reap;
mod restart;
mod sends;
mod open_path;
mod setup;
#[cfg(feature = "access")]
mod speech;
#[cfg(feature = "access")]
mod speech_model;
#[cfg(feature = "terminal")]
mod terminal_input;

#[cfg(not(feature = "timeline"))]
pub use session_view as sv;
#[cfg(feature = "timeline")]
pub use session_view_next as sv;

use host::{Host, Link, wall_ms};
use marionette_ui::tokens::colors;
use marionette_ui::SessionInfo;
use marionette_client::Backend;
use net::Ev;
use rune::{App, AppSpec, Cx, El, KeyEvent, Tx, Waker, col, el, row, text};
use sv::TimelineHost;
use sv::palette::{Pal, pal};

/// Every `GET` path that the enabled features read.
pub fn wants() -> Vec<&'static str> {
    let mut all: Vec<&'static str> = Vec::new();
    #[cfg(feature = "rail")]
    all.extend(mn_rail::WANTS);
    #[cfg(feature = "header")]
    all.extend(mn_header::WANTS);
    #[cfg(feature = "statusbar")]
    all.extend(mn_statusbar::WANTS);
    #[cfg(feature = "panelbar")]
    all.extend(mn_panelbar::WANTS);
    #[cfg(feature = "board")]
    all.extend(mn_board::WANTS);
    #[cfg(feature = "composer")]
    all.extend(mn_composer::WANTS);
    #[cfg(feature = "editor")]
    all.extend(mn_editor::WANTS);
    for slot in overlay_slots() {
        all.extend(slot.wants);
    }
    all.sort_unstable();
    all.dedup();
    all
}

/// The `GET` paths that depend on other data: the session list of each rail folder, from
/// `GET /api/workspace` (`mn_rail::folder_wants`).
pub fn data_wants(shell: &marionette_ui::Shell) -> Vec<String> {
    #[cfg(feature = "rail")]
    return mn_rail::folder_wants(shell);
    #[cfg(not(feature = "rail"))]
    {
        let _ = shell;
        Vec::new()
    }
}

/// A panel of the right board: the card of `tab` draws `view`. While the card is open, the app
/// fetches `wants` when it opens and again every `poll_ms` (0: only on open and after a post).
///
/// A Settings page (`page: true`) has the same contract: `tab` is the page id, and the page
/// "is open" while the Settings overlay shows it.
pub struct Panel {
    pub tab: &'static str,
    /// A Settings page, not a board card.
    pub page: bool,
    pub wants: &'static [&'static str],
    /// The poll while a session runs a turn, and while none does.
    pub poll_ms: u64,
    pub idle_poll_ms: u64,
    pub view: fn(&Host) -> El,
    /// Work of a Settings page while it shows (follow-up requests, a cache to save). Returns
    /// true when it changed the state.
    pub sync: Option<fn(&mut Host) -> bool>,
}

/// The board panels that this build has.
pub fn panels() -> Vec<Panel> {
    #[allow(unused_mut)]
    let mut all: Vec<Panel> = Vec::new();
    macro_rules! panel {
        ($feature:literal, $krate:ident) => {
            #[cfg(feature = $feature)]
            all.push(Panel { tab: $krate::TAB, page: false, wants: $krate::WANTS, poll_ms: $krate::POLL_MS, idle_poll_ms: $krate::IDLE_POLL_MS, view: $krate::view::<Host>, sync: None });
        };
    }
    panel!("state", mn_state);
    panel!("jobs", mn_jobs);
    panel!("economics", mn_economics);
    panel!("history", mn_history);
    panel!("worktrees", mn_worktrees);
    panel!("review", mn_review);
    panel!("files", mn_files);
    panel!("git", mn_git);
    panel!("terminal", mn_terminal);
    panel!("processes", mn_processes);
    panel!("browser", mn_browser);
    all
}

/// The Settings pages that this build has. A page crate exports `PAGE`, `WANTS`, `POLL_MS` and
/// `view` (`features/settings-<id>`).
pub fn settings_pages() -> Vec<Panel> {
    #[allow(unused_mut)]
    let mut all: Vec<Panel> = Vec::new();
    macro_rules! page {
        ($feature:literal, $krate:ident) => {
            #[cfg(feature = $feature)]
            all.push(Panel { tab: $krate::PAGE, page: true, wants: $krate::WANTS, poll_ms: $krate::POLL_MS, idle_poll_ms: $krate::POLL_MS, view: $krate::view::<Host>, sync: None });
        };
        ($feature:literal, $krate:ident, sync) => {
            #[cfg(feature = $feature)]
            all.push(Panel { tab: $krate::PAGE, page: true, wants: $krate::WANTS, poll_ms: $krate::POLL_MS, idle_poll_ms: $krate::POLL_MS, view: $krate::view::<Host>, sync: Some($krate::sync::<Host>) });
        };
    }
    page!("settings-providers", mn_settings_providers, sync);
    page!("settings-models", mn_settings_models, sync);
    page!("settings-local-models", mn_settings_local_models);
    page!("settings-general", mn_settings_general);
    page!("settings-safety", mn_settings_safety);
    page!("settings-notifications", mn_settings_notifications);
    page!("settings-plugins", mn_settings_plugins);
    page!("settings-archived", mn_settings_archived);
    page!("settings-advanced", mn_settings_advanced);
    page!("settings-about", mn_settings_about);
    all
}

/// An overlay slot (`features/<part>`): the banners strip, the onboarding overlay, the registry
/// wizard, the command palette and the computer-use access prompt. A slot crate exports `WANTS`,
/// `sync` and `view`. Its `WANTS` are fetched with the window `WANTS`.
pub struct Slot {
    pub name: &'static str,
    pub wants: &'static [&'static str],
    pub sync: fn(&mut Host, &mut Tx) -> bool,
    pub view: fn(&Host) -> Option<El>,
}

impl Slot {
    /// The view of the slot. A slot that failed does not draw (`guard::run`).
    fn draw(&self, s: &Host) -> Option<El> {
        guard::run(self.name, || (self.view)(s)).ok().flatten()
    }
}

/// The overlay slots that this build has, in the order the app draws them (React `App.tsx`):
/// the banners strip, then over the window the onboarding overlay, the registry wizard, the
/// palette and the access prompt.
pub fn overlay_slots() -> Vec<Slot> {
    #[allow(unused_mut)]
    let mut all: Vec<Slot> = Vec::new();
    macro_rules! slot {
        ($feature:literal, $krate:ident) => {
            #[cfg(feature = $feature)]
            all.push(Slot { name: $feature, wants: $krate::WANTS, sync: $krate::sync::<Host>, view: $krate::view::<Host> });
        };
    }
    slot!("banners", mn_banners);
    slot!("onboarding", mn_onboarding);
    slot!("wizard", mn_wizard);
    slot!("palette", mn_palette);
    slot!("access", mn_access);
    all
}

/// The board panels and the Settings pages: each fetches its `WANTS` while it shows.
pub fn fetchers() -> Vec<Panel> {
    let mut all = panels();
    all.extend(settings_pages());
    all
}

fn arg(flag: &str) -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    args.windows(2).find(|p| p[0] == flag).map(|p| p[1].clone())
}

fn flag(name: &str) -> bool {
    std::env::args().any(|a| a == name)
}

fn headless() -> bool {
    ["--snap", "--tree", "--trace", "--frames"]
        .iter()
        .any(|f| flag(f))
}

fn setup(s: &mut Host, waker: Waker) {
    let headless = headless();
    s.headless = headless;
    // The board state: a `--storage` preset, else the storage file. A headless run without a
    // preset starts from an empty store and saves nothing.
    let file = (!headless).then(storage_file).flatten();
    if let Some(file) = file.as_deref().filter(|_| std::env::var_os("MARIONETTE_RUNE_STORAGE").is_none()) {
        old_app::take_over(file);
    }
    s.load_storage(arg("--storage").as_deref(), file);
    // Each React storage key, under `shell::STORAGE_PREFIX`.
    for (k, v) in &s.storage {
        let value = serde_json::from_str(v).unwrap_or_else(|_| serde_json::Value::String(v.clone()));
        s.shell.local.insert(format!("{}{k}", marionette_ui::shell::STORAGE_PREFIX), value);
    }
    // A parity state that opens a file as a chat link does (`{"path", "line"?, "col"?,
    // "trusted"?}`).
    #[cfg(feature = "editor")]
    if let Some(req) = s.storage.get("parity.openFile").and_then(|v| serde_json::from_str::<serde_json::Value>(v).ok()) {
        s.shell.local.insert(marionette_ui::shell::OPEN_FILE.into(), req);
    }
    // A parity state that sends a URL to the Browser card (React `harness-open-url`).
    if let Some(url) = s.storage.get("parity.openUrl").cloned() {
        s.shell.local.insert(marionette_ui::shell::BROWSER_URL.into(), serde_json::Value::String(url));
    }
    // The open state of each Settings collapse (React `pmharness.settings.sectionOpen`).
    if let Some(map) = s.storage.get(marionette_ui::settings::SECTION_OPEN_STORAGE).and_then(|v| serde_json::from_str::<serde_json::Value>(v).ok()).filter(serde_json::Value::is_object) {
        s.shell.local.insert(marionette_ui::settings::SECTION_OPEN.into(), map);
    }
    // A parity state that opens Settings on a page.
    #[cfg(feature = "settings")]
    if let Some(page) = s.storage.get("parity.settings").cloned() {
        s.shell.local.insert(marionette_ui::settings::OPEN.into(), serde_json::Value::Bool(true));
        s.shell.local.insert(marionette_ui::settings::OPENED_BY.into(), serde_json::Value::String("key".into()));
        if mn_settings::is_page(&page) {
            s.shell.local.insert(marionette_ui::settings::PAGE.into(), serde_json::Value::String(page));
        }
    }
    s.waker = Some(waker.clone());
    s.notify.start(headless, waker.clone());
    // The window glass: read its file once, before the first frame.
    glass::init(headless);
    s.view.setup(waker.clone(), headless);
    #[cfg(feature = "terminal")]
    s.terminal.setup(waker.clone());
    #[cfg(feature = "web")]
    {
        s.web.setup(waker.clone());
        marionette_web::set_main_waker(waker.clone());
    }
    // A parity state of the first-run setup screen (`{"message", "pct"}`): a headless run
    // starts no setup, so it shows the screen with this step and no backend.
    if headless {
        if let Some(step) = s.storage.get("parity.setup").and_then(|v| serde_json::from_str::<serde_json::Value>(v).ok()) {
            let message = step.get("message").and_then(serde_json::Value::as_str).unwrap_or("").to_owned();
            let pct = step.get("pct").and_then(serde_json::Value::as_u64).unwrap_or(0).min(100) as u8;
            s.link = Link::Setup(message, pct);
            return;
        }
    }
    // A live backend first (an env URL, else the marker and a probe with its token). A window
    // with none starts one (Electron `_startBackendOnce`). A headless run never starts one.
    let explicit = launch::names_backend();
    let found = Backend::discover();
    let backend = match found {
        Ok(b) if headless || explicit || b.answers(std::time::Duration::from_secs(3)) => b,
        Err(e) if headless || explicit => {
            s.link = Link::Down(e);
            return;
        }
        _ if headless => {
            s.link = Link::Down("the Marionette backend does not answer".into());
            return;
        }
        _ => {
            launch_backend(s, waker);
            s.link = Link::Connecting;
            return;
        }
    };
    if !headless {
        launch::find_git_tools();
    }
    connect(s, backend, waker, headless);
}

/// Attaches to a backend that answers, or starts one, on its own thread.
fn launch_backend(s: &mut Host, waker: Waker) {
    let (done, wait) = std::sync::mpsc::channel();
    let log = state_dir().join("logs").join("backend.log");
    std::thread::Builder::new()
        .name("marionette-launch".into())
        .spawn(move || {
            let (steps, wake) = (done.clone(), waker.clone());
            let progress = move |message: &str, pct: u8| {
                let _ = steps.send(launch::Launch::Step(message.to_owned(), pct));
                wake();
            };
            let _ = done.send(launch::attach_or_start(&log, &progress, !headless()));
            waker();
        })
        .expect("launch thread");
    s.launching = Some(wait);
}

/// The backend is gone: attach to the one that runs now, or start one. The backend that this app
/// started before stops first.
fn reconnect(s: &mut Host) {
    if s.launching.is_some() || (headless() && !flag("--async")) {
        return;
    }
    let Some(waker) = s.waker.clone() else { return };
    s.watch = None;
    s.owned = None;
    launch_backend(s, waker);
}

/// Two session list reads in a row that reach no backend: an attached backend ended (its app
/// quit). A backend of this app has its own watch. The count goes on after a start that failed,
/// so the app starts one backend and then waits for Retry.
fn count_miss(s: &mut Host, error: &str) {
    s.backend_misses = if error.contains(": io: ") { s.backend_misses + 1 } else { 0 };
    if s.backend_misses == 2 && s.owned.is_none() && s.sync_backend().is_none() {
        reconnect(s);
    }
}

/// The backend that `launch::start` started, or why it did not start.
fn launched(s: &mut Host) -> bool {
    let Some(wait) = &s.launching else { return false };
    let mut changed = false;
    let res = loop {
        match wait.try_recv() {
            Ok(launch::Launch::Step(message, pct)) => {
                s.link = Link::Setup(message, pct);
                changed = true;
            }
            Ok(launch::Launch::Found(backend)) => {
                s.launching = None;
                if let Some(waker) = s.waker.clone() {
                    connect(s, backend, waker, headless());
                }
                return true;
            }
            Ok(launch::Launch::Done(res)) => break res,
            Err(_) => return changed,
        }
    };
    s.launching = None;
    match res {
        Ok((backend, mut owned)) => {
            if let Some(waker) = s.waker.clone() {
                s.watch = Some(owned.watch(backend.clone(), waker.clone(), restart::relaunch));
                s.owned = Some(owned);
                connect(s, backend, waker, false);
            } else {
                s.owned = Some(owned);
            }
        }
        Err(e) => s.link = Link::Down(e),
    }
    true
}

/// The news of the backend watch thread. After a restart on the same port and token, the app
/// does what Electron does on `backend:respawned`: the panels and the session list read again,
/// and the Browser bridge registers with the new backend. Returns true when it changed the state.
fn watched(s: &mut Host) -> bool {
    let news: Vec<launch::Watch> = s.watch.as_ref().map(|w| w.try_iter().collect()).unwrap_or_default();
    let changed = !news.is_empty();
    for news in news {
        match news {
            launch::Watch::Respawned => {
                #[cfg(feature = "browser")]
                if let Some(b) = &s.backend {
                    agent_browser::register(&s.agent, b);
                }
                let _ = s.cmds.send(net::Cmd::Sessions);
                s.fetch_wants();
                s.read_diagnostics();
            }
            launch::Watch::Down(e) => s.link = Link::Down(e),
        }
    }
    changed
}

/// The pictures in the text of the chat come from the backend.
#[cfg(feature = "timeline")]
fn set_picture_fetch(s: &Host) {
    let Some(b) = s.backend.clone() else { return };
    let files = move |folder: &str, path: &str| {
        let path = format!("{}/{path}", folder.trim_end_matches('/'));
        let bytes = b.get_bytes(&format!("/api/file/raw?path={}", marionette_client::encode(&path)))?;
        Ok(std::sync::Arc::unwrap_or_clone(bytes.data))
    };
    // A picture on the web shows its alt text: this client reads only its backend.
    let web = |_: &str| Err("not loaded".to_owned());
    s.view.media.markdown.set_fetch(std::sync::Arc::new(files), std::sync::Arc::new(web));
}

/// Starts the worker thread on `backend` and the first reads.
fn connect(s: &mut Host, backend: Backend, waker: Waker, headless: bool) {
    s.backend = Some(backend.clone());
    s.backend_misses = 0;
    #[cfg(feature = "timeline")]
    set_picture_fetch(s);
    if headless && !flag("--async") {
        load_now(s, &backend);
        return;
    }
    // The backend drives the Browser card through the agent bridge (Electron
    // `connectDesktopBrowser`). A headless run has its own engine profile, so it starts the bridge
    // only for a test that asks with `MARIONETTE_AGENT_BRIDGE=<file>`. The file gets the port and
    // the token, so the test can send actions.
    #[cfg(feature = "browser")]
    {
        let probe = std::env::var_os("MARIONETTE_AGENT_BRIDGE").filter(|_| headless);
        if !headless || probe.is_some() {
            agent_browser::start(&mut s.agent, waker.clone(), state_dir().join("browser-shots"));
            agent_browser::register(&s.agent, &backend);
        }
        if let Some(file) = probe {
            agent_browser::write_probe(&s.agent, std::path::Path::new(&file));
        }
    }
    // The key of encrypted sessions goes to each backend that the app connects to (Electron
    // `unlockAdoptedBackend`). The key store read can wait on a macOS prompt, so it is off the UI
    // thread.
    if !headless {
        let b = backend.clone();
        std::thread::spawn(move || {
            if let Some(body) = marionette_client::seal::unlock_body() {
                let _ = b.post("/api/seal/unlock", &body);
            }
        });
    }
    // A second connect (the first backend is gone) gets a worker of its own.
    let first = s.parked.is_some();
    let (cmds, evs) = s.parked.take().unwrap_or_else(|| {
        let (cmds, rx) = std::sync::mpsc::channel();
        s.cmds = cmds;
        (rx, s.ev_tx.clone())
    });
    s.net_live.store(false, std::sync::atomic::Ordering::Relaxed);
    s.net_live = std::sync::Arc::new(true.into());
    net::spawn(backend, cmds, net::only_while(s.net_live.clone(), evs, waker), std::sync::Arc::new(|| {}));
    let _ = s.cmds.send(net::Cmd::Sessions);
    // `fetchDiagnostics` at mount.
    s.read_diagnostics();
    // Not only a chat switch reads them: a new install has no chat, and a reconnect keeps its chat.
    s.fetch_wants();
    if !first {
        s.read_images_again();
    }
    if headless && first {
        settle(s);
    }
}

/// `--async` headless runs: drive the worker path, then wait until it settles, so a snapshot
/// shows what the window shows. An optional `--send` turn runs through the worker too.
fn settle(s: &mut Host) {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(60);
    let mut sent = arg("--send").is_none();
    while std::time::Instant::now() < deadline {
        let Ok(ev) = s.evs.recv_timeout(std::time::Duration::from_millis(200)) else {
            // The session list failed, or it holds no session: nothing more loads.
            if matches!(s.link, Link::Down(_)) {
                return;
            }
            if matches!(s.link, Link::Ready) && s.shell.active.is_none() && s.shell.sessions.is_empty() {
                return;
            }
            let loaded = s
                .shell
                .active
                .as_ref()
                .is_some_and(|id| s.talks.borrow().contains_key(id));
            let idle = s.shell.active.as_ref().is_none_or(|id| !s.busy(id));
            if loaded
                && !sent
                && let (Some(id), Some(text)) = (s.shell.active.clone(), arg("--send"))
            {
                s.start_turn(&id, &text);
                sent = true;
                continue;
            }
            if loaded && sent && idle {
                return;
            }
            continue;
        };
        handle(s, ev);
    }
    s.notice = Some("headless --async run timed out".into());
}

/// Headless runs load on the UI thread before the first frame, so a snapshot shows real data.
fn load_now(s: &mut Host, backend: &Backend) {
    match backend.sessions() {
        Ok(rows) => on_sessions(s, rows, false),
        Err(e) => {
            s.link = Link::Down(e);
            return;
        }
    }
    // React reads the diagnostics at mount, before the reads of the session.
    s.read_diagnostics();
    let Some(id) = first_session(s) else {
        return;
    };
    s.shell.active = Some(id.clone());
    if let Err(e) = backend.switch(&id) {
        s.notice = Some(e);
    }
    match backend.transcript(&id) {
        Ok(rows) => s.load(&id, &rows),
        Err(e) => s.notice = Some(e),
    }
    fetch_wants_now(s, backend);
    // The images of the user rows, which the window reads through the worker.
    for path in s.user_image_reads.keys().cloned().collect::<Vec<_>>() {
        let res = backend.get_bytes(&path);
        s.on_user_image(&path, &res);
    }
    if let Some(prompt) = arg("--send") {
        s.start_turn(&id, &prompt);
        let res = backend.chat(&id, &prompt, |frame| {
            s.frame(&id, &frame);
            true
        });
        let now = wall_ms();
        if let Some(turn) = s.turns.get_mut(&id) {
            let events = turn.abort(now, false);
            if let Some(t) = s.talks.borrow_mut().get_mut(&id) {
                for (ty, body) in events {
                    t.apply(ty, &body, now);
                }
            }
        }
        s.turns.remove(&id);
        if let Err(e) = res {
            s.notice = Some(e);
        }
        // `--live` keeps the transcript that the stream built, to compare it with a reload.
        if !flag("--live")
            && let Ok(rows) = backend.transcript(&id)
        {
            s.load(&id, &rows);
        }
        fetch_wants_now(s, backend);
    }
}

pub(crate) fn fetch_wants_now(s: &mut Host, backend: &Backend) {
    let open = s.open_panel_wants(true);
    let paths: Vec<String> = wants().into_iter().map(|p| s.shell.expand(p)).chain(open).collect();
    for path in paths {
        let res = backend.get(&path);
        s.shell.store_get(path, res);
    }
    // The folder lists need `GET /api/workspace` first.
    for path in data_wants(&s.shell) {
        let res = backend.get(&path);
        s.shell.store_get(path, res);
    }
}

/// The time to the next read of the session list after one that failed (s).
const SESSIONS_RETRY: f64 = 3.0;

fn on_sessions(s: &mut Host, rows: Vec<serde_json::Value>, open_first: bool) {
    let mut list: Vec<SessionInfo> = rows.iter().filter_map(SessionInfo::from_api).collect();
    list.sort_by(|a, b| b.updated.total_cmp(&a.updated));
    s.shell.sessions = s.shell.edited_sessions(list);
    s.link = Link::Ready;
    if open_first
        && s.shell.active.is_none()
        && s.new_chat.is_none()
        && let Some(id) = first_session(s)
    {
        s.open(&id);
    }
}

/// The session to open at start: `--session` when the session list holds it, else the last one.
/// A list with no session opens none, as React does in a fixtures-only run (it opens from the
/// list and ignores the session of the run).
fn first_session(s: &Host) -> Option<String> {
    let rows = &s.shell.sessions;
    arg("--session").filter(|id| rows.iter().any(|r| r.id == *id)).or_else(|| resume_session(rows))
}

/// The chat that the backend marks `active` (`LeftRail.tsx`), else the newest one that is not
/// archived.
fn resume_session(rows: &[SessionInfo]) -> Option<String> {
    let live = |r: &&SessionInfo| r.raw["archived"] != true;
    rows.iter().find(|r| r.raw["active"] == true && live(r)).or_else(|| rows.iter().find(live)).map(|r| r.id.clone())
}

/// The app state folder: `~/.marionette-rune`.
fn state_dir() -> std::path::PathBuf {
    launch::home().join(".marionette-rune")
}

/// `$MARIONETTE_RUNE_STORAGE`, else `~/.marionette-rune/storage.json`.
fn storage_file() -> Option<std::path::PathBuf> {
    if let Some(p) = std::env::var_os("MARIONETTE_RUNE_STORAGE") {
        return Some(p.into());
    }
    Some(marionette_client::home()?.join(".marionette-rune").join("storage.json"))
}

fn poll(s: &mut Host, now: f64, tx: &mut Tx) -> bool {
    s.clock = now;
    if std::mem::take(&mut s.board_moved) {
        tx.instant();
    }
    // The board width after the last layout keeps the px width of the right columns when the
    // shell width changes (`absorbShellResize`).
    let (window_w, _) = marionette_ui::tokens::viewport();
    let shown = s.shell.board.open.then(|| s.shell.board.displayed(window_w).1);
    if s.shell.board.observe(shown) {
        s.board_save_at = Some(now + host::BOARD_SETTLE);
    }
    match s.board_save_at {
        Some(at) if now >= at => {
            s.board_save_at = None;
            s.save_storage();
        }
        Some(at) => tx.wake_at(at),
        None => {}
    }
    s.now_ms = wall_ms();
    s.shell.now = s.now_ms as f64 / 1000.0;
    let draft_switched = s.sync_drafts();
    // A session runs when its turn is open here, or when the backend says that it runs.
    let runs: Vec<bool> = s.shell.sessions.iter().map(|r| s.busy(&r.id) || s.runs_elsewhere(&r.id)).collect();
    for (row, busy) in s.shell.sessions.iter_mut().zip(runs) {
        row.busy = busy;
    }
    let mut changed = draft_switched | launched(s) | watched(s);
    #[cfg(all(feature = "web", feature = "state"))]
    if marionette_web::take_wiki_connected() {
        s.wiki_connected();
        changed = true;
    }
    #[cfg(feature = "state")]
    s.wiki_retries();
    while let Ok(ev) = s.evs.try_recv() {
        changed |= !quiet(&ev);
        handle(s, ev);
    }
    #[cfg(feature = "composer")]
    for done in std::mem::take(&mut s.files_read) {
        mn_composer::attach::finish_read(s, done, tx);
    }
    if let Some(at) = s.sessions_retry {
        if now >= at {
            s.sessions_retry = None;
            let _ = s.cmds.send(net::Cmd::Sessions);
        } else {
            tx.wake_at(at);
        }
    }
    #[cfg(feature = "rail")]
    if let Some(at) = codegraph_read(s, now) {
        tx.wake_at(at);
    }
    window_state::sync(now, tx);
    s.poll_panels(now, tx);
    #[cfg(all(feature = "jobs", feature = "timeline"))]
    s.poll_swarm_workers(now, tx);
    #[cfg(feature = "processes")]
    s.poll_processes(now, tx);
    #[cfg(feature = "composer")]
    s.poll_queue(now, tx);
    s.poll_session_state(now, tx);
    #[cfg(feature = "statusbar")]
    s.poll_usage(now, tx);
    #[cfg(feature = "composer")]
    s.poll_context(now, tx);
    changed |= s.poll_live(now, tx);
    #[cfg(feature = "timeline")]
    {
        changed |= s.sync_plan();
        // A picture that came or decoded.
        changed |= s.view.media.poll();
        // The time on the wait line of a live turn.
        if s.shell.active.as_deref().is_some_and(|id| s.busy(id)) {
            tx.wake_after(std::time::Duration::from_secs(1));
        }
    }
    #[cfg(feature = "panelbar")]
    s.poll_reviews(now, tx);
    changed |= s.poll_peeks();
    changed |= dock::sync(&mut s.shell);
    changed |= compact::sync(s);
    changed |= update::sync(&mut s.shell, tx);
    changed |= notify::sync(&mut s.notify, &mut s.shell, &s.ev_tx);
    restart::sync(tx);
    changed |= glass::sync(tx);
    s.end_hidden_streams();
    changed |= s.follow_forget();
    changed |= s.follow_remove();
    #[cfg(feature = "timeline")]
    {
        changed |= approval::follow(s);
    }
    changed |= s.follow_open_folder();
    s.refresh_started_row(now, tx);
    s.prefetch_transcripts(now, tx);
    changed |= s.follow_diagnostics();
    changed |= s.follow_pilot_bind();
    changed |= s.follow_edit(tx);
    changed |= s.follow_pending_send(tx);
    changed |= s.follow_new_chat_send(tx);
    changed |= marionette_ui::modal::sync(s, tx);
    // The speech helper events go to the dictation steps (the `access` slot) before that slot runs.
    #[cfg(feature = "access")]
    {
        changed |= speech::sync(&mut s.shell);
    }
    // The computer control follows the active session, shows its approvals and gives its state
    // to the access strip.
    #[cfg(feature = "browser")]
    {
        changed |= computer::sync(s);
    }
    // Each notice of the app is a toast in the status bar (`showToast`).
    #[cfg(all(feature = "statusbar", feature = "banners"))]
    if let Some(text) = s.notice.take() {
        s.shell.toast(&text, done_words(&text));
        changed = true;
    }
    changed |= mono_sync(s);
    for slot in overlay_slots() {
        changed |= guard::run(slot.name, || (slot.sync)(s, tx)).unwrap_or(false);
    }
    // `prefill:<text>` and the like ask for the composer focus (React `focusComposer`).
    if s.shell.local(marionette_ui::shell::FOCUS_COMPOSER).and_then(serde_json::Value::as_bool) == Some(true) {
        s.shell.local.remove(marionette_ui::shell::FOCUS_COMPOSER);
        focus_composer(tx);
        changed = true;
    }
    #[cfg(feature = "settings")]
    {
        changed |= mn_settings::sync(s, tx);
        // A sign-in goes on when Settings closes (`accountActions.ts` keeps its own poll).
        #[cfg(feature = "settings-providers")]
        {
            changed |= mn_settings_providers::sync(s);
        }
        // The page that shows does its own work (`sync` of its crate).
        if settings_open(s) {
            let page = marionette_ui::settings::current_page(&s.shell).to_owned();
            if let Some(sync) = settings_pages().iter().find(|p| p.tab == page).and_then(|p| p.sync) {
                changed |= sync(s);
            }
        }
    }
    // The effects of a reply run also when the card is shut.
    #[cfg(feature = "history")]
    {
        changed |= mn_history::sync(s, now, tx);
    }
    #[cfg(feature = "state")]
    {
        changed |= mn_state::sync(s);
    }
    #[cfg(feature = "review")]
    {
        changed |= mn_review::sync(s, now, tx);
    }
    #[cfg(feature = "git")]
    {
        changed |= mn_git::sync(s, now, tx);
    }
    #[cfg(feature = "files")]
    {
        changed |= mn_files::sync(s, now, tx);
    }
    #[cfg(feature = "terminal")]
    {
        changed |= mn_terminal::sync(s, now, tx);
    }
    #[cfg(feature = "browser")]
    {
        changed |= mn_browser::sync(s, tx);
    }
    #[cfg(feature = "editor")]
    {
        changed |= mn_editor::sync(s, now, tx);
    }
    #[cfg(feature = "web")]
    {
        changed |= s.web.poll(tx);
    }
    #[cfg(feature = "browser")]
    {
        changed |= agent_browser::poll(s);
    }
    let held = sv::jump::held(s);
    changed | s.arrivals.poll(&s.knobs, now, tx, held.as_ref()) | sv::poll(s, now, tx)
}

/// The folder row says "indexing" until the workspace read gives another status, so the app reads
/// the workspace again each 2 s in that time. Returns the time of the next read.
#[cfg(feature = "rail")]
fn codegraph_read(s: &mut Host, now: f64) -> Option<f64> {
    if !mn_rail::codegraph_waits(&s.shell) {
        s.codegraph_next = None;
        return None;
    }
    if s.codegraph_next.is_some_and(|at| now >= at) {
        let _ = s.cmds.send(net::Cmd::Get("/api/workspace".into()));
        s.codegraph_next = None;
    }
    Some(*s.codegraph_next.get_or_insert(now + 2.0))
}

/// An event of the Terminal card: its own `sync` runs in the same poll and asks for a redraw when
/// there is something new to draw. The backend sends one frame each second also when nothing
/// happens, and each key has a receipt.
fn quiet(ev: &Ev) -> bool {
    #[cfg(feature = "terminal")]
    return match ev {
        Ev::StreamFrame(key, ..) => key.starts_with(mn_terminal::TAB),
        Ev::TerminalPosted(_, path, res) => path == mn_terminal::WRITE && res.is_ok(),
        _ => false,
    };
    #[cfg(not(feature = "terminal"))]
    {
        let _ = ev;
        false
    }
}

/// Applies one event from the worker thread.
fn handle(s: &mut Host, ev: Ev) {
    match ev {
        Ev::Sessions(Ok(rows)) => {
            s.backend_misses = 0;
            on_sessions(s, rows, true)
        }
        Ev::Sessions(Err(e)) => {
            s.shell.publish_failure("GET", "/api/sessions", None, &e);
            count_miss(s, &e);
            // One failed read keeps the rows and the chat, and the next read comes soon.
            if s.shell.sessions.is_empty() {
                s.link = Link::Down(e);
            } else {
                s.sessions_retry = Some(s.clock + SESSIONS_RETRY);
            }
        }
        Ev::Transcript(id, Ok(rows)) => {
            s.load(&id, &rows);
            // The turn of an approved command ended while another chat was open.
            #[cfg(feature = "timeline")]
            approval::run_retry(s, &id);
        }
        // A warm transcript never replaces one that is here.
        Ev::Prefetched(id, Ok(rows)) => {
            if !s.talks.borrow().contains_key(&id) {
                s.load(&id, &rows);
            }
        }
        Ev::Prefetched(_, Err(_)) => {}
        // The session reads follow the switch (React `dispatchConfigChanged` after the switch
        // POST). A switch that a later click replaced reads nothing.
        Ev::Switched(id, err) => {
            if s.shell.local(host::RAIL_SWITCHING).and_then(serde_json::Value::as_str) == Some(id.as_str()) {
                s.shell.local.remove(host::RAIL_SWITCHING);
            }
            if let Some(e) = err {
                s.switch_failed(&id, &e);
            } else if s.shell.active.as_deref() == Some(id.as_str()) {
                s.fetch_wants();
                // The backend refused the pictures of this project that were asked for before the switch.
                #[cfg(feature = "timeline")]
                s.view.media.markdown.retry_failed();
                // The list of the app is the list of the folder of the open session.
                let _ = s.cmds.send(net::Cmd::Sessions);
            }
        }
        Ev::Got(path, res) => {
            #[cfg(feature = "statusbar")]
            let res = match path == host::USAGE {
                true => match s.take_usage(res) {
                    Some(res) => res,
                    None => return,
                },
                false => res,
            };
            // The pilot swap reply (React `swap`): read the config again
            // (`harness-config-changed`). A failed swap shows the toast of React.
            #[cfg(feature = "composer")]
            if path.starts_with(mn_composer::PILOT_SWAP) {
                if res.is_err() {
                    s.notice = Some("Model switch failed -- try again".into());
                }
                let ok = res.is_ok();
                s.shell.store_get(path, res);
                mn_composer::swap_landed(&mut s.shell, ok);
                s.fetch_wants();
                return;
            }
            // A new folder list in `GET /api/workspace` asks for the session list of each folder.
            let before = data_wants(&s.shell);
            // No backend answers: the list read tells whether it is gone.
            if res.as_ref().is_err_and(|e| e.contains(": io: ")) && s.sessions_retry.is_none() && s.owned.is_none() {
                s.sessions_retry = Some(s.clock + SESSIONS_RETRY);
            }
            s.shell.store_get(path, res);
            let after = data_wants(&s.shell);
            if after != before {
                for path in after.into_iter().filter(|p| !before.contains(p)) {
                    let _ = s.cmds.send(net::Cmd::Get(path));
                }
            }
        }
        Ev::GotBytes(path, res) => {
            s.on_user_image(&path, &res);
            // The chat and the composer copied the image. Only a peek and an open file read it from
            // the shell.
            let peeked = s.peeks.iter().any(|w| matches!(w, host::PeekWait::Image { path: p, .. } if *p == path));
            #[cfg(feature = "editor")]
            let peeked = peeked || mn_editor::views::reads_bytes(&s.editor, &path);
            if res.is_err() || peeked {
                s.shell.store_bytes(path, res);
            } else {
                s.shell.get_errors.remove(&path);
            }
        }
        Ev::Uploaded(tag, res) => s.on_uploaded(tag, res),
        #[cfg(feature = "terminal")]
        Ev::TerminalPosted(pty, path, res) => terminal_input::posted(s, pty.as_deref(), path, res),
        Ev::Posted(path, res) => {
            s.remove_replied(&path, &res);
            // React fetches again only after a post that worked. A call to the desktop changes no
            // backend data, except the sealed sessions.
            let desktop = path.strip_prefix(marionette_client::DESKTOP_BRIDGE).is_some_and(|c| !c.starts_with("seal."));
            use marionette_ui::row_edits::{ARCHIVE, DELETE, RENAME, route};
            let one_row = [ARCHIVE, DELETE, RENAME].contains(&route(&path));
            // The job headers are a read.
            let read = path == mn_jobs::data::PINS;
            match s.shell.store_post(path, res) {
                true if one_row => s.fetch_rows(),
                true if !desktop && !read => s.fetch_wants(),
                _ => {}
            }
        }
        Ev::Transcript(id, Err(e)) => {
            let path = marionette_client::transcript_path(&id);
            s.shell.publish_failure("GET", &path, None, &e);
            s.notice = Some(failures::transcript_text(&e));
            // A drain or a retry that waits for this read starts all the same.
            s.loaded(&id);
            #[cfg(feature = "timeline")]
            approval::run_retry(s, &id);
        }
        Ev::Stopped(id, res) => s.stop_replied(&id, res),
        Ev::Created(Ok(v)) => {
            s.shell.creating = None;
            on_created(s, &v);
        }
        // A pending fixture reply (`{"__pending": true}`) never answers: the create is still
        // in flight, as for a GET or a post (`Shell::store_get`).
        Ev::Created(Err(e)) if e == marionette_client::PENDING => {}
        Ev::Created(Err(e)) => {
            s.shell.creating = None;
            s.pending_create_failed();
            s.new_chat_failed();
            s.shell.publish_failure("POST", "/api/sessions/create", None, &e);
            if !s.blocked(&e) {
                s.notice = Some("Could not create session -- try again".into());
            }
        }
        #[cfg(feature = "composer")]
        Ev::FilesRead(done) => s.files_read.push(done),
        Ev::StreamFrame(key, generation, frame) => {
            if s.stream_is(&key, generation)
                && let Some(st) = s.shell.streams.get_mut(&key)
            {
                // A Settings page shows the newest state, so its stream keeps one snapshot. The
                // events and the keepalives between two snapshots hold no state.
                if !st.tab.starts_with("settings:") {
                    st.frames.push(frame);
                } else if frame.get("snapshot").is_some() {
                    st.frames = vec![frame];
                }
            }
        }
        Ev::StreamClosed(key, generation, err) => {
            if s.stream_is(&key, generation) {
                s.stream_stops.remove(&key);
                let path = s.shell.streams.get(&key).map(|st| st.path.clone());
                if let (Some(e), Some(path)) = (&err, path) {
                    s.shell.publish_failure("STREAM", &path, None, e);
                }
                if let Some(st) = s.shell.streams.get_mut(&key) {
                    st.ended = Some(err);
                }
            }
        }
        Ev::Frame(id, generation, frame) => {
            if s.stream_current(&id, generation) {
                s.stream_heard(&id);
                s.frame(&id, &frame);
            }
        }
        Ev::Attached(id, generation, rows) => {
            if s.stream_current(&id, generation) {
                s.attached(&id, &rows);
            }
        }
        Ev::Detached(id, generation) => {
            if s.stream_current(&id, generation) {
                s.detached(&id);
            }
        }
        Ev::Results(id, res) => s.on_results(&id, res),
        Ev::Input(tag, res) => s.on_input(tag, res),
        Ev::Drained(id, res) => s.on_drained(&id, res),
        // A stream that the app gave up (`end_quiet_stream`) or that a newer one replaced.
        Ev::StreamEnd(id, generation, _) if !s.stream_current(&id, generation) => {}
        Ev::StreamEnd(id, _, err) => {
            if let Some(e) = &err {
                s.shell.publish_failure("STREAM", &format!("/api/chat?session_id={}", marionette_client::encode(&id)), None, e);
            }
            s.stream_end(&id, err);
            s.fetch_wants();
            let _ = s.cmds.send(net::Cmd::Sessions);
        }
    }
}

/// A session that the backend made (`POST /api/sessions/create`, or a folder open that made one)
/// goes into the rail and opens (`publishActiveSession`). The row goes into the list of its folder
/// at once, then every folder list loads again (`refreshAllProjectSessions`). Before, the row
/// waited for the switch, the transcript and the reads after them.
pub(crate) fn on_created(s: &mut Host, v: &serde_json::Value) {
    let Some(row) = SessionInfo::from_api(v) else { return };
    let id = row.id.clone();
    #[cfg(feature = "rail")]
    if let Some((path, rows)) = mn_rail::seed_created(&s.shell, v) {
        // Not `store_get`: these rows are no reply, and a running delete already took its row out.
        s.shell.get.insert(path, rows);
    }
    // A list read that began before the create comes in after it: the row stays.
    #[cfg(feature = "rail")]
    let (list, kept) = mn_rail::created_row(&s.shell, v).unzip();
    #[cfg(not(feature = "rail"))]
    let (list, kept) = (None, None::<serde_json::Value>);
    s.shell.session_created(kept.as_ref().unwrap_or(v), list);
    s.shell.sessions.retain(|r| r.id != id);
    s.shell.sessions.insert(0, row);
    // The pilot picked before any session existed goes to this one; then the open. A send that
    // waits for this session follows the bind (`crate::edit`).
    // The user went to another chat in the meantime: the new one stays in the rail.
    if s.left_new_chat() {
        s.end_left_new_chat(Some(&id));
        s.fetch_rows();
        return;
    }
    s.pending_created(&id);
    s.bind_pending_pilot(&id);
    s.open_created(&id);
}

/// What ends with the window: the draft goes to the file, the dictation helpers stop (Electron
/// `stopAll`), and the computer control ends with its helper (Electron `win.on("closed")`).
fn window_closed(s: &mut Host) {
    s.dismiss_quote();
    s.flush_drafts();
    s.save_storage();
    window_state::save();
    #[cfg(feature = "access")]
    {
        mn_access::voice::window_closed(s);
        speech::stop_all();
    }
    #[cfg(feature = "browser")]
    computer::close();
}

/// The window closes, also by Cmd+W, which gives no window event. On macOS the app and its backend
/// go on without a window, and a press on the Dock icon shows it again (Electron
/// `window-all-closed`, `activate`). On Windows and Linux the app quits (`on_quit`).
fn on_close(s: &mut Host, _tx: &mut Tx) {
    window_closed(s);
}

/// The app quits.
fn on_quit(s: &mut Host, _tx: &mut Tx) {
    window_closed(s);
    #[cfg(feature = "browser")]
    agent_browser::quit(&mut s.agent);
}

/// A backend that this app started stops with the app, then the browsers that a backend left open
/// (Electron `cleanupBackend`, which reaps them for a backend of another app too). The backend also stops by itself 2 s after this process is gone
/// (`HARNESS_PARENT_PID`).
fn on_quit_cleanup(s: &mut Host, cleanup: rune::QuitCleanup, _tx: &mut Tx) {
    let owned = s.owned.take();
    // The worker thread does not end its posts at a quit: the drafts of this run go again.
    s.drafts.post_sealed_again();
    let (drafts, backend) = (s.sealed_posts(), s.backend.clone());
    std::thread::spawn(move || {
        if let Some(b) = backend.filter(|_| !drafts.is_empty()) {
            let (done, wait) = std::sync::mpsc::channel();
            std::thread::spawn(move || {
                for body in &drafts {
                    if let Err(e) = b.post(host::SEALED_DRAFT, body) {
                        eprintln!("marionette: {e}");
                    }
                }
                let _ = done.send(());
            });
            // A backend that hangs must leave time for the stop (5 s of the 8 s limit).
            let _ = wait.recv_timeout(std::time::Duration::from_millis(1500));
        }
        if let Some(mut owned) = owned {
            owned.stop();
        }
        launch::quit();
        reap::run();
        cleanup.finish();
    });
}

/// Native window events. A window focus writes the time to `shell.local` key `app.window_focus`
/// (React `window` `focus`): the update banner checks again on it.
fn on_window_event(s: &mut Host, ev: &rune::WindowEvent, _tx: &mut Tx) -> bool {
    if matches!(ev, rune::WindowEvent::Moved { .. } | rune::WindowEvent::Resized { .. }) {
        window_state::changed(s.clock);
    }
    if *ev == rune::WindowEvent::Focused(true) {
        use marionette_ui::ShellHost;
        // `Shell::now`, the clock that the banners part compares with (the snapshot clock in a
        // headless run).
        let now = s.now_ms as f64 / 1000.0;
        s.shell.now = now;
        s.act(marionette_ui::Action::Local(WINDOW_FOCUS.into(), serde_json::json!(now)));
        s.notify.read_permission();
        // The open History card reads its list again (`CheckpointsPane.tsx`, `focus`).
        s.panel_fetched.remove("checkpoints");
    }
    false
}

/// The build fails here when Rune has no native file dialog (its feature `native-file-dialog`).
/// Without it, "Open folder" gives an error and no dialog (the packaged app did, 2026-12-21).
const _: fn() -> rune::FileDialogs = rune::FileDialogs::native;

/// `shell.local` key: the time (seconds since the epoch) of the last window focus.
pub const WINDOW_FOCUS: &str = "app.window_focus";

/// Keys before any focused element, the innermost open thing first: Escape closes an open list of
/// the Routines panel, then an open modal, then the Settings keys run (its chord, its popover, its
/// search, its close), then the diagram keys, then the app hotkeys (`keys`).
fn on_key_capture(s: &mut Host, ev: &KeyEvent, tx: &mut Tx) -> bool {
    #[cfg(feature = "composer")]
    if mn_composer::tools::on_key_capture(s, ev, tx) {
        return true;
    }
    // An open list in the fork dialog closes before the dialog.
    #[cfg(feature = "rail")]
    if mn_rail::on_key_capture(s, ev, tx) {
        return true;
    }
    if marionette_ui::modal::on_key_capture(s, ev, tx) {
        return true;
    }
    // Over a modal, no chord opens Settings (the modal keeps the page under it inert).
    #[cfg(feature = "settings")]
    if !marionette_ui::modal::is_open(&s.shell) && mn_settings::on_key_capture(s, ev, tx) {
        return true;
    }
    // Cmd/Ctrl+G and Shift+Cmd/Ctrl+G step through the matches of an open find bar.
    #[cfg(feature = "timeline")]
    if keys::chord_char(ev) == Some('g') && !ev.mods.alt && s.view.mn.find.open {
        sv::mn::find::step(s, if ev.mods.shift { -1 } else { 1 }, tx);
        tx.instant();
        return true;
    }
    // Space opens the diagram under the pointer. An open one takes its zoom keys, Space and Escape.
    if !settings_open(s) && !marionette_ui::modal::is_open(&s.shell) && sv::diagram::key(s, ev, tx) {
        return true;
    }
    on_hotkey(s, ev, tx)
}

/// The app hotkeys (`keys::hotkey`, React `App.tsx`). Cmd/Ctrl+W waits for the focused element
/// (`on_key`), so the Browser card closes its own tab first.
///
/// Guards:
/// - While the Settings overlay or a modal is open, the hotkeys that change the page under it
///   still run, as the React `window` listener does under a Base UI dialog: Cmd/Ctrl+B, J, N, R
///   and the backquote. Cmd/Ctrl+L and I do not run: the React focus trap keeps the focus in the
///   dialog. Cmd/Ctrl+K only closes an open palette (the palette toggles).
/// - Ctrl with a letter stays with a focused terminal (`keys::shell_keeps`).
/// - Cmd/Ctrl+L with a terminal selection stays with the terminal (React `TerminalPane` keeps it
///   for "Add to chat").
/// - Cmd/Ctrl+K with the focus in the editor stays with the editor (its inline edit, `Mod-k`).
fn on_hotkey(s: &mut Host, ev: &KeyEvent, tx: &mut Tx) -> bool {
    use keys::Hotkey;
    use marionette_ui::{Action, BoardOp, ShellHost, modal};
    let Some(key) = keys::hotkey(ev) else { return false };
    if key == Hotkey::CloseTab {
        return false;
    }
    let path = tx.focused_path().map(str::to_owned);
    if keys::shell_keeps(ev, key) && terminal_focused(path.as_deref()) {
        return false;
    }
    if key == Hotkey::Palette && modal::is_open_id(&s.shell, modal::PALETTE) {
        modal::close(s, true);
        tx.instant();
        return true;
    }
    let over = settings_open(s) || modal::is_open(&s.shell);
    if over && matches!(key, Hotkey::Palette | Hotkey::FocusComposer | Hotkey::Find) {
        return false;
    }
    match key {
        Hotkey::Palette => {
            if !host::palette_built() || keys::editor_keeps_mod_k(path.as_deref()) {
                return false;
            }
            modal::open(s, modal::PALETTE, path.as_deref().and_then(|p| p.rsplit('/').next()));
        }
        Hotkey::ToggleRail => s.act(Action::Command("toggle-rail".into())),
        Hotkey::ToggleBoard => s.act(Action::Board(BoardOp::Toggle)),
        Hotkey::FocusComposer => {
            if keys::chord_char(ev) == Some('l') && terminal_selection(s) {
                return false;
            }
            focus_composer(tx);
        }
        Hotkey::NewSession => s.act(Action::NewSession),
        Hotkey::Mono => s.mono = if s.mono.is_none() { Some(mn_mono::room::Room::new(marionette_ui::tokens::viewport())) } else { None },
        Hotkey::Zoom(dir) => s.zoom_step(dir),
        Hotkey::Terminal => s.act(Action::Board(BoardOp::Open("terminal".into()))),
        Hotkey::CloseTab => return false,
        // The editor, the terminal and the browser keep the key for their own search.
        Hotkey::Find => {
            #[cfg(feature = "timeline")]
            {
                if keys::editor_keeps_mod_k(path.as_deref()) || matches!(keys::focused_card(path.as_deref()), Some("terminal" | "browser")) {
                    return false;
                }
                sv::mn::find::open(s, tx);
            }
            #[cfg(not(feature = "timeline"))]
            return false;
        }
    }
    tx.instant();
    true
}

/// Cmd/Ctrl+W after the focused element passed it on (`requestCloseFocusedTab`): the board card
/// that holds the focus closes, else the active editor tab, else the window. A headless run never
/// closes its window.
fn close_tab(s: &mut Host, tx: &mut Tx) -> bool {
    use marionette_ui::{Action, BoardOp, ShellHost};
    if let Some(tab) = keys::focused_card(tx.focused_path()).map(str::to_owned) {
        s.act(Action::Board(BoardOp::Remove(tab)));
        tx.instant();
        return true;
    }
    #[cfg(feature = "editor")]
    if let Some(path) = s.editor.active.clone() {
        mn_editor::close_tab(s, &path);
        tx.instant();
        return true;
    }
    if !s.headless {
        tx.close_window();
    }
    true
}

/// The composer field takes the focus (React `focusComposer`).
fn focus_composer(tx: &mut Tx) {
    #[cfg(feature = "composer")]
    tx.focus(mn_composer::FIELD_KEY, true);
    #[cfg(not(feature = "composer"))]
    let _ = tx;
}

/// Does the screen of the Terminal card hold the focus of `path`?
fn terminal_focused(path: Option<&str>) -> bool {
    #[cfg(feature = "terminal")]
    {
        path.is_some_and(|p| p.split('/').any(|seg| seg == mn_terminal::surface::grid::SCREEN_KEY))
    }
    #[cfg(not(feature = "terminal"))]
    {
        let _ = path;
        false
    }
}

/// Does a terminal of the Terminal card have a selection?
fn terminal_selection(s: &Host) -> bool {
    #[cfg(feature = "terminal")]
    {
        mn_terminal::has_selection(s)
    }
    #[cfg(not(feature = "terminal"))]
    {
        let _ = s;
        false
    }
}

/// Is the Settings overlay open? While it is, no key goes to the parts under it.
fn settings_open(s: &Host) -> bool {
    cfg!(feature = "settings") && marionette_ui::settings::is_open(&s.shell)
}

fn on_key(s: &mut Host, ev: &KeyEvent, tx: &mut Tx) -> bool {
    if settings_open(s) || marionette_ui::modal::is_open(&s.shell) {
        return false;
    }
    if let Some(key @ keys::Hotkey::CloseTab) = keys::hotkey(ev) {
        if !(keys::shell_keeps(ev, key) && terminal_focused(tx.focused_path())) {
            return close_tab(s, tx);
        }
    }
    #[cfg(feature = "terminal")]
    if mn_terminal::on_key(s, ev, tx) {
        return true;
    }
    #[cfg(feature = "editor")]
    if mn_editor::on_key(s, ev, tx) {
        return true;
    }
    false
}

/// Text input (IME) goes to the terminal while it has the keyboard.
#[cfg(feature = "terminal")]
fn on_ime(s: &mut Host, ime: &rune::Ime, _tx: &mut Tx) -> bool {
    if settings_open(s) {
        return false;
    }
    mn_terminal::on_ime(s, ime)
}

fn is_dark(cx: &Cx<Host>) -> bool {
    match arg("--theme").as_deref() {
        Some("light") => false,
        Some("system") => cx.system_dark(),
        _ => true,
    }
}

/// The light over the top of the chat card (`index.css` `.shell-chat-card`):
/// `radial-gradient(120% 80% at 50% -10%, rgba(139, 150, 196, 0.06), transparent 60%)`. CSS takes
/// the radii from the card, so they come from the pane's last layout. The first frame has none.
fn chat_glow(pane: El) -> El {
    let Some([w, h]) = rune::memo::window_layout_with("chat-pane", |r| [r[2], r[3]]) else { return pane };
    if w <= 0.0 || h <= 0.0 {
        return pane;
    }
    let glow = marionette_ui::tokens::hex("#8b96c4").alpha(0.06);
    pane.radial_gradient([0.5, -0.1], [1.2 * w, 0.8 * h], [(0.0, glow), (0.6, glow.alpha(0.0))])
}

fn view(s: &Host, cx: &mut Cx<Host>) -> El {
    #[cfg(feature = "timeline")]
    s.reduced_motion.set(cx.is_reduced_motion());
    cx.zoom(s.zoom());
    let (w, h) = cx.window_size();
    marionette_ui::tokens::set_viewport(w, h);
    marionette_ui::tokens::set_scale(cx.env().scale);
    let glass = glass::frame();
    marionette_ui::tokens::set_frame_glass(glass.is_some());
    marionette_ui::tokens::set_glass_mode(glass::mode());
    #[cfg(feature = "web")]
    s.web.frame_start();
    sv::scroller::set_device_scale(cx.env().scale);
    sv::diagram::prepare(s);
    let p: &Pal = &pal(is_dark(cx));
    if let (Some(room), Link::Ready) = (&s.mono, &s.link) {
        return mono_view(s, p, cx, room);
    }
    let chat = match (&s.link, s.shell.active.as_deref()) {
        (Link::Down(e), _) => placeholder(p, "Not connected to the Marionette backend", e).child(retry_button(s)),
        (Link::Connecting, _) => placeholder(p, "Connecting", ""),
        (Link::Setup(message, pct), _) => setup_view(message, *pct),
        // React draws the empty session view with the composer when no session is active
        // (`activeSessionId` empty): a send makes the session, and the model and reasoning picks
        // wait for it (`mn_composer::PENDING_MODEL`).
        (Link::Ready, None) => match empty_view(s, composer_slot(s, p)) {
            Ok(view) => col().key("chat").grow(1.0).w_full().min_h(0.0).child(view).children(s.notice.as_ref().map(|n| notice(p, n))),
            Err(_) => placeholder(p, "No session", "Make a new session in the rail."),
        },
        (Link::Ready, Some(id)) => {
            let empty = s.with_transcript(id, |t| t.messages.is_empty()).unwrap_or(false);
            let composer = composer_slot(s, p);
            let shown = if empty { empty_view(s, composer) } else { Err(composer) };
            match shown {
                Ok(view) => col().key("chat").grow(1.0).w_full().min_h(0.0).child(view).children(s.notice.as_ref().map(|n| notice(p, n))),
                Err(composer) => {
                    let timeline = s
                        .with_transcript(id, |t| sv::timeline_area(s, p, id, Some(t), Vec::new(), None))
                        .unwrap_or_else(|| sv::timeline_area(s, p, id, None, Vec::new(), None));
                    col()
                        .key("chat")
                        .grow(1.0)
                        .w_full()
                        .min_h(0.0)
                        .child(timeline)
                        .children(s.notice.as_ref().map(|n| notice(p, n)))
                        .child(composer)
                }
            }
        }
    };
    let main = chat_glow(el()
        .key("chat-pane")
        .grow(1.0)
        .h_full()
        .min_w(0.0)
        .fill(colors().shell_chat))
        .child(
            col().key("main-col").w_full().h_full().children(banners_slot(s)).child(
                // React pins the dock pill in the box under the banner strips (`App.tsx`: the
                // `RightDock` is a child of the box after the banners), so a strip moves it down.
                el().key("chat-box").w_full().grow(1.0).min_h(0.0)
                    .child(col().key("chat-col").w_full().h_full().child(header_slot(s)).child(center_slot(s, chat)))
                    .children(panelbar_slot(s)),
            ),
        );
    let body = row()
        .key("body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .children(s.shell.board.left_open.then(|| rail_slot(s, s.shell.board.displayed(w).0)))
        .children(s.shell.board.left_open.then(|| left_resizer(w)))
        .child(main)
        .children(board_slot(s, w, h));
    frame(glass)
        .child(col().key("window").w_full().h_full().children(access_slot(s)).child(body).child(statusbar_slot(s)))
        .children(quote_card::view(s, cx))
        .children(sv::overlays(s, p, cx))
        .children(overlay_slots().into_iter().filter(|slot| !IN_FRAME.contains(&slot.name)).filter_map(|slot| slot.draw(s)))
        .children(settings_slot(s))
        .children(probe::view(s))
}

fn talks(s: &Host) -> bool {
    s.shell.active.as_deref().is_some_and(|id| s.with_transcript(id, |t| !t.messages.is_empty()).unwrap_or(false))
}

fn mono_sync(s: &mut Host) -> bool {
    let live = marionette_ui::jobs::live(&s.shell);
    let starts = live > 0 && std::mem::replace(&mut s.mono_live, live) == 0;
    s.mono_live = live;
    let talks = talks(s);
    mn_mono::sync(s, marionette_ui::tokens::viewport(), talks, starts)
}

/// Mono: the chat and the message box in the center, and the board cards as floating panels.
fn mono_view(s: &Host, p: &Pal, cx: &mut Cx<Host>, room: &mn_mono::room::Room) -> El {
    let talk = s.shell.active.as_deref().filter(|_| talks(s)).and_then(|id| s.with_transcript(id, |t| sv::timeline_area(s, p, id, Some(t), Vec::new(), None)));
    let panels = panels();
    let body = |tab: &str| panels.iter().find(|p| p.tab == tab).map(|p| guard::panel::<Host>(p.tab, || (p.view)(s)));
    frame(None)
        .child(mn_mono::view::<Host>(room, talk, composer_slot(s, p), &body))
        .children(quote_card::view(s, cx))
        .children(sv::overlays(s, p, cx))
        .children(overlay_slots().into_iter().filter_map(|slot| slot.draw(s)))
        .children(settings_slot(s))
        .children(probe::view(s))
}

/// The root of the window and its frame. With glass (`index.css`, `:root[data-marionette-glass]`)
/// the native material fills the window, and `--shell-frame` (`#0f1113` at `keep` percent) is the
/// one tint over it. The rail and the gutters are transparent over that tint
/// (`tokens::frame_fill`), and each content surface keeps its opaque fill. Without glass the
/// root is the opaque frame.
fn frame(glass: Option<(glass::Material, u8)>) -> El {
    // A folder that misses the composer opens as the workspace (`App.tsx` `onDrop`).
    let root = el().key("root").w_full().h_full().on_drop_files(|s: &mut Host, paths: &[std::path::PathBuf], _tx: &mut Tx| {
        use marionette_ui::{Action, ShellHost};
        for path in paths.iter().filter(|p| p.is_dir()) {
            s.act(Action::Post { path: host::OPEN_WORKSPACE.into(), body: serde_json::json!({ "path": path.to_string_lossy() }) });
        }
    });
    let Some((material, keep)) = glass else { return root.fill(colors().shell_frame) };
    let full = |key: &'static str| el().key(key).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0));
    let params = rune::MaterialParams::new().macos_material(material.mac());
    root.child(full("glass-material").system_material_with(rune::SystemMaterial::Popover, params))
        .child(full("glass-tint").fill(colors().shell_frame.alpha(f32::from(keep) / 100.0)))
}

/// The slots that draw in the window frame, not over it: the banners in the chat column, the
/// computer access strip above the body.
const IN_FRAME: [&str; 2] = ["banners", "access"];

/// The computer access strip (React `App.tsx`: `ComputerAccess` before the shell row), a row at
/// the top of the window that moves the rail, the header and the chat down.
fn access_slot(s: &Host) -> Option<El> {
    overlay_slots().into_iter().find(|slot| slot.name == "access").and_then(|slot| slot.draw(s))
}

/// The banners strip at the top of the chat surface (React: `UpdateBanner`, then
/// `ProviderKeyBanner` and `KeyBootstrapBanner`, above the conversation).
fn banners_slot(s: &Host) -> Option<El> {
    overlay_slots().into_iter().find(|slot| slot.name == "banners").and_then(|slot| slot.draw(s))
}

/// The Settings overlay over the whole window while it is open: the page that shows, or an
/// empty content box when its page crate is off.
fn settings_slot(s: &Host) -> Option<El> {
    #[cfg(feature = "settings")]
    {
        if !settings_open(s) {
            return None;
        }
        let id = marionette_ui::settings::current_page(&s.shell);
        let content = settings_pages().iter().find(|p| p.tab == id).map(|p| guard::panel::<Host>(p.tab, || (p.view)(s))).unwrap_or_else(marionette_ui::settings::empty_page);
        Some(mn_settings::view(s, content))
    }
    #[cfg(not(feature = "settings"))]
    {
        let _ = s;
        None
    }
}

// Each slot draws its feature, or a blank of the reference size when the feature is off.

fn rail_slot(s: &Host, width: f32) -> El {
    #[cfg(feature = "rail")]
    return mn_rail::view(s, width);
    #[cfg(not(feature = "rail"))]
    {
        let _ = s;
        col().key("rail").w(width).h_full().fill(colors().shell_sidebar)
    }
}

/// The shell `Resizer side="left"` between the rail and the chat. A drag sets the rail width
/// through the rail clamp, and the board width with it (`reclampRailWidths`).
fn left_resizer(window_w: f32) -> El {
    use marionette_ui::{Action, BoardOp, ShellHost};
    use rune::{Drag, Phase};
    let hit = el()
        .key("hit")
        .pin(Some(-8.0), Some(0.0), None, Some(0.0))
        .w(17.0)
        .cursor(rune::Cursor::ResizeColumn)
        .on_drag(move |s: &mut Host, d: &mut Drag, _tx: &mut Tx| {
            let b = &s.shell.board;
            if d.phase == Phase::Down {
                d.data = b.displayed(window_w).0;
                return;
            }
            let (left, right) = marionette_ui::board::rail_widths(d.data + d.dx, b.width, true, b.open, window_w);
            s.act(Action::Board(BoardOp::Widths { left, right }));
        });
    edge("rail-edge", "Resize left panel", hit)
}

/// The 1 px `--shell-panel-border` line of a `Resizer`, with the accent line on hover and its
/// 17 px pointer target (`-inset-x-2`).
fn edge(key: &'static str, label: &'static str, hit: El) -> El {
    el().key(key)
        .role("separator")
        .label(label)
        .help("Drag to resize")
        .w(1.0)
        .h_full()
        .fill(marionette_ui::tokens::panel_border())
        .hover_group_pointer()
        .child(el().key("line").w(1.0).h_full().fill(colors().accent2.alpha(0.5)).group_opacity(0.0, 1.0))
        .child(hit)
}

fn header_slot(s: &Host) -> El {
    #[cfg(feature = "header")]
    return mn_header::view(s);
    #[cfg(not(feature = "header"))]
    {
        let _ = s;
        row().key("header").w_full().h(34.0)
    }
}

/// The center below the header: the editor tab strip and, while a file tab is active, the
/// file pane in place of the chat.
fn center_slot(s: &Host, chat: El) -> El {
    #[cfg(feature = "editor")]
    return mn_editor::center(s, chat);
    #[cfg(not(feature = "editor"))]
    {
        let _ = s;
        chat
    }
}

fn empty_view(s: &Host, composer: El) -> Result<El, El> {
    #[cfg(feature = "header")]
    return mn_header::empty_view(s, composer);
    #[cfg(not(feature = "header"))]
    {
        let _ = s;
        Err(composer)
    }
}

fn statusbar_slot(s: &Host) -> El {
    #[cfg(feature = "statusbar")]
    return mn_statusbar::view(s);
    #[cfg(not(feature = "statusbar"))]
    {
        let _ = s;
        row().key("statusbar").w_full().h(28.0)
    }
}

fn panelbar_slot(s: &Host) -> Option<El> {
    #[cfg(feature = "panelbar")]
    return Some(mn_panelbar::view(s));
    #[cfg(not(feature = "panelbar"))]
    {
        let _ = s;
        None
    }
}

/// The right board and the resizer at its left edge, while the board shows.
fn board_slot(s: &Host, window_w: f32, window_h: f32) -> Option<El> {
    #[cfg(feature = "board")]
    {
        if !s.shell.board.open {
            return None;
        }
        let right = s.shell.board.displayed(window_w).1;
        // The body row ends at the status bar: `h-7` (1.75 rem) and 1 px of padding above
        // and below it (`mn_statusbar::view`).
        let height = (window_h - marionette_ui::tokens::rem(1.75) - 2.0).max(0.0);
        let panels = panels();
        let board = mn_board::view(s, right, height, &|tab| panels.iter().find(|p| p.tab == tab).map(|p| guard::panel::<Host>(p.tab, || (p.view)(s))));
        Some(row().key("board-side").h_full().child(resizer(window_w)).child(board))
    }
    #[cfg(not(feature = "board"))]
    {
        let _ = (s, window_w, window_h);
        None
    }
}

/// The shell `Resizer` between the chat and the board: a 1 px `--shell-panel-border` line
/// with a 17 px pointer target (`-inset-x-2`). A drag sets the board width through the rail
/// clamp (`reclampRailWidths`).
#[cfg(feature = "board")]
fn resizer(window_w: f32) -> El {
    use marionette_ui::{Action, BoardOp, ShellHost};
    use rune::{Drag, Phase};
    let hit = el()
        .key("hit")
        .pin(Some(-8.0), Some(0.0), None, Some(0.0))
        .w(17.0)
        .cursor(rune::Cursor::ResizeColumn)
        .on_drag(move |s: &mut Host, d: &mut Drag, _tx: &mut Tx| {
            let b = &s.shell.board;
            if d.phase == Phase::Down {
                d.data = b.displayed(window_w).1;
                return;
            }
            let (_, right) = marionette_ui::board::rail_widths(b.left_w, d.data - d.dx, b.left_open, true, window_w);
            s.act(Action::Board(BoardOp::Width(right)));
        });
    edge("resizer", "Resize right panel", hit)
}

fn composer_slot(s: &Host, p: &Pal) -> El {
    #[cfg(feature = "composer")]
    {
        let _ = p;
        mn_composer::view(s)
    }
    #[cfg(not(feature = "composer"))]
    sv::composer::dock(s, p)
}

/// The texts that React shows with the tone `ok` (`LeftRail.tsx`): a completed action.
#[cfg(all(feature = "statusbar", feature = "banners"))]
fn done_words(text: &str) -> bool {
    text.starts_with("Copied ") || text.starts_with("Exported ") || (text.starts_with("Opened ") && text.contains(" worktree"))
}

/// A build with no status bar shows the notice over the composer.
fn notice(p: &Pal, message: &str) -> El {
    row()
        .key("notice")
        .mx(16.0)
        .mt(8.0)
        .px(12.0)
        .py(8.0)
        .radius(8.0)
        .fill(p.layer1)
        .box_shadow(Pal::ring_out(p.ring))
        .child(text(message.to_owned()).font(rune::tok::type_::LABEL).color(p.text))
        .on_press(|s: &mut Host| s.notice = None)
}

/// "Retry" under the reason that no backend answers. It attaches again, or starts a backend.
fn retry_button(s: &Host) -> El {
    let c = colors();
    let busy = s.launching.is_some();
    let b = row()
        .key("backend-retry")
        .role("button")
        .label("Retry")
        .h(28.0)
        .px(12.0)
        .center()
        .radius(6.0)
        .fill(c.accent)
        .child(text(if busy { "Connecting..." } else { "Retry" }).font(marionette_ui::tokens::ui(12.0, 600.0)).color(c.bg).single_line());
    if busy { b.disabled(true).opacity(0.5) } else { b.focusable(true).cursor(rune::Cursor::Pointer).on_press(|s: &mut Host| reconnect(s)) }
}

fn placeholder(p: &Pal, title: &str, detail: &str) -> El {
    col()
        .key("placeholder")
        .grow(1.0)
        .h_full()
        .center()
        .gap(8.0)
        .fill(p.bg_base)
        .child(
            text(title.to_owned())
                .font(rune::tok::type_::TITLE)
                .color(p.text),
        )
        .children((!detail.is_empty()).then(|| {
            text(detail.to_owned())
                .font(rune::tok::type_::BODY)
                .color(p.muted)
                .max_w(560.0)
        }))
}

/// The first-run setup (Electron `createBootstrapWindow`, 520 x 280): the title, the step, and
/// a bar. Electron draws it in its own window; this app draws it in the chat pane.
fn setup_view(message: &str, pct: u8) -> El {
    use marionette_ui::tokens::hex;
    let font = |size: f32, weight: f32| marionette_ui::tokens::ui(size, weight);
    let fill = el().key("setup-fill").h_full().w_frac(f32::from(pct.min(100)) / 100.0).radius(3.0).fill(hex("#5b8def"));
    let card = col()
        .key("setup-card")
        .w(472.0)
        .child(text("Setting up Marionette").key("setup-title").font(font(16.0, 700.0)).color(hex("#e8eaed")).mb(8.0))
        .child(text(message.to_owned()).key("setup-msg").font(font(13.0, 400.0)).color(hex("#9aa0a6")).wrap().min_h(40.0).mb(16.0))
        .child(el().key("setup-bar").w_full().h(6.0).radius(3.0).clip_x().fill(hex("#2a2f36")).child(fill));
    col().key("placeholder").grow(1.0).h_full().center().fill(hex("#0f1113")).child(card)
}

/// The bundle id, and the name of the single instance.
const APP_ID: &str = "gg.puppetmaster.marionette-rune";

/// A panic in a view or a handler (React `ErrorBoundary`): the window stays, the details go to
/// `~/.marionette-rune/logs/panic.log`, and the turn in the backend goes on.
fn on_panic(s: &mut Host, report: &rune::PanicReport, _tx: &mut Tx) {
    s.flush_drafts();
    log_panic(&report.details());
}

/// Adds `details` to `logs/panic.log`.
fn log_panic(details: &str) {
    use std::io::Write;
    if cfg!(test) {
        return; // The tests break panels on purpose, and this is the log of the person.
    }
    let dir = state_dir().join("logs");
    let _ = std::fs::create_dir_all(&dir);
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(dir.join("panic.log")) {
        let _ = writeln!(f, "{} v{}\n{details}\n", wall_ms(), bundle::version());
    }
}

/// "Reload window" (React `window.location.reload()`): the overlays close, the view state starts
/// again, and the open chat and the window data load again. The backend and its turns go on.
fn reload_view(s: &mut Host) {
    marionette_ui::modal::close(s, false);
    marionette_ui::settings::close(s);
    guard::try_all_again();
    s.view = Default::default();
    if let Some(waker) = s.waker.clone() {
        s.view.setup(waker, s.headless);
    }
    #[cfg(feature = "timeline")]
    set_picture_fetch(s);
    if let Some(id) = s.shell.active.clone() {
        s.rebuild_next(&id);
        let _ = s.cmds.send(net::Cmd::Reload(id));
    }
    s.fetch_wants();
}

/// The view of the window after a panic (`ErrorBoundary.tsx`, the full-screen form).
fn panic_view(_s: &Host, report: &rune::PanicReport, _cx: &mut Cx<Host>) -> El {
    use marionette_ui::tokens::{mono, rem, ui};
    let c = colors();
    let button = |key: &'static str, label: &'static str, fill: rune::Color, ink: rune::Color| {
        row().key(key).role("button").label(label).focusable(true).center().px(rem(0.75)).py(rem(0.375)).radius(6.0).fill(fill).border(1.0, c.edge).cursor(rune::Cursor::Pointer).child(text(label).font(ui(rem(0.75), 500.0)).color(ink))
    };
    let box_ = col()
        .key("panic")
        .w_full()
        .max_w(rem(42.0))
        .gap(rem(0.75))
        .child(text("The app crashed").key("panic-title").font(ui(rem(1.0), 600.0)).color(c.txt))
        .child(text("A UI error was caught before it could take down the whole window. Your session and backend are still running -- try again, or reload the view.").key("panic-text").font(ui(rem(0.8125), 400.0)).color(c.muted).wrap())
        .child(col().key("panic-details").w_full().max_h(240.0).scroll(rune::ScrollSpec::default()).px(rem(0.75)).py(rem(0.75)).radius(6.0).fill(c.panel2).child(text(report.details()).key("panic-stack").font(mono(rem(0.6875), 400.0)).color(c.muted).wrap_anywhere().selectable(true)))
        .child(
            row()
                .key("panic-actions")
                .gap(rem(0.5))
                .child(button("panic-again", "Try again", c.accent, c.bg).on_press(|_: &mut Host, tx: &mut Tx| tx.recover_panic()))
                .child(button("panic-reload", "Reload window", c.panel2, c.txt).on_press(|s: &mut Host, tx: &mut Tx| {
                    reload_view(s);
                    tx.recover_panic();
                })),
        );
    col().key("panic-root").w_full().h_full().center().px(rem(2.0)).py(rem(2.0)).fill(c.shell_frame).child(box_)
}

fn main() {
    // `--build-native-helpers <folder>` (tools/package/mac.sh): universal builds of the native
    // helpers into that folder, then the end. No window opens.
    if let Some(folder) = arg("--build-native-helpers") {
        for helper in [native::SPEECH, native::COMPUTER] {
            let out = std::path::Path::new(&folder).join(helper.name);
            if let Err(e) = native::build_universal(&helper, &out) {
                eprintln!("marionette: {}: {e}", helper.name);
                std::process::exit(1);
            }
            println!("{}", out.display());
        }
        return;
    }
    // First, before any thread: the engine in the app bundle, when the app runs from one.
    bundle::use_bundled_engine();
    // The engine's profile folder (cookies, cache), unless the environment names one. A headless
    // run gets its own, so it never shares one with a window.
    #[cfg(feature = "web")]
    if std::env::var_os(marionette_web::PROFILE_ENV).is_none_or(|v| v.is_empty()) {
        let profile = if headless() { std::env::temp_dir().join("marionette-rune-headless-web") } else { state_dir().join("web") };
        // SAFETY: `main` sets this before it starts a thread, so no other thread reads the env.
        unsafe { std::env::set_var(marionette_web::PROFILE_ENV, profile) };
    }
    // A second start of a loose binary, and each second start on Windows and Linux, shows the
    // first window and ends (Electron `requestSingleInstanceLock`). A headless run never asks.
    if !headless() && !rune::single_instance(APP_ID) {
        return;
    }
    // Linux matches the window to the desktop file by this id. macOS takes the icon of the bundle.
    rune::set_app_id(APP_ID);
    #[cfg(not(target_os = "macos"))]
    if let Err(e) = rune::set_app_icon(&include_bytes!("../../../tools/package/icon-256.png")[..]) {
        eprintln!("marionette: window icon: {e}");
    }
    let saved = (!headless()).then(window_state::load).flatten();
    marionette_ui::theme::install();
    let spec = AppSpec {
        min_size: Some(window_state::MIN),
        scenes: &[("default", |_| {})],
        fonts: rune_theme_opencode::FONTS,
        families: ("System Font", "ui-monospace"),
        setup: Some(setup),
        poll: Some(poll),
        on_key: Some(on_key),
        ..AppSpec::new("Marionette", if headless() { (1280.0, 820.0) } else { saved.map_or(window_state::DEFAULT, |s| s.size) }, Host::new, view)
    };
    // React sets `-webkit-font-smoothing: antialiased` on the body (webapp/src/index.css), so
    // Chromium draws text without CoreText's smoothing dilation. `Off` draws the same.
    let app = App::new(spec).gpu_backend(rune::GpuBackend::Metal).font_smoothing(rune::FontSmoothing::Off).on_key_capture(on_key_capture).on_window_event(on_window_event).on_ready(window_state::ready).on_panic(on_panic).recover_panics_with(panic_view).on_close(on_close).on_quit(on_quit).on_quit_cleanup(std::time::Duration::from_secs(8), on_quit_cleanup);
    let app = match window_state::placement(saved) {
        Some(p) => app.window_placement(p),
        None if saved.is_none() => app.centered(),
        None => app,
    };
    // macOS keeps the app and its backend when the window closes.
    #[cfg(target_os = "macos")]
    let app = app.keep_running();
    // The app is dark only, so its title bar is dark too (Electron `nativeTheme.themeSource`).
    #[cfg(not(target_os = "macos"))]
    let app = app.color_scheme(rune::ColorScheme::Dark);
    #[cfg(feature = "terminal")]
    let app = app.on_ime(on_ime);
    app.run();
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// The folder row said "indexing" until the user left the session: nothing read the status again.
    #[cfg(feature = "rail")]
    #[test]
    fn the_indexing_sign_ends_when_the_index_is_ready() {
        let mut h = Host::new();
        let (cmds, rx) = std::sync::mpsc::channel();
        h.cmds = cmds;
        let reads = || rx.try_iter().filter(|c| matches!(c, net::Cmd::Get(p) if p == "/api/workspace")).count();
        let status = |h: &mut Host, st: &str| h.shell.store_get("/api/workspace".into(), Ok(json!({"repo": "/Users/me/app", "codegraph_status": st})));
        status(&mut h, "indexing");
        assert_eq!((codegraph_read(&mut h, 10.0), reads()), (Some(12.0), 0));
        assert_eq!((codegraph_read(&mut h, 11.0), reads()), (Some(12.0), 0));
        assert_eq!((codegraph_read(&mut h, 12.0), reads()), (Some(14.0), 1));
        status(&mut h, "ready");
        assert_eq!((codegraph_read(&mut h, 14.0), reads()), (None, 0));
    }

    /// The Local Models stream sends a snapshot, then events and keepalives without one.
    #[test]
    fn a_settings_stream_keeps_its_newest_snapshot() {
        let key = "settings:local-models";
        let mut h = Host::new();
        h.stream_stops.insert(key.into(), (1, Default::default()));
        h.shell.streams.insert(key.into(), marionette_ui::shell::Stream { tab: key.into(), ..Default::default() });
        for frame in [json!({"snapshot": {"n": 1}}), json!({"snapshot": {"n": 2}}), json!({"kind": "state"}), json!({"kind": "keepalive"})] {
            handle(&mut h, Ev::StreamFrame(key.into(), 1, frame));
        }
        assert_eq!(h.shell.streams[key].frames, [json!({"snapshot": {"n": 2}})]);
    }

    /// "Reload window" on the crash screen restarts no app and stops no backend.
    #[test]
    fn a_reload_reads_the_chat_again_and_posts_nothing() {
        let mut h = Host::new();
        h.shell.active = Some("s1".into());
        h.shell.local.insert(marionette_ui::settings::OPEN.into(), json!(true));
        reload_view(&mut h);
        assert!(!marionette_ui::settings::is_open(&h.shell));
        let sent: Vec<net::Cmd> = h.parked.take().unwrap().0.try_iter().collect();
        assert!(sent.iter().any(|c| matches!(c, net::Cmd::Reload(id) if id == "s1")));
        assert!(!sent.iter().any(|c| matches!(c, net::Cmd::Post { .. } | net::Cmd::PostOnly { .. })));
    }

    #[cfg(feature = "timeline")]
    #[test]
    fn a_reload_still_loads_the_pictures_of_the_chat() {
        let mut h = Host::new();
        h.waker = Some(std::sync::Arc::new(|| {}));
        h.headless = true;
        h.backend = Some(Backend {
            base: "http://127.0.0.1:9".into(),
            token: String::new(),
            fixtures: Some(std::sync::Arc::new(json!({"/api/file/raw": {"__base64": "iVBORw0K", "__type": "image/png"}}))),
            fixtures_only: None,
        });
        reload_view(&mut h);
        let end = std::time::Instant::now() + std::time::Duration::from_secs(5);
        while h.view.media.markdown.bytes(Some("/w"), "a.png").is_none() {
            assert!(std::time::Instant::now() < end, "no picture after the reload");
            let _ = h.view.media.markdown.image(Some("/w"), "a.png");
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
    }

    /// The chat and the composer copy an image. Only an open peek takes it from the shell.
    #[cfg(feature = "timeline")]
    #[test]
    fn the_bytes_of_a_chat_image_do_not_stay_in_the_shell() {
        let mut h = Host::new();
        let path = host::image_path("/w/a.png");
        let reply = || Ok(marionette_client::Bytes { kind: "image/png".into(), data: vec![1, 2, 3].into() });
        handle(&mut h, Ev::GotBytes(path.clone(), Err("HTTP 500".into())));
        handle(&mut h, Ev::GotBytes(path.clone(), reply()));
        assert!(h.shell.bytes(&path).is_none());
        assert!(h.shell.get_error(&path).is_none(), "an old error closes the next peek");
        h.peeks.push(host::PeekWait::Image { url: "/w/a.png".into(), path: path.clone() });
        handle(&mut h, Ev::GotBytes(path.clone(), reply()));
        assert!(h.shell.bytes(&path).is_some());
    }

    #[cfg(feature = "editor")]
    #[test]
    fn the_bytes_of_a_closed_file_do_not_stay_in_the_shell() {
        let mut h = Host::new();
        let path = "/api/file/raw?path=a%20b.png".to_owned();
        let reply = || Ok(marionette_client::Bytes { kind: "image/png".into(), data: vec![1, 2, 3].into() });
        handle(&mut h, Ev::GotBytes(path.clone(), reply()));
        assert!(h.shell.bytes(&path).is_none());
        h.editor.docs.insert("a b.png".into(), Default::default());
        handle(&mut h, Ev::GotBytes(path.clone(), reply()));
        assert!(h.shell.bytes(&path).is_some());
    }
}
