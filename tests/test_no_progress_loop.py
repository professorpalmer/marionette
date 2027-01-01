"""Focused tests for post-provider-outage no-progress loop protections.

Covers TurnGuardState persistence across steps/resume, stagnation governor,
failed-objective keep-alive resume cap, and read-only analysis-mode enforcement
on bare run_implement.
"""

from __future__ import annotations

import json
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction
from harness.pilot_guards import (
    normalize_objective_key,
)



def test_stagnation_governor_halts_on_repeated_prose_and_actions(monkeypatch):
    monkeypatch.setenv("HARNESS_STAGNATION_STREAK_CAP", "3")
    monkeypatch.setenv("HARNESS_MAX_PILOT_STEPS", "0")  # unlimited — governor must still halt
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    session = ConversationalSession(cfg)

    payload = json.dumps({
        "say": "I will keep checking the same thing.",
        "actions": [{"kind": "list_dir", "path": "."}],
    })
    call_count = {"n": 0}

    def fake_chat(*_a, **_k):
        call_count["n"] += 1
        resp = MagicMock()
        resp.text = payload
        resp.meta = {"finish_reason": "stop"}
        resp.error = None
        return resp

    mock_pilot = MagicMock()
    mock_pilot.chat.side_effect = fake_chat
    mock_pilot.chat_stream = None
    session.pilot = mock_pilot

    # Stub list_dir so the first two identical steps can execute without I/O.
    monkeypatch.setattr(
        "harness.send_loop_actions.dispatch_readonly_action",
        lambda *a, **k: iter(()),
    )
    monkeypatch.setattr(
        "harness.send_loop_actions.run_parallel_prefetch",
        lambda *a, **k: {},
    )

    events = list(session.send("look around"))
    kinds = [e.kind for e in events]
    assert "notice" in kinds
    notice = next(e for e in events if e.kind == "notice")
    assert notice.data.get("kind") == "stagnation"
    assert "no new progress" in (notice.data.get("message") or "").lower()
    done = [e for e in events if e.kind == "assistant_done"]
    assert done and done[-1].data.get("stagnation_halt") is True
    assert done[-1].data.get("stop_cause") == "stagnation"
    # Cap=3 means three identical fingerprints; model asked at most a few times.
    assert call_count["n"] <= 5



def _steps_until_halt(results, wait=False, steps=30):
    """Equal steps whose results come from ``results(n)``. Returns the step that
    ends the turn, or None."""
    from harness.pilot_guards import note_step_result, stagnation_reached

    session = SimpleNamespace()
    act = PilotAction(kind="run_command", command="tail -4 build.log")
    for n in range(1, steps + 1):
        if stagnation_reached(session, "Still building.", [act]):
            return n
        note_step_result(session, "run_command", results(n), f"call-{n}")
        if wait:
            note_step_result(session, "wait", "")


def test_a_step_with_a_new_result_each_time_is_progress(monkeypatch):
    """A turn that watched a long build ended as "no new progress"."""
    assert _steps_until_halt(lambda n: f"(run_command call-{n} done)\nline {n}", wait=True) is None
    assert _steps_until_halt(lambda n: f"(run_command call-{n} done)\nsame") == 3
    for refused in ("(SUPPRESSED: loop guard)", "(REDIRECT: use native search_files)"):
        assert _steps_until_halt(lambda n: "new" if n == 1 else f"{refused} call {n}") == 3
    assert _steps_until_halt(lambda n: "same", wait=True) == 10
    assert _steps_until_halt(lambda n: f"12:00:{n}", steps=300) == 200
    monkeypatch.setenv("HARNESS_STAGNATION_STREAK_CAP", "2")
    assert _steps_until_halt(lambda n: f"line {n}") is None


def test_a_turn_can_watch_a_log_that_grows(tmp_path):
    log = tmp_path / "build.log"
    log.write_text("start")
    session = ConversationalSession(HarnessConfig(
        driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(tmp_path)))
    calls = {"n": 0}

    def fake_chat(*_a, **_k):
        calls["n"] += 1
        log.write_text("x" * calls["n"])
        actions = [] if calls["n"] > 12 else [
            {"kind": "wait", "seconds": 1} if calls["n"] % 2 == 0 else
            {"kind": "run_command", "command": f'{sys.executable} -c "print(len(open(\'build.log\').read()))"'}]
        resp = MagicMock()
        resp.text = json.dumps({"say": "Built." if not actions else "", "actions": actions})
        resp.meta, resp.error = {"finish_reason": "stop"}, None
        return resp

    session.pilot = MagicMock()
    session.pilot.chat.side_effect = fake_chat
    session.pilot.chat_stream = None
    done = [e for e in session.send("build it") if e.kind == "assistant_done"]
    assert done[-1].data.get("stop_cause") == "natural"
    assert calls["n"] == 13


def test_identical_wait_still_dispatches_after_success(monkeypatch):
    """A second identical wait must sleep again — never loop_replay."""
    monkeypatch.setenv("HARNESS_LOOP_GUARD", "1")
    monkeypatch.setenv("HARNESS_MAX_PILOT_STEPS", "6")
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    session = ConversationalSession(cfg)

    wait_payload = json.dumps({
        "say": "",
        "actions": [{"kind": "wait", "seconds": 30, "job_id": "job_abc"}],
    })
    done_payload = json.dumps({"say": "Still watching the job.", "actions": []})
    call_count = {"n": 0}

    def fake_chat(*_a, **_k):
        call_count["n"] += 1
        resp = MagicMock()
        resp.text = wait_payload if call_count["n"] <= 2 else done_payload
        resp.meta = {"finish_reason": "stop"}
        resp.error = None
        return resp

    mock_pilot = MagicMock()
    mock_pilot.chat.side_effect = fake_chat
    mock_pilot.chat_stream = None
    session.pilot = mock_pilot

    dispatched = {"n": 0}
    from harness.pilot_wait import dispatch_wait_action as _real_wait

    def counting_wait(*args, **kwargs):
        dispatched["n"] += 1
        yield from _real_wait(*args, **kwargs)

    monkeypatch.setattr("harness.pilot_wait.dispatch_wait_action", counting_wait)

    events = list(session.send("await the swarm"))
    assert dispatched["n"] == 2
    replayed = [
        e for e in events
        if e.kind == "action_result"
        and (
            e.data.get("types") == ["cached"]
            or "cached repeat" in str(e.data.get("message") or "").lower()
        )
    ]
    assert not replayed



