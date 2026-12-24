"""Live per-provider model discovery.

The curated ``pilot_models`` tuples in providers.py are a hardcoded fallback that
drifts (Anthropic ships 9 models but the list shows 3; OpenAI ships gpt-5.6
Sol/Terra/Luna while static fallbacks may still list 5.5/5.4). This module
fetches each KEYED provider's REAL model catalog from its own listing endpoint
and caches it on disk with a TTL. OpenRouter records remain rich because its
live catalog is authoritative; other providers can still use curated fallback
behavior in their callers.

Stdlib-only (urllib, json). Every fetch degrades gracefully: any network/auth/parse
failure falls back to the cached list, then returns an empty live result. Never raises.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Optional

from pmharness.drivers.http_pool import urlopen_once

from .diag import note as _diag

_CACHE_TTL = int(os.environ.get("PMHARNESS_MODELS_CACHE_TTL", "86400"))  # 24h
_FETCH_TIMEOUT = 6
_MEM: dict[str, list[str]] = {}
_RECORD_MEM: dict[str, list[dict[str, Any]]] = {}
_MEM_AT: dict[str, float] = {}
# A failed fetch with no cached catalog to fall back on. /api/config lists the
# picker models on every read, so without this each read paid the provider
# round trip again (up to the fetch timeout) while a key stayed bad.
_FAILED_RETRY_SECONDS = 300
_FAILED_AT: dict[str, tuple[float, str]] = {}
# Last failure reason per provider, so an empty picker can explain WHY (bad key
# vs network vs schema change) instead of looking like the account has no models.
_LAST_ERROR: dict[str, str] = {}
# Guards the store of a result. Each invalidation starts a new generation, and
# a fetch of an older one stores nothing (idea from Codex afce0bf442, Apache-2.0).
_STORE_LOCK = threading.RLock()
_ALL = ""
_GENERATIONS: dict[str, int] = {}


def _generation(name: str) -> tuple[int, int]:
    return _GENERATIONS.get(_ALL, 0), _GENERATIONS.get(name, 0)


def last_fetch_error(provider_name: str) -> Optional[str]:
    """The most recent live-fetch failure reason for a provider, or None if the
    last fetch succeeded. Lets the UI say 'couldn't reach provider / bad key'
    rather than silently showing an empty list."""
    return _LAST_ERROR.get(provider_name)


def invalidate_models_cache(provider_name: Optional[str] = None) -> None:
    """Drop in-memory + on-disk model catalog cache.

    Pass a provider name (e.g. ``cursor-cli``) to invalidate one entry, or
    ``None`` to clear every provider. Call after plan-account login / refresh
    so newly shipped models (Opus 5, …) are not stuck behind the 24h TTL.
    Best-effort: never raises.
    """
    try:
        with _STORE_LOCK:
            _GENERATIONS[provider_name or _ALL] = _GENERATIONS.get(provider_name or _ALL, 0) + 1
            if provider_name:
                _MEM.pop(provider_name, None)
                _RECORD_MEM.pop(provider_name, None)
                _MEM_AT.pop(provider_name, None)
                _FAILED_AT.pop(provider_name, None)
                _LAST_ERROR.pop(provider_name, None)
                disk = _read_cache()
                if provider_name in disk:
                    disk.pop(provider_name, None)
                    _write_cache(disk)
                return
            _MEM.clear()
            _RECORD_MEM.clear()
            _MEM_AT.clear()
            _FAILED_AT.clear()
            _LAST_ERROR.clear()
            _write_cache({})
    except Exception as e:
        _diag("model_fetch.invalidate", e)


def _cache_path() -> str:
    base = os.path.join(os.path.expanduser("~"), ".pmharness")
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        pass
    return os.path.join(base, "provider_models_cache.json")


def _read_cache() -> dict:
    try:
        with open(_cache_path(), encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _is_fresh(entry: dict, now: float) -> bool:
    fetched_at = entry.get("fetched_at")
    # A time in the future comes from a clock that was set back.
    return isinstance(fetched_at, (int, float)) and 0 <= now - fetched_at < _CACHE_TTL


def _write_cache(data: dict) -> None:
    """Atomic cache write; tolerate update races that delete ``.tmp`` mid-flight."""
    import tempfile

    try:
        path = _cache_path()
        base = os.path.dirname(path) or "."
        os.makedirs(base, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=base, prefix="models_cache_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise
    except Exception as e:
        _diag("model_fetch.cache_write", e)


def without_key(exc: Exception) -> Exception:
    """*exc*, or a plain error in the place of one that shows the key.

    The error of Python for a header that it cannot send holds the whole header."""
    if isinstance(exc, UnicodeEncodeError) or "Invalid header value" in str(exc):
        return ValueError("The key has a character that a request header cannot hold")
    return exc


def _is_window(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _get(url: str, headers: dict) -> dict:
    req = urllib.request.Request(url, headers=headers)
    raw = urlopen_once(req, timeout=_FETCH_TIMEOUT).read()
    return json.loads(raw)


# The largest input the ChatGPT plan takes for its models (the live list,
# 2026-12-22). The API window of the same models is larger.
_CODEX_PLAN_WINDOW = 872_000


def _fetch_codex_oauth_models(access_token: str) -> list[str]:
    """Ids of the ChatGPT Codex OAuth models (chatgpt.com backend)."""
    return [row["id"] for row in _fetch_codex_oauth_records(access_token)]


def _fetch_codex_oauth_records(access_token: str) -> list[dict[str, Any]]:
    """List ChatGPT Codex OAuth models with the plan's own window, Hermes-aligned."""
    token = (access_token or "").strip()
    if not token:
        return []
    data = _get(
        "https://chatgpt.com/backend-api/codex/models?client_version=1.0.0",
        {"Authorization": f"Bearer {token}", "User-Agent": "pm-harness"},
    )
    entries = data.get("models", []) if isinstance(data, dict) else []
    sortable = []
    windows: dict[str, int] = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        slug = item.get("slug")
        if not isinstance(slug, str) or not slug.strip():
            continue
        visibility = item.get("visibility", "")
        if isinstance(visibility, str) and visibility.strip().lower() in ("hide", "hidden"):
            continue
        stated = [w for w in (item.get("context_window"), item.get("max_context_window")) if _is_window(w)]
        if stated:
            windows[slug.strip()] = max(stated)
        priority = item.get("priority")
        rank = int(priority) if isinstance(priority, (int, float)) else 10_000
        sortable.append((rank, slug.strip()))
    sortable.sort(key=lambda x: (x[0], x[1]))
    # Forward-compat: surface GPT-5.6 family when older templates are present.
    ids = list(dict.fromkeys(slug for _, slug in sortable))
    present = set(ids)
    forward = (
        ("gpt-5.6-sol", ("gpt-5.5", "gpt-5.4", "gpt-5.3-codex")),
        ("gpt-5.6-terra", ("gpt-5.5", "gpt-5.4", "gpt-5.3-codex")),
        ("gpt-5.6-luna", ("gpt-5.5", "gpt-5.4", "gpt-5.3-codex")),
        ("gpt-5.3-codex-spark", ("gpt-5.3-codex",)),
    )
    for newer, templates in forward:
        if newer in present:
            continue
        if any(t in present for t in templates):
            ids.append(newer)
            present.add(newer)
    return [
        {"id": slug, **({"context_length": windows[slug]} if slug in windows else {})}
        for slug in ids
    ]


