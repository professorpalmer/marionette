"""Tests for layer-pressure compaction advisor."""

import pytest

from types import SimpleNamespace

from harness.compaction_advisor import (
    _HOT_L1_COMBO_RATIO,
    _HOT_NOW_RATIO,
    _HOT_SOON_RATIO,
    _L1_PRESSURE_BYTES,
    ack_manual_compaction,
    apply_manual_compaction_ack,
    assess_layer_pressure,
)
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.memory_layers import record_memory_layer_snapshot


@pytest.fixture(autouse=True)
def _allow_small_fixture_compaction(monkeypatch):
    # Advisor fixtures use tiny budgets; quality-guard floors are covered
    # separately. Floor=0 lets the advisor path reach the compacting event.
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)



class _MockPilot:
    name = "mock"

    def __init__(self, return_text="summary"):
        self.return_text = return_text

    def chat(self, messages, tools=None, system=None):
        return type("R", (), {"text": self.return_text, "error": "", "tokens_out": 1})()

    def complete(self, prompt, system=None):
        return type("R", (), {"text": self.return_text, "error": "", "tokens_out": 1})()


def _snapshot(l0_bytes: int, l1_bytes: int = 0, l3_before: int = 0, l3_after: int = 0) -> dict:
    l3_components = {}
    if l3_before or l3_after:
        l3_components = {
            "compaction_chars_before": l3_before,
            "compaction_chars_after": l3_after,
        }
    return {
        "L0": {"bytes": l0_bytes, "entries": 1},
        "L1": {"bytes": l1_bytes, "entries": 0, "components": {}},
        "L2": {"bytes": 0, "entries": 0, "components": {}},
        "L3": {"bytes": max(0, l3_before - l3_after), "entries": 0, "components": l3_components},
        "snapshot_at": "2026-07-06T12:00:00+00:00",
    }


@pytest.mark.parametrize("l0_ratio, l1_bytes, expect", [
    pytest.param(_HOT_NOW_RATIO - 0.01, 0, {"level_not": "now"}, id="hot-now-below"),
    pytest.param(_HOT_NOW_RATIO, 0, {
        "equal": {"level": "now", "needs_intervention": True,
                  "budget_kind": "percent", "budget_tokens": 0},
        "warning_is_first_reason": True,
    }, id="hot-now-at"),
    pytest.param(_HOT_SOON_RATIO - 0.01, 0, {
        "equal": {"level": "none", "needs_intervention": False, "warning_reason": ""},
    }, id="hot-soon-below"),
    pytest.param(_HOT_SOON_RATIO, 0, {
        "equal": {"level": "soon", "needs_intervention": True,
                  "budget_kind": "percent", "budget_tokens": 0},
        "reason": "hot context",
        "warning": "hot context",
    }, id="hot-soon-at"),
    pytest.param(_HOT_L1_COMBO_RATIO, _L1_PRESSURE_BYTES, {
        "equal": {"level": "none"},
    }, id="l1-pressure-below-bytes"),
    pytest.param(_HOT_L1_COMBO_RATIO, _L1_PRESSURE_BYTES + 1, {
        "equal": {"level": "soon"},
        "l1_over_cap": True,
        "reason": "session state exceeds 5 MB",
    }, id="l1-pressure-promotes-none-to-soon"),
])
def test_layer_pressure_level(l0_ratio, l1_bytes, expect):
    budget = 1000
    l0 = int(budget * 4 * l0_ratio)
    advice = assess_layer_pressure(_snapshot(l0, l1_bytes=l1_bytes), budget)
    for key, value in expect.get("equal", {}).items():
        assert advice[key] == value, key
    if "level_not" in expect:
        assert advice["level"] != expect["level_not"]
    if expect.get("warning_is_first_reason"):
        assert advice["reasons"]
        assert advice["warning_reason"] == advice["reasons"][0]
    if "reason" in expect:
        assert expect["reason"] in advice["reasons"][0]
    if "warning" in expect:
        assert expect["warning"] in advice["warning_reason"]
    if expect.get("l1_over_cap"):
        assert advice["l1_bytes"] > _L1_PRESSURE_BYTES



def test_malformed_snapshot_returns_none():
    assert assess_layer_pressure({}, 1000)["level"] == "none"
    assert assess_layer_pressure({"L0": "bad"}, 1000)["level"] == "none"
    assert assess_layer_pressure(_snapshot(100), 0)["level"] == "none"
    assert assess_layer_pressure(None, 1000)["level"] == "none"  # type: ignore[arg-type]
    assert assess_layer_pressure({"L0": {"bytes": "x"}}, 1000)["level"] == "none"



