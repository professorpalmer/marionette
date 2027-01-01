"""Shared Chrome auth session for the interactive harness.

GrokBot and Hermes keep one visible browser with a durable profile so the
user can complete login/Cloudflare and later workers reuse that session.
This module publishes the ``PM_BROWSER_*`` env contract that
``puppetmaster.browser_cdp`` reads:

- ``PM_BROWSER_USER_DATA_DIR`` -- durable profile (cookies stay on disk)
- ``PM_BROWSER_CDP_PORT`` -- shared debugging port; workers attach
- ``PM_BROWSER_HEADED`` -- visible window for interactive login
- ``PM_BROWSER_SMALL`` -- 1: the profile has no sign-in, so the browser with no
  window of Puppetmaster is used (a full Chrome puts an icon in the Dock of a Mac)

Default on for the desktop app; off in CI and pytest unless
``HARNESS_BROWSER_AUTH=1``. Never logs cookies or passwords.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from .browser_real_profile import (
    existing_real_profile_copy,
    is_live_browser_user_data_dir,
    real_profile_enabled,
    snapshot_real_profile,
)

AUTH_ENV = "HARNESS_BROWSER_AUTH"
HEADED_ENV = "HARNESS_BROWSER_HEADED"
DEFAULT_CDP_PORT = "9333"
_TRUTHY = ("1", "true", "yes", "on")
_FALSY = ("0", "false", "no", "off")


def default_profile_dir() -> str:
    return str(Path.home() / ".pmharness" / "browser-profile")


def _small_profile_dir() -> str:
    """The profile of the small browser. It cannot read the sign-ins that Chrome stores."""
    return default_profile_dir() + "-small"


def _signed_in_mark() -> Path:
    """This file says that the user opened a sign-in window with the Chrome profile."""
    return Path(default_profile_dir()) / ".marionette-sign-in"


def _is_ci_or_pytest() -> bool:
    if (os.environ.get("CI") or "").strip().lower() in _TRUTHY:
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return False


def auth_env_enabled() -> bool:
    raw = (os.environ.get(AUTH_ENV) or "").strip().lower()
    if raw in _FALSY:
        return False
    if raw in _TRUTHY:
        return True
    return not _is_ci_or_pytest()


def headed_enabled() -> bool:
    raw = (os.environ.get(HEADED_ENV) or "").strip().lower()
    if raw in _FALSY:
        return False
    if raw in _TRUTHY:
        return True
    return False


def ensure_shared_browser_env(*, headed: Optional[bool] = None, snapshot: bool = True) -> dict:
    """Idempotently publish the shared CDP env. Returns the applied map.

    Best-effort: never raises. The harness process also marks itself as the
    Chrome janitor so worker atexit does not kill the shared window.

    ``snapshot=False`` publishes CDP/janitor and reuses a prior copy without
    touching Chrome's Cookies DB — session init must use that so a live
    Chrome lock cannot block listen.
    """
    applied: dict = {}
    try:
        if not auth_env_enabled() and headed is None:
            return applied
        if headed is True:
            os.environ["PM_BROWSER_HEADED"] = "1"
        elif headed is False:
            os.environ["PM_BROWSER_HEADED"] = "0"
        elif headed_enabled() and "PM_BROWSER_HEADED" not in os.environ:
            os.environ["PM_BROWSER_HEADED"] = "1"
        current_profile = (os.environ.get("PM_BROWSER_USER_DATA_DIR") or "").strip()
        if current_profile and is_live_browser_user_data_dir(current_profile):
            os.environ.pop("PM_BROWSER_USER_DATA_DIR", None)
        ours = (default_profile_dir(), _small_profile_dir())
        chosen = (os.environ.get("PM_BROWSER_USER_DATA_DIR") or "").strip()
        if chosen in ours:
            os.environ.pop("PM_BROWSER_USER_DATA_DIR")  # a sign-in can change the choice
        if not (os.environ.get("PM_BROWSER_USER_DATA_DIR") or "").strip():
            if real_profile_enabled():
                if snapshot:
                    copy_dir, _err = snapshot_real_profile()
                    if copy_dir:
                        os.environ["PM_BROWSER_USER_DATA_DIR"] = copy_dir
                else:
                    existing = existing_real_profile_copy()
                    if existing:
                        os.environ["PM_BROWSER_USER_DATA_DIR"] = existing
            if not (os.environ.get("PM_BROWSER_USER_DATA_DIR") or "").strip():
                if snapshot or chosen in ours or not real_profile_enabled():
                    window = (os.environ.get("PM_BROWSER_HEADED") or "").strip().lower() in _TRUTHY
                    path = ours[0] if window or _signed_in_mark().exists() else ours[1]
                    Path(path).mkdir(parents=True, exist_ok=True)
                    os.environ["PM_BROWSER_USER_DATA_DIR"] = path
        if (os.environ.get("PM_BROWSER_SMALL") or "").strip() != "0":
            if os.environ.get("PM_BROWSER_USER_DATA_DIR") == ours[1]:
                os.environ["PM_BROWSER_SMALL"] = "1"
            else:
                os.environ.pop("PM_BROWSER_SMALL", None)
        if not (os.environ.get("PM_BROWSER_CDP_PORT") or "").strip():
            os.environ["PM_BROWSER_CDP_PORT"] = DEFAULT_CDP_PORT
        applied = {
            "headed": os.environ.get("PM_BROWSER_HEADED", ""),
            "user_data_dir": os.environ.get("PM_BROWSER_USER_DATA_DIR", ""),
            "cdp_port": os.environ.get("PM_BROWSER_CDP_PORT", ""),
        }
        try:
            from puppetmaster import browser_cdp as engine
            setter = getattr(engine, "set_janitor", None)
            if callable(setter):
                setter(True)
        except Exception:
            pass
    except Exception:
        return applied
    return applied


def _note_sign_in(engine) -> None:
    """Later runs use the Chrome profile, when the window of the sign-in did open."""
    try:
        info = getattr(engine, "session_info", None)
        if info is None or info().get("connected"):
            _signed_in_mark().touch()
    except Exception:
        pass


def browser_auth_handoff(url: str) -> str:
    """Open ``url`` in the shared visible Chrome. Never return cookies."""
    target = (url or "").strip()
    if not target:
        return "auth handoff failed: url is required"
    ensure_shared_browser_env(headed=True)
    try:
        from . import browser as _browser
    except Exception as e:
        return "auth handoff failed: %s" % e
    refused = _browser._guard()
    if refused:
        return refused
    engine = getattr(_browser, "_engine", None)
    if engine is not None:
        fn = getattr(engine, "auth_handoff", None)
        if callable(fn):
            try:
                result = fn(target)
            except Exception as e:
                return "auth handoff failed: %s: %s" % (type(e).__name__, e)
            if result is None:
                return "auth handoff failed: empty result from browser engine"
            _note_sign_in(engine)
            return result if isinstance(result, str) else str(result)
    # Older puppetmaster-ai: env is published; navigate still uses the shared
    # profile/port even if the window stays headless until the engine is updated.
    nav = _browser.browser_navigate(target)
    _note_sign_in(engine)
    port = os.environ.get("PM_BROWSER_CDP_PORT", DEFAULT_CDP_PORT)
    profile = os.environ.get("PM_BROWSER_USER_DATA_DIR", default_profile_dir())
    return (
        "%s\n\nAuth handoff: a harness Chrome session is open at that URL "
        "(port=%s, profile=%s). Complete login or Cloudflare in the visible "
        "window if one appeared. Do not paste passwords or cookies into chat. "
        "Workers attach to this same CDP port."
        % (nav, port, profile)
    )
