from __future__ import annotations

"""Harness web server: a local, zero-dependency-beyond-stdlib HTTP server that
serves the three-pane GUI and streams Session events over SSE. Cursor 3.0 /
Hermes style: left nav, center driver-loop conversation, right durable-state.

stdlib http.server only -- no FastAPI/uvicorn needed, keeps the harness
dependency-light and launchable anywhere.
"""

import copy
import json
import os
import sys
import time
import threading
import queue
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import secrets as _secrets
import socket
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse, parse_qs
import tempfile
import uuid

from dataclasses import replace as _dc_replace

from .config import HarnessConfig, chats_in_install_root, default_state_dir
from .output_style import WORKER_OUTPUT_STYLE_ENV
from .session import Session
from .conversation import ConversationalSession
from .mcp_manager import McpManager
from . import mcp_supervisor
from .skill_store import SkillStore
from .rule_store import RuleStore
from .command_store import CommandStore
from .memory_store import MemoryStore, MEMORY_CHAR_LIMIT
from .memory_graph import MemoryGraph
from . import workspaces as _ws
from .sessions import (
    SessionStore,
    save_transcript,
    persist_live_transcript,
    load_runner_transcript,
    load_transcript,
    session_stored_root,
    session_belongs_to_workspace,
)
from .session_runners import (
    SessionRunnerRegistry,
    LeaseExhaustedError,
    build_lease_exhausted_payload,
)
from .deferred_attach import is_deferred_placeholder
# Re-export for tests that patch harness.server.AutoBudget (stream_auto uses
# AutoBudget.from_env via harness.api.streams).
from .autobudget import AutoBudget  # noqa: F401
from ._exec import _puppetmaster_python, _puppetmaster_available, _puppetmaster_cmd, _ensure_node_on_path
from .diag import note as _diag
from .secure_files import restrict_dir_to_owner, restrict_install_root, restrict_to_owner
from .text_clean import finite_json
# SSE ring + pump/write live in harness.api.sse; stream bodies in
# harness.api.streams. Re-export historical names so Handler methods and
# tests keep importing harness.server.
from .api.sse import (
    _SSE_RING_CAP,
    _SSE_RING_TTL,
    _SSE_RING_MAX_SESSIONS,
    SseEventRing,
    _sse_ring_generation,
    _sse_rings,
    _sse_rings_lock,
    _sse_ring_begin,
    _sse_ring_lookup,
    _sse_ring_current_generation,
    _sse_ring_clear_for_tests,
    sse_pump,
    sse_write,
)


# Cost / usage / swarm-accounting helpers live under harness.api.cost*
# (cost facade + cost_accounting / usage_meters / swarm_cost). Re-export
# historical names so tests and send_loop keep importing harness.server.
from .api.usage_meters import _usage_job_rows  # noqa: E402
from .api.cost import (  # noqa: E402
    CACHE_READ_MULTIPLIER,
    CACHE_WRITE_5M_MULTIPLIER,
    CACHE_WRITE_1H_MULTIPLIER,
    CACHE_WRITE_MULTIPLIER,
    CostDeps as _CostDeps,
    _BOOT_METER_ATTRS,
    _BOOT_METER_CARRY,
    _BOOT_PILOT_BY_MODEL,
    _BOOT_REPOS,
    _BOOT_USAGE_PERSIST_LOCK,
    _COST_OPTIMIZING_POLICIES,
    _USAGE_RESPONSE_TTL,
    _usage_response_cache,
    _usage_response_lock,
    bind_deps as _bind_cost_deps,
    _active_session_total,
    _app_run_id,
    _arts_for_swarm_usage,
    _boot_cost_source,
    _boot_pilot_by_model_payload,
    _boot_pilot_cache_savings,
    _boot_session_cost,
    _boot_usage_meters,
    _boot_usage_path,
    _cache_hit_ratio,
    _cache_saved_usd_swarm,
    _cache_savings,
    _cache_savings_gross,
    _cache_savings_with_basis,
    _cost_source_label,
    _source_owned_cache_lanes,
    _fold_all_live_runners_into_boot_carry,
    _fold_runner_meters_into_boot_carry,
    _freeze_pilot_meters_into_boot_carry,
    _job_cost,
    _job_in_cost_window,
    _job_swarm_accounting,
    _job_swarm_accounting_detail,
    _live_price_task,
    _live_price_unpriced_tasks,
    _normalize_price_source,
    _note_boot_repo,
    _persist_boot_usage,
    _pilot_write_buckets,
    _repo_session_stamped_meters,
    _resolve_active_prices,
    _resolve_active_prices_with_source,
    _resolve_prices_for_runner,
    _resolve_prices_for_runner_with_source,
    _restore_boot_usage,
    _spend_is_estimated,
    _routing_estimate_by_task,
    _routing_estimate_cost,
    _delegation_saved_usd_detail,
    _routing_saved_usd,
    _routing_saved_usd_detail,
    _scoped_jobs_snapshot,
    _scoped_jobs_with_stores,
    _session_cost,
    _session_cost_split,
    _sum_job_set_savings,
    _sum_job_set_savings_detail,
    _swarm_registry,
    _task_swarm_accounting,
    _tokens_cached_swarm,
    _tokens_in_swarm,
    _tool_output_savings_fields,
    _boot_usage_reset_for_tests,
    _usage_cache_clear_for_tests,
    _usage_cache_get,
    _usage_cache_put,
    _usage_request_lock,
    _active_session_fingerprint,
    _usage_store_fingerprint,
)
from .api.swarm_cost import _cache_saved_usd_swarm_detail  # noqa: E402


def _clear_active_pilot() -> None:
    global _pilot
    with _pilot_swap_lock:
        active_id = _runners.active_view_id
        if active_id:
            _runners.detach_view(active_id)
        _pilot = None
        _runners.metadata_view.invalidate()


def _sync_pilot_session_id() -> None:
    """Keep the pilot's savings-ledger session scope aligned with SessionStore."""
    session_id = _runners.active_view_id or _sessions.active or ""
    if isinstance(_pilot, ConversationalSession) and session_id:
        _pilot.bind_prompt_queue(_sessions_state_dir(), session_id)
    try:
        _pilot.harness_session_id = session_id
        reload_goal = getattr(_pilot, "reload_session_goal", None)
        if callable(reload_goal):
            reload_goal()
        reload_todos = getattr(_pilot, "reload_session_todos", None)
        if callable(reload_todos):
            reload_todos()
    except Exception:
        pass


def _job_status_is_terminal(status: str) -> bool:
    """Finished swarm rows: complete / fail / cancel / stall (not in-flight)."""
    s = (status or "").lower()
    if not s:
        return False
    if any(tok in s for tok in ("run", "progress", "active", "pending", "queued", "dispatch")):
        return False
    return any(
        tok in s
        for tok in ("complete", "done", "fail", "cancel", "error", "stall")
    )


def _slim_swarm_list_artifacts(raw_arts, state_obj) -> list:
    """Keep only what live/finished cards need: ROUTING + verdict rows.

    Full FINDING/RISK/DECISION streams are fetched on expand via /api/artifacts.
    Applied to both in-progress and terminal jobs on /api/swarm/live so polls
    stay cheap while a swarm is still running.
    """
    try:
        from puppetmaster.models import ArtifactType
    except Exception:
        return state_obj.format_artifacts(raw_arts) if hasattr(state_obj, "format_artifacts") else []

    keep = []
    for art in raw_arts or []:
        atype = getattr(art, "type", None)
        if atype == ArtifactType.ROUTING:
            keep.append(art)
            continue
        if atype == ArtifactType.VERIFICATION:
            payload = getattr(art, "payload", None) or {}
            if payload.get("result") or payload.get("failure"):
                keep.append(art)
    try:
        return state_obj.format_artifacts(keep) if hasattr(state_obj, "format_artifacts") else []
    except Exception:
        return []


def _get_platform_json_path() -> str:
    """Canonical platform.json — same file Puppetmaster's lock reads."""
    from .platform_config import platform_json_path
    return platform_json_path()


def _write_platform_json_atomic(path: str, data: dict) -> None:
    from .platform_config import write_platform_config_atomic
    write_platform_config_atomic(path, data)


def _init_platform_lock() -> None:
    from .platform_config import migrate_legacy_platform_config, read_platform_config

    # Carry a pre-isolation ~/.puppetmaster lock forward before seeding
    # defaults, so an upgrading user keeps their adapter choices.
    try:
        migrate_legacy_platform_config()
    except Exception as e:
        _diag("server.platform_lock_migrate", e)
    path = _get_platform_json_path()
    pdata = read_platform_config(path)

    # A file with a well-formed "disabled" list is a configured install even
    # without our marker: Puppetmaster's CLI historically rewrote platform.json
    # with only its own keys, stripping "harness_initialized" -- re-applying
    # standalone defaults here would silently disable adapters the operator
    # just enabled (`puppetmaster platform enable cursor` undone on every
    # Marionette boot). Only seed defaults when the file is truly absent or
    # carries no adapter configuration at all.
    already_configured = isinstance(pdata.get("disabled"), list)
    if not already_configured and (
        not os.path.exists(path) or "harness_initialized" not in pdata
    ):
        # Standalone default: out of the box only the built-in ``agentic`` adapter
        # is enabled. It runs its own tool-use loop directly against whatever
        # provider API the user has a key for (Anthropic, OpenAI, Gemini,
        # OpenRouter, ...), so a fresh install needs NOTHING but a provider key --
        # no external agent CLI (cursor / claude / codex / hermes / agy) installed
        # or logged in. Every CLI adapter is left OFF so Marionette stays fully
        # self-contained and vendor-neutral; any of them can still be re-enabled
        # in Settings > Platform for users who have that tooling.
        default_disabled = [
            "cursor", "claude-code", "codex", "openai", "hermes", "antigravity",
        ]
        if "disabled" not in pdata or not isinstance(pdata["disabled"], list):
            pdata["disabled"] = default_disabled
        else:
            # Legacy platform.json missing the init marker: fold in the standalone
            # defaults (so every CLI adapter lands off) while guaranteeing the
            # built-in agentic adapter stays on.
            merged = set(pdata["disabled"]) | set(default_disabled)
            merged.discard("agentic")
            pdata["disabled"] = sorted(merged)
        pdata["harness_initialized"] = True
        try:
            _write_platform_json_atomic(path, pdata)
        except Exception as e:
            _diag("server.platform_lock_write", e)


def _marionette_allowed_agentic_providers(pm_providers) -> set:
    """Intersect Puppetmaster's sniff with Marionette's own key/disconnect state.

    ``puppetmaster.providers.available_providers`` can report bedrock from
    ``~/.aws/credentials`` or shell env even when Marionette has bedrock
    disconnected or only a doctor/placeholder token in keys.json. Seeding must
    never re-introduce those providers into models.json.
    """
    from .providers import PROVIDERS
    from .registry_wizard import get_provider_key
    from .keys import get_disconnected

    disconnected = get_disconnected()
    # harness name -> agentic/puppetmaster slug
    harness_to_pm = {
        "anthropic": "anthropic",
        "openai": "openai-api",
        "gemini": "gemini",
        "openrouter": "openrouter",
        "deepseek": "deepseek",
        "zai": "zai",
        "xai": "xai",
        "bedrock": "bedrock",
    }
    live_pm = set()
    for p in PROVIDERS:
        if p.name in disconnected:
            continue
        if get_provider_key(p) is None:
            continue
        live_pm.add(harness_to_pm.get(p.name, p.name))
    try:
        candidates = set(pm_providers or ())
    except TypeError:
        candidates = set()
    if not candidates:
        # Puppetmaster reported nothing; still allow Marionette-live providers
        # so a key pasted only into Settings seeds the catalog.
        return live_pm
    return candidates & live_pm


def _seed_agentic_catalog() -> None:
    """Seed the standalone 'agentic' models into the Puppetmaster registry.

    auto_route can only pick a standalone model if one is in
    ``~/.puppetmaster/models.json``. This merges the curated agentic catalog
    (API-billed) filtered to the providers the user actually has a key for, so a
    fresh install with, say, only an Anthropic key gets exactly the Anthropic
    agentic models and nothing that would 401. Idempotent (refresh-or-add) and
    never fatal -- a swarm must never fail to start over catalog seeding.
    """
    try:
        from pathlib import Path as _Path
        from puppetmaster.model_registry import load_registry, save_registry, default_registry_path
        from puppetmaster.static_catalog import merge_curated_into_registry
        from puppetmaster.providers import available_providers

        env_path = os.environ.get("PUPPETMASTER_MODELS_PATH")
        registry_path = _Path(env_path) if env_path else default_registry_path()
        existing = load_registry(registry_path)
        allowed = _marionette_allowed_agentic_providers(available_providers())
        merged, _report = merge_curated_into_registry(
            "agentic", "api", existing, allowed_providers=allowed
        )
        save_registry(merged, registry_path)
    except Exception as e:
        _diag("server.seed_agentic_catalog", e)


def _get_platform_adapters() -> dict:
    import shutil
    from .keys import get_api_key_status
    from .platform_config import read_platform_config
    pdata = read_platform_config(_get_platform_json_path())
    disabled_list = pdata["disabled"] if isinstance(pdata.get("disabled"), list) else []

    adapters_config = [
        {"name": "agentic", "implement_capable": True},
        {"name": "cursor", "implement_capable": True},
        {"name": "hermes", "implement_capable": True},
        {"name": "claude-code", "implement_capable": True},
        {"name": "codex", "implement_capable": True},
        {"name": "antigravity", "implement_capable": True},
        {"name": "openai", "implement_capable": False}
    ]

    adapters = []
    for cfg in adapters_config:
        name = cfg["name"]
        enabled = name not in disabled_list
        
        # Best-effort availability
        if name == "agentic":
            try:
                from puppetmaster.providers import available_providers
                ready = sorted(available_providers())
            except Exception:
                ready = []
            available = bool(ready)
            note = (
                "Standalone (default). Runs directly on your provider keys -- no "
                "external CLI. "
                + (f"Ready: {', '.join(ready)}." if ready else "Add a provider key to enable.")
            )
        elif name == "hermes":
            available = ("OPENROUTER_API_KEY" in os.environ) or get_api_key_status("openrouter")["has_key"]
            note = "Hermes via OpenRouter. Uses standard API key."
        elif name == "openai":
            available = ("OPENAI_API_KEY" in os.environ) or get_api_key_status("openai")["has_key"]
            note = "OpenAI API adapter. Note: Analysis-only, cannot drive implement tasks."
        elif name == "cursor":
            available = shutil.which("cursor") is not None
            note = "Cursor editor CLI. Run swarm/implement in a Cursor workspace."
        elif name == "claude-code":
            available = shutil.which("claude") is not None
            note = "Anthropic Claude Code. Requires 'claude' npm command in path."
        elif name == "codex":
            available = shutil.which("codex") is not None
            note = "Codex agent CLI. Requires 'codex' command in path."
        elif name == "antigravity":
            available = shutil.which("agy") is not None
            note = "Google Antigravity CLI. Requires 'agy' on PATH."
        else:
            available = True
            note = ""

        adapters.append({
            "name": name,
            "enabled": enabled,
            "implement_capable": cfg["implement_capable"],
            "available": available,
            "note": note
        })
    return {"adapters": adapters}


from . import http_routes as _http_routes  # noqa: E402
from .seal import SealLocked  # noqa: E402
# One shared session per server process (single-user local app).
_state_dir = os.environ.get("HARNESS_STATE_DIR", "")
_cfg = HarnessConfig.from_env()
_FILE_CONTEXT_WINDOW = _cfg.max_context_tokens_pinned


def _context_window_is_fixed() -> bool:
    """The user gave the size of the window, in the environment or in ~/.harness.json."""
    if _FILE_CONTEXT_WINDOW:
        return True
    try:
        int(os.environ["HARNESS_MAX_CONTEXT_TOKENS"])
    except (KeyError, ValueError):  # HarnessConfig.from_env ignores a bad number too.
        return False
    return True


def _pmharness_root() -> str:
    """Install root (~/.pmharness). models.json and caches stay here; durable
    session files live under ``state/`` once HARNESS_STATE_DIR is anchored."""
    return os.path.expanduser("~/.pmharness")


def _state_home() -> str:
    """Base dir for app state files (workspace.json, token, drivers, markers).

    Honors HARNESS_STATE_DIR so the test suite -- which sets it to an isolated
    temp dir per test (tests/conftest.py::_isolate_provider_state) -- can NEVER
    read or write the developer's real ~/.pmharness. These paths used to be
    frozen to real home at import time, so importing harness.server during tests
    leaked live state: a dead pytest temp repo in workspace.json and, worse, a
    rewritten auth token. A respawned backend then held a token the renderer no
    longer knew, every request 403'd, and it read as "the backend died."

    When HARNESS_STATE_DIR is unset, prefer ``~/.pmharness/state`` if that dir
    already exists (where live Saves write after the stable-state anchor). Fall
    back to the legacy flat ``~/.pmharness`` root so older installs still restore
    workspace_drivers.json / workspace.json written before the state/ split.
    Matches Electron ``readPmHarnessStateFile`` (state first, then legacy).
    """
    explicit = os.environ.get("HARNESS_STATE_DIR")
    if explicit:
        return explicit
    root = _pmharness_root()
    durable = os.path.join(root, "state")
    if os.path.isdir(durable) and not chats_in_install_root():
        return durable
    return root


def _home_workspace_path() -> str:
    """Durable default workspace for chats with no Open Folder.

    Production: ``~/.pmharness/home``. Under ``HARNESS_STATE_DIR`` (tests /
    isolated runs): ``{state_dir}/home`` so we never touch the real home tree.
    This path is a real user project root -- not ephemeral -- and must remain
    boot-restorable via ``_record_recent_workspace``.
    """
    explicit = os.environ.get("HARNESS_STATE_DIR")
    if explicit:
        return os.path.join(explicit, "home")
    return os.path.join(_pmharness_root(), "home")


def _is_home_workspace(path: str) -> bool:
    """True when ``path`` is the durable Home workspace (slash/case-insensitive)."""
    if not path:
        return False
    try:
        return _paths_same_workspace(path, _home_workspace_path())
    except Exception:
        return False


def _prepare_home_workspace() -> str:
    """Create the Home workspace on disk and seed AGENTS.md when missing.

    Does not write Home into workspace.json recents; use
    ``_ensure_home_workspace`` when the user explicitly starts a Home-bound
    session or boot migrates orphan rows into Home.
    """
    home = os.path.abspath(_home_workspace_path())
    try:
        os.makedirs(home, exist_ok=True)
    except Exception as e:
        _diag("server.home_workspace_mkdir", e)
    agents = os.path.join(home, "AGENTS.md")
    try:
        if not os.path.isfile(agents):
            with open(agents, "w", encoding="utf-8", newline="\n") as f:
                f.write(
                    "# Home workspace\n\n"
                    "Default Marionette workspace for chats started without "
                    "Open Folder. Prefer moving durable project work into a "
                    "real repository via relocate_session / Open Folder.\n"
                )
    except Exception as e:
        _diag("server.home_workspace_seed", e)
    return home


def _ensure_home_workspace() -> str:
    """Prepare Home and record it in workspace.json recents.

    Used when the user explicitly creates a session without Open Folder, not
    when workspace state is merely read (GET /api/workspace must not re-add
    Home after the user removed it from Projects).
    """
    home = _prepare_home_workspace()
    try:
        _record_recent_workspace(home, as_active=False)
    except Exception as e:
        _diag("server.home_workspace_record", e)
    return home


