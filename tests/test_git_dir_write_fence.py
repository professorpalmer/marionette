"""Native file tools never write inside a .git directory."""

from __future__ import annotations

import os

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.paths import targets_git_dir
from harness.pilot import PilotAction


def _session(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / ".git" / "hooks").mkdir(parents=True)
    (workspace / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (workspace / "src").mkdir()
    (workspace / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(state))
    cfg.repo = str(workspace)
    return ConversationalSession(cfg), workspace


GIT_TARGETS = [
    ".git/hooks/pre-commit",
    ".git/config",
    ".GIT/hooks/post-checkout",
    "vendor/sub/.git/hooks/pre-push",
    "./src/../.git/HEAD",
]



def test_symlink_into_git_dir_is_caught(tmp_path):
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    os.symlink(str(tmp_path / ".git" / "hooks"), str(tmp_path / "hooks-link"))
    assert targets_git_dir(str(tmp_path / "hooks-link" / "pre-commit"), str(tmp_path))



@pytest.mark.parametrize("rel", GIT_TARGETS[:3])
def test_write_file_refuses_git_dir(tmp_path, rel):
    session, workspace = _session(tmp_path)
    ok, status, msg = session._do_write_file(PilotAction(kind="write_file", path=rel, content="#!/bin/sh\n"))
    assert not ok
    assert status == "path_traversal"
    assert ".git" in msg
    assert not (workspace / ".git" / "hooks" / "pre-commit").exists()
    assert (workspace / ".git" / "config").read_text(encoding="utf-8") == "[core]\n"
