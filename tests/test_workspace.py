"""Tests for the open-workspace runtime flow and its REST endpoints."""
import json
import os
import shutil
import tempfile
import threading
import urllib.request
import urllib.error
import subprocess
from http.server import ThreadingHTTPServer


def _server():
    import harness.server as srv
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _post(port, path, body, headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=10)


def _get(port, path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET")
    return urllib.request.urlopen(req, timeout=10)


def test_open_workspace_endpoints():
    httpd, port, srv = _server()
    try:
        # 1. POST /api/workspace/open without token -> 403
        try:
            _post(port, "/api/workspace/open", {"path": "/tmp"}, {"Content-Type": "application/json"})
            assert False, "should have failed with 403"
        except urllib.error.HTTPError as e:
            assert e.code == 403

        headers = {
            "Content-Type": "application/json",
            "X-Harness-Token": srv._TOKEN
        }

        # 2. POST /api/workspace/open with a non-existent path -> 400
        try:
            _post(port, "/api/workspace/open", {"path": "/nonexistent/path/here/12345"}, headers)
            assert False, "should have failed with 400"
        except urllib.error.HTTPError as e:
            assert e.code == 400
            resp_body = json.loads(e.read().decode())
            assert "existing directory" in resp_body["error"]

        # 3. Create a temp directory with a git repository.
        # Manual mkdtemp + best-effort rmtree instead of TemporaryDirectory:
        # opening the workspace kicks off async probes (codegraph status) that
        # can briefly hold the dir on Windows, where an in-use file makes
        # cleanup raise. (TemporaryDirectory's ignore_cleanup_errors needs 3.10;
        # CI still runs 3.9.)
        tmpdir = tempfile.mkdtemp()
        try:
            real_tmp = os.path.realpath(tmpdir)
            # init git repo
            subprocess.run(["git", "init", "-b", "main", real_tmp], capture_output=True, check=True)
            # configure git dummy user
            subprocess.run(["git", "-C", real_tmp, "config", "user.name", "Test User"], check=True)
            subprocess.run(["git", "-C", real_tmp, "config", "user.email", "test@example.com"], check=True)
            # commit something so HEAD exists and rev-parse branch works
            test_file = os.path.join(real_tmp, "README.md")
            with open(test_file, "w") as f:
                f.write("# Temp Repo")
            subprocess.run(["git", "-C", real_tmp, "add", "README.md"], check=True)
            subprocess.run(["git", "-C", real_tmp, "commit", "-m", "initial commit"], check=True)

            # POST /api/workspace/open with this real git repo path
            res = _post(port, "/api/workspace/open", {"path": real_tmp}, headers)
            assert res.status == 200
            data = json.loads(res.read().decode())
            assert data["ok"] is True
            assert data["repo"] == real_tmp
            assert data["is_git"] is True
            assert data["branch"] == "main"

            # 4. GET /api/workspace -> verify it returns the open workspace info
            res_get = _get(port, "/api/workspace", {"X-Harness-Token": srv._TOKEN})
            assert res_get.status == 200
            data_get = json.loads(res_get.read().decode())
            assert data_get["repo"] == real_tmp
            assert data_get["is_git"] is True
            assert data_get["branch"] == "main"
            assert "codegraph_status" in data_get
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    finally:
        httpd.shutdown()


def test_forget_recent_workspace(monkeypatch, tmp_path):
    import json
    import tempfile
    import harness.server as srv

    # workspace.json now resolves under HARNESS_STATE_DIR (state-home isolation),
    # so point that at tmp_path instead of patching a module constant.
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    ws_file = tmp_path / "workspace.json"
    
    # Create some dummy directory paths (must be real directories to be persistable)
    dir1 = tmp_path / "dir1"
    dir1.mkdir()
    dir2 = tmp_path / "dir2"
    dir2.mkdir()
    
    # We want these directories to be considered persistable, so let's mock the tempdir check
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/some/other/dummy/path")
    
    # Record them -- append-if-new; re-open must NOT move to front.
    recents = srv._record_recent_workspace(str(dir1))
    assert recents == [str(dir1)]

    recents = srv._record_recent_workspace(str(dir2))
    assert recents == [str(dir1), str(dir2)]

    # Re-open dir1: position stays; active repo key still updates.
    recents = srv._record_recent_workspace(str(dir1))
    assert recents == [str(dir1), str(dir2)]
    with open(ws_file) as f:
        data = json.load(f)
        assert data["repo"] == str(dir1)
        assert data["recents"] == [str(dir1), str(dir2)]

    # Switch active back to dir2 before forget (forget clears repo when it
    # matches the forgotten path).
    srv._record_recent_workspace(str(dir2))

    # Now forget dir1
    recents = srv._forget_recent_workspace(str(dir1))
    assert str(dir1) not in recents
    assert str(dir2) in recents

    # Check that file actually wrote the correct JSON
    with open(ws_file) as f:
        data = json.load(f)
        assert data["repo"] == str(dir2)
        assert str(dir1) not in data["recents"]

    # Forgetting the active workspace clears the boot-restore repo key so the
    # rail cannot re-append it as a phantom via buildProjectsList.
    recents = srv._forget_recent_workspace(str(dir2))
    assert str(dir2) not in recents
    with open(ws_file) as f:
        data = json.load(f)
        assert data["repo"] == ""
        assert data["recents"] == []
