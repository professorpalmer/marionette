"""The branch and the folder of the open project: fourth round."""
from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace

import pytest

import harness.api.workspace as ws_api
from harness import nested_sessions
from tests.test_api_workspace_peel import _svc as _workspace_svc


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path, monkeypatch):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()
    monkeypatch.setenv("HARNESS_REPO", "")  # The open route sets it: put it back after the test.


@pytest.fixture
def tagged(tmp_path):
    """A repository on branch ``main`` that also has a tag ``main``."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(root, "commit", "-q", "--allow-empty", "-m", "one")
    _git(root, "tag", "main")
    return root


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
        check=True, capture_output=True,
    )


def _open(path, tmp_path):
    cfg = SimpleNamespace(repo="", driver="")
    svc = _workspace_svc(cfg, tmp_path)[0]
    recent = []
    svc.record_recent_workspace = recent.append
    code, payload = ws_api.post_workspace_open({"path": str(path)}, svc)
    assert code == 200
    assert cfg.repo == os.environ["HARNESS_REPO"] == payload["repo"]
    assert recent == [payload["repo"]]
    return payload


def test_the_branch_name_with_a_tag_of_the_same_name(tagged, tmp_path):
    assert ws_api._git_branch(str(tagged)) == "main"
    assert _open(tagged, tmp_path)["branch"] == "main"
    _git(tagged, "checkout", "-q", "--detach")
    assert ws_api._git_branch(str(tagged)) == "HEAD"
    assert ws_api._git_branch(str(tmp_path)) == ""


def test_the_workspace_shows_the_branch_with_a_tag_of_the_same_name(tagged, tmp_path, monkeypatch):
    monkeypatch.setattr(nested_sessions, "active_child_tree", lambda: str(tagged))
    svc = _workspace_svc(SimpleNamespace(repo=str(tagged), driver=""), tmp_path)[0]
    payload = ws_api.get_workspace(svc)[1]
    assert (payload["branch"], payload["session_branch"]) == ("main", "main")


@pytest.mark.parametrize("spelling", ["{0}/", "{0}/../proj/", "proj"])
def test_a_folder_without_git_opens_with_its_normal_path(tmp_path, monkeypatch, spelling):
    folder = tmp_path / "proj"
    folder.mkdir()
    monkeypatch.chdir(tmp_path)
    payload = _open(spelling.format(folder), tmp_path)
    assert payload["is_git"] is False
    assert payload["repo"] == str(folder)


@pytest.mark.skipif(os.name == "nt", reason="Windows removes .. before it follows a link")
def test_a_parent_of_a_link_stays_the_same_folder(tmp_path):
    folder = tmp_path / "real" / "proj"
    folder.mkdir(parents=True)
    (tmp_path / "real" / "sub").mkdir()
    (tmp_path / "proj").mkdir()  # The folder that the text alone points to.
    (tmp_path / "link").symlink_to(tmp_path / "real" / "sub", target_is_directory=True)
    payload = _open(f"{tmp_path}/link/../proj", tmp_path)
    assert payload["repo"] == os.path.realpath(folder)
