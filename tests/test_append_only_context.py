"""Tests for append-only context mode resolution."""
from __future__ import annotations

import pytest

from harness.append_only_context import (
    append_only_setting,
)


@pytest.fixture(autouse=True)
def _workspace_owns_its_codegraph_index(monkeypatch):
    # These fixtures fake CodeGraph readiness for a temp repo with no index.
    monkeypatch.setattr("harness.codegraph_inject.index_in_scope", lambda repo: True)



def test_env_normalization(monkeypatch):
    monkeypatch.setenv("HARNESS_APPEND_ONLY_CONTEXT", "ON")
    assert append_only_setting() == "on"
    monkeypatch.setenv("HARNESS_APPEND_ONLY_CONTEXT", "0")
    assert append_only_setting() == "off"
    monkeypatch.setenv("HARNESS_APPEND_ONLY_CONTEXT", "true")
    assert append_only_setting() == "on"
    monkeypatch.setenv("HARNESS_APPEND_ONLY_CONTEXT", "false")
    assert append_only_setting() == "off"
    monkeypatch.delenv("HARNESS_APPEND_ONLY_CONTEXT", raising=False)
    assert append_only_setting() == "auto"
    monkeypatch.setenv("HARNESS_APPEND_ONLY_CONTEXT", "garbage")
    assert append_only_setting() == "auto"



# --- Send-loop integration (Task C) ---

import json
import shutil
import tempfile

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


class _RecordingPilot:
    name = "recording-pilot"
    base_url = "http://localhost:11434/v1"

    def __init__(self, turns):
        self.turns = turns
        self.step = 0
        self.prompts: list[str] = []
        self.system_prompts: list[str] = []

    def complete(self, prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse

        self.prompts.append(prompt)
        self.system_prompts.append(system or "")
        txt = self.turns[min(self.step, len(self.turns) - 1)]
        self.step += 1
        return DriverResponse(text=txt, tokens_out=5, latency_ms=1.0)


def _make_session(monkeypatch, *, append_only: str = "on"):
    monkeypatch.setenv("HARNESS_APPEND_ONLY_CONTEXT", append_only)
    temp_dir = tempfile.mkdtemp()
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=temp_dir)
    cfg.repo = temp_dir
    session = ConversationalSession(cfg)
    return session, temp_dir


def test_append_only_prefix_stable_across_turns(monkeypatch):
    cg_sections = iter(["CG-SECTION-ALPHA", "CG-SECTION-BETA"])

    def fake_codegraph_context(task, cwd):
        return f"slice-for-{task}"

    def fake_codegraph_prompt_section(cg_slice):
        return next(cg_sections)

    monkeypatch.setattr(
        "puppetmaster.codegraph.codegraph_context",
        fake_codegraph_context,
    )
    monkeypatch.setattr(
        "puppetmaster.codegraph.codegraph_prompt_section",
        fake_codegraph_prompt_section,
    )

    session, temp_dir = _make_session(monkeypatch, append_only="on")
    try:
        turns = [
            json.dumps({"say": "turn one", "actions": []}),
            json.dumps({"say": "turn two", "actions": []}),
        ]
        pilot = _RecordingPilot(turns)
        session.pilot = pilot
        list(session.send("first task"))
        sys_after_turn1 = session._history[0]["content"]
        list(session.send("second task"))
        sys_after_turn2 = session._history[0]["content"]
        assert sys_after_turn1 == sys_after_turn2
        assert len(pilot.prompts) == 2
        assert pilot.prompts[1].startswith(pilot.prompts[0])
        user_contents = [
            m["content"]
            for m in session._history
            if m.get("role") == "user" and not m.get("_compressed_summary")
        ]
        assert any("CG-SECTION-ALPHA" in c for c in user_contents)
        assert any("CG-SECTION-BETA" in c for c in user_contents)
        assert not any("CG-SECTION-ALPHA" in s for s in pilot.system_prompts)
        assert not any("CG-SECTION-BETA" in s for s in pilot.system_prompts)
    finally:
        shutil.rmtree(temp_dir)
