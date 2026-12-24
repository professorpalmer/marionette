"""Tests for harness/pilot_guards.py — loop breaker, swarm gate, delegate gate, budget."""
from __future__ import annotations

from dataclasses import dataclass, field

from types import SimpleNamespace

import pytest

from harness.pilot_guards import (
    BROAD_SWARM_ROLES,
    DELEGATE_THRESHOLD,
    EDIT_FIRST_READ_ALLOWANCE_DEFAULT,
    IterationBudget,
    LOOP_REPEAT_CAP,
    POST_IMPLEMENT_DIAGNOSIS_ALLOWANCE_DEFAULT,
    POST_IMPLEMENT_TOOL_ALLOWANCE_DEFAULT,
    SWARM_GATE_FULL_REDIRECT_CAP,
    SWARM_GATE_READ_ALLOWANCE,
    TINY_WORKSPACE_TOOL_BUDGET_DEFAULT,
    TURN_TOOL_BUDGET_DEFAULT,
    TurnGuardState,
    apply_session_pending_swarm_mandate,
    check_backend_restart,
    check_chrome_file_smoke,
    check_cli_redirect,
    check_delegate_gate,
    check_edit_first,
    check_implement_exhausted,
    check_implement_unverified_retry,
    check_iteration_budget,
    check_loop_guard,
    check_pilot_guards,
    check_swarm_gate,
    clamp_post_implement_iteration_budget,
    clear_session_pending_swarm_mandate,
    cli_redirect_enabled,
    delegate_gate_enabled,
    guards_active,
    is_backend_restart_command,
    is_broad_intent_user_message,
    is_explicit_swarm_user_message,
    is_exploration_command,
    is_headless_chrome_file_smoke_command,
    is_local_handoff_command,
    is_native_exploration,
    is_puppetmaster_cli_command,
    is_swarm_continuation_user_message,
    is_swarm_gate_blocked_exploration,
    is_tiny_workspace,
    iteration_budget_enabled,
    implement_acceptance_of,
    job_result_shows_implement_success,
    job_result_shows_implement_unverified_land,
    loop_guard_enabled,
    mid_turn_restart_blocked,
    new_turn_guard_state,
    normalize_action_args,
    note_implement_exhausted_from_provenance,
    note_implement_success_from_job_result,
    note_kernel_recovery,
    note_kernel_recovery_from_result,
    result_shows_kernel_failure,
    parse_puppetmaster_cli_launch,
    post_implement_tool_allowance,
    puppetmaster_cli_native_mapping,
    record_action_execution,
    record_native_workspace_mutation,
    record_run_command_completion,
    session_pending_swarm_active,
    session_pending_swarm_goal,
    swarm_gate_enabled,
    take_unverified_land_user_notice,
    UNVERIFIED_LAND_NOTICE_REASON,
    tiny_workspace_tool_budget,
    turn_tool_budget_cap,
    translate_puppetmaster_cli_action,
    user_requests_browser_qa,
    workspace_source_stats,
)


@dataclass
class _Act:
    kind: str = ""
    path: str = ""
    content: str = ""
    command: str = ""
    query: str = ""
    goal: str = ""
    model: str = ""
    adapter: str = ""
    mode: str = ""
    goals: list = field(default_factory=list)
    roles: list = field(default_factory=list)
    arguments: dict = field(default_factory=dict)
    start_line: int | None = None
    limit: int | None = None


@pytest.mark.parametrize(
    "message",
    [
        "Give me an audit of this directory",
        "Please review the codebase for security issues",
        "Look through the repo and find problems",
        "Find all places we handle auth",
        "Map the pipeline architecture",
        "What could break if we ship this?",
        "Do a sweep of error handling",
        "Draft a refactor plan for the harness",
        "Improve quality across the project",
        "Find out why the browser fails on Windows",
        "Figure out the auth timeout",
        "Dig into the session lifecycle",
        "Trace the request path through the harness",
        "Investigate the flaky browser integration",
        "How does inherit=True affect subprocess behaviour?",
        "Processes are impacting each other via subprocess inherit",
        "Compare Windows vs Mac browser launch",
        (
            "marionette still having the issue with the browser not working on "
            "windows. doesn't have this issue on Mac... Find out for me"
        ),
    ],
)
def test_broad_intent_classification_positives(message):
    assert is_broad_intent_user_message(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "hi",
        "thanks!",
        "Where is PilotAction defined?",
        "What calls normalize_action_args?",
        "How does check_loop_guard work?",
        "Show me the function parse_turn_budget",
        "Find the class TurnGuardState",
    ],
)
def test_broad_intent_classification_negatives(message):
    assert is_broad_intent_user_message(message) is False


def test_subprocess_mention_does_not_require_a_swarm():
    from harness.pilot_guards import swarm_policy_for_message

    message = "No? I added all of this between .499 > .500"
    assert swarm_policy_for_message(message) == "solo"
    message += "\n# On Windows, default every subprocess to a hidden console"
    assert swarm_policy_for_message(message) == "solo"


@pytest.mark.parametrize("message", [
    "Audit subprocess launches",
    "Inspect subprocess handling",
    "Inspect the default subprocess flags",
    "Inspect subprocess launches across the repo",
    "Find all subprocess calls",
    "Investigate hidden console failures",
])
def test_explicit_process_inspection_still_requires_a_swarm(message):
    from harness.pilot_guards import swarm_policy_for_message

    assert swarm_policy_for_message(message) == "broad"


@pytest.mark.parametrize("message", [
    "So? What was the verdict?",
    "Summarize the audit results.",
    "What were the review findings?",
])
def test_recap_policy_reuses_results_without_mandatory_search(message):
    from harness.pilot_guards import swarm_policy_for_message, swarm_policy_turn_note

    assert swarm_policy_for_message(message) == "solo"
    assert not new_turn_guard_state(message).broad_intent
    note = swarm_policy_turn_note(message)
    assert "existing conversation" in note
    assert "search_codegraph" not in note
    assert "search_files" not in note
    assert "Open with run_swarm" not in note


@pytest.mark.parametrize(
    "message",
    [
        "yeah, puppetmaster swarm glm 5.3 multi-workers via openrouter",
        "run_swarm on token streaming",
        "spin up a swarm for the discord cards",
        "launch a swarm via OpenRouter",
        "multi-worker fan-out on the backend",
        "hey do a swarm",
        "use deepseek v4 pro opencode go workers",
        "use kimi k2 workers",
        "use glm 5.3 via openrouter workers",
        "run an agentic swarm",
        "use puppetmaster agentic for this",
        "please swarm the repo",
        "spin up agentic workers",
    ],
)
def test_explicit_swarm_classification_positives(message):
    assert is_explicit_swarm_user_message(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "hi",
        "Where is run_swarm defined?",
        "what is a swarm",
        "open the swarm tracker",
        "don't swarm yet, just read backend.py",
        "use one worker to fix it",
        "use a worker",
        "use the existing workers",
        "use more workers",
        "should we keep using the existing workers",
        "what is an agentic swarm",
        "Find the class TurnGuardState",
    ],
)
def test_explicit_swarm_classification_negatives(message):
    assert is_explicit_swarm_user_message(message) is False


@pytest.mark.parametrize(
    "message",
    [
        "Use local native tools only, no workers or network.",
        "Do not use a swarm for this change.",
        "Implement this without delegation.",
    ],
)
def test_delegation_opt_out_is_not_explicit_swarm(message):
    assert is_explicit_swarm_user_message(message) is False


@pytest.mark.parametrize("message", [
    "Do not use workers for this part, but use a swarm for the audit.",
    "No workers initially, then use a swarm for the audit.",
    "No workers, use a swarm for the audit.",
    "No workers,use a swarm for the audit.",
])
def test_mixed_delegation_contrast_honors_positive_swarm_clause(message):
    assert is_explicit_swarm_user_message(message) is True


@pytest.mark.parametrize("opt_out", [
    "no workers", "no swarms", "no delegation", "do not delegate",
    "do not use a swarm", "native tools only",
])
def test_latest_delegation_opt_out_beats_earlier_request_and_strict_gates(monkeypatch, opt_out):
    from harness.pilot_guards import swarm_policy_turn_note

    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "1")
    message = f"Use a swarm for this audit. Actually, {opt_out}."
    state = new_turn_guard_state(message)
    state.exploration_count = DELEGATE_THRESHOLD + 1
    state.read_file_count = SWARM_GATE_READ_ALLOWANCE + 1
    assert state.explicit_swarm is False
    act = _Act(kind="read_file", path="requirements.md")
    assert check_swarm_gate(state, act.kind, act).suppress is False
    assert check_delegate_gate(state, act.kind, act).suppress is False
    assert "do not dispatch workers" in swarm_policy_turn_note(message).lower()


def test_trial_bonsai_native_only_prompt_does_not_suppress_native_tools(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    prompt = (
        "In trial_bonsai, implement invoices.py exactly according to requirements.md. "
        "First call read_file on trial_bonsai/optional_notes.md once; if absent, "
        "continue with requirements.md. Use local native tools only, no workers or "
        "network. Add focused unittest tests and run them with "
        "/opt/homebrew/bin/python3. Keep changes inside trial_bonsai. Finish with a "
        "concise report of the actual results."
    )
    state = new_turn_guard_state(prompt)
    assert state.explicit_swarm is False
    assert state.broad_intent is False

    actions = [
        ("read_file", _Act(kind="read_file", path="trial_bonsai/optional_notes.md")),
        ("list_dir", _Act(kind="list_dir", path="trial_bonsai")),
        (
            "run_command",
            _Act(
                kind="run_command",
                command="/opt/homebrew/bin/python3 -m unittest discover trial_bonsai",
            ),
        ),
    ]
    for kind, action in actions:
        assert check_swarm_gate(state, kind, action).suppress is False


def test_explicit_swarm_blocks_git_and_scripts_until_run_swarm():
    prompt = "yeah, puppetmaster swarm glm 5.3 multi-workers via openrouter"
    state = new_turn_guard_state(prompt)
    assert state.explicit_swarm is True
    assert state.broad_intent is False

    git = check_swarm_gate(
        state, "run_command", _Act(kind="run_command", command="git status"),
    )
    assert git.suppress is True
    assert git.reason == "swarm_gate"
    assert "run_implement is one worker" in git.message

    script = check_swarm_gate(
        state,
        "run_command",
        _Act(kind="run_command", command="node ./glm53/script.sh --n 10"),
    )
    assert script.suppress is True

    implement = check_swarm_gate(
        state, "run_implement", _Act(kind="run_implement", goal="wire streaming"),
    )
    assert implement.suppress is True
    assert "run_swarm" in implement.message
    assert "run_implement" in implement.message

    swarm = check_swarm_gate(
        state, "run_swarm", _Act(kind="run_swarm", goal="token streaming fan-out"),
    )
    assert swarm.suppress is False

    record_action_execution(
        state, "run_swarm", _Act(kind="run_swarm", goal="token streaming fan-out"),
    )
    after = check_swarm_gate(
        state, "run_command", _Act(kind="run_command", command="git status"),
    )
    assert after.suppress is False


def test_hey_do_a_swarm_blocks_git_until_run_swarm():
    prompt = "hey do a swarm"
    state = new_turn_guard_state(prompt)
    assert state.explicit_swarm is True

    git = check_swarm_gate(
        state, "run_command", _Act(kind="run_command", command="git status"),
    )
    assert git.suppress is True
    assert git.reason == "swarm_gate"

    record_action_execution(
        state, "run_swarm", _Act(kind="run_swarm", goal="broad investigation"),
    )
    after = check_swarm_gate(
        state, "run_command", _Act(kind="run_command", command="git status"),
    )
    assert after.suppress is False


def test_investigate_shaped_turn_swarm_gate_suppresses_exploration(monkeypatch):
    """Cross-platform investigate prompt must trip broad intent + swarm gate."""
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    prompt = (
        "marionette still having the issue with the browser not working on "
        "windows. doesn't have this issue on Mac... Find out for me"
    )
    assert is_broad_intent_user_message(prompt) is True
    state = new_turn_guard_state(prompt)
    assert state.broad_intent is True

    first = check_swarm_gate(state, "list_dir", _Act(kind="list_dir", path="."))
    assert first.suppress is True
    assert first.reason == "swarm_gate"
    assert first.replay is False

    second = check_swarm_gate(
        state, "search_files", _Act(kind="search_files", query="browser")
    )
    assert second.suppress is True
    assert second.reason == "swarm_gate_replay"
    assert second.replay is True


@pytest.mark.parametrize(
    "env, enabled, default, value, flipped",
    [
        pytest.param("HARNESS_SWARM_GATE", swarm_gate_enabled, False, "1", True, id="swarm_gate"),
        pytest.param("HARNESS_LOOP_GUARD", loop_guard_enabled, True, "0", False, id="loop_guard"),
        pytest.param("HARNESS_DELEGATE_GATE", delegate_gate_enabled, False, "1", True, id="delegate_gate"),
    ],
)
def test_guard_env_switch(monkeypatch, env, enabled, default, value, flipped):
    monkeypatch.delenv(env, raising=False)
    assert enabled() is default
    monkeypatch.setenv(env, value)
    assert enabled() is flipped


def test_iteration_budget_cap_from_env(monkeypatch):
    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "10")
    assert turn_tool_budget_cap() == 10
    monkeypatch.delenv("HARNESS_PILOT_TOOL_BUDGET", raising=False)
    monkeypatch.setenv("HARNESS_TURN_BUDGET", "15")
    assert turn_tool_budget_cap() == 15
    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "0")
    assert turn_tool_budget_cap() == 0
    assert iteration_budget_enabled() is False