def _env_settings_path() -> str:
    return os.path.join(_state_home(), "env_settings.json")


# Env-backed settings that must survive a backend restart. The Settings page
# stores these in os.environ (cheap live-reload: readers check the env each
# turn), but env vars die with the process -- so every relaunch silently reset
# command guard / timeouts / step caps to defaults while the UI claimed they
# were saved. Every write goes through _persist_env_setting and startup
# replays the file with setdefault so an explicit shell/env override still wins.
def _persist_env_setting(env_var: str, value: str) -> None:
    path = _env_settings_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8-sig", errors="replace") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        data[env_var] = value
        from .registry_wizard import write_json_atomic
        write_json_atomic(path, data)
    except Exception as e:
        _diag("server.persist_env_setting", e)


def _load_env_settings() -> None:
    path = _env_settings_path()
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, str) and isinstance(k, str) and (
                        k.startswith("HARNESS_") or k == WORKER_OUTPUT_STYLE_ENV):
                    os.environ.setdefault(k, v)
        # _cfg was made before this file was read.
        saved = HarnessConfig.from_env()
        _cfg.auto_verify, _cfg.verify_command = saved.auto_verify, saved.verify_command
    except Exception as e:
        _diag("server.load_env_settings", e)


def _resolve_existing_state_file(name: str) -> str:
    """Prefer the current write path for ``name``; fall back to ``~/.pmharness/<name>``.

    After the stable HARNESS_STATE_DIR anchor (~/.pmharness/state), saves land
    under state/ while older installs still have workspace.json /
    workspace_drivers.json at the legacy root. Only fall back when state home
    IS that stable anchor — never when tests point HARNESS_STATE_DIR at an
    isolated temp dir (that would leak the developer's real drivers into tests).

    Known names route through ``_workspace_json_path`` /
    ``_workspace_drivers_path`` so test monkeypatches of those helpers still
    cover both reads and writes.
    """
    if name == "workspace.json":
        primary = _workspace_json_path()
    elif name == "workspace_drivers.json":
        primary = _workspace_drivers_path()
    else:
        primary = os.path.join(_state_home(), name)
    if os.path.exists(primary):
        return primary
    legacy_root = _pmharness_root()
    if os.path.realpath(_state_home()) == os.path.realpath(os.path.join(legacy_root, "state")):
        legacy = os.path.join(legacy_root, name)
        if os.path.exists(legacy):
            return legacy
    return primary


def _workspace_json_path() -> str:
    """Write path for workspace.json (always under current state home)."""
    return os.path.join(_state_home(), "workspace.json")


def _workspace_drivers_path() -> str:
    """Write path for workspace_drivers.json (always under current state home)."""
    return os.path.join(_state_home(), "workspace_drivers.json")


# Global fallback key in workspace_drivers.json: the last driver the user chose
# anywhere. Restored on boot when the active workspace has no saved entry (or no
# workspace is open at all), so a settings-page model choice always sticks.
_LAST_DRIVER_KEY = "__last__"


def _save_workspace_driver(repo: str, driver: str) -> None:
    """Remember which model the user last used in a given workspace, so opening
    that dir later restores it (use opus-4-8 in repo A, gpt-5.5 in repo B, and
    each comes back correctly on switch)."""
    if not driver:
        return
    import tempfile as _tf
    # Never persist ephemeral temp dirs (test state leaks otherwise).
    from .paths import path_within
    if repo and path_within(repo, _tf.gettempdir(), allow_equal=True):
        return
    path = _workspace_drivers_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = {}
        # Seed from the readable copy (state/ or legacy) so a first save after
        # the state-dir move does not drop other workspaces' remembered drivers.
        read_path = _resolve_existing_state_file("workspace_drivers.json")
        if os.path.exists(read_path):
            try:
                with open(read_path, encoding="utf-8-sig", errors="replace") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        if repo:
            data[os.path.realpath(repo)] = driver
        data[_LAST_DRIVER_KEY] = driver
        from .registry_wizard import write_json_atomic
        write_json_atomic(path, data)
    except Exception as e:
        _diag("server.workspace_driver_write", e)


def _get_workspace_driver(repo: str):
    """The model last used in this workspace, falling back to the last driver
    chosen anywhere (so a fresh/unknown workspace still boots on the user's
    pick, not the compiled-in default). None if nothing was ever saved."""
    path = _resolve_existing_state_file("workspace_drivers.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            data = json.load(f)
        if repo:
            saved = data.get(os.path.realpath(repo))
            if saved:
                return saved
        return data.get(_LAST_DRIVER_KEY)
    except Exception:
        return None

def _norm_realpath(path: str) -> str:
    """Canonical form for path comparisons: resolve + normcase.

    On Windows the same directory surfaces with mixed drive-letter / component
    casing (env-var spelling, 8.3 short names), so raw path strings are not
    comparable with ``==``. Uses ``paths._resolve`` instead of bare
    ``os.path.realpath`` -- the latter can hang indefinitely on Windows when
    the path no longer exists (moved/deleted recents like a relocated Ashita
    tree). Mirrors ``_norm_path`` in job_scoping/sessions.
    """
    from .paths import _resolve
    return os.path.normcase(_resolve(path))


def _paths_same_workspace(a: str, b: str) -> bool:
    """True when two workspace roots refer to the same directory."""
    from .paths import same_workspace_path

    return same_workspace_path(a, b)


def _app_install_roots() -> list:
    """Paths that are the Marionette app itself, not user projects.

    The packaged checkout (~/.marionette/marionette), the live source root
    Electron passes as MARIONETTE_APP_ROOT / MARIONETTE_CHECKOUT, and the
    checkout that is actually running this process (derived from
    ``harness.__file__``) must never auto-appear as the open workspace or in
    PROJECTS recents -- users only see them if they open that folder manually
    for the current session. Entries are ``_norm_realpath`` canonical so
    comparisons stay case-insensitive on Windows.
    """
    roots = []
    for key in (
        "MARIONETTE_APP_ROOT",
        "HARNESS_APP_ROOT",
        "MARIONETTE_CHECKOUT",
        "HARNESS_CHECKOUT",
    ):
        raw = (os.environ.get(key) or "").strip()
        if raw:
            try:
                roots.append(_norm_realpath(raw))
            except OSError:
                pass
    packaged = os.path.join(os.path.expanduser("~"), ".marionette", "marionette")
    try:
        if os.path.isdir(packaged):
            roots.append(_norm_realpath(packaged))
    except OSError:
        pass
    # Whatever checkout is executing this backend -- catches both the
    # packaged ~/.marionette/marionette tree and a developer
    # Projects/marionette checkout when that is what Electron spawned.
    try:
        import harness as _harness_pkg
        _pkg_dir = os.path.dirname(os.path.abspath(_harness_pkg.__file__))
        _running = os.path.dirname(_pkg_dir)
        if _running:
            roots.append(_norm_realpath(_running))
    except Exception:
        pass
    # Dedupe while preserving order.
    out = []
    seen = set()
    for r in roots:
        if r and r not in seen:
            seen.add(r)
            out.append(r)
    return out


def _is_app_install_root(path: str) -> bool:
    """True when path is the Marionette app checkout (not a user project)."""
    if not path:
        return False
    try:
        rp = _norm_realpath(path)
    except OSError:
        return False
    return rp in set(_app_install_roots())


def _pick_boot_workspace(ws_data: dict) -> str:
    """Choose the workspace to restore on launch.

    Prefer the persisted ``repo`` key, then recents, skipping the app install
    root and vanished dirs. Empty string = open nothing (first-launch / scrubbed).
    """
    if not isinstance(ws_data, dict):
        return ""
    candidates = []
    repo = (ws_data.get("repo") or "").strip()
    if repo:
        candidates.append(repo)
    for r in (ws_data.get("recents") or []):
        r = (r or "").strip()
        if r and r not in candidates:
            candidates.append(r)
    for c in candidates:
        try:
            if c and os.path.isdir(c) and not _is_app_install_root(c):
                return c
        except OSError:
            continue
    return ""


# Recent-list persistence lives in harness.api.workspace; re-export historical
# names for tests and boot/open callers. Path/app-install deps are injected.
from .api.workspace import (  # noqa: E402
    WorkspaceRecentDeps as _WorkspaceRecentDeps,
    bind_recent_deps as _bind_workspace_recent_deps,
    forget_recent_workspace as _forget_recent_workspace,
    record_recent_workspace as _record_recent_workspace,
)

_bind_workspace_recent_deps(_WorkspaceRecentDeps(
    # Late-bind through module globals so test monkeypatches on harness.server
    # (e.g. _workspace_json_path) still reach recent-list persistence.
    workspace_json_path=lambda: _workspace_json_path(),
    resolve_existing_state_file=lambda name: _resolve_existing_state_file(name),
    paths_same_workspace=lambda a, b: _paths_same_workspace(a, b),
    is_app_install_root=lambda p: _is_app_install_root(p),
    restrict_to_owner=lambda p: restrict_to_owner(p),
    diag=lambda *a, **k: _diag(*a, **k),
))


# DURABLE STATE must be anchored BEFORE workspace.json / workspace_drivers
# restore. Saves write under ~/.pmharness/state/; if we restore first,
# _state_home() still points at ~/.pmharness and boot misses the saved
# driver — falling through to enabled_pilots()[0] (often glm-5.2).
# Always join under _pmharness_root() — never _state_home()/state, which
# would nest state/state once _state_home already prefers the durable dir.
if _state_dir:
    _cfg.state_dir = _state_dir
elif not _cfg.state_dir:
    # With no explicit HARNESS_STATE_DIR and no config value, state_dir was
    # left blank -- so the session and pilot each fell back to their OWN
    # throwaway mkdtemp(), landing swarm history / transcripts / job stores
    # in a fresh temp dir every launch that nothing ever reads again. Anchor
    # to a stable per-install dir so history survives close/reopen.
    _stable = default_state_dir()
    try:
        os.makedirs(_stable, exist_ok=True)
        _cfg.state_dir = _stable
        os.environ.setdefault("HARNESS_STATE_DIR", _stable)
    except Exception as e:
        _diag("server.stable_state_dir", e)

restrict_install_root(_cfg.state_dir)

_bind_cost_deps(_CostDeps(
    # Late-bind through module globals so test monkeypatches on harness.server
    # still reach cost helpers.
    diag=lambda *a, **k: _diag(*a, **k),
    get_cfg=lambda: _cfg,
    get_pilot=lambda: _pilot,
    get_runners=lambda: _runners,
    get_sessions=lambda: _sessions,
    get_session=lambda: _session,
    jobs_snapshot=lambda: _jobs_snapshot(),
))

# Isolate Marionette's router catalog from Cursor's shared PM models.json,
# then apply the Kimi > Grok > DeepSeek > Composer ladder (best-effort).
try:
    from .marionette_registry import boot_marionette_registry

    boot_marionette_registry()
except Exception as e:
    _diag("server.marionette_registry_boot", e)

# Same Electron app-run: restore boot spend/savings after a backend respawn.
try:
    _restore_boot_usage()
except Exception as e:
    _diag("server.boot_usage_restore_boot", e)

def _scrub_leaked_app_root_harness_repo() -> None:
    """Drop HARNESS_REPO when it points at the Marionette app checkout itself.

    Packaged Electron may inherit a process-level HARNESS_REPO equal to the
    app install root; that must not skip workspace.json boot restore. Direct
    CLI use without MARIONETTE_APP_ROOT is intentional even when the path is
    this running checkout (dev working in the Marionette repo).
    """
    repo = (_cfg.repo or os.environ.get("HARNESS_REPO") or "").strip()
    if not repo or not _is_app_install_root(repo):
        return
    app_root_env = (os.environ.get("MARIONETTE_APP_ROOT") or "").strip()
    if app_root_env:
        try:
            if _norm_realpath(repo) == _norm_realpath(app_root_env):
                _cfg.repo = ""
                os.environ.pop("HARNESS_REPO", None)
                return
        except OSError:
            pass
    packaged = os.path.join(os.path.expanduser("~"), ".marionette", "marionette")
    try:
        if os.path.isdir(packaged) and _norm_realpath(repo) == _norm_realpath(packaged):
            _cfg.repo = ""
            os.environ.pop("HARNESS_REPO", None)
    except OSError:
        pass


try:
    _scrub_leaked_app_root_harness_repo()
except Exception as e:
    _diag("server.scrub_leaked_app_root", e)

_ws_boot_path = _resolve_existing_state_file("workspace.json")
if not os.environ.get("HARNESS_REPO") and os.path.exists(_ws_boot_path):
    try:
        with open(_ws_boot_path, "r", encoding="utf-8-sig", errors="replace") as _ws_f:
            _ws_data = json.load(_ws_f)
        if not isinstance(_ws_data, dict):
            _ws_data = {}
        # Prefer last user project; never boot into the Marionette app
        # checkout even if an older build wrote it into workspace.json.
        from .paths import canonical_workspace_path

        _boot_repo = canonical_workspace_path(_pick_boot_workspace(_ws_data))
        if _boot_repo:
            _cfg.repo = _boot_repo
            os.environ["HARNESS_REPO"] = _boot_repo
            # from_env() ran before workspace.json restore and often left
            # swarm_adapter=demo; promote to agentic for the live project.
            try:
                from .swarm_adapter import ensure_repo_swarm_adapter
                ensure_repo_swarm_adapter(_cfg)
            except Exception as _sa_e:
                _diag("server.workspace_boot_swarm_adapter", _sa_e)
        # Scrub app-install paths left in recents by older builds so the
        # PROJECTS rail does not keep surfacing Marionette itself. Close the
        # read handle first -- Windows cannot replace an open file.
        try:
            _scrubbed = [
                r for r in (_ws_data.get("recents") or [])
                if r and os.path.isdir(r) and not _is_app_install_root(r)
            ]
            _prior = (_ws_data.get("repo") or "").strip()
            _persist_repo = _boot_repo or (
                _prior if _prior and not _is_app_install_root(_prior) and os.path.isdir(_prior) else ""
            )
            if _scrubbed != list(_ws_data.get("recents") or []) or _persist_repo != _prior:
                from .registry_wizard import write_json_atomic as _ws_atomic
                _ws_atomic(_workspace_json_path(), {"repo": _persist_repo, "recents": _scrubbed[:8]})
        except Exception as _scrub_e:
            _diag("server.workspace_boot_scrub", _scrub_e)
    except Exception as e:
        _diag("server.workspace_boot_load", e)

# Restore the model last used in the adopted workspace (parity with
# /api/workspace/open). Without this, the saved driver was only read on an
# explicit workspace switch, so every app relaunch silently reset the pilot
# to the compiled-in default even though the picker said the choice was saved.
if "HARNESS_DRIVER" not in os.environ:
    try:
        _boot_saved_driver = _get_workspace_driver(_cfg.repo)
        if _boot_saved_driver and _boot_saved_driver != _cfg.driver:
            _cfg.driver = _boot_saved_driver
            if not _context_window_is_fixed():
                try:
                    from .local_models import resolve_driver_context_window as _boot_ctx_window
                    _cfg.max_context_tokens = _boot_ctx_window(_cfg.driver, default=200000)
                    _cfg.max_context_tokens_pinned = False
                except Exception as e:
                    _diag("server.boot_driver_context_window", e)
    except Exception as e:
        _diag("server.boot_restore_workspace_driver", e)

# Replay persisted Settings-page values into the environment BEFORE the pilot
# is constructed (it snapshots several of these at build time). setdefault
# semantics: an explicit env var set by the host/shell always wins.
_load_env_settings()

# Masker-safe live key: if HARNESS_KEY_FILE points at a file, load it into the
# expected env var for the chosen reach before the Session builds its driver.
from .keys import load_api_keys_on_startup, get_api_key_status, get_env_var_for_reach, set_api_key, clear_api_key
from .keys import (
    get_bedrock_status,
    set_bedrock_credentials,
    clear_bedrock_credentials,
)
from .wiki_config import load_wiki_config_on_startup
from .wiki_backend import ensure_wiki_backend_async
load_api_keys_on_startup(_cfg.reach)
# Keys are now live: reconcile the agentic catalog against them BEFORE any
# route/swarm dispatch can read it. A restarted backend otherwise routes on rows
# left over from a provider it no longer has a credential for.
try:
    from .auto_registry import ensure_keyed_provider_registry_health
    ensure_keyed_provider_registry_health()
except Exception as e:
    _diag("server.keyed_registry_health_boot", e)
# The Electron host spawns the backend with a stripped PATH; make Node visible so
# CodeGraph (a Node CLI) works out of the box instead of reporting "unsupported".
_ensure_node_on_path()
load_wiki_config_on_startup()
# Boot a local wiki backend only when wiki.json / env already points at loopback.
# Fresh installs stay unconfigured so the UI can guide users to portablellm.wiki.
# Opt out: MARIONETTE_NO_WIKI=1.
ensure_wiki_backend_async()


def _driver_provider_available(spec: str) -> bool:
    """True if the provider backing a driver spec currently has a usable key.

    A ``provider:model`` spec is backed by that provider. A bare catalog name
    prefers any keyed harness provider that lists the model (so OpenCode Go
    ``deepseek-v4-flash`` stays available after OpenRouter is disconnected),
    then falls back to the reach provider (default OpenRouter).
    """
    from . import providers as _prov
    if not spec:
        return False
    # Stub/offline drivers (stub-oracle-v2, etc.) run deterministically with no
    # provider key, so they are always usable and must never be swapped out by
    # startup driver resolution. Mirrors doctor.py's spec.startswith("stub").
    if spec.startswith("stub"):
        return True
    if ":" in spec:
        prov_name = spec.split(":", 1)[0]
        p = _prov.get_provider(prov_name)
        return bool(p and p.available)
    # Bare catalog name: match build_pilot — a keyed provider that lists the
    # model wins over reach/OpenRouter (which may be explicitly disconnected).
    for p in _prov.available_providers():
        if spec in getattr(p, "pilot_models", ()):
            return True
    p = _prov.get_provider(_cfg.reach)
    return bool(p and p.available)


def _picker_spec_for(driver: str, pilots: list):
    """The picker spec *driver* names, or None.

    An enabled spec is 'provider:model'. The driver may be that spec, the bare
    model id, or a bare catalog name whose provider slug differs (e.g.
    'glm-5.2' vs 'openrouter:z-ai/glm-5.2').
    """
    if not driver or not pilots:
        return None
    if driver in pilots:
        return driver
    aliases = {driver}
    try:
        from pmharness.registry import load_catalog
        for m in load_catalog().get("models", []):
            if m.get("name") == driver and m.get("openrouter"):
                aliases.add(m["openrouter"])
    except Exception:
        pass
    for spec in pilots:
        model = spec.split(":", 1)[1] if ":" in spec else spec
        if spec in aliases or model in aliases:
            return spec
    return None


def _driver_in_picker(driver: str, pilots: list) -> bool:
    """True when *driver* is a live picker spec (or a bare/alias of one)."""
    return _picker_spec_for(driver, pilots) is not None


def _resolve_available_driver(skip=()):
    """Keep the active driver inside the live picker catalog.

    ``skip``: providers whose model did not load just now.

    The picker list (``enabled_pilots``) is the source of truth: a provider
    disconnect, Models toggle, or keyed-catalog change that drops the current
    spec must land on the first still-runnable model. An empty curated set is
    not a free pass to keep a driver that is no longer listed.
    """
    global _cfg
    try:
        if _cfg.driver.startswith("stub"):
            return
        from . import model_visibility as _mv
        candidates = [c for c in _mv.enabled_pilots() if c.split(":", 1)[0] not in skip]
        provider_ok = _driver_provider_available(_cfg.driver)
        if provider_ok and "HARNESS_DRIVER" in os.environ:
            return
        spec = _picker_spec_for(_cfg.driver, candidates) if provider_ok else None
        if spec:
            # A bare catalog alias (a saved 'glm-5.2') runs, but
            # the picker cannot label it or show its facts. Use the picker spec.
            _cfg.driver = spec
            return
        for spec in candidates:
            if _driver_provider_available(spec):
                _cfg.driver = spec
                # Recompute the context window inline (the _apply_model_context_window
                # helper is defined later in this module; avoid a forward reference).
                if not _context_window_is_fixed():
                    try:
                        from .local_models import resolve_driver_context_window
                        _cfg.max_context_tokens = resolve_driver_context_window(
                            _cfg.driver, default=200000,
                        )
                        _cfg.max_context_tokens_pinned = False
                    except Exception as e:
                        _diag("server.resolve_driver_context_window", e)
                return
    except Exception as e:
        _diag("server.resolve_available_driver", e)


def _resync_driver_after_model_curation() -> dict:
    """After Models toggles, keep the active pilot inside the enabled set.

    Returns {driver, changed} so the Settings UI / picker can refresh. Persists
    the new driver like /api/pilot/swap so a relaunch does not snap back to
    the compiled-in qwen default.
    """
    prev = _cfg.driver
    _resolve_available_driver()
    changed = _cfg.driver != prev
    failed: set = set()
    while changed:
        target = _cfg.driver
        try:
            _rebuild_pilot_and_session()
        except Exception as e:
            if _cfg.driver != target:
                # The model did not load (its provider can be down), and the rebuild put the old
                # model back. That one can be of a provider that is off: try the next provider.
                _diag("server.model_curation_driver_rebuild", e)
                failed.add(target.split(":", 1)[0])
                _resolve_available_driver(failed)
                changed = _cfg.driver != prev and _cfg.driver.split(":", 1)[0] not in failed
                continue
            # Busy mid-turn: leave the resolved _cfg.driver for the next
            # rebuild; still report the intended driver so the picker label
            # matches what will run after the turn.
            _diag("server.model_curation_driver_rebuild", e)
            # Busy: the next turn applies the session's stored driver, so
            # store the resolved one or it swaps back to the dropped model.
            active_id = _runners.active_view_id or _sessions.active
            if active_id:
                try:
                    _sessions.pilot_preferences(active_id, updates={"driver": _cfg.driver})
                except ValueError:
                    pass
        try:
            _save_workspace_driver(_cfg.repo, _cfg.driver)
        except Exception as e:
            _diag("server.model_curation_driver_persist", e)
        break
    # A rebuild that fails puts the old model back.
    return {"driver": _cfg.driver, "changed": _cfg.driver != prev}


import tempfile as _tf
from .session_goal import SessionGoalStore

_sessions = SessionStore(os.path.join(_cfg.state_dir or _tf.gettempdir(), "harness_sessions.json"))
SessionGoalStore.migrate_legacy(_cfg.state_dir, _sessions)

_resolve_available_driver()
# Tracker Session may share the global view config; each ConversationalSession
# runner gets its OWN HarnessConfig copy so mutating _cfg.repo (workspace open /
# cross-repo switch) cannot retarget a busy turn's tools/cwd.
_session = Session(_cfg, needs_model=False)
_pilot = ConversationalSession(_dc_replace(_cfg))
# Session and pilot each fall back to their OWN mkdtemp() when config.state_dir
# is blank (the default), landing run_swarm's job store (pilot's state_dir) and
# the tracker's read store (session's state_dir) in two DIFFERENT temp dirs. The
# Swarm Tracker (/api/swarm/live) and Session Jobs (/api/jobs) read the session
# store, so they stayed empty even after a real swarm ran in the pilot store.
# Pin the session to the pilot's store so both read exactly where jobs are written.
_session.state_dir = _pilot.state_dir
# Per-session runners: active VIEW is which session the UI attaches to; other
# sessions may keep executing under the concurrent-session lease. on_drop is
# wired below once _fold_runner_meters_into_boot_carry is defined.
_runners = SessionRunnerRegistry()
# Fold dropped-runner meters into boot carry (cost helpers own the fold).
_runners._on_drop = _fold_runner_meters_into_boot_carry
_mcp = McpManager()
# Serialize pilot rebinds so a /api/pilot swap and a workspace-switch rebuild
# cannot interleave their history-copy/rebind steps and leave a torn _pilot.
_pilot_swap_lock = threading.RLock()
# One-shot resume latch for self-edit backend restarts. Set ONLY by
# /api/session/persist or /api/restart (the explicit restart path); never by a
# trailing user turn alone. Survives *same Electron app-run* backend respawn via
# a state-dir flag stamped with HARNESS_APP_RUN_ID (mirrors boot_usage). Full
# quit / update relaunch mints a new app-run id so a leftover latch cannot
# ghost-resume the last turn on reopen.
_resume_latch = False
# Owning view / harness session id for the armed latch (empty = unbound legacy).
_resume_latch_session_id = ""
from .pty_manager import PtyManager
_pty = PtyManager()
_pilot._mcp = _mcp
_pilot._session_store = _sessions
_init_platform_lock()
_seed_agentic_catalog()
# Seed boot-pill swarm aggregation with the workspace adopted at process start.
if _cfg.repo and os.path.isdir(_cfg.repo):
    _BOOT_REPOS.add(os.path.abspath(_cfg.repo))


def _resume_latch_path() -> str:
    return os.path.join(_cfg.state_dir or _tf.gettempdir(), ".resume_latch")


def _resume_latch_app_run_id() -> str:
    return (os.environ.get("HARNESS_APP_RUN_ID") or "").strip()


def _resume_latch_sole_session_id() -> str:
    """Return the only session id when exactly one row exists; else empty."""
    try:
        rows = _sessions.rows()
    except Exception:
        return ""
    if len(rows) != 1:
        return ""
    return str(rows[0].get("id") or "").strip()


def _resolve_resume_latch_session_id(session_id: Optional[str] = None) -> str:
    """Prefer explicit id, then active view / harness session id."""
    sid = (session_id or "").strip()
    if sid:
        return sid
    try:
        active = (_sessions.active or "").strip()
    except Exception:
        active = ""
    if active:
        return active
    return (getattr(_pilot, "harness_session_id", None) or "").strip()


def _set_resume_latch(session_id: Optional[str] = None) -> None:
    """Arm the one-shot auto-resume signal for the owning session view."""
    global _resume_latch, _resume_latch_session_id
    sid = _resolve_resume_latch_session_id(session_id)
    _resume_latch = True
    _resume_latch_session_id = sid
    try:
        p = _resume_latch_path()
        payload = {
            "v": 1,
            "armed": True,
            "app_run_id": _resume_latch_app_run_id(),
            "session_id": sid,
        }
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, separators=(",", ":"))
            f.write("\n")
        restrict_to_owner(p)
    except Exception as e:
        _diag("server.resume_latch_set", e)


