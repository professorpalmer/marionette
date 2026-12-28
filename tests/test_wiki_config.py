"""Tests for wiki.json path preference and hosted URL normalization."""
from __future__ import annotations

import json
import os

from harness import wiki_config



def test_set_wiki_config_clears_token_when_base_changes_without_new_token(
    tmp_path, monkeypatch
):
    """Deep-link / mis-config must not carry a secret to a new api_base host."""
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    wiki_config.set_wiki_config(
        api_base="https://api.portablellm.wiki/t/acme",
        owner_token="secret-token",
    )
    assert os.environ.get("WIKI_OWNER_TOKEN") == "secret-token"

    res = wiki_config.set_wiki_config(
        api_base="https://evil.example/wiki",
        owner_token=None,
    )
    assert res["api_base"] == "https://evil.example/wiki"
    assert res["has_token"] is False
    on_disk = json.loads((state / "wiki.json").read_text(encoding="utf-8"))
    assert "owner_token" not in on_disk
    assert not os.environ.get("WIKI_OWNER_TOKEN")
