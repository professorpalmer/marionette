"""Pilot-facing browser tools -- thin wrapper over the CDP engine.

The real browser engine lives in ``puppetmaster.browser_cdp`` (a stdlib Chrome
DevTools Protocol driver) so BOTH the interactive pilot AND agentic swarm workers
drive the SAME browser through one code path. This module just re-exports the
engine functions under the ``browser_*`` names the pilot's action dispatch calls,
keeping a stable local import surface (``from harness import browser``).

Every function returns a STRING and never raises. If Puppetmaster's engine isn't
importable, or a CDP call fails unexpectedly, a calm error message is returned
instead of crashing the chat turn.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import types
import uuid
from pathlib import Path
from typing import Optional

from .child_env import model_child_env
from .text_clean import replace_lone_surrogates

try:
    from puppetmaster import browser_cdp as _engine
    _ENGINE_ERR = ""
except Exception as _e:  # pragma: no cover - engine should always be importable
    _engine = None
    _ENGINE_ERR = f"browser engine unavailable: {_e}"


def _install_browser_url_gate() -> None:
    """Swap in-process CDP URL checks to is_safe_browser_url (loopback ok)."""
    if _engine is None:
        return
    try:
        from .url_safety import is_safe_browser_url
    except Exception:
        return

    def _url_ok(url: str):
        ok, reason = is_safe_browser_url(url)
        return bool(ok), ("" if ok else str(reason))

    _engine._url_ok = _url_ok


_install_browser_url_gate()


def _without_keys(popen):
    """*popen* that starts Chrome with no provider key and no HARNESS_TOKEN."""
    def launch(args, **kwargs):
        if any(str(arg).startswith("--remote-debugging-port=") for arg in args):
            kwargs.setdefault("env", model_child_env())
        return popen(args, **kwargs)

    return launch


def _install_engine_launch_env() -> None:
    if _engine is None:
        return
    # The engine's own name only: the real subprocess module stays as it is.
    names = dict(vars(subprocess))
    names["Popen"] = _without_keys(lambda args, **kwargs: subprocess.Popen(args, **kwargs))
    _engine.subprocess = types.SimpleNamespace(**names)
    try:
        from puppetmaster import win_process
    except ImportError:
        return
    # A Chrome with a temporary profile starts through this one.
    win_process.popen_owned = _without_keys(win_process.popen_owned)


_install_engine_launch_env()


def _install_engine_session() -> None:
    """Drop a DevTools connection that failed, so the next call makes a new one.

    The engine keeps the closed socket, and then each later call fails. The
    failed call is not sent again: a click can have run. Each text of a page
    also becomes valid here: a title can end in half of an emoji.
    """
    if _engine is None:
        return

    class _Session(_engine._Session):
        def _cmd(self, *args, **kwargs):
            ws = self.ws
            try:
                return super()._cmd(*args, **kwargs)
            except (OSError, ValueError):  # ValueError: a cut message
                if ws is not None:
                    ws.close()
                    if self.ws is ws:
                        self.ws = None
                raise

        def _eval(self, expr):
            value = super()._eval(expr)
            return replace_lone_surrogates(value) if isinstance(value, str) else value

        def ensure(self):
            if self.ws is not None:
                return None
            proc, owned = self.proc, (self.owns_proc, self.owns_profile, self.profile_dir)
            err = super().ensure()
            # The engine calls a browser on the known port foreign. After a new
            # connection to our own Chrome, it is still ours to end.
            if err is None and owned[0] and self.proc is proc:
                self.owns_proc, self.owns_profile, self.profile_dir = owned
            return err

    _engine._Session = _Session
    _engine._SESSION.__class__ = _Session


_install_engine_session()

# macOS bundle names, probed under both /Applications (system-wide) and
# ~/Applications (per-user installs, which is where Chrome lands for anyone
# without admin rights and where Beta/Dev/Canary channels usually live).
_MACOS_BROWSER_BUNDLES = (
    ("Google Chrome.app", "Google Chrome"),
    ("Google Chrome Beta.app", "Google Chrome Beta"),
    ("Google Chrome Dev.app", "Google Chrome Dev"),
    ("Google Chrome Canary.app", "Google Chrome Canary"),
    ("Chromium.app", "Chromium"),
)

# PATH names, probed after the bundles.
_CHROME_PATH_NAMES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "chrome",
)


def _macos_bundle_candidates() -> tuple:
    if sys.platform != "darwin":
        return ()
    roots = ("/Applications", os.path.expanduser("~/Applications"))
    return tuple(
        os.path.join(root, bundle, "Contents", "MacOS", executable)
        for root in roots
        for bundle, executable in _MACOS_BROWSER_BUNDLES
    )


_WINDOWS = os.name == "nt"


def _windows_candidates() -> tuple:
    """The folders of the Windows installers: they do not put Chrome on ``PATH``."""
    if not _WINDOWS:
        return ()
    roots = [os.environ.get(name, "") for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    return tuple(
        os.path.join(root, *product, "Application", "chrome.exe")
        for product in (("Google", "Chrome"), ("Chromium",))
        for root in roots
        if root
    )


def chrome_candidates() -> tuple:
    """Every standalone Chrome/Chromium path this host might have, in order."""
    return _macos_bundle_candidates() + _windows_candidates() + _CHROME_PATH_NAMES


def _reject_embedded_browser(path: str) -> bool:
    normalized = os.path.normpath(path)
    components = {part.lower() for part in normalized.split(os.sep)}
    executable_name = os.path.basename(normalized).lower()
    if executable_name.endswith(".exe"):
        executable_name = executable_name[:-4]
    return (
        "marionette.app" in components
        or "electron.app" in components
        or executable_name == "marionette"
        or executable_name == "electron"
        or executable_name.startswith("electron helper")
    )


def _chrome_executable_available(path: str) -> bool:
    if _reject_embedded_browser(path):
        return False
    if os.path.isfile(path) and os.access(path, os.X_OK):
        return True
    return bool(shutil.which(path))


def _find_standalone_chrome() -> Optional[str]:
    configured = os.environ.get("PM_BROWSER_CHROME", "").strip()
    if configured:
        return configured if _chrome_executable_available(configured) else None
    for candidate in chrome_candidates():
        if _chrome_executable_available(candidate):
            return candidate
    return None


def _small_browser() -> Optional[str]:
    """The browser with no window. Puppetmaster downloads it at the first use."""
    if os.environ.get("PM_BROWSER_CHROME", "").strip():
        return None
    from puppetmaster import small_browser
    return small_browser.program()


if _engine is not None and hasattr(_engine, "_find_chrome"):
    # The engine has a shorter list. The browser that the check finds is the one that starts.
    _engine._find_chrome = _find_standalone_chrome


# Filesystem/PATH probing across ~14 candidates is too expensive to repeat for
# every turn's tool schema, but must not go stale when the user installs Chrome
# or edits PM_BROWSER_CHROME. Cache per configured-executable value with a short
# TTL: an env change swaps the cache key and is visible immediately, while a
# fresh install shows up on the next refresh after the TTL.
# Value shape: cache_key -> (monotonic_ts, resolved_path | None)
_CHROME_PROBE_TTL_SECONDS = 30.0
_chrome_probe_cache: dict = {}


def _probe_standalone_chrome(*, refresh: bool = False) -> Optional[str]:
    """Resolve standalone Chrome once; reuse the cached path within the TTL."""
    if _ENGINE_ERR or _engine is None:
        return None
    key = os.environ.get("PM_BROWSER_CHROME", "").strip()
    now = time.monotonic()
    cached = _chrome_probe_cache.get(key)
    if cached is not None and not refresh and (now - cached[0]) < _CHROME_PROBE_TTL_SECONDS:
        return cached[1]
    path = _find_standalone_chrome() or _small_browser()
    _chrome_probe_cache.clear()
    _chrome_probe_cache[key] = (now, path)
    return path


def standalone_browser_available(*, refresh: bool = False) -> bool:
    """True when a real Chrome/Chromium (never Electron) can be driven via CDP.

    Cheap enough to call on every tool-schema refresh. ``refresh=True`` forces a
    re-probe for callers that just changed the browser configuration.
    """
    return _probe_standalone_chrome(refresh=refresh) is not None


def standalone_chrome_path(*, refresh: bool = False) -> Optional[str]:
    """Resolved standalone Chrome/Chromium path, or None when unavailable.

    Same Electron-rejection rules and probe cache as
    ``standalone_browser_available`` — never re-runs ``_find_standalone_chrome``
    after a cache hit. ``refresh=True`` forces a fresh probe for readiness UI
    after installs or ``PM_BROWSER_CHROME`` edits.
    """
    return _probe_standalone_chrome(refresh=refresh)


def _guard() -> Optional[str]:
    if _ENGINE_ERR:
        return _ENGINE_ERR
    if _engine is None:
        return "browser engine unavailable"
    if getattr(_engine, "__name__", "") == "puppetmaster.browser_cdp":
        configured = os.environ.get("PM_BROWSER_CHROME", "").strip()
        if configured:
            if _reject_embedded_browser(configured):
                return (
                    "browser unavailable: PM_BROWSER_CHROME must point to a "
                    "standalone Chrome/Chromium executable, not Marionette/Electron"
                )
            if not _chrome_executable_available(configured):
                return (
                    "browser unavailable: PM_BROWSER_CHROME does not name an "
                    "executable; install Chrome/Chromium or set PM_BROWSER_CHROME"
                )
        elif _find_standalone_chrome() is None and _small_browser() is None:
            return (
                "browser unavailable: install Chrome/Chromium or set "
                "PM_BROWSER_CHROME to its standalone executable"
            )
    return None


def _call(op_name: str, method_name: str, *args, session_id: str = "", **kwargs) -> str:
    """Run a CDP engine op; always return a string, never raise on the chat path."""
    try:
        from . import desktop_browser
        if desktop_browser.configured():
            return desktop_browser.call(session_id, op_name, _desktop_args(op_name, args))
    except Exception as exc:
        return f"desktop browser bridge failed: {exc}"
    err = _guard()
    if err:
        return err
    try:
        from .browser_auth import ensure_shared_browser_env
        ensure_shared_browser_env()
    except Exception:
        pass
    try:
        fn = getattr(_engine, method_name)
        result = fn(*args, **kwargs)
    except Exception as e:
        return f"{op_name} failed: {type(e).__name__}: {e}"
    if result is None:
        return f"{op_name} failed: empty result from browser engine"
    return result if isinstance(result, str) else str(result)


def _desktop_args(op_name: str, args: tuple) -> dict:
    names = {"navigate": ("url",), "click": ("ref",), "type": ("ref", "text"), "scroll": ("direction",)}.get(op_name, ())
    return dict(zip(names, args))


def browser_navigate(url: str, *, session_id: str = "") -> str:
    return _call("navigate", "navigate", url, session_id=session_id)


def browser_snapshot(*, session_id: str = "") -> str:
    return _call("snapshot", "snapshot", session_id=session_id)


def browser_click(ref: str, *, session_id: str = "") -> str:
    return _call("click", "click", ref, session_id=session_id)


def browser_type(ref: str, text: str, *, session_id: str = "") -> str:
    return _call("type", "type_text", ref, text, session_id=session_id)


def browser_scroll(direction: str = "down", *, session_id: str = "") -> str:
    return _call("scroll", "scroll", direction, session_id=session_id)


def browser_back(*, session_id: str = "") -> str:
    return _call("back", "back", session_id=session_id)


def browser_get_text(*, session_id: str = "") -> str:
    return _call("get_text", "get_text", session_id=session_id)


def browser_tabs(*, session_id: str = "") -> str:
    try:
        from . import desktop_browser
        if desktop_browser.configured():
            return desktop_browser.call(session_id, "tabs")
    except Exception as exc:
        return f"desktop browser bridge failed: {exc}"
    return "browser tabs unavailable outside the desktop browser"


def browser_input(*, session_id: str = "", **arguments) -> str:
    from .desktop_browser import call
    return call(session_id, "input", arguments)


def browser_tab_activate(tab_id: str, *, session_id: str = "") -> str:
    try:
        from . import desktop_browser
        if desktop_browser.configured():
            return desktop_browser.call(session_id, "tab_activate", {"tab_id": tab_id})
    except Exception as exc:
        return f"desktop browser bridge failed: {exc}"
    return "browser tabs unavailable outside the desktop browser"


def browser_screenshot(out_dir: Optional[str] = None, *, session_id: str = "") -> str:
    from . import desktop_browser
    if desktop_browser.configured():
        return desktop_browser.call(session_id, "screenshot")
    if out_dir is None or not str(out_dir).strip():
        dest = Path.home() / ".pmharness" / "browser-shots"
        dest.mkdir(parents=True, exist_ok=True)
        resolved = str(dest)
    else:
        resolved = out_dir
    with _shot_lock:
        return _own_shot_name(_call("screenshot", "screenshot", resolved, session_id=session_id))


_shot_lock = threading.Lock()


def _own_shot_name(result: str) -> str:
    """Give a saved picture its own name. The engine names it by the second, so
    the next one in that second would write over it."""
    saved = re.match(r"Saved screenshot to (.+)\.png \(view it", result)
    if saved is None:
        return result
    path = saved.group(1) + ".png"
    own = "%s-%s.png" % (saved.group(1), uuid.uuid4().hex[:8])
    try:
        os.replace(path, own)
    except OSError:
        return result
    return result.replace(path, own, 1)
