"""A save in the editor changes only what the user changed."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.api import files as files_api


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    (tmp_path / "repo").mkdir()
    return files_api.FileServices(
        cfg=SimpleNamespace(repo=str(tmp_path / "repo"), state_dir=str(tmp_path / "state")),
        sessions=SimpleNamespace(active=""),
        upload_dir=str(tmp_path / "uploads"),
    )


def test_a_file_in_another_encoding_opens_read_only_and_a_save_is_refused(svc, tmp_path):
    target = tmp_path / "repo" / "old.txt"
    raw = "caf\u00e9 na\u00efve\n".encode("cp1252")
    target.write_bytes(raw)
    status, seen = files_api.get_file_read("old.txt", svc)
    assert status == 200
    assert seen["read_only"] is True
    assert seen["read_only_reason"] == files_api.NOT_UTF8
    assert "\ufffd" in seen["content"]
    status, reply = files_api.post_file_write({"path": "old.txt", "content": seen["content"]}, svc)
    assert (status, reply["error"]) == (409, files_api.NOT_UTF8)
    assert target.read_bytes() == raw


def test_a_save_of_a_tab_of_another_project_is_refused(svc, tmp_path):
    (tmp_path / "repo" / "a.txt").write_bytes(b"first\n")
    (tmp_path / "other").mkdir()
    other = tmp_path / "other" / "a.txt"
    other.write_bytes(b"second\n")
    root = files_api.get_file_read("a.txt", svc)[1]["root"]
    save = {"path": "a.txt", "content": "mine\n", "root": root}
    svc.cfg.repo = str(tmp_path / "other")
    assert files_api.post_file_write(save, svc) == (409, {"error": files_api.OTHER_PROJECT})
    assert other.read_bytes() == b"second\n"
    svc.cfg.repo = str(tmp_path / "repo")
    assert files_api.post_file_write(save, svc)[0] == 200


@pytest.mark.parametrize("old, new, saved", [
    (b"a\r\nb\r\nc\r\n", "a\nB\nc\n", b"a\r\nB\r\nc\r\n"),
    (b"a\r\nb\nc\r\n", "a\nb\nC\n", b"a\r\nb\nC\r\n"),
    (b"a\rb\r", "a\nB\n", b"a\rB\r"),
    (b"a\r\nb", "a\nb\nc", b"a\r\nb\r\nc"),
    (b"a\nb\n", "a\nB\n", b"a\nB\n"),
])
def test_a_save_keeps_the_line_endings(svc, tmp_path, old, new, saved):
    target = tmp_path / "repo" / "f.txt"
    target.write_bytes(old)
    status, _ = files_api.post_file_write({"path": "f.txt", "content": new}, svc)
    assert status == 200
    assert target.read_bytes() == saved
