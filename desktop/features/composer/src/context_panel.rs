//! The context usage panel at the top of the composer card (React `ComposerDock.tsx`,
//! `data-testid="context-usage-panel"`). The context ring opens and closes it
//! (`Action::Command("context-details")` toggles `shell::CONTEXT_DETAILS`).

use super::compact::{COMPACT, compact_now};
use super::{BORDER, CHEVRON_DOWN, Fit, body, card_radius, hovered, track_hover};
use marionette_ui::shell::CONTEXT_DETAILS;
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Color, El, Icon, Tx, col, el, icon, row, text};
use serde_json::Value;

pub(crate) static LOADER: Icon = Icon {
    name: "lucide-loader-circle",
    view: 24.0,
    body: r#"<path d="M21 12a9 9 0 1 1-6.219-8.56" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};

/// `CONTEXT_USAGE_COLORS` (Tailwind 3 `-500` colors), one for each category by its index.
const SEGMENT: [&str; 8] = ["#3b82f6", "#10b981", "#a855f7", "#f59e0b", "#14b8a6", "#f43f5e", "#ec4899", "#6366f1"];

fn segment(i: usize) -> Color {
    tokens::hex(SEGMENT[i % SEGMENT.len()])
}

/// `text-ui-N` with the body line height (1.5).
const fn ui(size: f32, weight: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * 1.5)
}
/// `font-mono text-ui-N`. The Rune system mono advance is about 0.0145 em wider than the one of
/// Chromium (`ui-monospace`), as `features/state` measures: "Summarized conversation" at 11 px was
/// 339 device px here and 331 in React. The letter spacing takes the difference back.
fn mono(size: f32, weight: f32) -> TextStyle {
    tokens::mono(size, weight).lh(size * 1.5).tracking(tokens::rem(0.8125) * 0.005 - MONO_EXTRA * size)
}
const MONO_EXTRA: f32 = 0.0145;

/// True while the panel shows.
pub(crate) fn is_open<S: ShellHost>(s: &S) -> bool {
    s.shell().local(CONTEXT_DETAILS).and_then(Value::as_bool).unwrap_or(false)
}

/// Closes the panel (`onSetShowContextPanel(false)`).
pub(crate) fn close<S: ShellHost>(s: &mut S) {
    if is_open(s) {
        s.act(Action::Local(CONTEXT_DETAILS.into(), Value::Bool(false)));
    }
}

/// Escape on the ring or in the panel closes the panel and gives the focus to the ring
/// (`closeContextOnEscape`).
pub(crate) fn on_escape_key<S: ShellHost>(s: &mut S, key: &rune::KeyEvent, tx: &mut Tx) -> bool {
    if key.key != rune::Key::Escape || !is_open(s) {
        return false;
    }
    close(s);
    tx.focus("context", true);
    true
}

/// `formatTokenK`: thousands with `digits` decimals.
fn token_k(tokens: f64, digits: usize) -> String {
    let t = if tokens.is_finite() { tokens } else { 0.0 };
    format!("{:.*}", digits, t / 1000.0)
}

/// `contextUsagePercent`.
fn percent(total: f64, limit: f64) -> i64 {
    if !total.is_finite() || !limit.is_finite() || limit <= 0.0 {
        return 0;
    }
    ((total / limit) * 100.0).round().clamp(0.0, 100.0) as i64
}

/// `formatHonestyCount`.
fn honesty_count(n: f64) -> String {
    if !n.is_finite() || n <= 0.0 {
        return "0".into();
    }
    let one = |x: f64| {
        let s = format!("{x:.1}");
        s.strip_suffix(".0").map(str::to_owned).unwrap_or(s)
    };
    if n >= 999_950.0 {
        format!("{}M", one(n / 1_000_000.0))
    } else if n >= 1000.0 {
        format!("{}k", one(n / 1000.0))
    } else {
        format!("{}", n.round() as i64)
    }
}

/// `formatHonestyUsd`.
fn honesty_usd(usd: f64) -> String {
    if usd < 0.001 {
        format!("~${usd:.4}")
    } else if usd < 0.01 {
        format!("~${usd:.3}")
    } else {
        format!("~${usd:.2}")
    }
}

fn positive(v: &Value, key: &str) -> f64 {
    v.get(key).and_then(Value::as_f64).filter(|x| x.is_finite() && *x > 0.0).unwrap_or(0.0)
}

