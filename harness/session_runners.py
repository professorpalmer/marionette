"""Per-session runner registry with a concurrent-session lease.

Active VIEW is which session the UI attaches to. Other sessions may keep
executing under a lease cap. Evict idle runners first when the lease is full;
raise LeaseExhaustedError only when every slot is busy and a new runner is
required.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Optional
from .pilot_replacement import replacement_gate
from .job_metadata_view import MetadataView
from .cache_keep_warm import stop_runner_cache

DEFAULT_MAX_CONCURRENT_SESSIONS = 3


class LeaseExhaustedError(Exception):
    """Raised when a new runner is needed but every lease slot is busy."""


def build_lease_exhausted_payload(
    registry: "SessionRunnerRegistry",
    *,
    error: Optional[str] = None,
    titles_by_id: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """JSON body for every lease_exhausted 409 (capacity + busy sessions).

    Prefer this helper over hand-rolled dicts so workspace/open, sessions/switch,
    sessions/create, and relocate stay in sync.
    """
    statuses = registry.statuses()
    # Cold-attach ("attaching") still holds a lease slot.
    busy_session_ids = [
        sid for sid, status in statuses.items() if status in ("running", "attaching")
    ]
    payload: dict[str, Any] = {
        "ok": False,
        "error": (error or "").strip()
        or "session runner lease exhausted: all concurrent sessions are busy",
        "code": "lease_exhausted",
        "max_concurrent": registry.max_concurrent_sessions,
        "active_count": len(registry),
        "busy_session_ids": busy_session_ids,
    }
    if titles_by_id:
        titles = [
            titles_by_id[sid]
            for sid in busy_session_ids
            if (titles_by_id.get(sid) or "").strip()
        ]
        if titles:
            payload["busy_session_titles"] = titles
    return payload


def _max_concurrent_from_env(default: int = DEFAULT_MAX_CONCURRENT_SESSIONS) -> int:
    raw = (os.environ.get("HARNESS_MAX_CONCURRENT_SESSIONS") or "").strip()
    if not raw:
        return default
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return default
    return max(1, n)


def _pending_swarm_busy(runner: Any) -> bool:
    """True when the runner is waiting on swarm futures.

    ConversationalSession.state() can return ``awaiting_swarm`` while ``_state``
    stays ``idle`` and ``is_turn_busy()`` is False. Without this check,
    ``statuses()`` reports idle and LeftRail/StatusBar dots lie.
    """
    has_pending = getattr(runner, "has_pending_swarms", None)
    if callable(has_pending):
        try:
            if bool(has_pending()):
                return True
        except Exception:
            pass
    state_fn = getattr(runner, "state", None)
    if callable(state_fn):
        try:
            if state_fn() == "awaiting_swarm":
                return True
        except Exception:
            pass
    futures = getattr(runner, "_swarm_futures", None)
    if futures is not None:
        try:
            if len(futures) > 0:
                return True
        except Exception:
            pass
    return False


def _turn_still_runs(runner: Any) -> bool:
    """True while a turn holds the lock, also after a Stop.

    ``is_turn_busy`` says False after a Stop, for the display. The turn can
    still wait for a server then, and it saves its rows only at its end.
    """
    busy = getattr(runner, "_busy", None)
    try:
        return bool(busy.locked())
    except Exception:
        return False


def _is_busy(runner: Any) -> bool:
    """Duck-typed busy check: prefer ``is_turn_busy()``, else lock / state.

    ConversationalSession.is_turn_busy() reports False after an explicit Stop
    even while an abandoned generator still holds ``_busy``, so the runners
    poll does not flip the UI back to thinking.

    Pending swarm futures are busy even when the turn lock is free and
    ``_state`` is idle (see ``_pending_swarm_busy``).

    Deferred cold-attach shells mid-build also count as busy: eviction already
    skips them, and lease_exhausted busy lists must not report them idle.
    """
    if getattr(runner, "_input_admissions", 0):
        return True
    if getattr(runner, "defer_building", False):
        return True
    fn = getattr(runner, "is_turn_busy", None)
    if callable(fn):
        try:
            if bool(fn()):
                return True
        except Exception:
            pass
        else:
            # is_turn_busy said False (incl. Stop-holds-idle): do not resurrect
            # via _busy/_state, but pending swarms still count as busy.
            return _pending_swarm_busy(runner)

    busy = getattr(runner, "_busy", None)
    if busy is not None:
        locked = getattr(busy, "locked", None)
        if callable(locked) and locked():
            return True
    state = getattr(runner, "_state", None)
    if state is not None and state != "idle":
        return True
    return _pending_swarm_busy(runner)


def resolve_session_runner(runners: Any, session_id: Any) -> Optional[Any]:
    """Resolve a named owner, including its cold build, independently of the view."""
    if runners is None or not isinstance(session_id, str) or not session_id:
        return None
    from .deferred_attach import is_deferred_placeholder
    pilot = runners.get(session_id)
    if is_deferred_placeholder(pilot):
        pilot = pilot.ensure_ready()
    if (pilot is None or runners.get(session_id) is not pilot
            or getattr(pilot, "harness_session_id", "") != session_id):
        return None
    return pilot


class SessionRunnerRegistry:
    """dict[session_id -> runner] with a concurrent-session lease."""

    def __init__(
        self,
        max_concurrent_sessions: Optional[int] = None,
        on_drop: Optional[Callable[[str, Any], None]] = None,
    ) -> None:
        self._max = (
            max_concurrent_sessions
            if max_concurrent_sessions is not None
            else _max_concurrent_from_env()
        )
        self._runners: dict[str, Any] = {}
        self._order: list[str] = []
        self._active_view_id: Optional[str] = None
        self.metadata_view = MetadataView()
        # Optional hook (e.g. fold boot cost meters) when a runner leaves the
        # registry via drop/evict. Rebuild/swap pass notify=False to skip it.
        self._on_drop = on_drop

    @property
    def max_concurrent_sessions(self) -> int:
        return self._max

    @property
    def active_view_id(self) -> Optional[str]:
        with self.metadata_view.lock:
            return self._active_view_id

    def get(self, session_id: str) -> Optional[Any]:
        return self._runners.get(session_id)

    def get_or_create(
        self,
        session_id: str,
        factory: Callable[[], Any],
    ) -> Any:
        """Return the runner for ``session_id``, creating under the lease if needed.

        When at capacity, idle runners are evicted oldest-first. If every slot
        holds a busy runner and ``session_id`` is new, raises
        ``LeaseExhaustedError``.
        """
        existing = self._runners.get(session_id)
        if existing is not None:
            return existing

        if len(self._runners) >= self._max:
            self._evict_idle_oldest_first()

        if len(self._runners) >= self._max:
            raise LeaseExhaustedError(
                "session runner lease exhausted: all concurrent sessions are busy"
            )

        runner = factory()
        with self.metadata_view.lock:
            self._runners[session_id] = runner
            self._order.append(session_id)
            if self._active_view_id == session_id:
                self.metadata_view.replace_root(getattr(runner, 'state_dir', '') or '',
                                                local_handle=getattr(runner, '_local_metadata', None))
        return runner

    def drop(self, session_id: str, *, notify: bool = True) -> Optional[Any]:
        """Remove ``session_id`` from the registry.

        When ``notify`` is True (default), invoke ``on_drop`` with the removed
        runner so callers can fold process-lifetime meters. Rebuild/swap that
        replace the SAME view's runner and copy meters must pass
        ``notify=False`` to avoid double-counting.
        """
        runner = self._runners.get(session_id)
        if runner is None:
            return None
        with replacement_gate(runner):
            if getattr(runner, '_input_admissions', 0):
                raise RuntimeError('input admission in progress -- retry removing the session')
            runner._replacement_retired = True
            stop_runner_cache(runner)
            with self.metadata_view.lock:
                self._runners.pop(session_id, None)
                if self._active_view_id == session_id:
                    self._active_view_id = None
                    self.metadata_view.invalidate()
        try:
            self._order.remove(session_id)
        except ValueError:
            pass
        # S3: session-switch / eviction owns this runner — close warm ACP so
        # Windows cannot retain orphan agent acp children after drop.
        try:
            release = getattr(runner, "release_warm_acp", None)
            if callable(release):
                release(reason="session_switch")
            else:
                from pmharness.drivers.cursor_acp import release_owned_warm_acp

                release_owned_warm_acp(runner, reason="session_switch")
        except Exception:
            pass
        kernel = getattr(runner, "_ipython_kernel", None)
        if notify and kernel is not None:  # A replacement with no notice keeps the session and its variables.
            try:
                kernel.close()
            except Exception:
                pass
        if notify and self._on_drop is not None:
            try:
                self._on_drop(session_id, runner)
            except Exception:
                pass
        return runner

    def replace(self, session_id: str, runner: Any, *, notify: bool = False) -> Optional[Any]:
        """Swap the runner for an existing ``session_id`` without changing order.

        Used when a deferred cold-attach placeholder is upgraded to a real
        ``ConversationalSession``. Preserves ``active_view_id``. When
        ``notify`` is True, ``on_drop`` receives the previous runner (usually
        False for placeholder→real so meters are not folded).
        """
        old = self._runners.get(session_id)
        if old is runner:
            return old
        if old is None:
            if len(self._runners) >= self._max:
                self._evict_idle_oldest_first()
            if len(self._runners) >= self._max:
                raise LeaseExhaustedError(
                    "session runner lease exhausted: all concurrent sessions are busy"
                )
            with self.metadata_view.lock:
                self._runners[session_id] = runner
                self._order.append(session_id)
                if self._active_view_id == session_id:
                    self.metadata_view.replace_root(getattr(runner, 'state_dir', '') or '',
                                                local_handle=getattr(runner, '_local_metadata', None))
            return None
        with replacement_gate(old):
            if getattr(old, '_input_admissions', 0):
                raise RuntimeError('input admission in progress -- retry replacing the runner')
            old._replacement_retired = True
            stop_runner_cache(old, reason="Session runner replaced.")
            with self.metadata_view.lock:
                self._runners[session_id] = runner
                if self._active_view_id == session_id:
                    self.metadata_view.replace_root(getattr(runner, 'state_dir', '') or '',
                                                    local_handle=getattr(runner, '_local_metadata', None))
        if notify and self._on_drop is not None:
            try:
                self._on_drop(session_id, old)
            except Exception:
                pass
        return old

    def set_active_view(self, session_id: str, *, repo: Optional[str] = None) -> None:
        with self.metadata_view.lock:
            runner = self._runners.get(session_id)
            if repo is None:
                repo = getattr(getattr(runner, 'config', None), 'repo', '') or ''
            root = getattr(runner, 'state_dir', '') or ''
            changed = self._active_view_id != session_id
            self._active_view_id = session_id
            self.metadata_view.select(session_id, repo, root, force=changed,
                                      local_handle=getattr(runner, '_local_metadata', None))

    def detach_view(self, session_id: str) -> bool:
        """Clear active view when the UI detaches; runner keeps executing."""
        with self.metadata_view.lock:
            if self._active_view_id == session_id:
                self._active_view_id = None
                self.metadata_view.invalidate()
                return True
            return False

    def status(self, session_id: str) -> str:
        runner = self._runners.get(session_id)
        if runner is None:
            return "missing"
        # Runner construction reserves a lease without starting a model turn.
        if (getattr(runner, "defer_building", False)
                or getattr(runner, "_replacement_pending", False)):
            return "attaching"
        return "running" if _is_busy(runner) else "idle"

    def statuses(self) -> dict[str, str]:
        return {sid: self.status(sid) for sid in self._order if sid in self._runners}

    def ids(self) -> list[str]:
        return list(self._order)

    def runners(self) -> list[Any]:
        """Live runners in insertion order (for process-lifetime boot meters)."""
        return [self._runners[sid] for sid in self._order if sid in self._runners]

    def __len__(self) -> int:
        return len(self._runners)

    def _evict_idle_oldest_first(self) -> None:
        """Drop idle runners in insertion order until under capacity."""
        for sid in list(self._order):
            if len(self._runners) < self._max:
                break
            runner = self._runners.get(sid)
            if runner is None:
                continue
            # Never evict a deferred cold-attach shell mid-build — the lease
            # slot is held until the real ConversationalSession lands (or fails).
            if getattr(runner, "defer_building", False):
                continue
            if _is_busy(runner) or _turn_still_runs(runner):
                continue
            self.drop(sid)
