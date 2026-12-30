"""Read-only workspace git status/diff for the SourceControl pane HTTP fallback.

Mirrors the Electron ``git-bridge.cjs`` response shapes so ``nativeGit`` can
fall back from flaky/missing IPC to harness HTTP without inventing write APIs.
"""
from __future__ import annotations

import os
import subprocess
from typing import Any

from .git_spawn import GIT_DIFF_CONTENT_ARGS, git_extra_args, git_spawn_env


def _git_bytes(repo: str, *args: str, timeout: int = 30) -> tuple[int, bytes, str]:
    # No text mode: it changes CRLF to LF, and a patch must keep each CR.
    p = subprocess.run(
        ["git", "-C", repo, *git_extra_args(), *args],
        capture_output=True,
        timeout=timeout,
        env=git_spawn_env(),
    )
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace").strip()


def _git(repo: str, *args: str) -> tuple[int, str, str]:
    rc, out, err = _git_bytes(repo, *args)
    return rc, out.decode("utf-8", "replace"), err


def resolve_open_repo(open_repo: str, repo_arg: str) -> str | None:
    """Only git operations on the harness open workspace are allowed."""
    if not open_repo or not os.path.isdir(open_repo):
        return None
    raw = (repo_arg or "").strip() or "."
    if raw in (".", open_repo):
        return os.path.abspath(open_repo)
    try:
        if os.path.abspath(raw) == os.path.abspath(open_repo):
            return os.path.abspath(open_repo)
    except Exception:
        return None
    return None


def workspace_status(open_repo: str, repo_arg: str) -> dict[str, Any]:
    repo = resolve_open_repo(open_repo, repo_arg)
    if not repo:
        return {"ok": False, "error": "No open workspace"}
    # -z gives each name as it is. A rename is two rows, each with one real name.
    rc, out, err = _git(repo, "status", "--porcelain=v1", "-b", "-z", "--no-renames")
    if rc != 0:
        return {"ok": False, "error": err or "git status failed"}
    lines = [ln for ln in out.split("\0") if ln]
    branch = ""
    files: list[dict[str, str]] = []
    for line in lines:
        if line.startswith("## "):
            branch = line[3:].split("...")[0].replace("No commits yet on ", "", 1)
            continue
        files.append({"status": line[:2], "path": line[3:]})
    return {"ok": True, "branch": branch, "files": files}


def workspace_branches(open_repo: str, repo_arg: str) -> dict[str, Any]:
    repo = resolve_open_repo(open_repo, repo_arg)
    if not repo:
        return {"ok": False, "error": "No open workspace"}
    rc, out, err = _git(repo, "branch", "--format=%(refname:lstrip=2)\t%(HEAD)")
    if rc != 0:
        return {"ok": False, "error": err or "git branch failed"}
    branches = []
    for line in out.split("\n"):  # A branch name can hold U+2028, a line end for splitlines().
        name, tab, head = line.rstrip("\r").partition("\t")
        if not tab:
            continue
        if not name or " " in name:
            continue  # A detached checkout: "(HEAD detached at 1a2b3c)".
        if head != "*" and name.startswith(("pmedit-", "pmworker-")):
            continue  # The scratch branch of a worker.
        branches.append({"name": name, "active": head == "*"})
    return {"ok": True, "branches": branches}


def workspace_diff(
    open_repo: str,
    repo_arg: str,
    file: str | None = None,
    *,
    staged: bool = False,
) -> dict[str, Any]:
    repo = resolve_open_repo(open_repo, repo_arg)
    if not repo:
        return {"ok": False, "error": "No open workspace"}
    args = ["diff", *GIT_DIFF_CONTENT_ARGS]
    if staged:
        args.insert(1, "--cached")
    if file:
        names = [file]
        if "\N{REPLACEMENT CHARACTER}" in file:
            # The status shows a lost byte of a name so. Find the real name.
            _, raw, _ = _git_bytes(repo, "-c", "diff.relative=false", *args, "--name-only", "-z")
            names = [os.fsdecode(n) for n in raw.split(b"\0") if n.decode("utf-8", "replace") == file] or names
        # "a*.txt" is a name, no pattern. The status names files from the root of the repository.
        args.extend(["--", *(f":(top,literal){name}" for name in names)])
    # "Stage hunk" applies the patch at the root, so its names must start there.
    rc, raw, err = _git_bytes(repo, "-c", "diff.relative=false", *args)
    if rc != 0:
        return {"ok": False, "error": err or "git diff failed"}
    # A lossy text can be read, but a patch from it would damage the file.
    out = raw.decode("utf-8", "replace")
    return {"ok": True, "out": out, "lossy": out.encode("utf-8") != raw}
