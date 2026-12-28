"""Hermes-style reasoning effort levels for Codex Responses (and settings UI).

UI labels: None / Low / Medium / High / Extra High / Max
Codex API: omit reasoning for None; otherwise low|medium|high|xhigh|max.
"""

from __future__ import annotations

import os
import re
from contextvars import ContextVar
from functools import wraps
from typing import Optional, Tuple

# Canonical stored values (also used in env_settings.json via HARNESS_CODEX_REASONING_EFFORT).
REASONING_EFFORT_LEVELS: Tuple[str, ...] = (
    "none", "low", "medium", "high", "xhigh", "max",
)

DEFAULT_CODEX_REASONING_EFFORT = "low"
DEFAULT_SWARM_REASONING_EFFORT = "medium"
# Settings value that leaves the worker effort to the pilot, dispatch by dispatch.
AUTO_WORKER_EFFORT = "auto"
SWARM_REASONING_EFFORT_ENV = "HARNESS_SWARM_REASONING_EFFORT"
# Set by `harness exec --reasoning-effort`. An OpenAI-compatible endpoint pilot
# (local:<id>/<model>) then sends reasoning_effort on every call. Unset, it
# sends none, so a GUI user's endpoint keeps its server default.
ENDPOINT_REASONING_EFFORT_ENV = "HARNESS_ENDPOINT_REASONING_EFFORT"


def endpoint_reasoning_effort() -> Optional[str]:
    """The effort an endpoint pilot sends, or None to send no field."""
    raw = os.environ.get(ENDPOINT_REASONING_EFFORT_ENV, "").strip()
    return normalize_reasoning_effort(raw) if raw else None
_turn_effort: ContextVar[Optional[str]] = ContextVar("turn_effort", default=None)


def session_reasoning(fn):
    """Snapshot session effort for a send, including across generator yields."""
    @wraps(fn)
    def scoped(self, *args, **kwargs):
        prefs = {}
        store = getattr(self, "_session_store", None)
        sid = getattr(self, "harness_session_id", None)
        if store is not None and sid:
            prefs = store.pilot_preferences(sid)
        effort = prefs.get("reasoning_effort", current_reasoning_effort())
        iterator = fn(self, *args, **kwargs)
        try:
            while True:
                token = _turn_effort.set(effort)
                try:
                    event = next(iterator)
                except StopIteration:
                    return
                finally:
                    _turn_effort.reset(token)
                yield event
        finally:
            token = _turn_effort.set(effort)
            try:
                iterator.close()
            finally:
                _turn_effort.reset(token)
    return scoped

# Aliases users or older builds might send.
_ALIASES = {
    "": DEFAULT_CODEX_REASONING_EFFORT,
    "off": "none",
    "0": "none",
    "minimal": "none",
    "extra_high": "xhigh",
    "extra-high": "xhigh",
    "extra high": "xhigh",
    "extrahigh": "xhigh",
    "x-high": "xhigh",
    "ultra": "xhigh",
}


def normalize_reasoning_effort(raw: object, *, default: str = DEFAULT_CODEX_REASONING_EFFORT) -> str:
    """Return a canonical effort level, falling back to *default* when unknown."""
    if raw is None:
        return default
    s = str(raw).strip().lower()
    if not s:
        return default
    s = _ALIASES.get(s, s)
    if s in REASONING_EFFORT_LEVELS:
        return s
    return default


_REASONING_MANDATORY_MARKERS = (
    "is mandatory",
    "cannot be disabled",
    "is required",
)


def is_reasoning_mandatory_error(text: object) -> bool:
    """True when provider text says reasoning or thinking cannot be disabled.

    Pure classifier: never raises. Empty / missing / unreadable text is False.
    Bare "cannot be disabled" without reasoning/thinking is False.
    """
    try:
        raw = str(text if text is not None else "").strip().lower()
    except Exception:
        return False
    if not raw:
        return False
    if "reasoning" not in raw and "thinking" not in raw:
        return False
    for marker in _REASONING_MANDATORY_MARKERS:
        if marker in raw:
            return True
    return False


