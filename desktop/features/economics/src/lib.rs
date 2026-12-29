//! The Economics panel of the right board (React `components/EconomicsPane.tsx`).
//!
//! The app draws this view in the board card of tab [`TAB`]. While the card is open, the app
//! fetches each [`WANTS`] path when the card opens and again every [`POLL_MS`].
//!
//! React reads one `/api/economics` path: the one of the selected scope and period. A select
//! change puts the selected report path in `shell.local[wants_key(TAB)]`, and the app fetches it
//! at once and then every `POLL_MS`. The report of the first selection (This repo, All time)
//! stays in `WANTS`: a headless snapshot loads only `WANTS` before its first frame, and the
//! first selection has no select change.

mod durable;
mod fmt;
mod ledger;
mod meters;
mod style;

use marionette_ui::tokens::{colors, rem};
use marionette_ui::shell::wants_key;
use marionette_ui::{Action, ShellHost};
use rune::{Align, Color, El, EscapeBand, Icon, Key, KeyEvent, Live, OverlayTarget, ScrollPos, ScrollSpec, Side, Tx, col, el, icon, row};
use serde_json::{Value, json};
use style::{edge, line, sans};

/// The board tab id of this panel (`marionette_ui::board::TABS`).
pub const TAB: &str = "economics";

/// `GET /api/workspace`: the project root (React `lastSelectedProjectRoot`).
const WORKSPACE: &str = "/api/workspace";
/// `GET /api/usage`: the session usage (React `lib/processUsage.ts`).
const USAGE: &str = "/api/usage";

/// The `GET` paths that this panel reads.
pub const WANTS: &[&str] = &[
    WORKSPACE,
    USAGE,
    FIRST_REPORT,
];

/// The report of the first selection (`scope=repo`, all time). The other reports go through
/// `wants_key(TAB)`.
const FIRST_REPORT: &str = "/api/economics?scope=repo";

/// React polls the report every 10 s (`usePolling(loadEconomics, 10000)`) and the usage every
/// 10 s while idle (`pollIntervalMs`).
pub const POLL_MS: u64 = 10_000;
/// The poll while no session runs a turn: the same as `POLL_MS`.
pub const IDLE_POLL_MS: u64 = POLL_MS;

/// Local keys.
const SCOPE: &str = "economics.scope";
const PERIOD: &str = "economics.period";
/// The type-ahead text of the focused select: `{"select": "scope", "text": "this s"}`.
const TYPEAHEAD: &str = "economics.typeahead";
/// The select whose option menu is open: `"scope"`, `"period"` or nothing.
const MENU: &str = "economics.menu";
/// The same-window layer of the option menus.
const MENUS: OverlayTarget = OverlayTarget::new("marionette.economics.menus");

/// `SCOPES`: value and label.
const SCOPES: &[(&str, &str)] = &[("conversation", "This session"), ("repo", "This repo"), ("all_projects", "All projects")];
/// `PERIODS`: value and label.
const PERIODS: &[(&str, &str)] = &[("all", "All time"), ("30", "Last 30 days")];

/// The period select: `grid-cols-[minmax(0,1fr)_110px]`.
const PERIOD_W: f32 = 110.0;
/// The native select arrow: a 12 px box whose chevron is 9.5 x 5 px. Its center sits 8 px
/// from the outer right edge of the select.
const ARROW: f32 = 12.0;
const ARROW_PAD_R: f32 = 1.0;
/// Chrome draws a select's text about 4 px inside its padding.
const SELECT_TEXT_INSET: f32 = 4.0;
/// The CSS right padding (`px-2`). Chrome draws the arrow in the space after it, so the text
/// stops this far before the arrow (probed 2026-12-10: no text shows below 34 px).
const SELECT_PAD_R: f32 = 7.518;
/// The line box of an 11 px select.
const SELECT_LINE: f32 = 15.0;

