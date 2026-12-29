//! Small parts of the Accounts page: text styles, the text fields, the native select, the
//! result line, the clock of a check line and the error text of a failed request.

use marionette_ui::settings::{self, POPOVER};
use marionette_ui::tokens::{colors, hex, rem};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Align, Color, El, Icon, Key, KeyEvent, OverlayTarget, Side, TextEdit, Tx, col, el, icon, row, text};
use serde_json::{Value, json};
use std::rc::Rc;

/// `shell.local` key: the key of the text field that has the focus (for its `focus:border-accent`).
pub const FOCUS: &str = "accounts.focus";

/// The same-window layer of the option menus and the details modal.
pub const LAYER: OverlayTarget = OverlayTarget::new("marionette.settings-providers.layer");

/// `text-ui-<size>` sans.
pub fn sans(size: f32, weight: f32) -> TextStyle {
    settings::font(size, weight)
}

/// `font-mono text-ui-<size>`: line height 1.5, the inherited body letter spacing.
pub fn mono(size: f32, weight: f32) -> TextStyle {
    // Chromium skips `ui-monospace` and finds no `SFMono-Regular`, so `font-mono` draws Menlo
    // (as `features/editor` probed). SF Mono is about 2.5% wider.
    TextStyle::new(size, weight).family(rune::Family::Named("Menlo")).lh(size * 1.5).tracking(settings::body_tracking())
}

/// Tailwind preflight: `::placeholder { color: theme(colors.gray.400) }`.
pub fn placeholder_color() -> Color {
    hex("#9ca3af")
}

/// The selection color of a focused field in Chromium on macOS (dark).
fn selection() -> Color {
    hex("#3e5c8b")
}

/// One text field (an `<input>`): `border rounded`, the fill and the paddings of its React class,
/// `focus:border-accent`. `secure` is `type="password"`. A locked field (React `readOnly` and
/// `disabled`) shows `value` at `opacity-50`.
pub struct Field {
    pub key: &'static str,
    pub label: String,
    pub placeholder: String,
    pub style: TextStyle,
    pub fill: Color,
    pub px: f32,
    pub py: f32,
    pub secure: bool,
    pub locked: Option<String>,
    pub autofocus: bool,
}

impl Field {
    /// `bg-panel border border-edge rounded px-2 py-1 text-ui-11 font-mono` (`FIELD`).
    pub fn new(key: &'static str, label: impl Into<String>, placeholder: impl Into<String>) -> Self {
        Self {
            key,
            label: label.into(),
            placeholder: placeholder.into(),
            style: mono(11.0, 400.0),
            fill: colors().panel,
            px: rem(0.5),
            py: rem(0.25),
            secure: false,
            locked: None,
            autofocus: false,
        }
    }

    pub fn secure(mut self) -> Self {
        self.secure = true;
        self
    }

    /// `py-0.5`.
    pub fn short(mut self) -> Self {
        self.py = rem(0.125);
        self
    }

    /// `font-sans`.
    pub fn sans(mut self) -> Self {
        self.style = sans(11.0, 400.0);
        self
    }

    pub fn fill(mut self, c: Color) -> Self {
        self.fill = c;
        self
    }

    pub fn locked(mut self, value: &str) -> Self {
        self.locked = Some(value.to_owned());
        self
    }

    pub fn autofocus(mut self) -> Self {
        self.autofocus = true;
        self
    }

    /// The height of the field: the line, the paddings and the 1 px borders.
    pub fn height(&self) -> f32 {
        self.style.size * 1.5 + 2.0 * self.py + 2.0
    }

    pub fn build<S: ShellHost>(self, s: &S, disabled: bool) -> El {
        let c = colors();
        let key = self.key;
        let focused = s.shell().local(FOCUS).and_then(Value::as_str) == Some(key);
        let edit = match &self.locked {
            Some(v) => TextEdit::new(v),
            None => s.field(key).cloned().unwrap_or_default(),
        };
        let locked = self.locked.is_some();
        let height = self.height();
        let mut input = rune::text_input(&edit, self.style)
            .key(key)
            .label(self.label)
            .single_line()
            .color(c.txt)
            .placeholder(self.placeholder, placeholder_color())
            .placeholder_font(self.style)
            .caret(c.txt, selection())
            .h(height)
            .px(self.px)
            .py(self.py)
            .radius(settings::radius())
            .fill(self.fill)
            .border(1.0, if focused && !locked { c.accent } else { c.edge })
            .border_layout()
            .no_focus_ring();
        if self.secure {
            input = input.secure();
        }
        if locked || disabled {
            return input.read_only(true).focusable(false).opacity(0.5);
        }
        input = input
            .on_edit(move |s: &mut S| s.field_mut(key))
            .on_focus_change(move |s: &mut S, on: bool, _tx: &mut Tx| {
                let now = s.shell().local(FOCUS).and_then(Value::as_str) == Some(key);
                if on {
                    s.act(Action::Local(FOCUS.into(), json!(key)));
                } else if now {
                    s.act(Action::Local(FOCUS.into(), Value::Null));
                }
            });
        if self.autofocus {
            input = input.autofocus();
        }
        input
    }
}

