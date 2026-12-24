"""A git filter program of the repository does not run in a checkpoint."""
from __future__ import annotations

import os
import subprocess

import pytest

from harness import checkpoints
from harness.checkpoints import CheckpointStore


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True).stdout


def _set_filter(repo, scope, name="up"):
    # The clean step changes the text, and the smudge step does not undo it.
    _git(repo, "config", scope, f"filter.{name}.clean", "tr a-z A-Z")
    _git(repo, "config", scope, f"filter.{name}.smudge", "cat")
    _git(repo, "config", scope, f"filter.{name}.required", "true")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(home / "state"))
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "t")
    _git(path, "config", "core.autocrlf", "false")
    (path / ".gitattributes").write_bytes(b"*.txt filter=up\n*.eq filter=a=b\n")
    (path / ".gitignore").write_bytes(b"ignored.txt\n")
    return path


def _commit(repo, **files):
    for name, text in files.items():
        (repo / f"{name}.txt").write_bytes(text)
    _git(repo, "add", "-A", "-f")
    _git(repo, "commit", "-qm", "i")


def test_snapshot_and_restore_keep_the_bytes(repo):
    _set_filter(repo, "--local")
    _set_filter(repo, "--local", "a=b")
    # Files that did not change since the commit, one of them also ignored, and
    # one that is gone from the disk.
    _commit(repo, same=b"same\n", ignored=b"kept\n", gone=b"gone\n")
    (repo / "gone.txt").unlink()
    (repo / "new.txt").write_bytes(b"two\n")
    (repo / "odd.eq").write_bytes(b"odd\n")
    store = CheckpointStore(str(repo))
    made = store.snapshot("one", "manual")
    assert made
    for name, want in {"same.txt": b"same\n", "ignored.txt": b"kept\n",
                       "new.txt": b"two\n", "odd.eq": b"odd\n"}.items():
        assert _git(repo, "cat-file", "blob", f"{made}:{name}") == want
        (repo / name).write_bytes(b"other\n")
    assert store.restore(made)["ok"]
    assert (repo / "same.txt").read_bytes() == b"same\n"
    assert (repo / "ignored.txt").read_bytes() == b"kept\n"
    assert (repo / "new.txt").read_bytes() == b"two\n"
    assert (repo / "odd.eq").read_bytes() == b"odd\n"
    assert store.diff(made)["files"] == []


def test_unchanged_file_is_no_hunk(repo):
    _set_filter(repo, "--local")
    _commit(repo, same=b"same\n")
    # An old file: git trusts the index for it and does not read it again.
    os.utime(repo / "same.txt", (1, 1))
    _git(repo, "update-index", "--refresh")
    tracker = CheckpointStore(str(repo), session_id="s").hunk_tracker()
    assert tracker.ensure_baseline()
    live = tracker.recompute()
    assert live["ok"] and live["files"] == []


def test_filter_of_the_user_config_stays_on(repo):
    _set_filter(repo, "--global")
    _commit(repo, a=b"one\n")
    (repo / "a.txt").write_bytes(b"two\n")
    made = CheckpointStore(str(repo)).snapshot("one", "manual")
    assert _git(repo, "cat-file", "blob", f"{made}:a.txt") == b"TWO\n"


def test_checkpoint_of_an_older_version_uses_its_filter(repo, monkeypatch):
    _set_filter(repo, "--local")
    _git(repo, "config", "filter.up.smudge", "tr A-Z a-z")
    _commit(repo, a=b"one\n")
    (repo / "a.txt").write_bytes(b"two\n")
    store = CheckpointStore(str(repo))
    with monkeypatch.context() as old:
        old.setattr(checkpoints, "local_filters_off", lambda *_: (frozenset(), {}))
        made = store.snapshot("old", "manual")
    rows = store._list_raw_checkpoints()
    for row in rows:
        row.pop("raw_bytes", None)
    store._write_checkpoints(rows)
    (repo / "a.txt").write_bytes(b"three\n")
    assert store.restore(made)["ok"]
    assert (repo / "a.txt").read_bytes() == b"two\n"
