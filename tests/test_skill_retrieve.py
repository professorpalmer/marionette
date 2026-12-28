from __future__ import annotations

"""Skill catalog stays in the frozen prefix; bodies arrive only on retrieve."""

import tempfile
from types import SimpleNamespace


from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.prompt_cache_scope import (
    clear_stable_prefixes,
    find_stable_prefix,
    prompt_cache_scope,
    register_stable_prefix,
)
from harness.skill_retrieve import (
    select_skill_bodies,
)


def _skill(name, description, body, slug=None):
    return SimpleNamespace(
        name=name,
        description=description,
        body=body,
        slug=slug or name,
    )


def _session_with_skills(monkeypatch, tmp_path, skills):
    class _Store:
        def list(self, state=None):
            return list(skills) if state == "active" else []

    monkeypatch.setattr(
        "harness.conversation.SkillStore", lambda *_a, **_k: _Store(),
    )
    monkeypatch.setattr(
        "harness.plugin_registry.list_enabled_plugin_skills",
        lambda: [],
    )
    class _Empty:
        def list(self, state=None):
            return []

        def render_block(self, workspace=""):
            return ""

    monkeypatch.setattr("harness.conversation.RuleStore", lambda *_a, **_k: _Empty())
    monkeypatch.setattr("harness.conversation.MemoryStore", lambda *_a, **_k: _Empty())
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    cfg.repo = str(tmp_path)
    session = ConversationalSession(cfg)
    monkeypatch.setattr(session, "_build_turn_cg_section", lambda _msg: "")
    monkeypatch.setattr(session, "_build_turn_wiki_section", lambda _msg: "")
    monkeypatch.setattr(session, "_build_turn_vault_section", lambda _msg: "")
    return session



def test_select_zero_overlap_is_empty():
    skill = _skill(
        "audit-the-router",
        "How to audit routing decisions.",
        "Start from harness/router.py and follow the receipt.",
    )
    assert select_skill_bodies("unrelated zebra pineapple", [skill]) == []
    assert select_skill_bodies("", [skill]) == []
    assert select_skill_bodies("audit routing", []) == []



def test_prefix_unchanged_across_two_queries_with_different_hits(
    monkeypatch, tmp_path,
):
    router_body = "ROUTER_BODY_UNIQUE Start from harness/router.py."
    wiki_body = "WIKI_BODY_UNIQUE Ground wiki pages before claiming."
    router = _skill(
        "audit-the-router",
        "How to audit routing decisions.",
        router_body,
    )
    wiki = _skill(
        "wiki-grounding",
        "How to ground wiki pages.",
        wiki_body,
    )
    session = _session_with_skills(monkeypatch, tmp_path, [router, wiki])
    base = session._history[0]["content"]
    frozen = session._ensure_frozen_system_prompt(base)
    prefix = session._history[0]["content"]
    assert prefix == frozen
    assert router_body not in prefix
    assert wiki_body not in prefix

    session.conversation_key = "lineage-ROOT-skills"
    clear_stable_prefixes()
    register_stable_prefix("system_v1", prefix)
    key_before = session._prompt_cache_conversation_key()
    scope_before = prompt_cache_scope(key_before)
    assert find_stable_prefix(session._history[0]["content"]) == "system_v1"

    first = session._append_turn_context_trailer("hello", "please audit routing")
    second = session._append_turn_context_trailer("hello", "please ground wiki pages")

    assert router_body in first
    assert wiki_body not in first
    assert wiki_body in second
    assert router_body not in second
    assert session._history[0]["content"] == prefix
    assert session._frozen_system_prompt == frozen
    assert find_stable_prefix(session._history[0]["content"]) == "system_v1"
    key_after = session._prompt_cache_conversation_key()
    assert key_after == key_before
    assert prompt_cache_scope(key_after) == scope_before
    clear_stable_prefixes()