def test_bare_run_implement_forces_analysis_for_audit_goal(monkeypatch):
    from harness.send_loop_dispatch import dispatch_implement_action

    session = SimpleNamespace(
        config=SimpleNamespace(repo="/tmp/repo", driver="x", swarm_adapter="local"),
        _validate_target_repo=lambda r: (r, None),
        _claim_objective=MagicMock(return_value=True),
        _release_objective=MagicMock(),
        _resolve_requested_implement_adapter=lambda a: ("", ""),
        _external_adapter_available=lambda a: False,
        _session_job_ids=[],
        _register_local_job=MagicMock(),
        _submit_swarm=MagicMock(return_value=True),
        _keep_local_job_launch=MagicMock(),
        _drop_unstarted_local_job=MagicMock(),
        _run_provider_worker_background=MagicMock(),
        _append_action_result=MagicMock(),
        _answer_remaining_tool_calls=MagicMock(return_value=iter(())),
        _job_dispatch_label_args=MagicMock(return_value=[]),
    )
    monkeypatch.setattr(
        "harness.send_loop_dispatch.resolve_effective_repo",
        lambda r: "/tmp/repo",
    )
    monkeypatch.setattr(
        "harness.send_loop_dispatch._non_git_workspace_error",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "harness.implement_guards.check_implement_workspace",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "harness.implement_guards.check_oversized_single_file_rewrite",
        lambda *a, **k: None,
    )
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: True)
    monkeypatch.setattr("harness.edit_engines.agentic_platform_enabled", lambda: True)
    monkeypatch.setattr(
        "harness.send_loop_dispatch._puppetmaster_available",
        lambda: False,
    )
    monkeypatch.setattr(
        "harness.conversation._prewarm_worker_imports",
        lambda: None,
    )

    act = PilotAction(kind="run_implement", goal="audit dead code across the harness")
    events = list(dispatch_implement_action(
        session, act, "a1", True,
        turn_actions=[act], action_idx=0, action_seq=1, step=0, swarms=0,
    ))
    results = [e for e in events if e.kind == "action_result"]
    assert results
    msg = results[0].data.get("message") or results[0].data.get("error") or ""
    assert "forced mode=analysis" in msg
    assert session._register_local_job.called
    kwargs = session._register_local_job.call_args
    args = kwargs.args if kwargs.args else ()
    kw = kwargs.kwargs or {}
    role = kw.get("role") or (args[2] if len(args) > 2 else None)
    assert role == "analysis"
    submit_args = session._submit_swarm.call_args.args
    # (fn, job_id, goal, adapter, repo, expects_diff, agentic_pin, strict_adapter)
    assert submit_args[4] == "/tmp/repo"
    assert submit_args[5] is False
    assert submit_args[7] is True


def test_failed_objective_resume_cap_suppresses_pilot_resume():
    s = ConversationalSession(
        HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    )
    s._failed_objective_resume_counts = {}
    objective = "audit auth module"
    key = normalize_objective_key(objective)

    def _put_fail(job_id: str):
        s._swarm_results.put({
            "job_id": job_id,
            "objective": objective,
            "result": {
                "applied": False,
                "files": [],
                "summary": "Worker failed to produce patch",
                "error": "provider outage",
                "has_patch_art": False,
                "apply_msg": "provider outage",
            },
        })

    # Cap default is 2 — first two failures still resume; third is capped.
    for i in range(2):
        _put_fail(f"local-fail-{i}")
        events = list(s.drain_swarm_results())
        assert any(e.kind == "pilot_resume" for e in events), f"expected resume on attempt {i+1}"

    assert s._failed_objective_resume_counts.get(key) == 2

    _put_fail("local-fail-2")
    events = list(s.drain_swarm_results())
    assert not any(e.kind == "pilot_resume" for e in events)
    assert any(e.kind == "notice" and e.data.get("kind") == "resume_cap" for e in events)



def test_empty_analysis_provider_worker_never_renders_green(monkeypatch):
    """Plumbing-only analysis (expects_diff=False) must not finish as applied/green."""
    from harness.worker import WorkerResult

    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    session = ConversationalSession(cfg)

    plumbing = WorkerResult(
        ok=True,
        patch="",
        files_changed=[],
        summary="Successfully completed analysis task",
        tokens_in=10,
        tokens_out=20,
    )
    monkeypatch.setattr(
        session,
        "_run_edit_worker_bounded",
        lambda *a, **k: plumbing,
    )

    job_id = "local-empty-analysis"
    session._register_local_job(job_id, "audit auth", role="analysis")
    session._run_provider_worker_background(
        job_id, "audit auth", "", "", expects_diff=False,
    )

    item = session._swarm_results.get_nowait()
    res = item["result"]
    assert res.get("applied") is False
    assert res.get("degraded") is True
    assert res.get("error")
    assert "no substantive" in (res.get("error") or "").lower()

    with session._local_jobs_lock:
        job = session._local_jobs.get(job_id)
        assert job is not None
        assert job.get("status") == "failed"
