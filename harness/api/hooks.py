"""Lifecycle-hooks HTTP route bodies (peeled from ``harness.server``)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Callable, Union

from .redaction import redact_api_secrets


@dataclass
class HooksServices:
    """Explicit deps for hooks HTTP handlers."""

    parse_bool: Callable[[Any], bool]


JsonPayload = Union[dict, list]


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _save(hooks: list, reply: dict, only: str) -> tuple[int, JsonPayload]:
    from .. import hooks as _hk
    try:
        _hk.save_hooks(hooks, only=only)
    except OSError as exc:
        return 500, {"error": f"The hooks were not saved: {exc.strerror or exc}"}
    return 200, redact_api_secrets(reply)


def get_hooks() -> tuple[int, JsonPayload]:
    """GET /api/hooks."""
    from .. import hooks as _hk
    return 200, redact_api_secrets({
        "hooks": _hk.get_hooks(),
        "events": _hk.ALLOWED_EVENTS,
    })


def post_hooks_add(body: dict) -> tuple[int, JsonPayload]:
    """POST /api/hooks/add."""
    from .. import hooks as _hk
    event = _text(body.get("event"))
    raw = body.get("command")
    if event not in _hk.ALLOWED_EVENTS:
        return 400, {"error": f"Invalid event. Allowed: {_hk.ALLOWED_EVENTS}"}
    if isinstance(raw, str):
        raw = raw.strip()
    if not raw:
        return 400, {"error": "Command cannot be empty"}
    try:
        command = _hk.normalize_hook_command(raw)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    hooks = _hk.get_hooks()
    new_hook = {
        "id": uuid.uuid4().hex[:12],
        "event": event,
        "command": command,
        "enabled": True,
    }
    hooks.append(new_hook)
    return _save(hooks, new_hook, new_hook["id"])


def post_hooks_update(body: dict, svc: HooksServices) -> tuple[int, JsonPayload]:
    """POST /api/hooks/update."""
    from .. import hooks as _hk
    hid = _text(body.get("id"))
    if not hid:
        return 400, {"error": "missing hook id"}
    # As save_hooks does: the reply shows the command that the file gets.
    hooks = _hk._migrate_string_commands(_hk.get_hooks())
    hook = next((h for h in hooks if h.get("id") == hid), None)
    if not hook:
        return 404, {"error": "hook not found"}
    if "enabled" in body:
        hook["enabled"] = svc.parse_bool(body["enabled"])
    if "command" in body:
        raw = body["command"]
        if isinstance(raw, str):
            raw = raw.strip()
        if not raw:
            return 400, {"error": "Command cannot be empty"}
        try:
            hook["command"] = _hk.normalize_hook_command(raw)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        hook.pop("legacy_shell", None)
    return _save(hooks, hook, hid)


def post_hooks_remove(body: dict) -> tuple[int, JsonPayload]:
    """POST /api/hooks/remove."""
    from .. import hooks as _hk
    hid = _text(body.get("id"))
    if not hid:
        return 400, {"error": "missing hook id"}
    hooks = _hk.get_hooks()
    kept = [h for h in hooks if h.get("id") != hid]
    if len(kept) == len(hooks):
        return 404, {"error": "hook not found"}
    return _save(kept, {"ok": True}, hid)