static COINS: Icon = Icon {
    name: "lucide-coins",
    view: 24.0,
    body: r#"<path d="M13.744 17.736a6 6 0 1 1-7.48-7.48" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><path d="M15 6h1v4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><path d="m6.134 14.768.866-.5 2 3.464" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="16" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The closed select arrow of Chrome on macOS: a thin chevron.
static ARROW_DOWN: Icon = Icon {
    name: "economics-select-arrow",
    view: 12.0,
    body: r#"<path d="M2.125 4 6 7.875 9.875 4" fill="none" stroke="currentColor" stroke-width="0.92" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Lucide `check`: the mark of the chosen option.
static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The selected scope value.
fn scope<S: ShellHost>(s: &S) -> &str {
    s.shell().local(SCOPE).and_then(Value::as_str).unwrap_or("repo")
}

/// The selected period value: `all` or `30`.
fn period<S: ShellHost>(s: &S) -> &str {
    s.shell().local(PERIOD).and_then(Value::as_str).unwrap_or("all")
}

/// `api.getEconomics(scope, period)`.
fn economics_path(scope: &str, period: &str) -> String {
    if period == "30" { format!("/api/economics?scope={scope}&period=30") } else { format!("/api/economics?scope={scope}") }
}

/// `repoPathsEqual`: the same path, apart from a trailing separator.
fn same_repo(a: &str, b: &str) -> bool {
    a.trim_end_matches(['/', '\\']) == b.trim_end_matches(['/', '\\'])
}

/// Sets a select and asks for the report of the new selection.
fn choose<S: ShellHost>(s: &mut S, which: &str, value: &str) {
    let (scope, period) = if which == "scope" { (value.to_owned(), period(s).to_owned()) } else { (scope(s).to_owned(), value.to_owned()) };
    s.act(Action::Local(if which == "scope" { SCOPE } else { PERIOD }.into(), json!(value)));
    // The app fetches a changed `wants` list at once, with `WANTS`. The first report is in
    // `WANTS`, so the list is empty for it.
    let path = economics_path(&scope, &period);
    let wants = if path == FIRST_REPORT { json!([]) } else { json!([path]) };
    s.act(Action::Local(wants_key(TAB), wants));
}

/// Opens or closes the option menu of a select.
fn toggle_menu<S: ShellHost>(s: &mut S, which: &str) {
    let next = if menu_of(s) == Some(which) { Value::Null } else { json!(which) };
    s.act(Action::Local(MENU.into(), next));
}

/// The select whose option menu is open.
fn menu_of<S: ShellHost>(s: &S) -> Option<&str> {
    s.shell().local(MENU).and_then(Value::as_str)
}

fn close_menu<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(MENU.into(), Value::Null));
}

/// A key on a select: type-ahead on the option labels, and Up / Down to the previous or next
/// option, as Chrome does. Space (with no type-ahead text), Enter and Alt+Up / Alt+Down open or
/// close the option menu.
fn select_key<S: ShellHost>(s: &mut S, which: &'static str, options: &'static [(&'static str, &'static str)], k: &KeyEvent) -> bool {
    let current = if which == "scope" { scope(s) } else { period(s) };
    let at = options.iter().position(|(v, _)| *v == current).unwrap_or(0);
    let typing = s.shell().local(TYPEAHEAD).filter(|v| v["select"] == which).and_then(|v| v["text"].as_str()).unwrap_or("").to_owned();
    let opens = match &k.key {
        Key::Enter => true,
        Key::Up | Key::Down => k.mods.alt,
        Key::Text(t) => t == " " && typing.is_empty(),
        _ => false,
    };
    if opens {
        toggle_menu(s, which);
        return true;
    }
    let next = match &k.key {
        Key::Up => at.checked_sub(1),
        Key::Down => (at + 1 < options.len()).then_some(at + 1),
        Key::Text(t) if !k.mods.cmd && !k.mods.ctrl && !t.is_empty() => {
            let typed = format!("{typing}{}", t.to_lowercase());
            let find = |prefix: &str| options.iter().position(|(_, l)| l.to_lowercase().starts_with(prefix));
            let found = find(&typed).map(|i| (i, typed.clone())).or_else(|| {
                let last = t.to_lowercase();
                find(&last).map(|i| (i, last))
            });
            let text = found.as_ref().map_or(String::new(), |(_, t)| t.clone());
            s.act(Action::Local(TYPEAHEAD.into(), json!({"select": which, "text": text})));
            found.map(|(i, _)| i)
        }
        _ => return false,
    };
    if let Some(i) = next
        && i != at
    {
        choose(s, which, options[i].0);
    }
    true
}

