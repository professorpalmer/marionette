"""Regression tests for the bugs that the release audit of v0.9.710 confirmed in the harness exec report."""
from __future__ import annotations

import pytest

from harness import exec_report


@pytest.mark.parametrize("command", [
    'git commit -m "fix; pytest passes"',
    'echo "a && pytest"',
    "grep 'x|pytest' .",
    "ls | wc -l",
    "echo \\\n  pytest",
])
def test_a_check_word_inside_quotes_is_not_a_check(command):
    assert not exec_report.is_check_command(command)


@pytest.mark.parametrize("command", [
    "timeout -k 5 600 pytest -q",
    "timeout -s KILL 600 pytest",
    "timeout --kill-after=5 600 pytest",
    "nice -n 5 pytest",
    "sudo -E pytest",
    "time -p pytest -q",
    "npx -y jest",
    "env -u X pytest",
    ".venv\\Scripts\\pytest.exe -q",
    "cd x && pytest",
])
def test_a_check_behind_a_wrapper_with_options_is_a_check(command):
    assert exec_report.is_check_command(command)


def test_the_turn_cost_holds_the_new_worker_cost():
    class Session:
        _worker_cost_usd = 1.25
        _meter_state = {"cost": 0.5, "cost_known": True, "base": (0, 0, 0, 1.0)}

    report = exec_report.ExecReport()
    report.note_turn(Session())
    assert report.build()["usage"]["cost_usd"] == 0.75


def test_a_multi_line_command_stays_in_its_list_item():
    report = {"verdict": "checked", "checks": [{"command": "pytest \\\n  -q", "exit_code": 0}],
              "commands": [{"command": "echo `a`\nls", "exit_code": 0}], "files_changed": []}
    lines = exec_report.render_markdown(report).splitlines()
    checks = lines[lines.index("## Checks") + 1]
    assert checks == "- `pytest \\   -q`: exit 0"
    commands = lines[lines.index("## Commands") + 1]
    assert commands == "- ``echo `a` ls``: exit 0"


@pytest.mark.parametrize("command", [
    'FOO="a b" pytest',
    "env BAR='x y' pytest -q",
    "python -m \\\npytest",
    "uv run --frozen pytest -q",
    "uv run --with pytest-xdist pytest -q",
    "sudo -r role -t type pytest",
    '"C:\\Program Files\\Python\\python.exe" -m pytest',
])
def test_a_check_after_quotes_runner_options_or_a_line_continuation_is_a_check(command):
    assert exec_report.is_check_command(command)


@pytest.mark.parametrize("command, check", [
    ("uv run -P requests pytest", True),
    ("uv run --exclude-newer 2026-01-01 pytest -q", True),
    ("uv run python script.py --name pytest", False),
    ("make -C 'my test' build", False),
    ("make -C 'my dir' test", True),
])
def test_runner_option_values_and_quoted_words(command, check):
    assert exec_report.is_check_command(command) is check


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


def test_a_check_piped_into_tail_gives_check_unknown_not_checked():
    timeline = [
        {"type": "edit"},
        {"type": "command", "command": "pytest -q | tail -3", "exit_code": 0, "check": True,
         "exit_known": exec_report.check_exit_known("pytest -q | tail -3")},
    ]
    verdict, field = exec_report.verdict_for(timeline)
    assert verdict == "check_unknown"
    assert field["exit_is_check"] is False
    line = exec_report.verdict_line({"verdict": verdict, "checked_after_last_edit": field})
    assert "not of the check" in line


@pytest.mark.parametrize("command", ["python -X dev -m pytest", "python -W error -m pytest -q"])
def test_a_python_option_with_a_value_before_m_pytest_is_a_check(command):
    assert exec_report.is_check_command(command)


@pytest.mark.parametrize("command", ["ls |& pytest", "pytest # run; echo x", "pytest >| out.txt"])
def test_the_exit_of_these_lines_is_the_exit_of_the_check(command):
    assert exec_report.check_exit_known(command)


def test_a_comment_and_a_clobber_redirect_make_no_command():
    assert exec_report._segments("echo x >| f") == ["echo x >| f"]
    assert not exec_report.is_check_command("echo a # pytest")


def test_the_verdict_line_is_one_line():
    line = exec_report.verdict_line(
        {"verdict": "checked", "checked_after_last_edit": {"ran": True, "command": "cd x &&\npytest", "exit_code": 0}})
    assert "\n" not in line


@pytest.mark.parametrize("command, known", [
    ("echo $(true; pytest -q)", False),
    ("pytest -q $(git ls-files | head -1)", True),
    ("pytest -q `git ls-files | head -1`", True),
])
def test_a_command_substitution_stays_in_its_command(command, known):
    assert exec_report.check_exit_known(command) is known


def test_a_line_continuation_inside_a_word_joins_the_word():
    assert exec_report._segments("pyt\\\nest -q") == ["pytest -q"]


def test_a_substitution_inside_double_quotes_with_its_own_quotes_stays_whole():
    assert exec_report._segments('echo "$(printf "a;b")"; pytest') == ['echo "$(printf "a;b")"', " pytest"]
    assert exec_report.check_exit_known('pytest -k "$(echo "a;b")"')


def test_an_escaped_backtick_inside_backticks_does_not_close_them():
    assert exec_report._segments("echo `echo \\`a;b\\``; pytest") == ["echo `echo \\`a;b\\``", " pytest"]


def test_a_hash_after_an_escaped_space_is_not_a_comment():
    assert exec_report._segments("echo a\\ #b; pytest") == ["echo a\\ #b", " pytest"]
    assert exec_report._segments("echo a #b; pytest") == ["echo a "]