def test_a_plan_step_does_not_use_the_call_budget(monkeypatch):
    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "2")
    state = TurnGuardState(iteration_budget=IterationBudget(2))
    for n in range(5):
        act = _Act(kind="todo", goal=f"step {n}")
        assert not check_iteration_budget(state, "todo", act).suppress
        record_action_execution(state, "todo", act)
    assert state.iteration_budget.remaining == 2
    for n in range(2):
        act = _Act(kind="read_file", path=f"{n}.md")
        assert not check_iteration_budget(state, "read_file", act).suppress
        record_action_execution(state, "read_file", act)
    # The work budget is spent. The plan can still say so.
    assert check_iteration_budget(state, "read_file", act).suppress
    assert not check_iteration_budget(state, "todo", act).suppress


def test_turn_tool_budget_default_hermetic_after_import_time_zero(monkeypatch):
    """Ambient HARNESS_PILOT_TOOL_BUDGET=0 must not bake into TURN_TOOL_BUDGET_DEFAULT.

    Reload with env=0 (simulating Settings at import), then delenv — default 25
    and an enabled iteration budget must return, matching conftest isolation.
    """
    import importlib

    import harness.pilot_guards as pilot_guards

    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "0")
    importlib.reload(pilot_guards)
    try:
        assert pilot_guards.TURN_TOOL_BUDGET_DEFAULT == 25
        monkeypatch.delenv("HARNESS_PILOT_TOOL_BUDGET", raising=False)
        monkeypatch.delenv("HARNESS_TURN_BUDGET", raising=False)
        assert pilot_guards.turn_tool_budget_cap() == 25
        assert pilot_guards.iteration_budget_enabled() is True
        state = pilot_guards.new_turn_guard_state("do a thing")
        assert state.iteration_budget is not None
        assert state.iteration_budget.cap == 25
    finally:
        monkeypatch.delenv("HARNESS_PILOT_TOOL_BUDGET", raising=False)
        monkeypatch.delenv("HARNESS_TURN_BUDGET", raising=False)
        importlib.reload(pilot_guards)


def test_swarm_gate_suppresses_list_dir_before_dispatch(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Give me an audit of this directory")
    act = _Act(kind="list_dir", path=".")
    verdict = check_swarm_gate(state, "list_dir", act)
    assert verdict.suppress is True
    assert verdict.reason == "swarm_gate"
    assert verdict.replay is False
    assert "run_swarm" in verdict.message
    assert "STOP exploring" in verdict.message
    assert state.swarm_gate_suppress_count == 1
    for role in BROAD_SWARM_ROLES:
        assert role in verdict.message


def test_swarm_gate_subsequent_suppressions_use_short_replay(monkeypatch):
    """After the first full redirect, further exploration is a cheap cached replay."""
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Give me an audit of this directory")
    first = check_swarm_gate(state, "list_dir", _Act(kind="list_dir", path="."))
    assert first.suppress is True
    assert first.reason == "swarm_gate"
    assert first.replay is False
    assert first.message.startswith("(SUPPRESSED")
    assert state.swarm_gate_suppress_count == SWARM_GATE_FULL_REDIRECT_CAP

    second = check_swarm_gate(state, "search_files", _Act(kind="search_files", query="foo"))
    assert second.suppress is True
    assert second.reason == "swarm_gate_replay"
    assert second.replay is True
    assert second.message.startswith("[swarm_gate redirect already issued")
    assert "run_swarm" in second.message
    assert len(second.message) < len(first.message)
    assert state.swarm_gate_suppress_count == SWARM_GATE_FULL_REDIRECT_CAP + 1

    third = check_swarm_gate(
        state, "run_command", _Act(kind="run_command", command="rg TODO")
    )
    assert third.suppress is True
    assert third.reason == "swarm_gate_replay"
    assert third.replay is True
    assert len(third.message) < len(first.message)


def test_swarm_gate_replay_does_not_apply_when_narrow():
    state = new_turn_guard_state("Where is TurnGuardState defined?")
    assert state.broad_intent is False
    first = check_swarm_gate(state, "list_dir", _Act(kind="list_dir", path="."))
    assert first.suppress is False
    assert state.swarm_gate_suppress_count == 0
    second = check_swarm_gate(state, "search_files", _Act(kind="search_files", query="x"))
    assert second.suppress is False
    assert state.swarm_gate_suppress_count == 0


def test_swarm_gate_allows_search_codegraph_on_broad_turn(monkeypatch):
    """search_codegraph stays open even after native exploration is redirected."""
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Give me an audit of this directory")
    assert state.broad_intent is True
    blocked = check_swarm_gate(state, "list_dir", _Act(kind="list_dir", path="."))
    assert blocked.suppress is True
    assert state.swarm_gate_suppress_count == 1

    act = _Act(kind="search_codegraph", query="TurnGuardState")
    assert check_swarm_gate(state, "search_codegraph", act).suppress is False
    assert check_pilot_guards(state, "search_codegraph", act).suppress is False
    # Suppress count must not advance for allowed tools.
    assert state.swarm_gate_suppress_count == 1


def test_swarm_gate_allows_two_reads_then_blocks(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Review the platform for regressions")
    for i in range(SWARM_GATE_READ_ALLOWANCE):
        act = _Act(kind="read_file", path=f"a{i}.py")
        assert check_swarm_gate(state, "read_file", act).suppress is False
        record_action_execution(state, "read_file", act)

    blocked = _Act(kind="read_file", path="extra.py")
    verdict = check_swarm_gate(state, "read_file", blocked)
    assert verdict.suppress is True
    assert verdict.reason == "swarm_gate"
    assert verdict.replay is False

    # Further over-allowance reads reuse the short cached redirect.
    again = check_swarm_gate(state, "read_file", _Act(kind="read_file", path="extra2.py"))
    assert again.suppress is True
    assert again.reason == "swarm_gate_replay"
    assert again.replay is True


def test_swarm_gate_keeps_blocking_sweeps_after_dispatch(monkeypatch):
    """After dispatch, list_dir/search_files/grep stay blocked; read_file unlocks."""
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Audit the harness directory")
    record_action_execution(state, "run_swarm", _Act(kind="run_swarm", goal="map harness"))
    assert state.swarm_dispatched is True

    list_verdict = check_swarm_gate(state, "list_dir", _Act(kind="list_dir", path="."))
    assert list_verdict.suppress is True
    assert list_verdict.reason == "swarm_gate"
    assert "re-dispatch" in list_verdict.message.lower()
    assert "inline exploration" in list_verdict.message.lower()

    search_verdict = check_swarm_gate(
        state, "search_files", _Act(kind="search_files", query="TODO")
    )
    assert search_verdict.suppress is True
    assert search_verdict.reason == "swarm_gate_replay"

    grep_verdict = check_swarm_gate(
        state, "run_command", _Act(kind="run_command", command="rg TODO")
    )
    assert grep_verdict.suppress is True

    read_verdict = check_swarm_gate(
        state, "read_file", _Act(kind="read_file", path="harness/pilot.py")
    )
    assert read_verdict.suppress is False

    cg_verdict = check_swarm_gate(
        state, "search_codegraph", _Act(kind="search_codegraph", query="TurnGuardState")
    )
    assert cg_verdict.suppress is False


def test_swarm_gate_pre_dispatch_message_forbids_inline_substitute(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Give me an audit of this directory")
    verdict = check_swarm_gate(state, "list_dir", _Act(kind="list_dir", path="."))
    assert verdict.suppress is True
    assert "re-dispatch a narrowed swarm" in verdict.message
    assert "native exploration unlocks" not in verdict.message
    assert "list_dir/search_files/grep sweeps stay blocked" in verdict.message


def test_pilot_system_requires_evidence_not_endless_redispatch():
    from harness.pilot import PILOT_SYSTEM

    assert "either narrow the delegated slice or verify it directly" in PILOT_SYSTEM
    assert "A worker status alone is not proof" in PILOT_SYSTEM
    assert "Finish with the user's requested result and a clear verdict" in PILOT_SYSTEM
    assert "TURN POLICY" in PILOT_SYSTEM
    # Old abuse-prone phrasing must not remain as the sole post-swarm guidance.
    assert "use native exploration only to validate specific findings." not in PILOT_SYSTEM


def test_swarm_gate_off_allows_exploration(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "0")
    state = new_turn_guard_state("Give me an audit of this directory")
    verdict = check_swarm_gate(state, "list_dir", _Act(kind="list_dir", path="."))
    assert verdict.suppress is False


def test_swarm_gate_not_active_for_narrow_message():
    state = new_turn_guard_state("Where is TurnGuardState defined?")
    assert state.broad_intent is False
    verdict = check_swarm_gate(state, "list_dir", _Act(kind="list_dir", path="."))
    assert verdict.suppress is False


def test_ace_rce_opinion_is_solo_not_swarm_first():
    from harness.pilot_guards import swarm_policy_for_message, swarm_policy_turn_note
    from harness.task_profile import classify_task_profile

    msg = (
        "so opinion, is our kit really strong breach kit? "
        "do we have ACE/RCE elements? thats super relevant these days with AI products."
    )
    assert is_broad_intent_user_message(msg) is False
    assert is_explicit_swarm_user_message(msg) is False
    assert swarm_policy_for_message(msg) == "solo"
    assert classify_task_profile(msg) == "STANDARD"
    note = swarm_policy_turn_note(msg)
    assert "Do not open with run_swarm" in note
    state = new_turn_guard_state(msg)
    assert state.broad_intent is False
    assert check_swarm_gate(state, "search_files", _Act(kind="search_files", query="ACE|RCE")).suppress is False


def test_generic_agentic_tool_demo_does_not_force_search_tools():
    from harness.pilot_guards import swarm_policy_turn_note

    message = (
        "Can you give me a test run of tool calls and agentic things you would "
        "typically test during agentic workflows?"
    )
    note = swarm_policy_turn_note(message)
    assert "Do not open with run_swarm" in note
    assert "choose tools relevant to the user request" in note.lower()
    assert "search_codegraph" not in note
    assert "search_files" not in note


def test_iteration_budget_blocks_after_cap():
    budget = IterationBudget(cap=3)
    state = TurnGuardState(iteration_budget=budget)
    for _ in range(3):
        assert check_iteration_budget(state, "read_file", _Act()).suppress is False
        record_action_execution(state, "read_file", _Act(kind="read_file", path="x.py"))

    verdict = check_iteration_budget(state, "run_swarm", _Act(kind="run_swarm", goal="go"))
    assert verdict.suppress is True
    assert verdict.reason == "budget"
    assert "budget exhausted" in verdict.message


def test_iteration_budget_consume():
    budget = IterationBudget(cap=2)
    assert budget.consume() is True
    assert budget.used == 1
    assert budget.remaining == 1
    assert budget.consume() is True
    assert budget.consume() is False


def test_per_turn_reset_includes_broad_intent_and_budget():
    turn1 = new_turn_guard_state("Audit the repo")
    record_action_execution(turn1, "list_dir", _Act(kind="list_dir", path="."))
    assert turn1.broad_intent is True

    turn2 = new_turn_guard_state("Where is foo defined?")
    assert turn2.broad_intent is False
    assert turn2.iteration_budget is not None
    assert turn2.iteration_budget.used == 0


def test_check_pilot_guards_swarm_gate_before_delegate(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Give me an audit of this directory")
    verdict = check_pilot_guards(state, "list_dir", _Act(kind="list_dir", path="."))
    assert verdict.suppress is True
    assert verdict.reason == "swarm_gate"


def test_guards_active_reflects_either_switch(monkeypatch):
    monkeypatch.setenv("HARNESS_LOOP_GUARD", "1")
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "1")
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "25")
    monkeypatch.setenv("HARNESS_CLI_REDIRECT", "1")
    assert guards_active() is True
    monkeypatch.setenv("HARNESS_LOOP_GUARD", "0")
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "0")
    monkeypatch.setenv("HARNESS_SWARM_GATE", "0")
    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "0")
    monkeypatch.setenv("HARNESS_CLI_REDIRECT", "0")
    assert guards_active() is False


