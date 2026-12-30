"""Live state of the shell commands that the pilot runs in this process.

Each ``run_command`` (foreground or background) gets one ``LiveCommand``. The
runner thread appends output as it reads the pipe, so the UI can show the
output of a command that still runs. The registry is process-local: after a
restart the durable job row in ``local_jobs`` is the only record.

A foreground command can move to the background while it runs. The process
does not restart: the runner swaps the cancel owner and the time limit, and
the turn thread stops waiting (``request_background``).
"""
from __future__ import annotations

import itertools
import threading
import time
from typing import Any, Dict, List, Optional

# The UI reads the tail of a long run. The pilot result keeps its own cap.
OUTPUT_TAIL_CHARS = 512 * 1024
# Finished commands stay listed until this many newer ones finish.
RECENT_LIMIT = 40

FOREGROUND = "foreground"
BACKGROUND = "background"
RUNNING = "running"

# Finish order, for the prune of finished commands.
_finish_order = itertools.count(1)


class LiveCommand:
    """One command run: output tail, state and the foreground hand-off."""

    def __init__(
        self,
        job_id: str,
        *,
        session_id: str,
        action_id: str,
        command_preview: str,
        cwd: str,
        mode: str,
        cancel_event: Any,
        timeout: Optional[float],
        background_owner: Any = None,
        background_timeout: Optional[float] = None,
        note: str = "",
        full_command: str = "",
    ) -> None:
        self.note = note
        # Redacted, with its line breaks. Only ``read`` gives it.
        self.full_command = full_command or command_preview
        self.job_id = job_id
        self.session_id = session_id
        self.action_id = action_id
        self.command_preview = command_preview
        self.cwd = cwd
        self.started_at = time.time()
        self._started_mono = time.monotonic()
        self._lock = threading.Lock()
        self._mode = mode
        self._state = RUNNING
        self._exit_code: Optional[int] = None
        self._finished_at: Optional[float] = None
        self._finished_mono: Optional[float] = None
        self.finish_seq = 0
        self._text = ""
        self._dropped = 0  # chars cut from the front of the tail
        self._cancel_event = cancel_event
        self._timeout = timeout
        self._background_owner = background_owner
        self._background_timeout = background_timeout
        self._proc: Any = None
        self._backgrounded_at: Optional[float] = None
        # Set when the turn thread must look again: finish or move.
        self.changed = threading.Event()

    # ---- runner side -------------------------------------------------
    def attach_proc(self, proc: Any) -> None:
        """Record the process and register it under the current Stop owner."""
        from harness.command_policy import register_owned_command_proc

        with self._lock:
            self._proc = proc
            register_owned_command_proc(self._cancel_event, proc)

    def detach_proc(self, proc: Any) -> None:
        from harness.command_policy import unregister_owned_command_proc

        with self._lock:
            unregister_owned_command_proc(self._cancel_event, proc)
            # A move after this point must not register the ended process again.
            if self._proc is proc:
                self._proc = None

    def append(self, chunk: str) -> None:
        if not chunk:
            return
        with self._lock:
            text = self._text + chunk
            over = len(text) - OUTPUT_TAIL_CHARS
            if over > 0:
                text = text[over:]
                self._dropped += over
            self._text = text

    def cancel_event(self) -> Any:
        with self._lock:
            return self._cancel_event

    def job_stopped(self) -> bool:
        """True when the user stopped the job of this command, not the whole turn."""
        owner = self._background_owner
        return owner is not None and owner.is_set()

    def timeout(self) -> Optional[float]:
        with self._lock:
            return self._timeout

    def finish(self, status: str, exit_code: Optional[int]) -> str:
        """Record the end of the run. Returns the mode at the end."""
        with self._lock:
            if self._state == RUNNING:
                self._state = status or "failed"
                self._exit_code = exit_code
                self._finished_at = time.time()
                self._finished_mono = time.monotonic()
                self.finish_seq = next(_finish_order)
            mode = self._mode
        self.changed.set()
        _prune()
        return mode

    # ---- control side ------------------------------------------------
    def request_background(self) -> bool:
        """Move a running foreground command to the background.

        The process keeps running. Its owner for Stop becomes the job cancel
        Event and its time limit becomes the background limit (seconds from
        the start). Returns False when the command is not a running
        foreground command, or when it has no background owner.
        """
        from harness.command_policy import (
            register_owned_command_proc,
            unregister_owned_command_proc,
        )

        with self._lock:
            if self._state != RUNNING or self._mode != FOREGROUND:
                return False
            cancel_event = self._background_owner
            if cancel_event is None:
                return False
            # The longer limit wins: a move never cuts a limit that the
            # foreground run already had. None is no limit.
            timeout = _longer_limit(self._timeout, self._background_timeout)
            old = self._cancel_event
            proc = self._proc
            if proc is not None:
                register_owned_command_proc(cancel_event, proc)
                unregister_owned_command_proc(old, proc)
            self._cancel_event = cancel_event
            self._timeout = timeout
            self._mode = BACKGROUND
            self._backgrounded_at = time.time()
        self.changed.set()
        return True

    def cancel(self) -> bool:
        """Stop a running background command. A foreground one stops with the turn."""
        with self._lock:
            if self._state != RUNNING or self._mode != BACKGROUND:
                return False
            ev = self._cancel_event
        if ev is None:
            return False
        ev.set()
        return True

    # ---- readers -----------------------------------------------------
    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def read(self, since: int = 0) -> Dict[str, Any]:
        """Output after char offset ``since`` plus the current facts.

        Offsets count every char the run wrote. When ``since`` is older than
        the kept tail, the reply starts at the tail and sets ``gap``.
        """
        with self._lock:
            start = self._dropped
            end = start + len(self._text)
            since = max(0, int(since or 0))
            gap = since < start
            begin = start if gap else min(since, end)
            text = self._text[begin - start:]
            facts = self._facts_locked()
        facts.update({
            "full_command": self.full_command,
            "text": text, "offset": begin, "next": end, "gap": gap,
        })
        return facts

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            facts = self._facts_locked()
            facts["output_chars"] = self._dropped + len(self._text)
        return facts

    def _facts_locked(self) -> Dict[str, Any]:
        # One clock for the whole run: a wall clock step does not change it.
        end = self._finished_mono if self._finished_mono is not None else time.monotonic()
        elapsed = end - self._started_mono
        return {
            "job_id": self.job_id,
            "session_id": self.session_id,
            "action_id": self.action_id,
            "command": self.command_preview,
            "note": self.note,
            "cwd": self.cwd,
            "mode": self._mode,
            "state": self._state,
            "running": self._state == RUNNING,
            "exit_code": self._exit_code,
            "started_at": self.started_at,
            "finished_at": self._finished_at,
            "backgrounded_at": self._backgrounded_at,
            "elapsed_s": round(max(0.0, elapsed), 3),
            "can_background": (
                self._state == RUNNING
                and self._mode == FOREGROUND
                and self._background_owner is not None
            ),
            "can_stop": self._state == RUNNING and self._mode == BACKGROUND,
        }


