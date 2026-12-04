from __future__ import annotations

"""One meter line for the model on the newest tool result of each step."""

import json
import re
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from harness import step_meter
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PILOT_SYSTEM
from harness.step_meter import begin_turn, meter_line, note_step_cost, stamp_step

_LINE = re.compile(
    r"^\[harness\] step (\d+) \| context \d+ of \d+ tokens \| "
    r"this turn: in \d+(?: \(cached \d+\))? out \d+(?: \| \$\d+\.\d+)? \| \d+\.\d min elapsed$"
)


@pytest.fixture(autouse=True)
def _meter_on(monkeypatch):
    monkeypatch.delenv(step_meter.ENV, raising=False)


class _Session:
    def __init__(self, history):
        self._history = history
        self._tokens_in = 0
        self._tokens_cached = 0
        self._tokens_out = 0
        self._worker_cost_usd = 0.0
        self._task_profile = "STANDARD"

    def _estimate_context_tokens(self):
        return 41200

    def active_context_limit(self):
        return 200000


def _native_step():
    return [
        {"role": "user", "content": "run the checks"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "first result"},
        {"role": "tool", "tool_call_id": "b", "content": "second result"},
    ]


# ---- the line --------------------------------------------------------


def test_the_line_has_each_known_number():
    line = meter_line(
        step=7, context_tokens=41200, context_limit=200000, tokens_in=310400,
        tokens_cached=262000, tokens_out=9800, cost_usd=0.4219, elapsed_s=744,
    )
    assert line == (
        "[harness] step 7 | context 41200 of 200000 tokens | "
        "this turn: in 310400 (cached 262000) out 9800 | $0.422 | 12.4 min elapsed"
    )


def test_an_unknown_number_is_left_out():
    line = meter_line(step=1, context_tokens=900, tokens_in=1200, tokens_out=40, elapsed_s=6)
    assert line == "[harness] step 1 | context 900 tokens | this turn: in 1200 out 40 | 0.1 min elapsed"
    assert "$" not in line and "cached" not in line
    assert meter_line(step=2) == "[harness] step 2"


def test_the_line_gives_no_instruction():
    line = meter_line(
        step=3, context_tokens=190000, context_limit=200000, tokens_in=5, tokens_out=5,
        cost_usd=12.0, elapsed_s=7200,
    )
    assert "$12.00" in line
    assert not re.search(r"\b(must|should|compact|stop|hurry|reduce|please)\b", line, re.I)


# ---- where it goes ---------------------------------------------------


def test_only_the_newest_tool_result_of_the_step_gets_the_line():
    session = _Session(_native_step())
    begin_turn(session)
    events = list(stamp_step(session))

    assert session._history[2]["content"] == "first result"
    body, line = session._history[3]["content"].split("\n\n")
    assert body == "second result" and _LINE.match(line)
    assert [(e.kind, e.data) for e in events] == [("step_meter", {"line": line})]


def test_an_envelope_pilot_gets_the_line_on_its_result_row():
    session = _Session([
        {"role": "assistant", "content": "{}"},
        {"role": "user", "content": "(read_file a.py returned)\nx = 1", "_action_result": True},
        {"role": "user", "content": "[operator note]"},
    ])
    list(stamp_step(session))
    assert _LINE.match(session._history[1]["content"].split("\n\n")[1])
    assert session._history[2]["content"] == "[operator note]"


def test_a_step_with_no_tool_result_changes_nothing():
    history = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}]},
        {"role": "tool", "tool_call_id": "a", "content": "old result"},
        {"role": "assistant", "content": "The answer is 4."},
    ]
    session = _Session(history)
    assert list(stamp_step(session)) == []
    assert history[1]["content"] == "old result"


