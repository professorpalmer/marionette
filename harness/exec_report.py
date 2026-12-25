"""End-of-run evidence report for `harness exec`.

Code builds the report from the events that the run already emits. The
report does not use model text. It records:

- the commands that ran, with their exit codes,
- the check commands among them (see ``CHECK_PATTERNS``),
- the files that the file tools changed,
- the tool errors, by tool,
- the tokens and the cost, when they are known,
- ``checked_after_last_edit``: the last check after the last edit, if any,
- ``verdict``: one word from a fixed rule (``verdict_for``).

The report is read-only. It does not change the model loop, the prompts or
the tool schemas. A failure here never fails or changes the run.

``HARNESS_EXEC_REPORT=0`` turns the report off.

Limits (the receipts do not show these):

- A shell command that writes a file (``sed -i``, a script) is not an edit.
- A worker patch (``run_implement``) is not an edit.
- A background command has no exit code in its first result, so it is not a
  finished check. A later ``wait`` result with ``exit_code`` counts.
- The exit code of a pipe is the exit code of its last part
  (``pytest | tail`` gives the exit code of ``tail``).

The idea is from DeadInternetStudios/100x-engineer-skill (MIT): the final
summary comes from saved evidence, not from model memory. The code is ours.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

from .config import default_state_dir

logger = logging.getLogger(__name__)

ENV = "HARNESS_EXEC_REPORT"
DIR_ENV = "HARNESS_EXEC_REPORT_DIR"
_OFF = ("0", "off", "false", "no")

EDIT_KINDS = frozenset({"write_file", "edit_file", "hash_edit", "apply_patch"})
COMMAND_KINDS = frozenset({"run_command", "wait"})

VERDICTS = ("checked", "check_failed", "check_unknown", "unchecked", "no_edits")

# A segment of a shell command is a check when, after the wrappers come off,
# it starts with one of these patterns. Keep the list short and plain.
CHECK_PATTERNS = (
    r"pytest\b",
    r"py\.test\b",
    # -X and -W take a value: "python -X dev -m pytest".
    r"python[0-9.]*\s+(-[XW]\s+\S+\s+|-\S+\s+)*-m\s+(pytest|unittest)\b",
    r"(tox|nox)\b",
    r"(npm|yarn|pnpm|bun)\s+(run\s+)?test\b",
    r"(npm|yarn|pnpm)\s+run\s+(check|typecheck|lint)\b",
    r"(vitest|jest|mocha)\b",
    r"cargo\s+(test|check|nextest|clippy)\b",
    r"go\s+(test|vet)\b",
    r"make\s+(\S+\s+)*(test|check)\b",
    r"ctest\b",
    r"(mvn|mvnw|gradle|gradlew)\s+(\S+\s+)*(test|check|verify)\b",
    r"dotnet\s+test\b",
    r"(rspec|phpunit)\b",
    r"(bundle\s+exec\s+)?rake\s+(test|spec)\b",
    r"mypy\b",
    r"ruff\s+check\b",
    r"tsc\b",
)
_CHECK_RE = re.compile(r"(?:%s)" % "|".join(CHECK_PATTERNS))  # Only for match(), also from a position.
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")
# Wrappers that run the real command: "uv run pytest", "timeout 600 go test".
# Each has the options that take a value, and the count of arguments before
# the real command ("timeout -k 5 600 pytest" has one: the duration).
_WRAPPERS = {
    "npx": (frozenset({"-p", "--package", "-c", "--call"}), 0),
    "env": (frozenset({"-u", "--unset", "-C", "--chdir", "-P", "-a", "--argv0"}), 0),
    "sudo": (frozenset({"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-r", "--role",
                        "-t", "--type",
                        "-C", "--close-from", "-D", "--chdir", "-R", "--chroot", "-T",
                        "--command-timeout", "-U", "--other-user"}), 0),
    "time": (frozenset({"-f", "--format", "-o", "--output"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "exec": (frozenset({"-a"}), 0),
    "timeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
}
_RUNNERS = ("uv", "poetry", "pipenv", "hatch", "pdm")
# The options of "uv run" (and the other runners) that take a value: "uv run --with x pytest".
_RUNNER_VALUED = frozenset({"--with", "--with-editable", "--with-requirements", "--python", "-p", "--extra",
                            "--group", "--only-group", "--no-group", "--env-file", "--directory", "--project",
                            "--package", "--index", "--index-url", "--default-index", "--extra-index-url",
                            "--config-file", "--cache-dir", "-e", "--env"})


def enabled(env: Optional[dict] = None) -> bool:
    env = env if env is not None else os.environ
    return (env.get(ENV, "") or "").strip().lower() not in _OFF


def _program(token: str) -> str:
    # ".venv/bin/python" is "python"; "./node_modules/.bin/jest" is "jest".
    name = token.replace("\\", "/").rsplit("/", 1)[-1]
    return name[:-4] if name.lower().endswith(".exe") else name


# "<<EOF", "<<-EOF", "<< 'EOF'". "<<<" is one word of input and has no body.
_HEREDOC = re.compile(r"""<<(-?)[ \t]*((?:\\.|'[^'\n]*'|"[^"\n]*"|[^\s;&|<>()'"\\])+)""")


