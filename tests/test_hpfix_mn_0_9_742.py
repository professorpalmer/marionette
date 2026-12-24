"""Smaller faults that the audit of v0.9.741 found in the code of v0.9.740."""
from __future__ import annotations

import os
import subprocess
import sys
import types

import pytest

from harness import command_hints, command_jobs, diffreview, tool_dispatch
from harness.checkpoint_hunks import CheckpointHunkTracker
from harness.checkpoints import CheckpointStore

KEY = "-----BEGIN PRIVATE KEY-----\n" + "QUJD\n" * 12000 + "-----END PRIVATE KEY-----\ndone\n"


@pytest.mark.parametrize("command", [
    "sudo -nu root grep x", "sudo -uroot grep x", "sudo -n grep x", "env - grep x", "env - A=1 grep x",
    "( (grep x))", "( ( grep x", "sudo -u root -n grep x",
])
def test_the_program_behind_a_wrapper(command):
    assert command_hints.exit_status_program(command).rstrip(")") == "grep"


@pytest.mark.parametrize("command,answer", [
    ("git diff --no-index a b", True), ("[[ -f x ]]", True), ("git diff a b", False),
    ("git diff -- --no-index", False), ("git log --no-index", False),
])
def test_exit_one_that_is_an_answer(command, answer):
    assert command_hints.is_informational_exit(command, 1) is answer


def test_a_refused_path_is_not_a_missing_path():
    refused = command_hints.command_failure_hint("touch /etc/x", 1, "touch: cannot touch '/etc/x': Permission denied")
    missing = command_hints.command_failure_hint("ls x", 2, "ls: cannot access 'x': No such file or directory")
    assert "ownership" in refused and "does not exist" in missing


def test_output_that_a_mask_makes_short_shows_one_time(tmp_path):
    session = types.SimpleNamespace(state_dir=str(tmp_path), harness_session_id="")
    shown, recovery = tool_dispatch._recoverable_command_output(session, KEY)
    assert shown.count("done") == 1 and "omitted" not in shown and recovery["output_chars"] == len(KEY)
    shown, _ = command_jobs._bound_or_spill_output(types.SimpleNamespace(), "job", KEY)
    assert shown.count("done") == 1 and "QUJD" not in shown


def test_long_output_of_a_job_keeps_source_code():
    text = "password = get_password()\nPASSWORD=hunter2x\n" + "x\n" * 200000
    shown, _ = command_jobs._bound_or_spill_output(types.SimpleNamespace(), "job", text)
    assert "password = get_password()" in shown and "hunter2x" not in shown


@pytest.mark.parametrize("line,path", [
    ('diff --git "a/old\\303\\251" b/a b/r', "a b/r"), ("diff --git a/x b/x", "x"), ("diff --git a/x b/y", "y"),
])
def test_the_new_name_of_a_binary_rename(line, path):
    assert diffreview._header_path(line) == path


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def tracker(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@example.com")
    _git(repo, "config", "user.name", "a")
    (repo / "f.txt").write_text("".join(f"l{n}\n" for n in range(40)), encoding="utf-8")
    if sys.platform != "win32":
        os.symlink("/one", repo / "link")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x")
    store = CheckpointStore(str(repo), session_id="s")
    return repo, CheckpointHunkTracker(store, session_id="s")


def _sources(tracker):
    return {"".join(line for line in hunk["lines"] if line[:1] == "+").strip(): hunk["source"]
            for row in tracker.recompute()["files"] for hunk in row["hunks"]}


def test_a_revert_moves_the_marks_of_the_lines_below(tracker):
    repo, hunks = tracker
    hunks.ensure_baseline()
    lines = (repo / "f.txt").read_text(encoding="utf-8").splitlines(True)
    (repo / "f.txt").write_text("".join([*lines[:3], "AGENT\n" * 3, *lines[3:]]), encoding="utf-8")
    hunks.record_agent_write("f.txt")
    lines = (repo / "f.txt").read_text(encoding="utf-8").splitlines(True)
    (repo / "f.txt").write_text("".join([*lines[:30], "EXT\n", *lines[30:]]), encoding="utf-8")
    hunks.fs_notify("f.txt")
    first = hunks.recompute()["files"][0]["hunks"][0]
    assert first["source"] == "agent" and hunks.revert_hunk(first["id"])["ok"]
    assert _sources(hunks) == {"+EXT": "external"}


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_a_link_to_a_place_outside_is_a_write_of_the_agent(tracker):
    repo, hunks = tracker
    hunks.ensure_baseline()
    (repo / "link").unlink()
    os.symlink("/two", repo / "link")
    hunks.record_agent_write("link")
    assert list(_sources(hunks).values()) == ["agent"]
