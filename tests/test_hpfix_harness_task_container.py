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


# ---- sync_down: a mirrored file grows too large ------------------------


# ---- unmirror_text -----------------------------------------------------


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



def test_pull_all_keeps_hard_linked_file(monkeypatch, tmp_path):
    m = _fake_pull(monkeypatch, tmp_path, ("app/a.txt", "app/b.txt"))
    m._list_remote = lambda: {"/app/a.txt": (5, "1.0"), "/app/b.txt": (5, "1.0")}
    m.pull_all()
    assert sorted(os.listdir(os.path.join(m.base, "app"))) == ["a.txt", "b.txt"]
    assert set(m.remote) == {"/app/a.txt", "/app/b.txt"}