/// The trimmed text of field `key`.
pub fn field_text<S: ShellHost>(s: &S, key: &str) -> String {
    s.field(key).map(|e| e.text.trim().to_owned()).unwrap_or_default()
}

/// Empties field `key`.
pub fn clear_field<S: ShellHost>(s: &mut S, key: &str) {
    *s.field_mut(key) = TextEdit::new("");
}

/// Sets field `key` to `value`.
pub fn set_field<S: ShellHost>(s: &mut S, key: &str, value: &str) {
    *s.field_mut(key) = TextEdit::new(value);
}

/// React `Result`: `text-ui-10`, `text-muted` (ok) or `text-risk`.
pub fn result_line(key: &str, ok: bool, msg: &str) -> El {
    let c = colors();
    text(msg.to_owned()).key(key.to_owned()).role(if ok { "status" } else { "alert" }).font(sans(10.0, 400.0)).color(if ok { c.muted } else { c.risk }).wrap()
}

/// A note `{ok, text}` from JSON.
pub fn note_of(v: &Value) -> Option<(bool, String)> {
    Some((v.get("ok")?.as_bool()?, v.get("text")?.as_str()?.to_owned()))
}

pub fn note(ok: bool, text: &str) -> Value {
    json!({ "ok": ok, "text": text })
}

/// The text of a failed request, as React's `Error.message`: the body `error` of an HTTP error
/// (`"<path>: HTTP <status>: <error>"`), else the whole text.
pub fn error_message(e: &str) -> String {
    match e.find(": HTTP ") {
        Some(i) => e[i + 2..].split_once(": ").map_or(e, |(_, m)| m).to_owned(),
        None => e.to_owned(),
    }
}

// ---- The native select ----

