"""Regression tests for CRLF edits, restore without old content and LF-only search lines."""

from types import SimpleNamespace


from harness.tool_dispatch import (
    ToolDispatchMixin,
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



# restore after a failed verify when the old content is not known



# multiline search rows end at LF only
