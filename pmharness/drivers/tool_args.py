"""The JSON text that a model writes as the arguments of a tool call.

Three faults are possible. A raw line break inside a string is easy to repair. A
wrong quote or comma is not: the model must write the call again, so it must
hear what is wrong. A text that stops in the middle is a cut stream, and the
driver reports that itself.
"""
from __future__ import annotations

import json
import re
import string
from typing import Optional

# The one key of the arguments of a call that the model must write again.
BROKEN_ARGUMENTS_KEY = "_marionette_broken_arguments"
_NEAR_CHARS = 40


def _refuse_constant(name: str) -> None:
    raise json.JSONDecodeError(f"{name} is no JSON value", name, 0)


def _is_cut(error: json.JSONDecodeError) -> bool:
    """True when the text stops in the middle, so only its end is missing."""
    rest = error.doc[error.pos:]
    if error.msg == "Extra data":
        return False
    if not rest.strip() or error.msg.startswith("Unterminated string"):
        return True
    if error.msg.startswith("Invalid \\"):  # Only the escape of a character by its number can be cut.
        return "u" in error.msg and len(rest) < 6 and all(c in string.hexdigits for c in rest[1:])
    if error.msg == "Expecting value":
        return rest == "-" or any(word.startswith(rest) for word in ("true", "false", "null"))
    # The number 1.5e+3 in the middle: the error is after its first digits.
    number = error.doc[len(error.doc[:error.pos].rstrip("0123456789.eE+-")):error.pos] + rest
    return rest[0] in ".eE" and re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.|(?:\.\d+)?[eE][+-]?)", number) is not None


def settle_tool_arguments(raw: object) -> Optional[str]:
    """*raw* as valid JSON, or None when the text stops in the middle.

    Broken JSON becomes an object that holds the reason. The call never runs,
    and the history stays valid for each provider.
    """
    text = raw if isinstance(raw, str) else ""
    if not text.strip():
        return text
    try:
        json.loads(text, parse_constant=_refuse_constant)
        return text
    except ValueError:
        pass
    except RecursionError:
        return None
    try:
        # Control characters such as a raw line break or a tab are the only
        # thing that ``strict=False`` permits.
        return json.dumps(json.loads(text, strict=False, parse_constant=_refuse_constant), ensure_ascii=False)
    except json.JSONDecodeError as error:
        if error.doc == text and _is_cut(error):
            return None
        near = error.doc[max(0, error.pos - _NEAR_CHARS):error.pos + _NEAR_CHARS]
        return json.dumps({BROKEN_ARGUMENTS_KEY: {"reason": error.msg, "near": near}}, ensure_ascii=False)
    except (ValueError, RecursionError):
        return None
