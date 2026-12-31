//! The Settings overlay (React `components/SettingsShell.tsx` and `settingsNav.ts`).
//!
//! A full-window modal over the whole app (`fixed inset-0 z-[80] bg-bg`): a title bar with
//! "Settings" and a close button, a left nav (a search field, then one row for each page), and
//! the content box, which scrolls. The app draws the page of [`marionette_ui::settings::current_page`]
//! in the content box (a page crate `features/settings-<id>`), or an empty box when that page
//! crate is off.
//!
//! State lives in `shell.local` ([`marionette_ui::settings`]): `OPEN`, `PAGE`, the search field
//! `SEARCH` and its focus. Another crate opens the overlay with `settings::open` or a page with
//! `settings::focus_page` (React `focusSettingsPage`).
//!
//! Keys: [`on_key_capture`] runs before any focused element. Ctrl/Cmd+, or Ctrl/Cmd+Shift+J opens the overlay.
//! While it is open, Escape closes a page popover first (`settings::POPOVER`), then clears the
//! focused search, then closes. The app sends no
//! other key to the parts under the overlay while it is open.

pub mod config;
mod icons;

use marionette_ui::settings::{self as ui, PAGE, SEARCH, SEARCH_FOCUS, fade, font, radius_md};
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Color, El, Icon, Key, KeyEvent, ScrollSpec, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

pub use marionette_ui::settings::{close, current_page, focus_page, is_open, open};

/// One page of the nav (`settingsNav.ts` `NavItem`).
#[derive(Debug)]
pub struct NavItem {
    pub id: &'static str,
    pub label: &'static str,
    pub icon: &'static Icon,
    /// The names of the settings on the page. The search matches them.
    pub keywords: &'static str,
}

/// The pages in nav order (`settingsNav.ts` `NAV`).
pub static NAV: &[NavItem] = &[
    NavItem {
        id: "providers",
        label: "Accounts",
        icon: &icons::ZAP,
        keywords: concat!(
            "sign in sign out api key add key remove key turn on turn off check connect disconnect subscription oauth ",
            "claude max anthropic chatgpt codex openai cursor xai grok nous openrouter opencode go zen minimax gemini deepseek nvidia zai ",
            "extra api keys key order credential pool rotate aws bedrock region inference profile ",
            "worker platforms adapters cli device flow",
        ),
    },
    NavItem { id: "models", label: "Models", icon: &icons::CPU, keywords: "pilot picker model catalog enable disable refresh provider list toggle" },
    NavItem {
        id: "local-models",
        label: "Local Models",
        icon: &icons::HARD_DRIVE,
        keywords: concat!(
            "local llama.cpp managed this machine download endpoint url remote service ",
            "display name model id context tokens api key discovered model ",
            "hardware server pilot picker unload after inactivity idle downloaded files remove delete ",
            "no saved servers test tool calling",
        ),
    },
    NavItem {
        id: "general",
        label: "General",
        icon: &icons::SLIDERS_HORIZONTAL,
        keywords: concat!(
            "glass window tint transparent background ",
            "opt-ins auto-distill hash-anchored edits review edits auto-verify edits jev turn judgment ",
            "compact residual compaction catalog hybrid summary vault output style simplified technical english ste ",
            "project folder state folder repository ",
            "voice dictation dictate microphone mic speech to text whisper language send by voice ",
            "review edits before they apply check edits propose skills after a task jev skill choice ",
            "summary and handle index keep after compact",
        ),
    },
    NavItem {
        id: "safety",
        label: "Safety",
        icon: &icons::SHIELD_CHECK,
        keywords: concat!(
            "use my chrome login browser profile cookies full-auto guard dangerous commands command timeout ",
            "max investigation steps reply output cap per-turn tool-call cap token ceiling worker reasoning ",
            "encrypted sessions encryption recovery code device access grants revoke ",
            "full-auto token limit seconds model steps per message tool calls per turn reply length limit ",
            "worker token limit block dangerous commands use my chrome sign-ins",
        ),
    },
    NavItem { id: "notifications", label: "Notifications", icon: &icons::BELL, keywords: "desktop notifications completion sound observability queue messages" },
    NavItem {
        id: "plugins",
        label: "Plugins",
        icon: &icons::PUZZLE,
        keywords: "agent plugins install plugin source path git url github force reinstall turn on turn off skills mcp servers",
    },
    NavItem { id: "archived", label: "Archived chats", icon: &icons::ARCHIVE, keywords: "archived chats sessions vault open unarchive restore" },
    NavItem {
        id: "advanced",
        label: "Advanced",
        icon: &icons::WRENCH,
        keywords: concat!(
            "live ui vite hmr hot reload self dev schedules cron timezone daemon lifecycle hooks events command ",
            "chat archive ingest archived sessions compact ingested transcripts agent memory facts preferences ",
            "skills rules learned wiki graph portable-llm-wiki api base token ",
            "add a hook remove wiki connection disconnect archived chats in the vault serve the ui from vite ",
            "relaunch marionette restart skills and rules",
        ),
    },
    NavItem {
        id: "about",
        label: "About",
        icon: &icons::INFO,
        keywords: "marionette version release commit checkout puppetmaster update check for updates release notes",
    },
];

