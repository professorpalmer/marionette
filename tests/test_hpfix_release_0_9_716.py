"""Faults that the v0.9.716 release audit confirmed in the process view work.

Each test fails on the code before the fix.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness import command_live
from harness.command_jobs import COMMAND_JOB_KIND, backgrounded_receipt
from harness.command_preflight import unbounded_scan_reason


@pytest.fixture(autouse=True)
def _clean_registry():
    command_live.clear_for_tests()
    yield
    command_live.clear_for_tests()



def test_a_receipt_for_a_job_that_already_ended_keeps_its_end():
    row = {"id": "j1", "status": "timeout", "exit_code": 124, "job_kind": COMMAND_JOB_KIND}
    session = SimpleNamespace(get_local_job=lambda jid: dict(row) if jid == "j1" else None)
    receipt = backgrounded_receipt(session, "j1")
    assert receipt["status"] == "timeout"
    assert receipt["moved_to_background"] is True



@pytest.mark.parametrize(
    "command",
    [
        'grep -r ";" ~',
        'grep -r "|" ~',
        "(grep -r x ~)",
        "echo $(grep -r x ~)",
        "sudo --user root grep -r x ~",
        "sudo FOO=1 grep -r x ~",
    ],
)
def test_quotes_subshells_and_wrapper_forms_do_not_hide_a_scan(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize("command", ['grep -rn "/Users" src', "grep -r / src", 'rg "~" src'])
def test_a_search_pattern_is_not_a_scan_target(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "ack -r foo ~",
        "ag -r foo ~",
        'grep -r x "\\\n~"',
        'echo ">"& grep -r x ~',
        "sudo -R /jail grep -r x /",
        "env -P /usr/bin grep -r x /",
        "rg --files ~",
    ],
)
def test_round_three_scans_are_seen(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize(
    "command",
    ["grep -rnA 3 / src", "true # ; grep -r x ~", "tree -L2 ~", "rg -d2 foo ~"],
)
def test_round_three_scoped_commands_are_not_scans(command):
    assert unbounded_scan_reason(command) is None



@pytest.mark.parametrize("command", ["grep -r x 'C:\\..'", "grep -r x C:/Users/../.."])
def test_round_eleven_dotdot_above_a_drive_root_is_the_root(command):
    assert unbounded_scan_reason(command)



@pytest.mark.parametrize(
    "command",
    [
        "find -L / -name x",
        "fd foo --search-path /",
        "fd . / -x ls -d",
        "grep -r 2&>/dev/null ~",
        "grep --recursiv foo /",
    ],
)
def test_round_fifteen_scans_are_seen(command):
    assert unbounded_scan_reason(command)



@pytest.mark.parametrize(
    "command", ["grep -r foo '~'", "grep -r foo \\~", "ls -Rd ~", "ls --dereference ~"],
)
def test_round_sixteen_scoped_commands_are_not_refused(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize(
    "command",
    [
        'grep -r x "\\$HOME"',
        'grep -r x ""~',
        "rg --engine pcre2 ~",
        "grep -r -d skip x ~",
    ],
)
def test_round_seventeen_scoped_commands_are_not_refused(command):
    assert unbounded_scan_reason(command) is None
