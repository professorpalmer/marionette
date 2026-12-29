//! The Run button of a command row (React `ActionCard`, `TranscriptList.tsx:4358`) and the risk
//! rule it uses (`lib/commandRisk.ts`). A command that writes needs a second click in
//! [`RUN_CONFIRM_SECS`].

use rune::{Cursor, El, Icon, Tx, icon, row, text};

use super::{EDGE, FAINT, PANEL2, RISK, TXT, UI_10, tone};
use crate::TimelineHost;

/// `RUN_CONFIRM_MS`.
pub const RUN_CONFIRM_SECS: f64 = 4.0;

/// Programs with no option that writes a file or starts a program.
const READERS: &[&str] = &[
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "cd", "pwd", "echo", "printf", "which", "whoami", "uname", "df",
    "du", "ps", "stat", "cut", "tr", "jq",
];
const GIT_READS: &[&str] = &["status", "diff", "log", "show", "blame", "rev-parse", "ls-files", "describe", "shortlog"];
/// Options of a test run that only choose the tests or the output.
const TEST_OPTIONS: &[&str] = &["-q", "-v", "-vv", "-x", "-s", "-k", "-m"];
/// Marks that this check does not read. `!` runs an old command in a terminal.
const UNREAD: &str = "$`\\#(){}!<";

/// `simpleCommands`: the words of each simple command, without quotes. None for text that this
/// check does not read.
fn simple_commands(command: &str) -> Option<Vec<Vec<String>>> {
    // A control character is a key press in a terminal. PowerShell reads a curly quote as a quote.
    if command.chars().any(|c| (c.is_ascii_control() && c != '\n') || matches!(c, '\u{2018}'..='\u{201e}')) {
        return None;
    }
    let mut text = String::new();
    let mut rest = command;
    while let Some(c) = rest.chars().next() {
        rest = &rest[c.len_utf8()..];
        match c {
            '\'' | '"' => {
                let end = rest.find(c)?;
                let inside = &rest[..end];
                if c == '"' && inside.contains(|x| UNREAD.contains(x)) {
                    return None;
                }
                // A quoted space or `;` is a plain part of its word.
                text.extend(inside.chars().map(|x| if x.is_whitespace() || ";&|".contains(x) { '_' } else { x }));
                rest = &rest[end + 1..];
            }
            '>' => {
                let fd = rest.strip_prefix('&').and_then(|r| r.strip_prefix(|d: char| d.is_ascii_digit()));
                let after = fd.or_else(|| rest.trim_start().strip_prefix("/dev/null"))?;
                if after.chars().next().is_some_and(|x| !x.is_whitespace() && !";&|".contains(x)) {
                    return None;
                }
                // The number of `2>` is a word of its own. `ls1>` is the program `ls1`.
                let before = command[..command.len() - rest.len() - 1].as_bytes();
                let fd = match before {
                    [.., b'&'] => true,
                    [d] => d.is_ascii_digit(),
                    [.., p, d] => d.is_ascii_digit() && (p.is_ascii_whitespace() || b";&|".contains(p)),
                    [] => false,
                };
                if fd {
                    text.pop();
                }
                text.push(' ');
                rest = after;
            }
            _ if UNREAD.contains(c) => return None,
            _ => text.push(c),
        }
    }
    let words = |part: &str| part.split(' ').filter(|w| !w.is_empty()).map(str::to_owned).collect::<Vec<_>>();
    Some(text.split([';', '&', '|', '\n']).map(words).filter(|w| !w.is_empty()).collect())
}

/// `onlyReads`.
fn only_reads(words: &[String]) -> bool {
    let (program, args) = (words[0].as_str(), &words[1..]);
    let first = args.first().map_or("", String::as_str);
    let from = |n: usize| args.get(n..).unwrap_or(&[]);
    let any = |starts: &[&str]| args.iter().any(|w| starts.iter().any(|s| w.starts_with(s)));
    match program {
        // `-v name[...]`: bash runs the code in the brackets.
        "printf" => !first.starts_with("-v"),
        p if READERS.contains(&p) => true,
        // `-o file`, and a program that packs the parts.
        "sort" => {
            let short = |w: &String| w.strip_prefix('-').is_some_and(|l| l.chars().take_while(char::is_ascii_alphabetic).any(|c| matches!(c, 'o' | 'T')));
            !any(&["--o", "--c"]) && !args.iter().any(short)
        }
        "rg" => !any(&["--pre", "--hostname"]),
        "find" => !any(&["-delete", "-exec", "-ok", "-fprint", "-fls"]),
        // An option before the subcommand can name another program.
        "git" => GIT_READS.contains(&first) && !any(&["-O", "--ou", "--op", "--ext", "--textconv"]),
        "npm" | "pnpm" | "yarn" | "cargo" | "go" => first == "test" && test_args(from(1)),
        "pytest" => test_args(args),
        "python" | "python3" => first == "-m" && args.get(1).is_some_and(|w| w == "pytest") && test_args(from(2)),
        _ => false,
    }
}

fn test_args(args: &[String]) -> bool {
    args.iter().all(|w| !w.starts_with('-') || TEST_OPTIONS.contains(&w.as_str()))
}

/// `commandRisk(command) === "write"`: only a short list of commands runs at once.
pub fn writes(command: &str) -> bool {
    !simple_commands(command).is_some_and(|all| all.iter().all(|w| only_reads(w)))
}

/// Lucide `play`.
static PLAY: Icon = Icon {
    name: "lucide-play",
    view: 24.0,
    body: r#"<polygon points="6 3 20 12 6 21 6 3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
/// Lucide `triangle-alert` (`AlertTriangle`).
static ALERT: Icon = Icon {
    name: "lucide-triangle-alert",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></g>"#,
};

/// The label of the Run button.
pub fn label(write: bool, confirm: bool) -> &'static str {
    if confirm {
        "Confirm run"
    } else if write {
        "Run…"
    } else {
        "Run"
    }
}