# Weakest to strongest. "minimal" is an OpenAI level that Marionette never sends.
_EFFORT_ORDER: Tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# llama-server "supported levels: low, high" and OpenAI "Supported values are: 'low', ...".
# The lookbehind keeps "unsupported levels:" out.
_LISTED_LEVELS = re.compile(r"(?<![a-z])supported (?:levels|values)(?: are)?\s*:\s*([^\n.;]*)", re.I)
# vLLM: a quoted "supported": [...] key, escaped or not inside a JSON string.
_SUPPORTED_KEY = re.compile(r'\\?"supported\\?"\s*:\s*\[([^\]]*)\]', re.I)
_REFUSAL_WORDS = ("unsupported", "not supported", "invalid", "supported levels", "supported values",
                  "does not support", '"supported"', '\\"supported\\"')


def rejected_effort_levels(text: object) -> Optional[Tuple[str, ...]]:
    """Levels that a refusal of the sent reasoning effort lists as accepted.

    Returns None when the text is not such a refusal, and an empty tuple when it
    refuses the effort but lists no level. Only whole level words count.
    """
    try:
        raw = str(text if text is not None else "")
    except Exception:
        return None
    low = raw.lower()
    if not any(word in low for word in ("reasoning", "effort", "thinking")):
        return None
    if not any(word in low for word in _REFUSAL_WORDS):
        return None
    match = _SUPPORTED_KEY.search(raw) or _LISTED_LEVELS.search(raw)
    if match is None:
        # With no list, only a refusal that names the effort counts.
        return () if "effort" in low else None
    # A joined token ("extra-high", "max_plus") is one word, not a level.
    words = re.findall(r"[a-z0-9_-]+", match.group(1).lower())
    return tuple(level for level in _EFFORT_ORDER if level in words)


def weaker_listed_level(sent: object, listed: Tuple[str, ...]) -> Optional[str]:
    """The strongest listed level below the sent one, never "none" and never stronger."""
    token = str(sent or "").strip().lower()
    if token not in _EFFORT_ORDER:
        return None
    rank = _EFFORT_ORDER.index(token)
    below = [lvl for lvl in listed if lvl != "none" and _EFFORT_ORDER.index(lvl) < rank]
    return max(below, key=_EFFORT_ORDER.index) if below else None


def current_reasoning_effort() -> str:
    scoped = _turn_effort.get()
    if scoped is not None:
        return scoped
    return normalize_reasoning_effort(
        os.environ.get("HARNESS_CODEX_REASONING_EFFORT"),
        default=DEFAULT_CODEX_REASONING_EFFORT,
    )


def worker_effort_setting() -> str:
    """The worker effort the user set, or "" for Auto.

    On Auto the pilot picks the effort of each dispatch. A dispatch with no
    effort gets the Puppetmaster worker default.
    """
    raw = os.environ.get(SWARM_REASONING_EFFORT_ENV, "").strip()
    return normalize_reasoning_effort(raw, default="") if raw else ""


def codex_api_effort(ui_effort: str) -> Optional[str]:
    """Map a UI effort to the Codex Responses API value, or None to omit reasoning."""
    level = normalize_reasoning_effort(ui_effort)
    if level == "none":
        return None
    return level


# Anthropic / Bedrock Claude extended-thinking budgets (tokens). ``none`` omits
# the thinking block entirely. Tuned for interactive pilots, not max-out research.
_ANTHROPIC_THINKING_BUDGETS = {
    "none": None,
    "low": 4_096,
    "medium": 10_000,
    "high": 16_000,
    "xhigh": 24_000,
    "max": 32_000,
}


# "claude-opus-5-6", "claude-sonnet-4-5-20250929", "us.anthropic.claude-opus-4-6-v1:0".
_CLAUDE_VERSION = re.compile(
    r"claude-(opus|sonnet|haiku|fable|mythos)-(\d{1,2})(?!\d)(?:[-.](\d{1,2})(?!\d))?")
# "claude-3-7-sonnet-20250219", "claude-3-opus-20240229".
_CLAUDE_OLD_VERSION = re.compile(r"claude-(\d)(?:[-.](\d))?-(opus|sonnet|haiku)")


