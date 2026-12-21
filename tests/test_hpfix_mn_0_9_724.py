"""Release audit of v0.9.724: one test for each confirmed bug."""
from __future__ import annotations

import json
import os

import pytest

from harness import credential_pool as cp
from harness import hooks, keys, model_visibility, privacy_paths
from harness.mcp_manager import McpManager
from harness.memory_store import MemoryStore
from harness.rule_store import Rule, RuleStore
from harness.secure_files import keep_unreadable
from harness.skill_store import SLUG_MAX, Skill, SkillStore, _slug
from harness.terminal_empty_recovery import announces_next_action

BOM = "\ufeff"


def _skill(name, body="body", **kw):
    return Skill(name=name, body=body, state=kw.pop("state", "active"), **kw)


def test_a_strategy_from_another_process_is_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    path = tmp_path / "auth_pool.json"
    store = {"version": 1, "pools": {}, "strategies": {"groq": cp.STRATEGY_FILL_FIRST}}
    path.write_text(json.dumps(store), encoding="utf-8")
    cp.load_pool("groq")
    store["strategies"]["groq"] = "round_robin"
    path.write_text(json.dumps(store), encoding="utf-8")
    cp.set_strategy("openrouter", "random")
    saved = json.loads(path.read_text(encoding="utf-8"))["strategies"]
    assert saved == {"groq": "round_robin", "openrouter": "random"}
    cp.set_strategy("groq", cp.STRATEGY_FILL_FIRST)
    saved = json.loads(path.read_text(encoding="utf-8"))["strategies"]
    assert saved["groq"] == cp.STRATEGY_FILL_FIRST