/// The page ids (`PAGE_IDS`).
pub fn is_page(id: &str) -> bool {
    NAV.iter().any(|n| n.id == id)
}

/// The words of a label and its keywords: each whole word, then the parts of each word split at
/// `-`, `.` and `/` (`settingsNav.ts` `words`).
fn words(text: &str) -> Vec<String> {
    let lower = text.to_lowercase();
    let whole: Vec<&str> = lower.split_whitespace().collect();
    let parts = whole.iter().flat_map(|w| w.split(['-', '.', '/']).filter(|p| !p.is_empty()));
    whole.iter().copied().chain(parts).map(str::to_owned).collect()
}

/// The pages where each word of `query` starts a word of the label or the keywords, in nav
/// order (`matchSettingsPages`). "time" finds "timeout". "turn" finds "per-turn".
pub fn matches(query: &str) -> Vec<&'static NavItem> {
    let lower = query.to_lowercase();
    let wanted: Vec<&str> = lower.split_whitespace().collect();
    if wanted.is_empty() {
        return NAV.iter().collect();
    }
    NAV.iter()
        .filter(|item| {
            let have = words(&format!("{} {}", item.label, item.keywords));
            wanted.iter().all(|want| have.iter().any(|w| w.starts_with(want)))
        })
        .collect()
}

/// `shell.local` key: the search text at the last [`sync`], so a change opens its first match.
const LAST_QUERY: &str = "settings.last_query";

/// The search text.
fn query<S: ShellHost>(s: &S) -> String {
    s.field(SEARCH).map(|e| e.text.clone()).unwrap_or_default()
}

/// The state of the Device access group of the Safety page, and its enrollment post. The same
/// texts are in `features/settings-safety/src/devices.rs`.
const DEVICES: &str = "safety.devices";
const ENROLL: &str = "/api/devices/enroll";

/// Drops the one-time credential of an enrolled device when the Safety page does not show, also
/// when it is in a reply that came later. React keeps it only in the state of the page.
fn forget_credential<S: ShellHost>(s: &mut S) -> bool {
    let shell = s.shell();
    if is_open(shell) && current_page(shell) == "safety" {
        return false;
    }
    let stored = shell.local(DEVICES).is_some_and(|d| d["secret"].is_object());
    let replied = shell.posted(ENROLL).is_some();
    if stored {
        s.act(Action::Local(DEVICES.into(), Value::Null));
    }
    if replied {
        s.act(Action::ForgetPost(ENROLL.into()));
    }
    stored || replied
}

