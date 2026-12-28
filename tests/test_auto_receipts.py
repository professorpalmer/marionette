"""Wave 5: calm full-auto operator receipt copy + terminal snapshot honesty."""
from __future__ import annotations


import pytest
from harness.auto_receipts import (
    format_auto_halt_receipt,
    format_auto_status_receipt,
)
from pmharness.bridge import BridgeResult


@pytest.fixture(autouse=True)
def _fast_swarm(monkeypatch):
    fake = lambda intent, **kw: BridgeResult(
        job_id="job_fake", status="complete", mode="analysis",
        num_artifacts=1, artifact_types=["finding"], summary="fake",
        artifacts=[{"type": "finding", "headline": "fake finding"}],
        adapter="local",
    )
    monkeypatch.setattr("harness.send_loop_phases.execute_intent", fake)
    monkeypatch.setattr("harness.conversation.execute_intent", fake)



def test_auto_status_receipt_never_implies_compaction_or_success():
    text = format_auto_status_receipt(3, {
        "tokens_used": 1000,
        "max_tokens": 50_000,
        "swarms_used": 1,
        "max_swarms": 20,
        "elapsed_s": 12,
    })
    assert text.startswith("Full-auto · cycle 3")
    assert "compact" not in text.lower()
    assert "done" not in text.lower()
    assert "executed" not in text.lower()
    assert "1/20 swarms" in text


def test_auto_halt_receipt_labels_are_truthful():
    snap = {
        "tokens_used": 800,
        "max_tokens": 50_000,
        "swarms_used": 1,
        "max_swarms": 20,
        "elapsed_s": 9,
    }
    finished = format_auto_halt_receipt("objective met and verified", snap)
    assert finished.startswith("Full-auto finished:")
    assert "objective met" in finished
    assert "compact" not in finished.lower()

    halted = format_auto_halt_receipt("swarm ceiling reached (3/3)", snap)
    assert halted.startswith("Full-auto halted:")
    assert "executed" not in halted.lower()
