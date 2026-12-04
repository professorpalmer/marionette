"""One meter line for the model after each step that ran tools.

The model cannot see its own context size, token use, cost or elapsed time.
After a step, the newest tool result gets one line with those numbers:

    [harness] step 7 | context 41200 of 200000 tokens | this turn: in 310400
    (cached 262000) out 9800 | $0.42 | 12.4 min elapsed

The line is information. It gives no instruction. It goes on a row that no
request carried yet, so the cached prompt prefix stays as it is. A number that
is not known is left out: plan billing and a model with no known price give no
cost field.

``HARNESS_STEP_METER=0`` turns the line off. A MICRO turn gets no line.
Stdlib only. Nothing here can raise into the turn.

The idea is from "Freehand: The Bitter Lesson Comes to Agent Harnesses"
(arXiv 2612.02442). The code is ours.
"""
from __future__ import annotations

import os
import time
from typing import Any, Iterator, Optional

ENV = "HARNESS_STEP_METER"
PREFIX = "[harness]"
_OFF = ("0", "off", "false", "no")


def enabled(env: Optional[dict] = None) -> bool:
    env = env if env is not None else os.environ
    return (env.get(ENV, "") or "").strip().lower() not in _OFF


def meter_line(
    *,
    step: int,
    context_tokens: Optional[int] = None,
    context_limit: Optional[int] = None,
    tokens_in: Optional[int] = None,
    tokens_cached: Optional[int] = None,
    tokens_out: Optional[int] = None,
    cost_usd: Optional[float] = None,
    elapsed_s: Optional[float] = None,
) -> str:
    """The meter line. A field whose value is None is left out."""
    parts = ["%s step %d" % (PREFIX, step)]
    if context_tokens and context_limit:
        parts.append("context %d of %d tokens" % (context_tokens, context_limit))
    elif context_tokens:
        parts.append("context %d tokens" % context_tokens)
    if tokens_in is not None and tokens_out is not None:
        cached = " (cached %d)" % tokens_cached if tokens_cached else ""
        parts.append("this turn: in %d%s out %d" % (tokens_in, cached, tokens_out))
    if cost_usd is not None:
        parts.append(("$%.2f" if cost_usd >= 1 else "$%.3f") % cost_usd)
    if elapsed_s is not None:
        parts.append("%.1f min elapsed" % (max(0.0, elapsed_s) / 60.0))
    return " | ".join(parts)


def _counters(session: Any) -> tuple:
    return (
        int(getattr(session, "_tokens_in", 0) or 0),
        int(getattr(session, "_tokens_cached", 0) or 0),
        int(getattr(session, "_tokens_out", 0) or 0),
        float(getattr(session, "_worker_cost_usd", 0.0) or 0.0),
    )


def begin_turn(session: Any) -> None:
    """A new user turn: the step count, the clock and the totals start again."""
    session._meter_state = {
        "steps": 0,
        "started": time.monotonic(),
        "base": _counters(session),
        "cost": 0.0,
        "cost_known": True,
    }


def _state(session: Any) -> dict:
    state = getattr(session, "_meter_state", None)
    if not isinstance(state, dict):
        begin_turn(session)
        state = session._meter_state
    return state


def note_step_cost(session: Any, cost_usd: Optional[float]) -> None:
    """Add the cost of one model call. None: the cost of that call is not known."""
    try:
        state = _state(session)
    except Exception:
        return
    try:
        cost = float(cost_usd)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        cost = float("nan")
    if cost != cost or cost in (float("inf"), float("-inf")):
        state["cost_known"] = False
    else:
        state["cost"] += max(0.0, cost)


def current_line(session: Any) -> str:
    """Count one step and give its line."""
    state = _state(session)
    state["steps"] += 1
    tokens_in, cached, tokens_out, worker_cost = _counters(session)
    base_in, base_cached, base_out, base_worker = state["base"]
    try:
        context_tokens = int(session._estimate_context_tokens())
    except Exception:
        context_tokens = None
    try:
        context_limit = int(session.active_context_limit())
    except Exception:
        context_limit = None
    cost = None
    if state["cost_known"]:
        cost = state["cost"] + max(0.0, worker_cost - base_worker)
    return meter_line(
        step=state["steps"],
        context_tokens=context_tokens,
        context_limit=context_limit,
        tokens_in=tokens_in - base_in,
        tokens_cached=cached - base_cached,
        tokens_out=tokens_out - base_out,
        cost_usd=cost,
        elapsed_s=time.monotonic() - state["started"],
    )


def _newest_tool_row(history: list) -> Optional[dict]:
    """The newest tool result of the step that just ran, or None."""
    for row in reversed(history):
        if not isinstance(row, dict):
            continue
        if row.get("role") == "tool" or row.get("_action_result"):
            return row if isinstance(row.get("content"), str) else None
        if row.get("role") == "assistant":
            return None
    return None


def stamp_step(session: Any) -> Iterator[Any]:
    """Put the meter line on the newest tool result. Yields one ``step_meter`` event."""
    try:
        if not enabled():
            return
        if str(getattr(session, "_task_profile", "") or "").upper() == "MICRO":
            return
        row = _newest_tool_row(getattr(session, "_history", None) or [])
        if row is None:
            return
        line = current_line(session)
        row["content"] = row["content"] + "\n\n" + line
        invalidate = getattr(session, "_invalidate_ctx_cache", None)
        if callable(invalidate):
            invalidate()
    except Exception:
        return
    from .conversation import ConvEvent

    yield ConvEvent("step_meter", {"line": line})
