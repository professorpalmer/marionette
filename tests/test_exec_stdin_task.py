"""harness exec reads the task from stdin only when asked.

`-` takes stdin as the whole task. --stdin adds piped input after the task as
a <stdin> block (git diff | harness exec --stdin "review this"). With neither,
stdin is not read, so an inherited pipe that never closes cannot hold a
headless run. Idea from Codex exec (Apache-2.0); the code is ours.
"""
from __future__ import annotations

import io
import subprocess
import sys

import pytest

from harness.exec_cmd import _parse, _task_text


class _NoRead(io.StringIO):
    def read(self, *a):
        raise AssertionError("stdin was read")


def _task(argv, stdin):
    return _task_text(_parse(argv), stdin)


def test_dash_reads_the_whole_task_from_stdin():
    assert _task(["-"], io.StringIO("fix the bug\n")) == "fix the bug\n"


def test_stdin_flag_adds_a_block_after_the_task():
    out = _task(["--stdin", "review this diff"], io.StringIO("--- a\n+++ b\n"))
    assert out == "review this diff\n\n<stdin>\n--- a\n+++ b\n</stdin>"


def test_stdin_flag_with_a_task_file(tmp_path):
    f = tmp_path / "t.md"
    f.write_text("explain\n", encoding="utf-8")
    assert _task(["--task-file", str(f), "--stdin"], io.StringIO("log line")) == (
        "explain\n\n<stdin>\nlog line\n</stdin>")


def test_empty_piped_input_adds_nothing():
    assert _task(["--stdin", "go"], io.StringIO("  \n")) == "go"


def test_stdin_is_not_read_without_a_request():
    assert _task(["do it"], _NoRead()) == "do it"


def test_errors():
    with pytest.raises(ValueError, match="no task text"):
        _task(["-"], io.StringIO(""))
    with pytest.raises(ValueError, match="already reads"):
        _task(["-", "--stdin"], io.StringIO("x"))
    with pytest.raises(ValueError, match="no task text"):
        _task([], _NoRead())


def test_cli_reads_dash_from_stdin():
    p = subprocess.run([sys.executable, "-c", "import sys; from harness.cli import main; sys.exit(main())",
                        "exec", "-"], input="",
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 2
    assert "no task text" in p.stderr
