from __future__ import annotations

"""Odd JSON in the files, the replies, the MCP schemas and the calls of the model."""

import json

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.memory_store import MemoryStore
from harness.rule_store import Rule, RuleStore
from pmharness.drivers.base import DriverResponse

INF = float("inf")
NAN = float("nan")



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



# -- 3. NaN in the sessions and in a reply -------------------------------------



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



# -- 5. calls with a value of a wrong type ----------------------------------------


def native(name, args, cid="c1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


@pytest.mark.parametrize("name,args,refused", [
    ("session_bank", {"session_id": 5}, False),
    ("search_files", {"query": "a", "max_results": INF}, True),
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
