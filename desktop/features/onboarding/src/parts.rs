//! Parts that the onboarding overlay and the registry wizard both draw: the text styles, the
//! Lucide icons, the buttons, the key field, the modal frame (`onboarding-card` on the radial
//! backdrop) and small helpers. The wizard includes this file too (`#[path]`).

#![allow(dead_code)]

use marionette_ui::settings::{self, body_tracking};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Color, El, Icon, TextEdit, Tx, col, el, row, text};
use serde_json::{Value, json};

// ---- Text ----

/// Tailwind `leading-*`.
pub const TIGHT: f32 = 1.25;
pub const SNUG: f32 = 1.375;
pub const NORMAL: f32 = 1.5;
pub const RELAXED: f32 = 1.625;

/// `text-ui-<size> font-<weight> leading-<lh>`, with the body letter spacing.
pub fn font(size: f32, weight: f32, lh: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * lh).tracking(body_tracking())
}

/// `font-mono text-ui-<size>`. Chromium draws `font-mono` with Menlo (no `SFMono-Regular`).
pub fn mono(size: f32) -> TextStyle {
    TextStyle::new(size, 400.0).family(rune::Family::Named("Menlo")).lh(size * NORMAL).tracking(body_tracking())
}

/// The title: `text-[1.45rem] font-semibold tracking-tight leading-tight`.
pub fn title_font() -> TextStyle {
    let size = rem(1.45);
    tokens::ui(size, 600.0).lh(size * TIGHT).tracking(-0.025 * size)
}

/// `uppercase tracking-wide` (0.025em).
pub fn caps(size: f32, weight: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * NORMAL).tracking(size * 0.025)
}

/// A text element.
pub fn label(key: impl Into<String>, s: impl Into<String>, font: TextStyle, color: Color) -> El {
    text(s.into()).key(key.into()).font(font).color(color)
}

// ---- Icons (lucide-react, stroke 2) ----