/// `normalizeContextUsage` with the `available` and session checks of `fetchContextUsage`:
/// the usage, or none (the panel then shows its loading row).
pub(crate) fn usage<'a>(v: Option<&'a Value>, session: Option<&str>) -> Option<&'a Value> {
    let v = v?;
    if v.get("available").and_then(Value::as_bool) != Some(true) || v.get("session_id").and_then(Value::as_str) != session {
        return None;
    }
    let total = v.get("total").and_then(Value::as_f64).filter(|t| t.is_finite() && *t >= 0.0)?;
    let limit = v.get("limit").and_then(Value::as_f64).filter(|l| l.is_finite() && *l > 0.0)?;
    let _ = (total, limit);
    let cats = v.get("categories")?.as_array()?;
    let valid = cats.iter().all(|c| {
        c.get("name").and_then(Value::as_str).is_some_and(|n| !n.trim().is_empty())
            && c.get("tokens").and_then(Value::as_f64).is_some_and(|t| t.is_finite() && t >= 0.0)
    });
    valid.then_some(v)
}

/// The close control of the header: `p-0.5 rounded`, `text-faint`; on hover `text-muted` and
/// `bg-panel2`.
fn close_button<S: ShellHost>(s: &S, glyph: &'static Icon, size: f32) -> El {
    let c = colors();
    let hot = hovered(s, "context-close");
    let b = row()
        .key("context-close")
        .role("button")
        .label("Close")
        .padding(tokens::rem(0.125))
        .radius(tokens::rem(0.25))
        .fill(if hot { c.panel2 } else { Color::TRANSPARENT })
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .child(icon(glyph, size).color(if hot { c.muted } else { c.faint }))
        .on_press(|s: &mut S, tx: &mut Tx| {
            close(s);
            tx.focus("context", false);
        });
    track_hover::<S>(b, "context-close")
}

/// The panel: `p-3.5 bg-panel border-b border-edge text-ui-11.5 rounded-t-2xl`.
pub(crate) fn view<S: ShellHost>(s: &S, usage: Option<&Value>, fit: Fit) -> El {
    let c = colors();
    let r = card_radius() - BORDER;
    let frame = |inner: El| {
        inner
            .key("context-usage-panel")
            .w_full()
            .padding(tokens::rem(0.875))
            .fill(c.panel)
            .corners([r, r, 0.0, 0.0])
            .border_sides([0.0, 0.0, 1.0, 0.0], c.edge)
            .on_press(|_: &mut S| {})
            .on_key(on_escape_key::<S>)
    };
    let base = ui(11.5, 400.0);
    let title = text("Context Usage").font(body(ui(11.5, 600.0))).color(c.txt);
    let Some(u) = usage else {
        // Loading: a spinner, the title and "loading...".
        let left = row()
            .gap(tokens::rem(0.5))
            .center_y()
            .child(icon(&LOADER, tokens::rem(0.875)).color(c.faint))
            .child(title)
            .child(text("loading...").font(body(base)).color(c.muted));
        return frame(row().center_y().child(left).child(el().grow(1.0)).child(close_button(s, &X, 13.0)));
    };
    let total = u.get("total").and_then(Value::as_f64).unwrap_or(0.0);
    let limit = u.get("limit").and_then(Value::as_f64).unwrap_or(1.0);
    let cats: Vec<(String, f64)> = u
        .get("categories")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .map(|x| (x.get("name").and_then(Value::as_str).unwrap_or("").to_owned(), x.get("tokens").and_then(Value::as_f64).unwrap_or(0.0)))
                .collect()
        })
        .unwrap_or_default();
    // The width inside the card border and the panel padding.
    let inner = fit.card - 2.0 * BORDER - 2.0 * tokens::rem(0.875);

    let pill = row()
        .px(tokens::rem(0.375))
        .py(tokens::rem(0.125))
        .radius(999.0)
        .fill(c.accent.alpha(0.15))
        .child(text(format!("{}% Full", percent(total, limit))).font(body(mono(10.0, 400.0))).color(c.accent));
    let head = row()
        .w_full()
        .center_y()
        .mb(tokens::rem(0.625))
        .child(row().gap(tokens::rem(0.375)).center_y().child(title).child(pill))
        .child(el().grow(1.0))
        .child(
            row()
                .gap(tokens::rem(0.5))
                .center_y()
                .child(text(format!("~{}K / {}K Tokens", token_k(total, 1), token_k(limit, 0))).font(body(mono(11.0, 400.0))).color(c.faint))
                .child(close_button(s, &CHEVRON_DOWN, 14.0)),
        );

    // The bar: `h-2 bg-panel2 border border-edge/60 rounded-full`, one segment for each category
    // with tokens, as wide as its part of the window.
    let bar_h = tokens::rem(0.5);
    let bar_w = inner - 2.0 * BORDER;
    let mut segments = row().w_full().h_full();
    for (i, (_, t)) in cats.iter().enumerate() {
        if *t <= 0.0 {
            continue;
        }
        let pct = t / limit;
        let w = if pct.is_finite() { (pct as f32 * bar_w).max(0.0) } else { 0.0 };
        segments = segments.child(el().w(w).h_full().fill(segment(i)));
    }
    let bar = row()
        .w_full()
        .h(bar_h)
        .padding(BORDER)
        .radius(bar_h / 2.0)
        .fill(c.panel2)
        .border(1.0, c.edge.alpha(0.6))
        .clip_rounded(bar_h / 2.0)
        .mb(tokens::rem(0.75))
        .child(segments);

    // The grid: two columns, `gap-x-6 gap-y-1.5`.
    let col_w = (inner - tokens::rem(1.5)) / 2.0;
    let items: Vec<El> = cats
        .iter()
        .enumerate()
        .filter(|(_, (_, t))| *t > 0.0)
        .map(|(i, (name, t))| {
            row()
                .w(col_w)
                .py(tokens::rem(0.125))
                .border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.1))
                .pb(tokens::rem(0.125) + BORDER)
                .center_y()
                .child(
                    row()
                        .gap(tokens::rem(0.375))
                        .center_y()
                        .min_w(0.0)
                        .child(el().w(tokens::rem(0.5)).h(tokens::rem(0.5)).radius(999.0).fill(segment(i)))
                        .child(text(name.clone()).font(body(mono(11.0, 400.0))).color(c.muted).nowrap().truncate().min_w(0.0)),
                )
                .child(el().grow(1.0))
                .child(text(format!("{}K", token_k(*t, 1))).font(body(mono(11.0, 500.0))).color(c.txt))
        })
        .collect();
    let mut grid = col().w_full().gap(tokens::rem(0.375));
    let mut it = items.into_iter();
    while let Some(a) = it.next() {
        let mut line = row().w_full().gap(tokens::rem(1.5)).child(a);
        if let Some(b) = it.next() {
            line = line.child(b);
        }
        grid = grid.child(line);
    }

    let mut panel = col().w_full().child(head).child(bar).child(grid);
    if let Some(advice) = advice(s, u) {
        panel = panel.child(advice);
    }
    if let Some(h) = honesty(u) {
        panel = panel.child(h);
    }
    frame(panel)
}

