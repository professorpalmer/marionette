"""Dispatch dedupe + objective fingerprint (twin implement / platform lock)."""
from __future__ import annotations

from types import SimpleNamespace

from harness.pilot_guards import (
    TurnGuardState,
    check_loop_guard,
    record_action_execution,
)



def test_loop_guard_blocks_second_identical_implement():
    state = TurnGuardState()
    act = SimpleNamespace(
        kind="run_implement",
        goal="Complete rewrite of translator.py",
        roles=[],
        repo="",
        arguments={},
    )
    record_action_execution(state, "run_implement", act)
    verdict = check_loop_guard(state, "run_implement", act)
    assert verdict.suppress is True
    assert verdict.reason in ("loop", "loop_replay")
