from __future__ import annotations

import json

from pmharness.drivers.cursor_cli import consume_stream_json



def test_stream_tool_wrapper_without_nested_name_hints_tool_call():
    hints: list[dict] = []
    line = json.dumps(
        {
            "type": "tool_call",
            "subtype": "started",
            "call_id": "c1",
            "tool_call": {"tool": {"args": {"path": "a.py"}}},
        }
    )
    consume_stream_json([line], on_tool_hint=hints.append)
    assert hints == [
        {"name": "tool_call", "goal": "a.py", "id": "c1", "status": "in_progress"}
    ]