/// The closed select arrow of Chrome on macOS: a thin chevron in a 12 px box.
static ARROW_DOWN: Icon = Icon {
    name: "settings-providers-select-arrow",
    view: 12.0,
    body: r#"<path d="M2.125 4 6 7.875 9.875 4" fill="none" stroke="currentColor" stroke-width="0.92" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Lucide `check`: the mark of the chosen option.
static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Chrome draws the text of a select about 4 px inside its padding.
const TEXT_INSET: f32 = 4.0;
/// Chromium puts the arrow 2.5 px further from the widest option and 1 px further from the right
/// border than the plain padding gives (probed on the Stored keys order select, 2026-12-11).
const ARROW_GAP: f32 = 2.5;
const ARROW_RIGHT: f32 = 2.0;
/// The macOS popup menu (as the Economics card and the General page draw it).
const PAD_Y: f32 = 5.0;
const ROW_H: f32 = 18.0;
const INSET: f32 = 5.0;
const CHECK_COL: f32 = 18.0;
const PAD_R: f32 = 14.0;

/// `shell.local` key: the highlighted option of the open menu. The pointer and the arrow keys
/// move it. Only one menu is open at a time.
const HIGHLIGHT: &str = "accounts.select_highlight";

/// What a key does in a select.
#[derive(Clone, Copy, Debug, PartialEq)]
enum SelectKey {
    Open,
    /// Closes the menu and chooses this option.
    Choose(usize),
    /// Moves the highlight of the open menu: nothing is saved.
    Highlight(usize),
}

/// The key rules of Chromium on macOS. In the open menu, Up and Down move only the highlight, and
/// Enter or Space chooses it. On the closed select, Up and Down choose the next option.
fn select_key(key: &Key, alt: bool, open: Option<usize>, chosen: usize, len: usize) -> Option<SelectKey> {
    let at = open.unwrap_or(chosen).min(len.checked_sub(1)?);
    let press = matches!(key, Key::Enter) || matches!(key, Key::Text(t) if t == " ");
    let next = match key {
        Key::Up => at.saturating_sub(1),
        Key::Down => (at + 1).min(len - 1),
        _ if press => at,
        _ => return None,
    };
    Some(match open {
        Some(_) if press => SelectKey::Choose(at),
        Some(_) => SelectKey::Highlight(next),
        None if press || alt => SelectKey::Open,
        None => SelectKey::Choose(next),
    })
}

/// Runs a key of select `id`. Returns true when the select uses the key.
fn on_select_key<S: ShellHost>(s: &mut S, id: &str, key: &Key, alt: bool, chosen: usize, values: &[String], pick: &dyn Fn(&mut S, String)) -> bool {
    let open = is_open(s, id).then(|| highlighted(s).unwrap_or(chosen));
    match select_key(key, alt, open, chosen, values.len()) {
        None => return false,
        Some(SelectKey::Open) => toggle(s, id, chosen),
        Some(SelectKey::Highlight(i)) => highlight(s, i),
        Some(SelectKey::Choose(i)) => {
            if open.is_some() {
                close(s);
            }
            if let Some(v) = values.get(i).filter(|_| i != chosen) {
                pick(s, v.clone());
            }
        }
    }
    true
}

fn is_open<S: ShellHost>(s: &S, id: &str) -> bool {
    s.shell().local(POPOVER).and_then(Value::as_str) == Some(id)
}

fn highlighted<S: ShellHost>(s: &S) -> Option<usize> {
    s.shell().local(HIGHLIGHT).and_then(Value::as_u64).map(|i| i as usize)
}

fn highlight<S: ShellHost>(s: &mut S, i: usize) {
    s.act(Action::Local(HIGHLIGHT.into(), json!(i)));
}

/// The look of one select: text size and color, vertical padding.
#[derive(Clone, Copy)]
pub struct SelectLook {
    pub size: f32,
    pub color: Color,
    pub py: f32,
}

/// A native `<select>` (`bg-panel border border-edge rounded px-1.5`). Chromium draws the closed
/// select as wide as its widest option. A press opens the option list (a copy of the macOS menu,
/// which a page screenshot does not hold). `on_choose` gets the value of a changed option.
pub fn select<S: ShellHost>(s: &S, id: String, label: String, options: Vec<(String, String)>, value: &str, disabled: bool, look: SelectLook, on_choose: impl Fn(&mut S, String) + 'static) -> El {
    let c = colors();
    let key = format!("settings-select-{id}");
    let on_choose: Rc<dyn Fn(&mut S, String)> = Rc::new(on_choose);
    let chosen = options.iter().position(|(v, _)| v == value).unwrap_or(0);
    let open = is_open(s, &id);
    let line = look.size * 1.5;
    let words = col().key(format!("{key}-words")).children(options.iter().enumerate().map(|(i, (_, l))| {
        let t = text(l.clone()).font(sans(look.size, 400.0).lh(line)).color(look.color).single_line();
        if i == chosen { t } else { el().h(0.0).clip_y().opacity(0.0).a11y_hidden().child(t) }
    }));
    let pad_x = rem(0.375);
    // Chromium does not apply `line-height` to the closed select. Its text box is the native
    // menu-list box, 13.5 px for `text-ui-10` (probed: the select is 19.5 px tall with `py-0.5`).
    let height = look.py * 2.0 + look.size * 1.35 + 2.0;
    let mut out = row()
        .key(key.clone())
        .role("combobox")
        .label(label.clone())
        .expanded(open)
        .focusable(!disabled)
        .disabled(disabled)
        .no_focus_ring()
        .cursor(rune::Cursor::Default)
        .items_center()
        .h(height)
        .radius(rem(0.25))
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        .pl(pad_x + TEXT_INSET)
        .pr(ARROW_RIGHT)
        .child(words)
        .child(el().w(pad_x + ARROW_GAP))
        .child(icon(&ARROW_DOWN, 12.0).color(look.color));
    if disabled {
        return out.opacity(0.3);
    }
    let values: Rc<Vec<String>> = Rc::new(options.iter().map(|(v, _)| v.clone()).collect());
    let (pick, vals, kid) = (on_choose.clone(), values.clone(), id.clone());
    let tid = id.clone();
    out = out
        .focus_border(c.accent)
        .on_key(move |s: &mut S, k: &KeyEvent, _tx: &mut Tx| on_select_key(s, &kid, &k.key, k.mods.alt, chosen, &vals, &*pick))
        .on_press(move |s: &mut S| toggle(s, &tid, chosen));
    if open {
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
                close(s);
            });
        let mut menu = col()
            .key(format!("{key}-menu"))
            .role("listbox")
            .label(label)
            .py(PAD_Y)
            .fill(hex("#2b2b2dfa"))
            .border(1.0, Color::WHITE.alpha(0.14))
            .radius(8.0)
            .shadow(16.0, 30.0, Color::BLACK.alpha(0.35))
            .shadow(1.0, 3.0, Color::BLACK.alpha(0.3))
            .on_press(|_: &mut S| {});
        let lit = highlighted(s).unwrap_or(chosen);
        for (i, (v, l)) in options.iter().enumerate() {
            let pick = on_choose.clone();
            let v2 = v.clone();
            let mark = if i == chosen { icon(&CHECK, 10.0).color(Color::WHITE.alpha(0.87)) } else { el().size(10.0, 10.0) };
            menu = menu.child(
                row()
                    .key(format!("{key}-option-{v}"))
                    .role("option")
                    .label(l.clone())
                    .focusable(true)
                    .no_focus_ring()
                    .cursor(rune::Cursor::Default)
                    .h(ROW_H)
                    .mx(INSET)
                    .pr(PAD_R)
                    .radius(4.0)
                    .items_center()
                    .fill(if i == lit { hex("#0a63d6") } else { Color::TRANSPARENT })
                    .on_hover(move |s: &mut S| highlight(s, i))
                    .on_press(move |s: &mut S| {
                        close(s);
                        if i != chosen {
                            pick(s, v2.clone());
                        }
                    })
                    .child(el().w(CHECK_COL).items_center().child(mark))
                    .child(text(l.clone()).font(sans(11.0, 400.0)).color(Color::WHITE.alpha(0.87)).single_line()),
            );
        }
        let dx = INSET + CHECK_COL - (1.0 + pad_x + TEXT_INSET);
        let dy = -(height / 2.0 + PAD_Y + chosen as f32 * ROW_H + ROW_H / 2.0);
        let menu = menu.anchored(key, Side::Bottom, Align::Start, 0.0).anchored_margin(0.0).anchored_round().offset(-dx, dy);
        out = out.portal(LAYER, scrim).portal(LAYER, menu);
    }
    out
}

