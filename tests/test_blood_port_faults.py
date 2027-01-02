"""Faults that a second implementation of the backend found (2026-12-23)."""
from __future__ import annotations

import json
import os
import threading

import pytest

from harness import command_live, compaction_vault, history_compaction_journal
from harness.api import sessions as sessions_api
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "0")
    repo = tmp_path / "repo"
    repo.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    return ConversationalSession(
        HarnessConfig(repo=os.path.realpath(repo), swarm_adapter="demo", state_dir=str(state)))


def _steps(*steps):
    """A pilot that gives each step in turn, then ends the turn."""
    class Pilot:
        n = 0

        def complete(self, prompt, system=None):
            from pmharness.drivers.openai_compat import DriverResponse
            actions = steps[self.n] if self.n < len(steps) else []
            Pilot.n += 1
            self.n = Pilot.n
            return DriverResponse(
                text=json.dumps({"say": "step", "actions": actions}), tokens_out=1, latency_ms=1.0)

    return Pilot()


def _history(session):
    return "\n".join(str(m.get("content") or "") for m in session._history[1:])


def test_a_read_after_an_edit_in_one_step_gives_the_new_text(session):
    path = os.path.join(session.config.repo, "a.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("old words\n")
    read = {"kind": "read_file", "path": "a.txt"}
    session.pilot = _steps(
        [read],
        [{"kind": "edit_file", "path": "a.txt", "old_str": "old words", "new_str": "new words"}, read,
         {"kind": "list_dir", "path": "."}],
    )
    list(session.send("change it"))
    after = _history(session).split("successfully edited", 1)[1]
    assert "new words" in after
    assert "old words" not in after and "cached repeat" not in after



def test_an_edit_that_is_there_already_does_not_say_that_it_edited(session):
    path = os.path.join(session.config.repo, "a.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("a long line that is the new text of the file\n")
    session.pilot = _steps([{
        "kind": "edit_file", "path": "a.txt", "old_str": "a long line that is the old text of the file",
        "new_str": "a long line that is the new text of the file"}])
    events = list(session.send("go"))
    text = _history(session)
    assert "already contains the target text" in text
    assert "successfully edited" not in text
    assert not [e for e in events if e.kind == "checkpoint"]


def test_a_queued_message_has_a_row_after_a_reload(session):
    session.pilot = _steps()
    session.enqueue_prompt("the second message")
    events = list(session.send("the first message"))
    assert [e.data["text"] for e in events if e.kind == "queued_prompt"] == ["the second message"]
    shown = [r["text"] for r in session.export_display_transcript()
             if r.get("type") == "message" and r.get("role") == "user"]
    assert shown == ["the first message", "the second message"]


@pytest.mark.parametrize("engine", ["rg", "python"])
def test_the_letter_case_hint_counts_only_files_of_the_glob(session, monkeypatch, engine):
    import shutil

    if engine == "python":
        monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    elif not shutil.which("rg"):
        pytest.skip("no ripgrep")
    repo = session.config.repo
    for name, text in (("a.md", "NEEDLE\n"), ("b.py", "nothing\n"), ("c.py", "Needle\n")):
        with open(os.path.join(repo, name), "w", encoding="utf-8") as f:
            f.write(text)

    def search(**args):
        ok, _status, text = session._do_search_files(
            PilotAction(kind="search_files", query="needle", arguments=args))
        assert ok
        return text

    assert "but 2 case-insensitive" in search()
    assert "but 1 case-insensitive" in search(glob="*.py")
    assert search(glob="b.*") == ""
    assert search(path="a.md", glob="*.py") == ""


def test_a_line_range_that_is_not_in_the_file_says_so(session):
    with open(os.path.join(session.config.repo, "a.txt"), "w", encoding="utf-8") as f:
        f.write("1\n2\n3\n")

    def read(**args):
        return session._do_read_file(PilotAction(kind="read_file", path="a.txt", **args))[2]

    assert read(start_line=9, limit=2).startswith("[lines none: start_line 9 is past the end of the file (3 lines)]\n")
    assert read(start_line=1, limit=-1).startswith("[lines 1-3 of 3]\n")
    assert read(start_line=2, limit=1).startswith("[lines 2-2 of 3; next start_line=3]\n")



def _compacted(state, sid, text):
    compaction_vault.index_elided_messages(state, sid, [
        {"role": "user", "content": f"{text} is what the user said about the billing module"},
        {"role": "assistant", "content": f"{text} is the decision for the billing module"}])
    history_compaction_journal.record_history_compaction(state, sid, 2, 200, 20, f"{text} summary")


def _bytes(state):
    out = b""
    for name in ("compaction_vault.sqlite", "history_compaction.sqlite"):
        with open(os.path.join(state, name), "rb") as f:
            out += f.read()
    return out



def test_startup_removes_the_compacted_text_of_sessions_deleted_before(tmp_path):
    state = str(tmp_path)
    for sid in ("gone", "known", "filed", "default"):
        _compacted(state, sid, "zebrafish")
    os.makedirs(tmp_path / "transcripts")
    (tmp_path / "transcripts" / "filed.json").write_text("{}", encoding="utf-8")
    assert sessions_api.sweep_orphan_compacted_text(state, ["known"]) == 1
    assert sorted(compaction_vault.vault_session_ids(state)) == ["default", "filed", "known"]


def test_the_background_commands_of_a_deleted_session_stop():
    def live(job, sid, mode):
        return command_live.register(command_live.LiveCommand(
            job_id=job, session_id=sid, action_id=job, command_preview="sleep 9", cwd="", mode=mode,
            cancel_event=threading.Event(), timeout=None))

    try:
        gone = live("j1", "gone", command_live.BACKGROUND)
        other = live("j2", "stays", command_live.BACKGROUND)
        assert command_live.stop_session_commands("gone") == 1
        assert gone.cancel_event().is_set() and not other.cancel_event().is_set()
        assert command_live.stop_session_commands("") == 0
    finally:
        command_live.clear_for_tests()


def test_no_word_of_a_deleted_session_stays_in_the_index(tmp_path):
    state = str(tmp_path)
    _compacted(state, "stays", "armadillo")
    _compacted(state, "gone", "zebraquux")
    assert b"zebraquux" in _bytes(state)
    sessions_api.remove_session_transcript("gone", state_dir=state)
    assert b"zebraquux" not in _bytes(state)
    assert compaction_vault.retrieve_vault_result(state, "stays", "armadillo billing")


def test_startup_also_finds_a_deleted_session_that_only_the_journal_has(tmp_path):
    state = str(tmp_path)
    history_compaction_journal.record_history_compaction(state, "gone", 2, 200, 20, "zebrafish summary")
    assert sessions_api.sweep_orphan_compacted_text(state, []) == 1
    assert history_compaction_journal.sessions_with_text(state) == []
    assert sessions_api.sweep_orphan_compacted_text(state, []) == 0



@pytest.mark.parametrize("anchors", ["0", "1"])
def test_a_read_that_is_cut_names_the_lines_that_it_gives(session, monkeypatch, anchors):
    from harness.hash_edit import compute_range_hash

    from harness.context_budget import BudgetConfig

    session.context_budget_config = BudgetConfig(tool_overrides={"read_file": float("inf")})
    monkeypatch.setenv("HARNESS_HASH_EDIT", anchors)
    lines = [f"{i} " + "x" * 90 for i in range(1, 5001)]
    with open(os.path.join(session.config.repo, "wide.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    def read(**args):
        return session._do_read_file(PilotAction(kind="read_file", path="wide.txt", **args))[2]

    text = read(start_line=3, limit=4000)
    last = int(text.split("]", 1)[0].split("-")[1].split(" ")[0])
    assert text.startswith(f"[lines 3-{last} of 5000; next start_line={last + 1}]\n") and 2000 < last < 3000
    assert lines[last - 1] + "\n" in text and lines[last] not in text
    assert "file truncated to 200KB" in text
    assert anchors == "0" or compute_range_hash(lines, 3, last) in text
    # Without a range the first 2000 lines are shorter than the limit.
    assert "continue with start_line=2001" in read()



def test_a_named_binary_file_gives_no_hint(session):
    with open(os.path.join(session.config.repo, "b.bin"), "wb") as f:
        f.write(b"NEEDLE\0\0\n")
    ok, _status, text = session._do_search_files(
        PilotAction(kind="search_files", query="needle", arguments={"path": "b.bin"}))
    assert ok and not text



def test_each_advance_of_the_plan_moves_it(session):
    session.pilot = _steps(
        [{"kind": "todo", "arguments": {"op": "init", "items": ["a", "b", "c", "d"]}}],
        *[[{"kind": "todo", "arguments": {"op": "advance"}}]] * 4)
    list(session.send("go"))
    assert "4/4" in _history(session) and "cached repeat" not in _history(session)


def _verdicts(kind, count, between=lambda state: None, **fields):
    from harness import pilot_guards as guards

    state, out = guards.TurnGuardState(), []
    for _ in range(count):
        act = PilotAction(kind=kind, **fields)
        verdict = guards.check_loop_guard(state, kind, act)
        out.append("replay" if verdict.replay else "refuse" if verdict.suppress else "run")
        if out[-1] != "refuse":
            guards.record_action_execution(state, kind, act)
        if out[-1] == "run":
            guards.record_successful_result(state, kind, act, "ok")
        between(state)
    return out



@pytest.mark.parametrize("kind,fields", [
    ("run_ipython", {"content": "check()"}), ("run_command", {"command": "pytest -q"}),
    ("view_image", {"path": "chart.png"}), ("edit_file", {"path": "a", "old_str": "x", "new_str": "y"})])
def test_a_repeat_after_a_change_runs_and_a_plain_repeat_does_not(kind, fields):
    from harness.pilot_guards import record_native_workspace_mutation

    assert _verdicts(kind, 4, **fields) == ["run", "replay", "refuse", "refuse"]
    assert _verdicts(kind, 4, record_native_workspace_mutation, **fields) == ["run"] * 4


def test_a_live_action_in_an_endless_loop_still_ends_the_turn(session):
    session.pilot = _steps(*[[{"kind": "todo", "arguments": {"op": "view"}}]] * 30)
    events = list(session.send("go"))
    assert [e for e in events if e.kind == "notice" and e.data.get("kind") == "stagnation"]
    assert 10 <= session.pilot.n <= 12
