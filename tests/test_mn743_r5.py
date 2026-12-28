"""Faults that the second implementation of the backend showed in v0.9.743."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from harness import pilot_guards, privacy_paths, task_container
from harness.api.privacy import get_privacy, post_privacy
from harness.memory_graph import MemoryGraph
from harness.pilot import PilotAction
from harness.schedule_store import ScheduleStore
from harness.sqlite_journal import open_or_set_aside

_TRY_TO_WRITE = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=0)
try:
    db.execute("begin immediate")
    print("got the lock")
except sqlite3.OperationalError as exc:
    print(exc)
"""


@pytest.mark.skipif(os.name == "nt", reason="only POSIX locks go away with a close")
@pytest.mark.parametrize("name, mode", [("x.sqlite", "wal"), ("x.db", "delete")])
def test_a_scan_of_the_folder_keeps_a_database_lock(tmp_path, name, mode):
    from harness.lsp_code_intelligence import _text_scan_references
    from harness.tool_dispatch import _walk_searchable_files

    path = tmp_path / name
    db = sqlite3.connect(path, isolation_level=None)
    db.execute(f"pragma journal_mode={mode}")
    db.execute("create table t (a)")
    db.execute("begin immediate")
    db.execute("insert into t values (1)")
    (tmp_path / "a.py").write_text("name = 1\n", encoding="utf-8")
    assert pilot_guards.workspace_source_stats(str(tmp_path)) == (1, 1)
    assert [os.path.basename(p) for p in _walk_searchable_files(str(tmp_path))] == ["a.py"]
    assert _text_scan_references("name", str(tmp_path)) == ["a.py:1: name = 1"]
    other = subprocess.run([sys.executable, "-c", _TRY_TO_WRITE, str(path)], capture_output=True, text=True)
    db.close()
    assert other.stdout.strip() == "database is locked"



@pytest.fixture
def damaged(tmp_path):
    path = tmp_path / "store.sqlite"
    path.write_text("not a database at all " * 60, encoding="utf-8")
    return path


def _copies(path):
    return [p.read_text(encoding="utf-8") for p in path.parent.glob("store.sqlite.unreadable-*")]


def test_a_damaged_schedule_store_starts_new_and_keeps_the_old_file(damaged):
    store = ScheduleStore(str(damaged))
    assert store.list() == []
    store._conn.close()
    assert _copies(damaged) == ["not a database at all " * 60]


def test_a_damaged_memory_graph_gets_its_edges_from_the_journal(tmp_path, damaged):
    journal = tmp_path / "journal.jsonl"
    edge = {"id": "e1", "source": "a", "target": "b", "rel": "r", "created_at": 5.0}
    journal.write_text("cut {\n5\n" + json.dumps({"event": "add_edge", "edge": edge}) + "\n", encoding="utf-8")
    graph = MemoryGraph(SimpleNamespace(list=lambda: []), str(damaged), str(journal))
    assert graph._list_edges_locked() == [edge]
    graph._conn.close()
    assert len(_copies(damaged)) == 1


def test_a_busy_database_is_not_set_aside(tmp_path):
    path = tmp_path / "store.sqlite"
    path.write_bytes(b"")

    def connect():
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError):
        open_or_set_aside(path, connect)
    assert path.exists() and _copies(path) == []



def test_a_damaged_privacy_file_takes_only_a_whole_new_list(tmp_path, monkeypatch):
    for name in (privacy_paths.FORBIDDEN_ENV, privacy_paths._FILE_ENV):
        monkeypatch.setenv(name, "")
    path = tmp_path / "privacy.json"
    cut = '{"forbidden_patterns": ["secrets/**"'
    path.write_text(cut, encoding="utf-8")
    svc = SimpleNamespace(state_dir=lambda: str(tmp_path))
    for reply in (get_privacy({}, svc), post_privacy({"action": "add", "pattern": "*.pem"}, svc),
                  post_privacy({"action": "remove", "pattern": "**"}, svc)):
        assert reply[1]["ok"] is False and str(path) in reply[1]["error"]
    assert path.read_text(encoding="utf-8") == cut
    assert post_privacy({"action": "set", "patterns": ["*.pem"]}, svc)[1] == {
        "ok": True, "forbidden_patterns": ["*.pem"]}
    assert [p.read_text(encoding="utf-8") for p in tmp_path.glob("privacy.json.unreadable-*")] == [cut]


