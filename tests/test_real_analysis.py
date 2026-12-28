"""Real read-only analysis path: product default is agentic; demo is opt-in only.

A target repo is never mutated. The live model call is exercised separately.
"""
import pytest
pytestmark = pytest.mark.swarm
import tempfile

from pmharness.intent import DriverIntent
from pmharness import bridge


def test_product_refuses_demo_without_allow(monkeypatch):
    monkeypatch.delenv("HARNESS_SWARM_ADAPTER", raising=False)
    monkeypatch.delenv("HARNESS_REPO", raising=False)
    monkeypatch.delenv("HARNESS_ALLOW_DEMO_SWARM", raising=False)
    with pytest.raises(ValueError, match="refusing demo substrate"):
        bridge.execute_intent(
            DriverIntent(action="run_swarm", goal="x", rationale="y"),
            state_dir=tempfile.mkdtemp(),
        )
