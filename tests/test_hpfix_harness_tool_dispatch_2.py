"""Regression tests for line endings, GIF view, sealed spill sniffing and search rows."""

import shutil
from types import SimpleNamespace

import pytest

from harness.tool_dispatch import (
    ToolDispatchMixin,
)


class _Session(ToolDispatchMixin):
    pass


def _session(repo, **attrs):
    s = _Session()
    s.config = SimpleNamespace(repo=str(repo))
    s._refuse_read_only_role_write = lambda: None
    for name, value in attrs.items():
        setattr(s, name, value)
    return s


def _edit(repo, old, new):
    act = SimpleNamespace(path="a.txt", old_str=old, new_str=new)
    return _session(repo)._do_edit_file(act, write=True)


# edit_file and CRLF



def test_edit_file_lf_old_str_still_matches_crlf_file(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    ok, status, _ = _edit(tmp_path, "two\nthree", "2\n3")
    assert (ok, status) == (True, "success")
    assert (tmp_path / "a.txt").read_bytes() == b"one\r\n2\r\n3\r\n"



# view_image and GIF



# _window_clipped_rows and lone CR



# _file_match_lines and a leading newline



# _open_text and plain spills that start with the magic



# ripgrep rows for a single file


needs_rg = pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