/// A native select: `rounded border border-edge/60 bg-panel2/40 px-2 py-1.5 text-ui-11`. A press
/// opens its option menu, as a native select does.
fn select<S: ShellHost>(s: &S, which: &'static str, label: &'static str, options: &'static [(&'static str, &'static str)], value: &str) -> El {
    let words = options.iter().find(|(v, _)| *v == value).map_or(options[0].1, |(_, l)| *l);
    let key = format!("select-{which}");
    let mut out = el()
        .key(key.clone())
        .role("combobox")
        .label(label)
        .focusable(true)
        .no_focus_ring()
        .cursor(rune::Cursor::Default)
        .h(rem(0.375) * 2.0 + SELECT_LINE + 2.0)
        .radius(rem(0.25))
        .border(1.0, edge(0.6))
        .fill(colors().panel2.alpha(0.4))
        .pl(rem(0.5) + SELECT_TEXT_INSET + style::BORDER)
        .pr(ARROW_PAD_R + style::BORDER)
        .on_focus_change(|s: &mut S, _on: bool, _tx: &mut Tx| s.act(Action::Local(TYPEAHEAD.into(), Value::Null)))
        .on_key(move |s: &mut S, k: &KeyEvent, _tx: &mut Tx| select_key(s, which, options, k))
        .on_press(move |s: &mut S| toggle_menu(s, which))
        .on_layout_any(move |[_, _, w, _], tx: &mut Tx| {
            SELECT_W.with(|m| m.borrow_mut().insert(which, w));
            tx.live_only();
        })
        .child(
            row()
                .w_full()
                .h_full()
                .items_center()
                // `text-txt` at 400.
                // Chrome clips the text with no ellipsis, `SELECT_PAD_R` before the arrow.
                .child(el().grow(1.0).min_w(0.0).mr(SELECT_PAD_R).clip_x().child(line(words, sans(11.0, 400.0), colors().txt)))
                .child(icon(&ARROW_DOWN, ARROW).color(colors().txt).shrink_by(0.0)),
        );
    if menu_of(s) == Some(which) {
        // A press outside the menu closes it. The scrim also covers the select, so a second
        // press on the select closes the menu.
        let scrim = el()
            .key(format!("{key}-scrim"))
            .anchored_backdrop(key.clone())
            .w_full()
            .h_full()
            .focusable(false)
            .hover_passes_below()
            .press_focuses_below()
            .a11y_hidden()
            .on_press(|s: &mut S, tx: &mut Tx| {
                tx.instant();
                close_menu(s);
            });
        let chosen = options.iter().position(|(v, _)| *v == value).unwrap_or(0);
        let menu = option_menu::<S>(which, label, options, value)
            .escape_band(EscapeBand::POPOVER)
            .on_escape(|s: &mut S, tx: &mut Tx| {
                tx.instant();
                close_menu(s);
            })
            // The menu is `popup_dx` + `INSET` wider than the select. Its end sits on the select
            // end, then `offset` moves it right by `INSET`, so its text is on the select text. A
            // start anchor moved the menu of the right select left, to keep it in the window.
            .anchored(key, Side::Bottom, Align::End, 0.0)
            .anchored_margin(0.0)
            .anchored_round()
            .offset(popup::INSET, popup_dy(chosen));
        out = out.portal(MENUS, scrim).portal(MENUS, menu);
    }
    out
}

