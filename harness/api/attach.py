"""Attach / rebuild helpers peeled from ``harness.server``.

View attach, deferred cold-build readiness, and active-runner rebuild take an
:class:`AttachServices` so this module never imports ``harness.server`` at
top level. ``server.py`` builds services from its module globals and keeps
thin ``_attach_view`` / ``_ensure_active_pilot_ready`` / … wrappers so tests
and callers keep importing historical names.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from contextlib import nullcontext
from typing import Any, Callable, Optional

from ..deferred_attach import (
    DeferredPilotPlaceholder,
    defer_cold_attach_enabled,
    is_deferred_placeholder,
    normalize_transcript_payload,
    schedule_deferred_build,
)
from ..repo_env import sync_harness_repo_from_cfg
from ..session import Session
from ..conversation import ConversationalSession
from ..sessions import load_runner_transcript, load_transcript


@dataclass
class AttachServices:
    """Explicit deps for attach/rebuild helpers (injected by ``server.py``)."""

    get_pilot: Callable[[], Any]
    set_pilot: Callable[[Any], None]
    get_session: Callable[[], Any]
    set_session: Callable[[Any], None]
    cfg: Any
    runners: Any
    sessions: Any
    pilot_swap_lock: Any
    bind_pilot_services: Callable[[Any], None]
    build_conversational_pilot: Callable[..., Any]
    sync_pilot_session_id: Callable[[], None]
    sessions_state_dir: Callable[[], str]
    diag: Callable[..., None]
    apply_model_context_window: Callable[[], None]
    freeze_pilot_meters_into_boot_carry: Callable[[Any], None]
    runner_config_snapshot: Callable[[], Any]
    lock_already_held: bool = False


def _pilot_lock(svc: AttachServices):
    return nullcontext() if getattr(svc, "lock_already_held", False) else svc.pilot_swap_lock


def fork_runner_config(session_id: str, rows: list, state_dir: str, config: Any) -> Any:
    """``config`` with the own state folder of a forked session."""
    if any(row.get("id") == session_id and row.get("forked_from") for row in rows):
        runtime_dir = os.path.join(state_dir, "fork_runtimes", session_id)
        os.makedirs(runtime_dir, exist_ok=True)
        return replace(config, state_dir=runtime_dir)
    return config


def view_runner_config(svc: AttachServices, session_id: str) -> Any:
    """Config for a new runner of the active view, in the folder of that view.

    ``cfg.repo`` is the live workspace, which can be another folder. The old
    runner does not know the new folder after a move of an idle session.
    """
    from ..nested_sessions import run_repo

    config = svc.runner_config_snapshot()
    row = next((row for row in svc.sessions.rows() if row.get("id") == session_id), None)
    config.repo = run_repo(row) or svc.runners.metadata_view.capture().repo or config.repo
    return config


def attach_view(
    session_id: str,
    svc: AttachServices,
    *,
    factory=None,
    load_transcript_on_create: bool = True,
    defer_cold_build: Optional[bool] = None,
    view_repo: Optional[str] = None,
) -> Any:
    """Point the UI at ``session_id`` via the runner registry.

    Warm path (runner already exists): set_active_view + assign global ``_pilot``
    without calling the factory.

    Cold path: get_or_create under the lease. When ``defer_cold_build=True``
    and ``HARNESS_DEFER_COLD_ATTACH`` is not off, register an idle
    ``DeferredPilotPlaceholder`` with the disk transcript and schedule
    ``ConversationalSession`` construction off the response path (Hermes
    ``_schedule_agent_build``). Opt-in only -- default callers stay synchronous.
    Turn-start paths must call ``ensure_active_pilot_ready`` so chats never
    race a half-built pilot.

    Raises ``LeaseExhaustedError`` when a new runner is required but every
    lease slot holds a busy runner.
    """
    if not session_id:
        raise ValueError("session_id required to attach view")

    view_repo = (svc.cfg.repo or "") if view_repo is None else view_repo

    # --- Warm fast path: never rebuild; never interrupt other runners. ---
    existing = svc.runners.get(session_id)
    if existing is not None:
        # Failed deferred cold build sticks warm forever unless we drop it —
        # mark_failed clears defer_building but leaves the shell in the registry.
        if (
            is_deferred_placeholder(existing)
            and getattr(existing, "build_error", None) is not None
        ):
            svc.runners.drop(session_id, notify=False)
            existing = None
        else:
            with _pilot_lock(svc):
                if isinstance(existing, ConversationalSession):
                    existing.bind_prompt_queue(svc.sessions_state_dir(), session_id)
                svc.runners.set_active_view(session_id, repo=view_repo)
                svc.set_pilot(existing)
                try:
                    svc.get_session().state_dir = svc.get_pilot().state_dir
                except Exception:
                    pass
                svc.bind_pilot_services(svc.get_pilot())
                svc.sync_pilot_session_id()
                # S3: warm-reuse after relocate/workspace-open may leave ACP on
                # the previous root — retarget closes only when cwd differs.
                try:
                    release = getattr(svc.get_pilot(), "release_warm_acp", None)
                    if callable(release):
                        # The folder of the attached session, not the last live one.
                        release(reason="workspace", cwd=view_repo or getattr(svc.cfg, "repo", None))
                except Exception as e:
                    svc.diag("server.attach_warm_acp_workspace", e)
            # Re-assert live workspace after warm reuse — deferred builds for
            # other sessions must not leave HARNESS_REPO on a stale root.
            sync_harness_repo_from_cfg(svc.cfg)
            return svc.get_pilot()

    created = False
    # Opt-in only: callers that need Hermes-style cold attach pass
    # defer_cold_build=True (sessions/switch, create, workspace/open). Other
    # paths stay synchronous so rebuild/meter tests are not raced.
    want_defer = (
        factory is None
        and defer_cold_build is True
        and defer_cold_attach_enabled()
    )

    history: Any = []
    if load_transcript_on_create:
        history = load_runner_transcript(svc.sessions_state_dir(), session_id)

    if want_defer:
        config = svc.runner_config_snapshot()
        config.repo = view_repo
        config = fork_runner_config(session_id, svc.sessions.rows(), svc.sessions_state_dir(), config)
        placeholder = DeferredPilotPlaceholder(
            session_id=session_id,
            state_dir=config.state_dir,
            transcript=history,
            input_state_root=svc.sessions_state_dir(),
        )

        def _factory():
            return placeholder

        runner = svc.runners.get_or_create(session_id, _factory)
        with _pilot_lock(svc):
            svc.runners.set_active_view(session_id, repo=view_repo)
            svc.set_pilot(runner)
            try:
                svc.get_session().state_dir = svc.get_pilot().state_dir
            except Exception:
                pass
            svc.bind_pilot_services(svc.get_pilot())
            svc.sync_pilot_session_id()

        def _build():
            return svc.build_conversational_pilot(config=config)

        def _on_done(real: Any) -> None:
            try:
                svc.bind_pilot_services(real)
                # Session ownership must be set before hydrate so pending
                # command-approval restore can refuse foreign display rows.
                real.harness_session_id = session_id
                if isinstance(real, ConversationalSession):
                    real.bind_prompt_queue(svc.sessions_state_dir(), session_id)
                reload_goal = getattr(real, "reload_session_goal", None)
                if callable(reload_goal):
                    reload_goal()
                reload_todos = getattr(real, "reload_session_todos", None)
                if callable(reload_todos):
                    reload_todos()
            except Exception as e:
                svc.diag("server.deferred_pilot_hydrate", e)
                placeholder.mark_failed(e)
                return
            # Completion runs on the builder thread, not the attach caller.
            with svc.pilot_swap_lock:
                current = svc.runners.get(session_id)
                if current is not placeholder:
                    # View dropped or replaced while building — abandon swap.
                    # Nothing will own ``real``; free its warm ACP before
                    # handing it to waiters that only read its session id.
                    try:
                        release = getattr(real, "release_warm_acp", None)
                        if callable(release):
                            release(reason="session_switch")
                    except Exception as e:
                        svc.diag("server.deferred_pilot_abandon_release", e)
                    placeholder.mark_ready(real)
                    return
                # Re-read the placeholder under the swap lock. Callers may
                # load_history() after cold attach (workspace/open, tests,
                # resume) while this build was in flight; a snapshot taken
                # before the lock would wipe those turns and leave
                # save_active_transcript writing an empty outgoing file.
                try:
                    live = placeholder.export_transcript_data()
                    hydrate = (
                        live
                        if (
                            live.get("history")
                            or live.get("display")
                            or live.get("job_ids")
                        )
                        else history
                    )
                    if load_transcript_on_create and hydrate:
                        real.load_history(hydrate)
                    # Enable write-through before replace so an in-flight
                    # placeholder.load_history still reaches the real pilot.
                    placeholder._real = real
                except Exception as e:
                    svc.diag("server.deferred_pilot_hydrate", e)
                    placeholder.mark_failed(e)
                    return
                try:
                    svc.runners.replace(session_id, real, notify=False)
                except Exception as e:
                    svc.diag("server.deferred_pilot_replace", e)
                    placeholder.mark_failed(e)
                    return
                if (svc.runners.active_view_id == session_id
                        and svc.get_pilot() is placeholder):
                    svc.set_pilot(real)
                    try:
                        svc.get_session().state_dir = real.state_dir
                    except Exception:
                        pass
                    svc.bind_pilot_services(real)
                    svc.sync_pilot_session_id()
                    sync_harness_repo_from_cfg(svc.cfg)
            placeholder.mark_ready(real)

        def _on_error(exc: BaseException) -> None:
            svc.diag("server.deferred_pilot_build", exc, msg=f"sid={session_id}")
            placeholder.mark_failed(exc)

        schedule_deferred_build(_build, on_done=_on_done, on_error=_on_error)
        sync_harness_repo_from_cfg(svc.cfg)
        return runner

    def _factory():
        # get_or_create can return a runner that another thread registered
        # after the lookup above. Only a runner built here is new.
        nonlocal created
        created = True
        if factory is not None:
            runner = factory()
        else:
            # New runners start at zero meters -- boot pill sums carry + live.
            config = svc.runner_config_snapshot()
            config.repo = view_repo
            runner = svc.build_conversational_pilot(
                config=fork_runner_config(session_id, svc.sessions.rows(), svc.sessions_state_dir(), config))
        if isinstance(runner, ConversationalSession):
            runner.bind_prompt_queue(svc.sessions_state_dir(), session_id)
        return runner

    runner = svc.runners.get_or_create(session_id, _factory)
    with _pilot_lock(svc):
        svc.runners.set_active_view(session_id, repo=view_repo)
        svc.set_pilot(runner)
        # Keep tracker/jobs pointed at the store this runner writes to.
        try:
            svc.get_session().state_dir = svc.get_pilot().state_dir
        except Exception:
            pass
        svc.bind_pilot_services(svc.get_pilot())
        # Session ownership before hydrate so pending DANGER approval restore
        # validates display rows against the owning session.
        svc.sync_pilot_session_id()
        # Existing runners already hold live history (including in-flight turns).
        # Only hydrate from disk when the runner was just created.
        if created and load_transcript_on_create:
            svc.get_pilot().load_history(history)
    sync_harness_repo_from_cfg(svc.cfg)
    return svc.get_pilot()


def ensure_active_pilot_ready(svc: AttachServices, *, timeout: float = 120.0) -> Any:
    """Block until the active view's deferred cold build finishes (if any).

    No-op for warm / sync runners. Raises on timeout or build failure so turn
    starts never execute against a half-built placeholder.
    """
    with svc.pilot_swap_lock:
        pilot = svc.get_pilot()
        session_id = svc.runners.active_view_id
        if pilot is None or (
            session_id and svc.runners.get(session_id) is not pilot
        ):
            raise RuntimeError("active session has no matching pilot")
        if isinstance(pilot, ConversationalSession):
            owner_id = session_id or svc.sessions.active
            if owner_id:
                pilot.bind_prompt_queue(svc.sessions_state_dir(), owner_id)
            elif getattr(pilot, "_prompt_queue_owner", None) is not None:
                raise RuntimeError("active session is missing for bound pilot")
    if not is_deferred_placeholder(pilot):
        return pilot
    real = pilot.ensure_ready(timeout=timeout)
    with svc.pilot_swap_lock:
        current = svc.get_pilot()
        registered = svc.runners.get(session_id or "")
        if (
            svc.runners.active_view_id != session_id
            or getattr(real, "harness_session_id", None) != session_id
            or (current is not pilot and current is not real)
            or (registered is not pilot and registered is not real)
        ):
            raise RuntimeError("active session changed while waiting for pilot readiness")
        if current is pilot:
            svc.set_pilot(real)
            try:
                svc.get_session().state_dir = real.state_dir
            except Exception:
                pass
            svc.bind_pilot_services(real)
            svc.sync_pilot_session_id()
        return real


def gate_active_pilot_ready(svc: AttachServices, *, timeout: float = 120.0) -> Optional[dict]:
    """Ensure the active pilot is a real ConversationalSession.

    Returns a JSON error body for a 409 when the deferred build is still
    running / failed; ``None`` when the pilot is ready to mutate.
    """
    try:
        ensure_active_pilot_ready(svc, timeout=timeout)
    except Exception as e:
        return {
            "ok": False,
            "error": str(e),
            "code": "pilot_not_ready",
        }
    return None


def attach_view_transcript_payload(
    runner: Any,
    session_id: str,
    svc: AttachServices,
) -> dict[str, list]:
    """Transcript for attach/switch responses (live runner, else disk)."""
    try:
        if runner is not None and hasattr(runner, "export_transcript_data"):
            return normalize_transcript_payload(runner.export_transcript_data())
    except Exception as e:
        svc.diag("server.attach_transcript_export", e)
    return normalize_transcript_payload(
        load_transcript(svc.sessions_state_dir(), session_id)
    )


def active_failed_placeholder(svc: AttachServices) -> Any:
    """The active view's deferred placeholder whose build failed, else None."""
    with svc.pilot_swap_lock:
        pilot = svc.get_pilot()
        session_id = svc.runners.active_view_id
        if (
            is_deferred_placeholder(pilot)
            and pilot.build_error is not None
            and session_id
            and svc.runners.get(session_id) is pilot
        ):
            return pilot
    return None


