"""Neutralize dest-repo git hooks and fsmonitor on dest spawns.

Path confinement is not enough: ``git -C repo`` still reads that repo's
``.git/config`` (aliases, hooksPath, fsmonitor, diff.external). Dest
spawns prefix ``git_extra_args``. Do not wipe system/global gitconfig —
that drops Windows ``core.autocrlf`` and makes a just-committed tree
look dirty. Never raises.
"""
from __future__ import annotations

import os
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
) + tuple(arg for event in _HOOK_EVENTS for arg in ("-c", f"hook.{event}.enabled=false"))


# Content diffs also ignore a configured external diff program and textconv
# drivers. Both run programs named in repo config, and their output is not a
# patch that git apply or the diff view can read.
GIT_DIFF_CONTENT_ARGS = ("--no-ext-diff", "--no-textconv")


def git_spawn_env(base: Optional[Mapping[str, str]] = None) -> dict:
    """Copy ``base`` (default ``os.environ``) for dest git spawns."""
    try:
        return dict(os.environ if base is None else base)
    except Exception:
        return {}


def git_extra_args() -> Tuple[str, ...]:
    """``git -c`` flags that disable hooks, fsmonitor, signature checks, and ``alias.help``."""
    return _GIT_EXTRA_ARGS
