from __future__ import annotations

"""The model sets the time limit of one foreground command with ``timeout_s``."""

import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from harness import exec_cmd, task_container
from harness.command_hints import command_timeout_hint
from harness.command_jobs import is_background_run_command
from harness.command_policy import (
    EXEC_MODEL_TIMEOUT_MAX,
    MODEL_TIMEOUT_MAX_ENV,
    foreground_command_timeout,
    model_timeout_max,
    timeout_s_ceiling,
)
from harness.pilot import PilotAction, PilotError, build_tools_schema, from_wire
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


def _python(code: str) -> str:
    return '"%s" -c "%s"' % (sys.executable, code)


# ---- the clamp -------------------------------------------------------


def test_no_timeout_s_keeps_the_operator_limit():
    assert foreground_command_timeout(0, {}) == 120
    assert foreground_command_timeout(0, {"HARNESS_COMMAND_TIMEOUT": "45"}) == 45
    assert foreground_command_timeout(0, {"HARNESS_COMMAND_TIMEOUT": "0"}) == 900


def test_timeout_s_is_used_up_to_the_operator_maximum():
    assert foreground_command_timeout(1500, {}) == 1500
    assert foreground_command_timeout(30, {}) == 30
    assert foreground_command_timeout(99999, {}) == 3600
    assert foreground_command_timeout(99999, {MODEL_TIMEOUT_MAX_ENV: "7200"}) == 7200
    assert foreground_command_timeout(99999, {MODEL_TIMEOUT_MAX_ENV: "off"}) == 99999


def test_the_maximum_is_never_below_the_operator_limit():
    env = {MODEL_TIMEOUT_MAX_ENV: "60"}
    assert foreground_command_timeout(500, env) == 120
    assert foreground_command_timeout(5000, {"HARNESS_COMMAND_TIMEOUT": "7200"}) == 5000
    assert foreground_command_timeout(9000, {"HARNESS_COMMAND_TIMEOUT": "7200"}) == 7200


def test_no_operator_limit_means_no_maximum_for_timeout_s():
    env = {"HARNESS_COMMAND_TIMEOUT": "0", "HARNESS_COMMAND_HARD_CEILING": "0"}
    assert foreground_command_timeout(0, env) is None
    assert timeout_s_ceiling(env) is None
    assert foreground_command_timeout(7200, env) == 7200
    assert foreground_command_timeout(7200, dict(env, **{MODEL_TIMEOUT_MAX_ENV: "600"})) == 7200


def test_a_malformed_maximum_is_the_default_maximum():
    assert model_timeout_max({MODEL_TIMEOUT_MAX_ENV: "soon"}) == 3600
    assert model_timeout_max({MODEL_TIMEOUT_MAX_ENV: "-5"}) is None


# ---- the wire --------------------------------------------------------


@pytest.mark.parametrize("raw,want", [
    (1500, 1500), ("1500", 1500), (1500.9, 1500), (0, 0), (-10, 0),
    ("ten minutes", 0), (True, 0), (None, 0), (float("inf"), 0), (float("nan"), 0),
])
def test_timeout_s_from_the_wire(raw, want):
    act = from_wire("run_command", {"command": "make", "timeout_s": raw})
    assert act.timeout_s == want


def test_timeout_s_is_read_from_native_arguments():
    act = from_wire("run_command", {"command": "make", "arguments": {"timeout_s": 900}})
    assert act.timeout_s == 900


def test_timeout_s_never_makes_a_background_job():
    act = from_wire("run_command", {"command": "make", "timeout_s": 5000})
    assert act.background is False
    assert is_background_run_command(act) is False


def test_timeout_s_with_background_is_refused():
    with pytest.raises(PilotError, match="timeout_s applies to a foreground run_command"):
        from_wire("run_command", {"command": "make", "timeout_s": 600, "background": True})


def test_other_tools_get_no_timeout_s():
    act = from_wire("read_file", {"path": "a.py", "timeout_s": 600})
    assert act.timeout_s == 0


def test_the_schema_states_the_default_and_the_maximum(monkeypatch):
    def run_command_schema():
        tools = {t["function"]["name"]: t["function"] for t in build_tools_schema()}
        return tools["run_command"]

    tool = run_command_schema()
    assert "stops at 120 s unless you set timeout_s" in tool["description"]
    text = tool["parameters"]["properties"]["timeout_s"]["description"]
    assert "Default: 120." in text and "Maximum: 3600" in text
    assert "timeout_s" not in tool["parameters"]["required"]

    monkeypatch.setenv("HARNESS_COMMAND_TIMEOUT", "300")
    monkeypatch.setenv(MODEL_TIMEOUT_MAX_ENV, "86400")
    text = run_command_schema()["parameters"]["properties"]["timeout_s"]["description"]
    assert "Default: 300." in text and "Maximum: 86400" in text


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


