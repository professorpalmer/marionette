"""Continual harness REFINE — propose cards with snapshot/rollback."""
from __future__ import annotations

import tempfile

from harness.config import HarnessConfig
from harness.harness_refine import get_refine_controller
from harness.rule_store import RuleStore


def _session(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "harness.memory_store.MEMORY_PATH",
        tmp_path / "memory.json",
    )
    monkeypatch.setattr(
        "harness.conversation.RuleStore",
        lambda *a, **k: RuleStore(path=str(tmp_path / "rules.json")),
    )
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    from harness.conversation import ConversationalSession

    return ConversationalSession(cfg)



def test_refine_skipped_in_autopilot(tmp_path, monkeypatch):
    session = _session(tmp_path, monkeypatch)
    session._auto_mode = True
    ctrl = get_refine_controller(session)
    assert ctrl.propose(kind="rule", text="never in auto", scope="global") is None
    session._turn_refine_queue = [
        {"kind": "memory", "text": "queued", "scope": "global"},
    ]
    assert ctrl.flush_queued() == []
    assert session._turn_refine_queue == []
