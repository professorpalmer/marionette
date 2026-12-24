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
from harness import codegraph_preflight, hash_edit, paths, workspaces, worktrees
from harness.api import codegraph as cg_api
from harness.api import files as files_api
from harness.checkpoints import CheckpointStore
from harness.internal_uri import InternalUriContext, InternalUriError, resolve_internal_uri
from harness.privacy_paths import save_forbidden_patterns
from tests.test_api_codegraph_peel import _svc as _codegraph_svc
from tests.test_api_workspace_peel import _bind_workspace_open, _fresh_sessions
from tests.test_api_workspace_peel import _svc as _workspace_svc
from tests.test_codegraph_reindex_loop import _bind as _bind_indexer
from tests.test_internal_uri import _seed_store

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


@posix_only
def test_a_circle_does_not_open_a_hidden_folder_for_the_preview(tmp_path):
    home = tmp_path / "user"
    (home / ".ssh").mkdir()
    (home / ".ssh" / "key.txt").write_text("secret", encoding="utf-8")
    (home / "g").symlink_to(".ssh")
    (home / "loop").symlink_to("loop")
    assert files_api.external_preview_path(f"{home}/loop/../g/key.txt") is None


def test_the_library_folder_is_closed_in_each_spelling(tmp_path):
    folder = tmp_path / "user" / "library"
    folder.mkdir()
    (folder / "a.txt").write_text("a", encoding="utf-8")
    assert files_api.external_preview_path(str(folder / "a.txt")) is None


@posix_only
@pytest.mark.parametrize("scheme", ["file://", "file:"])
def test_a_file_uri_keeps_its_absolute_path(repo, scheme):
    (repo / "a.txt").write_text("a", encoding="utf-8")
    assert paths.resolve_workspace_path(str(repo), f"{scheme}{repo}/a.txt")[1] == "a.txt"
    with pytest.raises(ValueError, match="escapes"):
        paths.resolve_workspace_path(str(repo), f"{scheme}/etc/hosts")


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
def test_rename_of_a_link_moves_the_link_and_not_its_target(repo, tmp_path):
    (repo / "data.txt").write_text("a", encoding="utf-8")
    (repo / "link").symlink_to("data.txt")
    (repo / "dead").symlink_to("nothing")
    svc = _files(repo, tmp_path)
    assert files_api.post_file_rename({"path": "link", "new_name": "other"}, svc)[0] == 200
    assert os.readlink(repo / "other") == "data.txt"
    assert (repo / "data.txt").is_file()
    # A rename over a dead link would replace it.
    assert files_api.post_file_rename({"path": "other", "new_name": "dead"}, svc)[0] == 409


@posix_only
def test_rename_can_change_only_the_letter_case(repo, tmp_path):
    (repo / "readme.md").write_text("a", encoding="utf-8")
    if not (repo / "README.md").exists():
        pytest.skip("this disk tells small and large letters apart")
    svc = _files(repo, tmp_path)
    assert files_api.post_file_rename({"path": "readme.md", "new_name": "README.md"}, svc)[0] == 200
    assert os.listdir(repo) == ["README.md"]
    (repo / "b.md").write_text("b", encoding="utf-8")
    assert files_api.post_file_rename({"path": "b.md", "new_name": "readme.md"}, svc)[0] == 409


@posix_only
def test_a_save_keeps_the_mode_of_the_file(repo, tmp_path):
    script = repo / "run.sh"
    script.write_text("old\n", encoding="utf-8")
    script.chmod(0o755)
    svc = _files(repo, tmp_path)
    assert files_api.post_file_write({"path": "run.sh", "content": "new\n"}, svc)[0] == 200
    assert script.read_text(encoding="utf-8") == "new\n"
    assert script.stat().st_mode & 0o777 == 0o755
    (repo / "plain").write_text("", encoding="utf-8")
    assert files_api.post_file_write({"path": "new.txt", "content": "x"}, svc)[0] == 200
    assert (repo / "new.txt").stat().st_mode == (repo / "plain").stat().st_mode
    assert not glob.glob(str(repo / ".tmp-*"))


def test_an_upload_keeps_its_name_and_makes_the_lost_folder(tmp_path):
    body = (
        '--b\r\nContent-Disposition: form-data; name="f"; filename="Überblick 日本.txt"\r\n'
        "Content-Type: text/plain\r\n\r\nhello\r\n--b--\r\n"
    ).encode("utf-8")
    folder = tmp_path / "gone" / "uploads"
    code, payload = files_api.save_upload(body, "multipart/form-data; boundary=b", str(folder))
    assert code == 200
    assert payload["saved"][0]["name"] == "Überblick 日本.txt"
    assert len(os.listdir(folder)) == 1


# -- anchors and internal addresses ------------------------------------------


def test_a_first_line_that_looks_like_a_header_is_text_of_the_file(monkeypatch):
    monkeypatch.setenv("HARNESS_HASH_EDIT", "1")
    text = "[lines 3-4 of 9]\nsecond\n"
    shown = hash_edit.annotate_read_content(text, total_lines=2)
    assert shown.startswith("[@anchor file hash=") and text in shown
    assert hash_edit.compute_file_hash(hash_edit.split_lines(text)) in shown
    ranged = hash_edit.annotate_read_content(
        "[lines 1-1 of 2; next start_line=2]\n[lines 3-4 of 9]\n", total_lines=2, start_line=1, end_line=1)
    assert hash_edit.compute_range_hash(["[lines 3-4 of 9]"], 1, 1) in ranged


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


