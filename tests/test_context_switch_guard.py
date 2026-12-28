"""Hermetic tests for the context-switch destructive-command latch."""
from harness.command_policy import classify_command, guard_destructive_command
from harness.context_switch_guard import (
    confirm_workspace,
    is_armed,
    note_switch,
)


DANGER = "rm -rf /tmp/marionette-scratch"
SAFE = "ls -la"



def test_arm_blocks_danger_until_confirm():
    assert classify_command(DANGER).danger is True
    assert is_armed() is False
    note_switch("session", "/old/repo", "/new/repo")
    assert is_armed() is True
    blocked = guard_destructive_command(DANGER)
    assert blocked.danger is True
    # Classify category wins; latch must not rewrite remote-shell / rm / etc.
    assert blocked.category == classify_command(DANGER).category
    assert blocked.category != "context-switch-unconfirmed"
    assert is_armed() is True

    confirm_workspace("/new/repo")
    assert is_armed() is False
    allowed = guard_destructive_command(DANGER)
    assert allowed.danger is True
    assert allowed.category != "context-switch-unconfirmed"
    assert allowed.category == classify_command(DANGER).category
