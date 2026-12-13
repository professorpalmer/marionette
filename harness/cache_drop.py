"""Notice when the prompt cache drops between two pilot requests.

A request that reads almost nothing of what the previous request read or
wrote lost its cached prefix: the whole prompt is billed at the full input
price again, and nothing on the screen says so. After each pilot call this
module compares the cache read with the reusable prefix of the previous
call (its read plus its write). A drop gives one ``prompt_cache_drop`` event
with a likely cause, and the turn receipt lists the drops of the turn.

Causes, first match wins:
- ``history_rewritten``: the history got shorter (a compaction or an edit).
- ``model_changed``: the pilot model changed.
- ``idle``: more than five minutes passed, so the cache entry can expire.
- ``unattributed``: none of these. A changed system prompt, a changed tool
  list, a provider that drops cache markers, or a marker out of reach.

The check needs a provider that reports cache counts: a call with no cache
field in its meta is not compared and does not move the baseline. It reads
and changes no request. The idea is from OpenClaw (MIT); the code is ours.
Stdlib only. Nothing here can raise into the turn.
"""
from __future__ import annotations

import time
from typing import Any, Dict, Iterator, List, Optional

MIN_PREFIX_TOKENS = 1024
DROP_RATIO = 0.05
MIN_LOSS_TOKENS = 1000
IDLE_SECONDS = 300.0
MAX_TURN_DROPS = 20

_STATE = "_cache_drop_state"
_PENDING = "_cache_drop_pending"
_TURN = "_cache_drops_turn"


def _count(meta: Dict[str, Any], key: str) -> Optional[int]:
    if key not in meta:
        return None
    try:
        value = float(meta.get(key) or 0)
    except (TypeError, ValueError):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return max(0, int(value))


def find_drop(
    prev: Optional[Dict[str, Any]], read: int, *, history_len: int, model: str, now: float
) -> Optional[Dict[str, Any]]:
    """The drop record when *read* lost the prefix of *prev*, else None."""
    if not prev:
        return None
    reusable = int(prev.get("read", 0)) + int(prev.get("write", 0))
    if reusable < MIN_PREFIX_TOKENS:
        return None
    lost = reusable - read
    if read >= reusable * DROP_RATIO or lost < MIN_LOSS_TOKENS:
        return None
    if history_len < int(prev.get("history_len", 0)):
        cause = "history_rewritten"
    elif model != str(prev.get("model", "")):
        cause = "model_changed"
    elif now - float(prev.get("at", now)) > IDLE_SECONDS:
        cause = "idle"
    else:
        cause = "unattributed"
    return {"cause": cause, "previous_prefix_tokens": reusable, "cache_read_tokens": read,
            "lost_tokens": lost}


def observe(session: Any, meta: Any, *, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Compare one pilot call with the previous one. Never raises."""
    try:
        if not isinstance(meta, dict):
            return None
        read = _count(meta, "cache_read_tokens")
        write = _count(meta, "cache_write_tokens")
        if read is None and write is None:
            return None
        read = read or 0
        write = write or 0
        now = time.time() if now is None else now
        history_len = len(getattr(session, "_history", None) or [])
        try:
            model = str(getattr(getattr(session, "pilot", None), "model", "") or "")
        except Exception:
            model = ""
        drop = find_drop(getattr(session, _STATE, None), read,
                         history_len=history_len, model=model, now=now)
        setattr(session, _STATE, {"read": read, "write": write, "history_len": history_len,
                                  "model": model, "at": now})
        if drop is None:
            return None
        pending: List[Dict[str, Any]] = list(getattr(session, _PENDING, None) or [])
        pending.append(drop)
        setattr(session, _PENDING, pending[-MAX_TURN_DROPS:])
        turn: List[Dict[str, Any]] = list(getattr(session, _TURN, None) or [])
        turn.append(drop)
        setattr(session, _TURN, turn[-MAX_TURN_DROPS:])
        return drop
    except Exception:
        return None


def begin_turn(session: Any) -> None:
    try:
        setattr(session, _TURN, [])
    except Exception:
        pass


def turn_drops(session: Any) -> List[Dict[str, Any]]:
    return list(getattr(session, _TURN, None) or [])


def drain_events(session: Any) -> Iterator[Any]:
    """Yield one ``prompt_cache_drop`` event for each drop not yet shown."""
    try:
        pending = list(getattr(session, _PENDING, None) or [])
        setattr(session, _PENDING, [])
    except Exception:
        return
    if not pending:
        return
    from .conversation import ConvEvent

    for drop in pending:
        yield ConvEvent("prompt_cache_drop", dict(drop))
