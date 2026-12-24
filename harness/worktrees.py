from __future__ import annotations

import os
import re
import json
import logging
import subprocess
import tempfile
import threading
import time
from typing import Optional

from .paths import path_within
from .secure_files import restrict_to_owner
from .diag import note as _diag
from .git_spawn import git_extra_args, git_spawn_env

logger = logging.getLogger("pmharness.worktrees")

_managed_lock = threading.Lock()
# Normalized worktree path -> {pid: kind}
# pid -> (kind, process start identity at register time, or None)
_managed_processes: dict[str, dict[int, tuple[str, Optional[str]]]] = {}


# Managed branches whose worktree a live worker of this process uses. The
# automatic cleanups (boot reaper, count limit, orphan branch prune) skip
# them: a clean tree with no registered child can still be in use.
_held_branches: set[str] = set()


def hold_branch(branch: str) -> None:
    with _managed_lock:
        _held_branches.add(branch)


def release_branch(branch: str) -> None:
    with _managed_lock:
        _held_branches.discard(branch)


def _branch_held(branch: str) -> bool:
    with _managed_lock:
        return bool(branch) and branch in _held_branches


def _normalize_worktree_path(path: str) -> str:
    try:
        return os.path.realpath(path)
    except Exception:
        return os.path.abspath(path)


def managed_worktree_root(path: str) -> Optional[str]:
    """Return the worktree root when ``path`` is under ``.pmharness-worktrees``."""
    try:
        real = _normalize_worktree_path(path)
        marker = f".pmharness-worktrees{os.sep}"
        idx = real.find(marker)
        if idx < 0:
            norm = real.replace("\\", "/")
            slash_marker = "/.pmharness-worktrees/"
            slash_idx = norm.find(slash_marker)
            if slash_idx < 0:
                return None
            root = norm[: slash_idx + len(slash_marker)]
            rest = norm[slash_idx + len(slash_marker) :]
            name = rest.split("/", 1)[0]
            if not name:
                return None
            return _normalize_worktree_path(root.replace("/", os.sep) + name)
        root = real[: idx + len(marker)]
        rest = real[idx + len(marker) :]
        name = rest.split(os.sep, 1)[0]
        if not name:
            return None
        return _normalize_worktree_path(os.path.join(root, name))
    except Exception:
        return None


def register_worktree_process(
    worktree_or_cwd: str, pid: int, *, kind: str = "worker"
) -> None:
    """Record a Marionette-spawned process tree root for orphan reaping."""
    if pid <= 1:
        return
    root = managed_worktree_root(worktree_or_cwd)
    if not root:
        return
    key = _normalize_worktree_path(root)
    with _managed_lock:
        bucket = _managed_processes.setdefault(key, {})
        bucket[int(pid)] = (kind or "worker", _start_identity(int(pid)))


def unregister_worktree_process(worktree_or_cwd: str, pid: int) -> None:
    root = managed_worktree_root(worktree_or_cwd)
    if not root:
        return
    key = _normalize_worktree_path(root)
    with _managed_lock:
        bucket = _managed_processes.get(key)
        if not bucket:
            return
        bucket.pop(int(pid), None)
        if not bucket:
            _managed_processes.pop(key, None)


def bind_worktree_subprocess(
    worktree_or_cwd: str, proc: object, *, kind: str = "worker"
) -> None:
    """Register a spawned child for registry-only reaping (spawn-site helper)."""
    pid = getattr(proc, "pid", None)
    if pid is None:
        return
    register_worktree_process(worktree_or_cwd, int(pid), kind=kind)


def release_worktree_subprocess(worktree_or_cwd: str, proc: object) -> None:
    """Drop a finished child from the registry so PID reuse cannot kill a stranger."""
    pid = getattr(proc, "pid", None)
    if pid is None:
        return
    unregister_worktree_process(worktree_or_cwd, int(pid))


def clear_worktree_process_registry(path: str) -> None:
    key = _normalize_worktree_path(path)
    with _managed_lock:
        _managed_processes.pop(key, None)


def _start_identity(pid: int) -> Optional[str]:
    try:
        from puppetmaster.proc_identity import process_identity
        return process_identity(pid)
    except Exception:
        return None


