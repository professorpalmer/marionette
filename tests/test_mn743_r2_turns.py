from __future__ import annotations

"""Second round of the turns group: the folder of a pilot, the check command, guards and file tools."""

import os
from types import SimpleNamespace

import pytest

from harness import pilot_guards as guards
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_REPO", "")
    repo = tmp_path / "repo"
    repo.mkdir()
    built = ConversationalSession(HarnessConfig(
        driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(repo), auto_verify=False))
    built.harness_session_id = "turns"
    return built


# -- the folder of a new pilot -----------------------------------------------


@pytest.fixture
def folders(owned_server, tmp_path, monkeypatch):
    """The server with a live workspace, and another folder for the open session."""
    live, other = tmp_path / "live", tmp_path / "other"
    live.mkdir()
    other.mkdir()
    monkeypatch.setenv("HARNESS_REPO", str(live))
    monkeypatch.setattr(owned_server._cfg, "repo", str(live))
    monkeypatch.setattr(owned_server._cfg, "driver", "stub-oracle-v2")
    return SimpleNamespace(srv=owned_server, live=str(live), other=str(other),
                           sid=owned_server._sessions.create("other")["id"])


def rebuild(srv):
    srv._rebuild_pilot_and_session()


def swap(srv):
    srv._perform_pilot_swap("stub-oracle-v2")


@pytest.mark.parametrize("change", [rebuild, swap])
def test_a_new_pilot_stays_in_the_folder_of_its_session(folders, change):
    srv = folders.srv
    old = srv._attach_view(folders.sid, view_repo=folders.other)
    assert old.config.repo == folders.other
    change(srv)
    assert srv._pilot is not old
    assert srv._pilot.config.repo == folders.other
    assert srv._cfg.repo == folders.live


@pytest.mark.parametrize("change", [rebuild, swap])
def test_a_new_pilot_of_a_child_stays_in_its_worktree(folders, change):
    srv = folders.srv
    child = srv._sessions.create_child(folders.sid, title="child", workspace_root=folders.live,
                                       nest={"name": "child", "worktree": folders.other})["id"]
    srv._attach_view(child, view_repo=folders.other)
    # The open of a workspace attaches the session with the folder of the workspace.
    srv._attach_view(child, view_repo=folders.live)
    change(srv)
    assert srv._pilot.config.repo == folders.other



# -- the check command -------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="sh syntax")
@pytest.mark.parametrize("command,passes", [
    ("FOO=1 true", True), ("exit 0", True), ("(true)", True), ("! false", True),
    ("exit 3", False), ("FOO=1 false", False), ("no-such-program-here", False),
])
def test_a_check_of_one_line_runs_in_a_shell(session, command, passes):
    session.config.verify_cmd = command
    passed, output = session._run_verification()
    assert passed is passes, output



# -- guards ------------------------------------------------------------------


def run(command):
    return PilotAction(kind="run_command", command=command)


@pytest.mark.parametrize("command", [
    "grep -rn clip src", "rg pbcopy", "git grep xsel", "ls src | grep clip", "grep -rn 'a | clip ' src",
    "find . -name clip", "grep -rn \\\n clip src",
])
def test_a_search_for_the_name_of_a_clipboard_tool_is_exploration(command):
    state = guards.new_turn_guard_state()
    guards.record_action_execution(state, "run_command", run(command))
    assert state.exploration_count == 1



# -- the server --------------------------------------------------------------



# -- file tools --------------------------------------------------------------


@pytest.mark.parametrize("text,old,places", [
    ("aaa", "aa", 2), ("x\n\n\ny", "\n\n", 2), ("a\r\n\r\n\r\nb\n", "\n\n", 2),
])
def test_an_edit_with_two_places_that_overlap_is_refused(session, tmp_path, text, old, places):
    path = tmp_path / "repo" / "a.txt"
    path.write_bytes(text.encode())
    ok, status, message = session._do_edit_file(
        PilotAction(kind="edit_file", path="a.txt", old_str=old, new_str="X"))
    assert (ok, status) == (False, "ambiguous")
    assert f"matched {places} times" in message
    assert path.read_bytes() == text.encode()
