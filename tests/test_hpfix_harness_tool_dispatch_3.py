"""Regression tests for edit_file mode and encoding, LF-only search lines and sealed uploads."""

import hashlib
import hmac
import os
import re
import stat
import sys
from types import SimpleNamespace

import pytest

from harness import seal
from harness.tool_dispatch import ToolDispatchMixin, _file_match_lines, _read_line


class _Session(ToolDispatchMixin):
    pass


def _session(repo):
    s = _Session()
    s.config = SimpleNamespace(repo=str(repo))
    s._refuse_read_only_role_write = lambda: None
    return s


def _edit(repo, name, old, new):
    act = SimpleNamespace(path=name, old_str=old, new_str=new)
    return _session(repo)._do_edit_file(act, write=True)


# edit_file keeps the file mode


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_edit_file_keeps_executable_mode(tmp_path):
    path = tmp_path / "run.sh"
    path.write_text("#!/bin/sh\necho one\n")
    os.chmod(path, 0o755)
    ok, status, _ = _edit(tmp_path, "run.sh", "one", "two")
    assert (ok, status) == (True, "success")
    assert path.read_text() == "#!/bin/sh\necho two\n"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o755


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_edit_file_keeps_private_mode(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("one\n")
    os.chmod(path, 0o600)
    ok, status, _ = _edit(tmp_path, "a.txt", "one", "two")
    assert (ok, status) == (True, "success")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# edit_file and non UTF-8 bytes


def test_edit_file_refuses_non_utf8_without_writing(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"abc \xff\xfe xyz")
    ok, status, message = _edit(tmp_path, "a.txt", "abc", "ABC")
    assert (ok, status) == (False, "invalid_encoding")
    assert "a.txt" in message
    assert path.read_bytes() == b"abc \xff\xfe xyz"


def test_edit_file_utf8_text_still_edits(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes("abc éè xyz".encode("utf-8"))
    ok, status, _ = _edit(tmp_path, "a.txt", "abc", "ABC")
    assert (ok, status) == (True, "success")
    assert path.read_bytes() == "ABC éè xyz".encode("utf-8")


# _file_match_lines and lone CR


def test_file_match_lines_lone_cr_is_not_a_line_break(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"a\rb\nneedle\n")
    assert _file_match_lines(re.compile("needle"), str(path), "a.txt", False) == ["a.txt:2: needle"]


def test_file_match_lines_multiline_lone_cr_is_not_a_line_break(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"a\rb\nneedle\n")
    assert _file_match_lines(re.compile("needle"), str(path), "a.txt", True) == ["a.txt:2: needle"]


def test_file_match_lines_crlf_still_matches_line_end(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\r\nneedle\r\n")
    assert _file_match_lines(re.compile("needle$"), str(path), "a.txt", False) == ["a.txt:2: needle"]
    assert _file_match_lines(re.compile(r"one\nneedle"), str(path), "a.txt", True) == ["a.txt:1: one"]


# _read_line keeps a content CR


def test_read_line_keeps_cr_before_crlf(tmp_path):
    path = tmp_path / "f.txt"
    path.write_bytes(b"a\r\r\nb\n")
    assert _read_line(str(path), 1) == "a\r"
    assert _read_line(str(path), 2) == "b"


def test_read_line_still_strips_plain_crlf(tmp_path):
    path = tmp_path / "f.txt"
    path.write_bytes(b"a\r\nb\n")
    assert _read_line(str(path), 1) == "a"


# _open_text and sealed uploads outside the results root


@pytest.fixture
def _unlocked(tmp_path, monkeypatch):
    key = bytes(range(32))
    monkeypatch.setattr(seal, "_master", key)
    monkeypatch.setattr(seal, "_codecs", {})
    ukey = hmac.new(key, b"marionette-seal-uploads", hashlib.sha256).digest()
    return seal.Codec(seal.UPLOADS_ID, ukey)


def _reader(tmp_path):
    class S(ToolDispatchMixin):
        _state_dir_or_tempdir = str(tmp_path / "state")
        harness_session_id = ""

    return S()


def test_open_text_decrypts_sealed_upload_anywhere(tmp_path, _unlocked):
    path = tmp_path / "ws" / "note.txt"
    path.parent.mkdir()
    seal.write_file(_unlocked, str(path), b"secret upload text\n")
    with _reader(tmp_path)._open_text(str(path)) as stream:
        assert stream.read() == "secret upload text\n"


def test_open_text_plain_text_with_magic_outside_results_root(tmp_path, _unlocked):
    path = tmp_path / "ws" / "note.txt"
    path.parent.mkdir()
    path.write_text("MNSL build finished\n")
    with _reader(tmp_path)._open_text(str(path)) as stream:
        assert stream.read() == "MNSL build finished\n"