/// The macOS popup menu of a select. Chromium shows the option list of a `<select>` as a system
/// menu, and a screenshot of the page does not hold it. These values copy the system menu of
/// macOS in the dark appearance: the select font size, a check column, the chosen row over the
/// select text, and a blue row under the pointer.
mod popup {
    /// The space above the first row and below the last row.
    pub const PAD_Y: f32 = 5.0;
    /// The height of one row at an 11 px font.
    pub const ROW_H: f32 = 18.0;
    /// The inset of the row highlight from the menu edges.
    pub const INSET: f32 = 5.0;
    /// The check column. The text starts after it.
    pub const CHECK_COL: f32 = 18.0;
    /// The space after the text.
    pub const PAD_R: f32 = 14.0;
    /// The menu corner and the highlight corner.
    pub const RADIUS: f32 = 8.0;
    pub const ROW_RADIUS: f32 = 4.0;
}

/// The menu fill, border, text and row highlight of the dark appearance.
fn popup_fill() -> Color {
    marionette_ui::tokens::hex("#2b2b2dfa")
}
fn popup_border() -> Color {
    Color::WHITE.alpha(0.14)
}
fn popup_text() -> Color {
    Color::WHITE.alpha(0.87)
}
fn popup_highlight() -> Color {
    marionette_ui::tokens::hex("#0a63d6")
}

thread_local! {
    /// The laid-out width of each select. The menu is at least as wide as its select.
    static SELECT_W: std::cell::RefCell<std::collections::HashMap<&'static str, f32>> = std::cell::RefCell::new(std::collections::HashMap::new());
}

/// The x shift of the menu: the option text sits on the select text.
fn popup_dx() -> f32 {
    popup::INSET + popup::CHECK_COL - (style::BORDER + rem(0.5) + SELECT_TEXT_INSET)
}

/// The y shift of the menu from the select bottom: the chosen row sits on the select.
fn popup_dy(chosen: usize) -> f32 {
    let select_h = rem(0.375) * 2.0 + SELECT_LINE + 2.0;
    -(select_h / 2.0 + popup::PAD_Y + chosen as f32 * popup::ROW_H + popup::ROW_H / 2.0)
}

/// The option list of an open select, as the macOS popup menu (see [`popup`]).
fn option_menu<S: ShellHost>(which: &'static str, label: &'static str, options: &'static [(&'static str, &'static str)], value: &str) -> El {
    let select_w = SELECT_W.with(|m| m.borrow().get(which).copied()).unwrap_or(PERIOD_W);
    let mut menu = col()
        .key(format!("select-{which}-menu"))
        .role("listbox")
        .label(label)
        .min_w(select_w + popup_dx() + popup::INSET)
        .py(popup::PAD_Y)
        .fill(popup_fill())
        .border(1.0, popup_border())
        .radius(popup::RADIUS)
        .shadow(16.0, 30.0, Color::BLACK.alpha(0.35))
        .shadow(1.0, 3.0, Color::BLACK.alpha(0.3))
        .on_press(|_: &mut S| {});
    for (v, l) in options {
        let mark = if *v == value { icon(&CHECK, 10.0).color(popup_text()) } else { el().size(10.0, 10.0) };
        menu = menu.child(
            row()
                .key(format!("option-{v}"))
                .role("option")
                .label(*l)
                .focusable(true)
                .no_focus_ring()
                .cursor(rune::Cursor::Default)
                .h(popup::ROW_H)
                .mx(popup::INSET)
                .pr(popup::PAD_R)
                .radius(popup::ROW_RADIUS)
                .items_center()
                .hover(popup_highlight())
                .on_press(move |s: &mut S| {
                    close_menu(s);
                    choose(s, which, v);
                })
                .child(row().w(popup::CHECK_COL).shrink_by(0.0).justify_center().child(mark))
                .child(line(*l, sans(11.0, 400.0), popup_text()).single_line()),
        );
    }
    menu
}