def _clear_resume_latch() -> None:
    """Consume the latch (in-memory + on disk) so a later view cannot re-fire."""
    global _resume_latch, _resume_latch_session_id
    _resume_latch = False
    _resume_latch_session_id = ""
    try:
        p = _resume_latch_path()
        if os.path.exists(p):
            os.unlink(p)
    except Exception as e:
        _diag("server.resume_latch_clear", e)


def _parse_resume_latch_file(raw: str) -> Tuple[bool, str, str]:
    """Return ``(armed, stored_app_run_id, session_id)`` from on-disk latch."""
    text = (raw or "").strip()
    if not text:
        return False, "", ""
    # Legacy plain flag from pre-fence builds.
    if text == "1":
        return True, "", ""
    try:
        data = json.loads(text)
    except Exception:
        return False, "", ""
    if not isinstance(data, dict) or not data.get("armed"):
        return False, "", ""
    return (
        True,
        str(data.get("app_run_id") or "").strip(),
        str(data.get("session_id") or "").strip(),
    )


def _resume_latch_owner_matches(request_session_id: str) -> bool:
    """Fail closed unless the request names the latch owner.

    Unbound (missing session_id) latches are honored only when a single session
    exists and the request names that session.
    """
    if not _resume_latch:
        return False
    req = (request_session_id or "").strip()
    if not req:
        return False
    owner = (_resume_latch_session_id or "").strip()
    if owner:
        return req == owner
    sole = _resume_latch_sole_session_id()
    return bool(sole) and req == sole


def _load_resume_latch() -> None:
    """Adopt a same-app-run latch left by an intentional backend restart."""
    global _resume_latch, _resume_latch_session_id
    try:
        p = _resume_latch_path()
        if not os.path.exists(p):
            _resume_latch = False
            _resume_latch_session_id = ""
            return
        with open(p, encoding="utf-8", errors="replace") as f:
            armed, stored_run_id, stored_sid = _parse_resume_latch_file(f.read())
        current_run_id = _resume_latch_app_run_id()
        # Electron stamps HARNESS_APP_RUN_ID once per shell process. Same-process
        # crash respawn keeps the id; Settings / update / full quit mint a new
        # one — reject leftover latches from the previous app run.
        if armed and current_run_id:
            adopt = stored_run_id == current_run_id
        elif armed and not current_run_id:
            # Bare CLI / hermetic tests: no app-run fence available; honor the
            # latch only when the file itself has no foreign run id.
            adopt = not stored_run_id
        else:
            adopt = False
        if adopt and not stored_sid:
            # Pre-session-scope disk latch: bind only when a sole session exists.
            stored_sid = _resume_latch_sole_session_id()
            if not stored_sid:
                adopt = False
        _resume_latch = bool(adopt)
        _resume_latch_session_id = stored_sid if adopt else ""
        if not _resume_latch:
            _clear_resume_latch()
    except Exception as e:
        _diag("server.resume_latch_load", e)
        _resume_latch = False
        _resume_latch_session_id = ""


def _peek_resume_pending(idle: bool, session_id: str = "") -> bool:
    """True when the latch is armed for ``session_id`` and the pilot is idle."""
    return bool(
        _resume_latch and idle and _resume_latch_owner_matches(session_id)
    )


def _consume_resume_pending(idle: bool, session_id: str = "") -> bool:
    """True once when armed for ``session_id`` and idle; then clear it."""
    if not (
        _resume_latch and idle and _resume_latch_owner_matches(session_id)
    ):
        return False
    _clear_resume_latch()
    return True


def _copy_pilot_meters(old_pilot: Any, new_pilot: Any) -> None:
    """Copy cost meters onto a replacement runner (legacy / explicit opt-in).

    Idle model swap and same-view rebuild no longer use this -- they freeze
    meters into ``_BOOT_METER_CARRY`` / ``_BOOT_CARRY_COST_USD`` at the old
    rates instead, so historical ``est_cost_usd`` cannot jump when the new
    model is cheaper or dearer. Prefer ``_freeze_pilot_meters_into_boot_carry``.
    """
    for attr in _BOOT_METER_ATTRS:
        try:
            setattr(new_pilot, attr, getattr(old_pilot, attr, getattr(new_pilot, attr, 0)))
        except Exception:
            pass


def _runner_config_snapshot() -> HarnessConfig:
    """Per-runner HarnessConfig copy so mutating ``_cfg.repo`` cannot retarget a busy turn."""
    return _dc_replace(_cfg)


def _bind_pilot_services(pilot: Any) -> None:
    """Attach shared MCP / session-store handles to a runner."""
    pilot._mcp = _mcp
    pilot._session_store = _sessions
    pilot._on_wiki_ingest = _clear_wiki_graph_cache


def _build_conversational_pilot(*, config: Optional[HarnessConfig] = None, copy_meters_from: Any = None) -> ConversationalSession:
    """Construct a ConversationalSession with a frozen per-runner config copy.

    New runners start at zero meters -- idle rebuild/swap freezes spend into
    boot carry instead of copying token counters. ``copy_meters_from`` may
    still opt into legacy meter copy + auto-distill continuity; attach/create
    must omit it.
    """
    new_pilot = ConversationalSession(config if config is not None else _runner_config_snapshot())
    _bind_pilot_services(new_pilot)
    if copy_meters_from is not None:
        _copy_pilot_meters(copy_meters_from, new_pilot)
        try:
            new_pilot._auto_distill = getattr(
                copy_meters_from, "_auto_distill", getattr(new_pilot, "_auto_distill", False)
            )
        except Exception:
            pass
    return new_pilot


def _lease_exhausted_body(exc: Optional[BaseException] = None) -> dict:
    """Build the shared lease_exhausted 409 JSON from the live registry.

    Titles come from SessionStore when cheap (unscoped list); missing titles
    are omitted rather than blocking the response.
    """
    titles_by_id: dict[str, str] = {}
    try:
        for row in _sessions.list():
            sid = str(row.get("id") or "")
            title = str(row.get("title") or "").strip()
            if sid and title:
                titles_by_id[sid] = title
    except Exception as e:
        _diag("server.lease_exhausted_titles", e)
    return build_lease_exhausted_payload(
        _runners,
        error=str(exc) if exc else None,
        titles_by_id=titles_by_id or None,
    )


def _attach_view(
    session_id: str,
    *,
    factory=None,
    load_transcript_on_create: bool = True,
    defer_cold_build: Optional[bool] = None,
    view_repo: Optional[str] = None,
) -> Any:
    """Point the UI at ``session_id`` via the runner registry.

    Body lives in ``harness.api.attach.attach_view``; this wrapper injects
    live module globals so tests can keep patching ``harness.server``.
    """
    from .api.attach import attach_view
    with _pilot_swap_lock:
        outgoing = _runners.active_view_id
        if outgoing and any(r["id"] == outgoing for r in _sessions.rows()):
            _sessions.pilot_preferences(outgoing, seed_driver=_cfg.driver)
        existing = _runners.get(session_id)
        # A runner with driver "" has no model picked and keeps it. With no runner,
        # the live driver is only the seed: pilot_preferences decides.
        seed = getattr(getattr(existing, "config", None), "driver", None)
        if not isinstance(seed, str):
            seed = _cfg.driver
        prefs = _sessions.pilot_preferences(session_id, seed_driver=seed)
        previous_driver = _cfg.driver
        _cfg.driver = prefs.get("driver", "")
        try:
            _apply_model_context_window()
            attach_services = _attach_services()
            attach_services.lock_already_held = True
            return attach_view(
                session_id,
                attach_services,
                factory=factory,
                load_transcript_on_create=load_transcript_on_create,
                defer_cold_build=defer_cold_build,
                view_repo=view_repo,
            )
        except Exception:
            _cfg.driver = previous_driver
            _apply_model_context_window()
            raise


def _ensure_background_runner(session_id: str) -> Any:
    """Runner for ``session_id`` with no change to the active view.

    A nested child (or a parent woken by a child report) runs while the UI
    shows another session. The runner works in the child's worktree.
    """
    from .api.attach import fork_runner_config
    from .deferred_attach import is_deferred_placeholder
    from .nested_sessions import run_repo
    from .local_models import resolve_driver_context_window

    existing = _runners.get(session_id)
    if existing is not None:
        if is_deferred_placeholder(existing):
            existing.ensure_ready(timeout=120.0)
            return _runners.get(session_id)
        return existing
    row = next((r for r in _sessions.rows() if r.get("id") == session_id), None)
    if row is None:
        raise RuntimeError("unknown session")
    repo = run_repo(row) or session_stored_root(row) or _cfg.repo or ""
    driver = _sessions.pilot_preferences(session_id, seed_driver=_cfg.driver).get("driver", "")
    config = _runner_config_snapshot()
    config.repo = repo
    config.driver = driver
    if not _context_window_is_fixed():
        config.max_context_tokens = resolve_driver_context_window(driver, default=200000)
        config.max_context_tokens_pinned = False
    config = fork_runner_config(session_id, [row], _sessions_state_dir(), config)
    built = _build_conversational_pilot(config=config)
    built.harness_session_id = session_id
    built.bind_prompt_queue(_sessions_state_dir(), session_id)
    history = load_runner_transcript(_sessions_state_dir(), session_id)
    if history:
        built.load_history(history)
    for hook in ("reload_session_goal", "reload_session_todos"):
        fn = getattr(built, hook, None)
        if callable(fn):
            try:
                fn()
            except Exception as exc:
                _diag("server.background_runner_" + hook, exc)
    runner = _runners.get_or_create(session_id, lambda: built)
    if runner is not built:
        try:
            built.release_warm_acp(reason="session_switch")
        except Exception as exc:
            _diag("server.background_runner_release", exc)
    return runner


def _nested_persist(session_id: str, runner: Any) -> None:
    if _runners.get(session_id) is runner:
        persist_live_transcript(runner, runner.config.state_dir or _sessions_state_dir(),
                                session_id, writer=save_transcript)


def _nested_run_turn(session_id: str, message: str, *, resume: bool = False, driver: str = "",
                     token: int = 0) -> None:
    from .headless_turn import start_headless_turn
    from .nested_sessions import supervisor
    from .api.streams import stream_chat

    def _stream(handler, text, *, session_id, resume):
        return stream_chat(handler, text, None, _stream_services(), resume=resume,
                           session_id=session_id)

    def _refused(sid, handler):
        sup = supervisor()
        if sup is not None:
            sup.refused(sid, _refusal_text(handler.body))

    def _error(sid, exc):
        _diag("server.nested_turn", exc, msg=f"sid={sid}")
        sup = supervisor()
        if sup is not None:
            sup.refused(sid, _refusal_text(str(exc)) or type(exc).__name__)

    def _exited(sid, outcome):
        sup = supervisor()
        if sup is not None:
            sup.turn_exited(sid, token, outcome)

    start_headless_turn(session_id, message, stream=_stream, prepare=_ensure_background_runner,
                        on_refused=_refused, on_error=_error, on_exit=_exited, resume=resume)


def _refusal_text(body: str) -> str:
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        return str(body or "")
    if isinstance(data, dict):
        if data.get("code") == "lease_exhausted":
            return ("No free session slot: every concurrent session is busy. Wait for a "
                    "session to finish, or raise HARNESS_MAX_CONCURRENT_SESSIONS.")
        return str(data.get("error") or body)
    return str(body or "")


def _nested_add_worktree(repo: str, branch: str) -> dict:
    from .worktrees import add_worktree
    from .nested_sessions import lock_worktree, seed_codegraph
    tree = add_worktree(repo, branch)
    lock_worktree(tree["path"], "Marionette nested session")
    seed_codegraph(repo, tree["path"])
    return tree


def _nested_archive_row(session_id: str, archived: bool) -> tuple:
    from .api.sessions import archive_session_row
    return archive_session_row(session_id, archived, _session_services())


def _nested_drop_runner(session_id: str) -> None:
    from .api.sessions import _drop_runner
    _drop_runner(session_id, _session_services(), "server.nested_archive_drop_runner")


def _nested_picker_models() -> list:
    from . import model_visibility as _mv
    return list(_mv.enabled_pilots())


def _nested_resolve_model(model: str) -> Optional[str]:
    """The picker spec ``model`` names, or None. The same allowlist as the picker."""
    return _picker_spec_for(model, _nested_picker_models())


