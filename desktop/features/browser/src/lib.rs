//! The Browser card (React `components/BrowserPane.tsx`, the desktop `<webview>` branch).
//!
//! The card has a tab strip (titles, the active tab, close, New Tab), a navigation row (Back,
//! Forward, Reload, the URL field, Pop out, and Open in system browser on a Google sign-in page),
//! and the page of the active tab. Each page is a tab of the one web engine of the app
//! (`marionette_web::Web`). A URL from another card (`shell::BROWSER_URL`, React
//! `harness-open-url`) opens in a new tab.
//!
//! The tab list is UI state in `shell.local`. A tab gets its engine tab when it first shows, so a
//! tab that the user never opens loads nothing. React loads each `<webview>` at once; the visible
//! result is the same. Without an engine the page is an empty box.
//!
//! Each session has its own tabs (owner request, not in React). The state keys carry the id of
//! the session, and a switch shows the tabs of the other session. The pages of a session that
//! does not show stay open, so they are as the user left them. Only the last [`KEEP`] sessions
//! keep open pages: an older one loads its pages again when it shows. All pages share the sign-ins.
//!
//! The agent browser bridge of the app (`apps/desktop/src/agent_browser.rs`, Electron
//! `setBrowserContext` and `onActivateBrowserTab`) reads the tabs with [`agent_tabs`] and shows a
//! tab with [`agent_activate`].
//!
//! Pop out: React opens an always-on-top window (`popoutBrowser`). The card records the call
//! (`BRIDGE_CALLS`) and sends `POST /bridge/desktop/browser.popout {url}`. The app opens the
//! window (`apps/desktop/src/popout.rs`).
//!
//! Google sign-in: the Globe button (Open in system browser) shows on a Google sign-in page, and
//! a banner at the foot of the page shows on the Google page that refuses the embedded browser
//! (React `isGoogleSigninReject`), as in React.

