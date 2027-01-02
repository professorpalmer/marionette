"""Hermes-style message-edit rewind: truncate + stash + restore."""
from __future__ import annotations

import os
import subprocess
import types

from harness.agent_work import agent_starts, agent_stops
from harness.checkpoints import CheckpointStore
from harness.conversation import ConversationalSession


def _sess(tmp_path, *, repo: str | None = None, session_id: str = "sess-rewind"):
    s = ConversationalSession.__new__(ConversationalSession)
    # Minimal init for rewind helpers (avoid full pilot/MCP wiring).
    s._history = [{"role": "system", "content": "sys"}]
    s._display_transcript = []
    s._session_job_ids = []
    s._rewind_stash = None
    s.state_dir = str(tmp_path)
    s.harness_session_id = session_id
    s.config = types.SimpleNamespace(repo=repo)
    s._checkpoints = CheckpointStore(repo, session_id=session_id) if repo else None
    import threading
    s._busy = threading.Lock()
    return s


def _init_git_repo(path: str) -> None:
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    tracked = os.path.join(path, "tracked.txt")
    with open(tracked, "w", encoding="utf-8") as f:
        f.write("base\n")
    subprocess.run(["git", "add", "tracked.txt"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial"],
        cwd=path,
        check=True,
        capture_output=True,
    )



def test_rewind_with_checkpoint_restores_written_file(tmp_path):
    """Edit-prior rewind restores disk from the cut turn's pre-mutation checkpoint."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(str(repo))
    target = repo / "agent.txt"
    target.write_text("before\n", encoding="utf-8")

    s = _sess(tmp_path, repo=str(repo), session_id="sess-ws-restore")
    s._display_transcript = [
        {"type": "message", "role": "user", "text": "one"},
        {"type": "message", "role": "assistant", "text": "a1"},
        {"type": "message", "role": "user", "text": "two"},
        {"type": "message", "role": "assistant", "text": "a2"},
    ]
    s._history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "two"},
        {"role": "assistant", "content": "a2"},
    ]

    # Pre-mutation checkpoint for turn 1, then agent overwrites the file.
    cp_id = s._checkpoints.snapshot(
        label="Before writing agent.txt",
        trigger="write_file",
        session_id="sess-ws-restore",
        user_ordinal=1,
    )
    assert cp_id
    target.write_text("after agent edit\n", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "after agent edit\n"

    res = s.rewind_to_user_ordinal(1)
    assert res["ok"] is True
    assert res["workspace_restored"] is True
    assert res["checkpoint_id"] == cp_id
    assert "workspace restored" in (res.get("notice") or "")
    assert target.read_text(encoding="utf-8") == "before\n"
    assert s._rewind_stash.get("workspace_auto_snapshot_id")

    # Cancel/Revert puts the post-edit disk state back.
    restored = s.restore_rewind_stash()
    assert restored["ok"] is True
    assert restored.get("workspace_restored") is True
    assert target.read_text(encoding="utf-8") == "after agent edit\n"


def test_rewind_without_checkpoint_does_not_claim_disk_restore(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(str(repo))
    target = repo / "agent.txt"
    target.write_text("stale agent edit\n", encoding="utf-8")

    s = _sess(tmp_path, repo=str(repo), session_id="sess-no-cp")
    s._display_transcript = [
        {"type": "message", "role": "user", "text": "one"},
        {"type": "message", "role": "assistant", "text": "a1"},
        {"type": "message", "role": "user", "text": "two"},
    ]
    s._history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "two"},
    ]

    res = s.rewind_to_user_ordinal(1)
    assert res["ok"] is True
    assert res["workspace_restored"] is False
    assert res.get("checkpoint_id") is None
    notice = res.get("notice") or ""
    assert "workspace files were not restored" in notice
    assert "workspace restored to that turn" not in notice
    # Disk left unchanged — do not pretend.
    assert target.read_text(encoding="utf-8") == "stale agent edit\n"


def test_rewind_clamps_past_end_ordinal_to_last_user(tmp_path):
    s = _sess(tmp_path)
    s._display_transcript = [
        {"type": "message", "role": "user", "text": "one"},
        {"type": "message", "role": "assistant", "text": "a1"},
    ]
    s._history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "a1"},
    ]
    res = s.rewind_to_user_ordinal(1)
    assert res["ok"] is True
    assert res["prefill"] == "one"
    assert res.get("ordinal_clamped") is True
    assert "latest user message" in (res.get("notice") or "").lower()
    assert s._display_transcript == []



def test_rewind_ordinal_skips_steer_rows(tmp_path):
    # The UI shows a steer as its own row, not a user message, so its ordinal
    # for "two" is 1. Counting the steer picked the message after it.
    s = _sess(tmp_path)
    s._display_transcript = [
        {"type": "message", "role": "user", "text": "one"},
        {"type": "message", "role": "user", "text": "nudge", "steer": True},
        {"type": "message", "role": "assistant", "text": "a1"},
        {"type": "message", "role": "user", "text": "two"},
        {"type": "message", "role": "assistant", "text": "a2"},
        {"type": "message", "role": "user", "text": "three"},
    ]
    s._history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "one"},
        {"role": "user", "content": "nudge"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "two"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "three"},
    ]
    res = s.rewind_to_user_ordinal(1, text_hint="two")
    assert res["prefill"] == "two"
    assert [r["text"] for r in s._display_transcript] == ["one", "nudge", "a1"]
    assert [m["content"] for m in s._history[1:]] == ["one", "nudge", "a1"]


def test_rewind_input_id_cuts_history_past_injected_user_rows(tmp_path):
    s = _sess(tmp_path)
    s._display_transcript = [
        {"type": "message", "role": "user", "text": "one", "input_id": "in-1"},
        {"type": "message", "role": "assistant", "text": "a1"},
        {"type": "message", "role": "user", "text": "two", "input_id": "in-2"},
        {"type": "message", "role": "assistant", "text": "a2"},
    ]
    s._history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "one", "input_ids": ["in-1"]},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "worker mail"},
        {"role": "assistant", "content": "ack"},
        {"role": "user", "content": "two", "input_ids": ["in-2"]},
        {"role": "assistant", "content": "a2"},
    ]
    res = s.rewind_to_user_ordinal(0, text_hint="one", input_id="in-2")
    assert res["prefill"] == "two"
    assert res["user_ordinal"] == 1
    assert [m["content"] for m in s._history[1:]] == ["one", "a1", "worker mail", "ack"]



def test_rewind_hint_mismatch_picks_nearest_matching_row(tmp_path):
    s = _sess(tmp_path)
    s._display_transcript = [
        {"type": "message", "role": "user", "text": "same"},
        {"type": "message", "role": "user", "text": "other"},
        {"type": "message", "role": "user", "text": "x"},
        {"type": "message", "role": "user", "text": "same"},
    ]
    s._history = [{"role": "system", "content": "sys"}]
    res = s.rewind_to_user_ordinal(2, text_hint="same")
    assert res["user_ordinal"] == 3
    assert res["ordinal_clamped"] is False
    # A hint no row shows keeps the ordinal row.
    s.restore_rewind_stash()
    assert s.rewind_to_user_ordinal(1, text_hint="edited elsewhere")["prefill"] == "other"


def _turns(s, count):
    s._display_transcript = [
        {"type": "message", "role": role, "text": f"{role} {n}"} for n in range(count) for role in ("user", "assistant")]
    s._history = [{"role": "system", "content": "sys"}] + [
        {"role": row["role"], "content": row["text"]} for row in s._display_transcript]


def _agent_turn(s, ordinal, work):
    agent_starts(s)
    s._checkpoints.snapshot(label="t", trigger="write_file", session_id=s.harness_session_id, user_ordinal=ordinal)
    work()
    agent_stops(s)


def test_a_rewind_keeps_what_the_user_changed_after_a_turn(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(str(repo))
    s = _sess(tmp_path, repo=str(repo))
    _turns(s, 2)
    _agent_turn(s, 0, lambda: [(repo / name).write_text("agent\n") for name in ("a.txt", "b.txt", "tracked.txt")])
    (repo / "b.txt").write_text("user between turns\n")
    _agent_turn(s, 1, lambda: (repo / "c.txt").write_text("agent\n"))
    (repo / "mine.txt").write_text("user\n")
    (repo / "tracked.txt").write_text("user\n")

    res = s.rewind_to_user_ordinal(1)
    assert res["kept_files"] == ["mine.txt", "tracked.txt"]
    assert "mine.txt" in res["notice"]
    assert not (repo / "c.txt").exists() and (repo / "a.txt").exists()

    # A second step back takes the work of the agent, not our own restore and not the user's files.
    res = s.rewind_to_user_ordinal(0)
    assert res["kept_files"] == ["b.txt", "mine.txt", "tracked.txt"]
    assert not (repo / "a.txt").exists()
    assert (repo / "b.txt").read_text() == "user between turns\n"
    assert (repo / "tracked.txt").read_text() == "user\n"


def test_the_work_of_the_user_survives_a_replaced_turn(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(str(repo))
    s = _sess(tmp_path, repo=str(repo))
    _turns(s, 2)
    _agent_turn(s, 0, lambda: (repo / "a.txt").write_text("agent\n"))
    _agent_turn(s, 1, lambda: (repo / "b.txt").write_text("agent\n"))
    (repo / "mine.txt").write_text("user\n")
    s.rewind_to_user_ordinal(1)
    (repo / "later.txt").write_text("user\n")
    s._checkpoints.forget_turns_from(1, session_id=s.harness_session_id)
    _turns(s, 2)
    _agent_turn(s, 1, lambda: (repo / "b.txt").write_text("agent again\n"))

    assert s.rewind_to_user_ordinal(0)["kept_files"] == ["later.txt", "mine.txt"]
    assert not (repo / "a.txt").exists() and not (repo / "b.txt").exists()


def test_a_start_too_slow_to_record_loses_no_work_of_the_user(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(str(repo))
    s = _sess(tmp_path, repo=str(repo))
    _turns(s, 1)
    _agent_turn(s, 0, lambda: (repo / "a.txt").write_text("agent\n"))
    (repo / "mine.txt").write_text("user\n")
    store = s._checkpoints
    with monkeypatch.context() as slow:
        slow.setattr(store, "_write_worktree_tree", _too_slow)
        agent_starts(s)
    monkeypatch.setattr("harness.checkpoints._TOO_SLOW_UNTIL", {})
    agent_stops(s)
    assert s.rewind_to_user_ordinal(0)["kept_files"] == ["mine.txt"]


def _too_slow():
    raise subprocess.TimeoutExpired("git", 1)


def test_cancel_brings_back_a_restore_that_stopped_in_the_middle(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(str(repo))
    s = _sess(tmp_path, repo=str(repo))
    _turns(s, 1)
    _agent_turn(s, 0, lambda: (repo / "a.txt").write_text("agent\n"))
    real = subprocess.run

    def run(argv, *a, **k):
        if "checkout" in argv:
            return subprocess.CompletedProcess(argv, 1, b"", b"disk full")
        return real(argv, *a, **k)
    with monkeypatch.context() as broken:
        broken.setattr(subprocess, "run", run)
        res = s.rewind_to_user_ordinal(0)
    assert not res["workspace_restored"] and "Cancel brings them back" in res["notice"]
    assert not (repo / "a.txt").exists()
    (repo / "mine.txt").write_text("user, after the rewind\n")
    assert s.restore_rewind_stash()["workspace_restored"]
    assert (repo / "a.txt").read_text() == "agent\n"
    assert (repo / "mine.txt").read_text() == "user, after the rewind\n"