def _registered_pids_for_worktree(path: str) -> list[int]:
    """Registered pids that still name the process that was registered.

    A child that exited without release leaves its pid here, and the OS can
    give that pid to an unrelated process.
    """
    key = _normalize_worktree_path(path)
    with _managed_lock:
        entries = list(_managed_processes.get(key, {}).items())
    try:
        from puppetmaster.proc_identity import pid_reused
    except Exception:
        return [pid for pid, _ in entries]
    return [pid for pid, (_kind, identity) in entries if not pid_reused(pid, identity)]


def clear_managed_process_registry_for_tests() -> None:
    """Test helper: drop all registered worktree process provenance."""
    with _managed_lock:
        _managed_processes.clear()

def _git(repo: str, *args: str, timeout: int = 15) -> tuple[int, str, str]:
    if not repo:
        return 1, "", "No repository configured"
    p = subprocess.run(
        ["git", "-C", repo, *git_extra_args(), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=git_spawn_env(),
    )
    return p.returncode, p.stdout.strip(), p.stderr.strip()

def _is_repo(repo: str) -> bool:
    if not repo:
        return False
    rc, out, _ = _git(repo, "rev-parse", "--is-inside-work-tree")
    return rc == 0 and out == "true"

def _branch_exists(repo: str, branch: str) -> bool:
    rc, out, _ = _git(repo, "branch", "--list", branch)
    return rc == 0 and bool(out.strip())

def list_worktrees(repo: str) -> list[dict]:
    if not _is_repo(repo):
        return []
    rc, out, _ = _git(repo, "worktree", "list", "--porcelain")
    if rc != 0:
        return []
    
    worktrees = []
    current = {}
    
    for line in out.splitlines():
        line = line.strip()
        if not line:
            if current:
                worktrees.append(current)
                current = {}
            continue
        
        parts = line.split(" ", 1)
        key = parts[0]
        val = parts[1] if len(parts) > 1 else ""
        
        if key == "worktree":
            if current:
                worktrees.append(current)
            current = {
                "path": val,
                "branch": "",
                "head": "",
                "is_main": False,
                "locked": False
            }
        elif key == "HEAD" and current:
            current["head"] = val
        elif key == "branch" and current:
            branch_ref = val
            if branch_ref.startswith("refs/heads/"):
                current["branch"] = branch_ref[11:]
            elif branch_ref.startswith("refs/"):
                current["branch"] = branch_ref.split("/")[-1]
            else:
                current["branch"] = branch_ref
        elif key == "locked" and current:
            current["locked"] = True
            
    if current:
        worktrees.append(current)
        
    real_repo = os.path.realpath(repo) if repo else ""
    for wt in worktrees:
        wt_path = os.path.realpath(wt["path"])
        if real_repo and wt_path == real_repo:
            wt["is_main"] = True
            
    if worktrees and not any(wt["is_main"] for wt in worktrees):
        worktrees[0]["is_main"] = True
        
    return worktrees

def _get_managed_dir(repo: str) -> str:
    real_repo = os.path.realpath(repo)
    return os.path.abspath(os.path.join(real_repo, "..", ".pmharness-worktrees"))

def _is_confined(path: str, parent: str) -> bool:
    """True if ``path`` is STRICTLY inside ``parent`` -- a managed worktree must
    be nested within the managed dir, never the managed dir itself. Shares the
    confinement primitive with is_safe_path; see harness.paths (allow_equal is
    the only difference)."""
    return path_within(path, parent, allow_equal=False)

def _safe_branch_name(branch: str) -> str:
    safe = re.sub(r'[^a-zA-Z0-9_\-]', '_', branch)
    return safe.strip('._-')

_HALF_MADE_ENTRY = re.compile(r"failed to read \S*worktrees\S*commondir")


def add_worktree(repo: str, branch: str, base: str = "HEAD", path: Optional[str] = None) -> dict:
    if not _is_repo(repo):
        raise RuntimeError("No git repository configured or invalid repository")
    
    if branch.startswith("-") or (base and base.startswith("-")):
        raise ValueError("Invalid branch or base name (cannot start with '-')")
        
    managed_dir = _get_managed_dir(repo)
    os.makedirs(managed_dir, exist_ok=True)
    
    if path is None:
        safe_branch = _safe_branch_name(branch)
        path = os.path.join(managed_dir, safe_branch)
        # "feat/a" and "feat_a" have one safe name. The second one gets a number.
        others = {
            os.path.realpath(wt["path"]) for wt in list_worktrees(repo)
            if (wt.get("branch") or "").removeprefix("refs/heads/") != branch
        } if safe_branch else set()
        n = 2
        while os.path.realpath(path) in others:
            path = os.path.join(managed_dir, f"{safe_branch}-{n}")
            n += 1
    else:
        path = os.path.abspath(path)
    # A branch such as "_" has no safe name: its path is the folder itself.
    if not _is_confined(path, managed_dir):
        raise ValueError("Path traversal detected or path outside managed directory")
            
    for pause in (0.05, 0.1, 0.2, 0.4, 0.8, None):
        # Checked each time: a try that failed can have made the branch.
        if _branch_exists(repo, branch):
            args = ["worktree", "add", path, branch]
        else:
            args = ["worktree", "add", "-b", branch, path, base]
        rc, out, err = _git(repo, *args)
        if rc == 0:
            break
        # git also reads the entries of the other worktrees, and fails on one that another git makes at this moment.
        if pause is None or not _HALF_MADE_ENTRY.search(err or ""):
            raise RuntimeError(err or out)
        time.sleep(pause)

    try:
        cleanup_old_worktrees(
            repo, max_count=get_max_worktrees(), keep_paths=[path],
        )
    except Exception as exc:
        logger.warning("worktree cleanup after add failed for %s: %s", repo, exc)

    return {"path": path, "branch": branch}

def _taskkill_tree(pid: int) -> None:
    """Force-kill a process tree on Windows. Best-effort; never raises."""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=5,
        )
    except Exception:
        pass


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _leads_group(pid: int) -> bool:
    try:
        return os.getpgid(pid) == pid
    except OSError:
        return False