def test_an_unknown_task_is_an_address_error(tmp_path):
    state = str(tmp_path / "state")
    ids = _seed_store(state)
    ctx = InternalUriContext(state_dir=state, session_id="sess-uri", registered_job_ids=[ids["job_id"]])
    with pytest.raises(InternalUriError, match="task"):
        resolve_internal_uri(f"job://{ids['job_id']}/tasks/task_none", ctx)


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


def test_one_bad_entry_or_a_bom_does_not_empty_the_project_list(recents, repo, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    recents.write_text(json.dumps({"repo": 7, "recents": [None, 5, str(other)]}), encoding="utf-8-sig")
    svc = _workspace_svc(SimpleNamespace(repo=""), tmp_path)[0]
    svc.workspace_json_path = lambda: str(recents)
    assert ws_api.get_workspace(svc)[1]["recents"] == [str(other)]
    assert ws_api.record_recent_workspace(str(repo)) == [str(other), str(repo)]


def test_a_forget_that_cannot_save_says_so_and_changes_nothing(recents, repo, tmp_path):
    recents.mkdir()  # A folder at this place: no save can replace it.
    cfg = SimpleNamespace(repo=str(repo))
    svc, cleared, _, _ = _workspace_svc(cfg, tmp_path, forget_fn=ws_api.forget_recent_workspace)
    assert ws_api.post_workspace_forget({"path": str(repo)}, svc)[0] == 500
    assert cfg.repo == str(repo) and cleared["n"] == 0


def test_open_of_a_project_with_only_a_codegraph_config_starts_the_index(repo, tmp_path):
    (repo / ".codegraph").mkdir()
    (repo / ".codegraph" / "config.json").write_text("{}", encoding="utf-8")
    svc = _workspace_svc(SimpleNamespace(repo="", driver="m1"), tmp_path)[0]
    _bind_workspace_open(svc, _fresh_sessions(), tmp_path)
    started = []
    svc.index_codegraph_bg = started.append
    svc.puppetmaster_available = lambda: True
    code, payload = ws_api.post_workspace_open({"path": str(repo)}, svc)
    assert code == 200 and payload["codegraph"] == "indexing"
    assert started == [payload["repo"]]


def test_a_symbol_search_never_becomes_an_option(repo, tmp_path, monkeypatch):
    import puppetmaster.codegraph as cg

    seen = []
    monkeypatch.setattr(cg, "codegraph_available", lambda: True)
    monkeypatch.setattr(cg, "codegraph_ready", lambda root: True)
    monkeypatch.setattr(cg, "codegraph_query", lambda search, cwd, limit: seen.append(search) or {})
    svc = _workspace_svc(SimpleNamespace(repo=str(repo)), tmp_path)[0]
    for query in ("--path=/", " - load", "--", "load"):
        assert ws_api.get_workspace_symbols(query, svc)[0] == 200
    assert seen == ["path=/", "load", "load"]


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


def test_a_first_index_is_not_old_at_once(repo, tmp_path, monkeypatch):
    slow = "import time; time.sleep(0.3); " + _MAKE_INDEX
    _bind_indexer(monkeypatch, tmp_path, repo, cmd=[sys.executable, "-c", slow])
    _index(repo)
    assert cgi.codegraph_status == "ready"
    assert cgi.codegraph_is_stale(str(repo)) is False


def test_an_indexer_that_writes_no_index_is_not_started_at_each_poll(repo, tmp_path, monkeypatch):
    _bind_indexer(monkeypatch, tmp_path, repo)
    _index(repo)
    assert cgi.codegraph_status == "unsupported"
    assert cgi.codegraph_fail_until[str(repo)] > time.monotonic()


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


@posix_only
def test_a_slow_status_leaves_no_process_behind(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(cg_api, "STATUS_TIMEOUT_S", 4, raising=False)
    monkeypatch.setattr(cg_api, "auto_index_refused", lambda root: None)
    svc, _ = _codegraph_svc(str(repo))
    note = tmp_path / "pid"
    # The child holds the output pipe of its parent, as the real program does.
    code = _PARENT.replace("stdout=subprocess.PIPE)", "stdout=subprocess.PIPE, stderr=sys.stdout)")
    svc.puppetmaster_cmd = lambda *args: [sys.executable, "-c", code, str(note)]
    started = time.monotonic()
    payload = cg_api.get_codegraph(svc)[1]
    pid = _child_pid(note)
    try:
        assert payload["status"] == "unsupported"
        assert time.monotonic() - started < 15
        assert _wait(lambda: _gone(pid), 5)
    finally:
        _end(pid)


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


def test_a_first_index_is_not_old_when_the_clock_is_behind_the_file_time(repo, tmp_path, monkeypatch):
    # Windows: time.time() has steps of 15 ms there, a file time has not.
    _bind_indexer(monkeypatch, tmp_path, repo, cmd=[sys.executable, "-c", _MAKE_INDEX])
    real = time.time
    monkeypatch.setattr(cgi, "time", SimpleNamespace(**{**vars(time), "time": lambda: real() - 0.02}))
    _index(repo)
    assert cgi.codegraph_is_stale(str(repo)) is False
