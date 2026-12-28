"""Manual rule/skill authoring endpoints + Windows-safe slug/write round-trips."""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer


from harness.rule_store import RuleStore
from harness.skill_store import SkillStore


def _server():
    import harness.server as srv
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _headers(srv):
    return {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN}


def _get(port, path, srv):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"X-Harness-Token": srv._TOKEN},
        method="GET",
    )
    return urllib.request.urlopen(req, timeout=10)


def _post(port, path, body, headers):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=10)



def test_manual_update_and_remove_endpoints(tmp_path, monkeypatch):
    import harness.server as srv

    monkeypatch.setattr(srv, "_skills", SkillStore(root=str(tmp_path / "skills")))
    monkeypatch.setattr(srv, "_rules", RuleStore(path=str(tmp_path / "rules.json")))

    httpd, port, srv_mod = _server()
    hdrs = _headers(srv_mod)
    try:
        rule = json.loads(
            _post(port, "/api/rules/add", {"text": "Use venv python"}, hdrs).read()
        )
        updated = json.loads(
            _post(port, "/api/rules/update",
                  {"slug": rule["slug"], "text": "Always use venv python", "scope": "repo"},
                  hdrs).read()
        )
        assert updated["text"] == "Always use venv python"
        assert updated["scope"] == "repo"
        rule_slug_for_remove = updated["slug"]

        skill = json.loads(
            _post(port, "/api/skills/add",
                  {"name": "Map auth", "description": "trace flow", "body": "grep auth"},
                  hdrs).read()
        )
        patched = json.loads(
            _post(port, "/api/skills/update",
                  {"slug": skill["slug"], "body": "1. grep auth\n2. read middleware"},
                  hdrs).read()
        )
        assert patched["ok"] is True
        skills_after = json.loads(_get(port, "/api/skills", srv_mod).read())
        updated_skill = next(s for s in skills_after if s["slug"] == skill["slug"])
        assert "grep auth" in updated_skill["body"]

        rm_rule = json.loads(_post(port, "/api/rules/remove", {"slug": rule_slug_for_remove}, hdrs).read())
        rm_skill = json.loads(_post(port, "/api/skills/remove", {"slug": skill["slug"]}, hdrs).read())
        assert rm_rule["ok"] is True
        assert rm_skill["ok"] is True

        rules = json.loads(_get(port, "/api/rules", srv_mod).read())
        skills = json.loads(_get(port, "/api/skills", srv_mod).read())
        assert not any(r["slug"] == rule_slug_for_remove for r in rules)
        assert not any(s["slug"] == skill["slug"] for s in skills)
    finally:
        httpd.shutdown()
