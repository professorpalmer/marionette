//! The closed token set of the Marionette UI, copied from the React app:
//! `webapp/tailwind.config.js` (colors, font sizes, motion) and `webapp/src/index.css`
//! (`--shell-*` variables, the responsive root font size).
//!
//! Every feature takes its colors, sizes and radii from here. Do not write a color or a size
//! that the React app takes from its theme as a literal in a feature crate.

use rune::Color;
use rune::tok::{Family, TextStyle};
use std::sync::OnceLock;
use std::sync::atomic::{AtomicU64, Ordering};

/// The window width that the reference screenshots use. The React root font size depends on
/// the width (`clamp(11.5px, 0.62vw + 7.1px, 16px)`), so sizes here are for this width.
pub const REFERENCE_WIDTH: f32 = 1280.0;

/// The window size in CSS px, set by the app at the start of each frame.
static VIEWPORT: AtomicU64 = AtomicU64::new(((REFERENCE_WIDTH.to_bits() as u64) << 32) | 820f32.to_bits() as u64);

/// The app calls this at the start of each view, before a feature reads a size.
pub fn set_viewport(width: f32, height: f32) {
    VIEWPORT.store(((width.to_bits() as u64) << 32) | height.to_bits() as u64, Ordering::Relaxed);
}

/// The window size in CSS px (width, height).
pub fn viewport() -> (f32, f32) {
    let v = VIEWPORT.load(Ordering::Relaxed);
    (f32::from_bits((v >> 32) as u32), f32::from_bits(v as u32))
}

/// The backing scale of the window (2 on a Retina display), set by the app at the start of
/// each view. A surface that draws device pixels (the terminal grid, a browser page) reads it.
static SCALE: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0x4000_0000);

/// The app calls this at the start of each view.
pub fn set_scale(scale: f32) {
    SCALE.store(scale.to_bits(), Ordering::Relaxed);
}

/// The backing scale of the window.
pub fn scale() -> f32 {
    f32::from_bits(SCALE.load(Ordering::Relaxed))
}

/// Does the window frame show the native glass material now? Set by the app at the start of
/// each view (`apps/desktop/src/glass.rs`).
static FRAME_GLASS: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// The app calls this at the start of each view.
pub fn set_frame_glass(on: bool) {
    FRAME_GLASS.store(on, Ordering::Relaxed);
}

/// True while the window frame shows the native glass material (`:root[data-marionette-glass]`).
pub fn frame_glass() -> bool {
    FRAME_GLASS.load(Ordering::Relaxed)
}

/// Is glass on in the saved state (React `glassActive`, the `data-marionette-glass` attribute)?
/// Set by the app at the start of each view. It does not need the native material: the React
/// page sets the attribute from the state alone. With no state (a headless run) the defaults
/// apply, and the defaults are glass.
static GLASS_MODE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(true);

/// The app calls this at the start of each view.
pub fn set_glass_mode(on: bool) {
    GLASS_MODE.store(on, Ordering::Relaxed);
}

/// True while glass is on in the saved state (`:root[data-marionette-glass]`).
pub fn glass_mode() -> bool {
    GLASS_MODE.load(Ordering::Relaxed)
}

/// `--shell-panel-border`: white at 0.08 while glass is on, else white at 0.05.
pub fn panel_border() -> Color {
    Color::WHITE.alpha(if glass_mode() { 0.08 } else { 0.05 })
}

/// The fill of a part of the window frame (the left rail, its title band, the gutters). The
/// window paints the frame tint once, so while glass shows these parts are transparent over it
/// (`--shell-chrome: transparent`, `--shell-sidebar: transparent`). Else they are
/// `--shell-frame`. A headless or parity run never has glass.
pub fn frame_fill() -> Color {
    if frame_glass() { Color::TRANSPARENT } else { colors().shell_frame }
}

/// React `html { font-size }` at `width`: `clamp(11.5px, 0.62vw + 7.1px, 16px)`.
pub fn root_font_at(width: f32) -> f32 {
    (0.0062 * width + 7.1).clamp(11.5, 16.0)
}

/// React `html { font-size }` at the current window width.
pub fn root_font() -> f32 {
    root_font_at(viewport().0)
}

