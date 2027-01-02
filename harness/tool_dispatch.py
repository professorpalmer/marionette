from __future__ import annotations

"""Tool-dispatch mixin: per-tool `_do_*` handlers used by the pilot loop.

Extracted mechanically from harness/conversation.py to begin decomposing the
ConversationalSession god-object. These methods operate purely through
`self` (config, allowed roots, etc.) provided by the concrete class -- the
mixin defines no state and no __init__.

Method Resolution Order keeps behavior identical: the pilot's dispatch
still calls `self._do_read_file(act)` etc., which now resolves to these
methods via inheritance.

`_strip_ansi` lives here; ``is_safe_path`` is re-exported from harness.paths
(single source of truth). harness.conversation re-imports both so external
callers keep working.
"""

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import time
import tempfile
import uuid
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple, Optional

from ._exec import _puppetmaster_cmd
from .child_env import model_child_env
from .internal_uri import (
    EMPTY_DIRECTORY, InternalUriContext, InternalUriError, is_internal_uri, resolve_internal_uri,
)
from .paths import (
    existing_respelling, is_safe_path, open_regular_file, targets_git_dir, tool_target_path,
)
from .pilot import PilotAction

# Re-export for callers that historically imported from tool_dispatch /
# conversation (tests, send_loop). Definition lives in harness.paths.
__all__ = ["ToolDispatchMixin", "_ANSI_ESCAPE", "_strip_ansi", "is_safe_path"]


_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")

# Inline cap for synchronous run_command output; overflow spills to the
# results registry rather than being discarded.
_FOREGROUND_OUTPUT_CAP = 50 * 1024

# Default read_file window for oversized files (Hermes/Cursor daily-driver parity).
# Files above these triggers return the head window with an explicit truncation
# notice when content remains — never a silent truncate.
_READ_FILE_LARGE_BYTE_TRIGGER = 100_000
_READ_FILE_LARGE_LINE_TRIGGER = 2000
_READ_FILE_DEFAULT_WINDOW_LINES = 2000
_READ_FILE_BYTE_CEILING = 200 * 1024


# read_pdf returns a failure as text. With these full phrases a document that
# starts with "Error:" is still a success.
_READ_PDF_FAILURES = (
    "Refused to fetch PDF: ", "Error downloading/reading remote PDF: ",
    "Error: pypdf library is not installed.", "Error: File not found: ",
    "Error: Path is a directory: ", "Error extracting PDF: ",
)
# A web page can be a PDF too.
_WEB_FETCH_FAILURES = (
    "Refused to fetch web page: ", "Error fetching web page: ") + _READ_PDF_FAILURES
_WEB_SEARCH_FAILURES = ("Refused to search the web: ", "Error searching the web: ")


def _strip_ansi(text: str) -> str:
    """Remove ANSI SGR color codes so CLI output reads cleanly as tool results."""
    return _ANSI_ESCAPE.sub("", text)


def _forbidden_tool_result(path: str, state_dir: Optional[str]) -> Optional[tuple]:
    from .privacy_paths import refuse_path

    reason = refuse_path(path, state_dir=state_dir)
    if reason:
        return False, "forbidden", reason
    return None


def _file_tool_path_denial(requested_path: str, workspace: str) -> str:
    return (
        f"Outside the file tool workspace: requested path {requested_path!r}; "
        f"workspace {workspace!r}. Request rejected. Native write_file, edit_file, "
        "and hash_edit are limited to this workspace. "
        "For an explicitly authorized external destination, use run_command "
        "subject to its existing permissions and preserve the requested location."
    )


# Electron writes desktop screenshots here (webapp/electron/main.cjs
# screenshotDir, native-computer.cjs helper tmp), and the native desktop app in
# ~/.marionette-rune/browser-shots. Only the session that took a screenshot may
# view it, through desktop_browser.can_view_screenshot.
_SCREENSHOT_DIR_PARTS = (
    ("marionette-browser-shots",),
    ("native-computer", "tmp"),
    (".marionette-rune", "browser-shots"),
)


def _has_part_sequence(parts: list, sequence: tuple) -> bool:
    size = len(sequence)
    return any(tuple(parts[i:i + size]) == sequence for i in range(len(parts) - size + 1))


def _protected_read_text(requested_path: str, target_path: str, state_dirs: list) -> Optional[str]:
    """Refusal text for a read outside the scope roots, or None when the read may go ahead."""
    from .operator_read_roots import _denied_root

    if _denied_root(target_path):
        location = "a credential location (.ssh, .aws, .gnupg, .config, .env, keys)"
    elif any(is_safe_path(target_path, root) for root in state_dirs if root):
        location = "Marionette or Puppetmaster state (keys, other sessions)"
    else:
        parts = os.path.normpath(os.path.realpath(target_path)).replace("\\", "/").split("/")
        if not any(_has_part_sequence(parts, seq) for seq in _SCREENSHOT_DIR_PARTS):
            return None
        location = "the desktop screenshot store of another session"
    return (
        f"Protected path: requested path {requested_path!r} is in {location}. "
        "Native read tools do not read it."
    )


_HOME_PREFIX_RE = re.compile(r"^(/Users/[^/]+|/home/[^/]+)")


def _missing_path_text(requested_path: str, target_path: str) -> str:
    """Not-found text that names the home directory when the path guessed another one."""
    text = f"Path not found: {requested_path!r}"
    if target_path != requested_path and str(requested_path).startswith("~"):
        text += f" (expanded to {target_path!r})"
    home = os.path.expanduser("~")
    match = _HOME_PREFIX_RE.match(target_path.replace("\\", "/"))
    if match and match.group(1) != home and not os.path.exists(match.group(1)):
        text += (
            f". {match.group(1)!r} does not exist. The home directory on this "
            f"machine is {home!r}"
        )
    return text + "."


def _file_tool_write_denial(requested_path: str, workspace: str, target_path: str) -> Optional[str]:
    """Denial text for a native write target, or None when the write may go ahead."""
    from . import task_container

    if task_container.active():
        # Every mirrored task root is writable, not only the work directory.
        # A path outside the roots is never sent to the container.
        mirror = task_container.mirror()
        roots = [mirror.to_local(root) for root in mirror.roots] or [mirror.local_workdir]
        workspace = next((r for r in roots if is_safe_path(target_path, r)), roots[0])
    if not is_safe_path(target_path, workspace):
        return _file_tool_path_denial(requested_path, workspace)
    if targets_git_dir(target_path, workspace):
        return (
            f"Protected path: requested path {requested_path!r} is inside a .git "
            "directory. Request rejected. Native write_file, edit_file, and "
            "hash_edit never write git metadata (hooks, config, refs). Use git "
            "commands through run_command for repository changes."
        )
    return None


# Directories that never carry searchable source in the Python fallback.
_SEARCH_SKIP_DIRS = frozenset({
    ".git", "node_modules", "results", "build", "dist", "__pycache__", ".venv",
})
# Zero-match probes only need to prove existence, not enumerate everything.
_PROBE_MATCH_CAP = 50


@dataclass(frozen=True)
class _LineWindow:
    text: str
    total_lines: int
    total_chars: int


def _read_line_window(stream: Any, keep_from: int, keep_to: Optional[int], char_cap: int) -> _LineWindow:
    """One pass over a text stream: count every line, keep lines [keep_from, keep_to).

    read_file used to load the whole file and join a second copy before it
    sliced. A large log then cost twice its size in memory for a 2000-line
    window. Pieces are at most 1 MiB, so a file with no newline is bounded
    too. Kept text stops just past ``char_cap``: the caller cuts at the cap.
    """
    kept: list = []
    kept_chars = 0
    line = 0
    total_chars = 0
    open_line = False
    while True:
        piece = stream.readline(1 << 20)
        if not piece:
            break
        total_chars += len(piece)
        in_window = line >= keep_from and (keep_to is None or line < keep_to)
        if in_window and kept_chars <= char_cap:
            kept.append(piece)
            kept_chars += len(piece)
        open_line = not piece.endswith("\n")
        if not open_line:
            line += 1
    return _LineWindow("".join(kept), line + (1 if open_line else 0), total_chars)


def _slice_bounds(
    start_line: Optional[int],
    limit: Optional[int],
    total_lines: int,
) -> tuple[int, int]:
    """One 0-based half-open range for a ranged read (header and anchors)."""
    s_line = start_line if start_line is not None else 1
    s_idx = max(0, s_line - 1)
    if limit is not None:
        e_idx = min(total_lines, s_idx + limit)
    else:
        e_idx = total_lines
    return s_idx, e_idx


def _slice_header(start_line: int, end_line: int, total_lines: int) -> str:
    """Header line for a ranged read, naming the next offset when more remains.

    The continuation lives in the header rather than a footer because the
    header is stripped before hash-anchor computation -- a footer would be
    hashed as if it were file content and invalidate every anchor.
    """
    if start_line > total_lines:
        return f"[lines none: start_line {start_line} is past the end of the file ({total_lines} lines)]\n"
    header = f"[lines {start_line}-{end_line} of {total_lines}"
    if end_line < total_lines:
        header += f"; next start_line={end_line + 1}"
    return header + "]\n"


def _count_places(text: str, part: str) -> int:
    """How often *part* is in *text*. ``str.count`` skips a match that overlaps the one before."""
    count = 0
    at = text.find(part)
    while at != -1:
        count += 1
        at = text.find(part, at + 1)
    return count