/// Runs each poll of the app. Returns true when it changed the state.
///
/// - The config posts of the pages go out and send `config-changed` ([`config::sync`]).
/// - After an open, the close button gets the focus once (the dialog autofocus of React). It
///   shows its ring unless a pointer opened the overlay (Chromium `:focus-visible`).
/// - A changed search opens its first match (React `search(next)`: when `next.trim()` is not
///   empty and a page matches).
pub fn sync<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    // The config posts of the pages, also while the overlay is closed.
    let mut changed = config::sync(s) | forget_credential(s);
    if !is_open(s.shell()) {
        return changed;
    }
    if let Some(by) = s.shell().local(ui::OPENED_BY).and_then(Value::as_str) {
        tx.focus_when_shown(CLOSE_KEY, by != "pointer");
        s.act(Action::Local(ui::OPENED_BY.into(), Value::Null));
        changed = true;
    }
    let q = query(s);
    let last = s.shell().local(LAST_QUERY).and_then(Value::as_str).unwrap_or("");
    if q == last {
        return changed;
    }
    s.act(Action::Local(LAST_QUERY.into(), json!(q)));
    if !q.trim().is_empty()
        && let Some(first) = matches(&q).first()
        && current_page(s.shell()) != first.id
    {
        s.act(Action::Local(PAGE.into(), json!(first.id)));
    }
    true
}

/// Is `ev` Ctrl/Cmd+, or Ctrl/Cmd+Shift+J? The Meta key and the Control key work on every platform.
fn is_open_chord(ev: &KeyEvent) -> bool {
    let is = |want: char| match &ev.key {
        Key::Text(t) => t.eq_ignore_ascii_case(want.encode_utf8(&mut [0; 4])),
        Key::Command(c) => c.eq_ignore_ascii_case(&want),
        _ => false,
    };
    (if ev.mods.shift { is('j') } else { is(',') && !ev.mods.alt }) && (ev.mods.cmd || ev.mods.ctrl || ev.mods.logo)
}

/// The window key handler that runs before any focused element (`App::on_key_capture`).
/// Ctrl/Cmd+, or Ctrl/Cmd+Shift+J opens the overlay. While it is open, Escape clears the search when the search
/// has the focus and text (`onSearchKey`), else it closes the overlay (the `Modal` dismissal).
pub fn on_key_capture<S: ShellHost>(s: &mut S, ev: &KeyEvent, tx: &mut Tx) -> bool {
    if is_open_chord(ev) {
        open(s);
        tx.instant();
        return true;
    }
    if !is_open(s.shell()) || ev.key != Key::Escape || ev.mods != Default::default() {
        return false;
    }
    // A page popover (a select menu) closes first, as the inner Base UI popup does.
    if s.shell().local(ui::POPOVER).is_some_and(|v| !v.is_null()) {
        s.act(Action::Local(ui::POPOVER.into(), Value::Null));
        tx.instant();
        return true;
    }
    let focused = s.shell().local(SEARCH_FOCUS).and_then(Value::as_bool).unwrap_or(false);
    if focused && !query(s).is_empty() {
        s.field_mut(SEARCH).clear();
    } else {
        ui::close(s);
    }
    tx.instant();
    true
}

/// The key of the close button.
const CLOSE_KEY: &str = "settings-close";

/// `h-11`, the title bar height (with its border, `box-sizing: border-box`).
fn titlebar_h() -> f32 {
    rem(2.75)
}

/// `TITLEBAR_TRAFFIC_PAD_SM_PX`: the fixed left pad that clears the macOS window buttons.
const TRAFFIC_PAD: f32 = 112.0;

/// The overlay. `content` is the page that shows: its crate's view, or an empty box.
pub fn view<S: ShellHost>(s: &S, content: El) -> El {
    let c = colors();
    let body = row().key("settings-body").w_full().grow(1.0).min_h(0.0).child(nav(s)).child(content_box::<S>(content));
    col()
        .key("settings-shell")
        .role("dialog")
        .label("Settings")
        .pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0))
        .fill(c.bg)
        .modal_trap()
        .child(titlebar::<S>())
        .child(body)
}

