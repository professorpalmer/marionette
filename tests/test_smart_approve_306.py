"""v0.9.306: persistent allowlist, turn identity, smart_approve verdicts."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest


from harness.approval_identity import approval_turn, get_approval_turn_id
from harness.command_allowlist import (
    ALLOWLIST_FILENAME,
    allowlist_add,
    allowlist_contains,
    allowlist_entries,
    allowlist_remove,
)
from harness.command_policy import classify_command, suggested_amendment
from harness.smart_approve import smart_approve


def test_allowlist_persists_under_harness_state_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    cmd = "pytest tests/test_smart_approve_306.py"
    assert allowlist_contains(cmd) is False
    assert allowlist_add(cmd) is True
    path = tmp_path / ALLOWLIST_FILENAME
    assert path.is_file()
    # New reader (fresh load) still sees the command.
    assert allowlist_contains(cmd) is True
    (entry,) = allowlist_entries()
    assert entry["command"] == cmd
    # Isolation: a second state dir does not inherit.
    other = tmp_path / "other"
    other.mkdir()
    assert allowlist_contains(cmd, state_dir=str(other)) is False
    assert allowlist_remove(entry["id"]) is True
    assert allowlist_contains(cmd) is False


def test_a_list_of_one_time_approvals_from_an_older_version_allows_nothing(tmp_path: Path) -> None:
    old = {"version": 1, "entries": [{"command": "ssh prod reboot", "workspace_root": ""}]}
    (tmp_path / ALLOWLIST_FILENAME).write_text(json.dumps(old), encoding="utf-8")
    assert allowlist_contains("ssh prod reboot", state_dir=str(tmp_path)) is False



def test_smart_approve_amendment_then_pending() -> None:
    force = "git push --force origin main"
    assert suggested_amendment(force)
    assert smart_approve(force)["action"] == "amend"
    ssh = "ssh prod reboot"
    assert classify_command(ssh).danger is True
    assert suggested_amendment(ssh) is None
    assert smart_approve(ssh)["action"] == "pending"


def test_an_always_approval_reads_turn_identity_and_goes_on_the_list(tmp_path: Path) -> None:
    from harness.command_approval_identity import ApprovalExpectation
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    state_dir = str(tmp_path / "st")
    session = ConversationalSession(HarnessConfig(repo=str(tmp_path), state_dir=state_dir))
    session.harness_session_id = "session-a"
    cmd = "ssh prod reboot"
    cmd_hash = hashlib.sha256(cmd.encode()).hexdigest()
    pending = session.register_pending_command_approval(
        command=cmd, command_hash=cmd_hash, action_id="call-1",
    )
    workspace = pending["workspace_root"]
    assert smart_approve(cmd, state_dir=state_dir, workspace_root=workspace)["action"] == "pending"

    with approval_turn("t-42"):
        result = session.decide_command_approval(
            command_hash=cmd_hash,
            workspace_root=workspace,
            expected=ApprovalExpectation(pending["action_id"], pending["approval_id"]),
            approve=True,
            always=True,
        )

    assert result["turn_id"] == "t-42"
    assert result["command"] == cmd
    assert get_approval_turn_id() is None
    assert allowlist_contains(cmd, state_dir=state_dir, workspace_root=workspace)
    assert smart_approve(cmd, state_dir=state_dir, workspace_root=workspace)["action"] == "approve"


def test_an_entry_from_an_encrypted_session_is_not_in_plain_text(tmp_path: Path, monkeypatch) -> None:
    pytest.importorskip("cryptography")
    from harness import seal

    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    master = b"k" * 32
    config = Path(seal.config_path())
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"key_id": seal.key_id(master).hex(), "enabled": True}), encoding="utf-8")
    seal.unlock(master)
    try:
        assert allowlist_add("ssh private-host reboot", workspace_root="/work", sealed=True)
        assert b"private-host" not in (tmp_path / ALLOWLIST_FILENAME).read_bytes()
        assert allowlist_contains("ssh private-host reboot", workspace_root="/work")
        assert [row["command"] for row in allowlist_entries()] == ["ssh private-host reboot"]
        assert not allowlist_contains("ssh private-host reboot"), "no folder is not each folder"
        seal.lock()
        assert not allowlist_contains("ssh private-host reboot", workspace_root="/work")
    finally:
        seal.lock()
