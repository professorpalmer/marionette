"""A worker can add or change a file that is no text, and the change goes in."""
from __future__ import annotations

import subprocess
import time

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.diffreview import parse_unified_diff
from harness.edit_engines import finalize_worktree_patch

OLD, NEW = b"\x89PNG\x00old\xff" * 40, b"\x89PNG\x00new\xfe" * 60


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def project(tmp_path):
    """The project of the user, and the patch of a worker in a copy of it."""
    repo, copy = tmp_path / "repo", tmp_path / "copy"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "a")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "logo.bin").write_bytes(OLD)
    (repo / "a.txt").write_bytes(b"one\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "x")
    _git(repo, "worktree", "add", "-q", str(copy))
    (copy / "logo.bin").write_bytes(NEW)
    (copy / "icon.bin").write_bytes(NEW)
    (copy / "a.txt").write_bytes(b"two\n")
    patch, files = finalize_worktree_patch(str(copy))
    assert sorted(files) == ["a.txt", "icon.bin", "logo.bin"]
    return repo, patch, files


def _session(repo):
    return ConversationalSession(HarnessConfig(driver="stub-oracle", repo=str(repo)))


def _bytes(repo):
    return [(repo / name).read_bytes() if (repo / name).exists() else None for name in ("a.txt", "logo.bin", "icon.bin")]



@pytest.mark.parametrize("decision,scope,result,left", [
    ("accept", "selected", [b"two\n", OLD, None], ["icon.bin", "logo.bin"]),
])
def test_a_review_does_not_lose_a_picture(project, decision, scope, result, left):
    repo, patch, _files = project
    session = _session(repo)
    parsed = parse_unified_diff(patch)
    session._pending_reviews["r"] = {
        "id": "r", "job_id": "", "target_repo": str(repo), "files": parsed, "created_at": time.time()}
    hunk = next(f for f in parsed if f["hunks"])["hunks"][0]["decision_id"]
    done = session.apply_review("r", {hunk: decision}, scope)
    assert done["ok"], done
    # Git can give the text of a file its own line ends on Windows.
    assert [b and b.replace(b"\r\n", b"\n") for b in _bytes(repo)] == result
    review = session._pending_reviews.get("r")
    assert (sorted(f["path"] for f in review["files"]) if review else None) == left
    if review:  # Now accept what is left.
        assert session.apply_review("r", {})["ok"] and _bytes(repo)[1:] == [NEW, NEW]