_OPENROUTER_CHAT_ENDPOINT = "/api/v1/chat/completions"


def _openrouter_serves_chat(item: dict[str, Any]) -> bool:
    """False for an OpenRouter variant that has no chat endpoint.

    OpenRouter lists ``endpoints`` per model. A ``:batch`` variant lists only
    ``/api/v1/batches``, and a chat request to it gives HTTP 404. A cached
    record from before ``endpoints`` was kept uses the ``:batch`` suffix.
    """
    endpoints = item.get("endpoints")
    if isinstance(endpoints, list):
        return _OPENROUTER_CHAT_ENDPOINT in endpoints
    return not str(item.get("id") or "").endswith(":batch")


def _normalize_openrouter_record(
    item: dict[str, Any], *, source: str, pricing_per_mtok: bool = False
) -> dict[str, Any] | None:
    model_id = item.get("id")
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    if not _openrouter_serves_chat(item):
        return None
    record: dict[str, Any] = {
        "id": model_id.strip(),
        "source": source,
        "status": "available",
    }
    for field in (
        "name", "description", "canonical_slug", "context_length",
        "architecture", "modalities", "supported_parameters", "endpoints",
    ):
        if field in item and item[field] is not None:
            record[field] = item[field]
    pricing = item.get("pricing")
    if isinstance(pricing, dict):
        normalized = {}
        for key in ("prompt", "completion"):
            try:
                value = float(pricing[key])
                normalized[key] = value if pricing_per_mtok else value * 1_000_000
            except (KeyError, TypeError, ValueError):
                pass
        # OpenRouter gives -1 for a price that depends on the request
        # (openrouter/auto). That is no price.
        if normalized and all(0 <= value < float("inf") for value in normalized.values()):
            record["pricing"] = normalized
    return record


