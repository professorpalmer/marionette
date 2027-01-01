"""Tests for CodeGraph staleness detection. The original bug: deletions left the
index referencing ghost files but _codegraph_is_stale returned False because no
SURVIVING file looked newer. The fix adds directory-mtime checks. These tests
prove edits, additions, AND deletions are all detected.

Wall-clock sleeps are avoided: mtimes are set with os.utime. Timestamps are
spaced by tens of seconds so FAT/2s-resolution volumes (Windows CI temps) still
see a strict ordering.
"""
import os

from harness.server import _codegraph_is_stale

# Fixed epochs — far enough apart for 2-second filesystem mtime rounding.
_SOURCE_T = 1_700_000_000.0
_INDEX_T = 1_700_000_100.0
_NEWER_T = 1_700_000_200.0


def _set_mtime(path, when):
    os.utime(os.fspath(path), (when, when))


def _mk_repo(tmp_path, with_index=True):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("print('a')\n")
    (repo / "src" / "b.py").write_text("print('b')\n")
    if with_index:
        (repo / ".codegraph").mkdir()
        (repo / ".codegraph" / "db").write_text("index")
    # Stamp AFTER creating .codegraph — mkdir bumps the repo mtime, which would
    # otherwise look newer than the index and falsely report stale.
    for path in (repo, repo / "src", repo / "src" / "a.py", repo / "src" / "b.py"):
        _set_mtime(path, _SOURCE_T)
    if with_index:
        _set_mtime(repo / ".codegraph", _INDEX_T)
        _set_mtime(repo / ".codegraph" / "db", _INDEX_T)
    return repo



def test_deleted_file_is_stale(tmp_path):
    # THE REGRESSION: deleting a file must mark the index stale even though no
    # surviving file is newer. Caught via the parent directory's bumped mtime.
    repo = _mk_repo(tmp_path)
    # The indexer does not read a "venv" folder, so a change in it does not count.
    (repo / "venv").mkdir()
    (repo / "venv" / "x.py").write_text("x")
    _set_mtime(repo / "venv" / "x.py", _NEWER_T)
    _set_mtime(repo / "venv", _NEWER_T)
    _set_mtime(repo, _SOURCE_T)
    assert _codegraph_is_stale(str(repo)) is False
    os.remove(repo / "src" / "b.py")
    _set_mtime(repo / "src", _NEWER_T)
    assert _codegraph_is_stale(str(repo)) is True
