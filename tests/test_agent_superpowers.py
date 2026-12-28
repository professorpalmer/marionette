from __future__ import annotations
import json
from harness.wiki import WikiClient


def test_wiki_query_success(monkeypatch):
    calls = []
    captured = {}
    class FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({"answer": "Auth uses JWT in middleware.py"}).encode()
            
    def fake_urlopen(req, timeout=0):
        calls.append(req.full_url)
        if req.method == "POST":
            captured["body"] = json.loads(req.data.decode())
            captured["auth"] = req.headers.get("Authorization")
        return FakeResp()
        
    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", fake_urlopen)
    
    client = WikiClient(base_url="https://wiki.example.com", token="secret")
    res = client.query("How does Auth work?")
    assert res == "Auth uses JWT in middleware.py"
    assert "https://wiki.example.com/wiki/query" in calls
    assert captured["body"] == {"question": "How does Auth work?"}
    assert captured["auth"] == "Bearer secret"

def test_wiki_query_fallback(monkeypatch):
    # If the POST endpoint fails, mock /wiki/manifest.json GET request
    calls = []
    class FakeManifestResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({
                "pages": [
                    {"slug": "auth", "title": "Authentication", "description": "Auth uses JWT"}
                ]
            }).encode()

    def fake_urlopen(req, timeout=0):
        calls.append(req.full_url)
        # Always fail the POST requests to simulate missing endpoints
        if req.method == "POST":
            raise Exception("Endpoint not found")
        return FakeManifestResp()

    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", fake_urlopen)
    
    client = WikiClient(base_url="https://wiki.example.com", token="secret")
    res = client.query("What pages exist?")
    assert "Fallback wiki index summary:" in res
    assert "- Authentication (auth): Auth uses JWT" in res
    assert "https://wiki.example.com/wiki/manifest.json" in calls


def _fake_wiki_query_urlopen(answer: str = "Wiki answer text"):
    class FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({"answer": answer}).encode()
    return lambda req, timeout=0: FakeResp()


def test_wiki_query_public_tier_with_token_warns(monkeypatch):
    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", _fake_wiki_query_urlopen("Public page content"))
    client = WikiClient(base_url="https://wiki.example.com", token="secret")
    monkeypatch.setattr(client, "manifest_meta", lambda: {"viewer_tier": "public", "page_count": 1})
    res = client.query("test question")
    assert res.startswith("WARNING:")
    assert "public tier" in res.lower()
    assert "token present but not elevating" in res
    assert "Public page content" in res
