"""Boot must restore the last project from workspace.json when HARNESS_REPO
is unset, and leave repo empty on first launch (no workspace.json).

Regression: Electron used to force HARNESS_REPO=<marionette checkout> on every
spawn, so this restore path never ran and the UI always opened Marionette.
"""
from __future__ import annotations

import json
import os
import sys


import pytest

_HTTP_TIMEOUT = 15.0 if sys.platform == "win32" else 5.0
_STRESS_ROUNDS = 8 if sys.platform == "win32" else 12
_SERVE_THREAD_NAME = "test-workspace-boot-restore-httpd"



@pytest.fixture
def reload_server(monkeypatch, tmp_path):
    """Import harness.server against an isolated state dir (never real home)."""
    def _reload(**env):
        monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
        for key in ("HARNESS_REPO", "HARNESS_DRIVER"):
            if key in env:
                if env[key] is None:
                    monkeypatch.delenv(key, raising=False)
                else:
                    monkeypatch.setenv(key, env[key])
            else:
                monkeypatch.delenv(key, raising=False)
        import importlib
        import harness.server as server
        importlib.reload(server)
        return server

    return _reload


def test_boot_restores_last_project_when_harness_repo_unset(reload_server, tmp_path):
    repo = tmp_path / "last-project"
    repo.mkdir()
    (tmp_path / "workspace.json").write_text(
        json.dumps({"repo": str(repo), "recent": [str(repo)]}),
        encoding="utf-8",
    )
    srv = reload_server(HARNESS_REPO=None)
    assert srv._cfg.repo == str(repo)
    assert os.environ.get("HARNESS_REPO") == str(repo)



def test_boot_skips_workspace_when_harness_repo_already_set(reload_server, tmp_path):
    saved = tmp_path / "saved-project"
    saved.mkdir()
    forced = tmp_path / "forced-project"
    forced.mkdir()
    (tmp_path / "workspace.json").write_text(
        json.dumps({"repo": str(saved)}),
        encoding="utf-8",
    )
    srv = reload_server(HARNESS_REPO=str(forced))
    assert srv._cfg.repo == str(forced)
    assert os.environ.get("HARNESS_REPO") == str(forced)



def test_boot_skips_app_install_root_and_scrubs_recents(reload_server, tmp_path, monkeypatch):
    """~/.marionette/marionette (and MARIONETTE_APP_ROOT) must never auto-open."""
    user_proj = tmp_path / "dugout"
    user_proj.mkdir()
    app_root = tmp_path / "app-checkout"
    app_root.mkdir()
    (tmp_path / "workspace.json").write_text(
        json.dumps({
            "repo": str(app_root),
            "recents": [str(app_root), str(user_proj)],
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("MARIONETTE_APP_ROOT", str(app_root))
    srv = reload_server(HARNESS_REPO=None)
    assert srv._cfg.repo == str(user_proj)
    assert os.environ.get("HARNESS_REPO") == str(user_proj)
    data = json.loads((tmp_path / "workspace.json").read_text(encoding="utf-8"))
    assert data["repo"] == str(user_proj)
    assert str(app_root) not in data["recents"]
    assert str(user_proj) in data["recents"]



def test_boot_purges_empty_app_root_session_rows(reload_server, tmp_path, monkeypatch):
    """Empty app-root rows (zero tokens, no transcript body) are deleted at
    boot together with their transcript files; non-empty rows are kept."""
    user_proj = tmp_path / "proj"
    user_proj.mkdir()
    app_root = tmp_path / "App-Checkout"
    app_root.mkdir()
    (tmp_path / "workspace.json").write_text(
        json.dumps({"repo": str(user_proj)}),
        encoding="utf-8",
    )
    trans_dir = tmp_path / "transcripts"
    trans_dir.mkdir()
    (trans_dir / "empty1.json").write_text(
        json.dumps({"history": [], "display": []}), encoding="utf-8"
    )
    (trans_dir / "busy1.json").write_text(
        json.dumps({"history": [{"role": "user", "content": "hi"}], "display": []}),
        encoding="utf-8",
    )
    (tmp_path / "harness_sessions.json").write_text(json.dumps({
        "sessions": [
            {"id": "empty1", "title": "New session", "created": 1.0,
             "workspace_root": str(app_root)},
            {"id": "busy1", "title": "Real work", "created": 2.0,
             "workspace_root": str(app_root)},
            {"id": "user1", "title": "User", "created": 3.0,
             "workspace_root": str(user_proj)},
        ],
        "active": "empty1",
    }), encoding="utf-8")
    monkeypatch.setenv("MARIONETTE_APP_ROOT", str(app_root))
    srv = reload_server(HARNESS_REPO=None)
    ids = {s["id"] for s in srv._sessions.rows()}
    assert "empty1" not in ids
    assert "busy1" in ids
    assert "user1" in ids
    assert not (trans_dir / "empty1.json").exists()
    assert (trans_dir / "busy1.json").exists()
    # Active was the purged empty row; promotion lands on the restored repo.
    assert srv._sessions.active == "user1"
