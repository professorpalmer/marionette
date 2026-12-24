"""Files, the project list, anchors and internal addresses: second round."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from types import SimpleNamespace

import pytest

import harness.api.workspace as ws_api
import harness.server  # noqa: F401  (binds the workspace.json helpers)
from harness import hash_edit, workspaces
from harness.api import files as files_api
from harness.internal_uri import InternalUriContext, InternalUriError, resolve_internal_uri
from harness.privacy_paths import save_forbidden_patterns
from tests.test_api_workspace_peel import _svc as _workspace_svc
from tests.test_internal_uri import _seed_store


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


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
        check=True, capture_output=True,
    )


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


@pytest.fixture
def projects(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/some/other/dummy/path")
    dirs = []
    for i in range(10):
        (tmp_path / f"p{i}").mkdir()
        dirs.append(str(tmp_path / f"p{i}"))
    return dirs


def test_a_new_project_stays_in_a_full_list(projects, tmp_path):
    for path in projects[:9]:
        recents = ws_api.record_recent_workspace(path)
    assert recents == projects[1:9]
    saved = json.loads((tmp_path / "state" / "workspace.json").read_text(encoding="utf-8"))
    assert saved == {"repo": projects[8], "recents": projects[1:9]}


def test_a_full_list_keeps_the_active_project_when_home_is_added(projects):
    for path in projects[:8]:
        ws_api.record_recent_workspace(path)
    ws_api.record_recent_workspace(projects[0])  # Active, and the oldest entry.
    recents = ws_api.record_recent_workspace(projects[9], as_active=False)
    assert recents == [projects[0], *projects[2:8], projects[9]]


def test_a_bare_repository_is_no_work_tree(repo, tmp_path):
    svc = _workspace_svc(SimpleNamespace(repo=str(repo)), tmp_path)[0]
    _git(repo, "init", "-q")
    assert ws_api.get_workspace(svc)[1]["is_git"] is True
    bare = tmp_path / "bare.git"
    bare.mkdir()
    _git(bare, "init", "-q", "--bare")
    for folder in (bare, repo / ".git"):
        svc.cfg.repo = str(folder)
        payload = ws_api.get_workspace(svc)[1]
        assert (payload["is_git"], payload["branch"], payload["head_unborn"]) == (False, "", False)


def test_a_switch_names_the_changed_files_as_they_are(repo):
    names = ["b c", "é.txt", "x -> y", "old name"]
    if os.name == "nt":
        names.remove("x -> y")
    _git(repo, "init", "-q")
    for name in names:
        (repo / name).write_text(f"text of {name}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "first")
    _git(repo, "mv", "old name", "new name")
    for name in names[:-1]:
        (repo / name).write_text("changed\n", encoding="utf-8")
    result = workspaces.switch_workspace(str(repo), "other")
    assert result["ok"] is False
    assert sorted(result["dirty_paths"]) == sorted([*names[:-1], "new name"])
    assert '"' not in result["error"]


# -- anchors -----------------------------------------------------------------


@pytest.mark.parametrize("first", [
    "[lines 1-3 of 10]", "[lines 1-3 of 10; next start_line=4]", "[lines none: text"])
def test_the_first_line_of_a_cut_file_is_inside_the_anchor(monkeypatch, first):
    monkeypatch.setenv("HARNESS_HASH_EDIT", "1")
    text = f"{first}\nx\ny\n"
    shown = hash_edit.annotate_read_content(
        text, total_lines=10, start_line=1, end_line=3, has_header=False)
    mark = hash_edit.compute_range_hash([first, "x", "y"], 1, 3)
    assert shown == f"[@anchor range hash={mark} lines=1-3]\n{text}[@/anchor]\n"


@pytest.mark.parametrize("header, start, end, total", [
    ("[lines 1-1 of 10; next start_line=2]", 1, 1, 10),
    ("[lines 1-1 of 1]", 1, 1, 1),
    ("[lines none: start_line 9 is past the end of the file (1 lines)]", 9, 1, 1),
])
def test_a_real_header_stays_outside_the_anchor(monkeypatch, header, start, end, total):
    monkeypatch.setenv("HARNESS_HASH_EDIT", "1")
    shown = hash_edit.annotate_read_content(
        f"{header}\nx\n", total_lines=total, start_line=start, end_line=end)
    assert shown.startswith(f"{header}\n[@anchor range hash={hash_edit.compute_range_hash(['x'], 1, 1)} ")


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


@pytest.mark.parametrize("text, start, end", [(FORM_FEED, 2, 6), (NESTED, 2, 14)])
def test_a_conflict_region_has_the_line_numbers_of_the_file(repo, tmp_path, text, start, end):
    regions = json.loads(_conflict(repo, tmp_path, text, "conflict://a.txt"))["regions"]
    assert regions == [{"start_line": start, "end_line": end}]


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


def test_a_job_address_with_a_wrong_part_is_an_error(tmp_path):
    state = str(tmp_path / "state")
    ids = _seed_store(state)
    ctx = InternalUriContext(state_dir=state, session_id="sess-uri", registered_job_ids=[ids["job_id"]])
    job = f"job://{ids['job_id']}"
    for good in ("events", "events/since/0"):
        assert "cursor" in json.loads(resolve_internal_uri(f"{job}/{good}", ctx).content)
    task = resolve_internal_uri(f"{job}/tasks", ctx).content.split("\t")[0]
    artifact = resolve_internal_uri(f"{job}/artifacts", ctx).content.split("\t")[0]
    for part in (f"tasks/{task}", f"artifacts/{artifact}"):
        assert resolve_internal_uri(f"{job}/{part}", ctx).content
    for bad in ("events/bogus", "events/sinse/5", "events/since/5/x", f"tasks/{task}/x", f"artifacts/{artifact}/x"):
        with pytest.raises(InternalUriError, match="unknown job path"):
            resolve_internal_uri(f"{job}/{bad}", ctx)
