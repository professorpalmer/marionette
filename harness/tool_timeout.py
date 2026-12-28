from __future__ import annotations

"""Cooperative per-tool deadline.

A tool may declare ``timeoutMs``. This wrapper gives the call a request scope of
its own and closes it at the limit. The Stop flag of the turn stays as it is.
Only *this* wrapper's expiry becomes structured ``TOOL_TIMEOUT``. Inner
command/ipython/worker timeouts are not remapped: those kinds declare no budget here.
"""

import os
import threading
from typing import Any, Callable, Optional, Tuple

from pmharness.drivers.abort import RequestAbort, RequestAborted, attach, request_scope

TOOL_TIMEOUT = "TOOL_TIMEOUT"

# Kinds that already honor their own deadline. Declaring a second wrapper
# would race their status and mislabel a command timeout as TOOL_TIMEOUT.
INNER_TIMEOUT_KINDS = frozenset(
    (
        "run_command",
        "run_command_batch",
        "run_ipython",
        "run_swarm",
        "run_implement",
        "run_parallel",
        "route_task",
    )
)

# Default budgets (ms) for tools that can block on network / index / MCP.
DEFAULT_TIMEOUT_MS = {
    "web_fetch": 45000,
    "web_search": 30000,
    "read_pdf": 45000,
    "search_codegraph": 30000,
    "search_files": 30000,
    "call_mcp": 45000,
    "query_wiki": 30000,
}


def declared_timeout_ms(kind: str) -> Optional[int]:
    """Return this wrapper's budget, or None when we must not arm a timer."""
    name = str(kind or "").strip()
    if not name or name in INNER_TIMEOUT_KINDS:
        return None
    env_key = "HARNESS_TOOL_TIMEOUT_%s_MS" % name.upper()
    raw = os.environ.get(env_key, "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = 0
        return value if value > 0 else None
    default = DEFAULT_TIMEOUT_MS.get(name)
    if default is None:
        return None
    return int(default)


def tool_timeout_message(timeout_ms: int) -> str:
    return "tool call timed out after %dms" % int(timeout_ms)


def tool_timeout_triple(timeout_ms: int) -> Tuple[bool, str, str]:
    return (False, TOOL_TIMEOUT, tool_timeout_message(timeout_ms))


def run_with_tool_deadline(
    session: Any,
    kind: str,
    fn: Callable[[], Any],
    timeout_ms: Optional[int] = None,
) -> Tuple[Any, Optional[int]]:
    """Run ``fn`` with a time limit of its own.

    Returns ``(result, None)`` on a normal finish (including inner timeout or
    user Stop). Returns ``(result, timeout_ms)`` only when *this* limit ended.
    The limit closes the requests that ``fn`` waits for, and no others: reads
    of one step run at the same time. Work that is no request ends by itself,
    so this waits for ``fn`` to return.
    """
    if timeout_ms is None:
        timeout_ms = declared_timeout_ms(kind)
    if not timeout_ms:
        return fn(), None

    call = RequestAbort()
    try:
        leave_turn = attach(call.abort)  # A Stop of the turn ends the call too.
    except RequestAborted:
        return fn(), None
    lock = threading.Lock()
    state = {"over": False, "expired": False}

    def _expire() -> None:
        with lock:
            if state["over"] or call.aborted:
                return
            state["expired"] = True
        call.abort()

    timer = threading.Timer(float(timeout_ms) / 1000.0, _expire)
    timer.daemon = True
    timer.start()
    result = None
    try:
        with request_scope(call):
            result = fn()
    except Exception:
        if not state["expired"]:
            raise
    finally:
        with lock:
            state["over"] = True
        timer.cancel()
        leave_turn()
    return result, int(timeout_ms) if state["expired"] else None


def invoke_do(session: Any, act: Any, fn: Callable[[], Any]) -> Any:
    """Wrap a ``_do_*`` triple. Our expiry becomes ``(False, TOOL_TIMEOUT, ...)``."""
    kind = getattr(act, "kind", "") or ""
    result, timed_out = run_with_tool_deadline(session, kind, fn)
    if timed_out:
        return tool_timeout_triple(timed_out)
    return result
