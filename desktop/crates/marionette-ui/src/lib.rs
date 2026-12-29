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
pub use shell::{Action, AppFacts, SessionInfo, Shell, ShellHost, age};
