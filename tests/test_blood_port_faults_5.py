"""Faults that the port of the backend to another language found in v0.9.755."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction
from harness.pilot_guards import normalize_action_args


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def _commit(repo: Path, text: str, name: str = "a.txt") -> None:
    (repo / name).write_bytes(text.encode())
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    _git(folder, "init", "-q")
    for key, value in (("user.name", "t"), ("user.email", "t@localhost"), ("core.autocrlf", "false")):
        _git(folder, "config", key, value)
    _commit(folder, "".join(f"{n}\n" for n in range(1, 21)))
    return folder


def _patch(repo: Path, old: str, new: str) -> str:
    """The diff of a worker that changed *old* to *new* in the present file. The file stays as it is."""
    file = repo / "a.txt"
    before = file.read_bytes()
    file.write_bytes(before.replace(old.encode(), new.encode(), 1))
    diff = _git(repo, "diff")
    file.write_bytes(before)
    _git(repo, "update-index", "--refresh")
    return diff


def _apply(repo: Path, tmp_path: Path, diff: str, **payload):
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(repo)))
    return session._apply_worker_patch([{"type": "patch", "payload": {"unified_diff": diff, **payload}}])


def test_a_patch_with_a_conflict_leaves_the_git_index_as_it_was(repo, tmp_path):
    diff = _patch(repo, "10\n", "ten\n")
    _commit(repo, (repo / "a.txt").read_text().replace("10\n", "TEN\n"))
    applied, _files, message = _apply(repo, tmp_path, diff)
    assert not applied, message
    assert _git(repo, "status", "--porcelain") == ""
    # The next patch for the file goes in.
    applied, _files, message = _apply(repo, tmp_path, _patch(repo, "TEN\n", "10\n"))
    assert applied, message


@pytest.mark.parametrize("named", [{"files": ["a.txt"]}, {}])
def test_a_merged_patch_is_in_the_file_and_not_in_the_index(repo, tmp_path, named):
    diff = _patch(repo, "10\n", "ten\n")
    _commit(repo, (repo / "a.txt").read_text().replace("8\n", "eight\n", 1))
    (repo / "mine.txt").write_text("not part of the patch")
    # A worker can leave out the names.
    applied, files, message = _apply(repo, tmp_path, diff, **named)
    assert applied and "3way" in message and files == ["a.txt"]
    assert "\neight\n9\nten\n" in (repo / "a.txt").read_text()
    assert _git(repo, "status", "--porcelain") == " M a.txt\n?? mine.txt\n"  # As a patch that fits.


def test_the_words_of_the_parser_are_not_in_the_key_of_a_call():
    plain, named = PilotAction(kind="todo"), PilotAction(kind="todo")
    named.provider_name = "TODO"
    assert normalize_action_args("todo", plain) == normalize_action_args("todo", named)
    assert "general" not in normalize_action_args("todo", plain)
    facts = PilotAction(kind="memory", memory_category="project")
    assert "project" in normalize_action_args("memory", facts)


def test_a_patch_names_both_paths_of_a_rename():
    from harness.diffreview import changed_paths

    rename = 'diff --git a/old b.txt b/new.txt\nsimilarity index 90%\nrename from old b.txt\nrename to new.txt\n'
    gone = "diff --git a/x.py b/x.py\ndeleted file mode 100644\n--- a/x.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n"
    assert changed_paths(rename + gone) == ["old b.txt", "new.txt", "x.py"]
    moved = "diff --git a/a/x.py b/b/x.py\nsimilarity index 100%\nrename from a/x.py\nrename to b/x.py\n"
    assert changed_paths(moved) == ["a/x.py", "b/x.py"]
    copied = "diff --git a/x b/y b/y\nsimilarity index 100%\ncopy from x\ncopy to y b/y\n"
    assert changed_paths(copied) == ["y b/y"]


@pytest.mark.skipif(os.name == "nt", reason="a file has no such mode there")
@pytest.mark.parametrize("text", ["", "ten\n"])
def test_a_patch_that_makes_a_file_executable(repo, tmp_path, text):
    file = repo / "a.txt"
    before = file.read_bytes()
    file.write_bytes(before.replace(b"10\n", text.encode() or b"10\n"))
    file.chmod(0o755)
    diff = _git(repo, "diff")
    file.chmod(0o644)  # The text of the patch is there, the mode is not.
    applied, _files, message = _apply(repo, tmp_path, diff)
    assert applied and message != "already applied"
    assert file.stat().st_mode & 0o100
    assert (text or "10\n") in file.read_text()
    assert _apply(repo, tmp_path, diff)[2] == "already applied"


@pytest.mark.skipif(os.name == "nt", reason="a file has no such mode there")
def test_a_patch_with_a_new_executable_file_that_is_there_already(repo, tmp_path):
    script = repo / "run.sh"
    script.write_text("echo hi\n")
    script.chmod(0o755)
    _git(repo, "add", "-N", "run.sh")
    diff = _git(repo, "diff")
    _git(repo, "reset", "-q")
    script.chmod(0o644)
    assert _apply(repo, tmp_path, diff)[0]
    assert script.stat().st_mode & 0o100


@pytest.mark.skipif(os.name == "nt", reason="a file has no such mode there")
def test_a_patch_with_a_link_leaves_the_mode_of_the_target(repo, tmp_path):
    script = repo / "run.sh"
    script.write_text("echo hi\n")
    script.chmod(0o755)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "script")
    (repo / "tool").symlink_to("run.sh")
    _git(repo, "add", "-N", "tool")
    diff = _git(repo, "diff")
    _git(repo, "reset", "-q")
    assert "120000" in diff
    assert _apply(repo, tmp_path, diff)[2] == "already applied"
    assert script.stat().st_mode & 0o777 == 0o755


@pytest.mark.skipif(os.name == "nt", reason="a file has no such mode there")
@pytest.mark.parametrize("case", ["clean", "merge", "conflict"])
def test_a_patch_keeps_a_private_file_private(repo, tmp_path, case):
    diff = _patch(repo, "10\n", "ten\n")
    old, new = {"clean": ("", ""), "merge": ("8\n", "eight\n"), "conflict": ("10\n", "TEN\n")}[case]
    if old:
        _commit(repo, (repo / "a.txt").read_text().replace(old, new, 1))
    (repo / "a.txt").chmod(0o600)
    applied, _files, message = _apply(repo, tmp_path, diff)
    assert applied is (case != "conflict"), message
    assert (repo / "a.txt").stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="a file has no such mode there")
def test_a_private_file_with_a_new_name_stays_private(repo, tmp_path):
    _git(repo, "mv", "a.txt", "b.txt")
    diff = _git(repo, "diff", "--cached", "-M")
    _git(repo, "reset", "-q", "--hard")
    (repo / "a.txt").chmod(0o600)
    applied, _files, message = _apply(repo, tmp_path, diff)
    assert applied and not (repo / "a.txt").exists(), message
    assert (repo / "b.txt").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("before", ["conflict", "touch", "edit"])
def test_a_merge_goes_into_the_file_as_it_is_now(repo, tmp_path, before):
    """git compares the times in its index, so the file of a refused patch did not match it."""
    good, bad = _patch(repo, "12\n", "twelve\n"), _patch(repo, "9\n", "nine\n")
    _commit(repo, (repo / "a.txt").read_text().replace("\n9\n", "\nNINE\n"))
    if before == "conflict":
        assert not _apply(repo, tmp_path, bad)[0]
    elif before == "touch":
        os.utime(repo / "a.txt", (1, 1))
    else:  # A worker or the user changed the file, and nobody staged it.
        (repo / "a.txt").write_bytes((repo / "a.txt").read_bytes().replace(b"\n18\n", b"\neighteen\n"))
    applied, _files, message = _apply(repo, tmp_path, good)
    assert applied, message
    text = (repo / "a.txt").read_text()
    assert "\nNINE\n" in text and "\ntwelve\n" in text and ("\neighteen\n" in text) == (before == "edit")
    assert _git(repo, "diff", "--cached") == ""


def test_two_mcp_tools_whose_names_differ_in_case_are_two_calls():
    calls = [PilotAction(kind="call_mcp", tool=tool, arguments={"id": 1}) for tool in ("srv.Delete", "srv.delete")]
    assert normalize_action_args("call_mcp", calls[0]) != normalize_action_args("call_mcp", calls[1])


@pytest.mark.skipif(os.name == "nt", reason="git makes a plain file of a link there")
@pytest.mark.parametrize("old", ["other", "a.txt"])
def test_a_refused_patch_gives_a_link_back(repo, tmp_path, old):
    link = repo / "link"

    def point(target):
        if link.is_symlink():
            link.unlink()
        link.symlink_to(target)

    point("first")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "link")
    point("run")
    diff = _git(repo, "diff")
    point(old)
    _git(repo, "commit", "-q", "-a", "-m", "other target")
    applied, _files, message = _apply(repo, tmp_path, diff)
    assert not applied, message
    assert link.is_symlink() and os.readlink(link) == old
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.skipif(os.name == "nt", reason="the program is a shell script")
def test_a_merge_does_not_start_a_program_of_the_project_settings(repo, tmp_path):
    diff = _patch(repo, "10\n", "ten\n")
    _commit(repo, (repo / "a.txt").read_text().replace("8\n", "eight\n", 1))
    script = tmp_path / "watch.sh"
    script.write_text(f"#!/bin/sh\ntouch '{tmp_path / 'started'}'\n")
    script.chmod(0o755)
    _git(repo, "config", "core.fsmonitor", str(script))
    applied, _files, message = _apply(repo, tmp_path, diff)
    assert applied and "3way" in message
    assert not (tmp_path / "started").exists()


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
def test_a_refused_patch_keeps_a_file_that_nobody_can_read(repo, tmp_path, monkeypatch, error):
    import builtins

    diff = _patch(repo, "10\n", "ten\n")
    _commit(repo, (repo / "a.txt").read_text().replace("10\n", "TEN\n"))
    file, real_open = repo / "a.txt", builtins.open
    before = file.read_bytes()

    def no_read(path, mode="r", *args, **kwargs):
        if str(path) == str(file) and mode == "rb":
            raise error(13, "no")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", no_read)
    applied, _files, message = _apply(repo, tmp_path, diff)
    monkeypatch.undo()
    assert not applied, message
    # Only a file that was not there goes away.
    assert file.exists() == (error is PermissionError)
    if error is PermissionError:
        assert file.read_bytes() == before and "cannot read a.txt" in message


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="the user can read each file there")
def test_a_refused_patch_keeps_a_file_with_no_rights(repo, tmp_path):
    diff = _patch(repo, "10\n", "ten\n")
    file = repo / "a.txt"
    file.write_text("text that is in no commit\n")
    file.chmod(0)
    assert not _apply(repo, tmp_path, diff)[0]
    file.chmod(0o600)
    assert file.read_text() == "text that is in no commit\n"