/// The compaction advice box (`showCompactionAdvice`).
fn advice<S: ShellHost>(s: &S, u: &Value) -> Option<El> {
    let a = u.get("compaction_advice").filter(|a| a.is_object())?;
    let level = a.get("level").and_then(Value::as_str);
    if a.get("acked_manual_compact").and_then(Value::as_bool) == Some(true) {
        return None;
    }
    let needs = a.get("needs_intervention").and_then(Value::as_bool) == Some(true);
    if !(needs || level == Some("soon") || level == Some("now")) {
        return None;
    }
    let budget = (a.get("budget_kind").and_then(Value::as_str) == Some("absolute"))
        .then(|| a.get("budget_tokens").and_then(Value::as_f64).filter(|t| *t > 0.0))
        .flatten()
        .map(|t| format!("{}k", (t / 1000.0).round() as i64));
    let c = colors();
    let hot = hovered(s, "context-compact");
    // One compaction at a time. The progress and the result are transcript rows
    // (`compact::compact_row`).
    let posting = s.shell().is_posting(COMPACT);
    let compact = row()
        .key("context-compact")
        .role("button")
        .label("Compact now")
        .px(tokens::rem(0.375) + BORDER)
        .py(tokens::rem(0.125) + BORDER)
        .radius(tokens::rem(0.25))
        .border(1.0, c.warn.alpha(0.4))
        .fill(c.warn.alpha(if hot { 0.25 } else { 0.15 }))
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(2.0, -2.0, c.accent)
        .child(text("Compact now").font(body(ui(10.0, 500.0))).color(c.warn))
        .on_key(|s: &mut S, key: &rune::KeyEvent, tx: &mut Tx| super::enter(s, key, tx, compact_now))
        .on_press(|s: &mut S, _: &mut Tx| compact_now(s));
    let compact = if posting { compact.cursor(rune::Cursor::Default) } else { compact };
    let line = match budget {
        Some(b) => format!("Past the {b} working-context budget. Compact older history."),
        None => "This session is past its working-context budget. Compact older history.".into(),
    };
    let ink = c.warn.alpha(0.9);
    Some(
        col()
            .role("status")
            .w_full()
            .mt(tokens::rem(0.625))
            .px(tokens::rem(0.625) + BORDER)
            .py(tokens::rem(0.5) + BORDER)
            .radius(tokens::rem(0.25))
            .border(1.0, c.warn.alpha(0.25))
            .fill(c.warn.alpha(0.1))
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(tokens::rem(0.75))
                    .child(text(if level == Some("soon") { "Long session" } else { "Needs attention" }).font(body(ui(11.5, 500.0))).color(ink))
                    .child(el().grow(1.0))
                    .child(track_hover::<S>(compact, "context-compact")),
            )
            .child(text(line).font(body(tokens::ui(11.5, 400.0).lh(11.5 * 1.375))).color(c.warn.alpha(0.75)).wrap().w_full().mt(tokens::rem(0.25))),
    )
}

