"""A local pilot's long tool loop is compacted every N steps only when asked; cloud pilots never are."""
import json

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from tests.test_adaptive_steps import FakePilot


class LocalFakePilot(FakePilot):
    _spec = "local:loop/bonsai"


def _run(tmp_path, monkeypatch, pilot_cls, steps, every="10"):
    if every is None:
        monkeypatch.delenv("HARNESS_LOCAL_TURN_SPLIT_STEPS", raising=False)
    else:
        monkeypatch.setenv("HARNESS_LOCAL_TURN_SPLIT_STEPS", every)
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    cfg.repo = str(tmp_path)
    session = ConversationalSession(cfg)
    turns = [json.dumps({"say": f"Step {i}", "actions": [{"kind": "list_dir", "path": f"d{i}"}]})
             for i in range(steps)] + [json.dumps({"say": "Done.", "actions": []})]
    session.pilot = pilot_cls(turns)
    calls = []

    def record(force=False, emergency=False):
        calls.append((force, emergency))
        return iter(())

    monkeypatch.setattr(session, "_maybe_compact_history", record)
    events = list(session.send("go"))
    assert any(e.kind == "assistant_done" for e in events)
    return [c for c in calls if c[0]]


def test_local_pilot_compacts_every_n_steps(tmp_path, monkeypatch):
    assert _run(tmp_path, monkeypatch, LocalFakePilot, 7, every="3") == [(True, False), (True, False)]
