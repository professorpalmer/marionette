from __future__ import annotations

"""Session-scoped persistent Python REPL for the ``run_ipython`` pilot tool.

Steals Prime Agent's *persistent kernel* insight without IPython monoculture:
native file/shell/swarm tools stay first-class; this is one extra tool for
stateful probes (variables survive across turns in the same session).

Each kernel is a child process (``harness/ipython_child.py``). A cell used to
run in a backend thread: it changed the cwd and stdout of the whole backend,
and a cell that passed its time limit kept the kernel lock for ever. Now a
time limit interrupts the cell and the namespace stays. A cell that ignores
the interrupt ends the child, and the next cell starts a new one. The child
gets ``model_child_env``, so it does not see provider keys.

The child uses IPython's InteractiveShell when it is installed, else a stdlib
exec loop, so Marionette stays stdlib-first.
"""

import itertools
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import weakref
from dataclasses import dataclass
from typing import Any, Optional

from .text_clean import replace_lone_surrogates

DEFAULT_TIMEOUT_SEC = 60.0
DEFAULT_OUTPUT_CAP = 64 * 1024
MAX_IPYTHON_DEPTH = 2
_ipython_depth = threading.local()

_CHILD_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ipython_child.py")
_START_TIMEOUT_SEC = 30.0
# Time a cell gets to stop after the interrupt before the child is ended.
_INTERRUPT_GRACE_SEC = 3.0
# How often a wait for a cell looks at Stop.
_STOP_POLL_SEC = 0.1
# Start of the history text of a cell that ended with no error
# (``send_loop_phases``). A failed cell is "(run_ipython <status>: <error>)".
CELL_RESULT_PREFIX = "(run_ipython ["
# Refusals: these calls end before a kernel gets the code.
EMPTY_CODE_ERROR = "run_ipython requires non-empty code"
DEPTH_LIMIT_ERROR = "run_ipython depth limit reached"
_NO_CELL_TEXTS = tuple(
    "(run_ipython error: " + error + ")" for error in (EMPTY_CODE_ERROR, DEPTH_LIMIT_ERROR)
)
RESTART_NOTICE = (
    "[The Python kernel restarted before this cell. Variables and imports "
    "from earlier cells are gone.]"
)


@dataclass
class KernelResult:
    ok: bool
    output: str
    error: str = ""
    backend: str = "stdlib"
    timed_out: bool = False


def _clamp(text: str, cap: int, already_cut: int) -> str:
    """*already_cut* is the count of chars that the child removed from the end."""
    omitted = max(0, len(text) - cap) + already_cut
    if not omitted:
        return text
    return text[:cap] + f"\n… [truncated {omitted} chars]"


def _reply_text(reply: dict, key: str, cap: int) -> str:
    from .secret_vault import mask_secret_values

    text = mask_secret_values(replace_lone_surrogates(str(reply.get(key) or "")))
    return _clamp(text, cap, int(reply.get(key + "_cut") or 0))


def _end_child(proc: "subprocess.Popen[str]") -> None:
    """End the kernel and the programs that its cells started."""
    from .command_policy import kill_left_group, kill_process_group

    if proc.poll() is None:
        kill_process_group(proc)
    else:
        kill_left_group(proc.pid)


def _read_replies(stream, replies: "queue.Queue[Optional[dict]]") -> None:
    for line in stream:
        try:
            replies.put(json.loads(line))
        except ValueError:
            continue
    replies.put(None)


