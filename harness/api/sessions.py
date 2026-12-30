"""Session HTTP route bodies and helpers (peeled from ``harness.server``).

Pure-ish functions take a :class:`SessionServices` (or explicit kwargs) so this
module never imports ``harness.server`` at module top level. ``server.py``
builds services from its module globals and re-exports the historical names
(``_handle_session_delete``, ``_stash_put``, …) for tests and callers.
"""

from __future__ import annotations

import json
import copy
import hashlib
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass
from contextlib import nullcontext, ExitStack
from ..pilot_replacement import replacement_gate
from typing import Any, Callable, Optional
from ..prompt_queue import ORIGINAL_TEXT_UNSET
from ..diag import note as _diag_default
from ..sessions import (
    attach_session_previews,
    load_transcript,
    session_stored_root,
    session_belongs_to_workspace,
)
from ..seal import SealLocked
from ..text_clean import finite_json
from .workspace import _git_branch
from ..session_runners import LeaseExhaustedError
from .codegraph_index import codegraph_indexed
from .sse import sse_ring_position


# ---------------------------------------------------------------------------
# Chat stash (self-contained; historically lived beside session routes)
# ---------------------------------------------------------------------------

_CHAT_STASH: dict[str, dict] = {}
_CHAT_STASH_MAX = 32


def stash_put(message: str, images=None, *, documents=None, retry_key=None,
              input_id=None, handoff_token=None, session_id=None, original_text=ORIGINAL_TEXT_UNSET) -> str:
    if original_text is not ORIGINAL_TEXT_UNSET and not isinstance(original_text, str):
        raise ValueError('Original text must be a string.')
    mid = secrets.token_hex(8)
    payload = {"message": message, "images": images or []}
    for key, value in (("documents", documents), ("retry_key", retry_key),
                       ("input_id", input_id), ("handoff_token", handoff_token),
                       ("session_id", session_id)):
        if value is not None:
            payload[key] = value
    if original_text is not ORIGINAL_TEXT_UNSET:
        payload['original_text'] = original_text
    _CHAT_STASH[mid] = copy.deepcopy(payload)
    # Evict oldest entries beyond the cap (insertion order == age in a dict).
    while len(_CHAT_STASH) > _CHAT_STASH_MAX:
        try:
            _CHAT_STASH.pop(next(iter(_CHAT_STASH)))
        except StopIteration:
            break
    return mid


def stash_pop(mid: str):
    """Consume one complete submission, or return None if unknown/expired."""
    return _CHAT_STASH.pop(mid, None)


# ---------------------------------------------------------------------------
# Dependency bundle
# ---------------------------------------------------------------------------

@dataclass
class SessionServices:
    """Explicit deps for session HTTP handlers (injected by ``server.py``)."""

    sessions: Any
    runners: Any
    cfg: Any
    get_pilot: Callable[[], Any]
    sessions_state_dir: Callable[[], str]
    save_active_transcript: Callable[[], None]
    attach_view: Callable[..., Any]
    sync_pilot_session_id: Callable[[], None]
    diag: Callable[..., None]
    is_app_install_root: Callable[[str], bool]
    ensure_home_workspace: Callable[[], str]
    prepare_home_workspace: Callable[[], str]
    home_workspace_path: Callable[[], str]
    note_boot_repo: Callable[[str], None]
    record_recent_workspace: Callable[..., Any]
    puppetmaster_available: Callable[[], bool]
    index_codegraph_bg: Callable[[str], None]
    maybe_refresh_codegraph: Callable[[str], None]
    get_codegraph_status: Callable[[str], str]
    lease_exhausted_body: Callable[..., dict]
    attach_view_transcript_payload: Callable[[Any, str], dict]
    parse_bool: Callable[[Any], bool]
    # (status,) leaves reason untouched; (status, reason) sets both (reason may be None).
    set_codegraph_status: Callable[..., None]
    clear_active_pilot: Callable[[], None]
    pilot_swap_lock: Any = None


# ---------------------------------------------------------------------------
# Module helpers (re-exported from server under historical names)
# ---------------------------------------------------------------------------

_ORPHAN_MIN_AGE_S = 3600.0


def sweep_orphan_session_files(state_dir: str, known_ids, *, now: Optional[float] = None,
                               min_age_s: float = _ORPHAN_MIN_AGE_S) -> int:
    """Remove prompt queues and input originals left by deleted sessions.

    Delete keeps them because the retired runner may still read them; at boot no
    runner exists. Only IDs absent from the store and untouched for ``min_age_s``
    go, so a backend sharing this state dir cannot lose a session it just made.
    """
    import shutil
    import hashlib
    now = time.time() if now is None else now
    known = set(known_ids)
    known_hashes = {hashlib.sha256(s.encode('utf-8')).hexdigest() for s in known}
    root = os.path.realpath(state_dir)
    groups: dict[str, list[str]] = {}
    queues = os.path.join(root, 'prompt_queues')
    for name in (os.listdir(queues) if os.path.isdir(queues) else ()):
        stem = name.split('.', 1)[0]
        if len(stem) == 64 and stem not in known_hashes:
            groups.setdefault('q:' + stem, []).append(os.path.join(queues, name))
    advice = os.path.join(root, 'session_advice')
    for name in (os.listdir(advice) if os.path.isdir(advice) else ()):
        stem = name.split('.', 1)[0]
        if len(stem) == 64 and stem not in known_hashes:
            groups.setdefault('a:' + stem, []).append(os.path.join(advice, name))
    trans = os.path.join(root, 'transcripts')
    for name in (os.listdir(trans) if os.path.isdir(trans) else ()):
        for suffix in ('.inputs.json.lock', '.inputs.json', '.input-originals'):
            if name.endswith(suffix):
                sid = name[:-len(suffix)]
                if sid and sid not in known:
                    groups.setdefault('i:' + sid, []).append(os.path.join(trans, name))
                break
    removed = 0
    for paths in groups.values():
        try:
            if max(os.stat(p).st_mtime for p in paths) > now - min_age_s:
                continue
        except OSError:
            continue
        for p in paths:
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p)
                else:
                    os.remove(p)
                removed += 1
            except OSError:
                pass
    return removed