def test_the_handler_runs_with_the_default_limit_without_timeout_s(tmp_path):
    limit, val = _limit_seen(tmp_path, PilotAction(kind="run_command", command="make"))
    assert limit == 120
    assert "timeout_s" not in val


def test_the_handler_runs_with_the_limit_of_the_model(tmp_path):
    limit, val = _limit_seen(tmp_path, PilotAction(kind="run_command", command="make", timeout_s=1500))
    assert limit == 1500
    assert "timeout_s" not in val


def test_a_cut_request_tells_the_model_its_real_limit(tmp_path):
    limit, val = _limit_seen(tmp_path, PilotAction(kind="run_command", command="make", timeout_s=99999))
    assert limit == 3600
    assert val["timeout_s"] == 3600


def test_a_command_longer_than_the_default_ends_in_one_call(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_COMMAND_TIMEOUT", "1")
    slow = _python("import time; time.sleep(2.5); print('simulation done')")

    ok, status, val = ToolDispatchMixin._do_run_command(
        _session(tmp_path), PilotAction(kind="run_command", command=slow),
    )
    assert ok is False and status == "timeout"
    assert "set timeout_s (seconds, maximum 3600)" in val["hint"]

    ok, status, val = ToolDispatchMixin._do_run_command(
        _session(tmp_path), PilotAction(kind="run_command", command=slow, timeout_s=60),
    )
    assert ok is True and val["exit_code"] == 0
    assert "simulation done" in val["output"]


def test_stop_kills_a_command_that_has_a_long_timeout_s(tmp_path):
    cancel = threading.Event()
    marker = tmp_path / "ran-to-the-end"
    slow = _python("import time; time.sleep(30); open(r'%s', 'w').close()" % marker)
    threading.Timer(0.5, cancel.set).start()

    started = time.monotonic()
    ok, status, val = ToolDispatchMixin._do_run_command(
        _session(tmp_path, cancel), PilotAction(kind="run_command", command=slow, timeout_s=3600),
    )
    assert ok is False and status == "cancelled"
    assert time.monotonic() - started < 15
    assert not marker.exists()


# ---- the hint --------------------------------------------------------


def test_the_timeout_hint_names_timeout_s_when_it_gives_more_time():
    hint = command_timeout_hint(120, 900, 3600)
    assert "120 s foreground limit" in hint
    assert "set timeout_s (seconds, maximum 3600) to get the result in this call" in hint
    assert "background=true (limit 900 s)" in hint
    assert "set timeout_s (seconds)" in command_timeout_hint(120, 900, None)


def test_the_timeout_hint_names_no_option_that_gives_no_more_time():
    at_maximum = command_timeout_hint(3600, 900, 3600)
    assert "timeout_s" not in at_maximum and "background" not in at_maximum
    assert "Split the work" in at_maximum


# ---- harness exec ----------------------------------------------------


class _NoWork:
    def __init__(self, cfg):
        pass

    def send(self, message, resume=False):
        return iter(())

    def has_pending_swarms(self):
        return False

    def drain_swarm_results(self):
        return iter(())


def test_exec_sets_a_high_maximum_unless_the_caller_set_one(monkeypatch, tmp_path):
    monkeypatch.setattr("harness.conversation.ConversationalSession", _NoWork)
    assert exec_cmd.run_exec(["task", "--repo", str(tmp_path)]) == 0
    assert os.environ[MODEL_TIMEOUT_MAX_ENV] == str(EXEC_MODEL_TIMEOUT_MAX) == "86400"
    assert foreground_command_timeout(1800) == 1800

    monkeypatch.setenv(MODEL_TIMEOUT_MAX_ENV, "900")
    assert exec_cmd.run_exec(["task", "--repo", str(tmp_path)]) == 0
    assert os.environ[MODEL_TIMEOUT_MAX_ENV] == "900"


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


def test_relay_keeps_one_exec_up_to_the_protocol_cap(container):
    fake, mirror = container
    assert mirror.run("make", mirror.local_workdir, 120) == ("result line\n", 3, "ok")
    assert mirror.run("make", mirror.local_workdir, 600) == ("result line\n", 3, "ok")
    assert [t for _, t in fake.execs] == [120, 600]
    assert all("setsid" not in c for c, _ in fake.execs)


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


def test_relay_runs_a_command_with_no_limit_until_it_ends(container):
    fake, mirror = container
    fake.ends_after_waits = 500  # 5000 s: past each default limit
    assert mirror.run("python sim.py", mirror.local_workdir, None) == ("result line\n", 3, "ok")
    assert "setsid" in fake.execs[0][0]
    assert fake.waits == 500 and fake.killed is False
    assert all(t <= task_container.MAX_EXEC_SEC for _, t in fake.execs)


def test_relay_stop_ends_a_command_with_no_limit(container, monkeypatch):
    fake, mirror = container
    cancel = threading.Event()
    real_exec = fake.exec

    def exec_then_stop(command, timeout=120):
        got = real_exec(command, timeout)
        if fake.waits == 3:
            cancel.set()
        return got

    monkeypatch.setattr(task_container, "_exec", exec_then_stop)
    out, code, status = mirror.run("python sim.py", mirror.local_workdir, None, cancel_event=cancel)
    assert (out, code, status) == ("partial output\n", -1, "cancelled")
    assert fake.killed is True and fake.waits == 3


def test_relay_kills_a_detached_command_at_its_deadline(container):
    fake, mirror = container
    assert mirror.run("python sim.py", mirror.local_workdir, 1800) == ("partial output\n", 124, "timeout")
    assert fake.killed is True
    assert fake.waits == 180


def test_relay_stop_kills_a_detached_command(container, monkeypatch):
    fake, mirror = container
    cancel = threading.Event()
    real_exec = fake.exec

    def exec_then_stop(command, timeout=120):
        got = real_exec(command, timeout)
        if fake.waits == 3:
            cancel.set()
        return got

    monkeypatch.setattr(task_container, "_exec", exec_then_stop)
    assert mirror.run("python sim.py", mirror.local_workdir, 1800, cancel_event=cancel) == (
        "partial output\n", -1, "cancelled",
    )
    assert fake.killed is True and fake.waits == 3


def test_relay_ignores_a_stop_that_was_set_before_the_command(container):
    fake, mirror = container
    fake.ends_after_waits = 2
    cancel = threading.Event()
    cancel.set()
    out = mirror.run("python sim.py", mirror.local_workdir, 1800, cancel_event=cancel)
    assert out == ("result line\n", 3, "ok") and fake.killed is False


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


def test_the_handler_gives_the_relay_the_limit_and_the_stop_event(tmp_path, monkeypatch):
    seen = {}

    class _Mirror:
        def run(self, command, cwd, timeout, cancel_event=None):
            seen.update(timeout=timeout, cancel=cancel_event)
            return ("ok\n", 0, "ok")

        def to_container(self, path):
            return "/app"

    monkeypatch.setenv(task_container.RELAY_ENV, "http://127.0.0.1:9/tok")
    monkeypatch.setattr(task_container, "mirror", lambda: _Mirror())
    cancel = threading.Event()
    ok, _status, _val = ToolDispatchMixin._do_run_command(
        _session(tmp_path, cancel), PilotAction(kind="run_command", command="python sim.py", timeout_s=1800),
    )
    assert ok is True
    assert seen == {"timeout": 1800, "cancel": cancel}


@pytest.mark.skipif(os.name == "nt", reason="the script of the relay needs a POSIX shell")
def test_a_missing_folder_does_not_give_the_output_of_the_last_command(tmp_path, monkeypatch):
    """The relay keeps one output file. A command that cannot start must write it again."""

    def local_exec(command, timeout=120):
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        return {"exit_code": done.returncode, "output": done.stdout}

    root = tmp_path / "ct" / "app"
    scratch = tmp_path / "ct" / "tmp"
    root.mkdir(parents=True)
    scratch.mkdir()
    mirror = Mirror(str(tmp_path / "mirror"), [str(root)], scratch=str(scratch))
    monkeypatch.setattr(task_container, "_exec", local_exec)
    monkeypatch.setattr(task_container, "_read", lambda path: open(path, "rb").read())
    monkeypatch.setattr(mirror, "sync_up", lambda: [])
    monkeypatch.setattr(mirror, "sync_down", lambda listing=None: [])

    first, _, _ = mirror.run("echo first-command-output", mirror.to_local(str(root)), 10)
    assert "first-command-output" in first

    out, code, status = mirror.run("echo second", mirror.to_local(str(root / "missing")), 10)
    assert "first-command-output" not in out and "second" not in out
    assert "missing" in out
    assert code != 0 and status == "ok"
