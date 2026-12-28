"""Actionable recovery hints for ``run_command`` results.

A raw nonzero exit plus stderr regularly costs the pilot one or more wasted
diagnostic turns (retrying ``python`` on a python3-only box, re-running a
merge that conflicted, re-sending a gh field the installed CLI rejects).
This module maps well-known failure shapes to a single short "do this next"
sentence.

Design rules, in the order they matter:

* Never annotate a clean exit, and never annotate an *informational* nonzero
  exit -- ``grep`` finding nothing and ``git diff --quiet`` reporting drift
  are answers, not failures.
* At most one hint per result; first match wins.
* Only the head of the output is scanned: error headers land early and deep
  output is noise.
* Pure functions -- no I/O, no config reads, no process launches.
"""
from __future__ import annotations

import re
from typing import Iterator, Callable, Optional

from .exec_report import _ENV_ASSIGN, _WRAPPERS, _arithmetic_end, _case_body, _item_end, _segments, _skip_wrapper, _split, _tokens
from .exec_report import _program as _program_name

# Error headers appear early; scanning further only adds false positives.
_OUTPUT_SCAN_CHARS = 4000

# Programs whose exit code 1 means "no result / difference found" rather than
# "the command failed". Keyed on the program that determines the pipeline's
# exit status.
_EXIT_ONE_IS_INFORMATIONAL = frozenset({
    "ag",
    "ack",
    "cmp",
    "diff",
    "egrep",
    "fgrep",
    "grep",
    "rg",
    "test",
    "[",
    "[[",
})

# The same for these git commands: always, or only with one of these options.
_GIT_ANSWERS = frozenset({"check-ignore", "grep"})
_GIT_QUIET_ANSWERS = frozenset({
    "diff", "diff-files", "diff-index", "diff-tree", "rev-parse", "show-ref", "symbolic-ref",
})
_GIT_VALUED_OPTIONS = frozenset({"-C", "-c", "--config-env", "--git-dir", "--work-tree", "--namespace", "--super-prefix",
                                 "--attr-source"})


# The words that open or continue a block, and "f()", stand before a command. The words that close one are no command.
_BEFORE_COMMAND = re.compile(r"(?:\s+|\(|[\w.-]+\s*\(\s*\)|function\s+[\w.-]+(?:\s*\(\s*\))?(?=[\s({])|(?:!|\{|if|then|elif|else|while|until|do)(?=[\s(]|$))*")
_CASE_PATTERN = re.compile(r"""\s*\(?(?:[^()'"\\]|'[^']*'|"[^"]*"|\\.)*\)""", re.S)
_BLOCK_ENDS = frozenset({"}", "fi", "done", "esac"})


def _in_group(text: str) -> str:
    """`text` up to the ")" that closes a group opened in an earlier segment: "git diff --quiet) 2>&1"."""
    depth = i = 0
    while i < len(text):
        depth += (text[i] == "(") - (text[i] == ")")
        if depth < 0:
            return text[:i]
        i = max(i + 1, _item_end(text, i))
    return text


def _command_text(segment: str) -> str:
    start = _BEFORE_COMMAND.match(segment).end()
    sums = segment.find("((", 0, start)
    if sums >= 0 and _arithmetic_end(segment, sums + 2):
        start = sums  # "((n + 1))" is a sum, not a command in two groups.
    return _in_group(segment[start:])


def _words(segment: str) -> list[str]:
    """The words of one simple command, from the program that it really runs.

    Environment assignments and wrappers (``sudo -u root``, ``env``) are skipped.
    """
    words = _tokens(_command_text(segment))
    while words:
        head = _program_name(words[0])
        if _ENV_ASSIGN.match(words[0]) or head == "!":
            words = words[1:]
        elif head in _WRAPPERS:
            words = _skip_wrapper(head, words)
        elif head in ("command", "nohup"):
            rest = words[1:]
            while rest and rest[0].startswith("-") and "v" not in rest[0].lower():
                rest = rest[1:]
            # "command -v grep" only looks for grep.
            if not rest or rest[0].startswith("-"):
                return [head, *words[1:]]
            words = rest
        else:
            return [head, *words[1:]]
    return []


