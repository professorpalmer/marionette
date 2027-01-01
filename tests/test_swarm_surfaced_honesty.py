from __future__ import annotations

"""Swarm honesty: promotion needs positive evidence, counts describe what is shown.

Covers the three coupled surfaces:
- ``_promote_degraded_prose`` never launders a tagged failure into a finding.
- ``BridgeResult`` counts always describe the surfaced compact artifact list.
- ``dispatch_swarm_action`` reports the surfaced count/adapter, never the raw ones.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from harness.pilot import PilotAction
from harness.send_loop_dispatch import dispatch_swarm_action
from pmharness.bridge import (
    _analysis_bridge_status,
    _promote_degraded_prose,
)

# Failure tags that must block promotion of degraded prose.
# empty_or_unstructured_agentic_result is intentionally absent: that tag parks
# real analysis prose when the worker skipped structured submit, so promote
# may rescue substantive bodies (see test_empty_or_unstructured_*).
NON_PROMOTABLE_TAGS = [
    "timeout",
    "model_not_found",
    "insufficient_credits",
    "no_credentials",
    "context_length_exceeded",
    "http_status:429",
    "http_status:500",
    "provider_error",
    "no_tool_calls",
    "auth_failed:401",
]

_REAL_PROSE = (
    "The router drops rejected alternatives before the receipt is written, so "
    "harness/local_job_routing.py:88 reports savings against a baseline that no "
    "longer exists. Every downstream savings chip inherits the fabricated basis."
)



@pytest.mark.parametrize("tag", NON_PROMOTABLE_TAGS)
def test_failure_tagged_run_is_not_green(tag):
    compact = [{
        "type": "verification",
        "headline": _REAL_PROSE[:240],
        "body": _REAL_PROSE,
        "empty_headline": False,
        "failure": tag,
    }]

    status, summary = _analysis_bridge_status(
        _promote_degraded_prose(compact),
        job_status="completed",
        summary="Analysis complete.",
    )

    assert status in ("failed", "degraded", "error")
    low = summary.lower()
    assert (
        "no structured findings" in low
        or "provider reject" in low
        or str(tag).lower() in low
    ), summary



def _session():
    return SimpleNamespace(
        config=SimpleNamespace(repo="/repo/wiki"),
        _session_job_ids=[],
        _register_local_job=MagicMock(),
        _finish_local_job=MagicMock(),
        _append_action_result=MagicMock(),
        _display_transcript=[],
    )


def _run_dispatch(monkeypatch, result, *, turn_findings=None):
    import harness.send_loop_dispatch as dispatch

    monkeypatch.delenv("HARNESS_ALLOW_DEMO_SWARM", raising=False)
    monkeypatch.setattr(dispatch, "_non_git_workspace_error", lambda *_a, **_k: None)
    monkeypatch.setattr(
        dispatch, "stream_swarm", lambda session, intent, q, *_a: q.put(("done", result)),
    )
    session = _session()
    events = list(dispatch_swarm_action(
        session,
        PilotAction(kind="run_swarm", goal="audit routing", roles=["explore"]),
        "a-1",
        True,
        counters={"swarms": 0, "demo_swarms": 0},
        turn_findings=turn_findings if turn_findings is not None else [],
    ))
    return session, events


def _pilot_text(session):
    return session._append_action_result.call_args.args[2]



def test_a_swarm_with_findings_passes_when_a_provider_refused_one_worker(monkeypatch):
    result = SimpleNamespace(
        job_id="job_mixed", adapter="agentic", mode="swarm", num_artifacts=2,
        artifact_types=["finding", "verification"],
        artifacts=[
            {"type": "finding", "headline": "harness/keys.py line 40 drops keys", "body": _REAL_PROSE},
            {"type": "verification", "headline": "rate limited", "body": "rate limited", "failure": "http_status:429"},
        ],
    )
    session, events = _run_dispatch(monkeypatch, result)
    badge = next(e for e in events if e.kind == "swarm_result").data["result"]
    assert (badge["applied"], badge["error"]) == (True, None)
    assert session._finish_local_job.call_args.kwargs["status"] == "done"


def test_degraded_swarm_reports_surfaced_plumbing_count(monkeypatch):
    """A run whose findings were all filtered must not quote the raw count."""
    result = SimpleNamespace(
        job_id="job_dead",
        adapter="agentic",
        mode="swarm",
        num_artifacts=9,
        artifact_types=["finding", "verification"],
        artifacts=[
            {"type": "verification", "headline": "no structured findings (timeout)",
             "body": "no structured findings (timeout)", "failure": "timeout"},
        ],
        auth_failure="",
        summary="no structured findings (timeout)",
    )

    session, events = _run_dispatch(monkeypatch, result)

    action_result = next(e for e in events if e.kind == "action_result").data
    assert action_result["num"] == 1
    assert action_result["types"] == ["verification"]
    assert [a["headline"] for a in action_result["artifacts"]] == ["no structured findings (timeout)"]

    badge = next(e for e in events if e.kind == "swarm_result").data["result"]
    assert badge["applied"] is False
    assert "1 plumbing artifacts" in badge["summary"]
    assert "9" not in badge["summary"]
    assert "returned 1 artifacts via agentic" in _pilot_text(session)



def test_no_tool_calls_stall_wins_over_thin_finding_stubs(monkeypatch):
    """Stub FINDING rows must not relabel a no_tool_calls fail-fast as thin."""
    result = SimpleNamespace(
        job_id="job_ntc_thin",
        adapter="agentic",
        mode="swarm",
        num_artifacts=2,
        artifact_types=["finding", "verification"],
        artifacts=[
            {
                "type": "finding",
                "headline": "Looks incomplete",
                "body": "ok",
            },
            {
                "type": "verification",
                "headline": "never called any tool",
                "body": "no_tool_calls after 3 turns",
                "failure": "no_tool_calls",
            },
        ],
        auth_failure="",
        summary="thin findings",
    )

    session, events = _run_dispatch(monkeypatch, result)
    badge = next(e for e in events if e.kind == "swarm_result").data["result"]
    summary = (badge.get("summary") or "").lower()
    error = (badge.get("error") or "").lower()
    assert "no_tool_calls" in summary or "never called any tool" in summary
    assert "thin findings" not in summary
    assert "no_tool_calls" in error or "never called any tool" in error
    stall = _pilot_text(session).lower()
    assert "no_tool_calls" in stall
    assert "thin swarm findings" not in stall


def test_a_silent_worker_does_not_stop_a_swarm_that_found_something(monkeypatch):
    result = SimpleNamespace(
        job_id="job_mixed", adapter="agentic", mode="swarm", auth_failure="", status="",
        artifacts=[
            {"type": "finding", "headline": "harness/keys.py line 40 drops keys",
             "body": "harness/keys.py line 40 reads only one of the two files", "task_id": "t1", "role": "explore"},
            {"type": "verification", "headline": "never called any tool", "body": "no_tool_calls after 3 turns",
             "failure": "no_tool_calls", "task_id": "t2", "role": "conflict-auditor"},
        ],
    )
    session, events = _run_dispatch(monkeypatch, result)
    assert next(e for e in events if e.kind == "swarm_result").data["result"]["applied"] is True
    text = _pilot_text(session)
    assert "then stop" not in text and "never called any tool" in text
