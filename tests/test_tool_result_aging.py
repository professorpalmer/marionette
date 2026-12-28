from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.tool_result_aging import (
    cache_is_cold,
    maybe_age_session_tool_results,
)

BIG = "x" * 3000


def _round(i: int, content: str = BIG, name: str = "read_file") -> list:
    call_id = f"call_{i}"
    return [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": call_id, "content": content},
    ]


def _history(rounds: int, **kw) -> list:
    out = [{"role": "user", "content": "start"}]
    for i in range(rounds):
        out += _round(i, **kw)
    out.append({"role": "assistant", "content": "done"})
    return out


def _tool_contents(history: list) -> dict:
    return {m["tool_call_id"]: m["content"] for m in history if m.get("role") == "tool"}



class _Driver:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def cache_snapshot(self):
        return self.snapshot


def _snap(started, ttl=300, reason=""):
    return SimpleNamespace(started=started, ttl_seconds=ttl, reason=reason, cached_tokens=10)


def test_cache_gate():
    session = SimpleNamespace(pilot=_Driver(_snap(100.0)))
    assert not cache_is_cold(session, 1000.0)  # no request yet: unknown
    session._last_provider_request_at = 100.0
    assert not cache_is_cold(session, 399.0)  # warm
    assert cache_is_cold(session, 400.0)
    session.pilot = _Driver(None)
    assert cache_is_cold(session, 101.0)
    session.pilot = _Driver(_snap(100.0, reason="unsupported"))
    assert not cache_is_cold(session, 399.0)
    assert cache_is_cold(session, 400.0)
    session.pilot = object()
    assert not cache_is_cold(session, 399.0)
    assert cache_is_cold(session, 400.0)


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_TOOL_RESULT_AGING", raising=False)
    s = ConversationalSession(HarnessConfig(
        repo=str(tmp_path), driver="stub-oracle-v2", state_dir=str(tmp_path / "state"),
    ))
    s._history = s._history[:1] + _history(8)
    return s


def test_session_ages_only_when_cold(session):
    session.pilot = _Driver(_snap(100.0))
    session._last_provider_request_at = 100.0
    assert maybe_age_session_tool_results(session, clock=lambda: 200.0) is None
    assert _tool_contents(session._history)["call_0"] == BIG
    payload = maybe_age_session_tool_results(session, clock=lambda: 500.0)
    assert payload["aged_results"] == 2
    assert payload["chars_reclaimed"] > 5000
    assert payload["after_tokens"] < payload["before_tokens"]
    assert session._tool_results_aged == {"call_0", "call_1"}


def test_aged_set_is_monotonic_and_persisted(session):
    session.pilot = _Driver(None)
    session._last_provider_request_at = 0.0
    maybe_age_session_tool_results(session, clock=lambda: 1.0)
    first = _tool_contents(session._history)
    session._history.append({"role": "user", "content": "more"})
    for i in range(10, 13):
        session._history += _round(i)
    maybe_age_session_tool_results(session, clock=lambda: 2.0)
    assert session._tool_results_aged == {"call_0", "call_1", "call_2", "call_3", "call_4"}
    later = _tool_contents(session._history)
    assert later["call_0"] == first["call_0"] and later["call_1"] == first["call_1"]
    data = json.loads(json.dumps(session.export_transcript_data()))
    assert set(data["tool_results_aged"]) == session._tool_results_aged
    other = ConversationalSession(HarnessConfig(
        repo=session.config.repo, driver="stub-oracle-v2", state_dir=session.state_dir,
    ))
    other.load_history(data)
    assert other._tool_results_aged == session._tool_results_aged
    assert other.export_history() == session.export_history()



def test_session_drops_earlier_turn_reasoning_on_a_cold_cache(session):
    session._history.insert(2, {"role": "assistant", "content": "", "reasoning_content": "think " * 500,
                                "tool_calls": []})
    session._history.append({"role": "user", "content": "next ask"})
    session.pilot = _Driver(_snap(100.0))
    session._last_provider_request_at = 100.0
    assert maybe_age_session_tool_results(session, clock=lambda: 200.0) is None
    payload = maybe_age_session_tool_results(session, clock=lambda: 500.0)
    assert payload["reasoning_chars_dropped"] == 3000
    assert session._history[2]["reasoning_content"] == ""