# What separates the words of a shell. A no-break space is a letter of a word. cmd.exe also takes a CR.
_BLANKS = " \t\n\r" if os.name == "nt" else " \t\n"
_ESCAPES = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def _ansi_c(text: str) -> str:
    """The inside of $'...' as the shell reads it."""
    def one(match) -> str:
        code = match[1]
        if code[0] == "c" and len(code) > 1:
            return chr(ord(code[1].upper()) ^ 64)
        if code[0] in "xuU" and len(code) > 1:
            return chr(min(int(code[1:], 16), 0x10FFFF))
        return chr(int(code, 8) & 255) if code[0] in "01234567" else _ESCAPES.get(code, code if code in "\\'\"?" else match[0])
    return re.sub(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c[?-_a-z]|.)", one, text, flags=re.S)


def _unquoted(word: str) -> str:
    """A here-document word as the shell compares it: 'a\\b' keeps its backslash, and \\EOF loses it."""
    def one(match) -> str:
        ansi, single, double, escaped = match.groups()
        if ansi is not None:
            return _ansi_c(ansi)
        if double is not None:
            return re.sub(r'\\([$`"\\])', r"\1", double)
        return single if single is not None else escaped
    return re.sub(r"""\$'((?:[^'\\]|\\.)*)'|'([^']*)'|\$?"((?:[^"\\]|\\.)*)"|\\(.)""", one, word)


def _after_heredocs(command: str, start: int, waiting: List[tuple], bodies: Optional[List[str]] = None) -> int:
    """The index after the here-document bodies that begin at the line ``start``. A body with no end is no body.
    `bodies` gets each body in which the shell expands: <<EOF, not <<'EOF'."""
    for tabs, word in waiting:
        end = re.compile(r"^%s%s$" % ("\t*" if tabs else "", re.escape(_unquoted(word))), re.M)
        found = end.search(command, start)
        if found is None:
            break
        if bodies is not None and _unquoted(word) == word:
            bodies.append(command[start:found.start()])
        start = min(found.end() + 1, len(command))
    return start


# The words after which a command starts, as at the start of a line.
_COMMAND_NEXT = frozenset({"!", "{", "if", "then", "elif", "else", "while", "until", "do", "time", "-p"})
_WORD = re.compile(r"function[ \t]+[\w.-]+|[\w!{}.-]+")


def _case_body(text: str, i: int, level: int = 0) -> int:
    """The index after the "in" of a "case WORD in" that starts at `i`, or 0."""
    found = re.compile(r"case(?:[ \t\n]|\\\n)+").match(text, i)
    if not found:
        return 0
    i = found.end()
    while i < len(text) and text[i] not in _BLANKS:
        if text[i] in ";&|()":
            return 0
        i = max(i + 1, _item_end(text, i, False, level + 1))
    found = re.compile(r"(?:[ \t\n]|\\\n|(?<=[ \t\n])#[^\n]*\n)+in(?=[\s(\\]|$)").match(text, i)
    return found.end() if found else 0


def _arithmetic_end(text: str, i: int) -> int:
    """The index after the "))" of the arithmetic that starts after a "((" at `i`, or 0 when it is two groups. Its << is a shift."""
    depth = 0
    while i < len(text):
        if text[i] == ")" and not depth:
            return i + 2 if text.startswith("))", i) else 0
        depth += (text[i] == "(") - (text[i] == ")")
        i = i + 2 if text[i] == "\\" else i + 1
    return 0


