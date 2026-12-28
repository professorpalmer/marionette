"""Tests for the opt-in advisor pass (harness/advisor.py)."""
import json
import os
import tempfile
import shutil
from dataclasses import dataclass

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


@dataclass
class FakeResponse:
    text: str
    error: str = ""
    tokens_out: int = 0
    tokens_in: int = 0



def test_session_surfaces_warnings_on_first_action_result(monkeypatch):
    """End-to-end: enabled advisor's warnings ride the first action_result."""
    monkeypatch.setenv("HARNESS_ADVISOR", "1")
    tmpdir = tempfile.mkdtemp()
    try:
        real_tmp = os.path.realpath(tmpdir)
        cfg = HarnessConfig(repo=real_tmp, swarm_adapter="demo")
        session = ConversationalSession(cfg)

        class AdvisoryPilot:
            def __init__(self):
                self.calls = 0

            def complete(self, prompt, system=None):
                # The advisor call carries the advisor system prompt; answer
                # it with a warning array. Pilot turns get the normal envelope.
                if system and "code-review advisor" in system:
                    return FakeResponse(text=json.dumps(["writing outside src/"]))
                self.calls += 1
                if self.calls == 1:
                    return FakeResponse(text=json.dumps({
                        "say": "Writing a file",
                        "actions": [{"kind": "write_file", "path": "hello.txt",
                                     "content": "hi"}],
                    }))
                return FakeResponse(text=json.dumps({"say": "Done", "actions": []}))

        session.pilot = AdvisoryPilot()
        events = list(session.send("start"))
        results = [e for e in events if e.kind == "action_result"]
        assert results, "expected at least one action_result"
        assert results[0].data.get("advisor_warnings") == ["writing outside src/"]
        # Warnings surface exactly once.
        assert all("advisor_warnings" not in e.data for e in results[1:])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
