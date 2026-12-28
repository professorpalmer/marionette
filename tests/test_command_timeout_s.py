from __future__ import annotations

"""The model sets the time limit of one foreground command with ``timeout_s``."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from harness import task_container
from harness.command_policy import (
    MODEL_TIMEOUT_MAX_ENV,
    foreground_command_timeout,
)
from harness.pilot import PilotAction, from_wire
from harness.task_container import Mirror
from harness.tool_dispatch import ToolDispatchMixin

_LIMIT_ENV = ("HARNESS_COMMAND_TIMEOUT", "HARNESS_COMMAND_HARD_CEILING", MODEL_TIMEOUT_MAX_ENV)


@pytest.fixture(autouse=True)
def _default_limits(monkeypatch):
    for name in _LIMIT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(task_container.RELAY_ENV, raising=False)


def _session(repo, cancel=None):
    return SimpleNamespace(
        config=SimpleNamespace(repo=str(repo), state_dir=""),
        state_dir="",
        harness_session_id="sess-timeout-s",
        _auto_mode=False,
        _auto_command_guard=False,
        _cancel=cancel,
    )



# ---- the clamp -------------------------------------------------------


def test_no_timeout_s_keeps_the_operator_limit():
    assert foreground_command_timeout(0, {}) == 120
    assert foreground_command_timeout(0, {"HARNESS_COMMAND_TIMEOUT": "45"}) == 45
    assert foreground_command_timeout(0, {"HARNESS_COMMAND_TIMEOUT": "0"}) == 900



def test_the_maximum_is_never_below_the_operator_limit():
    env = {MODEL_TIMEOUT_MAX_ENV: "60"}
    assert foreground_command_timeout(500, env) == 120
    assert foreground_command_timeout(5000, {"HARNESS_COMMAND_TIMEOUT": "7200"}) == 5000
    assert foreground_command_timeout(9000, {"HARNESS_COMMAND_TIMEOUT": "7200"}) == 7200



# ---- the wire --------------------------------------------------------



def test_timeout_s_is_read_from_native_arguments():
    act = from_wire("run_command", {"command": "make", "arguments": {"timeout_s": 900}})
    assert act.timeout_s == 900



# ---- the handler -----------------------------------------------------


def _limit_seen(tmp_path, act):
    seen = {}

    def fake_run(command, cwd=None, timeout=None, cancel_event=None):
        seen["timeout"] = timeout
        return ("ok\n", 0, "ok")

    with patch("harness.command_policy.run_cancellable", side_effect=fake_run):
        ok, status, val = ToolDispatchMixin._do_run_command(_session(tmp_path), act)
    assert ok is True and status == "success"
    return seen["timeout"], val



def test_a_cut_request_tells_the_model_its_real_limit(tmp_path):
    limit, val = _limit_seen(tmp_path, PilotAction(kind="run_command", command="make", timeout_s=99999))
    assert limit == 3600
    assert val["timeout_s"] == 3600



# ---- the hint --------------------------------------------------------



# ---- harness exec ----------------------------------------------------



# ---- task container mode (the relay path) ----------------------------


class _FakeContainer:
    """Stands in for the relay: records each exec and plays a detached command."""

    def __init__(self, ends_after_waits=None):
        self.execs = []
        self.waits = 0
        self.killed = False
        self.ends_after_waits = ends_after_waits
        self.clock = 0.0

    def exec(self, command, timeout=120):
        self.execs.append((command, timeout))
        if "setsid" in command:
            return {"exit_code": 0, "output": ""}
        if command.startswith("i=0; while"):
            self.waits += 1
            self.clock += timeout - 30
            ended = self.ends_after_waits is not None and self.waits >= self.ends_after_waits
            return {"exit_code": 0 if ended else 1, "output": ""}
        if "kill -KILL" in command:
            self.killed = True
            return {"exit_code": 0, "output": ""}
        return {"exit_code": 3, "output": "result line\n"}

    def read(self, path):
        return b"partial output\n" if path.endswith(".mn-out") else b""


@pytest.fixture
def container(tmp_path, monkeypatch):
    fake = _FakeContainer()
    mirror = Mirror(str(tmp_path / "mirror"), ["/app"])
    monkeypatch.setattr(task_container, "_exec", fake.exec)
    monkeypatch.setattr(task_container, "_read", fake.read)
    monkeypatch.setattr(mirror, "sync_up", lambda: [])
    monkeypatch.setattr(mirror, "sync_down", lambda listing=None: [])
    monkeypatch.setattr(task_container.time, "monotonic", lambda: fake.clock)
    monkeypatch.setattr(task_container.time, "sleep", lambda s: None)
    return fake, mirror



def test_relay_runs_a_longer_limit_detached_and_waits(container):
    fake, mirror = container
    fake.ends_after_waits = 90  # 900 s of 10 s waits: past the 600 s cap of one exec
    assert mirror.run("python sim.py", mirror.local_workdir, 1800) == ("result line\n", 3, "ok")
    start, waits, report = fake.execs[0], fake.execs[1:-1], fake.execs[-1]
    assert "setsid" in start[0] and "python sim.py" in start[0]
    assert len(waits) == 90 and all(t <= 40 for _, t in waits)
    assert report[0].startswith("st=$(cat ")
    assert fake.killed is False
    assert all(t <= task_container.MAX_EXEC_SEC for _, t in fake.execs)



def test_relay_kills_a_detached_command_at_its_deadline(container):
    fake, mirror = container
    assert mirror.run("python sim.py", mirror.local_workdir, 1800) == ("partial output\n", 124, "timeout")
    assert fake.killed is True
    assert fake.waits == 180



def test_relay_survives_short_relay_faults_during_a_wait(container, monkeypatch):
    fake, mirror = container
    fake.ends_after_waits = 4
    real_exec = fake.exec
    faults = {"left": 3}

    def flaky(command, timeout=120):
        if command.startswith("i=0; while") and faults["left"]:
            faults["left"] -= 1
            raise OSError("connection reset")
        return real_exec(command, timeout)

    monkeypatch.setattr(task_container, "_exec", flaky)
    assert mirror.run("python sim.py", mirror.local_workdir, 1800) == ("result line\n", 3, "ok")
