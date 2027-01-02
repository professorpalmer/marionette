"""Tell the work of the user from the work of the agent, for "Edit message".

The restore of an edited message takes back what the agent did. A file that
changed while the agent did not work belongs to the user and stays
(idea from Codex ``fileCheckpoint.ts``, Apache-2.0).
"""
from __future__ import annotations

import functools
from typing import Any

from .diag import note


def _mark(session: Any, working: bool) -> None:
    if getattr(session, "_agent_works", False) is working:
        return
    session._agent_works = working
    try:
        store = session._checkpoint_store_for_repo()
        if store is not None:
            store.note_agent_work(working, session_id=session.harness_session_id or None)
    except Exception as exc:
        note("agent_work.mark", exc)


def agent_starts(session: Any) -> None:
    """Call before an action that can change files. The first call of a turn does the work."""
    _mark(session, True)


def agent_stops(session: Any) -> None:
    """Call at the end of a turn."""
    _mark(session, False)


def while_agent_works(method: Any) -> Any:
    """For a method that changes files and can run between two turns (a worker patch)."""
    @functools.wraps(method)
    def run(session: Any, *args: Any, **kwargs: Any) -> Any:
        in_turn = getattr(session, "_agent_works", False)
        agent_starts(session)
        try:
            return method(session, *args, **kwargs)
        finally:
            if not in_turn:
                agent_stops(session)
    return run