use marionette_ui::shell::BROWSER_URL;
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use marionette_web::{Web, WebHost};
use rune::{Anim, Color, Curve, Easing, El, Icon, LoopSpec, TextEdit, TextStyle, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

mod prompts;
mod url;

pub use url::{DEFAULT_URL, display_title, hostname, normalize};

/// The board tab of this card.
pub const TAB: &str = "browser";
/// The card reads no `GET` path.
pub const WANTS: &[&str] = &[];
pub const POLL_MS: u64 = 0;
pub const IDLE_POLL_MS: u64 = 0;

/// The sessions that keep open pages.
const KEEP: usize = 6;

// `shell.local` keys. `TABS`, `ACTIVE` and `NEXT` are of one session (`key`).

/// The tabs: `[{"id", "url", "title", "engine"}]` (`engine` is the engine tab id or null).
const TABS: &str = "browser.tabs";
/// The id of the active tab (`activeTabId`).
const ACTIVE: &str = "browser.active";
/// The next tab id.
const NEXT: &str = "browser.next";
/// The URL field text while the user edits it (`draft`).
const DRAFT: &str = "browser.url";
/// Does the field show the draft (`editing`)? Else it shows the URL of the active tab.
const EDITING: &str = "browser.editing";
/// The sessions with open pages, the shown one last.
const RECENT: &str = "browser.recent";
/// The session that the app made from the new chat ([`session_made`]).
const MADE: &str = "browser.made";
/// Is the URL field focused (`focus:border-accent2`)?
const FOCUS: &str = "browser.url_focus";
/// The calls of the desktop bridge, oldest first: `[["popoutBrowser" | "openExternal", url]]`.
/// A parity state reads them, as `window.__refBridgeCalls` on the React side.
pub const BRIDGE_CALLS: &str = "browser.bridge";

/// The host of the Browser card: the shell and the shared web engine.
pub trait BrowserHost: ShellHost + WebHost {}
impl<T: ShellHost + WebHost> BrowserHost for T {}

// Sizes of `BrowserPane.tsx`.

/// `text-ui-11`.
const TEXT: f32 = 11.0;
/// `<X size={10}>` in a tab, `<Plus size={12}>` and the nav icons.
const CLOSE_ICON: f32 = 10.0;
const NAV_ICON: f32 = 12.0;
/// `max-w-[140px] min-w-[80px]` of a tab.
const TAB_MIN: f32 = 80.0;
const TAB_MAX: f32 = 140.0;
/// `border-t-2` of a tab.
const TAB_TOP: f32 = 2.0;
/// The page background (`style={{ backgroundColor: "#0f1113" }}`).
const PAGE_BG: &str = "#0f1113";

// One tab of the strip.

#[derive(Clone, Debug, PartialEq)]
struct Tab {
    id: u64,
    url: String,
    title: String,
    engine: Option<u64>,
    /// The tab whose page opened this one.
    opener: Option<u64>,
}

impl Tab {
    fn new(id: u64, url: &str) -> Tab {
        Tab { id, url: url.to_owned(), title: "New Tab".into(), engine: None, opener: None }
    }

    fn json(&self) -> Value {
        json!({ "id": self.id, "url": self.url, "title": self.title, "engine": self.engine, "opener": self.opener })
    }

    fn parse(v: &Value) -> Option<Tab> {
        Some(Tab {
            id: v.get("id")?.as_u64()?,
            url: v.get("url").and_then(Value::as_str).unwrap_or(DEFAULT_URL).to_owned(),
            title: v.get("title").and_then(Value::as_str).unwrap_or("New Tab").to_owned(),
            engine: v.get("engine").and_then(Value::as_u64),
            opener: v.get("opener").and_then(Value::as_u64),
        })
    }
}

/// What the strip and the nav row show for a tab: the engine state over the stored state.
struct Live {
    url: String,
    title: String,
    loading: bool,
    can_back: bool,
    can_fwd: bool,
}

fn live<S: BrowserHost>(s: &S, t: &Tab) -> Live {
    let own = Web::shown_url(&t.url);
    let Some(e) = t.engine.and_then(|id| s.web().tab(id)) else {
        // React gives a tab from `harness-open-url` `loading: true` until its page stops.
        return Live { url: own.to_owned(), title: t.title.clone(), loading: false, can_back: false, can_fwd: false };
    };
    let url = if e.url.is_empty() { own } else { Web::shown_url(&e.url) }.to_owned();
    // A failed load ends the load: the engine keeps `loading` and sets `load_error`, where
    // Electron sends `did-stop-loading`.
    let loading = e.loading && e.load_error.is_none();
    // React sets the title on `did-stop-loading`: `getTitle()`, which is the URL for display
    // when the page has no title (a failed load too). The engine names such a page `New tab`.
    // While a page loads, the tab keeps the title of the last stop (`sync` stores it).
    let title = if loading {
        t.title.clone()
    } else if e.load_error.is_some() || e.title.is_empty() || e.title == "New tab" || e.title == url {
        url::title_for_display(&url)
    } else {
        e.title.clone()
    };
    Live { url, title, loading, can_back: e.can_go_back, can_fwd: e.can_go_forward }
}

/// The session of the card. Empty while a new chat has no session yet.
fn owner<S: ShellHost>(s: &S) -> String {
    s.shell().active.clone().unwrap_or_default()
}

/// The `shell.local` key `name` of session `owner`.
fn key(name: &str, owner: &str) -> String {
    if owner.is_empty() { name.to_owned() } else { format!("{name}@{owner}") }
}

/// The sessions that have tabs.
fn owners<S: ShellHost>(s: &S) -> Vec<String> {
    let of = |k: &str| k.strip_prefix(TABS).and_then(|k| if k.is_empty() { Some("") } else { k.strip_prefix('@') }).map(str::to_owned);
    s.shell().local.iter().filter(|(_, v)| !v.is_null()).filter_map(|(k, _)| of(k)).collect()
}

/// The stored tabs of session `owner`.
fn stored<S: ShellHost>(s: &S, owner: &str) -> Vec<Tab> {
    s.shell().local(&key(TABS, owner)).and_then(Value::as_array).map(|a| a.iter().filter_map(Tab::parse).collect()).unwrap_or_default()
}

fn tabs<S: ShellHost>(s: &S) -> Vec<Tab> {
    let list = stored(s, &owner(s));
    if list.is_empty() { vec![Tab::new(0, DEFAULT_URL)] } else { list }
}

fn active_id<S: ShellHost>(s: &S, list: &[Tab]) -> u64 {
    let id = s.shell().local(&key(ACTIVE, &owner(s))).and_then(Value::as_u64);
    id.filter(|id| list.iter().any(|t| t.id == *id)).unwrap_or(list[0].id)
}

fn next_id<S: ShellHost>(s: &mut S, list: &[Tab]) -> u64 {
    let stored = s.shell().local(&key(NEXT, &owner(s))).and_then(Value::as_u64).unwrap_or(0);
    let id = stored.max(list.iter().map(|t| t.id + 1).max().unwrap_or(0));
    s.act(Action::Local(key(NEXT, &owner(s)), json!(id + 1)));
    id
}

fn store<S: ShellHost>(s: &mut S, list: &[Tab], active: u64) {
    let owner = owner(s);
    s.act(Action::Local(key(TABS, &owner), Value::Array(list.iter().map(Tab::json).collect())));
    s.act(Action::Local(key(ACTIVE, &owner), json!(active)));
}

/// The active tab and its live state.
fn current<S: BrowserHost>(s: &S) -> (Tab, Live) {
    let list = tabs(s);
    let id = active_id(s, &list);
    let t = list.into_iter().find(|t| t.id == id).expect("active_id is in the list");
    let l = live(s, &t);
    (t, l)
}

// Actions.

/// `openInNewTab(url)`: a new tab after the others, active.
fn open_in_new_tab<S: BrowserHost>(s: &mut S, url: &str) {
    add_tab(s, Tab::new(0, url), true);
}

/// `tab` after the others, with an id of its own. `active`: it becomes the active tab, else the
/// active tab stays.
fn add_tab<S: BrowserHost>(s: &mut S, tab: Tab, active: bool) {
    let mut list = tabs(s);
    let keep = active_id(s, &list);
    let id = next_id(s, &list);
    list.push(Tab { id, ..tab });
    store(s, &list, if active { id } else { keep });
}

/// A page of the card asked for a new window (`window.open`, `target=_blank`, Cmd+click): it
/// opens as a tab of the card. Electron opens a pop-out window there (`setWindowOpenHandler`).
/// A Cmd+click tab opens behind the active tab.
fn take_popups<S: BrowserHost>(s: &mut S) -> bool {
    let list = tabs(s);
    let popups = s.web_mut().take_popups(|opener| list.iter().any(|t| t.engine == Some(opener)));
    for p in &popups {
        let opener = list.iter().find(|t| t.engine == Some(p.opener)).map(|t| t.id);
        if p.url.is_empty() {
            opener.into_iter().for_each(|id| activate(s, id));
            continue;
        }
        // The pop-up waits in the engine for its tab, also when another tab comes to the front now.
        let engine = if p.background { None } else { s.web_mut().open_tab(&p.url) };
        add_tab(s, Tab { opener, engine, ..Tab::new(0, &p.url) }, !p.background);
    }
    !popups.is_empty()
}

/// A page that closed itself takes its tab with it, and the page that opened it shows again.
fn take_closed<S: BrowserHost>(s: &mut S) -> bool {
    let list = tabs(s);
    let gone: Vec<Tab> = list.iter().filter(|t| t.engine.is_some_and(|e| s.web_mut().take_closed(e))).cloned().collect();
    gone.iter().for_each(|t| page_closed(s, t));
    !gone.is_empty()
}

fn page_closed<S: BrowserHost>(s: &mut S, t: &Tab) {
    let shown = active_id(s, &tabs(s)) == t.id;
    close_tab(s, t.id);
    let list = tabs(s);
    if let Some(opener) = t.opener.filter(|o| shown && list.iter().any(|t| t.id == *o)) {
        store(s, &list, opener);
    }
}

/// A page menu belongs to the shown tab: a tab that the user left gets no pick (a native menu
/// closes before a tab switch).
/// A right-click with no rows (Electron shows no menu there) is answered at once too.
/// (See also [`focus_new_menu`].)
fn close_hidden_menus<S: BrowserHost>(s: &mut S, list: &[Tab], active: u64) {
    for t in list {
        if let Some(engine) = t.engine
            && let Some(m) = s.web().context_menu(engine)
            && (t.id != active || prompts::menu_items(m).is_empty())
        {
            s.web_mut().answer_menu(engine, None);
        }
    }
}

/// `newTab()`: a tab at `DEFAULT_URL`, active.
fn new_tab<S: BrowserHost>(s: &mut S) {
    open_in_new_tab(s, DEFAULT_URL);
}

/// `closeTab(id)`: the next tab (else the one before) becomes active, and the last tab gives a
/// new tab at `DEFAULT_URL`.
fn close_tab<S: BrowserHost>(s: &mut S, id: u64) {
    let list = tabs(s);
    let active = active_id(s, &list);
    let Some(idx) = list.iter().position(|t| t.id == id) else { return };
    if let Some(engine) = list[idx].engine {
        s.web_mut().close_tab(engine);
    }
    let mut rest = list.clone();
    rest.remove(idx);
    if rest.is_empty() {
        let fresh = next_id(s, &list);
        store(s, &[Tab::new(fresh, DEFAULT_URL)], fresh);
        return;
    }
    let next = if active == id { list.get(idx + 1).or_else(|| list.get(idx.wrapping_sub(1))).map_or(rest[0].id, |t| t.id) } else { active };
    store(s, &rest, next);
}

/// Cmd+W in the card (`classifyCloseTabTarget`): the active tab, or the card when it has one tab.
fn close_shortcut<S: BrowserHost>(s: &mut S) {
    let list = tabs(s);
    if list.len() > 1 {
        let id = active_id(s, &list);
        close_tab(s, id);
    } else {
        s.act(Action::Board(marionette_ui::BoardOp::Remove(TAB.into())));
    }
}

fn activate<S: BrowserHost>(s: &mut S, id: u64) {
    s.act(Action::Local(key(ACTIVE, &owner(s)), json!(id)));
}

/// `go(raw)`: the active tab loads the normalized URL.
fn go<S: BrowserHost>(s: &mut S, raw: &str) {
    let mut list = tabs(s);
    let id = active_id(s, &list);
    let (_, l) = current(s);
    let next = normalize(raw, &l.url);
    let Some(t) = list.iter_mut().find(|t| t.id == id) else { return };
    t.url = next.clone();
    if let Some(engine) = t.engine
        && let Some(h) = s.web_mut().host_mut()
    {
        h.navigate(engine, &next);
    }
    store(s, &list, id);
}

/// Runs a call on the engine tab of the active tab.
fn on_engine<S: BrowserHost>(s: &mut S, f: impl FnOnce(&mut marionette_web::BrowserHost, u64)) {
    let (t, _) = current(s);
    if let (Some(engine), Some(h)) = (t.engine, s.web_mut().host_mut()) {
        f(h, engine);
    }
}

/// One tab of the card for the agent bridge (the Electron browser context).
#[derive(Clone, Debug, PartialEq)]
pub struct AgentTab {
    /// The card id of the tab (the agent `tab_id`).
    pub id: u64,
    /// The engine tab, once the tab shows.
    pub engine: Option<u64>,
    pub active: bool,
    pub url: String,
    pub title: String,
    pub loading: bool,
}

/// The tabs of the card, in strip order. Empty when the card does not show.
pub fn agent_tabs<S: BrowserHost>(s: &S) -> Vec<AgentTab> {
    if !s.shell().board.shows(TAB) {
        return Vec::new();
    }
    let list = tabs(s);
    let active = active_id(s, &list);
    list.iter()
        .map(|t| {
            let l = live(s, t);
            AgentTab { id: t.id, engine: t.engine, active: t.id == active, url: l.url, title: l.title, loading: l.loading }
        })
        .collect()
}

/// Makes `id` the active tab (`onActivateBrowserTab`). False when the card has no such tab.
pub fn agent_activate<S: BrowserHost>(s: &mut S, id: u64) -> bool {
    if !s.shell().board.shows(TAB) || !tabs(s).iter().any(|t| t.id == id) {
        return false;
    }
    activate(s, id);
    true
}

/// `harnessIPC.popoutBrowser(url)` / `openExternal(url)`.
fn bridge<S: BrowserHost>(s: &mut S, call: &str, url: String) {
    let mut calls = s.shell().local(BRIDGE_CALLS).and_then(Value::as_array).cloned().unwrap_or_default();
    calls.push(json!([call, url]));
    s.act(Action::Local(BRIDGE_CALLS.into(), Value::Array(calls)));
    if call == "popoutBrowser" {
        s.act(Action::PostOnly { path: "/bridge/desktop/browser.popout".into(), body: json!({ "url": url }) });
    } else {
        s.act(Action::OpenUrl(url));
    }
}

/// React `looksLikeGoogleAuth(url)`: the Globe button shows on a Google sign-in page.
fn looks_like_google_auth(u: &str) -> bool {
    let Some(host) = hostname(u) else { return false };
    let path = u.split_once("://").map_or("", |(_, r)| r).split_once('/').map_or("", |(_, p)| p).split(['?', '#']).next().unwrap_or("").to_ascii_lowercase();
    host == "accounts.google.com" || host == "accounts.youtube.com" || (host.ends_with(".google.com") && path.contains("oauth"))
}

/// React `isGoogleSigninReject(url)`: the Google page that refuses the embedded browser ("This
/// browser or app may not be secure"). React reads the host with `endsWith("google.com")`.
fn is_google_signin_reject(u: &str) -> bool {
    let Some(host) = hostname(u) else { return false };
    if !host.to_ascii_lowercase().ends_with("google.com") {
        return false;
    }
    // `pathname + search`: the URL after the host, without the fragment.
    let rest = u.split_once("://").map_or("", |(_, r)| r);
    let tail = rest.find(['/', '?']).map_or("", |i| &rest[i..]).split('#').next().unwrap_or("").to_ascii_lowercase();
    tail.contains("/signin/rejected") || tail.contains("deniedsigninrejected") || tail.contains("disallowed_useragent")
}

/// The banner over the foot of the page: `absolute bottom-0 inset-x-0 bg-panel/95 border-t
/// border-edge px-3 py-2 text-ui-11 text-txt z-10 flex items-center gap-3`.
fn reject_banner<S: BrowserHost>() -> El {
    let c = colors();
    let button = row()
        .key("browser-reject-open")
        .role("button")
        .label("Open in system browser")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .shrink_by(0.0)
        // `px-2 py-1 rounded-md bg-accent/20 border border-accent text-accent
        // hover:bg-accent/30 transition`.
        .px(rem(0.5))
        .py(rem(0.25))
        .radius(radius())
        .fill(c.accent.alpha(0.2))
        .hover_fill(c.accent.alpha(0.3))
        .hover_motion(fade(), fade())
        .border(1.0, c.accent)
        .border_layout()
        .on_press(|s: &mut S, _tx: &mut Tx| bridge(s, "openExternal", "https://accounts.google.com/".into()))
        .child(text("Open in system browser").key("browser-reject-open-text").font(ui(400.0)).color(c.accent).single_line());
    row()
        .key("browser-reject")
        .pin(Some(0.0), None, Some(0.0), Some(0.0))
        .items_center()
        .gap(rem(0.75))
        .px(rem(0.75))
        .py(rem(0.5))
        .fill(c.panel.alpha(0.95))
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge)
        .border_layout()
        .child(
            text("Google blocked the embedded browser for sign-in. Finish signing in with your system browser, then come back.")
                .key("browser-reject-text")
                .font(ui(400.0))
                .color(c.muted)
                .wrap()
                .grow(1.0)
                .min_w(0.0),
        )
        .child(button)
}