macro_rules! lucide {
    ($id:ident, $name:literal, $($d:literal),+) => {
        pub static $id: Icon = Icon {
            name: concat!("lucide-", $name),
            view: 24.0,
            body: concat!($("<path d=\"", $d, "\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"/>"),+),
        };
    };
}

lucide!(CHEVRON_RIGHT, "chevron-right", "m9 18 6-6-6-6");
lucide!(EXTERNAL_LINK, "external-link", "M15 3h6v6", "M10 14 21 3", "M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6");
lucide!(LOG_IN, "log-in", "m10 17 5-5-5-5", "M15 12H3", "M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4");
lucide!(
    HARD_DRIVE,
    "hard-drive",
    "M10 16h.01",
    "M2.212 11.577a2 2 0 0 0-.212.896V18a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-5.527a2 2 0 0 0-.212-.896L18.55 5.11A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z",
    "M21.946 12.013H2.054",
    "M6 16h.01"
);
pub static KEY_ROUND: Icon = Icon {
    name: "lucide-key-round",
    view: 24.0,
    body: r#"<path d="M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="16.5" cy="7.5" r=".5" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

// ---- Sizes ----

/// `rounded`, `rounded-lg`, `rounded-2xl`.
pub fn r_sm() -> f32 {
    rem(0.25)
}
pub fn r_lg() -> f32 {
    rem(0.5)
}
pub fn r_2xl() -> f32 {
    rem(1.0)
}

// ---- Buttons ----

/// The look of one React button class.
#[derive(Clone, Copy, Debug)]
pub struct Look {
    pub px: f32,
    pub py: f32,
    pub radius: f32,
    pub fill: Color,
    pub hover_fill: Color,
    pub border: Option<Color>,
    /// `hover:brightness-110`.
    pub brightness: bool,
    /// The focus ring color (`index.css`: accent, `bg` on a `bg-accent` button).
    pub ring: Color,
    /// `transition`: the hover fades.
    pub fade: bool,
    /// The opacity of a disabled button.
    pub dim: f32,
}

impl Look {
    /// A button with no box (`text-muted hover:text-txt`).
    pub fn bare() -> Self {
        let c = colors();
        Self { px: 0.0, py: 0.0, radius: 0.0, fill: Color::TRANSPARENT, hover_fill: Color::TRANSPARENT, border: None, brightness: false, ring: c.accent, fade: false, dim: 1.0 }
    }

    /// `bg-good/10 hover:bg-good/20 text-good border border-good/30 rounded px-2.5 py-1`.
    pub fn good() -> Self {
        let c = colors();
        Self { px: rem(0.625), py: rem(0.25), radius: r_sm(), fill: c.good.alpha(0.1), hover_fill: c.good.alpha(0.2), border: Some(c.good.alpha(0.3)), dim: 0.35, ..Self::bare() }
    }

    /// `bg-accent/15 hover:bg-accent/25 text-accent border border-accent/30 rounded px-2.5 py-1`.
    pub fn accent_soft() -> Self {
        let c = colors();
        Self { px: rem(0.625), py: rem(0.25), radius: r_sm(), fill: c.accent.alpha(0.15), hover_fill: c.accent.alpha(0.25), border: Some(c.accent.alpha(0.3)), dim: 0.35, ..Self::bare() }
    }

    /// `border border-edge rounded px-<x> py-1`, an optional `hover:bg-<fill>`.
    pub fn outline(px: f32, hover: Color) -> Self {
        let c = colors();
        Self { px, py: rem(0.25), radius: r_sm(), hover_fill: hover, border: Some(c.edge), ..Self::bare() }
    }

    /// `bg-accent text-panel font-semibold rounded-lg hover:brightness-110 disabled:opacity-35
    /// transition`, with paddings `px`, `py`.
    pub fn primary(px: f32, py: f32) -> Self {
        let c = colors();
        Self { px, py, radius: r_lg(), fill: c.accent, hover_fill: c.accent, brightness: true, ring: c.bg, fade: true, dim: 0.35, ..Self::bare() }
    }
}

/// The key of the control that showed the focus ring at the last sync, or null.
pub const RING: &str = "onboarding.ring";

/// One button: `content` in a row (`inline-flex items-center`, `gap`), with the look. Text in
/// `content` that changes color on hover uses `group_color`.
pub fn button<S: ShellHost>(key: &str, name: &str, look: Look, gap: f32, content: Vec<El>, disabled: bool, on_press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let mut b = row()
        .key(key.to_owned())
        .role("button")
        .label(name.to_owned())
        .items_center()
        .gap(gap)
        .px(look.px)
        .py(look.py)
        .radius(look.radius)
        .fill(look.fill)
        .children(content)
        .focusable(!disabled)
        .disabled(disabled)
        .focus_ring(2.0, -2.0, look.ring);
    if let Some(border) = look.border {
        b = b.border(1.0, border).border_layout();
    }
    if disabled {
        return b.opacity(look.dim);
    }
    // A `<button>` takes Enter as well as Space. CSS `hover:bg-*` replaces the fill, so the
    // hover is `hover_fill`, not an overlay over `bg-*/15`.
    let own = key.to_owned();
    b = b.cursor(rune::Cursor::Pointer).hover_fill(look.hover_fill).hover_group_pointer().press_on_return().on_press(move |s: &mut S, tx: &mut Tx| {
        // A click on a `<button>` that already shows `:focus-visible` keeps the ring, because
        // the focus does not move. A Rune pointer press drops it before this handler runs, so
        // `RING` holds the ring of the frame before the press.
        let rung = s.shell().local(RING).and_then(Value::as_str) == Some(own.as_str());
        let keep = (rung || tx.focus_visible()) && tx.focused() == Some(own.as_str());
        on_press(s, tx);
        if keep {
            tx.focus(own.clone(), true);
        }
    });
    if look.brightness {
        b = b.hover_brightness(1.1);
    }
    if look.fade {
        b = b.hover_motion(settings::fade(), settings::fade());
    }
    b
}

// ---- The key field ----

/// The key input: `type="password"`, `bg-bg border border-edge rounded-lg font-mono text-txt
/// placeholder:text-faint focus:border-accent disabled:opacity-50`, paddings `px`, `py`, text
/// `size` px. `focus_key` is the `shell.local` key that holds the key of the focused field.
pub struct Field<'a> {
    pub key: String,
    pub label: String,
    pub placeholder: String,
    pub size: f32,
    pub px: f32,
    pub py: f32,
    pub focus_key: &'a str,
    pub secure: bool,
}

impl Field<'_> {
    pub fn build<S: ShellHost>(self, s: &S, disabled: bool) -> El {
        let c = colors();
        let key = self.key.clone();
        let focused = s.shell().local(self.focus_key).and_then(Value::as_str) == Some(key.as_str());
        let edit = s.field(&key).cloned().unwrap_or_default();
        let style = mono(self.size);
        let mut input = rune::text_input(&edit, style)
            .key(key.clone())
            .label(self.label)
            .single_line()
            .color(c.txt)
            .placeholder(self.placeholder, c.faint)
            .placeholder_font(style)
            .caret(c.txt, tokens::hex("#3e5c8b"))
            .h(style.size * NORMAL + 2.0 * self.py + 2.0)
            .w_full()
            .px(self.px)
            .py(self.py)
            .radius(r_lg())
            .fill(c.bg)
            .border(1.0, if focused && !disabled { c.accent } else { c.edge })
            .border_layout()
            .no_focus_ring();
        if self.secure {
            input = input.secure();
        }
        if disabled {
            return input.read_only(true).focusable(false).opacity(0.5);
        }
        let fk = self.focus_key.to_owned();
        let k2 = key.clone();
        input.on_edit(move |s: &mut S| s.field_mut(&key)).on_focus_change(move |s: &mut S, on: bool, _tx: &mut Tx| {
            let now = s.shell().local(&fk).and_then(Value::as_str) == Some(k2.as_str());
            if on {
                s.act(Action::Local(fk.clone(), json!(k2)));
            } else if now {
                s.act(Action::Local(fk.clone(), Value::Null));
            }
        })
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

// ---- The frame ----

/// The radial backdrop of both parts: `radial-gradient(ellipse at 50% 38%, rgba(224,164,90,0.08)
/// 0%, transparent 52%), #0f1113`. CSS sizes the ellipse to the farthest corner: the
/// farthest-side radii (half the width, 62% of the height) times the square root of 2.
pub fn backdrop(key: &str) -> El {
    let (w, h) = tokens::viewport();
    let k = std::f32::consts::SQRT_2;
    el().key(key.to_owned())
        .pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0))
        .fill(tokens::hex("#0f1113"))
        .radial_gradient([0.5, 0.38], [w * 0.5 * k, h * 0.62 * k], [(0.0, colors().accent.alpha(0.08)), (0.52, Color::TRANSPARENT)])
}

/// The card: `onboarding-card w-full max-w-[34rem] max-h-full rounded-2xl border border-edge
/// bg-panel shadow-[0_24px_80px_rgba(0,0,0,0.45)]` in a viewport with `px-4 py-6`.
pub fn card(key: &str) -> El {
    let c = colors();
    let (w, h) = tokens::viewport();
    col()
        .key(key.to_owned())
        // The viewport pad `px-4 py-6` is in rem, and the root font size scales with the width.
        .w(rem(34.0).min(w - rem(2.0)))
        .max_h(h - rem(3.0))
        .radius(r_2xl())
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        .shadow(24.0, 80.0, Color::BLACK.alpha(0.45))
        .shadow_outside()
}

/// A modal layer: the backdrop, then the modal (with no scrim of its own) over it.
pub fn layer(key: &str, modal: El) -> El {
    el().key(key.to_owned()).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)).child(backdrop(&format!("{key}-backdrop"))).child(modal)
}

