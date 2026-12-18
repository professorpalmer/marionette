"""Live process view of pilot shell commands, and the move to background.

Real processes, no mocks of ``run_cancellable``: the claim is that the same
process keeps running after the move, so a fake would prove nothing.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from harness import command_live
from harness.api import processes as proc_api
from harness.command_live import LiveCommand
from harness.command_policy import (
    owned_command_pids_for_tests,
    run_cancellable,
)
from harness.local_jobs import LocalJobsMixin
from harness.pilot import PilotAction
from harness.send_loop_phases import dispatch_local_action
from harness.tool_dispatch import ToolDispatchMixin

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX shell commands")

# A hang guard, not a pass budget: each wait ends when its condition holds.
_HANG_GUARD_SECONDS = 30.0


@pytest.fixture(autouse=True)
def _clean_registry():
    command_live.clear_for_tests()
    yield
    command_live.clear_for_tests()


def _until(pred, what: str):
    deadline = time.monotonic() + _HANG_GUARD_SECONDS
    while time.monotonic() < deadline:
        value = pred()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def _live(job_id="job-1", **kw):
    args = dict(
        session_id="s1", action_id="a1", command_preview="echo hi", cwd="/tmp",
        mode=command_live.FOREGROUND, cancel_event=threading.Event(), timeout=None,
    )
    args.update(kw)
    return LiveCommand(job_id, **args)


def test_read_returns_only_new_text_by_offset():
    live = _live()
    live.append("one\n")
    first = live.read(0)
    assert (first["text"], first["offset"], first["next"], first["gap"]) == ("one\n", 0, 4, False)
    live.append("two\n")
    second = live.read(first["next"])
    assert second["text"] == "two\n"
    assert second["next"] == 8
    assert live.read(second["next"])["text"] == ""


def test_tail_cap_keeps_offsets_and_marks_a_gap(monkeypatch):
    monkeypatch.setattr(command_live, "OUTPUT_TAIL_CHARS", 10)
    live = _live()
    live.append("0123456789")
    live.append("abcde")
    got = live.read(0)
    assert got["gap"] is True
    assert got["offset"] == 5
    assert got["text"] == "56789abcde"
    assert got["next"] == 15


def test_finish_sets_state_exit_code_and_elapsed():
    live = _live()
    assert live.summary()["running"] is True
    assert live.finish("completed", 0) == command_live.FOREGROUND
    facts = live.summary()
    assert facts["state"] == "completed"
    assert facts["exit_code"] == 0
    assert facts["running"] is False
    assert facts["finished_at"] is not None
    assert facts["can_background"] is False


def test_request_background_needs_an_owner_and_a_running_foreground():
    assert _live().request_background() is False  # no background owner
    owner = threading.Event()
    live = _live(timeout=120, background_owner=owner, background_timeout=900)
    assert live.summary()["can_background"] is True
    assert live.request_background() is True
    assert live.mode == command_live.BACKGROUND
    assert live.cancel_event() is owner
    assert live.timeout() == 900
    assert live.request_background() is False  # only once


def test_list_puts_running_first_and_filters_by_session():
    done = command_live.register(_live("job-done"))
    done.finish("completed", 0)
    command_live.register(_live("job-run"))
    command_live.register(_live("job-other", session_id="s2"))
    rows = command_live.list_commands("s1")
    assert [r["job_id"] for r in rows] == ["job-run", "job-done"]


def test_run_cancellable_streams_output_to_live_while_it_runs():
    live = _live()
    cmd = f"{sys.executable} -u -c \"import time; print('first', flush=True); time.sleep(1.0); print('second')\""
    box = {}
    t = threading.Thread(
        target=lambda: box.setdefault("r", run_cancellable(cmd, timeout=30, cancel_event=live.cancel_event(), live=live)),
    )
    t.start()
    _until(lambda: "first" in live.read(0)["text"], "first line")
    assert t.is_alive(), "output must be readable before the process ends"
    assert "second" not in live.read(0)["text"]
    t.join(_HANG_GUARD_SECONDS)
    output, code, status = box["r"]
    assert (code, status) == (0, "ok")
    assert "first" in output and "second" in output
    assert "second" in live.read(0)["text"]


class _Host(LocalJobsMixin, ToolDispatchMixin):
    """LocalJobsMixin + the real run_command executor, no ConversationalSession."""

    def __init__(self, state_dir, repo, session_id="sess-live"):
        self._local_jobs = {}
        self._local_jobs_lock = threading.RLock()
        self._local_job_cancels = {}
        self._local_jobs_path = os.path.join(state_dir, "swarm_local_jobs.json")
        self.harness_session_id = session_id
        self._state_dir_or_tempdir = state_dir
        self.state_dir = state_dir
        self.config = SimpleNamespace(repo=repo, driver="stub-oracle-v2")
        self._auto_mode = False
        self._auto_command_guard = False
        self._cancel = threading.Event()
        self._append_action_result = MagicMock()


@pytest.fixture
def host(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    return _Host(str(tmp_path), str(repo)), tmp_path


def _start_dispatch(sess, act, aid):
    box = {}

    def run():
        box["events"] = list(dispatch_local_action(sess, act, aid, True, []))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, box


def test_foreground_command_completes_and_stays_listed(host):
    sess, _ = host
    act = PilotAction(kind="run_command", command="echo hello-live", background=False)
    events = list(dispatch_local_action(sess, act, "a-plain", True, []))
    data = events[0].data
    assert data["status"] == "ok"
    rows = command_live.list_commands("sess-live")
    assert len(rows) == 1
    assert rows[0]["state"] == "completed"
    assert rows[0]["exit_code"] == 0
    assert rows[0]["job_id"] == data["job_id"]
    assert "hello-live" in command_live.get(data["job_id"]).read(0)["text"]


def test_move_to_background_keeps_the_same_process_and_returns_a_receipt(host, tmp_path):
    sess, _ = host
    marker = tmp_path / "pid.txt"
    script = (
        "import os, sys, time\n"
        f"open({str(marker)!r}, 'w').write(str(os.getpid()))\n"
        "print('started', flush=True)\n"
        "time.sleep(1.5)\n"
        "print('finished', os.getpid(), flush=True)\n"
    )
    script_path = tmp_path / "long.py"
    script_path.write_text(script)
    cmd = f"{sys.executable} -u {script_path}"
    act = PilotAction(kind="run_command", command=cmd, background=False)
    t, box = _start_dispatch(sess, act, "a-move")

    row = _until(
        lambda: next((r for r in command_live.list_commands("sess-live") if "started" in command_live.get(r["job_id"]).read(0)["text"]), None),
        "the command to print its first line",
    )
    job_id = row["job_id"]
    assert row["mode"] == "foreground" and row["can_background"] is True
    pid_before = int(marker.read_text())

    status, moved = proc_api.post_process_background({"job_id": job_id})
    assert status == 200 and moved["ok"] is True and moved["mode"] == "background"

    # The turn returns while the process still runs.
    t.join(_HANG_GUARD_SECONDS)
    assert not t.is_alive()
    data = box["events"][0].data
    assert data["status"] == "running"
    assert data["mode"] == "background"
    assert data["job_id"] == job_id
    assert command_live.get(job_id).state == command_live.RUNNING

    tool_result = json.loads(sess._append_action_result.call_args[0][2])
    assert tool_result["moved_to_background"] is True
    assert job_id in tool_result["message"]
    assert "started" in tool_result["output"]
    assert sess.get_local_job(job_id)["status"] == "running"

    # Same process: the pid it prints at the end is the pid from the start.
    _until(lambda: command_live.get(job_id).state != command_live.RUNNING, "the job to end")
    text = command_live.get(job_id).read(0)["text"]
    assert f"finished {pid_before}" in text
    assert command_live.get(job_id).summary()["exit_code"] == 0

    # The runner thread settles the durable row once, as a background job.
    job = _until(lambda: (sess.get_local_job(job_id) if sess.get_local_job(job_id)["status"] == "completed" else None), "the durable receipt")
    assert job["exit_code"] == 0
    assert "finished" in job["output"]
    # Not stamped as delivered: the next wait drain gives it to the pilot.
    assert not isinstance(job.get("terminal_delivery"), dict)
    receipts = sess.drain_command_job_receipts() if hasattr(sess, "drain_command_job_receipts") else []
    assert any(r.get("job_id") == job_id for r in receipts)


def test_moved_command_leaves_the_turn_stop_owner(host, tmp_path):
    sess, _ = host
    cmd = f"{sys.executable} -u -c \"import time; print('up', flush=True); time.sleep(30)\""
    act = PilotAction(kind="run_command", command=cmd, background=False)
    t, box = _start_dispatch(sess, act, "a-owner")
    row = _until(
        lambda: next((r for r in command_live.list_commands("sess-live") if "up" in command_live.get(r["job_id"]).read(0)["text"]), None),
        "the command to start",
    )
    job_id = row["job_id"]
    assert owned_command_pids_for_tests(sess._cancel), "a foreground run is owned by the turn"
    assert proc_api.post_process_background({"job_id": job_id})[0] == 200
    t.join(_HANG_GUARD_SECONDS)
    assert owned_command_pids_for_tests(sess._cancel) == []
    job_event = sess._local_job_cancels[job_id]
    assert owned_command_pids_for_tests(job_event)

    # The list can stop a background job; the row settles as cancelled.
    status, _ = proc_api.post_process_stop({"job_id": job_id})
    assert status == 200
    _until(lambda: command_live.get(job_id).state == "cancelled", "cancel")
    _until(lambda: sess.get_local_job(job_id)["status"] == "cancelled", "durable cancel")


def test_finished_or_unknown_commands_refuse_the_move(host):
    sess, _ = host
    act = PilotAction(kind="run_command", command="echo quick", background=False)
    events = list(dispatch_local_action(sess, act, "a-quick", True, []))
    job_id = events[0].data["job_id"]
    status, body = proc_api.post_process_background({"job_id": job_id})
    assert status == 409 and body["error"] == "not_movable"
    assert proc_api.post_process_background({"job_id": "nope"})[0] == 404
    assert proc_api.post_process_background({})[0] == 400


def test_turn_stop_still_cancels_a_foreground_command(host):
    sess, _ = host
    cmd = f"{sys.executable} -u -c \"import time; print('go', flush=True); time.sleep(30)\""
    act = PilotAction(kind="run_command", command=cmd, background=False)
    t, box = _start_dispatch(sess, act, "a-stop")
    _until(
        lambda: any("go" in command_live.get(r["job_id"]).read(0)["text"] for r in command_live.list_commands("sess-live")),
        "the command to start",
    )
    sess._cancel.set()
    t.join(_HANG_GUARD_SECONDS)
    assert not t.is_alive()
    assert box["events"][0].data["status"] == "cancelled"


def test_output_route_reads_by_offset(host):
    sess, _ = host
    act = PilotAction(kind="run_command", command="printf 'a\\nb\\n'", background=False)
    events = list(dispatch_local_action(sess, act, "a-route", True, []))
    job_id = events[0].data["job_id"]
    status, first = proc_api.get_process_output(job_id, "0")
    assert status == 200 and first["text"] == "a\nb\n"
    status, again = proc_api.get_process_output(job_id, str(first["next"]))
    assert status == 200 and again["text"] == ""
    assert proc_api.get_process_output(job_id, "x")[0] == 400
    assert proc_api.get_process_output("missing", "0")[0] == 404
    status, listing = proc_api.get_processes("sess-live")
    assert status == 200 and listing["processes"][0]["job_id"] == job_id


def test_find_takes_a_job_id_or_the_card_action_id():
    run = command_live.register(_live("local-cmd-1", action_id="call_9"))
    scoped = command_live.register(_live("local-cmd-2", action_id="s1/u3/run_command:4"))
    assert command_live.find("local-cmd-1") is run
    assert command_live.find("call_9") is run
    assert command_live.find("run_command:4") is scoped
    assert command_live.find("missing") is None
    assert command_live.find("") is None


def test_move_by_card_action_id(host):
    sess, _ = host
    cmd = f"{sys.executable} -u -c \"import time; print('hi', flush=True); time.sleep(30)\""
    act = PilotAction(kind="run_command", command=cmd, background=False)
    t, box = _start_dispatch(sess, act, "call-card-7")
    _until(lambda: command_live.find("call-card-7") and "hi" in command_live.find("call-card-7").read(0)["text"], "start")
    status, moved = proc_api.post_process_background({"job_id": "call-card-7"})
    assert status == 200 and moved["mode"] == "background"
    t.join(_HANG_GUARD_SECONDS)
    assert box["events"][0].data["status"] == "running"
    assert proc_api.post_process_stop({"job_id": "call-card-7"})[0] == 200
    _until(lambda: command_live.find("call-card-7").state == "cancelled", "stop")