/// The `shell.local` keys of one session, and those of the card. A closed card clears them.
const SESSION_KEYS: [&str; 3] = [TABS, ACTIVE, NEXT];
const CARD_KEYS: [&str; 6] = [DRAFT, EDITING, FOCUS, MENU_FOCUS, RECENT, MADE];

/// Ends the pages of session `owner`. Its tabs stay, each with the address that it showed.
fn close_pages<S: BrowserHost>(s: &mut S, owner: &str) {
    let mut list = stored(s, owner);
    if list.is_empty() {
        return;
    }
    for t in &mut list {
        t.url = live(s, t).url;
        if let Some(engine) = t.engine.take() {
            s.web_mut().close_tab(engine);
        }
    }
    s.act(Action::Local(key(TABS, owner), Value::Array(list.iter().map(Tab::json).collect())));
}

/// The app made session `id` from the new chat that shows: that session gets the tabs of the chat.
pub fn session_made<S: ShellHost>(s: &mut S, id: &str) {
    if s.shell().board.shows(TAB) {
        s.act(Action::Local(MADE.into(), json!(id)));
    }
}

/// Runs when another session shows.
fn session_changed<S: BrowserHost>(s: &mut S) -> bool {
    let now = owner(s);
    let mut recent: Vec<String> = s.shell().local(RECENT).and_then(Value::as_array).map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_owned)).collect()).unwrap_or_default();
    if recent.last() == Some(&now) {
        return false;
    }
    let made = s.shell().local(MADE).is_some_and(|m| *m == json!(now));
    s.act(Action::Local(MADE.into(), Value::Null));
    let first = stored(s, "");
    if !made && !now.is_empty() && matches!(first.as_slice(), [only] if live(s, only).url == DEFAULT_URL) {
        // Nobody used the page of the new chat, for example at the start of the app.
        close_pages(s, "");
        SESSION_KEYS.iter().for_each(|name| s.act(Action::Local((*name).into(), Value::Null)));
        recent.retain(|r| !r.is_empty());
    }
    if made && !first.is_empty() && stored(s, &now).is_empty() {
        for name in SESSION_KEYS {
            let v = s.shell().local(name).cloned().unwrap_or(Value::Null);
            s.act(Action::Local(name.into(), Value::Null));
            s.act(Action::Local(key(name, &now), v));
        }
        recent.retain(|r| !r.is_empty());
    }
    recent.retain(|r| *r != now);
    recent.push(now);
    while recent.len() > KEEP {
        let old = recent.remove(0);
        close_pages(s, &old);
    }
    s.act(Action::Local(RECENT.into(), json!(recent)));
    // The URL field is one field for all sessions.
    s.act(Action::Local(EDITING.into(), json!(false)));
    true
}

