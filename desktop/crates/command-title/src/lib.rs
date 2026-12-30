//! What the row of a tool says.
//!
//! A command shows the note that the model wrote with it ("Run the login tests"), as in Claude
//! Code. The app does not work out what a command does. With no note, the row shows the start of
//! the command. The full command is one click away.
//!
//! The note is a label only. No check reads it: the Run button reads the command.
//!
//! The React app has the same rules in `lib/commandTitle.ts`.

use unicode_segmentation::UnicodeSegmentation;

/// The title of a command.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Title {
    /// The bright first word: "Run", "Ran" or "Running".
    pub verb: String,
    /// The rest: "the login tests". It can be empty.
    pub rest: String,
}

impl Title {
    /// The whole title on one line.
    pub fn text(&self) -> String {
        if self.rest.is_empty() { self.verb.clone() } else { format!("{} {}", self.verb, self.rest) }
    }
}

/// How a tool other than a command reads: ("Asked", "Asking", "the wiki"). None for a tool that
/// the app names by its own words. The React app has the same table (`toolTitle`).
pub fn tool(name: &str) -> Option<(&'static str, &'static str, &'static str)> {
    Some(match name {
        "query_wiki" | "search_wiki" | "wiki" => ("Asked", "Asking", "the wiki"),
        "search_tools" => ("Looked for", "Looking for", "a tool"),
        "run_ipython" => ("Ran", "Running", "some Python"),
        "view_image" => ("Looked at", "Looking at", "an image"),
        "wait" => ("Waited", "Waiting", "for work to finish"),
        "read_output" | "read_tool_output" => ("Read", "Reading", "the output"),
        "browser" | "browser_use" => ("Used", "Using", "the browser"),
        "computer" | "computer_use" => ("Used", "Using", "the computer"),
        "manage_mcp" => ("Changed", "Changing", "MCP servers"),
        "call_mcp" => ("Used", "Using", "an MCP tool"),
        "get_mcp_tools" => ("Listed", "Listing", "the MCP tools"),
        "list_mcp_resources" => ("Listed", "Listing", "the MCP resources"),
        "read_mcp_resource" => ("Read", "Reading", "an MCP resource"),
        "mcp_auth" => ("Signed in to", "Signing in to", "an MCP server"),
        "relocate_session" => ("Moved", "Moving", "the session"),
        "memory" => ("Used", "Using", "memory"),
        "codegraph_search" | "codegraph_context" | "codegraph_affected" | "codegraph" | "search_codegraph" => ("Searched", "Searching", "the code graph"),
        "open_project" => ("Opened", "Opening", "a project"),
        "todo" | "todowrite" | "todo_write" => ("Updated", "Updating", "the plan"),
        "run_swarm" => ("Ran", "Running", "a swarm"),
        "run_parallel" => ("Ran", "Running", "workers"),
        "run_implement" => ("Ran", "Running", "a build worker"),
        "run_flow" | "flow_control" => ("Ran", "Running", "a flow"),
        _ => return None,
    })
}

/// How many characters of a command with no note show.
const SHORT: usize = 60;

/// The title of a command. `running` picks "Running" over "Ran" when there is no note.
pub fn title(command: &str, note: &str, running: bool) -> Title {
    let mut words = note.split_whitespace();
    if let Some(verb) = words.next() {
        return Title { verb: verb.into(), rest: words.collect::<Vec<_>>().join(" ") };
    }
    Title { verb: if running { "Running" } else { "Ran" }.into(), rest: short(command) }
}

/// The start of a command, without a leading `cd <dir> &&`.
fn short(command: &str) -> String {
    let all = command.split_whitespace().collect::<Vec<_>>().join(" ");
    if all.is_empty() {
        return "a command".into();
    }
    // The goal of `run_command_batch`.
    if let Some(n) = all.strip_prefix("command batch (").and_then(|r| r.strip_suffix(')')) {
        return n.into();
    }
    let text = Some(strip_leading_cd(&all)).filter(|t| !t.is_empty()).unwrap_or(&all);
    cut_text(text, SHORT)
}

