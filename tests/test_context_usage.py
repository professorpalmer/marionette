"""Tests for REAL-preferring live context estimation.

These mirror test_compaction.py::test_estimate_context_tokens_grows and
::test_context_usage, but focus on the behavior added so the compaction
trigger + composer % meter track the driver's actual billed prompt tokens
(self._last_prompt_tokens) instead of the chars//4 heuristic, while keeping
the offline-safe chars//4 fallback intact.
"""

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession

_GOOD_SUMMARY = (
    "## Historical Task Snapshot\n"
    "Context-usage fixture summary seeded past the degenerate-char floor.\n"
    "## Resolved\nTrigger path exercised.\n"
    "## Pending / Open Questions\nNone.\n"
    "## Key Facts / Decisions / Files\ntests/test_context_usage.py\n"
)


@pytest.fixture(autouse=True)
def _allow_small_fixture_compaction(monkeypatch):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)


class MockDriverResponse:
    def __init__(self, text="", error=None, tokens_out=10, tokens_in=0, meta=None):
        self.text = text
        self.error = error
        self.tokens_out = tokens_out
        self.tokens_in = tokens_in
        self.meta = meta or {}


class MockPilot:
    name = "mock"

    def __init__(self, return_text=_GOOD_SUMMARY):
        self.return_text = return_text
        self.chat_calls = []
        self.complete_calls = []

    def chat(self, messages, tools=None, system=None):
        self.chat_calls.append((messages, system))
        return MockDriverResponse(text=self.return_text)

    def complete(self, prompt, system=None):
        self.complete_calls.append((prompt, system))
        return MockDriverResponse(text=self.return_text)


def _session(budget=1000):
    cfg = HarnessConfig(max_context_tokens=budget)
    s = ConversationalSession(cfg)
    s._history[0]["content"] = "sys"
    return s



def test_compaction_trigger_fires_on_real_value(monkeypatch):
    """The 75% trigger must fire based on the larger (real) value even when the
    chars//4 heuristic alone is well under the trigger."""
    # Tiny middle cannot clear degenerate/reduction floors; relax those so this
    # test stays focused on the real-token trigger.
    monkeypatch.setattr("harness.compaction_mixin.MIN_SUMMARY_SEED_CHARS", 1)
    monkeypatch.setattr("harness.compaction_mixin.MAX_REDUCTION_RATIO", 1000.0)

    s = _session(budget=1000)  # trigger = 750
    s.pilot = MockPilot("Fixed mock summary")  # type: ignore

    # A tiny history: heuristic is far below the 750 trigger.
    for i in range(4):
        s._history.append({"role": "user", "content": f"m{i}"})
        s._history.append({"role": "assistant", "content": f"r{i}"})
    heuristic = s._estimate_context_tokens_for_list(s._history)
    assert heuristic < 750  # would NOT compact on the heuristic alone

    # But the driver reported a real prompt size above the trigger.
    s._last_prompt_tokens = 900
    assert s._estimate_context_tokens() >= 750

    events = list(s._maybe_compact_history())
    assert len(events) == 2
    assert events[0].kind == "compacting"
    assert events[1].kind == "compaction"



def test_context_usage_limit_follows_live_driver_when_unpinned(monkeypatch):
    monkeypatch.setenv("PMHARNESS_OR_LIVE_WINDOWS", "0")
    import pmharness.registry as reg
    monkeypatch.setattr(reg, "_CW_MEM", None, raising=False)
    monkeypatch.setattr(
        "harness.providers.build_pilot",
        lambda driver: MockPilot(),
    )
    monkeypatch.setattr(
        reg,
        "context_window",
        lambda driver, default=200000: 1_000_000 if driver == "glm-5.3" else default,
    )
    cfg = HarnessConfig(driver="glm-5.3", max_context_tokens=128000)
    cfg.max_context_tokens_pinned = False
    s = ConversationalSession(cfg)
    s._history[0]["content"] = "sys"
    usage = s.get_context_usage()
    assert usage["limit"] == 1000000
    assert cfg.max_context_tokens == 1000000