/// React unmounts `BrowserPane` when the card closes (`RightPane.tsx`): each `<webview>` ends and
/// the next mount starts with one tab. This closes each engine tab and clears the card state.
fn teardown<S: BrowserHost>(s: &mut S) -> bool {
    // Hidden panels keep their cards, and React keeps the pane mounted.
    if s.shell().board.columns.iter().flatten().any(|t| t == TAB) {
        return false;
    }
    // `Action::Local(key, Null)` stores `Null`: a cleared card has `Null` here.
    let owners = owners(s);
    if owners.is_empty() && CARD_KEYS.iter().all(|k| s.shell().local(k).is_none_or(Value::is_null)) {
        return false;
    }
    for owner in owners {
        for engine in stored(s, &owner).into_iter().filter_map(|t| t.engine) {
            s.web_mut().close_tab(engine);
        }
        for name in SESSION_KEYS {
            s.act(Action::Local(key(name, &owner), Value::Null));
        }
    }
    for key in CARD_KEYS {
        s.act(Action::Local(key.into(), Value::Null));
    }
    true
}

/// Runs in each app poll. While the card shows, it opens a waiting URL in a new tab and gives the
/// active tab its engine tab. After the card closes, it ends the tabs of the card (`teardown`).
pub fn sync<S: BrowserHost>(s: &mut S, tx: &mut Tx) -> bool {
    if !s.shell().board.shows(TAB) {
        return teardown(s);
    }
    let mut changed = session_changed(s);
    if let Some(url) = s.shell().local(BROWSER_URL).and_then(Value::as_str).map(str::to_owned) {
        // `Null` clears the waiting URL (`__pmPendingBrowserUrl = null`).
        s.act(Action::Local(BROWSER_URL.into(), Value::Null));
        open_in_new_tab(s, &url);
        changed = true;
    }
    if !s.web().ready() {
        return changed;
    }
    changed |= take_popups(s);
    changed |= take_closed(s);
    changed |= dialog_to_front(s);
    let mut list = tabs(s);
    let id = active_id(s, &list);
    close_hidden_menus(s, &list, id);
    changed |= focus_new_menu(s, &list, id, tx);
    let mut dirty = false;
    // `did-stop-loading` stores `getTitle()` on the tab, so a later load shows it.
    for t in list.iter_mut() {
        let l = live(s, t);
        if t.engine.is_some() && !l.loading && l.title != t.title {
            t.title = l.title;
            dirty = true;
        }
    }
    if let Some(t) = list.iter_mut().find(|t| t.id == id)
        && t.engine.is_none()
    {
        let url = t.url.clone();
        t.engine = s.web_mut().open_tab(&url);
        dirty = true;
    }
    if dirty {
        store(s, &list, id);
    }
    // A page of a hidden session keeps its question until the user is there again.
    let asking: Vec<u64> = owners(s).iter().flat_map(|o| stored(s, o)).filter_map(|t| t.engine).collect();
    s.web_mut().set_prompt_tabs(asking);
    changed || dirty
}

/// The id of the page menu that last got the keyboard (`MENU_FOCUS`).
const MENU_FOCUS: &str = "browser.menu_focus";