def replace_failed_placeholder(svc: AttachServices, placeholder: Any) -> Any:
    """Build a real pilot for ``svc.cfg.driver`` from a failed placeholder.

    ``ensure_ready`` would re-raise the stale build error, so this path builds
    directly from the placeholder transcript and publishes via
    ``runners.replace``. Persists the driver choice first so the session
    reopens on it even if this build fails too.
    """
    with svc.pilot_swap_lock:
        session_id = svc.runners.active_view_id
        if (
            not session_id
            or svc.get_pilot() is not placeholder
            or svc.runners.get(session_id) is not placeholder
        ):
            raise RuntimeError("active session changed while recovering pilot")
        svc.sessions.pilot_preferences(session_id, updates={"driver": svc.cfg.driver})
        svc.apply_model_context_window()
        config = replace(view_runner_config(svc, session_id), state_dir=placeholder.state_dir)
        real = svc.build_conversational_pilot(config=config)
        real.harness_session_id = session_id
        if isinstance(real, ConversationalSession):
            real.bind_prompt_queue(svc.sessions_state_dir(), session_id)
        for name in ("reload_session_goal", "reload_session_todos"):
            reload_fn = getattr(real, name, None)
            if callable(reload_fn):
                reload_fn()
        transcript = placeholder.export_transcript_data()
        if transcript.get("history") or transcript.get("display") or transcript.get("job_ids"):
            real.load_history(transcript)
        svc.runners.replace(session_id, real, notify=False)
        placeholder._real = real
        svc.set_pilot(real)
        try:
            svc.get_session().state_dir = real.state_dir
        except Exception:
            pass
        svc.bind_pilot_services(real)
        svc.sync_pilot_session_id()
    sync_harness_repo_from_cfg(svc.cfg)
    return real


