"""The JSON text that a model writes as the arguments of a tool call.

Three faults are possible. A raw line break inside a string is easy to repair. A
wrong quote or comma is not: the model must write the call again, so it must
hear what is wrong. A text that stops in the middle is a cut stream, and the
driver reports that itself.
"""
from __future__ import annotations

import json
import re
from typing import Optional

# The one key of the arguments of a call that the model must write again.
BROKEN_ARGUMENTS_KEY = "_marionette_broken_arguments"
_NEAR_CHARS = 40
# The start of true, false, null or a number, or of an escape such as "\\u00e9".
_CUT_END = re.compile(r"(?:-|t(?:ru?)?|f(?:a(?:ls?)?)?|n(?:ul?)?|\.|[eE][+-]?|\\?u?[0-9a-fA-F]{0,3})?")


def _refuse_constant(name: str) -> None:
    raise json.JSONDecodeError(f"{name} is no JSON value", name, 0)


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
        at = error.pos if error.doc == text else text.find(error.doc)
        # A cut text has its error at the end, or in the last value or escape.
        cut = error.msg.startswith("Unterminated string") or _CUT_END.fullmatch(text.rstrip(), at)
        if cut and error.msg != "Extra data":
            return None
        near = text[max(0, at - _NEAR_CHARS):at + _NEAR_CHARS]
        return json.dumps({BROKEN_ARGUMENTS_KEY: {"reason": error.msg, "near": near}}, ensure_ascii=False)
    except (ValueError, RecursionError):
        return None
