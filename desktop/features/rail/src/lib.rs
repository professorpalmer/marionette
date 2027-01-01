//! The left rail: navigation rows, the Projects and Sessions tabs, the session tree and the
//! Branches section. React source: `webapp/src/components/LeftRail*.tsx` and its children.
//! Sizes that React gives in rem use `r(n)`, so they follow the window width like React.
//! Sizes that React gives in px stay plain numbers.

use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, SessionInfo, ShellHost};
use rune::{Anim, Color, Curve, Easing, El, Icon, Key, KeyEvent, TextStyle, Tx, col, el, icon, row, text};
use serde_json::{Map, Value, json};

mod branch;
mod fork;
mod status;
pub use status::{clear_unread, codegraph_waits};

pub use status::{BLOCKED, lease_message};

pub use fork::{FORGET as FORGET_WORKSPACE, FORGETTING, on_key_capture};

/// GET paths that this area reads. `{session}` is the active session id.
/// - The branches and worktrees of the active workspace (`leftRailBranches.ts`).
/// - The Home, current and recent folders of the Projects tree (`LeftRail.tsx`).
/// - The session bank of the Sessions tab (`api.sessionsBank({ limit: 80 })`).
pub const WANTS: &[&str] = &[branch::WORKSPACES, WORKSPACE, BANK];

pub(crate) const WORKSPACE: &str = "/api/workspace";
pub(crate) const BANK: &str = "/api/sessions?all=1&limit=80";
/// `api.deleteSession` posts `{id}` here.
const DELETE: &str = "/api/sessions/delete";

/// `{folder: true}` for a folder whose open failed (React `sessionLoadStates` "open-error").
/// The app can set it. The Retry row clears it.
pub const OPEN_ERROR: &str = "rail.open_error";
/// Local state keys. The tab is saved as React saves it (`pmharness.leftRail.tab`).
const TAB: &str = "storage:pmharness.leftRail.tab";
pub(crate) const OPEN: &str = "rail.open";
/// The id of the session row that shows "Delete?" with Yes and No.
const CONFIRM: &str = "rail.confirm";
/// The field of the search box of the Sessions tab.
const QUERY: &str = "rail.query";
/// `{"text", "at"}`: the trimmed query and the time it last changed (the 250 ms wait of React).
const QUERY_AT: &str = "rail.query_at";
/// `{"text", "seq"}`: the trimmed query of the last FTS request, and the reply count of its path
/// at that time. A larger count is the reply of this request.
const QUERY_SENT: &str = "rail.query_sent";
/// `{"active", "project", "current"}`: the session and the folders that the tree opened last.
const OPENED_FOR: &str = "rail.opened_for";
/// The React wait after the last key before the FTS request.
const SEARCH_WAIT: f64 = 0.25;

/// The rail width and the top bar height are px in React.
const TOP_H: f32 = 40.0;
/// `--shell-rail-row-height`.
const SESSION_ROW_H: f32 = 28.0;
const ICON_NAV: f32 = 14.0;
const ICON_TREE: f32 = 13.0;
const ICON_PLUS: f32 = 12.0;
const ICON_SMALL: f32 = 11.0;

/// The key of the Search row: `isMacNavigator() ? "⌘K" : "Ctrl K"` (`LeftRail.tsx`).
const SEARCH_KEYS: &str = if cfg!(target_os = "macos") { "\u{2318}K" } else { "Ctrl K" };

/// `n` rem at the current window width.
fn r(n: f32) -> f32 {
    tokens::rem(n)
}

/// The letter spacing that every rail element gets from the body: `0.005em` of `0.8125rem`.
fn trk() -> f32 {
    tokens::body_size() * 0.005
}

/// While glass is on, React lifts the muted and faint rail text one step
/// (`:root[data-marionette-glass] .shell-sidebar :is(.text-muted, .text-faint)`: `#b9bfc8`).
fn lift() -> Option<Color> {
    tokens::glass_mode().then(|| tokens::hex("#b9bfc8"))
}

/// `text-muted` in the rail.
fn muted() -> Color {
    lift().unwrap_or(colors().muted)
}

/// `text-faint` in the rail.
fn faint() -> Color {
    lift().unwrap_or(colors().faint)
}

/// `text-faint` in a session row: `.session-rail [data-session-row] .text-faint` gives it the
/// muted color, and the glass lift wins over that rule.
fn row_faint() -> Color {
    muted()
}

/// `text-accent` in the rail (the check of the current branch): `#ecbe84` while glass is on.
fn check_ink() -> Color {
    if tokens::glass_mode() { tokens::hex("#ecbe84") } else { colors().accent }
}

/// Nav row text: `text-ui-12.5` (px).
fn nav_font() -> TextStyle {
    tokens::ui(12.5, 400.0).lh(18.75).tracking(trk())
}

/// Tab and section labels: 10 px, semibold, `tracking-[0.12em]`, uppercase.
fn caps_font() -> TextStyle {
    tokens::ui(10.0, 600.0).lh(15.0).tracking(1.2)
}

/// Folder and branch names: `text-ui-12` (px).
fn folder_font(weight: f32) -> TextStyle {
    tokens::ui(12.0, weight).lh(18.0).tracking(trk())
}

/// Session titles: `--shell-rail-title-size` (0.75 rem), line height 1.5.
fn title_font() -> TextStyle {
    tokens::ui(r(0.75), 400.0).lh(r(0.75) * 1.5).tracking(trk())
}

/// Session ages: `--shell-rail-detail-size` (0.6875 rem), line height 1.5.
/// React `compactAge` (`lib/relativeTime.ts`), the age of a session row: "now", "41m", "3h",
/// "2d", "1w", then "Mar 4", or "Mar 4 2025" in another year. Empty for no time or a future
/// time more than a minute ahead.
fn compact_age(now: f64, then: f64) -> String {
    if !then.is_finite() || then <= 0.0 {
        return String::new();
    }
    let sec = (now - then).floor();
    if sec < -60.0 {
        return String::new();
    }
    if sec < 60.0 {
        return "now".into();
    }
    let min = (sec / 60.0).floor();
    if min < 60.0 {
        return format!("{min}m");
    }
    let hr = (min / 60.0).floor();
    if hr < 24.0 {
        return format!("{hr}h");
    }
    let day = (hr / 24.0).floor();
    if day < 7.0 {
        return format!("{day}d");
    }
    if day < 28.0 {
        return format!("{}w", (day / 7.0).floor());
    }
    const MONTHS: [&str; 12] = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    let a = rune::time::LocalTime::at((then * 1000.0) as i64);
    let b = rune::time::LocalTime::at((now * 1000.0) as i64);
    let md = format!("{} {}", MONTHS[(a.month as usize).clamp(1, 12) - 1], a.day);
    if a.year == b.year { md } else { format!("{md} {}", a.year) }
}

fn age_font() -> TextStyle {
    tokens::ui(r(0.6875), 400.0).lh(r(0.6875) * 1.5).tracking(trk())
}

/// The color change on hover: `duration-fast` with the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// `focus-visible` ring of the rail buttons.
fn focus(e: El) -> El {
    e.focusable(true).focus_ring(1.0, 0.0, colors().accent.alpha(0.6))
}

/// A button that sends `action` on a press, with the hover fill and the focus ring.
fn button<S: ShellHost>(e: El, label: String, hover: Color, action: Action) -> El {
    press::<S>(e, label, hover, move |s: &mut S, _tx: &mut Tx| s.act(action.clone()))
}

/// `api.openWorkspace(path)`.
const OPEN_WORKSPACE: &str = "/api/workspace/open";

/// `shell.local` key: the id of the session that switches now (React `switchingSessionId`). The
/// app sets it at the press and clears it when the switch ends.
pub const SWITCHING: &str = "rail.switching";

/// The session that switches now, if any.
fn switching(shell: &marionette_ui::Shell) -> Option<&str> {
    shell.local(SWITCHING).and_then(Value::as_str).filter(|id| !id.is_empty())
}

/// React `opening`: a folder opens (`handleOpenProject`). A new chat in another folder shows at
/// once, so the open behind it does not dim the rail.
fn opening(shell: &marionette_ui::Shell) -> bool {
    shell.is_posting(OPEN_WORKSPACE) && shell.creating.is_none()
}

/// `aria-disabled={!!switchingSessionId || opening}` of the session rows (`aria-disabled:opacity-60`).
fn rows_disabled(shell: &marionette_ui::Shell) -> bool {
    switching(shell).is_some() || opening(shell)
}

/// `switchSession(id)` of a row press: nothing while a switch runs or a folder opens, else the
/// unread dot of the row clears and the session opens.
pub fn open_session<S: ShellHost>(s: &mut S, id: &str) {
    // The row of a new chat has no session yet.
    if id.is_empty() || rows_disabled(s.shell()) {
        return;
    }
    status::clear_unread(s, id);
    s.act(Action::OpenSession(id.to_owned()));
}

/// `Loader2 animate-spin text-accent` (`data-testid="session-switching-spinner"`).
fn switch_spinner(size: f32) -> El {
    icon(&LOADER, size).key("session-switching-spinner").color(colors().accent).looping(rune::LoopSpec::rotation(1.0))
}

/// A rail button whose press runs `on`.
fn press<S: ShellHost>(e: El, label: String, hover: Color, on: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    focus(e)
        .role("button")
        .label(label)
        .cursor(rune::Cursor::Pointer)
        .hover(hover)
        .hover_group_focus()
        .hover_motion(fade(), fade())
        .on_press(on)
}

/// The rail Open folder row (`handleOpenFolder`): the native folder panel of this app, then
/// `POST /api/workspace/open` with the path. The panel belongs to the app window, so it opens as
/// the key window (a dialog of a helper process opened behind it, grey until a click).
fn open_folder<S: ShellHost>(s: &mut S, tx: &mut Tx) {
    if s.shell().is_posting(OPEN_WORKSPACE) {
        return;
    }
    tx.open_folder(rune::FileDialogOptions::new(), |s: &mut S, picked, _tx: &mut Tx| {
        match picked {
            Ok(Some(path)) => s.act(Action::Post { path: OPEN_WORKSPACE.into(), body: json!({ "path": path.to_string_lossy() }) }),
            Ok(None) => {}
            // A Linux desktop with no file portal has no dialog.
            Err(e) => s.act(Action::Notice(format!("The folder dialog did not open: {e}"))),
        }
    });
}

fn line(color: Color) -> El {
    el().w_full().h(1.0).fill(color)
}

// Lucide icons, copied from the SVG source in the spec (24 unit view, stroke 2).
macro_rules! lucide {
    ($id:ident, $name:literal, $body:literal) => {
        static $id: Icon = Icon {
            name: $name,
            view: 24.0,
            body: concat!(
                r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#,
                $body,
                "</g>"
            ),
        };
    };
}