/// The title bar: "Settings" (`text-ui-13 font-semibold`) and the close button (`p-1.5
/// rounded-md text-muted hover:text-txt hover:bg-panel2`, an `X` of 16 px).
fn titlebar<S: ShellHost>() -> El {
    let c = colors();
    let close = el()
        .key(CLOSE_KEY)
        .role("button")
        .label("Close settings")
        .focusable(true)
        // React's dialog focuses its first control, the close button, when it opens ([`sync`]
        // asks for the ring).
        .autofocus()
        .padding(rem(0.375))
        .radius(radius_md())
        .cursor(rune::Cursor::Pointer)
        .hover(c.panel2)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .focus_ring(2.0, -2.0, c.accent)
        .on_press(|s: &mut S, _tx: &mut Tx| ui::close(s))
        .child(icon(&icons::X, 16.0).key("settings-close-icon").color(c.muted).group_color(c.txt));
    row()
        .key("settings-titlebar")
        .w_full()
        .h(titlebar_h())
        .items_center()
        .justify_between()
        .pl(TRAFFIC_PAD)
        .pr(rem(1.0))
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.4))
        .border_layout()
        .child(text("Settings").key("settings-title").font(font(13.0, 600.0)).color(c.txt).single_line())
        .child(close)
}

/// `w-44`: the nav width.
fn nav_w() -> f32 {
    rem(11.0)
}

/// The nav: `w-44 border-r border-edge/40 py-2 px-1.5 flex-col gap-0.5`, the search field
/// (`mb-1.5`), one row for each page that matches the search, or "No page matches.".
fn nav<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let q = query(s);
    let shown = matches(&q);
    let active = current_page(s.shell()).to_owned();
    let rows: Vec<El> = shown.iter().map(|item| nav_row::<S>(item, item.id == active)).collect();
    let empty = shown.is_empty().then(|| {
        el().key("settings-search-empty")
            .w_full()
            .px(rem(0.5))
            .py(rem(0.375))
            .child(text("No page matches.").key("settings-search-empty-text").font(font(11.0, 400.0)).color(c.faint).wrap())
    });
    let list = col()
        .key("settings-nav-list")
        .w_full()
        .py(rem(0.5))
        .px(rem(0.375))
        .gap(rem(0.125))
        .child(search(s))
        .children(rows)
        .children(empty);
    col()
        .key("settings-nav")
        .role("navigation")
        .label("Settings pages")
        .w(nav_w())
        .h_full()
        .border_sides([0.0, 1.0, 0.0, 0.0], c.edge.alpha(0.4))
        .border_layout()
        .scroll(ScrollSpec::default())
        .child(list)
}

