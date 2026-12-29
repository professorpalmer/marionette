//! Shared parts of the State panel: text styles, icons, buttons, number and date text, the
//! React `localStorage` keys, and the Chromium scroll bar.
//!
//! Sizes: Tailwind spacing is rem (`tokens::rem`), `text-ui-*` sizes and lucide `size={N}` are
//! px. A Rune border takes no layout space and a CSS border does, so each box with a border gets
//! 1 px more padding.

use marionette_ui::tokens::{self, colors, mono, rem, ui};
use marionette_ui::shell::STORAGE_PREFIX;
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Anim, AnimExt, Color, Curve, Drag, Easing, El, Icon, Live, Phase, ScrollPos, ScrollSpec, Tx, col, el, icon, row, text};
use serde_json::{Value, json};
use std::cell::Cell;
use std::rc::Rc;

// ---------------------------------------------------------------------------------------------
// Text styles. Body tracking is 0.0040625 rem. `tracking-wider` is 0.05em, `tracking-wide`
// 0.025em. Tailwind `text-ui-N` sets no line height, so the body 1.5 applies.

fn body_tracking() -> f32 {
    rem(0.0040625)
}

/// A sans style with the body tracking.
pub fn sans(size: f32, weight: f32, lh: f32) -> TextStyle {
    ui(size, weight).lh(lh).tracking(body_tracking())
}

/// `font-mono` with the body tracking.
pub fn code(size: f32, weight: f32, lh: f32) -> TextStyle {
    // The Rune system mono advance is about 0.0145 em wider than the one of Chromium
    // (`ui-monospace`): measured on a 60-character path at 9 px (+9 px) and a 20-character tool
    // name at 11 px (+2.8 px). The tracking takes the difference back.
    mono(size, weight).lh(lh).tracking(body_tracking() - MONO_EXTRA * size)
}

const MONO_EXTRA: f32 = 0.0145;

/// `uppercase tracking-wider`.
pub fn wider(size: f32, weight: f32, lh: f32) -> TextStyle {
    ui(size, weight).lh(lh).tracking(size * 0.05)
}

/// `uppercase tracking-wide`.
pub fn wide(size: f32, weight: f32, lh: f32) -> TextStyle {
    ui(size, weight).lh(lh).tracking(size * 0.025)
}

/// `transition-colors` with `duration-fast` and the one easing curve.
pub fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

// ---------------------------------------------------------------------------------------------
// Icons (lucide, from `base.spec.json` and lucide-react 0.4x).