def _list_end(text: str, i: int, level: int) -> int:
    """The index after the ")" that closes the commands which start at `i`: the inside of $(...) and <(...)."""
    cases = [0]  # For each open "(": the `case` blocks in it. Their patterns end with a ")" that closes nothing.
    waiting: List[tuple] = []
    command = True  # The next word is a command, not an argument.
    word_end = -1  # Where the last word ended: a # there is a part of it, and no comment.
    while i < len(text):
        ch = text[i]
        if text.startswith("\\\n", i):
            word_end = i + 2 if word_end == i else word_end
            i += 2
        elif ch == "#" and i != word_end:
            i = text.find("\n", i)
            if i < 0:
                return len(text)
        elif text.startswith("((", i) and _arithmetic_end(text, i + 2):
            i, command = _arithmetic_end(text, i + 2), False
        elif ch == "\n" and waiting:
            i, waiting, command = _after_heredocs(text, i + 1, waiting), [], True
        elif ch == "<" and not text.startswith("<<<", i) and _HEREDOC.match(text, i):
            here = _HEREDOC.match(text, i)
            waiting.append(here.groups())
            i = here.end()
        elif text.startswith("<<<", i):
            i += 3
        elif ch == ")" and not cases[-1]:
            cases.pop()
            if not cases:
                return i + 1
            i, command = i + 1, text[i - 1] == "("  # The body of a function follows "f()".
        elif ch in ";&|()\n":
            if ch == "(":
                cases.append(0)
            i, command = i + 1, True
        elif ch in _BLANKS:
            i += 1
        elif command and _case_body(text, i, level):
            cases[-1] += 1
            i = _case_body(text, i, level)
        else:
            word = _WORD.match(text, i) if command else None
            if word and word.group() == "esac":
                cases[-1] = max(0, cases[-1] - 1)
            command = word is not None and (word.group() in _COMMAND_NEXT or word.group().startswith(("function ", "function\t")))
            i = word_end = word.end() if word else max(i + 1, _item_end(text, i, False, level + 1))
    return len(text)


def _item_end(text: str, i: int, quoted: bool = False, level: int = 0) -> int:
    """The index after the quoted or escaped text or the expansion that starts at `i`: \\x, 'x', $'x', "x", `x`,
    $(x), ${x}, <(x), >(x). It is `i` when none starts there. In double quotes (`quoted`) a single quote and "<(" are
    plain text."""
    ch = text[i]
    if ch not in "\\'\"`$<>":
        return i
    if level > 50:  # No real command is that deep.
        return len(text)
    if ch == "\\":
        return min(i + 2, len(text))
    if ch == "'" and not quoted:
        return text.find("'", i + 1) + 1 or len(text)
    if text.startswith("$((", i) and _arithmetic_end(text, i + 3):
        return _arithmetic_end(text, i + 3)
    if text.startswith("$(", i) or (text.startswith(("<(", ">("), i) and not quoted):
        return _list_end(text, i + 2, level)
    if ch == '"' or ch == "`" or (text.startswith("$'", i) and not quoted) or text.startswith("${", i):
        end = {"$'": "'", "${": "}"}.get(text[i:i + 2], ch)
        j = i + (2 if ch == "$" else 1)
        while j < len(text) and text[j] != end:
            # `...` and $'...' have escapes only. An expansion inside "..." has its own quotes, and "${x:-it's}" has none.
            if text[j] == "\\" or (end == '"' and text[j] in "$`"):
                j = max(j + 1, _item_end(text, j, True, level + 1))
            else:
                j = max(j + 1, _item_end(text, j, quoted, level + 1)) if end == "}" else j + 1
        return min(j + 1, len(text))
    return i


