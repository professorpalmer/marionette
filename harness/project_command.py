"""Runs one command of the project: a check, a test or a type checker."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Optional

from . import command_policy
from .child_env import model_child_env
from .secret_vault import mask_secret_values


# How often the wait looks whether the command itself ended. A helper that it
# left gets the same time to write its last output.
_LOOK_SECONDS = 0.5


def _has_exited(proc) -> bool:
    """True when the command ended and only its output is still open.

    On POSIX the process stays unreaped, because its process group is ended next
    and a reaped id can belong to a new process.
    """
    if os.name != "posix" or proc.returncode is not None:
        return proc.poll() is not None
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(proc.pid)],
                               capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return state.strip().startswith("Z")


def _read_all(pipe, chunks: list) -> None:
    try:
        with pipe:
            for chunk in iter(lambda: pipe.read1(65536), b""):
                chunks.append(chunk)
    except (OSError, ValueError):
        pass


def run_project_command(
    command, *, shell: bool, cwd: Optional[str], timeout: float, cancel_event=None,
) -> tuple[Optional[int], str, str]:
    """Run a command until its end, *timeout* or a Stop of the user.

    It gets no keys (``model_child_env``), because the project can hold it.
    A program that the command leaves behind can hold the output open: the end
    of the command counts, not the end of the output.
    Returns (exit code, output, "ok" | "timeout" | "stopped"). The command has
    its own process group, so the programs that it starts end with it.
    """
    group = ({"start_new_session": True} if os.name == "posix"
             else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP})
    deadline = time.monotonic() + timeout
    look, exited = time.monotonic() + _LOOK_SECONDS, False
    proc = subprocess.Popen(
        command, shell=shell, cwd=cwd, env=model_child_env(),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **group)
    # Not communicate(): on Windows it gives no output before the pipe closes.
    chunks: list = []
    reader = threading.Thread(target=_read_all, args=(proc.stdout, chunks), daemon=True)

    def text() -> str:
        output = b"".join(chunks).decode("utf-8", errors="replace")
        return mask_secret_values(output.replace("\r\n", "\n").replace("\r", "\n"))

    def cut() -> bool:  # "Send now" ends the command
        return getattr(proc, "marionette_cut", False)

    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    command_policy.register_owned_command_proc(cancel_event, proc)
    try:
        reader.start()
        while True:
            reader.join(0.1)
            if not reader.is_alive():
                try:
                    code = proc.wait(timeout=0.1)
                    return code, text(), "stopped" if code != 0 and (cut() or cancelled()) else "ok"
                except subprocess.TimeoutExpired:
                    pass  # It closed its output and works on.
            stopped, now = cancelled(), time.monotonic()
            late, ended = now >= deadline, False
            if not stopped and (late or now >= look):
                before, exited, look = exited, _has_exited(proc), now + _LOOK_SECONDS
                ended = exited and (before or late)
            if not (stopped or ended or late):
                continue
            command_policy.kill_process_group(proc)
            reader.join(0.5 if ended else 2)  # A program outside the group can hold the output open.
            if ended:
                return proc.poll(), text(), "stopped" if cut() else "ok"
            return None, text(), "stopped" if stopped else "timeout"
    finally:
        command_policy.unregister_owned_command_proc(cancel_event, proc)
