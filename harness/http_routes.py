"""Table-driven HTTP path → handler wiring for ``Handler`` (dispatch only).

Route *bodies* live under ``harness.api.*``; this module only maps paths to
callables and standardizes the auth-once + query-parse + ``_send`` pattern.
Status codes and JSON shapes are preserved from the previous if-ladders.
"""
from __future__ import annotations

import json
import os
import signal
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse

from .seal import SealLocked

# (handler, body) -> response side-effect via handler._send
PostHandler = Callable[[Any, dict], Any]
# (handler, parsed_url, query_dict) -> response side-effect via handler._send
GetHandler = Callable[[Any, Any, dict], Any]


def send_json(handler: Any, status: int, payload: Any) -> Any:
    return handler._send(status, json.dumps(payload))


def sealed_locked_reply(exc: Exception) -> tuple[int, dict]:
    """423: an encrypted session needs the master key, which this process lacks."""
    return 423, {"ok": False, "code": "sealed_locked", "error": str(exc)}


def post_json(
    api_fn: Callable[..., tuple[int, Any]],
    *,
    services: Optional[Callable[[], Any]] = None,
    needs_body: bool = True,
) -> PostHandler:
    """Wrap an api.* function that returns ``(status, payload)``."""

    def handle(handler: Any, body: dict) -> Any:
        try:
            if needs_body and services is not None:
                status, payload = api_fn(body, services())
            elif services is not None:
                status, payload = api_fn(services())
            elif needs_body:
                status, payload = api_fn(body)
            else:
                status, payload = api_fn()
        except SealLocked as exc:
            status, payload = sealed_locked_reply(exc)
        return send_json(handler, status, payload)

    return handle


def get_json(
    api_fn: Callable[..., tuple[int, Any]],
    *,
    services: Optional[Callable[[], Any]] = None,
    qs_arg: Optional[str] = None,
    qs_args: Optional[tuple[str, ...]] = None,
    empty_as_none: bool = False,
    pass_qs: bool = False,
    keep_blank_values: bool = False,
) -> GetHandler:
    """Wrap an api.* GET that returns ``(status, payload)``."""

    def handle(handler: Any, u: Any, qs: dict) -> Any:
        args: list[Any] = []
        if pass_qs:
            args.append(parse_qs(u.query, keep_blank_values=True) if keep_blank_values else qs)
        elif qs_args:
            for key in qs_args:
                val = qs.get(key, [""])[0]
                if empty_as_none:
                    val = val or None
                args.append(val)
        elif qs_arg is not None:
            val = qs.get(qs_arg, [""])[0]
            if empty_as_none:
                val = val or None
            args.append(val)
        try:
            if services is not None:
                status, payload = api_fn(*args, services())
            else:
                status, payload = api_fn(*args)
        except SealLocked as exc:
            status, payload = sealed_locked_reply(exc)
        return send_json(handler, status, payload)

    return handle


