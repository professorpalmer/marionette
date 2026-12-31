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


def test_a_long_turn_compacts_at_the_limit_and_not_at_each_step(tmp_path, monkeypatch):
    """No step limit stops a turn, so its history must not grow until the provider refuses it."""
    monkeypatch.delenv("HARNESS_LOCAL_TURN_SPLIT_STEPS", raising=False)
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    cfg.repo = str(tmp_path)
    session = ConversationalSession(cfg)
    session.pilot = FakePilot([
        json.dumps({"say": f"Step {i}", "actions": [{"kind": "list_dir", "path": f"d{i}"}]}) for i in range(7)
    ] + [json.dumps({"say": "Done.", "actions": []})])
    # The size before each step. The compaction at step 2 does not help, the one at step 5 does.
    sizes = [100, 700, 760, 770, 780, 900, 300, 910]
    monkeypatch.setattr(session, "active_context_limit", lambda: 1000)
    monkeypatch.setattr(session, "_estimate_context_tokens", lambda: sizes[session.pilot.current_turn])
    compacted = []

    def record(force=False, emergency=False):
        compacted.append((session.pilot.current_turn, force))
        return iter(())

    monkeypatch.setattr(session, "_maybe_compact_history", record)
    list(session.send("go"))
    # The start of the turn, the limit of 750, again after more than 10% of growth, and
    # at the limit again after a compaction that helped.
    assert compacted == [(0, False), (2, False), (5, False), (7, False)]
