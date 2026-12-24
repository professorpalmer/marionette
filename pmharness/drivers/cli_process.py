"""What the drivers of an agent program (Claude Code, Cursor) share: the end of
the program with each process it started, and the messages it does not have yet.
"""
from __future__ import annotations

import subprocess
import sys
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from .abort import attach


def group_kwargs() -> dict:
    """Popen options that give the program a process group of its own."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def end_tree(proc: Any) -> None:
    """Kill the program and its children. ``kill`` alone leaves the children."""
    from harness.command_policy import kill_process_group

    if not kill_process_group(proc):
        proc.kill()


@contextmanager
def owned(proc: Any) -> Iterator[None]:
    """While open, a Stop of the turn and the end of Marionette end the tree.

    Raises ``RequestAborted`` when the turn was stopped before.
    """
    from harness.command_policy import register_owned_command_proc, unregister_owned_command_proc

    register_owned_command_proc(proc, proc)
    try:
        detach = attach(lambda: end_tree(proc))
        try:
            yield
        finally:
            detach()
    finally:
        unregister_owned_command_proc(proc, proc)


def current_turn_text(messages: list, text_of: Callable[[dict], str]) -> str:
    """The user messages after the last reply. The resumed talk of the program
    has the rest. There can be more than one: each steer is a message."""
    texts: list = []
    for msg in reversed(messages or []):
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        if role == "assistant" and texts:
            break
        text = text_of(msg).strip() if role == "user" else ""
        if text:
            texts.append(text)
    return "\n\n".join(reversed(texts))
