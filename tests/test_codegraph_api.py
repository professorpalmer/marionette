"""Tests for CodeGraph GET/POST endpoints."""
import json
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer



def _server():
    import harness.server as srv
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET")
    return urllib.request.urlopen(req, timeout=10)


def _post(port, path, body, headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=10)



def test_codegraph_reindex_indexing_state(monkeypatch):
    httpd, port, srv = _server()
    # Use a directory that exists, to avoid 400 No Open Workspace.
    import os
    monkeypatch.setattr(srv._cfg, "repo", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        resp = _post(port, "/api/codegraph/reindex", {},
                     {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN})
        assert resp.status == 200
        data = json.loads(resp.read().decode())
        assert data["ok"] is True
        assert data["status"] == "indexing"
        
        # Verify GET reflects "indexing" status
        get_resp = _get(port, "/api/codegraph", {"X-Harness-Token": srv._TOKEN})
        get_data = json.loads(get_resp.read().decode())
        assert get_data["status"] == "indexing"
    finally:
        httpd.shutdown()


def test_rejected_post_reads_its_body_so_the_403_arrives():
    # The server closes after each response. A close with unread request bytes
    # resets the socket, and the client lost the 403 (Windows CI: WinError
    # 10053 for a 2-byte body; any OS for a large one).
    httpd, port, srv = _server()
    try:
        for _ in range(5):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/codegraph/reindex",
                data=b"x" * 2_000_000,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                urllib.request.urlopen(req, timeout=10)
                assert False, "should have been rejected with 403"
            except urllib.error.HTTPError as e:
                assert e.code == 403
    finally:
        httpd.shutdown()
