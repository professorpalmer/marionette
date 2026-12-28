"""Wiki integration: client config, digest rendering, slug safety, ingest payload."""
import json
from harness.wiki import WikiClient, session_digest



def test_rejects_http_non_loopback_base_url(monkeypatch):
    monkeypatch.delenv("HARNESS_WIKI_URL", raising=False)
    monkeypatch.delenv("WIKI_API_BASE", raising=False)
    c = WikiClient(base_url="http://evil.example.com:8000", token="tok")
    assert c.base_url == ""
    assert c.configured is False



def test_session_digest_dedupes_findings():
    arts = [{"type": "finding", "headline": "same"},
            {"type": "finding", "headline": "same"}]
    d = session_digest("q", [], arts)
    assert d.count("same") == 1


def test_ingest_posts_correct_payload(monkeypatch):
    captured = {}
    class FakeResp:
        status = 201
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"rel_path": "raw/conversations/x.md"}).encode()
    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode())
        captured["auth"] = req.headers.get("Authorization")
        return FakeResp()
    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", fake_urlopen)
    c = WikiClient(base_url="https://wiki.example.com", token="secret")
    r = c.ingest("My Slug", "body text", note="n")
    assert r.ok and r.rel_path.endswith("x.md")
    assert captured["url"] == "https://wiki.example.com/owner/ingest"
    assert captured["body"]["slug"] == "my-slug"
    assert captured["body"]["content"] == "body text"
    assert captured["body"]["run_orchestrator"] is False
    assert captured["auth"] == "Bearer secret"


def test_strip_cross_host_auth_headers():
    import urllib.request
    from harness.wiki import _strip_cross_host_auth_headers

    req = urllib.request.Request(
        "https://sink.example/path",
        headers={
            "Authorization": "Bearer secret",
            "X-Share-Token": "secret",
            "Accept": "application/json",
        },
    )
    out = _strip_cross_host_auth_headers(
        "https://wiki.example/start", "https://sink.example/path", req
    )
    assert out.get_header("Authorization") is None
    assert out.get_header("X-share-token") is None
    assert out.get_header("Accept") == "application/json"

    same = urllib.request.Request(
        "https://wiki.example/next",
        headers={"Authorization": "Bearer keep"},
    )
    kept = _strip_cross_host_auth_headers(
        "https://wiki.example/start", "https://wiki.example/next", same
    )
    assert kept.get_header("Authorization") == "Bearer keep"



def test_wiki_client_page_body_ignores_excerpt_only_payload(monkeypatch):
    class FakeResp:
        status = 200

        def read(self):
            return json.dumps({"excerpt": "not a full page"}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", lambda req, timeout=20: FakeResp())
    client = WikiClient(base_url="https://wiki.example.com", token="secret")
    assert client.page_body("incident") == ""
