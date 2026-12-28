from __future__ import annotations

from types import SimpleNamespace

from harness.jev.judge import (
    Judgment,
    clear_cache,
    judge_turn,
    suggestion_block,
)
from harness.task_profile import DEEP, classify_task_profile



def test_judge_does_not_network_without_opt_in(monkeypatch):
    clear_cache()
    monkeypatch.delenv("HARNESS_JEV", raising=False)
    monkeypatch.setattr("harness.jev.client.resolve_openrouter_key", lambda: "sk-test")

    def boom(_state, _questions):
        raise AssertionError("Decisions must not run unless HARNESS_JEV is on")

    monkeypatch.setattr("harness.jev.client.decide", boom)
    judged = judge_turn(
        "audit the router please",
        [SimpleNamespace(name="x", description="audit routing", body="x")],
    )
    assert judged.skill is None
    assert judged.depth == ""


def test_suggestion_block_names_skill_and_lane():
    text = suggestion_block(
        Judgment(skill="how-the-system", lane="skill", playbook="investigation", depth="DEEP")
    )
    assert "how-the-system" in text
    assert "lane skill" in text
    assert "playbook investigation" in text
    assert suggestion_block(None) == ""
    assert suggestion_block(Judgment()) == ""



def test_classify_jev_deep_wins_without_regex():
    judged = Judgment(depth="DEEP")
    assert classify_task_profile("how does compaction work in this repo", judgment=judged) == DEEP
