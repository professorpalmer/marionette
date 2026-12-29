//! How the work of the pilot (thoughts, commands, files) shows in the chat. The choice is a row of
//! Settings > General, and the timeline reads it.

use serde_json::Value;

use crate::Shell;

/// The storage key of the choice.
pub const KEY: &str = "storage:marionette.chatWork";

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum ChatWork {
    /// Each run of thoughts and each run of tool calls has a row of its own.
    Steps,
    /// All work between two texts of the pilot is one fold.
    #[default]
    Grouped,
    /// All work of a turn is one fold, with the texts between. Only the last text stands outside.
    Answer,
}

/// Value and label of each choice, in menu order.
pub const OPTIONS: &[(&str, &str)] = &[("steps", "Every step"), ("grouped", "One fold between texts"), ("answer", "Only the final answer")];

impl ChatWork {
    pub fn id(self) -> &'static str {
        match self {
            ChatWork::Steps => "steps",
            ChatWork::Grouped => "grouped",
            ChatWork::Answer => "answer",
        }
    }

    /// The saved choice. A missing or unknown value is the default.
    pub fn of(shell: &Shell) -> Self {
        let id = shell.local(KEY).and_then(Value::as_str).unwrap_or_default();
        [ChatWork::Steps, ChatWork::Answer].into_iter().find(|w| w.id() == id).unwrap_or_default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_option_reads_back_and_junk_is_the_default() {
        let mut sh = Shell::default();
        assert_eq!(ChatWork::of(&sh), ChatWork::Grouped);
        for (id, _) in OPTIONS {
            sh.local.insert(KEY.into(), Value::from(*id));
            assert_eq!(ChatWork::of(&sh).id(), *id);
        }
        sh.local.insert(KEY.into(), Value::from("x"));
        assert_eq!(ChatWork::of(&sh), ChatWork::Grouped);
    }
}
