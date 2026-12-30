"""Browser tool wrapper: disabled / CDP error paths must return calm strings."""
from __future__ import annotations

import types

import harness.browser as browser
import pytest


@pytest.fixture
def restore_engine():
    """Restore harness.browser engine globals after each test mutates them."""
    prev_engine = browser._engine
    prev_err = browser._ENGINE_ERR
    yield
    browser._engine = prev_engine
    browser._ENGINE_ERR = prev_err


def _fake_engine(**methods):
    eng = types.SimpleNamespace()
    for name, fn in methods.items():
        setattr(eng, name, fn)
    return eng


def test_disabled_engine_returns_calm_errors_without_raising(restore_engine):
    browser._engine = None
    browser._ENGINE_ERR = "browser engine unavailable: import failed"

    assert "unavailable" in browser.browser_navigate("https://example.com")
    assert "unavailable" in browser.browser_snapshot()
    assert "unavailable" in browser.browser_click("@e1")
    assert "unavailable" in browser.browser_screenshot()



def test_navigate_engine_exception_is_calm(restore_engine):
    def boom(url):
        raise RuntimeError("cdp socket closed")

    browser._ENGINE_ERR = ""
    browser._engine = _fake_engine(navigate=boom)

    out = browser.browser_navigate("https://example.com")
    assert out.startswith("navigate failed:")
    assert "RuntimeError" in out
    assert "cdp socket closed" in out



def test_guard_rejects_marionette_pm_browser_chrome(monkeypatch, restore_engine):
    monkeypatch.setenv("PM_BROWSER_CHROME", "/Applications/Marionette.app/Contents/MacOS/Marionette")
    browser._ENGINE_ERR = ""
    browser._engine = _fake_engine(__name__="puppetmaster.browser_cdp")
    out = browser.browser_navigate("https://example.com")
    assert "Marionette/Electron" in out


def test_windows_finds_chrome_in_the_folder_of_its_installer(monkeypatch, tmp_path):
    """The Windows installer does not put Chrome on PATH. The engine starts the one that we find."""
    from puppetmaster import browser_cdp

    chrome = tmp_path / "Google" / "Chrome" / "Application" / "chrome.exe"
    chrome.parent.mkdir(parents=True)
    chrome.write_text("")
    chrome.chmod(0o755)
    monkeypatch.delenv("PM_BROWSER_CHROME", raising=False)
    for name in ("ProgramFiles", "ProgramFiles(x86)"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(browser, "_WINDOWS", True)
    monkeypatch.setattr(browser, "_macos_bundle_candidates", lambda: ())
    assert browser_cdp._find_chrome() == str(chrome)
