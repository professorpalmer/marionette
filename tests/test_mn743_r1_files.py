"""Files, the project list, anchors and internal addresses: second round."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

import harness.server  # noqa: F401  (binds the workspace.json helpers)
from harness.api import files as files_api
from harness.internal_uri import InternalUriContext, InternalUriError, resolve_internal_uri
from harness.privacy_paths import save_forbidden_patterns


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path, monkeypatch):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    return root



# -- rename ------------------------------------------------------------------


def test_a_rename_onto_another_hard_link_is_a_conflict(repo, tmp_path):
    (repo / "a").write_text("x", encoding="utf-8")
    if not (repo / "A").exists():
        pytest.skip("this disk tells small and large letters apart")
    os.link(repo / "a", repo / "b")
    (repo / "sub").mkdir()
    os.link(repo / "a", repo / "sub" / "a")
    svc = files_api.FileServices(
        cfg=SimpleNamespace(repo=str(repo), state_dir=str(tmp_path / "state")),
        sessions=SimpleNamespace(active=""),
        upload_dir=str(tmp_path / "uploads"),
    )
    assert files_api.post_file_rename({"path": "b", "new_name": "A"}, svc)[0] == 409
    assert files_api.post_file_rename({"from": "a", "to": "sub/A"}, svc)[0] == 409
    assert sorted(os.listdir(repo)) == ["a", "b", "sub"]
    # A hard link can still change its own letters.
    assert files_api.post_file_rename({"path": "b", "new_name": "B"}, svc)[0] == 200
    assert sorted(os.listdir(repo)) == ["B", "a", "sub"]


# -- the project list and git ------------------------------------------------



# -- anchors -----------------------------------------------------------------



# -- internal addresses ------------------------------------------------------


DIFF3 = "top\n<<<<<<< o\nours\n||||||| base\nB\n=======\ntheirs\n>>>>>>> t\nend\n"
# A conflict inside the base part has longer markers.
NESTED = ("top\n<<<<<<< o\nours\n||||||| base\n<<<<<<<<< 1\nB1\n||||||||| b\nB\n=========\nB2\n>>>>>>>>> 2\n"
          "=======\ntheirs\n>>>>>>> t\nend\n")
FORM_FEED = "a\fb c\n<<<<<<< o\nou\frs\n=======\ntheirs\n>>>>>>> t\nend\n"


def _conflict(repo, tmp_path, text, uri):
    (repo / "a.txt").write_bytes(text.encode("utf-8"))
    ctx = InternalUriContext(state_dir=str(tmp_path / "state"), repo=str(repo))
    return resolve_internal_uri(uri, ctx).content


@pytest.mark.parametrize("text", [DIFF3, NESTED])
@pytest.mark.parametrize("strategy", ["ours", "theirs"])
def test_a_diff3_conflict_resolves_without_its_base(repo, tmp_path, text, strategy):
    shown = _conflict(repo, tmp_path, text, f"conflict://resolve/a.txt?strategy={strategy}")
    assert shown.split("\n\n", 1)[1] == f"top\n{strategy}\nend\n"



def test_a_closed_folder_name_above_the_repository_closes_nothing(tmp_path):
    state = str(tmp_path / "state")
    save_forbidden_patterns(["secrets/**"], state)
    repo = tmp_path / "secrets" / "proj"
    (repo / "secrets").mkdir(parents=True)
    for path in (repo / "a.txt", repo / "secrets" / "a.txt"):
        path.write_text("text\n", encoding="utf-8")
    ctx = InternalUriContext(state_dir=state, repo=str(repo))
    for way in ("conflict://", "conflict://resolve/"):
        assert "a.txt" in resolve_internal_uri(f"{way}a.txt", ctx).content
        with pytest.raises(InternalUriError, match="blocked"):
            resolve_internal_uri(f"{way}secrets/a.txt", ctx)
