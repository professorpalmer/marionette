"""Faults that the release audit of v0.9.774 found."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest



def test_a_branch_name_can_hold_a_line_separator(tmp_path):
    from harness.git_workspace import workspace_branches
    from harness.workspaces import _origin_branch_names, list_workspaces

    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one"], check=True)
    names = ["a\u2028b", "main", "x\u00a0"]
    if any(subprocess.run([*git, "branch", name]).returncode for name in (names[0], names[2])):
        pytest.skip("this file system refuses the name")
    assert [b["name"] for b in workspace_branches(str(tmp_path), str(tmp_path))["branches"]] == names
    assert sorted(w["name"] for w in list_workspaces(str(tmp_path))) == names
    subprocess.run([*git, "update-ref", "refs/remotes/origin/dest\u00a0", "HEAD"], check=True)
    assert _origin_branch_names(str(tmp_path)) == {"dest\u00a0"}



@pytest.mark.parametrize("whole", [False, True])
def test_a_failed_mcp_reload_shows_no_key(whole):
    from harness.send_loop import SendLoopMixin

    error = "connect failed Authorization: Bearer sk-abcdef1234567890abcdef1234567890"

    def reload():
        if whole:
            raise RuntimeError(error)
        return {"servers": {"srv": "error: " + error, "good": 3}}

    text = next(SendLoopMixin._dispatch_reload_mcp(SimpleNamespace(reload_mcp_tools=reload))).data["text"]
    assert "sk-abcdef" not in text and "connect failed" in text and (whole or "good=3" in text)
