//! The shared base of the Marionette Rune client: design tokens copied from the React app,
//! the theme that paints the reused OpenCode parts, and the shell data model that features read.

pub mod board;
pub mod chat_work;
pub mod diagnostic;
pub mod jobs;
pub mod links;
pub mod modal;
pub mod row_edits;
pub mod scroll;
pub mod settings;
pub mod shell;
pub mod text_links;
pub mod theme;
pub mod tokens;

pub use board::{Board, BoardOp};
pub use shell::{Action, AppFacts, SessionInfo, Shell, ShellHost};

/// The `on_input_key` of a multi-line field: plain Enter adds a line, as in a `<textarea>`. Rune
/// does that on Shift+Enter only. True when the key is used.
pub fn enter_line(edit: &mut rune::TextEdit, ev: &rune::KeyEvent) -> bool {
    let enter = ev.key == rune::Key::Enter && ev.mods == rune::Mods::default() && !edit.is_composing();
    if enter {
        edit.insert("\n");
    }
    enter
}

/// The box around a field with more than one line, at most `height` high. The text stays in it and
/// scrolls. Rune draws the text of a field past the height of the field, also with a scroll on it.
pub fn field_box(key: impl Into<String>, height: f32, input: rune::El) -> rune::El {
    rune::col().key(key.into()).w_full().max_h(height).scroll(rune::ScrollSpec::default()).child(input.w_full())
}
