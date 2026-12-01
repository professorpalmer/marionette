"""Regression tests for fixed bugs in harness/task_container.py.

The relay calls are replaced with local fakes, so no network is used.
"""
from __future__ import annotations

import io
import os
import tarfile

import pytest

from harness import task_container
from harness.task_container import Mirror


POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="task container mode runs on POSIX hosts")


@pytest.fixture(autouse=True)
def _reset_mirror(monkeypatch):
    task_container.reset_for_tests()
    yield
    task_container.reset_for_tests()


# ---- sync_down: skipped paths ------------------------------------------

def _mirror_no_pull(tmp_path):
    m = Mirror(str(tmp_path), ["/app"])
    pulled = []
    m._pull = lambda paths: pulled.append(list(paths))
    return m, pulled


def test_skipped_file_recreated_small_is_pulled(tmp_path):
    m, pulled = _mirror_no_pull(tmp_path)
    m.skipped = {"/app/big.bin": 300 << 20}
    res = m.sync_down({"/app/big.bin": (5, "1.0")})
    assert res == ["/app/big.bin"]
    assert pulled == [["/app/big.bin"]]
    assert m.skipped == {}
    assert m.remote == {"/app/big.bin": (5, "1.0")}


def test_skipped_file_deleted_is_dropped(tmp_path):
    m, pulled = _mirror_no_pull(tmp_path)
    m.skipped = {"/app/big.bin": 300 << 20}
    assert m.sync_down({}) == []
    assert m.skipped == {}
    assert "Only in the container" not in m.summary()


def test_skipped_file_still_large_stays_skipped(tmp_path):
    m, pulled = _mirror_no_pull(tmp_path)
    m.skipped = {"/app/big.bin": 300 << 20}
    assert m.sync_down({"/app/big.bin": (400 << 20, "2.0")}) == []
    assert pulled == []
    assert "/app/big.bin" in m.skipped
    assert m.remote == {}


def test_budget_skipped_file_unchanged_stays_skipped(tmp_path):
    m, pulled = _mirror_no_pull(tmp_path)
    m.skipped = {"/app/small.bin": 1000}
    assert m.sync_down({"/app/small.bin": (1000, "1.0")}) == []
    assert pulled == []
    assert m.skipped == {"/app/small.bin": 1000}


# ---- sync_down: a mirrored file grows too large ------------------------

def test_file_grown_too_large_drops_local_copy(tmp_path):
    m, pulled = _mirror_no_pull(tmp_path)
    os.makedirs(tmp_path / "app")
    (tmp_path / "app" / "f").write_text("old")
    m.remote = {"/app/f": (3, "1.0")}
    m.local = {"/app/f": (3, 0)}
    res = m.sync_down({"/app/f": (300 << 20, "2.0")})
    assert res == ["/app/f"]
    assert not (tmp_path / "app" / "f").exists()
    assert "/app/f" not in m.local
    assert m.skipped == {"/app/f": 300 << 20}


def test_new_large_file_is_only_skipped(tmp_path):
    m, pulled = _mirror_no_pull(tmp_path)
    assert m.sync_down({"/app/g": (300 << 20, "2.0")}) == []
    assert m.skipped == {"/app/g": 300 << 20}


def test_file_changed_small_is_pulled(tmp_path):
    m, pulled = _mirror_no_pull(tmp_path)
    m.remote = {"/app/f": (3, "1.0")}
    assert m.sync_down({"/app/f": (4, "2.0")}) == ["/app/f"]
    assert pulled == [["/app/f"]]


# ---- unmirror_text -----------------------------------------------------

@POSIX_ONLY
def test_unmirror_keeps_sibling_path():
    m = Mirror("/work/mirror", ["/app"])
    assert m.unmirror_text("cat /work/mirror-old/notes.txt") == "cat /work/mirror-old/notes.txt"
    assert m.unmirror_text("ls /work/mirror.bak") == "ls /work/mirror.bak"


