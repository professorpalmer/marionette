"""Faults that the port of the backend to another language found in v0.9.755."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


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



@pytest.mark.parametrize("before", ["edit"])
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



@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="the user can read each file there")
def test_a_refused_patch_keeps_a_file_with_no_rights(repo, tmp_path):
    diff = _patch(repo, "10\n", "ten\n")
    file = repo / "a.txt"
    file.write_text("text that is in no commit\n")
    file.chmod(0)
    assert not _apply(repo, tmp_path, diff)[0]
    file.chmod(0o600)
    assert file.read_text() == "text that is in no commit\n"
