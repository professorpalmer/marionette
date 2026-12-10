"""A plain ``open`` of a FIFO waits for a writer. ``read_file`` on a named pipe
in the workspace (a test fixture, a build tool, a hostile repository) blocked
the tool thread, and the tool time limit did not stop it.
"""
from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass, field

import pytest

from harness.conversation import ConversationalSession
from harness.paths import open_regular_file

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no mkfifo")


@dataclass
class _Cfg:
    repo: str = ""
    driver: str = "stub-oracle-v2"
    reach: str = "local"
    state_dir: str = ""
    swarm_adapter: str = ""
    max_context_tokens: int = 96000


@dataclass
class _Act:
    kind: str
    path: str
    arguments: dict = field(default_factory=dict)
    old_string: str = "a"
    new_string: str = "b"


@pytest.fixture
def session(tmp_path):
    os.mkfifo(tmp_path / "pipe")
    os.mkfifo(tmp_path / "shot.png")
    return ConversationalSession(_Cfg(repo=str(tmp_path), state_dir=str(tmp_path / "state")))


def _bounded(call):
    out = []
    worker = threading.Thread(target=lambda: out.append(call()), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive(), "the tool blocked on a FIFO"
    return out[0]


@pytest.mark.parametrize("kind,path,method", [
    ("read_file", "pipe", "_do_read_file"),
    ("edit_file", "pipe", "_do_edit_file"),
    ("view_image", "shot.png", "_do_view_image"),
])
def test_file_tool_refuses_a_fifo_without_blocking(session, kind, path, method):
    act = _Act(kind=kind, path=path, arguments={"path": path, "old_string": "a", "new_string": "b"})
    ok, _status, text = _bounded(lambda: getattr(session, method)(act))
    assert not ok
    assert "regular file" in str(text)


def test_open_regular_file_reads_a_regular_file(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("hello\n", encoding="utf-8")
    with open_regular_file(str(target), "r", encoding="utf-8") as f:
        assert f.read() == "hello\n"
    with open_regular_file(str(target)) as f:
        assert f.read() == b"hello\n"