def remove_compacted_text(state_dir: str, sid: str, diag: Callable[..., None] = _diag_default) -> None:
    """Drop what compaction kept of a deleted session, outside its archive."""
    try:
        from ..compaction_vault import remove_session_from_vault
        remove_session_from_vault(state_dir, sid)
    except Exception as e:
        diag("server.session_delete_vault", e, msg=f"sid={sid}")
    try:
        from ..history_compaction_journal import forget_session_text
        forget_session_text(state_dir, sid)
    except Exception as e:
        diag("server.session_delete_compaction_journal", e, msg=f"sid={sid}")


def sweep_orphan_compacted_text(state_dir: str, known_ids) -> int:
    """Remove the compacted text of sessions that an older version deleted.

    A session counts as deleted when the store does not know it and it has no
    transcript file. ``default`` is the id of a run with no session.
    """
    from ..compaction_archive import safe_session_id
    from ..compaction_vault import vault_session_ids
    from ..history_compaction_journal import sessions_with_text

    known = set(known_ids) | {"default"}
    removed = 0
    for sid in sorted({*vault_session_ids(state_dir), *sessions_with_text(state_dir)}):
        if sid in known or os.path.exists(os.path.join(state_dir, "transcripts", f"{safe_session_id(sid)}.json")):
            continue
        remove_compacted_text(state_dir, sid)
        removed += 1
    return removed


def remove_session_transcript(
    sid: str,
    *,
    state_dir: str,
    diag: Callable[..., None] = _diag_default,
) -> None:
    safe_sid = "".join(c for c in sid if c.isalnum() or c in ("-", "_"))
    if not safe_sid:
        return
    trans_dir = os.path.abspath(os.path.join(state_dir, "transcripts"))
    p = os.path.abspath(os.path.join(trans_dir, f"{safe_sid}.json"))
    if p.startswith(trans_dir) and os.path.exists(p):
        try:
            os.remove(p)
        except Exception as e:
            diag("server.session_delete_transcript", e, msg=f"sid={safe_sid}")
    try:
        from ..compaction_archive import remove_compaction_archive
        remove_compaction_archive(state_dir, safe_sid)
    except Exception as e:
        diag("server.session_delete_compaction_archive", e, msg=f"sid={safe_sid}")
    try:
        from ..session_fts import remove_session_from_index
        remove_session_from_index(state_dir, safe_sid)
    except Exception as e:
        diag("server.session_delete_fts", e, msg=f"sid={safe_sid}")
    remove_compacted_text(state_dir, safe_sid, diag)
    try:
        from ..local_jobs_store import local_jobs_store
        local_jobs_store(os.path.join(state_dir, "swarm_local_jobs.json")).drop_session(safe_sid)
    except Exception as e:
        diag("server.session_delete_local_jobs", e, msg=f"sid={safe_sid}")
    try:
        from ..stream_performance_store import remove_session_performance_receipts
        remove_session_performance_receipts(state_dir, safe_sid)
    except Exception as e:
        diag("server.session_delete_stream_performance", e, msg=f"sid={safe_sid}")
    # Second opinions hold a copy of the chat. AdviceStore names the file so.
    advice = os.path.join(state_dir, "session_advice", hashlib.sha256(sid.encode()).hexdigest() + ".sqlite")
    try:
        if os.path.exists(advice):
            os.remove(advice)
    except OSError as e:
        diag("server.session_delete_advice", e, msg=f"sid={safe_sid}")
    # Last: with the key gone, every sealed copy left anywhere (inputs, spills,
    # SQLite pages, backups) is unreadable. A late writer then fails closed.
    from .. import seal
    if seal.is_sealed(safe_sid):
        seal.erase_session(safe_sid)


def _drop_runner(sid: str, svc: SessionServices, diag_key: str) -> None:
    """Remove a deleted session's runner, stopping a turn still in flight.

    Retirement only blocks the next turn; without an interrupt a running turn
    keeps spending tokens and editing files with no session left to Stop it.
    """
    runner = svc.runners.get(sid)
    if runner is not None and svc.runners.status(sid) == "running":
        try:
            runner.interrupt()
        except Exception as e:
            svc.diag(f"{diag_key}_interrupt", e)
    # A batch starts its next command when one ends, so it stops first.
    from ..command_batches import cancel_session_batches
    try:
        cancel_session_batches(runner)
    except Exception as e:
        svc.diag(f"{diag_key}_batches", e)
    # A background command has no owner now, and no pane can stop it.
    from ..command_live import stop_session_commands
    try:
        stop_session_commands(sid)
    except Exception as e:
        svc.diag(f"{diag_key}_commands", e)
    try:
        svc.runners.drop(sid)
    except Exception as e:
        svc.diag(diag_key, e)


