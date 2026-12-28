"""Neutralize dest-repo git hooks and fsmonitor on dest spawns.

Path confinement is not enough: ``git -C repo`` still reads that repo's
``.git/config`` (aliases, hooksPath, fsmonitor, diff.external). Dest
spawns prefix ``git_extra_args``. Do not wipe system/global gitconfig —
that drops Windows ``core.autocrlf`` and makes a just-committed tree
look dirty. Never raises.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Mapping, Optional, Tuple

# git 2.54+ also runs hooks that config defines (``hook.<name>.command`` with
# ``hook.<name>.event``), whatever core.hooksPath says. ``hook.<event>.enabled``
# turns off every hook of one event. Older git ignores the keys.
_HOOK_EVENTS = (
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit",
    "pre-merge-commit", "prepare-commit-msg", "commit-msg", "post-commit",
    "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive",
    "update", "proc-receive", "post-receive", "post-update",
    "reference-transaction", "push-to-checkout", "pre-auto-gc", "post-rewrite",
    "sendemail-validate", "fsmonitor-watchman", "p4-changelist",
    "p4-prepare-changelist", "p4-post-changelist", "p4-pre-submit",
    "post-index-change",
)

_GIT_EXTRA_ARGS = (
    "-c",
    "core.hooksPath=",
    "-c",
    "core.fsmonitor=",
    "-c",
    "core.fsmonitorHook=",
    "-c",
    "alias.help=help",
    # A repository log.showSignature runs the gpg.program it names.
    "-c",
    "log.showSignature=false",
    # Git finds a bare repository by walking up from the cwd, and a cloned
    # tree can hold one (a folder with its own config). Only a --git-dir or
    # GIT_DIR names a bare repository (idea from OpenClaw 45775e0675c, MIT).
    "-c",
    "safe.bareRepository=explicit",
) + tuple(arg for event in _HOOK_EVENTS for arg in ("-c", f"hook.{event}.enabled=false"))


# Content diffs also ignore a configured external diff program and textconv
# drivers. Both run programs named in repo config, and their output is not a
# patch that git apply or the diff view can read. The a/ and b/ prefixes are
# fixed: with diff.noprefix in the user config, git apply looks for src/a.py
# at a.py (idea from OpenCode 870f71a94d, MIT).
GIT_DIFF_CONTENT_ARGS = (
    "--no-ext-diff", "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/")


def git_spawn_env(base: Optional[Mapping[str, str]] = None) -> dict:
    """Copy ``base`` (default ``os.environ``) for dest git spawns."""
    try:
        return dict(os.environ if base is None else base)
    except Exception:
        return {}


def local_filters_off(repo: str, timeout: float) -> Tuple[frozenset, dict]:
    """``(names, env)``: the filter drivers that the config of ``repo`` defines,
    and variables that turn them off for one git command.

    A checkpoint must hold the bytes on disk, and a filter program changes
    them (idea from DeepSeek a4a3f777e5, MIT). Filters of the user config, for
    example Git LFS, stay on. The settings go in the environment because a
    ``-c`` flag cannot carry a driver name with ``=`` in it.
    """
    res = subprocess.run(
        ["git", *_GIT_EXTRA_ARGS, "config", "--show-scope", "-z",
         "--get-regexp", r"^filter\..*\.(clean|smudge|process|required)$"],
        cwd=repo, capture_output=True, timeout=timeout,
    )
    fields = iter(res.stdout.split(b"\0"))
    names = frozenset(
        os.fsdecode(entry.split(b"\n", 1)[0])[len("filter."):].rpartition(".")[0]
        for scope, entry in zip(fields, fields) if scope in (b"local", b"worktree")
    )
    if not names:
        return names, {}
    try:
        count = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        count = 0
    env = {}
    for name in sorted(names):
        for key, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")):
            env[f"GIT_CONFIG_KEY_{count}"] = f"filter.{name}.{key}"
            env[f"GIT_CONFIG_VALUE_{count}"] = value
            count += 1
    env["GIT_CONFIG_COUNT"] = str(count)
    return names, env


def git_extra_args() -> Tuple[str, ...]:
    """``git -c`` flags that disable hooks, fsmonitor, signature checks, ``alias.help`` and bare discovery."""
    return _GIT_EXTRA_ARGS


# Two git calls in one repository can meet. Git then stops before it changes anything, and the next try works:
# it reads the half-made entry of another worktree, or (Windows) the config file while another git replaces it.
_MEETING = re.compile(rb"worktrees[\\/][^\n]*commondir|[\\/]config': Permission denied")


def run_git(command, *, check: bool = False, **options) -> subprocess.CompletedProcess:
    """``subprocess.run`` for a git command, with more tries when it met another git call."""
    for pause in (0.05, 0.1, 0.2, 0.4, 0.8, 0):
        done = subprocess.run(command, **options)
        if done.returncode == 0 or not pause:
            break
        said = done.stderr or b""
        if not _MEETING.search(said.encode("utf-8", "replace") if isinstance(said, str) else said):
            break
        time.sleep(pause)
    if check:
        done.check_returncode()
    return done
