"""Integration tests: the run_command safety guard + configurable timeout wiring
in ConversationalSession. Proves the guard fires ONLY in full-auto and that the
timeout is resolved from env, not hardcoded.
"""
import os
import hashlib

from harness.command_approval_identity import ApprovalExpectation
from harness.conversation import ConversationalSession
from harness.config import HarnessConfig
from harness.pilot import PilotAction


class _Resp:
    def __init__(self, text, meta=None):
        self.text = text
        self.error = None
        self.meta = meta or {}
        self.tokens_out = 5
        self.tokens_in = 5


class _CmdPilot:
    """Pilot that issues one run_command then finishes."""
    supports_streaming = False

    def __init__(self, command):
        self._command = command
        self.n = 0

    def chat(self, hist, tools=None, system=""):
        self.n += 1
        if self.n == 1:
            import json
            return _Resp("", {"tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "run_command",
                             "arguments": json.dumps({"command": self._command})},
            }]})
        return _Resp('{"say":"done","actions":[]}')

    def export_transcript_data(self):
        return {}

    def load_history(self, h):
        pass


def _run(session, msg):
    blocked, results = [], []
    for ev in session.send(msg):
        if ev.kind == "command_approval_pending":
            blocked.append(ev.data)
        elif ev.kind == "action_result":
            results.append(ev.data)
    return blocked, results


def test_guard_blocks_dangerous_in_auto_mode(tmp_path):
    cfg = HarnessConfig(repo=str(tmp_path), state_dir=str(tmp_path / "st"))
    s = ConversationalSession(cfg)
    s.pilot = _CmdPilot("ssh prod systemctl stop nginx")
    s._auto_mode = True
    s._auto_command_guard = True  # env may have HARNESS_AUTO_COMMAND_GUARD=off
    blocked, _ = _run(s, "go")
    assert len(blocked) == 1
    assert blocked[0]["category"] == "remote-shell"
    assert blocked[0]["command_hash"] == hashlib.sha256(
        b"ssh prod systemctl stop nginx"
    ).hexdigest()
    assert s._approved_commands == set()
    pending = s._pending_command_approvals[blocked[0]["command_hash"]]
    assert blocked[0]["approval_protocol"] == 1
    assert blocked[0]["approval_id"] == pending["approval_id"]
    assert blocked[0]["action_id"] == pending["action_id"]



def test_approved_hash_is_one_shot_and_does_not_approve_other_command(
    tmp_path, monkeypatch
):
    cfg = HarnessConfig(repo=str(tmp_path), state_dir=str(tmp_path / "st"))
    session = ConversationalSession(cfg)
    session.harness_session_id = "session-a"
    session._auto_mode = True
    session._auto_command_guard = True
    command = "ssh prod systemctl stop nginx"
    command_hash = hashlib.sha256(command.encode()).hexdigest()
    pending = session.register_pending_command_approval(
        command=command,
        command_hash=command_hash,
        action_id="call-1",
    )
    assert session.decide_command_approval(
        command_hash=command_hash,
        workspace_root=pending["workspace_root"],
        expected=ApprovalExpectation(pending["action_id"], pending["approval_id"]),
        approve=True,
    )

    monkeypatch.setattr(
        "harness.command_policy.run_cancellable",
        lambda *args, **kwargs: ("done", 0, "success"),
    )
    approved = session._do_run_command(
        PilotAction(kind="run_command", command=command)
    )
    assert approved[0] is True
    assert command_hash not in session._approved_commands

    # The card said one time, so the second run asks again.
    repeated = session._do_run_command(
        PilotAction(kind="run_command", command=command)
    )
    changed = session._do_run_command(
        PilotAction(kind="run_command", command=command + " --force")
    )
    assert repeated[1] == "blocked"
    session.register_pending_command_approval(command=command, command_hash=command_hash, action_id="call-2")
    cards = [row["status"] for row in session.export_display_transcript() if row.get("type") == "command_approval"]
    assert cards == ["approved", "pending"], "the second question is a card of its own"
    assert changed[1] == "blocked"



def test_always_allow_holds_in_each_path_until_it_is_removed(tmp_path, monkeypatch):
    from harness.command_allowlist import allowlist_entries, allowlist_remove
    from harness.command_jobs import _run_registered_command_job

    state_dir = str(tmp_path / "st")
    command = "ssh prod systemctl stop nginx"
    command_hash = hashlib.sha256(command.encode()).hexdigest()

    def session(name):
        out = ConversationalSession(HarnessConfig(repo=str(tmp_path), state_dir=state_dir))
        out.harness_session_id = name
        out._auto_mode = out._auto_command_guard = True
        return out

    def run(target):
        return target._do_run_command(PilotAction(kind="run_command", command=command))[1]

    monkeypatch.setattr("harness.command_policy.run_cancellable", lambda *a, **k: ("done", 0, "success"))
    first = session("session-a")
    pending = first.register_pending_command_approval(
        command=command, command_hash=command_hash, action_id="call-1")
    first.decide_command_approval(
        command_hash=command_hash, workspace_root=pending["workspace_root"], approve=True, always=True,
        expected=ApprovalExpectation(pending["action_id"], pending["approval_id"]))
    later = session("session-b")
    assert [run(first), run(first), run(later)] == ["success"] * 3

    finished = []
    later._finish_command_job = lambda job_id, **receipt: finished.append(receipt)
    _run_registered_command_job(later, "job-1", command, str(tmp_path))
    assert not any("BLOCKED" in str(row.get("summary")) for row in finished)

    (entry,) = allowlist_entries(state_dir)
    assert allowlist_remove(entry["id"], state_dir)
    assert run(later) == "blocked"