@pytest.mark.parametrize("command,background,want", [
    ("echo late", True, "nohup"), ("codegraph index", False, None)])
def test_no_command_of_the_task_leaves_its_container(tmp_path, monkeypatch, command, background, want):
    from harness import command_jobs, send_loop_phases

    monkeypatch.setattr(task_container, "active", lambda: True)
    monkeypatch.setattr(command_jobs, "start_background_run_command", lambda *a: pytest.fail("it ran on this machine"))
    foreground = []

    def register(_session, act, _aid):
        foreground.append(act.command)
        raise LookupError("far enough")

    monkeypatch.setattr(command_jobs, "register_foreground_command_job", register)
    said = []
    session = SimpleNamespace(
        config=SimpleNamespace(repo=str(tmp_path)),
        _append_action_result=lambda act, aid, text, native, ok=True: said.append((text, ok)))
    act = PilotAction(kind="run_command", command=command, background=background)
    list(send_loop_phases.dispatch_local_action(session, act, "a1", False, [], plan=False))
    if want:
        assert foreground == [] and want in said[0][0] and said[0][1] is False
    else:  # As written, and not a job of this machine.
        assert foreground == [command]


# Each answer is the one of bash 3.2 with a program "pbpaste" that says that it ran.
@pytest.mark.parametrize("command,runs", [
    ("case x in x) pbpaste;; esac", True),
    ("case x in\n(y) ls;;\n(x)\npbpaste\n;;\nesac", True),
    ("ls | (pbpaste) > out", True),
    ("< <(echo a) pbpaste", True),
    ("ls > >(pbpaste)", True),
    ("ls ${x:-\"$(pbpaste)\"}", True),
    ("ls \"${x:-'$(pbpaste)'}\"", True),
    ("echo $(( $(pbpaste) + 0 ))", True),
    ("cat <<'E' <<F\nls\nE\n$(pbpaste)\nF", True),
    ("cat <<E\nit's \"`pbpaste`\nE", True),
    ("cat <<'E' <<F\n$(pbpaste)\nE\nls\nF", False),
    ("ls ${x:-'$(pbpaste)'}", False),
    ("for z in a; do ((pbpaste)); done", False),
    ("echo $((pbpaste + 1))", False),
    ("case pbpaste in pbpaste) ls;; esac", False),
])
def test_the_clipboard_guard_agrees_with_bash(command, runs):
    assert pilot_guards.is_local_handoff_command(command) is runs


@pytest.mark.parametrize("url,shown", [
    ("http://h/p?next=http://e/cb?token=abc", "http://h/p?next=http://e/cb?token=REDACTED"),
    ("http://h/?next=http%3A%2F%2Fb%2F%3Fa%3D1%26token%3Dabc%26z%3D2&k=1",
     "http://h/?next=http%3A%2F%2Fb%2F%3Fa%3D1%26token%3DREDACTED%26z%3D2&k=1"),
    ("http://h/?pwd=a%26b?c=d&x=1", "http://h/?pwd=REDACTED&x=1"),
    ("http://h/?q=what?&b=1", "http://h/?q=what?&b=1"),
    ("http://h/?next=http%3A%2F%2Fb%2F%3Ftoken%3Dabc%2526secret%26y%3D1",
     "http://h/?next=http%3A%2F%2Fb%2F%3Ftoken%3DREDACTED%26y%3D1"),
    ("http://h/?a=http%3A%2F%2Fb%3Fu%3Dhttp%253A%252F%252Fc%253Ftoken%253Dabc%26y%3D1",
     "http://h/?a=http%3A%2F%2Fb%3Fu%3Dhttp%253A%252F%252Fc%253Ftoken%253DREDACTED%26y%3D1"),
])
def test_a_secret_of_a_nested_address_is_hidden(url, shown):
    from harness.url_safety import sanitize_url_for_display

    assert sanitize_url_for_display(url) == shown



