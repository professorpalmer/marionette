"""Gitignored scratch named in a goal must not block worker worktrees.

Before: a goal mentioning a gitignored directory (e.g. repos cloned under
tmp/) seeded every file beneath it, then commit_seed_baseline ran
``git add -- <path>`` per file with check=True. git refuses ignored paths,
so one ignored file failed the seed baseline, the worktree, and every job in
the dispatch.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from harness.worktree_seed import commit_seed_baseline
from harness.worktrees import add_worktree, remove_worktree


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)



def test_baseline_with_only_ignored_paths_commits_nothing(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text("scratch/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "init")
    wt_path = add_worktree(str(repo), branch="seed-only-ignored", base="HEAD")["path"]
    try:
        (Path(wt_path) / "scratch").mkdir()
        (Path(wt_path) / "scratch" / "a.txt").write_text("x\n", encoding="utf-8")
        assert commit_seed_baseline(wt_path, ["scratch/a.txt"]) == 0
    finally:
        remove_worktree(str(repo), wt_path, force=True)