def reap_worktree_processes(path: str) -> int:
    """Terminate registered Marionette worker/indexer trees for this worktree.

    Only PIDs explicitly registered via :func:`register_worktree_process` are
    reaped. Foreign processes whose cwd happens to lie under the worktree are
    never targeted. Orphaned registered subprocesses (e.g. codegraph indexers)
    are still cleaned up before the directory is removed.
    Best-effort: never raises; returns the count signaled. Never signals
    pid<=1, this process, or its parent.
    """
    signaled = 0
    try:
        import signal as _signal
        import time as _time
        me = os.getpid()
        parent = os.getppid()
        wt_key = _normalize_worktree_path(path)
        targets = [
            pid for pid in _registered_pids_for_worktree(wt_key)
            if pid > 1 and pid != me and pid != parent
        ]
        if os.name != "posix":
            for pid in targets:
                try:
                    _taskkill_tree(pid)
                    signaled += 1
                except Exception:
                    continue
            clear_worktree_process_registry(wt_key)
            return signaled
        # The program of an index can be in a session of its own, where the
        # signal to the group of its parent does not arrive.
        from .command_policy import _descendants_outside_group
        children = {
            child: _start_identity(child)
            for pid in targets for child in _descendants_outside_group(pid)
            if child > 1 and child not in (me, parent) and child not in targets
        }
        targets += children
        # An indexer leads its own group, and the real program is its child.
        # The own group never gets a signal.
        groups = {pid for pid in targets if pid != os.getpgrp() and _leads_group(pid)}

        def send(pid: int, sig: int) -> None:
            (os.killpg if pid in groups else os.kill)(pid, sig)

        for pid in targets:
            try:
                send(pid, _signal.SIGTERM)
                signaled += 1
            except Exception:
                continue
        if targets:
            _time.sleep(0.6)
            survivors = set(_registered_pids_for_worktree(wt_key))
            for pid in targets:
                if pid in children:
                    # Another program can have the number of a child that ended.
                    if not children[pid] or _start_identity(pid) != children[pid]:
                        continue
                    survivors.add(pid)
                # A group can outlive its leader. While it does, the system
                # gives its number to no new process.
                if pid not in survivors and (pid not in groups or _pid_exists(pid)):
                    continue
                try:
                    send(pid, 0)          # still alive?
                    send(pid, _signal.SIGKILL)
                except Exception:
                    continue
        clear_worktree_process_registry(wt_key)
    except Exception:
        return signaled
    return signaled


