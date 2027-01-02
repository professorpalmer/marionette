"""Identity + wiring tests for the TurnEconomy facade (PR1 facade, PR2 session wire)."""
from __future__ import annotations

import tempfile


from harness.compaction_advisor import (
    _HOT_NOW_RATIO,
    assess_layer_pressure,
)
from harness.context_budget import BudgetConfig, PERSISTED_OUTPUT_TAG, build_persisted_message, enforce_turn_budget
from harness.turn_economy import TurnEconomy

# Content above the shared offload floor (same margin as test_context_budget).
_GATE_FLOOR_CHARS = 12_500


def _economy(tmpdir: str, *, session_id: str = "sess-te", job_id: str | None = "job-te") -> TurnEconomy:
    return TurnEconomy(
        state_dir=tmpdir,
        session_id=session_id,
        job_id=job_id,
        config=BudgetConfig(max_result_chars=10, turn_budget_chars=3000, preview_chars=1500),
    )



def test_enforce_tool_batch_matches_enforce_turn_budget():
    with tempfile.TemporaryDirectory() as tmpdir:
        economy = _economy(tmpdir)
        messages_a = [
            {"role": "tool", "tool_call_id": "tc1", "content": "small content"},
            {"role": "tool", "tool_call_id": "tc2", "content": "b" * _GATE_FLOOR_CHARS},
        ]
        messages_b = [dict(m) for m in messages_a]

        out_facade = economy.enforce_tool_batch(messages_a)
        out_direct = enforce_turn_budget(
            messages_b,
            tmpdir,
            economy.config,
            savings_session_id="sess-te",
            savings_job_id="job-te",
        )
        assert out_facade is messages_a
        assert out_direct is messages_b
        assert PERSISTED_OUTPUT_TAG in messages_a[1]["content"]
        assert PERSISTED_OUTPUT_TAG in messages_b[1]["content"]
        # The reason is the limit of the whole step, not the size of this result.
        assert "together passed 3,000 characters" in messages_a[1]["content"]
        assert messages_a[0]["content"] == messages_b[0]["content"] == "small content"



def test_a_size_just_under_one_megabyte_reads_as_one():
    assert "1.0 MB" in build_persisted_message("", True, 1_048_575, "/x")


def test_advise_compaction_with_snapshot_matches_assess():
    economy = TurnEconomy(state_dir=".", session_id="s")
    budget = 1000
    snapshot = {
        "L0": {"bytes": int(budget * 4 * _HOT_NOW_RATIO), "entries": 1},
        "L1": {"bytes": 0, "entries": 0, "components": {}},
        "L2": {"bytes": 0, "entries": 0, "components": {}},
        "L3": {"bytes": 0, "entries": 0, "components": {}},
    }
    assert economy.advise_compaction(budget, snapshot=snapshot) == assess_layer_pressure(
        snapshot, budget
    )


    # AutoBudget stays on ConversationalSession (run_auto) but must not be
    # folded into TurnEconomy — covered by test_module_keeps_autobudget_out.
