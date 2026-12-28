"""Explicit Stop must settle the UI for good: runners report idle, drain still
emits swarm_result badges, but keep-alive pilot_resume is suppressed until the
next real user send."""
from __future__ import annotations

import tempfile
import time

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    return ConversationalSession(cfg)



def test_drain_after_interrupt_emits_result_without_pilot_resume():
    s = _session()
    # Abandoned turn still holds _busy after Stop; drain must recover it.
    s._busy.acquire(blocking=False)
    s._busy_since = time.monotonic() - 1.0
    s.interrupt()
    s._swarm_results.put({
        "job_id": "stop1",
        "objective": "do a thing",
        "result": {
            "applied": True,
            "files": ["a.py"],
            "summary": "done",
        },
    })
    events = list(s.drain_swarm_results())
    kinds = [e.kind for e in events]
    assert "swarm_result" in kinds
    assert "pilot_resume" not in kinds
    assert not any(
        m.get("role") == "user" and "[background job" in str(m.get("content") or "")
        for m in s._history
    )



def test_new_user_send_clears_stop_hold():
    s = _session()
    s.interrupt()
    # Simulate abandoned lock still held past interrupt grace so send can recover.
    s._busy.acquire(blocking=False)
    s._busy_since = time.monotonic() - 1.0
    s._state = "idle"
    events = list(s.send("hello again"))
    busy = [e for e in events if e.kind == "error" and "busy" in str(e.data.get("error", ""))]
    assert not busy
    assert s._stop_holds_idle is False
    assert s._interrupted_swarms is False