/// The pane title: `px-3 py-2 border-b`, a coins icon and "Economics".
fn title() -> El {
    let c = colors();
    row()
        .key("economics-title")
        .w_full()
        .px(rem(0.75))
        .py(rem(0.5))
        .items_center()
        .border_sides([0.0, 0.0, style::BORDER, 0.0], marionette_ui::tokens::panel_border())
        .pb(rem(0.5) + style::BORDER)
        .child(
            row()
                .gap(rem(0.375))
                .items_center()
                .child(icon(&COINS, 11.0).color(c.faint))
                .child(line("Economics", sans(10.0, 500.0), c.muted)),
        )
}

/// A status line of the body: `px-3 py-3 text-ui-11 text-muted`.
fn status(words: String) -> El {
    el().w_full().px(rem(0.75)).py(rem(0.75)).child(line(words, sans(11.0, 400.0), colors().muted))
}

/// The usage read: loading, unavailable or ready (`ProcessUsageSnapshot.status`).
enum UsageRead {
    Loading,
    Unavailable,
    Ready,
}

fn usage_read<S: ShellHost>(s: &S) -> UsageRead {
    usage_phase(s.shell())
}

/// The retries of `processUsage` (`STARTUP_RETRIES` of the status bar, which runs them).
const STARTUP_RETRIES: u64 = 3;

/// `processUsage.status`: an unavailable or failed read stays `loading` while startup or
/// manual retries are left for the active session (the shared `statusbar.usage_retry` state).
fn usage_phase(sh: &marionette_ui::Shell) -> UsageRead {
    let failed = sh.get_error(USAGE).is_some();
    let unavailable = match sh.get(USAGE) {
        None if !failed => return UsageRead::Loading,
        None => true,
        Some(v) => {
            let off = |p: &str| v.pointer(p).and_then(Value::as_str) == Some("unavailable");
            failed || v.get("session").is_none_or(Value::is_null) || off("/session_total/read_status") || (v.get("session_total").is_none() && off("/session/read_status"))
        }
    };
    if !unavailable {
        return UsageRead::Ready;
    }
    let session = sh.active.clone().unwrap_or_default();
    let attempts = sh.local(USAGE_RETRY).filter(|r| r["session"].as_str() == Some(session.as_str())).and_then(|r| r["attempts"].as_u64()).unwrap_or(0);
    if attempts < STARTUP_RETRIES { UsageRead::Loading } else { UsageRead::Unavailable }
}

/// The startup retry state of the status bar (`features/statusbar`, `USAGE_RETRY`). This crate
/// does not depend on that crate, so it copies the name and the "never" due time.
const USAGE_RETRY: &str = "statusbar.usage_retry";
const NEVER: f64 = 1e300;

/// `refreshProcessUsage({manual: true})`: the retry count starts again, and the next retry
/// waits for the reply of this read (the same reset as the status bar Retry).
fn manual_usage_retry<S: ShellHost>(s: &mut S) {
    let session = s.shell().active.clone().unwrap_or_default();
    let seq = s.shell().get_seq(USAGE);
    s.act(Action::Local(USAGE_RETRY.into(), json!({"session": session, "attempts": 0, "seq": seq, "at": NEVER})));
    s.act(Action::Refresh(USAGE.into()));
}

/// `{seq, session}`: the reply count of the session report and the session that was active
/// when that reply came.
const SESSION_SEEN: &str = "economics.session_seen";

/// `{root, path, seq}`: the project of the panel when it changed, or the Retry press, with the
/// reply count of `path` at that time.
const ASKED: &str = "economics.asked";

/// `loadFailed`: a failed read, or a reply for another project, counts only when it came after
/// the project change or the Retry press. Before that the panel shows that it updates.
fn load_failed(asked: Option<&Value>, root: &str, path: &str, seq: u64, bad: bool) -> bool {
    let Some(a) = asked.filter(|_| bad) else { return bad };
    let is = |k: &str, v: &str| a.get(k).and_then(Value::as_str) == Some(v);
    if !is("root", root) {
        return false;
    }
    !is("path", path) || a.get("seq").and_then(Value::as_u64).is_none_or(|at| seq > at)
}

