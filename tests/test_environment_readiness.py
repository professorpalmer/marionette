"""Browser + analyzer readiness contract (optional prerequisites)."""
from __future__ import annotations

from types import SimpleNamespace

from harness.api.environment import EnvironmentServices, get_environment_readiness
from harness.environment_readiness import (
    browser_remedy,
    build_environment_readiness,
)
from harness.lsp_code_intelligence import LspToolAvailability



def test_browser_remedy_platform_aware(monkeypatch):
    monkeypatch.setattr("harness.environment_readiness.sys.platform", "darwin")
    text = browser_remedy(available=False)
    assert "Chrome" in text
    assert "PM_BROWSER_CHROME" in text
    assert "Electron" in text

    monkeypatch.setattr("harness.environment_readiness.sys.platform", "linux")
    text = browser_remedy(available=False)
    assert "chromium" in text.lower() or "Chrome" in text
    assert "PM_BROWSER_CHROME" in text

    monkeypatch.setattr("harness.environment_readiness.sys.platform", "win32")
    text = browser_remedy(available=False)
    assert "chrome.exe" in text or "Chrome" in text
    assert "PM_BROWSER_CHROME" in text

    configured = browser_remedy(available=False, configured="/bad/Electron")
    assert "PM_BROWSER_CHROME" in configured
    assert "Electron" in configured or "standalone" in configured.lower()



def test_build_readiness_uses_probes(monkeypatch, tmp_path):
    monkeypatch.setenv("PM_BROWSER_CHROME", "")
    monkeypatch.setattr(
        "harness.browser.standalone_chrome_path",
        lambda refresh=False: None,
    )
    monkeypatch.setattr(
        "harness.lsp_code_intelligence.discover_lsp_tools",
        lambda root=None, which_fn=None: LspToolAvailability(
            python_pyright=None,
            python_pyright_langserver=None,
            typescript_tsc=None,
            typescript_tsserver=None,
            typescript_typescript_language_server=None,
        ),
    )
    payload = build_environment_readiness(root=str(tmp_path), refresh=True)
    assert payload["browser"]["available"] is False
    assert payload["browser"]["remedy"]
    assert payload["python_analyzer"]["available"] is False
    assert "pyright" in payload["python_analyzer"]["remedy"]
    assert payload["typescript_analyzer"]["available"] is False
    assert payload["workspace_root"] == str(tmp_path)

    monkeypatch.setattr(
        "harness.browser.standalone_chrome_path",
        lambda refresh=False: "/usr/bin/google-chrome",
    )
    monkeypatch.setattr(
        "harness.lsp_code_intelligence.discover_lsp_tools",
        lambda root=None, which_fn=None: LspToolAvailability(
            python_pyright=str(tmp_path / "pyright"),
            python_pyright_langserver=None,
            typescript_tsc=str(tmp_path / "tsc"),
            typescript_tsserver=None,
            typescript_typescript_language_server=None,
        ),
    )
    payload = build_environment_readiness(root=str(tmp_path), refresh=True)
    assert payload["browser"]["available"] is True
    assert payload["browser"]["path"] == "/usr/bin/google-chrome"
    assert payload["browser"]["remedy"] == ""
    assert payload["python_analyzer"]["available"] is True
    assert payload["typescript_analyzer"]["available"] is True



def test_get_environment_readiness_api(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "harness.environment_readiness.build_environment_readiness",
        lambda root="", refresh=False: {
            "browser": {"available": False, "path": None, "remedy": "install Chrome"},
            "python_analyzer": {"available": True, "path": "/x/pyright", "remedy": ""},
            "typescript_analyzer": {"available": False, "path": None, "remedy": "install tsc"},
            "workspace_root": root,
        },
    )
    svc = EnvironmentServices(get_repo=lambda: str(tmp_path))
    code, body = get_environment_readiness("1", svc)
    assert code == 200
    assert body["workspace_root"] == str(tmp_path)
    assert body["browser"]["available"] is False
    assert body["python_analyzer"]["available"] is True



