"""Local implement jobs must label the edit engine truthfully.

Regression: the swarm panel stamped config.driver / openrouter pilot slug as
adapter and task role 'provider worker' even when the worker ran agentic.
"""
from __future__ import annotations

import tempfile

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session(driver: str = "stub-oracle-v2") -> ConversationalSession:
    # Hermetic: never construct with a live OpenRouter slug -- suite has no key.
    cfg = HarnessConfig(driver=driver, state_dir=tempfile.mkdtemp())
    return ConversationalSession(cfg)



def test_finish_local_job_overwrites_model_from_worker_result(monkeypatch):
    monkeypatch.setattr(
        "harness.local_job_routing.preview_agentic_route",
        lambda *a, **k: {},
    )
    s = _session(driver="stub-oracle-v2")
    s.config.driver = "openrouter/anthropic/claude-sonnet-4"
    s._register_local_job(
        "local-fin", "edit baz", role="implement",
        engine="agentic", model="",
    )
    s._finish_local_job(
        "local-fin", ok=True, summary="done", files=["a.py"],
        tokens=100, engine="agentic", model="z-ai/glm-5.2",
        est_cost_usd=0.0042,
    )
    job = s._local_jobs["local-fin"]
    assert job["adapter"] == "agentic"
    assert job["model"] == "agentic/z-ai/glm-5.2"
    assert job["tasks"][0]["role"] == "implement (agentic)"
    assert job["tasks"][0]["model"] == "agentic/z-ai/glm-5.2"
    assert job["est_cost_usd"] == 0.0042
    assert job["status"] == "completed"
