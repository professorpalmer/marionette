"""Focused tests for grok-build-style history compaction quality guards."""
from __future__ import annotations

import pytest

from harness.compaction_mixin import (
    MAX_REDUCTION_RATIO,
)
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


@pytest.fixture(autouse=True)
def _summarizer_residual_path(monkeypatch):
    monkeypatch.setenv("HARNESS_COMPACTION_RESIDUAL", "summary")


# Long enough to clear MIN_SUMMARY_SEED_CHARS while still shrinking a fat middle.
_GOOD_SUMMARY = (
    "## Historical Task Snapshot\n"
    "Continue implementing compaction quality guards for Marionette history.\n"
    "## Resolved\n"
    "Located _maybe_compact_history and the summarizer call path.\n"
    "## Pending / Open Questions\n"
    "None for this focused verification pass.\n"
    "## Key Facts / Decisions / Files\n"
    "harness/compaction_mixin.py owns the guards; tests live beside it.\n"
)


class _RecordingPilot:
    def fork_for_compaction(self, *, model):
        from copy import copy
        local = copy(self)
        if model:
            local.model = model
        return local

    name = "recording-pilot"

    def __init__(self, return_text: str = _GOOD_SUMMARY, model: str = "session-model"):
        self.return_text = return_text
        self.model = model
        self.chat_calls: list[tuple] = []
        self.models_seen: list[str] = []

    def chat(self, messages, tools=None, system=None):
        self.chat_calls.append((messages, system))
        self.models_seen.append(self.model)
        return type("R", (), {"text": self.return_text, "error": None, "tokens_out": 1})()

    def complete(self, prompt, system=None):
        self.models_seen.append(self.model)
        return type("R", (), {"text": self.return_text, "error": None, "tokens_out": 1})()


def _fat_history(session: ConversationalSession, *, pairs: int = 40, pad: int = 400) -> None:
    session._history[0]["content"] = "sys"
    for i in range(pairs):
        session._history.append({
            "role": "user",
            "content": f"User message {i}: " + ("A" * pad),
        })
        session._history.append({
            "role": "assistant",
            "content": f"Assistant message {i}: " + ("B" * pad),
        })


def _session(budget: int = 20000) -> ConversationalSession:
    cfg = HarnessConfig(max_context_tokens=budget)
    session = ConversationalSession(cfg)
    return session



def test_insufficient_reduction_rejected(monkeypatch):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 1)
    # Force the summary to look "large" vs the middle so reduction fails.
    monkeypatch.setattr("harness.compaction_mixin.MAX_REDUCTION_RATIO", 0.01)

    session = _session(budget=2000)
    session.pilot = _RecordingPilot(return_text=_GOOD_SUMMARY)  # type: ignore[assignment]
    _fat_history(session, pairs=12, pad=200)
    original = list(session._history)

    events = list(session._maybe_compact_history(force=True))

    assert any(e.kind == "compacting" for e in events)
    # Rejected reductions must still emit a terminal compaction so the UI
    # clears "Summarizing chat context" (otherwise Waiting on provider sticks).
    aborted = [e for e in events if e.kind == "compaction"]
    assert len(aborted) == 1
    assert aborted[0].data.get("aborted") is True
    assert aborted[0].data.get("reason") == "insufficient_reduction"
    assert aborted[0].data.get("after_tokens") == aborted[0].data.get("before_tokens")
    assert session._history == original
    assert MAX_REDUCTION_RATIO == 0.8
    # Zero reclamation counts toward Hermes-style thrash strikes.
    assert int(aborted[0].data.get("thrash_strikes") or 0) >= 1
    assert int(getattr(session, "_compaction_ineffective_count", 0) or 0) >= 1



def test_min_floor_check_exception_fails_closed(monkeypatch):
    """Exception in the min-compactable path must refuse, not call the LLM."""
    session = _session(budget=2000)
    pilot = _RecordingPilot(return_text=_GOOD_SUMMARY)
    session.pilot = pilot  # type: ignore[assignment]
    _fat_history(session, pairs=12, pad=200)
    original = list(session._history)

    def _boom():
        raise RuntimeError("floor check failed")

    monkeypatch.setattr("harness.compaction_mixin._min_compactable_tokens", _boom)
    events = list(session._maybe_compact_history(force=True))

    assert events == []
    assert pilot.chat_calls == []
    assert session._history == original
    attempt = getattr(session, "_last_compaction_attempt", {}) or {}
    assert attempt.get("reason") == "below_min_compactable"
    assert attempt.get("detail") == "min_floor_check_failed"


def test_insufficient_reduction_check_exception_fails_closed(monkeypatch):
    """Exception estimating summary tokens must abort, not inject the summary."""
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 1)
    session = _session(budget=2000)
    pilot = _RecordingPilot(return_text=_GOOD_SUMMARY)
    session.pilot = pilot  # type: ignore[assignment]
    _fat_history(session, pairs=12, pad=200)
    original = list(session._history)

    real_estimate = session._estimate_context_tokens_for_list
    calls = {"n": 0}

    def _flaky(history_list):
        calls["n"] += 1
        # After the summarizer returns, reduction guard estimates [summary_msg].
        if (
            isinstance(history_list, list)
            and len(history_list) == 1
            and history_list[0].get("_compressed_summary")
        ):
            raise RuntimeError("reduction check failed")
        return real_estimate(history_list)

    monkeypatch.setattr(session, "_estimate_context_tokens_for_list", _flaky)
    events = list(session._maybe_compact_history(force=True))

    assert pilot.chat_calls  # summarizer ran
    aborted = [e for e in events if e.kind == "compaction"]
    assert len(aborted) == 1
    assert aborted[0].data.get("aborted") is True
    assert aborted[0].data.get("reason") == "insufficient_reduction"
    assert session._history == original
    attempt = getattr(session, "_last_compaction_attempt", {}) or {}
    assert attempt.get("detail") == "insufficient_reduction_check_failed"
