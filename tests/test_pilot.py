"""Pilot envelope parsing + conversational loop (the product UX)."""
import tempfile
import pytest
pytestmark = pytest.mark.swarm
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession



class _ScriptedPilot:
    """A fake pilot: says it'll investigate, fires one swarm, then explains+stops."""
    name = "scripted"
    def __init__(self): self.calls = 0
    def complete(self, prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse
        self.calls += 1
        if self.calls == 1:
            txt = '{"say":"I will map the loop.","actions":[{"kind":"run_swarm","goal":"Map the loop"}]}'
        else:
            txt = '{"say":"Done -- the loop has 3 stages.","actions":[]}'
        return DriverResponse(text=txt, tokens_out=10, latency_ms=1.0)


def test_conversational_loop_drives_swarm_then_finishes(monkeypatch):
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    s = ConversationalSession(cfg)
    s.pilot = _ScriptedPilot()  # inject fake pilot
    events = list(s.send("How does the loop work?"))
    kinds = [e.kind for e in events]
    assert "message" in kinds          # pilot prose
    assert "action_start" in kinds     # fired a swarm (collapsible card)
    assert "action_result" in kinds    # swarm returned artifacts
    assert kinds[-1] == "assistant_done"
    # the swarm produced real demo artifacts
    ar = [e for e in events if e.kind == "action_result"][0]
    assert ar.data["num"] > 0
