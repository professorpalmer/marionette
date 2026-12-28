"""Characterization tests for reviews + registry API peels."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

from harness.api.reviews import (
    ReviewServices,
    get_reviews,
    post_inline_edit,
)
from harness.api.registry import (
    RegistryServices,
    get_roles,
    post_roles,
)


# --- reviews -----------------------------------------------------------------


def _review_svc(pilot, repo="/r"):
    return ReviewServices(
        cfg=SimpleNamespace(repo=repo),
        get_pilot=lambda: pilot,
        resolve_editor_path=lambda r, p: (r, p),
        strip_markdown_fences=lambda t: t.replace("```", ""),
    )



def test_get_reviews_cold_and_pending():
    cold = SimpleNamespace()
    code, listing = get_reviews(_review_svc(cold))
    assert code == 200 and listing == []

    lock = threading.Lock()
    pending = {"r1": {"id": "r1"}}
    hot = SimpleNamespace(_pending_reviews_lock=lock, _pending_reviews=pending)
    code2, listing2 = get_reviews(_review_svc(hot))
    assert code2 == 200 and listing2[0]["id"] == "r1"


def test_inline_edit_gates(tmp_path):
    pilot = SimpleNamespace(pilot=None)
    svc = _review_svc(pilot, repo=str(tmp_path / "missing"))
    assert post_inline_edit({"path": "a.py"}, svc)[0] == 400

    repo = tmp_path / "repo"
    repo.mkdir()
    svc2 = _review_svc(pilot, repo=str(repo))
    assert post_inline_edit({}, svc2)[0] == 400
    code, payload = post_inline_edit({"path": "a.py", "selection": "x"}, svc2)
    assert code == 200 and payload["ok"] is False



# --- registry ----------------------------------------------------------------



def test_roles_roundtrip(tmp_path, monkeypatch):
    from harness.registry_wizard import REAL_BASE_SCORES

    role = next(iter(REAL_BASE_SCORES))
    path = tmp_path / "routing.json"
    monkeypatch.setattr(
        "harness.registry_wizard.get_routing_file_path", lambda: str(path)
    )
    written = {}

    def _write(p, data, chmod_mode=None):
        written["data"] = data
        path.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr("harness.registry_wizard.write_json_atomic", _write)
    svc = RegistryServices(diag=lambda *a: None)

    code, bad = post_roles({"overrides": {"not-a-role": 1}}, svc)
    assert code == 400
    code, bad_pol = post_roles(
        {"overrides": {role: 50}, "routing_policy": "nope"}, svc
    )
    assert code == 400

    code, ok = post_roles(
        {"overrides": {role: 50}, "routing_policy": "cheap"}, svc
    )
    assert code == 200 and ok["routing_policy"] == "cheap"
    assert ok["overrides"][role] == 50

    code2, listing = get_roles(svc)
    assert code2 == 200
    assert listing["roles"][role] == 50
    assert listing["routing_policy"] == "cheap"
