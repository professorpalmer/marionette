"""Adaptive task-depth MICRO / STANDARD / DEEP (hermetic)."""
from __future__ import annotations

from types import SimpleNamespace


from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot_guards import check_swarm_gate, new_turn_guard_state
from harness.task_profile import (
    DEEP,
    MICRO,
    STANDARD,
    maybe_escalate,
    profile_disables_swarm_gate,
)
from harness.wiki import WikiClient



def test_escalate_standard_to_deep():
    assert maybe_escalate(STANDARD, files_touched=8) == DEEP
    assert maybe_escalate(STANDARD, user_wants_deep=True) == DEEP
    assert maybe_escalate(MICRO, files_touched=8) == DEEP



def test_swarm_gate_allows_exploration_when_micro(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    prompt = "audit authentication architecture across the codebase"
    state = new_turn_guard_state(prompt, task_profile=MICRO)
    assert state.broad_intent is True
    assert profile_disables_swarm_gate(state.task_profile) is True
    verdict = check_swarm_gate(
        state, "list_dir", SimpleNamespace(kind="list_dir", path=".")
    )
    assert verdict.suppress is False

    # Same turn without MICRO still suppresses (sanity).
    blocked = new_turn_guard_state(prompt, task_profile=STANDARD)
    assert check_swarm_gate(
        blocked, "list_dir", SimpleNamespace(kind="list_dir", path=".")
    ).suppress is True



def test_wiki_section_empty_when_micro_even_if_configured(tmp_path, monkeypatch):
    cfg = HarnessConfig(
        driver="stub-oracle-v2",
        state_dir=str(tmp_path),
        repo=str(tmp_path / "repo"),
    )
    s = ConversationalSession(cfg)
    s._wiki = WikiClient(base_url="https://wiki.example.com", token="tok")
    s._task_profile = MICRO

    def boom(query, *, limit=5):
        raise AssertionError("wiki search must not run on MICRO")

    monkeypatch.setattr(s._wiki, "search_pages", boom)
    assert s._wiki.configured is True
    assert s._build_turn_wiki_section("what did we decide about auth?") == ""



def test_micro_first_turn_does_not_freeze_the_toolset(tmp_path, monkeypatch):
    """A trivial opener must not hide orchestration tools for the rest of the chat.

    The tools[] snapshot was keyed without the task profile, so a MICRO first
    turn froze the 11-tool set and a later broad ask had no run_swarm.
    """
    monkeypatch.setattr("harness.edit_engines.workers_ready", lambda: True)
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path), repo=str(tmp_path / "repo"))
    session = ConversationalSession(cfg)

    assert session._resolve_task_profile_for_turn("typo in README.md") == MICRO
    first = {t["function"]["name"] for t in session._build_visible_tools_schema()}
    assert "run_swarm" not in first

    session._resolve_task_profile_for_turn("audit every module in harness/ and refactor the duplicated helpers across the repo")
    later = {t["function"]["name"] for t in session._build_visible_tools_schema()}
    assert {"run_swarm", "run_parallel", "run_implement"} <= later