def build_post_json_routes(svc: Any) -> dict[str, PostHandler]:
    """Build path → POST JSON handler map. ``svc`` holds service factories."""
    from .api import auth as _auth_api
    from .api import browser as _browser_api
    from .api import chat_archive as _archive_api
    from .api import checkpoints as _ckpt_api
    from .api import codegraph as _cg_api
    from .api import command_approvals as _command_approval_api
    from .api import secrets as _secrets_api
    from .api import seal as _seal_api
    from .api import commands as _cmd_api
    from .api import files as _files_api
    from .api import git as _git_api
    from .api import hooks as _hooks_api
    from .api import jobs as _jobs_api
    from .job_metadata_capability import metadata_handler
    from .job_metadata_capability import worker_operation_handler
    from . import job_metadata_view as _metadata_view
    from .api import mcp as _mcp_api
    from .api import platform as _plat_api
    from .api import plugins as _plugins_api
    from .api import providers as _prov_api
    from .api import registry as _reg_api
    from .api import reviews as _rev_api
    from .api import schedules as _sched_api
    from .api import advice as _advice_api
    from .api import session_cache as _cache_api
    from .api import session_control as _sc_api
    from .api import session_events as _session_events_api
    from .api import sessions as _sessions_api
    from .api import settings as _settings_api
    from .api import skills as _skills_api
    from .api import terminals as _term_api
    from .api import processes as _proc_api
    from .api import usage as _usage_api
    from .api import voice as _voice_api
    from .api import wiki as _wiki_api
    from .api import workspace as _ws_api
    from .api import worktrees as _wt_api
    from .api import collab_presence as _collab_presence_api
    from .api import metaharness as _mh_api
    from .api import local_models as _local_models_api
    from .api import privacy as _privacy_api

    routes: dict[str, PostHandler] = {
        "/api/jobs/operations/v1": post_json(
            worker_operation_handler("post_worker_operation"), services=lambda: svc.metadata_view()),
        "/api/jobs/metadata/pins": post_json(
            metadata_handler("post_job_metadata_pins"), services=lambda: svc.metadata_view()),
        "/api/jobs/metadata/view/refresh": post_json(
            _metadata_view.refresh_view, services=lambda: svc.metadata_view()),
        "/api/browser/relay": post_json(_browser_api.post_browser_relay),
        "/api/browser/controller": post_json(_browser_api.post_browser_controller),
        "/api/collab/presence/heartbeat": post_json(
            _collab_presence_api.post_presence_heartbeat),
        "/api/reviews/apply": post_json(
            _rev_api.post_reviews_apply, services=svc.review_services),
        "/api/reviews/dismiss": post_json(
            _rev_api.post_reviews_dismiss, services=svc.review_services),
        "/api/swarm/cancel": post_json(
            _jobs_api.post_swarm_cancel, services=svc.job_services),
        "/api/session/persist": post_json(
            _sc_api.post_session_persist, services=svc.session_control_services,
            needs_body=False),
        "/api/restart": _bind_post_restart(svc),
        "/api/session/compact": post_json(
            _sc_api.post_session_compact_routed, services=svc.session_control_services),
        "/api/session/snapcompact": post_json(
            _sc_api.post_session_snapcompact_routed,
            services=svc.session_control_services),
        "/api/session/images-strip": post_json(
            _sc_api.post_session_images_strip,
            services=svc.session_control_services,
            needs_body=False),
        "/api/privacy": post_json(
            _privacy_api.post_privacy, services=svc.privacy_services),
        "/api/checkpoints/restore": post_json(
            _ckpt_api.post_checkpoints_restore, services=svc.checkpoint_services),
        "/api/checkpoints/snapshot": post_json(
            _ckpt_api.post_checkpoints_snapshot, services=svc.checkpoint_services),
        "/api/checkpoints/hunks/accept": post_json(
            _ckpt_api.post_checkpoints_hunks_accept, services=svc.checkpoint_services),
        "/api/checkpoints/hunks/revert": post_json(
            _ckpt_api.post_checkpoints_hunks_revert, services=svc.checkpoint_services),
        "/api/codegraph/reindex": post_json(
            _cg_api.post_codegraph_reindex, services=svc.codegraph_services,
            needs_body=False),
        "/api/codegraph/apply-excludes": post_json(
            _cg_api.post_codegraph_apply_excludes, services=svc.codegraph_services),
        "/api/commands/render": post_json(
            _cmd_api.post_commands_render, services=svc.commands_services),
        "/api/commands/approve": post_json(
            _command_approval_api.post_command_approval,
            services=svc.command_approval_services),
        "/api/commands/reject": post_json(
            _command_approval_api.post_command_rejection,
            services=svc.command_approval_services),
        "/api/commands/allowed/remove": post_json(
            _command_approval_api.post_allowed_command_remove,
            services=svc.command_approval_services),
        "/api/commands/approve-amendment": post_json(
            _command_approval_api.post_command_approval_amendment,
            services=svc.command_approval_services),
        "/api/seal/unlock": post_json(
            _seal_api.post_seal_unlock, services=svc.seal_services),
        "/api/secrets/submit": post_json(
            _secrets_api.post_secrets_submit,
            services=svc.command_approval_services),
        "/api/secrets/dismiss": post_json(
            _secrets_api.post_secrets_dismiss,
            services=svc.command_approval_services),
        "/api/inline-edit": post_json(
            _rev_api.post_inline_edit, services=svc.review_services),
        "/api/file/write": post_json(
            _files_api.post_file_write, services=svc.file_services),
        "/api/file/delete": post_json(
            _files_api.post_file_delete, services=svc.file_services),
        "/api/file/rename": post_json(
            _files_api.post_file_rename, services=svc.file_services),
        "/api/file/mkdir": post_json(
            _files_api.post_file_mkdir, services=svc.file_services),
        "/api/file/reveal": post_json(
            _files_api.post_file_reveal, services=svc.file_services),
        "/api/workspace/open": post_json(
            _ws_api.post_workspace_open, services=svc.workspace_services),
        "/api/workspace/forget": post_json(
            _ws_api.post_workspace_forget, services=svc.workspace_services),
        "/api/workspaces/switch": post_json(
            _ws_api.post_workspaces_switch, services=svc.workspace_services),
        "/api/workspaces/confirm": post_json(
            _ws_api.post_workspaces_confirm, services=svc.workspace_services),
        "/api/workspaces/create": post_json(
            _ws_api.post_workspaces_create, services=svc.workspace_services),
        "/api/mcp/add": post_json(
            _mcp_api.post_mcp_add, services=svc.mcp_services),
        "/api/mcp/remove": post_json(
            _mcp_api.post_mcp_remove, services=svc.mcp_services),
        "/api/mcp/start": post_json(
            _mcp_api.post_mcp_start, services=svc.mcp_services),
        "/api/mcp/stop": post_json(
            _mcp_api.post_mcp_stop, services=svc.mcp_services),
        "/api/mcp/refresh": post_json(
            _mcp_api.post_mcp_refresh, services=svc.mcp_services),
        "/api/mcp/call": post_json(
            _mcp_api.post_mcp_call, services=svc.mcp_services),
        "/api/plugins/install": post_json(
            _plugins_api.post_plugins_install, services=svc.plugin_services),
        "/api/plugins/enable": post_json(
            _plugins_api.post_plugins_enable, services=svc.plugin_services),
        "/api/plugins/disable": post_json(
            _plugins_api.post_plugins_disable, services=svc.plugin_services),
        "/api/skills/distill": post_json(
            _skills_api.post_skills_distill, services=svc.skills_services,
            needs_body=False),
        "/api/wiki/ingest-prepared": post_json(
            _wiki_api.post_wiki_ingest_prepared, services=svc.wiki_services),
        "/api/models/toggle": post_json(
            _prov_api.post_models_toggle, services=svc.provider_services),
        "/api/models/set": post_json(
            _prov_api.post_models_set, services=svc.provider_services),
        "/api/local-models": post_json(
            _local_models_api.post_local_models, services=svc.local_model_services),
        "/api/skills/approve": post_json(
            _skills_api.post_skills_approve, services=svc.skills_services),
        "/api/skills/add": post_json(
            _skills_api.post_skills_add, services=svc.skills_services),
        "/api/skills/update": post_json(
            _skills_api.post_skills_update, services=svc.skills_services),
        "/api/skills/remove": post_json(
            _skills_api.post_skills_remove, services=svc.skills_services),
        "/api/skills/reject": post_json(
            _skills_api.post_skills_reject, services=svc.skills_services),
        "/api/skills/archive": post_json(
            _skills_api.post_skills_archive, services=svc.skills_services),
        "/api/skills/rollback": post_json(
            _skills_api.post_skills_rollback, services=svc.skills_services),
        "/api/rules/approve": post_json(
            _skills_api.post_rules_approve, services=svc.skills_services),
        "/api/rules/add": post_json(
            _skills_api.post_rules_add, services=svc.skills_services),
        "/api/rules/update": post_json(
            _skills_api.post_rules_update, services=svc.skills_services),
        "/api/rules/remove": post_json(
            _skills_api.post_rules_remove, services=svc.skills_services),
        "/api/rules/reject": post_json(
            _skills_api.post_rules_reject, services=svc.skills_services),
        "/api/memory/add": post_json(
            _skills_api.post_memory_add, services=svc.skills_services),
        "/api/memory/remove": post_json(
            _skills_api.post_memory_remove, services=svc.skills_services),
        "/api/memory/graph/edge": post_json(
            _skills_api.post_memory_graph_edge, services=svc.skills_services),
        "/api/memory/propose/accept": post_json(
            _skills_api.post_memory_propose_accept, services=svc.skills_services),
        "/api/memory/propose/dismiss": post_json(
            _skills_api.post_memory_propose_dismiss, services=svc.skills_services),
        "/api/sessions/create": post_json(
            _sessions_api.post_sessions_create, services=svc.session_services),
        "/api/sessions/relocate": _bind_post_session_relocate(svc),
        "/api/sessions/switch": post_json(
            _sessions_api.post_sessions_switch, services=svc.session_services),
        "/api/sessions/delete": post_json(
            _sessions_api.post_sessions_delete, services=svc.session_services),
        "/api/sessions/clear": post_json(
            _sessions_api.post_sessions_clear, services=svc.session_services,
            needs_body=False),
        "/api/sessions/archive": post_json(
            _sessions_api.post_sessions_archive, services=svc.session_services),
        "/api/archive/ingest": post_json(
            _archive_api.post_archive_ingest, services=svc.chat_archive_services),
        "/api/archive/prune": post_json(
            _archive_api.post_archive_prune, services=svc.chat_archive_services),
        "/api/sessions/rename": post_json(
            _sessions_api.post_sessions_rename, services=svc.session_services),
        "/api/sessions/attach": post_json(
            _sessions_api.post_sessions_attach, services=svc.session_services),
        "/api/sessions/detach": post_json(
            _sessions_api.post_sessions_detach, services=svc.session_services),
        "/api/chat/stash": post_json(
            _sc_api.post_chat_stash, services=svc.session_control_services),
        "/api/session/fork": post_json(
            _sessions_api.post_session_fork, services=svc.session_services),
        "/api/session/interrupt": _bind_post_session_interrupt(svc),
        "/api/session/rewind": post_json(
            _sc_api.post_session_rewind, services=svc.session_control_services),
        "/api/session/rewind/restore": post_json(
            _sc_api.post_session_rewind_restore,
            services=svc.session_control_services, needs_body=False),
        "/api/session/steer": post_json(
            _sc_api.post_session_steer, services=svc.session_control_services),
        "/api/session/queue": post_json(
            _sc_api.post_session_queue, services=svc.session_control_services),
        "/api/session/queue/reorder": post_json(
            _sc_api.post_session_queue_reorder,
            services=svc.session_control_services),
        "/api/session/goal": post_json(
            _sc_api.post_session_goal, services=svc.session_control_services),
        "/api/session/cache": post_json(_cache_api.post_session_cache, services=svc.session_control_services),
        "/api/session/advise": post_json(
            _advice_api.post_advise, services=svc.session_control_services),
        "/api/session/advice/cancel": post_json(
            _advice_api.post_advice_cancel, services=svc.session_control_services),
        "/api/session/routine": post_json(
            _advice_api.post_routine, services=svc.session_control_services),
        "/api/session/loop": post_json(
            _sc_api.post_session_loop, services=svc.session_control_services),
        "/api/session/draft": post_json(_seal_api.post_session_draft),
        "/api/session/todo": post_json(
            _sc_api.post_session_todo, services=svc.session_control_services),
        "/api/refine": post_json(
            _skills_api.post_refine, services=svc.skills_services),
        "/api/refine/propose": post_json(
            _skills_api.post_refine_propose, services=svc.skills_services),
        "/api/refine/propose/accept": post_json(
            _skills_api.post_refine_propose_accept, services=svc.skills_services),
        "/api/refine/propose/dismiss": post_json(
            _skills_api.post_refine_propose_dismiss, services=svc.skills_services),
        "/api/refine/propose/rollback": post_json(
            _skills_api.post_refine_propose_rollback,
            services=svc.skills_services, needs_body=False),
        "/api/terminal/create": post_json(
            _term_api.post_terminal_create, services=svc.terminal_services),
        "/api/terminal/write": post_json(
            _term_api.post_terminal_write, services=svc.terminal_services),
        "/api/terminal/resize": post_json(
            _term_api.post_terminal_resize, services=svc.terminal_services),
        "/api/terminal/kill": post_json(
            _term_api.post_terminal_kill, services=svc.terminal_services),
        "/api/processes/background": post_json(_proc_api.post_process_background),
        "/api/processes/stop": post_json(_proc_api.post_process_stop),
        "/api/wiki/config": post_json(_wiki_api.post_wiki_config),
        "/api/wiki/disconnect": post_json(
            _wiki_api.post_wiki_disconnect, needs_body=False),
        "/api/bedrock": post_json(_plat_api.post_bedrock),
        "/api/accounts/probe": post_json(_auth_api.post_accounts_probe),
        "/api/accounts/sign-out": post_json(_auth_api.post_accounts_sign_out),
        "/api/auth/pools": post_json(_auth_api.post_auth_pools),
        "/api/auth/pools/add": post_json(
            _auth_api.post_auth_pools_add, services=svc.provider_services),
        "/api/auth/pools/remove": post_json(_auth_api.post_auth_pools_remove),
        "/api/auth/pools/check": post_json(_auth_api.post_auth_pools_check),
        "/api/auth/pools/strategy": post_json(_auth_api.post_auth_pools_strategy),
        "/api/auth/pools/reset": post_json(_auth_api.post_auth_pools_reset),
        "/api/auth/oauth/start": post_json(_auth_api.post_auth_oauth_start),
        "/api/auth/oauth/poll": post_json(_auth_api.post_auth_oauth_poll),
        "/api/auth/oauth/complete": post_json(_auth_api.post_auth_oauth_complete),
        "/api/auth/oauth/cancel": post_json(_auth_api.post_auth_oauth_cancel),
        "/api/auth/cursor-cli/status": post_json(
            _auth_api.post_auth_cursor_cli_status),
        "/api/auth/cursor-cli/login": post_json(
            _auth_api.post_auth_cursor_cli_login, services=svc.provider_services),
        "/api/auth/cursor-cli/trust": post_json(
            _auth_api.post_auth_cursor_cli_trust, services=svc.provider_services),
        "/api/auth/cursor-cli/logout": post_json(
            _auth_api.post_auth_cursor_cli_logout, needs_body=False),
        "/api/auth/cursor-cli/models": post_json(
            _auth_api.post_auth_cursor_cli_models, needs_body=False),
        "/api/auth/claude-cli/status": post_json(
            _auth_api.post_auth_claude_cli_status),
        "/api/auth/claude-cli/login": post_json(
            _auth_api.post_auth_claude_cli_login, services=svc.provider_services),
        "/api/auth/claude-cli/logout": post_json(
            _auth_api.post_auth_claude_cli_logout, needs_body=False),
        "/api/auth/claude-cli/models": post_json(
            _auth_api.post_auth_claude_cli_models, needs_body=False),
        "/api/wiki/handoff": _bind_post_wiki_handoff(svc),
        "/api/git/connect": post_json(_git_api.post_git_connect),
        "/api/git/device/poll": post_json(_git_api.post_git_device_poll),
        "/api/git/disconnect": post_json(
            _git_api.post_git_disconnect, needs_body=False),
        "/api/platform": post_json(
            _plat_api.post_platform, services=svc.platform_services),
        "/api/settings": post_json(
            _settings_api.post_settings, services=svc.settings_services),
        "/api/session/pilot-preferences": lambda handler, body: handler._set_pilot_preferences(body),
        "/api/usage": post_json(_usage_api.post_usage),
        "/api/voice/transcribe": post_json(_voice_api.post_voice_transcribe),
        "/api/providers/probe": post_json(_prov_api.post_providers_probe),
        "/api/providers/key": post_json(
            _prov_api.post_providers_key, services=svc.provider_services),
        "/api/registry": post_json(_reg_api.post_registry),
        "/api/roles": post_json(
            _reg_api.post_roles, services=svc.registry_services),
        "/api/pilot/validate": post_json(_reg_api.post_pilot_validate),
        "/api/worktrees/add": post_json(
            _wt_api.post_worktrees_add, services=svc.worktree_services),
        "/api/worktrees/remove": post_json(
            _wt_api.post_worktrees_remove, services=svc.worktree_services),
        "/api/worktrees/prune": post_json(
            _wt_api.post_worktrees_prune, services=svc.worktree_services),
        "/api/worktrees/prune-edit-branches": post_json(
            _wt_api.post_worktrees_prune_edit_branches,
            services=svc.worktree_services),
        "/api/worktrees/max": post_json(
            _wt_api.post_worktrees_max, services=svc.worktree_services),
        "/api/hooks/add": post_json(_hooks_api.post_hooks_add),
        "/api/hooks/update": post_json(
            _hooks_api.post_hooks_update, services=svc.hooks_services),
        "/api/hooks/remove": post_json(_hooks_api.post_hooks_remove),
        "/api/schedules/add": post_json(_sched_api.post_schedules_add),
        "/api/schedules/update": post_json(_sched_api.post_schedules_update),
        "/api/schedules/enable": post_json(_sched_api.post_schedules_enable),
        "/api/schedules/disable": post_json(_sched_api.post_schedules_disable),
        "/api/schedules/remove": post_json(_sched_api.post_schedules_remove),
        "/api/schedules/run-now": post_json(_sched_api.post_schedules_run_now),
        "/api/metaharness/score": post_json(_mh_api.post_metaharness_score),
        "/api/metaharness/heartbeat": post_json(_mh_api.post_metaharness_heartbeat),
    }
    return routes