def test_manual_ack_clears_intervention_until_history_grows():
    """Successful Compact Now hides Needs attention until history fingerprint moves."""
    pilot = SimpleNamespace(
        _history=[{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
        * 3,
        _estimate_context_tokens=lambda: 100,
    )
    advice = {
        "compaction_advice": {
            "level": "now",
            "needs_intervention": True,
            "warning_reason": "hot",
            "reasons": ["hot_ratio"],
            "hot_ratio": 0.92,
            "l1_bytes": 1,
            "l3_reclaimed_bytes": 0,
        }
    }
    ack_manual_compaction(pilot, reason="ok")
    cleared = apply_manual_compaction_ack(advice, pilot)
    body = cleared["compaction_advice"]
    assert body["needs_intervention"] is False
    assert body["level"] == "none"
    assert body["acked_manual_compact"] is True
    assert body["warning_reason"] == ""
    assert body["budget_kind"] == ""
    assert body["budget_tokens"] == 0

    pilot._history = list(pilot._history) + [{"role": "user", "content": "more"}]
    pilot._estimate_context_tokens = lambda: 140
    again = apply_manual_compaction_ack(advice, pilot)
    assert again["compaction_advice"]["needs_intervention"] is True
    assert again["compaction_advice"]["level"] == "now"



def test_failed_compact_ack_keeps_needs_attention():
    """409 / no-op Compact Now must not clear Needs attention under pressure."""
    pilot = SimpleNamespace(
        _history=[{"role": "user", "content": "x" * 4000}] * 8,
        _estimate_context_tokens=lambda: 20_000,
    )
    advice = {
        "compaction_advice": {
            "level": "now",
            "needs_intervention": True,
            "warning_reason": "hot",
            "reasons": ["hot_ratio"],
            "hot_ratio": 0.85,
            "l1_bytes": 1,
            "l3_reclaimed_bytes": 0,
        }
    }
    for reason in (
        "no_compactable_history",
        "below_min_compactable",
        "summary_rejected",
    ):
        ack_manual_compaction(pilot, reason=reason)
        assert getattr(pilot, "_compaction_advice_ack", None) is None
        kept = apply_manual_compaction_ack(advice, pilot)
        body = kept["compaction_advice"]
        assert body["needs_intervention"] is True
        assert body["level"] == "now"
        assert not body.get("acked_manual_compact")



def _journal_now_snapshot(tmp_path, budget: int = 1000):
    snap = _snapshot(int(budget * 4 * (_HOT_NOW_RATIO + 0.01)))
    record_memory_layer_snapshot(str(tmp_path), "advisor-trigger", 1, snap)



def test_advisor_compaction_proactive_at_now_below_soft_trigger(monkeypatch, tmp_path):
    """With HARNESS_ADVISOR_COMPACTION on, level now forces compaction promptly."""
    cfg = HarnessConfig(max_context_tokens=1000, state_dir=str(tmp_path))
    session = ConversationalSession(cfg)
    session.harness_session_id = "advisor-trigger"
    session._history[0]["content"] = "system prompt"
    session.pilot = _MockPilot()  # type: ignore[assignment]
    for i in range(8):
        session._history.append({"role": "user", "content": f"user turn {i}"})
        session._history.append({"role": "assistant", "content": f"assistant turn {i}"})
    tokens = session._estimate_context_tokens()
    assert tokens < 650
    _journal_now_snapshot(tmp_path)

    monkeypatch.setenv("HARNESS_ADVISOR_COMPACTION", "1")
    events = list(session._maybe_compact_history())
    assert len(events) >= 1
    assert events[0].kind == "compacting"

    monkeypatch.setenv("HARNESS_ADVISOR_COMPACTION", "0")
    session2 = ConversationalSession(cfg)
    session2.harness_session_id = "advisor-trigger"
    session2._history = list(session._history)
    session2.pilot = _MockPilot()  # type: ignore[assignment]
    assert list(session2._maybe_compact_history()) == []



def test_large_window_absolute_soon_fires_before_ratio(monkeypatch):
    """An operator soon budget of 150k fires on a 1M window at 160k."""
    monkeypatch.setenv("HARNESS_ADVISOR_SOON_TOKENS", "150000")
    budget = 1_000_000
    l0_bytes = 160_000 * 4
    advice = assess_layer_pressure(_snapshot(l0_bytes), budget)
    assert advice["level"] == "soon"
    assert "150000 tokens on a large window" in advice["reasons"][0]
    assert advice["budget_kind"] == "absolute"
    assert advice["budget_tokens"] == 150_000


def test_large_window_absolute_now_fires_at_270k(monkeypatch):
    monkeypatch.setenv("HARNESS_ADVISOR_NOW_TOKENS", "270000")
    budget = 1_000_000
    l0_bytes = 280_000 * 4
    advice = assess_layer_pressure(_snapshot(l0_bytes), budget)
    assert advice["level"] == "now"
    assert "270000 tokens on a large window" in advice["reasons"][0]
    assert advice["budget_kind"] == "absolute"
    assert advice["budget_tokens"] == 270_000



def test_default_1m_window_compacts_at_the_window_trigger(monkeypatch, tmp_path):
    """No operator budget: a 1M session at 300k billed keeps its history; past 75% it compacts."""
    monkeypatch.delenv("HARNESS_ADVISOR_COMPACTION", raising=False)
    monkeypatch.delenv("HARNESS_ADVISOR_NOW_TOKENS", raising=False)
    cfg = HarnessConfig(max_context_tokens=1_000_000, state_dir=str(tmp_path))

    def _session(prompt_tokens):
        session = ConversationalSession(cfg)
        session.harness_session_id = "advisor-window-default"
        session.config.max_context_tokens_pinned = True
        session._history[0]["content"] = "system prompt"
        session.pilot = _MockPilot()  # type: ignore[assignment]
        for i in range(40):
            session._history.append({"role": "user", "content": f"user turn {i} " + "u" * 400})
            session._history.append({"role": "assistant", "content": f"assistant turn {i} " + "a" * 400})
        session._last_prompt_tokens = prompt_tokens
        session._last_prompt_heuristic = session._estimate_context_tokens_for_list(session._history)
        return session

    record_memory_layer_snapshot(str(tmp_path), "advisor-window-default", 1, _snapshot(40_000))
    assert list(_session(300_000)._maybe_compact_history()) == []
    events = list(_session(760_000)._maybe_compact_history())
    assert events and events[0].kind == "compacting"
