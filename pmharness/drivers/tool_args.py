"""The JSON text that a model writes as the arguments of a tool call.

Three faults are possible. A raw line break inside a string is easy to repair. A
wrong quote or comma is not: the model must write the call again, so it must
hear what is wrong. A text that stops in the middle is a cut stream, and the
driver reports that itself.
"""
from __future__ import annotations

import json
from typing import Optional

# The one key of the arguments of a call that the model must write again.
BROKEN_ARGUMENTS_KEY = "_marionette_broken_arguments"
_NEAR_CHARS = 40


def settle_tool_arguments(raw: object) -> Optional[str]:
    """*raw* as valid JSON, or None when the text stops in the middle.

    Broken JSON becomes an object that holds the reason. The call never runs,
    and the history stays valid for each provider.
    """
    text = raw if isinstance(raw, str) else ""
    if not text.strip():
        return text
    try:
        json.loads(text)
        return text
    except ValueError:
        pass
    except RecursionError:
        return None
    try:
        # Control characters such as a raw line break or a tab are the only
        # thing that ``strict=False`` permits.
        return json.dumps(json.loads(text, strict=False), ensure_ascii=False)
    except json.JSONDecodeError as error:
        at = error.pos
        # "Extra data" is text after a complete object, so nothing is cut there.
        whole = at < len(text.rstrip()) and (text.rstrip().endswith("}") or error.msg == "Extra data")
        if not whole or error.msg.startswith("Unterminated string"):
            return None
        near = text[max(0, at - _NEAR_CHARS):at + _NEAR_CHARS]
        return json.dumps({BROKEN_ARGUMENTS_KEY: {"reason": error.msg, "near": near}}, ensure_ascii=False)
    except (ValueError, RecursionError):
        return None
