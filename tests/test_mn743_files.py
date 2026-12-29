"""Files, workspaces, checkpoints, worktrees and the CodeGraph indexer."""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest

import harness.api.codegraph_index as cgi
import harness.api.workspace as ws_api
import harness.server  # noqa: F401  (binds the workspace.json helpers)
from harness import codegraph_preflight, paths, workspaces, worktrees
from harness.api import codegraph as cg_api
from harness.api import files as files_api
from harness.checkpoints import CheckpointStore
from harness.internal_uri import InternalUriContext, InternalUriError, resolve_internal_uri
from harness.privacy_paths import save_forbidden_patterns
from tests.test_api_codegraph_peel import _svc as _codegraph_svc
from tests.test_codegraph_reindex_loop import _bind as _bind_indexer

posix_only = pytest.mark.skipif(os.name == "nt", reason="links, modes and process groups of POSIX")


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path, monkeypatch):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    return root


def _files(repo, tmp_path):
    return files_api.FileServices(
        cfg=SimpleNamespace(repo=str(repo), state_dir=str(tmp_path / "state")),
        sessions=SimpleNamespace(active=""),
        upload_dir=str(tmp_path / "uploads"),
    )


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
        check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout.strip()


def _commit(repo, name="notes.txt", text="first\n"):
    _git(repo, "init", "-q", "-b", "main")
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "first")


def _wait(check, seconds=15.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())


def _gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


# -- paths -------------------------------------------------------------------


@posix_only
@pytest.mark.parametrize("way", ["loop/../g/config", "x\0/../g/config"])
def test_a_link_into_git_stays_closed_after_a_circle_or_a_zero_byte(repo, way):
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (repo / "g").symlink_to(".git")
    (repo / "loop").symlink_to("loop")
    with pytest.raises(ValueError, match="Access denied"):
        files_api.resolve_editor_path(str(repo), way)
    assert paths.targets_git_dir(str(repo / way), str(repo))



# -- editor files ------------------------------------------------------------


@posix_only
def test_delete_of_a_link_keeps_the_files_behind_it(repo, tmp_path):
    (repo / "data").mkdir()
    (repo / "data" / "a.txt").write_text("a", encoding="utf-8")
    (repo / "link").symlink_to("data")
    (repo / "dead").symlink_to("nothing")
    svc = _files(repo, tmp_path)
    assert files_api.post_file_delete({"path": "link"}, svc) == (200, {"ok": True, "path": "link"})
    assert files_api.post_file_delete({"path": "dead"}, svc)[0] == 200
    assert not os.path.lexists(repo / "link") and not os.path.lexists(repo / "dead")
    assert (repo / "data" / "a.txt").read_text(encoding="utf-8") == "a"
    # The folder of the entry still has to be in the workspace.
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "b").symlink_to("c")
    (repo / "away").symlink_to(tmp_path / "out")
    assert files_api.post_file_delete({"path": "away/b"}, svc)[0] == 403
    assert files_api.post_file_delete({"path": "."}, svc)[0] == 400


@posix_only
def test_a_name_with_a_space_at_its_edge_is_that_name(repo, tmp_path):
    svc = _files(repo, tmp_path)
    for folder in ("data", "data ", " data"):
        (repo / folder).mkdir()
        (repo / folder / "x").write_text(folder, encoding="utf-8")
    assert files_api.post_file_delete({"path": "data "}, svc) == (200, {"ok": True, "path": "data "})
    assert files_api.post_file_delete({"path": " data/x"}, svc) == (200, {"ok": True, "path": " data/x"})
    assert (repo / "data" / "x").exists() and not (repo / "data ").exists()
    (repo / "n.txt").write_text("plain", encoding="utf-8")
    (repo / "n.txt ").write_text("space", encoding="utf-8")
    assert files_api.post_file_rename({"path": "n.txt ", "new_name": "m.txt"}, svc)[0] == 200
    assert (repo / "m.txt").read_text(encoding="utf-8") == "space"


