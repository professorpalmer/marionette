from __future__ import annotations

"""Odd JSON in the files, the replies, the MCP schemas and the calls of the model."""

import http.client
import http.server
import json
import sys
import threading

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.mcp_client import StdioMcpClient
from harness.mcp_http_client import HttpMcpClient
from harness.memory_store import MemoryStore
from harness.rule_store import Rule, RuleStore
from harness.sessions import SessionStore
from pmharness.drivers.base import DriverResponse

INF = float("inf")
NAN = float("nan")


def strict_json(text):
    """Read *text* as ``JSON.parse`` does: NaN and Infinity are errors."""
    def refuse(name):
        raise AssertionError(f"{name} is not JSON")

    return json.loads(text, parse_constant=refuse)


@pytest.fixture
def make(tmp_path, monkeypatch):
    """A session with scratch stores and a model that gives *replies* in order."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_REPO", "")
    monkeypatch.setattr("harness.memory_store.MEMORY_PATH", tmp_path / "memory.json")
    monkeypatch.setattr("harness.rule_store.RULES_PATH", tmp_path / "rules.json")
    monkeypatch.setattr("harness.send_loop.profile_skips_auto_inject",
                        lambda session, user_message="": (True, True))
    monkeypatch.setattr("harness.hooks.run_hooks", lambda *_a, **_k: None)
    repo = tmp_path / "repo"
    repo.mkdir()

    def build(*replies):
        session = ConversationalSession(HarnessConfig(
            driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(repo), auto_verify=False))
        session.harness_session_id = "odd"
        session.pilot = Scripted(*replies)
        session._get_codegraph_context = lambda _msg: ""
        return session

    return build


class Scripted:
    name = "scripted"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def chat(self, messages, tools=None, system=None, **_kw):
        self.requests.append(json.loads(json.dumps(messages)))
        reply = self.replies.pop(0) if self.replies else "All done."
        calls = reply if isinstance(reply, list) else []
        return DriverResponse(
            text="" if calls else reply, tokens_out=5, latency_ms=1.0,
            meta={"tool_calls": calls, "reasoning": "",
                  "finish_reason": "tool_calls" if calls else "stop"})


# -- 1. half of a letter pair in the first prompt ----------------------------


def test_half_of_a_pair_in_the_memory_does_not_stop_the_start(make, tmp_path):
    (tmp_path / "memory.json").write_text('[{"text": "x \\udc00"}, {"text": 5}, "y"]', encoding="utf-8")
    prompt = make()._history[0]["content"]
    assert "- x �" in prompt
    prompt.encode("utf-8")
    store = MemoryStore(str(tmp_path / "memory.json"))
    entry = store.add("z")
    assert store.remove(entry.id)
    assert json.loads((tmp_path / "memory.json").read_text(encoding="utf-8"))[1:] == [{"text": 5}, "y"]


def test_half_of_a_pair_in_a_rule_does_not_reach_the_prompt_and_can_be_saved(make, tmp_path):
    (tmp_path / "rules.json").write_text('[{"text": "x \\udc00", "state": "active"}]', encoding="utf-8")
    prompt = make()._history[0]["content"]
    assert "- x �" in prompt
    prompt.encode("utf-8")
    store = RuleStore(str(tmp_path / "rules.json"))
    store.add(Rule(text="second"))
    assert [r.text for r in store.list()] == ["x �", "second"]


# -- 2. rules of a later version ----------------------------------------------


def test_an_unknown_field_or_row_of_the_rules_is_ignored_and_stays_in_the_file(make, tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([
        {"text": "a", "scope": "global", "state": "active", "later": 1}, "note", {"later": 2}]), encoding="utf-8")
    assert "- a" in make()._history[0]["content"]
    store = RuleStore(str(path))
    assert store.exists_similar("nothing like it") is None
    assert store.update("a", text="b").text == "b"
    assert store.set_state("b", "archived")
    store.add(Rule(text="b", state="active"))
    store.add(Rule(text="c"))
    assert store.remove("c")
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert rows[:2] == ["note", {"later": 2}]
    assert (rows[2]["text"], rows[2]["state"], rows[2]["later"]) == ("b", "active", 1)


@pytest.mark.parametrize("text", ['{"a": 1}', "5"])
def test_rules_that_are_no_list_do_not_stop_the_start(make, tmp_path, text):
    (tmp_path / "rules.json").write_text(text, encoding="utf-8")
    assert make()._rules.list() == []


# -- 3. NaN in the sessions and in a reply -------------------------------------


def test_a_session_row_with_nan_gives_a_list_that_a_page_can_read(tmp_path):
    path = tmp_path / "harness_sessions.json"
    path.write_text('{"active": "a", "sessions": [{"id": "a", "title": "A", "created": NaN, "input_tokens": Infinity,'
                    ' "estimated_cost_usd": 1e999, "nest": {"x": -Infinity, "y": [NaN, 2]}}, 5, {"title": "no id"}]}',
                    encoding="utf-8")
    store = SessionStore(str(path))
    rows = strict_json(json.dumps(store.list()))
    assert [(r["id"], r["input_tokens"], r["estimated_cost_usd"]) for r in rows] == [("a", 0, 0.0)]
    assert rows[0]["nest"] == {"y": [2]}
    assert store.list_bank()[0]["id"] == "a"


def test_each_frame_of_a_stream_is_json():
    from types import SimpleNamespace
    from harness.api import sse, streams

    event = SimpleNamespace(kind="note", turn=1, data={"mode": NAN})
    for frame in (streams._encode_run_sse_frame(event), streams._encode_chat_sse_frame(event),
                  sse._encode_chat_events_watch_frame({"kind": "note", "data": {"mode": NAN}})):
        assert strict_json(frame.decode("utf-8")[len("data: "):])["data"] == {"mode": None}


def test_each_json_reply_of_the_server_is_json(monkeypatch):
    import harness.server as srv

    payload = {"a": NAN, "b": [INF, -INF, 1.5], "text": 'NaN "Infinity" é'}
    routes = dict(srv._get_routes())
    routes["/api/odd"] = lambda handler, _u, _q: handler._send(200, json.dumps(payload))
    routes["/api/plain"] = lambda handler, _u, _q: handler._send(200, "NaN", "text/plain")
    monkeypatch.setattr(srv, "_get_routes", lambda: routes)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(path):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        try:
            conn.request("GET", path, headers={"X-Harness-Token": srv._TOKEN})
            return conn.getresponse().read().decode("utf-8")
        finally:
            conn.close()

    try:
        assert strict_json(get("/api/odd")) == {"a": None, "b": [None, None, 1.5], "text": payload["text"]}
        assert get("/api/plain") == "NaN"
    finally:
        httpd.shutdown()
        httpd.server_close()


# -- 4. NaN in the schema of an MCP tool ----------------------------------------

TOOLS = {"tools": [{"name": "t", "description": "d", "inputSchema": {
    "type": "object",
    "properties": {"n": {"type": "number", "maximum": INF, "minimum": 1, "enum": [NAN, 1]}}}}]}
CLEAN = {"type": "object", "properties": {"n": {"type": "number", "minimum": 1, "enum": [1]}}}

STDIO_SERVER = '''
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" in msg:
        result = json.loads(sys.argv[1]) if msg["method"] == "tools/list" else {"capabilities": {"tools": {}}}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


class McpHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        result = TOOLS if msg["method"] == "tools/list" else {"capabilities": {"tools": {}}}
        body = json.dumps({"jsonrpc": "2.0", "id": msg.get("id"), "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_infinity_in_a_schema_of_a_stdio_server_is_taken_out(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(STDIO_SERVER, encoding="utf-8")
    client = StdioMcpClient("s", sys.executable, [str(script), json.dumps(TOOLS)])
    try:
        client.start()
        assert [(t.name, t.input_schema) for t in client.list_tools()] == [("t", CLEAN)]
    finally:
        client.stop()


def test_infinity_in_a_schema_of_an_http_server_is_taken_out():
    httpd = http.server.HTTPServer(("127.0.0.1", 0), McpHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        client = HttpMcpClient("s", "http://127.0.0.1:%d/mcp" % httpd.server_address[1])
        client.start()
        assert [(t.name, t.input_schema) for t in client.list_tools()] == [("t", CLEAN)]
    finally:
        httpd.shutdown()
        httpd.server_close()


# -- 5. calls with a value of a wrong type ----------------------------------------


def native(name, args, cid="c1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


@pytest.mark.parametrize("name,args,refused", [
    ("session_bank", {"session_id": 5}, False),
    ("relocate_session", {"title": 5}, True),
    ("relocate_session", {"title": 5, "workspace_root": "/no/such/folder"}, True),
    ("search_tools", {"activate": 5}, True),
    ("search_tools", {"activate": [5]}, True),
    ("search_files", {"query": "a", "max_results": INF}, True),
    ("search_files", {"query": "a", "context_lines": INF}, True),
    ("write_file", {"path": "a", "content": "x \ud83d"}, True),
])
def test_a_native_call_with_a_wrong_type_does_not_end_the_turn(make, name, args, refused):
    session = make([native(name, args), native("todo", {"op": "view"}, "c2")])
    events = list(session.send("go"))
    assert "error" not in [e.kind for e in events]
    assert events[-1].kind == "assistant_done"
    results = [e.data for e in events if e.kind == "action_result"]
    assert [r["id"] for r in results] == ["c1", "c2"]
    assert bool(results[0].get("error")) is refused
    assert isinstance(results[0]["goal"], str)
    answers = {m["tool_call_id"]: m["content"] for m in session.pilot.requests[1] if m.get("role") == "tool"}
    assert set(answers) == {"c1", "c2"}
    if refused:
        assert results[0]["error"] in answers["c1"]
        assert "not a visible tool" not in answers["c1"]


@pytest.mark.parametrize("action, answer", [
    ({"kind": "relocate_session", "workspace_root": 5}, "not an existing directory"),
    ({"kind": "session_bank", "limit": INF}, "session_bank"),
    ({"kind": "search_tools", "activate": 5}, "search_tools"),
    ({"kind": "search_files", "query": "a", "max_results": INF}, "search_files"),
])
def test_an_envelope_call_with_a_wrong_type_does_not_end_the_turn(make, action, answer):
    session = make(json.dumps({"say": "", "actions": [action]}))
    events = list(session.send("go"))
    assert events[-1].kind == "assistant_done"
    assert len(session.pilot.requests) == 2
    assert answer in session.pilot.requests[1][-1]["content"]


def test_a_model_that_repeats_a_call_with_a_wrong_type_is_stopped(make):
    session = make(*[[native("search_tools", {"activate": 5}, f"c{n}")] for n in range(20)])
    list(session.send("go"))
    assert len(session.pilot.requests) < 6
