from __future__ import annotations

from types import SimpleNamespace

from harness.pilot import PilotAction
from harness.repeat_tool_reminder import (
    GENTLE_REMINDER,
    PLUGIN_SOURCE,
    observe_repeat,
)


def _session():
    return SimpleNamespace(_repeat_tool_chain=None)


def _act(kind="web_search", query="foo"):
    return PilotAction(kind=kind, query=query, arguments={"query": query})



def test_untracked_tool_neither_counts_nor_resets(monkeypatch):
    monkeypatch.setenv("HARNESS_REPEAT_TOOL_EXCLUDE", "read_file")
    session = _session()
    search = _act("web_search", "q")
    read = PilotAction(kind="read_file", path="AGENTS.md", arguments={"path": "AGENTS.md"})
    observe_repeat(session, "web_search", search)
    observe_repeat(session, "web_search", search)
    assert observe_repeat(session, "read_file", read) is None
    third = observe_repeat(session, "web_search", search)
    assert third is not None
    assert GENTLE_REMINDER in third



def test_append_action_result_suffixes_nudge_without_extra_row(tmp_path):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    cfg = HarnessConfig(state_dir=str(tmp_path))
    session = ConversationalSession(cfg)
    act = PilotAction(
        kind="web_search",
        query="foo",
        arguments={"query": "foo"},
    )
    session._append_action_result(act, "c1", "ok-1", True)
    session._append_action_result(act, "c2", "ok-2", True)
    before = len(session._history)
    session._append_action_result(act, "c3", "ok-3", True)
    assert len(session._history) == before + 1
    last = session._history[-1]
    assert last["role"] == "tool"
    assert last["tool_call_id"] == "c3"
    assert PLUGIN_SOURCE in last["content"]
    assert GENTLE_REMINDER in last["content"]