def test_normalize_near_identical_paths():
    a = _Act(kind="read_file", path="src/Foo.py")
    b = _Act(kind="read_file", path="src\\Foo.py")
    assert normalize_action_args("read_file", a) == normalize_action_args("read_file", b)
    # Two files on Linux: a write or a read of the second one is not a repeat.
    other = _Act(kind="read_file", path="src/foo.py")
    assert normalize_action_args("read_file", a) != normalize_action_args("read_file", other)
    # A slash at the end names the same folder. The root stays the root.
    folder, slash = (normalize_action_args("list_dir", _Act(kind="list_dir", path=p)) for p in ("src", "src/"))
    root, here = (normalize_action_args("list_dir", _Act(kind="list_dir", path=p)) for p in ("/", ""))
    assert folder == slash and root != here


def test_search_tools_activate_is_not_a_repeat_of_search_only():
    """Query-only search_tools must not cache-replay a later activate of the same query."""
    search_only = _Act(kind="search_tools", query="web", arguments={"query": "web"})
    activate = _Act(
        kind="search_tools",
        query="web",
        arguments={"query": "web", "activate": ["web_search", "web_fetch"]},
    )
    assert normalize_action_args("search_tools", search_only) != normalize_action_args(
        "search_tools", activate
    )
    state = new_turn_guard_state()
    record_action_execution(state, "search_tools", search_only)
    from harness.pilot_guards import record_successful_result
    record_successful_result(state, "search_tools", search_only, '{"query":"web","activated":[]}')
    verdict = check_loop_guard(state, "search_tools", activate)
    assert verdict.suppress is False


def test_loop_suppresses_identical_repeat():
    """Without a cached successful result, an identical repeat still hard-suppresses.

    Intentional: loop-guard replay only fires when a prior SUCCESSFUL result was
    recorded for the same (kind, args); otherwise the old SUPPRESSED path remains.
    """
    state = new_turn_guard_state()
    act = _Act(kind="read_file", path="main.py")

    assert check_loop_guard(state, "read_file", act).suppress is False
    record_action_execution(state, "read_file", act)

    verdict = check_loop_guard(state, "read_file", act)
    assert verdict.suppress is True
    assert verdict.reason == "loop"
    assert "SUPPRESSED" in verdict.message
    assert "run_swarm" in verdict.message


def test_loop_guard_never_replays_or_suppresses_wait():
    """Identical wait must always re-execute; never cache-replay or suppress."""
    from harness.pilot_guards import record_successful_result

    state = new_turn_guard_state()
    act = _Act(kind="wait", arguments={"seconds": 30, "job_id": "job_abc"})
    record_action_execution(state, "wait", act)
    record_successful_result(state, "wait", act, "waited 30s; job still running")

    verdict = check_loop_guard(state, "wait", act)
    assert verdict.suppress is False
    assert verdict.replay is False
    assert verdict.reason != "loop_replay"


def test_loop_replays_identical_successful_call():
    """Second identical successful call returns cached content, not SUPPRESSED."""
    from harness.pilot_guards import record_successful_result

    state = new_turn_guard_state()
    act = _Act(kind="read_file", path="main.py")
    record_action_execution(state, "read_file", act)
    record_successful_result(state, "read_file", act, "(read_file main.py returned)\nhello")

    verdict = check_loop_guard(state, "read_file", act)
    assert verdict.suppress is True
    assert verdict.replay is True
    assert verdict.reason == "loop_replay"
    assert "[cached repeat of identical call" in verdict.message
    assert "hello" in verdict.message
    assert "SUPPRESSED" not in verdict.message


def test_run_command_repeat_stays_blocked_until_execution_context_changes():
    state = TurnGuardState(iteration_budget=IterationBudget(cap=2))
    command = _Act(kind="run_command", command="python -m pytest focused_test.py")

    record_action_execution(state, "run_command", command)
    record_run_command_completion(state, command)
    assert check_loop_guard(state, "run_command", command).reason == "loop"

    record_native_workspace_mutation(state)
    assert check_loop_guard(state, "run_command", command).suppress is False
    record_action_execution(state, "run_command", command)
    assert state.iteration_budget.used == 2
    assert check_iteration_budget(state, "run_command", command).suppress is True


def test_run_command_success_cache_is_fresh_only_in_current_execution_context():
    from harness.pilot_guards import record_successful_result

    state = new_turn_guard_state()
    command = _Act(kind="run_command", command="python verify.py")
    record_action_execution(state, "run_command", command)
    record_run_command_completion(state, command)
    record_successful_result(state, "run_command", command, "old output")

    cached = check_loop_guard(state, "run_command", command)
    assert cached.replay is True

    record_native_workspace_mutation(state)
    assert check_loop_guard(state, "run_command", command).suppress is False

    record_action_execution(state, "run_command", command)
    record_run_command_completion(state, command)
    record_successful_result(state, "run_command", command, "fresh output")
    fresh = check_loop_guard(state, "run_command", command)
    assert fresh.replay is True
    assert "fresh output" in fresh.message


def test_different_completed_command_invalidates_prior_command():
    state = new_turn_guard_state()
    first = _Act(kind="run_command", command="python first.py")
    different = _Act(kind="run_command", command="python second.py")

    record_action_execution(state, "run_command", first)
    record_run_command_completion(state, first)
    record_action_execution(state, "run_command", different)
    record_run_command_completion(state, different)

    assert check_loop_guard(state, "run_command", first).suppress is False


def test_workspace_change_invalidates_cached_reads():
    """read -> edit -> read must re-read, not replay the pre-edit contents."""
    from harness.pilot_guards import record_run_command_completion, record_successful_result

    state = new_turn_guard_state()
    read = _Act(kind="read_file", path="main.py")
    record_action_execution(state, "read_file", read)
    record_successful_result(state, "read_file", read, "old source")
    assert check_loop_guard(state, "read_file", read).replay is True

    record_native_workspace_mutation(state)
    assert check_loop_guard(state, "read_file", read).suppress is False
    assert ("read_file", normalize_action_args("read_file", read)) not in state.execution_counts

    # A completed command (formatter, sed -i) invalidates reads the same way.
    record_action_execution(state, "read_file", read)
    record_successful_result(state, "read_file", read, "new source")
    fmt = _Act(kind="run_command", command="npm run format")
    record_action_execution(state, "run_command", fmt)
    record_run_command_completion(state, fmt)
    assert check_loop_guard(state, "read_file", read).suppress is False


@pytest.mark.parametrize("kind", ["run_implement", "run_parallel"])
def test_worker_loop_identity_includes_route_and_mode(kind):
    from harness.pilot_guards import record_successful_result

    common = {
        "kind": kind,
        "goal": "fix the backend",
        "goals": ["fix the backend"],
        "adapter": "agentic",
        "mode": "implement",
    }
    pinned = _Act(**common, model="deepseek/deepseek-v4.1-flash")
    auto = _Act(**common, model="")
    analysis = _Act(**{**common, "mode": "analysis"}, model="deepseek/deepseek-v4.1-flash")
    native = _Act(**{**common, "adapter": "codex"}, model="deepseek/deepseek-v4.1-flash")
    state = new_turn_guard_state()
    record_action_execution(state, kind, pinned)
    record_successful_result(state, kind, pinned, "worker complete")

    identical = check_loop_guard(state, kind, pinned)
    assert identical.suppress is True
    assert identical.replay is True
    assert check_loop_guard(state, kind, auto).suppress is False
    assert check_loop_guard(state, kind, analysis).suppress is False
    assert check_loop_guard(state, kind, native).suppress is False


def test_loop_guard_never_replays_browser_observations():
    from harness.pilot_guards import record_successful_result

    state = new_turn_guard_state()
    act = _Act(kind="browser_snapshot")
    record_action_execution(state, "browser_snapshot", act)
    record_successful_result(state, "browser_snapshot", act, "old about:blank")

    verdict = check_loop_guard(state, "browser_snapshot", act)
    assert verdict.suppress is False
    assert verdict.replay is False


def test_browser_actions_execute_again_and_the_step_limit_ends_a_loop():
    from harness.pilot_guards import LIVE_STAGNATION_STREAK_CAP, record_successful_result, stagnation_streak_cap

    state = new_turn_guard_state()
    act = _Act(kind="browser_back")
    for _ in range(LOOP_REPEAT_CAP + 2):
        record_action_execution(state, "browser_back", act)
        record_successful_result(state, "browser_back", act, "went back")
        assert not check_loop_guard(state, "browser_back", act).suppress
    assert stagnation_streak_cap([act]) == LIVE_STAGNATION_STREAK_CAP
    assert stagnation_streak_cap([act, _Act(kind="read_file")]) == stagnation_streak_cap()


def test_loop_hard_suppresses_after_repeat_cap():
    """The (LOOP_REPEAT_CAP + 1)th identical call hard-suppresses after replays."""
    from harness.pilot_guards import record_successful_result

    state = new_turn_guard_state()
    act = _Act(kind="read_file", path="main.py")
    # Original + (CAP - 1) replays already recorded => prior == CAP
    for _ in range(LOOP_REPEAT_CAP):
        record_action_execution(state, "read_file", act)
        record_successful_result(state, "read_file", act, "cached body")

    verdict = check_loop_guard(state, "read_file", act)
    assert verdict.suppress is True
    assert verdict.replay is False
    assert verdict.reason == "loop"
    assert "SUPPRESSED" in verdict.message


