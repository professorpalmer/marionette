"""Autopilot rounds: one run is one turn, and each refused call has a name."""
from __future__ import annotations

import tempfile

import pytest

from harness.autobudget import AutoBudget
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.exec_report import ExecReport
from harness.input_receipts import session_input_store
from pmharness.drivers.openai_compat import DriverResponse


class _Pilot:
    """Gives one scripted reply for each call, then the last one again."""

    name = "scripted"

    def __init__(self, *replies):
        self.replies = list(replies)

    def complete(self, prompt, *, system=None):
        text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return DriverResponse(text=text, tokens_out=10, latency_ms=1.0)


READ = '{"say":"I read it.","actions":[{"kind":"read_file","path":"a.txt"}]}'
END = '{"say":"Round is done.","actions":[]}'


def _session(tmp_path, *replies):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(), repo=str(repo))
    session = ConversationalSession(cfg)
    session.pilot = _Pilot(*replies)
    return session


def test_only_auto_halt_ends_an_autopilot_run(tmp_path):
    session = _session(tmp_path, READ, END, END)
    events = list(session.run_auto("look at a.txt", AutoBudget(max_seconds=60, max_swarms=5)))
    rounds = [e for e in events if e.kind == "assistant_done"]
    assert len(rounds) >= 2, [e.kind for e in events]
    assert all(e.data.get("terminal") is False for e in rounds)
    assert [e for e in events if e.kind == "auto_halt"]


def test_the_prompts_of_later_rounds_are_no_user_rows(tmp_path):
    session = _session(tmp_path, READ, END, END)
    list(session.run_auto("look at a.txt", AutoBudget(max_seconds=60, max_swarms=5)))
    rows = [r["text"] for r in session._display_transcript if r.get("role") == "user"]
    assert rows == ["look at a.txt"]
    assert not [
        r for r in session._history
        if r.get("_user_request") and "continue toward" in str(r.get("content"))
    ]


def test_a_chat_turn_still_ends_with_assistant_done(tmp_path):
    session = _session(tmp_path, END)
    done = [e for e in session.send("hello") if e.kind == "assistant_done"]
    assert done and "terminal" not in done[0].data


def test_a_refused_call_names_its_tool(tmp_path, monkeypatch):
    from harness import send_loop
    from harness.pilot import INVALID_ACTION_KIND, InvalidAction, PilotTurn

    session = _session(tmp_path, END)
    bad = InvalidAction(
        kind=INVALID_ACTION_KIND, tool="search_files", arguments={}, tool_call_id="call_1",
        content="INVALID TOOL CALL 'search_files': it requires a 'query'.",
    ).validate()
    turns = [PilotTurn(say="I search.", actions=[bad])]
    parse = send_loop.parse_pilot_turn
    monkeypatch.setattr(send_loop, "parse_pilot_turn", lambda text: turns.pop() if turns else parse(text))
    events = list(session.send("find it"))
    results = [e.data for e in events if e.kind == "action_result"]
    assert [(d["kind"], d["goal"]) for d in results] == [("search_files", "")]
    cards = [r for r in session._display_transcript if r.get("type") == "card"]
    assert [c["kind"] for c in cards] == ["search_files"]


def test_an_edit_that_changes_nothing_keeps_the_check(tmp_path):
    old, new = "The server listens on port 80 of the host.", "The server listens on port 8080 of the host."
    edit = '{"say":"I edit.","actions":[{"kind":"edit_file","path":"a.txt","old_str":"%s","new_str":"%s"}]}'
    # The second call has other words, so the loop guard runs it, and the file has its text already.
    session = _session(tmp_path, edit % (old, new), edit % (old + " Now.", new), END)
    (tmp_path / "repo" / "a.txt").write_text(old + "\n", encoding="utf-8")
    report = ExecReport()
    for event in session.send("change a.txt"):
        report.observe(event.kind, event.data)
    assert report.tool_errors == {}
    assert [r["type"] for r in report.timeline] == ["edit"]


def test_a_replayed_edit_is_no_second_edit_in_the_report():
    report = ExecReport()
    report.observe("action_result", {"id": "c1", "kind": "write_file", "path": "a.txt"})
    report.observe("action_result", {"id": "c2", "kind": "write_file", "goal": "a.txt", "types": ["cached"]})
    assert len([r for r in report.timeline if r["type"] == "edit"]) == 1


@pytest.mark.parametrize("budget, stored", [
    ({"max_seconds": 60, "max_swarms": 5}, 0),  # the objective is met
    ({"max_seconds": 60, "max_swarms": 5, "max_tokens": 5}, 1),
])
def test_an_autopilot_run_that_halts_early_keeps_the_reason(tmp_path, budget, stored):
    session = _session(tmp_path, READ, END, END)
    halts = [e for e in session.run_auto("look at a.txt", AutoBudget(**budget)) if e.kind == "auto_halt"]
    ends = [r for r in session._display_transcript if r.get("type") == "turn_terminal"]
    assert [(r["end"], r["data"]["reason"]) for r in ends] == [
        ("auto_halt", e.data["reason"]) for e in halts][:stored]
    assert len(ends) == stored and session._auto_mode is False


class _Refused(_Pilot):
    """Some calls give the scripted reply, the others an error of the provider."""

    def __init__(self, *plan):
        super().__init__(END)
        self.plan, self.calls = list(plan), 0

    def complete(self, prompt, *, system=None):
        self.calls += 1
        step = self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]
        if step == "refuse":
            return DriverResponse(text="", error="HTTP 400: refused", tokens_out=0)
        return DriverResponse(text=step, tokens_out=10, latency_ms=1.0)


def _auto(tmp_path, *plan):
    session = _session(tmp_path, END)
    session.pilot = _Refused(*plan)
    events = list(session.run_auto("look at a.txt", AutoBudget(max_seconds=60, max_swarms=5)))
    (halt,) = [e.data["reason"] for e in events if e.kind == "auto_halt"]
    return session.pilot.calls, halt


@pytest.mark.parametrize("plan, calls", [
    (["refuse"], 3),
    ([READ, "refuse", READ, "refuse", READ, "refuse", READ], 6),  # work before each error
])
def test_a_provider_that_refuses_each_round_ends_the_run(tmp_path, plan, calls):
    done, halt = _auto(tmp_path, *plan)
    assert done == calls and "HTTP 400" in halt, halt


def test_one_refused_round_does_not_end_the_run(tmp_path):
    _calls, halt = _auto(tmp_path, READ, "refuse", READ, END, END)
    assert "objective met" in halt
