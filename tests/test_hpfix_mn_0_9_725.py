"""Release audit of v0.9.725: confirmed bugs with no older test file of their own."""
from __future__ import annotations

import json

import pytest

from harness import credential_pool as cp
from harness import keys
from harness.send_loop_dispatch import _home_workspace_swarm_error, _non_git_workspace_error


@pytest.fixture
def seeding(tmp_path, monkeypatch):
    """The pool of one provider, seeded from the environment and this keys.json."""
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    path = tmp_path / "keys.json"
    monkeypatch.setattr(keys, "get_keys_file_path", lambda: str(path))
    cp.clear_pools_for_tests()
    yield path
    cp.clear_pools_for_tests()


def _peek(monkeypatch):
    # The pool does not seed while pytest names a test, and pytest sets the
    # name again after the fixtures run.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    return cp.peek_token("openrouter")


def test_a_placeholder_env_key_is_not_a_credential(seeding, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-placeholder-key")
    assert _peek(monkeypatch) is None
    assert keys.get_api_key_status("openrouter")["has_key"] is False


def test_a_placeholder_env_key_does_not_hide_a_stored_key(seeding, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-placeholder-key")
    seeding.write_text(json.dumps({"openrouter": "sk-or-v1-0123456789"}), encoding="utf-8")
    assert _peek(monkeypatch) == "sk-or-v1-0123456789"


def test_a_placeholder_stored_key_is_not_a_credential(seeding, monkeypatch):
    seeding.write_text(json.dumps({"openrouter": "doctor-bearer-token-1"}), encoding="utf-8")
    assert _peek(monkeypatch) is None


def test_home_refusal_names_no_tool(tmp_path):
    """The three worker tools share this text."""
    home = str(tmp_path / ".pmharness" / "state" / "home")
    for text in (_home_workspace_swarm_error(home), _non_git_workspace_error(home)):
        assert "Marionette Home" in text
        assert "run_swarm" not in text


@pytest.mark.parametrize("stored, shown", [
    ("0", "unlimited"), ("off", "unlimited"), ("", "unlimited"), ("32000", "32000"),
])
def test_settings_show_no_reply_limit_as_unlimited(monkeypatch, stored, shown):
    from harness import server

    monkeypatch.setenv("HARNESS_MAX_TOKENS", stored)
    assert server._get_settings_dict()["maxOutputTokens"] == shown
