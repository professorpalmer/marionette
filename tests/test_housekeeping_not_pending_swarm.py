"""Post-turn distill/wiki must not flip runners=running / Still working."""
from __future__ import annotations

import tempfile
import threading

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.session_runners import SessionRunnerRegistry, _is_busy


def test_submit_housekeeping_does_not_count_as_pending_swarm():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    s = ConversationalSession(cfg)
    started = threading.Event()
    release = threading.Event()

    def _block(*_a):
        started.set()
        release.wait(timeout=5)

    assert s._submit_housekeeping(_block) is True
    assert started.wait(timeout=2), "housekeeping thread did not start"
    assert s.has_pending_swarms() is False
    assert s.state() != "awaiting_swarm"
    assert _is_busy(s) is False

    reg = SessionRunnerRegistry(max_concurrent_sessions=2)
    reg.get_or_create("s1", lambda: s)
    assert reg.status("s1") == "idle"

    release.set()