def handle_session_delete(sid: str, svc: SessionServices) -> tuple[int, dict]:
    if not sid:
        return 400, {"error": "missing session id"}
    with svc.pilot_swap_lock or nullcontext():
        runner = svc.runners.get(sid)
        with replacement_gate(runner) if runner is not None else nullcontext():
            if runner is not None and getattr(runner, '_input_admissions', 0):
                return 409, {'ok': False, 'code': 'input_admission_busy',
                             'error': 'Input admission is in progress; retry deleting the session.'}
            is_active = (svc.sessions.active == sid)
            new_active = svc.sessions.delete(sid)
            if runner is not None:
                runner._replacement_retired = True
            remove_session_transcript(sid, state_dir=svc.sessions_state_dir(), diag=svc.diag)
    from ..hooks import run_hooks
    run_hooks("sessionEnd", {"session_id": sid})
    _drop_runner(sid, svc, "server.session_delete_drop_runner")
    if is_active:
        svc.clear_active_pilot()
        if new_active:
            try:
                svc.attach_view(new_active)
            except LeaseExhaustedError as exc:
                return 409, {**svc.lease_exhausted_body(exc),
                             "deleted": sid, "active": new_active}
    return 200, {"ok": True, "active": new_active}


def _restore_active(prev_active: Optional[str], svc: SessionServices, diag_key: str) -> None:
    """Put the active session back after a refused attach. It can be none."""
    try:
        with svc.pilot_swap_lock or nullcontext():
            if prev_active:
                svc.sessions.switch(prev_active)
            else:
                svc.sessions.clear_active()
    except Exception as e:
        svc.diag(diag_key, e)


def _move_runner(runner: Any, row: Optional[dict], folder: str, svc: SessionServices) -> None:
    """Point the live runner of a moved session at its new folder. A child
    session stays in its own worktree."""
    from ..deferred_attach import is_deferred_placeholder
    from ..nested_sessions import run_repo

    if run_repo(row):
        return
    try:
        if is_deferred_placeholder(runner):
            # The build started with the old folder.
            runner = runner.ensure_ready(timeout=30.0)
        runner.config.repo = folder
        runner._checkpoint_store_for_repo()
    except Exception as e:
        svc.diag("server.session_relocate_runner", e)


def handle_session_relocate(body: dict, svc: SessionServices) -> tuple[int, dict]:
    """Move an existing session into a project workspace (no new blank session).

    Updates ``workspace_root``/``repo``, records the target in recents, opens
    the workspace as active, and keeps the same session id / transcript file.
    """
    from ..paths import opened_workspace_path

    target_repo = (body.get("workspace_root") or body.get("path") or body.get("repo") or "").strip()
    if not target_repo:
        return 400, {"ok": False, "error": "workspace_root is required"}
    # The model names a folder from the open project. The folder of the program is another one.
    target_repo = os.path.join(svc.cfg.repo or "", os.path.expanduser(target_repo))
    if not os.path.isdir(target_repo):
        return 400, {"ok": False, "error": f"path is not an existing directory: {target_repo}"}
    target_repo = opened_workspace_path(target_repo)
    if svc.is_app_install_root(target_repo):
        return 400, {"ok": False, "error": "refusing to relocate into the Marionette app checkout"}

    sid = (body.get("session_id") or body.get("session") or body.get("id") or "").strip()
    if not sid:
        sid = (svc.sessions.active or "").strip()
    if not sid:
        return 400, {"ok": False, "error": "no session_id and no active session"}

    title = body.get("title")
    svc.save_active_transcript()

    prev_active = svc.sessions.active
    prev_repo = svc.cfg.repo
    prev_env_repo = os.environ.get("HARNESS_REPO")

    branch = ""
    try:
        branch = _git_branch(target_repo)
    except Exception:
        pass

    with svc.pilot_swap_lock or nullcontext():
        metadata_transition = svc.runners.metadata_view.invalidate()
        before = next((row for row in svc.sessions.rows() if row["id"] == sid), None)
        relocated = svc.sessions.relocate(
            sid,
            target_repo,
            repo=target_repo,
            branch=branch,
            title=title if isinstance(title, str) else None,
            make_active=True,
        )
        if relocated and not branch:
            # relocate() keeps the old branch, which the new folder does not have.
            svc.sessions.stamp_session(sid, target_repo, "")
            relocated["branch"] = ""
    if not relocated:
        svc.runners.metadata_view.restore(metadata_transition)
        return 404, {"ok": False, "error": "unknown session"}

    svc.cfg.repo = target_repo
    os.environ["HARNESS_REPO"] = target_repo
    try:
        from ..swarm_adapter import ensure_repo_swarm_adapter
        ensure_repo_swarm_adapter(svc.cfg)
    except Exception as e:
        svc.diag("server.session_relocate_swarm_adapter", e)
    svc.note_boot_repo(target_repo)
    try:
        from ..cli_job_merge import ensure_workspace_project_store

        ensure_workspace_project_store(target_repo)
    except Exception as e:
        svc.diag("server.session_relocate_project_store", e)
    try:
        svc.record_recent_workspace(target_repo)
    except Exception as e:
        svc.diag("server.session_relocate_record_recent", e)

    has_codegraph = codegraph_indexed(target_repo)
    if not has_codegraph:
        if svc.puppetmaster_available():
            svc.set_codegraph_status("indexing", None)
        svc.index_codegraph_bg(target_repo)
    else:
        if svc.puppetmaster_available():
            svc.set_codegraph_status("ready")
            svc.maybe_refresh_codegraph(target_repo)
        else:
            svc.set_codegraph_status("unsupported")

    try:
        _move_runner(svc.attach_view(sid, view_repo=target_repo), before, target_repo, svc)
    except (LeaseExhaustedError, SealLocked) as e:
        svc.sessions.undo_relocate(before)
        _restore_active(prev_active, svc, "server.session_relocate_lease_rollback")
        if svc.cfg.repo != prev_repo:
            svc.cfg.repo = prev_repo
            if prev_env_repo is None:
                os.environ.pop("HARNESS_REPO", None)
            else:
                os.environ["HARNESS_REPO"] = prev_env_repo
        svc.runners.metadata_view.restore(metadata_transition)
        if isinstance(e, SealLocked):
            raise
        return 409, svc.lease_exhausted_body(e)

    return 200, {
        "ok": True,
        "session": relocated,
        "active": sid,
        "repo": target_repo,
        "workspace_root": target_repo,
        "codegraph": svc.get_codegraph_status(target_repo),
    }


