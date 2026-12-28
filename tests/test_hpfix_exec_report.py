"""Regression tests for the bugs that the release audit of v0.9.710 confirmed in the harness exec report."""
from __future__ import annotations

import pytest

from harness import exec_report



def test_the_turn_cost_holds_the_new_worker_cost():
    class Session:
        _worker_cost_usd = 1.25
        _meter_state = {"cost": 0.5, "cost_known": True, "base": (0, 0, 0, 1.0)}

    report = exec_report.ExecReport()
    report.note_turn(Session())
    assert report.build()["usage"]["cost_usd"] == 0.75



@pytest.mark.parametrize("command, check", [
    ('go "test x"', False),
    ("go '' test", False),
    ("uv run --with pytest python script.py", False),
    ("uv run --with pytest pytest -q", True),
])
def test_a_known_option_value_and_a_quoted_word_are_not_the_check(command, check):
    assert exec_report.is_check_command(command) is check


@pytest.mark.parametrize("command, known", [
    ("pytest -q", True),
    ("cd x && pytest -q", True),
    ("pytest -q 2>&1", True),
    ("pytest -q 2>&1 | tail -3", False),
    ("pytest -q || true", False),
    ("pytest -q; echo done", False),
    ("pytest -q &", False),
])
def test_check_exit_known(command, known):
    assert exec_report.check_exit_known(command) is known
