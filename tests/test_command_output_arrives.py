"""Command output is decoded as its bytes arrive, on both kinds of pipe."""
from __future__ import annotations

import builtins
import os
import shlex
import subprocess
import sys
import time

import pytest

from harness import command_policy
from harness.command_policy import run_cancellable


def _py(code: str) -> str:
    argv = [sys.executable, "-c", code]
    return shlex.join(argv) if os.name == "posix" else subprocess.list2cmdline(argv)


@pytest.fixture(params=["own", "blocking"])
def pipe_kind(request, monkeypatch):
    """The pipe of this platform, and the blocking pipe Windows has."""
    if request.param == "blocking":
        real = builtins.__import__

        def no_fcntl(name, *args, **kwargs):
            if name == "fcntl":
                raise ImportError(name)
            return real(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_fcntl)


class _Live:
    def __init__(self):
        self.chunks = []

    def attach_proc(self, proc):
        pass

    detach_proc = attach_proc

    def job_stopped(self):
        return False

    def timeout(self):
        return 30

    def cancel_event(self):
        return None

    def append(self, chunk):
        self.chunks.append((time.monotonic(), chunk))


def test_a_character_in_two_writes_stays_whole(pipe_kind):
    code = ("import sys,time;w=sys.stdout.buffer;w.write(bytes([0xe2,0x82]));w.flush();"
            "time.sleep(0.5);w.write(bytes([0xac]));w.flush()")
    assert run_cancellable(_py(code), timeout=30) == ("\u20ac", 0, "ok")


def test_a_cut_character_at_the_end_is_marked(pipe_kind):
    code = "import sys;sys.stdout.buffer.write(b'ok' + bytes([0xe2]))"
    assert run_cancellable(_py(code), timeout=30) == ("ok\ufffd", 0, "ok")


def test_output_is_live_before_the_command_ends(pipe_kind):
    live = _Live()
    code = "import time;print('one',flush=True);time.sleep(1.5);print('two')"
    output, _, status = run_cancellable(_py(code), timeout=30, live=live)
    ended = time.monotonic()
    assert (output, status) == ("one\ntwo\n", "ok")
    assert live.chunks[0][1] == "one\n"
    assert ended - live.chunks[0][0] > 1.0


def test_output_before_a_background_child_is_kept(pipe_kind):
    """The child keeps the pipe open after its parent command ended."""
    code = ("import subprocess,sys;print('started',flush=True);"
            "subprocess.Popen([sys.executable,'-c','import time;time.sleep(8)'])")
    began = time.monotonic()
    assert run_cancellable(_py(code), timeout=30) == ("started\n", 0, "ok")
    assert time.monotonic() - began < 7


def test_the_end_of_many_small_writes_is_kept(pipe_kind):
    code = "[print(i,flush=True) for i in range(3000)]"
    output, _, status = run_cancellable(_py(code), timeout=60)
    assert status == "ok"
    assert output.splitlines() == [str(i) for i in range(3000)]


def test_the_size_cap_still_ends_the_command(pipe_kind, monkeypatch):
    monkeypatch.setattr(command_policy, "MAX_CAPTURED_OUTPUT", 200_000)
    code = "import itertools,sys;[sys.stdout.write('x'*65536) for _ in itertools.count()]"
    output, _, status = run_cancellable(_py(code), timeout=60)
    assert status == "truncated"
    assert 200_000 < len(output) < 2_000_000