fn set_asked<S: ShellHost>(s: &mut S, root: &str, path: &str) {
    let seq = s.shell().get_seq(path);
    s.act(Action::Local(ASKED.into(), json!({"root": root, "path": path, "seq": seq})));
}

/// `sessionStale`: the shown session report came while another session was active. A new good
/// reply (`seq` past the stored one, no error) is not stale: the view stores its session at
/// once. A failed read counts in `seq` too, so it keeps the stored session.
fn session_stale(stored: Option<&Value>, seq: u64, failed: bool, active: &str) -> bool {
    let Some(v) = stored else { return false };
    if v.get("seq").and_then(Value::as_u64) != Some(seq) && !failed {
        return false;
    }
    v.get("session").and_then(Value::as_str) != Some(active)
}

/// The panel body. It fills the card below the card header.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let scope_v = scope(s);
    let period_v = period(s);
    let root = s.shell().get(WORKSPACE).and_then(|w| w.get("repo")).and_then(Value::as_str).unwrap_or("");
    let label = root.split(['/', '\\']).rfind(|p| !p.is_empty()).unwrap_or("this repo");
    let report = s.shell().get(&economics_path(scope_v, period_v));
    // `economicsMatchesSelection`: the reply is a report for this scope, root and period.
    let matches = report.is_some_and(|d| {
        d.get("available").is_some()
            && d.get("scope").and_then(Value::as_str).is_none_or(|sc| sc == scope_v)
            && (root.is_empty() || d.get("repo").and_then(Value::as_str).is_some_and(|r| same_repo(r, root)))
            && if period_v == "30" { d["window_days"].as_f64() == Some(30.0) } else { d["window_days"].as_f64().is_none_or(|w| w == 0.0) }
    });
    // `loadFailed`: the read failed, or it answered for another repo, scope or period.
    let path = economics_path(scope_v, period_v);
    let asked = s.shell().local(ASKED);
    let load_failed = load_failed(asked, root, &path, s.shell().get_seq(&path), s.shell().get_error(&path).is_some() || (report.is_some() && !matches));
    let session_all = scope_v == "conversation" && period_v == "all";
    // `reportCurrent`: a session report is current only for the session it came in.
    let active = s.shell().active.clone().unwrap_or_default();
    let seq = s.shell().get_seq(&path);
    let stored = s.shell().local(SESSION_SEEN);
    let failed = s.shell().get_error(&path).is_some();
    let stale = scope_v == "conversation" && report.is_some() && session_stale(stored, seq, failed, &active);
    let current = matches && !stale;

    let selects = row()
        .key("economics-selects")
        .w_full()
        .px(rem(0.75))
        .pt(rem(0.75))
        .pb(rem(0.5))
        .gap(rem(0.5))
        .child(select(s, "scope", "Economics ownership", SCOPES, scope_v).w(0.0).grow(1.0).min_w(0.0))
        .child(select(s, "period", "Economics period", PERIODS, period_v).w(PERIOD_W));

    let mut body = col().key("economics-body").w_full();
    if scope_v == "conversation" && report.is_some() && !failed && stored.and_then(|v| v.get("seq")).and_then(Value::as_u64) != Some(seq) {
        let mark = format!("economics-session-seen:{path}:{seq}");
        body = body.child(el().key(mark).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
            let active = s.shell().active.clone().unwrap_or_default();
            s.act(Action::Local(SESSION_SEEN.into(), json!({"seq": seq, "session": active})));
        }));
    }
    if !root.is_empty() && asked.and_then(|a| a.get("root")).and_then(Value::as_str) != Some(root) {
        // The first project of the panel has no older reply, so each of its replies counts.
        let (root, path, first) = (root.to_owned(), path.clone(), asked.is_none());
        body = body.child(el().key(format!("economics-asked:{root}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
            set_asked(s, &root, if first { "" } else { &path });
        }));
    }
    if session_all {
        let usage = usage_read(s);
        match usage {
            UsageRead::Loading => {
                body = body.child(el().w_full().px(rem(0.75)).py(rem(0.5)).child(line("Loading usage\u{2026}", sans(11.0, 400.0), c.faint)));
            }
            UsageRead::Unavailable => {
                body = body.child(
                    el().key("usage-retry")
                        .role("button")
                        .focusable(true)
                        .focus_ring(2.0, -2.0, c.accent)
                        .px(rem(0.75))
                        .py(rem(0.5))
                        .hover_group_pointer()
                        .on_press(|s: &mut S| manual_usage_retry(s))
                        .child(line("Session usage is incomplete or unavailable. Retry", sans(11.0, 400.0), c.muted).group_color(c.txt)),
                );
            }
            UsageRead::Ready => {}
        }
        let u = s.shell().get(USAGE);
        let ledger = u.and_then(|u| u.get("ledger"));
        if ledger::has_ledger(ledger) {
            body = body.child(ledger::view(ledger.unwrap_or(&Value::Null)));
        } else if let Some(m) = meters::session_meters(u).filter(meters::worth_showing) {
            body = body.child(meters::view(&m));
        }
    }
    if !current {
        body = body.child(if root.is_empty() {
            status("Select a project to see its economics.".into())
        } else if load_failed {
            let (path, root) = (path.clone(), root.to_owned());
            el().key("economics-retry")
                .role("button")
                .focusable(true)
                .focus_ring(2.0, -2.0, c.accent)
                .w_full()
                .px(rem(0.75))
                .py(rem(0.75))
                .hover_group_pointer()
                .on_press(move |s: &mut S| {
                    set_asked(s, &root, &path);
                    s.act(Action::Refresh(path.clone()));
                })
                .child(line(format!("Couldn't load economics for {label}. Retry"), sans(11.0, 400.0), c.muted).group_color(c.txt))
        } else {
            status(format!("Updating {label}\u{2026}"))
        });
    }
    // `economics && (reportCurrent || !loadFailed)`: the current report, or the last one at
    // `opacity-50` while the selected report loads.
    if let Some(data) = report.filter(|_| current) {
        LAST.with(|l| *l.borrow_mut() = Some((root.to_owned(), data.clone())));
        body = body.child(el().key("economics-report").w_full().child(durable::view(s, data, !session_all)));
    } else if let Some(data) = report.filter(|_| matches && !load_failed) {
        // The report of the previous session at `opacity-50` until this session's reply comes.
        body = body.child(el().key("economics-report").w_full().opacity(0.5).child(durable::view(s, data, !session_all)));
    } else if !load_failed
        // A project change drops the report of the old project (`setEconomics(cache ?? null)`).
        && let Some(prev) = LAST.with(|l| l.borrow().as_ref().filter(|(r, _)| same_repo(r, root)).map(|(_, d)| d.clone()))
    {
        body = body.child(el().key("economics-report").w_full().opacity(0.5).child(durable::view(s, &prev, !session_all)));
    }

    col()
        .key("economics-panel")
        .w_full()
        .h_full()
        .child(title())
        .child(selects)
        .child(scroller(body))
}