# ---------------------------------------------------------------------------
# POST route bodies
# ---------------------------------------------------------------------------

def post_sessions_create(body: dict, svc: SessionServices) -> tuple[int, dict]:
    svc.save_active_transcript()
    # Snapshot so a lease-exhausted attach can roll back without leaving
    # the store pointed at an unattached session.
    prev_active = svc.sessions.active
    title = body.get("title") or "New session"
    repo = (svc.cfg.repo or "").strip()
    # No Open Folder: bind the session to the durable Home workspace so
    # it appears under Projects -> Home (never a rootless orphan).
    if not repo:
        repo = svc.ensure_home_workspace()
    branch = ""
    if repo and os.path.isdir(repo):
        try:
            branch = _git_branch(repo)
        except Exception:
            pass
    with svc.pilot_swap_lock or nullcontext():
        metadata_transition = svc.runners.metadata_view.invalidate()
        res = svc.sessions.create(title, repo=repo, branch=branch, workspace_root=repo)
    sid = res.get("id", "")
    if sid:
        try:
            # New session runner starts at zero meters (boot pill sums
            # carry + all live runners -- do not snapshot from active) and
            # empty history, so there is nothing to clear here: the global
            # pilot may already belong to another session by now.
            svc.attach_view(
                sid,
                load_transcript_on_create=False,
                defer_cold_build=True,
                view_repo=repo,
            )
        except LeaseExhaustedError as e:
            try:
                with svc.pilot_swap_lock or nullcontext():
                    svc.sessions.delete(sid)
            except Exception as roll_e:
                svc.diag("server.session_create_lease_delete", roll_e)
            if prev_active:
                try:
                    with svc.pilot_swap_lock or nullcontext():
                        svc.sessions.switch(prev_active)
                except Exception as roll_e:
                    svc.diag("server.session_create_lease_rollback", roll_e)
            svc.runners.metadata_view.restore(metadata_transition)
            return 409, svc.lease_exhausted_body(e)

    from ..hooks import run_hooks
    run_hooks("sessionStart", {"session_id": sid, "title": title})

    if sid:
        # The model of the new chat, so the composer shows it with the first
        # paint and not after a config read.
        try:
            prefs = svc.sessions.pilot_preferences(sid, seed_driver=svc.cfg.driver)
            res = {**res, "pilot_preferences": prefs}
        except Exception as e:
            svc.diag("server.session_create_pilot", e)
    return 200, res