def _split(command: str, bodies: Optional[List[str]] = None) -> List[tuple]:
    """The simple commands of a shell line, each with the separator before it ("" for the first): split at ;, &,
    |, &&, ||, |& and line ends outside quotes. The & of a redirect (2>&1, &>) and the | of >| are not
    separators. A comment (# at the start of a word) runs to the line end and is not a command. A command
    substitution ($(...) or `...`) stays inside the command that holds it. The body of a here-document is input, not
    a command: `bodies` gets those in which the shell expands."""
    out: List[tuple] = []
    part: List[str] = []  # Characters, and whole quoted or escaped items: an escaped space or ">" is no space or ">".
    before = ""
    waiting: List[tuple] = []  # The here-documents whose bodies start at the next line.
    i = 0
    while i < len(command):
        ch = command[i]
        end = command.startswith("((", i) and _arithmetic_end(command, i + 2) or _item_end(command, i)
        here = _HEREDOC.match(command, i) if ch == "<" and not command.startswith("<<<", i) else None
        if end > i:
            # A line continuation joins the two lines into one command, also inside one word.
            if command[i:end] != "\\\n":
                part.append(command[i:end])
            i = end
            continue
        if command.startswith("<<<", i):
            part.append("<<<")
            i += 2
        elif here:
            waiting.append(here.groups())
            part.append(here.group())
            i = here.end()
            continue
        elif ch == "&" and ((part and part[-1] in ("<", ">")) or command[i + 1:i + 2] == ">"):
            part.append(ch)
        elif ch == "|" and part and part[-1] == ">":
            part.append(ch)
        elif ch == "#" and (not part or part[-1] in tuple(_BLANKS + "()")):
            end = command.find("\n", i)
            i = len(command) if end < 0 else end
            continue
        elif ch in ";&|\n":
            pair = re.compile(r"(?:\\\n)*(%s)" % ("[|&]" if ch == "|" else "&")).match(command, i + 1) if ch in "&|" else None
            sep = ch + (pair[1] if pair else "")
            i = pair.end() - 1 if pair else i
            out.append((before, "".join(part)))
            part, before = [], sep
            if ch == "\n" and waiting:
                i = _after_heredocs(command, i + 1, waiting, bodies) - 1
                waiting = []
        else:
            part.append(ch)
        i += 1
    out.append((before, "".join(part)))
    return out


def _segments(command: str) -> List[str]:
    """The simple commands of a shell line (see `_split`)."""
    return [text for _, text in _split(command) if text.strip()]


def check_exit_known(command: str) -> bool:
    """True when the exit code of the shell line is the exit code of a check: the last command of the line is a
    check, and it runs after ``;``, ``&&``, ``|`` or a line end. A check that pipes into ``tail``, or a line that
    ends with ``|| true`` or ``&``, gives the exit code of another command."""
    parts = _split(command or "")
    while parts and not parts[-1][1].strip():
        if parts[-1][0] in ("&", "||", "|&"):
            return False
        parts.pop()
    if not parts:
        return False
    before, text = parts[-1]
    return before in ("", ";", "\n", "&&", "|", "|&") and bool(_CHECK_RE.match(_strip_segment(text)))


def _tokens(text: str) -> List[str]:
    """The words of one simple command, as a shell reads them: quotes join words and go away (FOO="a b" is one
    word). A backslash outside quotes stays, so a Windows path keeps its parts."""
    words: List[str] = []
    word: List[str] = []
    started = False
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = ""
            else:
                word.append(ch)
        elif not quote and text.startswith("$'", i):
            end = _item_end(text, i)
            word.append(_ansi_c(text[i + 2:end - 1]))
            started = True
            i = end
            continue
        elif not quote and text.startswith('$"', i):
            pass  # $"..." is a "..." that can be translated.
        elif not quote and ch == "\\" and text[i + 1:i + 2] and text[i + 1] in " \t'\"`$\\":
            word.append(text[i:i + 2])  # An escaped space or quote does not end a word or open a quote.
            i += 2
            continue
        elif ch == "`" or text.startswith(("$(", "${"), i) or (not quote and text.startswith(("<(", ">("), i)):
            end = _item_end(text, i, bool(quote))
            word.append(text[i:end])
            i = end
            continue
        elif quote == '"':
            if ch == '"':
                quote = ""
            elif ch == "\\" and text[i + 1:i + 2] in ('"', "\\", "$", "`"):
                word.append(text[i + 1])
                i += 1
            elif text.startswith("\\\n", i):
                i += 1
            else:
                word.append(ch)
        elif ch in "'\"":
            quote = ch
            started = True
        elif ch in _BLANKS:
            if started or word:
                words.append("".join(word))
            word, started = [], False
        else:
            word.append(ch)
        i += 1
    if started or word:
        words.append("".join(word))
    return words