/// The search field: `bg-panel2/60 border border-edge/40 rounded-md text-ui-11 text-txt pl-6
/// pr-2 py-1 focus:border-accent placeholder:text-faint`, with a `Search` icon of 12 px at
/// `left-2`, `text-faint`.
fn search<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let focused = s.shell().local(SEARCH_FOCUS).and_then(Value::as_bool).unwrap_or(false);
    let edit = s.field(SEARCH).cloned().unwrap_or_default();
    let input = rune::text_input(&edit, font(11.0, 400.0))
        .key("settings-search")
        .label("Search settings")
        .single_line()
        .color(c.txt)
        .placeholder("Search settings", c.faint)
        .caret(c.txt, selection())
        .on_edit(|s: &mut S| s.field_mut(SEARCH))
        .on_focus_change(|s: &mut S, on: bool, _tx: &mut Tx| s.act(Action::Local(SEARCH_FOCUS.into(), json!(on))))
        .w_full()
        .pl(rem(1.5))
        .pr(rem(0.5))
        .py(rem(0.25))
        .radius(radius_md())
        .fill(c.panel2.alpha(0.6))
        .border(1.0, if focused { c.accent } else { c.edge.alpha(0.4) })
        .border_layout()
        .no_focus_ring();
    let glyph = icon(&icons::SEARCH, 12.0).key("settings-search-icon").color(c.faint);
    // The icon is out of flow at `left-2 top-1/2 -translate-y-1/2`: the field height is the
    // `text-ui-11` line, `py-1` and the 1 px borders.
    let field_h = 11.0 * 1.5 + 2.0 * rem(0.25) + 2.0;
    // `type="search"`: Chromium draws its clear button while the focused field has text. Its
    // right edge is 12 px from the outer edge of the field (measured in the React reference).
    let clear = (focused && !edit.text.is_empty()).then(|| {
        el().key("settings-search-clear")
            .role("button")
            .label("Clear search")
            .cursor(rune::Cursor::Default)
            // A press that takes the focus from the field removes this button before the click.
            .preserve_focus_on_press(true)
            .on_press(|s: &mut S, _tx: &mut Tx| s.field_mut(SEARCH).clear())
            .child(icon(&icons::SEARCH_CANCEL, 7.5).key("settings-search-clear-icon").color(marionette_ui::tokens::hex("#ffffff")))
            .pin(None, Some((field_h - 7.5) / 2.0), Some(12.0), None)
    });
    el().key("settings-search-box")
        .w_full()
        .mb(rem(0.375))
        .child(input)
        .child(glyph.absolute(rem(0.5), (field_h - 12.0) / 2.0))
        .children(clear)
}

/// The selection color of the search field (the highlight that the files name prompt measured
/// in Chromium on this theme).
fn selection() -> Color {
    marionette_ui::tokens::hex("#3e5c8b")
}

/// One nav row: `flex items-center gap-2 px-2 py-1.5 rounded-md text-ui-12`. Active: `bg-panel2
/// text-txt font-medium`, icon `text-accent`. Else `text-muted hover:text-txt
/// hover:bg-panel2/50`, icon `text-faint`.
fn nav_row<S: ShellHost>(item: &'static NavItem, active: bool) -> El {
    let c = colors();
    let key = format!("settings-nav-{}", item.id);
    let glyph = icon(item.icon, 13.0).key(format!("{key}-icon")).color(if active { c.accent } else { c.faint });
    let label = text(item.label).key(format!("{key}-text")).font(font(12.0, if active { 500.0 } else { 400.0 })).color(if active { c.txt } else { c.muted }).single_line();
    let r = row()
        .key(key)
        .role("button")
        .label(item.label)
        .focusable(true)
        .w_full()
        .items_center()
        .gap(rem(0.5))
        .px(rem(0.5))
        .py(rem(0.375))
        .radius(radius_md())
        .cursor(rune::Cursor::Pointer)
        .focus_ring(2.0, -2.0, c.accent)
        .on_press(move |s: &mut S, _tx: &mut Tx| s.act(Action::Local(PAGE.into(), json!(item.id))))
        .child(glyph);
    if active {
        return r.fill(c.panel2).child(label);
    }
    r.hover(c.panel2.alpha(0.5)).hover_group_pointer().hover_motion(fade(), fade()).child(label.group_color(c.txt))
}

