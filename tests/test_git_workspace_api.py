"""HTTP workspace git endpoints for SourceControl read-only fallback."""
import json
import os
import subprocess
import threading
import urllib.parse
import urllib.request

import pytest

import harness.server as srv


def _server(repo_path: str):
    srv._cfg.repo = repo_path
    from http.server import ThreadingHTTPServer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


def _get(port, path, token):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"X-Harness-Token": token},
        method="GET",
    )
    return urllib.request.urlopen(req, timeout=15)


def _git_env():
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t.com",
    }


def test_workspace_git_status_and_diff(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "tracked.txt").write_text("hello\n", encoding="utf-8")

    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "tracked.txt"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=repo,
        check=True,
        capture_output=True,
        env=_git_env(),
    )
    (repo / "tracked.txt").write_text("hello world\n", encoding="utf-8")

    httpd, port = _server(str(repo))
    try:
        token = srv._TOKEN
        repo_q = urllib.parse.quote(".")
        status = json.loads(
            _get(port, f"/api/git/status?repo={repo_q}", token).read().decode()
        )
        assert status["ok"] is True
        assert any(f["path"] == "tracked.txt" for f in status["files"])

        branches = json.loads(
            _get(port, f"/api/git/branches?repo={repo_q}", token).read().decode()
        )
        assert branches["ok"] is True
        assert len(branches["branches"]) >= 1

        diff = json.loads(
            _get(
                port,
                f"/api/git/diff?repo={repo_q}&file=tracked.txt",
                token,
            ).read().decode()
        )
        assert diff["ok"] is True
        assert "hello" in diff["out"]
    finally:
        httpd.shutdown()


def test_the_diff_names_files_from_the_root_with_diff_relative(tmp_path):
    from harness.git_workspace import workspace_diff

    sub = tmp_path / "sub"
    sub.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "diff.relative", "true"], cwd=tmp_path, check=True)
    for folder in (tmp_path, sub):
        (folder / "a.txt").write_bytes(b"one\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    for folder in (tmp_path, sub):
        (folder / "a.txt").write_bytes(b"one\ntwo\n")
    assert "+++ b/sub/a.txt" in workspace_diff(str(sub), ".", "sub/a.txt")["out"]
    assert "+++ b/a.txt" in workspace_diff(str(sub), ".", "a.txt")["out"]


def test_the_diff_keeps_line_ends_and_names_lost_bytes(tmp_path):
    from harness.git_workspace import workspace_diff

    repo = str(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=repo, check=True)
    (tmp_path / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
    (tmp_path / "latin.txt").write_bytes(b"one\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    (tmp_path / "crlf.txt").write_bytes(b"one\r\n2\r\n")
    (tmp_path / "latin.txt").write_bytes(b"one\ncaf\xe9\n")
    crlf = workspace_diff(repo, repo, "crlf.txt")
    assert " one\r\n-two\r\n+2\r\n" in crlf["out"] and not crlf["lossy"]
    latin = workspace_diff(repo, repo, "latin.txt")
    assert "+caf�\n" in latin["out"] and latin["lossy"]


@pytest.mark.skipif(os.name == "nt", reason="Windows names are Unicode")
def test_a_status_name_with_lost_bytes_still_gives_its_diff(tmp_path):
    from harness.git_workspace import workspace_diff, workspace_status

    repo = str(tmp_path)

    def git(*args, data=None):
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, input=data).stdout

    git("init", "-q")
    blob = git("hash-object", "-w", "--stdin", data=b"one\n").strip()
    # Only the index has the name: macOS refuses such a file.
    git("update-index", "-z", "--index-info",
        data=b"".join(b"100644 " + blob + b"\t" + name + b"\0" for name in (b"caf\xe9.txt", b"other.txt")))
    name = workspace_status(repo, repo)["files"][0]["path"]
    assert name == "caf\N{REPLACEMENT CHARACTER}.txt"
    out = workspace_diff(repo, repo, name, staged=True)["out"]
    assert "+one\n" in out and "other.txt" not in out
