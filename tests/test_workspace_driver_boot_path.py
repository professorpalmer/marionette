"""Regression: workspace_drivers / workspace.json must resolve under the stable
state dir (~/.pmharness/state), with a legacy fallback to ~/.pmharness/.

Root cause (Windows + others): boot restored drivers BEFORE HARNESS_STATE_DIR
was anchored to ~/.pmharness/state. Saves wrote state/workspace_drivers.json;
boot read ~/.pmharness/workspace_drivers.json (missing) and fell through to
enabled_pilots()[0] (often openrouter:z-ai/glm-5.2).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def srv(monkeypatch, tmp_path):
    """Import harness.server against an isolated state dir (never real home)."""
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    import importlib
    import harness.server as server
    importlib.reload(server)
    return server



def test_resolve_legacy_fallback_when_state_anchor_empty(srv, monkeypatch, tmp_path):
    """When HARNESS_STATE_DIR is the stable ~/.pmharness/state equivalent and
    the file is missing there, adopt the legacy root copy."""
    legacy_root = tmp_path / "pmharness"
    state_dir = legacy_root / "state"
    state_dir.mkdir(parents=True)
    legacy_file = legacy_root / "workspace_drivers.json"
    legacy_file.write_text(
        json.dumps({"__last__": "openrouter:deepseek/deepseek-v4-flash"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state_dir))
    monkeypatch.setattr(srv, "_pmharness_root", lambda: str(legacy_root))

    resolved = srv._resolve_existing_state_file("workspace_drivers.json")
    assert Path(resolved) == legacy_file
    assert srv._get_workspace_driver("") == "openrouter:deepseek/deepseek-v4-flash"