/// The content box: `flex-1 min-w-0 overflow-y-auto px-8 py-6`, with the React scroll bar. The
/// scrolling column keeps the key `settings-content` (the Safety page scrolls it).
fn content_box<S: ShellHost>(content: El) -> El {
    let pad = col().key("settings-content-pad").w_full().px(rem(2.0)).py(rem(1.5)).child(content);
    col().key("settings-content-box").grow(1.0).min_w(0.0).h_full().child(marionette_ui::scroll::focusable_scroller::<S>("settings-content", pad))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The credential stays while the Safety page shows. It goes when Settings closes or another
    /// page shows, also when the reply comes after that.
    #[test]
    fn the_credential_goes_with_the_safety_page() {
        let mut h = config::tests::H::default();
        let secret = json!({ "secret": { "device_id": "dev_0001", "credential": "x" } });
        h.shell.local.insert(ui::OPEN.into(), json!(true));
        h.shell.local.insert(PAGE.into(), json!("safety"));
        h.shell.local.insert(DEVICES.into(), secret.clone());
        h.shell.store_post(ENROLL.into(), Ok(json!({ "credential": "x" })));
        assert!(!forget_credential(&mut h));
        assert_eq!(h.shell.local[DEVICES], secret);
        h.shell.local.insert(PAGE.into(), json!("general"));
        assert!(forget_credential(&mut h));
        assert!(h.shell.local[DEVICES].is_null());
        assert!(h.shell.posted(ENROLL).is_none());
        assert!(!forget_credential(&mut h));
        h.shell.local.insert(PAGE.into(), json!("safety"));
        h.shell.local.insert(ui::OPEN.into(), json!(false));
        h.shell.store_post(ENROLL.into(), Ok(json!({ "credential": "x" })));
        assert!(forget_credential(&mut h));
        assert!(h.shell.posted(ENROLL).is_none());
    }

    fn ids(q: &str) -> Vec<&'static str> {
        matches(q).iter().map(|n| n.id).collect()
    }

    /// The rule of `matchSettingsPages`: each query word must start a word of the label or the
    /// keywords (or a part of one split at `-`, `.`, `/`).
    #[test]
    fn search_matches_word_starts_in_nav_order() {
        assert_eq!(ids("").len(), 10);
        assert_eq!(ids("   ").len(), 10);
        // "time" starts "timeout" (Safety) and "timezone" (Advanced).
        assert_eq!(ids("time"), ["safety", "advanced"]);
        assert_eq!(ids("GLASS"), ["general"]);
        assert_eq!(ids("llama"), ["local-models"]);
        assert_eq!(ids("cpp"), ["local-models"]);
        assert_eq!(ids("version"), ["about"]);
        assert_eq!(ids("zzz"), Vec::<&str>::new());
        assert_eq!(ids("imeout"), Vec::<&str>::new());
        assert_eq!(ids("ARCHIVED"), ["archived", "advanced"]);
        assert_eq!(ids("api key"), ["providers", "local-models"]);
        // "per-turn" splits into "per" and "turn".
        assert!(ids("turn").contains(&"safety"));
        assert_eq!(ids("per-turn"), ["safety"]);
    }

    #[test]
    fn the_nav_has_the_ten_pages_in_react_order() {
        let order: Vec<&str> = NAV.iter().map(|n| n.id).collect();
        assert_eq!(order, ["providers", "models", "local-models", "general", "safety", "notifications", "plugins", "archived", "advanced", "about"]);
        assert!(is_page("local-models"));
        assert!(!is_page("settings"));
    }

    #[test]
    fn the_open_chords_are_comma_and_shift_j() {
        let ev = |key: Key, cmd: bool, ctrl: bool, shift: bool| KeyEvent { key, mods: rune::Mods { shift, cmd, ctrl, ..Default::default() } };
        assert!(is_open_chord(&ev(Key::Text("j".into()), true, false, true)));
        assert!(is_open_chord(&ev(Key::Text("J".into()), false, true, true)));
        assert!(is_open_chord(&ev(Key::Command('j'), true, false, true)));
        assert!(is_open_chord(&ev(Key::Text(",".into()), true, false, false)));
        assert!(!is_open_chord(&ev(Key::Text(",".into()), false, false, false)));
        assert!(!is_open_chord(&ev(Key::Text("j".into()), true, false, false)));
        assert!(!is_open_chord(&ev(Key::Text("j".into()), false, false, true)));
        assert!(!is_open_chord(&ev(Key::Text("k".into()), true, false, true)));
    }
}
