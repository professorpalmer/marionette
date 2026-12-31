"""The commands that the operator always allows, under HARNESS_STATE_DIR.

"Always allow" on an approval card adds a command for one workspace. Such a
command skips the card in later full-auto turns, until the operator removes it
in Settings. A plain approval counts one time and does not come here.

An entry from an encrypted session is stored encrypted. While the key is locked
it allows nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
import uuid
from typing import Any

from .config import default_state_dir

ALLOWLIST_FILENAME = "command_allowlist.json"
# Version 1 also kept each command that was approved one time. It is not read.
_VERSION = 2
_SEAL_PURPOSE = "command-allowlist"

_LOCK = threading.Lock()


def _state_dir(explicit: str | None = None) -> str:
    if explicit and str(explicit).strip():
        path = os.path.abspath(str(explicit).strip())
        # A forked session has a state folder of its own. The list is one for all
        # sessions, because Settings shows one list.
        parent = os.path.dirname(path)
        return os.path.dirname(parent) if os.path.basename(parent) == "fork_runtimes" else path
    env = (os.environ.get("HARNESS_STATE_DIR") or "").strip()
    if env:
        return os.path.abspath(env)
    return os.path.abspath(default_state_dir())


def allowlist_path(state_dir: str | None = None) -> str:
    return os.path.join(_state_dir(state_dir), ALLOWLIST_FILENAME)


def _workspace_key(workspace_root: str) -> str:
    raw = (workspace_root or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.realpath(raw))
    except OSError:
        return os.path.normcase(os.path.abspath(raw))


def command_hash(command: str) -> str:
    return hashlib.sha256((command or "").encode("utf-8")).hexdigest()


def _empty_store() -> dict[str, Any]:
    return {"version": _VERSION, "entries": []}


def _load_unlocked(state_dir: str | None = None) -> dict[str, Any]:
    path = allowlist_path(state_dir)
    if not os.path.isfile(path):
        return _empty_store()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return _empty_store()
    if not isinstance(data, dict) or data.get("version") != _VERSION:
        return _empty_store()
    entries = data.get("entries")
    if not isinstance(entries, list):
        return _empty_store()
    return {
        "version": _VERSION,
        "entries": [row for row in entries if isinstance(row, dict)],
    }


def _atomic_write(data: dict[str, Any], state_dir: str | None = None) -> None:
    path = allowlist_path(state_dir)
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".cmd_allow_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise


def _opened(row: dict[str, Any]) -> dict[str, Any]:
    """The entry of a stored row, or {} when it is encrypted and cannot be read."""
    sealed = row.get("sealed")
    if sealed is None:
        return row
    from . import seal

    try:
        entry = json.loads(seal.memory_codec().open_text(_SEAL_PURPOSE, sealed))
    except Exception:
        return {}
    return entry if isinstance(entry, dict) else {}


def _entry_matches(
    row: dict[str, Any],
    *,
    command: str,
    digest: str,
    workspace_key: str,
) -> bool:
    if _workspace_key(str(row.get("workspace_root") or "")) != workspace_key:
        return False
    row_hash = str(row.get("command_hash") or "").strip().lower()
    if digest and row_hash and row_hash == digest:
        return True
    row_cmd = row.get("command")
    if isinstance(row_cmd, str) and command and row_cmd == command:
        return True
    return False


def allowlist_contains(
    command: str,
    state_dir: str | None = None,
    workspace_root: str = "",
    command_hash: str = "",
) -> bool:
    """True when hash or exact command is recorded under the state dir."""
    cmd = command or ""
    digest = (command_hash or "").strip().lower()
    if not digest and cmd:
        digest = hashlib.sha256(cmd.encode("utf-8")).hexdigest()
    if not digest and not cmd.strip():
        return False
    ws = _workspace_key(workspace_root)
    with _LOCK:
        store = _load_unlocked(state_dir)
        for row in store["entries"]:
            if _entry_matches(
                _opened(row), command=cmd, digest=digest, workspace_key=ws
            ):
                return True
    return False


def allowlist_add(
    command: str,
    state_dir: str | None = None,
    workspace_root: str = "",
    command_hash: str = "",
    sealed: bool = False,
) -> bool:
    """Always allow *command* in a workspace. Raises when the file cannot be written.

    *command_hash* is the hash that the guard asked about. It is not the hash of
    *command* when the guard stopped a rewritten form of it.
    """
    from .turn_identity import get_turn_id

    cmd = command or ""
    if not cmd.strip():
        return False
    digest = (command_hash or "").strip().lower() or hashlib.sha256(cmd.encode("utf-8")).hexdigest()
    ws = _workspace_key(workspace_root)
    entry: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "command_hash": digest,
        "command": cmd,
        "workspace_root": ws,
        "turn_id": get_turn_id(),
        "approved_at": time.time(),
    }
    row = entry
    if sealed:
        from . import seal

        row = {"sealed": seal.memory_codec().seal_text(_SEAL_PURPOSE, json.dumps(entry))}
    with _LOCK:
        store = _load_unlocked(state_dir)
        store["entries"] = [
            old for old in store["entries"]
            if not _entry_matches(_opened(old), command=cmd, digest=digest, workspace_key=ws)
        ] + [row]
        _atomic_write(store, state_dir)
    return True


def allowlist_entries(state_dir: str | None = None) -> list[dict[str, Any]]:
    """The commands that can be read now, newest first."""
    with _LOCK:
        rows = [_opened(row) for row in _load_unlocked(state_dir)["entries"]]
    return [
        {key: row.get(key) for key in ("id", "command", "workspace_root", "approved_at")}
        for row in reversed(rows) if row.get("id")
    ]


def allowlist_remove(entry_id: str, state_dir: str | None = None) -> bool:
    """Ask again before this command. False when there is no such entry."""
    with _LOCK:
        store = _load_unlocked(state_dir)
        kept = [row for row in store["entries"] if _opened(row).get("id") != entry_id]
        if not entry_id or len(kept) == len(store["entries"]):
            return False
        store["entries"] = kept
        _atomic_write(store, state_dir)
    return True


def take_approval(session: Any, command: str, digest: str) -> str:
    """How the operator allows this run: "always", "once" (now used up), or "" for not at all."""
    if allowlist_contains(
        command,
        state_dir=getattr(session, "state_dir", None),
        workspace_root=str(getattr(getattr(session, "config", None), "repo", "") or ""),
        command_hash=digest,
    ):
        return "always"
    consume = getattr(session, "consume_command_approval", None)
    return "once" if callable(consume) and consume(digest) else ""
