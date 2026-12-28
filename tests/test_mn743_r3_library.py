"""Third audit: the memory, the rules and the snippets of a wiki search."""
from __future__ import annotations

import json

import pytest

from harness.memory_store import MemoryStore
from harness.rule_store import Rule, RuleStore

HALF = "\ud800"


@pytest.fixture
def memory(tmp_path):
    path = tmp_path / "memory.json"
    path.write_text(json.dumps([
        {"text": "a", "id": ""}, {"text": "b"}, {"text": "c", "id": "c1"}]), encoding="utf-8")
    return MemoryStore(str(path))


@pytest.fixture
def rules(tmp_path):
    return RuleStore(str(tmp_path / "rules.json"))



@pytest.mark.parametrize("one, two", [
    ("always use C++", "always use C#"),
    ("always use C", "always use C++"),
    ("keep lines < 80", "keep lines > 80"),
    ("always use C++ → fast", "always use C# → fast"),
    ("word " * 20 + "C++", "word " * 20 + "C#"),
])
def test_rules_that_differ_in_a_symbol_stay_apart(rules, one, two):
    rules.add(Rule(text=one, state="active"))
    rules.add(Rule(text=two, state="active"))
    assert [r.text for r in rules.list()] == [one, two]
    first, second = rules.list()
    assert rules.set_state(second.slug, "archived")
    assert [r.text for r in rules.list("active")] == [one]
    assert rules.update(first.slug, text="other").text == "other"
    assert rules.remove(second.slug)
    assert [r.text for r in rules.list()] == ["other"]