def _nested_recent_projects() -> list:
    from .operator_read_roots import opened_workspaces
    return opened_workspaces(os.path.dirname(_resolve_existing_state_file("workspace.json")))


def _install_nested_supervisor() -> Any:
    from .nested_sessions import NestServices, NestedSupervisor, set_supervisor
    sup = NestedSupervisor(NestServices(
        sessions=_sessions,
        get_runner=_runners.get,
        runner_status=_runners.status,
        run_turn=_nested_run_turn,
        persist=_nested_persist,
        diag=_diag,
        add_worktree=_nested_add_worktree,
        ensure_runner=_ensure_background_runner,
        archive_row=_nested_archive_row,
        drop_runner=_nested_drop_runner,
        resolve_model=_nested_resolve_model,
        picker_models=_nested_picker_models,
        state_dir=_sessions_state_dir,
        recent_projects=_nested_recent_projects,
    ))
    set_supervisor(sup)
    return sup


def _ensure_active_pilot_ready(*, timeout: float = 120.0) -> Any:
    """Block until the active view's deferred cold build finishes (if any)."""
    from .api.attach import ensure_active_pilot_ready
    return ensure_active_pilot_ready(_attach_services(), timeout=timeout)


def _gate_active_pilot_ready(*, timeout: float = 120.0) -> Optional[dict]:
    """Ensure the active pilot is a real ConversationalSession."""
    from .api.attach import gate_active_pilot_ready
    return gate_active_pilot_ready(_attach_services(), timeout=timeout)


def _attach_view_transcript_payload(runner: Any, session_id: str) -> dict[str, list]:
    """Transcript for attach/switch responses (live runner, else disk)."""
    from .api.attach import attach_view_transcript_payload
    return attach_view_transcript_payload(runner, session_id, _attach_services())


def _save_active_transcript() -> None:
    """Persist the outgoing active session's live transcript (if any).

    Take the swap lock and read the registered runner so a deferred cold
    attach cannot replace ``_pilot`` with an empty real session between
    ``export_transcript_data`` and the write. Workspace/open, session
    switch, and create all flush through this helper.

    ``sid`` and its runner resolve together under the lock. Switch/create
    move the store's active id to the target before ``attach_view``, so the
    global ``_pilot`` may still be the outgoing session's runner; it is only
    trusted when the registry's active view is ``sid``.
    """
    with _pilot_swap_lock:
        sid = getattr(_sessions, "active", None)
        if not sid:
            return
        runner = _runners.get(sid)
        if runner is None:
            if _runners.active_view_id != sid or _pilot is None:
                return
            runner = _pilot
        persist_live_transcript(
            runner, _sessions_state_dir(), sid, writer=save_transcript,
        )


_load_resume_latch()


def _reap_stale_swarms_on_boot() -> None:
    """Sweep dead-but-'running' jobs to 'stalled' in every store the tracker
    reads (harness store + the per-project CLI store). Pre-update zombies --
    jobs whose orchestrator died with the old process -- otherwise show as
    running forever and can't be cancelled, since there is nothing left to
    cancel."""
    try:
        from puppetmaster.liveness import reap_stalled_jobs
    except Exception as e:
        _diag("server.boot_reaper_import", e)
        return
    stores = []
    try:
        stores.append(_session.state().store)
    except Exception as e:
        _diag("server.boot_reaper_harness_store", e)
    try:
        from .cli_job_merge import open_cli_durable_state
        cli_state = open_cli_durable_state(_cfg.repo or "")
        if cli_state is not None:
            stores.append(cli_state.store)
    except Exception as e:
        _diag("server.boot_reaper_cli_store", e)
    for store in stores:
        try:
            reaped = reap_stalled_jobs(store)
            if reaped:
                _diag(
                    "server.boot_reaper",
                    msg=f"stalled {len(reaped)} zombie job(s): "
                        f"{[r['job_id'] for r in reaped]}",
                )
        except Exception as e:
            _diag("server.boot_reaper_sweep", e)
    try:
        from . import worktrees as _wt
        repo = str(getattr(_cfg, "repo", "") or "").strip()
        if repo:
            result = _wt.reap_stale_managed_worktrees(repo)
            reaped_trees = int(result.get("count") or 0)
            if reaped_trees:
                _diag(
                    "server.boot_worktree_reaper",
                    msg=f"removed {reaped_trees} stale managed worktree(s)",
                )
            leftover = _wt.prune_orphan_edit_branches(repo)
            pruned = int(leftover.get("count") or 0)
            if pruned:
                _diag(
                    "server.boot_branch_prune",
                    msg="deleted {} leftover local branch(es)".format(pruned),
                )
    except Exception as e:
        _diag("server.boot_worktree_reaper", e)


threading.Thread(target=_reap_stale_swarms_on_boot, daemon=True).start()


def _sessions_state_dir() -> str:
    return _cfg.state_dir or _tf.gettempdir()


def _ledger_view(session_id: str, job_reports: list) -> dict:
    """The session's usage ledger view, with the provider-side check."""
    from .usage_ledger.reconcile import openrouter_reconciliation
    from .usage_ledger.summary import ledger_view

    view = ledger_view(_sessions_state_dir(), session_id, job_reports)
    if any(row["provider"] == "openrouter" for row in view["by_route"]):
        view["reconcile"] = {"openrouter": openrouter_reconciliation(_sessions_state_dir())}
    return view


def _ledger_fingerprint(session_id: str) -> tuple:
    from .usage_ledger.store import ledger_for

    try:
        return ledger_for(_sessions_state_dir()).fingerprint(session_id)
    except Exception:
        return ()


_CODEGRAPH_REASON_UNSET = object()


def _set_codegraph_status(
    status: str,
    reason: Any = _CODEGRAPH_REASON_UNSET,
) -> None:
    """Mutate codegraph status globals (injected into SessionServices).

    Passing only ``status`` leaves ``_codegraph_status_reason`` untouched
    (matches prior inline assignments for ready/unsupported). Passing an
    explicit ``reason`` (including ``None``) updates both.
    """
    from .api import codegraph_index as _cgi
    if reason is _CODEGRAPH_REASON_UNSET:
        _cgi.set_codegraph_status(status)
    else:
        _cgi.set_codegraph_status(status, reason)


def _session_services():
    """Build SessionServices from live server module globals (call-time lookup)."""
    from .api.sessions import SessionServices
    return SessionServices(
        sessions=_sessions,
        runners=_runners,
        cfg=_cfg,
        get_pilot=lambda: _pilot,
        sessions_state_dir=_sessions_state_dir,
        save_active_transcript=_save_active_transcript,
        attach_view=_attach_view,
        sync_pilot_session_id=_sync_pilot_session_id,
        clear_active_pilot=_clear_active_pilot,
        pilot_swap_lock=_pilot_swap_lock,
        diag=_diag,
        is_app_install_root=_is_app_install_root,
        ensure_home_workspace=_ensure_home_workspace,
        prepare_home_workspace=_prepare_home_workspace,
        home_workspace_path=_home_workspace_path,
        note_boot_repo=_note_boot_repo,
        record_recent_workspace=_record_recent_workspace,
        puppetmaster_available=_puppetmaster_available,
        index_codegraph_bg=_index_codegraph_bg,
        maybe_refresh_codegraph=_maybe_refresh_codegraph,
        get_codegraph_status=_get_codegraph_status,
        lease_exhausted_body=_lease_exhausted_body,
        attach_view_transcript_payload=_attach_view_transcript_payload,
        parse_bool=_parse_bool,
        set_codegraph_status=_set_codegraph_status,
    )


def _chat_archive_services():
    from .api.chat_archive import ChatArchiveServices
    return ChatArchiveServices(
        state_dir=_sessions_state_dir,
        list_sessions=lambda: _sessions.rows(),
    )


def _stream_services():
    """Build StreamServices from live server module globals (call-time lookup)."""
    from .api.streams import StreamServices
    return StreamServices(
        cfg=_cfg,
        sessions=_sessions,
        get_pilot=lambda: _pilot,
        get_session=lambda: _session,
        ensure_pilot_matches_driver=_ensure_pilot_matches_driver,
        ensure_session_driver=_ensure_session_driver,
        maybe_refresh_codegraph=_maybe_refresh_codegraph,
        pilot_preflight=_pilot_preflight,
        checkpoint_transcript=_checkpoint_transcript,
        finalize_turn=_finalize_turn,
        upload_dir=_UPLOAD_DIR,
        auto_budget_from_env=lambda: AutoBudget.from_env(),
        pilot_swap_lock=_pilot_swap_lock,
        get_runners=lambda: _runners,
    )


def _job_services():
    """Build JobServices from live server module globals (call-time lookup)."""
    from .api.jobs import JobServices
    return JobServices(
        cfg=_cfg,
        sessions=_sessions,
        get_pilot=lambda: _pilot,
        get_session=lambda: _session,
        diag=_diag,
        scoped_jobs_snapshot=_scoped_jobs_snapshot,
        scoped_jobs_with_stores=_scoped_jobs_with_stores,
        retry_on_locked=_retry_on_locked,
        swarm_registry=_swarm_registry,
        job_status_is_terminal=_job_status_is_terminal,
        slim_swarm_list_artifacts=_slim_swarm_list_artifacts,
        job_swarm_accounting=_job_swarm_accounting,
        task_swarm_accounting=_task_swarm_accounting,
        routing_saved_usd=_routing_saved_usd,
        routing_saved_usd_detail=_routing_saved_usd_detail,
        delegation_saved_usd_detail=_delegation_saved_usd_detail,
        cache_saved_usd_swarm=_cache_saved_usd_swarm,
        cache_saved_usd_swarm_detail=_cache_saved_usd_swarm_detail,
        tokens_cached_swarm=_tokens_cached_swarm,
        repo_session_stamped_meters=_repo_session_stamped_meters,
        session_cost_split=_session_cost_split,
        cache_savings=_cache_savings,
        tool_output_savings_fields=_tool_output_savings_fields,
        cost_source_label=_cost_source_label,
    )


def _wiki_services():
    """Build WikiServices from live server module globals (call-time lookup)."""
    from .api.wiki import WikiServices
    return WikiServices(
        cfg=_cfg,
        get_pilot=lambda: _pilot,
    )


def _invalidate_pilot_tools_schema() -> None:
    """Hatch: drop the live conversation's frozen tools[] snapshot."""
    fn = getattr(_pilot, "_invalidate_tools_schema", None)
    if callable(fn):
        try:
            fn()
        except Exception:
            pass


def _mcp_services():
    """Build McpServices from live server module globals (call-time lookup)."""
    from .api.mcp import McpServices
    return McpServices(mcp=_mcp, on_tools_changed=_invalidate_pilot_tools_schema)


def _plugin_services():
    """Build PluginServices from live server module globals (call-time lookup)."""
    from .api.plugins import PluginServices
    return PluginServices(mcp=_mcp, diag=_diag)


def _environment_services():
    """Build EnvironmentServices from live config (call-time lookup)."""
    from .api.environment import EnvironmentServices
    return EnvironmentServices(
        get_repo=lambda: (_cfg.repo if _cfg else None),
    )


def _skills_services():
    """Build SkillsServices from live server module globals (call-time lookup)."""
    from .api.skills import SkillsServices
    return SkillsServices(
        skills=_skills,
        rules=_rules,
        memory=_memory,
        get_pilot=lambda: _pilot,
        memory_char_limit=MEMORY_CHAR_LIMIT,
        memory_graph=_memory_graph,
    )


def _worktree_services():
    """Build WorktreeServices from live server module globals (call-time lookup)."""
    from .api.worktrees import WorktreeServices
    return WorktreeServices(cfg=_cfg, parse_bool=_parse_bool)


def _terminal_services():
    """Build TerminalServices from live server module globals (call-time lookup)."""
    from .api.terminals import TerminalServices
    return TerminalServices(cfg=_cfg, pty=_pty)


def _sse_services():
    """Build SseServices from live server module globals (call-time lookup)."""
    from .api.sse import SseServices
    return SseServices(
        ring_lookup=_sse_ring_lookup,
        current_generation=_sse_ring_current_generation,
        default_session_id=lambda: (
            _sessions.active or getattr(_pilot, "harness_session_id", "") or ""
        ),
    )


def _pilot_services():
    """Build PilotServices from live server module globals (call-time lookup)."""
    from .api.pilot import PilotServices
    return PilotServices(
        cfg=_cfg,
        get_pilot=lambda: _pilot,
        apply_model_context_window=_apply_model_context_window,
        save_workspace_driver=_save_workspace_driver,
        perform_pilot_swap=_perform_pilot_swap,
    )


def _commands_services():
    """Build CommandsServices from live server module globals (call-time lookup)."""
    from .api.commands import CommandsServices
    return CommandsServices(commands=_commands, cfg=_cfg)


def _reload_credentials() -> None:
    """The saved keys opened after the start: do what the start does with them."""
    from .credential_pool import reload_after_unlock

    reload_after_unlock()
    load_api_keys_on_startup(_cfg.reach)
    load_wiki_config_on_startup()
    from .auto_registry import sync_agentic_registry_safe

    sync_agentic_registry_safe()
    try:
        if _pilot is not None and _driver_provider_available(_cfg.driver):
            _rebuild_pilot_and_session()
    except Exception as e:
        # A busy session keeps its pilot. The next turn reads the keys.
        _diag("server.reload_credentials", e)


def _seal_services():
    from .api.seal import SealServices
    return SealServices(get_sessions=lambda: _sessions, reload_credentials=_reload_credentials)


def _command_approval_services():
    """Build command approval services from the session runner registry."""
    from .api.command_approvals import CommandApprovalServices
    return CommandApprovalServices(get_runners=lambda: _runners)


def _hooks_services():
    """Build HooksServices from live server module globals (call-time lookup)."""
    from .api.hooks import HooksServices
    return HooksServices(parse_bool=_parse_bool)


def _checkpoint_services():
    """Build CheckpointServices from live server module globals (call-time lookup)."""
    from .api.checkpoints import CheckpointServices
    return CheckpointServices(
        cfg=_cfg,
        get_active_session_id=lambda: _sessions.active or "",
    )


def _git_services():
    """Build GitServices from live server module globals (call-time lookup)."""
    from .api.git import GitServices
    return GitServices(cfg=_cfg)


def _review_services():
    """Build ReviewServices from live server module globals (call-time lookup)."""
    from .api.reviews import ReviewServices
    return ReviewServices(
        cfg=_cfg,
        get_pilot=lambda: _pilot,
        resolve_editor_path=_resolve_editor_path,
        strip_markdown_fences=_strip_markdown_fences,
    )


def _registry_services():
    """Build RegistryServices from live server module globals (call-time lookup)."""
    from .api.registry import RegistryServices
    return RegistryServices(diag=_diag)


def _platform_services():
    """Build PlatformServices from live server module globals (call-time lookup)."""
    from .api.platform import PlatformServices
    return PlatformServices(
        get_platform_json_path=_get_platform_json_path,
        write_platform_json_atomic=_write_platform_json_atomic,
        get_platform_adapters=_get_platform_adapters,
        diag=_diag,
    )


def _resource_counts() -> dict:
    """Sizes of what the backend holds (counts only; see api/resources)."""
    from .api import wiki as _wiki_mod
    from . import pm_dashboard as _dash, swarm_run_facts as _facts
    runners = list(getattr(_runners, "_runners", {}).values())
    return {
        "session_runners": len(runners),
        "local_job_rows": sum(len(getattr(r, "_local_jobs", {}) or {}) for r in runners),
        "foreign_job_rows": sum(len(getattr(r, "_foreign_local_jobs", {}) or {}) for r in runners),
        "terminals": len(getattr(_pty, "_sessions", {})),
        "sse_rings": len(_sse_rings),
        "mcp_clients": len(getattr(_mcp, "_clients", {})),
        "owned_dashboards": len(_dash._owned),
        "wiki_graph_cache": len(_wiki_mod.wiki_graph_cache),
        "env_probe_cache": len(_facts._probe_cache),
    }


def _resource_services():
    from .api.resources import ResourceServices
    return ResourceServices(counts=_resource_counts)


def _doctor_services():
    """Build DoctorServices from live server module globals (call-time lookup)."""
    from .api.doctor import DoctorServices

    return DoctorServices(
        get_driver=lambda: getattr(_cfg, "driver", "") or "",
        get_reach=lambda: getattr(_cfg, "reach", "") or "",
        get_repo=lambda: getattr(_cfg, "repo", "") or "",
    )


def _codegraph_services():
    """Build CodegraphServices from live server module globals (call-time lookup)."""
    from .api.codegraph import CodegraphServices
    from .api import codegraph_index as _cgi
    import time as _time

    def _set_reason(reason: str) -> None:
        _cgi.codegraph_status_reason = reason

    def _set_live_status(status: str) -> None:
        _cgi.codegraph_status = status

    def _status_cache_put(repo: str, payload) -> None:
        _cgi.codegraph_status_cache[repo] = (
            _time.monotonic() + _cgi.CODEGRAPH_STATUS_TTL, payload)

    return CodegraphServices(
        cfg=_cfg,
        index_alive=_codegraph_index_alive,
        reindex_bg=_reindex_codegraph_bg,
        index_bg=_index_codegraph_bg,
        get_status=_get_codegraph_status,
        get_reason=lambda: _cgi.codegraph_status_reason,
        set_reason=_set_reason,
        get_live_status=lambda: _cgi.codegraph_status,
        set_live_status=_set_live_status,
        get_preflight=lambda: _cgi.codegraph_preflight,
        get_suggested_action=lambda: _cgi.codegraph_suggested_action,
        puppetmaster_available=_puppetmaster_available,
        codegraph_indexed=_codegraph_indexed,
        status_cache_get=lambda repo: _cgi.codegraph_status_cache.get(repo),
        status_cache_put=_status_cache_put,
        status_cache_pop=lambda repo: _cgi.codegraph_status_cache.pop(repo, None),
        fail_until_for=lambda repo: float(_cgi.codegraph_fail_until.get(repo) or 0),
        puppetmaster_cmd=_puppetmaster_cmd,
        status_ttl=_cgi.CODEGRAPH_STATUS_TTL,
    )


def _workspace_services():
    """Build WorkspaceServices from live server module globals (call-time lookup)."""
    from .api.workspace import WorkspaceServices

    _UNSET = object()

    def _clear_active_codegraph() -> None:
        from .api.codegraph_index import clear_active_codegraph
        clear_active_codegraph()

    def _set_codegraph_status(status: str, reason=_UNSET) -> None:
        from .api import codegraph_index as _cgi
        if reason is _UNSET:
            _cgi.set_codegraph_status(status)
        else:
            _cgi.set_codegraph_status(status, reason)

    return WorkspaceServices(
        cfg=_cfg,
        invalidate_metadata_view=_runners.metadata_view.invalidate,
        restore_metadata_view=_runners.metadata_view.restore,
        invalidate_metadata_sources=_runners.metadata_view.invalidate_sources,
        parse_bool=_parse_bool,
        ws=_ws,
        paths_same_workspace=_paths_same_workspace,
        forget_recent_workspace=_forget_recent_workspace,
        clear_active_codegraph=_clear_active_codegraph,
        get_codegraph_status=_get_codegraph_status,
        workspace_json_path=_workspace_json_path,
        home_workspace_path=_home_workspace_path,
        prepare_home_workspace=_prepare_home_workspace,
        is_app_install_root=_is_app_install_root,
        diag=_diag,
        sessions=_sessions,
        save_active_transcript=_save_active_transcript,
        note_boot_repo=_note_boot_repo,
        get_workspace_driver=_get_workspace_driver,
        apply_model_context_window=_apply_model_context_window,
        record_recent_workspace=_record_recent_workspace,
        sessions_state_dir=_sessions_state_dir,
        session_belongs_to_workspace=session_belongs_to_workspace,
        attach_view=_attach_view,
        lease_exhausted_body=_lease_exhausted_body,
        lease_exhausted_error=LeaseExhaustedError,
        puppetmaster_available=_puppetmaster_available,
        set_codegraph_status=_set_codegraph_status,
        index_codegraph_bg=_index_codegraph_bg,
        maybe_refresh_codegraph=_maybe_refresh_codegraph,
    )


