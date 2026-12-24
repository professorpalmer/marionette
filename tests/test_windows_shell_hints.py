"""The pilot learns that ``run_command`` is cmd.exe on Windows."""
from __future__ import annotations

import pytest

from harness import pilot, task_container
from harness.command_hints import command_failure_hint


def _missing(name):
    return "'%s' is not recognized as an internal or external command,\noperable program or batch file.\n" % name


@pytest.mark.parametrize("name, use", [("ls", "dir"), ("cat", "type"), ("which", "where")])
def test_a_posix_program_names_its_cmd_equivalent(name, use):
    hint = command_failure_hint("%s x" % name, 1, _missing(name))
    assert "cmd.exe" in hint and use in hint


def test_a_missing_grep_is_not_read_as_no_match():
    assert "findstr" in command_failure_hint("grep x file", 1, _missing("grep"))
    assert command_failure_hint("grep x file", 1, "") is None


def test_an_unknown_program_and_a_translated_message():
    assert "where cargo" in command_failure_hint("cargo test", 1, _missing("cargo"))
    assert "9009" in command_failure_hint("cargo test", 9009, "nicht gefunden")


def _run_command_text():
    for tool in pilot.build_tools_schema():
        if tool["function"]["name"] == "run_command":
            return tool["function"]["description"]
    raise AssertionError("no run_command tool")


def test_the_schema_names_the_shell_on_windows_only(monkeypatch):
    monkeypatch.setattr(pilot.sys, "platform", "darwin")
    assert "cmd.exe" not in _run_command_text()
    monkeypatch.setattr(pilot.sys, "platform", "win32")
    assert "cmd.exe" in _run_command_text()
    monkeypatch.setattr(task_container, "active", lambda: True)
    assert "cmd.exe" not in _run_command_text()
