"""Tests for shared tool-output offload savings gate."""
from __future__ import annotations



from harness.context_budget import BudgetConfig, maybe_persist_result
from harness.offload_policy import (
    MIN_TOOL_RESULT_TOKENS,
    should_offload,
)
from harness.tool_output_savings import (
    CHARS_PER_TOKEN,
    estimate_tokens,
)


def _above_floor_chars(extra_tokens: int = 500) -> int:
    return (MIN_TOOL_RESULT_TOKENS + extra_tokens) * CHARS_PER_TOKEN



def test_env_overrides(monkeypatch):
    original = _above_floor_chars(1000)
    replacement = 500
    monkeypatch.setenv("HARNESS_OFFLOAD_MIN_TOKENS", "5000")
    assert not should_offload(original, replacement)

    monkeypatch.delenv("HARNESS_OFFLOAD_MIN_TOKENS", raising=False)
    monkeypatch.setenv("HARNESS_OFFLOAD_MARGIN", "0.5")
    replacement = int(original * 0.6)
    assert not should_offload(original, replacement)



def test_offload_floor_aligned_with_max_result_chars(tmp_path, monkeypatch):
    """Content over max_result_chars must be eligible to spill (no dead band).

    Regression: MIN_TOOL_RESULT_TOKENS=3000 (~12k chars) fought the default
    max_result_chars=8000, so 8k–12k results stayed full in context.
    """
    monkeypatch.delenv("HARNESS_OFFLOAD_MIN_TOKENS", raising=False)
    monkeypatch.delenv("HARNESS_MAX_TOOL_RESULT_CHARS", raising=False)

    assert MIN_TOOL_RESULT_TOKENS * CHARS_PER_TOKEN <= 8000

    config = BudgetConfig(max_result_chars=8000, turn_budget_chars=48000)
    # Just over the char threshold, previously below the old 3000-token floor.
    mid_band = "m" * 9000
    assert len(mid_band) > config.max_result_chars
    assert estimate_tokens(len(mid_band)) < 3000

    result = maybe_persist_result(mid_band, "tc-mid", str(tmp_path), config)
    assert "<persisted-output>" in result
    assert (tmp_path / "pmharness-results" / "tc-mid.txt").exists()