def test_a_brace_in_a_page_does_not_end_the_answer():
    from harness.wiki_orchestrator import _extract_json

    page = {"pages": [{"kind": "entity", "title": "A", "body": "ends with } here"}]}
    assert _extract_json("Here:\n```json\n" + json.dumps(page) + "\n```") == page



def test_the_browser_of_another_marionette_that_runs_is_not_ended():
    from harness.browser_reap import parse_posix_ps, reap_targets

    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/Users/me/.pmharness/browser-profile"
    rows = parse_posix_ps("\n".join([
        " 40 1 python -m harness.cli gui", f" 41 40 {chrome}", f" 42 41 {chrome} --type=renderer",
        " 50 1 python -m harness.cli gui", f" 51 50 {chrome}", f" 52 51 {chrome} --type=renderer",
        f" 61 1 {chrome}", f" 62 61 {chrome} --type=renderer",
    ]))
    assert reap_targets(rows, "/Users/me", "darwin", self_pid=50) == [51, 52, 61, 62]


def test_a_review_before_the_first_message_is_no_fault():
    from harness.api.reviews import post_reviews_apply, post_reviews_dismiss

    svc = SimpleNamespace(get_pilot=lambda: None)
    code, body = post_reviews_apply({"id": "r1", "decisions": {}}, svc)
    assert code == 200 and body["ok"] is False
    assert post_reviews_dismiss({"id": "r1"}, svc) == (200, {"ok": False})
    assert post_reviews_apply({"id": 5}, svc)[0] == post_reviews_dismiss({"id": ["x"]}, svc)[0] == 400



def test_a_scan_of_a_relative_folder_keeps_the_same_files_closed(tmp_path, monkeypatch):
    from harness.lsp_code_intelligence import _text_scan_references
    from harness.privacy_paths import save_forbidden_patterns
    from harness.tool_dispatch import _walk_searchable_files

    ws, state = tmp_path / "ws", str(tmp_path / "state")
    (ws / ".venv").mkdir(parents=True)
    for name in ("keys/a.py", "app.py", ".venv/site.py"):
        (ws / name).parent.mkdir(exist_ok=True)
        (ws / name).write_text("foo\n", encoding="utf-8")
    save_forbidden_patterns(["keys/*"], state)
    monkeypatch.chdir(tmp_path)
    for root in ("ws", str(ws)):
        assert _text_scan_references("foo", root, state_dir=state) == ["app.py:1: foo"]
    assert [os.path.basename(p) for p in _walk_searchable_files(str(ws), state)] == ["app.py"]



def test_a_worktree_of_another_worker_that_is_half_made_is_waited_for(tmp_path, monkeypatch):
    # git fails when it reads the entry of a worktree that another git makes at the same moment.
    from harness import git_spawn, worktrees

    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (("init", "-q"), ("-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "x")):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    run, real, faults = subprocess.run, worktrees._git, ["Result too large", "Undefined error: 0"]

    def git(command, **options):
        if "add" in command and faults:
            said = f"Preparing worktree\nfatal: failed to read .git/worktrees/other/commondir: {faults.pop()}"
            return subprocess.CompletedProcess(command, 128, "", said)
        return run(command, **options)

    monkeypatch.setattr(git_spawn.subprocess, "run", git)
    assert os.path.isdir(worktrees.add_worktree(str(repo), "pm-one")["path"])
    assert not faults
    monkeypatch.setattr(worktrees, "_git", lambda where, *args: (
        (128, "", "fatal: no space left") if args[:2] == ("worktree", "add") else real(where, *args)))
    with pytest.raises(RuntimeError, match="no space"):
        worktrees.add_worktree(str(repo), "pm-two")
