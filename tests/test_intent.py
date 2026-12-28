"""Unit tests for the pure intent contract -- no Puppetmaster needed."""
import pytest
from pmharness.intent import (
    validate_intent, parse_intent_text, IntentError, infer_roles,
)



def test_infer_roles_subsystem_goal_gets_focused_team():
    # A goal spanning a whole area (but not a full audit) gets a focused
    # multi-lens team, not a single explorer.
    for goal in (
        "how does the worker system work",
        "understand the queue layer",
        "investigate the swarm dispatch module",
        "walk me through the architecture",
    ):
        roles = infer_roles(goal)
        assert roles == ["explore", "conflict-auditor", "pipeline-mapper"], goal



def test_infer_roles_locator_beats_broad_word():
    # A locator query must stay a single explorer even when it contains a broad
    # word like "find all" -- pinpoint precedes the audit fan-out.
    assert infer_roles("find all callers of send()") == ["explore"]
    assert infer_roles("who calls enqueue_prompt") == ["explore"]
    assert infer_roles("usages of ROLE_LENSES across the codebase") == ["explore"]



def test_is_prewalk_goal_detects_plan_then_implement():
    from pmharness.intent import is_prewalk_goal

    for goal in (
        "prewalk: add a settings toggle",
        "Plan then implement the retry helper",
        "Please plan-then-cheap the auth refactor",
        "plan and implement the logging cleanup",
        "quality plan then cheap implement of the parser",
    ):
        assert is_prewalk_goal(goal), goal



@pytest.mark.parametrize(
    "raw",
    [
        pytest.param({"action": "run_prewalk"}, id="prewalk_no_goal"),
        pytest.param({"action": "run_swarm"}, id="swarm_no_goal"),
        pytest.param({"action": "explode"}, id="bad_action"),
        pytest.param({"action": "run_swarm", "goal": "x", "worker_mode": "rocket"}, id="bad_worker_mode"),
        pytest.param({"action": "run_swarm", "goal": "x", "roles": ["nope"]}, id="unknown_role"),
    ],
)
def test_invalid_intent_raises(raw):
    with pytest.raises(IntentError):
        validate_intent(raw)



def test_parse_fenced_json():
    txt = "Here you go:\n```json\n{\"action\": \"answer\"}\n```\nDone."
    assert parse_intent_text(txt)["action"] == "answer"
