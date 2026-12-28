"""The pilot learns that ``run_command`` is cmd.exe on Windows."""
from __future__ import annotations


from harness.command_hints import command_failure_hint


def _missing(name):
    return "'%s' is not recognized as an internal or external command,\noperable program or batch file.\n" % name



def test_an_unknown_program_and_a_translated_message():
    assert "where cargo" in command_failure_hint("cargo test", 1, _missing("cargo"))
    assert "9009" in command_failure_hint("cargo test", 9009, "nicht gefunden")