/// Should the card give the keyboard to the page menu `menu` (engine tab, menu id: an open menu
/// with rows)? Yes once for each menu: `focused` is the menu that last got it.
fn takes_focus(menu: Option<(u64, u64)>, focused: Option<(u64, u64)>) -> bool {
    menu.is_some() && menu != focused
}

/// A native menu takes the keyboard when it opens, so Escape closes it. The page keeps the
/// keyboard after a right-click, so the card moves the focus to the first row of a new menu.
fn focus_new_menu<S: BrowserHost>(s: &mut S, list: &[Tab], active: u64, tx: &mut Tx) -> bool {
    let menu = list
        .iter()
        .find(|t| t.id == active)
        .and_then(|t| t.engine)
        .and_then(|e| s.web().context_menu(e).filter(|m| !prompts::menu_items(m).is_empty()).map(|m| (e, m.id)));
    let focused = s.shell().local(MENU_FOCUS).and_then(|v| Some((v.get(0)?.as_u64()?, v.get(1)?.as_u64()?)));
    if !takes_focus(menu, focused) {
        return false;
    }
    tx.focus(prompts::FIRST_ROW, false);
    s.act(Action::Local(MENU_FOCUS.into(), json!(menu)));
    true
}

/// The page dialog or the page menu of engine tab `tab`, and its permission request, over a box
/// with the key `browser-body` that holds the page `browser-page`. For the pop-out window.
pub fn over_page<S: BrowserHost>(s: &S, tab: u64) -> Vec<El> {
    let over = prompts::dialog::<S>(s, tab).or_else(|| prompts::menu::<S>(s, tab));
    prompts::permission::<S>(s, tab).into_iter().chain(over).collect()
}

/// Escape and Enter for [`over_page`].
pub fn over_page_key<S: BrowserHost>(s: &mut S, tab: u64, ev: &rune::KeyEvent, tx: &mut Tx) -> bool {
    prompts::on_key(s, tab, ev, tx)
}

/// Runs in each poll of a window that draws [`over_page`]: a menu with no rows closes, and a new
/// menu gets the keyboard.
pub fn over_page_sync<S: BrowserHost>(s: &mut S, tab: u64, tx: &mut Tx) -> bool {
    let list = [Tab { engine: Some(tab), ..Tab::new(tab, "") }];
    close_hidden_menus(s, &list, tab);
    focus_new_menu(s, &list, tab, tx)
}

/// The first tab that is not the shown one and has an open `alert` or `confirm`.
fn dialog_tab(list: &[Tab], active: u64, has_dialog: impl Fn(u64) -> bool) -> Option<u64> {
    if list.iter().any(|t| t.id == active && t.engine.is_some_and(&has_dialog)) {
        return None;
    }
    list.iter().find(|t| t.id != active && t.engine.is_some_and(&has_dialog)).map(|t| t.id)
}

/// Electron shows the box of a page dialog at once, whatever tab the page is in. The card shows
/// the dialog over its page, so a tab with a dialog comes to the front.
fn dialog_to_front<S: BrowserHost>(s: &mut S) -> bool {
    let list = tabs(s);
    let active = active_id(s, &list);
    let Some(id) = dialog_tab(&list, active, |e| s.web().dialog(e).is_some()) else { return false };
    activate(s, id);
    true
}

// The view.

/// `transition`: `duration-fast` with the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// `rounded-md`.
fn radius() -> f32 {
    rem(0.375)
}

/// `text-ui-11` at a weight, with the line (1.5) and letter spacing (0.0040625 rem) of the body.
fn ui(weight: f32) -> TextStyle {
    tokens::ui(TEXT, weight).lh(TEXT * 1.5).tracking(rem(0.0040625))
}