def test_a_result_that_is_not_text_is_left_as_it_is():
    parts = [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    session = _Session([{"role": "assistant", "content": ""}, {"role": "tool", "content": parts}])
    assert list(stamp_step(session)) == []
    assert session._history[1]["content"] is parts


def test_rows_of_earlier_steps_stay_byte_for_byte():
    session = _Session(_native_step())
    begin_turn(session)
    list(stamp_step(session))
    sent = json.dumps(session._history)

    session._history += [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c"}]},
        {"role": "tool", "tool_call_id": "c", "content": "third result"},
    ]
    list(stamp_step(session))

    assert json.dumps(session._history[:4]) == sent
    assert "[harness] step 2 " in session._history[5]["content"]


# ---- the numbers -----------------------------------------------------


def test_the_totals_are_those_of_the_open_turn():
    session = _Session(_native_step())
    session._tokens_in, session._tokens_cached, session._tokens_out = 9000, 4000, 700
    begin_turn(session)
    session._tokens_in, session._tokens_cached, session._tokens_out = 9500, 4300, 760
    note_step_cost(session, 0.01)
    session._worker_cost_usd = 0.25

    list(stamp_step(session))
    line = session._history[3]["content"].split("\n\n")[1]
    assert "this turn: in 500 (cached 300) out 60 | $0.260 |" in line


def test_a_call_with_no_known_cost_removes_the_cost_field():
    session = _Session(_native_step())
    begin_turn(session)
    note_step_cost(session, 0.5)
    note_step_cost(session, None)
    list(stamp_step(session))
    assert "$" not in session._history[3]["content"]

    begin_turn(session)
    note_step_cost(session, 0.5)
    session._history += [{"role": "assistant", "content": ""}, {"role": "tool", "content": "next"}]
    list(stamp_step(session))
    assert "| $0.500 |" in session._history[5]["content"]


@pytest.mark.parametrize("cost", [float("nan"), float("inf"), "a lot", object()])
def test_a_cost_that_is_not_a_finite_number_removes_the_cost_field(cost):
    session = _Session(_native_step())
    begin_turn(session)
    note_step_cost(session, 0.5)
    note_step_cost(session, cost)
    list(stamp_step(session))
    line = session._history[3]["content"].split("\n\n")[1]
    assert _LINE.match(line) and "$" not in line


def _cost_after_one_call(tmp_path, *, plan, meta):
    from harness.send_loop_phases import meter_pilot_step

    session = ConversationalSession(HarnessConfig(repo=str(tmp_path), swarm_adapter="demo"))
    session._plan_billing = plan
    begin_turn(session)
    reply = SimpleNamespace(tokens_in=1000, tokens_out=50, meta=dict(meta))
    meter_pilot_step(session, reply, "prompt")
    state = session._meter_state
    return state["cost"] if state["cost_known"] else None


def test_a_cost_that_the_provider_billed_is_in_the_line(tmp_path):
    assert _cost_after_one_call(tmp_path, plan=False, meta={"provider_cost_usd": 0.02}) == 0.02


def test_a_plan_billed_model_gives_no_cost_field(tmp_path):
    assert _cost_after_one_call(tmp_path, plan=True, meta={}) is None
    assert _cost_after_one_call(tmp_path, plan=False, meta={"billing": "plan"}) is None


# ---- the switches ----------------------------------------------------


@pytest.mark.parametrize("value", ["0", "off", "false", "No"])
def test_the_env_switch_turns_the_line_off(monkeypatch, value):
    monkeypatch.setenv(step_meter.ENV, value)
    session = _Session(_native_step())
    assert list(stamp_step(session)) == []
    assert session._history[3]["content"] == "second result"


def test_a_micro_turn_gets_no_line():
    session = _Session(_native_step())
    session._task_profile = "MICRO"
    assert list(stamp_step(session)) == []
    assert session._history[3]["content"] == "second result"


def test_a_fault_in_the_meter_does_not_reach_the_turn():
    session = SimpleNamespace(_history=_native_step(), _task_profile="STANDARD", _tokens_in="many")
    assert list(stamp_step(session)) == []
    assert session._history[3]["content"] == "second result"


def test_the_prompt_says_that_the_line_exists():
    assert "an information line that starts with `[harness]`" in PILOT_SYSTEM


# ---- a tool call that the harness cannot read --------------------------


def test_a_malformed_tool_call_is_stored_as_a_failed_result():
    import threading

    from harness.send_loop_actions import execute_turn_actions

    stored = []

    class _Loop:
        config = SimpleNamespace(repo="", no_delegation=False, swarm_adapter="demo")
        pilot = None
        _steer_pending = False

        def __init__(self):
            self._cancel = threading.Event()
            self._history = []
            self._display_transcript = []
            self._turn_economy = SimpleNamespace(enforce_tool_batch=lambda m: None)

        def _append_action_result(self, act, aid, content, is_native, ok=None, **_kw):
            stored.append((content, ok))

        def _check_and_inject_steer(self):
            return iter(())

    call = SimpleNamespace(kind="__invalid__", tool="write_file", content="path is missing", tool_call_id="c1")
    events = list(execute_turn_actions(
        _Loop(), turn=SimpleNamespace(actions=[call]), user_message="write it", is_native=True,
        plan=False, counters={"action_seq": 0, "swarms": 0, "demo_swarms": 0}, step=1, turn_findings=[],
    ))
    assert stored == [("path is missing", False)]
    assert [e.data.get("error") for e in events if e.kind == "action_result"] == ["path is missing"]


# ---- the real loop ---------------------------------------------------


@dataclass
class _Reply:
    text: str
    error: str = ""
    tokens_out: int = 30
    tokens_in: int = 1000


class _TwoSteps:
    """Step 1 reads two files, step 2 runs a command, step 3 answers."""

    def __init__(self):
        self.calls = 0

    def complete(self, prompt, system=None):
        self.calls += 1
        if self.calls == 1:
            actions = [{"kind": "read_file", "path": "a.txt"}, {"kind": "read_file", "path": "b.txt"}]
        elif self.calls == 2:
            actions = [{"kind": "run_command", "command": "echo checked"}]
        else:
            actions = []
        return _Reply(text=json.dumps({"say": "step %d" % self.calls, "actions": actions}))


def _run_two_steps(tmp_path):
    (tmp_path / "a.txt").write_text("alpha\n")
    (tmp_path / "b.txt").write_text("beta\n")
    session = ConversationalSession(HarnessConfig(repo=str(tmp_path), swarm_adapter="demo"))
    session.pilot = _TwoSteps()
    events = list(session.send("Read a.txt and b.txt in this project, then run the check command and report."))
    results = [m for m in session._history if m.get("_action_result") or m.get("role") == "tool"]
    return session, events, results


def test_each_step_of_a_real_turn_ends_with_one_line(tmp_path):
    session, events, results = _run_two_steps(tmp_path)
    assert session.pilot.calls == 3 and len(results) == 3

    metered = [m["content"].rsplit("\n\n", 1)[-1] for m in results if "[harness]" in m["content"]]
    assert len(metered) == 2
    assert [_LINE.match(line).group(1) for line in metered] == ["1", "2"]
    assert "[harness]" not in results[0]["content"]
    assert "alpha" in results[0]["content"] and "beta" in results[1]["content"]
    assert "this turn: in 1000 out 30" in metered[0]
    assert "this turn: in 2000 out 60" in metered[1]

    lines = [e.data["line"] for e in events if e.kind == "step_meter"]
    assert lines == metered


def test_a_real_turn_has_no_line_when_the_switch_is_off(tmp_path, monkeypatch):
    monkeypatch.setenv(step_meter.ENV, "0")
    _session, events, results = _run_two_steps(tmp_path)
    assert len(results) == 3
    assert all("[harness]" not in m["content"] for m in results)
    assert not [e for e in events if e.kind == "step_meter"]