@posix_only
def test_the_editor_keeps_a_space_at_the_edge_of_a_name(repo, tmp_path):
    svc = _files(repo, tmp_path)
    for folder in ("data", " data"):
        (repo / folder).mkdir()
    (repo / "data" / "x").write_text("data", encoding="utf-8")
    (repo / "n.txt").write_text("plain", encoding="utf-8")
    (repo / "n.txt ").write_text("space", encoding="utf-8")
    assert files_api.get_file_resolve("n.txt ", svc)[1]["path"] == "n.txt "
    assert files_api.get_file_read("n.txt ", svc)[1]["content"] == "space"
    assert files_api.get_file_raw("n.txt ", svc)[1] == b"space"
    assert files_api.post_file_write({"path": " data/x", "content": "new"}, svc)[0] == 200
    assert (repo / " data" / "x").read_text(encoding="utf-8") == "new"
    assert (repo / "data" / "x").read_text(encoding="utf-8") == "data"
    assert files_api.post_file_mkdir({"path": " data/d"}, svc) == (200, {"ok": True, "path": " data/d"})
    assert files_api.post_file_rename({"from": "n.txt", "to": " data/n"}, svc)[1]["to"] == " data/n"
    # A hint from a text can have loose spaces.
    assert files_api.get_file_resolve(" data/x ", svc)[1]["path"] == "data/x"


@posix_only
def test_windows_refuses_a_change_of_a_name_that_it_cuts(repo, monkeypatch):
    (repo / "n.txt").write_text("plain", encoding="utf-8")
    monkeypatch.setattr(paths, "os", SimpleNamespace(**{**vars(os), "name": "nt"}))
    with pytest.raises(ValueError, match="Windows"):
        paths.resolve_workspace_entry(str(repo), "n.txt ")



# -- anchors and internal addresses ------------------------------------------



@pytest.mark.parametrize("uri", ["conflict://secrets/a.txt", "conflict://resolve/secrets/a.txt"])
def test_a_conflict_address_does_not_open_a_closed_file(repo, tmp_path, uri):
    state = str(tmp_path / "state")
    save_forbidden_patterns(["secrets/**"], state)
    for folder in ("secrets", "open"):
        (repo / folder).mkdir()
        (repo / folder / "a.txt").write_text("token\n", encoding="utf-8")
    ctx = InternalUriContext(state_dir=state, repo=str(repo))
    with pytest.raises(InternalUriError, match="blocked"):
        resolve_internal_uri(uri, ctx)
    assert "a.txt" in resolve_internal_uri(uri.replace("secrets", "open"), ctx).content



# -- branches and the project list -------------------------------------------


def test_a_branch_switch_never_undoes_a_file(repo, tmp_path):
    _commit(repo)
    _git(repo, "branch", "other")
    (repo / "notes.txt").write_text("my work\n", encoding="utf-8")
    for name in ("notes.txt", ".", "*"):
        assert workspaces.switch_workspace(str(repo), name, allow_dirty=True)["ok"] is False
        assert (repo / "notes.txt").read_text(encoding="utf-8") == "my work\n"
    assert workspaces.switch_workspace(str(repo), "other", allow_dirty=True)["ok"] is True
    # A branch that only the remote has still opens.
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(repo), str(clone)], check=True, capture_output=True)
    assert workspaces.switch_workspace(str(clone), "main")["ok"] is True
    assert _git(clone, "branch", "--show-current") == "main"


