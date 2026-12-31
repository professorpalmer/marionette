"""Workspace-aware preflight for ``run_command``.

Pilots routinely launch ``python -m pytest`` on the system interpreter and
``npm test`` at a monorepo root whose frontend lives in ``webapp/``. Those
commands are doomed before they start; post-failure hints in
``command_hints`` never rewrite them.

This module applies *unambiguous* rewrites only:

* Bare ``python`` / ``python3`` / ``pytest`` (including ``python -m pytest``)
  -> the workspace ``.venv`` interpreter, when that binary exists and the
  command is not already using it.
* ``npm`` / ``npx`` / ``pnpm`` / ``yarn`` when the repo has no root
  ``package.json`` but ``webapp/package.json`` exists -> run in ``webapp/``.
  Command text is left alone; scripts are never invented.

Ambiguous commands (pipelines, ``cd``, explicit prefix/cwd flags) are left
untouched. The functions never raise.
"""
from __future__ import annotations

import itertools
import ntpath
import os
import posixpath
import re
import shlex
import subprocess
from typing import Any, Dict, List, Optional, Tuple

# Error headers appear early; scanning further only adds false positives.
_OUTPUT_SCAN_CHARS = 4000

_BARE_PYTHONS = frozenset({"python", "python3"})
_BARE_PYTEST = "pytest"
_NODE_CLIENTS = frozenset({"npm", "npx", "pnpm", "yarn"})
_NODE_DIR_FLAGS = frozenset({"--prefix", "--cwd", "--dir", "-C"})
_QUOTED = re.compile(r"""\\.|'[^']*'|"(?:[^"\\]|\\.)*\"""", re.DOTALL)
_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# The assignments before the program: ``A=1 B="x y" python ...``.
_ENV_PREFIX_RE = re.compile(r"""\s*(?:[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|"(?:[^"\\]|\\.)*"|\\.|[^\s'"\\])*\s+)*""", re.DOTALL)
_WIN_SUFFIXES = (".exe", ".cmd", ".bat")

# Output shapes that mean "wrong interpreter / wrong cwd", not a product bug.
_PYTEST_MODULE_RE = re.compile(
    r"(?:ModuleNotFoundError|ImportError): No module named '?_?pytest",
)
_NPM_PACKAGE_JSON_RE = re.compile(
    r"ENOENT[^\n]*package\.json|package\.json[^\n]*ENOENT|"
    r"Could not (?:read|find) package\.json|"
    r"Couldn't find a package\.json|"
    r"No package\.json",
    re.I,
)
_CMD_NOT_FOUND_RE = re.compile(
    r"(?:bash: line \d+: |bash: |sh: \d*:? ?|zsh: )?(python3?|pytest): "
    r"(?:command )?not found",
)


def _identity(command: str, repo: str, argv: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "command": command or "",
        "cwd": repo or "",
        "argv": list(argv or []),
        "rewritten": False,
        "reason": None,
        "kind": None,
    }


def _program_name(token: str) -> str:
    base = (token or "").strip().strip("\"'").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if os.name == "nt":
        lowered = base.lower()
        for suffix in _WIN_SUFFIXES:
            if lowered.endswith(suffix):
                return base[: -len(suffix)]
    return base


def _is_bare(token: str, names: frozenset) -> bool:
    raw = (token or "").strip().strip("\"'")
    if not raw or "/" in raw or "\\" in raw:
        return False
    return _program_name(raw) in names


def _tokenize(command: str) -> Optional[List[str]]:
    text = command or ""
    if not text.strip():
        return []
    try:
        tokens = shlex.split(text)
    except ValueError:
        return None
    return tokens


def _skip_env_assignments(tokens: List[str]) -> int:
    idx = 0
    while idx < len(tokens) and _ENV_ASSIGNMENT_RE.match(tokens[idx]):
        idx += 1
    return idx


