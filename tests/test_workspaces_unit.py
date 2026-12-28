"""Direct unit tests for harness.workspaces (list / switch / create guards).

API peel tests mock this module; these exercise the real git-backed helpers.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from harness.workspaces import (
    list_workspaces,
    switch_workspace,
)


def _git(repo: str | Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(tmp_path: Path, *, branch: str = "main") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", branch)
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "t@example.com")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "initial")
    return repo



def test_list_workspaces_marks_active_and_dirty(tmp_path):
    repo = _init_repo(tmp_path)
    _git(repo, "branch", "feature")

    rows = list_workspaces(str(repo))
    by_name = {r["name"]: r for r in rows}
    assert set(by_name) >= {"main", "feature"}
    assert by_name["main"]["active"] is True
    assert by_name["main"]["dirty"] is False
    assert by_name["feature"]["active"] is False
    assert by_name["feature"]["dirty"] is False

    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    dirty_rows = list_workspaces(str(repo))
    dirty_by_name = {r["name"]: r for r in dirty_rows}
    assert dirty_by_name["main"]["active"] is True
    assert dirty_by_name["main"]["dirty"] is True
    assert dirty_by_name["feature"]["dirty"] is False



def test_switch_workspace_soft_refuses_branch_locked_in_worktree(tmp_path):
    """pmedit/pmworker-style branches live in sibling worktrees — don't toast a git fatal."""
    repo = _init_repo(tmp_path)
    _git(repo, "branch", "pmedit-deadbeef")
    wt = tmp_path / "wt-pmedit"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", str(wt), "pmedit-deadbeef"],
        check=True,
        capture_output=True,
        text=True,
    )

    result = switch_workspace(str(repo), "pmedit-deadbeef")
    assert result["ok"] is False
    assert result.get("worktree_busy") is True
    assert result.get("worktree_path")
    assert "pmedit-deadbeef" in result["error"]
    assert "worktree" in result["error"].lower()
    # Still on main — no partial checkout.
    active = [r for r in list_workspaces(str(repo)) if r["active"]]
    assert active and active[0]["name"] == "main"

    listed = {r["name"]: r for r in list_workspaces(str(repo))}
    assert "pmedit-deadbeef" not in listed  # The scratch branch of a worker.
    assert "worktree_path" not in listed["main"]



def test_switch_workspace_reports_tracked_dirty_paths(tmp_path):
    repo = _init_repo(tmp_path)
    _git(repo, "branch", "feature")
    (repo / "README.md").write_text("tracked dirty\n", encoding="utf-8")

    result = switch_workspace(str(repo), "feature")
    assert result["ok"] is False
    assert result.get("dirty") is True
    assert "README.md" in (result.get("dirty_paths") or [])
    assert "README.md" in result["error"]