def _program(segment: str) -> str:
    return next(iter(_words(segment)), "")


def _without_cases(command: str) -> Iterator[str]:
    """The text of each simple command, with no "case x in" and no pattern before it."""
    cases = 0
    pattern_next = False  # After "case $x in" and after ";;" stands a pattern: "a|b) grep y" or "(b) grep y".
    last = ("", "")
    head = ""  # A "case WORD" whose "in" is on a later line.
    for before, text in _split(command):
        # ";;", ";&" and ";;&" end a branch: an empty command between two separators.
        pattern_next = pattern_next or (cases > 0 and last == (";", "") and before in (";", "&"))
        last = (before, text)
        if head and not text.strip():
            continue
        text, head = head + "\n" + text if head and re.match(r"\s*in\b", text) else text, ""
        while text.strip():
            if pattern_next and not re.match(r"\s*esac\b", text):
                pattern = _CASE_PATTERN.match(text)
                text = text[pattern.end():] if pattern else ""  # No end: the "b" of "b|c) grep y".
                pattern_next = not pattern
            begin = _BEFORE_COMMAND.match(text).end()
            start = _case_body(text, begin)
            if not start:
                if re.match(r"case\s", text[begin:]):
                    head, text = text, ""
                break
            cases += 1
            pattern_next = True
            text = text[start:]
        if _words(text)[:1] == ["esac"]:
            cases -= 1
            pattern_next = False
        else:
            yield text


def _last_words(command: str) -> list[str]:
    """The words of the command that sets the exit status: the last one, also inside a group, an if or a loop."""
    found: list[str] = []
    for text in _without_cases(command or ""):
        words = _words(text)
        if words and words[0] not in _BLOCK_ENDS:
            found = words
    return found


def exit_status_program(command: str) -> str:
    """Return the program whose exit code the shell reports for ``command``.

    In a pipeline or ``&&`` chain the *last* segment sets ``$?``, so that is
    the segment worth classifying.
    """
    return next(iter(_last_words(command)), "")


def is_informational_exit(command: str, exit_code: int) -> bool:
    """True when a nonzero exit is a documented answer, not a failure.

    Keeps ``search`` and ``diff`` style commands out of the hint path so the
    pilot is never told to "fix" a command that worked exactly as intended.
    """
    if exit_code != 1:
        return False
    words = _last_words(command)
    if words[:1] != ["git"]:
        return bool(words) and words[0] in _EXIT_ONE_IS_INFORMATIONAL
    args = words[1:]
    while args and args[0].startswith("-"):
        args = args[2 if args[0] in _GIT_VALUED_OPTIONS else 1:]
    if "--" in args:
        args = args[:args.index("--")]
    return bool(args) and (args[0] in _GIT_ANSWERS or (
        args[0] in _GIT_QUIET_ANSWERS and not {"-q", "--quiet", "--exit-code"}.isdisjoint(args)
    ) or (args[0] == "diff" and "--no-index" in args  # It implies --exit-code.
    ))


def _hint_command_not_found(command: str, output: str) -> Optional[str]:
    match = re.search(
        # "NAME: not found" with no shell before it is a text of the program that ran.
        r"command not found: (\S.*)|(?:^|: )([^:\n]+): command not found(?!:)"
        r"|(?<![\w.-])-?(?:ba|da|a|mk|k|z|fi)?sh: (?:(?:line )?\d+: )?([^:\n]+): not found",
        output, re.M,
    )
    if not match:
        return None
    missing = next(filter(None, match.groups())).strip()
    if "/" in missing:
        return None  # A path that does not exist: PATH has no part in it.
    if missing == "python":
        return (
            "No bare `python` on PATH — use `python3`, or the project venv's "
            "interpreter (e.g. .venv/bin/python)."
        )
    if missing == "pip":
        return (
            "No bare `pip` on PATH — use `pip3`, `python3 -m pip`, or the "
            "project venv's pip."
        )
    return (
        f"`{missing}` is not installed or not on PATH. Check with "
        f"`which {missing}` and use an absolute path or install it; "
        "re-running the same command will fail identically."
    )


