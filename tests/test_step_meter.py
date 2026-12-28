from __future__ import annotations

"""One meter line for the model on the newest tool result of each step."""

import json
import re
from dataclasses import dataclass

import pytest

from harness import step_meter
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession

_LINE = re.compile(
    r"^\[harness\] step (\d+) \| context \d+ of \d+ tokens \| "
    r"this turn: in \d+(?: \(cached \d+\))? out \d+(?: \| \$\d+\.\d+)? \| \d+\.\d min elapsed$"
)


@pytest.fixture(autouse=True)
def _meter_on(monkeypatch):
    monkeypatch.delenv(step_meter.ENV, raising=False)



# ---- the line --------------------------------------------------------



# ---- where it goes ---------------------------------------------------



# ---- the numbers -----------------------------------------------------




# ---- the switches ----------------------------------------------------



# ---- a tool call that the harness cannot read --------------------------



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