/// The offload lines (`showContextHonesty`).
fn honesty(u: &Value) -> Option<El> {
    let spill = positive(u, "spill_count");
    let spill_chars = positive(u, "spill_chars");
    let compactions = positive(u, "history_compactions");
    let saved = positive(u, "history_tokens_saved");
    let tool_tokens = positive(u, "tool_output_tokens_saved");
    let tool_usd = positive(u, "tool_output_savings_usd");
    if !(spill > 0.0 || compactions > 0.0 || tool_tokens > 0.0 || tool_usd > 0.0) {
        return None;
    }
    let c = colors();
    let style = body(mono(10.5, 400.0));
    let line = |label: &str, value: String, accent: bool| {
        row()
            .w_full()
            .center_y()
            .gap(tokens::rem(0.75))
            .child(text(label.to_owned()).font(style).color(c.faint))
            .child(el().grow(1.0))
            .child(text(value).font(style).color(if accent { c.accent } else { c.faint }))
    };
    let plural = |n: f64, word: &str| if n == 1.0 { word.to_owned() } else { format!("{word}s") };
    let mut box_ = col()
        .w_full()
        .mt(tokens::rem(0.625))
        .pt(tokens::rem(0.5) + BORDER)
        .gap(tokens::rem(0.25))
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.3));
    if tool_usd > 0.0 {
        box_ = box_.child(line("Compact tool outputs saved", honesty_usd(tool_usd), true));
    }
    if tool_tokens > 0.0 {
        box_ = box_.child(line("Tool-output tokens avoided", honesty_count(tool_tokens), false));
    }
    if compactions > 0.0 {
        box_ = box_.child(line(
            "History compaction",
            format!("{} saved ({} {})", honesty_count(saved), compactions as i64, plural(compactions, "event")),
            false,
        ));
    }
    if spill > 0.0 {
        box_ = box_.child(line(
            "Offloaded outputs",
            format!("{} chars ({} {})", honesty_count(spill_chars), spill as i64, plural(spill, "spill")),
            false,
        ));
    }
    Some(box_)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn numbers_print_as_react_prints_them() {
        assert_eq!(token_k(48210.0, 1), "48.2");
        assert_eq!(token_k(200000.0, 0), "200");
        assert_eq!(percent(162400.0, 200000.0), 81);
        assert_eq!(honesty_count(64200.0), "64.2k");
        assert_eq!(honesty_count(18000.0), "18k");
        assert_eq!(honesty_count(900.0), "900");
        assert_eq!(honesty_usd(0.0421), "~$0.04");
        assert_eq!(honesty_usd(0.0042), "~$0.004");
        assert_eq!(honesty_usd(0.0004), "~$0.0004");
    }

    #[test]
    fn usage_needs_the_session_and_valid_categories() {
        let ok = json!({"available": true, "session_id": "a", "total": 1, "limit": 2, "categories": [{"name": "x", "tokens": 1}]});
        assert!(usage(Some(&ok), Some("a")).is_some());
        assert!(usage(Some(&ok), Some("b")).is_none());
        let bare = json!({"total": 0, "limit": 200000});
        assert!(usage(Some(&bare), Some("a")).is_none());
        let bad = json!({"available": true, "session_id": "a", "total": 1, "limit": 2, "categories": [{"name": " ", "tokens": 1}]});
        assert!(usage(Some(&bad), Some("a")).is_none());
    }
}