def _record_session_driver(svc: Any, session_id: str, driver: str) -> None:
    try:
        svc.sessions.pilot_preferences(session_id, updates={"driver": driver})
    except ValueError:
        pass  # view without a session row (draft / deleted mid-rebuild)
    except Exception as e:
        svc.diag("server.rebuild_session_driver_record", e)


def rebuild_pilot_and_session(svc: AttachServices) -> None:
    """Rebuild the ACTIVE view's runner for the current driver, preserving history.

    Only replaces the active view's entry in the registry -- never wipes other
    busy runners. If the active runner is mid-turn, refuse (callers that need
    a hard swap should 409 first).

    Defensive: if the configured driver cannot be built (e.g. a stale saved
    spec the catalog no longer knows), do NOT let the exception escape and
    crash the POST handler -- that left the whole app dead on workspace-open /
    session-switch. We roll back to the previous working driver and surface the
    error to the caller to show, instead of taking down the process.
    """
    from ..pilot_replacement import LivePilotReplacement, prepare_replacement

    failed = active_failed_placeholder(svc)
    if failed is not None:
        replace_failed_placeholder(svc, failed)
        return
    ensure_active_pilot_ready(svc)
    with svc.pilot_swap_lock:
        # No wait under the lock: a build needs it to finish.
        old_pilot = ensure_active_pilot_ready(svc, timeout=0)
        active_id = svc.runners.active_view_id or svc.sessions.active
        busy = getattr(old_pilot, "_busy", None)
        if busy is not None and busy.locked():
            raise RuntimeError("pilot busy -- finish or stop the current turn before rebuilding")
        attempted_driver = svc.cfg.driver
        running_driver = getattr(getattr(old_pilot, "config", None), "driver", None)
        if not isinstance(running_driver, str) or not running_driver.strip():
            running_driver = attempted_driver
        try:
            svc.apply_model_context_window()
            new_session = Session(svc.cfg)
            new_pilot = ConversationalSession(
                fork_runner_config(active_id or "", svc.sessions.rows(), svc.sessions_state_dir(),
                                   view_runner_config(svc, active_id or "")))
            new_session.state_dir = new_pilot.state_dir
            if ((svc.runners.active_view_id or svc.sessions.active) != active_id
                    or svc.get_pilot() is not old_pilot):
                raise RuntimeError("active session changed while rebuilding pilot")
            with LivePilotReplacement(old_pilot) as replacement:
                svc.bind_pilot_services(new_pilot)
                prepare_replacement(old_pilot, new_pilot, active_id or "",
                                    svc.sessions_state_dir(), old_pilot._history,
                                    actions_snapshot=replacement.actions_snapshot)
                if ((svc.runners.active_view_id or svc.sessions.active) != active_id
                        or svc.get_pilot() is not old_pilot
                        or (active_id and svc.runners.get(active_id) is not old_pilot)):
                    raise RuntimeError("active session changed while rebuilding pilot")
                if active_id:
                    svc.runners.replace(active_id, new_pilot, notify=False)
                svc.set_session(new_session)
                svc.set_pilot(new_pilot)
                replacement.commit()
        except Exception as e:
            svc.cfg.driver = running_driver
            try:
                svc.apply_model_context_window()
            except Exception as rollback_err:
                svc.diag("server.rebuild_context_rollback", rollback_err)
            raise RuntimeError(
                f"could not load model {attempted_driver!r}: {e}. Reverted to the "
                f"previous pilot."
            ) from e
        # Turns re-apply the session's stored driver first, so a rebuild
        # that does not record itself there is undone on the next send.
        if active_id:
            _record_session_driver(svc, active_id, attempted_driver)
        try:
            svc.freeze_pilot_meters_into_boot_carry(old_pilot)
        except Exception:
            pass
        try:
            release = getattr(old_pilot, "release_warm_acp", None)
            if callable(release):
                release(reason="session_switch")
        except Exception as e:
            svc.diag("server.rebuild_warm_acp_close", e)