/// The card body.
pub fn view<S: BrowserHost>(s: &S) -> El {
    let list = tabs(s);
    let active = active_id(s, &list);
    let shown = list.iter().find(|t| t.id == active).expect("active_id is in the list");
    // A failed load shows the empty page (the React `<webview>` draws no error page).
    let failed = shown.engine.and_then(|id| s.web().tab(id)).is_some_and(|e| e.load_error.is_some());
    let page = match shown.engine {
        Some(engine) if !failed => s.web().surface::<S>("browser-page", engine),
        _ => el().key("browser-page").grow(1.0).w_full().h_full().min_w(0.0).min_h(0.0),
    };
    let body = col()
        .key("browser-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .clip_x()
        .clip_y()
        .fill(tokens::hex(PAGE_BG))
        .child(page);
    let body = if is_google_signin_reject(&live(s, shown).url) { body.child(reject_banner::<S>()) } else { body };
    let body = body.children(shown.engine.and_then(|e| prompts::permission::<S>(s, e)));
    // The page dialog, else the page menu, over the page (Electron draws them natively).
    let over = shown.engine.and_then(|e| prompts::dialog::<S>(s, e).or_else(|| prompts::menu::<S>(s, e)));
    let body = body.children(over);
    let engine = shown.engine;
    col()
        .key("browser-card")
        .role("group")
        .label("Browser")
        .w_full()
        .h_full()
        .min_h(0.0)
        .grow(1.0)
        // Cmd+W with focus in the card (`classifyCloseTabTarget`): with more than one tab,
        // `harness-close-browser-tab` closes the active tab. With one tab, the card closes
        // (`harness-close-right-card`), and `sync` then ends its tabs.
        .on_key(move |s: &mut S, ev: &rune::KeyEvent, _tx: &mut Tx| {
            if let Some(e) = engine
                && prompts::on_key(s, e, ev, _tx)
            {
                return true;
            }
            if !ev.is_command('w') || ev.mods.shift {
                return false;
            }
            close_shortcut(s);
            true
        })
        .child(strip(s, &list, active))
        .child(nav(s))
        .child(body)
}

/// The tab strip: `flex items-center gap-1 px-2 pt-1.5 border-b border-[var(--shell-panel-border)]`.
fn strip<S: BrowserHost>(s: &S, list: &[Tab], active: u64) -> El {
    let c = colors();
    let plus = el()
        .key("browser-new-tab")
        .role("button")
        .label("New Tab")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .shrink_by(0.0)
        .padding(rem(0.375))
        .radius(radius())
        .hover_fill(c.panel2)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(|s: &mut S, _tx: &mut Tx| new_tab(s))
        .child(icon(&PLUS, NAV_ICON).key("icon").color(c.muted).group_color(c.txt));
    row()
        .key("browser-strip")
        .w_full()
        .shrink_by(0.0)
        .items_center()
        .gap(rem(0.25))
        .px(rem(0.5))
        .pt(rem(0.375))
        .border_sides([0.0, 0.0, 1.0, 0.0], marionette_ui::tokens::panel_border())
        .border_layout()
        .scroll_x()
        .children(list.iter().map(|t| tab_el(s, t, t.id == active)))
        .child(plus)
}

/// One tab: `group relative flex items-center px-3 py-1 rounded-t-md text-ui-11 font-medium
/// max-w-[140px] min-w-[80px] shrink-0 border-t-2`. The active tab has `bg-panel2 text-txt
/// border-x border-b border-x-edge border-b-panel2 border-t-accent -mb-[1px]`; the others have
/// `bg-panel text-muted border-transparent hover:bg-panel2/50 hover:text-txt`.
fn tab_el<S: BrowserHost>(s: &S, t: &Tab, active: bool) -> El {
    let c = colors();
    let l = live(s, t);
    let title = display_title(&l.title, &l.url);
    let id = t.id;
    let r = radius();
    let px = rem(0.75);
    let py = rem(0.25);
    let label = text(title.clone())
        .key("title")
        .font(ui(500.0))
        .color(if active { c.txt } else { c.muted })
        .group_color(c.txt)
        .nowrap()
        .truncate();
    // `truncate flex-1 pr-3`.
    let span = el().key("browser-tab-title").grow(1.0).min_w(0.0).pr(px).child(label);
    // `absolute right-1.5 top-1/2 -translate-y-1/2 p-0.5 rounded-md hover:bg-panel2 hover:text-txt`.
    let pad = rem(0.125);
    let close_size = CLOSE_ICON + 2.0 * pad;
    let bottom = if active { 1.0 } else { 0.0 };
    let inner_h = TEXT * 1.5 + 2.0 * py;
    let close_top = TAB_TOP + (inner_h - close_size) / 2.0;
    let side = if active { 1.0 } else { 0.0 };
    let mut close = el()
        .key("browser-tab-close")
        .role("button")
        .label(format!("Close {title}"))
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .pin(None, Some(close_top), Some(rem(0.375) + side), None)
        .padding(pad)
        .radius(r)
        .hover_fill(c.panel2)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| close_tab(s, id))
        .child(icon(&X, CLOSE_ICON).key("icon").color(if active { c.muted } else { c.faint }).group_color(c.txt));
    if !active {
        // `opacity-0 group-hover:opacity-100`.
        close = close.group_opacity(0.0, 1.0);
    }
    let mut out = row()
        .key(format!("browser-tab-{id}"))
        .role("tab")
        .label(title)
        .checked(active)
        .cursor(rune::Cursor::Pointer)
        .shrink_by(0.0)
        .min_w(TAB_MIN)
        .max_w(TAB_MAX)
        .items_center()
        .pt(TAB_TOP + py)
        .pb(py + bottom)
        .px(px + side)
        .corners([r, r, 0.0, 0.0])
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| activate(s, id));
    if active {
        // The accent top border, then the face inside it with the edge sides.
        let face = el()
            .key("browser-tab-face")
            .pin(Some(0.0), Some(TAB_TOP), Some(0.0), Some(0.0))
            .corners([r - 1.0, r - 1.0, 0.0, 0.0])
            .fill(c.panel2)
            .border_sides([0.0, 1.0, 0.0, 1.0], c.edge);
        out = out.fill(c.accent).mb(-1.0).child(face);
    } else {
        out = out.fill(c.panel).hover_fill(blend(c.panel2.alpha(0.5)));
    }
    out.child(span).child(close)
}

/// `bg-panel2/50` over the card (`--shell-panel`).
fn blend(top: Color) -> Color {
    let under = colors().shell_panel;
    let a = top.a;
    Color { r: top.r * a + under.r * (1.0 - a), g: top.g * a + under.g * (1.0 - a), b: top.b * a + under.b * (1.0 - a), a: 1.0 }
}

/// The navigation row: `flex items-center gap-1 px-2 py-1.5 border-b border-edge bg-panel`.
fn nav<S: BrowserHost>(s: &S) -> El {
    let c = colors();
    let (_, l) = current(s);
    let reload_icon = {
        let i = icon(&ROTATE_CW, NAV_ICON).key("icon").color(c.muted).group_color(c.txt);
        // `animate-spin` while the page loads.
        if l.loading { i.looping(LoopSpec::rotation(1.0)) } else { i }
    };
    let mut out = row()
        .key("browser-nav")
        .w_full()
        .shrink_by(0.0)
        .items_center()
        .gap(rem(0.25))
        .px(rem(0.5))
        .py(rem(0.375))
        .fill(c.panel)
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge)
        .border_layout()
        .child(nav_btn::<S>("browser-back", "Back", icon(&ARROW_LEFT, NAV_ICON), !l.can_back, |s| on_engine(s, |h, t| h.back(t))))
        .child(nav_btn::<S>("browser-forward", "Forward", icon(&ARROW_RIGHT, NAV_ICON), !l.can_fwd, |s| on_engine(s, |h, t| h.forward(t))))
        .child(nav_btn_el::<S>("browser-reload", "Reload", reload_icon, false, |s| on_engine(s, |h, t| h.reload(t))))
        .child(url_field(s, &l.url))
        .child(nav_btn::<S>(
            "browser-popout",
            "Pop out (always-on-top, persists when you switch tabs)",
            icon(&EXTERNAL_LINK, NAV_ICON),
            false,
            |s| {
                let url = current(s).1.url;
                bridge(s, "popoutBrowser", url);
            },
        ));
    if looks_like_google_auth(&l.url) {
        out = out.child(nav_btn::<S>("browser-system", "Open in system browser (if Google rejects the in-app browser)", icon(&GLOBE, NAV_ICON), false, |s| {
            let url = current(s).1.url;
            bridge(s, "openExternal", url);
        }));
    }
    out
}

fn nav_btn<S: BrowserHost>(key: &'static str, label: &'static str, glyph: El, disabled: bool, f: impl Fn(&mut S) + 'static) -> El {
    let glyph = glyph.key("icon").color(colors().muted).group_color(colors().txt);
    nav_btn_el(key, label, glyph, disabled, f)
}