/// `n` rem at the current window width (Tailwind spacing `p-3` is 0.75 rem). A size that
/// React gives in rem (Tailwind spacing and `text-*` sizes) must use this, so it scales with
/// the window like React. A size that React gives in px stays a plain number.
pub fn rem(n: f32) -> f32 {
    n * root_font()
}

/// Body text: `0.8125rem`.
pub fn body_size() -> f32 {
    rem(0.8125)
}

/// The sans family of the React app (`-apple-system`): SF Pro, the system UI font.
pub const SANS: Family = Family::Named("System Font, -apple-system, Inter");
/// `ui-monospace` / SF Mono.
pub const MONO: Family = Family::SystemMono;

/// A sans text style. Tailwind `text-ui-12` is `ui(12.0, 400.0)`.
pub const fn ui(size: f32, weight: f32) -> TextStyle {
    TextStyle::new(size, weight).family(SANS)
}

/// A monospace text style.
pub const fn mono(size: f32, weight: f32) -> TextStyle {
    TextStyle::new(size, weight).family(MONO)
}

/// Motion: Tailwind `duration-fast` and `duration-base`, in seconds, and the one easing curve
/// `cubic-bezier(0.2, 0, 0, 1)`.
pub const DURATION_FAST: f32 = 0.120;
pub const DURATION_BASE: f32 = 0.200;
pub const EASE: [f32; 4] = [0.2, 0.0, 0.0, 1.0];

/// Radii seen in the React UI.
pub const RADIUS_PANEL: f32 = 12.0; // --shell-panel-radius
pub const RADIUS_LG: f32 = 8.0; // rounded-lg
pub const RADIUS_MD: f32 = 6.0; // rounded-md

/// The colors. Names are the Tailwind names (`bg-panel2` is `colors().panel2`).
#[derive(Clone, Debug)]
pub struct Colors {
    pub bg: Color,
    pub panel: Color,
    pub panel2: Color,
    pub edge: Color,
    pub edge2: Color,
    pub txt: Color,
    pub muted: Color,
    pub faint: Color,
    pub accent: Color,
    pub accent2: Color,
    pub good: Color,
    pub warn: Color,
    pub risk: Color,
    /// `--shell-*`
    pub shell_frame: Color,
    pub shell_sidebar: Color,
    pub shell_chat: Color,
    pub shell_panel: Color,
    pub shell_selection: Color,
    pub shell_overlay: Color,
}

/// Parses `#rrggbb` or `#rrggbbaa`. Panics on a bad literal: tokens are fixed at build time.
pub fn hex(s: &str) -> Color {
    rune::color::hex(s).unwrap_or_else(|| panic!("bad color token {s}"))
}

pub fn colors() -> &'static Colors {
    static C: OnceLock<Colors> = OnceLock::new();
    C.get_or_init(|| Colors {
        bg: hex("#0f1113"),
        panel: hex("#181a1d"),
        panel2: hex("#22262b"),
        edge: hex("#2c3036"),
        edge2: hex("#3b4046"),
        txt: hex("#ececef"),
        muted: hex("#9aa1ab"),
        faint: hex("#8b919a"),
        accent: hex("#e0a45a"),
        accent2: hex("#23262b"),
        good: hex("#4ec08a"),
        warn: hex("#e0a94e"),
        risk: hex("#e0796b"),
        shell_frame: hex("#0f1113"),
        shell_sidebar: hex("#13161a"),
        shell_chat: hex("#0f1113"),
        shell_panel: hex("#13161a"),
        // Glass is on by default (`windowGlass.ts`, Soft 40), and
        // `:root[data-marionette-glass]` sets the border to white at 0.08 (0.05 without glass).
        shell_selection: hex("#292c31"),
        shell_overlay: hex("#181a1d"),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_panel_border_follows_glass_mode() {
        set_glass_mode(false);
        assert_eq!(panel_border(), Color::WHITE.alpha(0.05));
        set_glass_mode(true);
        assert_eq!(panel_border(), Color::WHITE.alpha(0.08));
    }
}

/// `text` of the React app with its "this Mac" for the system that runs this client. React says
/// "this Mac" on each system.
pub fn this_machine(text: &str) -> String {
    if cfg!(target_os = "macos") { text.to_owned() } else { text.replace("this Mac", "this computer").replace("THIS MAC", "THIS COMPUTER") }
}