def _has_shell_control(text: str) -> bool:
    """True for more than one simple command: a pipe, a list, a redirect to a file, a second line."""
    def runs(quoted: "re.Match") -> str:
        # Only double quotes let the shell run a command inside them.
        word = quoted.group(0)
        inside = re.sub(r"\\.", "", word, flags=re.DOTALL)
        return "`" if word[0] == '"' and ("`" in inside or "$(" in inside) else "_"

    bare = re.sub(r"\d?>&\d(?!\S)", "", _QUOTED.sub(runs, text.strip()))
    return re.search(r"[|;&<>()`\n]", bare) is not None


def _join_shell(tokens: List[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(tokens)
    return " ".join(shlex.quote(part) for part in tokens)


def venv_python_path(repo: str) -> Optional[str]:
    """Absolute path to ``repo/.venv``'s python, or None if it is absent."""
    if not repo:
        return None
    if os.name == "nt":
        rel = os.path.join(".venv", "Scripts", "python.exe")
    else:
        rel = os.path.join(".venv", "bin", "python")
    path = os.path.abspath(os.path.join(repo, rel))
    try:
        if os.path.isfile(path):
            return path
    except Exception:
        return None
    return None


def _same_interpreter(token: str, venv_python: str, repo: str) -> bool:
    raw = (token or "").strip().strip("\"'")
    if not raw:
        return False
    try:
        candidate = raw if os.path.isabs(raw) else os.path.join(repo, raw)
        return os.path.normcase(os.path.normpath(candidate)) == os.path.normcase(
            os.path.normpath(venv_python)
        )
    except Exception:
        return False


def _rewrite_interpreter(
    tokens: List[str],
    prog_idx: int,
    venv_python: str,
) -> List[str]:
    program = _program_name(tokens[prog_idx])
    prefix = tokens[:prog_idx]
    rest = tokens[prog_idx + 1 :]
    if program == _BARE_PYTEST:
        return prefix + [venv_python, "-m", "pytest"] + rest
    return prefix + [venv_python] + rest


def resolve_command_preflight(command: str, repo: str) -> Dict[str, Any]:
    """Return an unambiguous rewrite of ``command`` for ``repo``, or the original.

    Result keys: ``command``, ``cwd``, ``argv``, ``rewritten``, ``reason``,
    ``kind`` (None, ``interpreter_rewrite``, or ``cwd_rewrite``).
    ``env_prerequisite`` is a post-run failure class from
    ``classify_env_prerequisite_failure``, not a rewrite kind.
    """
    try:
        return _resolve_command_preflight(command, repo)
    except Exception:
        return _identity(command or "", repo or "")


def _resolve_command_preflight(command: str, repo: str) -> Dict[str, Any]:
    text = command if isinstance(command, str) else ""
    workspace = repo if isinstance(repo, str) else ""
    tokens = _tokenize(text)
    if tokens is None:
        return _identity(text, workspace)
    if not tokens:
        return _identity(text, workspace, [])

    if _has_shell_control(text):
        return _identity(text, workspace, tokens)

    prog_idx = _skip_env_assignments(tokens)
    if prog_idx >= len(tokens):
        return _identity(text, workspace, tokens)

    program_token = tokens[prog_idx]
    if _program_name(program_token) == "cd":
        return _identity(text, workspace, tokens)

    venv_python = venv_python_path(workspace)
    if venv_python and (
        _is_bare(program_token, _BARE_PYTHONS)
        or _is_bare(program_token, frozenset({_BARE_PYTEST}))
    ):
        if not _same_interpreter(program_token, venv_python, workspace):
            rewritten_tokens = _rewrite_interpreter(tokens, prog_idx, venv_python)
            # Only the program changes. The rest stays as written, because the shell
            # still has to read its globs and variables.
            before = _ENV_PREFIX_RE.match(text).end()
            if not re.match(re.escape(program_token) + r"(?!\S)", text[before:]):
                return _identity(text, workspace, tokens)
            swap = rewritten_tokens[prog_idx : len(rewritten_tokens) - len(tokens) + prog_idx + 1]
            rewritten_command = text[:before] + _join_shell(swap) + text[before + len(program_token) :]
            return {
                "command": rewritten_command,
                "cwd": workspace,
                "argv": rewritten_tokens,
                "rewritten": True,
                "reason": (
                    "Using workspace .venv interpreter: " + rewritten_command
                ),
                "kind": "interpreter_rewrite",
            }
        return _identity(text, workspace, tokens)

    if _is_bare(program_token, _NODE_CLIENTS):
        # Also "--prefix=frontend" and "-Cfrontend". The words after "--" belong to the script.
        own = itertools.takewhile(lambda token: token != "--", tokens[prog_idx + 1 :])
        if any(token.split("=", 1)[0] in _NODE_DIR_FLAGS or token.startswith("-C") for token in own):
            return _identity(text, workspace, tokens)
        root_pkg = os.path.join(workspace, "package.json") if workspace else ""
        webapp_pkg = (
            os.path.join(workspace, "webapp", "package.json") if workspace else ""
        )
        try:
            root_exists = bool(root_pkg) and os.path.isfile(root_pkg)
            webapp_exists = bool(webapp_pkg) and os.path.isfile(webapp_pkg)
        except Exception:
            return _identity(text, workspace, tokens)
        if (not root_exists) and webapp_exists:
            webapp_cwd = os.path.join(workspace, "webapp")
            return {
                "command": text,
                "cwd": webapp_cwd,
                "argv": tokens,
                "rewritten": True,
                "reason": (
                    "No package.json at workspace root; running in webapp/."
                ),
                "kind": "cwd_rewrite",
            }

    return _identity(text, workspace, tokens)


_SCAN_PROGRAMS = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "ack", "find", "fd", "du", "ls", "tree"})
_RECURSIVE_BY_DEFAULT = frozenset({"rg", "ag", "ack", "find", "fd", "du"})
_HOME_SPELLINGS = frozenset({"~", "~/", "$HOME", "$HOME/", "${HOME}", "${HOME}/"})
_SYSTEM_ROOTS = frozenset({"/", "/Users", "/Users/", "/home", "/home/", "/Volumes", "/System", "C:\\", "C:/", "C:"})
# Unquoted characters that end a simple command: ";", "&&", "|", a newline,
# and the parentheses of a subshell or of "$(...)".
_OPERATOR_CHARS = frozenset(";&|()\n")
# A separator of segments in the word list of `_shell_words`.
_SEP = None
# Words before the real program: wrappers with their options that take a value
# ("sudo -u root grep ..."), and shell keywords ("if grep ...", "then", "{").
_WRAPPERS = {
    "sudo": frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "-T",
                       "--user", "--group", "--close-from", "--chdir", "--host",
                       "--prompt", "--role", "--type", "--other-user", "--command-timeout",
                       "-R", "--chroot"}),
    "env": frozenset({"-u", "-C", "-S", "-P", "--unset", "--chdir", "--split-string"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "time": frozenset({"-f", "-o", "--format", "--output"}),
    "exec": frozenset({"-a"}),
    "nohup": frozenset(),
    "command": frozenset(),
    **{kw: frozenset() for kw in ("if", "then", "else", "elif", "do", "while", "until", "{", "!")},
}

# Options of each scan program that take a value: short letters, long names.
# A short cluster ends at its first value letter ("-tdocs" is -t docs).
_GREP_LONG = frozenset({"--regexp", "--file", "--max-count", "--include", "--exclude",
                        "--exclude-dir", "--exclude-from", "--context", "--after-context",
                        "--before-context", "--binary-files", "--directories", "--devices",
                        "--label", "--group-separator"})
_RG_LONG = _GREP_LONG | frozenset({"--glob", "--iglob", "--type", "--type-not", "--threads",
                                   "--max-columns", "--encoding", "--replace", "--max-depth",
                                   "--maxdepth", "--max-filesize", "--pre", "--pre-glob",
                                   "--ignore-file", "--path-separator", "--sort", "--sortr",
                                   "--type-add", "--colors", "--context-separator",
                                   "--field-match-separator", "--engine", "--type-clear",
                                   "--dfa-size-limit", "--regex-size-limit",
                                   "--hyperlink-format", "--hostname-bin"})
_AG_LONG = _GREP_LONG | frozenset({"--depth", "--ignore", "--ignore-dir",
                                   "--file-search-regex", "--type"})
_OPTION_SPECS = {
    "grep": ("efmABCdD", _GREP_LONG),
    "egrep": ("efmABCdD", _GREP_LONG),
    "fgrep": ("efmABCdD", _GREP_LONG),
    "rg": ("efgtTjMErmABCd", _RG_LONG),  # rg -r is --replace
    "ag": ("GgmABC", _AG_LONG),  # ag and ack: -r recurses, -f follows links
    "ack": ("gmABC", _AG_LONG),
    "fd": ("etExXjSocd", frozenset({"--type", "--extension", "--exclude", "--exec",
                                    "--exec-batch", "--size", "--changed-within",
                                    "--changed-before", "--owner", "--base-directory",
                                    "--search-path", "--threads", "--max-results", "--color",
                                    "--format", "--path-separator", "--ignore-file",
                                    "--max-depth", "--min-depth", "--exact-depth",
                                    "--batch-size"})),
    "tree": ("PIoHTL", frozenset({"--filelimit", "--sort", "--timefmt", "--charset"})),
    "ls": ("IwT", frozenset({"--ignore", "--hide", "--width", "--tabsize", "--format",
                             "--sort", "--time-style", "--quoting-style",
                             "--indicator-style", "--block-size", "--time"})),
    "du": ("BtXd", frozenset({"--block-size", "--threshold", "--exclude-from", "--exclude",
                              "--time-style", "--files0-from", "--max-depth"})),
}
# Every long option of GNU grep: getopt_long reads a prefix that is unique in
# this list as the option ("--dir" is --directories; "--binary" is itself).
_GREP_ALL_LONG = _GREP_LONG | frozenset({
    "--basic-regexp", "--binary", "--byte-offset", "--color", "--colour", "--count",
    "--dereference-recursive", "--extended-regexp", "--files-with-matches",
    "--files-without-match", "--fixed-strings", "--help", "--ignore-case", "--initial-tab",
    "--invert-match", "--line-buffered", "--line-number", "--line-regexp", "--no-filename",
    "--no-group-separator", "--no-ignore-case", "--no-messages", "--null", "--null-data",
    "--only-matching", "--perl-regexp", "--quiet", "--recursive", "--silent", "--text",
    "--version", "--with-filename", "--word-regexp"})
_GNU_GETOPT = {"grep": _GREP_ALL_LONG, "egrep": _GREP_ALL_LONG, "fgrep": _GREP_ALL_LONG}
# Options whose value is a whole command up to ";" or the end ("fd . -x ls -d").
_COMMAND_OPTS = {"fd": frozenset({"-x", "-X", "--exec", "--exec-batch"})}
# Option values that are scan paths ("fd foo --search-path /").
_PATH_OPTS = {"fd": frozenset({"--search-path", "--base-directory"})}
# Options that give the pattern, so no operand is the pattern ("rg --files ~").
_GREP_PATTERN_OPTS = frozenset({"-e", "-f", "--regexp", "--file", "--files"})
_PATTERN_OPTS = {"grep": _GREP_PATTERN_OPTS, "egrep": _GREP_PATTERN_OPTS,
                 "fgrep": _GREP_PATTERN_OPTS, "rg": _GREP_PATTERN_OPTS,
                 "ag": frozenset({"-g"}),  # -G and --file-search-regex only filter names
                 "ack": frozenset({"-g", "-f"}),
                 "fd": frozenset()}  # fd [pattern] [path ...]
# find: expression words that take one value, and the ones that run to ";" or "+".
_FIND_VALUE = frozenset({"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename",
                         "-regex", "-iregex", "-lname", "-ilname", "-type", "-xtype", "-perm",
                         "-size", "-user", "-group", "-uid", "-gid", "-mtime", "-atime",
                         "-ctime", "-mmin", "-amin", "-cmin", "-newer", "-anewer", "-cnewer",
                         "-samefile", "-inum", "-links", "-fstype", "-used", "-mindepth",
                         "-maxdepth", "-printf", "-fprint", "-fprint0", "-fls", "-context",
                         "-regextype", "-files0-from"})
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


def _shell_words(command: str) -> Optional[List[Optional[str]]]:
    """The words of a shell line, with `_SEP` where an unquoted operator ends a
    command. Quotes and backslashes are removed as the shell removes them, so a
    quoted ";" is a word. A redirection and its target are not words
    ("2>&1", "~>out", "&> log"). None for an unclosed quote."""
    out: List[Optional[str]] = []
    word: List[str] = []
    has_word = False
    quoted = False  # the word has a quoted or escaped part
    literal_home = False  # the word starts with a quoted "~" or a quoted "$"
    drop_next = False  # the next word is the target of a redirection
    i, n = 0, len(command)

    def flush() -> None:
        nonlocal has_word, drop_next, quoted, literal_home
        if has_word:
            if drop_next:
                drop_next = False
            else:
                # A quoted "~" is a folder named "~" here, not home.
                out.append(("./" if literal_home else "") + "".join(word))
        word.clear()
        has_word = False
        quoted = False
        literal_home = False

    while i < n:
        ch = command[i]
        if ch == "'":
            close = command.find("'", i + 1)
            if close < 0:
                return None
            text = command[i + 1:close]
            if not word and text[:1] in ("~", "$"):
                literal_home = True
            word.append(text)
            has_word = quoted = True
            i = close + 1
            continue
        if ch == '"':
            if not word and command[i + 1:i + 2] == "~":
                literal_home = True  # "$HOME" expands in double quotes, "~" does not
            i += 1
            while i < n and command[i] != '"':
                if command[i] == "\\" and i + 1 < n and command[i + 1] == "\n":
                    i += 2  # a line continuation goes
                    continue
                if command[i] == "\\" and i + 1 < n and command[i + 1] in '"\\$`':
                    i += 1
                    if not word and command[i] == "$":
                        literal_home = True  # "\$HOME" is a folder named $HOME
                word.append(command[i])
                i += 1
            if i >= n:
                return None
            has_word = quoted = True
            i += 1
            continue
        if ch == "\\":
            if i + 1 < n and command[i + 1] != "\n":
                if not word and command[i + 1] in "~$":
                    literal_home = True
                word.append(command[i + 1])
                has_word = quoted = True
            i += 2
            continue
        if ch == "#" and not has_word:
            # A comment runs to the end of the line.
            end = command.find("\n", i)
            i = n if end < 0 else end
            continue
        if ch in " \t\r":
            flush()
            i += 1
            continue
        if ch in "<>" or (ch == "&" and command[i + 1:i + 2] == ">"):
            # A redirection: "2>" drops its descriptor number, "~>out" keeps "~".
            if ch != "&" and has_word and not quoted and "".join(word).isdigit():
                word.clear()
                has_word = False
            flush()
            j = i + 1 if ch == "&" else i
            while j < n and command[j] in "<>":
                j += 1
            if j < n and command[j] in "&|":
                j += 1  # >& <& >|
            drop_next = True
            i = j
            continue
        if ch in _OPERATOR_CHARS:
            flush()
            drop_next = False
            if not out or out[-1] is not _SEP:
                out.append(_SEP)
            i += 1
            continue
        if ch == "~" and has_word and not word:
            literal_home = True  # ""~ is not at the start of a bare word
        word.append(ch)
        has_word = True
        i += 1
    flush()
    return out


def _skip_wrappers(segment: List[str], idx: int) -> int:
    """Index of the real program after env assignments, wrappers, their options
    and shell keywords."""
    while True:
        idx = idx + _skip_env_assignments(segment[idx:])
        if idx >= len(segment):
            return idx
        takes_value = _WRAPPERS.get(_program_name(segment[idx]))
        if takes_value is None:
            return idx
        idx += 1
        while idx < len(segment) and segment[idx].startswith("-") and segment[idx] != "-":
            idx += 2 if _takes_next(segment[idx], takes_value) else 1


def _takes_next(arg: str, takes_value: frozenset) -> bool:
    """A wrapper option word takes the next word as its value: "-u", "--user",
    or a cluster that ends in a value letter ("-Eu")."""
    if arg.startswith("--"):
        return arg in takes_value
    for j, c in enumerate(arg[1:], 1):
        if "-" + c in takes_value:
            return j == len(arg) - 1
    return False


def _parse_options(
    program: str, args: List[str]
) -> Tuple[List[str], List[str], List[Tuple[str, str, int]]]:
    """The options, the operands and the option values of a scan program. Each
    value has its name and the index of its option word in the options.

    A short cluster keeps its letters up to its first value letter ("-rnA 3" is
    "-rnA"; "-tdocs" is "-t" with the value "docs"). A real "--" ends the
    options, also after "-e --". find: the operands are the paths before the
    expression, and each expression word with its value is an option."""
    if program == "find":
        return _parse_find(args)
    short_values, long_values = _OPTION_SPECS.get(program, ("", frozenset()))
    command_opts = _COMMAND_OPTS.get(program, frozenset())
    opts: List[str] = []
    operands: List[str] = []
    values: List[Tuple[str, str, int]] = []
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            operands.extend(args[i:])
            break
        if arg in command_opts:
            i = _skip_command(args, i)
            continue
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            all_long = _GNU_GETOPT.get(program, frozenset())
            if name not in all_long:
                # getopt_long takes a unique prefix: "--dir recurse" is --directories.
                full = [v for v in all_long if v.startswith(name)]
                if len(full) == 1:
                    name = full[0]
                    arg = name + eq + value
            opts.append(arg)
            if eq:
                values.append((name, value, len(opts) - 1))
            elif arg in long_values:
                values.append((arg, args[i] if i < len(args) else "", len(opts) - 1))
                i += 1
            continue
        if arg.startswith("-") and arg != "-":
            letters = ""
            for j, c in enumerate(arg[1:], 1):
                if "-" + c in command_opts:
                    i = _skip_command(args, i)  # "fd -Hx cmd ;": the rest is its command
                    break
                letters += c
                if c in short_values:
                    if j == len(arg) - 1:
                        values.append(("-" + c, args[i] if i < len(args) else "", len(opts)))
                        i += 1  # the value is the next word
                    else:
                        values.append(("-" + c, arg[j + 1:], len(opts)))
                    break
            opts.append("-" + letters)
            continue
        operands.append(arg)
    return opts, operands, values


def _skip_command(args: List[str], i: int) -> int:
    """The index after the command of an option such as fd -x: it runs to ";"."""
    while i < len(args) and args[i] != ";":
        i += 1
    return i + 1


def _parse_find(args: List[str]) -> Tuple[List[str], List[str], List[Tuple[str, str, int]]]:
    """find [-H|-L|-P|-D x|-O n] PATH... EXPRESSION: the paths end at the first
    "-", "(" or "!" word."""
    opts: List[str] = []
    paths: List[str] = []
    i = 0
    while i < len(args) and (args[i] in ("-H", "-L", "-P", "-D") or args[i].startswith("-O")):
        opts.append(args[i])
        i += 2 if args[i] == "-D" else 1
    while i < len(args) and not args[i].startswith(("-", "(", "!")):
        paths.append(args[i])
        i += 1
    values: List[Tuple[str, str, int]] = []
    while i < len(args):
        word = args[i]
        i += 1
        if word in _FIND_EXEC:
            while i < len(args) and args[i] not in (";", "+"):
                i += 1
            i += 1
            continue
        opts.append(word)
        if word in _FIND_VALUE:
            values.append((word, args[i] if i < len(args) else "", len(opts) - 1))
            i += 1
    return opts, paths, values


def _short_letters(opts: List[str]) -> str:
    return "".join(o[1:] for o in opts if o.startswith("-") and not o.startswith("--"))


def _scan_targets(program: str, args: List[str]) -> List[str]:
    """The path words of a scan: for a pattern program, not the pattern."""
    opts, operands, values = _parse_options(program, args)
    path_opts = _PATH_OPTS.get(program, frozenset())
    extra = [v for name, v, _ in values if name in path_opts]
    pattern_opts = _PATTERN_OPTS.get(program)
    if pattern_opts is None:
        return operands + extra
    names = {o.split("=", 1)[0] for o in opts if o.startswith("--")}
    names |= {"-" + c for c in _short_letters(opts)}
    return (operands if names & pattern_opts else operands[1:]) + extra


def _path_key(token: str, home: str) -> str:
    """One spelling of a path for the root check: home words expand, "." and
    ".." and extra slashes go, a drive path uses "/", and case folds (macOS and
    Windows paths ignore case). "~/.", "$HOME//" and "c:\\" match "~", "$HOME", "C:/"."""
    path = token
    for word in ("${HOME}", "$HOME", "~"):
        if home and (path == word or path.startswith(word + "/")):
            path = home + path[len(word):]
            break
    if re.match(r"^[A-Za-z]:", path):
        # ntpath keeps the drive: "C:/.." and "C:\\Users\\..\\.." are "C:\\".
        path = ntpath.normpath(path).replace("\\", "/").rstrip("/")
    else:
        path = re.sub(r"^/+", "/", posixpath.normpath(path))
    return path.casefold()


def _broad_target(token: str, home: str) -> bool:
    key = _path_key(token, home)
    roots = {_path_key(r, home) for r in _SYSTEM_ROOTS}
    if home:
        roots.add(_path_key(home, home))
        # The folder of all homes: /Users, /home, C:\Users ("~/..").
        roots.add(_path_key(home + "/..", home))
    else:
        roots.update(_path_key(h, "") for h in _HOME_SPELLINGS)  # no home: the words
    return key in roots


def _scan_is_bounded(program: str, args: List[str]) -> bool:
    opts, _, _ = _parse_options(program, args)
    if program == "find":
        return "-maxdepth" in opts
    letters = _short_letters(opts)
    longs = [o for o in opts if o.startswith("--")]
    if program == "du":
        return "s" in letters or "d" in letters or any(
            o.startswith(("--summarize", "--max-depth")) for o in longs
        )
    if program == "ag":
        return any(o.startswith("--depth") for o in longs)  # --depth 2 or --depth=2
    if program == "tree":
        return "L" in letters  # -L 2, -L2, -aL 2
    if program in ("rg", "fd"):
        return "d" in letters or any(
            o.startswith(("--max-depth", "--maxdepth", "--exact-depth")) for o in longs
        )
    return False


# Long options that recurse, with the shortest prefix that getopt_long reads
# as each (no other option of the program shares it).
_RECURSIVE_LONG = {
    "grep": (("--recursive", 5), ("--dereference-recursive", 5)),
    "egrep": (("--recursive", 5), ("--dereference-recursive", 5)),
    "fgrep": (("--recursive", 5), ("--dereference-recursive", 5)),
    "ls": (("--recursive", 5),),
}


# Long options that are options of their own and a prefix of another
# ("ls --dereference" is not "--dereference-recursive").
_OWN_LONG = _GREP_ALL_LONG | frozenset({"--dereference", "--dereference-command-line",
                                        "--directory", "--dired"})


def _long_prefix(opt: str, name: str, least: int) -> bool:
    """getopt_long takes a unique prefix of a long option: "--recursiv" is
    "--recursive". `least` is the shortest prefix that no other option shares.
    An exact option name of its own is that option, not a prefix."""
    word = opt.split("=", 1)[0]
    if word != name and word in _OWN_LONG:
        return False
    return len(word) >= least and name.startswith(word)


def _grep_recurses(
    opts: List[str], values: List[Tuple[str, str, int]], longs: tuple
) -> bool:
    """grep: -r is "-d recurse", so the last directories action wins
    ("grep -r -d skip" does not recurse)."""
    value_at = {pos: value for _, value, pos in values}
    recurse = False
    for pos, opt in enumerate(opts):
        if opt.startswith("--"):
            if any(_long_prefix(opt, name, least) for name, least in longs):
                recurse = True
            elif _long_prefix(opt, "--directories", 4):
                recurse = value_at.get(pos) == "recurse"
            continue
        for c in opt[1:]:
            if c in "rR":
                recurse = True
            elif c == "d":
                recurse = value_at.get(pos) == "recurse"
    return recurse


def _is_recursive(program: str, args: List[str]) -> bool:
    if program in _RECURSIVE_BY_DEFAULT or program == "tree":
        return True
    opts, _, values = _parse_options(program, args)
    longs = _RECURSIVE_LONG.get(program, ())
    if program in ("grep", "egrep", "fgrep"):
        return _grep_recurses(opts, values, longs)
    letters = _short_letters(opts)
    if program == "ls" and ("d" in letters or any(_long_prefix(o, "--directory", 5) for o in opts)):
        return False  # ls -Rd lists the folder itself
    if any(_long_prefix(o, name, least) for o in opts for name, least in longs):
        return True
    flag = "r" if program in ("grep", "egrep", "fgrep") else "R"
    return flag in letters or (program != "ls" and "R" in letters)


def unbounded_scan_reason(command: str) -> Optional[str]:
    """Name an obviously unbounded filesystem scan, or None.

    ``grep -r ~``, ``find /``, ``rg pattern $HOME`` and friends walk every
    repo, cache and library on the machine: minutes of wall time, a flood of
    output, and hits from other projects. A recursive scan program aimed at a
    home or system root, with no depth bound, is never the scoped search a
    workspace task needs. Never raises.

    Contract: a speed guard that fails open, not a security boundary. It reads
    the shell forms and the options of the scan programs that the tables above
    name. A form that it does not model gives None, and the command runs under
    its normal time limit. It must not refuse a scoped command.
    """
    words = _shell_words(command or "")
    if words is None:
        return None
    home = os.path.expanduser("~")
    segment: List[str] = []
    for word in words + [_SEP]:
        if word is not _SEP:
            segment.append(word)
            continue
        idx = _skip_wrappers(segment, 0)
        if idx < len(segment):
            program = _program_name(segment[idx])
            args = segment[idx + 1:]
            if (
                program in _SCAN_PROGRAMS
                and _is_recursive(program, args)
                and not _scan_is_bounded(program, args)
            ):
                target = next((a for a in _scan_targets(program, args) if _broad_target(a, home)), None)
                if target is not None:
                    return f"{program} recursively over {target}"
        segment = []
    return None


def classify_env_prerequisite_failure(
    command: str,
    exit_code: int,
    output: str,
) -> Optional[str]:
    """Return ``env_prerequisite`` when output matches a known env-gap shape.

    Does not change ok/status semantics; callers attach this beside the
    existing post-failure hint. Returns None for clean or informational exits.
    """
    try:
        if int(exit_code) == 0:
            return None
    except (TypeError, ValueError):
        return None
    try:
        from .command_hints import is_informational_exit

        if is_informational_exit(command or "", int(exit_code)):
            return None
    except Exception:
        pass
    window = (output or "")[:_OUTPUT_SCAN_CHARS]
    if not window:
        return None
    try:
        if _PYTEST_MODULE_RE.search(window):
            return "env_prerequisite"
        if _NPM_PACKAGE_JSON_RE.search(window):
            return "env_prerequisite"
        if _CMD_NOT_FOUND_RE.search(window):
            return "env_prerequisite"
    except Exception:
        return None
    return None