class _Child:
    """One kernel process and the thread that reads its replies."""

    def __init__(self, cwd: str) -> None:
        from .child_env import model_child_env

        group = ({"start_new_session": True} if os.name == "posix"
                 else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP})
        self.proc = subprocess.Popen(
            [sys.executable, "-I", _CHILD_SCRIPT],
            cwd=cwd,
            **group,
            env=model_child_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self.replies: "queue.Queue[Optional[dict]]" = queue.Queue()
        # The reader must not hold self: a live thread would keep the finalizer from ending the child.
        threading.Thread(
            target=_read_replies, args=(self.proc.stdout, self.replies),
            name="marionette-ipython-reader", daemon=True,
        ).start()
        self._finalizer = weakref.finalize(self, _end_child, self.proc)
        try:
            ready = self.replies.get(timeout=_START_TIMEOUT_SEC)
        except queue.Empty:
            ready = None
        if not ready or not ready.get("ready"):
            self.end()
            raise RuntimeError("python kernel did not start")
        self.backend = str(ready.get("backend") or "stdlib")

    def send(self, request: dict) -> None:
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()

    def interrupt(self) -> bool:
        if os.name == "nt" or self.proc.poll() is not None:
            return False
        try:
            self.proc.send_signal(signal.SIGINT)
            return True
        except OSError:
            return False

    def alive(self) -> bool:
        return self.proc.poll() is None

    def end(self) -> None:
        self._finalizer()


class PersistentPythonKernel:
    """One persistent user namespace per ConversationalSession."""

    def __init__(self, cwd: str, had_state: bool = False) -> None:
        self.cwd = os.path.realpath(cwd) if cwd else os.getcwd()
        self._lock = threading.Lock()
        self._child: Optional[_Child] = None
        self._backend = "stdlib"
        self._ids = itertools.count(1)
        self._closed = False
        # The model can think that variables exist: a cell ran, and no reply
        # since then said that the kernel lost them. ``had_state`` is for a
        # kernel that replaces the one of an earlier backend process.
        self._has_state = bool(had_state)
        # The Stop of the session. A set event interrupts the running cell.
        self.cancel: Any = None  # is_set() is true when the running cell must end.

    @property
    def backend(self) -> str:
        return self._backend

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._child is not None:
                self._child.end()
                self._child = None

    def execute(
        self,
        code: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        output_cap: int = DEFAULT_OUTPUT_CAP,
    ) -> KernelResult:
        if self._closed:
            return KernelResult(
                ok=False, output="", error="kernel closed", backend=self._backend,
            )
        source = (code or "").strip()
        if not source:
            return KernelResult(
                ok=False, output="", error="empty code", backend=self._backend,
            )
        with self._lock:
            return self._execute_locked(source, float(timeout), output_cap)

    def _execute_locked(self, source: str, timeout: float, cap: int) -> KernelResult:
        lost = self._has_state and (self._child is None or not self._child.alive())
        self._has_state = self._has_state and not lost
        result = self._run_cell(source, timeout, cap)
        if lost and result.ok:
            result.output = RESTART_NOTICE + ("\n" + result.output if result.output else "")
        elif lost:
            result.error = RESTART_NOTICE + ("\n" + result.error if result.error else "")
        return result

    def _run_cell(self, source: str, timeout: float, cap: int) -> KernelResult:
        try:
            child = self._live_child()
        except Exception as exc:
            return KernelResult(
                ok=False, output="", error=f"python kernel could not start: {exc}",
                backend=self._backend,
            )
        request_id = next(self._ids)
        try:
            child.send({"id": request_id, "code": source, "cwd": self.cwd, "cap": cap})
        except (OSError, ValueError):
            self._drop_child()
            return KernelResult(
                ok=False, output="",
                error="python kernel exited and its variables are gone; run the cell again",
                backend=self._backend,
            )
        try:
            reply = self._reply_for(child, request_id, timeout, self.cancel)
        except queue.Empty:
            if child.alive():
                return self._interrupt_cell(child, request_id, timeout, cap)
            reply = None
        if reply is None:
            return self._exited()
        self._has_state = True
        if reply.get("interrupted"):
            return KernelResult(
                ok=False, output=_reply_text(reply, "output", cap),
                error="interrupted", backend=self._backend,
            )
        return self._finished(reply, cap)

    def _exited(self) -> KernelResult:
        self._drop_child()
        return KernelResult(
            ok=False, output="",
            error="python kernel exited during the cell; variables are gone",
            backend=self._backend,
        )

    def _finished(self, reply: dict, cap: int) -> KernelResult:
        return KernelResult(
            ok=bool(reply.get("ok")),
            output=_reply_text(reply, "output", cap),
            error=_reply_text(reply, "error", cap),
            backend=self._backend,
        )

    def _interrupt_cell(
        self, child: _Child, request_id: int, timeout: float, cap: int,
    ) -> KernelResult:
        """End a cell at its time limit or at Stop."""
        stopped = self.cancel is not None and self.cancel.is_set()
        grace = _INTERRUPT_GRACE_SEC if child.interrupt() else 0
        try:
            reply = self._reply_for(child, request_id, grace)
        except queue.Empty:
            if not child.alive():
                return self._exited()
            self._drop_child()
            why = "Stopped by the user." if stopped else f"Stopped at the {timeout:g} s limit."
            return KernelResult(
                ok=False, output="",
                error=(
                    f"{why} The cell did not stop on "
                    "the interrupt, so the kernel restarted and its variables are gone."
                ),
                backend=self._backend, timed_out=not stopped,
            )
        if reply is None:
            return self._exited()
        self._has_state = True
        if not reply.get("interrupted"):
            # The cell ended just at the limit, or it handled the interrupt.
            return self._finished(reply, cap)
        return KernelResult(
            ok=False, output=_reply_text(reply, "output", cap),
            error=(
                "interrupted" if stopped
                else f"Interrupted at the {timeout:g} s limit. Variables are kept."
            ),
            backend=self._backend, timed_out=not stopped,
        )

    def _reply_for(
        self, child: _Child, request_id: int, timeout: float,
        cancel: Optional[threading.Event] = None,
    ) -> Optional[dict]:
        """The reply, or None when the child ended. ``queue.Empty`` at the time
        limit or when *cancel* is set."""
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            try:
                reply = child.replies.get(timeout=max(0.01, min(left, _STOP_POLL_SEC)))
            except queue.Empty:
                if left <= 0 or (cancel is not None and cancel.is_set()):
                    raise
                continue
            if reply is None or reply.get("id") == request_id:
                return reply

    def _live_child(self) -> _Child:
        if self._child is None or not self._child.alive():
            self._child = _Child(self.cwd)
            self._backend = self._child.backend
        return self._child

    def _drop_child(self) -> None:
        """End the child. Each caller tells the model that the variables are gone."""
        self._has_state = False
        if self._child is not None:
            self._child.end()
            self._child = None


def _is_cell_result(content: str) -> bool:
    """True for the history text of a cell that ran. A large result can be a
    stored block that starts its preview with the result, or an aged stub."""
    from .context_budget import persisted_preview
    from .tool_result_aging import AGED_PREFIX

    if content.startswith(AGED_PREFIX + "run_ipython "):
        return True
    preview = persisted_preview(content)
    text = content if preview is None else preview
    # A failed cell and a cell that hit its time limit also ran, and the
    # kernel keeps the variables that they set.
    return text.startswith("(run_ipython ") and not text.startswith(_NO_CELL_TEXTS)


def _history_has_cells(session: Any) -> bool:
    """True when the history shows a cell that ran. Rows that a compaction
    removed are not seen: the kernel then starts with no notice."""
    for row in getattr(session, "_history", None) or ():
        # A cell result is a tool row, or the user row that carries a tool
        # result for a pilot with no native tool calls. Other rows can quote
        # the prefix (a pasted log).
        if not isinstance(row, dict) or not (
            row.get("role") == "tool" or row.get("_action_result") is True
        ):
            continue
        content = row.get("content")
        if isinstance(content, str) and _is_cell_result(content):
            return True
    return False


class _StopOrSteer:
    """Stop, or a steer that the user sent now, ends the running cell."""

    def __init__(self, session: Any) -> None:
        self._session = session

    def is_set(self) -> bool:
        cancel = getattr(self._session, "_cancel", None)
        due = getattr(self._session, "steer_cut_due", None)
        return bool((cancel is not None and cancel.is_set()) or (callable(due) and due()))


def get_or_create_kernel(session: Any) -> PersistentPythonKernel:
    """Lazy session attribute ``_ipython_kernel``."""
    existing = getattr(session, "_ipython_kernel", None)
    cancel = _StopOrSteer(session)
    if isinstance(existing, PersistentPythonKernel) and not existing._closed:
        # Retarget cwd if workspace moved.
        config = getattr(session, "config", None)
        cwd = (
            getattr(config, "repo", None)
            or getattr(config, "state_dir", None)
            or os.getcwd()
        )
        if cwd and os.path.realpath(str(cwd)) != existing.cwd:
            existing.cwd = os.path.realpath(str(cwd))
        existing.cancel = cancel
        return existing
    config = getattr(session, "config", None)
    cwd = (
        getattr(config, "repo", None)
        or getattr(config, "state_dir", None)
        or os.getcwd()
    )
    kernel = PersistentPythonKernel(str(cwd), had_state=_history_has_cells(session))
    kernel.cancel = cancel
    try:
        setattr(session, "_ipython_kernel", kernel)
    except Exception:
        pass
    return kernel
