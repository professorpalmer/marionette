"""Consent-gated snapshot of the user's real Chromium profile auth files.

When ``HARNESS_BROWSER_REAL_PROFILE`` is on, copy last-used Chrome / Chromium
/ Edge / Brave auth files into a Marionette-owned directory and launch against
that copy — never the live user-data-dir (SingletonLock / Chrome >= 136).
Default off, including on desktop, until the user consents. Under pytest/CI
the flag stays off unless the env is explicitly truthy.

Never logs or returns cookies or passwords. Never kills the user's browser.
A locked cookie DB fails the copy after a short timeout (Chrome holds Cookies
open). If a prior snapshot exists, reuse it; otherwise fail closed so we do
not launch a silently signed-out copy. Never blocks process startup.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Optional, Tuple
from urllib.request import pathname2url

REAL_PROFILE_ENV = "HARNESS_BROWSER_REAL_PROFILE"
_TRUTHY = ("1", "true", "yes", "on")
_SNAPSHOT_DONE_MARKER = ".marionette-snapshot-complete"
_COPY_ROOT_NAME = "browser-profile-real"
AUTH_DB_COPY_TIMEOUT_S = 2.0
_PROFILE_LOCKED = (
    "profile locked: cookie database is in use. Fully quit Chrome "
    "(including any background/tray instance) and retry. Closing "
    "Chrome may be required on Windows if the copy fails."
)

# Profile-dir names skipped on the first copytree. Auth SQLite files are
# excluded here and copied via online-backup so a live Chrome lock cannot
# abort the tree copy or leave a torn DB.
_COPYTREE_IGNORES = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "Service Worker",
    "Crashpad",
    "Cookies",
    "Login Data",
    "Login Data For Account",
    "Web Data",
    "*-journal",
    "*-wal",
    "*-shm",
    "SingletonLock",
    "SingletonSocket",
    "SingletonCookie",
)

_AUTH_DB_RELS = (
    "Cookies",
    "Network/Cookies",
    "Login Data",
    "Login Data For Account",
    "Web Data",
)
_AUTH_PLAIN_RELS = ("Preferences",)

_BROWSER_PATHS = {
    "chrome": (
        ("Google", "Chrome"),
        ("Google", "Chrome", "User Data"),
        "google-chrome",
    ),
    "edge": (
        ("Microsoft Edge",),
        ("Microsoft", "Edge", "User Data"),
        "microsoft-edge",
    ),
    "brave": (
        ("BraveSoftware", "Brave-Browser"),
        ("BraveSoftware", "Brave-Browser", "User Data"),
        "BraveSoftware/Brave-Browser",
    ),
    "chromium": (
        ("Chromium",),
        ("Chromium", "User Data"),
        "chromium",
    ),
}

_LINUX_SNAP_PARTS = {
    "chrome": ("snap", "google-chrome", "current", ".config", "google-chrome"),
    "chromium": ("snap", "chromium", "common", "chromium"),
    "brave": ("snap", "brave", "current", ".config", "BraveSoftware", "Brave-Browser"),
}

_LINUX_FLATPAK_IDS = {
    "chrome": "com.google.Chrome",
    "chromium": "org.chromium.Chromium",
    "brave": "com.brave.Browser",
    "edge": "com.microsoft.Edge",
}


def is_live_browser_user_data_dir(path: str, system: Optional[str] = None) -> bool:
    """True when ``path`` is (or is inside) a real installed-browser profile."""
    raw = (path or "").strip()
    if not raw:
        return False
    try:
        resolved = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    hosts = (system,) if system else ("Darwin", "Windows", "Linux")
    for host in hosts:
        for browser in _BROWSER_PATHS:
            # Every Linux install location counts, not only the first one that exists.
            if host == "Linux":
                lives = _linux_profile_candidates(browser)
            else:
                lives = [real_profile_data_dir(browser, system=host)]
            for live in lives:
                try:
                    live_resolved = Path(live).resolve()
                except (OSError, RuntimeError):
                    continue
                if resolved == live_resolved or live_resolved in resolved.parents:
                    return True
    return False


def real_profile_enabled() -> bool:
    """Return whether the user consented to a real-profile snapshot.

    Off unless ``HARNESS_BROWSER_REAL_PROFILE`` is 1/true/yes/on. Unlike
    browser auth, desktop does not default this on — consent is required.
    """
    raw = (os.environ.get(REAL_PROFILE_ENV) or "").strip().lower()
    return raw in _TRUTHY


def _linux_profile_candidates(browser: str) -> list:
    """Return the XDG, snap and flatpak user-data-dirs for ``browser``."""
    key = browser if browser in _BROWSER_PATHS else "chrome"
    linux_name = _BROWSER_PATHS[key][2]
    home = Path.home()
    config = os.environ.get("XDG_CONFIG_HOME") or str(home / ".config")
    candidates = [Path(config).joinpath(*linux_name.split("/"))]
    snap = _LINUX_SNAP_PARTS.get(key)
    if snap:
        candidates.append(home.joinpath(*snap))
    flatpak_id = _LINUX_FLATPAK_IDS.get(key)
    if flatpak_id:
        candidates.append(
            home / ".var" / "app" / flatpak_id / "config" / Path(*linux_name.split("/"))
        )
    return candidates


def real_profile_data_dir(browser: str = "chrome", system: Optional[str] = None) -> Path:
    """Return the OS default user-data-dir for ``browser``."""
    key = browser if browser in _BROWSER_PATHS else "chrome"
    mac_parts, win_parts, linux_name = _BROWSER_PATHS[key]
    host = system or platform.system()
    home = Path.home()
    if host == "Darwin":
        return home / "Library" / "Application Support" / Path(*mac_parts)
    if host == "Windows":
        local = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return Path(local).joinpath(*win_parts)
    candidates = _linux_profile_candidates(key)
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def real_profile_copy_dir(browser: str = "chrome") -> Path:
    """Return the Marionette-owned snapshot dir for ``browser``."""
    return Path.home() / ".pmharness" / _COPY_ROOT_NAME / browser


def existing_real_profile_copy(browser: str = "chrome") -> Optional[str]:
    """Return the last complete snapshot dir, or None if none exists."""
    copy_dir = real_profile_copy_dir(browser)
    if (copy_dir / _SNAPSHOT_DONE_MARKER).is_file():
        return str(copy_dir)
    return None


def _last_used_profile(src: Path) -> str:
    """Return ``Local State`` ``profile.last_used``, or Default."""
    try:
        with open(src / "Local State", encoding="utf-8", errors="replace") as fh:
            state = json.load(fh)
        last = ((state.get("profile") or {}).get("last_used")) or "Default"
    except (OSError, ValueError, TypeError, AttributeError):
        last = "Default"
    if not isinstance(last, str) or not (src / last).is_dir():
        return "Default"
    return last


_SQLITE_LOCK_STATUS = (5, 6)  # SQLITE_BUSY, SQLITE_LOCKED


class _CopyDeadline(Exception):
    """The backup did not finish inside its deadline: a live browser holds the DB."""


def _copy_auth_db(
    src_file: Path,
    dst_file: Path,
    timeout_s: Optional[float] = None,
) -> Optional[str]:
    """Copy one SQLite auth DB via URI readonly + ``Connection.backup``.

    ``Connection.backup`` retries on BUSY/LOCKED with a sleep and has no
    deadline. Chrome's Network process holds Cookies that way, so a live
    browser must not stall this copy — abort after ``AUTH_DB_COPY_TIMEOUT_S``.

    Returns None on success, ``_PROFILE_LOCKED`` when the source is held, and
    the real cause for any other failure. Reporting every failure as locked
    told the user to quit Chrome for errors Chrome did not cause.
    """
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    # The earlier copy stays until the new one is complete.
    part_file = dst_file.with_name(dst_file.name + ".part")
    _unlink_quietly(part_file)
    limit = AUTH_DB_COPY_TIMEOUT_S if timeout_s is None else float(timeout_s)
    if limit <= 0:
        limit = 0.05
    deadline = time.monotonic() + limit
    uri = "file:%s?mode=ro" % pathname2url(os.path.abspath(str(src_file)))

    def _progress(status: int, _remaining: int, _total: int) -> None:
        # Only a step that waited on a lock counts against the deadline. A slow
        # runner (CPU load, a scan of a just-written file) is not a held DB.
        if status in _SQLITE_LOCK_STATUS and time.monotonic() >= deadline:
            raise _CopyDeadline()

    try:
        source = sqlite3.connect(uri, uri=True, timeout=min(1.0, limit))
        try:
            dest = sqlite3.connect(str(part_file))
            try:
                source.backup(dest, pages=50, sleep=0.05, progress=_progress)
            finally:
                dest.close()
        finally:
            source.close()
        os.replace(part_file, dst_file)
        return None
    except (_CopyDeadline, PermissionError):
        return _PROFILE_LOCKED
    except sqlite3.OperationalError as exc:
        text = str(exc).lower()
        if "locked" in text or "busy" in text:
            return _PROFILE_LOCKED
        return _copy_failed(src_file, exc)
    except (sqlite3.Error, OSError) as exc:
        return _copy_failed(src_file, exc)
    finally:
        _unlink_quietly(part_file)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _copy_failed(src_file: Path, exc: BaseException) -> str:
    return "could not copy %s from the browser profile: %s: %s" % (
        src_file.name, type(exc).__name__, exc,
    )


def _cookie_db_path(src: Path, source_profile: str) -> Optional[Path]:
    for rel in ("Network/Cookies", "Cookies"):
        cand = src / source_profile / rel
        if cand.is_file():
            return cand
    return None


def _lock_error(src: Path, source_profile: str) -> Optional[str]:
    db = _cookie_db_path(src, source_profile)
    if db is None:
        return None
    try:
        with open(db, "rb"):
            return None
    except PermissionError:
        return _PROFILE_LOCKED
    except OSError:
        return None


def _chmod_owner_only(path: Path) -> None:
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _copy_local_state(src_file: Path, dst_file: Path, source_profile: str) -> None:
    """Copy ``Local State``, with ``Default`` as the only profile.

    The copy holds *source_profile* under that name only.
    """
    # Only the text: the copy of a read-only file must accept the change below.
    _chmod_owner_only(dst_file)
    shutil.copyfile(str(src_file), str(dst_file))
    try:
        state = json.loads(dst_file.read_text(encoding="utf-8"))
        profile = state.setdefault("profile", {})
        profile.update(last_used="Default", last_active_profiles=["Default"])
        if "profiles_order" in profile:
            profile["profiles_order"] = ["Default"]
        if "info_cache" in profile:
            info = profile["info_cache"].get(source_profile)
            profile["info_cache"] = {} if info is None else {"Default": info}
    except (ValueError, AttributeError):
        return  # Damaged: there is no profile name to correct.
    dst_file.write_text(json.dumps(state), encoding="utf-8")


def _earlier_copy_or(browser: str, error: str) -> Tuple[Optional[str], Optional[str]]:
    copy_dir = existing_real_profile_copy(browser)
    if copy_dir and Path(copy_dir, "Default").is_dir():
        return copy_dir, None
    return None, error


def snapshot_real_profile(
    browser: str = "chrome",
    src: Optional[Path] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Copy last-used profile auth into the Marionette-owned copy dir.

    Returns ``(copy_dir, None)`` on success or ``(None, error)`` on failure.
    When a login file cannot be copied, an earlier complete copy is a success.
    The error for a locked cookie DB always starts with ``profile locked:``.
    """
    if not real_profile_enabled():
        return None, (
            "real Chrome profile copy requires explicit consent "
            "(HARNESS_BROWSER_REAL_PROFILE=1)"
        )
    if src is None:
        src_path = real_profile_data_dir(browser)
    else:
        src_path = Path(src)
    if not src_path.is_dir():
        return None, (
            "profile directory for %r was not found (%s). Launch that browser "
            "at least once, or turn off Use my Chrome login."
            % (browser, src_path)
        )
    last_used = _last_used_profile(src_path)
    locked = _lock_error(src_path, last_used)
    if locked:
        return _earlier_copy_or(browser, locked)

    copy_dir = real_profile_copy_dir(browser)
    part_profile = copy_dir / "Default.part"
    try:
        copy_dir.mkdir(parents=True, exist_ok=True)
        parent = copy_dir.parent
        _chmod_owner_only(parent)
        _chmod_owner_only(copy_dir)

        marker = copy_dir / _SNAPSHOT_DONE_MARKER
        has_copy = marker.is_file()
        dst_default = dst_profile = copy_dir / "Default"
        if not has_copy or marker.read_text(encoding="utf-8", errors="replace") != last_used:
            # Built beside the copy of another profile: a failure keeps that one whole.
            dst_profile = part_profile
            src_profile = src_path / last_used
            if not src_profile.is_dir():
                return None, (
                    "profile directory for %r was not found (%s). Launch that "
                    "browser at least once, or turn off Use my Chrome login."
                    % (browser, src_profile)
                )
            shutil.rmtree(str(dst_profile), ignore_errors=True)
            try:
                shutil.copytree(
                    str(src_profile),
                    str(dst_profile),
                    symlinks=False,
                    ignore=shutil.ignore_patterns(*_COPYTREE_IGNORES),
                    dirs_exist_ok=True,
                )
            except shutil.Error:
                # A dangling link or an unreadable file. The rest is copied.
                # ignore_dangling_symlinks would also skip a good relative link.
                pass

        for rel in _AUTH_DB_RELS:
            src_file = src_path / last_used / rel
            if not src_file.is_file():
                continue
            copy_error = _copy_auth_db(src_file, dst_profile / rel)
            if copy_error is not None:
                return _earlier_copy_or(browser, copy_error)
        for rel in _AUTH_PLAIN_RELS:
            src_file = src_path / last_used / rel
            if not src_file.is_file():
                continue
            dest = dst_profile / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            _chmod_owner_only(dest)  # The copy of a read-only file is read-only.
            try:
                shutil.copy2(str(src_file), str(dest))
            except OSError:
                return _earlier_copy_or(
                    browser,
                    "could not copy login data from the %r profile. Fully quit "
                    "the browser and retry, or turn off Use my Chrome login."
                    % browser,
                )

        if dst_profile != dst_default:
            _unlink_quietly(marker)
            shutil.rmtree(str(dst_default), ignore_errors=True)
            os.replace(dst_profile, dst_default)

        # After the profile: an earlier copy that stays keeps its own state.
        local_state = src_path / "Local State"
        if local_state.is_file():
            _copy_local_state(local_state, copy_dir / "Local State", last_used)

        for leftover in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            try:
                (copy_dir / leftover).unlink()
            except OSError:
                pass

        marker.write_text(last_used, encoding="utf-8")
    except OSError as e:
        return None, "could not snapshot the %r profile into %s: %s" % (
            browser,
            copy_dir,
            e,
        )
    finally:
        shutil.rmtree(str(part_profile), ignore_errors=True)
    return str(copy_dir), None


def cleanup_real_profile_snapshots() -> None:
    """Delete the real-profile copy tree. Idempotent; ignore_errors."""
    root = Path.home() / ".pmharness" / _COPY_ROOT_NAME
    shutil.rmtree(str(root), ignore_errors=True)
    current = (os.environ.get("PM_BROWSER_USER_DATA_DIR") or "").strip()
    if not current:
        return
    try:
        cur = Path(current).resolve()
        root_resolved = root.resolve()
        if root_resolved == cur or root_resolved in cur.parents:
            os.environ.pop("PM_BROWSER_USER_DATA_DIR", None)
    except (OSError, ValueError):
        pass
