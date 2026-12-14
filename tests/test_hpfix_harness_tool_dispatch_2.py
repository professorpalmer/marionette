"""Regression tests for line endings, GIF view, sealed spill sniffing and search rows."""

import re
import shutil
from types import SimpleNamespace

import pytest

import harness.vision as vision
from harness.tool_dispatch import (
    SearchOptions,
    ToolDispatchMixin,
    _file_match_lines,
    _read_line,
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


def test_edit_file_keeps_crlf_line_endings(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    ok, status, _ = _edit(tmp_path, "two", "2")
    assert (ok, status) == (True, "success")
    assert (tmp_path / "a.txt").read_bytes() == b"one\r\n2\r\nthree\r\n"


def test_edit_file_matches_crlf_old_str(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    ok, status, _ = _edit(tmp_path, "two\r\nthree", "2\r\n3")
    assert (ok, status) == (True, "success")
    assert (tmp_path / "a.txt").read_bytes() == b"one\r\n2\r\n3\r\n"


def test_edit_file_lf_old_str_still_matches_crlf_file(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    ok, status, _ = _edit(tmp_path, "two\nthree", "2\n3")
    assert (ok, status) == (True, "success")
    assert (tmp_path / "a.txt").read_bytes() == b"one\r\n2\r\n3\r\n"


def test_edit_file_lf_file_unchanged_behavior(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\ntwo\nthree\n")
    ok, status, _ = _edit(tmp_path, "two\nthree", "2\n3")
    assert (ok, status) == (True, "success")
    assert (tmp_path / "a.txt").read_bytes() == b"one\n2\n3\n"


# view_image and GIF


def _view(tmp_path, monkeypatch, name):
    path = tmp_path / name
    path.write_bytes(b"GIF89a\x01\x00\x01\x00\x00\x00\x00;")
    monkeypatch.setattr(vision, "session_supports_native_images", lambda session: True)
    s = _session(tmp_path, harness_session_id="")
    s._read_allowed_roots = lambda: [str(tmp_path)]
    return s._do_view_image(SimpleNamespace(path=str(path)))


def test_view_image_accepts_gif(tmp_path, monkeypatch):
    ok, status, value = _view(tmp_path, monkeypatch, "a.gif")
    assert (ok, status) == (True, "native_image")
    assert value.endswith("a.gif")


def test_view_image_still_rejects_other_extensions(tmp_path, monkeypatch):
    ok, status, value = _view(tmp_path, monkeypatch, "a.bmp")
    assert (ok, status) == (False, "error")
    assert "not an image file" in value


# _read_line and lone CR


def test_read_line_counts_only_lf(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\rtwo\nthree\n")
    assert _read_line(str(path), 2) == "three"
    assert _read_line(str(path), 1) == "one\rtwo"


def test_read_line_strips_crlf(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one\r\ntwo\r\n")
    assert _read_line(str(path), 2) == "two"
    assert _read_line(str(path), 3) is None


# _window_clipped_rows and lone CR


def _clipped(tmp_path, first_line):
    long_ok = "x" * 600 + "NEEDLE" + "y" * 600
    wrong = "z" * 100 + "NEEDLE" + "w" * 600
    (tmp_path / "a.txt").write_bytes(first_line + long_ok.encode() + b"\n" + wrong.encode() + b"\n")
    ok, _status, rows, _note = _session(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "NEEDLE", ["a.txt"])
    assert ok
    return next(row for row in rows if row.startswith("a.txt:2:"))


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
def test_window_clipped_rows_with_lone_cr_uses_rg_line(tmp_path):
    out = _clipped(tmp_path, b"p\rq\n")
    assert "y" * 50 in out
    assert "z" * 10 not in out


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
def test_window_clipped_rows_without_cr(tmp_path):
    out = _clipped(tmp_path, b"pq\n")
    assert "y" * 50 in out
    assert "z" * 10 not in out


# _file_match_lines and a leading newline


def test_multiline_match_with_leading_newline(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    assert _file_match_lines(re.compile(r"\nbeta"), str(path), "a.txt", True) == ["a.txt:2: beta"]


def test_multiline_match_starting_on_text(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    assert _file_match_lines(re.compile(r"alpha\nbeta"), str(path), "a.txt", True) == ["a.txt:1: alpha"]


# _open_text and plain spills that start with the magic


def _spill_session(tmp_path):
    class S(ToolDispatchMixin):
        _state_dir_or_tempdir = str(tmp_path)
        harness_session_id = "s1"

    root = tmp_path / "pmharness-results"
    root.mkdir()
    return S(), root


def test_open_text_reads_plain_spill_starting_with_magic(tmp_path):
    s, root = _spill_session(tmp_path)
    path = root / "out.txt"
    path.write_text("MNSL build finished\nline2\n")
    with s._open_text(str(path)) as stream:
        assert stream.read() == "MNSL build finished\nline2\n"


def test_open_text_still_treats_versioned_header_as_sealed(tmp_path):
    from harness.seal import SealError, SealLocked

    s, root = _spill_session(tmp_path)
    path = root / "out.txt"
    path.write_bytes(b"MNSL\x01" + b"\x00" * 64)
    with pytest.raises((SealError, SealLocked)):
        s._open_text(str(path))


# ripgrep rows for a single file


needs_rg = pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")


@needs_rg
def test_ripgrep_single_file_rows_carry_path(tmp_path):
    (tmp_path / "a.txt").write_text("NEEDLE one\n")
    outcome = _session(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "NEEDLE", ["a.txt"])
    assert outcome == (True, "success", ["a.txt:1:NEEDLE one"], "")


@needs_rg
def test_ripgrep_directory_rows_unchanged(tmp_path):
    (tmp_path / "a.txt").write_text("NEEDLE one\n")
    outcome = _session(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "NEEDLE", ["."])
    assert outcome == (True, "success", ["./a.txt:1:NEEDLE one"], "")


@needs_rg
def test_ripgrep_single_file_clipped_row_is_windowed(tmp_path):
    (tmp_path / "a.txt").write_text("x" * 600 + "NEEDLE" + "y" * 600 + "\n")
    ok, _status, lines, _note = _session(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "NEEDLE", ["a.txt"])
    assert ok and len(lines) == 1
    assert lines[0].startswith("a.txt:1:")
    assert "NEEDLE" in lines[0]
