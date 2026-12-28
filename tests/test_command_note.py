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


def test_a_streamed_emoji_stays_one_character():
    from harness.pilot import StreamingSayExtractor

    for cut in (3, 7, 100):
        raw = r'{"say": "Hi \ud83d\ude00 and \ud83d x \ude00\u00e9"}'
        got = StreamingSayExtractor()
        text = "".join(got.feed(raw[i:i + cut]) for i in range(0, len(raw), cut))
        assert text == "Hi \U0001f600 and \ufffd x \ufffd\u00e9"


def test_goals_that_differ_in_an_operator_are_two_goals():
    from harness.pilot_guards import normalize_objective_key as key

    assert key("Add the operator --") != key("Add the operator")
    assert key("- Fix auth.") == key("fix auth")
    assert key("Fix (auth.).") == key("Fix (auth).")


def test_only_the_top_level_say_streams():
    from harness.pilot import StreamingSayExtractor

    def say(raw, cut):
        got = StreamingSayExtractor()
        return "".join(got.feed(raw[i:i + cut]) for i in range(0, len(raw), cut))

    for cut in (1, 5, 200):
        assert say('{"actions": [{"kind": "x", "text": "no \\"say\\": "}], "say" : "Yes"}', cut) == "Yes"
        assert say(r'{"say": "a\u+123b"}', cut) == "ab"
        assert say('{"say": null, "message": "m"}', cut) == "m"


def test_plan_mode_lets_the_plan_and_the_wiki_through():
    from harness.tool_capabilities import plan_mode_blocks

    assert not plan_mode_blocks("todo") and not plan_mode_blocks("query_wiki")
    assert plan_mode_blocks("run_command") and plan_mode_blocks("not_a_tool")


def test_a_cookie_is_hidden():
    from harness.api.redaction import redact_secret_text

    assert redact_secret_text("curl -H 'Cookie: sid=abc; t=1' https://a.com").count("abc") == 0
    assert redact_secret_text("curl -H 'Cookie: sid=abc; t=1' https://a.com").endswith("' https://a.com")


def test_a_fenced_envelope_streams_its_say_and_a_code_block_streams_whole():
    from harness.pilot import StreamingSayExtractor

    def say(raw, cut):
        got = StreamingSayExtractor()
        return "".join(got.feed(raw[i:i + cut]) for i in range(0, len(raw), cut))

    for cut in (1, 4, 200):
        assert say('```json\n{"say": "Hi", "actions": []}\n```', cut) == "Hi"
        assert say('```js\nlet a = {};\n```', cut) == '```js\nlet a = {};\n```'
        assert say("`x` is a name", cut) == "`x` is a name"


def test_a_cookie_with_quotes_is_hidden():
    from harness.api.redaction import redact_secret_text as hide

    assert "abc" not in hide('Cookie: a="x"; sid=abc')
    assert "abc" not in hide('Set-Cookie: "abc"')
    assert hide('curl -H "Cookie: a=\\"abc\\"; b=abc" https://a.com').endswith('" https://a.com')
    assert "abc" not in hide('curl -H "Cookie: a=\\"abc\\"; b=abc" https://a.com')


def test_an_empty_say_falls_back_to_the_message():
    from harness.pilot import StreamingSayExtractor

    got = StreamingSayExtractor()
    assert "".join(got.feed(c) for c in '{"say": "", "message": "Hi", "text": "no"}') == "Hi"


def test_one_goal_for_two_repos_is_two_jobs():
    from harness.pilot import PilotAction
    from harness.pilot_guards import dedupe_dispatch_actions

    acts = [PilotAction(kind="run_implement", goal="Fix it", repo=r) for r in ("/a", "/b", "/a")]
    assert [a.repo for a in dedupe_dispatch_actions(acts)] == ["/a", "/b"]
    acts = [PilotAction(kind="run_implement", goal="Fix it", repo=r) for r in ("C:/a/b", "C:\\\\a\\b\\")]
    assert len(dedupe_dispatch_actions(acts)) == 1
    acts = [PilotAction(kind="run_parallel", goals=["Look"], mode=m) for m in ("analysis", "implement")]
    assert len(dedupe_dispatch_actions(acts)) == 2


def test_a_long_server_name_gives_no_shared_tool_name():
    from harness.mcp_client import mcp_wire_tool_name

    assert mcp_wire_tool_name("s" * 56, "a.b") is None
    assert mcp_wire_tool_name("s" * 50, "a.b") != mcp_wire_tool_name("s" * 50, "a.c")


def test_a_correction_is_a_whole_word():
    session = ConversationalSession.__new__(ConversationalSession)
    session._total_tool_calls = 3
    assert session._is_correction("Stop, that is wrong") and session._is_correction("fix this")
    assert not session._is_correction("Add a stop-loss order") and not session._is_correction("Good, no changes needed")
    assert not session._is_correction("Looks good, no further changes needed")
    assert not session._is_correction("Great, there are no bugs or mistakes")
    assert not session._is_correction("Nothing wrong here, looks good") and session._is_correction("The title is wrong")
    assert not session._is_correction("No errors, bugs, or failures. Thanks")
    assert session._is_correction("no bugs there, but fix the errors in b.py")
    assert session._is_correction("no, fix the other error")
    assert not session._is_correction("Add a stopwatch") and not session._is_correction("Yes, that is correct.")


def test_an_empty_git_folder_is_no_project(tmp_path):
    from harness.nested_sessions import git_projects

    (tmp_path / "empty" / ".git").mkdir(parents=True)
    (tmp_path / "tree").mkdir()
    (tmp_path / "tree" / ".git").write_text("gitdir: /x\n")
    assert git_projects([str(tmp_path / "empty"), str(tmp_path / "tree")]) == [str(tmp_path / "tree")]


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


def test_a_windows_line_end_leaves_no_carriage_return():
    from harness.command_jobs import secret_free_command_preview

    assert secret_free_command_preview("a\r\nb\rc") == "a b c"


def test_an_mcp_schema_with_no_type_gets_one():
    from types import SimpleNamespace

    tool = SimpleNamespace(server="s", name="t", wire_name="t", qualified="s.t", description="d", input_schema={"properties": {"q": {"type": "string"}}})
    listed = [t["function"] for t in build_tools_schema(mcp_tools=[tool])]
    params = next(f["parameters"] for f in listed if f["name"].endswith("__t"))
    assert params == {"type": "object", "properties": {"q": {"type": "string"}}}
