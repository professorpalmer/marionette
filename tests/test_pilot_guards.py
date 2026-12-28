"""Tests for harness/pilot_guards.py — loop breaker, swarm gate, delegate gate, budget."""
from __future__ import annotations

from dataclasses import dataclass, field

from types import SimpleNamespace

import pytest

from harness.pilot_guards import (
    DELEGATE_THRESHOLD,
    EDIT_FIRST_READ_ALLOWANCE_DEFAULT,
    IterationBudget,
    POST_IMPLEMENT_DIAGNOSIS_ALLOWANCE_DEFAULT,
    POST_IMPLEMENT_TOOL_ALLOWANCE_DEFAULT,
    SWARM_GATE_FULL_REDIRECT_CAP,
    TurnGuardState,
    apply_session_pending_swarm_mandate,
    check_backend_restart,
    check_chrome_file_smoke,
    check_delegate_gate,
    check_edit_first,
    check_implement_unverified_retry,
    check_iteration_budget,
    check_loop_guard,
    check_pilot_guards,
    check_swarm_gate,
    clear_session_pending_swarm_mandate,
    guards_active,
    is_backend_restart_command,
    is_exploration_command,
    is_local_handoff_command,
    is_native_exploration,
    is_puppetmaster_cli_command,
    is_swarm_gate_blocked_exploration,
    job_result_shows_implement_success,
    mid_turn_restart_blocked,
    new_turn_guard_state,
    normalize_action_args,
    note_implement_success_from_job_result,
    note_kernel_recovery_from_result,
    parse_puppetmaster_cli_launch,
    record_action_execution,
    record_native_workspace_mutation,
    session_pending_swarm_active,
    session_pending_swarm_goal,
    translate_puppetmaster_cli_action,
    user_requests_browser_qa,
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



def test_subprocess_mention_does_not_require_a_swarm():
    from harness.pilot_guards import swarm_policy_for_message

    message = "No? I added all of this between .499 > .500"
    assert swarm_policy_for_message(message) == "solo"
    message += "\n# On Windows, default every subprocess to a hidden console"
    assert swarm_policy_for_message(message) == "solo"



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


def test_turn_tool_budget_default_hermetic_after_import_time_value(monkeypatch):
    """An ambient HARNESS_PILOT_TOOL_BUDGET must not bake into TURN_TOOL_BUDGET_DEFAULT.

    Reload with env=25 (simulating Settings at import), then delenv: the default
    of no limit must return, matching conftest isolation.
    """
    import importlib

    import harness.pilot_guards as pilot_guards

    monkeypatch.setenv("HARNESS_PILOT_TOOL_BUDGET", "25")
    importlib.reload(pilot_guards)
    try:
        assert pilot_guards.TURN_TOOL_BUDGET_DEFAULT == 0
        monkeypatch.delenv("HARNESS_PILOT_TOOL_BUDGET", raising=False)
        monkeypatch.delenv("HARNESS_TURN_BUDGET", raising=False)
        assert pilot_guards.turn_tool_budget_cap() == 0
        assert pilot_guards.iteration_budget_enabled() is False
        state = pilot_guards.new_turn_guard_state("do a thing")
        assert state.iteration_budget is None
        for n in range(200):
            act = _Act(kind="read_file", path=f"{n}.md")
            assert not pilot_guards.check_iteration_budget(state, "read_file", act).suppress
            pilot_guards.record_action_execution(state, "read_file", act)
    finally:
        monkeypatch.delenv("HARNESS_PILOT_TOOL_BUDGET", raising=False)
        monkeypatch.delenv("HARNESS_TURN_BUDGET", raising=False)
        importlib.reload(pilot_guards)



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



def test_iteration_budget_consume():
    budget = IterationBudget(cap=2)
    assert budget.consume() is True
    assert budget.used == 1
    assert budget.remaining == 1
    assert budget.consume() is True
    assert budget.consume() is False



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



def test_heredoc_write_is_not_exploration():
    command = (
        "cat > harness/build_canaries.py <<'EOF'\n"
        "def find_all():\n"
        "    which = 'not a probe'\n"
        "EOF"
    )
    assert is_exploration_command(command) is False
    assert is_native_exploration("run_command", _Act(command=command)) is False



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



_CD_PUPPETMASTER_REDIRECT = "cd ~/Projects/Puppetmaster 2>/dev/null && echo hi"
_PUPPETMASTER_PLAYBOOK_PROBE = (
    'cd ~/Projects && echo "=== puppetmaster-playbook ===" && find puppetmaster-playbook'
)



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



def test_check_pilot_guards_blocks_exhausted_run_implement():
    state = TurnGuardState(last_implement_exhausted=True)
    act = _Act(kind="run_implement", goal="retry the same polish")
    verdict = check_pilot_guards(state, "run_implement", act)
    assert verdict.suppress is True
    assert verdict.reason == "implement_exhausted"



def test_analysis_ok_is_not_implement_success():
    res = {
        "applied": False,
        "analysis_ok": True,
        "has_patch_art": False,
        "worker_provenance": {"worktree_diff_empty": True},
    }
    assert job_result_shows_implement_success(res, {"role": "analysis"}) is False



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



# Arguments that do not make another call. A delegation starts one time for
# each goal in a turn, and the others are notes for the reader.
_NOT_IN_THE_KEY = {
    "run_command": {"description"},
    "run_swarm": {"reasoning_effort", "acceptance_criteria", "prior_findings"},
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