/// `::-webkit-scrollbar` of `index.css`: a 7 px gutter while the content overflows, and a
/// `#2c3036` thumb with radius 4 in it.
const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws.
const BAR_MIN: f32 = 18.0;

/// The scroll bar of the body. The scroll offset moves it without a new view.
struct Bar {
    gutter: Live<f32>,
    top: Live<[f32; 2]>,
    height: Live<f32>,
}

thread_local! {
    /// The last report that matched the selection (React keeps it in `economics` state).
    /// The project root and the last report that matched the selection there (React keeps it
    /// in `economics` state until the project changes).
    static LAST: std::cell::RefCell<Option<(String, Value)>> = const { std::cell::RefCell::new(None) };
    static BAR: Bar = Bar { gutter: Live::new(0.0), top: Live::new([0.0, 0.0]), height: Live::new(0.0) };
}

/// `flex-1 min-h-0 overflow-y-auto`: the body scrolls, with the React scroll bar.
fn scroller(body: El) -> El {
    let (gutter, top, height) = BAR.with(|b| (b.gutter.clone(), b.top.clone(), b.height.clone()));
    let (g, t, h) = (gutter.clone(), top.clone(), height.clone());
    let view = col()
        .key("economics-scroll")
        .w(0.0)
        .grow(1.0)
        .h_full()
        .min_w(0.0)
        .scroll(ScrollSpec::default())
        .on_scroll_offset(move |at: ScrollPos| {
            let (offset, max, port) = (at.offset[1], at.max[1], at.viewport[1]);
            if max <= 0.5 || port <= 0.0 {
                g.set(0.0);
                h.set(0.0);
                return;
            }
            let thumb = (port * port / (port + max)).max(BAR_MIN).min(port);
            g.set(BAR_W);
            h.set(thumb);
            t.set([0.0, (offset / max).clamp(0.0, 1.0) * (port - thumb)]);
        })
        .child(body);
    let thumb = el()
        .key("economics-thumb")
        .pin(Some(0.0), Some(0.0), Some(0.0), None)
        .radius(BAR_RADIUS)
        .fill(colors().edge)
        .live_height(&height)
        .live_offset(&top);
    let bar = el().key("economics-bar").h_full().shrink_by(0.0).clip_y().live_width(&gutter).child(thumb);
    row().key("economics-scroll-row").w_full().grow(1.0).min_h(0.0).child(view).child(bar)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failure_counts_only_after_the_project_change_or_the_retry() {
        assert!(load_failed(None, "/a", "/p", 1, true));
        assert!(!load_failed(None, "/a", "/p", 1, false));
        let asked = json!({"root": "/a", "path": "/p", "seq": 3});
        // The report of the old project is still here.
        assert!(!load_failed(Some(&asked), "/b", "/p", 3, true));
        assert!(!load_failed(Some(&asked), "/a", "/p", 3, true));
        assert!(load_failed(Some(&asked), "/a", "/p", 4, true));
        // Another scope has its own replies.
        assert!(load_failed(Some(&asked), "/a", "/q", 1, true));
    }

    #[test]
    fn a_session_report_is_stale_after_a_switch_until_a_new_reply() {
        let seen = json!({"seq": 4, "session": "s1"});
        assert!(!session_stale(Some(&seen), 4, false, "s1"));
        assert!(session_stale(Some(&seen), 4, false, "s2"));
        assert!(!session_stale(Some(&seen), 5, false, "s2"), "a new reply belongs to the active session");
        assert!(session_stale(Some(&seen), 5, true, "s2"), "a failed read does not");
        assert!(!session_stale(None, 4, false, "s2"));
    }

    #[test]
    fn usage_stays_loading_while_retries_are_left() {
        let mut sh = marionette_ui::Shell { active: Some("s1".into()), ..Default::default() };
        assert!(matches!(usage_phase(&sh), UsageRead::Loading));
        sh.get.insert(USAGE.into(), json!({"session": null}));
        assert!(matches!(usage_phase(&sh), UsageRead::Loading), "no retry used yet");
        sh.local.insert(USAGE_RETRY.into(), json!({"session": "s1", "attempts": 3}));
        assert!(matches!(usage_phase(&sh), UsageRead::Unavailable));
        sh.local.insert(USAGE_RETRY.into(), json!({"session": "s0", "attempts": 3}));
        assert!(matches!(usage_phase(&sh), UsageRead::Loading), "another session's count does not apply");
        sh.local.insert(USAGE_RETRY.into(), json!({"session": "s1", "attempts": 3}));
        sh.get.insert(USAGE.into(), json!({"session": {"id": "s1"}, "session_total": {"read_status": "complete"}}));
        assert!(matches!(usage_phase(&sh), UsageRead::Ready));
        sh.get_errors.insert(USAGE.into(), "timeout".into());
        assert!(matches!(usage_phase(&sh), UsageRead::Unavailable), "a failed read is unavailable");
    }
}
