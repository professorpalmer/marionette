"""Marionette product path never runs or surfaces the demo substrate."""
from __future__ import annotations


import pytest



@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    monkeypatch.setenv("HARNESS_CONFIG", "/nonexistent/harness.json")
    monkeypatch.delenv("HARNESS_SWARM_ADAPTER", raising=False)
    monkeypatch.delenv("HARNESS_REPO", raising=False)
    monkeypatch.delenv("HARNESS_ALLOW_DEMO_SWARM", raising=False)



def test_bridge_refuses_demo_without_allow(monkeypatch, tmp_path):
    pytest.importorskip("puppetmaster")
    from pmharness.intent import DriverIntent
    from pmharness import bridge

    monkeypatch.setenv("HARNESS_SWARM_ADAPTER", "demo")
    monkeypatch.delenv("HARNESS_ALLOW_DEMO_SWARM", raising=False)

    class _Job:
        id = "job-test"
        status = "complete"

    class _Result:
        job = _Job()
        mode = "swarm"
        summary = "ok"
        artifacts = []

    class _Orch:
        def __init__(self, store):
            pass

        def run(self, goal, specs=None, roles=None, worker_mode=None, label=None, **_kwargs):
            return _Result()

    monkeypatch.setattr("puppetmaster.orchestrator.Orchestrator", _Orch)
    res = bridge.execute_intent(
        DriverIntent(action="run_swarm", goal="audit memory", rationale="x"),
        state_dir=str(tmp_path / "state"),
        cwd=str(tmp_path),
    )
    assert res is not None
    assert res.adapter == "agentic"
