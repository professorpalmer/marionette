"""Regression tests for CRLF edits, restore without old content and LF-only search lines."""

import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from harness.tool_dispatch import (
    ToolDispatchMixin,
    _file_match_lines,
    _read_line,
    _restore_text_file,
)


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


# edit_file keeps a CRLF file all CRLF


def test_edit_file_single_line_old_str_in_crlf_file_inserts_crlf(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    ok, status, _msg = _edit(tmp_path, "a.txt", "two", "2a\n2b")
    assert (ok, status) == (True, "success")
    assert path.read_bytes() == b"one\r\n2a\r\n2b\r\nthree\r\n"


def test_edit_file_multi_line_old_str_in_crlf_file_still_converts(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    ok, _status, _msg = _edit(tmp_path, "a.txt", "one\ntwo", "1\n2")
    assert ok is True
    assert path.read_bytes() == b"1\r\n2\r\nthree\r\n"


def test_edit_file_lf_file_keeps_lf(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\ntwo\nthree\n")
    ok, _status, _msg = _edit(tmp_path, "a.txt", "two", "2a\n2b")
    assert ok is True
    assert path.read_bytes() == b"one\n2a\n2b\nthree\n"


def test_edit_file_mostly_crlf_file_inserts_crlf(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\r\ntwo\r\nthree\n")
    ok, _status, _msg = _edit(tmp_path, "a.txt", "two", "2a\n2b")
    assert ok is True
    assert path.read_bytes() == b"one\r\n2a\r\n2b\r\nthree\n"


def test_edit_file_lf_old_str_matched_as_is_keeps_new_str(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\r\ntwo\nthree\n")
    ok, _status, _msg = _edit(tmp_path, "a.txt", "two\nthree", "2a\n2b")
    assert ok is True
    assert path.read_bytes() == b"one\r\n2a\n2b\n"


def test_edit_file_headline_counts_new_str_as_sent(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    ok, _status, msg = _edit(tmp_path, "a.txt", "two", "2a\n2b")
    assert ok is True
    assert msg.endswith("replaced 3 chars -> 5 chars")


# restore after a failed verify when the old content is not known


def test_restore_without_old_content_is_not_silent(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("BAD NEW CONTENT")
    with pytest.raises(ValueError):
        _restore_text_file(str(path), None, True)
    assert path.read_text() == "BAD NEW CONTENT"


def test_restore_with_old_content_puts_it_back(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("BAD NEW CONTENT")
    _restore_text_file(str(path), "old\n", True)
    assert path.read_text() == "old\n"


def test_restore_of_new_file_removes_it(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("BAD NEW CONTENT")
    _restore_text_file(str(path), None, False)
    assert not path.exists()


def test_write_file_over_dangling_symlink_reports_no_restore(tmp_path):
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(tmp_path / "missing.txt")
    except OSError:
        pytest.skip("symlinks not available")
    act = SimpleNamespace(path="link.txt", content="intended")
    with patch("harness.edit_hints.verify_written_text", return_value="post-write verification failed: nope"):
        ok, status, val = _session(tmp_path)._do_write_file(act, write=True)
    assert (ok, status) == (False, "verification_failed")
    assert "could not be restored" in val
    assert link.read_text() == "intended"


def test_write_file_unreadable_original_reports_no_restore(tmp_path):
    target = tmp_path / "keep.txt"
    target.write_text("original\n", encoding="utf-8")
    act = SimpleNamespace(path="keep.txt", content="intended")
    real_open = open

    def fake_open(file, *args, **kwargs):
        if str(file) == str(target) and args[:1] == ("r",):
            raise PermissionError("denied")
        return real_open(file, *args, **kwargs)

    with patch("harness.edit_hints.verify_written_text", return_value="post-write verification failed: nope"), \
            patch("builtins.open", fake_open):
        ok, status, val = _session(tmp_path)._do_write_file(act, write=True)
    assert (ok, status) == (False, "verification_failed")
    assert "could not be restored" in val
    assert target.read_text(encoding="utf-8") == "intended"


# multiline search rows end at LF only


def test_multiline_match_row_keeps_lone_cr(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"x\ry\nneedle\n")
    rows = _file_match_lines(re.compile(r"x\ry\nneedle"), str(path), "a.txt", True)
    assert rows == ["a.txt:1: x\ry"]


def test_multiline_match_row_cut_at_lf(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"xy\r\nneedle\n")
    rows = _file_match_lines(re.compile(r"xy\nneedle"), str(path), "a.txt", True)
    assert rows == ["a.txt:1: xy"]


# _read_line strips only a CRLF terminator


def test_read_line_keeps_lone_trailing_cr_on_last_line(tmp_path):
    path = tmp_path / "f.txt"
    path.write_bytes(b"a\nb\r")
    assert _read_line(str(path), 2) == "b\r"


def test_read_line_strips_crlf_terminator(tmp_path):
    path = tmp_path / "f.txt"
    path.write_bytes(b"a\r\nb\r\n")
    assert _read_line(str(path), 1) == "a"
    assert _read_line(str(path), 2) == "b"
