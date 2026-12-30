from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from harness.api.files import FileServices, get_file_resolve, get_workspace_files, post_file_mkdir


def _services(root) -> FileServices:
    return FileServices(
        cfg=SimpleNamespace(repo=str(root)),
        sessions=None,
        upload_dir=str(root / "uploads"),
    )


def test_file_resolve_prefers_exact_then_unique_suffix(tmp_path):
    nested = tmp_path / "harness" / "api"
    nested.mkdir(parents=True)
    target = nested / "routing_savings.py"
    target.write_text("value = 1\n", encoding="utf-8")
    svc = _services(tmp_path)

    status, exact = get_file_resolve("harness/api/routing_savings.py", svc)
    assert status == 200
    assert exact == {
        "ok": True,
        "path": "harness/api/routing_savings.py",
        "exact": True,
    }

    status, unique = get_file_resolve(r"API\ROUTING_SAVINGS.PY", svc)
    assert status == 200
    assert unique["path"] == "harness/api/routing_savings.py"
    assert unique["exact"] is False

    for hint in ("./api/routing_savings.py", "api//./routing_savings.py", "./routing_savings.py"):
        assert get_file_resolve(hint, svc)[1]["path"] == "harness/api/routing_savings.py"


def test_file_resolve_reports_ambiguity_and_skips_dependencies(tmp_path):
    for parent in ("one", "two", "node_modules/pkg"):
        folder = tmp_path / parent
        folder.mkdir(parents=True)
        (folder / "same.py").write_text(parent, encoding="utf-8")
    svc = _services(tmp_path)

    status, payload = get_file_resolve("same.py", svc)
    assert status == 409
    assert payload["candidates"] == ["one/same.py", "two/same.py"]



def test_home_links_resolve_exactly_without_expanding_workspace_access(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "inside.txt").write_text("fixture", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("fixture", encoding="utf-8")
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "outside.txt").write_text("fixture", encoding="utf-8")
    status, payload = get_file_resolve("~/repo/inside.txt", _services(repo))
    assert status == 200
    assert payload == {"ok": True, "path": "inside.txt", "exact": True}
    # A home document previews read-only; it never becomes a workspace path.
    status, payload = get_file_resolve("~/outside.txt", _services(repo))
    assert status == 200
    assert payload["read_only"] is True
    status, payload = get_file_resolve("~/.ssh/outside.txt", _services(repo))
    assert status == 403
    assert payload.get("ok") is not True


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_name_search_does_not_give_a_link_out_of_the_workspace(tmp_path):
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (tmp_path / "outside.txt").write_text("fixture", encoding="utf-8")
    (repo / "sub" / "link.txt").symlink_to(tmp_path / "outside.txt")
    assert get_file_resolve("link.txt", _services(repo))[0] == 404


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_new_folder_does_not_go_through_a_broken_link(tmp_path):
    (tmp_path / "link").symlink_to(tmp_path / "target")
    status, payload = post_file_mkdir({"path": "link"}, _services(tmp_path))
    assert (status, payload["path"]) == (409, "link")
    assert not (tmp_path / "target").exists()


def test_the_file_list_has_names_that_start_with_two_dots(tmp_path):
    (tmp_path / "..cfg").mkdir()
    (tmp_path / "..cfg" / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "..notes.txt").write_text("n", encoding="utf-8")
    listing = get_workspace_files(_services(tmp_path))[1]
    assert (listing["files"], listing["folders"]) == (["..cfg/a.txt", "..notes.txt"], ["..cfg"])
