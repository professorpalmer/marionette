from __future__ import annotations

import json

from typing import Any

import pytest

from harness.memory_store import MemoryStore, MEMORY_CHAR_LIMIT
from harness.rule_store import RuleStore
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def test_memory_provenance_search_and_legacy_row(tmp_path):
    path = tmp_path / "memory.json"
    store = MemoryStore(path=str(path))
    user = store.add("Prefer dark theme", category="preference", source="user", workspace="repo-a")
    store.add("Agent note about dark theme", category="fact", source="agent", workspace="repo-b")
    assert user.origin == "user"
    assert len(user.content_sha256) == 64
    assert user.content_sha256 == store.list()[0].content_sha256
    assert [e.workspace for e in store.search("dark", origin="user")] == ["repo-a"]
    assert [e.workspace for e in store.search("dark", workspace="repo-b")] == ["repo-b"]
    assert store.search("nope") == []

    path.write_text(
        '[{"text": "legacy fact", "category": "general", "created_at": 1, '
        '"source": "user", "id": "legacy1", "extra": "ignore"}]',
        encoding="utf-8",
    )
    legacy = MemoryStore(path=str(path)).list()
    assert len(legacy) == 1
    assert legacy[0].origin == "user"
    assert legacy[0].content_sha256
    assert legacy[0].text == "legacy fact"



def test_memory_store_crud(tmp_path):
    path = tmp_path / "memory.json"
    store = MemoryStore(path=str(path))

    # Test list empty
    assert len(store.list()) == 0
    assert store.total_chars() == 0
    assert not store.over_budget()

    # Test add
    entry1 = store.add("User prefers Python 3.9", category="preference", source="user")
    assert entry1.text == "User prefers Python 3.9"
    assert entry1.category == "preference"
    assert entry1.source == "user"
    assert len(entry1.id) > 0

    # Test list after add
    entries = store.list()
    assert len(entries) == 1
    assert entries[0].id == entry1.id

    # Test dedupe
    entry2 = store.add("  User prefers Python 3.9  ", category="preference", source="agent")
    assert entry2.id == entry1.id
    assert len(store.list()) == 1

    # Test atomic persistence (a second MemoryStore on the same path sees the entries)
    store2 = MemoryStore(path=str(path))
    assert len(store2.list()) == 1
    assert store2.list()[0].id == entry1.id

    # Test update
    ok = store.update(entry1.id, "User prefers Python 3.10")
    assert ok
    assert store.list()[0].text == "User prefers Python 3.10"

    # Test update non-existent
    ok_fake = store.update("fake_id", "New text")
    assert not ok_fake

    # Test total_chars() and over_budget()
    long_text = "a" * (MEMORY_CHAR_LIMIT + 1)
    store.add(long_text)
    assert store.total_chars() > MEMORY_CHAR_LIMIT
    assert store.over_budget()

    # Test remove
    ok_remove = store.remove(entry1.id)
    assert ok_remove
    assert len(store.list()) == 1

    # Test remove non-existent
    ok_remove_fake = store.remove("fake_id")
    assert not ok_remove_fake

    # Test clear
    count = store.clear()
    assert count == 1
    assert len(store.list()) == 0


def test_render_block_skips_oversized_entry_and_keeps_whole_later_entry(tmp_path):
    store = MemoryStore(path=str(tmp_path / "memory.json"))
    oversized = store.add("oversized-" + "z" * MEMORY_CHAR_LIMIT, category="preference", source="user")
    short = store.add("Keep this short preference", category="preference", source="user")

    rendered = store.render_block()

    assert oversized.text not in rendered
    assert f"- {short.text}" in rendered
    assert "1 memory omitted" in rendered
    assert not any(line.startswith("- oversized-") for line in rendered.splitlines())



def test_render_block_stable_ties_and_whole_entry_selection(tmp_path):
    path = tmp_path / "memory.json"
    tied = [
        {
            "text": f"tie-{index}-" + str(index) * 1700,
            "category": "preference",
            "created_at": 123.0,
            "source": "user",
            "id": f"tie-{index}",
            "origin": "user",
            "content_sha256": "",
            "workspace": "",
        }
        for index in range(3)
    ]
    path.write_text(json.dumps(tied), encoding="utf-8")
    store = MemoryStore(path=str(path))

    first = store.render_block()
    second = store.render_block()

    assert first == second
    assert first.index("tie-0-") < first.index("tie-1-")
    assert "tie-2-" not in first
    memory_lines = [line for line in first.splitlines()[1:] if "omitted" not in line]
    assert memory_lines == [f"- {tied[0]['text']}", f"- {tied[1]['text']}"]


@pytest.fixture
def memory_cfg(tmp_path, monkeypatch):
    """Point the memory and rule stores at tmp_path. Return (cfg, memory path)."""
    mem_path = tmp_path / "memory.json"
    monkeypatch.setattr("harness.memory_store.MEMORY_PATH", mem_path)
    monkeypatch.setattr("harness.conversation.RuleStore", lambda *args, **kwargs: RuleStore(path=str(tmp_path / "rules.json")))
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    return HarnessConfig(driver="stub-oracle-v2", state_dir=str(state_dir)), mem_path



