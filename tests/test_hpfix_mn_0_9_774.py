"""Faults that the release audit of v0.9.774 found."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest


def test_a_refused_swarm_is_no_order():
    from harness.pilot_guards import _delegation_signals, swarm_policy_for_message

    for text in ("Please never run_swarm", "do not use run_parallel here", "don't call run_implement"):
        assert _delegation_signals(text) == (True, False), text
    for text in ("Never use 5 workers", "do not use three workers", "don't start more than 16 workers"):
        assert _delegation_signals(text) == (False, False), text
        assert swarm_policy_for_message(text) == "solo"
    assert _delegation_signals("don't use 5 workers, use 16 workers") == (False, True)
    assert _delegation_signals("run_swarm over the shop") == (False, True)


def test_one_goal_for_two_repos_is_two_jobs(tmp_path):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from harness.send_loop_dispatch import _objective_claim

    one, two = tmp_path / "one", tmp_path / "two"
    for repo in (one, two):
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
    s = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(one)))
    here, same, other = (_objective_claim(s, "Fix the parser", target) for target in ("", str(one), str(two)))
    assert here == same == "Fix the parser" != other
    assert s._claim_objective(here) and not s._claim_objective(same) and s._claim_objective(other)
    assert _objective_claim(s, "Fix the parser", str(two) + "/") == other
    s._release_objective(other)
    assert s._claim_objective(other) and not s._claim_objective(here)


def test_a_python_name_keeps_its_marks_in_a_title():
    from harness.sessions import derive_title

    assert derive_title("Fix __init__.py import") == "Fix __init__.py import"
    assert derive_title("Fix the **bold** and _soft_ parts") == "Fix the bold and soft parts"
    assert derive_title("Use _private and _other_ vars") == "Use _private and other vars"
    for text in ("Edit ~/.bashrc please", "Fix _private_helper now", "List *.py and *.md files"):
        assert derive_title(text) == text


def test_a_branch_name_can_hold_a_line_separator(tmp_path):
    from harness.git_workspace import workspace_branches
    from harness.workspaces import _origin_branch_names, list_workspaces

    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one"], check=True)
    names = ["a\u2028b", "main", "x\u00a0"]
    if any(subprocess.run([*git, "branch", name]).returncode for name in (names[0], names[2])):
        pytest.skip("this file system refuses the name")
    assert [b["name"] for b in workspace_branches(str(tmp_path), str(tmp_path))["branches"]] == names
    assert sorted(w["name"] for w in list_workspaces(str(tmp_path))) == names
    subprocess.run([*git, "update-ref", "refs/remotes/origin/dest\u00a0", "HEAD"], check=True)
    assert _origin_branch_names(str(tmp_path)) == {"dest\u00a0"}


def test_an_edit_goal_is_no_review():
    from harness.pilot_guards import is_read_only_analysis_goal as read_only

    for goal in ("Rewrite the review page in React", "Redesign the audit log view", "Review the shop and improve it",
                 "Build the review screen"):
        assert not read_only(goal), goal
    for goal in ("Review the change in shop.py", "Find ways to improve the parser", "Audit the build and design docs"):
        assert read_only(goal), goal


def test_a_title_ends_after_a_closing_quote():
    from harness.local_job_metadata import task_title

    assert task_title('Rename the "main." Then update docs') == 'Rename the "main."'
    assert task_title("Fix it ... Then more") == "Fix it"
    assert task_title("Use e.g.\n\nRedis for it") == "Use e.g"
    for gap in (" ", "\n", "\r\n  "):
        for mark in ("e.g.", "i.e.", "E.g."):
            assert task_title(f"Use a queue, {mark}{gap}a list. Then more") == f"Use a queue, {mark} a list"
            assert task_title(f"Use a queue, {mark}{gap}Redis. Then more") == f"Use a queue, {mark} Redis"
    assert task_title("Fix the parser of the\n\u00e9cran view. Then more") == "Fix the parser of the \u00e9cran view"


def test_nothings_wrong_is_no_correction():
    from harness.send_loop import SendLoopMixin

    me = SimpleNamespace(_total_tool_calls=3)
    assert not SendLoopMixin._is_correction(me, "Nothing's wrong here, looks good")
    assert SendLoopMixin._is_correction(me, "Everything's wrong here")


@pytest.mark.parametrize("whole", [False, True])
def test_a_failed_mcp_reload_shows_no_key(whole):
    from harness.send_loop import SendLoopMixin

    error = "connect failed Authorization: Bearer sk-abcdef1234567890abcdef1234567890"

    def reload():
        if whole:
            raise RuntimeError(error)
        return {"servers": {"srv": "error: " + error, "good": 3}}

    text = next(SendLoopMixin._dispatch_reload_mcp(SimpleNamespace(reload_mcp_tools=reload))).data["text"]
    assert "sk-abcdef" not in text and "connect failed" in text and (whole or "good=3" in text)


def test_the_same_skill_again_keeps_its_version(tmp_path):
    from harness.skill_store import Skill, SkillStore

    store = SkillStore(str(tmp_path))

    def add(body):
        store.save(Skill(name="Tidy", description="d", body=body, state="active"))
        return store.list("active")[0].version

    assert [add("one"), add("two"), add("two"), add("three")] == [1, 2, 2, 3]


def test_a_swarm_with_a_failed_worker_is_not_whole():
    from pmharness.bridge import require_whole

    require_whole(SimpleNamespace(unfinished_tasks=[]))
    require_whole(SimpleNamespace())  # Puppetmaster before 1.60.
    with pytest.raises(RuntimeError, match="incomplete tasks: explore t1 failed"):
        require_whole(SimpleNamespace(unfinished_tasks=["explore t1 failed (no key)"]))
