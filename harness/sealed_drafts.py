"""Unsent composer drafts of encrypted sessions.

A client keeps the draft of a plain session in its own storage, as plain text.
The draft of an encrypted session goes here: one file for each session, under
the key of that session. Deleting the session deletes the draft.
"""
from __future__ import annotations

import os
from typing import Any

from . import seal, session_files

_NAME = "draft.json"
_PURPOSE = "draft"
MAX_CHARS = 400_000


def _clean(value: Any) -> dict:
    """``{"text", "quotes"}`` with text values only; {} when the draft is empty."""
    if not isinstance(value, dict):
        return {}
    text = value.get("text") if isinstance(value.get("text"), str) else ""
    held = value.get("quotes") if isinstance(value.get("quotes"), list) else []
    quotes = [
        {"quote": q["quote"], "reply": q["reply"] if isinstance(q.get("reply"), str) else ""}
        for q in held if isinstance(q, dict) and isinstance(q.get("quote"), str) and q["quote"].strip()
    ]
    if not (text.strip() or quotes):
        return {}
    return {"text": text, "quotes": quotes}


def save(session_id: str, draft: Any) -> bool:
    """Keep the draft, or delete it when it is empty. False for a plain session.

    A draft over ``MAX_CHARS`` raises ValueError, and the draft before it stays."""
    if not session_id or not seal.is_sealed(session_id):
        return False
    path = session_files.sealed_data_path(session_id, _NAME)
    kept = _clean(draft)
    size = len(kept.get("text", "")) + sum(len(q["quote"]) + len(q["reply"]) for q in kept.get("quotes", ()))
    if size > MAX_CHARS:
        raise ValueError("The draft is too long to keep.")
    if kept:
        session_files.write_json(path, kept, session_id, _PURPOSE)
        return True
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    return True


def load_all() -> dict:
    """Each kept draft by session id. A file that does not open is left out."""
    if not seal.unlocked():
        return {}
    root = os.path.join(seal.state_dir(), "sealed")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return {}
    drafts = {}
    for sid in names:
        path = os.path.join(root, sid, _NAME)
        if not os.path.isfile(path) or not seal.is_sealed(sid):
            continue
        try:
            kept = _clean(session_files.read_json(path, sid, _PURPOSE))
        except (OSError, ValueError, seal.SealLocked):
            continue
        if kept:
            drafts[sid] = kept
    return drafts
