import os
import json
import shutil
import tempfile
import threading
import urllib.request
import urllib.error
import subprocess
from http.server import ThreadingHTTPServer

import pytest
from harness import worktrees as _wt


def create_temp_git_repo():
    # Unique parent so xdist workers do not share /tmp/.pmharness-worktrees.
    root = tempfile.mkdtemp()
    repo_dir = os.path.join(root, "repo")
    os.mkdir(repo_dir)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, capture_output=True)
    
    with open(os.path.join(repo_dir, "test.txt"), "w") as f:
        f.write("hello")
    subprocess.run(["git", "add", "test.txt"], cwd=repo_dir, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=repo_dir, capture_output=True)
    return repo_dir


def _server(repo_path):
    import harness.server as srv
    # override repo in config
    srv._cfg.repo = repo_path
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    # GET now requires the auth token (centralized do_GET gate). Default it in.
    h = dict(headers or {})
    if "X-Harness-Token" not in h:
        import harness.server as _srv
        h["X-Harness-Token"] = _srv._TOKEN
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=h, method="GET")
    return urllib.request.urlopen(req, timeout=10)


def _post(port, path, body, headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=10)


def test_worktrees_module_and_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(_wt, "_WORKTREES_JSON", str(tmp_path / "worktrees.json"))
    repo_path = create_temp_git_repo()
    httpd, port, srv = _server(repo_path)
    
    try:
        # 1. Test direct python list_worktrees
        wt_list = _wt.list_worktrees(repo_path)
        assert len(wt_list) == 1
        assert wt_list[0]["is_main"] is True
        assert wt_list[0]["branch"] == "main"
        
        # 2. Test direct python add_worktree
        # Create a new branch 'feature-1'
        new_wt = _wt.add_worktree(repo_path, "feature-1")
        assert new_wt["branch"] == "feature-1"
        assert os.path.exists(new_wt["path"])
        
        # Verify it lists
        wt_list = _wt.list_worktrees(repo_path)
        assert len(wt_list) == 2
        
        # 3. Test direct python path traversal check
        with pytest.raises(ValueError):
            # Attempt path traversal: path outside the managed dir
            _wt.add_worktree(repo_path, "feature-2", path="/tmp/dangerous")
            
        with pytest.raises(ValueError):
            _wt.remove_worktree(repo_path, "/tmp/dangerous")
            
        # 4. Test endpoints GET /api/worktrees
        resp = _get(port, "/api/worktrees")
        assert resp.status == 200
        data = json.loads(resp.read().decode())
        assert "worktrees" in data
        assert "max" in data
        assert len(data["worktrees"]) == 2
        
        # 5. Test endpoint POST /api/worktrees/add
        # Add another branch 'feature-2'
        post_headers = {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN}
        resp = _post(port, "/api/worktrees/add", {"branch": "feature-2", "repo": repo_path}, post_headers)
        assert resp.status == 200
        data = json.loads(resp.read().decode())
        assert data["branch"] == "feature-2"
        
        # Verify lists again
        resp = _get(port, "/api/worktrees")
        data = json.loads(resp.read().decode())
        assert len(data["worktrees"]) == 3
        
        # 6. Test endpoint POST /api/worktrees/remove
        # Find the path of feature-1
        feature_1_path = None
        for wt in data["worktrees"]:
            if wt["branch"] == "feature-1":
                feature_1_path = wt["path"]
                break
        assert feature_1_path is not None
        
        resp = _post(port, "/api/worktrees/remove", {"path": feature_1_path, "repo": repo_path}, post_headers)
        assert resp.status == 200
        data = json.loads(resp.read().decode())
        assert data["ok"] is True
        
        # Verify lists again
        resp = _get(port, "/api/worktrees")
        data = json.loads(resp.read().decode())
        assert len(data["worktrees"]) == 2
        
        # 7. Test endpoint POST /api/worktrees/max
        resp = _post(port, "/api/worktrees/max", {"max": 5, "repo": repo_path}, post_headers)
        assert resp.status == 200
        
        resp = _get(port, "/api/worktrees")
        data = json.loads(resp.read().decode())
        assert data["max"] == 5
        
        # 8. Test security / API token protection on POST endpoints (should be 403)
        no_token_headers = {"Content-Type": "application/json"}
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            _post(port, "/api/worktrees/add", {"branch": "feature-3"}, no_token_headers)
        assert excinfo.value.code == 403
        
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            _post(port, "/api/worktrees/remove", {"path": feature_1_path}, no_token_headers)
        assert excinfo.value.code == 403

    finally:
        httpd.shutdown()
        # Clean up the managed worktrees directory and the main repository
        shutil.rmtree(repo_path, ignore_errors=True)
        # Check if there are other worktree paths to clean
        managed_dir = os.path.abspath(os.path.join(repo_path, "..", ".pmharness-worktrees"))
        shutil.rmtree(managed_dir, ignore_errors=True)