def post_sessions_switch(body: dict, svc: SessionServices) -> tuple[int, dict]:
    # Multi-session: switching VIEW must not 409 just because the
    # outgoing (or another) runner is busy -- other sessions keep
    # executing under the lease. Only LeaseExhaustedError blocks.
    target_id = (body.get("id") or "").strip()
    svc.save_active_transcript()
    # Snapshot so a lease-exhausted attach can roll back active + repo.
    prev_active = svc.sessions.active
    prev_repo = svc.cfg.repo
    prev_env_repo = os.environ.get("HARNESS_REPO")
    with svc.pilot_swap_lock or nullcontext():
        metadata_transition = svc.runners.metadata_view.invalidate()
        res = svc.sessions.switch(target_id)
    if res.get("ok") and svc.sessions.active:
        target_sess = None
        for s in svc.sessions.list():
            if s.get("id") == svc.sessions.active:
                target_sess = s
                break
        target_repo = ""
        if target_sess:
            target_repo = (
                session_stored_root(target_sess)
                or (target_sess.get("repo") or "").strip()
            )

        view_repo = prev_repo or ""
        if target_repo and os.path.isdir(target_repo) and not svc.is_app_install_root(target_repo):
            view_repo = target_repo

        # Never let a stale app-checkout session yank the live workspace
        # back to ~/.marionette/marionette (or the running source tree).
        # Conversation view still switches; only the project root is kept.
        if (
            target_repo
            and os.path.isdir(target_repo)
            and target_repo != svc.cfg.repo
            and not svc.is_app_install_root(target_repo)
        ):
            svc.cfg.repo = target_repo
            os.environ["HARNESS_REPO"] = target_repo
            try:
                from ..context_switch_guard import note_switch
                note_switch("session", prev_repo or "", target_repo)
            except Exception as e:
                svc.diag("server.session_switch_note_guard", e)
            try:
                from ..swarm_adapter import ensure_repo_swarm_adapter
                ensure_repo_swarm_adapter(svc.cfg)
            except Exception as e:
                svc.diag("server.session_switch_swarm_adapter", e)
            svc.note_boot_repo(target_repo)
            try:
                from ..cli_job_merge import ensure_workspace_project_store

                ensure_workspace_project_store(target_repo)
            except Exception as e:
                svc.diag("server.session_switch_project_store", e)
            # Session-switch repoints must land in recents too, or the
            # dir only exists in the projects list while it is current
            # and vanishes the moment the workspace moves elsewhere.
            try:
                svc.record_recent_workspace(target_repo)
            except Exception as e:
                svc.diag("server.session_switch_record_recent", e)

            has_codegraph = codegraph_indexed(target_repo)
            if not has_codegraph:
                if svc.puppetmaster_available():
                    svc.set_codegraph_status("indexing", None)
                svc.index_codegraph_bg(target_repo)
            else:
                if svc.puppetmaster_available():
                    svc.set_codegraph_status("ready")
                    svc.maybe_refresh_codegraph(target_repo)
                else:
                    svc.set_codegraph_status("unsupported")

        try:
            from ..nested_sessions import run_repo
            svc.attach_view(target_id, defer_cold_build=True,
                            view_repo=run_repo(target_sess) or view_repo)
        except (LeaseExhaustedError, SealLocked) as e:
            _restore_active(prev_active, svc, "server.session_switch_lease_rollback")
            if svc.cfg.repo != prev_repo:
                svc.cfg.repo = prev_repo
                if prev_env_repo is None:
                    os.environ.pop("HARNESS_REPO", None)
                else:
                    os.environ["HARNESS_REPO"] = prev_env_repo
            svc.runners.metadata_view.restore(metadata_transition)
            if isinstance(e, SealLocked):
                raise
            return 409, svc.lease_exhausted_body(e)

        res["repo"] = svc.cfg.repo
        res["codegraph"] = (
            svc.get_codegraph_status(svc.cfg.repo) if svc.cfg.repo else "none"
        )
        # Runner status only. Do not embed the full transcript: LeftRail and
        # Conversation paint from warm cache + GET /api/sessions/transcript.
        # Serializing a long incoming history here blocked the click POST
        # (rail spinner) and the UI never read the payload.
        active_id = svc.sessions.active or ""
        res["state"] = svc.runners.status(active_id) if active_id else "missing"
        if active_id:
            from ..nested_sessions import deliver_when_ready
            deliver_when_ready(active_id, svc.runners.get)

    if not res.get("ok"):
        svc.runners.metadata_view.restore(metadata_transition)
    return 200, res


def post_sessions_delete(body: dict, svc: SessionServices) -> tuple[int, dict]:
    sid = body.get("session") or body.get("id") or ""
    return handle_session_delete(sid, svc)


def post_sessions_clear(svc: SessionServices) -> tuple[int, dict]:
    repo_root = svc.cfg.repo or ""
    state_dir = svc.sessions_state_dir()
    with svc.pilot_swap_lock or nullcontext(), ExitStack() as gates:
        candidates = [row['id'] for row in svc.sessions.rows()
                      if session_belongs_to_workspace(row, repo_root, state_dir)]
        runners = [svc.runners.get(sid) for sid in candidates]
        for runner in runners:
            if runner is not None:
                gates.enter_context(replacement_gate(runner))
                if getattr(runner, '_input_admissions', 0):
                    return 409, {'ok': False, 'code': 'input_admission_busy',
                                 'error': 'Input admission is in progress; retry clearing the workspace.'}
        prior_active = svc.sessions.active
        deleted_ids, new_active = svc.sessions.clear_for_workspace(repo_root, state_dir)
        for runner in runners:
            if runner is not None:
                runner._replacement_retired = True
    from ..hooks import run_hooks
    for sid in deleted_ids:
        run_hooks("sessionEnd", {"session_id": sid})
        remove_session_transcript(sid, state_dir=state_dir, diag=svc.diag)
        _drop_runner(sid, svc, "server.session_clear_drop_runner")
    if prior_active in deleted_ids:
        svc.clear_active_pilot()
        if new_active:
            try:
                svc.attach_view(new_active)
            except LeaseExhaustedError as exc:
                return 409, {**svc.lease_exhausted_body(exc),
                             "deleted": len(deleted_ids), "active": new_active}
    return 200, {
        "ok": True,
        "deleted": len(deleted_ids),
        "active": new_active,
    }


def post_sessions_archive(body: dict, svc: SessionServices) -> tuple[int, dict]:
    sid = body.get("session") or body.get("id") or ""
    if not sid:
        return 400, {"error": "missing session id"}
    archived = svc.parse_bool(body.get("archived"))
    from ..nested_sessions import supervisor
    sup = supervisor()
    if sup is not None and sup.svc.sessions is svc.sessions and sup.is_child(sid):
        # A child keeps the nested rules: no archive while it works, and its
        # worktree goes or comes back with it.
        result = sup.set_archived(sid, archived)
        return (200 if result.get("ok") else 409), result
    return archive_session_row(sid, archived, svc)