// ---- Helpers ----

/// The text of a failed request, as React's `Error.message`: the body `error` of an HTTP error
/// (`"<path>: HTTP <status>: <error>"`), else the whole text.
pub fn error_message(e: &str) -> String {
    match e.find(": HTTP ") {
        Some(i) => e[i + 2..].split_once(": ").map_or(e, |(_, m)| m).to_owned(),
        None => e.to_owned(),
    }
}

/// A headless snapshot (`--snap`, `--tree`, `--trace`, `--frames`). It reads a
/// missing `pmharness.onboarding.firstRunSkipped` or `pmharness.wizardSeen` as handled. A headless run
/// also opens no URL in the system browser.
pub fn headless() -> bool {
    std::env::args().any(|a| ["--snap", "--tree", "--trace", "--frames"].contains(&a.as_str()))
}

/// `shell.local` key of a React `localStorage` key.
pub fn storage_key(key: &str) -> String {
    format!("{}{key}", marionette_ui::shell::STORAGE_PREFIX)
}

/// A storage flag: `Some(true)` for `"1"`, `Some(false)` for `"0"`, None when not set.
pub fn storage_flag(shell: &marionette_ui::Shell, key: &str) -> Option<bool> {
    match shell.local(&storage_key(key))? {
        Value::String(s) if s == "1" => Some(true),
        Value::String(s) if s == "0" => Some(false),
        Value::Number(n) if n.as_f64() == Some(1.0) => Some(true),
        Value::Number(n) if n.as_f64() == Some(0.0) => Some(false),
        Value::Bool(b) => Some(*b),
        _ => None,
    }
}

/// Saves a storage flag as React does (`"1"` / `"0"`).
pub fn set_storage_flag<S: ShellHost>(s: &mut S, key: &str, on: bool) {
    s.act(Action::Local(storage_key(key), json!(if on { "1" } else { "0" })));
}

/// The storage keys of `state/onboardingStore.ts`.
pub const LS_CONFIGURED: &str = "pmharness.onboarding.configured";
pub const LS_FIRST_RUN_SKIPPED: &str = "pmharness.onboarding.firstRunSkipped";
pub const LS_WIZARD_SEEN: &str = "pmharness.wizardSeen";

/// `setConfigured(value)`.
pub fn set_configured<S: ShellHost>(s: &mut S, value: bool) {
    set_storage_flag(s, LS_CONFIGURED, value);
    if value {
        set_storage_flag(s, LS_WIZARD_SEEN, true);
    }
}

/// `skipFirstRun()`.
pub fn skip_first_run<S: ShellHost>(s: &mut S) {
    set_storage_flag(s, LS_FIRST_RUN_SKIPPED, true);
    set_storage_flag(s, LS_WIZARD_SEEN, true);
}

/// `openOnboardingKeyUrl`: the system browser (`harnessIPC.openExternal`). Not in a headless run.
pub fn open_url<S: ShellHost>(s: &mut S, url: &str) {
    if !headless() {
        s.act(Action::OpenUrl(url.to_owned()));
    }
}

#[cfg(test)]
mod tests {
    use super::error_message;

    #[test]
    fn error_message_takes_the_body_error() {
        assert_eq!(error_message("/api/providers/key: HTTP 400: Invalid API key"), "Invalid API key");
        assert_eq!(error_message("POST /api/x: connection refused"), "POST /api/x: connection refused");
    }
}
