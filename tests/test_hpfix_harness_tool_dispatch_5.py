"""Release audit gate, fourth round: tool_dispatch edge cases.

- An old_str that starts with a bare LF matched inside a CRLF pair, so a
  multi-line new_str went into a CRLF file with LF lines.
- write_file replaced a file with a 0600 temp file, so an executable lost its mode.
- A restore that failed with an OSError was silent.
- A one-line search kept the line's LF, so ``(?m)^$`` matched each line and
  ``c\\Z`` did not match ``abc``.
"""
from __future__ import annotations

import os
import re
import stat
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import harness.tool_dispatch as td
from harness.tool_dispatch import ToolDispatchMixin, _file_match_lines, _restore_text_file


class _Session(ToolDispatchMixin):
    pass


def _session(repo):
    s = _Session()
    s.config = SimpleNamespace(repo=str(repo))
    s._refuse_read_only_role_write = lambda: None
    return s


def test_edit_file_old_str_with_leading_lf_keeps_crlf(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    act = SimpleNamespace(path="a.txt", old_str="\ntwo", new_str="\n2a\n2b")
    ok, _status, _msg = _session(tmp_path)._do_edit_file(act, write=True)
    assert ok is True
    assert path.read_bytes() == b"one\r\n2a\r\n2b\r\nthree\r\n"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_write_file_keeps_the_mode_of_the_file_it_replaces(tmp_path):
    path = tmp_path / "run.sh"
    path.write_text("#!/bin/sh\necho a\n")
    path.chmod(0o755)
    act = SimpleNamespace(path="run.sh", content="#!/bin/sh\necho b\n")
    ok, _status, _n = _session(tmp_path)._do_write_file(act, write=True)
    assert ok is True
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o755


def test_restore_failure_raises(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("BAD")
    with patch.object(td.os, "replace", side_effect=PermissionError("read-only folder")):
        with pytest.raises(OSError):
            _restore_text_file(str(path), "old\n", True)


def test_write_file_reports_a_restore_that_failed(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("old\n")
    act = SimpleNamespace(path="a.txt", content="new\n")
    real_replace = os.replace
    calls = []

    def replace(src, dst):
        calls.append(src)
        if len(calls) > 1:
            raise PermissionError("read-only folder")
        return real_replace(src, dst)

    with patch("harness.edit_hints.verify_written_text", return_value="content differs"), \
            patch.object(td.os, "replace", side_effect=replace):
        ok, status, msg = _session(tmp_path)._do_write_file(act, write=True)
    assert (ok, status) == (False, "verification_failed")
    assert "could not be restored" in msg


def test_line_search_does_not_see_the_line_terminator(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"abc\r\n\nxyz\n")
    empty = _file_match_lines(re.compile(r"(?m)^$"), str(path), "a.txt", False)
    assert empty == ["a.txt:2: "]
    end = _file_match_lines(re.compile(r"c\Z"), str(path), "a.txt", False)
    assert end == ["a.txt:1: abc"]


# Fifth round: the restore puts back the exact bytes, and a multiline row is clipped.


def test_write_file_restore_puts_back_crlf_and_raw_bytes(tmp_path):
    path = tmp_path / "a.txt"
    original = b"one\r\ntwo \xff\r\n"
    path.write_bytes(original)
    act = SimpleNamespace(path="a.txt", content="new\n")
    with patch("harness.edit_hints.verify_written_text", return_value="content differs"):
        ok, status, _msg = _session(tmp_path)._do_write_file(act, write=True)
    assert (ok, status) == (False, "verification_failed")
    assert path.read_bytes() == original


def test_multiline_row_is_clipped_like_a_line_row(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("start " + "x" * 5000 + "\nend\n")
    rows = _file_match_lines(re.compile(r"start x+\nend"), str(path), "a.txt", True)
    assert len(rows) == 1
    assert len(rows[0]) < 700