def _settings_services():
    """Build SettingsServices from live server module globals (call-time lookup)."""
    from .api.settings import SettingsServices
    return SettingsServices(
        cfg=_cfg,
        pilot_preflight=_pilot_preflight,
        get_pilot=lambda: _pilot,
        get_session=lambda: _session,
        parse_bool=_parse_bool,
        set_api_key=set_api_key,
        clear_api_key=clear_api_key,
        rebuild_pilot_and_session=_rebuild_pilot_and_session,
        available_pilots=_available_pilots,
        save_workspace_driver=_save_workspace_driver,
        persist_env_setting=_persist_env_setting,
        get_settings_dict=_get_settings_dict,
        driver_provider_available=_driver_provider_available,
        resolve_available_driver=_resolve_available_driver,
    )


def _privacy_services():
    """Build privacy services from live server module globals."""
    from types import SimpleNamespace
    from .privacy_paths import export_forbidden_patterns_env

    return SimpleNamespace(
        state_dir=_sessions_state_dir,
        refresh_workers=lambda patterns: export_forbidden_patterns_env(patterns),
    )


def _session_control_services():
    """Build SessionControlServices from live server module globals."""
    from .api.session_control import SessionControlServices
    from .turn_context import context_at as _context_at
    return SessionControlServices(
        cfg=_cfg,
        get_pilot=lambda: _pilot,
        get_runners=lambda: _runners,
        gate_active_pilot_ready=_gate_active_pilot_ready,
        gate_goal_pilot_ready=lambda: _gate_active_pilot_ready(timeout=0.0),
        pilot_swap_lock=_pilot_swap_lock,
        stash_put=_stash_put,
        save_active_transcript=_save_active_transcript,
        upload_dir=_UPLOAD_DIR,
        diag=_diag,
        get_sessions=lambda: _sessions,
        save_transcript=save_transcript,
        set_resume_latch=_set_resume_latch,
        persist_boot_usage=_persist_boot_usage,
        peek_resume_pending=_peek_resume_pending,
        consume_resume_pending=_consume_resume_pending,
        checkpoint_transcript=_checkpoint_transcript,
        context_at=_context_at,
    )


def _job_owner_fingerprint() -> tuple:
    """What decides the owner of a job, beside the job stores and the session."""
    from .job_scoping import cli_cost_merge_enabled, current_app_run_id

    return (tuple(getattr(_pilot, "_session_job_ids", None) or ()), current_app_run_id(), cli_cost_merge_enabled())


def _usage_services():
    """Build UsageServices from live server module globals (call-time lookup)."""
    from .api.usage import UsageServices
    return UsageServices(
        cfg=_cfg,
        boot_repos=lambda: set(_BOOT_REPOS),
        boot_usage_meters=_boot_usage_meters,
        usage_cache_get=_usage_cache_get,
        usage_cache_put=_usage_cache_put,
        usage_request_lock=_usage_request_lock,
        job_rows_cache=_usage_job_rows,
        job_owner_fingerprint=_job_owner_fingerprint,
        ledger_view=_ledger_view,
        ledger_fingerprint=_ledger_fingerprint,
        active_session_fingerprint=_active_session_fingerprint,
        usage_store_fingerprint=_usage_store_fingerprint,
        boot_session_cost=_boot_session_cost,
        scoped_jobs_with_stores=_scoped_jobs_with_stores,
        job_in_cost_window=_job_in_cost_window,
        swarm_registry=_swarm_registry,
        job_swarm_accounting=_job_swarm_accounting,
        tokens_cached_swarm=_tokens_cached_swarm,
        active_session_total=_active_session_total,
        sum_job_set_savings=_sum_job_set_savings,
        sum_job_set_savings_detail=_sum_job_set_savings_detail,
        cache_savings=_cache_savings,
        cache_savings_gross=_cache_savings_gross,
        boot_cost_source=_boot_cost_source,
        tool_output_savings_fields=_tool_output_savings_fields,
        persist_boot_usage=_persist_boot_usage,
        retry_on_locked=_retry_on_locked,
        diag=_diag,
        get_pilot=lambda: _pilot,
        get_runner=_runners.get,
        active_session_id=lambda: _sessions.active or "",
    )


def _economics_services():
    """Build EconomicsServices from live server module globals (call-time lookup)."""
    from .api.economics import EconomicsServices

    def _active_session_id():
        try:
            sid = (_sessions.active or "") if _sessions is not None else ""
        except Exception:
            sid = ""
        if not sid:
            try:
                sid = getattr(_pilot, "harness_session_id", "") or ""
            except Exception:
                sid = ""
        return sid or ""

    return EconomicsServices(
        cfg=_cfg,
        scoped_jobs_with_stores=_scoped_jobs_with_stores,
        diag=_diag,
        active_session_id=_active_session_id,
    )


def _provider_services():
    """Build ProviderServices from live server module globals (call-time lookup)."""
    from .api.providers import ProviderServices
    return ProviderServices(
        cfg=_cfg,
        diag=_diag,
        parse_bool=_parse_bool,
        resync_driver_after_model_curation=_resync_driver_after_model_curation,
        driver_provider_available=_driver_provider_available,
        resolve_available_driver=_resolve_available_driver,
        rebuild_pilot_and_session=_rebuild_pilot_and_session,
    )


def _local_model_services():
    """Build LocalModelServices from live server module globals."""
    from .api.local_models import LocalModelServices
    from .local_model_manager import get_manager
    return LocalModelServices(
        manager=get_manager(),
        cfg=_cfg,
        rebuild_pilot_and_session=_rebuild_pilot_and_session,
        save_workspace_driver=_save_workspace_driver,
        resync_driver_after_model_curation=_resync_driver_after_model_curation,
    )


def _file_services():
    """Build FileServices from live server module globals (call-time lookup)."""
    from .api.files import FileServices
    return FileServices(
        cfg=_cfg,
        sessions=_sessions,
        upload_dir=_UPLOAD_DIR,
    )


def _remove_session_transcript(sid: str) -> None:
    from .api.sessions import remove_session_transcript
    remove_session_transcript(sid, state_dir=_sessions_state_dir(), diag=_diag)


def _handle_session_delete(sid: str) -> tuple[int, dict]:
    from .api.sessions import handle_session_delete
    return handle_session_delete(sid, _session_services())


def _handle_session_relocate(body: dict) -> tuple[int, dict]:
    """Move an existing session into a project workspace (no new blank session).

    Updates ``workspace_root``/``repo``, records the target in recents, opens
    the workspace as active, and keeps the same session id / transcript file.
    """
    from .api.sessions import handle_session_relocate
    return handle_session_relocate(body, _session_services())


def _apply_model_context_window():
    """Recompute _cfg.max_context_tokens for the active driver's real window
    after a model swap. An explicit HARNESS_MAX_CONTEXT_TOKENS env override
    or a max_context_tokens in ~/.harness.json always wins (so a deliberate cap
    is never silently widened)."""
    if _context_window_is_fixed():
        _cfg.max_context_tokens_pinned = True
        return
    from .local_models import resolve_driver_context_window
    _cfg.max_context_tokens = resolve_driver_context_window(_cfg.driver, default=200000)
    _cfg.max_context_tokens_pinned = False


def _attach_services():
    """Build AttachServices from live server module globals (call-time lookup)."""
    from .api.attach import AttachServices

    def _set_pilot(pilot: Any) -> None:
        global _pilot
        _pilot = pilot

    def _set_session(session: Any) -> None:
        global _session
        _session = session

    return AttachServices(
        get_pilot=lambda: _pilot,
        set_pilot=_set_pilot,
        get_session=lambda: _session,
        set_session=_set_session,
        cfg=_cfg,
        runners=_runners,
        sessions=_sessions,
        pilot_swap_lock=_pilot_swap_lock,
        bind_pilot_services=_bind_pilot_services,
        build_conversational_pilot=_build_conversational_pilot,
        sync_pilot_session_id=_sync_pilot_session_id,
        sessions_state_dir=_sessions_state_dir,
        diag=_diag,
        apply_model_context_window=_apply_model_context_window,
        freeze_pilot_meters_into_boot_carry=_freeze_pilot_meters_into_boot_carry,
        runner_config_snapshot=_runner_config_snapshot,
    )


def _live_pilot_driver() -> Optional[str]:
    """Driver bound to the live ConversationalSession (may lag ``_cfg.driver``
    after a deferred mid-turn picker change). "" is a pilot with no model
    picked, which a picked model replaces. None is no bound string driver."""
    try:
        d = getattr(getattr(_pilot, "config", None), "driver", None)
        # MagicMock / half-init pilots used in detach tests have a non-str
        # driver; never treat those as a real mismatch worth rebuilding.
        return d.strip() if isinstance(d, str) else None
    except Exception:
        return None


def _history_for_pilot_swap(pilot: Any) -> Any:
    """History to copy onto a replacement pilot (prefer live transcript).

    Deferred placeholders keep turns in ``_transcript`` with ``_history=[]``.
    Prefer non-empty ``export_history`` / ``export_transcript_data`` so an idle
    swap cannot wipe the session (mirror hydrate-prefer-live from v0.9.67).
    """
    old_history = getattr(pilot, "_history", None)
    if old_history:
        return old_history
    try:
        exported = None
        export_history = getattr(pilot, "export_history", None)
        if callable(export_history):
            exported = export_history()
        if not exported:
            export_transcript = getattr(pilot, "export_transcript_data", None)
            if callable(export_transcript):
                data = export_transcript()
                if isinstance(data, dict):
                    exported = data.get("history") or []
                elif isinstance(data, list):
                    exported = data
        if exported:
            return list(exported)
    except Exception as e:
        _diag("server.pilot_swap_history_export", e)
    return old_history


def _perform_pilot_swap(model: str) -> None:
    """Rebuild the active pilot onto ``model``, preserving history/MCP.

    Freezes cost meters into boot carry at the OLD pilot's rates before the
    rebuild so historical ``est_cost_usd`` cannot jump when the new model is
    cheaper or dearer. Token meters are not copied onto the replacement.
    Reserves the idle runner through publication. Raises on busy/build failure.
    """
    global _pilot
    from .api.attach import active_failed_placeholder, replace_failed_placeholder, view_runner_config
    from .pilot_replacement import LivePilotReplacement, prepare_replacement

    failed = active_failed_placeholder(_attach_services())
    if failed is not None:
        with _pilot_swap_lock:
            prev_driver = _cfg.driver
            _cfg.driver = model
            try:
                replace_failed_placeholder(_attach_services(), failed)
            except Exception:
                _cfg.driver = prev_driver
                try:
                    _apply_model_context_window()
                except Exception as e:
                    _diag("server.pilot_swap_context_rollback", e)
                raise
        return
    expected_id = _runners.active_view_id or _sessions.active
    _ensure_active_pilot_ready()
    with _pilot_swap_lock:
        if (_runners.active_view_id or _sessions.active) != expected_id:
            raise RuntimeError("active session changed while waiting for pilot")
        old_pilot = _ensure_active_pilot_ready()
        active_id = _runners.active_view_id or _sessions.active
        prev_driver = _cfg.driver
        try:
            with LivePilotReplacement(old_pilot) as replacement:
                running_driver = getattr(getattr(old_pilot, "config", None), "driver", None)
                if isinstance(running_driver, str) and running_driver.strip():
                    prev_driver = running_driver
                _cfg.driver = model
                _apply_model_context_window()
                config = view_runner_config(_attach_services(), active_id or "")
                runtime_dir = getattr(old_pilot, "state_dir", None)
                if isinstance(runtime_dir, str) and runtime_dir:
                    config = _dc_replace(config, state_dir=runtime_dir)
                new_pilot = ConversationalSession(config)
                _bind_pilot_services(new_pilot)
                prepare_replacement(old_pilot, new_pilot, active_id or "",
                                    _sessions_state_dir(), _history_for_pilot_swap(old_pilot),
                                    actions_snapshot=replacement.actions_snapshot)
                if (_pilot is not old_pilot
                        or (_runners.active_view_id or _sessions.active) != active_id
                        or (active_id and _runners.get(active_id) is not old_pilot)):
                    raise RuntimeError("active session changed while replacing pilot")
                if active_id:
                    _runners.replace(active_id, new_pilot, notify=False)
                _pilot = new_pilot
                replacement.commit()
        except Exception:
            _cfg.driver = prev_driver
            try:
                _apply_model_context_window()
            except Exception as e:
                _diag("server.pilot_swap_context_rollback", e)
            raise
        # Preparation failures never fold meters or close the working driver.
        try:
            _freeze_pilot_meters_into_boot_carry(old_pilot)
        except Exception:
            pass
        try:
            release = getattr(old_pilot, "release_warm_acp", None)
            if callable(release):
                release(reason="session_switch")
        except Exception as e:
            _diag("server.pilot_swap_warm_acp_close", e)
        if active_id:
            _sessions.pilot_preferences(active_id, updates={"driver": model})


def _ensure_pilot_matches_driver(target: str | None = None) -> bool:
    """Apply a deferred picker swap before starting an idle turn.

    Returns True if the live pilot already matches (or was rebuilt). Returns
    False when the pilot is busy (caller should not start a conflicting turn
    under a mismatched driver -- the deferred choice waits).
    """
    # Cold-attach may still be building; never start a turn on a placeholder.
    _ensure_active_pilot_ready()
    want = (target or _cfg.driver or "").strip()
    if not want:
        return True
    have = _live_pilot_driver()
    if have is None:
        # No bound string driver (unit-test MagicMock, half-init) -- leave alone.
        return True
    if want == have:
        return True
    busy = getattr(_pilot, "_busy", None)
    if busy is not None and busy.locked():
        return False
    _perform_pilot_swap(want)
    return True


def _ensure_session_driver(session_id: str) -> bool:
    """Apply a session's deferred choice without moving the active view."""
    from .pilot_replacement import LivePilotReplacement, prepare_replacement
    from .session_runners import resolve_session_runner
    from .local_models import resolve_driver_context_window
    old = resolve_session_runner(_runners, session_id)
    with _pilot_swap_lock:
        if old is None or _runners.get(session_id) is not old:
            raise RuntimeError("session has no matching pilot")
        desired = _sessions.pilot_preferences(session_id, seed_driver=old.config.driver).get("driver", "")
        if desired == old.config.driver:
            return True
        if old._busy.locked():
            return False
        if _runners.active_view_id == session_id:
            return _ensure_pilot_matches_driver(desired)
        config = _dc_replace(old.config, driver=desired)
        if not _context_window_is_fixed():
            config.max_context_tokens = resolve_driver_context_window(desired, default=200000)
            config.max_context_tokens_pinned = False
        with LivePilotReplacement(old) as replacement:
            new = _build_conversational_pilot(config=config)
            prepare_replacement(old, new, session_id, _sessions_state_dir(),
                                _history_for_pilot_swap(old), actions_snapshot=replacement.actions_snapshot)
            _runners.replace(session_id, new, notify=False)
            replacement.commit()
        _freeze_pilot_meters_into_boot_carry(old)
        try:
            old.release_warm_acp(reason="session_switch")
        except Exception as exc:
            _diag("server.session_driver_warm_acp_close", exc)
        return True


def _rebuild_pilot_and_session():
    """Rebuild the ACTIVE view's runner for the current driver, preserving history.

    Body lives in ``harness.api.attach.rebuild_pilot_and_session``; this
    wrapper injects live module globals.
    """
    from .api.attach import rebuild_pilot_and_session
    rebuild_pilot_and_session(_attach_services())


def _session_row_is_empty(row: dict) -> bool:
    """True for a never-used session: zero token meters and no transcript body."""
    tokens = 0
    for key in ("input_tokens", "output_tokens", "cache_read_tokens"):
        try:
            tokens += int(row.get(key, 0) or 0)
        except Exception:
            pass
    if tokens:
        return False
    try:
        transcript = load_transcript(_sessions_state_dir(), row.get("id") or "")
    except SealLocked:
        return False
    if isinstance(transcript, dict):
        return not (transcript.get("history") or transcript.get("display"))
    return not transcript


def _scrub_app_root_sessions_on_boot() -> None:
    """Boot hygiene for session rows rooted at the Marionette app checkout.

    Rows persisted by pre-v0.9.36 builds still carry repo/workspace_root =
    the app install root; the boot active-session attach and
    /api/sessions/switch then re-point the workspace back at the checkout
    (the "snaps back to marionette" bug). Best-effort, never raises:

    - Purge EMPTY app-root rows (zero tokens, no transcript) including their
      transcript files (state-scoping invariant #5). Non-empty rows survive
      but must not drive workspace selection.
    - If the active session is still rooted at the app checkout while the
      restored workspace repo differs, activate the newest session under the
      restored repo instead (same-workspace promotion, invariant #2).
    """
    try:
        app_rows = [
            s for s in _sessions.rows()
            if _is_app_install_root(session_stored_root(s))
        ]
        if not app_rows:
            return
        prior_active = _sessions.active
        empty_ids = [s["id"] for s in app_rows if _session_row_is_empty(s)]
        removed = _sessions.remove_rows(empty_ids) if empty_ids else []
        for sid in removed:
            _remove_session_transcript(sid)

        restored_repo = (_cfg.repo or "").strip()
        if not restored_repo or _is_app_install_root(restored_repo):
            # The user really is working in the checkout (or nothing was
            # restored): leave the active session alone.
            return
        active_row = next(
            (s for s in _sessions.rows() if s.get("id") == _sessions.active),
            None,
        )
        active_on_app_root = active_row is not None and _is_app_install_root(
            session_stored_root(active_row)
        )
        if active_on_app_root or (prior_active in removed):
            _sessions.activate_newest_for_root(restored_repo)
    except Exception as e:
        _diag("server.boot_app_root_sessions", e)


_scrub_app_root_sessions_on_boot()


def _migrate_orphan_sessions_to_home() -> None:
    """Bind empty-root session rows to the durable Home workspace on boot.

    Pre-home builds left rootless sessions visible everywhere (or nowhere in
    the Projects rail). Migrating them into Home keeps transcripts reachable
    under Projects -> Home without creating new session ids.
    """
    try:
        home = _prepare_home_workspace()
        moved = _sessions.migrate_empty_roots(home)
        if moved:
            _record_recent_workspace(home, as_active=False)
    except Exception as e:
        _diag("server.boot_home_session_migrate", e)


_migrate_orphan_sessions_to_home()

# Startup: Restore the active/most-recent session's transcript into _pilot
# and register it as the active view in the runner registry.
if _sessions.active:
    try:
        _startup_history = load_runner_transcript(_cfg.state_dir or _tf.gettempdir(), _sessions.active)
    except SealLocked:
        # A locked encrypted session must not attach with an empty history: a
        # later save would replace its real transcript. Start blank instead.
        _sessions.clear_active()
