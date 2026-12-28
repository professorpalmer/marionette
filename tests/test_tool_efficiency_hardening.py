"""Regression tests for the tool-efficiency hardening batch.

Covers the five tool surfaces that gained steering metadata: run_command
(cwd echo, failure hints, blocked recovery, spilled output), edit_file /
write_file (post-write verification, already-applied no-op, bounded match
locations, whitespace guidance), search_files (multi-path, multiline,
zero-match hints) and read_file continuation metadata.

Negative cases matter as much as positive ones here: a hint that fires on a
successful command or a match-bearing search is worse than no hint at all.
"""

import os
import shutil
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from harness.command_hints import (
    command_failure_hint,
    exit_status_program,
)
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.edit_hints import (
    describe_match_locations,
    verify_written_text,
)
from harness.pilot import PilotAction
from harness.search_hints import (
    resolve_search_paths,
    skipped_paths_note,
)
from harness.tool_dispatch import ToolDispatchMixin


@pytest.fixture
def repo(tmp_path):
    """A ConversationalSession rooted at an empty temp workspace."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path / "state"))
    cfg.repo = str(workspace)
    return ConversationalSession(cfg), workspace


def _dispatch_session(repo_path="/repo", state_dir=""):
    return SimpleNamespace(
        config=SimpleNamespace(repo=repo_path, state_dir=state_dir),
        state_dir=state_dir,
        harness_session_id="sess-hardening",
        _auto_mode=False,
        _auto_command_guard=False,
        _cancel=None,
    )


# ---------------------------------------------------------------- run_command


def test_exit_status_program_uses_last_pipeline_segment():
    assert exit_status_program("ls -la | grep foo") == "grep"
    assert exit_status_program("cd x && pytest -q") == "pytest"
    assert exit_status_program("FOO=1 sudo /usr/bin/make test") == "make"
    assert exit_status_program("") == ""



def test_command_failure_hint_names_the_next_action():
    hint = command_failure_hint("python x.py", 127, "bash: python: command not found")
    assert hint is not None and "python3" in hint

    hint = command_failure_hint("python3 x.py", 1, "ModuleNotFoundError: No module named 'yaml'")
    assert hint is not None and "yaml" in hint and "venv" in hint

    hint = command_failure_hint("git merge main", 1, "CONFLICT (content): Merge conflict in a.py")
    assert hint is not None and "do not re-run" in hint.lower()

    # Exit-code-only fallback when no output pattern matches.
    assert "chmod" in (command_failure_hint("./run.sh", 126, "") or "")



def test_oversized_foreground_output_stays_recoverable(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    session = _dispatch_session(str(tmp_path), state_dir=str(state_dir))
    huge = "line of output\n" * 8000
    assert len(huge) > 50 * 1024
    act = PilotAction(kind="run_command", command="cat big.log")
    with patch("harness.command_policy.run_cancellable", return_value=(huge, 0, "ok")):
        ok, status, val = ToolDispatchMixin._do_run_command(session, act)

    assert ok is True
    assert val["output_spilled"] is True
    assert val["output_chars"] == len(huge)
    assert val["spill_uri"].startswith("spill://")
    # Inline preview stays bounded but points at the full output.
    assert len(val["output"]) < len(huge)
    assert val["spill_uri"] in val["output"]


def test_spilled_command_output_is_redacted_on_disk(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    session = _dispatch_session(str(tmp_path), state_dir=str(state_dir))
    secret_line = "api_key=sk-livesecretvalue123456\n"
    huge = secret_line + ("filler\n" * 9000)
    act = PilotAction(kind="run_command", command="env")
    with patch("harness.command_policy.run_cancellable", return_value=(huge, 0, "ok")):
        ok, _status, val = ToolDispatchMixin._do_run_command(session, act)
    assert ok is True

    spilled = os.path.join(str(state_dir), "pmharness-results")
    persisted = ""
    for name in os.listdir(spilled):
        with open(os.path.join(spilled, name), encoding="utf-8") as f:
            persisted += f.read()
    assert "sk-livesecretvalue123456" not in persisted
    assert "REDACTED" in persisted



def test_blocked_run_command_carries_recovery_metadata():
    session = _dispatch_session("/tmp/ws")
    session._auto_mode = True
    session._auto_command_guard = True
    session._approved_commands = set()
    act = PilotAction(kind="run_command", command="rm -rf /")
    ok, status, val = ToolDispatchMixin._do_run_command(session, act)
    assert ok is False and status == "blocked"
    # Existing keys preserved for the approval seam.
    assert val["command_hash"] and val["category"] and val["message"]
    assert val["retry_handle"] == val["command_hash"]
    assert val["cwd"] == "/tmp/ws"


# ------------------------------------------------------------ edit / write



def test_list_dir_survives_dangling_symlink(repo):
    session, workspace = repo
    (workspace / "ok.txt").write_text("hi", encoding="utf-8")
    link = workspace / "broken"
    try:
        link.symlink_to(workspace / "missing.txt")
    except OSError:
        pytest.skip("symlinks not available")
    ok, status, val = session._do_list_dir(PilotAction(kind="list_dir", path="."))
    assert ok is True and status == "success"
    text = val[1] if isinstance(val, tuple) else str(val)
    assert "ok.txt" in text
    assert "broken" in text


def test_verify_written_text_detects_drift(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("actual", encoding="utf-8")
    assert verify_written_text(str(target), "actual") is None
    mismatch = verify_written_text(str(target), "intended")
    assert mismatch is not None and "did not persist" in mismatch
    assert verify_written_text(str(tmp_path / "missing.txt"), "x") is not None



def test_edit_file_ambiguous_lists_bounded_match_locations(repo):
    session, workspace = repo
    (workspace / "a.py").write_text(
        "x = 1\nprint(x)\ny = 2\nprint(x)\n", encoding="utf-8"
    )
    act = PilotAction(kind="edit_file", path="a.py", old_str="print(x)", new_str="print(y)")
    ok, status, msg = session._do_edit_file(act, write=True)
    assert ok is False and status == "ambiguous"
    assert "matched 2 times" in msg
    assert "L2: print(x)" in msg
    assert "L4: print(x)" in msg



def test_describe_match_locations_is_capped():
    content = "\n".join(f"needle {i}" for i in range(20))
    rendered = describe_match_locations(content, "needle", cap=3)
    assert rendered.count("\n") == 3  # three rows plus the "and N more" row
    assert "... and 17 more" in rendered



# --------------------------------------------------------------- search_files



def test_resolve_search_paths_accepts_lists_and_split_strings(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    assert resolve_search_paths(["src", "tests"], str(tmp_path)) == (["src", "tests"], [])
    paths, skipped = resolve_search_paths("src tests nope", str(tmp_path))
    assert paths == ["src", "tests"]
    assert skipped == ["nope"]
    assert "nope" in skipped_paths_note(skipped)



# ------------------------------------------------------------------ read_file



# -------------------------------------------------------- shape compatibility



def test_search_files_searches_invalid_regex_as_text_in_python_fallback(repo, monkeypatch):
    session, _workspace = repo
    monkeypatch.setattr(shutil, "which", lambda name: None)
    act = PilotAction(kind="search_files", query="a(", arguments={})
    ok, status, val = session._do_search_files(act)
    assert ok is True and status == "success"
    assert "searched as plain text" in val
