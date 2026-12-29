//! Text styles and the shared parts of the Economics panel.
//!
//! The text sizes are Tailwind `text-ui-*` (px, `webapp/tailwind.config.js`): they do not scale
//! with the window. The spacing is Tailwind rem, so it uses `tokens::rem`.

use marionette_ui::tokens::{self, colors, rem};
use rune::tok::TextStyle;
use rune::{Color, El, col, el, row, text};

/// `text-ui-*` line height: 1.5.
const LINE: f32 = 1.5;
/// `leading-snug`: 1.375.
const SNUG: f32 = 1.375;
/// `tabular-nums`.
pub const TNUM: &str = "'tnum' 1";

/// The body letter spacing: `letter-spacing: 0.005em` of the body size, inherited in px.
fn tracking() -> f32 {
    tokens::body_size() * 0.005
}

/// A sans style of `size` px with the `text-ui-*` line height.
pub fn sans(size: f32, css_weight: f32) -> TextStyle {
    tokens::ui(size, css_weight).lh(size * LINE).tracking(tracking())
}

/// A sans style of `size` px with `leading-snug`.
pub fn snug(size: f32) -> TextStyle {
    tokens::ui(size, 400.0).lh(size * SNUG).tracking(tracking())
}

/// Rune draws `tokens::MONO` about 0.15 px wider for each character than Chrome draws
/// `ui-monospace` (measured on the job ids at 10 px).
const MONO_WIDTH_FIX: f32 = -0.15;

/// `font-mono text-ui-10`.
pub fn mono10() -> TextStyle {
    tokens::mono(10.0, 400.0).lh(10.0 * LINE).tracking(tracking() + MONO_WIDTH_FIX)
}

/// The advance of a space in the sans face, in em, plus the letter spacing: the `{" "}` between
/// two spans.
fn space(style: TextStyle) -> f32 {
    style.size * 0.278 + tracking()
}

/// A value in tabular figures.
pub fn tnum(style: TextStyle) -> TextStyle {
    style.features(TNUM)
}

/// `border-edge/<alpha>`.
pub fn edge(alpha: f32) -> Color {
    colors().edge.alpha(alpha)
}

/// `text-good/65`.
pub fn good() -> Color {
    colors().good.alpha(0.65)
}

/// One line of text.
pub fn line(words: impl Into<String>, style: TextStyle, color: Color) -> El {
    text(words.into()).font(style).color(color).single_line()
}

/// A paragraph that wraps in the width it gets.
pub fn para(words: impl Into<String>, style: TextStyle, color: Color) -> El {
    text(words.into()).font(style).color(color).wrap().w_full()
}

/// `<span>{label}</span>{" "}<span class="tabular-nums text-txt">{value}</span>`. Two text
/// elements: a color span in Rune rich text draws in another face.
pub fn pair(label: &str, value: &str, style: TextStyle, color: Color) -> El {
    row()
        .gap(space(style))
        .child(line(label, style, color))
        .child(line(value, style, colors().txt))
}

/// A Rune border takes no layout space. A CSS border does, so each bordered side adds it as
/// padding.
pub const BORDER: f32 = 1.0;

/// `rounded-md border border-edge/50 bg-panel2/20` with padding `px` x `py`: the box around a
/// stat grid.
pub fn stat_box(px: f32, py: f32) -> El {
    col()
        .w_full()
        .radius(rem(0.375))
        .border(BORDER, edge(0.5))
        .fill(colors().panel2.alpha(0.2))
        .px(px + BORDER)
        .py(py + BORDER)
}

/// A 1 px top border in `color`, with its space.
pub fn top_rule(e: El, color: Color, pt: f32) -> El {
    e.border_sides([BORDER, 0.0, 0.0, 0.0], color).pt(pt + BORDER)
}

/// One stat of a grid: a `text-ui-10 text-muted` label over a `text-ui-15 font-medium` value.
pub fn stat(label: &str, value: &str, value_color: Color) -> El {
    col()
        .w(0.0)
        .grow(1.0)
        .min_w(0.0)
        .child(line(label, sans(10.0, 400.0), colors().muted).truncate().min_w(0.0))
        .child(line(value, tnum(sans(15.0, 500.0)), value_color).mt(rem(0.125)))
}

/// A two-column grid of stats: `grid-cols-2`, `gap-x` and `gap-y`.
pub fn stat_grid(cells: Vec<El>, gap_x: f32, gap_y: f32) -> El {
    let mut grid = col().w_full().gap(gap_y);
    let mut cells = cells.into_iter();
    while let Some(a) = cells.next() {
        let b = cells.next().unwrap_or_else(|| el().w(0.0).grow(1.0));
        grid = grid.child(row().w_full().gap(gap_x).child(a).child(b));
    }
    grid
}

/// `flex justify-between`: `left` and `right` on one line.
pub fn spread(left: El, right: El, gap: f32) -> El {
    row().w_full().gap(gap).items_center().child(left.min_w(0.0).shrink()).child(el().grow(1.0)).child(right)
}