def _create_branch(repo: str, name: str) -> None:
    subprocess.run(
        ["git", "-C", repo, "branch", name],
        check=True,
        capture_output=True,
    )


def _norm_path(path: str) -> str:
    """Compare worktree paths across git porcelain (forward slashes on Windows)."""
    return os.path.normcase(os.path.realpath(path))


def _path_set(paths) -> set[str]:
    return {_norm_path(p) for p in paths if p}


def _branch_list(repo: str) -> set[str]:
    out = subprocess.run(
        ["git", "-C", repo, "branch", "--format=%(refname:short)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {line.strip() for line in out.splitlines() if line.strip()}


def test_delete_branch_allows_pmedit_and_refuses_unrelated():
    repo = create_temp_git_repo()
    try:
        _create_branch(repo, "pmedit-deadbeef")
        _create_branch(repo, "pmworker-cafef00d")
        _create_branch(repo, "feature-keep")

        _wt.delete_branch(repo, "pmedit-deadbeef")
        _wt.delete_branch(repo, "pmworker-cafef00d")
        _wt.delete_branch(repo, "feature-keep")
        _wt.delete_branch(repo, "main")

        branches = _branch_list(repo)
        assert "pmedit-deadbeef" not in branches
        assert "pmworker-cafef00d" not in branches
        assert "feature-keep" in branches
        assert "main" in branches
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def test_delete_branch_refuses_current_checkout():
    repo = create_temp_git_repo()
    try:
        _create_branch(repo, "pmedit-active01")
        subprocess.run(
            ["git", "-C", repo, "checkout", "pmedit-active01"],
            check=True,
            capture_output=True,
        )
        _wt.delete_branch(repo, "pmedit-active01")
        assert "pmedit-active01" in _branch_list(repo)
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def test_delete_branch_missing_is_success_with_raise_on_error():
    repo = create_temp_git_repo()
    try:
        _wt.delete_branch(repo, "pmedit-missing1", raise_on_error=True)
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def test_delete_branch_raise_on_error_when_checked_out_in_worktree():
    repo = create_temp_git_repo()
    info = None
    try:
        info = _wt.add_worktree(repo, "pmedit-locked01")
        with pytest.raises(RuntimeError):
            _wt.delete_branch(repo, "pmedit-locked01", raise_on_error=True)
        _wt.delete_branch(repo, "pmedit-locked01")
        assert "pmedit-locked01" in _branch_list(repo)
    finally:
        if info and info.get("path"):
            subprocess.run(
                ["git", "-C", repo, "worktree", "remove", "--force", info["path"]],
                capture_output=True,
            )
        shutil.rmtree(repo, ignore_errors=True)
        managed_dir = os.path.abspath(os.path.join(repo, "..", ".pmharness-worktrees"))
        shutil.rmtree(managed_dir, ignore_errors=True)


def test_reap_stale_managed_worktrees_removes_leftover_pmedit():
    repo = create_temp_git_repo()
    managed_dir = os.path.abspath(os.path.join(repo, "..", ".pmharness-worktrees"))
    try:
        leftover = _wt.add_worktree(repo, "pmedit-leftover1")
        user_wt = _wt.add_worktree(repo, "feature-keep")
        result = _wt.reap_stale_managed_worktrees(repo)
        removed = _path_set(result["removed"])
        assert _norm_path(leftover["path"]) in removed
        assert result["count"] == 1
        paths = _path_set(wt["path"] for wt in _wt.list_worktrees(repo))
        assert _norm_path(leftover["path"]) not in paths
        assert _norm_path(user_wt["path"]) in paths
        assert _norm_path(repo) in paths
        assert "pmedit-leftover1" not in _branch_list(repo)
        assert "feature-keep" in _branch_list(repo)
    finally:
        shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(managed_dir, ignore_errors=True)


def test_reap_stale_managed_worktrees_skips_registered_live_pid():
    repo = create_temp_git_repo()
    managed_dir = os.path.abspath(os.path.join(repo, "..", ".pmharness-worktrees"))
    try:
        live = _wt.add_worktree(repo, "pmedit-live01")
        _wt.register_worktree_process(live["path"], 424242, kind="worker")
        result = _wt.reap_stale_managed_worktrees(repo)
        assert _norm_path(live["path"]) not in _path_set(result["removed"])
        assert os.path.isdir(live["path"])
        assert "pmedit-live01" in _branch_list(repo)
    finally:
        _wt.clear_managed_process_registry_for_tests()
        shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(managed_dir, ignore_errors=True)


def test_reap_stale_managed_worktrees_honors_max_age():
    repo = create_temp_git_repo()
    managed_dir = os.path.abspath(os.path.join(repo, "..", ".pmharness-worktrees"))
    try:
        recent = _wt.add_worktree(repo, "pmedit-recent1")
        kept = _wt.reap_stale_managed_worktrees(repo, max_age_seconds=3600)
        assert _norm_path(recent["path"]) not in _path_set(kept["removed"])
        assert os.path.isdir(recent["path"])
        reaped = _wt.reap_stale_managed_worktrees(repo, max_age_seconds=0)
        assert _norm_path(recent["path"]) in _path_set(reaped["removed"])
        assert not os.path.isdir(recent["path"])
    finally:
        shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(managed_dir, ignore_errors=True)


def test_reap_stale_managed_worktrees_never_touches_main():
    repo = create_temp_git_repo()
    try:
        result = _wt.reap_stale_managed_worktrees(repo)
        assert result["count"] == 0
        trees = _wt.list_worktrees(repo)
        assert len(trees) == 1
        assert trees[0]["is_main"] is True
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def test_boot_reaper_wires_managed_worktree_reap():
    import inspect
    import harness.server as srv
    source = inspect.getsource(srv._reap_stale_swarms_on_boot)
    assert "reap_stale_managed_worktrees" in source
    assert "prune_orphan_edit_branches" in source


def test_prune_orphan_edit_branches_skips_active_and_attached_worktree():
    repo = create_temp_git_repo()
    managed_dir = os.path.abspath(os.path.join(repo, "..", ".pmharness-worktrees"))
    try:
        _create_branch(repo, "pmedit-orphan1")
        _create_branch(repo, "pmworker-orphan2")
        _create_branch(repo, "feature-keep")

        attached = _wt.add_worktree(repo, "pmedit-attached")
        assert attached["branch"] == "pmedit-attached"

        _create_branch(repo, "pmedit-current")
        subprocess.run(
            ["git", "-C", repo, "checkout", "pmedit-current"],
            check=True,
            capture_output=True,
        )

        result = _wt.prune_orphan_edit_branches(repo)
        deleted = set(result["deleted"])
        assert result["count"] == len(deleted)
        assert "pmedit-orphan1" in deleted
        assert "pmworker-orphan2" in deleted
        assert "pmedit-attached" not in deleted

        branches = _branch_list(repo)
        assert "pmedit-orphan1" not in branches
        assert "pmworker-orphan2" not in branches
        assert "pmedit-attached" in branches
        assert "pmedit-current" in branches
        assert "feature-keep" in branches
        assert "main" in branches
    finally:
        shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(managed_dir, ignore_errors=True)


def test_prune_orphan_edit_branches_deletes_stale_local_release():
    """Prune deletes leftover local-only release/v0.9.* including leftover worktrees."""
    repo = create_temp_git_repo()
    parent = os.path.dirname(repo)
    managed_dir = os.path.abspath(os.path.join(parent, ".pmharness-worktrees"))
    remote = os.path.join(parent, "origin-prune.git")
    wt = os.path.join(managed_dir, "wt-318")
    try:
        _create_branch(repo, "dev")
        _create_branch(repo, "release/v0.9.308")
        _create_branch(repo, "release/v0.9.318")
        _create_branch(repo, "release/v0.9.348")
        _create_branch(repo, "feature-keep")

        subprocess.run(["git", "init", "-q", "--bare", remote], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", repo, "remote", "add", "origin", remote],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", repo, "push", "-q", "origin", "main", "dev", "release/v0.9.348"],
            check=True,
            capture_output=True,
        )

        subprocess.run(
            ["git", "-C", repo, "worktree", "add", wt, "release/v0.9.318"],
            check=True,
            capture_output=True,
        )

        result = _wt.prune_orphan_edit_branches(repo)
        deleted = set(result["deleted"])
        assert "release/v0.9.308" in deleted
        assert "release/v0.9.318" in deleted  # leftover worktree removed
        assert "release/v0.9.348" not in deleted  # still on origin
        assert "feature-keep" not in deleted
        assert "main" not in deleted
        assert "dev" not in deleted

        branches = _branch_list(repo)
        assert "release/v0.9.308" not in branches
        assert "release/v0.9.318" not in branches
        assert "release/v0.9.348" in branches
        assert "feature-keep" in branches
        assert not os.path.isdir(wt)
    finally:
        subprocess.run(
            ["git", "-C", repo, "worktree", "remove", "--force", wt],
            capture_output=True,
        )
        shutil.rmtree(wt, ignore_errors=True)
        shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(managed_dir, ignore_errors=True)
        shutil.rmtree(remote, ignore_errors=True)


def test_prune_orphan_edit_branches_deletes_gone_absorb_and_dest():
    """Prune deletes dest / absorb / gone-upstream leftovers; keeps unpushed feats."""
    repo = create_temp_git_repo()
    parent = os.path.dirname(repo)
    managed_dir = os.path.abspath(os.path.join(parent, ".pmharness-worktrees"))
    remote = os.path.join(parent, "origin-gone-prune.git")
    try:
        _create_branch(repo, "dev")
        _create_branch(repo, "dest")
        _create_branch(repo, "absorb/marionette-254-economics")
        _create_branch(repo, "feat/pm-pin-1.22.37")
        _create_branch(repo, "feat/keep-unpushed")

        subprocess.run(["git", "init", "-q", "--bare", remote], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", repo, "remote", "add", "origin", remote],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", repo, "push", "-q", "origin", "main", "dev"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", repo, "push", "-q", "-u", "origin",
             "absorb/marionette-254-economics", "feat/pm-pin-1.22.37"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", repo, "push", "origin", "--delete",
             "absorb/marionette-254-economics", "feat/pm-pin-1.22.37"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", repo, "fetch", "--prune", "origin"],
            check=True,
            capture_output=True,
        )

        result = _wt.prune_orphan_edit_branches(repo)
        deleted = set(result["deleted"])
        assert "dest" in deleted
        assert "absorb/marionette-254-economics" in deleted
        assert "feat/pm-pin-1.22.37" in deleted
        assert "feat/keep-unpushed" not in deleted
        assert "main" not in deleted
        assert "dev" not in deleted

        branches = _branch_list(repo)
        assert "dest" not in branches
        assert "absorb/marionette-254-economics" not in branches
        assert "feat/pm-pin-1.22.37" not in branches
        assert "feat/keep-unpushed" in branches
    finally:
        shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(managed_dir, ignore_errors=True)
        shutil.rmtree(remote, ignore_errors=True)


def test_add_worktree_cleans_to_max(tmp_path, monkeypatch):
    monkeypatch.setattr(_wt, "_WORKTREES_JSON", str(tmp_path / "worktrees.json"))
    _wt.set_max_worktrees(1)
    repo = create_temp_git_repo()
    managed_dir = os.path.abspath(os.path.join(repo, "..", ".pmharness-worktrees"))
    try:
        first = _wt.add_worktree(repo, "pmedit-cap-a")
        second = _wt.add_worktree(repo, "pmedit-cap-b")
        paths = {
            os.path.realpath(wt["path"])
            for wt in _wt.list_worktrees(repo)
            if not wt["is_main"]
        }
        assert os.path.realpath(second["path"]) in paths
        assert os.path.realpath(first["path"]) not in paths
        assert not os.path.exists(first["path"])
    finally:
        shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(managed_dir, ignore_errors=True)


def test_prune_edit_branches_endpoint():
    repo = create_temp_git_repo()
    httpd, port, srv = _server(repo)
    try:
        _create_branch(repo, "pmedit-stale99")
        post_headers = {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN}
        resp = _post(port, "/api/worktrees/prune-edit-branches", {"repo": repo}, post_headers)
        assert resp.status == 200
        data = json.loads(resp.read().decode())
        assert data["ok"] is True
        assert "pmedit-stale99" in data["deleted"]
        assert data["count"] >= 1
        assert "pmedit-stale99" not in _branch_list(repo)
    finally:
        httpd.shutdown()
        shutil.rmtree(repo, ignore_errors=True)


def test_add_worktree_returns_created_tree_when_cleanup_fails(monkeypatch, caplog):
    repo = create_temp_git_repo()
    failure = RuntimeError("cleanup unavailable")

    def fail_cleanup(*args, **kwargs):
        raise failure

    monkeypatch.setattr(_wt, "cleanup_old_worktrees", fail_cleanup)
    try:
        with caplog.at_level("WARNING", logger="pmharness.worktrees"):
            created = _wt.add_worktree(repo, "feature-cleanup-failure")
        assert created == {
            "path": os.path.join(_wt._get_managed_dir(repo), "feature-cleanup-failure"),
            "branch": "feature-cleanup-failure",
        }
        assert os.path.isfile(os.path.join(created["path"], "test.txt"))
        records = [r for r in caplog.records if r.name == "pmharness.worktrees"]
        assert len(records) == 1
        assert records[0].levelname == "WARNING"
        assert repo in records[0].getMessage()
        assert str(failure) in records[0].getMessage()
        assert "cleanup" in records[0].getMessage().lower()
    finally:
        shutil.rmtree(os.path.dirname(repo), ignore_errors=True)


def test_the_cleanup_keeps_a_worktree_that_git_makes_now(monkeypatch, tmp_path):
    from harness import worktrees as wt

    removed = []
    monkeypatch.setattr(wt, "remove_worktree", lambda repo, path, force=False: removed.append(path))
    folder = tmp_path / ".pmharness-worktrees"
    # `git worktree list` shows this before the branch and the commit are there.
    half = {"path": str(folder / "pmworker-1"), "head": "0" * 40, "branch": "", "locked": False}
    done = {**half, "path": str(folder / "pmworker-2"), "head": "a" * 40}
    assert wt._remove_automatic_worktree(str(tmp_path / "repo"), half)
    assert wt._remove_automatic_worktree(str(tmp_path / "repo"), done) == "" and removed == [done["path"]]