/// `NavBtn`: `grid place-items-center size-6 shrink-0 rounded-md text-muted hover:text-txt
/// hover:bg-panel2 disabled:opacity-40` (no hover look while disabled).
fn nav_btn_el<S: BrowserHost>(key: &'static str, label: &'static str, glyph: El, disabled: bool, f: impl Fn(&mut S) + 'static) -> El {
    let c = colors();
    let size = rem(1.5);
    let b = el()
        .key(key)
        .role("button")
        .label(label)
        .size(size, size)
        .shrink_by(0.0)
        .center()
        .radius(radius())
        .child(glyph);
    if disabled {
        return b.disabled(true).opacity(0.4);
    }
    b.focusable(true)
        .cursor(rune::Cursor::Pointer)
        .hover_fill(c.panel2)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| f(s))
}

/// The URL field: `flex-1 bg-bg border border-edge rounded-md px-2 h-6 text-ui-11 text-txt
/// focus:border-accent2`. It shows the URL of the active tab until the user edits it.
fn url_field<S: BrowserHost>(s: &S, url: &str) -> El {
    let c = colors();
    let sh = s.shell();
    let editing = sh.local(EDITING).and_then(Value::as_bool).unwrap_or(false);
    let focused = sh.local(FOCUS).and_then(Value::as_bool).unwrap_or(false);
    let edit = if editing { s.field(DRAFT).cloned().unwrap_or_default() } else { TextEdit::new(url) };
    let h = rem(1.5);
    let py = ((h - 2.0 - TEXT * 1.5) / 2.0).max(0.0);
    rune::text_input(&edit, ui(400.0))
        .key("browser-url")
        .label("URL")
        .single_line()
        .spellcheck(false)
        .grow(1.0)
        .min_w(0.0)
        .h(h)
        .px(rem(0.5))
        .py(py)
        .radius(radius())
        .fill(c.bg)
        .border(1.0, if focused { c.accent2 } else { c.edge })
        .border_layout()
        .color(c.txt)
        .caret(c.txt, c.shell_selection)
        .no_focus_ring()
        .on_edit(|s: &mut S| {
            start_edit(s);
            s.field_mut(DRAFT)
        })
        .on_submit(|s: &mut S, _tx: &mut Tx| {
            let draft = s.field(DRAFT).map(|f| f.text.clone()).unwrap_or_default();
            s.act(Action::Local(EDITING.into(), json!(false)));
            go(s, &draft);
        })
        .on_focus_change(|s: &mut S, on: bool, _tx: &mut Tx| {
            s.act(Action::Local(FOCUS.into(), json!(on)));
            if on {
                start_edit(s);
            } else {
                s.act(Action::Local(EDITING.into(), json!(false)));
            }
        })
}

/// `onFocus`: the draft starts as the URL of the active tab.
fn start_edit<S: BrowserHost>(s: &mut S) {
    if s.shell().local(EDITING).and_then(Value::as_bool).unwrap_or(false) {
        return;
    }
    let url = current(s).1.url;
    *s.field_mut(DRAFT) = TextEdit::new(url);
    s.act(Action::Local(EDITING.into(), json!(true)));
}

// Lucide icons, the SVG body copied from `lucide-react`. Stroke width 2 on a 24 view box.