def test_loop_suppresses_near_identical_repeat():
    state = new_turn_guard_state()
    first = _Act(kind="read_file", path="pkg/mod.py", start_line=10, limit=20)
    near = _Act(kind="read_file", path="pkg\\mod.py", start_line=10, limit=20)

    record_action_execution(state, "read_file", first)
    verdict = check_loop_guard(state, "read_file", near)
    assert verdict.suppress is True


def test_loop_guard_off_allows_repeats(monkeypatch):
    monkeypatch.setenv("HARNESS_LOOP_GUARD", "0")
    state = new_turn_guard_state()
    act = _Act(kind="read_file", path="x.py")
    record_action_execution(state, "read_file", act)
    assert check_loop_guard(state, "read_file", act).suppress is False


def test_delegate_gate_trips_after_threshold(monkeypatch):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "1")
    state = new_turn_guard_state()
    for i in range(DELEGATE_THRESHOLD):
        act = _Act(kind="read_file", path=f"f{i}.py")
        assert check_delegate_gate(state, "read_file", act).suppress is False
        record_action_execution(state, "read_file", act)

    blocked = _Act(kind="search_files", query="pattern")
    verdict = check_delegate_gate(state, "search_files", blocked)
    assert verdict.suppress is True
    assert verdict.reason == "delegate"
    assert "search_codegraph" in verdict.message
    assert "run_swarm" in verdict.message


def test_delegate_gate_default_allows_more_than_four_exploration_calls():
    assert DELEGATE_THRESHOLD >= 8

    state = new_turn_guard_state()
    for i in range(5):
        act = _Act(kind="read_file", path=f"doc-{i}.md")
        assert check_delegate_gate(state, "read_file", act).suppress is False
        record_action_execution(state, "read_file", act)


def test_delegate_gate_default_allows_nine_useful_reads(monkeypatch):
    monkeypatch.delenv("HARNESS_DELEGATE_GATE", raising=False)
    state = new_turn_guard_state()
    for i in range(DELEGATE_THRESHOLD + 2):
        act = _Act(kind="read_file", path=f"useful-{i}.py")
        assert check_delegate_gate(state, "read_file", act).suppress is False
        record_action_execution(state, "read_file", act)


def test_broad_intent_is_advisory_by_default(monkeypatch):
    from harness.pilot_guards import swarm_policy_turn_note

    monkeypatch.delenv("HARNESS_SWARM_GATE", raising=False)
    state = new_turn_guard_state("Review this small module for the bug")
    assert state.broad_intent is True
    assert check_swarm_gate(
        state, "read_file", _Act(kind="read_file", path="small.py")
    ).suppress is False
    note = swarm_policy_turn_note("Review this small module for the bug")
    assert "advisory" in note
    assert "Open with run_swarm" not in note


def test_strict_swarm_gate_remains_opt_in(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Review this small module for the bug")
    verdict = check_swarm_gate(
        state, "list_dir", _Act(kind="list_dir", path=".")
    )
    assert verdict.suppress is True
    assert verdict.reason == "swarm_gate"


def test_unavailable_workers_never_force_explicit_dispatch(monkeypatch):
    from harness.pilot_guards import swarm_policy_turn_note

    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state(
        "Use Puppetmaster workers to review this module",
        delegation_available=False,
    )
    assert state.explicit_swarm is True
    assert check_swarm_gate(
        state, "read_file", _Act(kind="read_file", path="small.py")
    ).suppress is False
    note = swarm_policy_turn_note(
        "Use Puppetmaster workers to review this module",
        delegation_available=False,
    )
    assert "Proceed directly" in note
    assert "do not call run_swarm" in note


def test_durable_and_physical_spill_reads_do_not_consume_exploration(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "1")
    spill_root = tmp_path / "pmharness-results"
    spill_root.mkdir()
    state = new_turn_guard_state(spill_root=str(spill_root))
    for path in (
        "spill://session/read_file-35",
        str(spill_root / "read_file:35.txt"),
    ):
        act = _Act(kind="read_file", path=path)
        record_action_execution(state, "read_file", act)
    assert state.exploration_count == 0
    assert state.read_file_count == 0

    lookalike = tmp_path / "other" / "pmharness-results" / "read_file:35.txt"
    act = _Act(kind="read_file", path=str(lookalike))
    record_action_execution(state, "read_file", act)
    assert state.exploration_count == 1
    assert state.read_file_count == 1


def test_worker_leaf_limits_do_not_depend_on_route_availability():
    state = new_turn_guard_state(
        "IMPLEMENT TASK: fix app.js",
        nested_implement=True,
        delegation_available=False,
    )
    for i in range(EDIT_FIRST_READ_ALLOWANCE_DEFAULT):
        act = _Act(kind="read_file", path=f"app{i}.js")
        assert check_edit_first(state, "read_file", act).suppress is False
        record_action_execution(state, "read_file", act)
    verdict = check_edit_first(
        state, "read_file", _Act(kind="read_file", path="extra.js")
    )
    assert verdict.suppress is True
    assert verdict.reason == "edit_first"


def test_write_file_fingerprint_includes_content():
    a = _Act(kind="write_file", path="wiki/README.md", content="first draft")
    b = _Act(kind="write_file", path="wiki/README.md", content="rewritten body")
    assert normalize_action_args("write_file", a) != normalize_action_args("write_file", b)
    same = _Act(kind="write_file", path="wiki/README.md", content="first draft")
    assert normalize_action_args("write_file", a) == normalize_action_args("write_file", same)


def test_write_file_loop_guard_allows_changed_content():
    from harness.pilot_guards import record_successful_result

    state = new_turn_guard_state()
    first = _Act(kind="write_file", path="canaries/BANK.md", content="mangled")
    record_action_execution(state, "write_file", first)
    record_successful_result(state, "write_file", first, "wrote 3064 bytes")
    retry = _Act(kind="write_file", path="canaries/BANK.md", content="clean table")
    verdict = check_loop_guard(state, "write_file", retry)
    assert verdict.suppress is False


def test_heredoc_write_is_not_exploration():
    command = (
        "cat > harness/build_canaries.py <<'EOF'\n"
        "def find_all():\n"
        "    which = 'not a probe'\n"
        "EOF"
    )
    assert is_exploration_command(command) is False
    assert is_native_exploration("run_command", _Act(command=command)) is False


def test_which_and_where_are_not_exploration():
    assert is_exploration_command("which ollama") is False
    assert is_exploration_command("where python") is False


def test_delegate_gate_counts_exploration_run_command(monkeypatch):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "1")
    state = new_turn_guard_state()
    assert is_exploration_command("rg foo bar")
    assert is_exploration_command("find . -name '*.py'")
    assert not is_exploration_command("pytest -q")

    for _ in range(DELEGATE_THRESHOLD):
        act = _Act(kind="run_command", command="rg needle haystack")
        assert check_delegate_gate(state, "run_command", act).suppress is False
        record_action_execution(state, "run_command", act)

    verdict = check_delegate_gate(state, "run_command", _Act(kind="run_command", command="grep x"))
    assert verdict.suppress is True


def test_exempt_tools_never_suppressed_by_delegate_gate():
    state = new_turn_guard_state()
    for i in range(DELEGATE_THRESHOLD + 2):
        record_action_execution(state, "read_file", _Act(kind="read_file", path=f"a{i}.py"))

    for kind, act in [
        ("search_codegraph", _Act(kind="search_codegraph", query="PilotAction")),
        ("query_wiki", _Act(kind="query_wiki", arguments={"question": "auth flow?"})),
        ("run_swarm", _Act(kind="run_swarm", goal="map auth")),
        ("run_implement", _Act(kind="run_implement", goal="fix bug")),
        ("run_parallel", _Act(kind="run_parallel", goals=["a", "b"])),
        ("route_task", _Act(kind="route_task", arguments={"instruction": "plan refactor"})),
    ]:
        assert check_delegate_gate(state, kind, act).suppress is False


def test_delegation_seen_disables_delegate_gate_for_exploration():
    state = new_turn_guard_state()
    for i in range(DELEGATE_THRESHOLD):
        record_action_execution(state, "read_file", _Act(kind="read_file", path=f"z{i}.py"))

    record_action_execution(state, "search_codegraph", _Act(kind="search_codegraph", query="foo"))
    assert state.delegation_seen is True

    verdict = check_delegate_gate(state, "read_file", _Act(kind="read_file", path="more.py"))
    assert verdict.suppress is False


def test_delegate_gate_off_allows_exploration_spree(monkeypatch):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "0")
    state = new_turn_guard_state()
    for i in range(DELEGATE_THRESHOLD + 3):
        act = _Act(kind="read_file", path=f"n{i}.py")
        record_action_execution(state, "read_file", act)
        assert check_delegate_gate(state, "read_file", act).suppress is False


def test_per_turn_reset():
    turn1 = new_turn_guard_state()
    act = _Act(kind="read_file", path="same.py")
    record_action_execution(turn1, "read_file", act)
    assert check_loop_guard(turn1, "read_file", act).suppress is True

    turn2 = new_turn_guard_state()
    assert check_loop_guard(turn2, "read_file", act).suppress is False


def test_check_pilot_guards_loop_before_delegate():
    state = new_turn_guard_state()
    act = _Act(kind="read_file", path="dup.py")
    record_action_execution(state, "read_file", act)
    verdict = check_pilot_guards(state, "read_file", act)
    assert verdict.suppress is True
    assert verdict.reason == "loop"


def test_is_native_exploration_classification():
    assert is_native_exploration("read_file", _Act())
    assert is_native_exploration("list_dir", _Act())
    assert is_native_exploration("search_files", _Act())
    assert is_native_exploration("run_command", _Act(command="rg foo"))
    assert not is_native_exploration("run_command", _Act(command="npm test"))
    assert not is_native_exploration("write_file", _Act())


def test_session_suppresses_duplicate_read(monkeypatch, tmp_path):
    """End-to-end: duplicate read_file in one turn replays the cached result.

    Intentional behavior change: identical successful calls now return a cached
    replay (token bleed fix) instead of a SUPPRESSED error. Hard-suppress still
    fires after LOOP_REPEAT_CAP identical executions in the same turn.
    """
    import json
    import os
    import tempfile

    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    monkeypatch.setenv("HARNESS_LOOP_GUARD", "1")
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "0")
    repo = os.path.realpath(tmp_path)
    target = os.path.join(repo, "dup.txt")
    with open(target, "w", encoding="utf-8") as f:
        f.write("hello")

    cfg = HarnessConfig(repo=repo, swarm_adapter="demo", state_dir=tempfile.mkdtemp())
    session = ConversationalSession(cfg)

    class DuplicatePilot:
        def __init__(self):
            self.n = 0

        def complete(self, prompt, system=None):
            from pmharness.drivers.openai_compat import DriverResponse
            self.n += 1
            # One step with twin reads, then stop — TurnGuardState now persists
            # across model steps, so re-emitting the same twins would eventually
            # hard-suppress after LOOP_REPEAT_CAP (that is intentional).
            if self.n == 1:
                text = json.dumps({
                    "say": "reading twice",
                    "actions": [
                        {"kind": "read_file", "path": "dup.txt"},
                        {"kind": "read_file", "path": "dup.txt"},
                    ],
                })
            else:
                text = json.dumps({"say": "done", "actions": []})
            return DriverResponse(text=text, tokens_out=10, latency_ms=1.0)

    session.pilot = DuplicatePilot()
    events = list(session.send("go"))
    # Second identical read should be a cached replay, not a SUPPRESSED error.
    errors = [e.data.get("error", "") for e in events if e.kind == "action_result"]
    assert not any("SUPPRESSED" in (r or "") for r in errors)
    history_text = " ".join(
        m.get("content", "") for m in session._history if isinstance(m.get("content"), str)
    )
    assert "[cached repeat of identical call" in history_text