def _skip_wrapper(head: str, tokens: List[str]) -> List[str]:
    """`tokens` after the wrapper `head`, its options and its fixed arguments."""
    valued, fixed = _WRAPPERS[head]
    rest = tokens[1:]
    # "env - x" is the old form of "env -i x".
    while rest and rest[0].startswith("-") and (rest[0] != "-" or head == "env"):
        option = rest.pop(0)
        if option == "--":
            break
        # "sudo -nu root" is "sudo -n -u root". "sudo -uroot" has its value.
        letters = [f"-{letter}" in valued for letter in option[1:]] if option[:2] != "--" else []
        if rest and (option in valued or (any(letters) and letters.index(True) == len(letters) - 1)):
            rest.pop(0)
    return rest[fixed:]


def _runner_command(tokens: List[str]) -> List[str]:
    """The command after the options of "uv run" (or another runner). An option of the runner can take a value
    that no list here names ("uv run -P requests pytest"). So a word right after an option is its value when the
    words from the next one on are a check, and else the program."""
    words = [re.sub(r"(?i)\.exe$", "", _one_word(token)) for token in tokens]
    line = " ".join(words)
    start = 0  # Where words[i] starts in the line.
    for i, word in enumerate(tokens):
        if i:
            start += len(words[i - 1]) + 1
        if word == "--":
            return tokens[i + 1:]
        if word.startswith("-") and word != "-":
            continue
        previous = tokens[i - 1] if i else ""
        if previous in _RUNNER_VALUED:
            # The value of a known option ("--with pytest") is never the program.
            continue
        # The name of the program without its folder: ".venv/bin/pytest" is pytest.
        if _CHECK_RE.match(line, start + len(words[i]) - len(_program(words[i]))):
            return tokens[i:]
        if previous.startswith("-") and "=" not in previous and i + 1 < len(tokens):
            continue
        return tokens[i:]
    return []


def _one_word(token: str) -> str:
    """A space inside one word becomes "_", a word character, so a quoted argument such as 'my test' stays one
    word for the check patterns and their \\b."""
    # An empty word ('' or "") stays a word: "go '' test" does not run go test.
    return re.sub(r"\s", "_", token) if token else "''"


def _joined(tokens: List[str]) -> str:
    return " ".join(_one_word(token) for token in tokens)


def _strip_segment(segment: str) -> str:
    text = segment.strip().lstrip("(").strip()
    tokens = _tokens(text)
    while tokens:
        head = _program(tokens[0])
        if _ENV_ASSIGN.match(tokens[0]):
            tokens = tokens[1:]
        elif head in _WRAPPERS:
            tokens = _skip_wrapper(head, tokens)
        elif head in _RUNNERS and len(tokens) > 1 and tokens[1] == "run":
            tokens = _runner_command(tokens[2:])
        else:
            break
    if not tokens:
        return ""
    return _joined([_program(tokens[0])] + tokens[1:])


def is_check_command(command: str) -> bool:
    """True when one segment of the command starts with a check pattern."""
    for segment in _segments(command or ""):
        if _CHECK_RE.match(_strip_segment(segment)):
            return True
    return False


