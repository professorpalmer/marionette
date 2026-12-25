"""Faults that the port of the backend to another language found in v0.9.755."""
from __future__ import annotations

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


def _apply(repo: Path, tmp_path: Path, diff: str):
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(repo)))
    return session._apply_worker_patch([{"type": "patch", "payload": {"files": ["a.txt"], "unified_diff": diff}}])


def test_a_patch_with_a_conflict_leaves_the_git_index_as_it_was(repo, tmp_path):
    diff = _patch(repo, "10\n", "ten\n")
    _commit(repo, (repo / "a.txt").read_text().replace("10\n", "TEN\n"))
    applied, _files, message = _apply(repo, tmp_path, diff)
    assert not applied, message
    assert _git(repo, "status", "--porcelain") == ""
    # The next patch for the file goes in.
    applied, _files, message = _apply(repo, tmp_path, _patch(repo, "TEN\n", "10\n"))
    assert applied, message


def test_a_merged_patch_is_in_the_file_and_in_the_index(repo, tmp_path):
    diff = _patch(repo, "10\n", "ten\n")
    _commit(repo, (repo / "a.txt").read_text().replace("8\n", "eight\n", 1))
    applied, _files, message = _apply(repo, tmp_path, diff)
    assert applied and "3way" in message
    assert "\neight\n9\nten\n" in (repo / "a.txt").read_text()
    assert _git(repo, "status", "--porcelain") == "M  a.txt\n"


def test_the_words_of_the_parser_are_not_in_the_key_of_a_call():
    plain, named = PilotAction(kind="todo"), PilotAction(kind="todo")
    named.provider_name = "TODO"
    assert normalize_action_args("todo", plain) == normalize_action_args("todo", named)
    assert "general" not in normalize_action_args("todo", plain)
    facts = PilotAction(kind="memory", memory_category="project")
    assert "project" in normalize_action_args("memory", facts)
