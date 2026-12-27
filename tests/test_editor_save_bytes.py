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


def test_a_utf8_file_cut_inside_a_character_is_still_text():
    raw = "\u00e9".encode("utf-8")
    assert files_api._is_utf8(raw[:1], cut=True)
    assert not files_api._is_utf8(raw[:1])


@pytest.mark.parametrize("old, new, saved", [
    (b"a\r\nb\r\nc\r\n", "a\nB\nc\n", b"a\r\nB\r\nc\r\n"),
    (b"a\r\nb\r\n", "a\nb\nnew\n", b"a\r\nb\r\nnew\r\n"),
    (b"a\r\nb\nc\r\n", "a\nb\nC\n", b"a\r\nb\nC\r\n"),
    (b"a\rb\r", "a\nB\n", b"a\rB\r"),
    (b"a\r\nb", "a\nb\nc", b"a\r\nb\r\nc"),
    (b"a\r\nb\r\n", "", b""),
    (b"a\nb\n", "a\nB\n", b"a\nB\n"),
    (b"a\r\nb\r\n", "a\r\nB\r\n", b"a\r\nB\r\n"),
])
def test_a_save_keeps_the_line_endings(svc, tmp_path, old, new, saved):
    target = tmp_path / "repo" / "f.txt"
    target.write_bytes(old)
    status, _ = files_api.post_file_write({"path": "f.txt", "content": new}, svc)
    assert status == 200
    assert target.read_bytes() == saved


def test_a_cut_inside_a_surrogate_is_not_utf8():
    from harness.api.files import _is_utf8

    for start in (b"\xc3", b"\xe0\xa4", b"\xed", b"\xed\x9f", b"\xf0\x9f\x98"):
        assert _is_utf8(b"a" + start, cut=True)
        assert not _is_utf8(b"a" + start)
    assert not _is_utf8(b"a\xed\xa0", cut=True)
