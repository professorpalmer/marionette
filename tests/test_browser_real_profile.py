"""Consent-gated real Chromium profile snapshot: copy, lock, wipe, env wire."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import harness.browser_auth as auth
import harness.browser_real_profile as rp


def _write_cookie_db(path: Path, marker: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE cookies (host TEXT, name TEXT, value TEXT)")
        conn.execute(
            "INSERT INTO cookies VALUES ('example.com', 'sid', ?)", (marker,)
        )
        conn.commit()
    finally:
        conn.close()


def _cookie_marker(path: Path) -> str:
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("SELECT value FROM cookies WHERE name = 'sid'").fetchone()
        return row[0] if row else ""
    finally:
        conn.close()


def _make_src(root: Path, last_used: str = "Default", marker: str = "v1") -> Path:
    profile = root / last_used
    (profile / "Network").mkdir(parents=True)
    (profile / "Cache" / "Cache_Data").mkdir(parents=True)
    (profile / "Cache" / "Cache_Data" / "big").write_text("x" * 100)
    (profile / "Preferences").write_text("{}", encoding="utf-8")
    _write_cookie_db(profile / "Cookies", marker)
    _write_cookie_db(profile / "Network" / "Cookies", marker + "-net")
    (root / "Local State").write_text(
        json.dumps({"profile": {"last_used": last_used}}),
        encoding="utf-8",
    )
    return root



def test_snapshot_refuses_without_consent(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_BROWSER_REAL_PROFILE", raising=False)
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    src = _make_src(tmp_path / "real")
    copy_dir, err = rp.snapshot_real_profile("chrome", src=src)
    assert copy_dir is None
    assert err is not None
    assert "consent" in err


def test_snapshot_copies_auth_skips_cache_and_last_used(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_BROWSER_REAL_PROFILE", "1")
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    src = _make_src(tmp_path / "real", last_used="Profile 1", marker="from-p1")
    (src / "Default").mkdir()
    _write_cookie_db(src / "Default" / "Cookies", "from-default")

    copy_dir, err = rp.snapshot_real_profile("chrome", src=src)
    assert err is None
    assert copy_dir == str(tmp_path / "home" / ".pmharness" / "browser-profile-real" / "chrome")
    dest = Path(copy_dir)
    assert dest.joinpath("Local State").is_file()
    assert dest.joinpath(".marionette-snapshot-complete").read_text(encoding="utf-8") == "Profile 1"
    assert _cookie_marker(dest / "Default" / "Cookies") == "from-p1"
    assert (dest / "Default" / "Preferences").is_file()
    assert not (dest / "Default" / "Cache").exists()
    assert not (dest / "SingletonLock").exists()



def test_cleanup_wipes_copy_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_BROWSER_REAL_PROFILE", "1")
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    src = _make_src(tmp_path / "real")
    copy_dir, err = rp.snapshot_real_profile("chrome", src=src)
    assert err is None and Path(copy_dir).is_dir()
    monkeypatch.setenv("PM_BROWSER_USER_DATA_DIR", copy_dir)
    rp.cleanup_real_profile_snapshots()
    assert not Path(copy_dir).exists()
    assert (os.environ.get("PM_BROWSER_USER_DATA_DIR") or "") == ""
    rp.cleanup_real_profile_snapshots()



def test_ensure_shared_browser_env_rejects_live_chrome_dir(tmp_path, monkeypatch):
    home = tmp_path / "home"
    live = home / "Library" / "Application Support" / "Google" / "Chrome"
    live.mkdir(parents=True)
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(auth.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(rp.platform, "system", lambda: "Linux")
    monkeypatch.setenv("HARNESS_BROWSER_AUTH", "1")
    monkeypatch.delenv("HARNESS_BROWSER_REAL_PROFILE", raising=False)
    monkeypatch.setenv("PM_BROWSER_USER_DATA_DIR", str(live))
    monkeypatch.delenv("PM_BROWSER_CDP_PORT", raising=False)
    applied = auth.ensure_shared_browser_env()
    assert applied["user_data_dir"] == str(home / ".pmharness" / "browser-profile")
    assert live.is_dir()



def test_ensure_shared_browser_env_falls_back_when_snapshot_fails(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(auth.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(
        rp,
        "real_profile_data_dir",
        lambda browser="chrome", system=None: tmp_path / "missing-chrome",
    )
    monkeypatch.setenv("HARNESS_BROWSER_AUTH", "1")
    monkeypatch.setenv("HARNESS_BROWSER_REAL_PROFILE", "1")
    monkeypatch.delenv("PM_BROWSER_USER_DATA_DIR", raising=False)
    monkeypatch.delenv("PM_BROWSER_CDP_PORT", raising=False)
    applied = auth.ensure_shared_browser_env()
    assert applied["user_data_dir"] == str(home / ".pmharness" / "browser-profile")



def test_copy_failure_that_is_not_a_lock_reports_its_real_cause(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_BROWSER_REAL_PROFILE", "1")
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    src = _make_src(tmp_path / "real")
    (src / "Default" / "Cookies").write_bytes(b"not a sqlite file" * 64)
    copy_dir, err = rp.snapshot_real_profile("chrome", src=src)
    assert copy_dir is None
    assert not err.startswith("profile locked:")
    # The exception class differs across SQLite builds; the cause text does not.
    assert err.startswith("could not copy Cookies from the browser profile: ")
    assert "file is not a database" in err
