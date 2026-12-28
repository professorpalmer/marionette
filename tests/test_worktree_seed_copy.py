"""Hermetic tests for worktree seed copy-on-write strategy."""

from __future__ import annotations

import errno
import os
import subprocess
from pathlib import Path

import pytest

from harness.worktree_seed import (
    SeedCopyStats,
    _copy_file_with_strategy,
    _copy_into_worktree,
    reset_copy_capability_cache,
    resolve_copy_strategy,
    seed_worktree_from_goal,
)


@pytest.fixture(autouse=True)
def _reset_reflink_cache():
    reset_copy_capability_cache()
    yield
    reset_copy_capability_cache()


def test_resolve_copy_strategy_defaults_and_normalizes(monkeypatch):
    monkeypatch.delenv("HARNESS_WORKTREE_COPY_STRATEGY", raising=False)
    assert resolve_copy_strategy() == "auto"
    assert resolve_copy_strategy("COPY") == "copy"
    assert resolve_copy_strategy("reflink") == "reflink"
    assert resolve_copy_strategy("bogus") == "auto"
    monkeypatch.setenv("HARNESS_WORKTREE_COPY_STRATEGY", "reflink")
    assert resolve_copy_strategy() == "reflink"



@pytest.mark.parametrize("err", [errno.EXDEV, errno.EOPNOTSUPP])
def test_reflink_fallback_on_clone_error(tmp_path, monkeypatch, err):
    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    repo.mkdir()
    wt.mkdir()
    src = repo / "fallback.bin"
    payload = b"fallback-bytes"
    src.write_bytes(payload)

    stats = SeedCopyStats()

    def _fail_reflink(s, d):
        Path(d).write_bytes(b"partial")
        raise OSError(err, os.strerror(err))

    monkeypatch.setattr("harness.worktree_seed._try_reflink_copy", _fail_reflink)
    monkeypatch.setattr("harness.worktree_seed.reflink_copy_supported", lambda force_refresh=False: True)

    dst = wt / "fallback.bin"
    _copy_file_with_strategy(str(src), str(dst), "reflink", stats)

    assert dst.read_bytes() == payload
    assert stats.fallback_files == 1
    assert stats.fallback_bytes == len(payload)
    assert stats.cloned_files == 0



def test_symlink_escape_blocked_by_confinement(tmp_path):
    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    outside = tmp_path / "outside.txt"
    repo.mkdir()
    wt.mkdir()
    outside.write_text("secret\n", encoding="utf-8")
    link = repo / "escape.txt"
    link.symlink_to(outside)

    result = seed_worktree_from_goal(str(repo), str(wt), "edit escape.txt")
    assert result.paths == []
    assert not (wt / "escape.txt").exists()



def test_atomic_replace_preserves_destination_on_failure(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    repo.mkdir()
    wt.mkdir()
    src = repo / "keep.bin"
    dst = wt / "keep.bin"
    original = b"original-content"
    src.write_bytes(b"new-content-from-source")
    dst.write_bytes(original)

    stats = SeedCopyStats()
    copy_calls = {"n": 0}

    def _fail_copy2(*_a, **_k):
        copy_calls["n"] += 1
        raise OSError(errno.ENOSPC, "no space")

    monkeypatch.setattr("harness.worktree_seed.shutil.copy2", _fail_copy2)

    assert _copy_into_worktree(str(repo), str(wt), "keep.bin", "copy", stats) is False
    assert copy_calls["n"] >= 1
    assert dst.read_bytes() == original
    assert stats.copied_files == 0
    assert list(wt.glob(".pmseed-*")) == []



def test_windows_import_without_fcntl(monkeypatch):
    import builtins
    import importlib

    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "fcntl":
            raise ImportError("No module named 'fcntl'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr("harness.worktree_seed.sys.platform", "win32")
    mod = importlib.reload(importlib.import_module("harness.worktree_seed"))
    mod.reset_copy_capability_cache()
    assert mod._import_fcntl() is None
    assert mod.reflink_copy_supported(force_refresh=True) is False



def test_seed_skips_codegraph_index_noise(tmp_path, monkeypatch):
    """Relocate auto-index must not seed .codegraph into implement worktrees."""
    from harness.worktree_seed import _list_git_status_porcelain_paths

    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    repo.mkdir()
    wt.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    cg = repo / ".codegraph"
    cg.mkdir()
    (cg / ".gitignore").write_text("*.db\n", encoding="utf-8")
    (cg / "codegraph.db").write_bytes(b"not-an-index")
    (repo / "playbooks.md").write_text("kit\n", encoding="utf-8")

    monkeypatch.setattr("harness.worktree_seed.reflink_copy_supported", lambda force_refresh=False: False)
    dirty = _list_git_status_porcelain_paths(str(repo))
    assert "playbooks.md" in dirty
    assert not any(p.replace("\\", "/").startswith(".codegraph/") for p in dirty)

    result = seed_worktree_from_goal(
        str(repo), str(wt), "write the playbooks layer", copy_strategy="copy",
    )
    assert "playbooks.md" in result.paths
    assert not any(p.replace("\\", "/").startswith(".codegraph/") for p in result.paths)
    assert not (wt / ".codegraph").exists()


def test_dirty_paths_are_the_real_names(tmp_path):
    from harness.worktree_seed import _list_git_status_porcelain_paths

    def git(*args):
        subprocess.run(
            ["git", "-C", str(tmp_path), "-c", "user.name=a", "-c", "user.email=a@b", *args],
            check=True, capture_output=True,
        )

    git("init", "-q")
    (tmp_path / "old name.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "x")
    git("mv", "old name.txt", "new name.txt")
    (tmp_path / "caf\u00e9.txt").write_text("x", encoding="utf-8")
    assert _list_git_status_porcelain_paths(str(tmp_path)) == [
        "caf\u00e9.txt", "new name.txt", "old name.txt",
    ]
