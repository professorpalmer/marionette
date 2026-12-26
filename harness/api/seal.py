"""Encrypted sessions: status and unlock. The master key is never returned."""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Any, Callable

from .. import private_files, seal


@dataclass
class SealServices:
    get_sessions: Callable[[], Any]
    reload_credentials: Callable[[], None] = lambda: None


def get_seal_status(svc: SealServices) -> tuple[int, dict]:
    """GET /api/seal/status."""
    return 200, {**seal.status(), **private_files.status()}


def post_seal_unlock(body: dict, svc: SealServices) -> tuple[int, dict]:
    """POST /api/seal/unlock — Electron main posts the master key after setup,
    recovery, or adoption of a backend it did not spawn."""
    encoded = body.pop("master_key", None) if isinstance(body, dict) else None
    if not isinstance(encoded, str) or not encoded:
        return 400, {"ok": False, "error": "master_key is required"}
    keys_were_locked = private_files.status()["credentials_locked"]
    try:
        key = base64.b64decode(encoded, validate=True)
        seal.unlock(key)
    except (binascii.Error, ValueError):
        return 403, {"ok": False, "code": "seal_key_rejected",
                     "error": "The key does not unlock encrypted sessions on this profile."}
    finally:
        encoded = None
    if keys_were_locked:
        svc.reload_credentials()
    sessions = svc.get_sessions()
    if sessions is not None:
        sessions.reopen_sealed_titles()
    return 200, {"ok": True, **seal.status(), **private_files.status()}


def get_session_drafts() -> tuple[int, dict]:
    """GET /api/session/drafts: the unsent draft of each encrypted session."""
    from .. import sealed_drafts

    locked = bool(seal.read_config().get("key_id")) and not seal.unlocked()
    return 200, {"drafts": sealed_drafts.load_all(), "locked": locked}


def post_session_draft(body: dict) -> tuple[int, dict]:
    """POST /api/session/draft {session, draft}: keep one draft; an empty one is deleted."""
    from .. import sealed_drafts

    sid = body.get("session")
    if not isinstance(sid, str) or not sid:
        return 400, {"ok": False, "error": "session is required"}
    try:
        kept = sealed_drafts.save(sid, body.get("draft"))
    except (OSError, seal.SealError) as exc:
        return 500, {"ok": False, "error": str(exc)}
    if not kept:
        return 409, {"ok": False, "error": "This session is not encrypted."}
    return 200, {"ok": True}
