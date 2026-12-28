"""Single-source-of-truth path containment (harness.paths.path_within).

Guards the boundary case the audit flagged: two near-identical containment
checks that disagreed on whether the parent dir is "inside" itself. is_safe_path
(file tools) allows it; _is_confined (worktree confinement) forbids it. Both now
delegate to path_within, so the difference is one explicit flag, not a fork.
"""
import os
import tempfile

from harness.paths import (
    resolve_workspace_path,
)
from harness.worktrees import _is_confined



def test_resolve_workspace_path_denies_escape():
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.realpath(tmp)
        outside = os.path.realpath(os.path.join(root, "..", "escape-outside.txt"))
        try:
            resolve_workspace_path(root, "../escape-outside.txt")
            assert False, "expected escape to raise"
        except ValueError as e:
            assert "escapes workspace" in str(e)

        try:
            resolve_workspace_path(root, outside)
            assert False, "expected absolute outside path to raise"
        except ValueError as e:
            assert "escapes workspace" in str(e)



def test_resolve_workspace_path_symlink_escape():
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.realpath(tmp)
        outside = os.path.realpath(os.path.join(root, "..", "outside-secret.txt"))
        with open(outside, "w", encoding="utf-8") as f:
            f.write("nope")
        link = os.path.join(root, "leak")
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            return
        try:
            resolve_workspace_path(root, "leak")
            assert False, "expected symlink escape to raise"
        except ValueError as e:
            assert "escapes workspace" in str(e)


def test_is_confined_rejects_boundary():
    with tempfile.TemporaryDirectory() as tmp:
        managed = os.path.realpath(tmp)
        assert _is_confined(managed, managed) is False               # confinement: strictly inside only
        assert _is_confined(os.path.join(managed, "wt-1"), managed) is True
        assert _is_confined("/tmp", managed) is False
