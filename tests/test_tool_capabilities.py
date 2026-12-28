from __future__ import annotations

from harness.tool_capabilities import (
    MUTATING_KINDS,
    plan_mode_blocks,
)



def test_mutating_kinds_are_plan_blocked():
    for kind in MUTATING_KINDS:
        assert plan_mode_blocks(kind) is True
