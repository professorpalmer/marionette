"""Tests for the worker's escaped-write detector.

The ProviderWorker runs inside a git worktree and captures its patch via
`git diff` on that worktree. If the agent uses `run_command` to write to an
absolute path OUTSIDE the worktree, the write is real on disk but invisible
to the worktree diff. `_detect_escaped_writes` scans the accumulated events
for those escapes so the finalizer can surface them loudly instead of
falsely reporting "no changes produced".

These tests use plain dicts as event stand-ins to keep the helper's contract
independent of the ConvEvent import graph (the helper accepts both).
"""

import os
import tempfile

import pytest

from harness.worker import _detect_escaped_writes


def _ev(kind, data):
    """Minimal ConvEvent stand-in: the helper accepts dicts and objects."""
    return {"kind": kind, "data": data}


def _run_cmd(cmd):
    """Shape one run_command action_start event the way conversation.py emits."""
    return _ev("action_start", {"kind": "run_command", "goal": cmd})


def _norm(path):
    """The detector reports abspath-normalized destinations (drive-prefixed
    backslash form on Windows); normalize expectations the same way."""
    return os.path.abspath(path)



def test_detects_various_write_forms():
    with tempfile.TemporaryDirectory() as wt:
        events = [
            _run_cmd("echo hi >> /var/tmp/pm_esc_a"),
            _run_cmd("tee -a /var/tmp/pm_esc_b < input"),
            _run_cmd("cp file.txt /var/tmp/pm_esc_c"),
            _run_cmd("mv old /var/tmp/pm_esc_d"),
            _run_cmd("mkdir -p /var/tmp/pm_esc_e"),
            _run_cmd("python -c \"open('/var/tmp/pm_esc_f','w').write('x')\""),
        ]
        found = _detect_escaped_writes(events, wt)
        for expected in (
            "/var/tmp/pm_esc_a",
            "/var/tmp/pm_esc_b",
            "/var/tmp/pm_esc_c",
            "/var/tmp/pm_esc_d",
            "/var/tmp/pm_esc_e",
            "/var/tmp/pm_esc_f",
        ):
            assert _norm(expected) in found, (expected, found)



@pytest.mark.skipif(os.name != "nt", reason="Windows absolute paths")
def test_detects_windows_various_write_forms():
    with tempfile.TemporaryDirectory() as wt:
        events = [
            _run_cmd(r"echo hi >> D:\temp\pm_esc_a"),
            _run_cmd(r"tee -a C:\temp\pm_esc_b < input"),
            _run_cmd(r"cp file.txt C:\temp\pm_esc_c"),
            _run_cmd(r"mv old C:\temp\pm_esc_d"),
            _run_cmd(r"mkdir C:\temp\pm_esc_e"),
            _run_cmd("python -c \"open('C:\\\\temp\\\\pm_esc_f','w').write('x')\""),
        ]
        found = _detect_escaped_writes(events, wt)
        for expected in (
            r"D:\temp\pm_esc_a",
            r"C:\temp\pm_esc_b",
            r"C:\temp\pm_esc_c",
            r"C:\temp\pm_esc_d",
            r"C:\temp\pm_esc_e",
            r"C:\temp\pm_esc_f",
        ):
            assert _norm(expected) in found, (expected, found)
