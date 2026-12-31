//! The Allowed commands group: what the operator always allows in full-auto ("Always allow" on
//! an approval card), with a button that takes it back.

use marionette_ui::settings::{self, ButtonKind, Row};
use marionette_ui::tokens::colors;
use marionette_ui::{Action, ShellHost};
use rune::{El, Tx, text};
use serde_json::{Value, json};

use crate::{focus_reveal, font, mono_font};

/// `GET`: `{"commands": [{"id", "command", "workspace_root", "approved_at"}]}`, newest first.
pub const LIST: &str = "/api/commands/allowed";
/// `POST {"id"}`: the reply has the new list.
const REMOVE: &str = "/api/commands/allowed/remove";
/// A longer command shows its start.
const SHOWN: usize = 300;

/// The state of a new mount: no error of an earlier press.
pub(crate) fn mount<S: ShellHost>(s: &mut S) {
    s.act(Action::ForgetPost(REMOVE.into()));
}

fn line(key: &str, words: &str, color: rune::Color) -> El {
    text(words.to_owned()).key(key.to_owned()).font(font(11.0, 400.0)).color(color).wrap().px(marionette_ui::tokens::rem(0.75)).py(marionette_ui::tokens::rem(0.5))
}

/// The group.
pub fn group<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let shell = s.shell();
    let list = shell.get(LIST).and_then(|v| v["commands"].as_array());
    let mut rows: Vec<El> = list.into_iter().flatten().map(|v| command_row::<S>(v)).collect();
    if rows.is_empty() {
        let words = match (list, shell.get_error(LIST)) {
            (Some(_), _) => "No command is always allowed.",
            (None, Some(_)) => "The list did not load.",
            (None, None) => "Loading...",
        };
        rows.push(line("safety-commands-none", words, c.faint));
    }
    if let Some(Err(_)) = shell.posted(REMOVE) {
        rows.push(line("safety-commands-error", "The command was not removed. It is still allowed.", c.risk).role("alert"));
    }
    settings::group(
        "safety-commands",
        Some("Allowed commands"),
        Some("Full-auto runs these commands without a question, each in its own project folder. To add one, press \"Always allow in this project\" on an approval card."),
        rows,
    )
}

fn command_row<S: ShellHost>(v: &Value) -> El {
    let id = v["id"].as_str().unwrap_or("").to_owned();
    let command = v["command"].as_str().unwrap_or("");
    let mut shown: String = command.chars().take(SHOWN).collect();
    if shown.len() < command.len() {
        shown.push('\u{2026}');
    }
    let key = format!("safety-command-{id}");
    let label = text(shown.clone()).key(format!("{key}-label")).font(mono_font(11.0)).color(colors().txt).wrap_anywhere();
    let button_key = format!("{key}-remove");
    let button = settings::button::<S>(&button_key, "Remove", ButtonKind::Quiet, false, move |s: &mut S, _tx: &mut Tx| {
        if !s.shell().is_posting(REMOVE) {
            s.act(Action::Post { path: REMOVE.into(), body: json!({ "id": id }) });
        }
    })
    .label(format!("Remove {shown}"))
    .press_on_return()
    .on_focus_change(focus_reveal::<S>(&button_key));
    Row::with_label(&key, label).description(v["workspace_root"].as_str().unwrap_or("")).control(button).build()
}
