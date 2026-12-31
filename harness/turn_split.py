"""Compaction inside an open turn: at the context limit, or in fixed steps.

A turn has no step limit, so a long one can grow past the compaction trigger.
``compact_inside_turn`` compacts it there, for each model.

The split in fixed steps is for local models and is off by default. A
fixed step count ignores the context window: a 1M-token local pilot was
compacted at about 30k tokens, every 24 steps. Set
``HARNESS_LOCAL_TURN_SPLIT_STEPS`` to N to compact a local pilot's turn every
N provider steps. The residual keeps the user's requests verbatim
(``harness.working_set``). Cloud models never split in fixed steps: a rewrite
below the trigger busts their prompt cache for nothing.
"""
from __future__ import annotations

import os

DEFAULT_LOCAL_SPLIT_STEPS = 0
SPLIT_ENV = "HARNESS_LOCAL_TURN_SPLIT_STEPS"


def local_turn_split_steps(session) -> int:
    """Steps per segment for this session's pilot; 0 means never split."""
    from .compaction_mixin import session_uses_local_pilot

    if not session_uses_local_pilot(session):
        return 0
    raw = (os.environ.get(SPLIT_ENV) or "").strip()
    try:
        steps = int(raw) if raw else DEFAULT_LOCAL_SPLIT_STEPS
    except ValueError:
        steps = DEFAULT_LOCAL_SPLIT_STEPS
    return max(steps, 0)


# A compaction that cannot help must not run again at each step.
_RETRY_GROWTH = 1.1


def over_trigger(session) -> bool:
    """True when the history of an open turn is at the compaction limit.

    The next requests do not fit much longer. A compaction now breaks the
    prompt cache one time. A refused request breaks it too, and costs a
    failed call before that.
    """
    from .compaction_mixin import compaction_trigger_tokens

    try:
        tokens = int(session._estimate_context_tokens())
        limit = compaction_trigger_tokens(
            int(session.active_context_limit()), getattr(session.pilot, "max_tokens", None))
        if tokens < limit:
            if tokens * _RETRY_GROWTH < limit:
                # The last compaction helped, so the next one is due at the limit again.
                session._turn_compaction_tried_at = 0
            return False
        tried_at = getattr(session, "_turn_compaction_tried_at", 0)
        # A model with another window has another limit, so the last try says nothing there.
        same_limit = getattr(session, "_turn_compaction_limit", limit) == limit
        if tried_at and same_limit and tokens < tried_at * _RETRY_GROWTH:
            return False
        session._turn_compaction_tried_at, session._turn_compaction_limit = tokens, limit
        return True
    except Exception:
        return False


def compact_inside_turn(session, step: int):
    """Compaction before a later step of an open turn, when one is due."""
    if split_due(step, local_turn_split_steps(session)):
        yield from session._maybe_compact_history(force=True)
    elif step > 0 and over_trigger(session):
        yield from session._maybe_compact_history()


def split_due(step: int, every: int) -> bool:
    return every > 0 and step > 0 and step % every == 0