lucide!(LOADER, "mn-rail-loader", r#"<path d="M21 12a9 9 0 1 1-6.219-8.56"/>"#);
lucide!(PANEL_LEFT_CLOSE, "mn-rail-panel-left-close", r#"<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/><path d="m16 15-3-3 3-3"/>"#);
lucide!(SQUARE_PEN, "mn-rail-square-pen", r#"<path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.375 2.625a1 1 0 0 1 3 3l-9.013 9.014a2 2 0 0 1-.853.505l-2.873.84a.5.5 0 0 1-.62-.62l.84-2.873a2 2 0 0 1 .506-.852z"/>"#);
lucide!(FOLDER_OPEN, "mn-rail-folder-open", r#"<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2"/>"#);
lucide!(SEARCH, "mn-rail-search", r#"<path d="m21 21-4.34-4.34"/><circle cx="11" cy="11" r="8"/>"#);
lucide!(PUZZLE, "mn-rail-puzzle", r#"<path d="M15.39 4.39a1 1 0 0 0 1.68-.474 2.5 2.5 0 1 1 3.014 3.015 1 1 0 0 0-.474 1.68l1.683 1.682a2.414 2.414 0 0 1 0 3.414L19.61 15.39a1 1 0 0 1-1.68-.474 2.5 2.5 0 1 0-3.014 3.015 1 1 0 0 1 .474 1.68l-1.683 1.682a2.414 2.414 0 0 1-3.414 0L8.61 19.61a1 1 0 0 0-1.68.474 2.5 2.5 0 1 1-3.014-3.015 1 1 0 0 0 .474-1.68l-1.683-1.682a2.414 2.414 0 0 1 0-3.414L4.39 8.61a1 1 0 0 1 1.68.474 2.5 2.5 0 1 0 3.014-3.015 1 1 0 0 1-.474-1.68l1.683-1.682a2.414 2.414 0 0 1 3.414 0z"/>"#);
lucide!(CHEVRON_RIGHT, "mn-rail-chevron-right", r#"<path d="m9 18 6-6-6-6"/>"#);
lucide!(CHEVRON_DOWN, "mn-rail-chevron-down", r#"<path d="m6 9 6 6 6-6"/>"#);
lucide!(FOLDER, "mn-rail-folder", r#"<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>"#);
lucide!(FOLDER_GIT, "mn-rail-folder-git-2", r#"<path d="M18 19a5 5 0 0 1-5-5v8"/><path d="M9 20H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H20a2 2 0 0 1 2 2v5"/><circle cx="13" cy="12" r="2"/><circle cx="20" cy="19" r="2"/>"#);
lucide!(PLUS, "mn-rail-plus", r#"<path d="M5 12h14"/><path d="M12 5v14"/>"#);
lucide!(BRUSH, "mn-rail-brush", r#"<path d="m11 10 3 3"/><path d="M6.5 21A3.5 3.5 0 1 0 3 17.5a2.62 2.62 0 0 1-.708 1.792A1 1 0 0 0 3 21z"/><path d="M9.969 17.031 21.378 5.624a1 1 0 0 0-3.002-3.002L6.967 14.031"/>"#);
lucide!(GIT_BRANCH, "mn-rail-git-branch", r#"<path d="M15 6a9 9 0 0 0-9 9V3"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/>"#);
lucide!(CHECK, "mn-rail-check", r#"<path d="M20 6 9 17l-5-5"/>"#);
lucide!(TRASH, "mn-rail-trash-2", r#"<path d="M10 11v6"/><path d="M14 11v6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>"#);
lucide!(X, "mn-rail-x", r#"<path d="M18 6 6 18"/><path d="m6 6 12 12"/>"#);

/// The rail at `width` and its full height. The Branches section shows only on the Projects tab.
/// The app gives the width of the left resizer (`pmharness.left`, clamped by the rail layout).
pub fn view<S: ShellHost>(s: &S, width: f32) -> El {
    let shell = s.shell();
    let tab = if shell.local(TAB).and_then(Value::as_str) == Some("sessions") { "sessions" } else { "projects" };
    let mut rail = col()
        .key("rail")
        .w(width)
        .h_full()
        // The React rail has no background of its own: the shell frame shows through it. While
        // the window shows glass, the window paints the frame tint, so the rail is transparent.
        .fill(tokens::frame_fill())
        .child(top::<S>())
        .child(nav::<S>(s))
        .child(line(colors().edge.alpha(0.5)));
    // `left-rail-upper-sections`: all below the navigation rows scrolls as one box.
    let mut lower = col().key("lower").w_full().child(tabs::<S>(tab, width)).child(line(colors().edge.alpha(0.35)));
    if tab == "sessions" {
        lower = lower.child(search::<S>(s)).child(flat::<S>(s));
    } else {
        // The search of the Sessions tab runs again when the user comes back to it.
        let sent = shell.local(QUERY_SENT).is_some_and(|v| !v.is_null());
        let forget = sent.then(|| el().key("query-left").size(0.0, 0.0).a11y_hidden().on_mount(|s: &mut S, _tx: &mut Tx| s.act(Action::Local(QUERY_SENT.into(), Value::Null))));
        lower = lower.child(tree::<S>(s)).children(branch::section(s)).children(forget);
    }
    rail = rail
        .child(col().key("lower-scroll").w_full().grow(1.0).min_h(0.0).scroll(rune::ScrollSpec::default()).child(lower))
        .children(open_folders::<S>(s));
    // The session context menu, the fork dialog and the settle of the fork post.
    let bank: Vec<Value> = shell.get(BANK).and_then(Value::as_array).cloned().unwrap_or_default();
    fork::on_menu_press::<S>(rail).children(fork::menu(s)).children(fork::folder_menu(s)).children(fork::dialog(s, &shell.sessions, &bank)).children(fork::settle(s))
        .children(branch::settle(s)).children(branch::dialog(s)).children(status::settle(s))
}

/// The top bar with the collapse button at the right (`h-7 w-7`).
fn top<S: ShellHost>() -> El {
    let b = row().key("collapse").size(r(1.75), r(1.75)).center().radius(r(0.25))
        .child(icon(&PANEL_LEFT_CLOSE, ICON_NAV).color(muted()).group_color(colors().txt));
    row()
        .key("top")
        .w_full()
        .h(TOP_H)
        .px(r(0.625))
        .center_y()
        .justify_end()
        .child(button::<S>(b, "Hide sidebar".into(), colors().panel2.alpha(0.6), Action::Command("toggle-rail".into())))
}

/// New session, Open folder, Search and Plugins (`RAIL_TOP_ROW`).
fn nav<S: ShellHost>(s: &S) -> El {
    let hover = colors().panel2.alpha(0.6);
    let item = |key: &'static str, glyph: &'static Icon, label: &'static str, kbd: Option<&'static str>| {
        let mut r0 = row()
            .key(key)
            .w_full()
            .h(r(2.0))
            .px(r(0.5))
            .gap(r(0.5))
            .center_y()
            .radius(r(0.25))
            .child(icon(glyph, ICON_NAV).color(faint()))
            .child(text(label).font(nav_font()).color(muted()).group_color(colors().txt).single_line().grow(1.0).shrink().min_w(0.0));
        if let Some(k) = kbd {
            r0 = r0.child(text(k).font(tokens::ui(10.5, 400.0).lh(15.75).tracking(trk())).color(faint()).single_line());
        }
        r0
    };
    col()
        .key("nav")
        .w_full()
        .px(r(0.625))
        .pb(r(0.5))
        .child(button::<S>(item("new", &SQUARE_PEN, "New session", None), "New session".into(), hover, Action::NewSession))
        // `disabled={opening}` with `disabled:opacity-50`, and the label "Opening…".
        .child({
            let busy = opening(s.shell());
            let label = if busy { "Opening\u{2026}" } else { "Open folder" };
            let b = press::<S>(item("open", &FOLDER_OPEN, label, None), label.into(), hover, open_folder::<S>);
            if busy { b.opacity(0.5) } else { b }
        })
        .child(button::<S>(item("search", &SEARCH, "Search", Some(SEARCH_KEYS)), "Search".into(), hover, Action::Command("search".into())))
        .child(button::<S>(item("plugins", &PUZZLE, "Plugins", None), "Plugins".into(), hover, Action::Command("plugins".into())))
        .children(blocked_notice::<S>(s))
}

/// `sessionActivationNotice`: the "all session slots are busy" text with its Dismiss button
/// (`rounded border border-warn/30 bg-warn/5 px-2 py-1.5 text-ui-11 leading-snug text-txt`).
fn blocked_notice<S: ShellHost>(s: &S) -> Option<El> {
    let words = s.shell().local(BLOCKED)?.get("text")?.as_str()?.to_owned();
    if words.is_empty() {
        return None;
    }
    let dismiss = focus(text("Dismiss").font(tokens::ui(10.0, 600.0).lh(15.0).tracking(trk())).color(muted()).group_color(colors().txt).single_line())
        .hover_group()
        .role("button")
        .label("Dismiss")
        .cursor(rune::Cursor::Pointer)
        .on_press(|s: &mut S, _tx: &mut Tx| s.act(Action::Local(BLOCKED.into(), Value::Null)));
    Some(
        row()
            .key("blocked")
            .w_full()
            .px(r(0.5))
            .py(r(0.375))
            .gap(r(0.5))
            .radius(r(0.25))
            .fill(colors().warn.alpha(0.05))
            .border(1.0, colors().warn.alpha(0.3))
            .role("status")
            // `leading-snug`: line height 1.375.
            .child(text(words).font(tokens::ui(11.0, 400.0).lh(11.0 * 1.375).tracking(trk())).color(colors().txt).wrap().grow(1.0).shrink().min_w(0.0))
            .child(dismiss),
    )
}

/// The PROJECTS / SESSIONS tabs. The active tab has the accent line under it.
fn tabs<S: ShellHost>(active: &str, width: f32) -> El {
    let tab = |id: &'static str, label: &'static str| {
        let on = active == id;
        let ink = if on { colors().txt } else { muted() };
        let under = if on { colors().accent } else { Color::WHITE.alpha(0.0) };
        let t = col()
            .key(id)
            // `flex-1`: each tab takes half of the row.
            .w((width - 2.0 * r(0.625)) / 2.0)
            .h(r(2.0))
            .child(
                row().w_full().grow(1.0).px(r(0.5)).center()
                    .child(text(label).font(caps_font()).color(ink).group_color(colors().txt).single_line()),
            )
            .child(line(under));
        button::<S>(t, label.to_owned(), Color::WHITE.alpha(0.0), Action::Local(TAB.into(), Value::String(id.into())))
            .role("tab")
    };
    row()
        .key("tabs")
        .w_full()
        .pt(r(0.5))
        .px(r(0.625))
        .child(tab("projects", "PROJECTS"))
        .child(tab("sessions", "SESSIONS"))
}

/// One project folder: the sessions of one `repo`.
#[derive(Debug)]
pub struct Folder {
    pub repo: String,
    pub name: String,
    pub home: bool,
    pub sessions: Vec<SessionInfo>,
    /// The session list of the folder is known: its read came, or it is the current folder,
    /// whose rows come from the session list of the app.
    pub loaded: bool,
}

/// The folder fields of `GET /api/workspace`: the Marionette Home, the current folder and the
/// recent folders.
#[derive(Debug, Default, PartialEq)]
pub struct Workspace {
    pub home: String,
    pub current: String,
    pub recents: Vec<String>,
}

/// A folder path from a string or from an object with `path`, `repo` or `root`.
fn path_of(v: &Value) -> Option<String> {
    let s = v.as_str().or_else(|| ["path", "repo", "root"].iter().find_map(|k| v.get(*k).and_then(Value::as_str)))?;
    let (raw, s) = (s, s.trim_end_matches(['/', '\\']));
    if s.len() == 2 && has_drive(s) {
        // `D:` alone is the current folder of that drive, not its root.
        return Some(format!("{s}\\"));
    }
    // The root folder keeps its separator.
    if s.is_empty() { raw.get(..1) } else { Some(s) }.map(str::to_owned)
}

fn has_drive(p: &str) -> bool {
    matches!(p.as_bytes(), [d, b':', ..] if d.is_ascii_alphabetic())
}

/// Reads `GET /api/workspace`. When the route has no Home, `fallback_home` is used.
pub fn workspace(v: Option<&Value>, fallback_home: &str) -> Workspace {
    let field = |keys: &[&str]| v.and_then(|v| keys.iter().find_map(|k| v.get(*k).and_then(path_of)));
    let recents = v
        .and_then(|v| ["recents", "recent"].iter().find_map(|k| v.get(*k).and_then(Value::as_array)))
        .map(|a| a.iter().filter_map(path_of).collect())
        .unwrap_or_default();
    Workspace {
        home: field(&["home", "home_dir", "marionette_home"]).or_else(|| path_of(&fallback_home.into())).unwrap_or_default(),
        current: field(&["repo", "current", "workspace", "root"]).unwrap_or_default(),
        recents,
    }
}

/// The last part of a folder path, also of a Windows path.
fn folder_name(path: &str) -> &str {
    path.trim_end_matches(['/', '\\']).rsplit(['/', '\\']).next().filter(|n| !n.is_empty()).unwrap_or(path)
}

/// `encodeURIComponent`.
fn encode_component(v: &str) -> String {
    let mut out = String::new();
    for b in v.bytes() {
        match b {
            b'a'..=b'z' | b'A'..=b'Z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'!' | b'~' | b'*' | b'\'' | b'(' | b')' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// `GET /api/sessions?repo=<folder>`: the sessions of one folder, with the backend visibility
/// rules (`fetchSessionRows`, the cache `sessions:<root>`).
pub fn folder_path(repo: &str) -> String {
    format!("/api/sessions?repo={}", encode_component(repo))
}

/// `normalizeRepoPath`: `/` for `\\`, a lower-case drive letter, no double or end slash.
fn normalize_path(p: &str) -> String {
    let mut p = p.replace('\\', "/").trim().to_owned();
    let b = p.as_bytes();
    if b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && b[2] == b'/' {
        p = p[..1].to_ascii_lowercase() + &p[1..];
    }
    while p.contains("//") {
        p = p.replace("//", "/");
    }
    if p.len() > 3 && p.ends_with('/') {
        p.pop();
    }
    p
}

/// `repoPathsEqual`: the same folder. The case counts on Linux, except in a Windows path.
pub fn same_path(a: &str, b: &str) -> bool {
    if a.is_empty() || b.is_empty() {
        return false;
    }
    let (a, b) = (normalize_path(a), normalize_path(b));
    let fold = !cfg!(target_os = "linux") || (has_drive(&a) && has_drive(&b));
    a == b || (fold && a.to_lowercase() == b.to_lowercase())
}

/// The folder paths of the rail (`buildProjectsList(currentRepo, recents, home)`): Home, then
/// the recent folders, then the current folder when it is not one of them.
pub fn projects(ws: &Workspace) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let candidates = std::iter::once(&ws.home).chain(ws.recents.iter());
    for p in candidates {
        if !p.is_empty() && !out.iter().any(|s| same_path(s, p)) {
            out.push(p.clone());
        }
    }
    if !ws.current.is_empty() && !out.iter().any(|s| same_path(s, &ws.current)) {
        out.push(ws.current.clone());
    }
    out
}

/// The `GET` paths of the session list of each folder. The app fetches them with `WANTS`, and
/// again when `GET /api/workspace` changes the folders.
pub fn folder_wants(shell: &marionette_ui::Shell) -> Vec<String> {
    projects(&workspace(shell.get(WORKSPACE), &home_dir())).iter().map(|p| folder_path(p)).collect()
}

/// `GET /api/workspace` after a `POST /api/workspace/open` that worked (`mutateWorkspace` in
/// `openProjectWorkspace`): the opened folder is the current folder at once, before the next read
/// of the workspace. The home and the recent folders stay. Returns the path and the value to
/// store, or `None` for a reply with no folder.
pub fn workspace_after_open(shell: &marionette_ui::Shell, reply: &Value) -> Option<(String, Value)> {
    let repo = reply.get("repo").and_then(Value::as_str).filter(|r| !r.trim().is_empty())?;
    let mut ws = shell.get(WORKSPACE).filter(|v| v.is_object()).cloned().unwrap_or_else(|| Value::Object(Default::default()));
    ws["repo"] = Value::String(repo.to_owned());
    ws["branch"] = reply.get("branch").cloned().unwrap_or(Value::String(String::new()));
    ws["is_git"] = reply.get("is_git").cloned().unwrap_or(Value::Bool(false));
    if let Some(cg) = reply.get("codegraph").filter(|v| !v.is_null()) {
        ws["codegraph_status"] = cg.clone();
    }
    Some((WORKSPACE.to_owned(), ws))
}

/// `GET /api/workspace` after a `POST /api/workspace/forget` of `path` that worked
/// (`handleForgetProject`): the recents of the reply, and when the forgotten folder was the
/// current one, the fallback folder (`pickFallbackProjectAfterForget`: Home, else the first
/// recent folder) as the current folder, with no branch. Returns the path, the value to store,
/// and the fallback folder to open, if any.
pub fn workspace_after_forget(shell: &marionette_ui::Shell, path: &str, reply: &Value) -> Option<(String, Value, Option<String>)> {
    let mut ws = shell.get(WORKSPACE).filter(|v| v.is_object()).cloned()?;
    let before = workspace(Some(&ws), &home_dir());
    let recents: Vec<String> = match reply.get("recents").and_then(Value::as_array) {
        Some(a) => a.iter().filter_map(path_of).collect(),
        None => before.recents.iter().filter(|r| !same_path(r, path)).cloned().collect(),
    };
    let cleared = reply.get("cleared_active").and_then(Value::as_bool).unwrap_or(false);
    let reply_repo = reply.get("repo").and_then(Value::as_str).unwrap_or("").to_owned();
    let active = same_path(&before.current, path);
    let fallback = if active {
        let rest = Workspace { home: before.home.clone(), current: String::new(), recents: recents.iter().filter(|r| !same_path(r, path)).cloned().collect() };
        projects(&rest).into_iter().next()
    } else {
        None
    };
    ws["recents"] = json!(recents);
    if active || cleared {
        ws["repo"] = json!(match &fallback {
            Some(f) => f.clone(),
            None if cleared => reply_repo,
            None => before.current.clone(),
        });
        ws["branch"] = json!("");
        ws["is_git"] = json!(false);
        ws["codegraph_status"] = json!("none");
    }
    Some((WORKSPACE.to_owned(), ws, fallback))
}

/// The session list of a folder with a session that `POST /api/sessions/create` made, first and
/// active (`publishActiveSession`). The rail shows the row at once, before the folder list
/// loads again. The folder is the `workspace_root` of the row, else its `repo`, else the current
/// folder. Returns the path and the list to store, or `None` when no list of that folder is here:
/// the current folder then takes its rows from the app list, which holds the new row.
pub fn seed_created(shell: &marionette_ui::Shell, created: &Value) -> Option<(String, Value)> {
    let id = created.get("id")?.as_str()?;
    let (path, row) = created_row(shell, created)?;
    let Some(Value::Array(rows)) = shell.get.get(&path) else { return None };
    let mut list = vec![row];
    list.extend(rows.iter().filter(|r| r.get("id").and_then(Value::as_str) != Some(id)).map(|r| {
        let mut r = r.clone();
        if r.get("active").and_then(Value::as_bool) == Some(true) {
            r["active"] = Value::Bool(false);
        }
        r
    }));
    Some((path, Value::Array(list)))
}

/// The path of the folder list of a created session, and its row there. The list itself may not
/// be here yet.
pub fn created_row(shell: &marionette_ui::Shell, created: &Value) -> Option<(String, Value)> {
    let ws = workspace(shell.get(WORKSPACE), &home_dir());
    let own = ["workspace_root", "repo"].iter().find_map(|k| created.get(*k).and_then(Value::as_str).filter(|p| !p.trim().is_empty()));
    let target = own.unwrap_or(&ws.current);
    let repo = projects(&ws).into_iter().find(|p| same_path(p, target))?;
    let mut row = created.clone();
    row["active"] = Value::Bool(true);
    if own.is_none() {
        row["workspace_root"] = Value::String(repo.clone());
    }
    Some((folder_path(&repo), row))
}

/// The folders of the rail with their sessions (`projectSessionsFor`, `partitionProjectSessions`).
/// A folder takes the rows of its own `?repo=` list. Before that list is here, the current folder
/// takes the rows of the app list. A row with no folder shows only in the current folder. Archived
/// rows do not show. `list(path)` gives a fetched list. `live` gives the busy flag of a row.
pub fn folders(sessions: &[SessionInfo], ws: &Workspace, list: &dyn Fn(&str) -> Option<Value>) -> Vec<Folder> {
    projects(ws)
        .into_iter()
        .map(|repo| {
            let is_home = same_path(&repo, &ws.home);
            let active_row = same_path(&repo, &ws.current);
            let read = list(&folder_path(&repo));
            let loaded = matches!(read, Some(Value::Array(_))) || active_row;
            let rows: Vec<SessionInfo> = match read {
                Some(Value::Array(rows)) => rows
                    .iter()
                    .filter_map(SessionInfo::from_api)
                    .map(|mut x| {
                        x.busy = sessions.iter().any(|live| live.id == x.id && live.busy);
                        x
                    })
                    .collect(),
                _ if active_row => sessions.to_vec(),
                _ => Vec::new(),
            };
            let mut rows: Vec<SessionInfo> = rows
                .into_iter()
                .filter(|x| {
                    let root = x.raw["workspace_root"].as_str().filter(|r| !r.is_empty()).unwrap_or(&x.repo);
                    if root.trim().is_empty() { active_row } else { same_path(root, &repo) }
                })
                .filter(|x| !x.raw["archived"].as_bool().unwrap_or(false))
                .collect();
            // `projectSessions.sort((a, b) => b.created - a.created)`.
            rows.sort_by(|a, b| b.created.total_cmp(&a.created));
            Folder {
                name: if is_home { "Home".into() } else { folder_name(&repo).to_owned() },
                repo,
                home: is_home,
                sessions: rows,
                loaded,
            }
        })
        .collect()
}

/// A folder is open when the user opened it. Else it is open when it holds the active session or
/// is the current workspace: React (`expandedProjects`) opens the workspace folder at boot and
/// the folder of the workspace after each switch, and never closes a folder by itself, so a
/// switch to a session of another folder keeps the workspace folder open.
fn is_open(open: Option<&Map<String, Value>>, f: &Folder, active: Option<&str>, current: &str) -> bool {
    match open.and_then(|m| m.get(&f.repo)).and_then(Value::as_bool) {
        Some(v) => v,
        None => f.sessions.iter().any(|s| Some(s.id.as_str()) == active) || same_path(&f.repo, current),
    }
}

/// The folders to open now: the folder of the active session when that session changed, and the
/// current folder when it changed. A change of only one leaves the other folder as the user set it.
fn folders_to_open<'a>(seen: Option<&Value>, active: &str, project: &'a str, current: &'a str) -> Vec<&'a str> {
    let was = |k: &str| seen.and_then(|v| v.get(k)).and_then(Value::as_str).unwrap_or("");
    let mut out = Vec::new();
    if !active.is_empty() && !project.is_empty() && (was("active") != active || !same_path(was("project"), project)) {
        out.push(project);
    }
    if !current.is_empty() && !same_path(was("current"), current) && !out.iter().any(|p| same_path(p, current)) {
        out.push(current);
    }
    out
}

/// React stores "open" for a folder at the start, on a new session, on a folder open and on a
/// switch (`setExpandedProjects`). So a folder stays open when the user goes to another one.
fn open_folders<S: ShellHost>(s: &S) -> Option<El> {
    let shell = s.shell();
    let ws = workspace(Some(shell.get(WORKSPACE)?), &home_dir());
    let active = shell.active.clone().unwrap_or_default();
    // A session whose row is not here yet has no known folder.
    let project = if shell.sessions.iter().any(|x| x.id == active) { session_project(shell, &active) } else { String::new() };
    let paths = folders_to_open(shell.local(OPENED_FOR), &active, &project, &ws.current);
    if paths.is_empty() {
        return None;
    }
    let known = projects(&ws);
    let repos: Vec<String> = paths.into_iter().map(|p| known.iter().find(|k| same_path(k, p)).cloned().unwrap_or_else(|| p.to_owned())).collect();
    let seen = json!({"active": active, "project": project, "current": ws.current});
    Some(el().key(format!("open-folders:{seen}")).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, _tx: &mut Tx| {
        let mut open = s.shell().local(OPEN).and_then(Value::as_object).cloned().unwrap_or_default();
        for repo in &repos {
            open.insert(repo.clone(), Value::Bool(true));
        }
        s.act(Action::Local(OPEN.into(), Value::Object(open)));
        s.act(Action::Local(OPENED_FOR.into(), seen.clone()));
    }))
}

fn home_dir() -> String {
    std::env::var("HOME").or_else(|_| std::env::var("USERPROFILE")).unwrap_or_default()
}

/// The folder that React marks as selected (`selectedProjectPath`): the current workspace, or
/// the folder of the active session when the route names no workspace.
fn selected_repo<'a>(groups: &'a [Folder], ws: &'a Workspace, active: Option<&str>) -> Option<&'a str> {
    if !ws.current.is_empty() {
        return Some(ws.current.as_str());
    }
    groups.iter().find(|f| f.sessions.iter().any(|s| Some(s.id.as_str()) == active)).map(|f| f.repo.as_str())
}

/// The project folder of session `id` (`workspace_root || repo || currentRepo`).
pub fn session_project(shell: &marionette_ui::Shell, id: &str) -> String {
    let row = shell.sessions.iter().find(|x| x.id == id);
    let root = row.and_then(|x| x.raw["workspace_root"].as_str()).map(str::trim).filter(|r| !r.is_empty());
    let repo = row.map(|x| x.repo.trim()).filter(|r| !r.is_empty());
    root.or(repo).map(str::to_owned).unwrap_or_else(|| workspace(shell.get(WORKSPACE), &home_dir()).current)
}

/// `followUpAfterSessionRemove` (`actionAfterSessionRemove`): after the session on screen was
/// archived or deleted, the newest open session left in its folder opens. With none left, a new
/// session starts in that folder.
pub fn after_remove(shell: &marionette_ui::Shell, removed: &str, project: &str) -> Action {
    let ws = workspace(shell.get(WORKSPACE), &home_dir());
    let groups = folders(&shell.sessions, &ws, &|p| shell.get(p).cloned());
    let next = groups
        .iter()
        .find(|f| same_path(&f.repo, project))
        .and_then(|f| f.sessions.iter().filter(|x| x.id != removed).max_by(|a, b| a.created.total_cmp(&b.created)));
    match next {
        Some(x) => Action::OpenSession(x.id.clone()),
        None if project.is_empty() || same_path(project, &ws.current) => Action::NewSession,
        None => Action::NewSessionIn(project.to_owned()),
    }
}

/// The Projects tab: a tree of folders with their sessions.
fn tree<S: ShellHost>(s: &S) -> El {
    let shell = s.shell();
    let active = shell.active.as_deref();
    let open = shell.local(OPEN).and_then(Value::as_object);
    let ws = workspace(shell.get(WORKSPACE), &home_dir());
    let runners = status::runners(shell);
    // The app sorts its session list by `updated`. React keeps the order of the backend reply
    // for sessions with the same `created`, so the rows take the order of the bank reply first.
    let mut sessions = shell.sessions.clone();
    if let Some(bank) = shell.get(BANK).and_then(Value::as_array) {
        let at = |id: &str| bank.iter().position(|v| v["id"].as_str() == Some(id)).unwrap_or(usize::MAX);
        sessions.sort_by_key(|x| at(&x.id));
    }
    let groups = folders(&sessions, &ws, &|p| shell.get(p).cloned());
    let new_chat = shell.new_chat_in();
    let selected = new_chat.or_else(|| selected_repo(&groups, &ws, active));
    let mut body = col().key("tree").w_full().pt(r(0.75)).pb(r(0.75)).gap(r(0.125));
    for f in &groups {
        let has_new = new_chat.is_some_and(|p| same_path(p, &f.repo));
        let opened = has_new || is_open(open, f, active, &ws.current);
        let is_selected = selected.is_some_and(|x| same_path(x, &f.repo));
        let mut next = open.cloned().unwrap_or_default();
        next.insert(f.repo.clone(), Value::Bool(!opened));
        let toggle = Action::Local(OPEN.into(), Value::Object(next));
        // The chevron button: `w-5 h-5 hover:bg-panel2/70 hover:text-txt`.
        let chevron = row().key("chevron").size(r(1.25), r(1.25)).center().radius(r(0.25))
            .child(icon(if opened { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, ICON_TREE).color(faint()).group_color(colors().txt));
        let chevron = button::<S>(chevron, format!("{} sessions", f.name), colors().panel2.alpha(0.7), toggle.clone())
            .expanded(opened);
        // `FolderGit2` (muted) only on the current folder of a git workspace, else `Folder` (faint).
        let is_current = same_path(&f.repo, &ws.current);
        let git_icon = is_current && shell.get(WORKSPACE).is_some_and(|w| w["is_git"].as_bool() == Some(true));
        let glyph: &'static Icon = if git_icon { &FOLDER_GIT } else { &FOLDER };
        let name = text(f.name.clone()).truncate().grow(1.0).shrink().min_w(0.0);
        let name = if is_selected {
            name.font(folder_font(500.0)).color(colors().txt)
        } else {
            name.font(folder_font(400.0)).color(muted()).group_color(colors().txt)
        };
        // "New session in <folder>": hidden until the row is hovered. Another folder than the
        // current one opens first (React `newSession(projectPath)`).
        let new_session = if f.repo == ws.current { Action::NewSession } else { Action::NewSessionIn(f.repo.clone()) };
        let empty_action = new_session.clone();
        let plus = row().key("new").size(ICON_PLUS + 2.0 * r(0.125), ICON_PLUS + 2.0 * r(0.125)).center().radius(r(0.25))
            .child(icon(&PLUS, ICON_PLUS).color(faint()));
        let plus = focus(plus)
            .role("button")
            .label(format!("New session in {}", f.name))
            .cursor(rune::Cursor::Pointer)
            .hover(colors().panel2)
            .group_opacity(0.0, 1.0)
            .on_press(move |s: &mut S, _tx: &mut Tx| s.act(new_session.clone()));
        let head = row()
            .key("head")
            .w_full()
            .h(r(2.0))
            .px(r(0.5))
            .gap(r(0.375))
            .center_y()
            .radius(r(0.375))
            .cursor(rune::Cursor::Pointer)
            .hover(colors().panel2.alpha(0.3))
            .hover_group()
            .hover_motion(fade(), fade())
            .child(chevron)
            .child(icon(glyph, ICON_TREE).color(if git_icon { muted() } else { faint() }))
            .child(name)
            .child(plus)
            .children(status::codegraph_status(shell, &f.repo, is_current).and_then(|st| codegraph_tag(&st)))
            .on_press(move |s: &mut S, _tx: &mut Tx| s.act(toggle.clone()));
        // `onContextMenu`: the folder menu at the pointer. Home has none.
        let head = if f.home {
            head
        } else {
            let repo = f.repo.clone();
            head.data(fork::MenuTarget::Folder(repo.clone())).on_secondary_press(move |s: &mut S, p: rune::PointerPress, _tx: &mut Tx| {
                if !fork::folder_menu_open_for(s, &repo) {
                    fork::open_folder_menu(s, &repo, [p.x, p.y]);
                }
            })
        };
        let mut group = col().key(format!("folder:{}", f.repo)).w_full().px(r(0.5)).gap(r(0.125)).child(head);
        if opened {
            let mut rows = col().key("sessions").w_full().pl(r(0.75)).pr(r(0.25)).pb(r(0.25)).gap(r(0.125));
            if has_new {
                let row = SessionInfo::from_api(&json!({"id": "", "title": "New session", "repo": f.repo})).expect("a row with an id");
                rows = rows.child(session_row::<S>(s, &row, &runners, &[]));
            }
            // `buildSessionTree`: nested sessions go under their parent row.
            for node in status::session_tree(&f.sessions) {
                let x = &node.row;
                rows = rows.child(fork::rename_row(s, x).unwrap_or_else(|| session_row::<S>(s, x, &runners, &node.children)));
                if !node.children.is_empty() {
                    rows = rows.child(nested_rows::<S>(s, x, &node.children, &runners));
                }
            }
            let failed = f.sessions.is_empty() && !f.loaded && shell.get_error(&folder_path(&f.repo)).is_some();
            let open_failed = f.sessions.is_empty() && shell.local(OPEN_ERROR).and_then(|m| m.get(&f.repo)).and_then(Value::as_bool) == Some(true);
            // `pendingSessionRoots`: a create in flight in a folder with no session row yet.
            if open_failed || failed {
                // `sessionLoadStates`: "open-error" or "error". The press does what
                // `handleProjectRowClick` does: an open error opens the project again, a read
                // error reads its list again.
                let words = if open_failed { "Could not open project. Retry" } else { "Could not load sessions. Retry" };
                let repo = f.repo.clone();
                rows = rows.child(retry::<S>(words, move |s: &mut S| {
                    if let Some(mut m) = s.shell().local(OPEN_ERROR).and_then(Value::as_object).cloned()
                        && m.remove(&repo).is_some()
                    {
                        s.act(Action::Local(OPEN_ERROR.into(), Value::Object(m)));
                    }
                    if open_failed {
                        if !s.shell().is_posting(OPEN_WORKSPACE) {
                            s.act(Action::Post { path: OPEN_WORKSPACE.into(), body: json!({ "path": repo }) });
                        }
                    } else {
                        s.act(Action::Refresh(folder_path(&repo)));
                    }
                }));
            } else if f.sessions.is_empty() && !has_new && shell.creating.as_deref().is_some_and(|c| same_path(c, &f.repo)) {
                rows = rows.child(loading_sessions());
            } else if f.sessions.is_empty() && !has_new && f.loaded {
                rows = rows.child(new_session_row::<S>(&f.name, empty_action));
            }
            group = group.child(rows);
        }
        body = body.child(group);
    }
    body
}

/// `buildSessionSearchQuery` (`lib/sessionSearch.ts`): the FTS route for `q`, or `None` when
/// `q` is empty. The default limit (20) is left out of the query, as in React.
pub fn search_path(q: &str) -> Option<String> {
    let q = q.trim();
    if q.is_empty() {
        return None;
    }
    // `URLSearchParams` form encoding: a space is `+`, other bytes outside the safe set are `%XX`.
    let mut enc = String::new();
    for b in q.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'*' | b'-' | b'.' | b'_' => enc.push(b as char),
            b' ' => enc.push('+'),
            _ => enc.push_str(&format!("%{b:02X}")),
        }
    }
    Some(format!("/api/sessions/search?q={enc}"))
}

/// The trimmed text of the search field.
fn query<S: ShellHost>(s: &S) -> String {
    s.field(QUERY).map(|f| f.text.trim().to_owned()).unwrap_or_default()
}

/// The search field of the Sessions tab (`px-3 pt-2 pb-1`, input `pl-7 pr-7 py-1.5`), with the
/// clear button while it has text. The FTS request goes 250 ms after the last change, as in
/// React. The elements after the field run that wait.
fn search<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let edit = s.field(QUERY).cloned().unwrap_or_default();
    let font = tokens::ui(11.0, 400.0).lh(16.5).tracking(trk());
    let field_h = 16.5 + 2.0 * r(0.375) + 2.0;
    let input = rune::text_input(&edit, font)
        .key("query")
        .label("Search sessions")
        .single_line()
        .color(c.txt)
        .placeholder("Search sessions...", c.faint)
        .on_edit(|s: &mut S| s.field_mut(QUERY))
        .on_key(|s: &mut S, k: &KeyEvent, _tx: &mut Tx| {
            // `type="search"`: Escape clears the text.
            if k.key == Key::Escape && !s.field(QUERY).is_none_or(|f| f.text.is_empty()) {
                *s.field_mut(QUERY) = rune::TextEdit::default();
                return true;
            }
            false
        })
        .w_full()
        .h(field_h)
        .pl(r(1.75))
        .pr(r(1.75))
        .py(r(0.375))
        .radius(r(0.25))
        .fill(c.panel2.alpha(0.4))
        .border(1.0, c.edge.alpha(0.6))
        .focus_border(c.accent)
        .border_layout()
        .no_focus_ring();
    let glyph = icon(&SEARCH, 12.0).key("query-icon").color(faint()).absolute(r(0.5), (field_h - 12.0) / 2.0);
    let clear = (!edit.text.trim().is_empty()).then(|| {
        let b = row().key("query-clear").size(12.0, 12.0).center().child(icon(&X, 12.0).color(faint()).group_color(c.txt));
        focus(b)
            .hover_group()
            .role("button")
            .label("Clear session search")
            .cursor(rune::Cursor::Pointer)
            .on_press(|s: &mut S, _tx: &mut Tx| *s.field_mut(QUERY) = rune::TextEdit::default())
    });
    let mut boxed = col().key("query-box").w_full().h(field_h).child(input).child(glyph);
    if let Some(b) = clear {
        // `right-2`: the button is 12 px wide.
        boxed = boxed.child(row().absolute(0.0, 0.0).w_full().h(field_h).center_y().justify_end().pr(r(0.5)).child(b));
    }
    row().key("search").w_full().px(r(0.75)).pt(r(0.5)).pb(r(0.25)).child(boxed).children(search_wait::<S>(s))
}

/// The next step of the FTS request of the search field.
#[derive(Debug, PartialEq)]
enum SearchStep {
    /// Nothing to do.
    Rest,
    /// The field is empty: forget the last request.
    Forget,
    /// The text changed: record its time and forget the last request.
    Mark,
    /// The wait has this many seconds left.
    Wait(f64),
    Send,
}

fn search_step(q: &str, at: Option<&Value>, sent: Option<&Value>, now: f64) -> SearchStep {
    let marked = at.and_then(|m| m.get("text")).and_then(Value::as_str);
    if q.is_empty() {
        return if marked.is_some() || sent.is_some_and(|v| !v.is_null()) { SearchStep::Forget } else { SearchStep::Rest };
    }
    let since = at.and_then(|m| m.get("at")).and_then(Value::as_f64).filter(|_| marked == Some(q));
    let Some(since) = since else { return SearchStep::Mark };
    if sent_seq(sent, q).is_some() {
        return SearchStep::Rest;
    }
    let left = SEARCH_WAIT - (now - since);
    if left > 0.0 { SearchStep::Wait(left) } else { SearchStep::Send }
}

/// The reply count of the path of `q` when its request went, or `None` when it did not go.
fn sent_seq(sent: Option<&Value>, q: &str) -> Option<u64> {
    let v = sent?;
    (v.get("text").and_then(Value::as_str) == Some(q)).then(|| v.get("seq").and_then(Value::as_u64).unwrap_or(0))
}

/// The 250 ms wait of the FTS request. A changed text records its time, the wait wakes the
/// view when it ends, and then the request goes. An empty text sends nothing.
fn search_wait<S: ShellHost>(s: &S) -> Option<El> {
    let shell = s.shell();
    let q = query(s);
    let hidden = |key: String| el().key(key).size(0.0, 0.0).a11y_hidden();
    Some(match search_step(&q, shell.local(QUERY_AT), shell.local(QUERY_SENT), shell.now) {
        SearchStep::Rest => return None,
        SearchStep::Forget => hidden("query-forget".into()).on_mount(|s: &mut S, _tx: &mut Tx| {
            s.act(Action::Local(QUERY_AT.into(), Value::Null));
            s.act(Action::Local(QUERY_SENT.into(), Value::Null));
        }),
        SearchStep::Mark => hidden(format!("query-mark-{q}")).on_mount(move |s: &mut S, _tx: &mut Tx| {
            let now = s.shell().now;
            s.act(Action::Local(QUERY_AT.into(), json!({"text": q, "at": now})));
            s.act(Action::Local(QUERY_SENT.into(), Value::Null));
        }),
        SearchStep::Wait(left) => {
            let at = ((shell.now + left) * 1000.0).round() as i64;
            hidden(format!("query-wake-{at}")).on_mount(move |_: &mut S, tx: &mut Tx| {
                tx.wake_after(std::time::Duration::from_secs_f64(left.max(0.01)));
            })
        }
        SearchStep::Send => hidden(format!("query-send-{q}")).on_mount(move |s: &mut S, _tx: &mut Tx| {
            let Some(path) = search_path(&q) else { return };
            let seq = s.shell().get_seq(&path);
            s.act(Action::Refresh(path));
            s.act(Action::Local(QUERY_SENT.into(), json!({"text": q, "seq": seq})));
        }),
    })
}

/// One row of the session bank: `id`, title, update time and the `active` flag.
#[derive(Debug, PartialEq)]
pub struct BankRow {
    pub id: String,
    pub title: String,
    pub updated: f64,
    pub active: bool,
}

/// Reads `GET /api/sessions?all=1&limit=80` and drops archived rows, as `refreshBankSessions`
/// does. Each title is `displaySessionListTitle` (`list_title`). With no reply (the read runs
/// or failed) the list is empty, as React `bankSessions`: the Recent list then shows its spinner
/// or its Retry, never the session list of the app.
pub fn bank(v: Option<&Value>, active: Option<&str>) -> Vec<BankRow> {
    let items = v.and_then(|v| v.as_array().or_else(|| v.get("sessions").and_then(Value::as_array)));
    let Some(items) = items else { return Vec::new() };
    items
        .iter()
        .filter(|x| !x.get("archived").and_then(Value::as_bool).unwrap_or(false))
        .filter_map(|x| {
            let id = x.get("id").and_then(Value::as_str)?.to_owned();
            let title = list_title(x);
            let num = |k: &str| x.get(k).and_then(Value::as_f64);
            let updated = num("updated").or_else(|| num("created")).unwrap_or(0.0);
            let flag = x.get("active").and_then(Value::as_bool);
            let active = flag.unwrap_or(Some(id.as_str()) == active);
            Some(BankRow { id, title, updated, active })
        })
        .collect()
}

/// One FTS hit of `GET /api/sessions/search` (`normalizeSessionSearchHits`).
#[derive(Debug, PartialEq)]
pub struct Hit {
    pub id: String,
    pub snippet: String,
    /// The bank row of the session, or null.
    pub row: Value,
}

/// Reads the FTS hits. A row with no `session_id` is dropped, as in React.
pub fn hits(v: &Value) -> Vec<Hit> {
    let Some(items) = v.as_array() else { return Vec::new() };
    items
        .iter()
        .filter_map(|x| {
            let id = x.get("session_id").and_then(Value::as_str)?.trim().to_owned();
            if id.is_empty() {
                return None;
            }
            let snippet = x.get("snippet").and_then(Value::as_str).unwrap_or("").trim().to_owned();
            Some(Hit { id, snippet, row: x["session"].clone() })
        })
        .collect()
}

/// The section header of the Sessions tab (`Section`: `px-1.5 mb-1.5 mt-0.5`).
fn section_head(title: &'static str, spinner: bool) -> El {
    row()
        .key("head")
        .w_full()
        .px(r(0.375))
        .mt(r(0.125))
        .mb(r(0.375))
        .gap(r(0.375))
        .center_y()
        .child(text(title).font(caps_font()).color(faint()).single_line())
        .children(spinner.then(|| icon(&LOADER, 10.0).key("head-spin").color(muted()).looping(rune::LoopSpec::rotation(1.0))))
}

/// The session behind a row of the Sessions tab, for its menu and its rename: the bank row,
/// else the row of the app list, else `hit`, the row that a search hit brings.
fn session_info(shell: &marionette_ui::Shell, id: &str, hit: &Value) -> SessionInfo {
    let banked = shell
        .get(BANK)
        .and_then(|v| v.as_array().or_else(|| v.get("sessions").and_then(Value::as_array)))
        .and_then(|a| a.iter().find(|x| x["id"].as_str() == Some(id)))
        .and_then(SessionInfo::from_api);
    banked
        .or_else(|| shell.sessions.iter().find(|x| x.id == id).cloned())
        .or_else(|| SessionInfo::from_api(hit))
        .unwrap_or_else(|| SessionInfo { id: id.to_owned(), raw: json!({ "id": id }), ..Default::default() })
}

/// The session menu of a row of the Sessions tab (`onContextMenu`), as on a row of the tree.
fn with_menu<S: ShellHost>(e: El, info: SessionInfo) -> El {
    let menu = info.clone();
    e.data(fork::MenuTarget::Session(info)).on_secondary_press(move |s: &mut S, p: rune::PointerPress, _tx: &mut Tx| {
        if !fork::menu_open_for(s, &menu.id) {
            fork::open_menu(s, &menu, [p.x, p.y]);
        }
    })
}

/// "Loading sessions...": `text-ui-11 text-faint italic px-2 py-1 flex items-center gap-1.5`,
/// with `Loader2 size={10} animate-spin shrink-0` (one turn each second).
fn loading_sessions() -> El {
    row().key("loading-sessions").px(r(0.5)).py(r(0.25)).gap(r(0.375)).center_y()
        .child(icon(&LOADER, 10.0).key("loading-sessions-spin").color(faint()).looping(rune::LoopSpec::rotation(1.0)))
        .child(text("Loading sessions...").font(tokens::ui(11.0, 400.0).lh(16.5).tracking(trk()).italic()).color(faint()))
}

/// A Retry line: `text-ui-11 text-muted px-2 py-1` (folder) or `px-1.5 py-1 hover:text-txt`
/// (Recent).
fn retry<S: ShellHost>(words: &'static str, f: impl Fn(&mut S) + 'static) -> El {
    focus(row().key("retry").px(r(0.5)).py(r(0.25)).radius(r(0.25))
        .child(text(words).font(tokens::ui(11.0, 400.0).lh(16.5).tracking(trk())).color(muted()).group_color(colors().txt).single_line()))
        .hover_group()
        .role("button")
        .label(words)
        .cursor(rune::Cursor::Pointer)
        .on_press(move |s: &mut S, _tx: &mut Tx| f(s))
}

/// The CodeGraph tag of a folder row (`text-ui-9 font-medium uppercase tracking-wide`): a
/// spinner while it indexes, else a dot. `ready` and `none` show nothing.
fn codegraph_tag(status: &str) -> Option<El> {
    let label = status::codegraph_label(status)?;
    let busy = matches!(status, "indexing" | "pending");
    let ink = if matches!(status, "unsupported" | "error" | "failed") { faint() } else { colors().warn };
    let mark = if busy {
        icon(&LOADER, 10.0).key("codegraph-spin").color(ink).looping(rune::LoopSpec::rotation(1.0))
    } else {
        el().key("codegraph-dot").size(6.0, 6.0).radius(3.0).fill(ink)
    };
    Some(
        row()
            .key("codegraph")
            .gap(r(0.25))
            .center_y()
            .help(format!("CodeGraph {label}"))
            .label(format!("CodeGraph {label}"))
            .child(mark)
            .child(text(label.to_uppercase()).font(tokens::ui(9.0, 500.0).lh(13.5).tracking(9.0 * 0.025)).color(ink).single_line()),
    )
}

/// An open folder with no sessions: a "New session" row where the sessions go (owner change,
/// not in React). It does what the "+" of the folder row does.
fn new_session_row<S: ShellHost>(folder: &str, action: Action) -> El {
    let glyph = row().key("glyph").w(r(0.75)).h_full().center().child(icon(&PLUS, ICON_PLUS).color(faint()).group_color(colors().txt));
    let words = text("New session").font(title_font()).color(muted()).group_color(colors().txt).truncate().grow(1.0).shrink().min_w(0.0);
    let r0 = row()
        .key("new-session")
        .w_full()
        .h(SESSION_ROW_H)
        .px(r(0.125))
        .gap(r(0.125))
        .center_y()
        .radius(r(0.375))
        .hover_group()
        .hover(colors().panel2)
        .hover_motion(fade(), fade())
        .child(glyph)
        .child(row().key("words").h_full().grow(1.0).shrink().min_w(0.0).pl(r(1.5)).pr(r(0.375)).center_y().child(words));
    focus(r0)
        .role("button")
        .label(format!("New session in {folder}"))
        .cursor(rune::Cursor::Pointer)
        .on_press(move |s: &mut S, _tx: &mut Tx| s.act(action.clone()))
}

/// `Empty`: `text-ui-11 text-faint italic px-1.5 py-1`.
fn empty_line(words: &'static str) -> El {
    row().px(r(0.375)).py(r(0.25))
        .child(text(words).font(tokens::ui(11.0, 400.0).lh(16.5).tracking(trk()).italic()).color(faint()))
}

/// The Sessions tab. With no query: the RECENT section with every session of the bank, in the
/// route order. With a query: the RESULTS section with the FTS hits of the backend, each with
/// its title and the snippet line (`LeftRail.tsx` results list).
fn flat<S: ShellHost>(s: &S) -> El {
    let shell = s.shell();
    let q = query(s);
    let banked = bank(shell.get(BANK), shell.active.as_deref());
    let mut list = col().key("rows").w_full().pb(r(0.5)).gap(r(0.125));
    let head = if let Some(path) = search_path(&q) {
        // While the 250 ms wait or the request runs, React shows only the header spinner. A
        // failed request gives no rows (soft fail).
        let answered = sent_seq(shell.local(QUERY_SENT), &q).is_some_and(|seq| shell.get_seq(&path) > seq);
        let failed = shell.get_error(&path).is_some();
        let reply = answered.then(|| shell.get(&path).filter(|_| !failed).cloned().unwrap_or(Value::Null));
        let loading = reply.is_none();
        if let Some(v) = reply {
            let found = hits(&v);
            if found.is_empty() {
                list = list.child(empty_line("No matches"));
            }
            for h in found {
                // The menu gets the title that the row shows (React does the same).
                let mut info = session_info(shell, &h.id, &h.row);
                let title = list_title(&info.raw);
                info.title = title.clone();
                let spin = switching(shell) == Some(h.id.as_str());
                let mut words = col().w_full().child(title_line(title.clone(), spin));
                if !h.snippet.is_empty() {
                    // `.session-rail [data-session-row] .text-faint`: detail size, muted color.
                    words = words.child(text(h.snippet.clone()).font(age_font()).color(row_faint()).truncate().w_full().min_w(0.0));
                }
                let r0 = col()
                    .key(format!("hit:{}", h.id))
                    .w_full()
                    .min_h(SESSION_ROW_H)
                    .pl(r(1.5))
                    .pr(r(0.5))
                    .justify_center()
                    .radius(6.0)
                    .child(words);
                // `bg-panel2/60` on the row that switches.
                let r0 = if spin { r0.fill(colors().panel2.alpha(0.6)) } else { r0 };
                let tip = if h.snippet.is_empty() { title.clone() } else { format!("{title}\n{}", h.snippet) };
                let id = h.id.clone();
                let b = press::<S>(r0, title.clone(), colors().panel2, move |s: &mut S, _tx: &mut Tx| open_session(s, &id)).help(tip);
                let b = if rows_disabled(shell) { b.opacity(0.6) } else { b };
                // Search results have the menu only. They have no rename field (React).
                list = list.child(with_menu::<S>(b, info));
            }
        }
        section_head("RESULTS", loading)
    } else {
        let pending = shell.get(BANK).is_none() && shell.get_error(BANK).is_none();
        let spinner = pending && banked.is_empty();
        if banked.is_empty() && shell.get(BANK).is_none() && shell.get_error(BANK).is_some() {
            // `bankError`: "Couldn't load sessions. Retry" (`px-1.5 py-1`).
            list = list.child(retry::<S>("Couldn't load sessions. Retry", |s: &mut S| s.act(Action::Refresh(BANK.into()))).px(r(0.375)));
        } else if banked.is_empty() && !pending {
            list = list.child(empty_line("No sessions"));
        }
        for b in banked {
            let info = session_info(shell, &b.id, &Value::Null);
            if let Some(edit) = fork::rename_row(s, &info) {
                list = list.child(edit);
                continue;
            }
            let words = row()
                .w_full()
                .gap(r(0.375))
                .center_y()
                .child(title_line(b.title.clone(), switching(shell) == Some(b.id.as_str())).grow(1.0).shrink().min_w(0.0))
                .child(text(compact_age(shell.now, b.updated)).font(age_font()).color(row_faint()).single_line());
            let r0 = row()
                .key(format!("bank:{}", b.id))
                .w_full()
                .h(SESSION_ROW_H)
                .pl(r(1.5))
                .pr(r(0.5))
                .center_y()
                .radius(6.0)
                .child(words);
            let r0 = if b.active { r0.fill(colors().shell_selection).shadow(1.0, 3.0, Color::BLACK.alpha(0.24)) } else { r0 };
            let hover = if b.active { colors().shell_selection } else { colors().panel2 };
            // Recent rows rename in place on a double click (`beginSessionRename`).
            let (id, title) = (b.id.clone(), b.title.clone());
            let open_id = b.id.clone();
            let r0 = press::<S>(r0, b.title.clone(), hover, move |s: &mut S, _tx: &mut Tx| open_session(s, &open_id));
            let r0 = if rows_disabled(shell) { r0.opacity(0.6) } else { r0 };
            let r0 = with_menu::<S>(r0, info).on_double_press(move |s: &mut S, tx: &mut Tx| fork::begin_rename(s, tx, &id, &title));
            list = list.child(r0);
        }
        section_head("RECENT", spinner)
    };
    col().key("flat").w_full().px(r(0.5)).pt(r(0.75)).child(head).child(list)
}

/// The title line of a Sessions tab row (`relative flex items-center`), with the switch spinner
/// at `absolute -left-4` (1 rem left of the line, so 0.5 rem into the row).
fn title_line(title: String, spin: bool) -> El {
    let lh = r(0.75) * 1.5;
    row()
        .key("title-line")
        .w_full()
        .min_w(0.0)
        .center_y()
        .child(text(title).font(title_font()).color(colors().txt).truncate().grow(1.0).shrink().min_w(0.0))
        .children(spin.then(|| switch_spinner(ICON_SMALL).absolute(-r(1.0), (lh - ICON_SMALL) / 2.0)))
}

/// `isActivityHeadlineText` (`lib/sessionTitleLock.ts`): an activity line (or a wall of them)
/// that must not show as a session title. `features/palette/src/rank.rs` has a second port: a
/// feature crate cannot use another, so change both together.
fn is_activity_headline(text: &str) -> bool {
    const HEADS: &[&str] = &["investigating", "explored", "diagnosing", "inspecting", "planning", "assessing", "still working", "looking", "thinking", "thought", "worked for"];
    let raw = text.trim();
    if raw.is_empty() {
        return false;
    }
    let low = raw.to_lowercase();
    if low == "stopped" || low == "stopped." {
        return true;
    }
    // `\b` after the word: the next char is not a word char.
    let word_end = |rest: &str| !rest.chars().next().is_some_and(|c| c.is_alphanumeric() || c == '_');
    let hit = |line: &str| {
        let l = line.to_lowercase();
        if HEADS.iter().any(|h| l.strip_prefix(h).is_some_and(word_end)) {
            return true;
        }
        // `Working\.\.\.?\b`: a word char must come directly after the dots.
        if let Some(rest) = l.strip_prefix("working..") {
            return !word_end(rest) || rest.strip_prefix('.').is_some_and(|r| !word_end(r));
        }
        // `Ran\s+\d+\s+commands?`
        let mut it = l.split_whitespace();
        it.next() == Some("ran")
            && it.next().is_some_and(|n| !n.is_empty() && n.chars().all(|c| c.is_ascii_digit()))
            && it.next().is_some_and(|w| w.strip_prefix("command").is_some_and(|r| r.is_empty() || r == "s" || word_end(r.strip_prefix('s').unwrap_or(r))))
    };
    let lines: Vec<&str> = raw.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
    match lines.as_slice() {
        [] => false,
        [one] => hit(one),
        all => {
            let n = all.iter().filter(|l| hit(l)).count();
            n >= 2 || (n == 1 && n == all.len())
        }
    }
}

/// `displaySessionListTitle`: the title of a session row. An empty title is "Untitled", and an
/// activity headline is "Untitled" unless the user typed it (the flag `title_user`).
fn list_title(raw: &Value) -> String {
    let user_titled = raw.get("title_user").and_then(Value::as_bool).unwrap_or(false);
    let title = raw.get("title").and_then(Value::as_str).unwrap_or("").trim();
    if title.is_empty() || (!user_titled && is_activity_headline(title)) {
        return "Untitled".into();
    }
    title.to_owned()
}

/// A session row of the tree: a dot, the title and the age, and a trash button that shows on
/// hover. The active row has the selection fill. The trash asks "Delete?" with Yes and No.
fn session_row<S: ShellHost>(s: &S, x: &SessionInfo, runners: &Map<String, Value>, children: &[SessionInfo]) -> El {
    let shell = s.shell();
    let (active, now) = (shell.active.as_deref(), shell.now);
    let confirm = shell.local(CONFIRM).and_then(Value::as_str);
    let title = list_title(&x.raw);
    let on = Some(x.id.as_str()) == active.or(shell.new_chat_in().map(|_| ""));
    let runner = status::runner_of(runners, x);
    let dot = row().key("dot").w(r(0.75)).h_full().center().child(runner_dot::<S>(x, runner, on, status::unread(shell, &x.id)));
    let words = row()
        .key("words")
        .h_full()
        .grow(1.0)
        .shrink()
        .min_w(0.0)
        .pl(r(1.5))
        .pr(r(0.375))
        .gap(r(0.375))
        .center_y()
        .child(text(title.clone()).font(title_font()).color(colors().txt).truncate().grow(1.0).shrink().min_w(0.0))
        .child(text(compact_age(now, x.updated)).font(age_font()).color(row_faint()).single_line());
    let id = x.id.clone();
    let spin = switching(shell) == Some(x.id.as_str());
    let (rename_id, rename_title) = (x.id.clone(), title.clone());
    // The session button has no ring class of its own, so it gets the global `:focus-visible`
    // outline of `index.css` (2 px accent, offset -2 px) on its `rounded` corners.
    let open = row()
        .key(fork::trigger_key(&x.id))
        .h_full()
        .grow(1.0)
        .shrink()
        .min_w(0.0)
        .radius(r(0.25))
        .child(words)
        // `absolute left-2`, centered in the row.
        .children(spin.then(|| switch_spinner(ICON_SMALL).absolute(r(0.5), (SESSION_ROW_H - ICON_SMALL) / 2.0)))
        .opacity(if rows_disabled(shell) { 0.6 } else { 1.0 })
        .focusable(true)
        .focus_ring(2.0, -2.0, colors().accent)
        .role("button")
        .label(title.clone())
        .help(title)
        .cursor(rune::Cursor::Pointer)
        .on_press(move |s: &mut S, _tx: &mut Tx| open_session(s, &id))
        // `onDoubleClick`: rename in place.
        .on_double_press(move |s: &mut S, tx: &mut Tx| fork::begin_rename(s, tx, &rename_id, &rename_title));
    let toggle = (!children.is_empty()).then(|| nest_toggle::<S>(&x.id, children.len(), status::nest_expanded(shell, x, children, runners)));
    let side = if confirm == Some(x.id.as_str()) {
        let small = |label: &'static str, aria: &'static str, ink: Color, weight: f32, action: Vec<Action>| {
            focus(text(label).font(tokens::ui(10.0, weight).lh(15.0).tracking(trk())).color(ink).single_line())
                .role("button")
                .label(aria)
                .cursor(rune::Cursor::Pointer)
                .on_press(move |s: &mut S, _tx: &mut Tx| {
                    for a in &action {
                        s.act(a.clone());
                    }
                })
        };
        let ask = if runner == "running" { "Stop and delete?" } else { "Delete?" };
        let id = x.id.clone();
        let no = small("No", "No, keep the session", muted(), 400.0, vec![Action::Local(CONFIRM.into(), Value::Null)]);
        // React focuses No (`confirmNoRef`). Escape on it closes the question.
        let no = no.autofocus().on_key(move |s: &mut S, k: &KeyEvent, _tx: &mut Tx| {
            if k.key == Key::Escape {
                s.act(Action::Local(CONFIRM.into(), Value::Null));
                return true;
            }
            false
        });
        let yes = small("Yes", "Yes, delete the session", colors().risk, 600.0, vec![
            Action::Local(CONFIRM.into(), Value::Null),
            Action::Post { path: DELETE.into(), body: json!({ "id": id }) },
        ]);
        row()
            .key("confirm")
            .gap(r(0.25))
            .pr(r(0.125))
            .center_y()
            .child(text(ask).font(tokens::ui(10.0, 400.0).lh(15.0).tracking(trk())).color(muted()).single_line())
            .child(yes)
            .child(no)
    } else {
        let id = x.id.clone();
        let b = row().key("delete").size(ICON_SMALL + 2.0 * r(0.125), ICON_SMALL + 2.0 * r(0.125)).center().radius(r(0.25))
            .child(icon(&TRASH, ICON_SMALL).color(faint()).group_color(colors().risk));
        // `text-faint hover:text-risk hover:bg-panel2`: the button is its own hover group for
        // the icon color. It still shows only while the row is hovered.
        focus(b)
            .hover_group_pointer()
            .role("button")
            .label("Delete session")
            .cursor(rune::Cursor::Pointer)
            .hover(colors().panel2)
            .group_opacity(0.0, 1.0)
            .on_press(move |s: &mut S, _tx: &mut Tx| s.act(Action::Local(CONFIRM.into(), Value::String(id.clone()))))
    };
    let info = x.clone();
    let r0 = row()
        .key(format!("session:{}", x.id))
        .data(fork::MenuTarget::Session(x.clone()))
        // `onContextMenu`: the session menu at the pointer, with the focus on the row. A mouse
        // opens it as the button goes down (`fork::on_menu_press`), the Menu key here.
        .on_secondary_press(move |s: &mut S, p: rune::PointerPress, tx: &mut Tx| {
            if !fork::menu_open_for(s, &info.id) {
                tx.focus_when_shown(fork::trigger_key(&info.id), false);
                fork::open_menu(s, &info, [p.x, p.y]);
            }
        })
        .w_full()
        .h(SESSION_ROW_H)
        .px(r(0.125))
        .gap(r(0.125))
        .center_y()
        .radius(r(0.375))
        // `group-hover`: only the pointer shows the delete button. A focused row shows no trash.
        .hover_group_pointer()
        .child(dot)
        .child(open)
        .children(toggle)
        .child(side);
    if on {
        r0.fill(colors().shell_selection).shadow(1.0, 3.0, Color::BLACK.alpha(0.24))
    } else {
        r0.hover(colors().panel2).hover_motion(fade(), fade())
    }
}

/// The dot left of a session row: the green unread dot (`bg-good`), else `RunnerStatusDot`.
/// A run in another session than the open one is a button that stops it (`Stop (free lease
/// slot)`).
fn runner_dot<S: ShellHost>(x: &SessionInfo, runner: &str, active: bool, unread: bool) -> El {
    let dot = |ink: Color| el().key("runner").size(r(0.375), r(0.375)).radius(r(0.1875)).fill(ink);
    if unread && !active && runner != "running" {
        return dot(colors().good).help("Finished while you were away").label("Unread finished session");
    }
    let running = runner == "running";
    if running && !active {
        let id = x.id.clone();
        return focus(dot(colors().accent))
            .role("button")
            .label("Stop background session")
            .help("Stop (free lease slot)")
            .cursor(rune::Cursor::Pointer)
            .on_press(move |s: &mut S, _tx: &mut Tx| s.act(Action::Post { path: fork::INTERRUPT.into(), body: json!({ "session_id": id }) }));
    }
    let tip = match runner {
        "attaching" => "Attaching",
        "running" => "Running",
        _ => "Idle",
    };
    dot(if running { colors().accent } else { colors().muted.alpha(0.5) }).help(tip)
}

/// `NestToggle`: the open or close button of the nested sessions of a parent row
/// (`p-0.5 rounded text-faint hover:text-txt hover:bg-panel2`, chevron 11 px).
fn nest_toggle<S: ShellHost>(parent: &str, count: usize, expanded: bool) -> El {
    let b = row().key("nest-toggle").size(ICON_SMALL + 2.0 * r(0.125), ICON_SMALL + 2.0 * r(0.125)).center().radius(r(0.25))
        .child(icon(if expanded { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, ICON_SMALL).color(faint()).group_color(colors().txt));
    let parent = parent.to_owned();
    focus(b)
        .hover_group_pointer()
        .role("button")
        .expanded(expanded)
        .label(format!("{} {}", if expanded { "Hide" } else { "Show" }, status::nested_label(count)))
        .help(status::nested_label(count))
        .cursor(rune::Cursor::Pointer)
        .hover(colors().panel2)
        .on_press(move |s: &mut S, _tx: &mut Tx| status::toggle_nest(s, &parent, expanded))
}

/// `TreeLine`: a straight line at `left-6`, or a corner on the last row.
fn tree_line(last: bool, h: f32) -> El {
    let ink = colors().edge;
    if last {
        // `rounded-bl-md` is left out: a border here has one radius for all corners.
        el().absolute(r(1.5), 0.0).size(r(0.5), h / 2.0).border_sides([0.0, 0.0, 1.0, 1.0], ink)
    } else {
        el().absolute(r(1.5), 0.0).size(r(0.5), h)
            .child(el().absolute(0.0, 0.0).size(1.0, h).fill(ink))
            .child(el().absolute(0.0, h / 2.0).size(r(0.5), 1.0).fill(ink))
    }
}

/// `NestedSessionRows`: the children of a parent row. Open: one row for each child with a tree
/// line, and a dot while it works or after it failed. Closed: one "N nested sessions" row.
fn nested_rows<S: ShellHost>(s: &S, parent: &SessionInfo, children: &[SessionInfo], runners: &Map<String, Value>) -> El {
    let shell = s.shell();
    let expanded = status::nest_expanded(shell, parent, children, runners);
    if !expanded {
        let h = r(1.5);
        let pid = parent.id.clone();
        let b = row().key("nest-closed").w_full().min_h(h).pl(r(2.75)).pr(r(0.375)).center_y().radius(r(0.25))
            .child(text(status::nested_label(children.len())).font(tokens::ui(11.0, 400.0).lh(16.5).tracking(trk())).color(faint()).group_color(muted()).single_line());
        let b = focus(b).hover_group().role("button").label(status::nested_label(children.len())).cursor(rune::Cursor::Pointer)
            .on_press(move |s: &mut S, _tx: &mut Tx| status::toggle_nest(s, &pid, false));
        return col().key(format!("nested:{}", parent.id)).w_full().child(tree_line(true, h)).child(b);
    }
    let h = r(1.75);
    let mut list = col().key(format!("nested:{}", parent.id)).w_full().role("group").label("Nested sessions");
    for (i, c) in children.iter().enumerate() {
        if let Some(edit) = fork::rename_row(s, c) {
            list = list.child(edit);
            continue;
        }
        let st = status::nest_status(c, runners);
        let title = list_title(&c.raw);
        let on = shell.active.as_deref() == Some(c.id.as_str());
        let tip = match c.raw["nest"]["report"].as_str().filter(|r| !r.is_empty()) {
            Some(rep) => format!("{title}\n{}: {rep}", status::nest_label(&st)),
            None => format!("{title}\n{}", status::nest_label(&st)),
        };
        let words = text(title.clone()).font(tokens::ui(r(0.75), if on { 500.0 } else { 400.0 }).lh(r(0.75) * 1.5).tracking(trk()))
            .color(if on { colors().txt } else { muted() }).group_color(colors().txt).truncate().grow(1.0).shrink().min_w(0.0);
        // The spinner of the row that switches takes the place of the status dot.
        let mark = if switching(shell) == Some(c.id.as_str()) {
            Some(switch_spinner(10.0))
        } else {
            matches!(st.as_str(), "working" | "failed").then(|| {
                let ink = if st == "failed" { colors().risk } else { colors().muted };
                el().size(r(0.375), r(0.375)).radius(r(0.1875)).fill(ink).label(status::nest_label(&st))
            })
        };
        let id = c.id.clone();
        let info = c.clone();
        let b = row().key(fork::trigger_key(&c.id)).w_full().min_h(h).pl(r(2.75)).pr(r(0.375)).gap(r(0.375)).center_y().radius(r(0.25))
            .child(words).children(mark);
        let b = focus(b)
            .hover_group()
            .role("button")
            .label(title)
            .help(tip)
            .cursor(rune::Cursor::Pointer)
            // `aria-disabled={!!switchingSessionId}`: a nested row does not dim for an open folder.
            .opacity(if switching(shell).is_some() { 0.6 } else { 1.0 })
            .on_press(move |s: &mut S, _tx: &mut Tx| open_session(s, &id));
        let row_el = col()
            .key(format!("session:{}", c.id))
            .w_full()
            .data(fork::MenuTarget::Session(c.clone()))
            .on_secondary_press(move |s: &mut S, p: rune::PointerPress, tx: &mut Tx| {
                if !fork::menu_open_for(s, &info.id) {
                    tx.focus_when_shown(fork::trigger_key(&info.id), false);
                    fork::open_menu(s, &info, [p.x, p.y]);
                }
            })
            .child(tree_line(i + 1 == children.len(), h))
            .child(b);
        list = list.child(row_el);
    }
    list
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_folder_name_is_the_last_part_on_each_system() {
        assert_eq!(folder_name("/Users/dev/work/"), "work");
        assert_eq!(folder_name("D:\\dev\\work"), "work");
        assert_eq!(folder_name("C:/dev/work"), "work");
        assert_eq!(folder_name("/"), "/");
    }
    use serde_json::json;

    fn s(id: &str, repo: &str, created: f64) -> SessionInfo {
        SessionInfo { id: id.into(), title: id.into(), repo: repo.into(), created, updated: created, ..Default::default() }
    }

    /// A host that keeps local values and the actions it gets.
    #[derive(Default)]
    pub(crate) struct Rec {
        shell: marionette_ui::Shell,
        spare: rune::TextEdit,
        acts: Vec<Action>,
    }
    impl ShellHost for Rec {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            if let Action::Local(k, v) = &action {
                self.shell.local.insert(k.clone(), v.clone());
            }
            self.acts.push(action);
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            Some(&self.spare)
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.spare
        }
    }

    /// A hit that the bank does not list shows its stored title. The search is forgotten on the
    /// Projects tab, so it runs again on the way back.
    #[test]
    fn a_search_hit_has_its_title_and_a_tab_change_forgets_the_search() {
        fn root(s: &Rec, _: &mut rune::Cx<Rec>) -> El {
            view(s, 272.0)
        }
        let mut r = Rec { spare: rune::TextEdit::new("race"), ..Default::default() };
        let path = search_path("race").unwrap();
        r.shell.store_get(path, Ok(json!([{"session_id": "old", "snippet": "x", "session": {"id": "old", "title": "Fix the race", "archived": true}}])));
        r.shell.local.insert(TAB.into(), json!("sessions"));
        r.shell.local.insert(QUERY_AT.into(), json!({"text": "race", "at": 0.0}));
        r.shell.local.insert(QUERY_SENT.into(), json!({"text": "race", "seq": 0}));
        let mut rt = rune::Runtime::new(r, root, (272.0, 700.0), rune::Env::new(true, 1.0));
        rt.frame(0.0);
        rt.frame(0.5);
        let (x, y) = rt.find("hit:old").expect("the hit shows");
        rt.secondary_down(x, y);
        rt.frame(1.0);
        rt.secondary_up(x, y);
        rt.frame(1.5);
        assert_eq!(rt.state.shell.local(fork::MENU).map(|m| m["title"].clone()), Some(json!("Fix the race")));
        rt.update(|s, _| {
            s.shell.local.insert(TAB.into(), json!("projects"));
        });
        rt.frame(2.0);
        rt.frame(2.5);
        assert_eq!(rt.state.shell.local(QUERY_SENT), Some(&Value::Null));
    }

    /// A row press opens the session and clears its unread dot, but not while another switch
    /// runs or a folder opens (`switchSession`: `if (switchingSessionId || opening) return`).
    #[test]
    fn a_row_press_waits_for_a_switch_and_clears_unread() {
        let opened = |r: &Rec| r.acts.iter().any(|a| matches!(a, Action::OpenSession(id) if id == "s2"));
        let mut r = Rec::default();
        r.shell.local.insert(status::UNREAD.into(), json!({"s2": true}));
        open_session(&mut r, "s2");
        assert!(opened(&r));
        assert!(!status::unread(&r.shell, "s2"));

        let mut r = Rec::default();
        r.shell.local.insert(SWITCHING.into(), json!("s1"));
        r.shell.local.insert(status::UNREAD.into(), json!({"s2": true}));
        open_session(&mut r, "s2");
        assert!(!opened(&r), "a second press during a switch does nothing");
        assert!(status::unread(&r.shell, "s2"));

        let mut r = Rec::default();
        r.shell.local.insert(SWITCHING.into(), json!(""));
        open_session(&mut r, "s2");
        assert!(opened(&r), "an empty id is no switch");

        let mut r = Rec::default();
        r.shell.posting.insert(OPEN_WORKSPACE.into());
        open_session(&mut r, "s2");
        assert!(!opened(&r), "no switch while a folder opens");
    }

    /// The menu of a row asks "Stop and delete?" when the runner feed says it runs, also for a
    /// Sessions tab row that has no `busy` flag.
    #[test]
    fn the_menu_reads_the_runner_feed() {
        let feed = json!({"b": "running", "c": "idle"});
        let feed = feed.as_object().unwrap();
        assert!(fork::menu_running(feed, &s("b", "/w/x", 1.0)));
        assert!(!fork::menu_running(feed, &s("c", "/w/x", 1.0)));
        let mut busy = s("d", "/w/x", 1.0);
        busy.busy = true;
        assert!(fork::menu_running(feed, &busy));
    }

    /// An open folder with no sessions shows "New session" where its sessions go, once its list
    /// has loaded. A folder whose list is still loading shows nothing yet.
    #[test]
    fn an_empty_open_folder_offers_a_new_session() {
        use marionette_ui::Shell;
        use rune::TextEdit;
        use rune::{Env, Runtime};
        #[derive(Default)]
        struct Fake {
            shell: Shell,
            spare: TextEdit,
        }
        impl ShellHost for Fake {
            fn shell(&self) -> &Shell {
                &self.shell
            }
            fn act(&mut self, action: Action) {
                if let Action::Local(k, v) = action {
                    self.shell.local.insert(k, v);
                }
            }
            fn field(&self, _: &str) -> Option<&TextEdit> {
                None
            }
            fn field_mut(&mut self, _: &str) -> &mut TextEdit {
                &mut self.spare
            }
        }
        fn root(s: &Fake, _: &mut rune::Cx<Fake>) -> El {
            view(s, 272.0)
        }
        let shown = |loaded: bool| {
            let mut fake = Fake::default();
            fake.shell.store_get(WORKSPACE.into(), Ok(json!({"repo": "/w/a", "home": "/h", "recents": ["/w/a", "/w/b"]})));
            fake.shell.store_get(folder_path("/w/a"), Ok(json!([{"id": "a1", "title": "a1", "repo": "/w/a", "created": 1.0}])));
            if loaded {
                fake.shell.store_get(folder_path("/w/b"), Ok(json!([])));
            }
            fake.shell.local.insert(OPEN.into(), json!({"/w/a": true, "/w/b": true}));
            let mut rt = Runtime::new(fake, root, (272.0, 700.0), Env::new(true, 1.0));
            for t in 0..4 {
                rt.frame(t as f64 * 0.5);
            }
            rt.presented("new-session").is_some()
        };
        assert!(shown(true), "a loaded empty folder shows New session");
        assert!(!shown(false), "a folder that still loads shows no row");
    }

    #[test]
    fn a_switch_opens_the_folder_of_the_session_only_once() {
        let seen = json!({"active": "a1", "project": "/w/a", "current": "/w/a"});
        assert_eq!(folders_to_open(None, "a1", "/w/a", "/w/a"), ["/w/a"], "the start opens the folder");
        assert!(folders_to_open(Some(&seen), "a1", "/w/a", "/w/a").is_empty(), "a folder that the user shuts stays shut");
        // The session changes before the workspace: the folder that the user left is not touched.
        assert_eq!(folders_to_open(Some(&seen), "b1", "/w/b", "/w/a"), ["/w/b"]);
        assert_eq!(folders_to_open(Some(&seen), "a2", "/w/a", "/w/a"), ["/w/a"]);
        assert_eq!(folders_to_open(Some(&seen), "a1", "/w/a", "/w/c"), ["/w/c"], "an opened folder");
        assert!(folders_to_open(None, "", "", "").is_empty());
    }

    /// Folder A stays open after a switch to a session of folder B.
    #[test]
    fn a_folder_stays_open_after_a_switch() {
        fn root(s: &Rec, _: &mut rune::Cx<Rec>) -> El {
            view(s, 272.0)
        }
        let shown = |switched: bool| {
            let mut r = Rec::default();
            r.shell.store_get(WORKSPACE.into(), Ok(json!({"repo": "/w/a", "home": "/h", "recents": ["/w/a", "/w/b"]})));
            r.shell.sessions = vec![s("a1", "/w/a", 1.0), s("b1", "/w/b", 1.0)];
            r.shell.active = Some("a1".into());
            let mut rt = rune::Runtime::new(r, root, (272.0, 700.0), rune::Env::new(true, 1.0));
            rt.frame(0.0);
            rt.frame(0.5);
            if switched {
                rt.update(|s, _| {
                    s.shell.active = Some("b1".into());
                    s.shell.store_get(WORKSPACE.into(), Ok(json!({"repo": "/w/b", "home": "/h", "recents": ["/w/a", "/w/b"]})));
                });
                rt.frame(1.0);
                rt.frame(1.5);
            }
            rt.state.shell.local(OPEN).cloned()
        };
        assert_eq!(shown(false), Some(json!({"/w/a": true})));
        assert_eq!(shown(true), Some(json!({"/w/a": true, "/w/b": true})));
    }

    #[test]
    fn the_same_search_runs_again_after_a_change_of_the_text() {
        let at = json!({"text": "foo", "at": 10.0});
        let sent = json!({"text": "foo", "seq": 3});
        assert_eq!(search_step("foo", None, None, 10.0), SearchStep::Mark);
        assert_eq!(search_step("foo", Some(&at), Some(&Value::Null), 10.0), SearchStep::Wait(0.25));
        assert_eq!(search_step("foo", Some(&at), Some(&Value::Null), 11.0), SearchStep::Send);
        assert_eq!(search_step("foo", Some(&at), Some(&sent), 11.0), SearchStep::Rest);
        assert_eq!(search_step("", Some(&at), Some(&sent), 12.0), SearchStep::Forget);
        assert_eq!(search_step("", Some(&Value::Null), Some(&Value::Null), 12.0), SearchStep::Rest);
        // The text went to "foob" and back before its request went.
        assert_eq!(search_step("foo", Some(&json!({"text": "foob", "at": 12.0})), Some(&sent), 12.1), SearchStep::Mark);
        assert_eq!(sent_seq(Some(&sent), "foo"), Some(3));
        assert_eq!(sent_seq(Some(&sent), "bar"), None);
    }

    #[test]
    fn a_removed_session_on_screen_hands_over_to_the_newest_left() {
        let mut shell = marionette_ui::Shell::default();
        shell.store_get(WORKSPACE.into(), Ok(json!({"repo": "/w/a", "home": "/h", "recents": ["/w/a", "/w/b"]})));
        let row = |id: &str, repo: &str, created: f64, archived: bool| json!({"id": id, "title": id, "repo": repo, "created": created, "updated": created, "archived": archived});
        shell.store_get(folder_path("/w/a"), Ok(json!([row("a1", "/w/a", 1.0, false), row("a2", "/w/a", 3.0, false), row("a3", "/w/a", 5.0, true), row("a4", "/w/a", 4.0, false)])));
        shell.store_get(folder_path("/w/b"), Ok(json!([row("b1", "/w/b", 1.0, false)])));
        // The newest open row that is not the removed one; an archived row does not count.
        assert!(matches!(after_remove(&shell, "a4", "/w/a"), Action::OpenSession(id) if id == "a2"));
        // The last session of a folder that is not current: a new session in that folder.
        assert!(matches!(after_remove(&shell, "b1", "/w/b"), Action::NewSessionIn(p) if p == "/w/b"));
        // The last session of the current folder: a plain new session.
        shell.store_get(folder_path("/w/a"), Ok(json!([row("a1", "/w/a", 1.0, false)])));
        assert!(matches!(after_remove(&shell, "a1", "/w/a"), Action::NewSession));
    }

    #[test]
    fn compact_age_follows_react() {
        let now = 1_800_000_000.0;
        assert_eq!(compact_age(now, 0.0), "");
        assert_eq!(compact_age(now, now + 120.0), "");
        assert_eq!(compact_age(now, now - 30.0), "now");
        assert_eq!(compact_age(now, now - 41.0 * 60.0), "41m");
        assert_eq!(compact_age(now, now - 3.0 * 3600.0), "3h");
        assert_eq!(compact_age(now, now - 2.0 * 86400.0), "2d");
        assert_eq!(compact_age(now, now - 12.0 * 86400.0), "1w");
        assert_eq!(compact_age(now, now - 27.0 * 86400.0), "3w");
    }

    #[test]
    fn a_created_session_goes_first_in_its_folder_list() {
        let mut shell = marionette_ui::Shell::default();
        shell.get.insert(WORKSPACE.into(), json!({"home": "/Users/dev/home", "repo": "/Users/dev/work", "recents": []}));
        let list = folder_path("/Users/dev/work");
        // No list of the folder yet: nothing to seed (the app list holds the row).
        assert!(seed_created(&shell, &json!({"id": "n", "repo": "/Users/dev/work"})).is_none());
        shell.get.insert(list.clone(), json!([{"id": "a", "active": true, "repo": "/Users/dev/work"}, {"id": "n"}]));
        let (path, rows) = seed_created(&shell, &json!({"id": "n", "repo": "/Users/dev/work/"})).unwrap();
        assert_eq!(path, list);
        assert_eq!(rows, json!([{"id": "n", "active": true, "repo": "/Users/dev/work/"}, {"id": "a", "active": false, "repo": "/Users/dev/work"}]));
        // A row with no folder goes to the current folder.
        let (path, rows) = seed_created(&shell, &json!({"id": "m"})).unwrap();
        assert_eq!(path, list);
        assert_eq!(rows[0], json!({"id": "m", "active": true, "workspace_root": "/Users/dev/work"}));
        // A folder that the rail does not show gets nothing.
        assert!(seed_created(&shell, &json!({"id": "z", "repo": "/elsewhere"})).is_none());
    }

    #[test]
    fn an_opened_folder_is_current_before_the_workspace_loads_again() {
        let mut shell = marionette_ui::Shell::default();
        assert!(workspace_after_open(&shell, &json!({"ok": true, "repo": ""})).is_none());
        shell.get.insert(WORKSPACE.into(), json!({"home": "/Users/dev/home", "repo": "/Users/dev/work", "recents": ["/Users/dev/work"], "branch": "main"}));
        let reply = json!({"ok": true, "repo": "/Users/dev/new", "branch": "", "is_git": true, "codegraph": "indexing"});
        let (path, ws) = workspace_after_open(&shell, &reply).unwrap();
        assert_eq!(path, WORKSPACE);
        assert_eq!(ws, json!({"home": "/Users/dev/home", "repo": "/Users/dev/new", "recents": ["/Users/dev/work"], "branch": "", "is_git": true, "codegraph_status": "indexing"}));
        shell.get.insert(path, ws);
        // The rail now lists the opened folder, so its session list is a want.
        assert!(folder_wants(&shell).contains(&folder_path("/Users/dev/new")));
    }

    #[test]
    fn a_forgotten_folder_leaves_the_list_and_the_current_one_falls_back_to_home() {
        let mut shell = marionette_ui::Shell::default();
        shell.get.insert(WORKSPACE.into(), json!({"home": "/Users/dev/home", "repo": "/Users/dev/work", "recents": ["/Users/dev/work", "/Users/dev/old"], "branch": "main", "is_git": true}));
        // Another folder: the recents change, the current folder stays.
        let (_, ws, fallback) = workspace_after_forget(&shell, "/Users/dev/old", &json!({"ok": true, "recents": ["/Users/dev/work"], "cleared_active": false, "repo": "/Users/dev/work"})).unwrap();
        assert_eq!(fallback, None);
        assert_eq!(ws["repo"], json!("/Users/dev/work"));
        assert_eq!(ws["branch"], json!("main"));
        assert_eq!(ws["recents"], json!(["/Users/dev/work"]));
        // The current folder: Home is the fallback and the current folder at once.
        let (_, ws, fallback) = workspace_after_forget(&shell, "/Users/dev/work/", &json!({"ok": true, "recents": ["/Users/dev/old"], "cleared_active": true, "repo": ""})).unwrap();
        assert_eq!(fallback.as_deref(), Some("/Users/dev/home"));
        assert_eq!(ws["repo"], json!("/Users/dev/home"));
        assert_eq!(ws["branch"], json!(""));
        assert_eq!(ws["is_git"], json!(false));
        shell.get.insert(WORKSPACE.into(), ws);
        assert_eq!(projects(&workspace(shell.get(WORKSPACE), "/x")), vec!["/Users/dev/home".to_owned(), "/Users/dev/old".to_owned()]);
    }

    #[test]
    fn folders_follow_build_projects_list() {
        let all = [s("a", "/Users/dev/work", 10.0), s("c", "/Users/dev/work", 20.0), s("x", "/Users/dev/other", 30.0)];
        let ws = workspace(Some(&json!({"home": "/Users/dev/.pmharness/home", "repo": "/Users/dev/work", "recents": ["/x/old"]})), "/Users/dev");
        let f = folders(&all, &ws, &|_| None);
        // Home, the recent folders, then the current folder. A folder that only a row names
        // (`/Users/dev/other`) gets no row of its own.
        assert_eq!(f.iter().map(|f| f.name.as_str()).collect::<Vec<_>>(), ["Home", "old", "work"]);
        assert!(f[0].sessions.is_empty());
        assert_eq!(f[2].sessions.iter().map(|x| x.id.as_str()).collect::<Vec<_>>(), ["c", "a"]);
        assert!(f[1].sessions.is_empty());
    }

    #[test]
    fn each_folder_takes_its_own_list_without_archived_rows() {
        let ws = workspace(Some(&json!({"home": "/Users/dev/.pmharness/home", "repo": "/Users/dev/work", "recents": ["/Users/dev/work", "/x/old"]})), "/Users/dev");
        let lists = json!({
            folder_path("/x/old"): [
                {"id": "o1", "title": "kept", "workspace_root": "/x/old/", "created": 2.0},
                {"id": "o2", "title": "gone", "workspace_root": "/x/old", "archived": true, "created": 3.0},
                {"id": "o3", "title": "no root", "workspace_root": "", "created": 4.0},
            ],
        });
        let mut live = s("o1", "/x/old", 2.0);
        live.busy = true;
        let f = folders(&[live], &ws, &|p| lists.get(p).cloned());
        assert_eq!(f.iter().map(|f| f.name.as_str()).collect::<Vec<_>>(), ["Home", "work", "old"]);
        let old = &f[2];
        assert_eq!(old.sessions.iter().map(|x| x.id.as_str()).collect::<Vec<_>>(), ["o1"]);
        assert!(old.sessions[0].busy);
        assert_eq!(folder_path("/Users/dev/a b"), "/api/sessions?repo=%2FUsers%2Fdev%2Fa%20b");
    }

    #[test]
    fn path_compare_is_react_repo_paths_equal() {
        assert!(same_path("C:\\Users\\a\\", "c:/users/a"));
        assert!(same_path("/a//b/", "/a/b"));
        assert!(!same_path("", ""));
        assert!(!same_path("/a/b", "/a/bc"));
        assert_eq!(same_path("/a/Api", "/a/api"), !cfg!(target_os = "linux"));
        // A drive root keeps its separator.
        assert!(same_path(&workspace(Some(&json!({"repo": "D:\\"})), "").current, "D:\\"));
        assert_eq!(workspace(Some(&json!({"repo": "/"})), "").current, "/");
    }

    #[test]
    fn home_comes_first_with_no_workspace_data() {
        let f = folders(&[], &workspace(None, "/Users/dev/"), &|_| None);
        assert_eq!(f.len(), 1);
        assert_eq!(f[0].repo, "/Users/dev");
    }

    #[test]
    fn bank_drops_archived_rows_and_reads_title_user() {
        let v = json!([
            {"id": "a", "title": "New session", "updated": 5.0, "active": false},
            {"id": "b", "title": "Planning Q4", "title_user": true, "created": 3.0, "active": true},
            {"id": "c", "title": "gone", "archived": true}
        ]);
        let rows = bank(Some(&v), None);
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[1], BankRow { id: "b".into(), title: "Planning Q4".into(), updated: 3.0, active: true });
        // No reply: no rows, so the Recent list shows its spinner or its Retry.
        assert!(bank(None, Some("x")).is_empty());
    }

    /// `displaySessionListTitle` and `isActivityHeadlineText`.
    #[test]
    fn list_title_follows_react() {
        let t = |v: Value| list_title(&v);
        assert_eq!(t(json!({"title": ""})), "Untitled");
        assert_eq!(t(json!({"title": "  "})), "Untitled");
        assert_eq!(t(json!({"title": "New session"})), "New session");
        assert_eq!(t(json!({"title": " Fix the race "})), "Fix the race");
        assert_eq!(t(json!({"title": "Stopped."})), "Untitled");
        assert_eq!(t(json!({"title": "Planning Q4 launch"})), "Untitled");
        assert_eq!(t(json!({"title": "Planning Q4 launch", "title_user": true})), "Planning Q4 launch");
        assert_eq!(t(json!({"title": "Ran 3 commands"})), "Untitled");
        assert_eq!(t(json!({"title": "Plans for the week"})), "Plans for the week");
        assert_eq!(t(json!({"title": "Explored a\nInvestigating b\nnote"})), "Untitled");
        assert_eq!(t(json!({"title": "Explored a\nnote one\nnote two"})), "Explored a\nnote one\nnote two");
    }

    #[test]
    fn search_path_encodes_like_url_search_params() {
        assert_eq!(search_path("  "), None);
        assert_eq!(search_path(" what is&x ").as_deref(), Some("/api/sessions/search?q=what+is%26x"));
        assert_eq!(search_path("é").as_deref(), Some("/api/sessions/search?q=%C3%A9"));
    }

    #[test]
    fn hits_drop_rows_with_no_session_id() {
        let v = json!([{"session_id": "a", "snippet": " in the repo ", "rank": 1.0}, {"snippet": "x"}, {"session_id": " "}]);
        assert_eq!(hits(&v), vec![Hit { id: "a".into(), snippet: "in the repo".into(), row: Value::Null }]);
        assert!(hits(&json!({"error": "x"})).is_empty());
    }
}
