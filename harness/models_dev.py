from __future__ import annotations

"""Best-effort models.dev metadata overlay (stdlib, never on chat hot paths).

Native provider ``/models`` remains availability authority. This module only
supplies name/capability metadata for ids the caller already accepted. A
miss, timeout, or stale cache returns ``{}`` / ``None`` — never raises.
"""

import json
import os
import time
import urllib.request
from typing import Any, Optional

from .diag import note as _diag

MODELS_DEV_URL = "https://models.dev/api.json"
_FETCH_TIMEOUT = 4
_CACHE_TTL = int(os.environ.get("PMHARNESS_MODELS_DEV_CACHE_TTL", "86400"))

# Hermes mapping: Marionette / Hermes provider id → models.dev provider id.
PROVIDER_TO_MODELS_DEV = {
    "opencode-zen": "opencode",
    "opencode": "opencode",
    "opencode-go": "opencode-go",
}

_MEM: dict[str, Any] = {}
_MEM_AT = 0.0


def _cache_path() -> str:
    state_dir = os.environ.get("HARNESS_STATE_DIR")
    base = state_dir if state_dir else os.path.join(os.path.expanduser("~"), ".pmharness")
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        pass
    return os.path.join(base, "models_dev_cache.json")


def _read_disk() -> dict[str, Any]:
    try:
        with open(_cache_path(), encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_disk(payload: dict[str, Any]) -> None:
    try:
        path = _cache_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
    except Exception as e:
        _diag("models_dev.cache_write", e)


def _registry(*, allow_network: bool) -> dict[str, Any]:
    """models.dev tree, memory then disk then (optional) network. Never raises."""
    global _MEM, _MEM_AT
    now = time.time()
    if _MEM and (not allow_network or (now - _MEM_AT) < _CACHE_TTL):
        return _MEM
    disk = _read_disk()
    cached = disk.get("registry") if isinstance(disk.get("registry"), dict) else {}
    fetched_at = disk.get("fetched_at")
    if not isinstance(fetched_at, (int, float)):
        fetched_at = 0.0
    if cached and (now - fetched_at) < _CACHE_TTL:
        _MEM = cached
        _MEM_AT = fetched_at
        return cached
    if not allow_network:
        if cached:
            _MEM = cached
            _MEM_AT = fetched_at  # An old list stays old, so the next online call fetches.
        return cached
    try:
        req = urllib.request.Request(
            MODELS_DEV_URL, headers={"User-Agent": "Marionette"},
        )
        raw = urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT).read()
        parsed = json.loads(raw)
        # An error object with status 200 must not replace a good registry.
        if isinstance(parsed, dict) and any(
            isinstance(provider, dict) and isinstance(provider.get("models"), dict)
            for provider in parsed.values()
        ):
            _MEM = parsed
            _MEM_AT = now
            _write_disk({"fetched_at": now, "registry": parsed})
            return parsed
    except Exception as e:
        _diag("models_dev.fetch", e)
    if cached:
        _MEM = cached
        _MEM_AT = fetched_at or now
    return cached or _MEM  # An old list is better than none.


# Capability lookups only. A model takes the same inputs whatever plan bills
# it, so plan providers map to their vendor here. Cost lookups keep
# PROVIDER_TO_MODELS_DEV: a plan is not billed at the vendor's API rates.
_CAPABILITY_PROVIDER_IDS = {
    **PROVIDER_TO_MODELS_DEV,
    "openai-codex": "openai",
    "claude-code": "anthropic",
    "gemini": "google",
    "bedrock": "amazon-bedrock",
}


def models_dev_provider_id(provider_name: str) -> str:
    key = (provider_name or "").strip().lower()
    return PROVIDER_TO_MODELS_DEV.get(key, key)


