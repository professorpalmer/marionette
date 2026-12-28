"""Tests for read-only L0-L3 memory layer snapshot helpers."""
import os

from harness.memory_layers import (
    measure_l1_session,
    measure_l2_workspace,
)
from harness.spill_registry import register_spill



def test_l1_reflects_registered_spill(tmp_path):
    state = str(tmp_path)
    path = os.path.join(state, "pmharness-results", "call1.txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("spilled content")
    register_spill(state, "sess1", "call1", path, len("spilled content"))

    layer = measure_l1_session(state, "sess1")
    assert layer["bytes"] > 0
    assert layer["entries"] >= 1
    assert layer["components"]["spill_entries"] >= 1


def test_l2_missing_stores_return_zeros(tmp_path):
    layer = measure_l2_workspace(str(tmp_path), repo=str(tmp_path))
    assert layer == {"bytes": 0, "entries": 0, "components": {}}



def test_l1_turn_context_lines_counted(tmp_path):
    state = str(tmp_path)
    from harness.turn_context import record_turn_context

    record_turn_context(state, "s1", 1, repo=str(tmp_path))
    record_turn_context(state, "s1", 2, repo=str(tmp_path))
    layer = measure_l1_session(state, "s1")
    assert layer["components"]["turn_context_lines"] == 2
    assert layer["bytes"] > 0
