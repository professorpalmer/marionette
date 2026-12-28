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



def test_a_character_in_two_writes_stays_whole(pipe_kind):
    code = ("import sys,time;w=sys.stdout.buffer;w.write(bytes([0xe2,0x82]));w.flush();"
            "time.sleep(0.5);w.write(bytes([0xac]));w.flush()")
    assert run_cancellable(_py(code), timeout=30) == ("\u20ac", 0, "ok")



def test_output_before_a_background_child_is_kept(pipe_kind):
    """The child keeps the pipe open after its parent command ended."""
    code = ("import subprocess,sys;print('started',flush=True);"
            "subprocess.Popen([sys.executable,'-c','import time;time.sleep(8)'])")
    began = time.monotonic()
    assert run_cancellable(_py(code), timeout=30) == ("started\n", 0, "ok")
    assert time.monotonic() - began < 7



def test_the_size_cap_still_ends_the_command(pipe_kind, monkeypatch):
    monkeypatch.setattr(command_policy, "MAX_CAPTURED_OUTPUT", 200_000)
    code = "import itertools,sys;[sys.stdout.write('x'*65536) for _ in itertools.count()]"
    output, _, status = run_cancellable(_py(code), timeout=60)
    assert status == "truncated"
    assert 200_000 < len(output) < 2_000_000
