"""The stored note of a turn that did not end clean.

The clients draw a note such as "Stopped." from the end frame of a turn. The
stored row keeps that frame, so a reload shows the same note by the same rules.
"""
from __future__ import annotations

from typing import Any

# What the clients read from an end frame (webapp/src/lib/turnTerminal.ts).
_FIELDS = (
    "stop_cause", "finish_reason", "incomplete_reason", "terminal_cause",
    "error", "message", "code", "reason",
)
_MAX_TEXT = 2000


def _is_clean(kind: str, data: dict) -> bool:
    if data.get("terminal") is False:
        return True
    if kind == "assistant_done":
        cause = str(data.get("stop_cause") or "").strip().lower()
        return cause in ("", "natural", "unspecified") and not data.get("incomplete_reason")
    if kind == "auto_halt":
        return "objective met" in str(data.get("reason") or "").lower()
    return False


def note_turn_end(session: Any, kind: str, data: Any, start: int) -> None:
    """Store the end frame ``kind`` of the turn whose rows begin at ``start``.

    The first end of a turn stays, as in the clients. Only the bare
    ``interrupted`` frame gives way to the ``assistant_done`` that names the
    cause.
    """
    data = data if isinstance(data, dict) else {}
    rows = session._display_transcript
    if len(rows) <= start or _is_clean(kind, data):
        return
    fields = {
        key: data[key][:_MAX_TEXT] for key in _FIELDS
        if isinstance(data.get(key), str) and data[key]
    }
    for row in rows[start:]:
        if isinstance(row, dict) and row.get("type") == "turn_terminal":
            if row.get("end") == "interrupted" and kind == "assistant_done":
                row.update(end=kind, data=fields)
            return
    rows.append({"type": "turn_terminal", "id": f"end-{len(rows)}", "end": kind, "data": fields})