macro_rules! lucide {
    ($id:ident, $name:literal, $body:literal) => {
        pub static $id: Icon = Icon {
            name: concat!("lucide-", $name),
            view: 24.0,
            body: concat!(r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#, $body, "</g>"),
        };
    };
}

lucide!(CHEVRON_DOWN, "chevron-down", r#"<path d="m6 9 6 6 6-6"/>"#);
lucide!(CHEVRON_RIGHT, "chevron-right", r#"<path d="m9 18 6-6-6-6"/>"#);
lucide!(LOADER, "loader-circle", r#"<path d="M21 12a9 9 0 1 1-6.219-8.56"/>"#);
lucide!(REFRESH, "refresh-cw", r#"<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>"#);
lucide!(EXTERNAL, "external-link", r#"<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>"#);
lucide!(PLUS, "plus", r#"<path d="M5 12h14"/><path d="M12 5v14"/>"#);
lucide!(PLAY, "play", r#"<path d="M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z"/>"#);
lucide!(SQUARE, "square", r#"<rect width="18" height="18" x="3" y="3" rx="2"/>"#);
lucide!(TRASH, "trash-2", r#"<path d="M10 11v6"/><path d="M14 11v6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>"#);
lucide!(CHECK, "check", r#"<path d="M20 6 9 17l-5-5"/>"#);
lucide!(X, "x", r#"<path d="M18 6 6 18"/><path d="m6 6 12 12"/>"#);

// ---------------------------------------------------------------------------------------------
// Buttons.

/// The look of a small button.
#[derive(Clone, Copy)]
pub enum Tone {
    /// `bg-edge hover:bg-edge2 text-muted border-edge2`.
    Plain,
    /// `bg-accent/15 hover:bg-accent/25 text-accent border-accent/30`.
    Accent,
    /// `bg-edge hover:bg-risk/20 text-muted hover:text-risk border-edge2` (Disconnect).
    Danger,
}

/// A `text-ui-9 font-medium rounded border` button with `px` side padding (rem) and
/// `py-0.5`. `label` may be empty (an icon only). `disabled` dims it to 50 percent.
pub fn small_button<S: ShellHost>(
    key: impl Into<String>,
    label: &str,
    lead: Option<&'static Icon>,
    tone: Tone,
    px: f32,
    disabled: bool,
    help: &str,
    press: impl Fn(&mut S) + 'static,
) -> El {
    small_button_spin(key, label, lead, tone, px, disabled, false, help, press)
}

/// [`small_button`] whose lead icon turns while `spin` (`animate-spin`: one turn each second).
#[allow(clippy::too_many_arguments)]
pub fn small_button_spin<S: ShellHost>(
    key: impl Into<String>,
    label: &str,
    lead: Option<&'static Icon>,
    tone: Tone,
    px: f32,
    disabled: bool,
    spin: bool,
    help: &str,
    press: impl Fn(&mut S) + 'static,
) -> El {
    let c = colors();
    let (fill, hover, border, fg, hover_fg) = match tone {
        Tone::Plain => (c.edge, c.edge2, c.edge2, c.muted, c.muted),
        Tone::Accent => (c.accent.alpha(0.15), c.accent.alpha(0.25), c.accent.alpha(0.3), c.accent, c.accent),
        Tone::Danger => (c.edge, c.risk.alpha(0.2), c.edge2, c.muted, c.risk),
    };
    let mut b = row()
        .key(key.into())
        .role("button")
        .focusable(!disabled)
        .px(rem(px) + 1.0)
        .py(rem(0.125) + 1.0)
        .gap(rem(0.25))
        .center()
        .radius(rem(0.25))
        .fill(fill)
        .border(1.0, border)
        .hover_motion(fade(), fade());
    if !label.is_empty() {
        b = b.label(label.to_owned());
    } else {
        b = b.label(help.to_owned());
    }
    if disabled {
        b = b.opacity(0.5);
    } else {
        b = b.cursor(rune::Cursor::Pointer).hover_fill(hover).hover_group_pointer().on_press(move |s: &mut S, _tx: &mut rune::Tx| press(s));
    }
    if let Some(glyph) = lead {
        let mut g = icon(glyph, rem(0.625)).key("lead").color(fg);
        if spin {
            g = g.looping(rune::LoopSpec::rotation(1.0));
        }
        b = b.child(if disabled { g } else { g.group_color(hover_fg) });
    }
    if !label.is_empty() {
        // An icon-only button keeps the 13.5 px line box of its text.
        let t = text(label.to_owned()).key("label").font(sans(9.0, 500.0, 13.5)).color(fg).single_line();
        b = b.child(if disabled { t } else { t.group_color(hover_fg) });
    } else {
        b = b.h(13.5 + 2.0 * (rem(0.125) + 1.0));
    }
    b
}

/// A plain icon button: `text-muted hover:<tone>`, the icon `size` px.
pub fn icon_button<S: ShellHost>(key: impl Into<String>, glyph: &'static Icon, size: f32, hover: Color, help: &str, disabled: bool, press: impl Fn(&mut S) + 'static) -> El {
    let c = colors();
    let mut b = el().key(key.into()).role("button").label(help.to_owned()).size(size, size).hover_motion(fade(), fade());
    let g = icon(glyph, size).key("glyph").color(c.muted);
    if disabled {
        b = b.opacity(0.4).child(g);
    } else {
        b = b
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .hover_group_pointer()
            .on_press(move |s: &mut S, _tx: &mut rune::Tx| press(s))
            .child(g.group_color(hover));
    }
    b
}

/// A status dot (`h-1.5 w-1.5 rounded-full`).
pub fn dot(key: &'static str, fill: Color) -> El {
    let d = rem(0.375);
    el().key(key).size(d, d).radius(d / 2.0).fill(fill)
}

/// A 1 px line across.
pub fn hline(key: &'static str, color: Color) -> El {
    el().key(key).w_full().h(1.0).fill(color)
}

/// A stat: `text-ui-9 uppercase tracking-wide` caption over a `text-ui-11 font-semibold` value.
pub fn stat(key: &'static str, caption: &'static str, value: String) -> El {
    let c = colors();
    col()
        .key(key)
        .w(0.0)
        .grow(1.0)
        .min_w(0.0)
        .child(text(caption).key("caption").font(wide(9.0, 400.0, 13.5)).color(c.faint).single_line())
        .child(text(value).key("value").font(sans(11.0, 600.0, 16.5)).color(c.muted).single_line().mt(rem(0.125)))
}

// ---------------------------------------------------------------------------------------------
// Numbers and dates.

/// `Number.prototype.toLocaleString()` in en-US for a whole number.
pub fn grouped(n: i64) -> String {
    let digits = n.unsigned_abs().to_string();
    let mut out = String::new();
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    if n < 0 { format!("-{out}") } else { out }
}

/// `new Date(iso).toLocaleString()` in en-US for a local ISO time `YYYY-MM-DDTHH:MM:SS`:
/// `12/9/2026, 2:32:10 PM`. Other text stays as it is.
pub fn local_date(iso: &str) -> String {
    let parse = || -> Option<String> {
        let (date, time) = iso.split_once('T')?;
        let mut d = date.split('-').map(|p| p.parse::<u32>().ok());
        let (y, m, day) = (d.next()??, d.next()??, d.next()??);
        let time: String = time.chars().take(8).collect();
        let mut t = time.split(':').map(|p| p.parse::<u32>().ok());
        let (h, min, sec) = (t.next()??, t.next()??, t.next().flatten().unwrap_or(0));
        let (h12, half) = match h {
            0 => (12, "AM"),
            1..=11 => (h, "AM"),
            12 => (12, "PM"),
            _ => (h - 12, "PM"),
        };
        Some(format!("{m}/{day}/{y}, {h12}:{min:02}:{sec:02} {half}"))
    };
    parse().unwrap_or_else(|| iso.to_owned())
}

// ---------------------------------------------------------------------------------------------
// UI state. React keeps the open cards, the visible cards and the tool list height in
// `localStorage`. The app loads each stored key under `shell::STORAGE_PREFIX` at start and saves
// an `Action::Local` of such a key to its storage file, so these values last after a restart.

fn storage_key(key: &str) -> String {
    format!("{STORAGE_PREFIX}{key}")
}

/// The stored React value of `key` as its `localStorage` text: the app parses a stored text as
/// JSON when it can, so `"1"` comes back as the number 1. None when the key is not stored.
pub fn stored<S: ShellHost>(s: &S, key: &str) -> Option<String> {
    stored_text(s.shell().local(&storage_key(key)))
}

fn stored_text(v: Option<&Value>) -> Option<String> {
    match v? {
        Value::Null => None,
        Value::String(t) => Some(t.clone()),
        other => Some(other.to_string()),
    }
}

/// A boolean UI flag from the React key `key` (`from_store` reads its text).
pub fn flag<S: ShellHost>(s: &S, key: &str, from_store: impl Fn(Option<&str>) -> bool) -> bool {
    from_store(stored(s, key).as_deref())
}

/// Saves `localStorage.setItem(key, on ? "1" : "0")`. The number keeps the React text in the
/// storage file.
pub fn save_flag<S: ShellHost>(s: &mut S, key: &str, on: bool) {
    s.act(Action::Local(storage_key(key), json!(if on { 1 } else { 0 })));
}

/// Saves the React key `key` with the value `v`. The storage file holds `v` as JSON text.
pub fn save_value<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    s.act(Action::Local(storage_key(key), v));
}

/// A timer, as React `usePolling(fn, ms)`: `fire` runs when this element mounts (React
/// `schedule(0)`), then every `secs` while the element stays mounted. The host has one poll
/// interval for each panel, so a path with its own interval needs this.
///
/// The clock is an opacity change of an empty 1 px element out of the layout flow: a hold of
/// `secs` (the motion delay), then a 0.02 s tween. The app draws no frames during the hold, so
/// an idle window stays at rest. The completion of the tween is a handler event: `fire` acts,
/// and the opacity target flips, which starts the next hold. The first draw of the element
/// flips the target the first time. A change made in the mount frame is the initial value, and
/// it does not animate. Each handler calls `tx.animated()`, because a handler change otherwise
/// lands at once. A new `secs` gives a new element, so the timer starts again, as React
/// `subscribeActivity` does.
///
/// `mount_fire` false: the mount does not fetch. Use it when a fetch of the same path is in
/// flight (the open fetch of `WANTS`), so that React's one request does not become two.
pub fn every<S: ShellHost>(name: &'static str, secs: f32, s: &S, mount_fire: bool, fire: impl Fn(&mut S) + 'static) -> El {
    let tick_key = format!("state.tick.{name}");
    let tick = s.shell().local(&tick_key).and_then(Value::as_u64).unwrap_or(0);
    let fire = std::rc::Rc::new(fire);
    let fire_now = fire.clone();
    let step = move |s: &mut S, fetch: bool| {
        if fetch {
            fire(s);
        }
        let n = s.shell().local(&tick_key).and_then(Value::as_u64).unwrap_or(0) + 1;
        s.act(Action::Local(tick_key.clone(), json!(n)));
    };
    let step = std::rc::Rc::new(step);
    let on_end = step.clone();
    let kick = step.clone();
    el().key(format!("state-timer-{name}-{secs}"))
        .size(1.0, 1.0)
        .absolute(0.0, 0.0)
        .opacity(if tick % 2 == 0 { 0.0 } else { 1.0 })
        .opacity_motion(Curve::tween(0.02, Easing::LINEAR).delay(secs - 0.02).completion(1))
        .on_mount(move |s: &mut S, _tx: &mut Tx| {
            if mount_fire {
                fire_now(s);
            }
        })
        .on_drawn_layout_tx(move |s: &mut S, _r, tx: &mut Tx| {
            tx.animated();
            kick(s, false)
        })
        .on_anim_complete(move |s: &mut S, _token, finished, tx: &mut Tx| {
            tx.animated();
            if finished {
                on_end(s, true);
            }
        })
}

/// Sets a boolean local flag.
pub fn set_flag<S: ShellHost>(s: &mut S, local: &str, on: bool) {
    s.act(Action::Local(local.to_owned(), json!(on)));
}

/// A number that counts up for each post, so each post gets its own marker path.
pub fn next_op<S: ShellHost>(s: &mut S) -> u64 {
    let n = s.shell().local("state.op").and_then(Value::as_u64).unwrap_or(0) + 1;
    s.act(Action::Local("state.op".into(), json!(n)));
    n
}

// ---------------------------------------------------------------------------------------------
// Scroll box with the React scroll bar.

/// `::-webkit-scrollbar` of `index.css`: a 7 px gutter while the content overflows, and a
/// `#2c3036` thumb with radius 4 in it.
const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws.
const BAR_MIN: f32 = 18.0;

/// The live values of one scroll bar.
pub struct Bar {
    gutter: Live<f32>,
    top: Live<[f32; 2]>,
    height: Live<f32>,
    /// The last scroll position: offset, maximum offset, viewport height, thumb height.
    at: Rc<Cell<[f32; 4]>>,
}

impl Bar {
    pub fn new() -> Self {
        Self { gutter: Live::new(0.0), top: Live::new([0.0, 0.0]), height: Live::new(0.0), at: Rc::default() }
    }
}

/// `overflow-y-auto`: `body` scrolls, with the React scroll bar at the right. The scroll offset
/// moves the bar without a new view, and a drag of the thumb scrolls the box.
pub fn scroller<S: ShellHost>(key: &'static str, bar: &Bar, body: El) -> El {
    let (g, t, h, pos, at) = (bar.gutter.clone(), bar.top.clone(), bar.height.clone(), bar.at.clone(), bar.at.clone());
    let view = col()
        .key(format!("{key}-view"))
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
                pos.set([0.0; 4]);
                return;
            }
            let thumb = (port * port / (port + max)).max(BAR_MIN).min(port);
            pos.set([offset, max, port, thumb]);
            g.set(BAR_W);
            h.set(thumb);
            t.set([0.0, (offset / max).clamp(0.0, 1.0) * (port - thumb)]);
        })
        .child(body);
    let thumb = el()
        .key(format!("{key}-thumb"))
        .pin(Some(0.0), Some(0.0), Some(0.0), None)
        .radius(BAR_RADIUS)
        .fill(colors().edge)
        .live_height(&bar.height)
        .live_offset(&bar.top)
        .on_drag(move |_s: &mut S, d: &mut Drag, tx: &mut Tx| {
            let [offset, max, port, thumb] = at.get();
            if d.phase == Phase::Down {
                d.data = offset;
                return;
            }
            let track = port - thumb;
            if max > 0.0 && track > 0.0 {
                tx.scroll_to_y(format!("{key}-view"), (d.data + d.dy * max / track).clamp(0.0, max));
            }
        });
    let gutter = el().key(format!("{key}-bar")).h_full().shrink_by(0.0).clip_y().live_width(&bar.gutter).child(thumb);
    row().key(key).w_full().grow(1.0).min_h(0.0).child(view).child(gutter)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn groups_like_to_locale_string() {
        assert_eq!(grouped(48213), "48,213");
        assert_eq!(grouped(131907), "131,907");
        assert_eq!(grouped(1284), "1,284");
        assert_eq!(grouped(87), "87");
        assert_eq!(grouped(1000000), "1,000,000");
    }

    #[test]
    fn dates_like_to_locale_string() {
        assert_eq!(local_date("2026-12-09T14:32:10"), "12/9/2026, 2:32:10 PM");
        assert_eq!(local_date("2026-01-02T00:05:09"), "1/2/2026, 12:05:09 AM");
        assert_eq!(local_date("soon"), "soon");
    }
}

#[cfg(test)]
mod store_tests {
    use super::stored_text;
    use serde_json::json;

    /// The app parses a stored text as JSON: each shape reads back as the React text.
    #[test]
    fn stored_values_read_as_react_text() {
        assert_eq!(stored_text(None), None);
        assert_eq!(stored_text(Some(&json!(null))), None);
        assert_eq!(stored_text(Some(&json!(1))).as_deref(), Some("1"));
        assert_eq!(stored_text(Some(&json!(0))).as_deref(), Some("0"));
        assert_eq!(stored_text(Some(&json!("1"))).as_deref(), Some("1"));
        assert_eq!(stored_text(Some(&json!({"mcp": true}))).as_deref(), Some(r#"{"mcp":true}"#));
    }
}
