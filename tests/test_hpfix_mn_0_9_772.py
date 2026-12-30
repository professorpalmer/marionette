"""Faults that the audit of v0.9.772 confirmed."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time

import pytest

from harness.skill_store import Skill, SkillStore
from test_blood_port_faults import _steps, session  # noqa: F401 - a fixture


def test_a_very_large_end_time_of_a_loop_is_a_wrong_input(monkeypatch):
    from harness.api import session_control

    monkeypatch.setattr(session_control, "_goal_pilot", lambda _svc: (object(), None))
    status, reply = session_control.post_session_loop({"prompt": "x", "until": 10 ** 400}, None)
    assert status == 400 and "until" in reply["error"]



@pytest.mark.skipif(os.name == "nt", reason="POSIX processes")
def test_a_program_of_a_kernel_that_died_ends_too():
    from harness.ipython_kernel import _end_child

    code = "import subprocess; print(subprocess.Popen(['sleep', '60']).pid, flush=True)"
    kernel = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=True)
    pid = int(kernel.stdout.readline())
    kernel.wait(20)
    _end_child(kernel)
    try:
        for _ in range(50):
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            if not state or state.startswith("Z"):
                return
            time.sleep(0.1)
        os.kill(pid, 9)
        raise AssertionError("the program lives")
    finally:
        kernel.stdout.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX processes")
def test_a_new_process_with_an_old_number_lives():
    from harness.command_policy import kill_left_group

    other = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        assert not kill_left_group(other.pid) and other.poll() is None
    finally:
        other.kill()
        other.wait()


@pytest.mark.parametrize("size", [1, 7, 65536])
@pytest.mark.parametrize("line_end", ["\n", "\r", "\r\n"])
def test_an_event_stream_is_read_to_the_reply_and_no_further(line_end, size):
    from harness.mcp_http_client import _read_to_reply

    class Small(io.BytesIO):
        def read1(self, n=-1):
            return super().read1(min(n, size))

    def event(message):
        return f"data: {json.dumps(message)}{line_end * 2}".encode()

    head = event({"method": "x"}) + event({"id": 7, "result": {"other": 1}}) + event({"id": 1, "result": {"text": "é"}})
    stream = Small(head + event({"method": "later"}) * 5000)
    # One line end can stay: a CR and its LF can come in two parts.
    assert _read_to_reply(stream, 1).strip() == head.strip()



def test_a_rollback_takes_the_newest_old_version_and_a_new_number(tmp_path):
    store = SkillStore(str(tmp_path))
    store.save(Skill(name="Rooms", body="b1", state="active"))
    for n in range(2, 13):
        store.update("rooms", body=f"b{n}")
    assert store.list_versions("rooms") == list(range(1, 12))
    restored = store.rollback("rooms")
    assert (restored.body, restored.version) == ("b10", 13)
    store.update("rooms", body="next")
    assert store.rollback("rooms", 13).body == "b10"



def test_the_status_gives_each_name_as_it_is(tmp_path):
    from harness.git_spawn import run_git
    from harness.git_workspace import workspace_diff, workspace_status

    def git(*args):
        done = run_git(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=str(tmp_path), capture_output=True)
        assert done.returncode == 0, done.stderr

    git("init", "-q", "-b", "first")
    assert workspace_status(str(tmp_path), str(tmp_path))["branch"] == "first"
    (tmp_path / "old name.txt").write_bytes(b"one\n")
    git("add", ".")
    git("commit", "-q", "-m", "first")
    git("mv", "old name.txt", "n\u00e9w.txt")
    (tmp_path / "with space.txt").write_bytes(b"x\n")
    found = workspace_status(str(tmp_path), str(tmp_path))
    rows = {(f["status"], f["path"]) for f in found["files"]}
    assert rows == {("D ", "old name.txt"), ("A ", "n\u00e9w.txt"), ("??", "with space.txt")} and found["branch"]
    for name in ("old name.txt", "n\u00e9w.txt"):
        assert "diff --git" in workspace_diff(str(tmp_path), str(tmp_path), name, staged=True)["out"]
    # A workspace in a subfolder: the names still start at the root of the repository.
    sub = tmp_path / "sub"
    sub.mkdir()
    assert "diff --git" in workspace_diff(str(sub), str(sub), "old name.txt", staged=True)["out"]