def _bind_post_session_relocate(svc: Any) -> PostHandler:
    def handle(handler: Any, body: dict) -> Any:
        status, payload = svc.handle_session_relocate(body)
        return send_json(handler, status, payload)
    return handle


def _bind_post_session_interrupt(svc: Any) -> PostHandler:
    """Close over this table's svc. Never store it on a module-level fn.

    ``build_post_json_routes`` is called from characterization tests with
    mock factories that return None. Mutating ``_post_session_interrupt._svc``
    used to clobber the live cached Stop handler (Windows shard shift after
    v0.9.312 metaharness route wiring).
    """
    def handle(handler: Any, body: dict) -> Any:
        from .api import session_control as _sc_api
        sid = (body.get("session_id") or "").strip()
        if not sid:
            try:
                qs = parse_qs(urlparse(handler.path).query)
                sid = (qs.get("session_id") or [""])[0].strip()
            except Exception:
                sid = ""
        status, payload = _sc_api.post_session_interrupt(
            body, sid, svc.session_control_services())
        return send_json(handler, status, payload)
    return handle


def _bind_post_wiki_handoff(svc: Any) -> PostHandler:
    def handle(handler: Any, body: dict) -> Any:
        from .api import wiki as _wiki_api
        host = handler.headers.get("Host", "") or ""
        if not svc.host_ok(host):
            return send_json(handler, 400, {"error": "bad host"})
        status, payload = _wiki_api.post_wiki_handoff(host)
        return send_json(handler, status, payload)
    return handle


