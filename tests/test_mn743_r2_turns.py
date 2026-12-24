from __future__ import annotations

"""Second round of the turns group: the folder of a pilot, the check command, guards and file tools."""

import os
import stat
from types import SimpleNamespace

import pytest

from harness import pilot_guards as guards
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession, _each_line_must_pass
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


@pytest.mark.parametrize("change", [rebuild, swap])
def test_a_new_pilot_follows_a_move_of_its_session(folders, change):
    srv = folders.srv
    srv._attach_view(folders.sid, view_repo=folders.live)
    srv._attach_view(folders.sid, view_repo=folders.other)
    change(srv)
    assert srv._pilot.config.repo == folders.other


def test_a_pilot_that_replaces_a_failed_one_is_in_the_folder_of_its_session(folders, monkeypatch):
    from harness.api import attach

    srv = folders.srv
    monkeypatch.setenv("HARNESS_DEFER_COLD_ATTACH", "1")
    monkeypatch.setattr(attach, "schedule_deferred_build", lambda _build, **_kw: None)
    failed = srv._attach_view(folders.sid, defer_cold_build=True, view_repo=folders.other)
    failed.mark_failed(RuntimeError("no such model"))
    srv._rebuild_pilot_and_session()
    assert isinstance(srv._pilot, ConversationalSession)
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


@pytest.mark.parametrize("command,line", [
    ("python -m pytest ^\n  -x", "python -m pytest   -x"),
    ("python -m pytest ^\r\n  -x ^\r\n  -q\r\necho b", "(python -m pytest   -x   -q) && (echo b)"),
    # ^^ is the character ^ and does not continue the line.
    ("echo a^^\necho b", "(echo a^^) && (echo b)"),
    ("echo a^^^\nb", "echo a^^b"),
    ("echo a\necho b ^", "(echo a) && (echo b )"),
])
def test_a_continued_line_of_a_check_stays_one_command_on_windows(monkeypatch, command, line):
    monkeypatch.setattr("harness.conversation.os", SimpleNamespace(name="nt"))
    assert _each_line_must_pass(command) == line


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


@pytest.mark.parametrize("command", [
    "grep -rn clip src | pbcopy", "ls | sudo xclip", "echo hi|clip", "ls\npbcopy < a.txt", "ls | \\\n pbcopy",
    "echo $(pbpaste)", 'echo "$(pbpaste)" > a.txt', "echo `xsel -b`", "ls | /usr/bin/pbcopy",
    "ls | powershell.exe -Command \"$input | Set-Clipboard\"",
])
def test_a_command_that_uses_the_clipboard_is_no_exploration(command):
    state = guards.new_turn_guard_state()
    guards.record_action_execution(state, "run_command", run(command))
    assert state.exploration_count == 0


@pytest.mark.parametrize("command", [
    'PATTERN="a b" grep -r foo .', "A='x; y' B=1 rg foo", "A=x\\ y grep foo b", 'A="$(date +%s) x" grep foo b',
    "A=$(date +%s) grep foo b", "A=$(date | tr -d x) grep foo b",
])
def test_a_search_after_a_quoted_variable_is_held_by_the_delegate_gate(monkeypatch, command):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "1")
    state = guards.new_turn_guard_state()
    state.exploration_count = guards.DELEGATE_THRESHOLD
    assert guards.check_delegate_gate(state, "run_command", run(command)).suppress is True
    assert guards.check_delegate_gate(state, "run_command", run('A="grep b" pytest -q')).suppress is False


# -- the server --------------------------------------------------------------


def test_the_key_check_is_of_the_live_model(monkeypatch):
    import harness.server as srv
    from pmharness.drivers.openai_compat import OpenAICompatDriver

    monkeypatch.delenv("ZZ_NO_SUCH_KEY_VAR", raising=False)
    monkeypatch.setattr(srv, "_available_pilots", lambda: [])
    local, remote = (OpenAICompatDriver(name=url, model="b", base_url=url, api_key_env="ZZ_NO_SUCH_KEY_VAR")
                     for url in ("http://127.0.0.1:9/v1", "https://models.example/v1"))

    def check(live, old):
        monkeypatch.setattr(srv, "_pilot", SimpleNamespace(pilot=live))
        monkeypatch.setattr(srv._session, "driver", old)
        result = srv._pilot_preflight()
        assert srv._get_settings_dict()["preflight_ok"] is (result is None)
        assert srv._session.driver is old
        return result

    assert check(live=local, old=remote) is None
    assert "ZZ_NO_SUCH_KEY_VAR is not set" in check(live=remote, old=local)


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


@pytest.mark.skipif(os.name == "nt", reason="file modes")
def test_a_new_file_gets_the_mode_of_the_umask(session, tmp_path):
    repo = tmp_path / "repo"
    (repo / "link.txt").symlink_to(repo / "target.txt")
    (repo / "old.sh").write_text("old", encoding="utf-8")
    (repo / "old.sh").chmod(0o750)
    before = os.umask(0o027)
    try:
        for name in ("new.txt", "link.txt", "old.sh"):
            assert session._do_write_file(PilotAction(kind="write_file", path=name, content="a\n"))[0] is True
    finally:
        os.umask(before)
    modes = {name: stat.S_IMODE((repo / name).stat().st_mode) for name in ("new.txt", "target.txt", "old.sh")}
    assert modes == {"new.txt": 0o640, "target.txt": 0o640, "old.sh": 0o750}
    assert sorted(p.name for p in repo.iterdir()) == ["link.txt", "new.txt", "old.sh", "target.txt"]
