"""Pilot arg coercion + dispatch exception action_result coverage.

Locks two coupled fixes:
1) Dispatch paths that emit action_start then raise must yield an
   action_result carrying the REAL exception (never leave the opaque
   turn-end "missing action_result" settle as the only signal).
2) Common model malformations of goals/goal/adapter/mode are coerced
   before validation so the first tool call succeeds.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from harness.conversation import ConvEvent
from harness.pilot import (
    PilotError,
    PilotAction,
    _coerce_actions,
    _tool_name_to_action,
    from_wire,
)
from harness.send_loop_actions import execute_turn_actions
from harness.send_loop_dispatch import (
    dispatch_swarm_action,
)


# ---------------------------------------------------------------------------
# FIX 1: exception after action_start -> real action_result
# ---------------------------------------------------------------------------


def test_execute_turn_actions_settles_dispatch_exception_with_real_error():
    """A dispatch generator that raises after action_start must not leak."""
    act = PilotAction(kind="run_swarm", goal="audit peel", roles=["explore"])
    turn = SimpleNamespace(actions=[act])

    def boom(*_a, **_k):
        yield ConvEvent("action_start", {
            "id": "a1", "kind": "run_swarm", "goal": "audit peel",
        })
        raise RuntimeError("simulated dispatch boom")
        # make this a generator even if the raise is moved
        yield  # pragma: no cover

    session = SimpleNamespace(
        _cancel=SimpleNamespace(is_set=lambda: False),
        _steer_pending=False,
        _history=[],
        _turn_guard_state=None,
        _pending_advisor_warnings=[],
        config=SimpleNamespace(repo="/repo", swarm_adapter="agentic", no_delegation=False),
        _check_and_inject_steer=lambda: iter(()),
        _sanitize_tool_pairs=MagicMock(),
        _append_action_result=MagicMock(),
        _turn_economy=SimpleNamespace(enforce_tool_batch=lambda msgs: None),
        pilot=None,
    )

    import harness.send_loop_actions as actions_mod

    original = actions_mod.dispatch_swarm_action
    actions_mod.dispatch_swarm_action = boom
    try:
        counters = {"action_seq": 0, "swarms": 0, "demo_swarms": 0}
        gen = execute_turn_actions(
            session,
            turn=turn,
            user_message="audit",
            is_native=True,
            plan=False,
            counters=counters,
            step=0,
            turn_findings=[],
        )
        events = []
        try:
            while True:
                events.append(next(gen))
        except StopIteration as stop:
            disposition = stop.value
    finally:
        actions_mod.dispatch_swarm_action = original

    results = [e for e in events if e.kind == "action_result"]
    assert results, "expected an action_result after dispatch exception"
    assert results[-1].data.get("id") == "a1"
    assert "simulated dispatch boom" in (results[-1].data.get("error") or "")
    assert "missing action_result" not in (results[-1].data.get("error") or "")
    session._append_action_result.assert_called()
    assert disposition[0] is None


def test_execute_turn_actions_settles_local_dispatch_exception_with_real_error():
    """run_command (LOCAL_ACTION_KINDS) exceptions must yield a real action_result."""
    act = PilotAction(kind="run_command", command="echo hi")
    act.tool_call_id = "call_run_1"
    turn = SimpleNamespace(actions=[act])

    def boom(*_a, **_k):
        raise RuntimeError("local dispatch boom")
        yield  # pragma: no cover

    session = SimpleNamespace(
        _cancel=SimpleNamespace(is_set=lambda: False),
        _steer_pending=False,
        _history=[],
        _turn_guard_state=None,
        _pending_advisor_warnings=[],
        config=SimpleNamespace(repo="/repo", swarm_adapter="agentic", no_delegation=False),
        _check_and_inject_steer=lambda: iter(()),
        _sanitize_tool_pairs=MagicMock(),
        _append_action_result=MagicMock(),
        _turn_economy=SimpleNamespace(enforce_tool_batch=lambda msgs: None),
        pilot=None,
    )

    import harness.send_loop_actions as actions_mod

    original = actions_mod.dispatch_local_action
    actions_mod.dispatch_local_action = boom
    try:
        counters = {"action_seq": 0, "swarms": 0, "demo_swarms": 0}
        gen = execute_turn_actions(
            session,
            turn=turn,
            user_message="run",
            is_native=True,
            plan=False,
            counters=counters,
            step=0,
            turn_findings=[],
        )
        events = []
        try:
            while True:
                events.append(next(gen))
        except StopIteration as stop:
            disposition = stop.value
    finally:
        actions_mod.dispatch_local_action = original

    results = [e for e in events if e.kind == "action_result"]
    assert results
    assert results[-1].data.get("id") == "call_run_1"
    assert "local dispatch boom" in (results[-1].data.get("error") or "")
    assert "missing action_result" not in (results[-1].data.get("error") or "")
    session._append_action_result.assert_called()
    assert disposition[0] is None



def test_dispatch_swarm_refuses_non_git_resolved_workspace(tmp_path):
    """run_swarm must soft-fail closed when resolve yields a non-git path."""
    bare = tmp_path / "not-a-repo"
    bare.mkdir()
    act = PilotAction(kind="run_swarm", goal="audit peel", roles=["explore"])
    session = SimpleNamespace(
        config=SimpleNamespace(repo=str(bare)),
        _session_job_ids=[],
        _register_local_job=MagicMock(),
        _finish_local_job=MagicMock(),
        _append_action_result=MagicMock(),
        _display_transcript=[],
    )
    events = list(
        dispatch_swarm_action(
            session,
            act,
            "sw1",
            True,
            counters={"swarms": 0, "demo_swarms": 0},
            turn_findings=[],
        )
    )
    results = [e for e in events if e.kind == "action_result"]
    assert results
    err = results[0].data.get("error") or ""
    assert "Workspace is not a git repository" in err
    assert str(bare) in err or "resolved to" in err
    assert not any(e.kind == "swarm_pending" for e in events)
    session._register_local_job.assert_not_called()
    session._append_action_result.assert_called_once()



# ---------------------------------------------------------------------------
# FIX 2: tolerant goals / goal / adapter / mode coercion
# ---------------------------------------------------------------------------


def _swarm_tool_action(kind, args):
    return _tool_name_to_action(kind, args, tool_call_id="tc_swarm")


@pytest.mark.parametrize(
    "convert, kind, args, expected",
    [
        pytest.param(
            from_wire, "run_parallel", {"goals": "Fix the flaky login test"},
            {"goals": ["Fix the flaky login test"]},
            id="goals_plain_string",
        ),
        pytest.param(
            from_wire, "run_parallel",
            {"goals": '["Add unit tests for auth.py", "Document the API routes"]'},
            {"goals": ["Add unit tests for auth.py", "Document the API routes"]},
            id="goals_json_array_string",
        ),
        pytest.param(
            from_wire, "run_parallel", {"goal": "Ship the release notes"},
            {"goals": ["Ship the release notes"]},
            id="singular_goal_to_goals_run_parallel",
        ),
        pytest.param(
            from_wire, "run_implement",
            {"goals": ["Patch the retry loop", "also ignored second"]},
            {"goal": "Patch the retry loop", "goals": []},
            id="goals_array_to_goal_run_implement",
        ),
        pytest.param(
            _swarm_tool_action, "run_swarm", {"goals": ["Map the auth flow"]},
            {"goal": "Map the auth flow"},
            id="goals_array_to_goal_run_swarm",
        ),
    ],
)
def test_goal_coercion(convert, kind, args, expected):
    act = convert(kind, args)
    for field, value in expected.items():
        assert getattr(act, field) == value



def test_empty_goals_still_errors_with_existing_message():
    with pytest.raises(PilotError) as ei:
        from_wire("run_parallel", {"goals": []})
    assert "requires a list of 'goals'" in str(ei.value)

    with pytest.raises(PilotError) as ei2:
        _coerce_actions([{"kind": "run_parallel", "goals": ["  ", ""]}])
    assert "requires a list of 'goals'" in str(ei2.value)

    with pytest.raises(PilotError) as ei3:
        from_wire("run_parallel", {})
    assert "requires a list of 'goals'" in str(ei3.value)


def test_nested_arguments_repo_preserved_for_run_implement(tmp_path):
    """Native tool shape nests repo under arguments — must not fall back to Home."""
    repo = tmp_path / "marionette"
    repo.mkdir()
    (repo / ".git").mkdir()
    abs_repo = str(repo.resolve())
    act = from_wire(
        "run_implement",
        {
            "goal": "Validate nested repo routing",
            "arguments": {"repo": abs_repo},
        },
    )
    assert act.repo == abs_repo



def test_run_swarm_from_wire_copies_worker_mode():
    act = from_wire(
        "run_swarm",
        {"goal": "audit auth", "worker_mode": "subprocess"},
    )
    assert act.worker_mode == "subprocess"
    nested = from_wire(
        "run_swarm",
        {"goal": "audit auth", "arguments": {"worker_mode": "inline"}},
    )
    assert nested.worker_mode == "inline"
    bad = from_wire(
        "run_swarm",
        {"goal": "audit auth", "worker_mode": "threads"},
    )
    assert bad.worker_mode == ""
    omitted = from_wire("run_swarm", {"goal": "audit auth"})
    assert omitted.worker_mode == ""



def test_a_long_list_of_goals_stays_whole():
    import json

    from harness.pilot import parse_pilot_turn

    goals = [f"goal {n}" for n in range(60)]
    turn = parse_pilot_turn(json.dumps({"say": "", "actions": [{"kind": "run_parallel", "goals": goals}]}))
    assert turn.actions[0].goals == goals
