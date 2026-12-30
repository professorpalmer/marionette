//! Paints the reused OpenCode parts (session-view, its markdown and code) in Marionette colors.
//! It registers a theme with OpenCode's token names and makes it the active theme, so every
//! `pal(dark)` call returns Marionette colors.

use std::sync::OnceLock;

use rune::Color;
use serde_json::{Map, Value};

/// OpenCode token name to Marionette hex. Keys are from opencode-rune `apps/desktop/assets/theme.json`.
const DARK: &[(&str, &str)] = &[
    ("background-bg-base", "#0f1113"),
    ("background-bg-deep", "#13161a"),
    ("background-bg-layer-01", "#181a1d"),
    ("background-bg-layer-02", "#22262b"),
    ("background-bg-layer-03", "#2c3036"),
    ("background-bg-layer-04", "#3b4046"),
    ("background-bg-contrast", "#3b4046"),
    ("background-bg-accent", "#e0a45a"),
    ("border-border-base", "#2c3036"),
    ("border-border-muted", "#22262b"),
    ("border-border-strong", "#3b4046"),
    ("border-border-focus", "#e0a45a"),
    ("text-text-base", "#ececef"),
    ("text-text-contrast", "#ffffff"),
    ("text-text-muted", "#9aa1ab"),
    ("text-text-faint", "#8b919a"),
    ("text-text-accent", "#e0a45a"),
    ("text-text-accent-hover", "#e8b673"),
    ("text-text-code-accent", "#e0a45a"),
    // A file link in reply prose: `text-accent/90` (`MarkdownCode` in `TranscriptList.tsx`).
    ("text-text-code-path", "#e0a45ae6"),
    ("icon-icon-base", "#9aa1ab"),
    ("icon-icon-muted", "#8b919a"),
    ("icon-icon-faint", "#5c626b"),
    ("icon-icon-contrast", "#ececef"),
    ("icon-icon-accent", "#e0a45a"),
    ("icon-icon-accent-hover", "#e8b673"),
];

fn map(pairs: &[(&str, &str)]) -> Map<String, Value> {
    pairs.iter().map(|(k, v)| ((*k).to_owned(), Value::String((*v).to_owned()))).collect()
}

/// The colors of code. The chat and the editor use the same ones.
pub struct Code {
    pub syntax: rune_kit::syntax::SyntaxTheme,
    /// Code that no rule colors.
    pub plain: Color,
    pub selection: Color,
}

pub fn code() -> &'static Code {
    static CODE: OnceLock<Code> = OnceLock::new();
    CODE.get_or_init(|| {
        let p = opencode_ui::palette::pal(true);
        let base = rune_kit::syntax::SyntaxTheme::from_kit(&opencode_ui::palette::kit(&p));
        Code { syntax: p.syntax.syntax(base, p.diff_add, p.diff_del), plain: p.text, selection: p.timeline_selection }
    })
}

/// Registers the Marionette theme and makes it active. Call once at startup, before the first frame.
pub fn install() {
    opencode_ui::themes::register("marionette", "Marionette", [map(&[]), map(DARK)]);
    opencode_ui::themes::set_active("marionette");
}
