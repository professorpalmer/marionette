from __future__ import annotations

"""What the pilot sees of an MCP ``tools/call`` result.

Text blocks keep their order. ``structuredContent`` goes first as JSON,
unless a text block already holds the same JSON. Image blocks come back as
bytes, so a vision pilot can get the pixels. Other binary blocks become a
one-line note. Idea from Codex mixed MCP output (Apache-2.0); code ours.
"""

import base64
import binascii
import json
from decimal import Decimal
from typing import List, Tuple


def _canon(value: object) -> object:
    """A JSON value where true is not 1, but 100, 100.0 and 1e2 are one number."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return (type(value).__name__, value)
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
        # NaN is never equal to itself, so compare it by name.
        return ("nan",) if number.is_nan() else ("num", number)
    if isinstance(value, dict):
        return ("obj", {str(k): _canon(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return ("arr", [_canon(v) for v in value])
    raise TypeError(type(value).__name__)


def _same_json(text: object, value: object) -> bool:
    if not isinstance(text, str):
        return False
    try:
        return _canon(json.loads(text, parse_float=Decimal)) == _canon(value)
    except (ValueError, TypeError, RecursionError, ArithmeticError):
        return False


def mcp_result_parts(out: object) -> Tuple[str, List[Tuple[str, bytes]]]:
    """The text of *out* and its images as ``(mime type, bytes)``."""
    if not isinstance(out, dict):
        return str(out), []
    content = out.get("content")
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    structured = out.get("structuredContent")
    parts: List[str] = []
    images: List[Tuple[str, bytes]] = []
    if structured is not None and not any(
        b.get("type") == "text" and _same_json(b.get("text"), structured) for b in blocks
    ):
        parts.append(json.dumps(structured, ensure_ascii=False, indent=2))
    for block in blocks:
        kind = block.get("type")
        mime = str(block.get("mimeType") or "")
        if kind == "image":
            try:
                raw = base64.b64decode(str(block.get("data") or ""), validate=True)
            except (binascii.Error, ValueError):
                raw = b""
            if raw:
                images.append((mime or "image/png", raw))
                parts.append(f"[image {len(images)}: {mime or 'image'}, {len(raw)} bytes]")
            else:
                parts.append(f"[image: {mime or 'image'}, data not readable]")
        elif kind == "audio":
            parts.append(f"[audio: {mime or 'audio'}, not shown]")
        elif kind == "resource":
            res = block.get("resource") if isinstance(block.get("resource"), dict) else {}
            uri = res.get("uri") or "?"
            if isinstance(res.get("text"), str):
                parts.append(f"[resource {uri}]\n{res['text']}")
            else:
                parts.append(f"[resource {uri}: {res.get('mimeType') or 'binary'}, not shown]")
        elif kind == "resource_link":
            name = block.get("name") or ""
            parts.append(f"[resource link: {name} {block.get('uri') or ''}]".replace(":  ", ": "))
        elif "text" in block:
            parts.append(str(block.get("text", "")))
    if not parts:
        return ("(no content)" if "content" in out else str(out)), images
    return "\n".join(parts), images