def _longer_limit(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None:
        return None
    return max(a, b)


_registry_lock = threading.Lock()
_registry: Dict[str, LiveCommand] = {}


def register(live: LiveCommand) -> LiveCommand:
    with _registry_lock:
        _registry[live.job_id] = live
    return live


def get(job_id: str) -> Optional[LiveCommand]:
    with _registry_lock:
        return _registry.get(str(job_id or ""))


def find(key: str) -> Optional[LiveCommand]:
    """A command by job id, or by the action (tool call) id the transcript holds.

    A positional call id is stored scoped as ``<sid>/u<N>/<id>``, so a key
    also matches that suffix. A running command wins over a finished one.
    """
    key = str(key or "").strip()
    if not key:
        return None
    with _registry_lock:
        hit = _registry.get(key)
        if hit is not None:
            return hit
        rows = [
            r for r in _registry.values()
            if r.action_id == key or r.action_id.endswith("/" + key)
        ]
    rows.sort(key=lambda r: (r.state != RUNNING, -r.started_at))
    return rows[0] if rows else None


def list_commands(session_id: str = "") -> List[Dict[str, Any]]:
    """Running commands first, then the newest finished ones."""
    with _registry_lock:
        rows = list(_registry.values())
    sid = str(session_id or "")
    out = [r.summary() for r in rows if not sid or r.session_id == sid]
    out.sort(key=lambda r: (not r["running"], -(r["started_at"] or 0)))
    return out


def background_session_commands(session_id: str) -> int:
    """Move the running foreground commands of one session to the background."""
    if not session_id:
        return 0
    with _registry_lock:
        rows = [r for r in _registry.values() if r.session_id == session_id]
    return sum(1 for r in rows if r.request_background())


def stop_session_commands(session_id: str) -> int:
    """Stop the background commands of a session. Returns how many it stopped."""
    sid = str(session_id or "")
    if not sid:
        return 0
    with _registry_lock:
        rows = [r for r in _registry.values() if r.session_id == sid]
    return sum(1 for r in rows if r.cancel())


def _prune() -> None:
    with _registry_lock:
        done = [r for r in _registry.values() if r.state != RUNNING]
        if len(done) <= RECENT_LIMIT:
            return
        done.sort(key=lambda r: r.finish_seq)
        for r in done[: len(done) - RECENT_LIMIT]:
            _registry.pop(r.job_id, None)


def clear_for_tests() -> None:
    with _registry_lock:
        _registry.clear()
