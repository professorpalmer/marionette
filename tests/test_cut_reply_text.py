"""The reply text that the user saw before a Stop or a provider cut stays.

Before, only a finished step stored its text. A stopped or cut reply was gone
from the chat after a reload, and "Continue" asked a pilot that never saw its
own half reply.
"""

from __future__ import annotations

import tempfile

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.send_loop_phases import StreamRepetitionError
from pmharness.drivers.base import DriverResponse

HALF = "The first half of the answer"


class _Pilot:
    supports_streaming = True
    name = "cut-pilot"

    def __init__(self, end):
        self.end = end
        self.session = None
        self.seen = []

    def chat(self, messages, **_k):
        raise AssertionError("chat() must not run when streaming is available")

    def chat_stream(self, messages, *, on_delta, on_reasoning_delta=None, **_k):
        self.seen.append([dict(m) for m in messages])
        meta = {"tool_calls": [], "finish_reason": "stop", "stream_terminal": "stop", "stream_started": True}
        if len(self.seen) > 1:
            on_delta("The second half.")
            return DriverResponse(text="The second half.", tokens_out=2, meta=meta)
        if on_reasoning_delta:
            on_reasoning_delta("I think.")
        on_delta(HALF)
        if self.end == "stop":
            self.session.interrupt()
        elif self.end == "stop_raise":
            self.session.interrupt()
            raise RuntimeError("socket closed")
        elif self.end == "raise":
            raise RuntimeError("socket closed")
        elif self.end == "loop":
            raise StreamRepetitionError("looped")
        elif self.end == "filter_error":
            return DriverResponse(text=HALF, error="content_filter", meta={
                **meta, "finish_reason": "content_filter", "stream_terminal": "content_filter",
            })
        elif self.end == "error":
            return DriverResponse(text=HALF, error="HTTP 400: refused", meta={**meta, "stream_terminal": "error"})
        elif self.end != "finished":
            meta.update(finish_reason=self.end, stream_terminal=self.end)
        return DriverResponse(text=HALF, tokens_out=2, meta=meta)


def _turn(end):
    s = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp()))
    s.pilot = _Pilot(end)
    s.pilot.session = s
    return s, list(s.send("Tell me."))


def _said(rows):
    return [r["text"] for r in rows if r.get("type") == "message" and r.get("role") == "assistant"]


@pytest.mark.parametrize("end", ["stop", "stop_raise", "raise", "error", "incomplete"])
def test_a_cut_reply_stays_in_the_chat_and_the_next_call_has_it(end):
    s, events = _turn(end)
    assert any(e.kind in ("error", "interrupted") for e in events)
    assert _said(s._display_transcript) == [HALF]
    list(s.send("Continue from where you left off."))
    sent = [m.get("content") for m in s.pilot.seen[1] if m.get("role") == "assistant"]
    assert sent == [HALF]
    assert _said(s._display_transcript) == [HALF, "The second half."]


def test_the_row_of_a_cut_reply_follows_its_thought():
    s, _events = _turn("stop")
    assert [r["type"] for r in s._display_transcript] == ["message", "thinking", "message", "turn_terminal"]


@pytest.mark.parametrize("end", ["content_filter", "filter_error"])
def test_a_filtered_reply_stays_out_of_the_history(end):
    s, _events = _turn(end)
    assert _said(s._display_transcript) == [HALF]
    assert not any(m.get("content") == HALF for m in s._history)


def test_a_looped_reply_stays_out():
    s, _events = _turn("loop")
    assert HALF not in _said(s._display_transcript)
    assert not any(m.get("content") == HALF for m in s._history)


def test_a_finished_reply_is_stored_one_time():
    s, _events = _turn("finished")
    assert _said(s._display_transcript) == [HALF]
    assert [m.get("content") for m in s._history].count(HALF) == 1


@pytest.mark.parametrize("end, stored", [
    ("stop", ("assistant_done", {"stop_cause": "cancelled"})),
    ("raise", ("error", None)),
    ("error", ("error", None)),
    ("length", ("error", {"terminal_cause": "length"})),
    ("incomplete", ("error", {"terminal_cause": "incomplete"})),
    ("finished", None),
])
def test_the_end_of_a_turn_stays_in_the_chat(end, stored):
    s, events = _turn(end)
    rows = [r for r in s._display_transcript if r.get("type") == "turn_terminal"]
    if stored is None:
        assert rows == []
        return
    (row,) = rows
    assert row is s._display_transcript[-1] and row["end"] == stored[0]
    if stored[1] is None:
        assert row["data"]["error"] == next(e.data["error"] for e in events if e.kind == "error")
    else:
        assert stored[1].items() <= row["data"].items()
    # The next turn has its own end.
    list(s.send("Continue from where you left off."))
    assert [r for r in s._display_transcript if r.get("type") == "turn_terminal"] == [row]