/// Opens select `id` with its chosen option highlighted, or closes it.
fn toggle<S: ShellHost>(s: &mut S, id: &str, chosen: usize) {
    if is_open(s, id) {
        close(s);
        return;
    }
    highlight(s, chosen);
    s.act(Action::Local(POPOVER.into(), json!(id)));
}

pub fn close<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(POPOVER.into(), Value::Null));
}

// ---- The local clock ----
//
// React `toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})` in the en-US locale:
// `06:00 AM`. The standard library has no time zones. The offset comes from the zone file of the
// system (`$TZ` or `/etc/localtime`, TZif), as in `features/history/src/clock.rs`. Without a
// zone file the time is UTC.

use std::sync::OnceLock;

struct Zone {
    times: Vec<i64>,
    offsets: Vec<i64>,
    first: i64,
}

fn zone() -> &'static Option<Zone> {
    static Z: OnceLock<Option<Zone>> = OnceLock::new();
    Z.get_or_init(|| {
        let path = match std::env::var("TZ") {
            Ok(tz) if !tz.is_empty() => {
                let name = tz.trim_start_matches(':');
                if name.starts_with('/') { name.to_owned() } else { format!("/usr/share/zoneinfo/{name}") }
            }
            _ => "/etc/localtime".to_owned(),
        };
        std::fs::read(path).ok().and_then(|b| parse_tzif(&b))
    })
}

fn be32(b: &[u8], at: usize) -> Option<i64> {
    Some(i32::from_be_bytes(b.get(at..at + 4)?.try_into().ok()?) as i64)
}

fn be64(b: &[u8], at: usize) -> Option<i64> {
    Some(i64::from_be_bytes(b.get(at..at + 8)?.try_into().ok()?))
}