def _restore_text_file(target_path: str, original: Optional[str], existed: bool) -> None:
    """Put ``target_path`` back after a failed post-write verify.

    Raises OSError when the restore fails, and ValueError when the file
    existed but its old content is not known.
    """
    if existed and original is None:
        raise ValueError(f"the old content of {target_path} was not read before the write")
    if not existed:
        if os.path.lexists(target_path):
            os.remove(target_path)
        return
    target_dir = os.path.dirname(target_path) or "."
    fd, temp_path = tempfile.mkstemp(dir=target_dir, prefix=".tmp-restore-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(original)
        # mkstemp makes the file 0600; keep the mode the file has now.
        try:
            shutil.copymode(target_path, temp_path)
        except OSError:
            pass
        os.replace(temp_path, target_path)
    except Exception:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        raise


def _link_target(path: str) -> str:
    """The file to replace for a write to *path*: os.replace on a link destroys the link."""
    return os.path.realpath(path) if os.path.islink(path) else path


def _restore_failure_note(display_path: str, target_path: str, original: Optional[str], existed: bool) -> str:
    """Restore after a failed verify; text to add when the restore cannot run."""
    try:
        _restore_text_file(target_path, original, existed)
    except (OSError, ValueError) as e:
        return f"\n{display_path} could not be restored ({e}), so the unverified content is still on disk."
    return ""


def _result_limit(raw: Any, default: int = 50) -> int:
    """The limit of the model, or *default* for none, for text and for less than 1."""
    try:
        limit = int(raw) if raw is not None else default
    except (ValueError, TypeError, OverflowError):
        return default
    return limit if limit > 0 else default


class SearchOptions(NamedTuple):
    """search_files flags, parsed once from the tool arguments."""
    case_insensitive: bool = False
    glob: str = ""
    context_lines: int = 0
    files_only: bool = False

    @classmethod
    def parse(cls, args: Any) -> "SearchOptions":
        args = args if isinstance(args, dict) else {}
        try:
            context = max(0, min(int(args.get("context_lines") or 0), 10))
        except (TypeError, ValueError):
            context = 0
        return cls(
            case_insensitive=args.get("case_insensitive") is True,
            glob=str(args.get("glob") or "").strip(),
            context_lines=context,
            files_only=args.get("files_only") is True,
        )


_REGEX_FALLBACK_NOTE = "(The query is not a valid regex. It was searched as plain text.)"


def _normalize_result_path(line: str) -> str:
    """Render the path prefix with forward slashes so results read the same everywhere."""
    if os.sep != "\\" or ":" not in line:
        return line
    prefix, rest = line.split(":", 1)
    return prefix.replace("\\", "/") + ":" + rest


# A minified or lockfile match can be one enormous line. A row shows at most
# this many characters, around the first match on the line.
_SEARCH_LINE_CAP = 500
_RG_CLIP_MARK = " [... omitted end of long line]"
_RG_LINE_NUMBER = re.compile(r":(\d+):")
_RG_BINARY_NOTICE = re.compile(r": binary file matches \(found \".*\" byte around offset \d+\)$")


def _binary_notice_of(row: str, named: "set[str]") -> bool:
    """True when *row* is the ripgrep notice for a binary file in *named*."""
    m = _RG_BINARY_NOTICE.search(row)
    return bool(m) and row[:m.start()] in named
_MAX_WINDOWED_ROWS = 50


def _match_window(line: str, compiled: "Optional[re.Pattern[str]]", span: Optional[tuple] = None) -> str:
    """*line* cut to ``_SEARCH_LINE_CAP`` characters around its first match,
    or around *span* (start, width) when the caller knows where it is."""
    if len(line) <= _SEARCH_LINE_CAP:
        return line
    if span is not None:
        at, width = span
    else:
        m = compiled.search(line)
        at, width = (m.start(), m.end() - m.start()) if m else (0, 0)
    start = max(0, min(at - max(0, _SEARCH_LINE_CAP - width) // 2, len(line) - _SEARCH_LINE_CAP))
    end = start + _SEARCH_LINE_CAP
    head = f"[... {start} chars] " if start else ""
    tail = f" [... {len(line) - end} chars]" if end < len(line) else ""
    return head + line[start:end] + tail


def _rg_json_text(field: Any, raw: bool = False) -> Any:
    """The value of a ripgrep --json text field: ``{"text": ...}`` or base64
    ``{"bytes": ...}``. Bytes when *raw*, else text. None when absent."""
    if not isinstance(field, dict):
        return None
    if isinstance(field.get("text"), str):
        return field["text"].encode("utf-8", "surrogatepass") if raw else field["text"]
    if isinstance(field.get("bytes"), str):
        try:
            data = base64.b64decode(field["bytes"])
        except ValueError:
            return None
        return data if raw else data.decode("utf-8", "replace")
    return None


# ripgrep ends this line at the colon. A path error puts more text after it.
# A `\n` in a pattern without --multiline gives its own message.
_RG_REGEX_ERROR = re.compile(
    r"(?m)(?:(?:^|: )(?:rg: )?regex parse error:\s*$|(?:^|: )(?:rg: )?the literal \"\\n\" is not allowed in a regex$)")


def _rg_query(query: str, fixed: bool) -> "tuple[list, str]":
    """ripgrep flags and pattern for *query*, as plain text when *fixed*."""
    from .search_hints import is_multiline_query

    # A query containing newlines can only match across lines. Each newline
    # also matches a CRLF break, as in the Python engine.
    if fixed:
        if not is_multiline_query(query):
            return ["--fixed-strings"], query
        return ["--multiline"], r"\r?\n".join(_rg_escape(x) for x in query.split("\n"))
    pieces = _regex_pieces(query)
    if not any(newline for _text, newline, _in_class in pieces):
        return [], query
    # A newline in a character class stays one character: `[\n]`, not `[(?:\r?\n)]`.
    return ["--multiline"], "".join(
        r"(?:\r?\n)" if newline and not in_class else text for text, newline, in_class in pieces)


def _rg_glob_args(glob: str) -> list:
    """ripgrep arguments for the file filter of a search.

    ``--glob "*.js"`` is stronger than .gitignore: it brings back node_modules
    and each other ignored or hidden file. A pattern of a file name goes as a
    file type, which ignored files do not pass. A glob with a folder, an
    exclusion, a hidden name or one exact name asks for that place, so it stays
    (idea from Kilo Code through Hermes Agent, MIT).
    """
    name = glob[3:] if glob.startswith("**/") else glob
    if name.startswith(("!", ".")) or "/" in name or ":" in name or not re.search(r"[*?\[{]", name):
        return ["--glob", glob]
    return ["--type-add", "pilotglob:" + name, "--type", "pilotglob"]


def _regex_spans_lines(query: str) -> bool:
    """True when the regex *query* can match a newline, also in a class.

    ripgrep refuses each such pattern without --multiline (probed with rg 15.2).
    """
    return any(newline for _text, newline, _in_class in _regex_pieces(query))


# A newline as a ripgrep (Rust regex) escape: \n, a backslash before a typed
# newline, or its code as \x0A, \x{A}, \u000A, \u{A}, \U0000000A or \U{A}.
_RG_NEWLINE_ESCAPE = re.compile(r"\\(?:n|\n|x0[aA]|u000[aA]|U0000000[aA]|[xuU]\{0*[aA]\})")
# A POSIX class inside a class, such as [:digit:] or [:^space:].
_RG_POSIX_CLASS = re.compile(r"\[:\^?[a-z]+:\]")
_RG_BRACED_ESCAPE = re.compile(r"\\[xuU]\{[0-9a-fA-F]{1,8}\}")


def _python_escape(text: str) -> str:
    """A braced Rust code point escape (\\x{41}) as a Python escape."""
    if _RG_BRACED_ESCAPE.fullmatch(text):
        return "\\U%08x" % int(text[3:-1], 16)
    return text


def _regex_pieces(pattern: str) -> "list[tuple[str, bool, bool]]":
    """The ripgrep regex *pattern* in pieces: (text, is a newline, inside a class).

    An escape is one piece. Classes nest, as in the Rust regex syntax: a
    ``[`` inside a class opens a class, except in a POSIX class. A ``]``
    directly after ``[`` or ``[^`` is a member.
    """
    out: list = []
    depth, i = 0, 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            m = _RG_NEWLINE_ESCAPE.match(pattern, i)
            braced = None if m else _RG_BRACED_ESCAPE.match(pattern, i)
            text = (m or braced).group(0) if (m or braced) else pattern[i:i + 2]
            out.append((text, bool(m), depth > 0))
            i += len(text)
            continue
        posix = _RG_POSIX_CLASS.match(pattern, i) if depth else None
        if posix:
            out.append((posix.group(0), False, True))
            i = posix.end()
            continue
        if ch == "[":
            depth += 1
            start = i
            i += 1
            if pattern.startswith("^", i):
                i += 1
            if pattern.startswith("]", i):
                i += 1
            out.append((pattern[start:i], False, True))
            continue
        if ch == "]" and depth:
            depth -= 1
            out.append((ch, False, True))
        else:
            out.append((ch, ch == "\n", depth > 0))
        i += 1
    return out


_POSIX_RANGES = {
    "alnum": "0-9A-Za-z", "alpha": "A-Za-z", "ascii": "\x00-\x7f", "blank": "\t ",
    "cntrl": "\x00-\x1f\x7f", "digit": "0-9", "graph": "!-~", "lower": "a-z", "print": " -~",
    "punct": "!-/:-@[-`{-~", "space": "\t\n\x0b\x0c\r ", "upper": "A-Z", "word": "0-9A-Za-z_",
    "xdigit": "0-9A-Fa-f",
}


def _posix_members(piece: str) -> str:
    """Python class members for the ripgrep POSIX class *piece* ([:alpha:])."""
    negated = piece.startswith("[:^")
    spec = _POSIX_RANGES.get(piece[3 if negated else 2:-2])
    if spec is None:
        return re.escape(piece)
    ranges, i = [], 0
    while i < len(spec):
        lo = hi = ord(spec[i])
        if i + 2 < len(spec) and spec[i + 1] == "-":
            hi = ord(spec[i + 2])
            i += 3
        else:
            i += 1
        ranges.append((lo, hi))
    if negated:
        ranges = _gaps(sorted(ranges))
    return "".join("\\U%08x" % a if a == b else "\\U%08x-\\U%08x" % (a, b) for a, b in ranges)


def _gaps(ranges: "list[tuple[int, int]]") -> "list[tuple[int, int]]":
    """The code points that *ranges* (sorted) leave out."""
    out, at = [], 0
    for lo, hi in ranges:
        if lo > at:
            out.append((at, lo - 1))
        at = max(at, hi + 1)
    if at <= 0x10FFFF:
        out.append((at, 0x10FFFF))
    return out


def _python_regex(pattern: str) -> str:
    """The ripgrep (Rust) regex *pattern* in Python syntax, for the fallback
    without ripgrep. It reads a subset: a POSIX class is its ranges, nested
    classes are their union, a named group ``(?<name>`` is ``(?P<name>``,
    ``\\z`` is ``\\Z``, and a braced escape (``\\x{41}``) is a Python escape.
    Class set operations (``&&``, ``--``, ``~~``) and Unicode classes
    (``\\p``, ``\\P``) need ripgrep: they raise ``re.error`` with that note."""
    out = []
    pieces = _regex_pieces(pattern)
    for at, (text, _newline, in_class) in enumerate(pieces):
        if text[:2] in ("\\p", "\\P"):
            raise re.error(_NEEDS_RIPGREP % text)
        pair = text + (pieces[at + 1][0] if at + 1 < len(pieces) else "")
        if in_class and pair in ("&&", "--", "~~") and pieces[at + 1][2]:
            raise re.error(_NEEDS_RIPGREP % pair)
    at = 0
    while at < len(pieces):
        text, _newline, in_class = pieces[at]
        if in_class and text.startswith("[") and not text.startswith("[:"):
            negated, members, units, at = _class_parts(pieces, at)
            out.append(_python_class(negated, members, units))
            continue
        if not in_class and text == "\\z":
            text = "\\Z"
        elif text.startswith("\\"):
            text = _python_escape(text)
        elif (not in_class and text == "<" and at >= 2 and [p[0] for p in pieces[at - 2:at]] == ["(", "?"]
              and at + 1 < len(pieces) and pieces[at + 1][0] not in ("=", "!")):
            text = "P<"
        out.append(text)
        at += 1
    return "".join(out)


_NEEDS_RIPGREP = "%s needs ripgrep: the Python fallback does not read it"


def _class_parts(pieces: list, at: int) -> tuple:
    """The class that opens at ``pieces[at]``: (negated, Python members, units,
    index after its ``]``). Each nested class is a unit: a one-character Python
    regex of its own, so its text never joins the outer members (a nested "-"
    must not make a range)."""
    opener = pieces[at][0]
    negated = opener.startswith("[^")
    members = ["\\]"] if opener.endswith("]") and len(opener) > (2 if negated else 1) else []
    units: list = []
    at += 1
    while at < len(pieces):
        text = pieces[at][0]
        if text == "]":
            return negated, "".join(members), units, at + 1
        if text.startswith("[:"):
            members.append(_posix_members(text))
            at += 1
        elif text.startswith("["):
            inner_negated, inner_members, inner_units, at = _class_parts(pieces, at)
            units.append(_python_class(inner_negated, inner_members, inner_units))
        else:
            # A nested class breaks the members: a "-" next to one is a literal.
            near = pieces[at - 1][0] == "]" or (at + 1 < len(pieces) and pieces[at + 1][0].startswith("[")
                                                and not pieces[at + 1][0].startswith("[:"))
            members.append("\\-" if text == "-" and near else _python_escape(text))
            at += 1
    return negated, "".join(members), units, at


def _python_class(negated: bool, members: str, units: list) -> str:
    """One Python regex for a class: its members, or any of its units. A
    negated class with units matches a character that none of them matches."""
    if members.startswith("^"):
        members = "\\" + members  # A "^" first is a member, not a negation.
    if not units:
        return "[" + ("^" if negated else "") + members + "]"
    if not negated:
        return "(?:" + "|".join((["[" + members + "]"] if members else []) + units) + ")"
    return "(?:" + "".join("(?!" + unit + ")" for unit in units) + ("[^" + members + "]" if members else "(?s:.)") + ")"


def _rg_escape(text: str) -> str:
    """*text* as a literal in a ripgrep (Rust) regex."""
    return "".join("\\" + ch if ch in "\\.+*?()|[]{}^$#&-~" else ch for ch in text)


def _class_end(glob: str, start: int) -> int:
    """Index of the ``]`` that closes the class at *start*, or -1. A ``]``
    first in the class (after an optional ``!`` or ``^``) is a member."""
    j = start + 1
    if glob.startswith(("!", "^"), j):
        j += 1
    if glob.startswith("]", j):
        j += 1
    return glob.find("]", j)


def _glob_regex(glob: str) -> "re.Pattern[str]":
    """A ripgrep-style glob as a regex: ``*`` and ``?`` stay in one path part,
    ``**/`` also matches no folder, ``[...]`` is a class, ``{a,b}`` is either."""
    return re.compile(_glob_body(glob) + r"\Z")


def _inside(rel: str) -> bool:
    """True when the relative path *rel* does not leave its root."""
    return rel != ".." and not rel.startswith(".." + os.sep)


def _glob_keeps(glob: Optional[str]) -> "Callable[[str], bool]":
    """``keeps(rel_path)``: True when the search glob keeps the file. A leading
    ! excludes, as ripgrep reads it. A slash anchors the glob at the
    repository root. A trailing / names folders only."""
    if not glob:
        return lambda rel_path: True
    exclude = glob.startswith("!")
    body = glob[1:] if exclude else glob
    folders_only = len(body) > 1 and body.endswith("/")
    if folders_only:
        body = body[:-1]
    # A slash anywhere, also in a brace choice, anchors at the root (probed with rg 15.2).
    anchored = "/" in body
    glob_re = _glob_regex(body[1:] if body.startswith("/") else body)
    return lambda rel_path: exclude != _glob_hits(glob_re, rel_path, anchored, exclude, folders_only)


def _glob_hits(
    glob_re: "re.Pattern[str]", rel_path: str, anchored: bool, folders: bool, folders_only: bool = False,
) -> bool:
    """True when the glob matches *rel_path*, or with *folders* one of its folders.

    As ripgrep reads it (probed with rg 15.2): an exclude glob that names a
    folder drops the whole folder, and an include glob matches files only.
    A glob with a trailing / (*folders_only*) never matches a file.
    A glob that is not anchored also matches the last name of a path.
    """
    parts = rel_path.split("/")
    ends = range(1, len(parts) + 1) if folders else [len(parts)]
    names = ["/".join(parts[:end]) for end in ends if not (folders_only and end == len(parts))]
    return any(glob_re.match(name) or (not anchored and glob_re.match(name.rsplit("/", 1)[-1]))
               for name in names)


def _brace_end(glob: str, start: int) -> int:
    """Index of the ``}`` that closes the ``{`` at *start*, or -1."""
    depth, j = 0, start
    while j < len(glob):
        if glob[j] == "\\":
            j += 2
            continue
        if glob[j] == "[" and _class_end(glob, j) > 0:
            j = _class_end(glob, j) + 1  # A class is one unit.
            continue
        if glob[j] == "{":
            depth += 1
        elif glob[j] == "}":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return -1


def _split_alternatives(body: str) -> list:
    parts, depth, last, j = [], 0, 0, 0
    while j < len(body):
        ch = body[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "[" and _class_end(body, j) > 0:
            j = _class_end(body, j) + 1  # A comma in a class is a member.
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(body[last:j])
            last = j + 1
        j += 1
    return parts + [body[last:]]


def _glob_body(glob: str) -> str:
    out, i = [], 0
    while i < len(glob):
        if glob[i] == "\\" and i + 1 < len(glob):
            out.append(re.escape(glob[i + 1]))  # An escaped character is literal.
            i += 2
        elif glob.startswith("**/", i) and (i == 0 or glob[i - 1] == "/"):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            # Only a whole path part `**` crosses folders. Else it is `*` (probed with rg 15.2).
            whole = (i == 0 or glob[i - 1] == "/") and i + 2 == len(glob)
            out.append(".*" if whole else "[^/]*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        elif glob[i] == "[" and _class_end(glob, i) > 0:
            close = _class_end(glob, i)
            body = glob[i + 1:close]
            body = body.replace("\\", "\\\\")
            if body.startswith(("!", "^")):
                # A negated class stays in one path part. A "/" member could join a range.
                out.append("(?!/)[^" + body[1:] + "]")
            else:
                out.append("[" + body + "]")
            i = close + 1
        elif glob[i] == "{" and _brace_end(glob, i) > 0:
            close = _brace_end(glob, i)
            # ripgrep drops an empty choice: `a{b,}` is only `ab` (probed with rg 15.2).
            choices = [alt for alt in _split_alternatives(glob[i + 1:close]) if alt]
            out.append("(?:" + "|".join(_glob_body(alt) for alt in choices) + ")")
            i = close + 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return "".join(out)


def _is_regex_parse_failure(outcome: Any) -> bool:
    ok, _status, detail, _note = outcome
    return not ok and bool(_RG_REGEX_ERROR.search(str(detail)))


def _format_match_lines(lines: list[str], max_results: int) -> str:
    truncated = len(lines) > max_results
    text = "\n".join(lines[:max_results])
    if truncated:
        text += f"\n\n... (results truncated to {max_results} matches) ..."
    return text


def _text_encoding(head: bytes) -> Optional[str]:
    """The text encoding of a file that starts with *head*, as ripgrep reads it:
    UTF-16 with a byte order mark, else UTF-8 (BOM dropped). None for a binary
    file (a NUL byte and no UTF-16 mark)."""
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    return None if b"\x00" in head else "utf-8-sig"


def _open_search_text(file_path: str):
    """*file_path* open as text in the encoding of :func:`_text_encoding`."""
    with open(file_path, "rb") as f:
        encoding = _text_encoding(f.read(2)) or "utf-8-sig"
    return open(file_path, "r", encoding=encoding, errors="replace", newline="\n")


def _walk_searchable_files(root: str, state_dir: Optional[str] = None):
    """Yield text-file paths under ``root``, skipping vendor dirs and binaries."""
    from .sqlite_journal import is_database_name

    if os.path.isfile(root):
        if is_database_name(os.path.basename(root)) or _forbidden_tool_result(root, state_dir):
            return
        try:
            with open(root, "rb") as f:
                if _text_encoding(f.read(8000)):
                    yield root
        except Exception:
            pass
        return
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SEARCH_SKIP_DIRS]
        for name in files:
            file_path = os.path.join(current, name)
            if is_database_name(name) or _forbidden_tool_result(file_path, state_dir):
                continue
            try:
                with open(file_path, "rb") as f:
                    if not _text_encoding(f.read(8000)):
                        continue
            except Exception:
                continue
            yield file_path


# A carriage return in a Python regex: typed, or as an escape.
# Two backslashes are one escaped backslash, so they do not start an escape.
_CR_IN_QUERY = re.compile(r"\r|(?<!\\)(?:\\\\)*\\(?:r|x0[dD]|u000[dD]|U0000000[dD]|0?15|[xuU]\{0*[dD]\})")


def _file_match_lines(
    compiled: "re.Pattern[str]",
    file_path: str,
    rel_path: str,
    multiline: bool,
    keep_cr: bool = False,
) -> list[str]:
    """Return ``path:line: text`` rows for every match in one file."""
    rows: list[str] = []
    try:
        # Split on LF only, as ripgrep does, so a lone CR does not shift line numbers.
        # CRLF still reads as LF, so patterns match as before.
        with _open_search_text(file_path) as f:
            if not multiline:
                for line_num, line in enumerate(f, 1):
                    # Search the line without its terminator, as ripgrep does. A
                    # query that names a CR (*keep_cr*) searches the CR of a CRLF.
                    ends = line.endswith("\n")
                    if ends:
                        line = line[:-1]
                    shown = line[:-1] if ends and line.endswith("\r") else line
                    m = compiled.search(line if keep_cr else shown)
                    if m:
                        span = (min(m.start(), len(shown)), max(0, min(m.end(), len(shown)) - m.start()))
                        rows.append(f"{rel_path}:{line_num}: {_match_window(shown, compiled, span)}")
                return rows
            # A newline also matches a CRLF break, as with ripgrep. A query
            # that names a CR (*keep_cr*) reads the text as it is.
            text = f.read()
            if not keep_cr:
                text = text.replace("\r\n", "\n")
    except Exception:
        return []

    shown: set = set()
    for match in compiled.finditer(text):
        if match.start() == len(text) and (not text or text.endswith("\n")):
            break  # An empty match after the last newline is on no line.
        body = match.group(0)
        # A match that opens with newlines is shown on its first line of text.
        skipped = len(body) - len(body.lstrip("\n"))
        start = match.start() + (skipped if body[skipped:] else 0)
        line_num = text.count("\n", 0, start) + 1
        if line_num in shown:
            continue  # One row for each line, as ripgrep gives.
        shown.add(line_num)
        # Show the whole first line of the match, as ripgrep does.
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", start)
        whole = text[line_start:line_end if line_end >= 0 else len(text)]
        if keep_cr and line_end >= 0 and whole.endswith("\r"):
            whole = whole[:-1]  # The CR of a CRLF break. Other CRs are line text, as with ripgrep.
        # A multi-line pattern cannot match inside one line: give the window its place.
        span = (start - line_start, min(match.end(), line_start + len(whole)) - start)
        rows.append(f"{rel_path}:{line_num}: {_match_window(whole, compiled, span)}")
    return rows


def _count_matches(compiled: "re.Pattern[str]", file_path: str, multiline: bool, keep_cr: bool) -> int:
    """Count the matches in one file as ``rg --count-matches`` does: each
    match on a line, and no empty match directly after a match (Rust regex)."""
    try:
        with _open_search_text(file_path) as f:
            text = f.read()
    except Exception:
        return 0
    if not keep_cr:
        text = text.replace("\r\n", "\n")
    # No line follows the last newline, and an empty file has no line.
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    found = 0
    for part in ([text] if lines else []) if multiline else lines:
        last_end = -1
        for m in compiled.finditer(part):
            if m.start() == m.end() == last_end:
                continue
            if multiline and m.start() == len(part) and part.endswith("\n"):
                break  # An empty match after the last newline is on no line.
            found += 1
            last_end = m.end()
    return found


def _sum_ripgrep_counts(output: str) -> int:
    """Sum the counts in ``--count-matches`` output (``path:count`` per line)."""
    total = 0
    for line in output.splitlines():
        _path, _sep, count = line.rpartition(":")
        if count.strip().isdigit():
            total += int(count.strip())
    return total


def _command_failure_hint(command: str, exit_code: int, output: str) -> str:
    """One-line recovery hint for a genuinely failed command ("" when none)."""
    try:
        from .command_hints import command_failure_hint

        from .api.redaction import redact_key_shapes

        return redact_key_shapes(command_failure_hint(command, int(exit_code), output) or "")
    except Exception:
        return ""


def _recoverable_command_output(session: Any, output: str) -> tuple[str, dict]:
    """Cap foreground output inline while keeping the overflow recoverable.

    Returns ``(inline_output, recovery_fields)``. Beyond the inline cap the
    full (redacted) output is spilled through the same registry background jobs
    use, so the tail the pilot needs is a read_file away instead of being
    dropped on the floor. Takes ``session`` explicitly so duck-typed dispatch
    hosts without the spill mixin still work.
    """
    text = output if isinstance(output, str) else str(output or "")
    from .api.redaction import redact_key_shapes, redact_stored_output

    if len(text) <= _FOREGROUND_OUTPUT_CAP:
        return redact_key_shapes(text), {}

    from .command_jobs import _hidden_errors, spill_oversized_command_output

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    meta = spill_oversized_command_output(session, f"cmd-{digest}-stdout", text, redact_stored_output)
    spill_uri = meta.get("spill_uri") or ""
    # A session with no id has no URI, and read_file takes the path.
    saved_to = spill_uri or meta.get("spill_path") or ""
    recovery = {
        "output_chars": meta.get("output_chars", len(text)),
        "output_spilled": bool(saved_to),
    }
    total = len(text)
    text = redact_key_shapes(text)
    if len(text) <= 8192:  # A mask made it short: the head and the tail have it all.
        return text, {**recovery, **({"spill_uri": spill_uri} if spill_uri else {})}
    head = text[:4096]
    tail = _hidden_errors(text, 4096) + text[-4096:]
    if spill_uri:
        recovery["spill_uri"] = spill_uri
    if saved_to:
        capped = (
            f"{head}\n\n... (middle omitted; full {total:,} chars saved "
            f"to {saved_to} — read_file works on that {'URI' if spill_uri else 'path'}) ...\n\n{tail}"
        )
    else:
        capped = (
            f"{head}\n\n... (output truncated to head+tail of {total:,} chars) ...\n\n{tail}"
        )
    return capped, recovery


class ToolDispatchMixin:
    """Mixin holding per-tool `_do_*` handlers.

    The concrete class (ConversationalSession) supplies the state these
    methods read via `self` (self.config.repo, self._read_allowed_roots(),
    etc.). This mixin defines no __init__ and no instance state of its own.

    Handlers take ``PilotAction`` (attribute access: act.path, act.query, …).
    Duck-typed carriers with the same attributes remain runtime-compatible for
    gradual migration; wire JSON / tool schemas are unchanged.
    """

    def _internal_uri_context(self) -> InternalUriContext:
        live = []
        fn = getattr(self, "live_local_jobs", None)
        if callable(fn):
            try:
                live = list(fn() or [])
            except Exception:
                live = []
        return InternalUriContext(
            state_dir=getattr(self, "state_dir", None) or self.config.state_dir or "",
            repo=self.config.repo or None,
            session_id=getattr(self, "harness_session_id", None) or None,
            live_jobs=live,
            registered_job_ids=list(getattr(self, "_session_job_ids", []) or []),
        )

    def _open_text(self, target_path: str):
        """Text stream; a sealed file (spill or upload) is opened first."""
        from .seal import MAGIC, VERSION, is_envelope, read_file

        with open_regular_file(target_path) as f:
            head = f.read(len(MAGIC) + 1)
        # Text output can start with the magic; a sealed file also has the version byte.
        # The owner limits keys to this session and uploads, so any path is safe to open.
        sealed = is_envelope(head) and head[len(MAGIC):] == bytes([VERSION])
        if sealed:
            raw = io.BytesIO(read_file(target_path, owner=getattr(self, "harness_session_id", "") or ""))
            return io.TextIOWrapper(raw, encoding="utf-8", errors="replace")
        # A UTF-16 byte order mark selects UTF-16, as for search (_text_encoding).
        encoding = "utf-16" if head.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
        return open_regular_file(target_path, "r", encoding=encoding, errors="replace")

    def _read_ceiling(self, path: str) -> int:
        """Most characters of file text in one read.

        A result over the limit of the context budget keeps only a short preview.
        A cut here keeps the full amount and names the line to go on with.
        """
        budget = getattr(self, "context_budget_config", None)
        if budget is None:
            return _READ_FILE_BYTE_CEILING
        # Room for the header, the anchor and the notes around the text.
        room = 800 + len(path)
        # A result under the offload floor always stays whole.
        from .offload_policy import min_offload_chars

        limit = max(budget.resolve_threshold("read_file"), min_offload_chars())
        return int(min(_READ_FILE_BYTE_CEILING, max(limit - room, limit / 2, 1000)))

    def _do_read_file(self, act: PilotAction) -> tuple[bool, str, str]:
        if is_internal_uri(act.path):
            try:
                resource = resolve_internal_uri(
                    act.path,
                    self._internal_uri_context(),
                    start_line=getattr(act, "start_line", None),
                    limit=getattr(act, "limit", None),
                )
            except InternalUriError as exc:
                return False, "internal_uri_error", str(exc)
            if resource.is_directory:
                listing = resource.content or EMPTY_DIRECTORY
                return True, "success", (
                    "(path is a directory — listing contents; use list_dir next time)\n"
                    + listing
                )
            content = resource.content
            if len(content) > _READ_FILE_BYTE_CEILING:
                content = (
                    content[:_READ_FILE_BYTE_CEILING]
                    + "\n\n... (internal URI content truncated to 200KB) ..."
                )
            return True, "success", content

        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."
        target_path, refused = self._read_target(act.path)
        if refused is not None:
            return refused
        forbidden = _forbidden_tool_result(target_path, getattr(self, "state_dir", None))
        if forbidden is not None:
            return forbidden
        try:
            if not os.path.exists(target_path):
                raise FileNotFoundError(f"File not found: {act.path}")
            if os.path.isdir(target_path):
                # Auto-redirect: pilots often read_file a directory; return a
                # listing instead of a red IsADirectoryError so the turn is useful.
                ok, status, val = self._do_list_dir(act)
                if not ok:
                    return False, status, val if isinstance(val, str) else str(val)
                result_text = val[1] if isinstance(val, tuple) else str(val)
                return True, "success", (
                    "(path is a directory — listing contents; use list_dir next time)\n"
                    + result_text
                )

            start_line_raw = getattr(act, "start_line", None)
            limit_raw = getattr(act, "limit", None)
            
            start_line = None
            if start_line_raw is not None:
                try:
                    start_line = int(start_line_raw)
                except (TypeError, ValueError):
                    pass
            
            limit = None
            if limit_raw is not None:
                try:
                    limit = int(limit_raw)
                except (TypeError, ValueError):
                    pass
            if limit is not None and limit < 1:
                limit = None  # No line count: read to the end of the file.

            ranged = start_line is not None or limit is not None
            if ranged:
                keep_from = max(0, (start_line if start_line is not None else 1) - 1)
                keep_to = keep_from + limit if limit is not None else None
            else:
                keep_from, keep_to = 0, _READ_FILE_DEFAULT_WINDOW_LINES
            ceiling = self._read_ceiling(act.path)
            with self._open_text(target_path) as stream:
                window = _read_line_window(stream, keep_from, keep_to, ceiling)
            total_lines = window.total_lines

            oversized = (
                window.total_chars > _READ_FILE_LARGE_BYTE_TRIGGER
                or total_lines > _READ_FILE_LARGE_LINE_TRIGGER
            )
            s_idx, e_idx = _slice_bounds(start_line, limit, total_lines) if ranged else (
                0, min(total_lines, _READ_FILE_DEFAULT_WINDOW_LINES) if oversized else total_lines)
            text = window.text
            notes = ""
            whole_lines = True
            if len(text) > ceiling:
                # Cut after a whole line, so the line numbers say what is here.
                end = text.rfind("\n", 0, ceiling) + 1
                whole_lines = end > 0
                e_idx = s_idx + (text.count("\n", 0, end) if whole_lines else 1)
                text = text[:end or ceiling]
                notes = (
                    "\n\n... (file truncated to 200KB) ..." if ceiling == _READ_FILE_BYTE_CEILING
                    else f"\n\n... (one read gives at most {ceiling:,} characters) ..."
                )
                if not whole_lines:
                    notes += f"\n[line {s_idx + 1} is longer than one read; run_command can show the rest of it]"
            if not ranged and (oversized or notes):
                notes += (
                    f"\n\n[file is large ({total_lines} lines); "
                    "re-read with start_line and limit to see specific sections]"
                )
                if e_idx < total_lines:
                    notes += (
                        f"\n[truncated after line {e_idx}; "
                        f"continue with start_line={e_idx + 1}]"
                    )
            content = (_slice_header(s_idx + 1, e_idx, total_lines) if ranged else "") + text
            if whole_lines:
                from .hash_edit import annotate_read_content

                part = ranged or e_idx < total_lines
                content = annotate_read_content(
                    content,
                    total_lines=total_lines,
                    start_line=s_idx + 1 if part else None,
                    end_line=e_idx if part else None,
                    has_header=ranged,
                )
            # The notes are not file text, so they stay outside the anchor.
            return True, "success", content + notes
        except Exception as e:
            return False, "exception", str(e)

    def _do_view_image(self, act: PilotAction) -> tuple[bool, str, str]:
        from .desktop_browser import can_view_screenshot
        desktop_image = can_view_screenshot(getattr(self, "harness_session_id", ""), act.path)
        if not self.config.repo and not desktop_image:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."
        if desktop_image:
            target_path = act.path
        else:
            target_path, refused = self._read_target(act.path)
            if refused is not None:
                return refused
        try:
            if not os.path.exists(target_path):
                return False, "error", f"view_image: not an image file or not found: {act.path}"
            if os.path.isdir(target_path):
                return False, "error", f"view_image: not an image file or not found: {act.path}"

            ext = os.path.splitext(target_path)[1].lower()
            if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                return False, "error", f"view_image: not an image file or not found: {act.path}"
            from . import seal

            with open_regular_file(target_path) as fh:
                sealed_image = seal.is_envelope(fh.read(len(seal.MAGIC)))
            if sealed_image:
                # Later readers open any key this process holds: refuse here an
                # image that another encrypted session owns.
                seal.read_file(target_path, owner=getattr(self, "harness_session_id", "") or "")

            from .vision import session_supports_native_images, transcribe_images
            # Vision pilots get pixels on the next generate — never a weaker
            # sidecar paraphrase (e.g. gpt-5.6-luna must not go through qwen-vl).
            if session_supports_native_images(self):
                return True, "native_image", target_path
            if desktop_image:
                return False, "vision_unavailable", "This pilot cannot receive screenshot pixels. Use accessibility text from computer_use snapshot or choose a vision-capable pilot. Desktop screenshots are not sent to a separate vision provider."
            from .send_loop_phases import stoppable_request

            with stoppable_request(self):
                results = transcribe_images([target_path])
            if not results:
                return False, "error", "view_image failed: no transcription returned"
            r = results[0]
            if r.error:
                return False, "error", f"view_image failed: {r.error}"
            return True, "success", r.text
        except Exception as e:
            return False, "exception", str(e)

    def _do_list_dir(self, act: PilotAction) -> tuple[bool, str, Any]:
        uri_path = (act.path or "").strip()
        if is_internal_uri(uri_path):
            try:
                resource = resolve_internal_uri(uri_path, self._internal_uri_context())
            except InternalUriError as exc:
                return False, "internal_uri_error", str(exc)
            if not resource.is_directory:
                return False, "not_a_directory", f"Not a directory: {uri_path}"
            return True, "success", resource.content

        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."
        # Same read scope as read_file. Writes stay confined to config.repo.
        target_path, refused = self._read_target((act.path or "").strip())
        if refused is not None:
            return refused
        try:
            if not os.path.exists(target_path):
                raise FileNotFoundError(f"Directory not found: {act.path}")
            if not os.path.isdir(target_path):
                raise IsADirectoryError(f"Path is not a directory: {act.path}")
            entries = []
            skip_names = {".git", "node_modules", ".venv", ".codegraph"}
            for entry in os.scandir(target_path):
                if entry.name in skip_names:
                    continue
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                size = 0
                if not is_dir:
                    try:
                        size = entry.stat().st_size
                    except OSError:
                        size = 0
                entries.append({
                    "name": entry.name,
                    "is_dir": is_dir,
                    "size": size,
                })
            entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
            text_list = []
            for e in entries:
                suffix = "/" if e["is_dir"] else ""
                size_str = f" ({e['size']} bytes)" if not e["is_dir"] else ""
                text_list.append(f"{e['name']}{suffix}{size_str}")
            result_text = "\n".join(text_list) if text_list else EMPTY_DIRECTORY
            return True, "success", (len(entries), result_text)
        except Exception as e:
            return False, "exception", str(e)

    def _do_web_search(self, act: PilotAction) -> tuple[bool, str, str]:
        from .web_tools import web_search
        try:
            result_text = web_search(act.query)
            if result_text.startswith(_WEB_SEARCH_FAILURES):
                return False, "error", result_text
            return True, "success", result_text
        except Exception as e:
            return False, "exception", str(e)

    def _do_web_fetch(self, act: PilotAction) -> tuple[bool, str, str]:
        from .command_jobs import save_result_text
        from .web_tools import web_fetch

        def save(text: str) -> str:
            # The same call can give another page later, so the name has both.
            name = hashlib.sha256(f"{act.tool_call_id}\n{act.url}".encode("utf-8", "replace")).hexdigest()[:16]
            return next(filter(None, save_result_text(self, f"page-{name}", text, len(text))), "")

        try:
            result_text = web_fetch(act.url, save=save)
            if result_text.startswith(_WEB_FETCH_FAILURES):
                return False, "error", result_text
            return True, "success", result_text
        except Exception as e:
            return False, "exception", str(e)

    def _do_read_pdf(self, act: PilotAction) -> tuple[bool, str, str]:
        from .web_tools import read_pdf
        target = act.path or act.url
        is_remote = target.lower().startswith(("http://", "https://"))
        
        if not is_remote:
            if not self.config.repo:
                return False, "repo_not_open", "No workspace directory (config.repo) is open."
            target, refused = self._read_target(target)
            if refused is not None:
                return refused

        try:
            result_text = read_pdf(target)
            if result_text.startswith(_READ_PDF_FAILURES):
                return False, "error", result_text
            return True, "success", result_text
        except Exception as e:
            return False, "exception", str(e)

    def _do_search_codegraph(self, act: PilotAction) -> tuple[bool, str, Any]:
        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."

        # Route through the Puppetmaster CLI passthrough (`python -m puppetmaster
        # codegraph ...`) rather than a bare `codegraph` binary. The bare binary
        # runs under whatever Node is on PATH, whose ABI usually differs from the
        # Node that compiled better-sqlite3 -- so it silently drops to the WASM
        # SQLite fallback (5-10x slower) and prints a fix-it banner that lands in
        # the model's tool output as noise. The passthrough runs under the
        # interpreter driving the backend and auto-rebuilds the native binding,
        # giving clean, fast results.
        from .codegraph_inject import index_in_scope

        kind = str(act.arguments.get("kind") or "search").strip().lower()
        if not index_in_scope(self.config.repo):
            return True, "success", (kind, (
                "CodeGraph has no index for this workspace (the nearest index "
                "covers a parent directory, so its hits would come from other "
                "projects). Use search_files / read_file here instead."
            ))
        if kind == "context":
            subcommand = "context"
            cmd = _puppetmaster_cmd("codegraph", subcommand, "--", act.query)
        elif kind == "affected":
            # Cross-platform argv via _puppetmaster_cmd; query may be a single
            # path or whitespace-separated path list.
            files = [
                part for part in re.split(r"[\s,]+", (act.query or "").strip())
                if part
            ]
            if not files:
                return False, "invalid_arguments", "search_codegraph kind=affected requires one or more file paths in query"
            for item in files:
                target = item if os.path.isabs(item) else os.path.join(self.config.repo, item)
                forbidden = _forbidden_tool_result(target, getattr(self, "state_dir", None))
                if forbidden is not None:
                    return forbidden
            cmd = _puppetmaster_cmd("codegraph", "affected", "-q", "--", *files)
        else:
            subcommand = "query"
            cmd = _puppetmaster_cmd("codegraph", subcommand, "--", act.query)

        try:
            p = subprocess.run(
                cmd,
                cwd=self.config.repo,
                env=model_child_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                timeout=60,
            )
            from .privacy_paths import closed_check, drop_closed_codegraph

            output = _strip_ansi((p.stdout or "").strip())
            closed = closed_check(self.config.repo, getattr(self, "state_dir", None))
            if kind == "affected":  # One path on each line.
                output = "\n".join(line for line in output.splitlines() if not closed(line.strip()))
            else:
                output = drop_closed_codegraph(output, closed)
            if p.returncode != 0:
                if "no module named" in output.lower() or p.returncode == 127:
                    output = "CodeGraph is unavailable: the Puppetmaster CLI is not importable in this environment."
                else:
                    output = f"CodeGraph failed with exit code {p.returncode}: {output}"
            else:
                output = output[:6000]

            return True, "success", (kind, output)
        except FileNotFoundError:
            return False, "filenotfound", "CodeGraph is unavailable: Python interpreter not found."
        except Exception as e:
            return False, "exception", str(e)

    def _do_search_files(self, act: PilotAction) -> tuple[bool, str, Any]:
        """Content-search the repo, steering the pilot when nothing matches.

        ``path`` keeps its single-string meaning; a list, or a string naming
        several existing paths, searches all of them. A zero-match result
        carries at most one bounded hint explaining the near miss.
        """
        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."

        query = act.query
        if not query:
            return False, "invalid_arguments", "search_files requires a non-empty 'query'"

        from .search_hints import (
            resolve_search_paths,
            skipped_paths_note,
            zero_match_steering_hint,
        )

        requested = act.arguments.get("path")
        if not requested:
            requested = act.arguments.get("paths") or ""
        search_paths, skipped = resolve_search_paths(requested, self.config.repo)
        # Validate skipped paths too. A missing traversal path must not become
        # harmless merely because another requested path exists and was kept.
        for candidate in (*search_paths, *skipped):
            absolute, refused = self._read_target(candidate)
            if refused is not None:
                return refused
            forbidden = _forbidden_tool_result(absolute, getattr(self, "state_dir", None))
            if forbidden is not None:
                return forbidden

        max_results = _result_limit(act.arguments.get("max_results"))
        options = SearchOptions.parse(act.arguments)
        if options.context_lines:
            # Context rows count as result lines: keep room for each match's window.
            max_results *= 1 + 2 * options.context_lines
        ok, status, matches, regex_note = self._search_matching_lines(
            query, search_paths, max_results, options,
        )
        if not ok:
            return ok, status, matches
        if isinstance(matches, list):
            matches = self._drop_forbidden_search_hits(matches)

        note = "\n".join(part for part in (regex_note, skipped_paths_note(skipped)) if part)
        if matches:
            result_text = _format_match_lines(matches, max_results)
            return True, "success", f"{result_text}\n\n{note}" if note else result_text

        hint = zero_match_steering_hint(
            query, self._search_match_counter(query, search_paths, options.glob)
        )
        return True, "success", "\n".join(part for part in (note, hint) if part)

    def _absolute_repo_path(self, path: str) -> str:
        return tool_target_path(path, self.config.repo)

    def _read_target(self, requested: str) -> tuple[str, Optional[tuple]]:
        """Absolute target of a native read tool, and its refusal or None.

        Read tools read any existing path, except credential locations,
        Marionette and Puppetmaster state, desktop screenshots, and privacy
        patterns. Writes stay confined to the workspace.

        The read tools match the shell: no sandbox mode limits shell reads
        (os_sandbox.build_seatbelt_profile allows file-read*, bwrap mounts
        / read-only). If the sandbox ever limits reads, these tools must
        follow that policy.
        """
        target = tool_target_path(requested, self.config.repo)
        if not os.path.lexists(target):
            target = existing_respelling(requested, self.config.repo) or target
        state_dir = getattr(self, "state_dir", None) or getattr(self.config, "state_dir", None)
        if any(is_safe_path(target, root) for root in self._read_allowed_roots()):
            return target, _forbidden_tool_result(target, state_dir)
        if not os.path.lexists(target):
            return target, (False, "not_found", _missing_path_text(requested, target))
        state_dirs = [
            state_dir,
            os.environ.get("HARNESS_STATE_DIR"),
            os.path.expanduser("~/.pmharness"),
            os.path.expanduser("~/.puppetmaster"),
        ]
        protected = _protected_read_text(requested, target, state_dirs)
        if protected is not None:
            return target, (False, "forbidden", protected)
        forbidden = _forbidden_tool_result(target, state_dir)
        if forbidden is not None:
            return target, forbidden
        return target, None

    def _drop_forbidden_search_hits(self, matches: list) -> list:
        kept = []
        for line in matches:
            raw = str(line or "")
            path = raw.split(":", 1)[0] if ":" in raw else raw
            if _forbidden_tool_result(path, getattr(self, "state_dir", None)):
                continue
            kept.append(line)
        return kept

    def _append_forbidden_search_globs(self, cmd: list) -> None:
        from .privacy_paths import load_forbidden_patterns

        # --iglob: the privacy check matches a forbidden path without case.
        # It also matches each tail of a path, so `secrets/**` is also `**/secrets/**`.
        for pattern in load_forbidden_patterns(getattr(self, "state_dir", None)):
            cmd.extend(["--iglob", "!" + pattern])
            if "/" in pattern and not pattern.startswith(("**/", "/")):
                cmd.extend(["--iglob", "!**/" + pattern])

    def _search_matching_lines(
        self, query: str, paths: list[str], max_results: int,
        options: SearchOptions = SearchOptions(),
    ) -> tuple[bool, str, Any, str]:
        """Run the best available search engine; ripgrep first, Python fallback.

        Returns ``(ok, status, lines, note)``. An invalid regex is searched
        again as plain text in the same call, with ``note`` saying so: the
        model would otherwise spend a provider step to escape it.
        """
        import shutil

        rg_path = shutil.which("rg")
        if rg_path:
            outcome = self._ripgrep_matching_lines(rg_path, query, paths, options)
            if outcome is not None and _is_regex_parse_failure(outcome):
                fixed = self._ripgrep_matching_lines(rg_path, query, paths, options, fixed=True)
                if fixed is not None and fixed[0]:
                    notes = (_REGEX_FALLBACK_NOTE, fixed[3])
                    return (*fixed[:3], "\n".join(n for n in notes if n))
            if outcome is not None:
                return outcome
        try:
            re.compile(query)
        except re.error:
            return (*self._python_matching_lines(re.escape(query), paths, max_results, options),
                    _REGEX_FALLBACK_NOTE)
        return (*self._python_matching_lines(query, paths, max_results, options), "")

    def _searchable_paths(self, paths: list[str], glob: str) -> list[str]:
        """*paths* without the files that the Python engine does not search.

        ripgrep does not apply --glob to a file that a path names, and it
        searches such a file also when it is binary.
        """
        keeps = _glob_keeps(glob)
        return [p for p in paths if not self._is_repo_file(p)
                or (keeps(self._repo_rel(p)) and not self._is_binary_file(p))]

    def _ripgrep_matching_lines(
        self, rg_path: str, query: str, paths: list[str],
        options: SearchOptions = SearchOptions(), fixed: bool = False,
    ) -> Any:
        """Return ``(ok, status, lines, note)``, or None when ripgrep is unusable.

        Exit 2 with matches is a partial search (an unreadable folder, a broken
        link): the matches stay, and ``note`` names what ripgrep could not read.
        """
        kept = self._searchable_paths(paths, options.glob)
        if paths and not kept:
            return True, "success", [], ""
        paths = kept
        # --crlf: $ matches before a CRLF ending, as in the Python engine.
        # --no-config: a RIPGREP_CONFIG_PATH file of the user must not change
        # the output that the parser below reads.
        cmd = [rg_path, "--no-config", "--line-number", "--with-filename", "--no-heading", "--color=never",
               f"--max-columns={_SEARCH_LINE_CAP}", "--max-columns-preview"]
        # --crlf refuses a query that names a CR (probed with rg 15.2). Such a query reads the CR as it is.
        crlf = [] if _CR_IN_QUERY.search(query) else ["--crlf"]
        cmd += crlf
        flags, pattern = _rg_query(query, fixed)
        cmd += flags
        if options.case_insensitive:
            cmd.append("--ignore-case")
        if options.glob:
            cmd += _rg_glob_args(options.glob)
        if options.files_only:
            cmd.append("--files-with-matches")
        elif options.context_lines:
            cmd += ["--context", str(options.context_lines)]
        self._append_forbidden_search_globs(cmd)
        cmd += ["-e", pattern, "--"] + [p if p else "." for p in paths]
        try:
            p = subprocess.run(
                cmd,
                cwd=self.config.repo,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            return False, "exception", "ripgrep timed out after 20 seconds", ""
        except Exception:
            return None

        # Bytes, not text=True: universal newlines would split a row at a lone CR.
        stdout = (p.stdout or b"").decode("utf-8", "replace")
        stderr = (p.stderr or b"").decode("utf-8", "replace")
        # Split on newlines only: splitlines() also breaks a row at a form feed.
        rows = stdout.split("\n")
        # A path that names a binary file gives a notice, not a match (a folder
        # search skips such files). The Python engine skips them too.
        named = {p if p else "." for p in paths}
        # Cut one CR only: ripgrep ends each row with the line end of the file (one
        # CRLF, also added to a last line), and a CR before it is line text.
        rows = [row[:-1] if row.endswith("\r") else row for row in rows]
        lines = [_normalize_result_path(l) for l in rows if l.strip() and not _binary_notice_of(l, named)]
        problems = [l.strip() for l in stderr.splitlines() if l.strip()]
        # A negative code is a kill by a signal: the search did not finish.
        if p.returncode < 0 or p.returncode > 2 or (p.returncode == 2 and not lines):
            detail = "\n".join(problems) or stdout.strip()
            return False, "exception", f"ripgrep failed with code {p.returncode}: {detail}", ""
        if not options.files_only:
            lines = self._window_clipped_rows(lines, cmd[:1] + ["--no-config", "--json"] + crlf + flags
                                              + (["--ignore-case"] if options.case_insensitive else [])
                                              + ["-e", pattern, "--"])
        note = ""
        if p.returncode == 2:
            shown = "\n".join(problems[:5])
            more = f"\n(and {len(problems) - 5} more)" if len(problems) > 5 else ""
            note = f"(Search incomplete: ripgrep could not read some paths.)\n{shown}{more}"
        return True, "success", lines, note

    def _window_clipped_rows(self, lines: list[str], search: list[str]) -> list[str]:
        """Show the match on a line that ripgrep cut at the column cap.

        ripgrep keeps the first columns, so a match further in was not shown.
        *search* is the ripgrep command up to its paths. It runs again with
        --json on the files of the cut rows and gives the span of each match,
        so no second regex engine reads the query.
        """
        clipped: dict = {}
        files: set = set()
        for index, row in enumerate(lines):
            if not row.endswith(_RG_CLIP_MARK) or len(clipped) >= _MAX_WINDOWED_ROWS:
                continue
            # A path can hold ":<digits>:". Each split whose path is a file is a candidate.
            splits = [(row[:m.end()], row[:m.start()], int(m.group(1))) for m in _RG_LINE_NUMBER.finditer(row)]
            splits = [split for split in splits if self._is_repo_file(split[1])]
            if splits:
                clipped[index] = splits
                files.update(path for _head, path, _num in splits)
        if not clipped:
            return lines
        spans = self._rg_match_spans(search, sorted(files))
        out = list(lines)
        for index, splits in clipped.items():
            for head, path, line_num in splits:
                found = spans.get((path, line_num))
                if found:
                    line, at, width = found
                    out[index] = head + _match_window(line, None, (at, width))
                    break
        return out

    def _repo_rel(self, path: str) -> str:
        """*path* relative to the repository, with forward slashes."""
        # The path as given, against the root and then its real path. A link above
        # or at the root must not give a "../" path. A ".." after a linked folder
        # goes where the OS goes, so such a path uses the real folder only. The
        # last name is never resolved: a file that is a link keeps its own name.
        target = self._absolute_repo_path(path)
        root = self.config.repo
        dotdot = ".." in target.replace(os.sep, "/").split("/")
        if not dotdot:
            rel = os.path.relpath(target, root)
            if _inside(rel):
                return rel.replace(os.sep, "/")
        real_root = os.path.realpath(root)
        real_target = os.path.join(os.path.realpath(os.path.dirname(target)), os.path.basename(target))
        pairs = ((real_target, real_root),) if dotdot else ((target, real_root), (real_target, real_root))
        rels = [os.path.relpath(t, r) for t, r in pairs]
        return next((r for r in rels if _inside(r)), rels[0]).replace(os.sep, "/")

    def _is_binary_file(self, path: str) -> bool:
        """True for a file that the Python engine does not search."""
        try:
            with open(self._absolute_repo_path(path), "rb") as f:
                return not _text_encoding(f.read(8000))
        except Exception:
            return False

    def _is_repo_file(self, path: str) -> bool:
        try:
            return os.path.isfile(self._absolute_repo_path(path))
        except Exception:
            return False

    def _rg_match_spans(self, search: list[str], files: list[str]) -> dict:
        """``(path, line number) -> (line, start, width)``: the first match on
        each line of *files*, in characters of the line as ripgrep read it
        (a BOM dropped, UTF-16 decoded). Empty when ripgrep fails."""
        try:
            p = subprocess.run(search + files, cwd=self.config.repo, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=20)
        except Exception:
            return {}
        spans: dict = {}
        for raw_event in (p.stdout or b"").split(b"\n"):
            try:
                event = json.loads(raw_event)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("type") != "match":
                continue
            data = event.get("data") or {}
            path = _rg_json_text(data.get("path"))
            text = _rg_json_text(data.get("lines"), raw=True)
            if path is None or text is None or not isinstance(data.get("line_number"), int):
                continue
            path = _normalize_result_path(path + ":")[:-1]
            line_start = 0
            pieces = text.split(b"\n")
            if len(pieces) > 1 and not pieces[-1]:
                pieces.pop()  # The text ends with its newline: no line follows.
            for offset, line in enumerate(pieces):
                line_end = line_start + len(line)
                key = (path, data["line_number"] + offset)
                for sub in data.get("submatches") or []:
                    start, end = sub.get("start"), sub.get("end")
                    if key in spans or not isinstance(start, int) or not isinstance(end, int):
                        continue
                    # The line holds its text and its newline. An empty match holds no newline.
                    if line_start <= start <= line_end if start == end else start <= line_end and end > line_start:
                        at = max(start, line_start)
                        # --crlf: the CR of a CRLF break is not line text. A last CR with no newline is.
                        breaks = offset < len(pieces) - 1 or text.endswith(b"\n")
                        shown = line_end - 1 if breaks and line.endswith(b"\r") else line_end
                        spans[key] = (text[line_start:shown].decode("utf-8", "replace"),
                                      len(text[line_start:min(at, shown)].decode("utf-8", "replace")),
                                      len(text[min(at, shown):min(end, shown)].decode("utf-8", "replace")))
                line_start = line_end + 1
        return spans

    def _python_matching_lines(
        self, query: str, paths: list[str], max_results: int,
        options: SearchOptions = SearchOptions(),
    ) -> tuple[bool, str, Any]:
        """Fallback without ripgrep. Context lines are not shown here."""
        from .search_hints import is_multiline_query

        # A leading ! excludes, as ripgrep reads it.
        keeps = _glob_keeps(options.glob)

        multiline = is_multiline_query(query) or _regex_spans_lines(query)
        try:
            # ripgrep --multiline anchors ^ and $ at each line.
            flags = (re.IGNORECASE if options.case_insensitive else 0) | (re.MULTILINE if multiline else 0)
            compiled = re.compile(_python_regex(query), flags)
        except re.error as e:
            return False, "invalid_arguments", f"Invalid regex pattern: {e}"

        matches: list[str] = []
        for path in paths:
            for file_path in _walk_searchable_files(
                self._absolute_repo_path(path),
                getattr(self, "state_dir", None),
            ):
                rel_path = os.path.relpath(file_path, self.config.repo).replace(os.sep, "/")
                if options.glob and not keeps(self._repo_rel(file_path)):
                    continue
                rows = _file_match_lines(compiled, file_path, rel_path, multiline,
                                         bool(_CR_IN_QUERY.search(query)))
                if options.files_only:
                    rows = rows[:1] and [rel_path]
                matches.extend(rows)
                if len(matches) > max_results:
                    return True, "success", matches
        return True, "success", matches

    def _search_match_counter(self, query: str, paths: list[str], glob: str = ""):
        """Bounded ``probe(kind) -> count`` used only for zero-match steering.

        ``glob`` is the file filter of the search: a hint must not count files
        that the search did not read.
        """
        import shutil

        rg_path = shutil.which("rg")
        if rg_path:
            return lambda kind: self._ripgrep_probe_count(rg_path, query, paths, kind, glob)
        return lambda kind: self._python_probe_count(query, paths, kind, glob)

    def _ripgrep_probe_count(
        self, rg_path: str, query: str, paths: list[str], kind: str, glob: str = ""
    ) -> int:
        from .search_hints import (
            PROBE_CASE_INSENSITIVE,
            PROBE_HIDDEN,
            PROBE_LITERAL,
        )

        kept = self._searchable_paths(paths, glob)
        if paths and not kept:
            return 0
        paths = kept
        # Same --crlf and query form as the main search, so a probe counts
        # what the main search would find with the one changed option.
        cmd = [rg_path, "--no-config", "--count-matches", "--no-heading", "--color=never"]
        cmd += [] if _CR_IN_QUERY.search(query) else ["--crlf"]
        if kind == PROBE_CASE_INSENSITIVE:
            cmd.append("-i")
        elif kind == PROBE_HIDDEN:
            cmd += ["--hidden", "--no-ignore"]
        elif kind != PROBE_LITERAL:
            return 0
        if glob:
            cmd += _rg_glob_args(glob)
        if kind == PROBE_HIDDEN:
            # .git is hidden but is never what the pilot meant to search. The last glob wins.
            cmd.append("--glob=!.git")
        self._append_forbidden_search_globs(cmd)
        tail = ["--"] + [p if p else "." for p in paths]

        def with_query(fixed: bool) -> list:
            flags, pattern = _rg_query(query, fixed)
            return cmd + flags + ["-e", pattern] + tail

        def run(argv: list) -> Any:
            return subprocess.run(
                argv,
                cwd=self.config.repo,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                timeout=10,
            )

        literal = kind == PROBE_LITERAL
        p = run(with_query(literal))
        if p.returncode == 2 and not p.stdout and not literal:
            # The main search ran an invalid regex as plain text: the probe does too.
            p = run(with_query(True))
        return _sum_ripgrep_counts(p.stdout or "")

    def _python_probe_count(self, query: str, paths: list[str], kind: str, glob: str = "") -> int:
        from .search_hints import PROBE_CASE_INSENSITIVE, PROBE_LITERAL, is_multiline_query

        keeps = _glob_keeps(glob)

        multiline = is_multiline_query(query) or _regex_spans_lines(query)
        if kind == PROBE_CASE_INSENSITIVE:
            # The flags of the search: ^ and $ at each line in multi-line mode.
            flags = re.IGNORECASE | (re.MULTILINE if multiline else 0)
            try:
                compiled = re.compile(_python_regex(query), flags)
            except re.error:
                compiled = re.compile(re.escape(query), flags)
        elif kind == PROBE_LITERAL:
            compiled = re.compile(re.escape(query))
        else:
            # The Python engine never excludes hidden files, so a "hidden
            # files were skipped" hint would be a false positive here.
            return 0

        found = 0
        for path in paths:
            for file_path in _walk_searchable_files(
                self._absolute_repo_path(path),
                getattr(self, "state_dir", None),
            ):
                if glob and not keeps(self._repo_rel(file_path)):
                    continue
                found += _count_matches(compiled, file_path, multiline, bool(_CR_IN_QUERY.search(query)))
                if found >= _PROBE_MATCH_CAP:
                    return found
        return found

    def _do_lsp(self, act: PilotAction) -> tuple[bool, str, str]:
        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."
        args = act.arguments or {}
        language = args.get("language") or "auto"
        mode = str(args.get("mode") or "diagnostics").strip().lower()
        symbol = str(args.get("symbol") or "").strip()
        timeout_ms = args.get("timeout_ms")
        root_arg = args.get("root") or ""
        root_path = tool_target_path(root_arg, self.config.repo)
        # LSP root stays repo-confined; do not climb to git toplevel like read_file.
        if not is_safe_path(root_path, self.config.repo):
            return False, "path_traversal", (
                f"Outside the workspace: lsp root {root_arg!r} is not inside "
                f"{self.config.repo!r}. lsp runs only inside the workspace."
            )

        if mode == "references" and not symbol:
            return False, "invalid_arguments", "lsp references mode requires a 'symbol'"

        try:
            from .lsp_code_intelligence import discover_lsp_tools, get_lsp_report

            tools = discover_lsp_tools(root=root_path)
            text = get_lsp_report(
                language=language,
                mode=mode,
                root=root_path,
                timeout_ms=timeout_ms,
                tools=tools,
                symbol=symbol or None,
                state_dir=getattr(self, "state_dir", None),
                repo=self.config.repo,
                cancel_event=getattr(self, "_cancel", None),
            )
            return True, "success", text
        except Exception as e:
            return False, "exception", str(e)

    def _do_search_state(self, act: PilotAction) -> tuple[bool, str, str]:
        from .internal_uri import search_internal_uris

        args = act.arguments or {}
        query = (act.query or args.get("query") or "").strip()
        if not query:
            return False, "invalid_arguments", "search_state requires a 'query'"
        scheme = args.get("scheme") or None
        max_results = args.get("max_results", 50)
        try:
            text = search_internal_uris(
                query,
                self._internal_uri_context(),
                scheme=scheme,
                max_results=max_results,
            )
            return True, "success", text
        except Exception as e:
            return False, "exception", str(e)

    def _do_search_archive(self, act: PilotAction) -> tuple[bool, str, str]:
        from .chat_archive import format_search_hits, search_archive

        args = act.arguments or {}
        query = (act.query or args.get("query") or "").strip()
        if not query:
            return False, "invalid_arguments", "search_archive requires a 'query'"
        source = str(args.get("source") or "").strip()
        max_results = args.get("max_results", 20)
        try:
            hits = search_archive(
                getattr(self, "state_dir", None) or getattr(self.config, "state_dir", "") or "",
                query,
                limit=max_results,
                source=source,
            )
            return True, "success", format_search_hits(hits)
        except Exception as e:
            return False, "exception", str(e)

    def _do_read_archived_chat(self, act: PilotAction) -> tuple[bool, str, str]:
        from .chat_archive import format_archived_chat, read_archived_chat

        args = act.arguments or {}
        chat_id = (act.path or args.get("chat_id") or "").strip()
        if not chat_id:
            return False, "invalid_arguments", "read_archived_chat requires a 'chat_id'"
        try:
            max_messages = int(args.get("max_messages") or 200)
        except (TypeError, ValueError):
            max_messages = 200
        try:
            payload = read_archived_chat(
                getattr(self, "state_dir", None) or getattr(self.config, "state_dir", "") or "",
                chat_id,
                max_messages=max_messages,
            )
            if payload is None:
                return False, "not_found", "Archived chat not found."
            return True, "success", format_archived_chat(payload)
        except Exception as e:
            return False, "exception", str(e)

    def _get_scratch_store(self):
        store = getattr(self, "_scratch_store", None)
        if store is not None:
            return store
        from .session_scratch import SessionScratchStore

        state_dir = getattr(self, "state_dir", None) or getattr(self.config, "state_dir", "") or ""
        store = SessionScratchStore(state_dir, lambda: getattr(self, "harness_session_id", "") or "")
        self._scratch_store = store
        return store

    def _do_store_scratch(self, act: PilotAction) -> tuple[bool, str, str]:
        from .session_scratch import ScratchStoreCorrupt, ScratchStoreError

        args = act.arguments or {}
        key = (act.path or args.get("key") or "").strip()
        value = act.content if act.content not in (None, "") else args.get("value")
        if not key:
            return False, "invalid_arguments", "store_scratch requires a non-empty 'key'"
        if value is None or str(value) == "":
            return False, "invalid_arguments", "store_scratch requires a non-empty 'value'"
        try:
            self._get_scratch_store().set(key, str(value))
            return True, "success", f"stored scratch key={key!r} ({len(str(value))} chars)"
        except ScratchStoreCorrupt as exc:
            return (
                False,
                "corrupt_store",
                f"{exc}; call clear_scratch (no key) to quarantine and reset",
            )
        except ScratchStoreError as exc:
            return False, "cap_exceeded", str(exc)
        except Exception as exc:
            return False, "exception", str(exc)

    def _do_load_scratch(self, act: PilotAction) -> tuple[bool, str, str]:
        from .session_scratch import ScratchStoreCorrupt

        args = act.arguments or {}
        key = (act.path or args.get("key") or "").strip()
        if not key:
            return False, "invalid_arguments", "load_scratch requires a non-empty 'key'"
        try:
            value = self._get_scratch_store().get(key)
            if value is None:
                return False, "not_found", f"scratch key not found: {key!r}"
            return True, "success", value
        except ScratchStoreCorrupt as exc:
            return (
                False,
                "corrupt_store",
                f"{exc}; call clear_scratch (no key) to quarantine and reset",
            )
        except Exception as exc:
            return False, "exception", str(exc)

    def _do_list_scratch(self, act: PilotAction) -> tuple[bool, str, str]:
        from .session_scratch import ScratchStoreCorrupt

        try:
            rows = self._get_scratch_store().list()
            if not rows:
                return True, "success", "(scratch empty)"
            lines = [f"{key}\t{n} chars" for key, n in rows]
            return True, "success", "\n".join(lines)
        except ScratchStoreCorrupt as exc:
            return (
                False,
                "corrupt_store",
                f"{exc}; call clear_scratch (no key) to quarantine and reset",
            )
        except Exception as exc:
            return False, "exception", str(exc)

    def _todo_session_id(self) -> str:
        return str(getattr(self, "harness_session_id", "") or "").strip()

    def _get_todo_store(self):
        store = getattr(self, "_todo_store", None)
        if store is not None:
            return store
        from .todo import SessionTodoStore

        state_dir = getattr(self, "state_dir", None) or getattr(self.config, "state_dir", "") or ""
        store = SessionTodoStore(state_dir)
        self._todo_store = store
        return store

    def reload_session_todos(self) -> None:
        """Load todos for the bound conversation; empty until a session id exists."""
        sid = self._todo_session_id()
        store = self._get_todo_store()
        self._todo_phases = store.load(session_id=sid) if sid else []

    def todo_snapshot(self) -> dict:
        from .todo import snapshot_payload

        phases = getattr(self, "_todo_phases", None) or []
        return snapshot_payload(phases)

    def apply_todo_landing(self, objective: str, files=None):
        """Best-effort: complete one open todo that uniquely matches a landing."""
        from .todo import apply_successful_landing, snapshot_payload

        descriptions = []
        if objective:
            descriptions.append(str(objective))
        for path in files or []:
            text = str(path or "").strip()
            if text:
                descriptions.append(text)
        if not descriptions:
            return None
        try:
            sid = self._todo_session_id()
            store = self._get_todo_store()
            current = store.load(session_id=sid) if sid else []
            if not current:
                current = getattr(self, "_todo_phases", None) or []
            nxt, hit = apply_successful_landing(current, descriptions)
            if not hit:
                return None
            self._todo_phases = nxt
            store.save(nxt, session_id=sid)
            return snapshot_payload(nxt, "done")
        except Exception:
            return None

    def link_todo_session(self, task: str, session_id: str, name: str):
        """Link a plan step to a nested session. Returns the new snapshot or None."""
        from .todo import link_task_session, snapshot_payload

        sid = self._todo_session_id()
        store = self._get_todo_store()
        current = getattr(self, "_todo_phases", None)
        if current is None:
            current = store.load(session_id=sid) if sid else []
        if link_task_session(current, task, session_id, name) is None:
            return None
        self._todo_phases = current
        if sid:
            store.save(current, session_id=sid)
        return snapshot_payload(current, "link")

    def apply_todo_verification(self, command: str, exit_code=0, status="ok"):
        """Best-effort: complete one open validate gate after a passing verify command."""
        from .todo import (
            apply_successful_verification,
            should_fold_todo_verification,
            snapshot_payload,
        )

        if not should_fold_todo_verification(command, exit_code, status):
            return None
        try:
            sid = self._todo_session_id()
            store = self._get_todo_store()
            current = store.load(session_id=sid) if sid else []
            if not current:
                current = getattr(self, "_todo_phases", None) or []
            nxt, hit = apply_successful_verification(current, [str(command or "")])
            if not hit:
                return None
            self._todo_phases = nxt
            store.save(nxt, session_id=sid)
            return snapshot_payload(nxt, "done")
        except Exception:
            return None

    def _do_todo(self, act: PilotAction) -> tuple[bool, str, Any]:
        from .todo import apply_todo_op, format_todo_tree, snapshot_payload

        store = self._get_todo_store()
        current = getattr(self, "_todo_phases", None)
        if current is None:
            current = store.load(session_id=self._todo_session_id())
            self._todo_phases = current
        phases, errors, op = apply_todo_op(current, act.arguments or {})
        if errors:
            return False, "invalid_arguments", "; ".join(errors)
        self._todo_phases = phases
        try:
            store.save(phases, session_id=self._todo_session_id())
        except Exception as exc:
            return False, "exception", str(exc)
        tree = format_todo_tree(phases)
        payload = snapshot_payload(phases, op)
        return True, "success", (tree, payload)

    def handle_todo_slash(self, raw: str, workspace_root: str = "") -> dict:
        from .todo import handle_todo_slash_command

        store = self._get_todo_store()
        current = getattr(self, "_todo_phases", None)
        if current is None:
            current = store.load(session_id=self._todo_session_id())
            self._todo_phases = current
        result = handle_todo_slash_command(raw, current, workspace_root)
        if result.ok and result.mutated:
            self._todo_phases = result.phases
            store.save(result.phases, session_id=self._todo_session_id())
        return result.public_dict()

    def _do_clear_scratch(self, act: PilotAction) -> tuple[bool, str, str]:
        from .session_scratch import ScratchStoreCorrupt, ScratchStoreError

        args = act.arguments or {}
        key = (act.path or args.get("key") or "").strip()
        try:
            store = self._get_scratch_store()
            if key:
                ok = store.delete(key)
                if not ok:
                    return False, "not_found", f"scratch key not found: {key!r}"
                return True, "success", f"cleared scratch key={key!r}"
            n = store.clear()
            if store.last_quarantine_path:
                return (
                    True,
                    "success",
                    f"cleared corrupt scratch store; quarantined "
                    f"{store.last_quarantine_path}",
                )
            return True, "success", f"cleared {n} scratch key(s)"
        except ScratchStoreCorrupt as exc:
            return False, "corrupt_store", str(exc)
        except ScratchStoreError as exc:
            return False, "exception", str(exc)
        except Exception as exc:
            return False, "exception", str(exc)

    def _do_bind_kernel(self, act: PilotAction) -> tuple[bool, str, Any]:
        from .session_repl import SessionReplError, bind_spill, bind_text

        args = act.arguments or {}
        name = (act.path or args.get("name") or "").strip()
        if not name:
            return False, "invalid_arguments", "bind_kernel requires a non-empty 'name'"
        spill_uri = (args.get("spill_uri") or args.get("uri") or "").strip()
        text = act.content if act.content not in (None, "") else args.get("text")
        try:
            if spill_uri:
                bound = bind_spill(self, name, spill_uri)
                return True, "success", f"bound spill into kernel as {bound!r}"
            if text is None or str(text) == "":
                return False, "invalid_arguments", "bind_kernel requires text or spill_uri"
            bound = bind_text(self, name, str(text))
            return True, "success", f"bound {len(str(text))} chars into kernel as {bound!r}"
        except SessionReplError as exc:
            return False, "error", str(exc)

    def _do_show_kernel(self, act: PilotAction) -> tuple[bool, str, str]:
        from .session_repl import SessionReplError, list_bindings, serialize_bindings

        args = act.arguments or {}
        raw = act.path or args.get("names") or args.get("name") or ""
        raw = ",".join(map(str, raw)) if isinstance(raw, list) else str(raw).strip()
        names = [n.strip() for n in raw.split(",") if n.strip()] if raw else None
        try:
            bound = [row["name"] for row in list_bindings(self)]
            missing = [n for n in names or [] if n not in bound]
            if not bound or not missing:
                return True, "success", serialize_bindings(self, names)
            note = f"no kernel binding named {', '.join(missing)}; bindings: {', '.join(bound)}"
            if len(missing) == len(names):
                return False, "not_found", note
            return True, "success", f"{serialize_bindings(self, names)}\n\n({note})"
        except SessionReplError as exc:
            return False, "error", str(exc)

    def _do_list_kernel(self, act: PilotAction) -> tuple[bool, str, str]:
        from .session_repl import list_bindings

        rows = list_bindings(self)
        if not rows:
            return True, "success", "(kernel bindings empty)"
        lines = [
            f"- {row['name']}: kind={row.get('kind')} chars~{row.get('char_estimate')}"
            for row in rows
        ]
        return True, "success", "\n".join(lines)

    def _do_clear_kernel(self, act: PilotAction) -> tuple[bool, str, str]:
        from .session_repl import SessionReplError, clear_bindings

        args = act.arguments or {}
        name = (act.path or args.get("name") or "").strip()
        try:
            n = clear_bindings(self, name)
            if name:
                return True, "success", f"cleared kernel binding {name!r}"
            return True, "success", f"cleared {n} kernel binding(s)"
        except SessionReplError as exc:
            return False, "error", str(exc)

    def _compaction_generation(self) -> int:
        try:
            fields = {}
            getter = getattr(self, "_history_compaction_fields", None)
            if callable(getter):
                fields = getter() or {}
            else:
                from .history_compaction_journal import history_compaction_payload
                fields = history_compaction_payload(
                    getattr(self, "state_dir", "") or "",
                    getattr(self, "harness_session_id", None) or "default",
                )
            return int(fields.get("history_compactions") or 0)
        except Exception:
            return 0

    def _do_peek_history(self, act: PilotAction) -> tuple[bool, str, str]:
        from .context_budget import truncate_bytes
        from .sessions import load_transcript

        args = act.arguments or {}
        try:
            offset = int(
                args.get("offset")
                if args.get("offset") is not None
                else (act.start_line if act.start_line is not None else 0)
            )
        except (TypeError, ValueError):
            offset = 0
        offset = max(0, offset)
        try:
            limit = int(
                args.get("limit")
                if args.get("limit") is not None
                else (act.limit if act.limit is not None else 10)
            )
        except (TypeError, ValueError):
            limit = 10
        limit = max(1, min(20, limit))
        role_filter = str(args.get("role") or "").strip().lower()
        expected_raw = args.get("expected_generation")
        expected_generation = None
        if expected_raw is not None and expected_raw != "":
            try:
                expected_generation = int(expected_raw)
            except (TypeError, ValueError):
                return False, "invalid_arguments", "expected_generation must be an integer"
            # Optional JSON integers often arrive as 0. That is "unset", not
            # a claim that history_compactions is still zero after compact.
            if expected_generation == 0:
                expected_generation = None

        generation = self._compaction_generation()
        if expected_generation is not None and expected_generation != generation:
            return False, "stale_generation", (
                f"stale: expected_generation={expected_generation} "
                f"current compaction_generation={generation}"
            )

        # Load both the on-disk transcript and the live export; pick one below.
        # Unattached sessions often have an empty harness_session_id; transcripts
        # are still persisted under "default" in that case.
        sid = (getattr(self, "harness_session_id", None) or "").strip() or "default"
        state_dir = getattr(self, "state_dir", None) or getattr(self.config, "state_dir", "") or ""
        disk_messages: list = []
        try:
            data = load_transcript(state_dir, sid)
            if isinstance(data, dict):
                disk_messages = list(data.get("history") or [])
            elif isinstance(data, list):
                disk_messages = list(data)
        except Exception:
            disk_messages = []
        live_messages: list = []
        try:
            export = getattr(self, "export_transcript_data", None)
            if callable(export):
                data = export()
                if isinstance(data, dict):
                    live_messages = list(data.get("history") or [])
            if not live_messages:
                history = list(getattr(self, "_history", []) or [])
                live_messages = [
                    m for m in history
                    if isinstance(m, dict) and m.get("role") != "system"
                ]
        except Exception:
            live_messages = []
        # Loading the transcript first resolves pending archive publication.
        # Page the archive through its owner rather than materializing it.
        from .compaction_archive import load_compaction_archive_page
        try:
            archive_page, archive_total = load_compaction_archive_page(
                state_dir, sid, offset=offset, limit=limit, role=role_filter,
            )
        except (OSError, ValueError):
            return False, "archive_unavailable", "Compaction archive unavailable or corrupt"
        from .conversation import _is_stub_tool_result

        # The calls of this step have no result yet. Their stubs are no history.
        open_calls = getattr(self, "_tool_call_starts", None) or {}

        def settled(rows: list) -> list:
            return [m for m in rows if isinstance(m, dict) and not (
                m.get("role") == "tool" and str(m.get("tool_call_id") or "") in open_calls
                and _is_stub_tool_result(m)
            )]

        live_messages, disk_messages = settled(live_messages), settled(disk_messages)
        # The file is behind the session by a step, so it wins only with more rows.
        use_live = live_messages and (archive_total or len(live_messages) >= len(disk_messages))
        residual = [m for m in (live_messages if use_live else disk_messages) if (
            not role_filter or str(m.get("role") or "").lower() == role_filter
        )]
        slice_msgs = archive_page
        if offset + len(slice_msgs) >= archive_total:
            residual_offset = max(0, offset - archive_total)
            slice_msgs += residual[residual_offset:residual_offset + limit - len(slice_msgs)]
        total = archive_total + len(residual)

        # Cap returned chars (~8 KiB).
        max_chars = 8 * 1024
        lines = [
            f"compaction_generation={generation}",
            f"offset={offset} limit={limit} returned={len(slice_msgs)} total={total}",
        ]
        for i, msg in enumerate(slice_msgs):
            role = str(msg.get("role") or "?")
            content = msg.get("content")
            if isinstance(content, list):
                parts = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        parts.append(str(block.get("text") or ""))
                    elif isinstance(block, str):
                        parts.append(block)
                content = " ".join(parts)
            text = str(content or "")
            lines.append(f"[{offset + i}] {role}: {text}")
        body = "\n".join(lines)
        if len(body) > max_chars:
            head = max(256, max_chars // 2)
            tail = max(256, max_chars - head - 48)
            body = (
                truncate_bytes(body, head)
                + "\n... [middle omitted; peek_history head+tail] ...\n"
                + body[-tail:]
            )
        return True, "success", body

    def _peek_live_local_artifact(self, uri: str) -> str | None:
        """Resolve artifact://local-* from the live in-memory job table.

        Sidecar visibility filters can hide just-finished terminal locals when
        session/cwd stamps are empty; the live table is authoritative for this
        process and matches the URIs the delivery receipt lists for known handles.
        """
        import json

        if not uri.startswith("artifact://"):
            return None
        path = uri[len("artifact://"):].strip("/")
        parts = path.split("/")
        if len(parts) not in (2, 3):
            return None
        job_id, artifact_id = parts[0], parts[1]
        if not job_id.startswith("local-"):
            return None
        live = getattr(self, "_local_jobs", None) or {}
        job = live.get(job_id)
        if not isinstance(job, dict):
            return None
        artifacts = job.get("artifacts") or []
        if not isinstance(artifacts, list):
            return None
        from .internal_uri import _stringify, without_secret_fields
        from .local_job_artifacts import finding_artifact_id

        found = [
            artifact for index, artifact in enumerate(artifacts) if isinstance(artifact, dict)
            and (str(artifact.get("id") or "").strip() or finding_artifact_id(job_id, index)) == artifact_id
        ]
        if len(found) != 1:
            return None  # None, or two with one id: the stored job tells them apart.
        data = without_secret_fields(found[0])
        data["id"] = artifact_id
        data["job_id"] = job_id
        if len(parts) >= 3:
            return _stringify(data[parts[2]]) if parts[2] in data else None
        return json.dumps(data, indent=2, ensure_ascii=False, default=str)

    def _do_peek_artifact(self, act: PilotAction) -> tuple[bool, str, str]:
        from .context_budget import truncate_bytes
        from .internal_uri import InternalUriError, resolve_internal_uri

        args = act.arguments or {}
        uri = (act.path or act.url or args.get("uri") or args.get("path") or "").strip()
        job_id = str(args.get("job_id") or "").strip()
        artifact_id = str(args.get("artifact_id") or "").strip()
        if not uri:
            if job_id and artifact_id:
                uri = f"artifact://{job_id}/{artifact_id}"
            else:
                return False, "invalid_arguments", (
                    "peek_artifact requires artifact:// uri or job_id+artifact_id"
                )
        if not uri.startswith("artifact://"):
            if "://" not in uri:
                uri = f"artifact://{uri.lstrip('/')}"
            else:
                return False, "invalid_arguments", "peek_artifact only accepts artifact:// URIs"

        try:
            max_bytes = int(args.get("max_bytes") if args.get("max_bytes") is not None else 8192)
        except (TypeError, ValueError, OverflowError):
            max_bytes = 8192
        # Clamp: 256..64 KiB (default 8 KiB).
        max_bytes = max(256, min(64 * 1024, max_bytes))

        content = self._peek_live_local_artifact(uri)
        if content is None:
            try:
                resource = resolve_internal_uri(uri, self._internal_uri_context())
            except InternalUriError as exc:
                return False, "internal_uri_error", str(exc)
            except Exception as exc:
                return False, "exception", str(exc)
            content = resource.content if resource is not None else ""
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = str(content)
        truncated = False
        encoded_len = len(content.encode("utf-8"))
        if encoded_len > max_bytes:
            omitted = "\n... [middle omitted; peek_artifact head+tail] ...\n"
            head = max_bytes // 2
            tail = max_bytes - head - len(omitted)
            content = (
                truncate_bytes(content, head) + omitted
                + content.encode("utf-8")[-tail:].decode("utf-8", errors="ignore")
            )
            truncated = True
        header = f"uri={uri} bytes={encoded_len} max_bytes={max_bytes}"
        if truncated:
            header += " truncated=true"
        return True, "success", f"{header}\n{content}"

    def _iter_job_artifact_dicts(self, job_id: str):
        live = getattr(self, "_local_jobs", None) or {}
        job = live.get(job_id)
        if isinstance(job, dict):
            artifacts = job.get("artifacts") or []
            if isinstance(artifacts, list):
                for artifact in artifacts:
                    if isinstance(artifact, dict):
                        yield artifact
                return
        try:
            ctx = self._internal_uri_context()
            store = ctx.store()
            if store is None:
                return
            listed = store.list_artifacts(job_id)
        except Exception:
            return
        from pmharness.bridge import _compact_artifact

        for art in listed or []:
            if isinstance(art, dict):
                yield art
                continue
            # A Puppetmaster artifact keeps its text in payload (claim, why,
            # mitigation...) and its file:line refs in evidence; it has no
            # headline/body attribute. Reduce it the way swarm results do.
            compact = _compact_artifact(art)
            payload = getattr(art, "payload", None) or {}
            extra = [str(payload[key]).strip() for key in ("why", "mitigation", "decision", "risk")
                     if isinstance(payload.get(key), str) and payload[key].strip()
                     and payload[key].strip() not in compact["body"]]
            refs = [str(ref) for ref in (getattr(art, "evidence", None) or []) if str(ref).strip()]
            if refs:
                extra.append("Evidence: " + ", ".join(refs))
            yield {
                "id": getattr(art, "id", "") or "",
                "type": str(getattr(getattr(art, "type", ""), "value", getattr(art, "type", "")) or ""),
                "headline": "",
                "body": "\n".join([compact["body"], *extra]).strip(),
            }

    def _do_job_findings(self, act: PilotAction) -> tuple[bool, str, str]:
        from .context_budget import truncate_bytes

        args = act.arguments if isinstance(act.arguments, dict) else {}
        job_id = str(args.get("job_id") or act.path or act.goal or "").strip()
        if not job_id:
            return False, "invalid_arguments", "job_findings requires job_id"
        try:
            max_bytes = int(args.get("max_bytes") if args.get("max_bytes") is not None else 32768)
        except (TypeError, ValueError, OverflowError):
            max_bytes = 32768
        max_bytes = max(1024, min(64 * 1024, max_bytes))
        wanted = {"finding", "risk", "decision", "bug"}
        blocks: list[str] = []
        counted = 0
        for artifact in self._iter_job_artifact_dicts(job_id):
            kind = str(artifact.get("type") or "").strip().lower()
            if kind not in wanted:
                continue
            counted += 1
            aid = str(artifact.get("id") or "").strip() or f"{job_id}:{counted}"
            headline = str(artifact.get("headline") or artifact.get("title") or "")
            body = str(artifact.get("body") or artifact.get("content") or artifact.get("text") or "")
            blocks.append(f"## {kind.upper()} {aid}\n{headline}\n{body}".rstrip())
        live = getattr(self, "_local_jobs", None) or {}
        job = live.get(job_id) if isinstance(live, dict) else None
        status = ""
        if isinstance(job, dict):
            status = str(job.get("status") or "")
        else:
            try:
                pm_job = self._internal_uri_context().store().get_job(job_id)
                status = str(getattr(pm_job.status, "value", pm_job.status) or "")
            except Exception:
                status = ""  # Unknown stays unknown; findings still render.
        if not blocks:
            reason = (
                f"empty findings: job_id={job_id} status={status or 'unknown'} "
                f"matching_types=0 (no FINDING/RISK/DECISION/BUG artifacts)"
            )
            return True, "success", reason
        body = f"job_id={job_id} findings={counted} status={status or 'unknown'}\n\n"
        body += "\n\n".join(blocks)
        encoded_len = len(body.encode("utf-8"))
        if encoded_len > max_bytes:
            head = max(512, max_bytes // 2)
            tail = max(512, max_bytes - head - 48)
            body = (
                truncate_bytes(body, head)
                + "\n... [middle omitted; job_findings head+tail] ...\n"
                + body[-tail:]
            )
        return True, "success", body

    def _do_cancel_job(self, act: PilotAction) -> tuple[bool, str, str]:
        args = act.arguments if isinstance(act.arguments, dict) else {}
        job_id = str(args.get("job_id") or act.path or act.goal or "").strip()
        if not job_id:
            return False, "invalid_arguments", "cancel_job requires job_id"
        if job_id.startswith("flow_"):
            from . import flows

            try:
                return True, "success", flows.control(self, job_id, "stop")
            except flows.FlowCallError as exc:
                return False, "not_found", f"cancel_job: {exc}"
        notes: list[str] = []
        local_ok = False
        cancel_local = getattr(self, "cancel_local_job", None)
        if callable(cancel_local) and (
            job_id.startswith("local-") or job_id in (getattr(self, "_local_jobs", None) or {})
        ):
            try:
                local_ok = bool(cancel_local(job_id))
            except Exception as exc:
                notes.append(f"local_error={exc}")
            else:
                notes.append("local_event=1" if local_ok else "local_event=0")
        store = None
        try:
            store = self.durable.store
        except Exception:
            store = None
        repo = str(getattr(getattr(self, "config", None), "repo", "") or "")
        durable = None
        try:
            from .job_cancel import cancel_job_dual_store

            durable = cancel_job_dual_store(
                job_id,
                harness_store=store,
                repo_root=repo,
            )
        except Exception as exc:
            notes.append(f"durable_error={exc}")
        if durable:
            notes.append(
                f"durable=1 marked={int(bool(durable.get('marked')))}"
            )
        elif durable is None and not job_id.startswith("local-"):
            notes.append("durable=unknown")
        if local_ok or (durable and durable.get("ok")):
            return True, "success", f"cancelled {job_id} ({'; '.join(notes) or 'ok'})"
        if durable and durable.get("status"):
            return False, "job_over", f"cancel_job: {job_id} is over (status={durable['status']})"
        if job_id.startswith("local-") and not local_ok:
            return False, "not_found", f"cancel_job: local job {job_id} not cancellable"
        return False, "not_found", f"cancel_job: {job_id} not found ({'; '.join(notes) or 'no store hit'})"

    def _do_search_tools(self, act: PilotAction) -> tuple[bool, str, str]:
        from .tool_discovery import ToolCatalog

        catalog: ToolCatalog = getattr(self, "_tool_catalog", None) or ToolCatalog()
        mcp = getattr(self, "_mcp", None)
        mcp_tools = mcp.discovered_tools() if mcp else None
        catalog.refresh(
            mcp_tools=mcp_tools,
            no_delegation=getattr(self.config, "no_delegation", False),
            browser_enabled=self._browser_tools_enabled(),
        )
        args = act.arguments or {}
        query = (act.query or args.get("query") or "").strip()
        limit = args.get("limit", 10)
        activate = args.get("activate") or []
        if isinstance(activate, str):
            activate = [activate]
        try:
            # Always run activate on this catalog. Never treat search_tools
            # activate as a cached no-op even when the query repeats.
            text = catalog.format_search_response(query, limit=limit, activate=activate)
            self._tool_catalog = catalog
            return True, "success", text
        except Exception as e:
            return False, "exception", str(e)

    def _refuse_read_only_role_write(self) -> Optional[tuple[bool, str, str]]:
        """Refuse a disk write when the active job role is analysis/QA."""
        from .local_job_artifacts import is_read_only_job_role

        role = getattr(self, "job_role", "") or getattr(self, "_active_job_role", "")
        if is_read_only_job_role(role):
            return False, "read_only_role", "analysis/QA role cannot write"
        return None

    def _do_hash_edit(self, act: PilotAction, *, write: bool = True) -> tuple[bool, str, str]:
        """Validate (and optionally apply) hash-anchored edits from act.arguments['ops']."""
        from .hash_edit import (
            FileChangedError, HashEditOp, apply_hash_edits, atomic_write_text,
            hash_edit_enabled, read_file_snapshot,
        )

        if write:
            refused = self._refuse_read_only_role_write()
            if refused is not None:
                return refused
        if not hash_edit_enabled():
            return False, "disabled", "hash_edit is disabled (set HARNESS_HASH_EDIT=1 to enable)"
        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."
        # Fail-closed after Stop: dry-run may still validate; never write.
        if write:
            refused = getattr(self, "_refuse_quarantined_disk_mutation", lambda: None)()
            if refused is not None:
                return refused
        target_path = tool_target_path(act.path, self.config.repo)
        denial = _file_tool_write_denial(act.path, self.config.repo, target_path)
        if denial is not None:
            return False, "path_traversal", denial
        forbidden = _forbidden_tool_result(target_path, getattr(self, "state_dir", None))
        if forbidden is not None:
            return forbidden

        if not os.path.exists(target_path):
            return False, "not_found", f"hash_edit: file not found: {act.path}"
        if os.path.isdir(target_path):
            return False, "is_directory", f"hash_edit: path is a directory: {act.path}"

        raw_ops = act.arguments.get("ops") if act.arguments else None
        if not isinstance(raw_ops, list) or not raw_ops:
            return False, "invalid_arguments", "hash_edit requires a non-empty 'ops' list"

        try:
            ops = [HashEditOp.from_dict(o) for o in raw_ops]
        except (ValueError, TypeError, OverflowError) as e:
            return False, "invalid_arguments", f"hash_edit: invalid op: {e}"

        try:
            snapshot = read_file_snapshot(target_path)
            original = snapshot.text
            new_text, result = apply_hash_edits(original, ops)
            if not result.ok:
                status = "stale_anchor" if result.stale_anchors else "validation_error"
                return False, status, f"hash_edit failed: {result.message}"
            if write:
                # Re-check immediately before the atomic write (TOCTOU with Stop).
                refused = getattr(self, "_refuse_quarantined_disk_mutation", lambda: None)()
                if refused is not None:
                    return refused
                atomic_write_text(target_path, new_text, expected=snapshot)
                # AST preview (round 6, opt-in): stash a structural diff for
                # the conversation layer to merge into the action_result.
                self._last_ast_preview = None
                try:
                    from .ast_preview import ast_preview_enabled, structural_diff

                    if ast_preview_enabled() and target_path.endswith(".py"):
                        self._last_ast_preview = structural_diff(original, new_text)
                except Exception:
                    self._last_ast_preview = None
            note = getattr(self, "note_working_path", None)
            if write and callable(note):
                note(target_path, edited=True)
            return True, "success", result.message
        except UnicodeDecodeError as e:
            return False, "invalid_encoding", f"hash_edit refuses non UTF-8 content: {e}"
        except FileChangedError as e:
            return False, "stale_content", str(e)
        except Exception as e:
            return False, "exception", str(e)

    def _do_write_file(self, act: PilotAction, *, write: bool = True) -> tuple[bool, str, Any]:
        """Validate (and optionally apply) a write_file action.

        Returns ``(ok, status, val)`` where ``val`` is an error string on
        failure, or ``bytes_written`` (int) on a successful write. Dry-run
        (``write=False``) returns ``0`` on success after path checks.
        """
        if write:
            refused = self._refuse_read_only_role_write()
            if refused is not None:
                return refused
        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."
        if write:
            refused = getattr(self, "_refuse_quarantined_disk_mutation", lambda: None)()
            if refused is not None:
                return refused
        target_path = tool_target_path(act.path, self.config.repo)
        denial = _file_tool_write_denial(act.path, self.config.repo, target_path)
        if denial is not None:
            return False, "path_traversal", denial
        forbidden = _forbidden_tool_result(target_path, getattr(self, "state_dir", None))
        if forbidden is not None:
            return forbidden
        # "a/b/" and "a/b/." name a directory, also when it does not exist.
        if os.path.isdir(target_path) or os.path.basename(target_path) in ("", ".", ".."):
            return False, "is_directory", f"write_file: path is a directory: {act.path}"
        if not write:
            return True, "success", 0
        # Re-check immediately before the atomic write (TOCTOU with Stop).
        refused = getattr(self, "_refuse_quarantined_disk_mutation", lambda: None)()
        if refused is not None:
            return refused
        existed = os.path.lexists(target_path)
        original: Optional[str] = None
        if existed and os.path.isfile(target_path):
            try:
                # Keep the exact bytes (CRLF, bytes that are not UTF-8) for a restore.
                with open(target_path, "r", encoding="utf-8", errors="surrogateescape", newline="") as f:
                    original = f.read()
            except OSError:
                original = None
        try:
            real_path = _link_target(target_path)
            target_dir = os.path.dirname(real_path)
            os.makedirs(target_dir, exist_ok=True)
            replaces_file = os.path.isfile(target_path)
            if replaces_file:
                fd, temp_path = tempfile.mkstemp(dir=target_dir, prefix=".tmp-")
            else:
                # mkstemp makes the file 0600; a new file gets the mode of the umask.
                temp_path = os.path.join(target_dir, f".tmp-{uuid.uuid4().hex}")
                fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                    f.write(act.content)
                if replaces_file:
                    # Keep the mode of the file it replaces.
                    shutil.copymode(target_path, temp_path)
                os.replace(temp_path, real_path)
            except Exception:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
                raise
            from .edit_hints import verify_written_text

            mismatch = verify_written_text(target_path, act.content)
            if mismatch:
                mismatch += _restore_failure_note(act.path, real_path, original, existed)
                return False, "verification_failed", mismatch
            bytes_written = len(act.content.encode("utf-8"))
            note = getattr(self, "note_working_path", None)
            if callable(note):
                note(target_path, edited=True)
            return True, "success", bytes_written
        except Exception as e:
            return False, "exception", str(e)

    def _do_edit_file(self, act: PilotAction, *, write: bool = True) -> tuple[bool, str, str]:
        """Validate (and optionally apply) a unique-substring edit_file action."""
        if write:
            refused = self._refuse_read_only_role_write()
            if refused is not None:
                return refused
        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."
        if write:
            refused = getattr(self, "_refuse_quarantined_disk_mutation", lambda: None)()
            if refused is not None:
                return refused
        target_path = tool_target_path(act.path, self.config.repo)
        denial = _file_tool_write_denial(act.path, self.config.repo, target_path)
        if denial is not None:
            return False, "path_traversal", denial
        forbidden = _forbidden_tool_result(target_path, getattr(self, "state_dir", None))
        if forbidden is not None:
            return forbidden

        try:
            if not os.path.exists(target_path):
                return False, "not_found", (
                    f"edit_file: file not found: {act.path} (use write_file to create new files)"
                )
            if os.path.isdir(target_path):
                return False, "is_directory", f"edit_file: path is a directory: {act.path}"

            # Keep CRLF as is, so an edit does not rewrite every line ending.
            with open_regular_file(target_path) as f:
                raw = f.read()
            try:
                original_content = raw.decode("utf-8")
            except UnicodeDecodeError as e:
                # A lossy decode would rewrite untouched bytes as U+FFFD.
                return False, "invalid_encoding", f"edit_file refuses non UTF-8 content in {act.path}: {e}"

            from .edit_hints import (
                describe_match_locations,
                is_edit_already_applied,
                verify_written_text,
                closest_lines_hint,
                whitespace_near_miss_hint,
            )

            old_str = act.old_str
            new_str = act.new_str
            if "\r\n" in original_content and original_content.count("\n") == original_content.count("\r\n"):
                # Every line of the file ends in CRLF and the pilot sends LF text.
                if "\r" not in old_str:
                    old_str = old_str.replace("\n", "\r\n")
                if "\r" not in new_str:
                    new_str = new_str.replace("\n", "\r\n")
            occurrences = _count_places(original_content, old_str)
            if not occurrences and "\r\n" in original_content and "\r" not in old_str:
                # The pilot sends LF text; match it against the file's CRLF lines.
                crlf_old = old_str.replace("\n", "\r\n")
                crlf_count = _count_places(original_content, crlf_old) if crlf_old != old_str else 0
                if crlf_count:
                    old_str, occurrences = crlf_old, crlf_count
                    if "\r" not in new_str:
                        new_str = new_str.replace("\n", "\r\n")
            if occurrences == 0:
                if is_edit_already_applied(original_content, old_str, new_str):
                    # A re-sent edit that already landed is the pilot's intent
                    # satisfied, not a failure. Report the no-op and write nothing.
                    return True, "no_op", (
                        f"edit_file: {act.path} already contains the target text; "
                        f"no write performed (do not re-send this edit)"
                    )
                message = (
                    f"edit_file: old_str not found in {act.path} "
                    f"(it must match the existing text EXACTLY, including whitespace/indentation)"
                )
                near_miss = (whitespace_near_miss_hint(original_content, old_str)
                             or closest_lines_hint(original_content, old_str))
                if near_miss:
                    message += f"\n{near_miss}"
                return False, "not_found", message
            if occurrences > 1:
                locations = describe_match_locations(original_content, old_str)
                message = (
                    f"edit_file: old_str matched {occurrences} times in {act.path}; "
                    f"add more surrounding context to make it unique"
                )
                if locations:
                    message += f"\nMatches at:\n{locations}"
                return False, "ambiguous", message

            inserted = new_str
            if "\r\n" in original_content and "\r" not in new_str and "\n" not in old_str.replace("\r\n", ""):
                # A mixed file: insert CRLF lines where old_str matched with no LF of its own.
                inserted = new_str.replace("\n", "\r\n")
            new_content = original_content.replace(old_str, inserted, 1)
            headline = (
                f"edited {act.path}: replaced {len(act.old_str)} chars -> {len(act.new_str)} chars"
            )
            if not write:
                return True, "success", headline

            # Re-check immediately before the atomic write (TOCTOU with Stop).
            refused = getattr(self, "_refuse_quarantined_disk_mutation", lambda: None)()
            if refused is not None:
                return refused

            real_path = _link_target(target_path)
            target_dir = os.path.dirname(real_path)
            os.makedirs(target_dir, exist_ok=True)
            fd, temp_path = tempfile.mkstemp(dir=target_dir, prefix=".tmp-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                    f.write(new_content)
                # mkstemp makes the file 0600; keep the mode of the file being edited.
                shutil.copymode(target_path, temp_path)
                os.replace(temp_path, real_path)
            except Exception:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
                raise
            mismatch = verify_written_text(target_path, new_content)
            if mismatch:
                mismatch += _restore_failure_note(act.path, real_path, original_content, True)
                return False, "verification_failed", mismatch
            note = getattr(self, "note_working_path", None)
            if callable(note):
                note(target_path, edited=True)
            return True, "success", headline
        except Exception as e:
            return False, "exception", str(e)

    def _do_run_command(self, act: PilotAction, job_id: str = "") -> tuple[bool, str, Any]:
        """Screen (full-auto) and execute a run_command action.

        With ``job_id`` (the durable foreground row) the command runs through
        ``run_live_foreground``: the UI can read its output while it runs and
        move it to the background. A move returns
        ``(True, "backgrounded", receipt)`` and the turn continues.

        Still synchronous (foreground). ``run_cancellable`` status is preserved:

        - ``ok`` / ``truncated`` → ``(True, "success", {output, exit_code, status})``
        - ``cancelled`` / ``timeout`` / ``error`` →
          ``(False, <status>, {output, exit_code, status})`` with partial output kept
        - full-auto danger block →
          ``(False, "blocked", {message, category, reason, matched})``

        Every payload also echoes the effective ``cwd``. Unambiguous interpreter
        / package-root rewrites run before execution; when applied the payload
        also carries ``rewritten`` and ``preflight_reason``. Full-auto danger
        classify and the approval hash stay on the original ``act.command`` so
        a rewrite cannot silently bypass a prior approval. Genuine failures
        carry a one-line ``hint`` (and ``failure_class`` for env-prerequisite
        shapes); output beyond the inline cap carries ``spill_uri`` so it stays
        recoverable instead of being discarded.
        """
        if not self.config.repo:
            return False, "repo_not_open", "No workspace directory (config.repo) is open."
        from .command_policy import (
            background_command_timeout,
            foreground_command_timeout,
            guard_destructive_command,
            run_cancellable,
            timeout_s_ceiling,
        )

        from .command_preflight import (
            classify_env_prerequisite_failure,
            resolve_command_preflight,
            unbounded_scan_reason,
        )

        # Before the approval gate: a refused scan must not use up an approval.
        scan = unbounded_scan_reason(act.command or "")
        if scan:
            message = (
                f"NOT RUN: unbounded scan ({scan}). That walks every project, "
                f"cache and library on the machine and mostly returns hits from "
                f"other repos. Scope it to the workspace ({self.config.repo}) or a "
                f"specific directory, add a depth bound (find -maxdepth, rg "
                f"--max-depth), or use search_files."
            )
            return False, "error", {
                "output": message,
                "exit_code": -1,
                "status": "error",
                "cwd": self.config.repo,
                "hint": message,
            }

        approval = ""
        if getattr(self, "_auto_mode", False) and getattr(self, "_auto_command_guard", None):
            verdict = guard_destructive_command(act.command or "")
            cmd_hash = hashlib.sha256((act.command or "").encode()).hexdigest()
            from .command_allowlist import take_approval

            if verdict.danger:
                approval = take_approval(self, act.command or "", cmd_hash)
            if verdict.danger and not approval:
                block_msg = (
                    f"BLOCKED in full-auto: command matches '{verdict.category}' "
                    f"({verdict.reason}; matched: {verdict.matched}). Autonomous "
                    f"execution of irreversible/remote/escalating commands is gated. "
                    f"Choose a safer approach, or the operator can run this manually."
                )
                from .command_hints import blocked_command_recovery

                blocked = {
                    "message": block_msg,
                    "category": verdict.category,
                    "reason": verdict.reason,
                    "matched": verdict.matched,
                    "command_hash": cmd_hash,
                    "cwd": self.config.repo,
                }
                # Recovery metadata only -- the command is neither run nor saved.
                blocked.update(blocked_command_recovery(act.command or "", cmd_hash))
                return False, "blocked", blocked

        from . import task_container

        in_task_container = task_container.active()
        # Preflight rewrites point at interpreters on this machine. In task
        # container mode the command runs elsewhere, so it runs as written.
        preflight = {} if in_task_container else resolve_command_preflight(act.command or "", self.config.repo)
        effective_command = preflight.get("command") or act.command or ""
        effective_cwd = preflight.get("cwd") or self.config.repo
        original_command = act.command or ""
        if (
            effective_command != original_command
            and getattr(self, "_auto_mode", False)
            and getattr(self, "_auto_command_guard", None)
        ):
            from .permission_recheck import recheck_rewritten_input

            rec = recheck_rewritten_input(original_command, effective_command)
            if not rec.allowed:
                rewritten_hash = hashlib.sha256(effective_command.encode("utf-8")).hexdigest()
                from .command_allowlist import take_approval

                if not take_approval(self, effective_command, rewritten_hash):
                    if approval == "once":
                        # The command did not run. The retry needs this approval too.
                        self.return_command_approval(cmd_hash)
                    from .command_hints import blocked_command_recovery
                    from .command_policy import classify_command

                    verdict = classify_command(effective_command)
                    block_msg = (
                        "BLOCKED in full-auto: rewritten command needs its own "
                        "approval (%s)." % (rec.reason,)
                    )
                    blocked = {
                        "message": block_msg,
                        "category": verdict.category or rec.reason,
                        "reason": verdict.reason or rec.reason,
                        "matched": verdict.matched or rec.reason,
                        "command_hash": rewritten_hash,
                        "cwd": self.config.repo,
                    }
                    blocked.update(blocked_command_recovery(effective_command, rewritten_hash))
                    return False, "blocked", blocked

        cmd_timeout = foreground_command_timeout(act.timeout_s)
        from .command_jobs import reap_tmp_marionette_worktrees
        started = time.time()
        if job_id and not in_task_container:
            from .command_jobs import backgrounded_receipt, run_live_foreground

            reap = tuple(dict.fromkeys(c for c in (effective_command, act.command or "") if c))
            result, live = run_live_foreground(
                self,
                job_id,
                command=effective_command,
                cwd=effective_cwd,
                timeout=cmd_timeout,
                cancel_event=getattr(self, "_cancel", None),
                reap_commands=reap,
            )
            if result is None:
                receipt = backgrounded_receipt(self, job_id)
                so_far = live.read(0)
                inline_output, recovery = _recoverable_command_output(self, so_far["text"])
                receipt["output"] = inline_output
                receipt.update(recovery)
                receipt["cwd"] = effective_cwd
                return True, "backgrounded", receipt
            output, exit_code, run_status = result
            for cmd in reap:
                try:
                    reap_tmp_marionette_worktrees(cmd, started)
                except Exception:
                    pass
        else:
            try:
                if in_task_container:
                    output, exit_code, run_status = task_container.mirror().run(
                        effective_command, effective_cwd, cmd_timeout,
                        cancel_event=getattr(self, "_cancel", None),
                    )
                else:
                    output, exit_code, run_status = run_cancellable(
                        effective_command,
                        cwd=effective_cwd,
                        timeout=cmd_timeout,
                        cancel_event=getattr(self, "_cancel", None),
                    )
            finally:
                try:
                    reap_tmp_marionette_worktrees(effective_command, started)
                    original = act.command or ""
                    if original and original != effective_command:
                        reap_tmp_marionette_worktrees(original, started)
                except Exception:
                    pass
        # Normalize legacy aliases used by older mocks / callers.
        if run_status in ("success", None, ""):
            run_status = "ok"
        inline_output, recovery = _recoverable_command_output(self, output)
        payload = {
            "output": inline_output,
            "exit_code": exit_code,
            "status": run_status,
            # Models routinely assume the cwd is wherever they last cd'd to.
            # Echoing it makes every relative-path failure self-diagnosing.
            "cwd": (
                task_container.mirror().to_container(effective_cwd)
                if in_task_container else effective_cwd
            ),
        }
        if act.timeout_s and cmd_timeout != act.timeout_s:
            # The operator maximum cut the request. Say so, or the model plans
            # with a limit it does not have.
            payload["timeout_s"] = cmd_timeout
        if preflight.get("rewritten"):
            payload["rewritten"] = True
            reason = preflight.get("reason")
            if reason:
                payload["preflight_reason"] = reason
        payload.update(recovery)
        if run_status == "timeout":
            from .command_hints import command_timeout_hint

            hint = command_timeout_hint(
                cmd_timeout, background_command_timeout(), timeout_s_ceiling(),
            )
        else:
            hint = _command_failure_hint(effective_command, exit_code, output)
        if hint:
            payload["hint"] = hint
        failure_class = classify_env_prerequisite_failure(
            effective_command, exit_code, output
        )
        if failure_class:
            payload["failure_class"] = failure_class
        # Terminal failures stay on the sync path but must not look like success.
        # truncated keeps ok=True so callers still get the capped output while
        # status remains distinct from a clean ok.
        if run_status in ("cancelled", "timeout", "error"):
            return False, run_status, payload
        return True, "success", payload

    def _do_run_ipython(self, act: PilotAction) -> tuple[bool, str, Any]:
        """Execute code in the session-scoped persistent Python kernel."""
        code = (act.content or "").strip()
        if not code:
            from .ipython_kernel import EMPTY_CODE_ERROR

            return False, "error", EMPTY_CODE_ERROR
        from .ipython_kernel import (
            DEPTH_LIMIT_ERROR, MAX_IPYTHON_DEPTH, _ipython_depth, get_or_create_kernel,
        )

        depth = int(getattr(_ipython_depth, "n", 0) or 0)
        if depth >= MAX_IPYTHON_DEPTH:
            return False, "error", DEPTH_LIMIT_ERROR
        _ipython_depth.n = depth + 1
        try:
            kernel = get_or_create_kernel(self)
            result = kernel.execute(code)
        finally:
            _ipython_depth.n = depth
        payload = {
            "output": result.output,
            "backend": result.backend,
            "cwd": kernel.cwd,
        }
        if result.error:
            payload["error"] = result.error
        if result.timed_out:
            return False, "timeout", payload
        if not result.ok:
            return False, "error", payload
        output = result.output or ""
        from .session_repl import offload_ipython_output

        display, bound = offload_ipython_output(self, output)
        if bound:
            payload["kernel_binding"] = bound
            payload["output"] = display
        return True, "success", payload
