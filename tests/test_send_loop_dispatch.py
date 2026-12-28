"""Characterization tests for the send_loop_dispatch swarm / implement /
parallel / route_task / memory helpers.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction
from harness.send_loop_dispatch import (
    dispatch_implement_action,
    dispatch_parallel_action,
    dispatch_route_task_action,
    dispatch_swarm_action,
    is_untracked_pm_start_tool,
)


def test_background_failure_queues_result_before_tracker_turns_terminal(tmp_path):
    """A terminal live row must never outrun its drainable chat continuation."""
    session = ConversationalSession(
        HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    )
    job_id = "local-terminal-order"
    session._register_local_job(
        job_id,
        goal="prove terminal ordering",
        role="implement",
        engine="native",
    )
    queue_ready_when_finished: list[bool] = []
    finish = session._finish_local_job

    def finish_after_queue(*args, **kwargs):
        queue_ready_when_finished.append(not session._swarm_results.empty())
        return finish(*args, **kwargs)

    with (
        patch.object(
            session,
            "_run_edit_worker_bounded",
            side_effect=RuntimeError("worker died"),
        ),
        patch.object(session, "_finish_local_job", side_effect=finish_after_queue),
    ):
        session._run_provider_worker_background(job_id, "prove terminal ordering")

    assert queue_ready_when_finished == [True]
    queued = session._swarm_results.get_nowait()
    assert queued["job_id"] == job_id
    assert queued["result"]["error"] == "worker died"



def test_dispatch_route_task_requires_cli():
    act = PilotAction(kind="route_task", instruction="pick a model", arguments={})
    session = SimpleNamespace(
        _append_action_result=MagicMock(),
    )
    import harness.send_loop_dispatch as dispatch

    original = dispatch._puppetmaster_available
    dispatch._puppetmaster_available = lambda: False
    try:
        events = list(dispatch_route_task_action(session, act, "a1", True))
    finally:
        dispatch._puppetmaster_available = original
    assert events[0].kind == "action_result"
    assert "puppetmaster CLI not available" in events[0].data.get("error", "")
    session._append_action_result.assert_called_once()



def test_dispatch_implement_requires_workspace():
    act = PilotAction(kind="run_implement", goal="add a test")
    session = SimpleNamespace(
        config=SimpleNamespace(repo=""),
        _append_action_result=MagicMock(),
        _validate_target_repo=MagicMock(),
    )
    gen = dispatch_implement_action(
        session,
        act,
        "a4",
        True,
        turn_actions=[act],
        action_idx=0,
        action_seq=1,
        step=0,
        swarms=0,
    )
    events = list(gen)
    assert any(e.kind == "action_result" and "No workspace" in e.data.get("error", "") for e in events)
    session._append_action_result.assert_called_once()


def _check_agentic_target_repo(kind, tmp_path, monkeypatch):
    import subprocess
    import harness.send_loop_dispatch as dispatch

    target = tmp_path / "terraform"
    subprocess.run(["git", "init", str(target)], check=True, capture_output=True)
    session = ConversationalSession(HarnessConfig(
        repo=str(tmp_path), driver="stub-oracle-v2", state_dir=str(tmp_path / "state"),
    ))
    submit = MagicMock(return_value=True)
    background = MagicMock()
    monkeypatch.setattr(session, "_submit_swarm", submit)
    monkeypatch.setattr(session, "_run_provider_worker_background", background)
    monkeypatch.setattr(session, "_register_local_job", MagicMock())
    monkeypatch.setattr(session, "_validate_target_repo", lambda _: (str(target), ""))
    monkeypatch.setattr(session, "_resolve_requested_implement_adapter", lambda _: ("agentic", ""))
    monkeypatch.setattr("harness.conversation._prewarm_worker_imports", lambda: None)
    monkeypatch.setattr(dispatch, "_non_git_workspace_error", lambda _: None)
    monkeypatch.setattr("harness.implement_guards.check_implement_workspace", lambda *a, **k: None)
    monkeypatch.setattr("harness.implement_guards.check_oversized_single_file_rewrite", lambda *a, **k: None)
    act = PilotAction(kind=kind, goal="edit terraform", goals=["edit terraform"], repo=str(target))
    call = dispatch_implement_action if kind == "run_implement" else dispatch_parallel_action
    events = list(call(
        session, act, "cross-repo", True, turn_actions=[act], action_idx=0,
        action_seq=1, step=0, swarms=0,
    ))
    assert any(event.kind == "swarm_pending" for event in events)
    submit.assert_called_once()
    args, kwargs = submit.call_args
    assert args[0] is background
    assert args[2:8] == ("edit terraform", "agentic", str(target), True, None, True)
    if kind == "run_parallel":
        assert kwargs["admission_group"] == "parallel-cross-repo"


def test_dispatch_implement_keeps_target_repo_for_patch_landing(tmp_path, monkeypatch):
    _check_agentic_target_repo("run_implement", tmp_path, monkeypatch)



# ---------------------------------------------------------------------------
# Swarm quality gate: thin/generic findings must not read as a green success.

def test_substantive_artifact_gate():
    from harness.send_loop_dispatch import _is_substantive_artifact

    # Generic one-liner stubs: not substantive.
    assert not _is_substantive_artifact({"type": "finding", "headline": "Audit complete."})
    assert not _is_substantive_artifact({"type": "finding", "headline": "No issues found in the repository."})

    # Short but file-backed: substantive.
    assert _is_substantive_artifact(
        {"type": "finding", "headline": "Unbounded cache growth in harness/server.py line 210"})
    assert _is_substantive_artifact(
        {"type": "risk", "headline": "webapp/src/lib/api.ts:88 swallows fetch errors silently"})

    # Long prose without a path: substantive (real analysis parked in body).
    assert _is_substantive_artifact({
        "type": "finding",
        "headline": "clip",
        "body": "x" * 250,
    })

    # Malformed payloads fail closed (never paint green on parse errors).
    assert not _is_substantive_artifact({"type": "finding", "body": None, "headline": None})
    # Outer-gate exceptions also fail closed (non-mapping payloads).
    assert not _is_substantive_artifact(None)  # type: ignore[arg-type]


def test_dispatch_swarm_no_pending_when_register_fails(monkeypatch):
    """swarm_pending must not fire without a successful tracker row."""
    act = PilotAction(kind="run_swarm", goal="audit peel", roles=["explore"])
    session = SimpleNamespace(
        config=SimpleNamespace(repo="/repo"),
        _session_job_ids=[],
        _register_local_job=MagicMock(side_effect=RuntimeError("store down")),
        _finish_local_job=MagicMock(),
        _append_action_result=MagicMock(),
        _display_transcript=[],
    )
    import harness.send_loop_dispatch as dispatch

    monkeypatch.setattr(dispatch, "_non_git_workspace_error", lambda *_a, **_k: None)
    events = list(
        dispatch_swarm_action(
            session,
            act,
            "a-reg",
            True,
            counters={"swarms": 0, "demo_swarms": 0},
            turn_findings=[],
        )
    )
    assert not any(e.kind == "swarm_pending" for e in events)
    results = [e for e in events if e.kind == "action_result"]
    assert results
    assert "tracker register failed" in (results[0].data.get("error") or "")
    assert session._session_job_ids == []
    session._append_action_result.assert_called_once()


def test_dispatch_swarm_demo_never_shown(monkeypatch):
    """Demo substrate findings are stripped and the badge fails hard."""
    act = PilotAction(kind="run_swarm", goal="audit memory", roles=["explore"])
    session = SimpleNamespace(
        config=SimpleNamespace(repo="/repo/wiki"),
        _session_job_ids=[],
        _register_local_job=MagicMock(),
        _finish_local_job=MagicMock(),
        _append_action_result=MagicMock(),
        _display_transcript=[],
    )
    import harness.send_loop_dispatch as dispatch

    monkeypatch.delenv("HARNESS_ALLOW_DEMO_SWARM", raising=False)
    monkeypatch.setattr(dispatch, "_non_git_workspace_error", lambda *_a, **_k: None)

    long_finding = {
        "type": "finding",
        "headline": "The swarm should share durable state, not inherited transcript.",
        "body": "x" * 250,
    }
    demo_result = SimpleNamespace(
        job_id="job-demo",
        adapter="demo",
        mode="swarm",
        num_artifacts=1,
        artifact_types=["finding"],
        artifacts=[long_finding],
        auth_failure="",
        summary="demo",
    )

    def fake_stream(session, intent, q, _dispatch_id):
        q.put(("done", demo_result))

    monkeypatch.setattr(dispatch, "stream_swarm", fake_stream)
    events = list(
        dispatch_swarm_action(
            session,
            act,
            "a-demo",
            True,
            counters={"swarms": 0, "demo_swarms": 0},
            turn_findings=[],
        )
    )
    action_results = [e for e in events if e.kind == "action_result"]
    assert action_results
    assert action_results[0].data.get("adapter") == "refused-demo"
    assert action_results[0].data.get("artifacts") == []
    assert action_results[0].data.get("num") == 0
    swarm_results = [e for e in events if e.kind == "swarm_result"]
    assert swarm_results
    badge = swarm_results[0].data["result"]
    assert badge["applied"] is False
    assert badge.get("adapter") == "refused-demo"
    assert "demo substrate" in (badge.get("error") or "")
    assert session._register_local_job.call_count == 1
    session._finish_local_job.assert_called()
    finish_kwargs = session._finish_local_job.call_args.kwargs
    assert finish_kwargs.get("ok") is False or finish_kwargs.get("status") == "failed"



def test_dispatch_swarm_forwards_explicit_worker_mode(monkeypatch):
    """run_swarm(worker_mode=subprocess) must reach stream_swarm, not drop."""
    act = PilotAction(
        kind="run_swarm",
        goal="audit routing",
        roles=["explore"],
        worker_mode="subprocess",
    )
    session = SimpleNamespace(
        config=SimpleNamespace(repo="/repo"),
        _session_job_ids=[],
        _register_local_job=MagicMock(),
        _finish_local_job=MagicMock(),
        _append_action_result=MagicMock(),
        _display_transcript=[],
    )
    import harness.send_loop_dispatch as dispatch

    monkeypatch.delenv("HARNESS_ALLOW_DEMO_SWARM", raising=False)
    monkeypatch.setattr(dispatch, "_non_git_workspace_error", lambda *_a, **_k: None)
    captured = {}

    result = SimpleNamespace(
        job_id="job_wm",
        adapter="agentic",
        mode="swarm",
        artifacts=[{
            "type": "finding",
            "headline": "CSRF missing in harness/auth.py:42",
            "body": "Auth middleware does not check CSRF on POST /api/session.",
        }],
        artifact_types=["finding"],
        num_artifacts=1,
        auth_failure="",
        summary="one finding",
        applied=True,
        files=[],
        error=None,
    )

    def fake_stream(session, intent, q, dispatch_id, worker_mode=None):
        captured["worker_mode"] = worker_mode
        captured["intent_mode"] = getattr(intent, "worker_mode", None)
        q.put(("done", result))

    monkeypatch.setattr(dispatch, "stream_swarm", fake_stream)
    list(
        dispatch_swarm_action(
            session,
            act,
            "call_wm",
            True,
            counters={"swarms": 0, "demo_swarms": 0},
            turn_findings=[],
        )
    )
    assert captured["worker_mode"] == "subprocess"
    assert captured["intent_mode"] == "subprocess"



def test_is_untracked_pm_start_tool():
    assert is_untracked_pm_start_tool("puppetmaster_start_cursor_swarm")
    assert is_untracked_pm_start_tool("user-puppetmaster/start_implement")
    assert is_untracked_pm_start_tool("start_swarm")
    assert is_untracked_pm_start_tool("puppetmaster_cursor_implement")
    assert is_untracked_pm_start_tool("cursor_implement")
    assert is_untracked_pm_start_tool("puppetmaster_codex")
    assert not is_untracked_pm_start_tool("codex")  # ambiguous without PM scope
    assert not is_untracked_pm_start_tool("puppetmaster_codegraph_search")
    assert not is_untracked_pm_start_tool("query_wiki")
    assert not is_untracked_pm_start_tool("")
