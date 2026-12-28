from __future__ import annotations

from harness.compaction_mixin import CompactionContextMixin
from harness.tool_pairing import (
    nearest_balanced_split,
)


def _asst(*ids):
    return {
        "role": "assistant",
        "content": "call",
        "tool_calls": [
            {"id": i, "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
            for i in ids
        ],
    }


def _tool(call_id, content="ok"):
    return {"role": "tool", "tool_call_id": call_id, "content": content}



def test_nearest_split_advances_past_open_pair():
    history = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "q"},
        _asst("a"),
        _tool("a"),
        {"role": "assistant", "content": "done"},
    ]
    # Preferred cut between call and result.
    assert nearest_balanced_split(history, 3) == 4



class _SplitHost(CompactionContextMixin):
    def __init__(self, history):
        self._history = history


def test_find_safe_split_refuses_unanswered_call_in_prefix():
    history = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "old"},
        _asst("open"),
    ]
    host = _SplitHost(history)
    assert host._find_safe_split(3) == 3
