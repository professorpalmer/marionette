"""CodeGraph indexer runtime (peeled from ``harness.server``).

Owns background index/reindex, status resolution, staleness refresh, and the
single-indexer Popen guard. ``server.py`` re-exports historical ``_`` names
for tests and callers; inject Puppetmaster/diag/cfg via :func:`bind_deps`.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional


# ---------------------------------------------------------------------------
# In-process state (re-exported from server for tests / services wiring)
# ---------------------------------------------------------------------------

codegraph_status = "none"
codegraph_status_reason = None
codegraph_preflight = None  # dict | None
codegraph_suggested_action = None  # dict | None

# Short-TTL cache for the /api/codegraph status payload, keyed by repo path.
codegraph_status_cache: dict = {}  # repo -> (monotonic_expiry, payload_dict)
CODEGRAPH_STATUS_TTL = 30.0  # seconds
# After an indexer failure, suppress GET auto-reindex for this many seconds.
codegraph_fail_until: dict = {}  # repo -> monotonic timestamp

# Handle to the in-flight CodeGraph indexer: (repo_path, Popen) | None.
codegraph_index_proc = None  # tuple[str, Any] | None
# The starts that did not reach the indexer process yet.
codegraph_index_starting = 0
# The folder whose index is made from nothing now. An update of an index that is
# there is no "indexing": the old index answers until the new one is ready.
codegraph_building_repo = None  # str | None
# A folder with no index that was opened while the indexer ran for another one.
codegraph_waiting_repo = None  # str | None
INDEX_TIMEOUT_S = 1800
_exit_kill_registered = False


def _kill_running_indexer() -> None:
    entry = codegraph_index_proc
    if entry is not None and entry[1].poll() is None:
        from ..command_policy import kill_process_group
        kill_process_group(entry[1])


def _register_exit_kill() -> None:
    # The indexer runs in its own group, outside what Electron signals on quit.
    global _exit_kill_registered
    if not _exit_kill_registered:
        import atexit
        atexit.register(_kill_running_indexer)
        _exit_kill_registered = True
codegraph_index_lock = threading.Lock()

# Debounce: never re-check staleness more than once per this interval per repo.
codegraph_stale_check_at: dict = {}  # repo -> monotonic timestamp of last check
CODEGRAPH_STALE_DEBOUNCE = 20.0  # seconds

startup_index_fired = False


@dataclass
class CodegraphIndexDeps:
    """Server-side deps the indexer must not import from ``harness.server``."""

    puppetmaster_available: Callable[[], bool]
    puppetmaster_cmd: Callable[..., list]
    diag: Callable[..., Any]
    get_state_dir: Callable[[], str]
    get_repo: Callable[[], Optional[str]]
    is_home_workspace: Callable[[str], bool] = lambda _path: False


_deps: Optional[CodegraphIndexDeps] = None


def bind_deps(deps: CodegraphIndexDeps) -> None:
    """Wire server callables once during server module import."""
    global _deps
    _deps = deps


def _require_deps() -> CodegraphIndexDeps:
    if _deps is None:
        raise RuntimeError("codegraph_index.bind_deps() was not called")
    return _deps


def codegraph_indexed(repo_path: str) -> bool:
    """True only when a built CodeGraph DB exists for the repo.

    The `.codegraph/` directory alone is NOT proof of an index: `codegraph init`
    writes `config.json` there before any indexing, and `codegraph status` hangs
    on a config-only checkout (no DB) until it times out -- which surfaced as
    "unsupported" on fresh installs. Gate on the actual DB file so an init'd-but-
    unindexed checkout is treated as needing an index, not as ready.
    """
    try:
        return os.path.isfile(os.path.join(repo_path, ".codegraph", "codegraph.db"))
    except Exception:
        return False


def auto_index_refused(repo_path: str) -> Optional[str]:
    """Why CodeGraph must not index ``repo_path``, or None.

    Marionette Home holds chats with no project folder. The user's home folder
    and its parents are not one project, and a walk of them is very large.
    """
    if not repo_path:
        return None
    try:
        if _require_deps().is_home_workspace(repo_path):
            return "Marionette Home is not a code project. CodeGraph does not index it."
    except Exception:
        pass
    try:
        path = os.path.normcase(os.path.realpath(repo_path))
        home = os.path.normcase(os.path.realpath(os.path.expanduser("~")))
        if path == home or home.startswith(path.rstrip(os.sep) + os.sep):
            return "CodeGraph does not index your home folder. Open a project folder."
    except Exception:
        pass
    return None


def _mark_index_fresh(repo_path: str, started: float) -> None:
    """Stamp ``.codegraph`` with the index start time.

    ``codegraph_is_stale`` compares tree mtimes with this directory. The
    indexer writes ``codegraph.db`` in place, so the directory kept the time of
    its first creation: after the first later edit, each check found the tree
    stale and started a full index again (568 starts for one repo in one log).
    The start time, not the end time, keeps edits made during the run stale.
    """
    try:
        os.utime(os.path.join(repo_path, ".codegraph"), (started, started))
    except Exception as e:
        _require_deps().diag("server.codegraph_mark_fresh", e)


def codegraph_index_alive() -> bool:
    """True from the first check of a start until the waiter wrote the result."""
    return codegraph_index_starting > 0 or _indexer_runs()


def _indexer_runs() -> bool:
    p = codegraph_index_proc
    if p is None:
        return False
    try:
        return p[1].poll() is None or getattr(p[1], "result_pending", False)
    except Exception:
        return False


def codegraph_index_log_path() -> str:
    state = _require_deps().get_state_dir() or os.path.expanduser("~/.pmharness/state")
    try:
        os.makedirs(state, exist_ok=True)
    except Exception:
        pass
    return os.path.join(state, "codegraph-index.log")


def codegraph_api_payload(repo, status=None):
    """Shared /api/codegraph fields (reason, preflight, suggested_action)."""
    st = status if status is not None else (get_codegraph_status(repo) if repo else "none")
    return {
        "indexed": bool(repo and codegraph_indexed(repo)),
        "status": st,
        "reason": codegraph_status_reason,
        "preflight": codegraph_preflight,
        "suggested_action": codegraph_suggested_action,
        "repo": repo or "",
    }


def codegraph_tail_log(max_chars: int = 800) -> str:
    path = codegraph_index_log_path()
    try:
        if not os.path.isfile(path):
            return ""
        with open(path, encoding="utf-8", errors="replace") as f:
            data = f.read()
        if len(data) <= max_chars:
            return data.strip()
        return data[-max_chars:].strip()
    except Exception:
        return ""


def prepare_codegraph_scope(repo_path: str) -> dict:
    """Run preflight and name the scope to use when the workspace is too wide.

    Returns the preflight dict and updates globals for API/UI. Does not start
    the indexer. Verdict ``unlikely`` means callers should NOT start a full
    index; ``scope_recommended`` / ``ok`` may proceed. The excludes go into a
    file of the user's project, so only the user's own press writes them.
    """
    global codegraph_status, codegraph_status_reason
    global codegraph_preflight, codegraph_suggested_action
    from ..codegraph_preflight import preflight_workspace

    pre = preflight_workspace(repo_path)
    codegraph_preflight = pre
    codegraph_suggested_action = None
    verdict = pre.get("verdict") or "ok"

    if verdict == "unlikely":
        codegraph_status = "needs_scope"
        codegraph_status_reason = pre.get("reason") or (
            "Workspace has almost no indexable source under a huge tree."
        )
        roots = pre.get("suggested_roots") or []
        excludes = pre.get("suggested_excludes") or []
        if roots:
            codegraph_suggested_action = {
                "kind": "open_subdir",
                "path": os.path.join(repo_path, roots[0]),
                "excludes": excludes,
            }
        elif excludes:
            codegraph_suggested_action = {
                "kind": "write_excludes",
                "excludes": excludes,
            }
        return pre

    if verdict == "scope_recommended":
        codegraph_status_reason = pre.get("reason") or (
            "Large install detected. Apply the asset excludes to index only the source."
        )
        roots = pre.get("suggested_roots") or []
        if roots:
            codegraph_suggested_action = {
                "kind": "open_subdir",
                "path": os.path.join(repo_path, roots[0]),
                "excludes": pre.get("suggested_excludes") or [],
            }
        else:
            codegraph_suggested_action = {
                "kind": "write_excludes",
                "excludes": pre.get("suggested_excludes") or [],
            }
        # Still index: do not leave the user on needs_scope.
        return pre

    return pre


def _owns_index(proc) -> bool:
    with codegraph_index_lock:
        return bool(codegraph_index_proc and codegraph_index_proc[1] is proc)


def index_codegraph_bg(repo_path: str, *, quiet: bool = False):
    """Checks the folder and starts the indexer. The checks alone can take seconds.

    ``quiet``: an index that is there stays "ready" while it takes the changed files.
    """
    global codegraph_index_starting, codegraph_building_repo
    with codegraph_index_lock:
        codegraph_index_starting += 1
    try:
        _start_indexer(repo_path, quiet)
    finally:
        with codegraph_index_lock:
            codegraph_index_starting -= 1
            if not codegraph_index_starting and not _indexer_runs():
                codegraph_building_repo = None


def _start_indexer(repo_path: str, quiet: bool = False):
    global codegraph_status, codegraph_status_reason, codegraph_status_cache
    global codegraph_preflight, codegraph_suggested_action
    global codegraph_index_proc, codegraph_building_repo, codegraph_waiting_repo
    # The advice for the folder before this one.
    codegraph_preflight = codegraph_suggested_action = None
    deps = _require_deps()
    if not deps.puppetmaster_available():
        codegraph_status = "unsupported"
        codegraph_status_reason = "puppetmaster not found -- codegraph/swarm unavailable"
        return

    refused = auto_index_refused(repo_path)
    if refused:
        codegraph_status = "none"
        codegraph_status_reason = refused
        codegraph_status_cache.pop(repo_path, None)
        return

    # Missing/moved workspace: fail once with a clear reason. Spawning with a
    # bad cwd on Windows surfaces as WinError 2/267 and the GET self-heal loop
    # used to re-kick forever, stuffing codegraph-index.log into the panel.
    if not repo_path or not os.path.isdir(repo_path):
        codegraph_status = "unsupported"
        codegraph_status_reason = (
            f"Workspace path is missing or not a directory: {repo_path or '(empty)'}. "
            "Open Folder on the real path (e.g. C:\\Ashita or C:\\Ashita\\addons) "
            "and Remove the phantom from Projects."
        )
        if repo_path:
            codegraph_status_cache.pop(repo_path, None)
        return

    # Claim INDEXING immediately -- before preflight -- so /api/workspace/open
    # and status polls never flash UNSUPPORTED while scope prep runs. Preflight
    # may still override to needs_scope / unsupported on real failures.
    quiet = quiet and codegraph_indexed(repo_path) and repo_path not in codegraph_fail_until
    busy_status = "ready" if quiet else "indexing"
    codegraph_status = busy_status
    with codegraph_index_lock:
        if not quiet and not _indexer_runs():
            codegraph_building_repo = repo_path
    codegraph_status_reason = None
    codegraph_status_cache.pop(repo_path, None)

    # Preflight before spawning: avoid a doomed 10-minute walk of game assets.
    # A folder with an index passed this check before, or the user said yes.
    try:
        pre = {"verdict": "ok"} if quiet else prepare_codegraph_scope(repo_path)
    except Exception as e:
        deps.diag("server.codegraph_preflight", e)
        pre = {"verdict": "ok"}
    if (pre.get("verdict") or "") == "unlikely":
        # Do not start indexer; status already needs_scope with reason.
        codegraph_status_cache.pop(repo_path, None)
        return

    # Guard against a second indexer while one is already running -- concurrent
    # codegraph indexers collide on the same SQLite (lock-busy) and wedge the panel.
    with codegraph_index_lock:
        if _indexer_runs():
            codegraph_status = busy_status
            if codegraph_index_proc[0] != repo_path and not codegraph_indexed(repo_path):
                codegraph_waiting_repo = repo_path
            return
        codegraph_status = busy_status
        if not codegraph_status_reason:
            codegraph_status_reason = None
        # Invalidate any cached status for this repo so the panel does not show
        # stale "ready" stats while a fresh (re)index is running.
        codegraph_status_cache.pop(repo_path, None)
        failed_before = codegraph_fail_until.pop(repo_path, None) is not None
        # "init" does nothing in a folder that has an index. "sync" reads the
        # changed files. After a failure, "index" makes a whole new one.
        if not codegraph_indexed(repo_path):
            command = ("init", "--index")
        else:
            command = ("index",) if failed_before else ("sync",)
        log_path = codegraph_index_log_path()
        try:
            import subprocess
            log_f = open(log_path, "a", encoding="utf-8", errors="replace")
            log_f.write(f"\n--- codegraph {' '.join(command)} @ {repo_path} ---\n")
            log_f.flush()
            # A new folder changes the time of the project. Make it before the
            # start time, or the new index counts as old at once.
            os.makedirs(os.path.join(repo_path, ".codegraph"), exist_ok=True)
            # A file time is finer than the clock of Python on Windows (steps of 15 ms).
            index_started = max(time.time(), os.path.getmtime(repo_path))
            popen_kwargs: dict = {
                "cwd": repo_path,
                "stdout": log_f,
                "stderr": subprocess.STDOUT,
            }
            # Own process group: the CLI spawns a Node indexer, and a timeout
            # must stop that grandchild too, not just the Python parent.
            if os.name == "nt":
                # Explicit CREATE_NO_WINDOW in addition to win_console's
                # process-wide Popen default (defense-in-depth).
                popen_kwargs["creationflags"] = (
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
            else:
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(
                deps.puppetmaster_cmd("codegraph", *command),
                **popen_kwargs,
            )
            # A poll before the note of a failure would start the next indexer at once.
            proc.result_pending = True
            codegraph_building_repo = None if quiet else repo_path
            codegraph_index_proc = (repo_path, proc)
            _register_exit_kill()
            try:
                from ..worktrees import bind_worktree_subprocess

                bind_worktree_subprocess(repo_path, proc, kind="indexer")
            except Exception:
                pass
        except Exception as e:
            codegraph_status = "unsupported"
            codegraph_status_reason = f"failed to start indexer: {e}"
            codegraph_fail_until[repo_path] = time.monotonic() + 120.0
            return

    # After scope/excludes, allow a longer run; still a backstop so a wedged
    # process cannot pin the panel forever.
    index_timeout = INDEX_TIMEOUT_S

    def wait_and_update():
        global codegraph_status, codegraph_status_reason, codegraph_index_proc
        global codegraph_suggested_action, codegraph_building_repo, codegraph_waiting_repo
        timed_out = ready = False
        waiting = None
        try:
            proc.wait(timeout=index_timeout)
            if not _owns_index(proc):
                # A newer indexer owns the shared status. Its result wins.
                return
            if proc.returncode == 0 and codegraph_indexed(repo_path):
                _mark_index_fresh(repo_path, index_started)
                codegraph_status = "ready"
                codegraph_status_reason = None
                ready = True
            elif proc.returncode == 0:
                codegraph_status = "unsupported"
                codegraph_status_reason = (
                    "Indexer exited 0 but no codegraph.db was written. "
                    + (codegraph_tail_log(max_chars=400) or "See codegraph-index.log.")
                )
                codegraph_fail_until[repo_path] = time.monotonic() + 120.0
            else:
                codegraph_status = "unsupported"
                # One clean failure line — do not dump the whole repeated log.
                tail = codegraph_tail_log(max_chars=400)
                # Prefer the last non-empty line of the tail.
                last_line = ""
                if tail:
                    for line in reversed(tail.splitlines()):
                        if line.strip():
                            last_line = line.strip()
                            break
                codegraph_status_reason = (
                    f"Indexer failed (exit {proc.returncode}). "
                    + (last_line or "See ~/.pmharness/state/codegraph-index.log.")
                )
                # Back off auto-reindex for this path so GET polling cannot
                # restart a doomed indexer every few seconds.
                codegraph_fail_until[repo_path] = time.monotonic() + 120.0
        except Exception:
            from ..command_policy import kill_process_group
            if not _owns_index(proc):
                kill_process_group(proc)
                return
            timed_out = True
            codegraph_status = "unsupported"
            codegraph_status_reason = (
                f"Indexing timed out after {index_timeout // 60} minutes. "
                "The tree is likely still too large — open a code subdirectory "
                "or apply asset excludes, then re-index."
            )
            codegraph_fail_until[repo_path] = time.monotonic() + 120.0
            from ..command_policy import kill_process_group
            kill_process_group(proc)
        finally:
            proc.result_pending = False
            try:
                from ..worktrees import release_worktree_subprocess

                release_worktree_subprocess(repo_path, proc)
            except Exception:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            with codegraph_index_lock:
                if codegraph_index_proc and codegraph_index_proc[1] is proc:
                    codegraph_index_proc = codegraph_building_repo = None
                    waiting, codegraph_waiting_repo = codegraph_waiting_repo, None
            codegraph_status_cache.pop(repo_path, None)
            if timed_out:
                codegraph_suggested_action = {
                    "kind": "write_excludes",
                    "excludes": (pre.get("suggested_excludes") if isinstance(pre, dict) else None) or [],
                }
        if ready:
            prewarm_codegraph_context(repo_path)
        if waiting and not codegraph_indexed(waiting):
            index_codegraph_bg(waiting)

    threading.Thread(target=wait_and_update, daemon=True).start()


def reindex_codegraph_bg(repo_path: str, *, quiet: bool = False):
    global codegraph_status, codegraph_status_reason
    deps = _require_deps()
    if not deps.puppetmaster_available():
        codegraph_status = "unsupported"
        codegraph_status_reason = "puppetmaster not found -- codegraph/swarm unavailable"
        return
    # Force a fresh preflight + index (same path as init).
    index_codegraph_bg(repo_path, quiet=quiet)


def get_codegraph_status(repo_path: str) -> str:
    """Resolve CodeGraph badge status for ``repo_path``.

    ``unsupported`` is reserved for confirmed failures (PM missing, path
    missing, indexer failed with a reason). The transient empty-index case
    (PM available, path exists, no DB yet, no failure reason) returns
    ``indexing`` so the LeftRail never flashes UNSUPPORTED before the
    indexer starts.
    """
    global codegraph_status, codegraph_status_reason
    deps = _require_deps()
    if not repo_path:
        return "none"
    if auto_index_refused(repo_path):
        return "none"
    if not deps.puppetmaster_available():
        codegraph_status = "unsupported"
        return "unsupported"
    if not os.path.isdir(repo_path):
        codegraph_status = "unsupported"
        return "unsupported"
    # Self-heal: trust "indexing" while the indexer is alive OR while we are
    # still in preflight/spawn (status=indexing but proc not assigned yet).
    # Demoting that window to unsupported caused the LeftRail UNSUPPORTED flash.
    alive = codegraph_index_alive()
    building = codegraph_building_repo if alive else None
    if building == repo_path:
        return "indexing"
    if building and codegraph_indexed(repo_path):
        # Another folder gets its index.
        return "ready"
    if codegraph_status == "indexing":
        if alive:
            return "indexing"
        if codegraph_indexed(repo_path):
            codegraph_status = "ready"
            return "ready"
        # Proc handle present but dead => indexer exited without a DB.
        if codegraph_index_proc is not None:
            codegraph_status = "unsupported"
            if not codegraph_status_reason:
                codegraph_status_reason = "Indexer stopped before writing codegraph.db"
            return "unsupported"
        # No proc yet (preflight / about to spawn) -- stay indexing.
        return "indexing"
    if codegraph_status == "needs_scope" and not codegraph_indexed(repo_path):
        return "needs_scope"
    if codegraph_indexed(repo_path):
        codegraph_status = "ready"
        return "ready"
    # Confirmed failure with a reason sticks; bare default / empty-index does not.
    if codegraph_status == "unsupported" and codegraph_status_reason:
        return "unsupported"
    # Transient: PM ok, path ok, not indexed yet — never flash unsupported.
    if codegraph_status not in ("indexing", "pending"):
        codegraph_status = "indexing"
    return "indexing"


def codegraph_is_stale(repo_path: str) -> bool:
    """True if the working tree has changed since the .codegraph index was built.

    Detects edits AND deletions: we compare the index mtime against the newest
    mtime of (a) every source FILE and (b) every DIRECTORY. Directory mtimes are
    the key to catching deletions/renames -- removing a file bumps its parent
    dir's mtime even though no surviving file looks newer (the original bug:
    deleted files left the index referencing ghosts while this returned False).
    """
    try:
        codegraph_path = os.path.join(repo_path, ".codegraph")
        if not os.path.exists(codegraph_path):
            return False
        cg_mtime = os.path.getmtime(codegraph_path)
        # The same lists as the indexer: an edit of any indexed language is seen, and no other one.
        from ..codegraph_preflight import INDEXABLE_EXTENSIONS as extensions, _SKIP_DIR_NAMES as skip_dirs

        for root, dirs, files in os.walk(repo_path):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            # (b) directory mtime -- catches deletions/renames/additions in this dir
            try:
                if os.path.getmtime(root) > cg_mtime:
                    return True
            except Exception:
                pass
            # (a) source file mtime -- catches in-place edits
            for file in files:
                _, ext = os.path.splitext(file)
                if ext.lower() in extensions:
                    try:
                        if os.path.getmtime(os.path.join(root, file)) > cg_mtime:
                            return True
                    except Exception:
                        pass
    except Exception:
        pass
    return False


def prewarm_codegraph_context(repo_path: str) -> None:
    """Start Puppetmaster's warm explore helper so the first turn skips its start-up.

    Puppetmaster before 1.27.32 has no helper; that is a quiet no-op.
    """
    try:
        from puppetmaster import codegraph as _pm_codegraph

        prewarm = getattr(_pm_codegraph, "prewarm_codegraph_context", None)
        if callable(prewarm):
            prewarm(repo_path)
    except Exception:
        pass


def maybe_refresh_codegraph(repo_path: str, *, force: bool = False) -> None:
    """Debounced, background staleness-driven reindex. Safe to call on every turn
    and on session switch -- the debounce + the indexing-guard ensure it never
    thrashes. force=True bypasses the debounce and fail-until backoff (e.g. an
    explicit user action)."""
    if not repo_path or auto_index_refused(repo_path):
        return
    import time as _time
    now = _time.monotonic()
    if not force:
        last = codegraph_stale_check_at.get(repo_path)
        if last is not None and (now - last) < CODEGRAPH_STALE_DEBOUNCE:
            return
        # Honor indexer failure backoff so chat-turn refresh cannot defeat the
        # GET /api/codegraph fail-until window and thrash a doomed reindex.
        fail_until = float(codegraph_fail_until.get(repo_path) or 0.0)
        if fail_until > now:
            return
    codegraph_stale_check_at[repo_path] = _time.monotonic()

    def worker():
        global codegraph_status_reason
        if codegraph_status == "indexing" or codegraph_index_alive():
            return
        if codegraph_is_stale(repo_path):
            codegraph_status_reason = "files changed -- refreshing index"
            reindex_codegraph_bg(repo_path, quiet=True)
        else:
            prewarm_codegraph_context(repo_path)
    try:
        threading.Thread(target=worker, daemon=True).start()
    except Exception as e:
        _require_deps().diag("server.codegraph_stale_check_thread", e)


def maybe_auto_index_codegraph():
    global startup_index_fired, codegraph_status, codegraph_status_reason
    if startup_index_fired:
        return
    startup_index_fired = True

    deps = _require_deps()
    repo = deps.get_repo()
    if repo and os.path.isdir(repo):
        if not deps.puppetmaster_available():
            codegraph_status = "unsupported"
            codegraph_status_reason = "puppetmaster not found -- codegraph/swarm unavailable"
            return

        if codegraph_indexed(repo):
            codegraph_status = "ready"
        else:
            # No built DB yet (fresh checkout, or init'd-but-never-indexed):
            # build it in the background so the panel comes up ready without a
            # manual re-index. `index_codegraph_bg` runs `codegraph init --index`.
            def target():
                index_codegraph_bg(repo)
            t = threading.Thread(target=target, daemon=True)
            t.start()


_REASON_UNSET = object()


def set_codegraph_status(status: str, reason: Any = _REASON_UNSET) -> None:
    """Mutate status globals (injected into SessionServices / WorkspaceServices).

    Passing only ``status`` leaves ``codegraph_status_reason`` untouched.
    Passing an explicit ``reason`` (including ``None``) updates both.
    """
    global codegraph_status, codegraph_status_reason
    codegraph_status = status
    if reason is not _REASON_UNSET:
        codegraph_status_reason = reason


def clear_active_codegraph() -> None:
    global codegraph_status, codegraph_status_reason
    codegraph_status = "none"
    codegraph_status_reason = None
