"""Process list routes: running and recent pilot shell commands.

The rows come from ``harness.command_live`` (this process only). Output is
read by char offset, so a client asks only for what it does not have.
"""
from __future__ import annotations

from typing import Union

JsonPayload = Union[dict, list]


def get_processes(session_id: str) -> tuple[int, JsonPayload]:
    """GET /api/processes?session_id=..."""
    from ..command_live import list_commands

    return 200, {"processes": list_commands(session_id or "")}


def get_process_output(job_id: str, since: str) -> tuple[int, JsonPayload]:
    """GET /api/processes/output?job_id=...&since=N"""
    from ..command_live import find

    live = find(job_id)
    if live is None:
        return 404, {"error": "not_found", "job_id": job_id}
    try:
        offset = max(0, int(since or 0))
    except (TypeError, ValueError):
        return 400, {"error": "since must be an integer"}
    return 200, live.read(offset)


def post_process_background(body: dict) -> tuple[int, JsonPayload]:
    """POST /api/processes/background {job_id}"""
    from ..command_jobs import move_command_to_background

    job_id = str((body or {}).get("job_id") or "").strip()
    if not job_id:
        return 400, {"error": "job_id is required"}
    result = move_command_to_background(job_id)
    if result.get("ok"):
        return 200, result
    return (404 if result.get("error") == "not_found" else 409), result


def post_process_stop(body: dict) -> tuple[int, JsonPayload]:
    """POST /api/processes/stop {job_id}: stop a background command."""
    from ..command_live import find

    job_id = str((body or {}).get("job_id") or "").strip()
    if not job_id:
        return 400, {"error": "job_id is required"}
    live = find(job_id)
    if live is None:
        return 404, {"error": "not_found", "job_id": job_id}
    if not live.cancel():
        return 409, {"error": "not_stoppable", **live.summary()}
    return 200, {"ok": True, **live.summary()}

