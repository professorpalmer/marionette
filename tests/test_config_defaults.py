"""Focused defaults for HarnessConfig driver / from_env layering.

The driver has no compiled-in default: an empty driver means no model is
picked yet. Hermetic: no network, no subprocess.
"""
from __future__ import annotations

import json

from harness.config import HarnessConfig


def test_dataclass_has_no_default_driver():
    assert HarnessConfig().driver == ""


def test_from_env_has_no_default_driver(monkeypatch, tmp_path):
    # Point at a missing config file so ~/.harness.json cannot leak in.
    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "absent.json"))
    monkeypatch.delenv("HARNESS_DRIVER", raising=False)
    assert HarnessConfig.from_env().driver == ""


def test_from_env_file_driver_overrides_default(monkeypatch, tmp_path):
    cfgfile = tmp_path / "h.json"
    cfgfile.write_text(json.dumps({"driver": "glm-5.2"}))
    monkeypatch.setenv("HARNESS_CONFIG", str(cfgfile))
    monkeypatch.delenv("HARNESS_DRIVER", raising=False)
    assert HarnessConfig.from_env().driver == "glm-5.2"


def test_from_env_env_driver_overrides_file(monkeypatch, tmp_path):
    cfgfile = tmp_path / "h.json"
    cfgfile.write_text(json.dumps({"driver": "glm-5.2"}))
    monkeypatch.setenv("HARNESS_CONFIG", str(cfgfile))
    monkeypatch.setenv("HARNESS_DRIVER", "deepseek-v4-pro")
    assert HarnessConfig.from_env().driver == "deepseek-v4-pro"


def test_from_env_max_workers_defaults_and_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "absent.json"))
    monkeypatch.delenv("HARNESS_MAX_WORKERS", raising=False)
    assert HarnessConfig.from_env().max_workers == 0

    monkeypatch.setenv("HARNESS_MAX_WORKERS", "many")
    assert HarnessConfig.from_env().max_workers == 0

    monkeypatch.setenv("HARNESS_MAX_WORKERS", "12")
    assert HarnessConfig.from_env().max_workers == 12


def test_from_env_invalid_budget_falls_back(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "absent.json"))
    monkeypatch.setenv("HARNESS_BUDGET", "nope")
    assert HarnessConfig.from_env().budget == 3


def test_from_env_bools_are_case_insensitive(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "absent.json"))
    monkeypatch.setenv("HARNESS_WIKI_AUTO", "TRUE")
    monkeypatch.setenv("HARNESS_NO_DELEGATION", "Yes")
    monkeypatch.setenv("HARNESS_AUTO_VERIFY", "OFF")
    monkeypatch.setenv("HARNESS_BROWSER_ENABLED", "On")
    cfg = HarnessConfig.from_env()
    assert cfg.wiki_auto is True
    assert cfg.no_delegation is True
    assert cfg.auto_verify is False
    assert cfg.browser_enabled is True


def test_no_selected_model_is_a_clear_error():
    import pytest
    from harness.providers import ProviderError, build_pilot
    with pytest.raises(ProviderError, match="No model is selected"):
        build_pilot("")


def test_a_session_with_no_model_opens_and_asks_for_one(tmp_path):
    from harness.conversation import ConversationalSession
    s = ConversationalSession(HarnessConfig(state_dir=str(tmp_path), driver=""))
    reply = s.pilot.chat([{"role": "user", "content": "hi"}])
    assert reply.error == "No model is selected. Pick a model in the model menu."


def test_the_tracker_session_starts_with_no_model(tmp_path):
    from harness.session import Session
    s = Session(HarnessConfig(state_dir=str(tmp_path), driver=""))
    assert s.driver.name == ""
