"""Single source of truth for path-containment checks.

The harness had three near-identical containment primitives that quietly
disagreed on the boundary case (is the parent directory itself "inside" itself?):

  - ``is_safe_path`` (file tools) treats ``path == parent`` as safe -- operating
    on the workspace ROOT itself (e.g. list_dir on the repo) is legitimate.
  - worktrees._is_confined treated ``path == parent`` as a violation -- correct
    for worktree confinement, where a managed worktree must live strictly INSIDE
    the managed directory and may never be the managed directory itself.

Two copies of the same security check that differ on a boundary is a latent
confinement bug. Collapse the logic here; the boundary semantics stay explicit
via ``allow_equal`` so each call site keeps its correct, intended behavior.
``is_safe_path`` is the allow_equal=True wrapper -- import it from here, do not
redefine it in tool_dispatch / web_tools / conversation.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import threading
import time
import unicodedata
from collections import OrderedDict
from typing import Optional

from .git_spawn import git_extra_args, git_spawn_env

# Cache git toplevel lookups by resolved workspace path. Nested workspaces under
# the same clone hit this on every read_file; subprocess cost is not worth repeating.
# Bounded + TTL so a long-lived backend that touches many workspaces cannot leak
# memory or serve a stale toplevel after a repo is moved.
_GIT_TOPLEVEL_CACHE_CAP = 256
_GIT_TOPLEVEL_CACHE_TTL_S = 300.0
_git_toplevel_lock = threading.Lock()
# key -> (toplevel_or_None, expires_at_monotonic); OrderedDict for LRU eviction.
_git_toplevel_cache: OrderedDict[str, tuple[Optional[str], float]] = OrderedDict()


def _resolve(path: str) -> str:
    """Resolve symlinks and normalize, without ``os.path.realpath`` hangs on Windows.

    ``os.path.realpath`` on Windows can deadlock or run indefinitely when the
    path does not exist (ntpath iterates parent directories via the Win32 API).
    On POSIX we keep realpath for symlink-resilient confinement; on Windows we
    fall back to ``abspath + normpath`` which is safe and fast.

    All path normalization inside this module must go through ``_resolve`` — never
    call bare ``os.path.realpath`` on caller-supplied paths (they may not exist).

    Raises ``ValueError`` for a path that has no safe end: a zero byte, or a
    circle of links that never settles.
    """
    if "\0" in path:
        raise ValueError("Access denied: path has a zero byte")
    if os.name == "nt":
        normalized = os.path.normpath(os.path.abspath(path))
        # Plain abspath keeps 8.3 short names (e.g. RUNNER~1 on CI), which
        # breaks containment comparisons against long-form spellings of the
        # same location. realpath only misbehaves on NONEXISTENT paths, so
        # resolve the longest existing ancestor (safe, single resolution)
        # and reattach the nonexistent tail unchanged.
        existing = normalized
        tail: list[str] = []
        try:
            while existing and not os.path.exists(existing):
                head, part = os.path.split(existing)
                if head == existing or not part:
                    return normalized
                tail.append(part)
                existing = head
            resolved = os.path.realpath(existing)
        except Exception:
            return normalized
        if tail:
            return os.path.normpath(os.path.join(resolved, *reversed(tail)))
        return resolved
    try:
        # realpath follows no more links after a circle: with "g" -> ".git",
        # "circle/../g" gives "g". So repeat until nothing changes.
        for _ in range(40):
            real = os.path.realpath(path)
            if real == path:
                return real
            path = real
    except OSError:
        return os.path.normpath(os.path.abspath(path))
    raise ValueError("Access denied: path has a circle of links")


def _git_toplevel_cache_get(key: str) -> tuple[bool, Optional[str]]:
    """Return ``(hit, value)`` under the module lock; expired entries are dropped."""
    now = time.monotonic()
    with _git_toplevel_lock:
        hit = _git_toplevel_cache.get(key)
        if hit is None:
            return False, None
        value, expires_at = hit
        if now >= expires_at:
            del _git_toplevel_cache[key]
            return False, None
        _git_toplevel_cache.move_to_end(key)
        return True, value


def _git_toplevel_cache_put(key: str, toplevel: Optional[str]) -> None:
    """Store a lookup result with TTL; evict oldest entries past the cap."""
    expires_at = time.monotonic() + _GIT_TOPLEVEL_CACHE_TTL_S
    with _git_toplevel_lock:
        _git_toplevel_cache[key] = (toplevel, expires_at)
        _git_toplevel_cache.move_to_end(key)
        while len(_git_toplevel_cache) > _GIT_TOPLEVEL_CACHE_CAP:
            _git_toplevel_cache.popitem(last=False)

def path_within(path: str, parent: str, *, allow_equal: bool) -> bool:
    """Return True if ``path`` resolves inside ``parent`` (symlinks resolved).

    allow_equal=True  -> ``path == parent`` counts as inside (file tools: the
                         workspace root is a valid operation target).
    allow_equal=False -> ``path == parent`` is rejected (confinement: must be
                         strictly nested, never the boundary directory itself).

    Never raises: an unresolvable / cross-volume comparison returns False (fail
    closed, the safe default for a security check).
    """
    try:
        real_path = _resolve(path)
        real_parent = _resolve(parent)
        # Windows drive/component casing drifts across APIs (env vs dialog vs
        # agent-reported paths). Fold before comparing so containment does not
        # spuriously deny an absolute path that is under the open workspace.
        if os.name == "nt":
            real_path = os.path.normcase(real_path)
            real_parent = os.path.normcase(real_parent)
        if os.path.commonpath([real_parent, real_path]) != real_parent:
            return False
        if not allow_equal and real_path == real_parent:
            return False
        return True
    except ValueError:
        return False


def is_safe_path(path: str, parent: str) -> bool:
    """True if ``path`` is inside ``parent`` (the workspace root itself counts).

    File-tool / PDF / web-download confinement wrapper around
    ``path_within(..., allow_equal=True)``. Single definition -- re-export from
    call sites; do not copy this function into other modules.
    """
    return path_within(path, parent, allow_equal=True)


def expand_home(path: str) -> str:
    """Expand a leading ``~`` to the home directory, with native separators.

    ``expanduser("~/a/b")`` keeps the forward slashes on Windows
    (``C:\\Users\\me/a/b``). ``normpath`` gives one separator style, so scope
    checks and error text see the same path the tool opens.
    """
    if not path.startswith("~"):
        return path
    return os.path.normpath(os.path.expanduser(path))


def tool_target_path(requested: str, repo: str) -> str:
    """Absolute target of a file-tool path argument.

    A leading ``~`` expands to the home directory. A relative path joins the
    workspace. File tools and the send loop use this one function, so every
    scope check sees the same path that the tool then opens.
    """
    path = expand_home(str(requested or ""))
    if os.path.isabs(path):
        from . import task_container

        if task_container.active():
            return task_container.mirror().to_local(path)
        return path
    return os.path.join(repo, path)


# Spaces that a model or a paste can put where the file name has another one.
_UNICODE_SPACES = re.compile("[\u00a0\u2000-\u200a\u202f\u205f\u3000]")
# AM/PM in either case: some locales (en_AU) write "am" (idea from pi, MIT).
# A copy of a screenshot adds " 2" or " (2)" before the extension.
_AM_PM = re.compile(r" ([AaPp][Mm])(?=\.| \(?\d+\)?\.)")


def _respellings(text: str) -> list:
    """Other spellings of a path that names nothing, in the order to try.

    macOS puts U+202F before AM/PM in screenshot names, can store names in
    NFD, and writes a typed apostrophe as U+2019. A model types plain forms.
    """
    out = []
    for base in (text, _UNICODE_SPACES.sub(" ", text)):
        am_pm = _AM_PM.sub("\u202f\\1", base)
        for spaced in (base, am_pm):
            for quoted in (spaced, spaced.replace("'", "\u2019")):
                for variant in (quoted, unicodedata.normalize("NFD", quoted)):
                    if variant != text and variant not in out:
                        out.append(variant)
    return out


def existing_respelling(requested: str, repo: str) -> Optional[str]:
    """Target of the first respelling of ``requested`` that exists, else None.

    Only the requested text changes, never the workspace or home part.
    """
    for variant in _respellings(str(requested or "")):
        target = tool_target_path(variant, repo)
        if os.path.lexists(target):
            return target
    return None


def _strip_file_uri(raw: str) -> str:
    """Normalize ``file://`` / ``file:///C:/...`` forms to a filesystem path."""
    text = (raw or "").strip()
    if not text.lower().startswith("file:"):
        # A space at the edge of a name is a part of the name.
        return raw or ""
    rest = text[5:]
    if rest.startswith("//"):
        rest = rest[2:]
    # file:///C:/foo → C:/foo (keep leading slash for POSIX /home/...)
    if len(rest) >= 2 and rest[1] == ":" and rest[0] == "/":
        rest = rest[1:]
    elif len(rest) >= 3 and rest[0] == "/" and rest[2] == ":" and rest[1].isalpha():
        rest = rest[1:]
    return rest