static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};
static PLUS: Icon = Icon {
    name: "lucide-plus",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M12 5v14"/></g>"#,
};
static ARROW_LEFT: Icon = Icon {
    name: "lucide-arrow-left",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 19-7-7 7-7"/><path d="M19 12H5"/></g>"#,
};
static ARROW_RIGHT: Icon = Icon {
    name: "lucide-arrow-right",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></g>"#,
};
static ROTATE_CW: Icon = Icon {
    name: "lucide-rotate-cw",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></g>"#,
};
static EXTERNAL_LINK: Icon = Icon {
    name: "lucide-external-link",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></g>"#,
};
static GLOBE: Icon = Icon {
    name: "lucide-globe",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/></g>"#,
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_reject_banner_reads_the_url_as_react_does() {
        for yes in [
            "https://accounts.google.com/v3/signin/rejected?continue=x",
            "https://accounts.google.com/ServiceLogin?x=deniedsigninrejected",
            "https://accounts.google.com/o/oauth2/auth?error=Disallowed_UserAgent",
            "https://notgoogle.com/signin/rejected",
        ] {
            assert!(is_google_signin_reject(yes), "{yes}");
        }
        for no in ["https://accounts.google.com/signin", "https://example.com/signin/rejected", "https://accounts.google.com/x#/signin/rejected", "about:blank"] {
            assert!(!is_google_signin_reject(no), "{no}");
        }
    }
    use marionette_ui::{BoardOp, Shell};

    /// A host with no engine that applies `Local` and records the other actions.
    #[derive(Default)]
    pub(crate) struct Fake {
        shell: Shell,
        web: Web,
        field: TextEdit,
        pub(crate) acts: Vec<Action>,
    }

    impl ShellHost for Fake {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                other => self.acts.push(other),
            }
        }
        fn field(&self, _: &str) -> Option<&TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut TextEdit {
            &mut self.field
        }
    }

    impl WebHost for Fake {
        fn web(&self) -> &Web {
            &self.web
        }
        fn web_mut(&mut self) -> &mut Web {
            &mut self.web
        }
    }

    fn two_tabs() -> Fake {
        let mut s = Fake::default();
        store(&mut s, &[Tab::new(0, DEFAULT_URL), Tab::new(1, "http://127.0.0.1:5293/")], 1);
        s
    }

    #[test]
    fn cmd_w_closes_the_active_tab_when_there_are_two() {
        let mut s = two_tabs();
        close_shortcut(&mut s);
        assert_eq!(tabs(&s).iter().map(|t| t.id).collect::<Vec<_>>(), vec![0]);
        assert!(s.acts.is_empty());
    }

    #[test]
    fn cmd_w_closes_the_card_on_its_last_tab() {
        let mut s = Fake::default();
        store(&mut s, &[Tab::new(4, "http://127.0.0.1:5293/")], 4);
        close_shortcut(&mut s);
        // The tab stays (no new tab at `DEFAULT_URL`) and the card closes.
        assert_eq!(tabs(&s).iter().map(|t| t.id).collect::<Vec<_>>(), vec![4]);
        assert!(matches!(s.acts.as_slice(), [Action::Board(BoardOp::Remove(t))] if t == TAB));
    }

    #[test]
    fn a_closed_card_clears_its_tabs_once() {
        let mut s = two_tabs();
        // A hidden board keeps the card and its tabs.
        s.shell.board.columns = vec![vec![TAB.into()]];
        s.shell.board.open = false;
        assert!(!teardown(&mut s));
        assert_eq!(tabs(&s).len(), 2);
        s.shell.board.columns.clear();
        assert!(teardown(&mut s));
        assert_eq!(tabs(&s), vec![Tab::new(0, DEFAULT_URL)]);
        assert!(SESSION_KEYS.iter().chain(&CARD_KEYS).all(|k| s.shell.local.get(*k).is_none_or(Value::is_null)));
        // Nothing is left to clear, so the next poll changes nothing.
        assert!(!teardown(&mut s));
    }

    #[test]
    fn each_session_has_its_own_tabs() {
        let mut s = Fake::default();
        s.shell.board.columns = vec![vec![TAB.into()]];
        s.shell.board.open = true;
        let urls = |s: &Fake| tabs(s).into_iter().map(|t| t.url).collect::<Vec<_>>();
        let show = |s: &mut Fake, id: Option<&str>| {
            s.shell.active = id.map(str::to_owned);
            session_changed(s);
        };
        // The tabs of a new chat go to its session.
        show(&mut s, None);
        store(&mut s, &[Tab::new(3, "https://a.example/")], 3);
        session_made(&mut s, "a");
        show(&mut s, Some("a"));
        assert_eq!(urls(&s), ["https://a.example/"]);
        // A look at another session does not take the tabs of the new chat.
        show(&mut s, None);
        store(&mut s, &[Tab::new(5, "https://new.example/")], 5);
        show(&mut s, Some("old"));
        assert_eq!(urls(&s), [DEFAULT_URL]);
        show(&mut s, None);
        assert_eq!(urls(&s), ["https://new.example/"]);
        session_made(&mut s, "made");
        show(&mut s, Some("made"));
        assert_eq!(urls(&s), ["https://new.example/"]);
        // A start page that nobody used ends.
        show(&mut s, None);
        store(&mut s, &[Tab::new(0, DEFAULT_URL)], 0);
        show(&mut s, Some("old"));
        assert!(!owners(&s).contains(&String::new()));
        // Another session starts with its own tab, and the first one keeps its tabs.
        show(&mut s, Some("b"));
        assert_eq!(urls(&s), [DEFAULT_URL]);
        open_in_new_tab(&mut s, "https://b.example/");
        show(&mut s, Some("a"));
        assert_eq!((urls(&s), active_id(&s, &tabs(&s))), (vec!["https://a.example/".to_owned()], 3));
        // Many sessions later its pages are closed, and its tabs are still there.
        s.act(Action::Local(key(TABS, "a"), json!([{"id": 3, "url": "https://a.example/", "engine": 7}])));
        (0..KEEP).for_each(|i| show(&mut s, Some(&format!("s{i}"))));
        show(&mut s, Some("a"));
        assert_eq!((urls(&s), tabs(&s)[0].engine), (vec!["https://a.example/".to_owned()], None));
        // A closed card ends the tabs of every session.
        s.shell.board.columns.clear();
        assert!(teardown(&mut s));
        assert!(owners(&s).is_empty());
    }

    #[test]
    fn a_page_that_closes_itself_shows_its_opener() {
        let mut s = two_tabs();
        add_tab(&mut s, Tab { opener: Some(0), ..Tab::new(0, "https://login.example/") }, true);
        let popup = tabs(&s).pop().unwrap();
        assert_eq!(active_id(&s, &tabs(&s)), popup.id);
        page_closed(&mut s, &popup);
        assert_eq!((tabs(&s).len(), active_id(&s, &tabs(&s))), (2, 0));
    }

    #[test]
    fn the_agent_sees_tabs_only_while_the_card_shows() {
        let mut s = two_tabs();
        assert!(agent_tabs(&s).is_empty());
        assert!(!agent_activate(&mut s, 0));
        s.shell.board.apply(BoardOp::Open(TAB.into()));
        let list = agent_tabs(&s);
        assert_eq!(list.iter().map(|t| (t.id, t.active)).collect::<Vec<_>>(), vec![(0, false), (1, true)]);
        assert_eq!(list[1].url, "http://127.0.0.1:5293/");
        assert!(agent_activate(&mut s, 0));
        assert!(agent_tabs(&s)[0].active);
        assert!(!agent_activate(&mut s, 9));
    }

    #[test]
    fn a_new_menu_takes_the_keyboard_once() {
        assert!(takes_focus(Some((1, 7)), None));
        assert!(takes_focus(Some((1, 8)), Some((1, 7))));
        // The same menu id in another tab is another menu.
        assert!(takes_focus(Some((2, 7)), Some((1, 7))));
        assert!(!takes_focus(Some((1, 7)), Some((1, 7))));
        assert!(!takes_focus(None, Some((1, 7))));
    }

    #[test]
    fn a_background_dialog_brings_its_tab_to_the_front() {
        let mut list = vec![Tab::new(0, DEFAULT_URL), Tab::new(1, DEFAULT_URL), Tab::new(2, DEFAULT_URL)];
        for (t, e) in list.iter_mut().zip([10, 11, 12]) {
            t.engine = Some(e);
        }
        assert_eq!(dialog_tab(&list, 0, |e| e == 12), Some(2));
        // The shown tab's dialog shows already: no switch.
        assert_eq!(dialog_tab(&list, 0, |e| e == 10 || e == 12), None);
        assert_eq!(dialog_tab(&list, 0, |_| false), None);
        list[2].engine = None;
        assert_eq!(dialog_tab(&list, 0, |e| e == 12), None);
    }

    #[test]
    fn a_popup_tab_is_active_unless_it_opens_behind() {
        let mut s = two_tabs();
        add_tab(&mut s, Tab::new(0, "https://a.example/"), false);
        let list = tabs(&s);
        assert_eq!(list.iter().map(|t| t.id).collect::<Vec<_>>(), vec![0, 1, 2]);
        assert_eq!(active_id(&s, &list), 1);
        add_tab(&mut s, Tab::new(0, "https://b.example/"), true);
        let list = tabs(&s);
        assert_eq!(active_id(&s, &list), 3);
        assert_eq!(list[3].url, "https://b.example/");
    }

    #[test]
    fn google_sign_in_pages_get_the_system_browser_button() {
        assert!(looks_like_google_auth("https://accounts.google.com/signin"));
        assert!(looks_like_google_auth("https://www.google.com/o/oauth2/auth"));
        assert!(!looks_like_google_auth("https://www.google.com/search?q=oauth"));
        assert!(!looks_like_google_auth("http://127.0.0.1:5293/"));
    }
}