# What ``cmd.exe`` offers for a program that only a POSIX shell has.
_CMD_EQUIVALENTS: dict[str, str] = {
    "awk": "python",
    "cat": "type",
    "cp": "copy",
    "grep": "findstr, or the search_files tool",
    "head": "the read_file tool",
    "ls": "dir",
    "mv": "move",
    "pwd": "cd",
    "rm": "del, or rmdir /s /q for a folder",
    "sed": "python",
    "tail": "the read_file tool",
    "touch": "type nul >> FILE",
    "which": "where",
}

_NOT_RECOGNIZED_RE = re.compile(
    r"'(.+)' is not recognized as an internal or external command"
)


def _hint_missing_program(command: str, output: str) -> Optional[str]:
    """The hint when cmd.exe did not find a program that ``command`` itself starts."""
    programs = {_program(segment).lower() for segment in _segments(command)}
    for match in _NOT_RECOGNIZED_RE.finditer(output):
        if _program_name(match.group(1)).lower() in programs:
            return _hint_not_recognized(command, match.group())
    return None


def _hint_not_recognized(command: str, output: str) -> Optional[str]:
    match = _NOT_RECOGNIZED_RE.search(output)
    if not match:
        return None
    missing = match.group(1)
    equivalent = _CMD_EQUIVALENTS.get(_program_name(missing).lower())
    if equivalent:
        return f"This shell is Windows cmd.exe, which has no `{missing}`. Use {equivalent}."
    return (
        f"`{missing}` is not installed or not on PATH in Windows cmd.exe. Check "
        f"with `where {missing}`; the same command will fail again."
    )


def _hint_module_not_found(command: str, output: str) -> Optional[str]:
    match = re.search(r"(?:ModuleNotFoundError|ImportError): No module named '?([\w.]+)", output)
    if not match:
        return None
    return (
        f"Python cannot import '{match.group(1)}'. This is usually the wrong "
        "interpreter rather than a missing package: activate the project venv "
        "or invoke its python directly before installing anything."
    )


def _hint_merge_conflict(command: str, output: str) -> Optional[str]:
    if not re.search(r"^CONFLICT |Automatic merge failed|needs merge", output, re.M):
        return None
    return (
        "Git merge conflict — do not re-run this command. Resolve the listed "
        "files, `git add` them, then continue (or `--abort`)."
    )


def _hint_already_exists(command: str, output: str) -> Optional[str]:
    match = re.search(r"(?:fatal|error):.*?'([^']+)' already exists", output)
    if not match:
        return None
    return (
        f"'{match.group(1)}' already exists — an unchanged retry keeps failing. "
        "Reuse it, pick another name, or remove it first."
    )


def _hint_permission_denied(command: str, output: str) -> Optional[str]:
    if "Permission denied" not in output and "EACCES" not in output:
        return None
    return (
        "Permission denied. Check ownership/mode of the target path and prefer "
        "a user-writable location; only escalate if the task truly requires it."
    )


def _hint_no_such_file(command: str, output: str) -> Optional[str]:
    interpreter = re.search(r"(?:^|: )((?:(?!: )[^\n\r])+)\r?: bad interpreter: [Nn]o such file or directory", output, re.M)
    if interpreter:
        return (
            f"The first line of the script names '{interpreter[1]}', which does not exist. Correct that line. "
            "A ^M at its end means Windows line ends: convert the file to LF."
        )
    # "mv: cannot move 'a' to 'b/c': No such ..." is about the name at the colon, 'b/c'. 'it'\\''s' is it's.
    match = (re.search(r"(?:'((?:'\\''|[^'\n])+)'|\"([^\"\n]+)\"|\u2018([^\u2019\n]+)\u2019)"
                       r"(?::? [\w ]+)?: (?:\[Errno 2\] )?[Nn]o such file or directory", output)
             # Python and Node: "No such file or directory: 'a'". zsh: "no such file or directory: a".
             or re.search(r"[Nn]o such file or directory(?:[^\n]*?(?:'([^'\n]+)'|\"([^\"\n]+)\")|: ([^'\"\n]+)$)", output, re.M)
             # "cat: my file.txt: No such ...", "sh: 1: cannot open my file.txt: No such ...",
             # "tar: foo.tgz: Cannot open: No such ..."
             or re.search(r"(?:^|: )(?:(?:cannot|can't) \w+ (?:to )?)?((?:(?!: )[^\n])+)(?:: Cannot [\w ]+|: open)?"
                          r": [Nn]o such file or directory", output, re.M))
    if not match:
        return None
    name = next(filter(None, match.groups())).replace("'\\''", "'")
    return (
        f"'{name}' does not exist relative to the reported cwd. "
        "Confirm the path with list_dir before retrying — the working "
        "directory is the workspace root, not the last directory you cd'd to."
    )