# Cache entries written since Anthropic records store USD per million tokens.
# An older Anthropic entry stored USD per token, so its prices are dropped and
# the catalog takes them from models.dev until the next fetch writes them again.
_PRICE_UNIT = "usd_per_mtok"


def _cached_records(entry: Any, provider_name: str = "", source: str = "stale-live") -> list[dict[str, Any]]:
    if not isinstance(entry, dict) or not isinstance(entry.get("models"), list):
        return []
    old_anthropic_units = provider_name == "anthropic" and entry.get("price_unit") != _PRICE_UNIT
    records = []
    for item in entry["models"]:
        if isinstance(item, str):
            item = {"id": item}
        if isinstance(item, dict):
            record = _normalize_openrouter_record(
                item,
                source=source,
                pricing_per_mtok=bool(item.get("source") or item.get("status")),
            )
            if record:
                if old_anthropic_units:
                    record.pop("pricing", None)
                records.append(record)
    return records


def _flat_catalog_records(data: Any) -> list[dict[str, Any]]:
    """Id + leftover fields from a listing payload, whichever envelope it used."""
    items: Any = data
    if isinstance(items, dict):
        for envelope in ("data", "models"):
            if envelope in items:
                items = items[envelope]
                break
    if isinstance(items, dict):
        items = [
            {"id": key, **value} if isinstance(value, dict) else {"id": key}
            for key, value in items.items()
        ]
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            model_id = item.strip()
            extra: dict[str, Any] = {}
        elif isinstance(item, dict):
            model_id = str(item.get("id") or item.get("name") or "").strip()
            extra = {
                key: value for key, value in item.items()
                if key not in ("id",) and value is not None
            }
        else:
            continue
        if model_id:
            rec = {"id": model_id}
            rec.update(extra)
            out.append(rec)
    return out


def _flat_catalog_ids(data: Any) -> list[str]:
    """Model ids from a listing payload, whichever envelope it arrived in.

    Resellers are inconsistent here: OpenAI-style ``{"data": [{"id": ...}]}``,
    a ``{"models": ...}`` wrapper, a bare list, and an id-keyed object are all
    in the wild, and an unrecognized envelope has to read as "no catalog" so
    the caller falls back to curated rather than crashing.
    """
    return [record["id"] for record in _flat_catalog_records(data) if record.get("id")]


def _fetch_gemini_records(key: str) -> list[dict[str, Any]]:
    """Every page of the Gemini listing, with the input window of each model."""
    out: list[dict[str, Any]] = []
    token = ""
    for _page in range(20):
        query = {"key": key, "pageSize": "1000", **({"pageToken": token} if token else {})}
        data = _get(
            "https://generativelanguage.googleapis.com/v1beta/models?" + urllib.parse.urlencode(query),
            {},
        )
        for m in data.get("models", []):
            mid = (m.get("name") or "").removeprefix("models/")
            if not mid:
                continue
            window = m.get("inputTokenLimit")
            out.append({"id": mid, **({"context_length": window} if _is_window(window) else {})})
        token = data.get("nextPageToken") or ""
        if not token:
            break
    return out


