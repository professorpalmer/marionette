"""Faults that the audit of v0.9.772 confirmed."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time

import pytest

from harness.autobudget import AutoBudget
from harness.command_hints import command_failure_hint
from harness.pilot import PilotAction
from harness.pilot_guards import dedupe_dispatch_actions
from harness.skill_store import Skill, SkillStore
from test_blood_port_faults import _steps, session  # noqa: F401 - a fixture


def test_a_very_large_end_time_of_a_loop_is_a_wrong_input(monkeypatch):
    from harness.api import session_control

    monkeypatch.setattr(session_control, "_goal_pilot", lambda _svc: (object(), None))
    status, reply = session_control.post_session_loop({"prompt": "x", "until": 10 ** 400}, None)
    assert status == 400 and "until" in reply["error"]


def test_a_stop_at_the_end_of_a_round_is_a_stop(session):  # noqa: F811
    session.pilot = _steps([])
    reasons = []
    for event in session.run_auto("find the room", AutoBudget()):
        if event.kind == "message":
            session._cancel.set()
        if event.kind == "auto_halt":
            reasons.append(event.data["reason"])
    assert reasons == ["cancelled"]


def test_a_star_in_a_file_name_is_no_pattern(tmp_path):
    from harness.git_spawn import run_git
    from harness.git_workspace import workspace_diff

    def git(*args):
        assert run_git(["git", *args], cwd=str(tmp_path), capture_output=True).returncode == 0

    git("init", "-q")
    names = ["a[b].txt", "ab.txt"]
    for text in ("one\n", "two\n"):
        for name in names:
            (tmp_path / name).write_bytes(text.encode())
        if text == "one\n":
            git("add", ".")
    out = workspace_diff(str(tmp_path), str(tmp_path), "a[b].txt")["out"]
    assert out.count("diff --git") == 1 and "a[b].txt" in out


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


def test_swarms_with_other_tasks_are_two_swarms():
    one, two = (PilotAction(kind="run_swarm", goal="look", tasks=[task]) for task in ("the door", "the window"))
    assert dedupe_dispatch_actions([one, two, one]) == [one, two]


def test_an_empty_internal_folder_has_no_items(session):  # noqa: F811
    session.pilot = _steps([{"kind": "list_dir", "path": "job://"}])
    session._do_list_dir = lambda _act: (True, "success", "(empty directory)")
    heads = [e.data["artifacts"][0]["headline"] for e in session.send("list") if e.kind == "action_result"]
    assert heads == ["Listed 0 items in job://"]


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


def test_names_that_differ_by_a_symbol_are_different_skills(tmp_path):
    store = SkillStore(str(tmp_path))
    for name in ("C", "C++", "C#"):
        store.save(Skill(name=name, body=f"about {name}", state="active"))
    assert sorted(s.name for s in store.list()) == ["C", "C#", "C++"]
    # A file with the older name moves and stays the same skill.
    old = SkillStore(str(tmp_path / "old"))
    (old.root / "active" / "f-tips.md").write_text(Skill(name="F# tips", body="x", state="active").to_markdown(), encoding="utf-8")
    assert old.update("f-tips", body="y").body == "y"
    assert [s.body for s in old.list()] == ["y"]


@pytest.mark.parametrize("output, missing", [
    ("AssertionError: not found", ""),
    ("publish: widget: not found", ""),
    ("my-sh: widget: not found", ""),
    ("sh: foo: not found", "foo"),
    ("zsh: command not found: foo", "foo"),
    ("zsh:1: command not found: foo", "foo"),
    ("zsh: command not found: ./foo", ""),
    ("zsh: command not found: /opt/x/pip", ""),
    ("sh: 1: ./python: not found", ""),
    ("zsh: command not found: my foo\r\nmore", "`my foo`"),
    ("/bin/sh: 1: foo: not found", "foo"),
    ("bash: line 3: foo: command not found", "foo"),
    ("-bash: foo: command not found", "foo"),
])
def test_only_a_shell_says_that_a_program_is_missing(output, missing):
    hint = command_failure_hint("run", 1, output) or ""
    assert ("not installed" in hint) == bool(missing) and missing in hint


@pytest.mark.parametrize("one, other", [
    ("Never use \u00e9", "Never  use \u00e9."), ("Never use Stra\u00dfe", "Never use STRASSE"), ("Use C++", "use  c++")])
def test_two_ways_to_write_a_rule_are_one_rule(tmp_path, one, other):
    from harness.rule_store import Rule, RuleStore

    store = RuleStore(str(tmp_path / "rules.json"))
    store.add(Rule(text=one))
    store.add(Rule(text=other))
    assert [r.text for r in store.list()] == [other]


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
