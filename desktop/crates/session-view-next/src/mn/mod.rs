//! Marionette parts of the timeline that have no OpenCode design: the edit diff, the turn
//! changes footer, the secret request card, the worker bubbles, the plan card, find in chat, the
//! Run button of a command row and the link menu. Each matches its React component.

use std::collections::HashMap;

use rune::{Color, TextEdit, TextStyle};

use crate::style::{MN_SANS, MN_TRACKING, mn_color};

pub mod changes;
pub mod edit_diff;
pub mod tool_card;
pub mod find;
pub mod link_menu;
pub mod plan;
pub mod risk;
pub mod secret_card;
pub mod worker;

/// The local state of the Marionette parts, in [`crate::ViewState`].
#[derive(Default)]
pub struct MnState {
    /// The typed value of each pending secret request, by its key. It never leaves this
    /// field except through [`crate::TimelineHost::answer_secret_request`].
    pub(crate) secrets: HashMap<String, TextEdit>,
    /// Find in chat (Cmd/Ctrl+F).
    pub find: find::Find,
    /// The plan card latch and fold of each session.
    pub(crate) plan: plan::PlanState,
    /// The command row that waits for its second click ("Confirm run"), and when that ends.
    pub(crate) run_confirm: Option<(String, f64)>,
    /// A change of this state that the rows must draw.
    pub(crate) version: u64,
    /// The turns whose Review list is open, by footer key.
    pub(crate) reviews: std::collections::HashSet<String>,
    /// The tool rows whose card is open.
    pub(crate) cards: std::collections::HashSet<String>,
    /// Changes when the open cards or the Run confirm change: the key of a tool group row.
    pub(crate) tools: u64,
}

impl MnState {
    pub(crate) fn bump(&mut self) {
        self.version = self.version.wrapping_add(1);
    }
    /// A change that a tool row draws (an open card, the Run confirm).
    pub(crate) fn bump_tools(&mut self) {
        self.tools = self.tools.wrapping_add(1);
        self.bump();
    }
    /// Changes whenever a tool row of a group must draw again.
    pub fn tools_version(&self) -> u64 {
        self.tools
    }
    /// Changes whenever a part of this state that a row draws changes.
    pub fn version(&self) -> u64 {
        self.version
    }
}

// The React colors, the values of `marionette_ui::tokens::colors()` (this crate does not depend
// on `marionette-ui`), as `receipts.rs` keeps them.
pub(crate) const TXT: &str = "#ececef";
pub(crate) const MUTED: &str = "#9aa1ab";
pub(crate) const FAINT: &str = "#8b919a";
pub(crate) const ACCENT: &str = "#e0a45a";
pub(crate) const GOOD: &str = "#4ec08a";
pub(crate) const WARN: &str = "#e0a94e";
pub(crate) const RISK: &str = "#e0796b";
/// `border-edge`.
pub(crate) const EDGE: &str = "#2c3036";
/// `border-edge2`.
pub(crate) const EDGE2: &str = "#3b4046";
/// `bg-panel`.
pub(crate) const PANEL: &str = "#181a1d";
/// `bg-panel2`.
pub(crate) const PANEL2: &str = "#22262b";
/// `bg-bg`.
pub(crate) const BG: &str = "#0f1113";

/// A React color token at `alpha` (Tailwind `/NN`).
pub(crate) fn tone(hex: &str, alpha: f32) -> Color {
    mn_color(hex).alpha(alpha)
}

pub(crate) const fn sans(px: f32, weight: f32) -> TextStyle {
    TextStyle::new(px, weight).lh(px * 1.5).tracking(MN_TRACKING).family(MN_SANS)
}
/// `font-mono`. Rune draws SF Mono 0.0155 em wider than Chrome draws `ui-monospace`.
pub(crate) const fn mono(px: f32) -> TextStyle {
    TextStyle::new(px, 400.0).lh(px * 1.375).tracking(MN_TRACKING - 0.0155 * px).family(rune::tok::Family::SystemMono)
}
pub(crate) const UI_10: TextStyle = sans(10.0, 400.0);
pub(crate) const UI_11: TextStyle = sans(11.0, 400.0);
pub(crate) const UI_11_MEDIUM: TextStyle = sans(11.0, 500.0);
pub(crate) const UI_12: TextStyle = sans(12.0, 400.0);
/// `text-ui-13 leading-snug`.
pub(crate) const UI_13: TextStyle = TextStyle::new(13.0, 400.0).lh(13.0 * 1.375).tracking(MN_TRACKING).family(MN_SANS);

/// The find stamp of row `key` with the versions of the Marionette parts mixed in: the row
/// stamp cache keys on the transcript version, and this state changes without it (a typed
/// secret, an open diff, the Undo state of the host).
pub fn row_stamp<S: crate::TimelineHost>(s: &S, key: &str) -> u64 {
    let mn = s.mn();
    let mix = mn.version.wrapping_mul(0x9e37_79b9_7f4a_7c15) ^ s.mn_version().rotate_left(29);
    s.find_row_version(key) ^ mix
}

/// Advances the Marionette parts for one frame: the Run confirm ends after
/// [`risk::RUN_CONFIRM_SECS`], and find in chat keeps its matches ([`find::sync`]). True when
/// a row must draw again.
pub fn poll<S: crate::TimelineHost>(s: &mut S, now: f64, tx: &mut rune::Tx) -> bool {
    let mut changed = find::sync(s, tx);
    if s.mn().run_confirm.as_ref().is_some_and(|(_, until)| now >= *until) {
        let mn = s.mn_mut();
        mn.run_confirm = None;
        mn.bump_tools();
        changed = true;
    }
    changed
}