def archive_session_row(sid: str, archived: bool, svc: SessionServices) -> tuple[int, dict]:
    """Archive (vault ingest and prune) or unarchive (restore) one session row."""
    if not archived:
        try:
            from ..chat_archive import restore_pruned_transcript, _raw_transcript, _is_pruned_stub, _has_archived_transcript
            restored = restore_pruned_transcript(svc.sessions_state_dir(), sid)
            if not restored:
                try:
                    raw = _raw_transcript(svc.sessions_state_dir(), sid)
                except FileNotFoundError:
                    if _has_archived_transcript(svc.sessions_state_dir(), sid):
                        return 409, {"ok": False, "error": "Archive restore failed; session remains archived"}
                    raw = []
                if _is_pruned_stub(raw):
                    return 409, {"ok": False, "error": "Archive restore failed; session remains archived"}
        except Exception:
            return 409, {"ok": False, "error": "Archive restore failed; session remains archived"}
    svc.sessions.archive(sid, archived)
    if archived:
        try:
            from ..chat_archive import ingest_marionette_session
            row = next((s for s in svc.sessions.rows() if s.get("id") == sid), None) or {}
            ingest_marionette_session(
                svc.sessions_state_dir(),
                sid,
                title=str(row.get("title") or ""),
                workspace=str(row.get("workspace_root") or row.get("repo") or ""),
                updated_at=int(row.get("created") or 0),
                prune=True,
            )
        except Exception:
            pass
    return 200, {"ok": True}


def post_sessions_rename(body: dict, svc: SessionServices) -> tuple[int, dict]:
    sid = body.get("session") or body.get("id") or ""
    title = body.get("title") or ""
    if not sid:
        return 400, {"error": "missing session id"}
    cleaned = (title or "").strip()
    if not cleaned:
        return 400, {"error": "missing title"}
    ok = svc.sessions.rename(sid, cleaned)
    if not ok:
        return 404, {"error": "session not found"}
    return 200, {"ok": True}


# ---------------------------------------------------------------------------
# GET route bodies
# ---------------------------------------------------------------------------

def get_sessions_list(qs: dict, svc: SessionServices) -> tuple[int, Any]:
    # Optional ?repo=<path> lists sessions for that root WITHOUT switching
    # the active workspace (LeftRail prefetches every project row).
    # ?all=1 (or /api/sessions/bank) returns the cross-workspace bank.
    all_flag = (qs.get("all", [""])[0] or "").strip().lower()
    want_all = all_flag in ("1", "true", "yes", "on")
    if want_all:
        query = (qs.get("q", [""])[0] or qs.get("query", [""])[0] or "").strip()
        try:
            limit = int((qs.get("limit", ["50"])[0] or "50"))
        except ValueError:
            limit = 50
        archived_flag = (qs.get("archived", [""])[0] or "").strip().lower()
        return 200, svc.sessions.list_bank(
            query=query,
            limit=limit,
            state_dir=svc.sessions_state_dir(),
            archived_only=archived_flag in ("1", "true", "yes", "on"),
        )
    repo_override = (qs.get("repo", [""])[0] or "").strip()
    root = repo_override or (svc.cfg.repo or "")
    if not repo_override and not root:
        # No Open Folder: sidebar lists Home-bound sessions, not everything.
        # Prepare the bind root for listing but do not re-record Home in recents.
        try:
            root = svc.prepare_home_workspace()
        except Exception:
            try:
                root = svc.home_workspace_path()
            except Exception:
                root = ""
    from ..nested_sessions import with_live_status
    return 200, with_live_status(svc.sessions.list(
        workspace_root=root,
        state_dir=svc.sessions_state_dir(),
    ))


def get_sessions_bank(qs: dict, svc: SessionServices) -> tuple[int, Any]:
    query = (qs.get("q", [""])[0] or qs.get("query", [""])[0] or "").strip()
    try:
        limit = int((qs.get("limit", ["50"])[0] or "50"))
    except ValueError:
        limit = 50
    return 200, svc.sessions.list_bank(
        query=query,
        limit=limit,
        state_dir=svc.sessions_state_dir(),
    )


def get_sessions_search(qs: dict, svc: SessionServices) -> tuple[int, Any]:
    query = (qs.get("q", [""])[0] or qs.get("query", [""])[0] or "").strip()
    try:
        limit = int((qs.get("limit", ["20"])[0] or "20"))
    except ValueError:
        limit = 20
    from ..session_fts import _fold, search_sessions
    state_dir = svc.sessions_state_dir()
    hits = search_sessions(state_dir, query, limit=limit)
    folded = _fold(query)
    # The bank of the client is cut at a limit, so each hit names its own session.
    known = {row["id"]: row for row in svc.sessions.list(include_preview=False)} if query else {}
    # The index has no titles. Title matches have their own limit: common words fill the first one.
    found = {h["session_id"] for h in hits}
    titled = [
        row for row in known.values()
        if row["id"] not in found and folded in _fold(str(row.get("title") or ""))
    ]
    attach_session_previews(titled, state_dir)  # sets the time of the last use
    titled.sort(key=lambda s: float(s.get("updated") or s.get("created") or 0), reverse=True)
    hits += [
        {"session_id": row["id"], "snippet": "", "rank": 0.0, "match_kind": "title"}
        for row in titled[:max(1, min(limit, 100))]
    ]
    rows = [known[h["session_id"]] for h in hits if h["session_id"] in known]
    attach_session_previews(rows, state_dir)
    return 200, [{**h, "session": known.get(h["session_id"])} for h in hits]


