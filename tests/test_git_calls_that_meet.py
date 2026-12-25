"""Two git calls in one repository can meet; the work of a parallel worker was lost (2 of 2,482 runs on Windows)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness import edit_engines, git_spawn, worktrees

HALF_MADE = "fatal: failed to read C:/Users/Jane Doe/app/.git/worktrees/pmedit-7f26da9f/commondir: No such file or directory"
CONFIG = ("warning: unable to access 'C:/Users/Jane Doe/app/.git/config': Permission denied\n"
          "fatal: unknown error occurred while reading the configuration files")


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "app"
    path.mkdir()
    (path / "a.txt").write_bytes(b"one\n")
    for args in (("init", "-q"), ("config", "user.name", "a"), ("config", "user.email", "a@b"),
                 ("add", "-A"), ("commit", "-q", "-m", "x")):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    return str(path)


def _meet(monkeypatch, word, said, times=2):
    """Each git command with ``word`` fails ``times`` times with ``said``."""
    run, left = subprocess.run, {}

    def git(command, **options):
        key = tuple(map(str, command))
        if word in key and left.setdefault(key, times):
            left[key] -= 1
            text = options.get("text") or options.get("encoding")
            return subprocess.CompletedProcess(command, 128, "" if text else b"", said if text else said.encode())
        return run(command, **options)

    monkeypatch.setattr(git_spawn.subprocess, "run", git)
    monkeypatch.setattr(git_spawn.time, "sleep", lambda _s: None)
    return left


@pytest.mark.parametrize("said", [HALF_MADE, CONFIG])
@pytest.mark.parametrize("word", ["add", "remove", "diff", "-D", "reset"])
def test_the_work_of_a_worker_survives_a_meeting(repo, monkeypatch, word, said):
    left = _meet(monkeypatch, word, said)
    errors: list = []
    with edit_engines.managed_worktree(repo, cleanup_errors=errors) as path:
        Path(path, "b.txt").write_bytes(b"new\n")
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True).stdout.strip()
        patch, files = edit_engines.finalize_worktree_patch(path, base)
    assert files == ["b.txt"] and "+new" in patch
    assert errors == []
    assert left and not any(left.values())
    assert len(worktrees.list_worktrees(repo)) == 1


def test_another_error_is_not_tried_again(monkeypatch):
    calls = []
    monkeypatch.setattr(git_spawn.subprocess, "run", lambda command, **_o: calls.append(command) or
                        subprocess.CompletedProcess(command, 128, "", "fatal: not a git repository"))
    assert git_spawn.run_git(["git", "status"]).returncode == 128
    with pytest.raises(subprocess.CalledProcessError):
        git_spawn.run_git(["git", "status"], check=True)
    assert len(calls) == 2


def test_a_meeting_that_does_not_end_gives_its_error(monkeypatch):
    calls = []
    monkeypatch.setattr(git_spawn.time, "sleep", lambda _s: None)
    monkeypatch.setattr(git_spawn.subprocess, "run", lambda command, **_o: calls.append(command) or
                        subprocess.CompletedProcess(command, 128, b"", CONFIG.encode()))
    assert b"Permission denied" in git_spawn.run_git(["git", "status"]).stderr
    assert len(calls) == 6