def test_readiness_cache_invalidates_when_pm_browser_chrome_changes(
    monkeypatch, tmp_path,
):
    """Changing PM_BROWSER_CHROME must not serve a stale 30s readiness hit."""
    import harness.browser as browser

    chrome = tmp_path / "google-chrome"
    chrome.write_text("#!/bin/sh\n", encoding="utf-8")
    chrome.chmod(0o755)
    electron = tmp_path / "Marionette.app" / "Contents" / "MacOS" / "Marionette"
    electron.parent.mkdir(parents=True)
    electron.write_text("#!/bin/sh\n", encoding="utf-8")
    electron.chmod(0o755)

    probes = {"n": 0}

    def counting_discover(*, root=None, which_fn=None):
        probes["n"] += 1
        return LspToolAvailability(
            python_pyright=None,
            python_pyright_langserver=None,
            typescript_tsc=None,
            typescript_tsserver=None,
            typescript_typescript_language_server=None,
        )

    monkeypatch.setattr(
        "harness.lsp_code_intelligence.discover_lsp_tools",
        counting_discover,
    )
    monkeypatch.setattr(browser, "_ENGINE_ERR", "")
    monkeypatch.setattr(browser, "_engine", SimpleNamespace(__name__="puppetmaster.browser_cdp"))
    browser._chrome_probe_cache.clear()

    root = str(tmp_path)
    monkeypatch.setenv("PM_BROWSER_CHROME", str(chrome))
    first = build_environment_readiness(root=root, refresh=False)
    assert first["browser"]["available"] is True
    assert first["browser"]["path"] == str(chrome)
    assert probes["n"] == 1

    # Same env + workspace: reuse readiness cache (no second LSP discover).
    again = build_environment_readiness(root=root, refresh=False)
    assert again["browser"]["available"] is True
    assert probes["n"] == 1

    # Point at embedded Electron — must re-probe and reject, not reuse chrome hit.
    browser._chrome_probe_cache.clear()
    monkeypatch.setenv("PM_BROWSER_CHROME", str(electron))
    rejected = build_environment_readiness(root=root, refresh=False)
    assert probes["n"] == 2
    assert rejected["browser"]["available"] is False
    assert "Electron" in rejected["browser"]["remedy"] or "Marionette" in rejected[
        "browser"
    ]["remedy"]
    assert rejected["browser"]["path"] is None

    assert browser._reject_embedded_browser("Marionette.exe") and not browser._reject_embedded_browser("chrome.exe")

    # Workspace key still partitions the cache independently of chrome env.
    other = tmp_path / "other-ws"
    other.mkdir()
    monkeypatch.setenv("PM_BROWSER_CHROME", str(chrome))
    browser._chrome_probe_cache.clear()
    other_payload = build_environment_readiness(root=str(other), refresh=False)
    assert probes["n"] == 3
    assert other_payload["workspace_root"] == str(other)
    assert other_payload["browser"]["available"] is True


def test_standalone_chrome_path_reuses_cached_probe(monkeypatch, tmp_path):
    import harness.browser as browser

    chrome = tmp_path / "google-chrome"
    chrome.write_text("#!/bin/sh\n", encoding="utf-8")
    chrome.chmod(0o755)
    finds = {"n": 0}

    def counting_find():
        finds["n"] += 1
        return str(chrome)

    monkeypatch.delenv("PM_BROWSER_CHROME", raising=False)
    monkeypatch.setattr(browser, "_find_standalone_chrome", counting_find)
    browser._chrome_probe_cache.clear()
    monkeypatch.setattr(browser, "_ENGINE_ERR", "")
    monkeypatch.setattr(browser, "_engine", SimpleNamespace(__name__="puppetmaster.browser_cdp"))

    assert browser.standalone_browser_available(refresh=True) is True
    assert finds["n"] == 1
    assert browser.standalone_chrome_path() == str(chrome)
    assert browser.standalone_chrome_path() == str(chrome)
    # Path must not re-run _find_standalone_chrome after the shared cache hit.
    assert finds["n"] == 1