if _sessions.active:
    _runners.get_or_create(_sessions.active, lambda: _pilot)
    _runners.set_active_view(_sessions.active, repo=_cfg.repo or "")
    # Session ownership before hydrate so pending DANGER approval restore
    # validates display rows against the owning session.
    _sync_pilot_session_id()
    if _startup_history:
        _pilot.load_history(_startup_history)
else:
    _sync_pilot_session_id()

_install_nested_supervisor()

_skills = SkillStore()
_rules = RuleStore()
_commands = CommandStore()
_memory = MemoryStore()
_memory_graph = MemoryGraph(memory=_memory)
_UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "harness-uploads")
os.makedirs(_UPLOAD_DIR, mode=0o700, exist_ok=True)

# Default cap for JSON POST bodies (DoS gate in Handler._read_json). 8 MiB
# matches WEB_FETCH_MAX_BYTES and sits under the upload multipart cap (10 MiB);
# transcript-sized JSON POSTs fit comfortably. Override via env.
_DEFAULT_JSON_BODY_MAX_BYTES = 8 * 1024 * 1024


def _json_body_max_bytes() -> int:
    return int(
        os.environ.get("HARNESS_JSON_BODY_MAX_BYTES", str(_DEFAULT_JSON_BODY_MAX_BYTES))
    )


class _JsonBodyTooLarge(Exception):
    """Raised by Handler._read_json when Content-Length exceeds the cap."""

    def __init__(self, size: int, limit: int):
        self.size = size
        self.limit = limit
        super().__init__(size, limit)
# The mode above only applies when the dir is created (and is umask-clipped);
# harden explicitly so uploaded images are never world-readable under the
# shared system temp dir -- on Windows too (icacls), where makedirs mode is a
# no-op.
restrict_dir_to_owner(_UPLOAD_DIR)

# Message stash: large chat/autopilot payloads cannot ride in the SSE GET's
# query string (they'd blow past the HTTP request-line limit and get
# silently dropped -- real data loss on a big paste). The client instead
# POSTs the payload here first and hands the stream only a short id via
# ?mid=. Small in-process dict, capped so a client that stashes-and-never-
# consumes (e.g. an abandoned tab) can't leak memory forever.
# Chat stash lives in harness.api.sessions; re-export historical names for
# tests and SSE GET mid= resolution.
from .api.sessions import (  # noqa: E402
    stash_put as _stash_put,
    stash_pop as _stash_pop,
)

# Wiki graph cache lives in harness.api.wiki; re-export the invalidation hook
# that pilot._on_wiki_ingest needs.
from .api.wiki import clear_wiki_graph_cache as _clear_wiki_graph_cache  # noqa: E402

_endpoint_instance = None
_endpoint_lock = threading.Lock()


def _endpoint_identity():
    from pathlib import Path
    from puppetmaster.host_lifecycle import record_host_start
    from .endpoint_identity import EndpointIdentity

    global _endpoint_instance
    with _endpoint_lock:
        if _endpoint_instance is None:
            record = record_host_start(_session.state().store)
            boot_id = getattr(record, "boot_id", "")
            _endpoint_instance = EndpointIdentity(
                Path(_state_home()) / "endpoint_identity.json", boot_id,
            )
        return _endpoint_instance


# Per-process auth token (defense-in-depth). Written owner-only (chmod 600 on
# POSIX, NTFS ACL on Windows) so the local client (Electron main / served page)
# can read it; required on mutating endpoints. Origin/Host validation below is
# the primary anti-RCE guard.
_TOKEN = os.environ.get("HARNESS_TOKEN") or _secrets.token_hex(16)
_TOKEN_FILE = os.path.join(_state_home(), "token")
# True when the token file could not be PROVEN owner-only. Surfaced in the
# diagnostics bundle so a degraded-permissions install (exFAT home, odd umask,
# a chmod that silently did not take, non-POSIX stubs) is visible rather than
# assumed secure.
_TOKEN_FILE_INSECURE = False


def _restrict_token_file(path: str) -> bool:
    """Shrink the token file to owner-only AND verify the mode actually took.

    ``restrict_to_owner`` returning True only means the chmod call did not
    raise; on some filesystems and runtimes it is a no-op. Re-stat the file on
    POSIX so the security-relevant claim is the observed mode, not the
    attempted syscall.
    """
    if not restrict_to_owner(path):
        return False
    if os.name != "posix":
        return True
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        return False
    return mode & 0o077 == 0


try:
    os.makedirs(os.path.dirname(_TOKEN_FILE), exist_ok=True)
    with open(_TOKEN_FILE, "w", encoding="utf-8") as _tf2:
        _tf2.write(_TOKEN)
    if not _restrict_token_file(_TOKEN_FILE):
        _TOKEN_FILE_INSECURE = True
        _diag("secure_files.restrict_failed", msg=_TOKEN_FILE)
        print(
            f"[security] WARNING: {_TOKEN_FILE} is not owner-only; other local "
            "accounts may be able to read the harness token",
            file=sys.stderr,
        )
except OSError as _token_err:
    _TOKEN_FILE_INSECURE = True
    _diag("secure_files.token_file_failed", msg=str(_token_err))

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}

# --- TEMPORARY update-skew compat: legacy Electron streaming GET auth --------
# Pre-v0.9.95 installed Electron main processes authenticate their SSE GETs
# with `?token=` (the header-only policy shipped in the backend before the
# packaged app shell could follow, since app.asar only refreshes with a new
# installer). Without this shim, an in-app update leaves the installed shell
# 403ing on every /api/chat stream ("[aborted] Connection closed before the
# turn finished"). Scope is deliberately minimal: query-token auth is accepted
# ONLY for the exact legacy streaming routes the old bridge drives, ONLY on a
# GET from a confirmed loopback peer, and never anywhere else -- POSTs,
# DELETEs, and every other GET API keep rejecting query tokens. The supplied
# token is compared in constant time and never logged or echoed.
#
# REMOVAL CRITERION: delete this shim (and its tests) once installed app
# shells that predate header-only streaming auth (< v0.9.95) are out of
# support -- i.e. after a release whose installer floor guarantees the Electron
# main process sends X-Harness-Token on stream GETs.
_LEGACY_STREAM_QUERY_TOKEN_PATHS = frozenset({"/api/chat", "/api/auto", "/api/run"})
_LOOPBACK_PEER_ADDRESSES = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})


def legacy_stream_query_token_ok(
    *,
    method: str,
    path: str,
    query: str,
    peer_address: str,
    expected_token: str,
) -> bool:
    """Narrow compat gate for legacy Electron streaming GETs (see block comment).

    True only when ALL hold: the verb is GET, the path is one of the exact
    legacy streaming routes, the TCP peer is loopback, and the query token
    matches the process token (constant-time). Callers must keep the supplied
    token out of logs and error bodies.
    """
    if method != "GET":
        return False
    if path not in _LEGACY_STREAM_QUERY_TOKEN_PATHS:
        return False
    if peer_address not in _LOOPBACK_PEER_ADDRESSES:
        return False
    supplied = (parse_qs(query or "").get("token") or [""])[0]
    if not supplied or not expected_token:
        return False
    if not _secrets.compare_digest(supplied, expected_token):
        return False
    # Deprecation breadcrumb (path only — never the token). Remove with this
    # shim once pre-v0.9.95 Electron shells are out of support.
    print(
        f"[auth deprecation] legacy stream query-token used for {path} "
        f"(prefer X-Harness-Token header)",
        file=sys.stderr,
    )
    return True


def _host_ok(host_header: str) -> bool:
    """Defeat DNS-rebinding: the Host must be a literal loopback name. A rebound
    attacker domain (evil.com -> 127.0.0.1) shows its own name in Host."""
    if not host_header:
        return False
    if host_header.startswith("["):
        # Bracketed IPv6 ("[::1]" or "[::1]:8000"): the bracket pair is the
        # host. A blind rsplit(":") would mangle the portless form to "[:".
        host = host_header.split("]", 1)[0] + "]"
    else:
        host = host_header.rsplit(":", 1)[0]
    return host in _ALLOWED_HOSTS


def _origin_ok(origin: str) -> bool:
    """A malicious webpage sends its own Origin (https://evil.com) on cross-origin
    requests -> reject. Same-origin requests omit Origin; Electron file:// sends
    'null'. Both allowed."""
    if not origin or origin == "null":
        return True
    try:
        from urllib.parse import urlparse as _up
        h = _up(origin).hostname
        return h in _ALLOWED_HOSTS
    except Exception:
        return False


def _parse_bool(val) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.lower() in ("1", "true", "yes", "on")
    return False


# CodeGraph indexer runtime lives in harness.api.codegraph_index; re-export
# historical names for tests and callers. Scalar status/proc state is read
# through __getattr__ so assignments on the api module stay visible here.
from .api.codegraph_index import (  # noqa: E402
    CodegraphIndexDeps as _CodegraphIndexDeps,
    bind_deps as _bind_codegraph_index_deps,
    clear_active_codegraph as _clear_active_codegraph,
    codegraph_fail_until as _codegraph_fail_until,
    codegraph_index_alive as _codegraph_index_alive,
    codegraph_index_lock as _codegraph_index_lock,
    codegraph_indexed as _codegraph_indexed,
    codegraph_is_stale as _codegraph_is_stale,
    codegraph_status_cache as _codegraph_status_cache,
    get_codegraph_status as _get_codegraph_status,
    index_codegraph_bg as _index_codegraph_bg,
    maybe_auto_index_codegraph as _maybe_auto_index_codegraph,
    maybe_refresh_codegraph as _maybe_refresh_codegraph,
    prepare_codegraph_scope as _prepare_codegraph_scope,
    reindex_codegraph_bg as _reindex_codegraph_bg,
)

_bind_codegraph_index_deps(_CodegraphIndexDeps(
    # Late-bind through module globals so test monkeypatches on harness.server
    # still reach the indexer runtime.
    puppetmaster_available=lambda: _puppetmaster_available(),
    puppetmaster_cmd=lambda *a, **k: _puppetmaster_cmd(*a, **k),
    diag=lambda *a, **k: _diag(*a, **k),
    get_state_dir=lambda: (_cfg.state_dir if _cfg else "") or os.path.expanduser("~/.pmharness/state"),
    get_repo=lambda: _cfg.repo if _cfg else None,
    is_home_workspace=lambda path: _is_home_workspace(path),
))

_pilot._on_wiki_ingest = _clear_wiki_graph_cache


def _strip_markdown_fences(text: str) -> str:
    text_stripped = text.strip()
    if text_stripped.startswith("```"):
        lines = text_stripped.splitlines()
        if len(lines) >= 2 and lines[0].startswith("```"):
            if lines[-1].strip() == "```":
                return "\n".join(lines[1:-1])
            else:
                return "\n".join(lines[1:])
    return text


# Editor path / mime / multipart helpers live in harness.api.files; re-export
# historical names for inline-edit and any tests that patch harness.server.
from .api.files import (  # noqa: E402
    resolve_editor_path as _resolve_editor_path,
)



# Lazy path → handler tables (built once; bodies live in harness.api.*).
_POST_JSON_ROUTES = None
_GET_ROUTES = None


def _route_services():
    """Service factories + helpers closed over by http_routes tables."""
    from types import SimpleNamespace
    return SimpleNamespace(
        endpoint_identity=lambda: _endpoint_identity(),
        review_services=_review_services,
        job_services=_job_services,
        metadata_view=lambda: _runners.metadata_view,
        session_control_services=_session_control_services,
        privacy_services=_privacy_services,
        checkpoint_services=_checkpoint_services,
        codegraph_services=_codegraph_services,
        commands_services=_commands_services,
        command_approval_services=_command_approval_services,
        seal_services=_seal_services,
        file_services=_file_services,
        workspace_services=_workspace_services,
        mcp_services=_mcp_services,
        plugin_services=_plugin_services,
        environment_services=_environment_services,
        skills_services=_skills_services,
        wiki_services=_wiki_services,
        provider_services=_provider_services,
        session_services=_session_services,
        chat_archive_services=_chat_archive_services,
        terminal_services=_terminal_services,
        platform_services=_platform_services,
        doctor_services=_doctor_services,
        resource_services=_resource_services,
        settings_services=_settings_services,
        registry_services=_registry_services,
        worktree_services=_worktree_services,
        hooks_services=_hooks_services,
        git_services=_git_services,
        usage_services=_usage_services,
        economics_services=_economics_services,
        sse_services=_sse_services,
        local_model_services=_local_model_services,
        handle_session_relocate=_handle_session_relocate,
        host_ok=_host_ok,
        diag=_diag,
        get_upload_dir=lambda: _UPLOAD_DIR,
        stash_pop=_stash_pop,
    )


def _post_json_routes():
    global _POST_JSON_ROUTES
    if _POST_JSON_ROUTES is None:
        _POST_JSON_ROUTES = _http_routes.build_post_json_routes(_route_services())
    return _POST_JSON_ROUTES


def _get_routes():
    global _GET_ROUTES
    if _GET_ROUTES is None:
        _GET_ROUTES = _http_routes.build_get_routes(_route_services())
    return _GET_ROUTES


def _device_grants():
    from pathlib import Path
    from .device_grants import DeviceGrantStore
    return DeviceGrantStore(Path(_state_home()) / 'devices', _endpoint_identity().endpoint_id)


def _linger_close(sock: Any, timeout: float = 2.0, cap: int = 64 << 20) -> None:
    """Send FIN, then discard what the client still sends until it closes.

    A handler can answer before it reads the request body (a 403, 413 or
    guard reject). A close with unread bytes resets the socket, and the
    client can lose the response (Windows: WinError 10053).
    """
    if not isinstance(sock, socket.socket):
        return
    try:
        sock.shutdown(socket.SHUT_WR)
    except OSError:
        return
    deadline = time.monotonic() + timeout
    seen = 0
    try:
        while seen < cap:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            sock.settimeout(left)
            chunk = sock.recv(65536)
            if not chunk:
                return
            seen += len(chunk)
    except OSError:
        return


