"""Live-path validation for v0.9.215 kernel features.

These go through ConversationalSession.send / the session-control API — not
just the isolated helpers — so a disconnected module cannot go green.
"""
from __future__ import annotations

import json

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.task_profile import MICRO
from harness.task_receipt import load_receipts
from harness.task_transaction import as_dict
from harness.tool_requirement import SoftToolRequirement


class _FakePilotWithActions:
    name = "fake_actions"

    def __init__(self, actions):
        self.actions = actions
        self.calls = 0

    def chat(self, messages, tools=None, system=None):
        from pmharness.drivers.openai_compat import DriverResponse

        self.calls += 1
        if self.calls == 1:
            txt = json.dumps({"say": "Executing actions.", "actions": self.actions})
        else:
            txt = json.dumps({"say": "Done.", "actions": []})
        return DriverResponse(text=txt, tokens_out=10, latency_ms=1.0)


def _session(tmp_path, *, repo=None, auto_verify=False, task_profile="auto"):
    cfg = HarnessConfig(
        driver="stub-oracle-v2",
        state_dir=str(tmp_path / "state"),
        repo=str(repo or (tmp_path / "repo")),
        auto_verify=auto_verify,
        task_profile=task_profile,
    )
    (tmp_path / "repo").mkdir(exist_ok=True)
    (tmp_path / "state").mkdir(exist_ok=True)
    s = ConversationalSession(cfg)
    s.harness_session_id = "live-215"
    return s



def test_send_write_notes_transaction_reminds_and_receipt(tmp_path):
    s = _session(tmp_path, auto_verify=False)
    s.pilot = _FakePilotWithActions([
        {"kind": "write_file", "path": "note.txt", "content": "hello"},
    ])
    events = list(s.send("typo in README.md"))
    written = tmp_path / "repo" / "note.txt"
    assert written.is_file()
    assert written.read_text(encoding="utf-8") == "hello"

    tx = as_dict(s._task_tx)
    assert any(str(p).endswith("note.txt") for p in tx.get("files") or [])
    assert tx["phase"] in ("acting", "verifying", "done")

    remind = SoftToolRequirement.remind_message()
    assert any(
        h.get("role") == "user" and remind in (h.get("content") or "")
        for h in s._history
    )

    rows = load_receipts(s.config.state_dir, limit=5)
    assert rows
    rec = rows[-1]
    assert rec["profile"] == MICRO
    assert rec.get("changed_files")
    assert rec.get("verification") in ("skipped", "unverified")



@pytest.mark.parametrize("command,verdict,phase", [
    # The shell short-circuits, so the outer exit is the first command's;
    # "pytest" makes the text a verify command.
    ("true || pytest", "pass", "done"),
    ("false && pytest", "fail", "verifying"),
])
def test_verify_command_verdict_follows_exit_code(tmp_path, command, verdict, phase):
    s = _session(tmp_path, auto_verify=False)
    s.pilot = _FakePilotWithActions([
        {"kind": "write_file", "path": "note.txt", "content": "hello"},
        {"kind": "run_command", "command": command},
    ])
    list(s.send("typo in README.md"))
    tx = as_dict(s._task_tx)
    assert tx["verification"] == verdict
    assert tx["phase"] == phase
    assert load_receipts(s.config.state_dir, limit=1)[-1].get("verification") == verdict