def _bind_post_restart(svc: Any) -> PostHandler:
    def handle(handler: Any, body: dict) -> Any:
        return _post_restart(handler, body, svc, svc.mcp_services)
    return handle


def _post_restart(handler: Any, body: dict, svc: Any, mcp_factory: Any) -> Any:
    from .api import session_control as _sc_api
    from .backend_restart_signal import (
        read_intentional_restart_signal,
        write_intentional_restart_signal,
        write_restart_outcome,
    )
    ok, err = _sc_api.prepare_session_restart(svc.session_control_services())
    if not ok:
        persist_err = err or "persist failed"
        svc.diag("server.self_edit_restart_persist", Exception(persist_err))
        try:
            write_restart_outcome(
                requested_at=int(time.time() * 1000),
                requested_pid=os.getpid(),
                prepared_ok=False,
                outcome="failed",
                error=persist_err,
            )
        except Exception as exc:
            svc.diag("server.self_edit_restart_outcome", exc)
        return send_json(handler, 500, {"ok": False, "error": persist_err})
    try:
        mcp_svc = mcp_factory()
        mcp_svc.mcp.stop_all()
    except Exception as exc:
        svc.diag("server.self_edit_restart_mcp", exc)
    # Signal Electron before self-terminate so the child-exit handler treats
    # this as an intentional restart and relaunches the app (not a crash).
    try:
        write_intentional_restart_signal()
    except Exception as exc:
        svc.diag("server.self_edit_restart_signal", exc)
    # Optional pending so Settings can show "restarting" until boot records ok.
    # record_boot_restart_outcome upgrades pending for the same requested_at.
    try:
        signal_payload = read_intentional_restart_signal()
        if signal_payload:
            write_restart_outcome(
                requested_at=signal_payload.get("at") or int(time.time() * 1000),
                requested_pid=signal_payload.get("pid") or os.getpid(),
                prepared_ok=True,
                outcome="pending",
            )
    except Exception as exc:
        svc.diag("server.self_edit_restart_outcome", exc)
    handler._send(200, json.dumps({"ok": True, "restarting": True}))

    def _delayed_self_terminate():
        import time as _t
        _t.sleep(0.4)  # let the 200 flush before we exit
        try:
            if os.name == "nt":
                os._exit(0)
            else:
                os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            os._exit(0)

    threading.Thread(target=_delayed_self_terminate, daemon=True).start()
    return