def remove_worktree(repo: str, path: str, force: bool = False) -> None:
    managed_dir = _get_managed_dir(repo)
    path = os.path.abspath(path)
    if not _is_confined(path, managed_dir):
        raise ValueError("Path traversal detected or path outside managed directory")

    if not force:
        # Git's own non-force removal protects tracked/untracked changes but
        # permits ignored files. Check those too before any process teardown.
        rc, out, err = _git(path, "status", "--porcelain", "--untracked-files=all", "--ignored")
        if rc != 0:
            raise RuntimeError(err or "Could not inspect worktree")
        if out:
            raise RuntimeError("Tracked, untracked, or ignored changes")

    # Reap orphaned subprocesses (e.g. codegraph indexers) whose cwd is inside
    # this worktree BEFORE git yanks the directory out from under them, so they
    # do not survive as init-reparented zombies. Never let a reap failure block
    # the actual worktree removal.
    try:
        reap_worktree_processes(path)
    except Exception as exc:
        logger.warning("worktree reaper failed for %s: %s", path, exc)

    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(path)
    
    rc, out, err = _git(repo, *args)
    if rc != 0:
        raise RuntimeError(err or out)

def prune_worktrees(repo: str) -> None:
    rc, out, err = _git(repo, "worktree", "prune")
    if rc != 0:
        raise RuntimeError(err or out)

_WORKTREES_JSON = os.path.join(os.path.expanduser("~/.pmharness"), "worktrees.json")

def get_max_worktrees() -> int:
    if os.path.exists(_WORKTREES_JSON):
        try:
            with open(_WORKTREES_JSON, "r", encoding="utf-8") as f:
                data = json.load(f)
                return int(data.get("max_worktrees", 25))
        except Exception as exc:
            logger.warning("failed to read max_worktrees from %s: %s", _WORKTREES_JSON, exc)
    return 25

def set_max_worktrees(max_count: int) -> None:
    os.makedirs(os.path.dirname(_WORKTREES_JSON), exist_ok=True)
    try:
        temp_fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(_WORKTREES_JSON))
        with os.fdopen(temp_fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"max_worktrees": max_count}, f)
        os.replace(temp_path, _WORKTREES_JSON)
        if not restrict_to_owner(_WORKTREES_JSON):
            _diag("secure_files.restrict_failed", msg=_WORKTREES_JSON)
    except Exception as exc:
        logger.warning("failed to persist max_worktrees to %s: %s", _WORKTREES_JSON, exc)

def _remove_automatic_worktree(repo: str, wt: dict) -> str:
    """Remove an idle, clean managed tree; return a reason when it is kept."""
    path = wt["path"]
    if wt.get("is_main"):
        return "Active or main checkout"
    if _branch_held((wt.get("branch") or "").strip()):
        return "In use by a live worker"
    if wt.get("locked"):
        return "Locked worktree"
    if not _is_confined(path, _get_managed_dir(repo)):
        return "Outside managed directory"
    if _registered_pids_for_worktree(path):
        return "Registered worker processes"
    try:
        remove_worktree(repo, path, force=False)
    except Exception as exc:
        return str(exc)
    return ""


def cleanup_old_worktrees(repo: str, max_count: int = 25, *, keep_paths=()) -> dict:
    """Best-effort soft limit; protected trees can keep the count above it."""
    non_main = [wt for wt in list_worktrees(repo) if not wt["is_main"]]
    remaining = len(non_main)
    removed = []
    skipped = []
    keep = {_normalize_worktree_path(path) for path in keep_paths}

    def get_mtime(wt):
        try:
            return os.path.getmtime(wt["path"])
        except OSError:
            return 0

    for wt in sorted(non_main, key=get_mtime):
        if remaining <= max_count:
            break
        path = wt["path"]
        reason = ("Newly created worktree" if _normalize_worktree_path(path) in keep
                  else _remove_automatic_worktree(repo, wt))
        if reason:
            skipped.append({"path": path, "reason": reason})
        else:
            removed.append(path)
            remaining -= 1
    return {"removed": removed, "count": len(removed), "skipped": skipped,
            "remaining": remaining}


def _is_managed_worktree(wt: dict) -> bool:
    """True for pmedit-/pmworker- scratch trees, never the main checkout."""
    if not wt or wt.get("is_main"):
        return False
    branch = (wt.get("branch") or "").strip()
    if _is_managed_branch_name(branch):
        return True
    name = os.path.basename(os.path.normpath(wt.get("path") or ""))
    return _is_managed_branch_name(name)