@pytest.mark.parametrize(
    "command",
    [
        "python -m puppetmaster swarm --goal map auth",
        "puppetmaster cursor --implement",
        "puppetmaster.exe status",
        "python -m puppetmaster route --instruction plan refactor",
    ],
)
def test_puppetmaster_cli_detection_positives(command):
    assert is_puppetmaster_cli_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "python -m pytest -q",
        "npm run build",
        "echo hello",
        "git status",
        'cd ~/Projects/Puppetmaster 2>/dev/null && echo hi',
        'cd ~/Projects && echo "=== puppetmaster-playbook ===" && find puppetmaster-playbook',
        "ls puppetmaster",
        "find puppetmaster-playbook",
        "echo puppetmaster swarm",
        "cd /tmp/puppetmaster",
    ],
)
def test_puppetmaster_cli_detection_negatives(command):
    assert is_puppetmaster_cli_command(command) is False


@pytest.mark.parametrize(
    "command,expected_kind,expected_fragment",
    [
        (
            "python -m puppetmaster swarm --goal map auth",
            "run_swarm",
            'goal="...", roles=["explore","pipeline-mapper"]',
        ),
        (
            "puppetmaster cursor --implement",
            "run_implement",
            'goal="..."',
        ),
        (
            "puppetmaster.exe status",
            "action_result",
            "action_result/swarm_result",
        ),
        (
            "python -m puppetmaster route --instruction plan",
            "route_task",
            'instruction="..."',
        ),
    ],
)
def test_cli_redirect_mapping(command, expected_kind, expected_fragment):
    native_kind, example = puppetmaster_cli_native_mapping(command)
    assert native_kind == expected_kind
    verdict = check_cli_redirect(new_turn_guard_state(), "run_command", _Act(command=command))
    assert verdict.suppress is True
    assert verdict.reason == "cli_redirect"
    assert expected_kind in verdict.message or expected_fragment in verdict.message
    assert expected_fragment in verdict.message or expected_fragment in example


def test_cli_redirect_status_names_in_history_records():
    """Status/artifacts CLI redirect must name action_result/swarm_result in history."""
    verdict = check_cli_redirect(
        new_turn_guard_state(),
        "run_command",
        _Act(command="puppetmaster status"),
    )
    assert verdict.suppress is True
    assert "action_result" in verdict.message
    assert "swarm_result" in verdict.message
    assert "search_state" in verdict.message
    assert "ALREADY" in verdict.message or "already" in verdict.message.lower()


def test_cli_redirect_kill_switch(monkeypatch):
    monkeypatch.setenv("HARNESS_CLI_REDIRECT", "0")
    assert cli_redirect_enabled() is False
    act = _Act(kind="run_command", command="python -m puppetmaster swarm")
    verdict = check_cli_redirect(new_turn_guard_state(), "run_command", act)
    assert verdict.suppress is False


def test_cli_redirect_before_swarm_gate_on_broad_turn():
    state = new_turn_guard_state("Give me an audit of this directory")
    act = _Act(kind="run_command", command="python -m puppetmaster swarm --goal map")
    verdict = check_pilot_guards(state, "run_command", act)
    assert verdict.suppress is True
    assert verdict.reason == "cli_redirect"


_SCREENSHOT_AGENTIC_CLI = (
    'puppetmaster agentic "Add token-level streaming" '
    "--provider opencode-go --model deepseek/deepseek-v4-pro"
)
_SCREENSHOT_WRAPPED_AGENTIC_CLI = (
    "cd /Users/carypalmer/Projects/agent-discord-deepseek && puppetmaster agentic "
    '"Add token-level streaming to puppetmaster backend; parse NDJSON lines '
    'and dispatch swarm workers" --provider opencode-go '
    "--model deepseek/deepseek-v4-pro "
    "--cwd /Users/carypalmer/Projects/agent-discord-deepseek | tail -n 30"
)
_SCREENSHOT_WRAPPED_GOAL = (
    "Add token-level streaming to puppetmaster backend; "
    "parse NDJSON lines and dispatch swarm workers"
)


def test_explicit_swarm_agentic_cli_names_run_swarm():
    """D: check_pilot_guards on explicit swarm + agentic CLI names run_swarm."""
    state = new_turn_guard_state(
        "yeah, puppetmaster swarm glm 5.3 multi-workers via openrouter"
    )
    assert state.explicit_swarm is True
    act = _Act(kind="run_command", command=_SCREENSHOT_AGENTIC_CLI)
    native_kind, _example = puppetmaster_cli_native_mapping(_SCREENSHOT_AGENTIC_CLI, state)
    assert native_kind == "run_swarm"
    verdict = check_pilot_guards(state, "run_command", act)
    assert verdict.suppress is True
    assert verdict.reason == "cli_redirect"
    assert "run_swarm" in verdict.message
    assert "run_implement" not in verdict.message


def test_agentic_cli_without_explicit_swarm_still_names_run_implement():
    native_kind, _example = puppetmaster_cli_native_mapping(_SCREENSHOT_AGENTIC_CLI)
    assert native_kind == "run_implement"
    verdict = check_cli_redirect(
        new_turn_guard_state("implement token-level streaming"),
        "run_command",
        _Act(command=_SCREENSHOT_AGENTIC_CLI),
    )
    assert verdict.suppress is True
    assert "run_implement" in verdict.message


def test_parse_screenshot_agentic_cli_goal_and_model():
    parsed = parse_puppetmaster_cli_launch(_SCREENSHOT_AGENTIC_CLI)
    assert parsed is not None
    subcmd, goal, model = parsed
    assert subcmd == "agentic"
    assert goal == "Add token-level streaming"
    assert model == "opencode-go/deepseek/deepseek-v4-pro"


def test_parse_wrapped_screenshot_agentic_cli_goal_and_model():
    parsed = parse_puppetmaster_cli_launch(_SCREENSHOT_WRAPPED_AGENTIC_CLI)
    assert parsed is not None
    subcmd, goal, model = parsed
    assert subcmd == "agentic"
    assert goal == _SCREENSHOT_WRAPPED_GOAL
    assert model == "opencode-go/deepseek/deepseek-v4-pro"


def test_translate_agentic_cli_preserves_provider_model_and_adapter():
    translated = translate_puppetmaster_cli_action(
        _Act(kind="run_command", command=_SCREENSHOT_AGENTIC_CLI),
    )
    assert translated is not None
    assert translated.kind == "run_implement"
    assert translated.adapter == "agentic"
    assert translated.model == "opencode-go/deepseek/deepseek-v4-pro"


def test_parse_preserves_quoted_goal_containing_workers_flag_text():
    parsed = parse_puppetmaster_cli_launch(
        'FOO=1 BAR=2 puppetmaster agentic "enable --workers in the stream parser" '
        "--model deepseek/x"
    )
    assert parsed == ("agentic", "enable --workers in the stream parser", "deepseek/x")


def test_parse_wrapped_python_module_invocation_keeps_env_prefix():
    parsed = parse_puppetmaster_cli_launch(
        'cd /tmp && FOO=1 python -m puppetmaster agentic "mod goal" --model m | tail'
    )
    assert parsed == ("agentic", "mod goal", "m")


def test_parse_malformed_quote_does_not_convert():
    assert parse_puppetmaster_cli_launch('puppetmaster agentic "unclosed') is None
    assert parse_puppetmaster_cli_launch(
        'cd /tmp && puppetmaster agentic "unclosed | tail'
    ) is None


def test_parse_multiple_puppetmaster_launches_does_not_convert():
    assert parse_puppetmaster_cli_launch(
        'puppetmaster agentic "a" && puppetmaster swarm "b"'
    ) is None


@pytest.mark.parametrize(
    "command",
    [
        "cd /tmp && puppetmaster status | tail -n 30",
        "cd /tmp && python -m puppetmaster artifacts --recent",
        "cd /tmp && puppetmaster route --instruction plan | cat",
    ],
)
def test_parse_wrapped_status_artifacts_route_does_not_convert(command):
    assert parse_puppetmaster_cli_launch(command) is None


_CD_PUPPETMASTER_REDIRECT = "cd ~/Projects/Puppetmaster 2>/dev/null && echo hi"
_PUPPETMASTER_PLAYBOOK_PROBE = (
    'cd ~/Projects && echo "=== puppetmaster-playbook ===" && find puppetmaster-playbook'
)


def test_parse_cd_puppetmaster_directory_with_redirect_is_not_cli():
    """A directory named Puppetmaster plus 2>/dev/null is not a swarm launch."""
    assert parse_puppetmaster_cli_launch(_CD_PUPPETMASTER_REDIRECT) is None


def test_translate_cd_puppetmaster_directory_with_redirect_is_not_cli():
    """Do not translate a cd into Puppetmaster into run_swarm(goal='2')."""
    translated = translate_puppetmaster_cli_action(
        _Act(kind="run_command", command=_CD_PUPPETMASTER_REDIRECT),
    )
    assert translated is None


def test_hyphenated_puppetmaster_playbook_is_not_cli():
    """puppetmaster-playbook is a path/name, not the puppetmaster CLI."""
    assert is_puppetmaster_cli_command(_PUPPETMASTER_PLAYBOOK_PROBE) is False
    assert parse_puppetmaster_cli_launch(_PUPPETMASTER_PLAYBOOK_PROBE) is None
    assert translate_puppetmaster_cli_action(
        _Act(kind="run_command", command=_PUPPETMASTER_PLAYBOOK_PROBE),
    ) is None


@pytest.mark.parametrize(
    "command",
    [
        "ls puppetmaster",
        "find puppetmaster-playbook",
        "echo puppetmaster swarm",
        "cd /tmp/puppetmaster",
        "cd ~/Projects/Puppetmaster",
    ],
)
def test_puppetmaster_basename_as_command_argument_is_not_cli(command):
    assert is_puppetmaster_cli_command(command) is False
    assert parse_puppetmaster_cli_launch(command) is None
    assert translate_puppetmaster_cli_action(
        _Act(kind="run_command", command=command),
    ) is None


def test_parse_real_python_module_swarm_cli():
    assert parse_puppetmaster_cli_launch(
        'python -m puppetmaster swarm "real goal"',
    ) == ("swarm", "real goal", "")


def test_parse_real_bare_swarm_cli():
    assert parse_puppetmaster_cli_launch(
        'puppetmaster swarm "real goal"',
    ) == ("swarm", "real goal", "")


def test_translate_real_swarm_cli_to_run_swarm():
    translated = translate_puppetmaster_cli_action(
        _Act(kind="run_command", command='python -m puppetmaster swarm "real goal"'),
    )
    assert translated is not None
    assert translated.kind == "run_swarm"
    assert translated.goal == "real goal"


def test_translate_real_bare_swarm_cli_to_run_swarm():
    translated = translate_puppetmaster_cli_action(
        _Act(kind="run_command", command='puppetmaster swarm "real goal"'),
    )
    assert translated is not None
    assert translated.kind == "run_swarm"
    assert translated.goal == "real goal"


def test_parse_wrapped_env_prefixed_python_module_cli_still_works():
    parsed = parse_puppetmaster_cli_launch(
        'cd /tmp && FOO=1 python -m puppetmaster agentic "mod goal" --model m | tail',
    )
    assert parsed == ("agentic", "mod goal", "m")
    translated = translate_puppetmaster_cli_action(
        _Act(
            kind="run_command",
            command=(
                'cd /tmp && FOO=1 python -m puppetmaster agentic "mod goal" '
                "--model m | tail"
            ),
        ),
    )
    assert translated is not None
    assert translated.kind == "run_implement"
    assert translated.goal == "mod goal"
    assert translated.model == "m"
    assert translated.adapter == "agentic"


