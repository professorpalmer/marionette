from __future__ import annotations

"""Task container mirror: path rewrite, write scope and large-file sync.

These tests need no relay. The path-text tests use POSIX paths, so they
skip on Windows. Task container mode runs only on POSIX hosts.
"""

import os

import pytest

from harness import task_container
from harness.task_container import Mirror
from harness.tool_dispatch import _file_tool_write_denial


POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="task container mode runs on POSIX hosts")


@POSIX_ONLY
def test_unmirror_keeps_sibling_paths():
    m = Mirror("/tmp/mn-task", ["/app"])
    assert m.unmirror_text("cat /tmp/mn-task/app/a.txt") == "cat /app/a.txt"
    assert m.unmirror_text("cd /tmp/mn-task && ls") == "cd / && ls"
    assert m.unmirror_text("ls '/tmp/mn-task'") == "ls '/'"
    for other in ("/tmp/mn-task2/data.txt", "/tmp/mn-task.log", "/tmp/mn-task-backup/f.txt",
                  "/x/tmp/mn-task/f"):
        assert m.unmirror_text("cat %s" % other) == "cat %s" % other


def test_write_outside_every_task_root_is_denied(tmp_path, monkeypatch):
    base = str(tmp_path / "mirror")
    m = Mirror(base, ["/app", "/data"])
    monkeypatch.setattr(task_container, "active", lambda: True)
    monkeypatch.setattr(task_container, "mirror", lambda: m)
    assert _file_tool_write_denial("/app/a.py", "/unused", m.to_local("/app/a.py")) is None
    assert _file_tool_write_denial("/data/b.txt", "/unused", m.to_local("/data/b.txt")) is None
    assert _file_tool_write_denial("/etc/passwd", "/unused", m.to_local("/etc/passwd")) is not None


def _mirror_with_pull(tmp_path, monkeypatch, files):
    """A mirror whose pull copies from a dict of container path -> bytes."""
    m = Mirror(str(tmp_path / "mirror"), ["/app"])
    pulled = []

    def pull(paths):
        for p in paths:
            local = m.to_local(p)
            os.makedirs(os.path.dirname(local), exist_ok=True)
            with open(local, "wb") as fh:
                fh.write(files[p])
            m._note_local(p)
            pulled.append(p)

    monkeypatch.setattr(m, "_pull", pull)
    monkeypatch.setattr(task_container, "MAX_FILE_BYTES", 10)
    return m, pulled


def test_file_that_grows_too_large_drops_its_stale_copy(tmp_path, monkeypatch):
    files = {"/app/f": b"small"}
    m, _ = _mirror_with_pull(tmp_path, monkeypatch, files)
    m.sync_down({"/app/f": (5, "1")})
    assert os.path.exists(m.to_local("/app/f"))
    changed = m.sync_down({"/app/f": (50, "2")})
    assert changed == ["/app/f"]
    assert not os.path.exists(m.to_local("/app/f"))
    assert "/app/f" in m.skipped and "/app/f" not in m.local


def test_skipped_file_comes_back_when_it_fits(tmp_path, monkeypatch):
    files = {"/app/f": b"tiny"}
    m, pulled = _mirror_with_pull(tmp_path, monkeypatch, files)
    m.skipped["/app/f"] = 50
    assert m.sync_down({"/app/f": (50, "1")}) == []
    assert m.sync_down({"/app/f": (4, "2")}) == ["/app/f"]
    assert pulled == ["/app/f"] and "/app/f" not in m.skipped


def test_deleted_skipped_file_leaves_the_skip_list(tmp_path, monkeypatch):
    m, _ = _mirror_with_pull(tmp_path, monkeypatch, {})
    m.skipped["/app/big"] = 50
    m.sync_down({})
    assert m.skipped == {}
    assert "too large" not in m.summary()
