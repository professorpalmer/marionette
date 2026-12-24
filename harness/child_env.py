from __future__ import annotations

"""Environment for processes that the model starts (run_command, command jobs)
and for each process that runs code of the project (checks, lsp, hooks).

Marionette mirrors provider keys and OAuth tokens into ``os.environ`` so its
drivers can read them. A model-driven shell must not inherit them: ``env``
output lands in the transcript, and any tool the model runs can read them.
Outer agent session identity (Claude Code, Codex) is removed too, so an agent
CLI that the model starts does not attach itself to the host session.

Names come from Marionette's own provider registry, not from a pattern, so
the user's own tokens (``GH_TOKEN``, ``NPM_TOKEN``) still reach the child.
``HARNESS_CHILD_ENV_PASS`` (comma list) keeps named variables.
"""

import os
import re
from typing import FrozenSet, Mapping, Optional, Set

_STATIC_SECRET_NAMES = frozenset({
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "HARNESS_TOKEN",
    "OWNER_TOKEN",
    "WIKI_OWNER_TOKEN",
})

AGENT_IDENTITY_NAMES = frozenset({
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CODEX_THREAD_ID",
    "OMPCODE",
})

_LOCAL_ENDPOINT_KEY = re.compile(r"^LOCAL_[A-Z0-9_]*API_KEY$")


# Credential names that the operator gives at run time
# (``harness exec --api-key-env``). No provider registry holds them.
_RUNTIME_SECRET_NAMES: Set[str] = set()


def register_secret_name(name: str) -> None:
    """Treat env var *name* as a credential for the rest of this process."""
    if name:
        _RUNTIME_SECRET_NAMES.add(name)


def managed_secret_names() -> FrozenSet[str]:
    """Env var names that hold credentials Marionette manages."""
    names = set(_STATIC_SECRET_NAMES) | _RUNTIME_SECRET_NAMES
    try:
        from .keys import BEDROCK_SECRET_FIELDS
        names.update(BEDROCK_SECRET_FIELDS)
    except Exception:
        pass
    try:
        from .providers import PROVIDERS
        for p in PROVIDERS:
            names.update(p.env_vars or ())
    except Exception:
        pass
    try:
        from .credential_pool import _PROVIDER_TO_ENV, _PROVIDER_TO_ENV_EXTRAS
        names.update(_PROVIDER_TO_ENV.values())
        for extras in _PROVIDER_TO_ENV_EXTRAS.values():
            names.update(extras)
    except Exception:
        pass
    return frozenset(n for n in names if n)


def model_child_env(base: Optional[Mapping[str, str]] = None) -> dict:
    """Copy of ``base`` (default ``os.environ``) without managed secrets or agent identity."""
    source = dict(os.environ if base is None else base)
    keep = {
        n.strip() for n in (source.get("HARNESS_CHILD_ENV_PASS") or "").split(",") if n.strip()
    }
    drop = managed_secret_names() | AGENT_IDENTITY_NAMES
    return {
        k: v for k, v in source.items()
        if k in keep or not (k in drop or _LOCAL_ENDPOINT_KEY.match(k))
    }


class SubmittedSecretMask:
    """``secret_vault.mask_secret_values`` for output that arrives in parts.

    The program gets the secret, but its output goes to the model, to the
    transcript and to the disk.
    """

    def __init__(self) -> None:
        from . import secret_vault

        with secret_vault._LOCK:
            values = [v for v in secret_vault._values_locked() if len(v) >= secret_vault._MIN_MASKED_CHARS]
        self._values = sorted(values, key=len, reverse=True)
        # The lookahead finds the longest secret at each start, also inside another secret.
        self._pattern = re.compile("(?=(" + "|".join(map(re.escape, self._values)) + "))")
        self._held = ""

    def feed(self, text: str) -> str:
        """``text`` with no secret. An end that can start a secret waits."""
        if not self._values:
            return text
        text = self._held + text
        # Start of a secret -> its index in _values. A lower index goes first.
        found = {m.start(): self._values.index(m[1]) for m in self._pattern.finditer(text)}
        for i in range(max(0, len(text) - len(self._values[0]) + 1), len(text)):
            for rank, value in enumerate(self._values):
                if len(value) > len(text) - i and value.startswith(text[i:]):
                    found[i] = rank  # not complete yet
                    break
        starts = sorted(found)
        out, done, wait, n = [], 0, len(text), 0
        while n < len(starts):
            first = start = starts[n]
            end = start + len(self._values[found[start]])
            n += 1
            while n < len(starts) and starts[n] < end:
                if found[starts[n]] < found[start]:
                    start = starts[n]
                    end = start + len(self._values[found[start]])
                n += 1
            if end > len(text):
                wait = first
                break
            out += [self._mask(text[done:start]), "REDACTED"]
            done = end
        self._held = text[wait:]
        return "".join(out) + text[done:wait]

    def finish(self) -> str:
        held, self._held = self._held, ""
        return self._mask(held)

    def _mask(self, text: str) -> str:
        for value in self._values:
            text = text.replace(value, "REDACTED")
        return text
