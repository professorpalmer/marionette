"""Tool-layer forbidden file patterns. Prompt text cannot bypass this."""
from __future__ import annotations

import fnmatch
import functools
import json
import os
import posixpath
import re
from typing import Callable, Iterable, List, Optional, Sequence, Set

from .secure_files import keep_unreadable, restrict_to_owner

FORBIDDEN_ENV = "MARIONETTE_FORBIDDEN_PATTERNS"
# The privacy.json of the app, for a worker: it has a state folder of its own.
_FILE_ENV = "MARIONETTE_PRIVACY_FILE"
_EVERYTHING = "**"
_CONFIG_NAME = "privacy.json"
_MAX_PATTERNS = 256
_MAX_PATTERN_LEN = 256
_GLOB_SPECIAL = re.compile(r"[*?[]")


def privacy_config_path(state_dir: Optional[str] = None) -> str:
    root = (state_dir or os.environ.get("HARNESS_STATE_DIR") or "").strip()
    if not root:
        root = os.path.join(os.path.expanduser("~"), ".pmharness")
    return os.path.join(os.path.expanduser(root), _CONFIG_NAME)


def _has_empty_set(part: str) -> bool:
    """True when a set of *part* holds no letter, as in "[b-a]"."""
    # The sets as fnmatch finds them: the first "]" of a set is a letter of it.
    for found in re.findall(r"\[!?\]?[^\]]*\]", part):
        try:
            if _fnmatch_body(found) == "(?!)":
                return True
            re.compile(_fnmatch_body(found))
        except re.error:
            return True
    return False


def normalize_pattern(value: object) -> str:
    """The saved form of a forbidden pattern. A second call gives the same text.

    The paths get the same spelling rule ("./.env" is ".env"), and a
    trailing slash names a directory ("secrets/" is "secrets/**").
    """
    text = value.replace("\\", "/").strip() if isinstance(value, str) else ""
    if not text or "\x00" in text:
        raise ValueError("forbidden pattern must be a nonempty path glob")
    directory = text.endswith("/")
    # A strip can expose a slash and normpath can expose a space: repeat
    # until the text is stable. Each pass keeps or shortens it.
    stable = None
    while text != stable:
        stable, text = text, posixpath.normpath(text).strip()
    if (not text or text in (".", "..") or text.startswith(("/", "../"))
            or re.match(r"^[A-Za-z]:(/|$)", text)):
        raise ValueError("forbidden patterns are workspace-relative")
    if directory and text.rsplit("/", 1)[-1] != "**":
        text += "/**"
    for part in text.split("/"):
        if _has_empty_set(part):
            raise ValueError("a set such as [b-a] in a forbidden pattern matches no file")
    # The limit applies to the saved form, so a load does not drop it.
    if len(text) > _MAX_PATTERN_LEN:
        raise ValueError("forbidden pattern must be a nonempty path glob")
    return text


def _saved_items(path: str) -> Optional[list]:
    """The rows of the file at *path*, none without a file. None: the file is there, but its rules cannot be read."""
    try:
        with open(path, encoding="utf-8-sig") as handle:
            raw = json.load(handle)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except (OSError, ValueError, RecursionError):
        return None
    items = raw.get("forbidden_patterns", []) if isinstance(raw, dict) else raw
    return items if isinstance(items, list) else None


def _config_files(state_dir: Optional[str]) -> List[str]:
    return list(dict.fromkeys(filter(None, (privacy_config_path(state_dir), os.environ.get(_FILE_ENV)))))


def load_forbidden_patterns(state_dir: Optional[str] = None) -> List[str]:
    """The rules of the user. A damaged file closes every file, because nobody knows which ones it closed."""
    # A state folder with no privacy.json (a fork runtime, a changed
    # state_dir) still gets the rules handed over in the env.
    items: list = []
    for path in _config_files(state_dir):
        saved = _saved_items(path)
        if saved is None:
            return [_EVERYTHING]
        items += saved
    out: List[str] = []
    seen = set()
    for item in items:
        if len(out) >= _MAX_PATTERNS:
            break
        try:
            pattern = normalize_pattern(item)
        except ValueError:
            continue
        if pattern not in seen:
            seen.add(pattern)
            out.append(pattern)
    env_raw = os.environ.get(FORBIDDEN_ENV, "")
    if env_raw.strip():
        try:
            extra = json.loads(env_raw)
        except (ValueError, TypeError):
            extra = []
        if isinstance(extra, list):
            for item in extra:
                try:
                    pattern = normalize_pattern(item)
                except ValueError:
                    continue
                if pattern not in seen:
                    seen.add(pattern)
                    out.append(pattern)
    return out


