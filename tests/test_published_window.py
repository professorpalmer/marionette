"""A model's window comes from its own provider, not from a guess.

Kimi K3.2 Flash on OpenCode Go takes 1M tokens. OpenRouter did not have it, so
the old family guess (200K) became its window and chats were compacted early.
"""
from __future__ import annotations

import json

import pytest

import harness.model_fetch as mf
import harness.models_dev as md
import pmharness.registry as reg


@pytest.fixture(autouse=True)
def caches(monkeypatch, tmp_path):
    monkeypatch.setattr(mf, "_cache_path", lambda: str(tmp_path / "lists.json"))
    monkeypatch.setattr(mf, "_RECORD_MEM", {})
    monkeypatch.setattr(mf, "_WINDOW_ROWS", {"mark": None, "rows": {}})
    monkeypatch.setattr(md, "_MEM", {})
    monkeypatch.setattr(md, "_read_disk", lambda: {})
    monkeypatch.setattr(reg, "_live_windows", lambda: {})
    return tmp_path / "lists.json"


def _write(path, provider, rows):
    path.write_text(json.dumps({provider: {"fetched_at": 1, "models": rows}}), encoding="utf-8")


def test_the_own_list_of_the_provider_wins(caches, monkeypatch):
    monkeypatch.setattr(reg, "_live_windows", lambda: {"moonshotai/kimi-k3.2-flash": 131072})
    _write(caches, "opencode-go", [{"id": "kimi-k3.2-flash", "limit": {"context": 1048576}}])
    assert reg.context_window("opencode-go:kimi-k3.2-flash") == 1048576


def test_a_changed_list_is_read_again(caches):
    _write(caches, "opencode-go", [{"id": "new-model", "context_length": 300000}])
    assert reg.context_window("opencode-go:new-model") == 300000
    _write(caches, "opencode-go", [{"id": "new-model", "context_length": 1500000}])
    assert reg.context_window("opencode-go:new-model") == 1500000


def test_models_dev_answers_for_a_list_without_windows(caches, monkeypatch):
    monkeypatch.setattr(md, "_MEM", {"openai": {"models": {"gpt-6.2-sol-healthcare": {"limit": {"context": 1050000}}}}})
    _write(caches, "openai", ["gpt-6.2-sol-healthcare"])
    assert reg.context_window("openai:gpt-6.2-sol-healthcare") == 1050000


def test_the_chatgpt_plan_window_is_not_the_api_window(monkeypatch):
    monkeypatch.setattr(reg, "_live_windows", lambda: {"openai/gpt-6.1-sol": 1050000})
    monkeypatch.setattr(md, "_MEM", {"openai": {"models": {"gpt-6.1-sol": {"limit": {"context": 1050000}}}}})
    assert reg.context_window("openai-codex:gpt-6.1-sol") == 872000
    monkeypatch.setattr(mf, "_get", lambda *_a: {"models": [
        {"slug": "gpt-6.1-sol", "context_window": 500000, "max_context_window": 872000},
        {"slug": "gpt-old", "context_window": 272000, "max_context_window": "n/a"},
    ]})
    assert mf._fetch_codex_oauth_records("tok") == [
        {"id": "gpt-6.1-sol", "context_length": 872000}, {"id": "gpt-old", "context_length": 272000},
    ]


@pytest.mark.parametrize("bad", [0, -5, True, "1048576", None, {}])
def test_a_window_that_is_no_number_is_no_window(caches, bad):
    _write(caches, "opencode-go", [{"id": "odd", "context_length": bad, "limit": {"context": bad}}, None, 7])
    assert mf.published_window("opencode-go", "odd") == 0


def test_offline_the_family_table_knows_the_new_models():
    assert reg.context_window("opencode-go:kimi-k3.2-flash") == 1048576
    assert reg.context_window("opencode-go:qwen3.8-max") == 1000000
    assert reg.context_window("anthropic:claude-opus-4-5-20251101") == 200000
    assert reg.context_window("anthropic:claude-opus-5-5") == 1000000


def test_no_provider_and_a_broken_cache_do_not_raise(caches):
    caches.write_text("[1, 2", encoding="utf-8")
    assert mf.published_window("", "x") == 0
    assert mf.published_window("opencode-go", "x") == 0


def test_a_price_that_varies_is_no_price():
    row = lambda p, c: mf._normalize_openrouter_record({"id": "openrouter/auto", "pricing": {"prompt": p, "completion": c}}, source="live")
    assert "pricing" not in row("-1", "-1")
    assert "pricing" not in row("0.1", "nan")
    assert row("0", "0")["pricing"] == {"prompt": 0.0, "completion": 0.0}
    assert row("0.000001", "0.000002")["pricing"] == {"prompt": 1.0, "completion": 2.0}


@pytest.mark.parametrize("name", ["openai", "gemini", "anthropic", "openrouter"])
def test_an_empty_list_of_a_provider_gives_its_reason(monkeypatch, name):
    from types import SimpleNamespace
    monkeypatch.setattr(mf, "_get", lambda *_a: {"data": []})
    monkeypatch.setattr(mf, "_LAST_ERROR", {})
    assert mf._fetch_provider_models(SimpleNamespace(name=name, base_url="https://x.test/v1"), "k") == []
    assert "empty" in mf._LAST_ERROR[name]


def test_a_provider_with_no_list_is_no_fault(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(mf, "_LAST_ERROR", {})
    assert mf._fetch_provider_models(SimpleNamespace(name="somewhere", api_mode="", base_url=""), "k") == []
    assert mf._LAST_ERROR == {}


def test_the_gemini_list_has_every_page_and_the_window(monkeypatch):
    pages = {
        "": {"models": [{"name": "models/gemini-a", "inputTokenLimit": 1048576}], "nextPageToken": "p 2"},
        "p+2": {"models": [{"name": "models/gemini-b"}, {}]},
    }
    monkeypatch.setattr(mf, "_get", lambda url, _h: pages[url.partition("pageToken=")[2]])
    assert mf._fetch_gemini_records("k") == [{"id": "gemini-a", "context_length": 1048576}, {"id": "gemini-b"}]