/// The start of `text`, at most `max` letters with the ellipsis. An emoji is one letter.
pub fn cut_text(text: &str, max: usize) -> String {
    if text.graphemes(true).nth(max).is_none() {
        return text.into();
    }
    let start: String = text.graphemes(true).take(max - 1).collect();
    format!("{}\u{2026}", start.trim_end())
}

/// React `LEADING_CD`: one or more `cd <dir> &&` (or `;`) at the start.
pub fn strip_leading_cd(g: &str) -> &str {
    let next = |t: &'_ str| -> Option<usize> { t.starts_with("&&").then_some(2).or(t.starts_with(';').then_some(1)) };
    let mut rest = g;
    while let Some(after) = rest.strip_prefix("cd ").map(str::trim_start) {
        let quoted = after.chars().next().filter(|q| matches!(q, '"' | '\'')).and_then(|q| after[1..].find(q)).map(|i| i + 2);
        // The first space, `;` or `&&` ends the name. A backslash keeps the next character.
        let plain = || {
            let mut chars = after.char_indices();
            while let Some((i, c)) = chars.next() {
                if c == '\\' {
                    chars.next();
                } else if c.is_whitespace() || c == ';' || after[i..].starts_with("&&") {
                    return i;
                }
            }
            after.len()
        };
        // What follows the `&&` or `;` after a folder of `dir` bytes. `cd && ls` has no folder.
        let cut = |dir: usize| {
            let tail = after[dir..].trim_start();
            next(tail).filter(|_| dir > 0).map(|n| tail[n..].trim_start())
        };
        // `"$HOME"/app` goes on after its quotes, so it reads as a plain name.
        let Some(t) = quoted.and_then(cut).or_else(|| cut(plain())) else { return rest };
        rest = t;
    }
    rest
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ran(command: &str, note: &str) -> String {
        title(command, note, false).text()
    }

    #[test]
    fn a_note_shows_as_it_is() {
        assert_eq!(title("rg -n login src | head", "Find login code\n in src", true), Title { verb: "Find".into(), rest: "login code in src".into() });
        assert_eq!(ran("rm -rf build", "Tidy"), "Tidy");
    }

    /// The React app has the same examples in `commandTitle.test.ts`.
    #[test]
    fn a_command_with_no_note_shows_its_start() {
        for (command, want) in [
            ("git status", "Ran git status"),
            ("cd ~/app && npm test", "Ran npm test"),
            ("cd ~/app", "Ran cd ~/app"),
            ("cd && ls", "Ran cd && ls"),
            ("cd a&&cd 'b c' && ls", "Ran ls"),
            ("cd ~/app; sed -n 730,800p harness/send_loop.py; grep -n x harness/send_loop.py | head -80", "Ran sed -n 730,800p harness/send_loop.py; grep -n x harness/sen\u{2026}"),
            ("cd my\\ dir && ls -la", "Ran ls -la"),
            ("cd \"$HOME\"/app && npm test", "Ran npm test"),
            ("cd \"a b\"/c && ls", "Ran cd \"a b\"/c && ls"),
            ("cd a\\\\ && ls", "Ran ls"),
            ("cd app;ls && rm -rf out", "Ran ls && rm -rf out"),
            ("cd app&&make && make test", "Ran make && make test"),
            ("  ls \n  -la ", "Ran ls -la"),
            ("command batch (4 commands)", "Ran 4 commands"),
            ("", "Ran a command"),
        ] {
            assert_eq!(ran(command, " "), want, "{command}");
        }
        assert_eq!(title("npm test", "", true).text(), "Running npm test");
    }

    #[test]
    fn an_emoji_is_one_letter() {
        let flags = |n: usize| "\u{1f1fa}\u{1f1f8}".repeat(n);
        assert_eq!(ran(&format!("echo {}", flags(60)), ""), format!("Ran echo {}\u{2026}", flags(54)));
    }

    #[test]
    fn a_known_tool_has_a_name() {
        assert_eq!(tool("query_wiki"), Some(("Asked", "Asking", "the wiki")));
        assert_eq!(tool("constructor"), None);
    }
}