def save_forbidden_patterns(patterns: Sequence[object], state_dir: Optional[str] = None) -> List[str]:
    cleaned: List[str] = []
    seen = set()
    for item in patterns:
        pattern = normalize_pattern(item)
        if pattern not in seen:
            seen.add(pattern)
            cleaned.append(pattern)
    if len(cleaned) > _MAX_PATTERNS:
        raise ValueError(f"at most {_MAX_PATTERNS} patterns can be saved")
    path = privacy_config_path(state_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = json.dumps({"forbidden_patterns": cleaned}, indent=2) + "\n"
    keep_unreadable(path, (dict, list))
    # A cut write is a damaged file, so the new file takes the place of the old one in one step.
    path = os.path.realpath(path)
    fresh = f"{path}.{os.getpid()}.tmp"
    try:
        with open(fresh, "w", encoding="utf-8") as handle:
            handle.write(payload)
        restrict_to_owner(fresh)
        os.replace(fresh, path)
    finally:
        if os.path.exists(fresh):
            os.unlink(fresh)
    export_forbidden_patterns_env(cleaned)
    return cleaned


def export_forbidden_patterns_env(patterns: Sequence[str]) -> str:
    """Hand the same list to worker processes. Not a Puppetmaster feature."""
    body = json.dumps(list(patterns))
    os.environ[FORBIDDEN_ENV] = body
    return body


def _candidate_names(path: str) -> List[str]:
    raw = str(path or "").replace("\\", "/").rstrip("/")
    if not raw:
        return []
    # One spelling for each path: "a/./b" and "a//b" are "a/b".
    raw = posixpath.normpath(raw)
    base = raw.rsplit("/", 1)[-1]
    names = [raw, base]
    if raw.startswith("./"):
        names.append(raw[2:])
    # The patterns are workspace-relative and callers pass absolute paths:
    # each tail of the path is a candidate, so "secrets/**" refuses
    # /repo/secrets/key.txt. A tail can only refuse more, never less.
    parts = raw.split("/")
    names.extend("/".join(parts[i:]) for i in range(1, len(parts) - 1))
    return [name for name in names if name]


@functools.lru_cache(maxsize=512)
def _pattern_regex(pattern: str) -> "re.Pattern[str]":
    """*pattern* (a saved form) as one regex, without case. A ``**`` part
    matches any folders, also none: ``**/.env`` holds ``.env``, ``a/**/b``
    holds ``a/b``, and ``secrets/**`` holds the folder ``secrets`` (a literal
    folder name only). Other
    parts read as fnmatch reads them (``*`` also crosses ``/``)."""
    parts = []
    for part in pattern.split("/"):
        if not (part == "**" and parts and parts[-1] == "**"):
            parts.append(part)
    out, sep = [], False
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part != "**":
            out.append(("/" if sep else "") + _fnmatch_body(part))
            sep = True
        elif i == 0:
            out.append(".*" if last else "(?:.*/)?")
        else:
            # A literal folder name also matches the folder itself. A glob
            # folder part ("secrets**/") must not match a file such as secrets.py.
            itself = last and not _GLOB_SPECIAL.search(parts[i - 1])
            out.append(("(?:/.*)?" if itself else "/.*") if last else "/(?:.*/)?")
            sep = False
    return re.compile("".join(out), re.DOTALL | re.IGNORECASE)


def _fnmatch_body(part: str) -> str:
    """The regex that fnmatch builds for *part*, without its wrapper."""
    m = re.fullmatch(r"\(\?s:(.*)\)\\[Zz]", fnmatch.translate(part), re.DOTALL)
    return m.group(1) if m else re.escape(part)


def hand_over_rules(state_dir: Optional[str] = None) -> None:
    """Give the rules of *state_dir* to the workers. A damaged file goes over by its name, so its repair counts at once."""
    path = privacy_config_path(state_dir)
    if os.path.exists(path):
        os.environ[_FILE_ENV] = path
    patterns = load_forbidden_patterns(state_dir)
    if patterns != [_EVERYTHING]:
        export_forbidden_patterns_env(patterns)


def pattern_matches(path: str, pattern: str) -> bool:
    try:
        compiled = normalize_pattern(pattern)
    except ValueError:
        return False
    regex = _pattern_regex(compiled)
    for name in _candidate_names(path):
        if regex.fullmatch(name):
            return True
        if not _GLOB_SPECIAL.search(compiled) and (
            name == compiled or name.endswith("/" + compiled)
        ):
            return True
    return False


def forbidden_reason(path: str, patterns: Iterable[str]) -> Optional[str]:
    """Return the deny text when ``path`` matches a forbidden pattern."""
    try:
        matched = next((p for p in patterns if pattern_matches(path, p)), None)
    except re.error:
        return 'Access denied: privacy pattern is invalid (fail-closed).'
    if matched is None:
        return None
    shown = os.path.basename(str(path or "").replace("\\", "/")) or str(path)
    return 'Access denied: "%s" is blocked for security.' % shown


def damage_reason(state_dir: Optional[str] = None) -> Optional[str]:
    """The file with rules that cannot be read, and what to do. None when each file is right."""
    damaged = next((path for path in _config_files(state_dir) if _saved_items(path) is None), None)
    return damaged and ("the privacy rules in %s cannot be read, so every file is closed. "
                        "The user must correct or delete that file." % damaged)


def refuse_path(path: str, *, state_dir: Optional[str] = None) -> Optional[str]:
    """Deny text for *path*, or for the file a link at *path* points to: a link
    with a harmless name must not open a forbidden file."""
    patterns = load_forbidden_patterns(state_dir)
    reason = _refuse(path, patterns)
    if reason and patterns == [_EVERYTHING]:
        damaged = damage_reason(state_dir)
        return "Access denied: " + damaged if damaged else reason
    return reason


def _refuse(path: str, patterns: Sequence[str]) -> Optional[str]:
    reason = forbidden_reason(path, patterns)
    if reason or not path:
        return reason
    try:
        real = os.path.realpath(os.path.expanduser(str(path)))
    except (OSError, ValueError):
        return None
    return forbidden_reason(real, patterns) if real != os.path.abspath(os.path.expanduser(str(path))) else None


def closed_check(root: str, state_dir: Optional[str] = None) -> Callable[[str], bool]:
    """A test for many paths, which can be relative to *root*: True for a file
    that the user closed. The patterns are read one time. They are relative to
    the workspace, so a folder above *root* with the name of a closed folder
    closes nothing."""
    patterns = load_forbidden_patterns(state_dir)
    if not patterns:
        return lambda path: False
    top = os.path.abspath(root)
    real_top = os.path.realpath(root)

    def shut(full: str, base: str) -> bool:
        try:
            inside = os.path.commonpath([full, base]) == base
        except ValueError:  # Another drive.
            inside = False
        return bool(forbidden_reason(os.path.relpath(full, base) if inside else full, patterns))

    def closed(path: str) -> bool:
        full = os.path.abspath(os.path.join(top, os.path.expanduser(path)))
        try:
            real = os.path.realpath(full)
        except (OSError, ValueError):
            return shut(full, top)
        return shut(full, top) or shut(real, real_top)

    return closed


_CODEGRAPH_ENTRY = re.compile(r"^  (\S.*):\d+$")
_CODEGRAPH_HEAD = re.compile(r"^[a-z_]+ +(?<=^.{12})\S")  # The kind in 12 columns, then the name.
_CODEGRAPH_SOURCE = re.compile(r"^\*\*`([^`]+)`\*\*")
_PATH_WORDS = 8  # The most words of a path with spaces in it.
_NAMED_PATH = re.compile(r"`([^`]+)`|([^\s`()\[\]\"'<>]+)")


def _named_paths(line: str) -> Set[str]:
    """Each text of *line* that can be a path. More than the real ones is fine."""
    paths = set()
    for quoted, word in _NAMED_PATH.findall(line):
        if quoted or "/" in word or re.search(r":\d+:?$", word):
            paths.add(quoted or word.rstrip(",;."))
    # A name can have spaces and brackets: (my app/[id]/page.tsx:1).
    words = line.split(" ")
    for end, word in enumerate(words, 1):
        if not re.search(r"[./]|:\d", word):
            continue  # No path ends here.
        for start in range(max(0, end - _PATH_WORDS), end):
            text = " ".join(words[start:end]).lstrip("\"'`<>").rstrip("\"'`<>,;.")
            if "/" in text or re.search(r":\d+[:)\]]*$", text):
                paths.add(text)
                if text[:1] in ("(", "["):
                    paths.add(text[1:])
                if text[-1:] in (")", "]"):
                    paths |= {text[:-1], text[1:-1]}
    return {re.sub(r"(:\d+){0,2}:?$", "", path) for path in paths}


def drop_closed_codegraph(text: str, closed: Callable[[str], bool]) -> str:
    """CodeGraph output without the parts about closed files.

    ``query`` prints entries: a name, then ``  path:line``, then a signature.
    ``context`` prints lines that name a path, then the source of each file in
    a fence, where each line starts with its number.
    """
    lines = text.split("\n")
    starts = {
        i - 1: match.group(1) for i, line in enumerate(lines)
        if i and (match := _CODEGRAPH_ENTRY.match(line)) and lines[i - 1][:1].strip()
    }
    kept: List[str] = []
    skip_entry = skip_source = fenced = False
    for i, line in enumerate(lines):
        source = _CODEGRAPH_SOURCE.match(line)
        if skip_source and not source:
            # The first fence line opens the source, the next bare one ends it.
            if line.startswith("```"):
                skip_source, fenced = not fenced, True
            continue
        skip_source, fenced = bool(source and closed(source.group(1))), False
        if skip_source:
            continue
        if i in starts and closed(starts[i]):
            skip_entry = True
        elif i in starts and _CODEGRAPH_HEAD.match(line) and not "".join(lines[i - 1:i]).strip():
            # Text of a closed file can look like an entry, so only the exact
            # form ends the entry before it.
            skip_entry = False
        elif source:  # The header of an open file ends the entry before it.
            skip_entry = False
        if skip_entry:
            continue
        if not re.match(r"\d+\t", line) and any(map(closed, _named_paths(line))):
            continue
        kept.append(line)
    return "\n".join(kept)