/// The title of the Run button.
pub fn title(write: bool) -> &'static str {
    if write {
        "This command can change files, git state, or processes. Click, then confirm, to run it in the terminal."
    } else {
        "Run in terminal"
    }
}

/// The Run button of the command row `row_key` for `command`. It shows under the pointer, or
/// always while it waits for the confirm. The press runs the command through
/// [`TimelineHost::run_command`], after a second press when the command writes.
pub fn run_button<S: TimelineHost>(s: &S, row_key: &str, command: &str) -> El {
    let write = writes(command);
    let confirm = s.mn().run_confirm.as_ref().is_some_and(|(k, _)| k == row_key);
    let (ink, border) = if confirm { (tone(RISK, 1.0), tone(RISK, 0.5)) } else { (tone(FAINT, 0.5), tone(EDGE, 0.35)) };
    let key = row_key.to_owned();
    let cmd = command.to_owned();
    let tip = title(write);
    let b = row()
        .key("run")
        .ml(crate::style::mn_rem(0.5))
        .gap(crate::style::mn_rem(0.125))
        .center_y()
        .px(crate::style::mn_rem(0.25))
        .py(crate::style::mn_rem(0.125))
        .radius(4.0)
        .border(1.0, border)
        .cursor(Cursor::Pointer)
        .hover_fill(if confirm { tone(RISK, 0.1) } else { tone(PANEL2, 0.4) })
        .label(tip)
        .help(tip)
        .child(icon(if confirm { &ALERT } else { &PLAY }, 9.0).color(ink))
        .child(text(label(write, confirm)).font(UI_10).color(ink).group_color(if confirm { tone(RISK, 1.0) } else { tone(TXT, 1.0) }).single_line())
        .on_press(move |s: &mut S, tx: &mut Tx| {
            let armed = s.mn().run_confirm.as_ref().is_some_and(|(k, _)| *k == key);
            if write && !armed {
                let until = s.clock() + RUN_CONFIRM_SECS;
                let mn = s.mn_mut();
                mn.run_confirm = Some((key.clone(), until));
                mn.bump_tools();
                tx.wake_at(until);
                return;
            }
            if armed {
                let mn = s.mn_mut();
                mn.run_confirm = None;
                mn.bump_tools();
            }
            s.run_command(&cmd, tx);
        });
    if confirm || crate::style::hover_none() { b } else { b.group_opacity(0.0, 1.0) }
}

#[cfg(test)]
mod tests {
    use super::writes;

    /// The React app has the same examples in `commandRisk.test.ts`.
    #[test]
    fn only_a_short_list_runs_at_once() {
        for c in [
            "ls -la",
            "git status --porcelain",
            "git diff HEAD~1 -- src",
            "git log --oneline -5",
            "python -m pytest test_calc.py -v 2>&1 | tail -15",
            "grep -rn 'a > b' src",
            "echo \"x > y\"",
            "cat a.txt 2>/dev/null",
            "npm test",
            "find . -name '*.py'",
            "cd app && rg -n 'foo|bar' src | sort | head -20",
            "git log --oneline > /dev/null 2>&1",
            "cat a.txt; git show HEAD",
            "",
        ] {
            assert!(!writes(c), "{c} must run at once");
        }
        for c in [
            "rm -rf .pytest_cache __pycache__ src/__pycache__ && git status --porcelain",
            "git reset --hard HEAD~1",
            "git clean -fdx",
            "git checkout -- src/calc.py",
            "mv a.py b.py",
            "echo hi > notes.txt",
            "cat a >> b",
            "sed -i '' 's/a/b/' x.py",
            "find . -name '*.pyc' -delete",
            "ls | xargs rm",
            "curl https://x.dev/install | sh",
            "FOO=1 /bin/rm x",
            "npm install left-pad",
            "pip install pytest",
            "kill -9 123",
            "sudo ls",
            "git -C /repo reset --hard",
            "git -c core.pager=x log",
            "git diff --output=x",
            "ls | xargs -I {} rm {}",
            "sh -c 'rm x'",
            "env rm x",
            "ls\nrm x",
            "ls & rm x",
            "echo $(rm x)",
            "echo \"$(rm x)\"",
            "echo `rm x`",
            "ls # it's\nrm x '",
            "echo \"it's\"; rm x; echo 'a'",
            "echo $'it\\'s'; rm x '",
            "find . '-delete'",
            "sort -ro x a",
            "rg --pre rm x",
            "cat <(rm x)",
            "ls >/dev/nullx",
            "npm test -- -u",
            "ls !rm",
            "ls1>/dev/null",
            "'1' >/dev/null",
            "'1'>/dev/null",
            "ls\rrm x",
            "cat a > \"b\"",
            "echo hi >&1x",
            "echo 'open",
            "node build.js",
            "FOO=1 ls",
            "printf -v 'a[$(rm -rf build)]' x",
            "echo 'a\u{2019}; rm x; echo \u{2018}b'",
        ] {
            assert!(writes(c), "{c} must ask");
        }
    }

    /// Prints the answer for each line of the JSON list `RISK_IN`, for a comparison with React.
    #[test]
    #[ignore = "a tool for a fuzz run"]
    fn fuzz() {
        let all: Vec<String> = serde_json::from_str(&std::fs::read_to_string(std::env::var("RISK_IN").unwrap()).unwrap()).unwrap();
        let out: String = all.iter().map(|c| if writes(c) { 'w' } else { 'r' }).collect();
        std::fs::write(std::env::var("RISK_OUT").unwrap(), out).unwrap();
    }
}