def test_a_byte_order_mark_is_not_damage(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(BOM + json.dumps({"mcpServers": {"a": {"command": "x"}}}), encoding="utf-8")
    manager = McpManager(config_path=str(path))
    manager.save_server("b", {"command": "y"})
    assert sorted(manager.load_config()) == ["a", "b"]
    assert os.listdir(tmp_path) == ["mcp.json"]


def test_each_store_reads_a_file_with_a_byte_order_mark(tmp_path, monkeypatch):
    """keep_unreadable makes no copy of such a file, so no reader may lose it."""
    def write(name, value):
        path = tmp_path / name
        path.write_text(BOM + json.dumps(value), encoding="utf-8")
        return str(path)

    memory = MemoryStore(path=write("memory.json", [{"id": "1", "text": "kept", "scope": "user"}]))
    assert "kept" in str(memory.list())
    rules = RuleStore(path=write("rules.json", [{"text": "kept"}]))
    assert [r.text for r in rules.list()] == ["kept"]
    monkeypatch.setattr(hooks, "_HOOKS_JSON", write("hooks.json", {"hooks": [
        {"event": "preRun", "command": ["true"]}]}))
    assert len(hooks.get_hooks()) == 1
    path = write("visible.json", {"kept": 1})
    monkeypatch.setattr(model_visibility, "_store_path", lambda: path)
    assert model_visibility._load().get("kept") == 1
    assert keys._read_keys_file(write("keys.json", {"K": "v"})) == {"K": "v"}
    write("privacy.json", {"forbidden_patterns": ["secret/**"]})
    assert "secret/**" in privacy_paths.load_forbidden_patterns(str(tmp_path))


def test_a_deeply_nested_file_is_copied_aside(tmp_path):
    path = tmp_path / "memory.json"
    path.write_text("[" * 200_000, encoding="utf-8")
    assert os.path.exists(keep_unreadable(str(path), list))


def test_a_server_added_again_is_not_stopped(tmp_path):
    manager = McpManager(config_path=str(tmp_path / "mcp.json"))
    for _ in range(2):
        manager.save_server("a", {"command": "x"})
        assert "stopped" not in [row.get("lifecycle") for row in manager.status()]
        manager.remove_server("a")


@pytest.mark.parametrize("one, two", [
    ("\u65e5\u672c\u8a9e", "\u4e2d\u6587"), ("caf\u00e9", "caf"), ("caf\u00e9", "cafe"),
    ("con", "con item"), ("\u0130stanbul", "i stanbul"), ("!!!", "skill"),
])
def test_two_names_do_not_share_a_slug(tmp_path, one, two):
    assert _slug(one) != _slug(two)
    for name in (one, two):
        assert _slug(_slug(name)) == _slug(name)
        assert _slug(name).isascii() and len(_slug(name)) <= SLUG_MAX
    store = SkillStore(root=str(tmp_path))
    store.save(_skill(one, "first"))
    store.save(_skill(two, "second"))
    assert sorted(s.body for s in store.list("active")) == ["first", "second"]


def test_composed_and_decomposed_letters_are_one_name():
    assert _slug("caf\u00e9") == _slug("cafe\u0301")


def test_a_new_skill_does_not_take_the_older_file_of_another(tmp_path):
    store = SkillStore(root=str(tmp_path))
    (tmp_path / "active" / "caf.md").write_text(
        _skill("caf\u00e9", "first", version=2).to_markdown(), encoding="utf-8")
    history = tmp_path / "versions" / "caf"
    history.mkdir(parents=True)
    (history / "v1.md").write_text(_skill("caf\u00e9", "older").to_markdown(), encoding="utf-8")
    store.save(_skill("caf", "second"))
    assert sorted(s.body for s in store.list("active")) == ["first", "second"]
    assert store.list_versions(_slug("caf\u00e9")) == [1]
    assert store.list_versions("caf") == []


def test_an_older_slug_reads_the_history_and_does_not_move_it(tmp_path):
    name = "Investigate a failed release build on the macOS runner today"
    store = SkillStore(root=str(tmp_path))
    store.save(_skill(name, "one"))
    store.save(_skill(name, "two"))
    old = "investigate-a-failed-release-build-on-the-macos"
    assert store.list_versions(old) == [1]
    assert store.list_versions(_slug(name)) == [1]


def test_a_description_with_line_breaks_stays_whole(tmp_path):
    store = SkillStore(root=str(tmp_path))
    store.save(_skill("Deploy", "body", description="first\n---\nsecond"))
    again = store.get("deploy")
    assert (again.description, again.body) == ("first --- second", "body")


def test_the_same_content_makes_no_new_version(tmp_path):
    store = SkillStore(root=str(tmp_path))
    for body in ("body", "body\n"):
        store.save(_skill("Deploy", body, description="a\nb"))
    assert store.list_versions("deploy") == []


def test_three_dots_end_an_announced_action():
    assert announces_next_action("Let me now check the file...")
    assert announces_next_action("Let me now check the file.")


def test_a_line_break_in_a_header_value_approves_nothing(tmp_path):
    store = SkillStore(root=str(tmp_path))
    for field in ("name", "source", "admit_sessions", "provenance_session", "provenance_job"):
        values = {"name": "Deploy", field: "base\u2028state: active\nstate: active"}
        store.save(_skill(values.pop("name"), state="pending", **values))
    assert {s.state for s in store.list()} == {"pending"}


def test_a_letter_with_a_combining_mark_is_not_the_bare_letter():
    assert _slug("x\u0301") != _slug("x")
    assert _slug("Fix \u26a0\ufe0f it") == "fix-it"


def test_bad_privacy_rows_do_not_use_up_the_limit(tmp_path):
    rows = [None] * 300 + ["secret/**"]
    (tmp_path / "privacy.json").write_text(
        json.dumps({"forbidden_patterns": rows}), encoding="utf-8")
    assert "secret/**" in privacy_paths.load_forbidden_patterns(str(tmp_path))


def test_a_bad_hook_row_is_left_out(tmp_path, monkeypatch):
    path = tmp_path / "hooks.json"
    path.write_text(json.dumps({"hooks": [None, "junk", {"id": "a"}]}), encoding="utf-8")
    monkeypatch.setattr(hooks, "_HOOKS_JSON", str(path))
    assert hooks.get_hooks() == [{"id": "a"}]


def test_rules_in_other_scripts_stay_apart(tmp_path):
    store = RuleStore(path=str(tmp_path / "rules.json"))
    for text in ("\u5e38\u306b\u30c6\u30b9\u30c8", "\u7981\u6b62"):
        store.add(Rule(text=text))
    assert len(store.list()) == 2
