"""A worker can add or change a file that is no text, and the change goes in."""
from __future__ import annotations

import subprocess
import time

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.diffreview import parse_unified_diff
from harness.edit_engines import finalize_worktree_patch
from harness.swarm_model_pin import native_worker_payload
from harness.worker import _is_null_device_sink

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


def test_a_changed_and_a_new_picture_go_in(project):
    repo, patch, files = project
    done, _files, message = _session(repo)._apply_worker_patch(
        [{"type": "patch", "payload": {"unified_diff": patch, "files": files}}])
    assert done, message
    assert _bytes(repo) == [b"two\n", NEW, NEW]


@pytest.mark.parametrize("decision,scope,result,left", [
    ("accept", "review", [b"two\n", NEW, NEW], None),
    ("reject", "review", [b"one\n", OLD, None], None),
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


@pytest.mark.parametrize("path,null", [
    ("/dev/null", True), ("//dev//null/", True), (r"C:\dev\null", True), ("NUL", True), (r"\\.\nul", True),
    ("/dev/stdout", True), ("//dev//stdout", True), (r"C:\dev\stderr", True), ("/srv/mydev/null", False), ("/srv/dev/null", False), ("/dev/null2", False), ("", False),
])
def test_only_the_null_device_is_no_write(path, null):
    assert _is_null_device_sink(path) is null


@pytest.mark.parametrize("adapter,effort,flag", [
    ("claude-code", "off", "low"), ("claude-code", "HIGH", "high"), ("codex", "off", "model_reasoning_effort=none"),
])
def test_a_program_gets_an_effort_that_it_has(adapter, effort, flag):
    payload = native_worker_payload(adapter, {"reasoning_effort": effort}, expects_diff=False)
    assert payload["extra_args"][1] == flag


def test_a_committed_build_file_is_work(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "a")
    (repo / "p.egg-info").mkdir()
    (repo / "p.egg-info" / "PKG-INFO").write_bytes(b"one\n")
    (repo / ".DS_Store").write_bytes(OLD)
    _git(repo, "add", "-f", ".")
    _git(repo, "commit", "-qm", "x")
    (repo / "p.egg-info" / "PKG-INFO").write_bytes(b"two\n")
    (repo / "p.egg-info" / "new.txt").write_bytes(b"new\n")
    (repo / ".DS_Store").unlink()
    (repo / ".coverage").write_bytes(b"new\n")
    assert sorted(finalize_worktree_patch(str(repo))[1]) == [".DS_Store", "p.egg-info/PKG-INFO"]
