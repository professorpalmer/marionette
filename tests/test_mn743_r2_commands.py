"""Confirmed faults of round 2: command files, quality gate."""
from __future__ import annotations

import sys

import pytest

from harness.command_store import CommandStore
from harness.quality_gate import QualityGateRunner


@pytest.mark.parametrize("raw, shown", [
    # Two parts with quotes: the outer quotes are no pair.
    ('"Fix" and "Test"', '"Fix" and "Test"'),
    ("'Fix' and 'Test'", "'Fix' and 'Test'"),
    ("'Don't' and 'Do'", "'Don't' and 'Do'"),
    ('"Fix""Test"', '"Fix""Test"'),
    ('"Fix" and "-v"', '"Fix" and "-v"'),
    # One pair around the text.
    ('"Fix it"', "Fix it"),
    ("'Don't stop'", "Don't stop"),
    ("'Review the users' changes'", "Review the users' changes"),
    ("'Merge the users' and the teams' changes'", "Merge the users' and the teams' changes"),
    ('"Run the "fast" tests"', 'Run the "fast" tests'),
    ('"Use "-v" here"', 'Use "-v" here'),
    (r'"Say \"hi\" now"', r'Say \"hi\" now'),
])
def test_a_description_loses_only_one_pair_of_quotes(tmp_path, raw, shown):
    (tmp_path / "cmd.md").write_text(f"description: {raw}\nDo it", encoding="utf-8")
    assert CommandStore(global_dir=str(tmp_path)).get("cmd").description == shown


@pytest.mark.parametrize("missing_folder", [False, True])
def test_a_gate_without_a_workspace_runs_again_after_a_failure(tmp_path, missing_folder):
    flag, folder = tmp_path / "fixed", tmp_path / "work"
    script = tmp_path / "gate.py"
    script.write_text(f"import os, sys\nsys.exit(not os.path.exists({str(flag)!r}))\n", encoding="utf-8")
    runner = QualityGateRunner(cmds=[f'"{sys.executable}" "{script}"'], max_attempts=3)
    cwd = str(folder) if missing_folder else ""

    outcomes = [runner.run(cwd).outcome, runner.run(cwd).outcome]
    flag.write_text("", encoding="utf-8")
    folder.mkdir()
    outcomes.append(runner.run(cwd).outcome)
    assert outcomes == ["failed", "failed", "passed"]


def test_a_gate_without_a_workspace_stops_at_its_budget():
    runner = QualityGateRunner(cmds=[f'"{sys.executable}" -c "raise SystemExit(1)"'], max_attempts=2)
    assert [runner.run("").outcome for _ in range(3)] == ["failed", "budget_halt", "budget_halt"]
