//! The pop-out browser window (Electron `openPopoutWindow`, IPC `browser:popout`).
//!
//! The Browser card sends `POST /bridge/desktop/browser.popout {url}`. The app opens a second
//! window of 900 x 700 points, always on top, with the page of `url`. The window has its own
//! engine client (`marionette_web::Web`) on the same engine and profile as the main window, so
//! it shares the sign-ins of the card, as the Electron `persist:browser` partition does.
//!
//! - Only an `http`, `https` or `about:blank` URL opens, as Electron `isAllowedBrowserUrl`.
//! - Cmd+Shift+T (Ctrl+Shift+T off macOS) turns always on top off and on, as Electron does.
//! - The window title follows the page title, as an Electron `BrowserWindow` does.
//! - The page dialogs, the right-click menu and the permission requests are those of the card.
//! - A page that opens a window gets a pop-out of its own (`setWindowOpenHandler`).

use std::cell::{Cell, RefCell};

use marionette_web::{Web, WebHost};
use marionette_ui::shell::BROWSER_URL;
use marionette_ui::{Action, Shell, ShellHost, tokens};
use rune::{AppSpec, Cx, El, KeyEvent, Tx, Waker, WindowHandle, WindowSpec, col, el};
use serde_json::Value;

/// The desktop call of the card (`harnessIPC.popoutBrowser(url)`).
pub const POPOUT: &str = "/bridge/desktop/browser.popout";

/// Electron `backgroundColor` of the pop-out window.
const BACKGROUND: &str = "#0f1113";

thread_local! {
    /// The URL and the handle of each window that `open` asked for, until the window starts.
    static PENDING: RefCell<Vec<(String, WindowHandle)>> = const { RefCell::new(Vec::new()) };
    static NEXT: Cell<u32> = const { Cell::new(1) };
}

struct Popout {
    web: Web,
    url: String,
    tab: Option<u64>,
    handle: Option<WindowHandle>,
    on_top: bool,
    title: String,
    shell: Shell,
    /// The text fields that `ShellHost` asks for. This window has none.
    fields: std::collections::HashMap<String, rune::TextEdit>,
}

impl ShellHost for Popout {
    fn shell(&self) -> &Shell {
        &self.shell
    }
    /// The actions of the page menu: "Open in system browser" and "Open in-app browser".
    fn act(&mut self, action: Action) {
        match action {
            Action::OpenUrl(url) => drop(crate::host::open_url(&url)),
            Action::Local(key, Value::String(url)) if key == BROWSER_URL => open_or_log(&url),
            Action::Local(key, Value::Null) => {
                self.shell.local.remove(&key);
            }
            Action::Local(key, v) => {
                self.shell.local.insert(key, v);
            }
            _ => {}
        }
    }
    fn field(&self, key: &str) -> Option<&rune::TextEdit> {
        self.fields.get(key)
    }
    fn field_mut(&mut self, key: &str) -> &mut rune::TextEdit {
        self.fields.entry(key.to_owned()).or_default()
    }
}

fn open_or_log(url: &str) {
    if let Err(e) = open(url) {
        eprintln!("[browser] pop out: {e}");
    }
}

impl WebHost for Popout {
    fn web(&self) -> &Web {
        &self.web
    }
    fn web_mut(&mut self) -> &mut Web {
        &mut self.web
    }
}

/// Takes the pop-out call of the card. False for another path. In a fixture run the call does
/// nothing, so a parity state never opens a window.
pub fn take_post(path: &str, body: &Value) -> bool {
    if path != POPOUT {
        return false;
    }
    if std::env::var_os("MARIONETTE_FIXTURES").is_none() {
        let url = body.get("url").and_then(Value::as_str).unwrap_or("");
        open_or_log(url);
    }
    true
}

/// Opens a pop-out window at `url` (Electron `openPopoutWindow`).
fn open(url: &str) -> Result<(), String> {
    let url = url.trim();
    let url = if url.is_empty() { "about:blank" } else { url };
    if !allowed(url) {
        return Err("only http(s) or about:blank URLs allowed".into());
    }
    let n = NEXT.with(|c| c.replace(c.get() + 1));
    let spec = AppSpec { setup: Some(setup), poll: Some(poll), ..AppSpec::new("Browser", (900.0, 700.0), init, view) };
    let app = rune::App::new(spec).font_smoothing(rune::FontSmoothing::Off).on_key_capture(on_key_capture);
    let mut window = WindowSpec::from_app(format!("browser-popout-{n}"), app);
    window.options = window.options.always_on_top(true);
    let handle = rune::open_window(window);
    PENDING.with(|p| p.borrow_mut().push((url.to_owned(), handle)));
    Ok(())
}

/// Electron `isAllowedBrowserUrl(raw, { allowBlank: true })`.
fn allowed(url: &str) -> bool {
    if url == "about:blank" {
        return true;
    }
    let Some((scheme, rest)) = url.split_once("://") else { return false };
    matches!(scheme.to_ascii_lowercase().as_str(), "http" | "https") && !rest.is_empty()
}

fn init() -> Popout {
    let (url, handle) = PENDING.with(|p| p.borrow_mut().pop()).map_or((String::from("about:blank"), None), |(u, h)| (u, Some(h)));
    Popout { web: Web::default(), url, tab: None, handle, on_top: true, title: String::new(), shell: Shell::default(), fields: Default::default() }
}

