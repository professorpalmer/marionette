from __future__ import annotations

"""Adapter-resolve mixin: nearly-pure helpers for implement-adapter selection.

Extracted mechanically from harness/conversation.py to continue decomposing the
ConversationalSession god-object, matching ToolDispatchMixin / PromptQueueMixin
contract: these methods operate through `self` only where needed (e.g.
``_external_adapter_available``) and define no state and no __init__.

Method Resolution Order keeps behavior identical: run_implement / system-note
paths still call ``self._resolve_requested_implement_adapter`` etc. via
inheritance. Busy/send/swarm drain stay on ConversationalSession.
"""

import os
import subprocess
import threading
import time
from typing import Optional, Tuple

from ._exec import _puppetmaster_available, _puppetmaster_cmd

# Short TTL so Settings > Platform flips refresh without re-which every turn.
_AVAIL_CACHE_TTL_SECONDS = 20.0
_avail_lock = threading.Lock()
_avail_cache: dict[str, Tuple[bool, float]] = {}

_DETECT_PREF = ("agentic", "hermes", "codex", "cursor", "claude-code")


def clear_adapter_avail_cache() -> None:
    """Drop the adapter-availability cache (tests / rare invalidation)."""
    with _avail_lock:
        _avail_cache.clear()


def _probe_external_adapter_available(adapter: str) -> bool:
    """Uncached availability probe (platform lock + PATH / env)."""
    import shutil

    a = (adapter or "").lower().strip()
    try:
        from puppetmaster.platform_lock import KNOWN_ADAPTERS, is_adapter_enabled

        if a in KNOWN_ADAPTERS and not is_adapter_enabled(a):
            return False
    except Exception:
        pass
    if a == "cursor":
        return shutil.which("cursor") is not None
    if a == "claude-code":
        return shutil.which("claude") is not None
    if a == "codex":
        return shutil.which("codex") is not None
    if a == "openai":
        return bool(os.environ.get("OPENAI_API_KEY"))
    if a == "hermes":
        return shutil.which("hermes") is not None
    if a == "antigravity":
        return shutil.which("agy") is not None
    # Unknown adapter name: let the external path try (it will report its own error).
    return True