# Ordered so the most specific shapes win.
_OUTPUT_HINTS: tuple[Callable[[str, str], Optional[str]], ...] = (
    _hint_merge_conflict,
    _hint_command_not_found,
    _hint_not_recognized,
    _hint_module_not_found,
    _hint_already_exists,
    _hint_no_such_file,
    _hint_permission_denied,
)

# Exit codes with a single unambiguous meaning across shells.
_EXIT_CODE_HINTS: dict[int, str] = {
    126: (
        "Exit 126: the file exists but is not executable — `chmod +x` it or "
        "invoke it through its interpreter (e.g. `bash script.sh`)."
    ),
    127: (
        "Exit 127: the shell could not find the command. Verify the program "
        "name and PATH instead of retrying verbatim."
    ),
    9009: (
        "Exit 9009: Windows cmd.exe could not find the program. Check the name "
        "with `where` before a retry."
    ),
    137: (
        "Exit 137: the process was SIGKILLed, usually out-of-memory. Reduce "
        "the workload before retrying."
    ),
}


def command_failure_hint(command: str, exit_code: int, output: str) -> Optional[str]:
    """Return one short recovery hint for a failed command, or None.

    Returns None for clean exits and for informational nonzero exits so a
    successful ``grep`` with no matches is never dressed up as a failure.
    """
    if exit_code == 0:
        return None
    window = (output or "")[:_OUTPUT_SCAN_CHARS]
    # First: cmd.exe gives exit 1 for a missing `grep`, the code of "no match".
    missing_program = _hint_missing_program(command or "", window)
    if missing_program:
        return missing_program
    if is_informational_exit(command, exit_code):
        return None
    if window:
        for probe in _OUTPUT_HINTS:
            try:
                hint = probe(command or "", window)
            except Exception:
                continue
            if hint:
                return hint
    return _EXIT_CODE_HINTS.get(exit_code)


def command_timeout_hint(
    limit: Optional[int],
    background: Optional[int],
    max_timeout: Optional[int],
) -> str:
    """Recovery hint for a foreground command stopped at its time limit.

    Without it the pilot reruns the command with the same limit and gets the
    same timeout. An option is named only when it gives more time than ``limit``.
    """
    stopped = (
        f"Stopped at the {limit} s foreground limit. Its external "
        "effects are unknown, so check them before a rerun."
    )
    options = []
    if max_timeout is None:
        options.append("set timeout_s (seconds) to get the result in this call")
    elif limit is not None and max_timeout > limit:
        options.append(
            f"set timeout_s (seconds, maximum {max_timeout}) to get the result in this call"
        )
    if background is None:
        options.append("run it with background=true (no time limit)")
    elif limit is not None and background > limit:
        options.append(f"run it with background=true (limit {background} s)")
    if not options:
        return stopped + " Split the work or make it faster."
    hint = stopped + " If it needs longer, " + ", or ".join(options) + "."
    if "background" in options[-1]:
        hint += " A message comes when a background command ends."
    return hint


def blocked_command_recovery(command: str, command_hash: str) -> dict:
    """Secret-free recovery metadata for a full-auto blocked command.

    The retry handle is the command fingerprint the approval seam already
    keys on, so no new artifact is persisted and the raw command text never
    leaves this dict. Approving a handle still requires an operator; nothing
    here re-runs the command.
    """
    from .command_jobs import secret_free_command_preview

    return {
        "retry_handle": command_hash,
        "command_fingerprint": command_hash,
        "command_preview": secret_free_command_preview(command),
        "recovery": (
            "This command was not run and was not saved. An operator can "
            "approve the retry handle above to unblock exactly this command; "
            "otherwise choose a safer approach."
        ),
    }
