"""Runs one command of the project: a check, a test or a type checker."""
from __future__ import annotations

import os
import subprocess
import time
from typing import Optional

from . import command_policy
from .child_env import model_child_env
from .secret_vault import mask_secret_values


def run_project_command(
    command, *, shell: bool, cwd: Optional[str], timeout: float, cancel_event=None,
) -> tuple[Optional[int], str, str]:
    """Run a command until its end, *timeout* or a Stop of the user.

    It gets no keys (``model_child_env``), because the project can hold it.
    Returns (exit code, output, "ok" | "timeout" | "stopped"). The command has
    its own process group, so the programs that it starts end with it.
    """
    group = ({"start_new_session": True} if os.name == "posix"
             else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP})
    deadline = time.monotonic() + timeout
    cut = lambda: getattr(proc, "marionette_cut", False)  # noqa: E731 - "Send now" ends the command
    proc = subprocess.Popen(
        command, shell=shell, cwd=cwd, env=model_child_env(),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", **group)
    command_policy.register_owned_command_proc(cancel_event, proc)
    try:
        while True:
            try:
                output, _ = proc.communicate(timeout=0.1)
                stopped = proc.returncode != 0 and (cut() or (cancel_event is not None and cancel_event.is_set()))
                return proc.returncode, mask_secret_values(output or ""), "stopped" if stopped else "ok"
            except subprocess.TimeoutExpired:
                stopped = cancel_event is not None and cancel_event.is_set()
                if not stopped and time.monotonic() < deadline:
                    continue
            command_policy.kill_process_group(proc)
            try:
                output, _ = proc.communicate(timeout=2)
            except subprocess.TimeoutExpired as late:
                # A program outside the group holds the output open.
                output = late.output or ""
                if isinstance(output, bytes):
                    output = output.decode("utf-8", errors="replace")
            return None, mask_secret_values(output or ""), "stopped" if stopped else "timeout"
    finally:
        command_policy.unregister_owned_command_proc(cancel_event, proc)