fn setup(s: &mut Popout, waker: Waker) {
    s.web.setup(waker);
    s.tab = s.web.open_tab(&s.url);
}

fn poll(s: &mut Popout, _now: f64, tx: &mut Tx) -> bool {
    s.web.set_prompt_tabs(s.tab);
    let mut changed = s.web.poll(tx);
    if let Some(tab) = s.tab {
        for p in s.web.take_popups(|opener| opener == tab) {
            match &s.handle {
                Some(window) if p.url.is_empty() => window.focus(),
                _ => open_or_log(&p.url),
            }
        }
        if s.web.take_closed(tab) {
            s.tab = None;
            tx.close_window();
            return true;
        }
        changed |= mn_browser::over_page_sync(s, tab, tx);
    }
    let title = s.tab.and_then(|t| s.web.tab(t)).map(|t| t.title.clone()).filter(|t| !t.is_empty()).unwrap_or_else(|| "Browser".into());
    if title != s.title {
        tx.set_title(title.clone());
        s.title = title;
    }
    changed
}

fn on_key_capture(s: &mut Popout, ev: &KeyEvent, _tx: &mut Tx) -> bool {
    if !(ev.is_command('t') && ev.mods.shift) {
        return false;
    }
    toggle_pin(s);
    true
}

/// Electron `injectPopoutPinButton`: `PIN` (on top) or `pin`, 34 x 24 px, 8 px from the top and
/// the right. Electron puts it in the page with a script. Here the page draws in the Rune layer,
/// so the app draws the button over it, and no script goes into the page.
fn pin(s: &Popout, window_w: f32) -> El {
    const W: f32 = 34.0;
    const H: f32 = 24.0;
    const PIN_TEXT: rune::tok::TextStyle = rune::tok::TextStyle::new(10.0, 700.0).lh(24.0);
    let (label, fill, opacity) = if s.on_top { ("PIN", tokens::hex("#2563eb"), 1.0) } else { ("pin", tokens::hex("#1e1e1e").alpha(0.85), 0.75) };
    el()
        .key("popout-pin")
        .absolute(window_w - 8.0 - W, 8.0)
        .w(W)
        .h(H)
        .radius(8.0)
        .fill(fill)
        .opacity(opacity)
        .shadow(8.0, 2.0, rune::Color::BLACK.alpha(0.4))
        .center()
        .help("Keep this window on top (Cmd/Ctrl+Shift+T)")
        .child(rune::text(label).font(PIN_TEXT).color(rune::Color::WHITE).single_line())
        .on_press(|s: &mut Popout| toggle_pin(s))
}

/// Cmd+Shift+T and the pin button (Electron `togglePin`).
fn toggle_pin(s: &mut Popout) {
    s.on_top = !s.on_top;
    if let Some(h) = &s.handle {
        h.set_always_on_top(s.on_top);
    }
}

fn view(s: &Popout, cx: &mut Cx<Popout>) -> El {
    s.web.frame_start();
    let page = match s.tab {
        Some(tab) => s.web.surface::<Popout>("browser-page", tab),
        None => el().key("browser-page").grow(1.0),
    };
    let tab = s.tab;
    let page = col().key("browser-body").w_full().h_full().grow(1.0).clip_x().clip_y().child(page).children(tab.into_iter().flat_map(|t| mn_browser::over_page(s, t)));
    let (w, _) = cx.window_size();
    col().key("popout").on_key(move |s: &mut Popout, ev: &KeyEvent, tx: &mut Tx| tab.is_some_and(|t| mn_browser::over_page_key(s, t, ev, tx))).w_full().h_full().fill(tokens::hex(BACKGROUND)).child(page).child(pin(s, w))
}

#[cfg(test)]
mod tests {
    use super::{allowed, view};
    use rune::{Env, Runtime};

    /// The pin sits 8 px from the top and the right edge, 34 x 24 px, and a press flips the
    /// on-top state, as the Electron button does.
    #[test]
    fn the_pin_button_sits_top_right_and_toggles_on_top() {
        let state = super::init();
        let mut rt = Runtime::new(state, view, (900.0, 700.0), Env::new(true, 1.0));
        rt.frame(0.1);
        let pin = rt.elements().into_iter().find(|e| e.key.as_deref() == Some("popout-pin")).expect("pin button");
        assert_eq!(pin.rect, [900.0 - 8.0 - 34.0, 8.0, 34.0, 24.0]);
        rt.click("popout-pin");
        rt.frame(0.2);
        assert!(!rt.state.on_top, "a press turns on top off");
        rt.click("popout-pin");
        rt.frame(0.3);
        assert!(rt.state.on_top, "a second press turns it on again");
    }

    #[test]
    fn only_web_pages_and_a_blank_page_open() {
        for ok in ["https://example.com/", "HTTP://127.0.0.1:8794/x", "about:blank"] {
            assert!(allowed(ok), "{ok}");
        }
        for bad in ["file:///etc/hosts", "javascript:alert(1)", "marionette://x", "https://", "about:config", "example.com"] {
            assert!(!allowed(bad), "{bad}");
        }
    }
}