def verdict_for(timeline: List[Dict[str, Any]]) -> tuple:
    """The verdict and the ``checked_after_last_edit`` field.

    ``timeline`` is the ordered list of ``{"type": "edit"}`` and
    ``{"type": "command", "check": bool, "exit_code": int}`` entries.
    """
    last_edit = -1
    for index, entry in enumerate(timeline):
        if entry.get("type") == "edit":
            last_edit = index
    if last_edit < 0:
        return "no_edits", None
    checks = [
        e for e in timeline[last_edit + 1:]
        if e.get("type") == "command" and e.get("check") and isinstance(e.get("exit_code"), int)
    ]
    if not checks:
        return "unchecked", {"ran": False}
    last = checks[-1]
    field = {"ran": True, "command": last.get("command", ""), "exit_code": last["exit_code"]}
    if not last.get("exit_known", True):
        # "pytest | tail -3": the exit code is the exit code of tail, not of the check.
        return "check_unknown", dict(field, exit_is_check=False)
    return ("checked" if last["exit_code"] == 0 else "check_failed"), field


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class ExecReport:
    """Collects evidence from the event stream of one exec run."""

    def __init__(self) -> None:
        self.started = time.time()
        self._starts: Dict[str, Dict[str, Any]] = {}
        self.timeline: List[Dict[str, Any]] = []
        self.tool_errors: Dict[str, int] = {}
        self.run_errors = 0
        self.checkpoints = 0
        self._cost = 0.0
        self._cost_known = True
        self._cost_seen = False
        self._meter_seen: Optional[dict] = None
        self._counted_cost = 0.0

    # ---- evidence --------------------------------------------------
    def observe(self, kind: str, data: Any) -> None:
        if not isinstance(data, dict):
            data = {}
        if kind == "action_start":
            aid = str(data.get("id") or "")
            if aid:
                self._starts[aid] = data
        elif kind == "action_result":
            self._result(data)
        elif kind == "checkpoint":
            self.checkpoints += 1
        elif kind == "error":
            self.run_errors += 1

    def _result(self, data: Dict[str, Any]) -> None:
        start = self._starts.get(str(data.get("id") or ""), {})
        tool = str(data.get("kind") or start.get("kind") or "unknown")
        if data.get("error"):
            self.tool_errors[tool] = self.tool_errors.get(tool, 0) + 1
        exit_code = _int(data.get("exit_code"))
        command = str(data.get("command") or "")
        if tool in COMMAND_KINDS and exit_code is not None:
            if not command:
                command = str(start.get("goal") or "")
            self.timeline.append({
                "type": "command",
                "command": command,
                "exit_code": exit_code,
                "status": str(data.get("status") or ""),
                "check": is_check_command(command),
                "exit_known": check_exit_known(command),
            })
        for child in data.get("children") or []:
            if not isinstance(child, dict):
                continue
            code = _int(child.get("exit_code"))
            preview = str(child.get("command_preview") or "")
            if code is not None and preview:
                self.timeline.append({
                    "type": "command", "command": preview, "exit_code": code,
                    "status": str(child.get("status") or ""),
                    "check": is_check_command(preview),
                    "exit_known": check_exit_known(preview),
                })
        if data.get("error") or data.get("no_op") or "cached" in (data.get("types") or []):
            return
        edit = tool in EDIT_KINDS or (
            "file" in (data.get("types") or []) and bool(data.get("path"))
        )
        if edit:
            path = str(data.get("path") or start.get("goal") or "")
            if path:
                self.timeline.append({"type": "edit", "tool": tool, "path": path})

    def note_turn(self, session: Any) -> None:
        """Add the new cost in the step meter state.

        The step meter makes a new state for each turn. One turn can be seen
        more than one time (a swarm drain after a send), so count only the
        cost that is new since the last look at the same state.
        """
        state = getattr(session, "_meter_state", None)
        if not isinstance(state, dict):
            return
        if not state.get("cost_known", False):
            self._cost_known = False
            return
        try:
            cost = float(state.get("cost") or 0.0)
            # As the step meter: the turn cost holds the new worker cost too.
            base_worker = float((state.get("base") or (0, 0, 0, 0.0))[3] or 0.0)
            cost += max(0.0, float(getattr(session, "_worker_cost_usd", 0.0) or 0.0) - base_worker)
        except (TypeError, ValueError, IndexError):
            self._cost_known = False
            return
        counted = self._counted_cost if state is self._meter_seen else 0.0
        self._cost += max(0.0, cost - counted)
        self._meter_seen = state
        self._counted_cost = cost
        self._cost_seen = True

    # ---- report ----------------------------------------------------
    def build(self, session: Any = None, exit_code: Optional[int] = None) -> Dict[str, Any]:
        verdict, after = verdict_for(self.timeline)
        commands = [e for e in self.timeline if e["type"] == "command"]
        changed: List[str] = []
        for entry in self.timeline:
            if entry["type"] == "edit" and entry["path"] not in changed:
                changed.append(entry["path"])
        report: Dict[str, Any] = {
            "verdict": verdict,
            "checked_after_last_edit": after,
            "commands": [
                {"command": c["command"], "exit_code": c["exit_code"], "status": c["status"]}
                for c in commands
            ],
            "checks": [
                {"command": c["command"], "exit_code": c["exit_code"]}
                for c in commands if c["check"]
            ],
            "files_changed": changed,
            "edit_count": sum(1 for e in self.timeline if e["type"] == "edit"),
            "tool_errors": dict(sorted(self.tool_errors.items())),
            "tool_error_count": sum(self.tool_errors.values()),
            "run_errors": self.run_errors,
            "checkpoints": self.checkpoints,
            "elapsed_s": round(time.time() - self.started, 1),
            "check_patterns": list(CHECK_PATTERNS),
        }
        if exit_code is not None:
            report["exit_code"] = exit_code
        usage: Dict[str, Any] = {}
        for key, attr in (("tokens_in", "_tokens_in"), ("tokens_cached", "_tokens_cached"),
                          ("tokens_out", "_tokens_out")):
            value = _int(getattr(session, attr, None)) if session is not None else None
            if value is not None:
                usage[key] = value
        if self._cost_known and self._cost_seen:
            usage["cost_usd"] = round(self._cost, 6)
        if usage:
            report["usage"] = usage
        return report


