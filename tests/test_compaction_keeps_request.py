"""A long local tool loop keeps the user's own request across repeated compactions."""
from __future__ import annotations

import json

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.working_set import (
    carried_requests,
    merge_working_set_into_history,
    remember_path,
    working_set_note,
)

REQUEST = (
    "Port the billing exporter to the new ledger schema.\n"
    "Keep the CSV column order. Do not touch tests/legacy/. Report the diff."
)


def _tool_round(history, i):
    call_id = "call_%d" % i
    history.append({
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": call_id, "type": "function", "function": {
            "name": "run_command", "arguments": json.dumps({"command": "grep -n ledger src/m%d.py" % i})}}],
    })
    history.append({"role": "tool", "tool_call_id": call_id, "content": ("line %d " % i) * 400})


def _session(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    monkeypatch.setenv("HARNESS_COMPACTION_RESIDUAL", "catalog")
    cfg = HarnessConfig(max_context_tokens=1_000_000, state_dir=str(tmp_path))
    cfg.repo = str(tmp_path)
    s = ConversationalSession(cfg)
    s._history.append({"role": "user", "content": REQUEST, "_user_request": True})
    s._edited_paths = {"src/exporter.py"}
    return s



def test_newer_request_replaces_carried_one(tmp_path, monkeypatch):
    s = _session(tmp_path, monkeypatch)
    for i in range(30):
        _tool_round(s._history, i)
    list(s._maybe_compact_history(force=True))
    s._history.append({"role": "user", "content": "Stop the port. Revert src/exporter.py instead.", "_user_request": True})
    for i in range(30, 60):
        _tool_round(s._history, i)
    list(s._maybe_compact_history(force=True))

    assert carried_requests(s._history[1]["content"]) == [
        REQUEST, "Stop the port. Revert src/exporter.py instead.",
    ]



_RESIDUAL = {"role": "user", "content": "[Earlier conversation summarized to fit context]\nbody", "_compressed_summary": True}


def test_each_spelling_of_a_path_is_one_file():
    paths = set()
    for path in ("/repo/src/a.py", "src/a.py", "./src/a.py", "src//a.py", "src/x/../a.py", "../repo/src/a.py"):
        remember_path(paths, path, "/repo")
    assert paths == {"src/a.py"}


def test_edited_and_mentioned_paths_go_into_the_residual():
    edited = set()
    mentioned = set()
    remember_path(edited, "/repo/src/app.py", "/repo")
    remember_path(mentioned, "docs/guide.md", "/repo")
    note = working_set_note(edited, mentioned)
    history = [{"role": "system", "content": "sys"}, dict(_RESIDUAL), {"role": "assistant", "content": "ok"}]
    merge_working_set_into_history(history, note)
    merge_working_set_into_history(history, note)
    assert len(history) == 3
    assert history[1]["content"].count("Files in this task") == 1
    assert "edited: src/app.py" in history[1]["content"]
    assert "mentioned: docs/guide.md" in history[1]["content"]