def _raw_model(provider_name: str, model_id: str, *, allow_network: bool,
               models_dev_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The models.dev entry for one provider's model (exact, lower-case, or bare id)."""
    registry = _registry(allow_network=allow_network)
    provider_id = models_dev_id or models_dev_provider_id(provider_name)
    provider = registry.get(provider_id) if registry else None
    models = provider.get("models") if isinstance(provider, dict) else None
    if not isinstance(models, dict):
        return None
    raw = models.get(model_id) or models.get(model_id.lower())
    if raw is None:
        bare = model_id.rsplit("/", 1)[-1]
        raw = models.get(bare) or models.get(bare.lower())
    return raw if isinstance(raw, dict) else None


def lookup_cost(
    provider_name: str,
    model_id: str,
    *,
    allow_network: bool = False,
) -> Optional[tuple[dict[str, Any], float]]:
    """The provider's published per-MTok cost block for one model, with the
    time the registry was fetched (the rate version). None when unpublished.
    Never raises."""
    try:
        mid = (model_id or "").strip()
        raw = _raw_model(provider_name, mid, allow_network=allow_network) if mid else None
        cost = raw.get("cost") if raw else None
        if not isinstance(cost, dict) or "input" not in cost or "output" not in cost:
            return None
        return cost, float(_MEM_AT or 0.0)
    except Exception as e:
        _diag("models_dev.lookup_cost", e)
        return None


def lookup_model(
    provider_name: str,
    model_id: str,
    *,
    allow_network: bool = True,
) -> Optional[dict[str, Any]]:
    """Normalized metadata for one model, or None. Never raises."""
    try:
        mid = (model_id or "").strip()
        if not mid:
            return None
        raw = _raw_model(provider_name, mid, allow_network=allow_network)
        if raw is None:
            return None
        out: dict[str, Any] = {"id": mid, "source": "models.dev"}
        name = raw.get("name")
        if isinstance(name, str) and name.strip():
            out["name"] = name.strip()
        limit = raw.get("limit") if isinstance(raw.get("limit"), dict) else {}
        context = limit.get("context") or raw.get("context")
        try:
            if context is not None:
                out["context_length"] = int(context)
        except (TypeError, ValueError):
            pass
        for flag in ("tool_call", "reasoning", "attachment", "vision"):
            if flag in raw:
                out[flag] = bool(raw.get(flag))
        return out
    except Exception as e:
        _diag("models_dev.lookup", e)
        return None


def context_window(provider_name: str, model_id: str) -> int:
    """The window models.dev states for one provider's model, from the cache
    only. 0 when it states none. Never raises."""
    try:
        key = (provider_name or "").strip().lower()
        raw = _raw_model(key, (model_id or "").strip(), allow_network=False,
                         models_dev_id=_CAPABILITY_PROVIDER_IDS.get(key, key))
        limit = raw.get("limit") if raw else None
        window = limit.get("context") if isinstance(limit, dict) else None
        return window if isinstance(window, int) and not isinstance(window, bool) and window > 0 else 0
    except Exception as e:
        _diag("models_dev.context_window", e)
        return 0


def inputs_take_image(inputs: Any) -> Optional[bool]:
    """True/False for an input-modality list, None when *inputs* is not a list.

    Catalogs name image input as ``"image"`` (models.dev, OpenRouter) or as MIME
    types such as ``"image/png"`` (the OpenCode Go live catalog).
    """
    if not isinstance(inputs, list):
        return None
    return any(isinstance(kind, str) and (kind == "image" or kind.startswith("image/")) for kind in inputs)


def image_input(
    provider_name: str,
    model_id: str,
    *,
    allow_network: bool = False,
) -> Optional[bool]:
    """True/False when models.dev lists the model's input modalities, else None.

    Never raises.
    """
    try:
        mid = (model_id or "").strip()
        if not mid:
            return None
        key = (provider_name or "").strip().lower()
        raw = _raw_model(key, mid, allow_network=allow_network,
                         models_dev_id=_CAPABILITY_PROVIDER_IDS.get(key, key))
        modalities = raw.get("modalities") if raw else None
        return inputs_take_image(modalities.get("input") if isinstance(modalities, dict) else None)
    except Exception as e:
        _diag("models_dev.image_input", e)
        return None


def clear_cache_for_tests() -> None:
    global _MEM, _MEM_AT
    _MEM = {}
    _MEM_AT = 0.0