def test_redirect_tokens_are_never_swarm_goals():
    parsed = parse_puppetmaster_cli_launch("puppetmaster swarm 2>/dev/null")
    if parsed is not None:
        _subcmd, goal, _model = parsed
        assert goal != "2"
        assert "dev/null" not in goal
        assert not goal.startswith(">")
    translated = translate_puppetmaster_cli_action(
        _Act(kind="run_command", command="puppetmaster swarm 2>/dev/null"),
    )
    assert translated is None or translated.goal not in ("2", "2>/dev/null", "/dev/null")


@pytest.mark.parametrize(
    "message",
    [
        "commit it and pick back up please",
        "pickback up",
        "resume",
        "continue",
        "pick back up",
        "sry, had work we finished. commit it and pickback up please",
        "continue it",
        "continue the swarm",
        "continue where you left off",
        "resume the swarm",
        "please continue",
        "continue please",
        "please resume the swarm",
        "resume please",
    ],
)
def test_swarm_continuation_phrases(message):
    assert is_swarm_continuation_user_message(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "test",
        "continue implementing this unrelated feature",
        "resume parsing the new file",
        "continue working on the new parser",
        "please resume parsing the new file",
    ],
)
def test_swarm_continuation_does_not_overmatch_unrelated_chat(message):
    assert is_swarm_continuation_user_message(message) is False


def test_test_is_not_a_swarm_continuation():
    assert is_swarm_continuation_user_message("test") is False


def test_pending_swarm_mandate_survives_interstitial_and_clears_on_dispatch():
    """G: pending goal survives interstitial; pick-back-up reactivates; test does not."""
    session = type("S", (), {})()
    prompt = "yeah, puppetmaster swarm glm 5.3 multi-workers via openrouter"
    assert apply_session_pending_swarm_mandate(session, prompt) is True
    assert session_pending_swarm_active(session) is True
    assert session_pending_swarm_goal(session) == prompt

    assert apply_session_pending_swarm_mandate(session, "test") is False
    assert session_pending_swarm_active(session) is False
    assert session_pending_swarm_goal(session) == prompt

    assert apply_session_pending_swarm_mandate(session, "pick back up") is True
    assert session_pending_swarm_active(session) is True
    assert session_pending_swarm_goal(session) == prompt

    assert apply_session_pending_swarm_mandate(
        session, "continue implementing this unrelated feature",
    ) is False
    assert session_pending_swarm_active(session) is False
    assert session_pending_swarm_goal(session) == prompt

    assert apply_session_pending_swarm_mandate(session, "resume the swarm") is True
    assert session_pending_swarm_active(session) is True

    clear_session_pending_swarm_mandate(session)
    assert session_pending_swarm_active(session) is False
    assert session_pending_swarm_goal(session) == ""


def test_native_only_turn_clears_stale_pending_swarm_mandate():
    session = type("S", (), {})()
    swarm_prompt = "run a swarm for the audit"
    native_prompt = "Use local native tools only, no workers or network."

    assert apply_session_pending_swarm_mandate(session, swarm_prompt) is True
    assert session_pending_swarm_goal(session) == swarm_prompt

    assert apply_session_pending_swarm_mandate(session, native_prompt) is False
    assert session_pending_swarm_active(session) is False
    assert session_pending_swarm_goal(session) == ""

    assert apply_session_pending_swarm_mandate(session, "resume the swarm") is False
    assert session_pending_swarm_active(session) is False


@pytest.mark.parametrize(
    "command",
    [
        "echo hello",
        "ls",
        "ls -1",
        "dir",
    ],
)
def test_echo_and_dir_probes_count_as_exploration(command):
    assert is_exploration_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "echo hello",
        "ls -1",
        "dir",
    ],
)
def test_swarm_gate_blocks_echo_and_dir_probes_on_broad_turn(command, monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    state = new_turn_guard_state("Give me an audit of this directory")
    act = _Act(kind="run_command", command=command)
    assert is_swarm_gate_blocked_exploration(state, "run_command", act) is True
    verdict = check_swarm_gate(state, "run_command", act)
    assert verdict.suppress is True
    assert verdict.reason == "swarm_gate"


def test_echo_not_blocked_on_narrow_turn():
    state = new_turn_guard_state("Where is TurnGuardState defined?")
    act = _Act(kind="run_command", command="echo hello")
    assert is_swarm_gate_blocked_exploration(state, "run_command", act) is False
    verdict = check_swarm_gate(state, "run_command", act)
    assert verdict.suppress is False


@pytest.mark.parametrize(
    "command",
    [
        "echo 'handoff summary' | pbcopy",
        "printf '%s' \"$note\" | pbcopy",
        "pbpaste",
        "echo hi | clip",
        "Set-Clipboard -Value 'handoff'",
        "xclip -selection clipboard",
        "wl-copy",
    ],
)
def test_clipboard_handoff_is_not_exploration(command):
    assert is_local_handoff_command(command) is True
    assert is_exploration_command(command) is False
    assert is_native_exploration("run_command", _Act(command=command)) is False


def test_delegate_gate_allows_clipboard_after_threshold():
    state = new_turn_guard_state()
    for i in range(DELEGATE_THRESHOLD):
        record_action_execution(state, "read_file", _Act(kind="read_file", path=f"f{i}.py"))
    act = _Act(kind="run_command", command="echo 'handoff' | pbcopy")
    assert check_delegate_gate(state, "run_command", act).suppress is False
    assert check_pilot_guards(state, "run_command", act).suppress is False


def test_result_shows_kernel_failure_markers():
    luna_400 = (
        "HTTP 400: Function tools with reasoning_effort are not supported "
        "for gpt-5.6-luna in /v1/chat/completions. Use /v1/responses or "
        "set reasoning_effort to 'none'."
    )
    assert result_shows_kernel_failure(luna_400) is True
    assert result_shows_kernel_failure("preflight_blocked: puppetmaster unavailable") is True
    assert result_shows_kernel_failure("swarm produced no FINDING/RISK/DECISION artifacts") is False
    assert result_shows_kernel_failure("") is False


def test_kernel_recovery_lifts_swarm_and_delegate_gates(monkeypatch):
    monkeypatch.setenv("HARNESS_SWARM_GATE", "1")
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "1")
    state = new_turn_guard_state("Give me an audit of this directory")
    for i in range(DELEGATE_THRESHOLD):
        record_action_execution(state, "read_file", _Act(kind="read_file", path=f"z{i}.py"))
    record_action_execution(state, "run_swarm", _Act(kind="run_swarm", goal="map auth"))
    assert state.swarm_dispatched is True
    assert state.delegation_seen is True

    list_act = _Act(kind="list_dir", path=".")
    rg_act = _Act(kind="run_command", command="rg reasoning_effort")
    assert is_swarm_gate_blocked_exploration(state, "list_dir", list_act) is True
    assert check_swarm_gate(state, "list_dir", list_act).suppress is True
    assert check_swarm_gate(state, "run_command", rg_act).suppress is True

    note_kernel_recovery_from_result(
        state,
        "run_swarm",
        "HTTP 400: Function tools with reasoning_effort are not supported",
    )
    assert state.kernel_recovery is True
    assert is_swarm_gate_blocked_exploration(state, "list_dir", list_act) is False
    assert check_swarm_gate(state, "list_dir", list_act).suppress is False
    assert check_swarm_gate(state, "run_command", rg_act).suppress is False
    assert check_delegate_gate(state, "search_files", _Act(query="adapter")).suppress is False


def test_kernel_recovery_still_loop_blocks_identical_swarm():
    state = new_turn_guard_state("Give me an audit of this directory")
    act = _Act(kind="run_swarm", goal="map auth")
    record_action_execution(state, "run_swarm", act)
    note_kernel_recovery(state)
    verdict = check_pilot_guards(state, "run_swarm", act)
    assert verdict.suppress is True
    assert verdict.reason == "loop"


@pytest.mark.parametrize(
    "command",
    [
        'curl -X POST http://127.0.0.1:50076/api/restart -H "X-Harness-Token: abc"',
        "Invoke-WebRequest -Uri http://localhost:8799/api/restart -Method POST",
        "python -c \"...\" # then POST /api/restart",
        "harness:restart",
        "restart-backend",
    ],
)
def test_mid_turn_backend_restart_suppressed(command, monkeypatch):
    monkeypatch.delenv("HARNESS_ALLOW_MID_TURN_RESTART", raising=False)
    assert mid_turn_restart_blocked() is True
    assert is_backend_restart_command(command) is True
    state = new_turn_guard_state("wire discord mcp")
    act = _Act(kind="run_command", command=command)
    verdict = check_backend_restart(state, "run_command", act)
    assert verdict.suppress is True
    assert verdict.reason == "mid_turn_restart"
    assert "manage_mcp" in verdict.message
    batch = SimpleNamespace(kind="run_command_batch", commands=["ls", command])
    assert check_backend_restart(state, "run_command_batch", batch).suppress is True
    batch.commands = ["ls", "pwd"]
    assert check_backend_restart(state, "run_command_batch", batch).suppress is False


def test_a_read_of_the_last_restart_is_allowed():
    assert is_backend_restart_command("curl http://127.0.0.1:8799/api/restart/last") is False
    assert is_backend_restart_command("curl http://h/api/restart/last; curl -X POST http://h/api/restart/") is True