def _fetch_opencode_records(provider, key: str) -> list[dict[str, Any]]:
    """Live OpenCode Go/Zen listing with names preserved. Sets ``_LAST_ERROR``."""
    name = provider.name
    if name == "opencode-zen" or getattr(provider, "api_mode", "") == "opencode_zen":
        from .opencode_zen import driver_base_url, normalize_model_id
        label = "OpenCode Zen"
        retired = lambda _bare: False
    else:
        from .opencode_go import (
            driver_base_url,
            is_retired_deepseek_go_model,
            normalize_model_id,
        )
        label = "OpenCode Go"
        retired = is_retired_deepseek_go_model

    data = _get(
        driver_base_url(provider.base_url) + "/models",
        {"Authorization": f"Bearer {key}", "User-Agent": "pm-harness"},
    )
    records = []
    for item in _flat_catalog_records(data):
        bare = normalize_model_id(item.get("id"))
        if not bare or retired(bare):
            continue
        record = dict(item)
        record["id"] = bare
        limit = record.get("limit")
        window = limit.get("context") if isinstance(limit, dict) else None
        if _is_window(window):
            record["context_length"] = window
        if not isinstance(record.get("pricing"), dict):
            record.pop("pricing", None)
        records.append(record)
    if not records:
        _LAST_ERROR[name] = f"{label} /models returned an empty or unusable catalog"
    return records


def _anthropic_record(item: dict[str, Any]) -> dict[str, Any]:
    """One Anthropic model with name, context and price.

    The live list names the model. Context comes from the live record when
    it has one, else models.dev. Price (USD per million tokens, as every
    other record stores it) comes from models.dev. A plan sign-in shows Plan,
    not this price.
    It reads the models.dev cache only. The fetch loads that cache first.
    """
    from .models_dev import lookup_cost, lookup_model

    mid = str(item["id"])
    record: dict[str, Any] = {"id": mid, "source": "live", "status": "available"}
    name = item.get("display_name")
    if isinstance(name, str) and name.strip():
        record["name"] = name.strip()
    context = item.get("max_input_tokens") or item.get("context_window")
    if not isinstance(context, int):
        context = (lookup_model("anthropic", mid, allow_network=False) or {}).get("context_length")
    if isinstance(context, int):
        record["context_length"] = context
    cost = lookup_cost("anthropic", mid, allow_network=False)
    if cost:
        rates = cost[0]
        record["pricing"] = {
            "prompt": float(rates["input"]),
            "completion": float(rates["output"]),
        }
    return record


def _fetch_provider_models(provider, key: str) -> list[Any]:
    """Hit the provider's native model-listing endpoint. Returns bare model ids
    (no provider prefix). Empty list on any failure, with the failure REASON
    recorded (diagnostics log + _LAST_ERROR) so the empty list is explainable."""
    name = provider.name
    _LAST_ERROR.pop(name, None)
    models = _list_provider_models(provider, key)
    if models == [] and name not in _LAST_ERROR:
        _LAST_ERROR[name] = f"{name} /models returned an empty or unusable catalog"
    return models or []


def anthropic_headers(key: str) -> dict:
    """The sign-in headers of an Anthropic API key, or of a Claude Max token.

    The token is a Bearer credential: sent as x-api-key it gets 401 and
    Settings falls back to curated."""
    from .oauth_anthropic import is_anthropic_oauth_token
    key = key.strip()
    headers = {"anthropic-version": "2023-06-01"}
    if is_anthropic_oauth_token(key):
        headers["Authorization"] = f"Bearer {key}"
        headers["anthropic-beta"] = "oauth-2025-04-20"
    else:
        headers["x-api-key"] = key
    return headers