def verdict_line(report: Dict[str, Any], path: Optional[str] = None) -> str:
    verdict = report.get("verdict", "")
    line = "harness exec: verdict %s" % verdict
    after = report.get("checked_after_last_edit")
    if isinstance(after, dict) and after.get("ran"):
        command = " ".join(str(after.get("command", "")).split())
        if len(command) > 120:
            command = "..." + command[-117:]
        line += " (last check after last edit: %s, exit %s%s)" % (command, after.get("exit_code"), _masked(after))
    if path:
        line += " | report %s" % path
    return line


def _masked(after: Dict[str, Any]) -> str:
    return " of another command, not of the check" if after.get("exit_is_check") is False else ""


def report_dir(events_path: Optional[str], state_dir: Optional[str]) -> str:
    """Next to the events file, else under the state folder.

    The report never goes into the workspace: a new file there is a change
    in the task result.
    """
    explicit = (os.environ.get(DIR_ENV) or "").strip()
    if explicit:
        return explicit
    if events_path:
        return os.path.dirname(os.path.abspath(events_path)) or "."
    base = (state_dir or os.environ.get("HARNESS_STATE_DIR", "").strip()
            or default_state_dir())
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-%d" % os.getpid()
    return os.path.join(base, "exec-reports", stamp)


def _code(text: Any) -> str:
    """`text` as one inline code span: line ends become spaces, and the fence is longer than each run of backticks."""
    body = " ".join(str(text).splitlines())
    fence = "`" * (max([len(r) for r in re.findall(r"`+", body)] or [0]) + 1)
    if body.startswith("`") or body.endswith("`"):
        body = " %s " % body
    return fence + body + fence


def render_markdown(report: Dict[str, Any]) -> str:
    lines = ["# harness exec report", "", "Verdict: `%s`" % report.get("verdict", "")]
    after = report.get("checked_after_last_edit")
    if isinstance(after, dict):
        if after.get("ran"):
            lines.append("Last check after the last edit: %s (exit %s%s)"
                         % (_code(after.get("command", "")), after.get("exit_code"), _masked(after)))
        else:
            lines.append("No check ran after the last edit.")
    lines += ["", "## Checks"]
    lines += ["- %s: exit %s" % (_code(c["command"]), c["exit_code"]) for c in report.get("checks") or []] or ["- none"]
    lines += ["", "## Files changed"]
    lines += ["- %s" % _code(p) for p in report.get("files_changed") or []] or ["- none"]
    lines += ["", "## Commands"]
    lines += ["- %s: exit %s" % (_code(c["command"][:200]), c["exit_code"]) for c in report.get("commands") or []] or ["- none"]
    lines += ["", "Tool errors: %d" % report.get("tool_error_count", 0)]
    for tool, count in (report.get("tool_errors") or {}).items():
        lines.append("- %s: %d" % (tool, count))
    usage = report.get("usage") or {}
    if usage:
        lines += ["", "Usage: " + ", ".join("%s %s" % (k, v) for k, v in usage.items())]
    return "\n".join(lines) + "\n"


def write_report(report: Dict[str, Any], directory: str) -> str:
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "report.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, default=str)
        fh.write("\n")
    with open(os.path.join(directory, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
    return path


def finish(collector: Optional[ExecReport], session: Any, *, events_path: Optional[str],
           state_dir: Optional[str], exit_code: Optional[int], stderr: Any) -> Optional[str]:
    """Write the report and print the verdict line. Never raises."""
    if collector is None or not enabled():
        return None
    try:
        report = collector.build(session, exit_code=exit_code)
        path = write_report(report, report_dir(events_path, state_dir))
        print(verdict_line(report, path), file=stderr, flush=True)
        return path
    except Exception as exc:
        logger.debug("exec report failed", exc_info=True)
        try:
            print("harness exec: report not written: %s" % exc, file=stderr, flush=True)
        except Exception:
            pass
        return None
