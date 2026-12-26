"""Credential files at rest: API keys, sign-in tokens and the wiki token.

With a master key in this process (``harness/seal.py``), ``keys.json`` lives as
``keys.json.sealed`` and no plain file stays. With no master key (no OS key
store, a headless run, encryption never set up) the plain file is used.

A plain file can appear next to a sealed one: an older Marionette, or a process
with no key, saved it. It is the later save, so its values win at the next read,
and the next write seals both. A process with no key cannot read the sealed file
and never changes it.
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Callable, Optional

from . import seal
from .secure_files import keep_unreadable, restrict_to_owner

SUFFIX = ".sealed"
Merge = Callable[[dict, dict], dict]


def _over(sealed: dict, plain: dict) -> dict:
    return {**sealed, **plain}


def latest(sealed: dict, plain: dict) -> dict:
    """The plain save replaces the sealed one: its parts belong together."""
    return plain


def _note(event: str, exc: Optional[BaseException] = None, msg: str = "") -> None:
    from .diag import note

    note(event, exc, msg=msg)


def _purpose(path: str) -> str:
    return "credentials:" + os.path.basename(path)


def exists(path: str) -> bool:
    return bool(path) and (os.path.isfile(path) or os.path.isfile(path + SUFFIX))


def locked(path: str) -> bool:
    """The file is sealed and this process has no key: what it holds is unknown."""
    return bool(path) and os.path.isfile(path + SUFFIX) and not seal.unlocked()


def _read_plain(path: str) -> Optional[dict]:
    """The object of the plain file, None when there is none to read."""
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None
    except Exception as exc:
        # A damaged file must not crash callers, and it must leave a trail.
        _note("private_files.read", exc, f"unreadable file at {path}")
        return None
    return data if isinstance(data, dict) else None


def damaged(path: str) -> bool:
    """A file is there, and ``read`` gives ``{}`` for it because it does not open."""
    if _read_plain(path) is not None:
        return False
    if not os.path.isfile(path + SUFFIX) or not seal.unlocked():
        return os.path.isfile(path)
    try:
        _open_sealed(path)
    except Exception:
        return True
    return False


def _open_sealed(path: str) -> dict:
    """The sealed content. Raises when the file does not open with this key."""
    with open(path + SUFFIX, "rb") as fh:
        blob = fh.read()
    data = seal.credential_codec().open_json(_purpose(path), blob)
    if not isinstance(data, dict):
        raise seal.SealError("the sealed file holds no object")
    return data


def read(path: str, merge: Merge = _over) -> dict:
    """The stored object, ``{}`` when there is none. Never raises."""
    if not path:
        return {}
    plain = _read_plain(path)
    if not os.path.isfile(path + SUFFIX) or not seal.unlocked():
        return plain or {}
    try:
        sealed = _open_sealed(path)
    except Exception as exc:
        _note("private_files.open", exc, f"cannot open {path}{SUFFIX}")
        return plain or {}
    return sealed if plain is None else merge(sealed, plain)


def _keep_unopened(path: str) -> None:
    """Move a sealed file that this key does not open aside, before a new one replaces it."""
    target = path + SUFFIX
    if not os.path.isfile(target):
        return
    try:
        _open_sealed(path)
    except Exception:
        with open(target, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()[:8]
        os.replace(target, f"{target}.unreadable-{digest}")
        _note("private_files.unreadable", msg=f"kept {target} as .unreadable-{digest}")


def write_sealed(path: str, data: dict) -> bool:
    """Store ``data`` sealed. False when this process has no key: the caller writes the plain file.

    The plain file goes only after the sealed one reads back the same."""
    codec = seal.credential_codec()
    if codec is None:
        return False
    from .session_files import write_bytes_atomic

    _keep_unopened(path)
    write_bytes_atomic(path + SUFFIX, codec.seal_json(_purpose(path), data))
    restrict_to_owner(path + SUFFIX)
    if _open_sealed(path) != json.loads(json.dumps(data)):
        raise OSError("sealed credentials do not read back")
    keep_unreadable(path)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    return True


def seal_plain(path: str, merge: Merge = _over) -> bool:
    """Seal a plain file that is on disk. A file that does not parse stays as it is."""
    if not path or not os.path.isfile(path) or not seal.unlocked():
        return False
    try:
        with open(path, encoding="utf-8-sig") as fh:
            if not isinstance(json.load(fh), dict):
                return False
        return write_sealed(path, read(path, merge))
    except Exception as exc:
        _note("private_files.seal", exc, f"{path} stays plain")
        return False


def _all_files() -> list:
    from . import credential_pool, keys, wiki_config

    return [
        (keys.get_keys_file_path(), _over),
        (keys.legacy_keys_file_path(), _over),
        (credential_pool._pool_path(), credential_pool.merge_stores),
        (wiki_config._path(), latest),
        (wiki_config.legacy_path(), latest),
    ]


def seal_all() -> None:
    """Seal each credential file. Called when the master key arrives."""
    for path, merge in _all_files():
        seal_plain(path, merge)


LOCKED_NOTICE = (
    "The saved API keys are encrypted, and only the Marionette app can open them. "
    "Set the key in the environment, for example OPENROUTER_API_KEY."
)


def status() -> dict:
    """What the Settings page says about the saved keys."""
    paths = [path for path, _ in _all_files()]
    return {
        "credentials_sealed": any(path and os.path.isfile(path + SUFFIX) for path in paths),
        "credentials_locked": any(locked(path) for path in paths),
    }