def _looks_absolute(path: str) -> bool:
    """True for POSIX abs, Windows drive abs, or UNC — including forward slashes."""
    if not path:
        return False
    if os.path.isabs(path):
        return True
    if len(path) >= 3 and path[1] == ":" and path[2] in "/\\":
        return True
    if path.startswith("\\\\") or path.startswith("//"):
        return True
    return False


def is_git_restricted_path(rel_posix: str) -> bool:
    """True when a repo-relative path targets the ``.git`` directory itself.

    Matches ``.git`` and ``.git/...`` only — not ``.gitignore`` or ``.github``.
    """
    parts = [p for p in rel_posix.replace("\\", "/").split("/") if p and p != "."]
    # Case-insensitive volumes (APFS, NTFS) open ``.GIT/hooks`` as ``.git/hooks``.
    return any(p.casefold() == ".git" for p in parts)


def targets_git_dir(path: str, parent: str) -> bool:
    """True when ``path`` under ``parent`` is in a ``.git`` directory.

    Checks the path as given and with symlinks resolved, so a link that
    points into ``.git`` is caught. Fails closed when the path cannot be
    resolved.
    """
    try:
        candidates = (
            os.path.relpath(os.path.abspath(path), os.path.abspath(parent)),
            os.path.relpath(_resolve(path), _resolve(parent)),
        )
    except ValueError:
        return True
    return any(is_git_restricted_path(rel) for rel in candidates)