def reap_stale_managed_worktrees(repo: str, max_age_seconds: float = 0) -> dict:
    """Remove leftover managed worktrees after a crash or forgotten teardown.

    Only ``pmedit-*`` / ``pmworker-*`` trees under the managed directory are
    eligible. The main checkout, locked trees, user-named worktrees, and any
    tree with a still-registered live pid are left alone. ``max_age_seconds=0``
    (boot) considers every leftover; a positive age keeps recent in-session
    trees. Dirty trees, including ignored files, are reported in ``skipped``.
    """
    if not repo or not _is_repo(repo):
        return {"removed": [], "count": 0, "skipped": []}

    now = time.time()
    removed: list[str] = []
    skipped: list[dict] = []
    for wt in list_worktrees(repo):
        path = (wt.get("path") or "").strip()
        if not path or not _is_managed_worktree(wt):
            continue
        if max_age_seconds > 0:
            try:
                age = now - os.path.getmtime(path)
            except OSError:
                age = max_age_seconds + 1
            if age < max_age_seconds:
                continue
        reason = _remove_automatic_worktree(repo, wt)
        if reason:
            skipped.append({"path": path, "reason": reason})
            logger.info("kept stale managed worktree %s: %s", path, reason)
        else:
            removed.append(os.path.abspath(path))

    if removed:
        try:
            prune_orphan_edit_branches(repo)
        except Exception as exc:
            logger.warning("failed to prune orphan edit branches after reap: %s", exc)
    return {"removed": removed, "count": len(removed), "skipped": skipped}


_MANAGED_BRANCH_PREFIXES = ("pmedit-", "pmworker-")
_PROTECTED_BRANCHES = frozenset({"main", "master", "dev"})


def _is_managed_branch_name(branch: str) -> bool:
    return bool(branch) and branch.startswith(_MANAGED_BRANCH_PREFIXES)


def _is_stale_release_branch_name(branch: str) -> bool:
    return bool(branch) and branch.startswith("release/v0.9.")


def _current_branch(repo: str) -> str:
    rc, out, _ = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if rc != 0:
        return ""
    name = (out or "").strip()
    return "" if name == "HEAD" else name


