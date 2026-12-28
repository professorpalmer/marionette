"""Session scratch bindings — durable L1, distinct from memory / history."""
from __future__ import annotations

import os

from harness.config import HarnessConfig

from harness.session_scratch import (
    SCRATCH_FILENAME,
    SessionScratchStore,
)



def test_scratch_list_delete_clear(tmp_path):
    state_dir = str(tmp_path)
    store = SessionScratchStore(state_dir)
    store.set("a", "1")
    store.set("b", "22")
    rows = store.list()
    assert rows == [("a", 1), ("b", 2)]
    assert store.delete("a") is True
    assert store.get("a") is None
    assert store.clear() == 1
    assert store.list() == []



def test_scratch_tools_via_dispatch(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "harness.conversation.RuleStore",
        lambda *a, **k: __import__("harness.rule_store", fromlist=["RuleStore"]).RuleStore(
            path=str(tmp_path / "rules.json")
        ),
    )
    monkeypatch.setattr("harness.memory_store.MEMORY_PATH", tmp_path / "mem.json")
    state_dir = str(tmp_path / "state")
    os.makedirs(state_dir)
    from harness.conversation import ConversationalSession
    from harness.pilot import PilotAction
    from harness.send_loop_phases import dispatch_local_action

    session = ConversationalSession(
        HarnessConfig(driver="stub-oracle-v2", state_dir=state_dir)
    )
    session._append_action_result = lambda *a, **k: None  # type: ignore

    act = PilotAction(
        kind="store_scratch",
        path="k1",
        content="v1",
        arguments={"key": "k1", "value": "v1"},
    )
    events = list(dispatch_local_action(session, act, "a1", True, []))
    assert events[0].data.get("error") is None
    ok, status, val = session._do_load_scratch(
        PilotAction(kind="load_scratch", path="k1", arguments={"key": "k1"})
    )
    assert ok and status == "success" and val == "v1"
    ok, status, listed = session._do_list_scratch(PilotAction(kind="list_scratch"))
    assert ok and "k1" in listed
    ok, status, cleared = session._do_clear_scratch(PilotAction(kind="clear_scratch"))
    assert ok and "1" in cleared



def test_corrupt_scratch_tools_surface_status(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "harness.conversation.RuleStore",
        lambda *a, **k: __import__("harness.rule_store", fromlist=["RuleStore"]).RuleStore(
            path=str(tmp_path / "rules.json")
        ),
    )
    monkeypatch.setattr("harness.memory_store.MEMORY_PATH", tmp_path / "mem.json")
    state_dir = str(tmp_path / "state")
    os.makedirs(state_dir)
    path = os.path.join(state_dir, SCRATCH_FILENAME)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{broken")
    from harness.conversation import ConversationalSession
    from harness.pilot import PilotAction

    session = ConversationalSession(
        HarnessConfig(driver="stub-oracle-v2", state_dir=state_dir)
    )
    ok, status, msg = session._do_load_scratch(
        PilotAction(kind="load_scratch", path="focus", arguments={"key": "focus"})
    )
    assert ok is False and status == "corrupt_store"
    assert "clear_scratch" in msg
    # File must still be intact until explicit clear.
    assert open(path, "r", encoding="utf-8").read() == "{broken"
    ok, status, msg = session._do_clear_scratch(PilotAction(kind="clear_scratch"))
    assert ok and status == "success" and "quarantined" in msg
    ok, status, msg = session._do_store_scratch(
        PilotAction(
            kind="store_scratch",
            path="focus",
            content="after-repair",
            arguments={"key": "focus", "value": "after-repair"},
        )
    )
    assert ok and status == "success"