def _scrape_platform_status_on() -> Optional[set]:
    """Last-resort parse of ``puppetmaster platform status`` when lock import fails."""
    if not _puppetmaster_available():
        return None
    try:
        p = subprocess.run(
            _puppetmaster_cmd("platform", "status"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        output = p.stdout or ""
        import re

        matches = re.findall(r"\[on\s*\]\s*([a-zA-Z0-9_-]+)", output)
        return {m.lower().strip() for m in matches}
    except Exception:
        return None


class AdapterResolveMixin:
    """Mixin holding implement-adapter availability and target-repo validation.

    The concrete class (ConversationalSession) supplies any ambient config these
    methods may need via `self`. This mixin defines no __init__ and no instance
    state of its own.
    """

    def _external_adapter_available(self, adapter: str) -> bool:
        """True when the requested external CLI adapter can actually run.

        Honors the live platform lock first: a disabled adapter is never
        "available" even if its CLI is on PATH (fixes cursor stickiness when
        the operator disables cursor and enables agentic). The provider-native
        / agentic in-process path is always the fallback when this returns False.
        """
        a = (adapter or "").lower().strip()
        if not a:
            return True
        now = time.monotonic()
        with _avail_lock:
            hit = _avail_cache.get(a)
            if hit is not None:
                ok, expires = hit
                if now < expires:
                    return ok
        ok = _probe_external_adapter_available(a)
        with _avail_lock:
            _avail_cache[a] = (ok, time.monotonic() + float(_AVAIL_CACHE_TTL_SECONDS))
        return ok

    def _validate_target_repo(self, repo: str):
        """Validate an optional per-dispatch target repo for run_implement /
        run_parallel. Returns (abs_path, err) where err is a human string on
        failure. The path must be an existing directory that is a git repo
        (either a .git directory, a gitfile, or `git rev-parse` succeeds -- the
        last check accepts secondary worktrees). No fallback: an invalid path
        surfaces as an error so the caller never silently runs against the
        wrong repo.
        """
        raw = (repo or "").strip()
        if not raw:
            return "", ""
        try:
            abs_path = os.path.abspath(raw)
        except Exception as e:
            return "", f"could not resolve target repo path {raw!r}: {e}"
        if not os.path.isdir(abs_path):
            return "", f"target repo {abs_path} is not an existing directory"
        # Fast local check: a .git directory OR a .git file (worktree pointer).
        git_marker = os.path.join(abs_path, ".git")
        if os.path.isdir(git_marker) or os.path.isfile(git_marker):
            return abs_path, ""
        # Fall back to `git -C <repo> rev-parse` so we also accept unusual
        # layouts (e.g. GIT_DIR override). Bounded and quiet.
        try:
            r = subprocess.run(
                ["git", "-C", abs_path, "rev-parse", "--is-inside-work-tree"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            if r.returncode == 0 and (r.stdout or "").strip() == "true":
                return abs_path, ""
        except Exception:
            pass
        return "", f"target repo {abs_path} is not a valid git repository"

    def _resolve_requested_implement_adapter(self, requested: str) -> tuple:
        """Map a pilot-requested adapter to what may actually run right now.

        Returns ``(effective, note)``. Empty ``effective`` means use the
        in-process agentic/native path. Disabled or missing external adapters
        are remapped rather than hard-failing.
        """
        requested = (requested or "").strip().lower()
        if not requested or requested in ("agentic", "native", "provider"):
            return requested, ""
        external = {"cursor", "claude-code", "codex", "openai", "hermes", "antigravity"}
        if requested not in external:
            return requested, ""
        if self._external_adapter_available(requested):
            return requested, ""
        note = (
            f"adapter '{requested}' is disabled by platform lock or its CLI is "
            "unavailable; using standalone agentic/native instead"
        )
        return "", note

    def _active_adapters_system_note(self) -> str:
        """Describe direct provider routing and the pins of vendor programs."""
        from .swarm_model_pin import claude_plan_worker_pins
        from .swarm_worker_allowlist import native_claude_available, native_codex_available
        codex_note = (
            " Explicit codex/model pins use the official Codex CLI."
            if native_codex_available()
            else " Native Codex pins are unavailable and must fail without substitution."
        )
        if native_claude_available():
            codex_note += (
                " Claude workers run on the user's Claude plan through Claude Code. Pin one of: "
                + ", ".join(claude_plan_worker_pins()) + "."
            )
        from .edit_engines import agentic_platform_enabled
        if not agentic_platform_enabled():
            return "PRODUCT WORKERS: agentic is disabled by the platform lock." + codex_note
        return (
            "PRODUCT WORKERS: auto-routing uses agentic enabled provider/model pairs. "
            "openai-codex:model uses the direct agentic OAuth provider."
            + codex_note
        )

    def _detect_default_implement_adapter(self) -> str:
        """Prefer agentic when enabled; never return a platform-locked adapter.

        Uses ``platform_lock.enabled_adapters()`` as the source of truth. The
        old ``puppetmaster platform status`` CLI scrape remains only as a
        last-resort when the lock module cannot be imported.
        """
        enabled = None
        try:
            from puppetmaster.platform_lock import enabled_adapters, is_adapter_enabled

            enabled = set(enabled_adapters() or ())
        except Exception:
            is_adapter_enabled = None  # type: ignore
            scraped = _scrape_platform_status_on()
            if scraped is not None:
                enabled = scraped

        if enabled is None:
            return "agentic"
        if "agentic" in enabled:
            return "agentic"

        for adapter in _DETECT_PREF:
            if adapter not in enabled:
                continue
            if is_adapter_enabled is not None and not is_adapter_enabled(adapter):
                continue
            if adapter == "agentic" or self._external_adapter_available(adapter):
                return adapter
        return "agentic"