/// Reads a TZif file (RFC 8536), the 64-bit block of version 2 and later files.
fn parse_tzif(b: &[u8]) -> Option<Zone> {
    if b.get(0..4)? != b"TZif" {
        return None;
    }
    let counts = |base: usize| -> Option<[usize; 6]> {
        let mut c = [0usize; 6];
        for (i, v) in c.iter_mut().enumerate() {
            *v = be32(b, base + 20 + 4 * i)? as usize;
        }
        Some(c)
    };
    let [isut, isstd, leap, timecnt, typecnt, charcnt] = counts(0)?;
    let v1_len = 44 + timecnt * 5 + typecnt * 6 + charcnt + leap * 8 + isstd + isut;
    let (base, wide) = if b[4] >= b'2' && b.get(v1_len..v1_len + 4) == Some(b"TZif") { (v1_len, true) } else { (0, false) };
    let [_, _, _, timecnt, typecnt, _] = counts(base)?;
    let step = if wide { 8 } else { 4 };
    let mut at = base + 44;
    let mut times = Vec::with_capacity(timecnt);
    for i in 0..timecnt {
        times.push(if wide { be64(b, at + i * step)? } else { be32(b, at + i * step)? });
    }
    at += timecnt * step;
    let idx: Vec<usize> = b.get(at..at + timecnt)?.iter().map(|&i| i as usize).collect();
    at += timecnt;
    let mut types = Vec::with_capacity(typecnt);
    for i in 0..typecnt {
        types.push(be32(b, at + i * 6)?);
    }
    let offsets = idx.iter().map(|&i| types.get(i).copied()).collect::<Option<Vec<_>>>()?;
    Some(Zone { times, offsets, first: *types.first()? })
}

fn offset_at(t: i64) -> i64 {
    let Some(z) = zone() else { return 0 };
    match z.times.partition_point(|&x| x <= t) {
        0 => z.first,
        n => z.offsets[n - 1],
    }
}

/// `06:00 AM` for a time in seconds since the epoch, in the local zone.
pub fn hour_minute(ts: f64) -> String {
    let t = ts.floor() as i64;
    hour_minute_at(t + offset_at(t))
}

fn hour_minute_at(local: i64) -> String {
    let secs = local.rem_euclid(86_400);
    let (h, min) = (secs / 3600, secs / 60 % 60);
    let h12 = if h % 12 == 0 { 12 } else { h % 12 };
    format!("{h12:02}:{min:02} {}", if h < 12 { "AM" } else { "PM" })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clock_and_errors() {
        assert_eq!(hour_minute_at(0), "12:00 AM");
        assert_eq!(hour_minute_at(6 * 3600), "06:00 AM");
        assert_eq!(hour_minute_at(13 * 3600 + 5 * 60), "01:05 PM");
        assert_eq!(error_message("/api/accounts: HTTP 500: accounts store is locked"), "accounts store is locked");
        assert_eq!(error_message("connection refused"), "connection refused");
    }

    /// In the open menu the arrow keys save nothing: Enter chooses the highlighted option, one
    /// time. The closed select chooses at each arrow key.
    #[test]
    fn arrows_in_the_open_menu_move_only_the_highlight() {
        use crate::presses::fake::Fake;
        let values: Vec<String> = ["a", "b", "c"].map(str::to_owned).into();
        let pick = |s: &mut Fake, v: String| s.act(Action::Post { path: "/save".into(), body: json!(v) });
        let mut s = Fake::default();
        let key = |s: &mut Fake, k: Key| assert!(on_select_key(s, "x", &k, false, 0, &values, &pick));
        key(&mut s, Key::Enter);
        assert!(is_open(&s, "x"));
        for _ in 0..4 {
            key(&mut s, Key::Down);
        }
        key(&mut s, Key::Up);
        assert_eq!(highlighted(&s), Some(1));
        assert!(s.posted.is_empty());
        key(&mut s, Key::Enter);
        assert!(!is_open(&s, "x"));
        assert_eq!(s.posted, [("/save".to_owned(), json!("b"))]);
        // The highlight starts at the chosen option, and that option saves nothing.
        key(&mut s, Key::Enter);
        key(&mut s, Key::Text(" ".into()));
        assert_eq!(s.posted.len(), 1);
        key(&mut s, Key::Down);
        assert_eq!(s.posted.len(), 2);
        assert!(!on_select_key(&mut s, "x", &Key::Text("q".into()), false, 0, &values, &pick));
        assert_eq!(select_key(&Key::Down, false, None, 0, 0), None);
    }
}
