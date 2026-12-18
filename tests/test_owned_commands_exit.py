"""A background ``run_command`` runs in its own process group on a daemon
thread. When the Python process exited (``harness exec`` end, backend
shutdown), the daemon thread died and the command tree lived on with no owner.
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell command")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie child of init still answers kill 0 for a short time.
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return bool(state.strip()) and not state.strip().startswith("Z")


@pytest.mark.parametrize("slow_register", [False, True])
def test_background_command_tree_ends_at_interpreter_exit(tmp_path, slow_register):
    """slow_register: the shell writes its pid before Python registers the
    process, and the interpreter exits in that window (CI macOS, v0.9.719 PR)."""
    pid_file = tmp_path / "pid"
    child = textwrap.dedent(
        """
        import sys, threading, time
        from harness import command_policy
        from harness.command_policy import run_cancellable
        if sys.argv[2] == "1":
            real = command_policy.register_owned_command_proc
            def slow(owner, proc):
                time.sleep(0.5)
                real(owner, proc)
            command_policy.register_owned_command_proc = slow
        pid_file = sys.argv[1]
        cancel = threading.Event()
        threading.Thread(
            target=run_cancellable,
            args=("echo $$ > %s; exec sleep 300" % pid_file,),
            kwargs={"cwd": ".", "timeout": None, "cancel_event": cancel},
            daemon=True,
        ).start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if open(pid_file).read().strip():
                    break
            except OSError:
                pass
            time.sleep(0.05)
        """
    )
    env = dict(os.environ, PYTHONPATH=str(REPO))
    subprocess.run([sys.executable, "-c", child, str(pid_file), "1" if slow_register else "0"],
                   cwd=str(tmp_path), env=env, timeout=60, check=True)
    pid = int(pid_file.read_text().strip())
    try:
        for _ in range(50):
            if not _alive(pid):
                break
            time.sleep(0.1)
        assert not _alive(pid), "background command outlived the process that owned it"
    finally:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
