"""Some models give the same call id to more than one call of a turn.

Each call keeps its own stored row, so a reload shows what the live chat showed.
"""
from __future__ import annotations

import tempfile

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from pmharness.drivers.base import DriverResponse

CALL = "functions.read_file:0"


class _Pilot:
    supports_streaming = True
    name = "repeat-pilot"

    def __init__(self, paths, hint):
        self.paths, self.hint = list(paths), hint

    def chat(self, messages, **_k):
        raise AssertionError("chat() must not run when streaming is available")

    def chat_stream(self, messages, *, on_delta, on_tool_hint=None, **_k):
        if not self.paths:
            on_delta("Done.")
            return DriverResponse(text="Done.", meta={"tool_calls": [], "stream_terminal": "stop"})
        path = self.paths.pop(0)
        if self.hint and on_tool_hint:
            on_tool_hint({"name": "read_file", "id": CALL})
        call = {"id": CALL, "type": "function",
                "function": {"name": "read_file", "arguments": '{"path": "%s"}' % path}}
        return DriverResponse(text="", meta={
            "tool_calls": [call], "finish_reason": "tool_calls", "stream_terminal": "tool_calls"})


@pytest.mark.parametrize("hint", [False, True])
def test_each_call_keeps_its_row(tmp_path, hint):
    names = ["a.txt", "b.txt", "c.txt"]
    for name in names:
        (tmp_path / name).write_text(name + "\n", encoding="utf-8")
    session = ConversationalSession(HarnessConfig(
        driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(), repo=str(tmp_path)))
    session.pilot = _Pilot(names, hint)
    events = list(session.send("Read them."))
    live = [e.data["id"] for e in events if e.kind == "action_start"]
    cards = [r for r in session._display_transcript if r.get("type") == "card"]
    assert [c["goal"] for c in cards] == names
    assert [c["id"] for c in cards] == live
    assert len(set(live)) == 3
    assert all(c["result"] for c in cards)