class Handler(BaseHTTPRequestHandler):
    def finish(self):
        try:
            super().finish()
        finally:
            _linger_close(self.connection)

    def handle_one_request(self):
        # A client (the Electron renderer) closing the socket mid-request --
        # navigating away, stopping a stream, swapping models -- or a handler
        # that answers early without draining the request body (e.g. a 413 for an
        # oversized upload) raises ConnectionError/TimeoutError deep in the stdlib
        # request machinery. That is benign, but on a bare ThreadingHTTPServer it
        # escapes to socketserver's default handle_error and dumps a traceback to
        # stderr. Swallow only those transport errors so a disconnect never prints
        # noise; genuine handler bugs still surface unchanged.
        self._response_started = False
        try:
            super().handle_one_request()
        except (ConnectionError, TimeoutError) as _transport_exc:
            # Still record it: a genuine handler bug that happens to raise
            # ConnectionError should not vanish without a trace.
            _diag(
                "server.transport_closed",
                msg=f"{type(_transport_exc).__name__}: {_transport_exc}",
            )
            self.close_connection = True
        except SealLocked as _locked_exc:
            self.close_connection = True
            if not self._response_started:
                try:
                    status, payload = _http_routes.sealed_locked_reply(_locked_exc)
                    self._send(status, json.dumps(payload))
                except Exception:
                    pass
        except Exception as _handler_exc:
            # A handler bug must answer, not reset the socket: the desktop app
            # reads a reset as a possible backend change and asks to Reconnect.
            import traceback
            traceback.print_exc()
            _diag("server.handler_failed", _handler_exc)
            self.close_connection = True
            if not self._response_started:
                try:
                    self._send(500, json.dumps({"error": "Internal error handling this request.",
                                                "code": "handler_failed"}))
                except Exception:
                    pass

    def send_error(self, code, message=None, explain=None):
        # The text of the standard library repeats the request line, with a token in it.
        super().send_error(code)

    def send_response(self, code, message=None):
        self._response_started = True
        self._cache_control_sent = False
        super().send_response(code, message)

    def send_header(self, keyword, value):
        # Replies carry chats, images and files: none may enter the renderer's
        # disk cache, so every reply is no-store whatever the route asked for.
        if keyword.lower() == "cache-control":
            if getattr(self, "_cache_control_sent", False):
                return
            self._cache_control_sent = True
            value = "no-store"
        super().send_header(keyword, value)

    def end_headers(self):
        if getattr(self, "_cache_control_sent", True) is False:
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):  # quiet but correlated
        try:
            from .correlation import get_correlation_id
            from .diag import note
            from urllib.parse import urlparse

            raw_path = getattr(self, 'path', '') or ''
            headers = getattr(self, 'headers', {}) or {}
            redact_query = (
                '?' in raw_path
                or not getattr(self, 'command', None)  # a line that did not parse
                or 'X-Harness-Device-Token' in headers
                or raw_path.startswith('/api/device')
            )
            if redact_query:
                parsed = urlparse(raw_path)
                # Chat/stream/session paths carry prompt text in the query —
                # keep method+path+HTTP status so input_* failures stay diagnosable.
                if parsed.path.startswith(('/api/chat', '/api/stream', '/api/session/')):
                    status = args[1] if len(args) >= 2 else '-'
                    size = args[2] if len(args) >= 3 else '-'
                    msg = f'"{self.command} {parsed.path} HTTP/1.1" {status} {size}'
                else:
                    msg = 'device or query request (target omitted)'
            else:
                msg = fmt % args if args else str(fmt)
            cid = get_correlation_id()
            note("server.access", msg=f"{cid} {msg}" if cid else msg)
        except Exception:
            pass

    def _cors(self):
        # No wildcard. Reflect the Origin only when it is a loopback origin, so a
        # cross-origin attacker page can never read responses.
        origin = self.headers.get("Origin", "")
        if origin and origin != "null" and _origin_ok(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Harness-Token, X-Correlation-Id, X-Harness-Protocol, X-Harness-Endpoint, X-Harness-Boot")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")

    def _bind_correlation(self) -> None:
        from .correlation import resolve_correlation_id, set_correlation_id

        headers = getattr(self, "headers", None)
        incoming = headers.get("X-Correlation-Id") if headers is not None else None
        set_correlation_id(resolve_correlation_id(incoming))

    def _guard(self) -> bool:
        """Reject cross-origin / rebound / unauthenticated requests. Returns True
        if the request should be BLOCKED (and sends the 403)."""
        self._bind_correlation()
        from .api.devices import ambiguous_headers, handle
        if ambiguous_headers(self.headers):
            self.close_connection = True
            self._send(400, json.dumps({'error': 'ambiguous headers'}))
            return True
        if not _host_ok(self.headers.get("Host", "")):
            self._send(403, json.dumps({"error": "host not allowed"})); return True
        if not _origin_ok(self.headers.get("Origin", "")):
            self._send(403, json.dumps({"error": "origin not allowed"})); return True
        if handle(self, _device_grants, _endpoint_identity, lambda: _sessions.path, _sse_ring_lookup):
            return True
        from .api.endpoint import validate_request
        # Device credentials never fall through to the local owner credential.
        if "X-Harness-Device-Token" in self.headers or self._token_ok():
            failure = validate_request(self.headers, urlparse(self.path).path, _endpoint_identity)
            if failure is not None:
                self._send(failure[0], json.dumps(failure[1]))
                return True
        return False

    def _token_ok(self) -> bool:
        # Only accept the auth token in the header. Any query-string token is
        # treated as untrusted data (prevents token leakage into logs/errors).
        # Sole exception: legacy Electron streaming GETs from a loopback peer
        # (see legacy_stream_query_token_ok, applied in do_GET only).
        try:
            return _secrets.compare_digest(self.headers.get("X-Harness-Token", ""), _TOKEN)
        except TypeError:
            return False

    def _legacy_stream_token_ok(self, u) -> bool:
        """TEMPORARY update-skew compat -- see legacy_stream_query_token_ok."""
        if "X-Harness-Protocol" in self.headers or "X-Harness-Device-Token" in self.headers:
            return False
        return legacy_stream_query_token_ok(
            method=self.command or "",
            path=u.path,
            query=u.query,
            peer_address=(self.client_address[0] if self.client_address else ""),
            expected_token=_TOKEN,
        )

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, str):
            data = (finite_json(body) if ctype == "application/json" else body).encode()
        else:
            data = body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if getattr(self, '_device_no_store', False):
            self.send_header('Cache-Control', 'no-store')
        try:
            from .correlation import get_correlation_id

            cid = get_correlation_id()
            if cid:
                self.send_header("X-Correlation-Id", cid)
        except Exception:
            pass
        self._cors()
        self.end_headers()
        self.wfile.write(data)
        # Keep-alive responses must leave the buffer; without an explicit
        # flush a small body can sit in BufferedIO until the socket closes,
        # and the client times out waiting for Content-Length bytes.
        try:
            self.wfile.flush()
        except Exception:
            pass

    def _handle_wiki_connect(self, u):
        """Apply wiki config from a loopback handoff (nonce + personal LLM URL)."""
        # Host gate stays in the Handler; nonce/token/HTML live in api.wiki.
        if not _host_ok(self.headers.get("Host", "")):
            return self._send(403, json.dumps({"error": "host not allowed"}))
        from .api import wiki as _wiki_api
        status, body, ctype = _wiki_api.handle_wiki_connect(parse_qs(u.query))
        return self._send(status, body, ctype)

    def do_HEAD(self):
        if not self._guard():
            self._send(405, '')

    do_PUT = do_HEAD
    do_PATCH = do_HEAD
    do_TRACE = do_HEAD
    do_CONNECT = do_HEAD

    def do_OPTIONS(self):
        if self._guard():
            return
        self.send_response(204); self._cors(); self.end_headers()

    def do_DELETE(self):
        if self._guard():
            return
        if not self._token_ok():
            return self._send(403, json.dumps({"error": "missing or bad token"}))
        u = urlparse(self.path)
        prefix = "/api/sessions/"
        if u.path.startswith(prefix) and u.path not in ("/api/sessions/clear",):
            sid = u.path[len(prefix):].strip("/")
            if not sid or "/" in sid:
                return self._send(400, json.dumps({"error": "missing session id"}))
            status, payload = _handle_session_delete(sid)
            return self._send(status, json.dumps(payload))
        return self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        global _codegraph_status, _codegraph_status_reason
        global _codegraph_preflight, _codegraph_suggested_action
        if self._guard():
            return
        if not self._token_ok():
            return self._send(403, json.dumps({"error": "missing or bad token"}))
        u = urlparse(self.path)
        if u.path == "/api/upload":
            return self._handle_upload()
        if u.path in _post_json_routes():
            # Wrap the dispatch so NO handler exception can escape to the
            # socketserver and crash the connection/process. A bad driver spec,
            # a failed rebuild, etc. now return a clean 500 the UI can show
            # instead of taking the whole backend down (the "socket hang up" /
            # "Error opening directory" crash on workspace-open/session-switch).
            try:
                return self._handle_post_json(u.path)
            except Exception as e:
                import traceback as _tb
                _tb.print_exc()
                try:
                    return self._send(500, json.dumps({"error": str(e)}))
                except Exception:
                    return
        return self._send(404, json.dumps({"error": "not found"}))

    def _read_json(self, *, max_bytes=None) -> dict:
        """Parse the request JSON body, rejecting oversized Content-Length first.

        Cap mirrors the upload DoS gate style: refuse before ``rfile.read`` so a
        huge POST cannot exhaust memory on the thread-per-request server.
        """
        if max_bytes is not None:
            lengths = self.headers.get_all('Content-Length', [])
            if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit()
                    or self.headers.get('Transfer-Encoding')):
                raise json.JSONDecodeError('invalid request framing', doc='', pos=0)
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            n = 0
        if n < 0:  # rfile.read(-1) reads with no limit.
            raise json.JSONDecodeError('invalid request framing', doc='', pos=0)
        if not n:
            return {}
        limit = min(_json_body_max_bytes(), max_bytes) if max_bytes is not None else _json_body_max_bytes()
        if n > limit:
            raise _JsonBodyTooLarge(n, limit)
        data = self.rfile.read(n)
        try:
            decoded = data.decode()
        except Exception as e:
            raise json.JSONDecodeError("Unicode decode error", doc="", pos=0) from e
        try:
            return json.loads(decoded or "{}")
        except RecursionError as e:
            raise json.JSONDecodeError("too many nested levels", doc="", pos=0) from e

    def _handle_post_json(self, path):
        try:
            if path in ('/api/jobs/metadata/pins', '/api/jobs/metadata/view/refresh'):
                if urlparse(self.path).query:
                    return self._send(400, json.dumps({'code': 'invalid_read_request'}))
                body = self._read_json(max_bytes=65536)
            else:
                body = self._read_json()
        except _JsonBodyTooLarge as exc:
            return self._send(
                413,
                json.dumps({
                    "error": (
                        f"request body too large: {exc.size} bytes exceeds "
                        f"cap of {exc.limit}"
                    ),
                }),
            )
        except json.JSONDecodeError:
            return self._send(400, json.dumps({"error": "invalid JSON"}))
        if not isinstance(body, dict):
            return self._send(400, json.dumps({"error": "the body must be a JSON object"}))
        route = _post_json_routes().get(path)
        if route is None:
            return self._send(404, json.dumps({"error": "not found"}))
        return route(self, body)

    def _handle_upload(self):
        from .api import files as _files_api
        ctype = self.headers.get("Content-Type", "")
        try:
            content_length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            content_length = 0
        # Size/ctype gate stays before rfile.read (DoS); parse+save in api.files.
        early = _files_api.check_upload_request(ctype, content_length)
        if early is not None:
            return self._send(early[0], json.dumps(early[1]))
        body = self.rfile.read(content_length)
        status, payload = _files_api.save_upload(body, ctype, _UPLOAD_DIR)
        return self._send(status, json.dumps(payload))

    def do_GET(self):
        global _codegraph_status, _codegraph_status_reason
        global _codegraph_preflight, _codegraph_suggested_action
        u = urlparse(self.path)
        # Loopback wiki handoff: browser navigates here with a one-shot nonce
        # (no harness token). Must run before the centralized auth gate.
        if u.path == "/api/wiki/connect":
            from .api.devices import ambiguous_headers
            if ("X-Harness-Device-Token" in self.headers or ambiguous_headers(self.headers)) and self._guard():
                return
            return self._handle_wiki_connect(u)
        # CENTRALIZED AUTH GATE: every GET except wiki connect requires the
        # token. Electron talks over the authenticated IPC/token path; there
        # is no public browser-shell allowlist.
        # Route bodies assume auth already happened (no per-GET token copies).
        # The legacy-stream check is the ONLY query-token acceptance, scoped to
        # loopback GETs on the old Electron bridge's streaming routes.
        if self._guard():
            return
        if not self._token_ok() and not self._legacy_stream_token_ok(u):
            return self._send(403, json.dumps({"error": "missing or bad token"}))
        q = parse_qs(u.query)
        path = u.path
        if (
            path.startswith("/api/jobs/")
            and path.endswith("/events")
            and path != "/api/jobs/events"
        ):
            job_id = path[len("/api/jobs/"):-len("/events")].strip("/")
            if job_id and "/" not in job_id:
                q = dict(q)
                q.setdefault("job_id", [job_id])
                route = _get_routes().get("/api/jobs/events")
                if route is not None:
                    return route(self, u, q)
        route = _get_routes().get(u.path)
        if route is None:
            return self._send(404, json.dumps({"error": "not found"}))
        return route(self, u, q)

    def _sse_write(self, payload: bytes) -> bool:
        """Write one SSE frame. Returns False if the client has detached."""
        return sse_write(self.wfile, payload)

    def _sse_pump(self, gen, frame_for_event, *, on_event=None, write_done: bool = True,
                  ring: Optional[SseEventRing] = None) -> bool:
        """Pump a turn generator over SSE with Hermes-style detach semantics."""
        return sse_pump(
            self.wfile,
            gen,
            frame_for_event,
            on_event=on_event,
            write_done=write_done,
            ring=ring,
        )

    def _stream_run(self, prompt: str, images=None):
        from .api.streams import stream_run
        return stream_run(self, prompt, images, _stream_services())

    def _stream_auto(self, objective: str, images=None, **receipt_args):
        """Stream the fully-auto loop (governor-bounded) over SSE."""
        from .api.streams import stream_auto
        return stream_auto(self, objective, _stream_services(), images=images, **receipt_args)

    def _get_config(self, session_id: Optional[str] = None):
        from .api.settings import get_config
        with _pilot_swap_lock:
            view_id = _runners.active_view_id
            store_id = _sessions.active
            if session_id is not None:
                if not session_id or (session_id != view_id and session_id != store_id):
                    return self._send(409, json.dumps({"error": "session changed or missing"}))
                sid = session_id
            else:
                sid = view_id or store_id
            status, payload = get_config(_settings_services())
            payload["session_id"] = sid
            if sid and view_id and sid != view_id:
                # Switch in flight: the live pilot still belongs to the outgoing
                # view, so its driver and effort are not this session's. Report
                # only what the target session stored; the client retries once
                # the view attaches.
                for key in ("driver", "reasoning_effort"):
                    payload.pop(key, None)
                payload["driver"] = ""
                payload.update(_sessions.pilot_preferences(sid))
                if not payload.get("driver"):
                    # Never empty while a workspace default exists: an empty
                    # driver leaves the picker loading if the view lags.
                    row = next((r for r in _sessions.rows() if r.get("id") == sid), None)
                    payload["driver"] = (
                        _get_workspace_driver(session_stored_root(row)) if row else None
                    ) or ""
            elif sid:
                payload.update(_sessions.pilot_preferences(sid, seed_driver=_cfg.driver))
            support = payload.get("reasoning_support")
            if isinstance(support, dict) and payload.get("driver") not in (None, "", *support):
                # The session's own driver can be absent from the model list.
                from .model_visibility import compute_reasoning_support
                support.update(compute_reasoning_support([payload["driver"]]))
        return self._send(status, json.dumps(payload))

    def _set_pilot_preferences(self, body: dict):
        from .reasoning_effort import REASONING_EFFORT_LEVELS
        sid = body.get("session_id")
        effort = body.get("reasoning_effort")
        if effort not in REASONING_EFFORT_LEVELS:
            return self._send(400, json.dumps({"error": "valid reasoning effort required"}))
        with _pilot_swap_lock:
            if (not sid or sid != _sessions.active or sid != _runners.active_view_id
                    or _runners.get(sid) is not _pilot):
                return self._send(409, json.dumps({"error": "session changed or missing"}))
            prefs = _sessions.pilot_preferences(sid, updates={"reasoning_effort": effort})
        return self._send(200, json.dumps({"ok": True, "session_id": sid, **prefs}))

    def _swap_pilot(self, model: str, session_id: Optional[str] = None):
        """Hot-swap the pilot model (the whole point: your key -> your pilot).

        Body lives in ``harness.api.pilot``; this wrapper injects live globals.
        Hermes-style mid-turn deferral and idle rebuild semantics are unchanged.
        """
        from .api.pilot import get_pilot_swap
        # None is reserved for internal callers; HTTP always supplies a string.
        sid = (_runners.active_view_id or _sessions.active) if session_id is None else session_id
        def valid():
            return (bool(sid) and sid == _sessions.active
                    and sid == _runners.active_view_id
                    and _runners.get(sid) is _pilot)
        with _pilot_swap_lock:
            if not valid():
                return self._send(409, json.dumps({"error": "session changed or missing"}))
        from .api.attach import active_failed_placeholder
        # A failed cold build is recovered by the swap itself; waiting on it
        # would only re-raise the stale build error.
        if active_failed_placeholder(_attach_services()) is None:
            try:
                _ensure_active_pilot_ready()
            except Exception as e:
                return self._send(409, json.dumps({"error": str(e)}))
        with _pilot_swap_lock:
            if not valid():
                return self._send(409, json.dumps({"error": "session changed or missing"}))
            _sessions.pilot_preferences(sid, seed_driver=_cfg.driver)
            status, payload = get_pilot_swap(model, _pilot_services())
            if status == 200:
                _sessions.pilot_preferences(sid, updates={"driver": model})
                payload["session_id"] = sid
        return self._send(status, json.dumps(payload))

    def _stream_terminal(self, sid: str, start_offset=0):
        """Stream PTY output over SSE. Client sends keystrokes via POST /api/terminal/write."""
        from .api.terminals import parse_terminal_start_offset, stream_terminal
        return stream_terminal(
            self, sid, _terminal_services(), parse_terminal_start_offset(start_offset),
        )

    def _stream_chat(self, message: str, images=None, plan: bool = False, resume: bool = False, **receipt_args):
        """Stream the conversational PILOT loop over SSE."""
        from .api.streams import stream_chat
        return stream_chat(
            self, message, images, _stream_services(), plan=plan, resume=resume, **receipt_args,
        )


def _persist_turn_transcript(ctx, *, checkpoint: bool = False) -> None:
    """Write the turn-bound runner's transcript if it still owns its session.

    A mid-turn ``checkpoint`` only resolves ownership under the swap lock and
    writes outside it, without rebuilding the search index: the write runs
    every 2s on long turns, and holding the global lock through it stalled
    session switches and config reads. A pilot swap is deferred until the
    turn ends, so the runner cannot be replaced mid-turn. The end-of-turn
    save keeps the lock through the write and indexes.
    """
    with _pilot_swap_lock:
        sid = ""
        pilot = None
        if ctx:
            sid = (ctx.get("session_id") or "") if isinstance(ctx, dict) else ""
            pilot = ctx.get("pilot") if isinstance(ctx, dict) else None
        if not pilot:
            pilot = _pilot
        if not sid:
            sid = getattr(pilot, "harness_session_id", "") or (_sessions.active or "")
        if (getattr(pilot, "_replacement_pending", False)
                or getattr(pilot, "_replacement_retired", False)):
            return
        if not (sid and pilot is not None and _runners.get(sid) is pilot):
            return
        config = (ctx.get("config") if isinstance(ctx, dict) else None) or getattr(pilot, "config", _cfg)
        state_dir = config.state_dir or _tf.gettempdir()
        if not checkpoint:
            persist_live_transcript(pilot, state_dir, sid, writer=save_transcript)
            return
    persist_live_transcript(
        pilot, state_dir, sid,
        writer=lambda d, s, data: save_transcript(d, s, data, index=False),
    )


def _checkpoint_transcript(ctx=None) -> None:
    """Persist the turn's transcript mid-stream so a hard crash before
    _finalize_turn() doesn't lose the in-flight turn. Mirrors the transcript step
    of _finalize_turn (no postRun hooks) and is fully exception-isolated: it must
    never break the SSE stream or take the handler thread down.

    Prefer the turn-bound session_id/pilot from ``ctx`` (captured at stream start)
    so a mid-turn view switch cannot overwrite the newly active session's file.
    """
    try:
        _persist_turn_transcript(ctx, checkpoint=True)
    except Exception as e:
        import sys
        print(f"[transcript checkpoint error] {e!r}", file=sys.stderr)


def _finalize_turn(ctx) -> None:
    """End-of-turn bookkeeping (post-run hooks + transcript persist) with each step
    isolated so a failure in one cannot break the streaming response or take the
    request handler thread down. The turn is already over for the client when the
    stream ends; a serialization error in export_transcript_data() or a misbehaving
    hook must be logged, never propagated. This is the finish-path hardening for the
    "backend dies right when the response finishes" class of failure.

    Prefer turn-bound session_id/pilot from ``ctx`` so a mid-turn view switch
    cannot overwrite the newly active session's transcript.
    """
    pilot = ctx.get("pilot") if isinstance(ctx, dict) else _pilot
    with _pilot_swap_lock:
        if (getattr(pilot, "_replacement_pending", False)
                or getattr(pilot, "_replacement_retired", False)):
            return
    try:
        from .hooks import run_hooks
        run_hooks("postRun", ctx)
    except Exception as e:
        import sys
        print(f"[postRun hook error] {e!r}", file=sys.stderr)
    try:
        _persist_turn_transcript(ctx)
    except Exception as e:
        import sys
        print(f"[transcript persist error] {e!r}", file=sys.stderr)
    try:
        from .headless_turn import current_outcome
        from .nested_sessions import supervisor
        sup = supervisor()
        sid = (ctx.get("session_id") or "") if isinstance(ctx, dict) else ""
        if sup is not None and sid:
            sup.on_turn_end(sid, pilot, outcome=current_outcome())
    except Exception as e:
        _diag("server.nested_turn_end", e)


def _retry_on_locked(read, attempts: int = 3, delay: float = 0.15):
    """Run a store read, retrying briefly on SQLite 'database is locked'.

    Windows raises these transient lock errors far more readily than macOS
    (concurrent swarm workers + CodeGraph indexer + usage polling on one
    SQLite file), so cost/token endpoints retry instead of erroring out.
    """
    import sqlite3
    import time as _t
    for attempt in range(attempts):
        try:
            return read()
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() and attempt < attempts - 1:
                _t.sleep(delay)
                continue
            raise
    return read()


_last_jobs_snapshot: list = []


def _jobs_snapshot() -> list:
    """List jobs with resilience to a transient SQLite 'database is locked'. A
    brief lock (e.g. a lingering second backend during a relaunch) must not 500
    the jobs poll and disconnect the UI -- retry briefly, then fall back to the
    last good snapshot so the panel holds steady instead of erroring out."""
    global _last_jobs_snapshot
    import sqlite3
    import time as _t
    for attempt in range(3):
        try:
            jobs = _session.state().list_jobs()
            _last_jobs_snapshot = jobs
            return jobs
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() and attempt < 2:
                _t.sleep(0.15)
                continue
            import sys
            print(f"[jobs poll degraded] {e!r} -- serving last-known "
                  f"({len(_last_jobs_snapshot)})", file=sys.stderr)
            return _last_jobs_snapshot
        except Exception as e:
            import sys
            print(f"[jobs poll error] {e!r} -- serving last-known", file=sys.stderr)
            return _last_jobs_snapshot
    return _last_jobs_snapshot


def _pilot_preflight():
    from pmharness.drivers.unavailable import UnavailablePilotDriver
    # The live pilot answers the turn. _session can keep an old driver after a change of the model.
    if getattr(_pilot, "defer_building", False) is True:
        return None  # The driver of this session is not made yet.
    live = getattr(_pilot, "pilot", None)
    if isinstance(live, UnavailablePilotDriver):
        return live.chat([]).error
    session = _session
    if live is not None:
        session = copy.copy(_session)
        session.driver = live
    if not getattr(getattr(session, "driver", None), "requires_api_key", True):
        return None  # a local server needs no key
    return session.preflight()


