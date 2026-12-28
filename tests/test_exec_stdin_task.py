"""harness exec reads the task from stdin only when asked.

`-` takes stdin as the whole task. --stdin adds piped input after the task as
a <stdin> block (git diff | harness exec --stdin "review this"). With neither,
stdin is not read, so an inherited pipe that never closes cannot hold a
headless run. Idea from Codex exec (Apache-2.0); the code is ours.
"""
from __future__ import annotations

import io


from harness.exec_cmd import _parse, _task_text


class _NoRead(io.StringIO):
    def read(self, *a):
        raise AssertionError("stdin was read")


def _task(argv, stdin):
    return _task_text(_parse(argv), stdin)



def test_stdin_flag_with_a_task_file(tmp_path):
    f = tmp_path / "t.md"
    f.write_text("explain\n", encoding="utf-8")
    assert _task(["--task-file", str(f), "--stdin"], io.StringIO("log line")) == (
        "explain\n\n<stdin>\nlog line\n</stdin>")



def test_stdin_is_not_read_without_a_request():
    assert _task(["do it"], _NoRead()) == "do it"