class _MemoryToolPilot:
    def __init__(self, action_dict):
        self.action_dict = action_dict
        self.calls = 0

    def chat(self, messages: list, *, tools: list | None = None, system: str | None = None) -> Any:
        from pmharness.drivers.openai_compat import DriverResponse
        self.calls += 1
        if self.calls == 1:
            tool_calls = [
                {
                    "id": "tc_mem_test",
                    "type": "function",
                    "function": {
                        "name": "memory",
                        "arguments": json.dumps(self.action_dict)
                    }
                }
            ]
            return DriverResponse(
                text="",
                tokens_out=15,
                latency_ms=1.0,
                meta={
                    "tool_calls": tool_calls,
                    "reasoning": "Need to save memory.",
                    "finish_reason": "tool_calls"
                }
            )
        else:
            return DriverResponse(
                text="Saved preference successfully.",
                tokens_out=10,
                latency_ms=1.0,
                meta={
                    "tool_calls": [],
                    "reasoning": "Done.",
                    "finish_reason": "stop"
                }
            )


def test_driving_memory_tool_through_action_loop(memory_cfg):
    cfg, _ = memory_cfg
    session = ConversationalSession(cfg)

    # Verify memory is empty at start
    assert len(session._memory.list()) == 0

    session.pilot = _MemoryToolPilot({
        "kind": "memory",
        "action": "add",
        "content": "Test durable fact X",
        "category": "fact"
    })

    events = list(session.send("Remember something"))

    # Queue-only: store unchanged until accept
    assert len(session._memory.list()) == 0

    kinds = [e.kind for e in events]
    assert "action_start" in kinds
    assert "action_result" in kinds
    assert "assistant_done" in kinds
    assert "memory_propose" in kinds

    # Propose must come AFTER assistant_done (never mid-tool-loop)
    assert kinds.index("assistant_done") < kinds.index("memory_propose")
    # And no propose before the turn completes
    assert kinds.index("memory_propose") > kinds.index("action_result")

    props = [e for e in events if e.kind == "memory_propose"]
    assert len(props) == 1
    assert props[0].data["text"] == "Test durable fact X"
    assert props[0].data["category"] == "fact"
    prop_id = props[0].data["id"]

    action_results = [e for e in events if e.kind == "action_result"]
    assert len(action_results) == 1
    assert "Memory add succeeded" in action_results[0].data.get("artifacts", [{}])[0].get("headline", "")

    # History confirms queue, not persist
    found_queued = False
    for msg in session._history:
        content = msg.get("content") or ""
        if "Queued for end-of-turn" in content and "Test durable fact X" in content:
            found_queued = True
            break
    assert found_queued, "Should have appended queue confirmation into history"

    # Accept persists
    accepted = session.accept_memory_proposal(prop_id)
    assert accepted["ok"] is True
    entries = session._memory.list()
    assert len(entries) == 1
    assert entries[0].text == "Test durable fact X"
    assert entries[0].source == "agent"



def test_memory_propose_accept_dismiss_dedupe(memory_cfg):
    cfg, _ = memory_cfg
    session = ConversationalSession(cfg)

    session._turn_memory_queue = [
        {"text": "Same fact", "category": "fact"},
        {"text": "Same fact", "category": "fact"},
        {"text": "Other fact", "category": "preference"},
    ]
    props = session._flush_turn_memory_proposals()
    assert len(props) == 2
    assert {p["text"] for p in props} == {"Same fact", "Other fact"}

    # Dismiss one
    dismissed = session.dismiss_memory_proposal(props[0]["id"])
    assert dismissed["ok"] is True
    assert props[0]["id"] not in session._pending_memory_proposals

    # Accept the other
    accepted = session.accept_memory_proposal(props[1]["id"])
    assert accepted["ok"] is True
    assert len(session._memory.list()) == 1

    # Exact-text dedupe against store on next flush
    session._turn_memory_queue = [{"text": session._memory.list()[0].text, "category": "fact"}]
    assert session._flush_turn_memory_proposals() == []


def test_memory_add_refuses_secretish_content():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from harness.pilot import PilotAction
    from harness.send_loop_dispatch import dispatch_memory_action

    act = PilotAction(
        kind="memory",
        memory_action="add",
        memory_content="api_key=sk-abc123def456ghi789",
        memory_category="preference",
    )
    session = SimpleNamespace(
        _auto_mode=False,
        _turn_memory_queue=[],
        _append_action_result=MagicMock(),
    )
    events = list(dispatch_memory_action(session, act, "a-secret", True))
    assert events[0].kind == "action_result"
    assert session._turn_memory_queue == []
    appended = session._append_action_result.call_args[0][2]
    assert "Refused" in appended
    assert "secret" in appended.lower()



def test_memory_propose_accept_missing(memory_cfg):
    cfg, _ = memory_cfg
    session = ConversationalSession(cfg)
    assert session.accept_memory_proposal("nope")["ok"] is False
    assert session.dismiss_memory_proposal("nope")["ok"] is False



def test_session_prompt_and_memory_list_leave_out_other_workspace_entries(memory_cfg, tmp_path):
    cfg, mem_path = memory_cfg
    kit = tmp_path / "kit"
    other = tmp_path / "other"
    kit.mkdir()
    other.mkdir()
    store = MemoryStore(path=str(mem_path))
    store.add("Global preference G")
    store.add("Kit-only note K", workspace=str(kit))

    cfg.repo = str(other)
    session = ConversationalSession(cfg)
    content = session._history[0]["content"]
    assert "- Global preference G" in content
    assert "Kit-only note K" not in content

    session.pilot = _MemoryToolPilot({"kind": "memory", "action": "list"})
    list(session.send("List memory"))
    listed = [m.get("content") or "" for m in session._history if "Durable memory entries" in str(m.get("content") or "")]
    assert listed and "Global preference G" in listed[-1]
    assert "Kit-only note K" not in listed[-1]

    cfg.repo = str(kit)
    assert "Kit-only note K" in ConversationalSession(cfg)._history[0]["content"]