@POSIX_ONLY
def test_unmirror_rewrites_mirror_paths():
    m = Mirror("/work/mirror", ["/app"])
    assert m.unmirror_text("cat /work/mirror/app/x.txt") == "cat /app/x.txt"
    assert m.unmirror_text("cd /work/mirror && ls") == "cd / && ls"
    assert m.unmirror_text("ls /work/mirror/") == "ls /"
    assert m.unmirror_text("cat '/work/mirror/app/a b'") == "cat '/app/a b'"


@POSIX_ONLY
def test_default_mirror_keeps_sibling_path(monkeypatch):
    monkeypatch.delenv(task_container.MIRROR_ENV, raising=False)
    monkeypatch.delenv(task_container.ROOTS_ENV, raising=False)
    m = task_container.mirror()
    assert m.unmirror_text("cat /tmp/mn-task-backup/f.txt") == "cat /tmp/mn-task-backup/f.txt"
    assert m.unmirror_text("cat /tmp/mn-task/app/f.txt") == "cat /app/f.txt"


# ---- summary -----------------------------------------------------------

def test_summary_size_not_floored():
    m = Mirror("/tmp/x", ["/app"])
    m.skipped = {"/app/big.bin": 1500000}
    assert m.summary().splitlines()[-1] == (
        "- Only in the container (too large to mirror): /app/big.bin (1.4 MB)"
    )
    m.skipped = {"/app/small.bin": 512000}
    assert "/app/small.bin (500.0 KB)" in m.summary()


def test_summary_whole_mb_and_no_skipped():
    m = Mirror("/tmp/x", ["/app"])
    assert "Only in the container" not in m.summary()
    m.skipped = {"/app/big.bin": 300 << 20}
    assert m.summary().endswith("/app/big.bin (300.0 MB)")


# ---- _pull: hard links -------------------------------------------------

def _fake_pull(monkeypatch, tmp_path, names, link=True):
    src = tmp_path / "src"
    os.makedirs(src / "app")
    (src / "app" / "a.txt").write_text("hello")
    if link:
        os.link(src / "app" / "a.txt", src / "app" / "b.txt")
    else:
        (src / "app" / "b.txt").write_text("other")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for n in names:
            t.add(str(src / n), arcname=n, recursive=False)
    blob = buf.getvalue()
    monkeypatch.setattr(task_container, "_write", lambda p, b: None)
    monkeypatch.setattr(task_container, "_exec",
                        lambda c, t=120: {"exit_code": 0, "output": "/tmp/.mn-pull.part.0000\n"})
    monkeypatch.setattr(task_container, "_read", lambda p: blob)
    m = Mirror(str(tmp_path / "m"), ["/app"])
    os.makedirs(m.base)
    return m


def test_pull_keeps_hard_linked_file(monkeypatch, tmp_path):
    m = _fake_pull(monkeypatch, tmp_path, ("app/a.txt", "app/b.txt"))
    m._pull(["/app/a.txt", "/app/b.txt"])
    app = os.path.join(m.base, "app")
    assert sorted(os.listdir(app)) == ["a.txt", "b.txt"]
    with open(os.path.join(app, "b.txt")) as fh:
        assert fh.read() == "hello"
    assert set(m.local) == {"/app/a.txt", "/app/b.txt"}


def test_pull_all_keeps_hard_linked_file(monkeypatch, tmp_path):
    m = _fake_pull(monkeypatch, tmp_path, ("app/a.txt", "app/b.txt"))
    m._list_remote = lambda: {"/app/a.txt": (5, "1.0"), "/app/b.txt": (5, "1.0")}
    m.pull_all()
    assert sorted(os.listdir(os.path.join(m.base, "app"))) == ["a.txt", "b.txt"]
    assert set(m.remote) == {"/app/a.txt", "/app/b.txt"}


def test_pull_plain_files(monkeypatch, tmp_path):
    m = _fake_pull(monkeypatch, tmp_path, ("app/a.txt", "app/b.txt"), link=False)
    m._pull(["/app/a.txt", "/app/b.txt"])
    with open(os.path.join(m.base, "app", "b.txt")) as fh:
        assert fh.read() == "other"