def _upstream_gone_names(repo: str) -> set:
    rc, out, _ = _git(
        repo,
        "for-each-ref",
        "--format=%(refname:short)%09%(upstream:track)",
        "refs/heads",
    )
    if rc != 0:
        return set()
    gone = set()
    for line in (out or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip() == "[gone]":
            name = parts[0].strip()
            if name:
                gone.add(name)
    return gone


def _prune_stale_origin_refs(repo: str) -> None:
    """Drop origin/* tracking refs GitHub already deleted (best-effort)."""
    try:
        _git(repo, "remote", "prune", "origin", timeout=10)
    except Exception:
        pass


def _is_deletable_leftover_branch(branch: str, remote: set, gone: set) -> bool:
    if not branch or branch in _PROTECTED_BRANCHES:
        return False
    if _is_managed_branch_name(branch):
        return True
    if branch in gone:
        return True
    if branch == "dest" and branch not in remote:
        return True
    if branch.startswith("absorb/") and branch not in remote:
        return True
    if _is_stale_release_branch_name(branch) and branch not in remote:
        return True
    return False


def delete_branch(
    repo: str,
    branch: str,
    raise_on_error: bool = False,
    *,
    remote=None,
    gone_names=None,
) -> None:
    """Force-delete a managed edit/worker branch or a stale leftover head.

    ``pmedit-*`` / ``pmworker-*`` and leftover ``release/v0.9.*`` are always
    eligible. When ``remote`` / ``gone_names`` are passed, also dest, absorb/*,
    and gone-upstream locals. Current checkout, ``main`` / ``master`` / ``dev``
    are never deleted. Missing branches are success.
    When ``raise_on_error`` is true, a real ``git branch -D`` failure raises.
    """
    if not branch:
        return
    if remote is not None or gone_names is not None:
        if not _is_deletable_leftover_branch(
            branch, remote or set(), gone_names or set()
        ):
            return
    else:
        managed = _is_managed_branch_name(branch)
        stale_release = _is_stale_release_branch_name(branch)
        if not managed and not stale_release:
            return
    if branch in _PROTECTED_BRANCHES:
        return
    if not repo or not _is_repo(repo):
        return
    if branch == _current_branch(repo):
        return
    rc, out, err = _git(repo, "branch", "-D", branch)
    if rc == 0:
        return
    err = ((err or "") + "\n" + (out or "")).strip()
    lowered = err.lower()
    if "not found" in lowered or "does not exist" in lowered or "doesn't exist" in lowered:
        return
    if raise_on_error:
        raise RuntimeError(err or "git branch -D failed")


def _retained_merge_target(repo: str, branch: str, durable: list[str]) -> str:
    """Only non-prunable local heads count as retention, never fellow orphans."""
    for target in durable:
        rc, _, _ = _git(repo, "merge-base", "--is-ancestor",
                        "refs/heads/" + branch, "refs/heads/" + target)
        if rc == 0:
            return target
    return ""


def prune_orphan_edit_branches(repo: str) -> dict:
    """Delete unused local edit/worker and leftover gone-upstream branches.

    Skips the current checkout, protected main/dev, and live pmedit-/pmworker-
    worktrees. Leftover dest / absorb / release/v0.9.* / gone-upstream heads
    are pruned only when merged into a non-prunable local branch. That proof
    precedes removal of any eligible clean managed release worktree.
    Returns deleted branches, their count, and skipped paths with reasons.
    """
    if not repo or not _is_repo(repo):
        return {"deleted": [], "count": 0, "skipped": []}

    _prune_stale_origin_refs(repo)

    rc, out, _ = _git(repo, "branch", "--format=%(refname:short)")
    if rc != 0:
        return {"deleted": [], "count": 0, "skipped": []}

    current = _current_branch(repo)
    attached_live: set[str] = set()
    attached_paths: dict[str, str] = {}
    attached_trees: dict[str, dict] = {}
    for wt in list_worktrees(repo):
        wt_branch = (wt.get("branch") or "").strip()
        wt_path = (wt.get("path") or "").strip()
        if not wt_branch:
            continue
        if wt_path:
            attached_live.add(wt_branch)
            attached_paths[wt_branch] = wt_path
            attached_trees[wt_branch] = wt

    try:
        from .workspaces import _origin_branch_names, is_stale_local_release_branch
    except Exception:
        _origin_branch_names = lambda _r: set()  # type: ignore[assignment]
        is_stale_local_release_branch = None  # type: ignore[assignment]

    remote = _origin_branch_names(repo) if callable(_origin_branch_names) else set()
    gone = _upstream_gone_names(repo)

    candidates: list[str] = []
    for line in (out or "").splitlines():
        name = line.strip()
        if not name:
            continue
        if name == current or name in _PROTECTED_BRANCHES:
            continue
        if not _is_deletable_leftover_branch(name, remote, gone):
            continue
        if _is_stale_release_branch_name(name) and is_stale_local_release_branch:
            if not is_stale_local_release_branch(
                name,
                active=(name == current),
                worktree_path=attached_paths.get(name),
                remote=remote,
            ) and name not in gone:
                continue
        candidates.append(name)

    if not candidates:
        return {"deleted": [], "count": 0, "skipped": []}

    # Exclude every eligible name, even if attached/current and skipped this run:
    # it could become an orphan on the next boot. Remote-tracking refs and
    # reflogs are also not durable retention for automatic branch cleanup.
    durable = [name.strip() for name in out.splitlines()
               if name.strip() and not _is_deletable_leftover_branch(
                   name.strip(), remote, gone)]
    deleted: list[str] = []
    skipped: list[dict] = []
    for branch in candidates:
        if branch in _PROTECTED_BRANCHES:
            continue
        if branch == current or _branch_held(branch):
            continue
        target = _retained_merge_target(repo, branch, durable)
        if not target:
            skipped.append({"branch": branch, "path": attached_paths.get(branch, ""),
                            "reason": "Commits not retained by a non-prunable local branch"})
            continue
        if branch in attached_live:
            wt = attached_trees[branch]
            reason = ("Attached worktree" if not _is_stale_release_branch_name(branch)
                      else _remove_automatic_worktree(repo, wt))
            if reason:
                skipped.append({"branch": branch, "path": wt["path"], "reason": reason})
                logger.info("kept branch %s: %s", branch, reason)
                continue
        before = _branch_exists(repo, branch)
        if not before:
            continue
        # Git rechecks ancestry and attached worktrees at deletion time. Override
        # the upstream only for this command; never persist branch config or use
        # the explicit discard helper's force-delete contract here.
        _git(repo, "-c", f"branch.{branch}.remote=.",
             "-c", f"branch.{branch}.merge=refs/heads/{target}",
             "branch", "-d", "--", branch)
        if not _branch_exists(repo, branch):
            deleted.append(branch)
        else:
            skipped.append({"branch": branch, "path": attached_paths.get(branch, ""),
                            "reason": "Branch could not be deleted"})

    return {"deleted": deleted, "count": len(deleted), "skipped": skipped}
