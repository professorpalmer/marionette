"""Last-mile wiring: receipts, task transaction, and soft verify in the send loop."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace


from harness.send_loop_phases import (
    _note_turn_command,
    _yield_task_profile_escalation,
    begin_turn_task_kernel,
    drain_idle_turn,
    finalize_assistant_turn,
    maybe_soft_verify_nudge,
)
from harness.task_profile import MICRO, STANDARD
from harness.task_receipt import load_receipts
from harness.task_transaction import new_transaction, note_files



def test_maybe_soft_verify_nudge_skips_when_command_ran():
    session = SimpleNamespace(
        _history=[],
        _task_profile=STANDARD,
        _task_tx=note_files(new_transaction("edit"), ["a.py"]),
        _turn_ran_command=True,
        _verify_remind_count=0,
    )
    gen = maybe_soft_verify_nudge(session)
    try:
        while True:
            next(gen)
    except StopIteration as stop:
        nudged = stop.value
    assert nudged is False
    assert session._history == []



def test_finalize_assistant_turn_emits_done_and_persists(tmp_path: Path):
    submitted = []
    session = SimpleNamespace(
        config=SimpleNamespace(state_dir=str(tmp_path), repo="", driver=""),
        harness_session_id="s",
        _task_profile=MICRO,
        _task_profile_source="heuristic",
        _task_profile_escalated_from=None,
        _task_tx=new_transaction("hi"),
        _turn_ran_command=False,
        _turn_verification="",
        _turn_user_message="hi",
        _submit_housekeeping=lambda fn, *a: submitted.append((fn, a)),
        _maybe_ingest="ingest",
        pilot=SimpleNamespace(model=""),
    )
    events = list(finalize_assistant_turn(
        session,
        user_message="hi",
        step=1,
        swarms=0,
        turn_prose=["p"],
        turn_findings=[],
        extra={"stagnation_halt": True},
        stop_cause="stagnation",
    ))
    assert events[0].kind == "assistant_done"
    assert events[0].data["turns"] == 2
    assert events[0].data["stagnation_halt"] is True
    assert events[0].data["stop_cause"] == "stagnation"
    assert submitted == [("ingest", ("hi", ["p"], []))]
    rows = load_receipts(str(tmp_path), limit=1)
    assert rows[0]["task_id"] == "s"
    assert rows[0]["profile"] == MICRO


def test_queued_prompt_starts_with_fresh_turn_guards():
    """A queued prompt is a new user turn: it must not inherit the previous
    prompt's tool budget, guard ledger or stagnation streak."""
    queue = [{"text": "B: read the other file", "source": "user"}]
    session = SimpleNamespace(
        drain_steer=lambda: [],
        _history=[],
        _steer_pending=False,
        _next_queued_needs_driver_swap=lambda: False,
        _pop_next_prompt=lambda: queue.pop(0) if queue else None,
        _submit_housekeeping=lambda *_a, **_k: None,
        _maybe_ingest="ingest",
        _task_profile=MICRO,
        _task_tx=new_transaction("A"),
        _turn_ran_command=False,
        _verify_remind_count=0,
        _turn_guard_state=object(),
        _turn_budget=object(),
        _turn_output_tokens=9000,
        _stagnation_key=("a", "b"),
        _invalid_only_streak=1,
        _failed_objective_resume_counts={"x": 1},
        config=SimpleNamespace(state_dir="", repo="", driver=""),
    )
    gen = drain_idle_turn(
        session, user_message="A", step=3, swarms=0, turn_prose=["A done"], turn_findings=[],
    )
    try:
        while True:
            next(gen)
    except StopIteration as stop:
        disposition, msg = stop.value
    assert (disposition, msg) == ("continue", "B: read the other file")
    assert session._turn_guard_state is None
    assert session._turn_budget is None
    assert session._turn_output_tokens == 0
    assert session._stagnation_key is None
    assert session._failed_objective_resume_counts == {}


def _nudge(session):
    gen = maybe_soft_verify_nudge(session)
    try:
        while True:
            next(gen)
    except StopIteration as stop:
        return stop.value


def test_edits_after_the_last_command_get_the_reminder():
    session = SimpleNamespace(_history=[], _task_profile=STANDARD, _verify_remind_count=0)
    begin_turn_task_kernel(session, "fix the parser")
    session._maybe_escalate_task_profile = lambda **_k: None
    list(_yield_task_profile_escalation(session, ["parser.py"]))
    _note_turn_command(session, "pass")
    list(_yield_task_profile_escalation(session, ["parser.py", "README.md", "lexer.py"]))
    assert _nudge(session) is True
    text = session._history[-1]["content"]
    assert "after your last command" in text
    assert "parser.py, lexer.py" in text and "README.md" not in text
