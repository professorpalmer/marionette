"""The model says in a few words what a command does, and the user sees that."""
from __future__ import annotations

import json
import tempfile

from harness import command_live
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.job_actions import ingest_worker_events, sanitize_actions_list
from harness.pilot import build_tools_schema
from harness.pilot_guards import normalize_action_args
from pmharness.drivers.openai_compat import DriverResponse


class _Pilot:
    supports_streaming = True
    name = "note-pilot"

    def __init__(self, args):
        self.calls = [args]

    def chat(self, messages, **_k):
        raise AssertionError("chat() must not run when streaming is available")

    def chat_stream(self, messages, *, tools=None, system=None, on_delta, **_k):
        if self.calls:
            call = {"id": "call_1", "type": "function",
                    "function": {"name": "run_command", "arguments": json.dumps(self.calls.pop())}}
            return DriverResponse(text="", meta={"tool_calls": [call], "finish_reason": "tool_calls",
                                                 "stream_terminal": "tool_calls"})
        on_delta("Done.")
        return DriverResponse(text="Done.", tokens_out=2, meta={
            "tool_calls": [], "finish_reason": "stop", "stream_terminal": "stop", "stream_started": True})


def _run(args):
    session = ConversationalSession(HarnessConfig(
        driver="stub-oracle-v2", repo=tempfile.mkdtemp(), state_dir=tempfile.mkdtemp()))
    session.pilot = _Pilot(args)
    events = list(session.send("Say hello."))
    start = next(e.data for e in events if e.kind == "action_start")
    result = next(e.data for e in events if e.kind == "action_result")
    card = next(r for r in session._display_transcript if r.get("type") == "card")
    return start, result, card


def test_the_note_reaches_the_card_the_transcript_and_the_processes_list():
    start, result, card = _run({"command": "echo hello", "description": "Say\n hello"})
    assert start["note"] == card["note"] == "Say hello"
    assert start["goal"] == card["goal"] == "echo hello"
    assert command_live.find(result["job_id"]).summary()["note"] == "Say hello"


def test_a_command_with_no_note_runs():
    start, result, card = _run({"command": "echo hello"})
    assert "note" not in start and "note" not in card
    assert result["exit_code"] == 0


def test_a_note_is_short_and_holds_no_secret():
    key = "sk-ant-api03-" + "a" * 60
    start, _result, _card = _run({"command": "echo hello", "description": f"Use {key} " + "x" * 300})
    assert key not in start["note"] and len(start["note"]) <= 120
    start, _result, _card = _run({"command": "echo hello", "description": ["no text"]})
    assert "note" not in start


def test_the_schema_asks_for_the_note():
    tool = next(t["function"] for t in build_tools_schema() if t["function"]["name"] == "run_command")
    assert tool["parameters"]["required"] == ["command", "description"]


def test_another_note_does_not_hide_a_repeated_command():
    from harness.pilot import PilotAction

    first = PilotAction(kind="run_command", command="ls", note="List the files")
    second = PilotAction(kind="run_command", command="ls", note="Look again")
    assert normalize_action_args("run_command", first) == normalize_action_args("run_command", second)


def test_a_worker_row_keeps_the_note():
    rows = ingest_worker_events([
        {"kind": "action_start", "data": {"id": "a1", "kind": "run_command", "goal": "ls", "note": "List the files"}},
        {"kind": "action_result", "data": {"id": "a1", "kind": "run_command", "goal": "ls"}},
    ])
    assert rows[0]["note"] == "List the files"
    assert sanitize_actions_list(rows)[0]["note"] == "List the files"
