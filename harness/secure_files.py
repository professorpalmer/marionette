"""Owner-only permissions for credential and config files, cross-platform.

On POSIX, chmod 0o600 is the whole story. On Windows, os.chmod only toggles
the read-only attribute -- it cannot restrict other accounts -- so files that
are supposed to be private (API keys, auth tokens) stay readable by any local
user unless real NTFS ACLs are applied. This module provides the one shared
entry point: restrict_to_owner(path), which uses icacls to drop inherited
ACEs and grant access only to the current user (plus SYSTEM, so services and
elevated tooling keep working).

Best-effort by design: permission hardening must never turn a successful
write into a failure, matching how callers already treated os.chmod errors.
"""
from __future__ import annotations

import codecs
import hashlib
import json
import os
import subprocess

# icacls runs per secured file; cache the resolved account name once.
_WINDOWS_ACCOUNT: str | None = None


def _windows_account() -> str | None:
    """The account to grant, as DOMAIN\\user when available.

    USERDOMAIN + USERNAME disambiguates the grant on domain-joined machines
    where a bare username could resolve to the wrong principal.
    """
    global _WINDOWS_ACCOUNT
    if _WINDOWS_ACCOUNT is None:
        user = os.environ.get("USERNAME") or ""
        if not user:
            try:
                user = os.getlogin()
            except OSError:
                user = ""
        domain = os.environ.get("USERDOMAIN") or ""
        _WINDOWS_ACCOUNT = f"{domain}\\{user}" if domain and user else user
    return _WINDOWS_ACCOUNT or None


def restrict_dir_to_owner(path: str) -> bool:
    """Owner-only a DIRECTORY. Returns True on success, never raises.

    Distinct from restrict_to_owner on both platforms: POSIX directories need
    the execute bit to be traversable (0o600 locks the owner out too), and on
    Windows the grants must carry (OI)(CI) so files inside the directory
    inherit owner access -- a plain-file grant would strip inherited ACEs from
    existing children and leave them unopenable by anyone."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
            return True
        except OSError:
            return False
    return _icacls_owner_only(path, inheritable=True)


def restrict_install_root(state_dir: str) -> None:
    """Owner-only ``~/.pmharness`` and the state dir, when the state dir is in it.

    Files under the root (tool output, memory, prompt queues) are written with
    the umask, and a default home can be read by other local accounts. A state
    dir outside the root is the caller's choice and stays as it is. POSIX only:
    a Windows profile directory is private already."""
    if os.name == "nt":
        return
    root = os.path.realpath(os.path.expanduser("~/.pmharness"))
    state = os.path.realpath(state_dir or root)
    if state != root and not state.startswith(root + os.sep):
        return
    for path in (root, state):
        if os.path.isdir(path):
            restrict_dir_to_owner(path)


def restrict_to_owner(path: str) -> bool:
    """Make `path` readable/writable by the owner only. Returns True on success.

    Never raises: callers write the file first and harden second, and a
    hardening failure must not destroy an otherwise-successful save.
    """
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
            return True
        except OSError:
            return False
    return _icacls_owner_only(path, inheritable=False)


def keep_unreadable(path: str, kind=dict) -> str:
    """Copy the store at `path` aside when it does not parse as `kind`.

    Call it directly before a whole-file rewrite. The readers of these stores
    give an empty value for a damaged file (a trailing comma, a cut write), so
    the next save would replace everything the user had with one new entry.
    The copy is `<path>.unreadable-<digest>`: the same damage makes one copy.
    Returns the path of the copy, or "" when no copy was necessary.
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return ""
    if not raw.removeprefix(codecs.BOM_UTF8).strip():
        return ""
    try:
        if isinstance(json.loads(raw.decode("utf-8-sig")), kind):
            return ""
    except (ValueError, RecursionError):
        pass
    copy = f"{path}.unreadable-{hashlib.sha256(raw).hexdigest()[:8]}"
    # Owner-only from the first byte: the store can hold keys.
    with open(copy, "wb", opener=lambda name, flags: os.open(name, flags, 0o600)) as fh:
        fh.write(raw)
    restrict_to_owner(copy)
    from .diag import note

    note("secure_files.unreadable_store", msg=f"kept the unreadable file as {copy}")
    return copy


def _icacls_owner_only(path: str, *, inheritable: bool) -> bool:
    """Replace `path`'s ACL with owner + SYSTEM full control via icacls."""
    account = _windows_account()
    if not account:
        return False
    flags = "(OI)(CI)" if inheritable else ""
    try:
        # /inheritance:r drops inherited ACEs; the explicit grants then form
        # the complete ACL. SYSTEM keeps services/backup tooling functional.
        proc = subprocess.run(
            ["icacls", path, "/inheritance:r",
             "/grant:r", f"{account}:{flags}F",
             "/grant:r", f"*S-1-5-18:{flags}F"],  # SYSTEM by SID: locale-proof
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0
    except Exception:
        return False
