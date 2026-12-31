"""Arguments of a tool call: a forgotten one erases nothing, and broken JSON goes back to the model."""
from __future__ import annotations

import json

import pytest

from harness.pilot import is_invalid_action, parse_tool_calls
from harness.terminal_cause import classify_provider_terminal
from pmharness.drivers.base import DriverResponse
from pmharness.drivers.openai_compat import _split_chat_tool_calls
from pmharness.drivers.tool_args import settle_tool_arguments


def call(name, arguments):
    return {"id": "c1", "type": "function", "function": {"name": name, "arguments": arguments}}


@pytest.mark.parametrize("name, arguments, field", [
    ("edit_file", {"path": "a.py", "old_str": "x = 1\n"}, "new_str"),
    ("edit_file", {"path": "a.py", "old_str": "x = 1\n", "new_str": None}, "new_str"),
    ("write_file", {"path": "a.py"}, "content"),
])
def test_a_forgotten_text_is_refused_and_an_empty_text_is_accepted(name, arguments, field):
    refused, = parse_tool_calls([call(name, arguments)])
    assert is_invalid_action(refused) and repr(field) in refused.content
    accepted, = parse_tool_calls([call(name, dict(arguments, **{field: ""}))])
    assert accepted.kind == name


def test_a_wrong_call_names_the_arguments_of_its_own_tool():
    action, = parse_tool_calls([call("run_command", {"cmdline": "ls"})])
    assert "run_command needs: command" in action.content
    assert "write_file" not in action.content


def test_a_raw_line_break_in_the_arguments_is_no_cut_call():
    raw = '{"path": "a.md", "content": "one\ntwo\t3"}'
    runs, cut = _split_chat_tool_calls([call("write_file", raw)])
    assert cut == []
    assert json.loads(runs[0]["function"]["arguments"]) == {"path": "a.md", "content": "one\ntwo\t3"}
    action, = parse_tool_calls(runs)
    assert action.kind == "write_file" and action.content == "one\ntwo\t3"


def test_broken_json_does_not_end_the_turn_and_does_not_run():
    raw = '{"path": "a.md", "content": "say "hi" now"}'
    runs, cut = _split_chat_tool_calls([call("write_file", raw)])
    assert cut == []
    response = DriverResponse(text="", meta={"tool_calls": runs, "finish_reason": "tool_calls"})
    assert classify_provider_terminal(response).cause == "tool_calls"
    json.loads(runs[0]["function"]["arguments"])  # the next request can carry it
    action, = parse_tool_calls(runs)
    assert is_invalid_action(action)
    assert "not valid JSON" in action.content and "hi" in action.content


@pytest.mark.parametrize("raw", ['{"path": "a', '{"path": "a}', '{"path": "a", "n": tru', '{"a": {"b": 1}'])
def test_a_text_that_stops_in_the_middle_stays_a_cut_call(raw):
    assert settle_tool_arguments(raw) is None
    assert _split_chat_tool_calls([call("write_file", raw)])[0] == []
