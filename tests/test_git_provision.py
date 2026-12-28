"""Tests for git login and provisioning flow."""
import base64
import urllib.request
import urllib.error
import urllib.parse
from unittest.mock import patch, MagicMock

from harness.git_provision import GitProvisioner
import threading as _threading
import urllib.request as _urlreq


def _server():
    import harness.server as srv
    from http.server import ThreadingHTTPServer
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = _threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    req = _urlreq.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET")
    return _urlreq.urlopen(req, timeout=10)



def test_detect_gh_missing():
    provisioner = GitProvisioner()
    with patch("shutil.which", return_value=None):
        res = provisioner.detect_gh()
        assert res == {"available": False, "user": None}

def test_detect_gh_available():
    provisioner = GitProvisioner()
    with patch("shutil.which", return_value="/usr/local/bin/gh"), \
         patch("subprocess.run") as mock_run:
        
        # mock subprocess run success
        mock_run.return_value = MagicMock(returncode=0, stdout="test-user")
        res = provisioner.detect_gh()
        assert res == {"available": True, "user": "test-user"}


def test_provision_wiki_repo_create_and_seed(monkeypatch):
    monkeypatch.setattr("harness.git_provision.time.sleep", lambda _s: None)
    provisioner = GitProvisioner()
    
    calls = []
    def mock_gh_request(method, path, token, body=None):
        calls.append((method, path, body))
        if path == "/user":
            return 200, {"login": "test-user"}, {}
        elif path == "/repos/test-user/my-portable-llm-wiki" and method == "GET":
            return 404, {}, {}
        elif path == "/user/repos" and method == "POST":
            return 201, {"full_name": "test-user/my-portable-llm-wiki", "html_url": "https://github.com/test-user/my-portable-llm-wiki"}, {}
        elif path == "/repos/test-user/my-portable-llm-wiki/contents/index.md" and method == "GET":
            return 404, {}, {}
        elif path == "/repos/test-user/my-portable-llm-wiki/contents/index.md" and method == "PUT":
            return 201, {"content": {}}, {}
        return 500, {}, {}
        
    with patch.object(provisioner, "_github_request", side_effect=mock_gh_request):
        res = provisioner.provision_wiki_repo("test-token")
        
        assert res["ok"] is True
        assert res["repo_full_name"] == "test-user/my-portable-llm-wiki"
        assert res["created"] is True
        assert res["seeded"] is True
        
        assert ("GET", "/user", None) in calls
        assert ("GET", "/repos/test-user/my-portable-llm-wiki", None) in calls
        assert ("POST", "/user/repos", {"name": "my-portable-llm-wiki", "private": True, "auto_init": True, "description": "Portable LLM Wiki - cross-LLM durable memory"}) in calls
        assert ("GET", "/repos/test-user/my-portable-llm-wiki/contents/index.md", None) in calls
        
        # Verify base64 content
        seed_call = [c for c in calls if c[0] == "PUT"][0]
        seed_body = seed_call[2]
        assert seed_body["message"] == "seed index.md with starter template"
        decoded = base64.b64decode(seed_body["content"]).decode("utf-8")
        assert "# Portable LLM Wiki" in decoded

def test_provision_wiki_repo_idempotent():
    provisioner = GitProvisioner()
    
    calls = []
    def mock_gh_request(method, path, token, body=None):
        calls.append((method, path, body))
        if path == "/user":
            return 200, {"login": "test-user"}, {}
        elif path == "/repos/test-user/my-portable-llm-wiki" and method == "GET":
            return 200, {"full_name": "test-user/my-portable-llm-wiki", "html_url": "https://github.com/test-user/my-portable-llm-wiki"}, {}
        elif path == "/repos/test-user/my-portable-llm-wiki/contents/index.md" and method == "GET":
            return 200, {"name": "index.md"}, {}
        return 500, {}, {}
        
    with patch.object(provisioner, "_github_request", side_effect=mock_gh_request):
        res = provisioner.provision_wiki_repo("test-token")
        
        assert res["ok"] is True
        assert res["repo_full_name"] == "test-user/my-portable-llm-wiki"
        assert res["created"] is False
        assert res["seeded"] is False

def test_get_api_git_status_403_without_token():
    httpd, port, _ = _server()
    try:
        try:
            _get(port, "/api/git/status")
            assert False, "should have been rejected with 403"
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        httpd.shutdown()