def test_mid_turn_restart_kill_switch(monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_MID_TURN_RESTART", "1")
    assert mid_turn_restart_blocked() is False
    state = new_turn_guard_state("wire discord mcp")
    act = _Act(kind="run_command", command="curl -X POST http://127.0.0.1/api/restart")
    assert check_backend_restart(state, "run_command", act).suppress is False


def test_ordinary_commands_not_restart(monkeypatch):
    monkeypatch.delenv("HARNESS_ALLOW_MID_TURN_RESTART", raising=False)
    assert is_backend_restart_command("docker restart discord-mcp") is False
    assert is_backend_restart_command("curl http://127.0.0.1:8085/mcp") is False


def test_no_rebuild_and_restart_pilot_tool():
    from harness.pilot import VALID_ACTION_KINDS, build_tools_schema

    assert "rebuild_and_restart" not in VALID_ACTION_KINDS
    names = {item["function"]["name"] for item in build_tools_schema()}
    assert "rebuild_and_restart" not in names


def test_implement_exhausted_soft_refuses_run_implement():
    state = new_turn_guard_state("fix the mockup styles")
    act = _Act(kind="run_implement", goal="polish styles.css")
    assert check_implement_exhausted(state, "run_implement", act).suppress is False

    state.last_implement_exhausted = True
    verdict = check_implement_exhausted(state, "run_implement", act)
    assert verdict.suppress is True
    assert verdict.reason == "implement_exhausted"
    assert "do not re-dispatch run_implement" in verdict.message
    assert "hash_edit/edit_file" in verdict.message


def test_plumbing_swarm_thrash_soft_refuses_identical_redispatch():
    from harness.pilot_guards import (
        check_plumbing_swarm_thrash,
        record_plumbing_degraded_swarm,
    )

    state = new_turn_guard_state("audit auth middleware")
    act = _Act(kind="run_swarm", goal="Audit auth middleware", model="")
    assert check_plumbing_swarm_thrash(state, "run_swarm", act).suppress is False

    record_plumbing_degraded_swarm(state, act.goal, act.model)
    verdict = check_plumbing_swarm_thrash(state, "run_swarm", act)
    assert verdict.suppress is True
    assert verdict.reason == "plumbing_swarm_thrash"
    assert "model pin" in verdict.message.lower()

    # Changing model pin is allowed.
    pinned = _Act(kind="run_swarm", goal=act.goal, model="cursor/grok-4-5")
    assert check_plumbing_swarm_thrash(state, "run_swarm", pinned).suppress is False

    # Changing goal is allowed.
    different = _Act(kind="run_swarm", goal="Audit billing paths only", model="")
    assert check_plumbing_swarm_thrash(state, "run_swarm", different).suppress is False

    # Wired into check_pilot_guards.
    assert check_pilot_guards(state, "run_swarm", act).reason == "plumbing_swarm_thrash"


def test_implement_exhausted_soft_refuses_swarm_dispatch_kinds():
    """After empty_managed_implement_exhausted, fan-out kinds must soft-refuse too."""
    state = new_turn_guard_state("fix the mockup styles")
    state.last_implement_exhausted = True
    for kind in ("run_implement", "run_parallel", "run_swarm"):
        act = _Act(kind=kind, goal="retry polish via fan-out")
        verdict = check_implement_exhausted(state, kind, act)
        assert verdict.suppress is True, kind
        assert verdict.reason == "implement_exhausted", kind
        assert "run_parallel" in verdict.message
        assert "run_swarm" in verdict.message
    # Non-dispatch kinds stay open so the pilot can inspect/edit live files.
    explore = check_implement_exhausted(
        state, "read_file", _Act(kind="read_file", path="styles.css"),
    )
    assert explore.suppress is False


def test_check_pilot_guards_blocks_exhausted_run_parallel():
    state = TurnGuardState(last_implement_exhausted=True)
    act = _Act(kind="run_parallel", goals=["polish styles.css", "touch app.js"])
    verdict = check_pilot_guards(state, "run_parallel", act)
    assert verdict.suppress is True
    assert verdict.reason == "implement_exhausted"


def test_note_implement_exhausted_from_provenance_sets_flag():
    state = new_turn_guard_state("fix styles")
    note_implement_exhausted_from_provenance(state, {})
    assert state.last_implement_exhausted is False
    note_implement_exhausted_from_provenance(
        state, {"empty_managed_implement_exhausted": True},
    )
    assert state.last_implement_exhausted is True


def test_check_pilot_guards_blocks_exhausted_run_implement():
    state = TurnGuardState(last_implement_exhausted=True)
    act = _Act(kind="run_implement", goal="retry the same polish")
    verdict = check_pilot_guards(state, "run_implement", act)
    assert verdict.suppress is True
    assert verdict.reason == "implement_exhausted"


def test_tiny_workspace_classifier_counts_source_ignores_vendor(tmp_path):
    (tmp_path / "app.js").write_text("console.log(1);\n", encoding="utf-8")
    (tmp_path / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (tmp_path / "styles.css").write_text("body{}\n", encoding="utf-8")
    (tmp_path / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    vendor = tmp_path / "node_modules" / "pkg"
    vendor.mkdir(parents=True)
    (vendor / "index.js").write_text("module.exports=1;\n" * 200, encoding="utf-8")
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("x\n" * 50, encoding="utf-8")
    build = tmp_path / "build"
    build.mkdir()
    (build / "out.js").write_text("x\n" * 100, encoding="utf-8")

    files, loc = workspace_source_stats(str(tmp_path))
    assert files == 3
    assert loc == 3
    assert is_tiny_workspace(str(tmp_path)) is True


def test_tiny_workspace_budget_tightens_default(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_PILOT_TOOL_BUDGET", raising=False)
    monkeypatch.delenv("HARNESS_TURN_BUDGET", raising=False)
    monkeypatch.delenv("HARNESS_TINY_WORKSPACE_TOOL_BUDGET", raising=False)
    (tmp_path / "a.js").write_text("a\n", encoding="utf-8")
    (tmp_path / "b.js").write_text("b\n", encoding="utf-8")

    assert turn_tool_budget_cap() == TURN_TOOL_BUDGET_DEFAULT
    assert turn_tool_budget_cap(repo_path=str(tmp_path)) == TINY_WORKSPACE_TOOL_BUDGET_DEFAULT

    state = new_turn_guard_state("polish the demo", repo_path=str(tmp_path))
    assert state.tiny_workspace is True
    assert state.iteration_budget is not None
    assert state.iteration_budget.cap == TINY_WORKSPACE_TOOL_BUDGET_DEFAULT


def test_tiny_workspace_budget_only_tightens_explicit_ceiling(tmp_path, monkeypatch):
    (tmp_path / "a.js").write_text("a\n", encoding="utf-8")
    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "8")
    monkeypatch.delenv("HARNESS_TINY_WORKSPACE_TOOL_BUDGET", raising=False)
    assert turn_tool_budget_cap(repo_path=str(tmp_path)) == 8
    assert turn_tool_budget_cap(repo_path=str(tmp_path / "missing")) == 8

    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "20")
    assert turn_tool_budget_cap(repo_path=str(tmp_path)) == TINY_WORKSPACE_TOOL_BUDGET_DEFAULT
    assert turn_tool_budget_cap(repo_path=str(tmp_path / "missing")) == 20

    monkeypatch.setenv("HARNESS_TINY_WORKSPACE_TOOL_BUDGET", "10")
    assert tiny_workspace_tool_budget() == 10
    assert turn_tool_budget_cap(repo_path=str(tmp_path)) == 10


def test_large_workspace_keeps_default_budget(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_PILOT_TOOL_BUDGET", raising=False)
    monkeypatch.delenv("HARNESS_TURN_BUDGET", raising=False)
    for i in range(20):
        (tmp_path / f"f{i}.py").write_text("x = 1\n" * 300, encoding="utf-8")
    assert is_tiny_workspace(str(tmp_path)) is False
    assert turn_tool_budget_cap(repo_path=str(tmp_path)) == TURN_TOOL_BUDGET_DEFAULT
    state = new_turn_guard_state("audit", repo_path=str(tmp_path))
    assert state.tiny_workspace is False
    assert state.iteration_budget is not None
    assert state.iteration_budget.cap == TURN_TOOL_BUDGET_DEFAULT


def test_implement_success_provenance_clamps_post_implement_allowance(monkeypatch):
    monkeypatch.delenv("HARNESS_POST_IMPLEMENT_TOOL_ALLOWANCE", raising=False)
    budget = IterationBudget(cap=25, used=10)
    state = TurnGuardState(iteration_budget=budget)
    assert job_result_shows_implement_success({
        "applied": True,
        "acceptance": "passed",
        "files": ["app.js"],
        "has_patch_art": True,
        "worker_provenance": {"worktree_diff_empty": False},
    }) is True

    note_implement_success_from_job_result(
        state,
        {
            "applied": True,
            "acceptance": "passed",
            "files": ["app.js"],
            "has_patch_art": True,
            "worker_provenance": {"worktree_diff_empty": False},
        },
        {"role": "implement"},
    )
    assert state.implement_success_seen is True
    assert budget.cap == 10 + POST_IMPLEMENT_TOOL_ALLOWANCE_DEFAULT
    assert budget.remaining == POST_IMPLEMENT_TOOL_ALLOWANCE_DEFAULT

    # Idempotent — second note must not raise or re-widen.
    note_implement_success_from_job_result(
        state,
        {"applied": True, "acceptance": "passed", "files": ["app.js"], "has_patch_art": True},
        {"role": "implement"},
    )
    assert budget.cap == 10 + POST_IMPLEMENT_TOOL_ALLOWANCE_DEFAULT


def test_implement_success_never_raises_existing_cap():
    budget = IterationBudget(cap=12, used=10)
    state = TurnGuardState(iteration_budget=budget)
    clamp_post_implement_iteration_budget(state)
    # used(10)+allowance(4)=14, but existing cap 12 wins.
    assert budget.cap == 12


def test_empty_managed_implement_exhaustion_is_not_success():
    state = TurnGuardState(iteration_budget=IterationBudget(cap=25, used=3))
    res = {
        "applied": False,
        "error": "empty managed implement exhausted",
        "has_patch_art": False,
        "worker_provenance": {"empty_managed_implement_exhausted": True},
    }
    assert job_result_shows_implement_success(res, {"role": "implement"}) is False
    note_implement_success_from_job_result(state, res, {"role": "implement"})
    assert state.implement_success_seen is False
    assert state.iteration_budget.cap == 25


def test_analysis_ok_is_not_implement_success():
    res = {
        "applied": False,
        "analysis_ok": True,
        "has_patch_art": False,
        "worker_provenance": {"worktree_diff_empty": True},
    }
    assert job_result_shows_implement_success(res, {"role": "analysis"}) is False


def test_post_implement_budget_exhaustion_uses_calm_message():
    budget = IterationBudget(cap=14, used=14)
    state = TurnGuardState(
        iteration_budget=budget,
        implement_success_seen=True,
    )
    verdict = check_iteration_budget(state, "read_file", _Act(path="app.js"))
    assert verdict.suppress is True
    assert verdict.reason == "budget"
    assert "worker patch already landed" in verdict.message
    assert "Report the outcome" in verdict.message


def test_applied_without_acceptance_stamp_is_not_unverified_or_success():
    res = {
        "applied": True,
        "files": ["app.js"],
        "has_patch_art": True,
        "worker_provenance": {"worktree_diff_empty": False},
    }
    assert implement_acceptance_of(res) == "unknown"
    assert job_result_shows_implement_success(res, {"role": "implement"}) is False
    assert job_result_shows_implement_unverified_land(res, {"role": "implement"}) is False


def test_explicit_failed_acceptance_is_unverified_land():
    res = {
        "applied": True,
        "files": ["app.js"],
        "has_patch_art": True,
        "acceptance": "failed",
        "worker_provenance": {"worktree_diff_empty": False},
    }
    assert implement_acceptance_of(res) == "failed"
    assert job_result_shows_implement_success(res, {"role": "implement"}) is False
    assert job_result_shows_implement_unverified_land(res, {"role": "implement"}) is True


def test_unverified_land_reserves_diagnosis_and_blocks_paid_retry(monkeypatch):
    monkeypatch.delenv("HARNESS_POST_IMPLEMENT_DIAGNOSIS_ALLOWANCE", raising=False)
    budget = IterationBudget(cap=25, used=10)
    state = TurnGuardState(iteration_budget=budget)
    note_implement_success_from_job_result(
        state,
        {
            "applied": True,
            "files": ["app.js"],
            "has_patch_art": True,
            "acceptance": "failed",
            "worker_provenance": {"worktree_diff_empty": False},
        },
        {"role": "implement"},
    )
    assert state.implement_success_seen is False
    assert state.implement_unverified_landed is True
    assert budget.remaining == POST_IMPLEMENT_DIAGNOSIS_ALLOWANCE_DEFAULT
    retry = check_implement_unverified_retry(
        state, "run_implement", _Act(kind="run_implement", goal="fix tests"),
    )
    assert retry.suppress is True
    assert retry.reason == "implement_unverified"
    assert "until the user continues" in retry.message
    wired = check_pilot_guards(
        state, "run_implement", _Act(kind="run_implement", goal="fix tests"),
    )
    assert wired.suppress is True
    assert wired.reason == "implement_unverified"


def test_unknown_acceptance_does_not_block_a_follow_up_implement():
    state = TurnGuardState()
    note_implement_success_from_job_result(
        state,
        {
            "applied": True,
            "files": ["app.js"],
            "has_patch_art": True,
            "worker_provenance": {"worktree_diff_empty": False},
        },
        {"role": "implement"},
    )
    assert state.implement_unverified_landed is False
    retry = check_implement_unverified_retry(
        state, "run_implement", _Act(kind="run_implement", goal="fix migration"),
    )
    assert retry.suppress is False


def test_unverified_diagnosis_budget_does_not_forbid_verification():
    budget = IterationBudget(cap=10, used=10)
    state = TurnGuardState(
        iteration_budget=budget,
        implement_unverified_landed=True,
    )
    verdict = check_iteration_budget(state, "run_command", _Act(command="pytest"))
    assert verdict.suppress is True
    assert "diagnosis" in verdict.message
    assert "do not launch more verification" not in verdict.message.lower()
    assert "until the user continues" in verdict.message


def test_unverified_land_does_not_paint_i_made_this_worse():
    state = TurnGuardState()
    assert take_unverified_land_user_notice(state) is None
    state.implement_unverified_landed = True
    assert take_unverified_land_user_notice(state) is None
    assert UNVERIFIED_LAND_NOTICE_REASON == "implement_unverified"


def test_chrome_file_smoke_detection():
    assert is_headless_chrome_file_smoke_command(
        "chromium --headless --dump-dom file:///tmp/freeze/index.html"
    ) is True
    assert is_headless_chrome_file_smoke_command(
        "google-chrome --headless --dump-dom ./index.html"
    ) is True
    assert is_headless_chrome_file_smoke_command(
        "chromium --headless --dump-dom https://example.com"
    ) is False
    assert is_headless_chrome_file_smoke_command("ls index.html") is False


def test_chrome_file_smoke_suppressed_on_tiny_or_post_implement():
    act = _Act(
        kind="run_command",
        command="chromium --headless --dump-dom file:///tmp/site/index.html",
    )
    tiny = TurnGuardState(tiny_workspace=True, user_message="polish the demo")
    verdict = check_chrome_file_smoke(tiny, "run_command", act)
    assert verdict.suppress is True
    assert verdict.reason == "chrome_file_smoke"
    assert "static" in verdict.message.lower() or "cheap" in verdict.message.lower()

    post = TurnGuardState(
        implement_success_seen=True, user_message="polish the demo",
    )
    assert check_chrome_file_smoke(post, "run_command", act).suppress is True

    large = TurnGuardState(user_message="polish the demo")
    assert check_chrome_file_smoke(large, "run_command", act).suppress is False


def test_chrome_file_smoke_not_suppressed_for_explicit_browser_qa():
    assert user_requests_browser_qa("please do a visual QA in the browser") is True
    state = TurnGuardState(
        tiny_workspace=True,
        implement_success_seen=True,
        user_message="run a browser QA / visual check on the demo",
    )
    act = _Act(
        kind="run_command",
        command="chromium --headless --dump-dom file:///tmp/site/index.html",
    )
    assert check_chrome_file_smoke(state, "run_command", act).suppress is False


def test_browser_star_tools_not_suppressed_by_chrome_smoke_guard():
    state = TurnGuardState(tiny_workspace=True, implement_success_seen=True)
    verdict = check_chrome_file_smoke(
        state, "browser_navigate", _Act(kind="browser_navigate"),
    )
    assert verdict.suppress is False


def test_post_implement_allowance_env_override(monkeypatch):
    monkeypatch.setenv("HARNESS_POST_IMPLEMENT_TOOL_ALLOWANCE", "2")
    assert post_implement_tool_allowance() == 2
    budget = IterationBudget(cap=25, used=5)
    state = TurnGuardState(iteration_budget=budget)
    clamp_post_implement_iteration_budget(state)
    assert budget.cap == 7


def test_tiny_foreground_vs_nested_implement_budget(tmp_path, monkeypatch):
    """Foreground tiny pilots tighten to 12; nested implement workers do not."""
    monkeypatch.delenv("HARNESS_PILOT_TOOL_BUDGET", raising=False)
    monkeypatch.delenv("HARNESS_TURN_BUDGET", raising=False)
    monkeypatch.delenv("HARNESS_TINY_WORKSPACE_TOOL_BUDGET", raising=False)
    (tmp_path / "app.js").write_text("console.log(1);\n", encoding="utf-8")

    foreground = new_turn_guard_state("polish the demo", repo_path=str(tmp_path))
    assert foreground.tiny_workspace is True
    assert foreground.nested_implement is False
    assert foreground.iteration_budget is not None
    assert foreground.iteration_budget.cap == TINY_WORKSPACE_TOOL_BUDGET_DEFAULT

    nested = new_turn_guard_state(
        "IMPLEMENT TASK: polish app.js",
        repo_path=str(tmp_path),
        nested_implement=True,
    )
    assert nested.tiny_workspace is True
    assert nested.nested_implement is True
    assert nested.iteration_budget is not None
    assert nested.iteration_budget.cap == TURN_TOOL_BUDGET_DEFAULT
    assert turn_tool_budget_cap(str(tmp_path), nested_implement=True) == TURN_TOOL_BUDGET_DEFAULT


def test_nested_implement_edit_first_blocks_exploration_before_write():
    state = new_turn_guard_state("IMPLEMENT TASK: fix app.js", nested_implement=True)
    assert state.nested_implement is True

    # Broad exploration is blocked before any edit.
    for kind in ("list_dir", "search_files", "run_ipython", "search_codegraph"):
        verdict = check_edit_first(state, kind, _Act(kind=kind, path="."))
        assert verdict.suppress is True, kind
        assert verdict.reason == "edit_first"

    # Target reads are allowed up to the edit-first allowance.
    for i in range(EDIT_FIRST_READ_ALLOWANCE_DEFAULT):
        act = _Act(kind="read_file", path=f"app{i}.js")
        assert check_edit_first(state, "read_file", act).suppress is False
        record_action_execution(state, "read_file", act)

    blocked = check_edit_first(
        state, "read_file", _Act(kind="read_file", path="extra.js"),
    )
    assert blocked.suppress is True
    assert blocked.reason == "edit_first"

    # A write clears the gate; further reads are allowed by edit-first.
    record_action_execution(
        state, "edit_file", _Act(kind="edit_file", path="app.js"),
    )
    assert state.edit_seen is True
    assert check_edit_first(
        state, "read_file", _Act(kind="read_file", path="app.js"),
    ).suppress is False


def test_nested_implement_edit_first_wired_into_pilot_guards():
    state = TurnGuardState(nested_implement=True)
    verdict = check_pilot_guards(
        state, "list_dir", _Act(kind="list_dir", path="."),
    )
    assert verdict.suppress is True
    assert verdict.reason == "edit_first"


def test_successful_implement_stops_redundant_parent_validation(monkeypatch):
    """Post-implement clamp + chrome smoke stay honest after a real patch."""
    monkeypatch.delenv("HARNESS_POST_IMPLEMENT_TOOL_ALLOWANCE", raising=False)
    budget = IterationBudget(cap=25, used=8)
    state = TurnGuardState(iteration_budget=budget, tiny_workspace=True)
    note_implement_success_from_job_result(
        state,
        {
            "applied": True,
            "acceptance": "passed",
            "files": ["app.js"],
            "has_patch_art": True,
            "worker_provenance": {"worktree_diff_empty": False},
        },
        {"role": "implement"},
    )
    assert state.implement_success_seen is True
    assert budget.remaining == POST_IMPLEMENT_TOOL_ALLOWANCE_DEFAULT
    chrome = check_chrome_file_smoke(
        state,
        "run_command",
        _Act(command="chromium --headless --dump-dom file:///tmp/index.html"),
    )
    assert chrome.suppress is True
    assert chrome.reason == "chrome_file_smoke"


@pytest.mark.parametrize("kind,args", [
    ("wait", {"job_id": "job_abc", "seconds": 30}),
    ("run_ipython", {"code": "open('main.py', 'w').write('x')"}),
    ("run_implement", {"goal": "edit main.py"}),
])
def test_read_after_a_call_that_can_change_files_runs_again(kind, args):
    """A worker can write main.py during a wait. A replay of the earlier
    read gave the pilot the text from before the wait."""
    from harness.pilot_guards import record_successful_result

    state = new_turn_guard_state()
    read = _Act(kind="read_file", path="main.py")
    record_action_execution(state, "read_file", read)
    record_successful_result(state, "read_file", read, "(read_file main.py returned)\nold")
    assert check_loop_guard(state, "read_file", read).replay is True

    record_action_execution(state, kind, _Act(kind=kind, arguments=args))
    assert check_loop_guard(state, "read_file", read).suppress is False


@pytest.mark.parametrize("kind,field,values", [
    ("search_state", "scheme", ("job", "spill")),
    ("search_state", "max_results", (50, 200)),
    ("search_archive", "source", ("cursor", "claude")),
    ("search_tools", "limit", (10, 40)),
])
def test_a_search_with_another_filter_is_another_search(kind, field, values):
    from harness.pilot import PilotAction

    keys = {normalize_action_args(kind, PilotAction(kind=kind, query="x", arguments=args))
            for args in ({}, {field: values[0]}, {field: values[1]})}
    assert len(keys) == 3


def test_a_flow_restart_with_more_steps_is_another_call():
    from harness.pilot import PilotAction

    keys = {normalize_action_args("flow_control", PilotAction(
        kind="flow_control", run_id="r", control="restart", extra_steps=steps)) for steps in (0, 5, 500)}
    assert len(keys) == 3


# Arguments that do not make another call. A delegation starts one time for
# each goal in a turn, and the others are notes for the reader.
_NOT_IN_THE_KEY = {
    "run_command": {"description"},
    "run_swarm": {"worker_mode", "reasoning_effort", "acceptance_criteria", "prior_findings"},
    "run_implement": {"reasoning_effort"},
    "run_parallel": {"reasoning_effort", "acceptance_criteria"},
    "run_flow": {"goal"},
    "flow_control": {"reason"},
}


def _sample(name, schema, n):
    if schema.get("enum"):
        return schema["enum"][n % len(schema["enum"])]
    kind = schema.get("type")
    if kind in ("integer", "number"):
        return 2 + n
    if kind == "boolean":
        return bool(n)
    if kind == "array":
        return [_sample(name, schema.get("items") or {}, n)]
    if kind == "object":
        fields = schema.get("properties") or {"field": {}}
        return {key: _sample(key, value, n) for key, value in fields.items()}
    return f"{name}{n}"


def test_each_argument_of_each_tool_makes_another_call():
    from harness.pilot import PilotError, _tool_name_to_action, build_tools_schema

    def key(name, arguments):
        try:
            act = _tool_name_to_action(name, arguments)
        except PilotError:  # Two arguments that exclude each other.
            return None
        return normalize_action_args(act.kind, act)

    ignored = {}
    for tool in build_tools_schema(include_search_tools=True):
        name, schema = tool["function"]["name"], tool["function"]["parameters"]
        fields = schema.get("properties") or {}
        needed = {field: _sample(field, fields[field], 0) for field in schema.get("required") or []}
        every = {field: _sample(field, value, 0) for field, value in fields.items()}
        for field, value in fields.items():
            pairs = [[key(name, {**base, field: _sample(field, value, n)}) for n in (0, 1)] for base in (needed, every)]
            pairs = [pair for pair in pairs if None not in pair]
            assert pairs, (name, field)
            if all(one == two for one, two in pairs):
                ignored.setdefault(name, set()).add(field)
    assert ignored == _NOT_IN_THE_KEY


def test_a_command_can_run_again_with_more_time():
    from harness.pilot import PilotAction

    state = TurnGuardState()
    first = PilotAction(kind="run_command", command="make", timeout_s=5)
    record_action_execution(state, "run_command", first)
    assert check_loop_guard(state, "run_command", first).suppress
    assert not check_loop_guard(state, "run_command", PilotAction(kind="run_command", command="make", timeout_s=60)).suppress
    assert not check_loop_guard(state, "run_command", PilotAction(kind="run_command", command="make", background=True)).suppress
