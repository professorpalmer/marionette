"""Third audit: the memory, the rules and the snippets of a wiki search."""
from __future__ import annotations

import json

import pytest

from harness.memory_store import MemoryStore
from harness.rule_store import Rule, RuleStore
from harness.wiki import WikiClient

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


@pytest.mark.parametrize("entry_id", ["", None])
def test_an_empty_id_removes_no_memory(memory, entry_id):
    assert memory.remove(entry_id) is False
    assert [e.text for e in memory.list()] == ["a", "b", "c"]
    assert memory.remove("c1") is True
    assert [e.text for e in memory.list()] == ["a", "b"]


@pytest.mark.parametrize("entry_id", ["", None])
def test_an_empty_id_changes_no_memory(memory, entry_id):
    assert memory.update(entry_id, "new") is False
    assert [e.text for e in memory.list()] == ["a", "b", "c"]


def test_half_of_a_pair_in_a_changed_memory_is_replaced(memory):
    assert memory.update("c1", f"x {HALF}") is True
    assert memory.list()[2].text == "x �"


def test_half_of_a_pair_in_a_new_memory_is_replaced(memory):
    entry = memory.add(f"x {HALF}")
    assert entry.text == "x �"
    assert memory.add(f"x {HALF}").id == entry.id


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


def test_the_same_rule_in_another_form_still_replaces(rules):
    rules.add(Rule(text="Always run the tests"))
    rules.add(Rule(text="always  run the tests."))
    assert [(r.text, r.slug) for r in rules.list()] == [("always  run the tests.", "always-run-the-tests")]


@pytest.mark.parametrize("text", [
    "常にテスト", "всегда тест", "Go"])
def test_the_same_text_is_a_similar_rule(rules, text):
    rules.add(Rule(text=text))
    assert rules.exists_similar(text) == rules.list()[0].slug


@pytest.mark.parametrize("one, two", [
    ("Use Go", "Use C"),
    ("always use C++", "always use C#"),
    ("Use 常に", "Use 禁止"),
    ("Always use C for new code", "Always use Go for new code"),
    ("Always use C++ for new code", "Always use C for new code"),
    ("Never commit to main", "Never push to main"),
    ("Use tabs in the UI", "Use spaces in the UI"),
])
def test_rules_that_differ_in_a_short_word_are_not_similar(rules, one, two):
    rules.add(Rule(text=one))
    assert rules.exists_similar(two) is None


@pytest.mark.parametrize("one, two", [
    ("Run the unit-tests with `pytest`.", "run the unit tests with pytest"),
    ("Always run tests", "**Always** run tests"),
    ("Don't use emojis", "Don’t use emojis"),
    ("Use a venv", "Use the venv"),
    ("Never commit to main", "Never commit on main"),
    ("Do it", "do  it"),
    ("Run tests in CI before a merge", "Run the tests before a merge"),
    ("Use snake_case names", "use snake case names"),
    ("Never edit src/app.py by hand", "never edit `src/app.py` by hand"),
])
def test_the_same_rule_in_other_words_is_similar(rules, one, two):
    rules.add(Rule(text=one))
    assert rules.exists_similar(two) == rules.list()[0].slug


class _Response:
    status = 200

    def __init__(self, data):
        self.data = data

    def read(self):
        return json.dumps(self.data).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.mark.parametrize("hit", [
    {"snippet": " \n", "excerpt": " real "},
    {"snippet": None, "excerpt": " ", "description": "real"},
    {"description": "\t", "body": "real"},
])
def test_a_blank_snippet_does_not_hide_the_next_field(monkeypatch, hit):
    def urlopen(req, timeout=0):
        if "/wiki/search" not in req.full_url:
            raise OSError("no route")
        return _Response({"results": [{"title": "T", "slug": "t", **hit}]})

    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", urlopen)
    client = WikiClient(base_url="https://a.example.com", token="secret")
    assert client.query("why").splitlines()[-1] == "- T (t): real"
    assert client.search_pages("why")[0]["snippet"] == "real"