def _claude_version(model_id: str) -> Tuple[str, Tuple[int, int]]:
    """``(family, (major, minor))``; ``("", (0, 0))`` when the id names no version."""
    mid = (model_id or "").strip().lower()
    old = _CLAUDE_OLD_VERSION.search(mid)
    if old is not None:
        return old.group(3), (int(old.group(1)), int(old.group(2) or 0))
    match = _CLAUDE_VERSION.search(mid)
    if match is None:
        return "", (0, 0)
    return match.group(1), (int(match.group(2)), int(match.group(3) or 0))


def model_supports_anthropic_thinking(model_id: str) -> bool:
    """True for the Claude models that accept Messages ``thinking``."""
    mid = (model_id or "").strip().lower()
    version = _claude_version(mid)[1]
    if version >= (4, 6):
        return True
    if "haiku" in mid or (0, 0) < version < (3, 7):
        return False
    # Bare ids and Bedrock profiles (e.g. us.anthropic.claude-sonnet-4-…).
    return ("opus" in mid) or ("sonnet" in mid)


def anthropic_thinking_budget(ui_effort: object = None) -> Optional[int]:
    """Map effort → thinking tokens to leave room for, or None to omit thinking."""
    level = normalize_reasoning_effort(
        ui_effort if ui_effort is not None else current_reasoning_effort()
    )
    return _ANTHROPIC_THINKING_BUDGETS.get(level)


def anthropic_uses_thinking_budget(model_id: str) -> bool:
    """True when the current effort goes out as ``budget_tokens`` (before Claude 4.6)."""
    return (model_supports_anthropic_thinking(model_id)
            and _claude_version(model_id)[1] < (4, 6)
            and anthropic_thinking_budget() is not None)


def anthropic_thinking_fields(model_id: str) -> dict:
    """The request fields that carry the current effort to a Claude model.

    Claude 4.6 and later think adaptively and take the depth from
    ``output_config.effort``. Most of them refuse ``budget_tokens``. Older
    models know only ``budget_tokens``.
    """
    if not model_supports_anthropic_thinking(model_id):
        return {}
    level = normalize_reasoning_effort(current_reasoning_effort())
    family, version = _claude_version(model_id)
    if version < (4, 6):
        budget = anthropic_thinking_budget(level)
        return {"thinking": {"type": "enabled", "budget_tokens": budget}} if budget else {}
    if level == "none":
        if version < (5, 0):
            return {}  # Off is the default here.
        if (family, version) in (("opus", (5, 0)), ("sonnet", (5, 0)), ("haiku", (5, 5))):
            return {"thinking": {"type": "disabled"}}
        # These models always think. Low effort is the nearest setting.
        return {"output_config": {"effort": "low"}}
    if level == "xhigh" and version < (4, 7):
        level = "high"
    # The default display is empty text on most of these models.
    return {"thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": level}}


def anthropic_thinks_in_silence(model_id: str) -> bool:
    """True for the models that send a thinking summary only after they thought it."""
    return _claude_version(model_id)[1] >= (5, 6)


def anthropic_refuses_temperature(model_id: str) -> bool:
    """True for the models that accept only the default temperature."""
    return _claude_version(model_id)[1] >= (4, 7)


def apply_anthropic_thinking(body: dict, model_id: str, *, max_tokens: int) -> dict:
    """Mutate a Messages body so that it carries the current effort.

    Thinking counts toward ``max_tokens``, so a cap below the thinking room is
    raised. Returns the same dict for chaining.
    """
    if not isinstance(body, dict):
        return body
    if anthropic_refuses_temperature(model_id):
        body.pop("temperature", None)
    fields = anthropic_thinking_fields(model_id)
    body.update(fields)
    if fields.get("thinking", {}).get("type") in ("enabled", "adaptive"):
        budget = anthropic_thinking_budget() or 0
        ceiling = int(max_tokens or body.get("max_tokens") or 0)
        if ceiling <= budget:
            body["max_tokens"] = budget + 1024
        # Thinking rejects a temperature that is not the default.
        body.pop("temperature", None)
    return body