def _list_provider_models(provider, key: str) -> Optional[list[Any]]:
    """The listing request of one provider. None when it has no HTTP list, or
    when its CLI (signed out, for example) lists no model: that is no fault."""
    name = provider.name
    try:
        if name == "anthropic":
            data = _get("https://api.anthropic.com/v1/models?limit=100", anthropic_headers(key))
            items = [m for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
            if items:
                # A new state has no models.dev cache: load it once, online.
                from .models_dev import lookup_model
                lookup_model("anthropic", str(items[0]["id"]), allow_network=True)
            return [_anthropic_record(m) for m in items]
        if name == "openrouter":
            data = _get(
                "https://openrouter.ai/api/v1/models",
                {"Authorization": f"Bearer {key}", "User-Agent": "pm-harness"},
            )
            items = data.get("data") if isinstance(data, dict) else None
            if not isinstance(items, list) or not items:
                _LAST_ERROR[name] = (
                    "OpenRouter /models returned an empty or unusable catalog"
                )
                return []
            records = [
                record
                for item in items
                if isinstance(item, dict)
                for record in [_normalize_openrouter_record(item, source="live")]
                if record
            ]
            if not records:
                _LAST_ERROR[name] = (
                    "OpenRouter /models returned an empty or unusable catalog"
                )
            return records
        if name in ("opencode-go", "opencode-zen") or getattr(
            provider, "api_mode", "",
        ) in ("opencode_go", "opencode_zen"):
            return [record["id"] for record in _fetch_opencode_records(provider, key)]
        if name in ("openai", "deepseek", "zai", "xai", "nvidia"):
            # OpenAI-compatible /models listing. Accept id or name so a
            # vendor envelope that only stamps `name` still surfaces.
            resolver = getattr(provider, "resolved_base_url", None)
            base = (resolver() if callable(resolver) else provider.base_url).rstrip("/")
            data = _get(base + "/models", {"Authorization": f"Bearer {key}"})
            return _flat_catalog_ids(data)
        if name == "gemini":
            # Gemini native listing (not the OpenAI-compat shim base_url).
            return _fetch_gemini_records(key)
        if name == "bedrock":
            # IAM/SigV4 against the caller's account — key arg is unused (presence
            # only). Catalog is allow-list specific; do not hardcode Claude.
            from puppetmaster.bedrock import list_chat_model_ids

            return list(list_chat_model_ids(timeout=_FETCH_TIMEOUT))
        if name == "cursor-cli" or getattr(provider, "api_mode", "") == "cursor_cli":
            # Live plan catalog via `agent models` (Composer 2.5, Grok 4.5, …).
            # Results are memoized by fetch_models(); curated is the offline fallback.
            from .cursor_cli_auth import list_models
            return list(list_models(live=True)) or None
        if name == "claude-code" or getattr(provider, "api_mode", "") == "claude_cli":
            from .claude_cli_auth import list_models
            return list(list_models(live=True)) or None
        if name == "openai-codex" or getattr(provider, "api_mode", "") == "codex_responses":
            # ChatGPT Codex OAuth model list (Hermes-compatible endpoint).
            return _fetch_codex_oauth_records(key)
    except Exception as e:
        # Preserve the cause: bad key, network down, and a changed provider
        # schema are very different problems and must not collapse to a silent
        # empty list. Callers still get [] and fall back to cache/curated.
        e = without_key(e)
        _LAST_ERROR[name] = repr(e)
        _diag("model_fetch.fetch", e, msg=f"provider={name}")
        return []
    return None


# Substrings that mark a model as NOT a chat/pilot model (image/video/audio/
# embedding/moderation/realtime/etc). These pollute the picker -- a pilot must be
# a text chat model. Matched case-insensitively against the bare model id.
_NON_CHAT_MARKERS = (
    "embedding", "embed", "tts", "whisper", "audio", "transcribe", "realtime",
    "image", "imagen", "veo", "lyria", "dall-e", "dalle", "vision-only",
    "moderation", "rerank", "guard", "aqa", "speech", "music", "video",
    "robotics", "computer-use", "-tts", "nano-banana",
)


def _is_chat_model(model_id: str) -> bool:
    m = (model_id or "").lower()
    if not m:
        return False
    return not any(marker in m for marker in _NON_CHAT_MARKERS)


def fetch_model_records(provider, key: str, *, force: bool = False) -> list[dict[str, Any]]:
    """Return normalized live records, using stale records only when needed."""
    name = provider.name
    if os.environ.get("PMHARNESS_LIVE_MODELS", "1") == "0":
        return []
    generation = _generation(name)
    now = time.time()
    if not force and name in _RECORD_MEM and (
        time.monotonic() - _MEM_AT.get(name, 0)
    ) < _CACHE_TTL:
        return _RECORD_MEM[name]
    entry = _read_cache().get(name)
    if not force:
        cached = _cached_records(entry, name, "live")
        if cached and _is_fresh(entry, now):
            with _STORE_LOCK:
                if _generation(name) == generation:
                    _RECORD_MEM[name] = cached
                    _MEM[name] = [record["id"] for record in cached]
                    _MEM_AT[name] = time.monotonic()
            return cached
    key_mark = hashlib.sha256((key or "").encode("utf-8")).hexdigest()[:16]
    failed = _FAILED_AT.get(name)
    if not force and failed and failed[1] == key_mark and (
        time.monotonic() - failed[0]
    ) < _FAILED_RETRY_SECONDS:
        return []
    if name in ("opencode-go", "opencode-zen") or getattr(
        provider, "api_mode", "",
    ) in ("opencode_go", "opencode_zen"):
        _LAST_ERROR.pop(name, None)
        try:
            raw = _fetch_opencode_records(provider, key)
        except Exception as e:
            e = without_key(e)
            _LAST_ERROR[name] = repr(e)
            _diag("model_fetch.fetch", e, msg=f"provider={name}")
            raw = []
    else:
        raw = _fetch_provider_models(provider, key)
    if name == "openrouter":
        fresh = [
            record for record in raw
            if isinstance(record, dict) and _is_chat_model(record["id"])
        ]
    else:
        fresh = []
        for item in raw:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                if not _is_chat_model(item["id"]):
                    continue
                record = dict(item)
                record.setdefault("source", "live")
                record.setdefault("status", "available")
                fresh.append(record)
            elif isinstance(item, str) and _is_chat_model(item):
                fresh.append({
                    "id": item, "source": "live", "status": "available",
                })
    with _STORE_LOCK:
        if _generation(name) != generation:
            return fresh
        if fresh:
            _FAILED_AT.pop(name, None)
            # Read again: another provider can have stored its entry since.
            disk = _read_cache()
            disk[name] = {"fetched_at": now, "models": fresh, "price_unit": _PRICE_UNIT}
            _write_cache(disk)
        records = fresh or _cached_records(entry, name)
        if not records:
            _FAILED_AT[name] = (time.monotonic(), key_mark)
            return []
        _RECORD_MEM[name] = records
        _MEM[name] = [record["id"] for record in records]
        # Old records are a stopgap: ask the provider again after a short wait.
        early = 0 if fresh else max(0, _CACHE_TTL - _FAILED_RETRY_SECONDS)
        _MEM_AT[name] = time.monotonic() - early
        return records


def model_metadata(provider_name: str, slug: str) -> dict[str, Any] | None:
    """Resolve an exact cached/live provider slug; never fuzzy-matches."""
    target = (slug or "").strip()
    for record in _RECORD_MEM.get(provider_name, []):
        if record.get("id") == target or record.get("canonical_slug") == target:
            return record
    for record in _cached_records(_read_cache().get(provider_name), provider_name):
        if record.get("id") == target or record.get("canonical_slug") == target:
            return record
    return None


_WINDOW_ROWS: dict[str, Any] = {"mark": None, "rows": {}}


def _disk_windows() -> dict[str, dict[str, int]]:
    """``{provider: {model id: window}}`` from the list cache file. The file is
    read again only after it changes, because the context meter asks often."""
    try:
        stat = os.stat(_cache_path())
        mark = (_cache_path(), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return {}
    if _WINDOW_ROWS["mark"] == mark:
        return _WINDOW_ROWS["rows"]
    rows: dict[str, dict[str, int]] = {}
    cache = _read_cache()
    for provider, entry in (cache.items() if isinstance(cache, dict) else ()):
        models = entry.get("models") if isinstance(entry, dict) else None
        rows[provider] = {
            item["id"]: window
            for item in (models if isinstance(models, list) else ())
            if isinstance(item, dict) and isinstance(item.get("id"), str)
            for window in [_row_window(item)]
            if window
        }
    _WINDOW_ROWS.update(mark=mark, rows=rows)
    return rows


def _row_window(row: dict[str, Any]) -> int:
    """The window a list row states: ``context_length``, else ``limit.context``."""
    limit = row.get("limit")
    for value in (row.get("context_length"), limit.get("context") if isinstance(limit, dict) else None):
        if _is_window(value):
            return value
    return 0


def published_window(provider_name: str, model: str) -> int:
    """The context window that the provider itself publishes for *model*.

    The provider's own model list comes first, then models.dev for the same
    provider. It reads caches only. 0 when neither names a window. Never raises.
    """
    try:
        name = (provider_name or "").strip().lower()
        slug = (model or "").strip()
        if not name or not slug:
            return 0
        ids = {slug, slug.lower()}
        if name in ("opencode-go", "opencode-zen"):
            ids.add(slug.rsplit("/", 1)[-1])
        for record in _RECORD_MEM.get(name, []):
            if record.get("id") in ids and _row_window(record):
                return _row_window(record)
        rows = _disk_windows().get(name, {})
        for mid in ids:
            if mid in rows:
                return rows[mid]
        from .models_dev import context_window as models_dev_window
        window = models_dev_window(name, slug)
        return min(window, _CODEX_PLAN_WINDOW) if name == "openai-codex" else window
    except Exception as e:
        _diag("model_fetch.published_window", e)
        return 0


def fetch_status(provider_name: str) -> dict[str, str | None]:
    """Expose the last live-fetch outcome without exposing credentials."""
    records = _RECORD_MEM.get(provider_name) or []
    err = _LAST_ERROR.get(provider_name)
    if err:
        if records:
            source = records[0].get("source", "stale-live")
            status = "stale" if source == "stale-live" else "error"
            return {"source": source, "status": status, "error": err}
        return {"source": "error", "status": "error", "error": err}
    if records:
        source = records[0].get("source", "live")
        status = "available" if source == "live" else "stale"
        return {"source": source, "status": status, "error": None}
    return {"source": "empty", "status": "empty", "error": None}


def fetch_models(provider, key: str, *, force: bool = False) -> list[str]:
    """Live model ids for a keyed provider, memoized in-process and cached on
    disk with a TTL. Returns [] on total failure (caller merges with curated)."""
    return [record["id"] for record in fetch_model_records(provider, key, force=force)]


# Direct-vendor Settings lists can lag the model the account already serves
# (Z.AI Coding Plan listing glm-5.2 while glm-5.3 is live). OpenRouter's
# public catalog is a second discovery source; we only take the vendor
# namespace, never dump the whole OR field.
_OR_VENDOR_PREFIX = {
    "zai": "z-ai/",
    "anthropic": "anthropic/",
    "openai": "openai/",
    "deepseek": "deepseek/",
    "xai": "x-ai/",
    "minimax": "minimax/",
    "gemini": "google/",
}

_OPENROUTER_PUBLIC_CACHE = "openrouter_public"


def _openrouter_cached_ids() -> list[str]:
    records = _RECORD_MEM.get("openrouter") or []
    if records:
        return [record["id"] for record in records if record.get("id")]
    return [
        record["id"]
        for record in _cached_records(_read_cache().get("openrouter"))
        if record.get("id")
    ]


def _fetch_openrouter_public_ids() -> list[str]:
    """Unauthenticated OpenRouter /models; cached like other provider lists."""
    if os.environ.get("PMHARNESS_LIVE_MODELS", "1") == "0":
        return []
    now = time.time()
    entry = _read_cache().get(_OPENROUTER_PUBLIC_CACHE)
    cached = _cached_records(entry)
    if cached and _is_fresh(entry, now):
        return [record["id"] for record in cached if record.get("id")]
    try:
        data = _get(
            "https://openrouter.ai/api/v1/models",
            {"User-Agent": "pm-harness"},
        )
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return [record["id"] for record in cached if record.get("id")]
        fresh = [
            record
            for item in items
            if isinstance(item, dict)
            for record in [_normalize_openrouter_record(item, source="live")]
            if record and _is_chat_model(record["id"])
        ]
        if fresh:
            with _STORE_LOCK:
                # Read again: a provider can have stored its entry since.
                disk = _read_cache()
                disk[_OPENROUTER_PUBLIC_CACHE] = {"fetched_at": now, "models": fresh}
                _write_cache(disk)
            return [record["id"] for record in fresh]
    except Exception as e:
        _diag("model_fetch.openrouter_public", e)
    return [record["id"] for record in cached if record.get("id")]


def vendor_ids_from_openrouter(provider_name: str, *, force: bool = False) -> list[str]:
    """Bare vendor ids from a cached or public OpenRouter catalog.

    Cache-only on a normal load (no extra network). Settings refresh
    (``force=True``) may hit the public listing when no keyed OR cache
    exists so a Z.AI-only install can still see ``glm-5.3``.
    """
    prefix = _OR_VENDOR_PREFIX.get(provider_name)
    if not prefix:
        return []
    try:
        ids = _openrouter_cached_ids()
        if not ids and force:
            ids = _fetch_openrouter_public_ids()
        out = []
        seen = set()
        for mid in ids:
            raw = str(mid or "").strip()
            if not raw.lower().startswith(prefix):
                continue
            bare = raw[len(prefix):]
            if not bare or not _is_chat_model(bare) or bare in seen:
                continue
            seen.add(bare)
            out.append(bare)
        return out
    except Exception as e:
        _diag("model_fetch.or_vendor_overlay", e, msg=f"provider={provider_name}")
        return []
