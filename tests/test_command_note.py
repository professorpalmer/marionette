"""The model says in a few words what a command does, and the user sees that."""
from __future__ import annotations

import json
import tempfile

from harness import command_live
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import build_tools_schema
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



def test_a_streamed_emoji_stays_one_character():
    from harness.pilot import StreamingSayExtractor

    for cut in (3, 7, 100):
        raw = r'{"say": "Hi \ud83d\ude00 and \ud83d x \ude00\u00e9"}'
        got = StreamingSayExtractor()
        text = "".join(got.feed(raw[i:i + cut]) for i in range(0, len(raw), cut))
        assert text == "Hi \U0001f600 and \ufffd x \ufffd\u00e9"



def test_only_the_top_level_say_streams():
    from harness.pilot import StreamingSayExtractor

    def say(raw, cut):
        got = StreamingSayExtractor()
        return "".join(got.feed(raw[i:i + cut]) for i in range(0, len(raw), cut))

    for cut in (1, 5, 200):
        assert say('{"actions": [{"kind": "x", "text": "no \\"say\\": "}], "say" : "Yes"}', cut) == "Yes"
        assert say(r'{"say": "a\u+123b"}', cut) == "ab"
        assert say('{"say": null, "message": "m"}', cut) == "m"



def test_a_fenced_envelope_streams_its_say_and_a_code_block_streams_whole():
    from harness.pilot import StreamingSayExtractor

    def say(raw, cut):
        got = StreamingSayExtractor()
        return "".join(got.feed(raw[i:i + cut]) for i in range(0, len(raw), cut))

    for cut in (1, 4, 200):
        assert say('```json\n{"say": "Hi", "actions": []}\n```', cut) == "Hi"
        assert say('```js\nlet a = {};\n```', cut) == '```js\nlet a = {};\n```'
        assert say("`x` is a name", cut) == "`x` is a name"



def test_one_goal_for_two_repos_is_two_jobs():
    from harness.pilot import PilotAction
    from harness.pilot_guards import dedupe_dispatch_actions

    acts = [PilotAction(kind="run_implement", goal="Fix it", repo=r) for r in ("/a", "/b", "/a")]
    assert [a.repo for a in dedupe_dispatch_actions(acts)] == ["/a", "/b"]
    acts = [PilotAction(kind="run_implement", goal="Fix it", repo=r) for r in ("C:/a/b", "C:\\\\a\\b\\")]
    assert len(dedupe_dispatch_actions(acts)) == 1
    acts = [PilotAction(kind="run_parallel", goals=["Look"], mode=m) for m in ("analysis", "implement")]
    assert len(dedupe_dispatch_actions(acts)) == 2



def test_an_opened_folder_named_config_stays_in_the_list(tmp_path):
    from harness.operator_read_roots import opened_workspaces

    (tmp_path / "workspace.json").write_text(json.dumps({"recents": ["/x/.config/nvim", ""]}))
    assert opened_workspaces(str(tmp_path)) == ["/x/.config/nvim"]
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "workspace.json").write_text(json.dumps({"recents": ["/new"]}))
    assert opened_workspaces(str(tmp_path)) == ["/new"]
    (tmp_path / "state" / "workspace.json").write_bytes(b'{"recents": ["\xff"]}')
    assert opened_workspaces(str(tmp_path)) == []
    (tmp_path / "state" / "workspace.json").write_text("[]")
    assert opened_workspaces(str(tmp_path)) == []


def test_a_url_key_ends_at_the_quote():
    from harness.api.redaction import redact_secret_text

    assert redact_secret_text('{"url": "http://x/?token=abc", "n": 1}') == '{"url": "http://x/?token=REDACTED", "n": 1}'
    for text in ("curl http://x/?token='abc'", 'http://x/?token="abc"', "http://x/?token=a'bc' x", 'http://x/?key=x"abc"'):
        assert "abc" not in redact_secret_text(text) and "bc'" not in redact_secret_text(text), text
    text = redact_secret_text('{"url": "http://x/?token=abc", "note": "password=hunter2", "api_key": "k1k1k1"}')
    assert "abc" not in text and "hunter2" not in text and "k1k1k1" not in text



def test_an_mcp_schema_with_no_type_gets_one():
    from types import SimpleNamespace

    tool = SimpleNamespace(server="s", name="t", wire_name="t", qualified="s.t", description="d", input_schema={"properties": {"q": {"type": "string"}}})
    listed = [t["function"] for t in build_tools_schema(mcp_tools=[tool])]
    params = next(f["parameters"] for f in listed if f["name"].endswith("__t"))
    assert params == {"type": "object", "properties": {"q": {"type": "string"}}}