def build_get_routes(svc: Any) -> dict[str, GetHandler]:
    """Build path → GET handler map. Auth is applied once in ``do_GET``."""
    from .api import secrets as _secrets_api
    from .api import seal as _seal_api
    from .api import auth as _auth_api
    from .api import checkpoints as _ckpt_api
    from .api import codegraph as _cg_api
    from .api import command_approvals as _command_approval_api
    from .api import commands as _cmd_api
    from .api import economics as _econ_api
    from .api import browser as _browser_api
    from .api import chat_archive as _archive_api
    from .api import environment as _env_api
    from .api import doctor as _doctor_api
    from .api import resources as _resources_api
    from .api import files as _files_api
    from .api import git as _git_api
    from .api import hooks as _hooks_api
    from .api import job_evidence as _job_evidence_api
    from .api import jobs as _jobs_api
    from .api import dashboard as _dashboard_api
    from .job_metadata_capability import metadata_handler
    from .job_metadata_capability import worker_operation_handler
    from . import job_metadata_view as _metadata_view
    from .api import mcp as _mcp_api
    from .api import platform as _plat_api
    from .api import plugins as _plugins_api
    from .api import providers as _prov_api
    from .api import registry as _reg_api
    from .api import reviews as _rev_api
    from .api import schedules as _sched_api
    from .api import advice as _advice_api
    from .api import session_cache as _cache_api
    from .api import session_control as _sc_api
    from .api import session_events as _session_events_api
    from .api import session_performance as _session_perf_api
    from .api import sessions as _sessions_api
    from .api import settings as _settings_api
    from .api import skills as _skills_api
    from .api import sse as _sse_api
    from .api import processes as _proc_api
    from .api import usage as _usage_api
    from .api import voice as _voice_api
    from .api import wiki as _wiki_api
    from .api import workspace as _ws_api
    from .api import worktrees as _wt_api
    from .api import collab_presence as _collab_presence_api
    from .api import metaharness as _mh_api
    from .api import local_models as _local_models_api
    from .api import privacy as _privacy_api
    from .backend_restart_signal import get_restart_last as _get_restart_last

    def _get_git_diff(handler: Any, u: Any, qs: dict) -> Any:
        staged = qs.get("staged", ["0"])[0].strip().lower() in ("1", "true", "yes")
        status, payload = _git_api.get_git_diff(
            qs.get("repo", [""])[0],
            qs.get("file", [""])[0],
            staged,
            svc.git_services(),
        )
        return send_json(handler, status, payload)

    def _get_session_context_at(handler: Any, u: Any, qs: dict) -> Any:
        try:
            turn = int(qs.get("turn", ["0"])[0])
        except (TypeError, ValueError):
            return send_json(handler, 400, {"error": "turn must be an integer"})
        status, payload = _sc_api.get_session_context_at(
            turn, svc.session_control_services())
        return send_json(handler, status, payload)

    def _get_file_raw(handler: Any, u: Any, qs: dict) -> Any:
        rel_path = qs.get("path", [""])[0]
        status, body_or_err, ctype = _files_api.get_file_raw(
            rel_path, svc.file_services())
        if isinstance(body_or_err, dict):
            return send_json(handler, status, body_or_err)
        return handler._send(status, body_or_err, ctype)

    def _get_image(handler: Any, u: Any, qs: dict) -> Any:
        req_path = qs.get("path", [""])[0]
        status, body_or_err, ctype = _files_api.get_image(
            req_path, svc.get_upload_dir(), session=svc.session_control_services().get_pilot())
        if isinstance(body_or_err, dict):
            return send_json(handler, status, body_or_err)
        return handler._send(status, body_or_err, ctype)

    def _get_models_catalog(handler: Any, u: Any, qs: dict) -> Any:
        force = (qs.get("refresh", [""])[0] or "").strip().lower() in (
            "1", "true", "yes")
        status, payload = _prov_api.get_models_catalog(force=force)
        return send_json(handler, status, payload)

    def _get_local_model_events(handler: Any, u: Any, qs: dict) -> Any:
        watch = (qs.get("watch", ["0"])[0] or "").strip().lower() in (
            "1", "true", "yes")
        since = (qs.get("since", ["0"])[0] or "0")
        if watch:
            return _local_models_api.stream_local_model_events(
                handler, svc.local_model_services(), since)
        status, payload = _local_models_api.get_local_model_events(
            svc.local_model_services(), since)
        return send_json(handler, status, payload)

    def _get_auth_pools(handler: Any, u: Any, qs: dict) -> Any:
        pname = (qs.get("provider") or [""])[0].strip()
        status, payload = _auth_api.get_auth_pools(provider=pname)
        return send_json(handler, status, payload)

    def _get_jobs(handler: Any, u: Any, qs: dict) -> Any:
        repo_override = qs.get("repo", [""])[0]
        status, payload = _jobs_api.get_jobs(
            repo_override or None, svc.job_services())
        return send_json(handler, status, payload)

    def _get_swarm_live(handler: Any, u: Any, qs: dict) -> Any:
        repo_override = qs.get("repo", [""])[0]
        status, payload = _jobs_api.get_swarm_live(
            repo_override or None, svc.job_services())
        return send_json(handler, status, payload)

    def _get_registry(handler: Any, u: Any, qs: dict) -> Any:
        status, payload = _reg_api.get_registry()
        if isinstance(payload, str):
            return handler._send(status, payload)
        return send_json(handler, status, payload)

    def _get_run(handler: Any, u: Any, qs: dict) -> Any:
        from .api.streams import validate_upload_image_paths
        imgs, err = validate_upload_image_paths(
            qs.get("images", [""])[0], svc.get_upload_dir())
        if err is not None:
            return send_json(handler, err[0], err[1])
        return handler._stream_run(qs.get("prompt", [""])[0], imgs)

    def _stream_submission(qs, text_field, raw_query):
        fields = {key: qs[key][0] for key in ('input_id', 'handoff_token', 'retry_key', 'session_id', 'original_text') if qs.get(key)}
        # The global parser drops blank values; an explicit empty original
        # still distinguishes a new attachment-only draft from a legacy client.
        original = parse_qs(raw_query, keep_blank_values=True).get('original_text')
        if original is not None:
            fields['original_text'] = original[0]
        if qs.get('documents'):
            fields['documents'] = json.loads(qs['documents'][0])
            if not isinstance(fields['documents'], list):
                raise ValueError('documents must be a list')
        text = qs.get(text_field, [''])[0]
        images = qs.get('images', [''])[0]
        mid = qs.get('mid', [''])[0]
        if mid:
            stashed = svc.stash_pop(mid)
            if stashed is None:
                raise LookupError('stashed input expired')
            text = stashed.get('message', '')
            images = '|'.join(stashed.get('images') or [])
            for key in ('documents', 'input_id', 'handoff_token', 'retry_key', 'session_id', 'original_text'):
                if key in stashed:
                    fields[key] = stashed[key]
        return text, images, fields

    def _get_chat(handler: Any, u: Any, qs: dict) -> Any:
        from .api.streams import validate_upload_image_paths
        try:
            message, raw_images, receipt_args = _stream_submission(qs, 'message', u.query)
        except LookupError:
            return send_json(handler, 409, {'ok': False, 'code': 'input_stash_expired', 'error': 'Input staging expired. Your draft can be submitted again.'})
        except (ValueError, TypeError):
            return send_json(handler, 400, {'ok': False, 'code': 'input_invalid', 'error': 'Invalid input submission.'})
        imgs, err = validate_upload_image_paths(raw_images, svc.get_upload_dir(), **({'session': svc.session_control_services().get_pilot()} if 'input:' in raw_images else {}))
        if err is not None:
            return send_json(handler, err[0], err[1])
        plan_val = qs.get('plan', ['false'])[0].lower() in ('true', '1', 'yes')
        resume_val = qs.get('resume', ['false'])[0].lower() in ('true', '1', 'yes')
        return handler._stream_chat(message, imgs, plan=plan_val, resume=resume_val, **receipt_args)

    def _get_chat_events(handler: Any, u: Any, qs: dict) -> Any:
        since_raw = qs.get("since", ["0"])[0]
        try:
            since_c = int(since_raw or 0)
        except (TypeError, ValueError):
            since_c = 0
        gen_raw = qs.get("generation", [""])[0]
        generation = None
        if gen_raw not in ("", None):
            try:
                generation = int(gen_raw)
            except (TypeError, ValueError):
                return send_json(
                    handler, 400, {"error": "generation must be an integer"})
        session = (qs.get("session", [""])[0] or "").strip()
        watch = qs.get("watch", ["0"])[0].lower() in ("1", "true", "yes")
        if watch:
            # Live ring tail for mid-turn reattach; miss → 409 JSON for poll fallback.
            return _sse_api.stream_chat_events(
                handler,
                svc.sse_services(),
                session,
                since_c,
                generation,
            )
        status, payload = _sse_api.get_chat_events(
            svc.sse_services(),
            session,
            since_c,
            generation,
        )
        return send_json(handler, status, payload)

    def _get_backend_lifetime(handler: Any, u: Any, qs: dict) -> Any:
        from .backend_lifetime import get_status
        status, payload = get_status()
        return send_json(handler, status, payload)

    def _get_endpoint(handler: Any, u: Any, qs: dict) -> Any:
        from .api.endpoint import get_endpoint
        status, payload = get_endpoint(svc.endpoint_identity)
        return send_json(handler, status, payload)

    def _get_session_events(handler: Any, u: Any, qs: dict) -> Any:
        """GET /api/session/events — unified store cursor (read_events_since)."""
        status, payload = _session_events_api.read_events_since_http(
            qs,
            _session_events_api.SessionEventsServices(
                sse_services=svc.sse_services,
                session_control_services=svc.session_control_services,
            ),
            versioned=handler.headers.get("X-Harness-Protocol") == "1",
        )
        return send_json(handler, status, payload)

    def _get_terminal_stream(handler: Any, u: Any, qs: dict) -> Any:
        return handler._stream_terminal(
            qs.get("id", [""])[0],
            (qs.get("offset") or ["0"])[0],
        )

    def _get_pilot(handler: Any, u: Any, qs: dict) -> Any:
        return handler._swap_pilot(qs.get("model", [""])[0], qs.get("session_id", [""])[0])

    def _get_auto(handler: Any, u: Any, qs: dict) -> Any:
        from .api.streams import validate_upload_image_paths
        try:
            objective, raw_images, receipt_args = _stream_submission(qs, 'objective', u.query)
        except LookupError:
            return send_json(handler, 409, {'ok': False, 'code': 'input_stash_expired', 'error': 'Input staging expired. Your draft can be submitted again.'})
        except (ValueError, TypeError):
            return send_json(handler, 400, {'ok': False, 'code': 'input_invalid', 'error': 'Invalid input submission.'})
        imgs, err = validate_upload_image_paths(raw_images, svc.get_upload_dir(), **({'session': svc.session_control_services().get_pilot()} if 'input:' in raw_images else {}))
        if err is not None:
            return send_json(handler, err[0], err[1])
        return handler._stream_auto(objective, imgs, **receipt_args)

    def _get_sessions_export(handler: Any, u: Any, qs: dict) -> Any:
        return _sessions_api.write_sessions_export(
            handler, qs, svc.session_services())

    return {
        "/api/jobs/operations/v1": get_json(
            worker_operation_handler("get_worker_operations"), services=lambda: svc.metadata_view(),
            pass_qs=True, keep_blank_values=True),
        "/api/commands/allowed": get_json(
            _command_approval_api.get_allowed_commands,
            services=svc.command_approval_services),
        "/api/jobs/metadata": get_json(
            metadata_handler("get_job_metadata"), services=lambda: svc.metadata_view(),
            pass_qs=True, keep_blank_values=True),
        "/api/jobs/metadata/detail": get_json(
            metadata_handler("get_job_metadata_detail"), services=lambda: svc.metadata_view(),
            pass_qs=True, keep_blank_values=True),
        "/api/jobs/metadata/local/detail": get_json(
            metadata_handler("get_local_metadata_detail"), services=lambda: svc.metadata_view(),
            pass_qs=True, keep_blank_values=True),
        "/api/jobs/metadata/local": get_json(
            metadata_handler("get_local_metadata"), services=lambda: svc.metadata_view(),
            pass_qs=True, keep_blank_values=True),
        "/api/jobs/metadata/view": get_json(
            _metadata_view.get_view, services=lambda: svc.metadata_view(),
            pass_qs=True, keep_blank_values=True),
        "/api/git/status": get_json(
            _git_api.get_git_status, services=svc.git_services, qs_arg="repo"),
        "/api/git/branches": get_json(
            _git_api.get_git_branches, services=svc.git_services, qs_arg="repo"),
        "/api/git/diff": _get_git_diff,
        "/api/session/state": get_json(
            _sc_api.get_session_state,
            services=svc.session_control_services,
            pass_qs=True),
        "/api/privacy": get_json(
            _privacy_api.get_privacy,
            services=svc.privacy_services,
            pass_qs=True),
        "/api/restart/last": get_json(_get_restart_last),
        "/api/session/performance": get_json(
            _session_perf_api.get_session_performance,
            services=svc.session_control_services,
            pass_qs=True),
        "/api/endpoint": _get_endpoint,
        "/api/backend/lifetime": _get_backend_lifetime,
        "/api/session/events": _get_session_events,
        "/api/session/goal": get_json(
            _sc_api.get_session_goal, services=svc.session_control_services,
            qs_arg="session_id", empty_as_none=True),
        "/api/session/drafts": get_json(_seal_api.get_session_drafts),
        "/api/session/cache": get_json(_cache_api.get_session_cache, services=svc.session_control_services, qs_arg="session_id"),
        "/api/session/advice": get_json(
            _advice_api.get_advice, services=svc.session_control_services,
            qs_arg="session_id", empty_as_none=True),
        "/api/session/loop": get_json(
            _sc_api.get_session_loop, services=svc.session_control_services),
        "/api/refine/history": get_json(
            _skills_api.get_refine_history, services=svc.skills_services),
        "/api/session/context_at": _get_session_context_at,
        "/api/session/swarm-results": get_json(
            _sc_api.get_session_swarm_results,
            services=svc.session_control_services),
        "/api/session/queue": get_json(
            _sc_api.get_session_queue, services=svc.session_control_services,
            qs_arg="session_id", empty_as_none=True),
        "/api/checkpoints": get_json(
            _ckpt_api.get_checkpoints, services=svc.checkpoint_services),
        "/api/checkpoints/diff": get_json(
            _ckpt_api.get_checkpoints_diff, services=svc.checkpoint_services,
            qs_arg="id", empty_as_none=True),
        "/api/checkpoints/hunks": get_json(
            _ckpt_api.get_checkpoints_hunks, services=svc.checkpoint_services),
        "/api/mcp": get_json(_mcp_api.get_mcp, services=svc.mcp_services),
        "/api/mcp/catalog": get_json(_mcp_api.get_mcp_catalog),
        "/api/plugins": get_json(
            _plugins_api.get_plugins, services=svc.plugin_services),
        "/api/browser/relay": get_json(_browser_api.get_browser_relay),
        "/api/environment/readiness": get_json(
            _env_api.get_environment_readiness,
            services=svc.environment_services,
            qs_arg="refresh",
        ),
        "/api/commands": get_json(
            _cmd_api.get_commands, services=svc.commands_services, qs_arg="repo"),
        "/api/skills": get_json(
            _skills_api.get_skills, services=svc.skills_services),
        "/api/skills/versions": get_json(
            _skills_api.get_skill_versions, services=svc.skills_services,
            qs_arg="slug"),
        "/api/rules": get_json(
            _skills_api.get_rules, services=svc.skills_services),
        "/api/memory": get_json(
            _skills_api.get_memory, services=svc.skills_services),
        "/api/memory/graph": get_json(
            _skills_api.get_memory_graph, services=svc.skills_services,
            qs_arg="q"),
        "/api/file/read": get_json(
            _files_api.get_file_read, services=svc.file_services, qs_arg="path",
            empty_as_none=True),
        "/api/spill/read": get_json(
            _files_api.get_spill_read, services=svc.file_services, qs_arg="uri",
            empty_as_none=True),
        "/api/file/resolve": get_json(
            _files_api.get_file_resolve, services=svc.file_services, qs_arg="path",
            empty_as_none=True),
        "/api/file/raw": _get_file_raw,
        "/api/image": _get_image,
        "/api/workspace/files": get_json(
            _files_api.get_workspace_files, services=svc.file_services),
        "/api/workspace/symbols": get_json(
            _ws_api.get_workspace_symbols, services=svc.workspace_services,
            qs_arg="q"),
        "/api/workspace": get_json(
            _ws_api.get_workspace, services=svc.workspace_services),
        "/api/models/catalog": _get_models_catalog,
        "/api/local-models": get_json(
            _local_models_api.get_local_models, services=svc.local_model_services),
        "/api/local-models/events": _get_local_model_events,
        "/api/codegraph": get_json(
            _cg_api.get_codegraph, services=svc.codegraph_services),
        "/api/config": lambda handler, u, qs: handler._get_config(qs.get("session_id", [None])[0]),
        "/api/diagnostics": get_json(
            _doctor_api.get_diagnostics, services=svc.doctor_services),
        "/api/diagnostics/resources": get_json(
            _resources_api.get_resources, services=svc.resource_services),
        "/api/diagnostics/bundle": get_json(
            _doctor_api.get_diagnostics_bundle,
            services=svc.doctor_services,
            qs_arg="sessions",
            empty_as_none=True,
        ),
        # Cheap alias — preferred path is /api/diagnostics/bundle.
        "/api/diag/bundle": get_json(
            _doctor_api.get_diagnostics_bundle,
            services=svc.doctor_services,
            qs_arg="sessions",
            empty_as_none=True,
        ),
        "/api/wiki/config": get_json(_wiki_api.get_wiki_config_payload),
        "/api/bedrock": get_json(_plat_api.get_bedrock),
        "/api/accounts": get_json(_auth_api.get_accounts),
        "/api/auth/pools": _get_auth_pools,
        "/api/wiki/graph": get_json(
            _wiki_api.get_wiki_graph, services=svc.wiki_services),
        "/api/wiki/status": get_json(
            _wiki_api.get_wiki_status, services=svc.wiki_services),
        "/api/settings": get_json(
            _settings_api.get_settings, services=svc.settings_services),
        "/api/reviews": get_json(
            _rev_api.get_reviews, services=svc.review_services),
        "/api/platform": get_json(
            _plat_api.get_platform, services=svc.platform_services),
        "/api/jobs": _get_jobs,
        "/api/dashboard": get_json(
            _dashboard_api.get_dashboard, services=svc.job_services,
            pass_qs=True, keep_blank_values=True),
        "/api/jobs/evidence": get_json(
            _job_evidence_api.get_job_evidence, services=svc.job_services, pass_qs=True),
        "/api/jobs/events": get_json(
            _jobs_api.get_job_events, services=svc.job_services, pass_qs=True),
        "/api/voice/status": get_json(_voice_api.get_voice_status),
        "/api/usage": get_json(
            _usage_api.get_usage, services=svc.usage_services, qs_arg="repo"),
        "/api/economics": get_json(
            _econ_api.get_economics, services=svc.economics_services, pass_qs=True),
        "/api/jobs/artifacts/v1": get_json(
            _jobs_api.get_scoped_artifacts, services=svc.job_services, pass_qs=True),
        "/api/artifacts": get_json(
            _jobs_api.get_artifacts, services=svc.job_services, qs_arg="job_id",
            empty_as_none=True),
        "/api/swarm/cancellation-receipt": get_json(
            _jobs_api.get_cancellation_receipt, services=svc.job_services, pass_qs=True, keep_blank_values=True),
        "/api/swarm/live": _get_swarm_live,
        "/api/providers": get_json(_prov_api.get_providers),
        "/api/seal/status": get_json(
            _seal_api.get_seal_status, services=svc.seal_services),
        "/api/secrets/presence": get_json(
            _secrets_api.get_secrets_presence,
            services=svc.command_approval_services, pass_qs=True),
        "/api/registry": _get_registry,
        "/api/roles": get_json(
            _reg_api.get_roles, services=svc.registry_services),
        "/api/registry/recommend": get_json(_reg_api.get_registry_recommend),
        "/api/run": _get_run,
        "/api/chat": _get_chat,
        "/api/chat/events": _get_chat_events,
        "/api/terminal/stream": _get_terminal_stream,
        "/api/processes": get_json(_proc_api.get_processes, qs_arg="session_id"),
        "/api/processes/output": get_json(
            _proc_api.get_process_output, qs_args=("job_id", "since")),
        "/api/pilot": _get_pilot,
        "/api/context/usage": get_json(
            lambda session_id, usage: _usage_api.get_context_usage(usage, session_id),
            services=svc.usage_services, qs_arg="session_id"),
        "/api/workspaces": get_json(
            _ws_api.get_workspaces, services=svc.workspace_services, pass_qs=True),
        "/api/worktrees": get_json(
            lambda qs, services: _wt_api.get_worktrees(services, qs.get("repo", [""])[0]),
            services=svc.worktree_services, pass_qs=True),
        "/api/hooks": get_json(_hooks_api.get_hooks),
        "/api/schedules": get_json(_sched_api.get_schedules),
        "/api/schedules/history": get_json(
            _sched_api.get_schedules_history, qs_args=("id", "limit"),
            empty_as_none=True),
        "/api/sessions/transcript": get_json(
            _sessions_api.get_sessions_transcript, services=svc.session_services,
            pass_qs=True),
        "/api/sessions/export": _get_sessions_export,
        "/api/sessions": get_json(
            _sessions_api.get_sessions_list, services=svc.session_services,
            pass_qs=True),
        "/api/sessions/bank": get_json(
            _sessions_api.get_sessions_bank, services=svc.session_services,
            pass_qs=True),
        "/api/sessions/search": get_json(
            _sessions_api.get_sessions_search, services=svc.session_services,
            pass_qs=True),
        "/api/archive/status": get_json(
            _archive_api.get_archive_status, services=svc.chat_archive_services,
            pass_qs=True),
        "/api/archive/search": get_json(
            _archive_api.get_archive_search, services=svc.chat_archive_services,
            pass_qs=True),
        "/api/archive/read": get_json(
            _archive_api.get_archive_read, services=svc.chat_archive_services,
            pass_qs=True),
        "/api/sessions/runners": get_json(
            _sessions_api.get_sessions_runners, services=svc.session_services),
        "/api/auto": _get_auto,
        "/api/collab/presence": get_json(
            _collab_presence_api.get_presence, pass_qs=True),
        "/api/metaharness/status": get_json(_mh_api.get_metaharness_status),
    }