def git_toplevel(repo: str) -> Optional[str]:
    """Return the git work-tree toplevel containing ``repo``, or None.

    Uses ``git rev-parse --show-toplevel``. When the open workspace is a nested
    subdirectory of a larger clone, callers can widen *read* roots to this
    toplevel while keeping writes confined to ``repo``. Results are cached by
    resolved path (including a negative cache when not inside a work tree).
    """
    if not repo:
        return None
    try:
        key = _resolve(repo)
    except Exception:
        key = os.path.normpath(os.path.abspath(repo))
    hit, cached = _git_toplevel_cache_get(key)
    if hit:
        return cached
    toplevel: Optional[str] = None
    try:
        proc = subprocess.run(
            ["git", "-C", key, *git_extra_args(), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            env=git_spawn_env(),
        )
        if proc.returncode == 0:
            out = (proc.stdout or "").strip()
            if out:
                toplevel = _resolve(out)
    except Exception:
        toplevel = None
    _git_toplevel_cache_put(key, toplevel)
    return toplevel


def canonical_workspace_path(path: str) -> str:
    """Adopt Git's root spelling only when ``path`` is that exact directory."""
    if not path:
        return ""
    normalized = os.path.normpath(os.path.abspath(path))
    top = git_toplevel(normalized)
    if top:
        try:
            if os.path.samefile(normalized, top):
                return top
        except OSError:
            pass
    return normalized


def opened_workspace_path(path: str) -> str:
    """The one absolute spelling of a folder that becomes a workspace."""
    found = canonical_workspace_path(path)
    # After a link, ".." can lead to another folder than the text says.
    return found if same_workspace_path(found, path) else os.path.realpath(path)


def research_folder(state_dir: str) -> str:
    """The folder of workers that need the internet and no project. It stays empty."""
    return os.path.join(str(state_dir), "research")


def same_workspace_path(a: str, b: str) -> bool:
    """True when two existing paths identify the same physical workspace."""
    if not a or not b:
        return False
    if a == b:
        return True
    try:
        if os.path.samefile(a, b):
            return True
    except (OSError, ValueError):  # ValueError: a NUL in the path.
        pass
    try:
        return os.path.normcase(_resolve(a)) == os.path.normcase(_resolve(b))
    except Exception:
        return False


def resolve_workspace_path(repo: str, user_path: str) -> tuple[str, str]:
    """Resolve a user/editor path to ``(absolute_path, repo_relative_posix)``.

    Accepts workspace-relative paths **or** absolute paths that fall under
    ``repo``. Normalizes separators and uses the same resolve/containment
    rules as ``path_within``. Raises ``ValueError`` when the path is missing
    or escapes the workspace.
    """
    raw = _strip_file_uri(user_path)
    if not raw.strip():
        raise ValueError("Missing path")
    if not repo:
        raise ValueError("No open workspace")

    repo_abs = _resolve(repo)

    if _looks_absolute(raw):
        abs_path = _resolve(raw)
    else:
        abs_path = _resolve(
            os.path.join(repo_abs, raw.replace("/", os.sep).replace("\\", os.sep))
        )

    if not path_within(abs_path, repo_abs, allow_equal=True):
        raise ValueError("Access denied: path escapes workspace")

    try:
        rel = os.path.relpath(abs_path, repo_abs)
    except ValueError as exc:
        raise ValueError("Access denied: path escapes workspace") from exc
    rel_posix = rel.replace("\\", "/")
    if rel_posix == ".." or rel_posix.startswith("../"):
        raise ValueError("Access denied: path escapes workspace")
    if rel_posix == ".":
        rel_posix = ""
    return abs_path, rel_posix


def resolve_workspace_entry(repo: str, user_path: str) -> tuple[str, str]:
    """``resolve_workspace_path`` for a delete or a rename: a link at the end of
    the path is the link itself, not its target."""
    raw = _strip_file_uri(user_path)
    if not raw.strip() or not repo:
        return resolve_workspace_path(repo, user_path)
    full = raw if _looks_absolute(raw) else os.path.join(_resolve(repo), raw.replace("\\", "/"))
    parent, name = os.path.split(full.rstrip("/"))
    if name in ("", ".", ".."):
        return resolve_workspace_path(repo, user_path)
    if os.name == "nt" and name != name.rstrip(" ."):
        # Windows cuts that end, so the call would change the file with the shorter name.
        raise ValueError("Windows cannot use a name that ends with a space or a dot")
    if not os.path.islink(os.path.join(_resolve(parent), name)):
        found, rel = resolve_workspace_path(repo, full)
        # Windows gives the name on the disk: other letters, or another hard link of the file.
        if os.path.basename(found) == name or not rel or is_git_restricted_path(rel):
            return found, rel
    parent_abs, parent_rel = resolve_workspace_path(repo, parent)
    return os.path.join(parent_abs, name), f"{parent_rel}/{name}".lstrip("/")


def open_regular_file(path: str, mode: str = "rb", encoding: Optional[str] = None, errors: Optional[str] = None):
    """Open *path* for reading only when it is a regular file.

    A plain ``open`` of a FIFO waits for a writer, and a read of a device can
    wait for ever. The open does not wait (``O_NONBLOCK``), and the type is
    checked on the open handle, so a swap after a stat cannot get past it.
    """
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"not a regular file (FIFO, device or socket): {path}")
        return os.fdopen(fd, mode, encoding=encoding, errors=errors)
    except BaseException:
        os.close(fd)
        raise