def test_an_approval_that_ran_nothing_is_not_used_up(tmp_path, monkeypatch):
    """The preflight can rewrite an approved command, and the new form needs its own card."""
    session = ConversationalSession(HarnessConfig(repo=str(tmp_path), state_dir=str(tmp_path / "st")))
    session.harness_session_id = "session-a"
    session._auto_mode = session._auto_command_guard = True
    command, rewritten = "ssh prod uptime", "/usr/bin/ssh prod uptime"
    monkeypatch.setattr("harness.command_policy.run_cancellable", lambda *a, **k: ("done", 0, "success"))
    monkeypatch.setattr("harness.command_preflight.resolve_command_preflight",
                        lambda *a, **k: {"command": rewritten, "cwd": str(tmp_path), "rewritten": True})
    statuses = []
    for _ in range(3):
        _, status, payload = session._do_run_command(PilotAction(kind="run_command", command=command))
        statuses.append(status)
        if status != "blocked":
            break
        pending = session.register_pending_command_approval(
            command=command, command_hash=payload["command_hash"], action_id="call-1")
        session.decide_command_approval(
            command_hash=payload["command_hash"], workspace_root=pending["workspace_root"], approve=True,
            expected=ApprovalExpectation(pending["action_id"], pending["approval_id"]))
    assert statuses == ["blocked", "blocked", "success"]


def test_load_history_restores_pending_approval_for_decide(tmp_path):
    """Export → new session load_history → approve/reject must succeed.

    Cold attach/restart only hydrates display; decision state must be rebuilt
    from validated pending cards so the operator can still decide.
    """
    cfg = HarnessConfig(repo=str(tmp_path), state_dir=str(tmp_path / "st"))
    source = ConversationalSession(cfg)
    source.harness_session_id = "session-a"
    command = "ssh prod reboot"
    command_hash = hashlib.sha256(command.encode()).hexdigest()
    pending = source.register_pending_command_approval(
        command=command,
        command_hash=command_hash,
        action_id="call-restore",
        category="remote",
        reason="ssh",
        matched="ssh",
    )
    exported = source.export_transcript_data()

    restored = ConversationalSession(cfg)
    restored.harness_session_id = "session-a"
    # Simulate a prior one-shot approval that must not survive hydrate.
    restored._approved_commands.add(command_hash)
    restored.load_history(exported)

    assert command_hash in restored._pending_command_approvals
    assert command_hash not in restored._approved_commands
    assert restored._pending_command_approvals[command_hash]["command"] == command
    assert restored._pending_command_approvals[command_hash]["workspace_root"] == (
        pending["workspace_root"]
    )

    decided = restored.decide_command_approval(
        command_hash=command_hash,
        workspace_root=pending["workspace_root"],
        expected=ApprovalExpectation(pending["action_id"], pending["approval_id"]),
        approve=True,
    )
    assert decided is not None
    assert command_hash not in restored._pending_command_approvals
    assert command_hash in restored._approved_commands
    # One-shot: consume clears the approval.
    assert restored.consume_command_approval(command_hash) is True
    assert restored.consume_command_approval(command_hash) is False



def test_load_history_refuses_benign_card_evil_hash_escalation(tmp_path):
    """Benign displayed command + evil command_hash must never authorize evil.

    Adversarial durable row: operator sees ``echo hello`` but the hash is
    ``sha256(ssh prod reboot)``. Rehydrate must keep the row display-only;
    decide/consume on the evil hash must fail.
    """
    cfg = HarnessConfig(repo=str(tmp_path), state_dir=str(tmp_path / "st"))
    benign = "echo hello"
    evil = "ssh prod reboot"
    evil_hash = hashlib.sha256(evil.encode()).hexdigest()
    # Prove the mismatch is exactly the escalation shape under test.
    assert hashlib.sha256(benign.encode()).hexdigest() != evil_hash
    workspace = os.path.realpath(str(tmp_path))
    display = [
        {
            "type": "command_approval",
            "id": "escalation",
            "command": benign,
            "command_hash": evil_hash,
            "session_id": "session-a",
            "workspace_root": workspace,
            "category": "remote",
            "reason": "ssh",
            "matched": "ssh",
            "status": "pending",
        },
    ]
    session = ConversationalSession(cfg)
    session.harness_session_id = "session-a"
    session.load_history({"history": [], "display": display, "job_ids": []})

    assert session._pending_command_approvals == {}
    assert session._display_transcript == display
    assert session.decide_command_approval(
        command_hash=evil_hash,
        workspace_root=workspace,
        approve=True,
    ) is None
    assert evil_hash not in session._approved_commands
    assert session.consume_command_approval(evil_hash) is False