@pytest.fixture
def recents(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/some/other/dummy/path")
    return tmp_path / "state" / "workspace.json"


def test_a_damaged_project_list_is_kept_beside_the_new_one(recents, repo):
    damaged = '{"repo": "", "recents": ["/work/a", "/work/b",]}'
    recents.write_text(damaged, encoding="utf-8")
    assert ws_api.record_recent_workspace(str(repo)) == [str(repo)]
    copies = glob.glob(f"{recents}.unreadable-*")
    assert len(copies) == 1
    with open(copies[0], encoding="utf-8") as fh:
        assert fh.read() == damaged



# -- CodeGraph ---------------------------------------------------------------

_MAKE_INDEX = "import os; os.makedirs('.codegraph', exist_ok=True); open('.codegraph/codegraph.db', 'w').close()"


def _index(repo):
    cgi.index_codegraph_bg(str(repo))
    assert _wait(lambda: cgi.codegraph_index_proc is None)


def test_a_refresh_reads_the_changed_files_and_a_failure_makes_a_new_index(repo, tmp_path, monkeypatch):
    calls = _bind_indexer(monkeypatch, tmp_path, repo, cmd=[sys.executable, "-c", _MAKE_INDEX])
    _index(repo)
    assert cgi.codegraph_status == "ready"
    _index(repo)
    cgi.codegraph_fail_until[str(repo)] = 0.0
    _index(repo)
    assert calls == [("codegraph", "init", "--index"), ("codegraph", "sync"), ("codegraph", "index")]



@pytest.mark.parametrize("fault", ["a file in the place of the folder", "no program"])
def test_an_indexer_that_cannot_start_is_not_tried_at_each_poll(repo, tmp_path, monkeypatch, fault):
    if fault == "no program":
        _bind_indexer(monkeypatch, tmp_path, repo, cmd=[str(tmp_path / "none")])
    else:
        _bind_indexer(monkeypatch, tmp_path, repo)
        (repo / ".codegraph").write_text("", encoding="utf-8")
    _index(repo)
    assert cgi.codegraph_status == "unsupported"
    assert cgi.codegraph_status_reason.startswith("failed to start indexer")
    svc, state = _codegraph_svc(str(repo), live="unsupported", indexed=False)
    svc.fail_until_for = lambda root: cgi.codegraph_fail_until.get(root, 0.0)
    assert cg_api.get_codegraph(svc)[1]["status"] == "unsupported"
    assert state["index"] == 0


_PARENT = """
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c",
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); time.sleep(40)"],
    stdout=subprocess.PIPE)
child.stdout.readline()
with open(sys.argv[1], "w") as fh:
    fh.write(str(child.pid))
child.wait()
"""


def _child_pid(path):
    assert _wait(lambda: path.exists() and path.read_text(encoding="utf-8"))
    return int(path.read_text(encoding="utf-8"))


def _end(pid):
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        pass



def test_the_excludes_keep_what_the_user_wrote(repo):
    config = repo / "codegraph.json"
    config.write_text(json.dumps({"include": ["src/**"], "exclude": []}), encoding="utf-8-sig")
    assert codegraph_preflight.merge_codegraph_excludes(str(repo), ["a/**"]) == {"include": ["src/**"], "exclude": ["a/**"]}

    for text, why in (('{"include": ["src/**",]}', "cannot read"), ('{"exclude": "src/**"}', "not a list")):
        config.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            codegraph_preflight.merge_codegraph_excludes(str(repo), ["a/**"])
        assert config.read_text(encoding="utf-8") == text


# -- worktrees and checkpoints -----------------------------------------------


@posix_only
def test_the_reaper_ends_the_program_behind_the_indexer(tmp_path):
    tree = tmp_path / ".pmharness-worktrees" / "pmedit-a"
    tree.mkdir(parents=True)
    note = tmp_path / "pid"
    proc = subprocess.Popen([sys.executable, "-c", _PARENT, str(note)], start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()
    pid = _child_pid(note)
    try:
        worktrees.bind_worktree_subprocess(str(tree), proc, kind="indexer")
        assert worktrees.reap_worktree_processes(str(tree)) == 1
        assert _wait(lambda: _gone(pid), 5)
    finally:
        _end(pid)
        _end(proc.pid)


@posix_only
@pytest.mark.skipif(os.name != "nt" and os.geteuid() == 0, reason="root can read each file")
def test_one_unreadable_file_does_not_stop_the_checkpoints(repo):
    _commit(repo)
    store = CheckpointStore(str(repo))
    closed = repo / "sub" / "closed.txt"
    closed.parent.mkdir()
    closed.write_text("x", encoding="utf-8")
    closed.chmod(0)
    (repo / "notes.txt").write_text("second\n", encoding="utf-8")
    try:
        sha = store.snapshot("one", trigger="manual")
        assert sha
        assert _git(repo, "show", f"{sha}:notes.txt") == "second"
        assert "closed.txt" not in _git(repo, "ls-tree", "-r", "--name-only", sha)
    finally:
        closed.chmod(0o600)

    # The first checkpoint has the file, the snapshot before the restore has not.
    readable = store.snapshot("readable", trigger="manual")
    closed.write_text("my work", encoding="utf-8")
    closed.chmod(0)
    try:
        assert "closed.txt" in store.restore(readable)["error"]
        assert store.restore(sha)["ok"] is True
    finally:
        closed.chmod(0o600)
    assert closed.read_text(encoding="utf-8") == "my work"

    # A tracked file must be in the checkpoint: a restore writes over it.
    (repo / "notes.txt").write_text("third\n", encoding="utf-8")
    (repo / "notes.txt").chmod(0)
    try:
        assert store.snapshot("two", trigger="manual") is None
    finally:
        (repo / "notes.txt").chmod(0o600)


@posix_only
@pytest.mark.parametrize("scheme", ["file://", "file:"])
def test_a_file_uri_keeps_its_absolute_path(repo, scheme):
    (repo / "a.txt").write_text("a", encoding="utf-8")
    assert paths.resolve_workspace_path(str(repo), f"{scheme}{repo}/a.txt")[1] == "a.txt"
    with pytest.raises(ValueError, match="escapes"):
        paths.resolve_workspace_path(str(repo), f"{scheme}/etc/hosts")
