"""Auto-distill's hidden pilot call stays bounded and needs real new signal."""
from __future__ import annotations

import tempfile

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.wiki_distill import DISTILL_MIN_NEW_TOOL_CALLS


def _session(monkeypatch):
    s = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp()))
    s._auto_distill = True
    calls = []
    monkeypatch.setattr(s, "distill", lambda: calls.append(1) or {"status": "ok"})
    return s, calls



def test_a_bare_turn_does_not_trigger_a_distill_call(monkeypatch):
    s, calls = _session(monkeypatch)
    s._turn_count += 1
    assert s._maybe_auto_distill() is None
    s._total_tool_calls += DISTILL_MIN_NEW_TOOL_CALLS
    s._maybe_auto_distill()
    assert calls == [1]
    s._turn_count += 1
    s._session_findings.append({"type": "finding", "claim": "x"})
    s._maybe_auto_distill()
    assert calls == [1, 1]


def _local_session(monkeypatch):
    s = ConversationalSession(HarnessConfig(driver="local:host/model", state_dir=tempfile.mkdtemp()))
    s._auto_distill = True
    calls = []
    monkeypatch.setattr(s, "distill", lambda: calls.append(1) or {"status": "ok"})
    return s, calls



def test_a_local_pilot_can_opt_back_in(monkeypatch):
    monkeypatch.setenv("HARNESS_LOCAL_AUTO_DISTILL", "1")
    s, calls = _local_session(monkeypatch)
    s._total_tool_calls += DISTILL_MIN_NEW_TOOL_CALLS
    s._maybe_auto_distill()
    assert calls == [1]
