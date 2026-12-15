"""Last-mile wiring: receipts, task transaction, and soft verify in the send loop."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.send_loop_phases import (
    _note_turn_command,
    _yield_task_profile_escalation,
    begin_turn_task_kernel,
    drain_idle_turn,
    finalize_assistant_turn,
    maybe_soft_verify_nudge,
    persist_turn_receipt,
)
from harness.task_profile import MICRO, STANDARD
from harness.task_receipt import JSONL_FILENAME, load_receipts, prompt_hash
from harness.task_transaction import as_dict, new_transaction, note_files, note_verification
from harness.tool_requirement import SoftToolRequirement


def test_begin_turn_task_kernel_starts_transaction():
    session = SimpleNamespace()
    begin_turn_task_kernel(session, "  fix the typo in README  ")
    assert session._turn_ran_command is False
    assert session._verify_remind_count == 0
    assert session._turn_user_message == "  fix the typo in README  "
    assert session._turn_verification == ""
    assert as_dict(session._task_tx)["goal"] == "fix the typo in README"
    assert as_dict(session._task_tx)["phase"] == "intake"


def test_yield_task_profile_escalation_notes_files():
    session = SimpleNamespace(
        _task_tx=new_transaction("edit helpers"),
        _maybe_escalate_task_profile=lambda **_k: None,
    )
    events = list(_yield_task_profile_escalation(session, ["a.py", "a.py", "b.py"]))
    assert events == []
    assert as_dict(session._task_tx)["files"] == ["a.py", "b.py"]
    assert as_dict(session._task_tx)["phase"] == "acting"


def test_persist_turn_receipt_writes_jsonl(tmp_path: Path):
    changed = tmp_path / "edited.py"
    changed.write_text("x = 1\n", encoding="utf-8")
    session = SimpleNamespace(
        config=SimpleNamespace(
            state_dir=str(tmp_path),
            repo=str(tmp_path),
            driver="stub-oracle-v2",
        ),
        harness_session_id="sess-1",
        _task_profile=MICRO,
        _task_profile_source="heuristic",
        _task_profile_escalated_from=None,
        _task_tx=note_files(new_transaction("typo in README"), [str(changed)]),
        _turn_ran_command=True,
        _turn_verification="pass",
        _turn_user_message="typo in README",
        pilot=SimpleNamespace(model="stub"),
    )
    persist_turn_receipt(session, "typo in README")
    rows = load_receipts(str(tmp_path), limit=5)
    assert len(rows) == 1
    rec = rows[0]
    assert rec["task_id"] == "sess-1"
    assert rec["profile"] == MICRO
    assert rec["prompt_hash"] == prompt_hash("typo in README")
    assert rec["verification"] == "pass"
    assert rec["changed_files"] == [str(changed)]
    assert rec["adapter"] == "stub-oracle-v2"
    assert (tmp_path / JSONL_FILENAME).is_file()


def test_persist_turn_receipt_does_not_treat_arbitrary_command_as_verification(
    tmp_path: Path,
):
    session = SimpleNamespace(
        config=SimpleNamespace(state_dir=str(tmp_path), repo="", driver="local"),
        harness_session_id="sess-command",
        _task_profile=MICRO,
        _task_profile_source="heuristic",
        _task_profile_escalated_from=None,
        _task_tx=new_transaction("inspect files"),
        _turn_ran_command=True,
        _turn_verification="",
        pilot=SimpleNamespace(model="stub"),
    )

    persist_turn_receipt(session, "inspect files")

    rows = load_receipts(str(tmp_path), limit=1)
    assert rows[0]["verification"] == "unknown"


@pytest.mark.parametrize("source", ["turn", "transaction"])
@pytest.mark.parametrize("verification", ["pass", "fail"])
def test_persist_turn_receipt_preserves_explicit_verification(
    tmp_path: Path, source: str, verification: str,
):
    tx = new_transaction("verify change")
    turn_verification = ""
    if source == "turn":
        turn_verification = verification
    else:
        tx = note_verification(tx, verification)
    session = SimpleNamespace(
        config=SimpleNamespace(state_dir=str(tmp_path), repo="", driver="local"),
        harness_session_id="sess-explicit",
        _task_profile=MICRO,
        _task_profile_source="heuristic",
        _task_profile_escalated_from=None,
        _task_tx=tx,
        _turn_ran_command=True,
        _turn_verification=turn_verification,
        pilot=SimpleNamespace(model="stub"),
    )

    persist_turn_receipt(session, "verify change")

    rows = load_receipts(str(tmp_path), limit=1)
    assert rows[0]["verification"] == verification


def test_persist_turn_receipt_never_raises_without_state_dir():
    persist_turn_receipt(SimpleNamespace(), "hi")


def test_maybe_soft_verify_nudge_reminds_then_continues():
    session = SimpleNamespace(
        _history=[],
        _task_profile=MICRO,
        _task_tx=note_files(new_transaction("edit"), ["a.py"]),
        _turn_ran_command=False,
        _verify_remind_count=0,
    )
    gen = maybe_soft_verify_nudge(session)
    try:
        while True:
            next(gen)
    except StopIteration as stop:
        nudged = stop.value
    assert nudged is True
    assert session._verify_remind_count == 1
    assert session._history[-1]["role"] == "user"
    assert session._history[-1]["content"] == SoftToolRequirement.remind_message()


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


def test_maybe_soft_verify_nudge_skips_docs_only_edits():
    session = SimpleNamespace(
        _history=[],
        _task_profile=MICRO,
        _task_tx=note_files(new_transaction("typo in README"), ["README.md"]),
        _turn_ran_command=False,
        _verify_remind_count=0,
        _turn_verification="",
    )
    gen = maybe_soft_verify_nudge(session)
    try:
        while True:
            next(gen)
    except StopIteration as stop:
        nudged = stop.value
    assert nudged is False
    assert session._history == []
    assert session._turn_verification == ""


def test_drain_idle_turn_nudges_unverified_micro_edits():
    session = SimpleNamespace(
        drain_steer=lambda: [],
        _history=[],
        _steer_pending=False,
        _next_queued_needs_driver_swap=lambda: False,
        _pop_next_prompt=lambda: None,
        _submit_housekeeping=lambda *_a, **_k: None,
        _maybe_ingest="ingest",
        _task_profile=MICRO,
        _task_tx=note_files(new_transaction("typo"), ["app.py"]),
        _turn_ran_command=False,
        _verify_remind_count=0,
        config=SimpleNamespace(state_dir="", repo=""),
    )
    events = []
    gen = drain_idle_turn(
        session,
        user_message="typo",
        step=0,
        swarms=0,
        turn_prose=[],
        turn_findings=[],
    )
    try:
        while True:
            events.append(next(gen))
    except StopIteration as stop:
        disposition, _msg = stop.value
    assert disposition == "continue"
    assert events == []
    assert session._verify_remind_count == 1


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
        _stagnation_streak=2,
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
    assert session._stagnation_streak == 0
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


def test_a_command_after_the_last_edit_needs_no_reminder():
    session = SimpleNamespace(_history=[], _task_profile=STANDARD, _verify_remind_count=0)
    begin_turn_task_kernel(session, "fix the parser")
    session._maybe_escalate_task_profile = lambda **_k: None
    list(_yield_task_profile_escalation(session, ["parser.py"]))
    _note_turn_command(session, "pass")
    list(_yield_task_profile_escalation(session, ["lexer.py"]))
    _note_turn_command(session, "pass")
    assert _nudge(session) is False
    assert session._history == []