def _available_pilots():
    """The pilot picker's model list: the user's ENABLED set (curated in
    Settings -> Models), filtered to providers that currently have a key and are
    not disconnected. The Settings tab is the curation surface -- it shows the
    FULL live catalog (incl. newly released models like gpt-5.5) as toggles; the
    picker shows only what is toggled on there, so the two always agree.

    The current driver is forced first only when it is still in the live
    picker catalog. A disconnected provider's spec is never injected just
    because it remains in the Models toggle store — that left DeepSeek
    selected after OpenRouter was turned off.
    """
    from . import model_visibility as _mv
    cur = _cfg.driver
    pilots = _mv.enabled_pilots()
    if cur and _driver_in_picker(cur, pilots):
        ordered = [cur] + [p for p in pilots if p != cur]
    else:
        ordered = list(pilots)
    # De-dup while preserving order.
    seen = set()
    out = []
    for s in ordered:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _settings_output_style():
    from .output_style import pilot_output_style
    return pilot_output_style()


def _settings_compaction_residual():
    try:
        from .compaction_residual import settings_residual_choice
        return settings_residual_choice()
    except Exception:
        return "summary"


def _jev_opted_in():
    try:
        from .jev.judge import opted_in
        return bool(opted_in())
    except Exception:
        return False


def _jev_ready():
    try:
        from .jev.judge import enabled
        return bool(enabled())
    except Exception:
        return False


def _get_settings_dict():
    from harness.browser_real_profile import real_profile_enabled
    from harness.hash_edit import hash_edit_enabled
    from harness.reasoning_effort import (
        AUTO_WORKER_EFFORT,
        current_reasoning_effort,
        worker_effort_setting,
    )
    from harness.autobudget import format_token_ceiling, parse_auto_token_ceiling
    from harness.session_trace import session_trace_export_enabled
    from pmharness.bridge import worker_token_budget

    reach = _cfg.reach
    status = get_api_key_status(reach)
    preflight_ok = _pilot_preflight() is None
    models = _available_pilots()
    try:
        from .model_visibility import picker_model_labels, compute_reasoning_support
        model_labels = picker_model_labels(models, force=False)
        reasoning_support = compute_reasoning_support(models)
    except Exception:
        model_labels = {}
        reasoning_support = {}
    from .command_policy import resolve_timeout
    from .conversation import _hard_pilot_steps
    from .pilot_guards import _explicit_or_default_tool_budget
    from .providers import requested_max_output_tokens
    return {
        "driver": _cfg.driver,
        "reach": reach,
        "budget": _cfg.budget,
        "models": models,
        "model_labels": model_labels,
        "auto_distill": getattr(_pilot, "_auto_distill", False),
        "reviewEditsBeforeApply": getattr(_pilot, "_review_edits_before_apply", False),
        "wiki_auto": getattr(_cfg, "wiki_auto", False),
        "autoVerify": getattr(_cfg, "auto_verify", True),
        "verifyCommand": getattr(_cfg, "verify_command", ""),
        "autoCommandGuard": getattr(_pilot, "_auto_command_guard", True),
        "browserRealProfile": real_profile_enabled(),
        "hash_edit_enabled": hash_edit_enabled(),
        "jev_enabled": _jev_opted_in(),
        "jev_ready": _jev_ready(),
        "session_trace_export": session_trace_export_enabled(),
        # Each limit is the one that counts, also when the environment has no number.
        "commandTimeout": str(resolve_timeout() or 0),
        "maxPilotSteps": str(max(0, _hard_pilot_steps())),
        "maxOutputTokens": str(requested_max_output_tokens() or "unlimited"),
        "pilotToolBudget": str(_explicit_or_default_tool_budget()),
        "autoMaxTokens": format_token_ceiling(
            parse_auto_token_ceiling(
                os.environ.get("HARNESS_AUTO_MAX_TOKENS", ""),
                default=500_000,
            )
        ),
        "workerTokenBudget": format_token_ceiling(worker_token_budget()),
        "reasoning_effort": current_reasoning_effort(),
        "swarm_reasoning_effort": worker_effort_setting() or AUTO_WORKER_EFFORT,
        "reasoning_support": reasoning_support,
        "compactionResidual": _settings_compaction_residual(),
        "outputStyle": _settings_output_style(),
        "state_dir": _session.state_dir,
        "repo": _cfg.repo,
        "has_api_key": status["has_key"],
        "api_key_masked": status["masked"],
        "masked": status["masked"],
        "key_env_var": get_env_var_for_reach(reach),
        "preflight_ok": preflight_ok,
        "bedrock": get_bedrock_status(),
    }



def _cleanup_marker(marker_path: str, pid: int) -> None:
    try:
        if os.path.exists(marker_path):
            with open(marker_path, "r", encoding="utf-8") as f:
                m = json.load(f)
            if m and isinstance(m, dict) and m.get("pid") == pid:
                os.remove(marker_path)
    except Exception:
        pass


# Read-through aliases so `harness.server._codegraph_status` (etc.) reflects
# the owning module after the index-runtime peel. Writes should target
# harness.api.codegraph_index (tests that assign on server are updated).
_CODEGRAPH_STATE_ALIASES = {
    "_codegraph_status": "codegraph_status",
    "_codegraph_status_reason": "codegraph_status_reason",
    "_codegraph_preflight": "codegraph_preflight",
    "_codegraph_suggested_action": "codegraph_suggested_action",
    "_codegraph_index_proc": "codegraph_index_proc",
    "_startup_index_fired": "startup_index_fired",
}

# Scalar boot/cost state lives in harness.api.cost; read/write through aliases so
# tests that assign `harness.server._COST_EPOCH = ...` still update the owner.
_COST_STATE_ALIASES = {
    "_COST_EPOCH": "_COST_EPOCH",
    "_BOOT_CARRY_COST_USD": "_BOOT_CARRY_COST_USD",
    "_BOOT_CARRY_PRICE_SOURCE": "_BOOT_CARRY_PRICE_SOURCE",
    "_BOOT_PLAN_BILLING": "_BOOT_PLAN_BILLING",
    "_BOOT_USAGE_RESTORED": "_BOOT_USAGE_RESTORED",
    "_BOOT_USAGE_LAST_PERSIST": "_BOOT_USAGE_LAST_PERSIST",
}


def __getattr__(name: str):
    alias = _CODEGRAPH_STATE_ALIASES.get(name)
    if alias is not None:
        from .api import codegraph_index as _cgi
        return getattr(_cgi, alias)
    cost_alias = _COST_STATE_ALIASES.get(name)
    if cost_alias is not None:
        from .api import cost as _cost
        return getattr(_cost, cost_alias)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(
        list(globals().keys())
        + list(_CODEGRAPH_STATE_ALIASES.keys())
        + list(_COST_STATE_ALIASES.keys())
    )


import types as _types

class _HarnessServerModule(_types.ModuleType):
    def __setattr__(self, name, value):
        cost_alias = _COST_STATE_ALIASES.get(name)
        if cost_alias is not None:
            from .api import cost as _cost
            setattr(_cost, cost_alias, value)
            return
        _types.ModuleType.__setattr__(self, name, value)


# Enable write-through aliases for boot/cost scalars on this module.
import sys as _sys
_sys.modules[__name__].__class__ = _HarnessServerModule




def boot_mcp_servers(mcp: Any = None, diag: Any = None) -> None:
    """Load MCP config at boot without connecting (Hermes-style lazy start).

    Extracted from the serve() boot thread so tests exercise the real
    production path (msg=/exc= kwargs) instead of reimplementing the body.
    Servers stay idle until first use (``call`` / ``ensure_server`` /
    explicit ``start_all`` / manage_mcp), so boot does not call ``start_all``.
    """
    mcp_client = _mcp if mcp is None else mcp
    note = _diag if diag is None else diag
    try:
        # Register/read config only — do not connect every server at boot.
        if hasattr(mcp_client, "effective_config"):
            cfg = mcp_client.effective_config() or {}
        elif hasattr(mcp_client, "load_config"):
            cfg = mcp_client.load_config() or {}
        else:
            cfg = {}
        names = [n for n in cfg.keys() if isinstance(n, str) and n.strip()]
        if names:
            note("mcp.boot_deferred", msg=", ".join(names))
    except Exception as exc:
        note("mcp.boot_fail", exc=exc)


def serve(host: str = "127.0.0.1", port: int = 8799, force: bool = False,
          lifetime_receipt: str | None = None) -> None:
    import errno
    import socket
    import sys
    import urllib.request
    import urllib.error
    import time
    import atexit

    # Force line-buffered stdout/stderr. The packaged PyInstaller backend does not
    # honor PYTHONUNBUFFERED, so its output (including crash tracebacks) sat in a
    # pipe buffer and was LOST when the process exited -- which made backend deaths
    # invisible in the desktop app's log. Line buffering flushes every line to the
    # Electron [out]/[err] pipes in real time so failures are actually captured.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(line_buffering=True)
        except Exception:
            pass

    lifetime = None
    if lifetime_receipt:
        if host != "127.0.0.1" or force:
            raise ValueError("External backend requires loopback and no force")
        from .backend_lifetime import prepare
        lifetime = prepare(lifetime_receipt)

    marker_dir = _state_home()
    marker_path = os.path.join(marker_dir, "backend.json")
    if lifetime is not None and os.path.exists(marker_path):
        raise SystemExit("External backend marker already exists; resolve it through its owner")

    if not force:
        try:
            if os.path.exists(marker_path):
                with open(marker_path, "r", encoding="utf-8") as f:
                    m = json.load(f)
                if m and isinstance(m, dict) and m.get("port"):
                    m_port = m["port"]
                    try:
                        # /api/endpoint is the cheap handshake; /api/config takes
                        # the swap lock and could outlast the probe on a busy
                        # machine, so a live backend read as a stale marker.
                        url = f"http://127.0.0.1:{m_port}/api/endpoint"
                        with urllib.request.urlopen(url, timeout=2.0) as resp:
                            if resp.status == 200:
                                print(f"pm-harness already running at http://{host}:{m_port} — reusing")
                                return
                    except urllib.error.HTTPError as he:
                        # A live server that answers with an HTTP status (e.g. 403
                        # from the auth gate on /api/config) is DEFINITELY running
                        # -- the probe carries no token by design. Any HTTP
                        # response, including 403, proves reuse; treat it as alive.
                        if getattr(he, "code", 0):
                            print(f"pm-harness already running at http://{host}:{m_port} — reusing")
                            return
                    except socket.timeout:
                        # Read timeout (a connect timeout arrives wrapped in
                        # URLError): something live holds the port and is only
                        # slow; binding it would just fail. Reuse it.
                        print(f"pm-harness already running at http://{host}:{m_port} — reusing")
                        return
                    except Exception:
                        # Connection refused / unreachable -> stale marker, fall
                        # through to bind a fresh server below.
                        pass
        except Exception:
            pass

    try:
        from .backend_restart_signal import record_boot_restart_outcome
        record_boot_restart_outcome()
    except Exception as e:
        _diag("server.boot_restart_outcome", e)

    # allow quick restarts without TIME_WAIT blocking the bind. POSIX-only:
    # on Windows SO_REUSEADDR means "two live sockets may bind the same port",
    # which silently defeats the already-in-use guard (EADDRINUSE never fires)
    # and lets a second backend hijack the first one's port.
    ThreadingHTTPServer.allow_reuse_address = os.name == "posix"

    # Cap concurrent request threads. ThreadingHTTPServer is thread-per-request
    # with NO ceiling, so a burst of slow requests (e.g. many hung provider
    # calls) could fan out into unbounded threads and exhaust the process. A
    # bounded semaphore acquired before each handler thread turns that into
    # backpressure: excess connections wait in the accept queue instead.
    # HARNESS_MAX_WORKERS counts the workers of a swarm, so it can only raise this.
    _max_workers = max(64, _cfg.max_workers)

    class _HarnessServer(ThreadingHTTPServer):
        daemon_threads = True  # handler threads never block process shutdown
        _worker_slots = threading.BoundedSemaphore(_max_workers)

        def process_request(self, request, client_address):
            # Acquire in the accept loop so we block accepting new work when at
            # capacity; the slot is released when the handler thread finishes.
            self._worker_slots.acquire()
            super().process_request(request, client_address)

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self._worker_slots.release()

        def handle_error(self, request, client_address):
            # The renderer closing a socket mid-request (navigating away, stopping
            # a stream, swapping models) raises ConnectionResetError/BrokenPipeError
            # deep in socketserver. That is benign -- suppress the per-request
            # traceback that otherwise floods ~/.pmharness/electron.log and buries
            # real errors. Anything else still gets a full traceback.
            exc = sys.exc_info()[1]
            if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
                return
            import traceback
            traceback.print_exc()

    try:
        srv = _HarnessServer((host, port), Handler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            print(f"pm-harness: port {port} is already in use. Another harness GUI "
                  f"may be running.\n  - open the existing one at http://{host}:{port}\n"
                  f"  - or pick another port: harness gui --port {port + 1}",
                  file=sys.stderr)
            raise SystemExit(2)
        raise

    port = srv.server_address[1]

    try:
        from puppetmaster.proc_identity import own_identity
        os.makedirs(marker_dir, exist_ok=True)
        from pathlib import Path
        from .plugin_recovery import atomic_bytes
        atomic_bytes(Path(marker_path), json.dumps({
            "port": port,
            "pid": os.getpid(),
            "process_identity": own_identity(),
            "at": int(time.time() * 1000)
        }).encode("utf-8"))
    except Exception:
        pass

    print(f"pm-harness GUI on http://{host}:{port}  (driver={_cfg.driver})")
    # SECURITY/RESOURCE: ensure spawned MCP child processes are reaped on exit
    # (Ctrl-C, SIGTERM, SystemExit) instead of being orphaned.
    import signal

    def _shutdown_warm_acp() -> None:
        """S3: reap owned Cursor warm ACP children on process shutdown."""
        try:
            for runner in list(_runners.runners()):
                from .cache_keep_warm import stop_runner_cache
                stop_runner_cache(runner, reason="Backend shutdown.")
                release = getattr(runner, "release_warm_acp", None)
                if callable(release):
                    release(reason="shutdown")
        except Exception:
            pass
        try:
            from .cache_keep_warm import stop_runner_cache
            stop_runner_cache(_pilot, reason="Backend shutdown.")
            release = getattr(_pilot, "release_warm_acp", None)
            if callable(release):
                release(reason="shutdown")
        except Exception:
            pass

    def _shutdown_owned_browsers() -> None:
        try:
            from .browser_reap import shutdown_owned_browsers
            shutdown_owned_browsers()
        except Exception:
            pass

    atexit.register(_mcp.stop_all)
    atexit.register(_shutdown_owned_browsers)
    atexit.register(_shutdown_warm_acp)
    atexit.register(_cleanup_marker, marker_path, os.getpid())
    from ._backend_main import ManagedScheduler
    scheduler_runtime = ManagedScheduler()
    atexit.register(scheduler_runtime.stop)

    def _graceful(signum, frame):
        try:
            _shutdown_owned_browsers()
        except Exception:
            pass
        try:
            _shutdown_warm_acp()
        except Exception:
            pass
        try:
            _mcp.stop_all()
            mcp_supervisor.close()
        finally:
            _cleanup_marker(marker_path, os.getpid())
            raise SystemExit(0)
    for _sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(_sig, _graceful)
        except (ValueError, OSError):
            pass  # not on the main thread (e.g. under tests) -- atexit still covers it
    # A crashed or force-quit desktop app sends no signal: shut down the same
    # way as Ctrl-C when the parent that spawned us exits.
    import _thread
    from .parent_watch import start_parent_watch
    start_parent_watch(_thread.interrupt_main)
    try:
        # Re-run the keyed-provider health gate immediately before serving: it
        # syncs the agentic catalog from live keys, reconciles shared non-agentic
        # rows, prunes rows for providers without a credential, and re-applies
        # the Marionette ladder so boot scores are not clobbered.
        from .auto_registry import (
            ensure_keyed_provider_registry_health,
            start_registry_auto_refresh,
        )
        # Every model call this process makes lands in the usage ledger.
        try:
            from .usage_ledger.recorder import install_for_state_dir
            install_for_state_dir(_sessions_state_dir())
        except Exception as exc:
            _diag("usage_ledger.install", exc)
        ensure_keyed_provider_registry_health()
        start_registry_auto_refresh()

        _maybe_auto_index_codegraph()
        # Connect configured MCP servers (incl. local Docker HTTP) without
        # blocking the GUI bind. Failures land on status().error for State→MCP.
        threading.Thread(target=boot_mcp_servers, name="mcp-boot", daemon=True).start()
        def _boot_dashboard():
            try:
                from .pm_dashboard import (
                    reap_orphaned_dashboards, resolve_dashboard_state_dir, try_warm_local_dashboard,
                )
                reap_orphaned_dashboards(os.path.join(_sessions_state_dir(), "pm-dashboards.json"))
                token = resolve_dashboard_state_dir(_cfg.repo or "", "") or ""
                try_warm_local_dashboard(token)
            except Exception:
                pass
        threading.Thread(target=_boot_dashboard, name="pm-dashboard-warm", daemon=True).start()
        def _boot_archive():
            try:
                from .api.sessions import sweep_orphan_session_files
                sweep_orphan_session_files(_sessions_state_dir(), [s["id"] for s in _sessions.rows()])
            except Exception as e:
                _diag("server.boot_orphan_session_sweep", e)
            try:
                from .api.sessions import sweep_orphan_compacted_text
                sweep_orphan_compacted_text(_sessions_state_dir(), [s["id"] for s in _sessions.rows()])
            except Exception as e:
                _diag("server.boot_orphan_compacted_text", e)
            try:
                from .chat_archive import maybe_boot_ingest
                maybe_boot_ingest(_sessions_state_dir(), _sessions.rows())
            except Exception:
                pass
        threading.Thread(target=_boot_archive, name="chat-archive-ingest", daemon=True).start()
        if lifetime is not None:
            from pathlib import Path
            lifetime.publish(port, _endpoint_identity().describe(), Path(_TOKEN_FILE))
            atexit.register(lifetime.close)
        scheduler_runtime.start()
        def _boot_nested():
            from .nested_sessions import supervisor
            time.sleep(2.0)
            try:
                sup = supervisor()
                if sup is not None:
                    sup.reconcile_on_boot()
                    for row in _sessions.nested_rows():
                        if row.get("nest_inbox"):
                            sup.deliver(row["id"])
            except Exception as e:
                _diag("server.boot_nested", e)
        threading.Thread(target=_boot_nested, name="nested-boot", daemon=True).start()
        srv.serve_forever()
    except SystemExit:
        raise
    except BaseException:
        # Capture the real cause of an unexpected backend exit before it unwinds.
        # Without this the traceback could be swallowed and the desktop app would
        # only see the backend vanish. Flush explicitly in case buffering lingers.
        import traceback
        print("[backend FATAL] serve_forever exited abnormally:", file=sys.stderr)
        traceback.print_exc()
        try:
            sys.stderr.flush()
        except Exception:
            pass
        raise
    finally:
        scheduler_runtime.stop()
        if lifetime is not None:
            lifetime.close()
        srv.server_close()
        _mcp.stop_all()
        mcp_supervisor.close()
        _cleanup_marker(marker_path, os.getpid())


if __name__ == "__main__":
    import sys
    p = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
    serve(port=p)
