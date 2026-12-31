"""Tests for hash-anchored edit foundation (hash_edit / read_file anchors)."""
from __future__ import annotations


import pytest

from harness.hash_edit import (
    HashEditOp,
    apply_hash_edits_to_file,
    compute_range_hash,
    split_lines,
)


@pytest.fixture(autouse=True)
def enable_hash_edit(monkeypatch):
    monkeypatch.setenv("HARNESS_HASH_EDIT", "1")


def _lines(path: str) -> list[str]:
    with open(path, "r", encoding="utf-8", newline="") as f:
        return split_lines(f.read())



def test_apply_hash_edits_to_file_rejects_non_utf8(tmp_path):
    """Strict UTF-8: latin1/binary must not be rewritten via U+FFFD replace."""
    fpath = tmp_path / "latin1.txt"
    original = b"caf\xe9\n"  # 'café' in latin-1 — invalid UTF-8
    fpath.write_bytes(original)
    ops = [
        HashEditOp(op="replace", anchor="deadbeef0000", start_line=1, end_line=1, text="x"),
    ]
    result = apply_hash_edits_to_file(str(fpath), ops)
    assert not result.ok
    assert "UTF-8" in result.message
    assert fpath.read_bytes() == original



def test_multi_hunk_apply(tmp_path):
    fpath = tmp_path / "multi.txt"
    fpath.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    lines = _lines(str(fpath))

    ops = [
        HashEditOp(
            op="replace",
            anchor=compute_range_hash(lines, 2, 2),
            start_line=2,
            end_line=2,
            text="TWO",
        ),
        HashEditOp(op="insert", after_line=3, text="three-and-a-half"),
        HashEditOp(
            op="delete",
            anchor=compute_range_hash(lines, 4, 4),
            start_line=4,
            end_line=4,
        ),
    ]
    result = apply_hash_edits_to_file(str(fpath), ops)
    assert result.ok
    assert result.applied_ops == 3
    assert fpath.read_text(encoding="utf-8") == "one\nTWO\nthree\nthree-and-a-half\n"


def test_a_replace_with_no_text_is_refused_and_an_empty_text_is_accepted():
    op = {"op": "replace", "anchor": "abc", "start_line": 1, "end_line": 1}
    with pytest.raises(ValueError, match="needs 'text'"):
        HashEditOp.from_dict(op)
    assert HashEditOp.from_dict(dict(op, text="")).text == ""
    assert HashEditOp.from_dict(dict(op, op="delete")).text == ""