def get_sessions_transcript(qs: dict, svc: SessionServices) -> tuple[int, dict]:
    sid = qs.get("session", [None])[0] or svc.sessions.active or ""
    # Prefer the live runner's in-memory transcript when present so a
    # mid-turn detached UI poll sees cards as they land (not a stale
    # disk snapshot). Fall back to disk for evicted / never-attached ids.
    data = None
    # Ring position before the export. The send loop writes a display row
    # before the frame reaches the ring, so the live display holds the turn
    # up to every terminal frame at or before this cursor. The client then
    # does not replay those frames over the loaded rows. A disk transcript
    # can lag the ring, so it gets no position.
    ring = None
    try:
        live = svc.runners.get(sid) if sid else None
        if live is not None and hasattr(live, "export_transcript_data"):
            ring = sse_ring_position(sid)
            data = live.export_transcript_data()
    except Exception as e:
        svc.diag("server.transcript_live_export", e)
        data = None
    if data is None:
        ring = None
        data = load_transcript(svc.cfg.state_dir or tempfile.gettempdir(), sid)
        if not data and sid:
            # A pruned archived session shows its vault copy. A hover
            # prefetch must not restore files, so this read stays read only.
            from ..chat_archive import pruned_transcript_view
            data = pruned_transcript_view(svc.cfg.state_dir or tempfile.gettempdir(), sid) or data
    if isinstance(data, dict):
        history_list = data.get("history", [])
        display_list = data.get("display", [])
        job_ids_list = data.get("job_ids", [])
    else:
        history_list = data
        display_list = []
        job_ids_list = []
    # The renderer builds rows from display and reads history only for legacy
    # transcripts without one; sending both doubled what every switch,
    # preload and settle serialized, downloaded and parsed.
    body = {
        "history": [] if display_list else history_list,
        "display": display_list,
        "job_ids": job_ids_list,
    }
    if ring is not None:
        body["ring"] = ring
    if sid:
        # The composer keeps a draft out of browser storage for a sealed session.
        from .. import seal
        body["sealed"] = seal.is_sealed(sid)
    return 200, body


@dataclass
class SessionExportAttachment:
    content_type: str
    filename: str
    data: bytes


def _sanitize_export_filename_part(value):
    cleaned = re.sub(r"[^a-zA-Z0-9\-_]", "_", value or "")
    cleaned = re.sub(r"_+", "_", cleaned).strip("_-")
    return cleaned or "session"


def session_export_filename(title, sid, ext):
    """Hermes-style `{title}-{id}.{ext}` so the file itself carries the transcript ID."""
    id_part = _sanitize_export_filename_part(sid or "session")
    title_part = _sanitize_export_filename_part(title or id_part)
    if title_part.lower() == id_part.lower():
        return "%s.%s" % (id_part, ext)
    return "%s-%s.%s" % (title_part, id_part, ext)


def session_transcript_relpath(sid):
    safe_sid = "".join(c for c in (sid or "") if c.isalnum() or c in ("-", "_"))
    return "transcripts/%s.json" % (safe_sid or "session")


def format_session_export_markdown(payload):
    import datetime

    sid = payload.get("transcript_id") or payload.get("session_id") or ""
    title = payload.get("title") or "Unknown Session"
    relpath = payload.get("transcript_relpath") or session_transcript_relpath(sid)
    created = payload.get("created")
    exported_at = payload.get("exported_at")
    created_str = (
        datetime.datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M:%S")
        if created
        else "Unknown"
    )
    exported_str = (
        datetime.datetime.fromtimestamp(exported_at).strftime("%Y-%m-%d %H:%M:%S")
        if exported_at
        else "Unknown"
    )
    md_lines = [
        "# %s" % title,
        "",
        "**Transcript ID:** %s  " % sid,
        "**Session ID:** %s  " % sid,
        "**On disk:** `%s`  " % relpath,
        "**Created:** %s  " % created_str,
        "**Exported:** %s" % exported_str,
        "",
    ]
    for msg in payload.get("messages") or []:
        role = (msg.get("role") or "").capitalize()
        content = msg.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content)
        md_lines.extend(["## %s" % role, "", content, ""])
    return "\n".join(md_lines)


def _export_messages(data: Any) -> list:
    """Every visible turn: ``display`` keeps the full record, while ``history``
    is the model context and after compaction holds only the residual."""
    if not isinstance(data, dict):
        return list(data or [])
    display = [
        {"role": row.get("role"), "content": row.get("text", "")}
        for row in data.get("display") or []
        if isinstance(row, dict)
        and row.get("type", "message") == "message"
        and row.get("role") in ("user", "assistant")
    ]
    return display or list(data.get("history") or [])


def get_sessions_export(qs: dict, svc: SessionServices) -> Optional[SessionExportAttachment]:
    """Build the export, or None when the session does not exist."""
    sid = qs.get("session", [None])[0] or svc.sessions.active or ""
    fmt = qs.get("format", ["json"])[0]

    meta = next((s for s in svc.sessions._sessions if s["id"] == sid), None)
    if meta is None:
        return None
    data = None
    try:
        live = svc.runners.get(sid)
        if live is not None and hasattr(live, "export_transcript_data"):
            data = live.export_transcript_data()
    except Exception as e:
        svc.diag("server.session_export_live", e)
    if data is None:
        data = load_transcript(svc.cfg.state_dir or tempfile.gettempdir(), sid)
    history = _export_messages(data)

    title = meta.get("title", "Unknown Session") if meta else "Unknown Session"
    created = meta.get("created") if meta else None
    export_data = {
        "transcript_id": sid,
        "session_id": sid,
        "transcript_relpath": session_transcript_relpath(sid),
        "title": title or "Unknown Session",
        "created": created,
        "exported_at": time.time(),
        "messages": history,
    }

    if fmt == "md":
        body = format_session_export_markdown(export_data)
        return SessionExportAttachment(
            content_type="text/markdown",
            filename=session_export_filename(title, sid, "md"),
            data=body.encode("utf-8"),
        )

    body = finite_json(json.dumps(export_data, indent=2))
    return SessionExportAttachment(
        content_type="application/json",
        filename=session_export_filename(title, sid, "json"),
        data=body.encode("utf-8"),
    )


