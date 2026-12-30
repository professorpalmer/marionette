"""Autopilot rounds: one run is one turn, and each refused call has a name."""
from __future__ import annotations

import tempfile

import pytest

from harness.autobudget import AutoBudget
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.exec_report import ExecReport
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


def test_an_error_of_one_round_does_not_end_the_turn(tmp_path):
    session = _session(tmp_path, END)
    session.pilot = _Refused("refuse", READ, END)
    events = list(session.run_auto("look at a.txt", AutoBudget(max_seconds=60, max_swarms=5)))
    kinds = [e.kind for e in events]
    assert kinds.index("error") < kinds.index("action_result") < kinds.index("auto_halt")
    error = events[kinds.index("error")].data
    assert error["terminal"] is False and "HTTP 400" in error["error"]
    # A reload shows how the run ended, not the error of one round.
    ends = [r["end"] for r in session._display_transcript if r["type"] == "turn_terminal"]
    assert "error" not in ends
