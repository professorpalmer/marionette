"""Real Git regressions for patches spanning worker commits and live edits."""
import subprocess
from pathlib import Path

import pytest

from harness.edit_engines import finalize_worktree_patch, managed_worktree_for_goal


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")
    (path / "test.txt").write_text("hello\n")
    git(path, "add", ".")
    git(path, "commit", "-m", "initial")
    return path



def test_mixed_worker_edits_exclude_seed_and_committed_artifacts(repo):
    (repo / "test.txt").write_text("parent dirty\n")
    (repo / "seed.txt").write_text("parent untracked\n")
    with managed_worktree_for_goal(str(repo), "Change test.txt and seed.txt") as wt:
        baseline = git(wt, "rev-parse", "HEAD")
        path = Path(wt)
        (path / "test.txt").write_text("parent dirty\ncommitted\n")
        (path / "pkg" / "__pycache__").mkdir(parents=True)
        (path / "pkg" / "__pycache__" / "junk.pyc").write_text("cache")
        (path / ".pytest_cache").mkdir()
        (path / ".pytest_cache" / "README.md").write_text("cache")
        git(wt, "add", ".")
        git(wt, "commit", "-m", "worker")
        (path / "test.txt").write_text("parent dirty\ncommitted\nuncommitted\n")
        (path / "new.txt").write_text("new\n")
        patch, files = finalize_worktree_patch(wt, baseline)
        assert set(files) == {"test.txt", "new.txt"}
        assert "+committed" in patch and "+uncommitted" in patch
        assert "+parent dirty" not in patch
        assert "seed.txt" not in patch and "cache" not in patch