def write_sessions_export(handler: Any, qs: dict, svc: SessionServices) -> None:
    """Write the export attachment onto a BaseHTTPRequestHandler-like object."""
    att = get_sessions_export(qs, svc)
    if att is None:
        body = json.dumps({"error": "session not found"}).encode("utf-8")
        handler.send_response(404)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler._cors()
        handler.end_headers()
        handler.wfile.write(body)
        return
    handler.send_response(200)
    handler.send_header("Content-Type", att.content_type)
    handler.send_header("Content-Length", str(len(att.data)))
    handler.send_header(
        "Content-Disposition", f'attachment; filename="{att.filename}"'
    )
    handler._cors()
    handler.end_headers()
    handler.wfile.write(att.data)


def get_sessions_runners(svc: SessionServices) -> tuple[int, dict]:
    """GET /api/sessions/runners — daemon-owned pilot session tree."""
    statuses = svc.runners.statuses()
    titles = {s.get("id", ""): s.get("title", "") for s in svc.sessions.list()}
    rows = []
    for sid in svc.runners.ids():
        rows.append(
            {
                "session_id": sid,
                "status": statuses.get(sid, "missing"),
                "title": titles.get(sid, ""),
                "active_view": sid == svc.runners.active_view_id,
            }
        )
    return 200, {
        "ok": True,
        "active_view_id": svc.runners.active_view_id,
        "runners": rows,
    }


def post_sessions_attach(body: dict, svc: SessionServices) -> tuple[int, dict]:
    """POST /api/sessions/attach — attach UI view to a live daemon runner."""
    target_id = (body.get("id") or body.get("session_id") or "").strip()
    if not target_id:
        return 400, {"ok": False, "error": "session id required"}
    target = next((row for row in svc.sessions.rows() if row.get("id") == target_id), {})
    from ..nested_sessions import run_repo
    stored_root = session_stored_root(target)
    if not os.path.isdir(stored_root):
        stored_root = ""
    view_repo = run_repo(target) or stored_root or svc.cfg.repo or ""
    svc.save_active_transcript()
    previous_active = svc.sessions.active
    with svc.pilot_swap_lock or nullcontext():
        metadata_transition = svc.runners.metadata_view.invalidate()
        res = svc.sessions.switch(target_id)
    if not res.get("ok"):
        svc.runners.metadata_view.restore(metadata_transition)
        return 404, res
    try:
        svc.attach_view(target_id, defer_cold_build=True, view_repo=view_repo)
    except (LeaseExhaustedError, SealLocked) as exc:
        if previous_active:
            with svc.pilot_swap_lock or nullcontext():
                svc.sessions.switch(previous_active)
        else:
            with svc.pilot_swap_lock or nullcontext(), svc.sessions._lock:
                svc.sessions._active = None
                svc.sessions._save(immediate=True)
        svc.runners.metadata_view.restore(metadata_transition)
        if isinstance(exc, SealLocked):
            raise
        return 409, svc.lease_exhausted_body(exc)
    transcript = svc.attach_view_transcript_payload(svc.get_pilot(), target_id)
    return 200, {
        "ok": True,
        "id": target_id,
        "active": target_id,
        "runners": svc.runners.statuses(),
        "active_view_id": svc.runners.active_view_id,
        **transcript,
    }


def post_session_fork(body: dict, svc: SessionServices) -> tuple[int, dict]:
    """Preview or fork an explicit persisted source; never snapshot live state."""
    from ..sessions import ForkConflict

    session_id = body.get("session_id", body.get("id"))
    if not isinstance(session_id, str) or not session_id.strip():
        return 404, {"ok": False, "error": "unknown session"}
    state_dir = svc.sessions_state_dir()
    if body.get("preview") is True:
        preview = svc.sessions.fork_preview(session_id, state_dir)
        if preview is None:
            return 404, {"ok": False, "error": "unknown session"}
        return 200, {"ok": True, **preview}
    event_id = body.get("event_id", body.get("at_event_id"))
    if type(event_id) is not int or event_id < 1:
        return 400, {"ok": False, "error": "bad event_id"}
    revision = body.get("revision")
    request_id = body.get("request_id")
    if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision)):
        return 400, {"ok": False, "error": "bad revision"}
    if request_id is not None and (not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id) or revision is None):
        return 400, {"ok": False, "error": "request_id requires a revision and at most 80 identifier characters"}
    try:
        child = svc.sessions.fork_at(session_id, event_id, state_dir,
                                     revision=revision, request_id=request_id)
    except ForkConflict as exc:
        return 409, {"ok": False, "error": str(exc)}
    except ValueError:
        return 400, {"ok": False, "error": "bad event_id"}
    except OSError:
        return 500, {"ok": False, "error": "Could not persist fork transcript"}
    if child is None:
        return 404, {"ok": False, "error": "unknown session"}
    return 200, {"ok": True, **child}


def post_sessions_detach(body: dict, svc: SessionServices) -> tuple[int, dict]:
    """POST /api/sessions/detach — UI detach must not cancel an in-flight turn."""
    sid = (body.get("id") or body.get("session_id") or svc.sessions.active or "").strip()
    if not sid:
        return 400, {"ok": False, "error": "session id required"}
    svc.save_active_transcript()
    detached = svc.runners.detach_view(sid)
    return 200, {
        "ok": True,
        "detached": sid,
        "was_active_view": detached,
        "runners": svc.runners.statuses(),
        "active_view_id": svc.runners.active_view_id,
    }
