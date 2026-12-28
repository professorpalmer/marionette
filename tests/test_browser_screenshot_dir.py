"""browser_screenshot defaults off /tmp into ~/.pmharness/browser-shots."""
from __future__ import annotations


import harness.browser as browser



def test_browser_screenshot_explicit_out_dir_unchanged(monkeypatch, tmp_path):
    captured = []

    def _capture(op_name, method_name, *args, **kwargs):
        captured.append(args[0] if args else kwargs.get("out_dir"))
        return "ok"

    monkeypatch.setattr(browser, "_call", _capture)
    explicit = str(tmp_path / "custom-shots")
    assert browser.browser_screenshot(explicit) == "ok"
    assert captured == [explicit]
