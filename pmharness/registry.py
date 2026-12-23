from __future__ import annotations

"""Data-driven driver registry built from pmharness/catalog.json -- the
research artifact listing every open-weights harness candidate with license and
native cost metadata.

Two reach modes:
  - "openrouter" (default): every model through one OpenAI-compatible endpoint
    with one key (OPENROUTER_API_KEY). Best for breadth; study the whole field
    fast. Driver-quality measurement is identical regardless of reach.
  - "native": provider's own endpoint + key. Use for finalists where the cost
    receipt must reflect true native pricing (not OpenRouter markup).

The stub oracle is always available offline with no key.
"""

import json
from pathlib import Path
from typing import Optional

from .drivers.base import Driver
from .drivers.stub import StubDriver
from .drivers.openai_compat import OpenAICompatDriver


_CATALOG_PATH = Path(__file__).resolve().parent / "catalog.json"

OPENROUTER_BASE = "https://openrouter.ai/api/v1"
OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY"


def load_catalog() -> dict:
    with open(_CATALOG_PATH) as f:
        return json.load(f)


def _entry(name: str) -> dict:
    cat = load_catalog()
    for m in cat["models"]:
        if m["name"] == name:
            return m
    raise KeyError(f"unknown model {name!r}; known={[m['name'] for m in cat['models']]}")


def model_names(tier: Optional[str] = None) -> list:
    cat = load_catalog()
    return [m["name"] for m in cat["models"] if tier is None or m["tier"] == tier]


def price(name: str) -> tuple:
    """Native (price_in, price_out) per Mtok for the cost column. Tries the live
    OpenRouter rate first (reflects what the user is actually billed); falls back
    to the eval catalog (exact native rates for benchmarked models); otherwise
    (None, None). For provider:model picker specs like 'anthropic:claude-opus-4-8'
    the live map supplies real published rates when the catalog has no entry."""
    pin, pout, _src = price_with_source(name)
    return (pin, pout)


def price_with_source(name: str) -> tuple:
    """Like price() but also returns how the rate was chosen.

    Source is one of: ``live``, ``live_alias``, ``catalog``, or ``None`` when
    unresolved (caller should apply defaults and label ``default``).
    """
    live = _resolve_live_price(name)
    if live is not None:
        # Distinguish direct slug hits from plan-model alias fallbacks.
        src = "live_alias" if _live_hit_via_alias(name, live) else "live"
        return (live[0], live[1], src)
    try:
        m = _entry(name)
        pin, pout = m.get("price_in"), m.get("price_out")
        if pin is not None and pout is not None:
            return (pin, pout, "catalog")
    except Exception:
        pass
    # Catalog may key the bare model id without provider prefix.
    if ":" in (name or ""):
        bare = name.split(":", 1)[1]
        try:
            m = _entry(bare)
            pin, pout = m.get("price_in"), m.get("price_out")
            if pin is not None and pout is not None:
                return (pin, pout, "catalog")
        except Exception:
            pass
    return (None, None, None)


def resolve_price(name: str, default_in: float = 0.5, default_out: float = 2.0) -> tuple:
    """price() with a numeric fallback, for the cost estimator UI."""
    pin, pout, _src = price_with_source(name)
    if pin is None or pout is None:
        if _is_explicit_openrouter_slug(name):
            return (None, None)
        return (default_in, default_out)
    return (pin, pout)


def resolve_price_with_source(
    name: str, default_in: float = 0.5, default_out: float = 2.0
) -> tuple:
    """resolve_price plus source label (``live`` / ``live_alias`` / ``catalog`` / ``default``).

    Numeric rates always flow through :func:`resolve_price` so the historical
    cost-estimator seam (and one-arg test monkeypatches of it) stay
    authoritative. Provenance is layered on from :func:`price_with_source`
    without choosing an independent price ladder.
    """
    # Call the single-arg form when using stock defaults so monkeypatches of
    # ``resolve_price(name) -> (pin, pout)`` keep working; only pass custom
    # defaults through when the caller overrides them.
    if default_in == 0.5 and default_out == 2.0:
        pin, pout = resolve_price(name)
    else:
        pin, pout = resolve_price(name, default_in, default_out)
    raw_in, raw_out, src = price_with_source(name)
    if raw_in is None or raw_out is None:
        if _is_explicit_openrouter_slug(name):
            return (None, None, "unknown")
        return (pin, pout, "default")
    return (pin, pout, src or "live")


# ---- live OpenRouter context-window map (cached) --------------------------
# OpenRouter's /models endpoint returns each model's real context_length with NO
# auth, and is more current than our hand-maintained catalog (which drifts:
# glm-5.2 was 200K in-catalog but is really 1M; gpt-5.4 was missing but is 1.05M).
# We fetch it once, cache to disk with a TTL, and resolve context_window() from
# the live map first, then the catalog, then a sane floor. Stdlib-only; any
# network/parse failure degrades gracefully to the cache, then the catalog.
import json as _json
import os as _os
import re as _re
import threading as _threading
import time as _time
import urllib.request as _urlreq

_CW_FLOOR = 200000               # sane floor for unknown models (was a flat 96K)
_CW_CACHE_TTL = int(_os.environ.get("PMHARNESS_OR_CACHE_TTL", "86400"))  # 24h
_CW_FETCH_TIMEOUT = 6            # seconds; keep short so offline never stalls
_CW_LOCK = _threading.Lock()
_CW_MEM = None                   # in-process memo: dict[slug] -> ctx (or {})
_CW_MEM_AT = 0.0                 # monotonic time the memo was set


def _cw_cache_path() -> str:
    base = _os.path.join(_os.path.expanduser("~"), ".pmharness")
    try:
        _os.makedirs(base, exist_ok=True)
    except Exception:
        pass
    return _os.path.join(base, "or_models_cache.json")


def _cw_norm(slug: str) -> str:
    """Normalize a model id/slug for fuzzy matching: drop the provider prefix,
    lowercase, and strip every non-alphanumeric (so 'claude-opus-4-8',
    'anthropic/claude-opus-4.8' both collapse to 'claudeopus48')."""
    s = (slug or "").lower()
    if "/" in s:
        s = s.split("/", 1)[1]
    return _re.sub(r"[^a-z0-9]", "", s)


# Leading namespaces that are native engine/adapter identity, never bare
# OpenRouter slugs. Keep in sync with harness.model_identity.ENGINE_LABELS
# plus CLI/adapter lanes that may appear as ``lane/model`` specs.
_NATIVE_SLASH_NAMESPACES = frozenset({
    "agentic",
    "native",
    "claude-code",
    "codex",
    "cursor",
    "cursor-agent",
    "cursor-cli",
    "hermes",
    "antigravity",
    "openai-codex",
    "unknown",
})


def _explicit_openrouter_slug(name: str) -> str:
    """Return a caller-supplied OpenRouter slug, or ``\"\"`` when not explicit.

    Explicit forms:
      - ``openrouter:<slug>`` (including ``openrouter:vendor/model``)
      - bare ``vendor/model`` OpenRouter ids (no provider colon prefix)

    Not explicit (ordinary resolution / defaults apply):
      - ``provider:model`` specs (``anthropic:claude-…``, ``cursor-cli:…``)
      - native slash ids under engine/adapter namespaces (``native/…``,
        ``agentic/…``, ``cursor-cli/…``, …)
    """
    value = str(name or "").strip()
    if not value:
        return ""
    if value.lower().startswith("openrouter:"):
        return value.split(":", 1)[1].strip()
    # Other provider:model specs are never bare OpenRouter slugs.
    if ":" in value:
        return ""
    if "/" not in value:
        return ""
    namespace = value.split("/", 1)[0].strip().lower()
    if namespace in _NATIVE_SLASH_NAMESPACES:
        return ""
    return value


def _cached_openrouter_metadata(name: str) -> dict | None:
    slug = _explicit_openrouter_slug(name)
    if not slug:
        return None
    try:
        from harness.model_fetch import model_metadata
        return model_metadata("openrouter", slug)
    except Exception:
        return None


def _rich_openrouter_context(metadata: dict | None) -> int:
    """Positive context_length from a rich OpenRouter record, else 0."""
    if not isinstance(metadata, dict):
        return 0
    context = metadata.get("context_length")
    if isinstance(context, int) and context > 0:
        return context
    return 0


def _try_refresh_openrouter_rich_metadata(name: str) -> dict | None:
    """Force one OpenRouter catalog refresh when cached metadata is id-only.

    Uses the existing ``fetch_model_records(..., force=True)`` seam when a key
    is present. Never invents a static family window; returns the refreshed
    record or ``None`` when refresh is unavailable / still incomplete.
    Honors ``PMHARNESS_LIVE_MODELS=0`` / ``PMHARNESS_OR_LIVE_WINDOWS=0`` so
    hermetic tests never hit the network.
    """
    if _os.environ.get("PMHARNESS_LIVE_MODELS", "1") == "0":
        return None
    if _os.environ.get("PMHARNESS_OR_LIVE_WINDOWS", "1") == "0":
        return None
    slug = _explicit_openrouter_slug(name)
    if not slug:
        return None
    try:
        from harness import providers as prov
        from harness.model_fetch import fetch_model_records, model_metadata

        provider = prov.get_provider("openrouter")
        if provider is None:
            return None
        key = provider.key() if hasattr(provider, "key") else None
        if not key:
            return None
        fetch_model_records(provider, key, force=True)
        meta = model_metadata("openrouter", slug)
        if _rich_openrouter_context(meta) > 0:
            return meta
        return None
    except Exception:
        return None


# Live OpenRouter PRICE map {slug: (price_in_per_Mtok, price_out_per_Mtok)},
# populated as a side effect of the windows fetch (same /models payload) so the
# cost estimator shows real rates (Opus 4.8 = $5/$25) instead of a placeholder.
_PRICE_MEM: dict = {}


def _fetch_live_windows() -> dict:
    """Fetch {slug: context_length} from OpenRouter (no auth). Also populates the
    module-level live price map from the same payload. Returns {} on any failure;
    caller handles caching + fallback."""
    global _PRICE_MEM
    req = _urlreq.Request(
        "https://openrouter.ai/api/v1/models",
        headers={"User-Agent": "pm-harness"},
    )
    raw = _urlreq.urlopen(req, timeout=_CW_FETCH_TIMEOUT).read()
    data = _json.loads(raw)
    out = {}
    prices = {}
    for m in data.get("data", []):
        mid = m.get("id")
        ctx = m.get("context_length")
        if mid and isinstance(ctx, int) and ctx > 0:
            out[mid] = ctx
        # OpenRouter pricing is per-TOKEN as decimal strings; x1e6 -> per Mtok.
        pr = m.get("pricing") or {}
        try:
            p_in = float(pr.get("prompt"))
            p_out = float(pr.get("completion"))
            if mid and (p_in > 0 or p_out > 0):
                prices[mid] = (p_in * 1.0e6, p_out * 1.0e6)
        except (TypeError, ValueError):
            pass
    if prices:
        _PRICE_MEM = prices
    return out


# Plan / proprietary model ids → OpenRouter slugs for estimate-only pricing.
# Order matters: first live hit wins. These are NOT billed rates for plan
# pilots (Cursor/Codex burn subscription credits); they only keep the $ meter
# honest-ish when the provider never returns usage.cost.
_PLAN_MODEL_OR_ALIASES = {
    "composer-2.5": (
        "anthropic/claude-sonnet-4.5",
        "anthropic/claude-sonnet-4",
        "anthropic/claude-3.7-sonnet",
    ),
    "composer-2.5-fast": (
        "anthropic/claude-sonnet-4.5",
        "anthropic/claude-3.5-sonnet",
    ),
    "composer-1": ("anthropic/claude-3.5-sonnet", "anthropic/claude-3-sonnet"),
    "cursor-grok-4.6-high": ("x-ai/grok-4.6", "x-ai/grok-4.5", "x-ai/grok-4"),
    "cursor-grok-4.6-high-fast": ("x-ai/grok-4.6", "x-ai/grok-4.5", "x-ai/grok-4"),
    "cursor-grok-4.6-medium": ("x-ai/grok-4.6", "x-ai/grok-4-fast", "x-ai/grok-4"),
    "cursor-grok-4.6-low": ("x-ai/grok-4.6", "x-ai/grok-4-fast", "x-ai/grok-4"),
    "cursor-grok-4.5-high": ("x-ai/grok-4.5", "x-ai/grok-4", "x-ai/grok-4-fast", "x-ai/grok-3"),
    "cursor-grok-4.5-high-fast": ("x-ai/grok-4.5", "x-ai/grok-4", "x-ai/grok-4-fast"),
    "cursor-grok-4.5-medium": ("x-ai/grok-4-fast", "x-ai/grok-4.5", "x-ai/grok-4", "x-ai/grok-3"),
    "cursor-grok-4.5-low": ("x-ai/grok-4-fast", "x-ai/grok-3-mini"),
    "claude-opus-4-8-thinking-high": (
        "anthropic/claude-opus-4.8",
        "anthropic/claude-opus-4",
        "anthropic/claude-opus-4.1",
    ),
    "claude-opus-4-8-high": (
        "anthropic/claude-opus-4.8",
        "anthropic/claude-opus-4",
    ),
    "claude-4.5-sonnet-thinking": (
        "anthropic/claude-sonnet-4.5",
        "anthropic/claude-sonnet-4",
    ),
    "claude-4.5-sonnet": (
        "anthropic/claude-sonnet-4.5",
        "anthropic/claude-sonnet-4",
    ),
    # Cursor's Fable family is plan-billed and has no public cash receipt.
    # Use the nearest public frontier-equivalent Sonnet list price only for
    # counterfactual/value estimates (never as a claim about subscription spend).
    "claude-fable-5": (
        "anthropic/claude-sonnet-4.5",
        "anthropic/claude-sonnet-4",
    ),
    "claude-fable-5-thinking-low": (
        "anthropic/claude-sonnet-4.5",
        "anthropic/claude-sonnet-4",
    ),
    "sonnet-4": ("anthropic/claude-sonnet-4", "anthropic/claude-sonnet-4.5"),
    "sonnet-4-thinking": ("anthropic/claude-sonnet-4", "anthropic/claude-sonnet-4.5"),
    "gpt-5.5-high": ("openai/gpt-5.5", "openai/gpt-5"),
    "gpt-5.6-sol-medium": ("openai/gpt-5.6-sol", "openai/gpt-5"),
    "gpt-5.4-high": ("openai/gpt-5.4", "openai/gpt-5"),
    "gpt-5": ("openai/gpt-5",),
    "gpt-5.3-codex": ("openai/gpt-5", "openai/o3"),
    "gpt-5.3-codex-spark": ("openai/gpt-5-mini", "openai/gpt-5"),
}


def _plan_alias_candidates(model: str) -> list:
    """Ordered OpenRouter slug candidates for a bare plan-model id."""
    out = []
    aliases = _PLAN_MODEL_OR_ALIASES.get(model) or ()
    out.extend(aliases)
    # Heuristic prefixing when the bare id looks like a public model family.
    low = (model or "").lower()
    if low.startswith("claude") or low.startswith("sonnet") or low.startswith("opus"):
        out.append(f"anthropic/{model}")
    elif low.startswith("gpt-") or low.startswith("o1") or low.startswith("o3") or low.startswith("o4"):
        out.append(f"openai/{model}")
    elif "grok" in low:
        out.append(f"x-ai/{model}")
        # Strip cursor- prefix variants.
        if low.startswith("cursor-"):
            out.append(f"x-ai/{model[len('cursor-'):]}")
    return out


def _live_price_candidates(name: str) -> list:
    """Ordered OpenRouter slug candidates for a driver/picker spec."""
    candidates = []
    try:
        ent = _entry(name)
        if ent.get("openrouter"):
            candidates.append(ent["openrouter"])
    except Exception:
        pass
    provider = ""
    model = name
    if ":" in (name or ""):
        provider, model = name.split(":", 1)
        candidates.append(model)
        try:
            ent = _entry(model)
            if ent.get("openrouter"):
                candidates.append(ent["openrouter"])
        except Exception:
            pass
        prov = (provider or "").strip().lower()
        if prov in ("openai", "openai-codex"):
            candidates.append(f"openai/{model}")
        elif prov == "anthropic":
            candidates.append(f"anthropic/{model}")
        elif prov in ("xai", "xai-oauth"):
            candidates.append(f"x-ai/{model}")
        elif prov == "google":
            candidates.append(f"google/{model}")
        elif prov in ("cursor-cli", "cursor-agent"):
            candidates.extend(_plan_alias_candidates(model))
        # Codex / OAuth plan models also benefit from family aliases.
        if prov in ("openai-codex", "nous", "xai-oauth"):
            candidates.extend(_plan_alias_candidates(model))
    else:
        candidates.extend(_plan_alias_candidates(name))
    candidates.append(name)
    # Dedupe preserving order.
    seen = set()
    ordered = []
    for c in candidates:
        if not c or c in seen:
            continue
        seen.add(c)
        ordered.append(c)
    return ordered


def _resolve_live_price(name: str):
    """Best live OpenRouter (price_in, price_out) per Mtok for `name`, mirroring
    _resolve_live_window's slug matching. Returns None if no live match."""
    _live_windows()  # ensure the fetch ran (populates _PRICE_MEM as a side effect)
    live = _PRICE_MEM
    if not live:
        metadata = _cached_openrouter_metadata(name)
        pricing = (metadata or {}).get("pricing") or {}
        if _explicit_openrouter_slug(name) and "prompt" in pricing and "completion" in pricing:
            return (float(pricing["prompt"]), float(pricing["completion"]))
        return None
    candidates = _live_price_candidates(name)
    for c in candidates:
        if c in live:
            return live[c]
    if _explicit_openrouter_slug(name):
        metadata = _cached_openrouter_metadata(name)
        pricing = (metadata or {}).get("pricing") or {}
        if "prompt" in pricing and "completion" in pricing:
            return (float(pricing["prompt"]), float(pricing["completion"]))
        return None
    # Fuzzy normalized match, shortest slug wins (base model over -fast/-image).
    targets = {_cw_norm(c) for c in candidates if c}
    best = None
    best_len = 10 ** 9
    for slug, pair in live.items():
        if _cw_norm(slug) in targets and len(slug) < best_len:
            best = pair
            best_len = len(slug)
    return best


def _live_hit_via_alias(name: str, pair: tuple) -> bool:
    """True when the live hit came from a plan alias, not a direct slug."""
    live = _PRICE_MEM
    if not live or pair is None:
        return False
    # Direct candidates (no plan-alias list): catalog openrouter, bare model,
    # provider/model prefix, full name.
    direct = []
    try:
        ent = _entry(name)
        if ent.get("openrouter"):
            direct.append(ent["openrouter"])
    except Exception:
        pass
    if ":" in (name or ""):
        provider, model = name.split(":", 1)
        direct.append(model)
        prov = provider.strip().lower()
        if prov in ("openai", "openai-codex"):
            direct.append(f"openai/{model}")
        elif prov == "anthropic":
            direct.append(f"anthropic/{model}")
        elif prov in ("xai", "xai-oauth"):
            direct.append(f"x-ai/{model}")
    direct.append(name)
    for c in direct:
        if c in live and live[c] == pair:
            return False
    # If pair matches only via alias / heuristic → alias.
    return True


def _restore_prices_from_disk(disk: dict) -> None:
    """Restore the live price map from a disk-cached payload (so cost estimates
    work without a fresh network fetch). Tolerates an old cache with no prices."""
    global _PRICE_MEM
    try:
        cached = disk.get("prices")
        if isinstance(cached, dict) and cached and not _PRICE_MEM:
            _PRICE_MEM = {k: (float(v[0]), float(v[1])) for k, v in cached.items()
                          if isinstance(v, (list, tuple)) and len(v) == 2}
    except Exception:
        pass


def _live_windows() -> dict:
    """The live OpenRouter window map, memoized in-process and cached on disk
    with a TTL. Never raises; never blocks more than once per process. Set
    PMHARNESS_OR_LIVE_WINDOWS=0 to disable the live source entirely (tests)."""
    global _CW_MEM, _CW_MEM_AT
    if _os.environ.get("PMHARNESS_OR_LIVE_WINDOWS", "1") == "0":
        return {}
    # In-process memo: attempt the network at most once per process.
    if _CW_MEM is not None:
        return _CW_MEM
    with _CW_LOCK:
        if _CW_MEM is not None:
            return _CW_MEM
        path = _cw_cache_path()
        disk = None
        try:
            with open(path) as f:
                disk = _json.load(f)
        except Exception:
            disk = None
        # Fresh disk cache -> use it, no network.
        if isinstance(disk, dict):
            fetched_at = disk.get("fetched_at", 0)
            windows = disk.get("windows")
            if isinstance(windows, dict) and (_time.time() - fetched_at) < _CW_CACHE_TTL:
                _CW_MEM = {k: int(v) for k, v in windows.items()}
                _restore_prices_from_disk(disk)
                _CW_MEM_AT = _time.monotonic()
                return _CW_MEM
        # Stale or missing -> try one fetch; on failure fall back to stale disk.
        try:
            fresh = _fetch_live_windows()
            if fresh:
                try:
                    with open(path, "w", encoding="utf-8", newline="\n") as f:
                        _json.dump({"fetched_at": _time.time(), "windows": fresh,
                                    "prices": _PRICE_MEM}, f)
                except Exception:
                    pass
                _CW_MEM = fresh
                _CW_MEM_AT = _time.monotonic()
                return _CW_MEM
        except Exception:
            pass
        # Network failed -> use stale disk cache if present, else empty.
        if isinstance(disk, dict) and isinstance(disk.get("windows"), dict):
            _CW_MEM = {k: int(v) for k, v in disk["windows"].items()}
            _restore_prices_from_disk(disk)
        else:
            _CW_MEM = {}
        _CW_MEM_AT = _time.monotonic()
        return _CW_MEM


def _resolve_live_window(name: str) -> int:
    """Best live OpenRouter window for `name` (a catalog name, a 'provider:model'
    spec, a bare slug, or a native model id). 0 if no live match."""
    live = _live_windows()
    if not live:
        metadata = _cached_openrouter_metadata(name)
        context = (metadata or {}).get("context_length")
        if _explicit_openrouter_slug(name) and isinstance(context, int) and context > 0:
            return context
        return 0
    # Build candidate slugs to try as EXACT keys first.
    candidates = []
    # 1. catalog entry's openrouter slug
    try:
        ent = _entry(name)
        if ent.get("openrouter"):
            candidates.append(ent["openrouter"])
    except Exception:
        pass
    # 2. provider:model spec -> strip the provider prefix
    if ":" in name:
        candidates.append(name.split(":", 1)[1])
    # 3. the raw name itself (may already be a slug)
    candidates.append(name)
    for c in candidates:
        if c in live:
            return int(live[c])
    if _explicit_openrouter_slug(name):
        metadata = _cached_openrouter_metadata(name)
        context = (metadata or {}).get("context_length")
        if isinstance(context, int) and context > 0:
            return context
        return 0
    # Fuzzy: normalized-equality, preferring the shortest matching id so a base
    # model wins over '-fast' / '-image' / '-codex' variants.
    targets = {_cw_norm(c) for c in candidates if c}
    best = 0
    best_len = 10 ** 9
    for slug, ctx in live.items():
        if _cw_norm(slug) in targets and len(slug) < best_len:
            best = int(ctx)
            best_len = len(slug)
    return best


# ---- static offline fallback windows ----------------------------------------
# When the live OpenRouter map is unavailable (offline, slow network, fresh
# packaged app with an empty cache) AND the spec is a provider-prefixed picker
# entry like "anthropic:claude-opus-4-8" (which is NOT a catalog model name),
# resolution used to collapse to the flat floor -- so a 1M-window Opus showed as
# 200K. This static table is keyed by NORMALIZED slug (see _cw_norm) and gives
# well-known frontier families their real windows with zero network dependency.
# Matching is longest-prefix on the normalized slug, so "claudeopus48" matches
# the "claudeopus" family entry. Live map and catalog still win when present.
_STATIC_WINDOWS = {
    # Anthropic Claude: Opus/Sonnet 4.x carry 1M; Haiku 200K.
    "claudeopus45": 200000,
    "claudeopus": 1000000,
    "claudesonnet": 1000000,
    "claudehaiku": 200000,
    "claude3opus": 200000,
    "claude3sonnet": 200000,
    "claude3haiku": 200000,
    # OpenAI GPT-5 family: 1M+ windows; mini/nano 400K.
    "gpt55": 400000,
    "gpt54mini": 400000,
    "gpt54nano": 400000,
    "gpt54": 1050000,
    "gpt5mini": 400000,
    "gpt5nano": 400000,
    "gpt5": 400000,
    # Google Gemini: 1M-2M windows.
    "gemini35flash": 1000000,
    "gemini31pro": 1000000,
    "gemini31flash": 1000000,
    "gemini25pro": 1000000,
    "gemini25flash": 1000000,
    "gemini": 1000000,
    # Open-weights frontier families.
    # GLM-5.3 / 5.2 are 1M input (128k is max *output*, not the window).
    # Longest-prefix match: glm53/glm52 beat the legacy "glm" 128k family.
    "glm53": 1000000,
    "glm52": 1000000,
    "glm51": 200000,
    "glm47": 128000,
    "glm": 128000,
    "qwen38max": 1000000,
    "qwen3coder": 262144,
    "qwen": 262144,
    "kimik2": 256000,
    "kimik3": 1048576,
    "kimi": 200000,
    "minimaxm2": 1000000,
    "minimax": 1000000,
    # DeepSeek V4 / V4.1 Flash are 1M input (128k is V3-and-older, and was
    # also confused with max output). Longest-prefix: deepseekflash /
    # deepseekv4 beat the leftover "deepseek" 128k family. Go's live id is
    # deepseek-flash — no 'v4' token — so it needs its own key.
    "deepseekflash": 1000000,
    "deepseekv4": 1000000,
    "deepseek": 128000,
}


def _static_window(name: str) -> int:
    """Best static-table window for `name` (a catalog name, a 'provider:model'
    spec, a bare slug, or a native model id). 0 if no family match. Uses
    longest-prefix match on the normalized slug so 'claudeopus48' resolves via
    the 'claudeopus' family entry."""
    candidates = []
    if ":" in name:
        candidates.append(name.split(":", 1)[1])
    if "/" in name:
        candidates.append(name.split("/", 1)[1])
    candidates.append(name)
    best = 0
    best_keylen = 0
    for c in candidates:
        norm = _cw_norm(c)
        if not norm:
            continue
        for key, win in _STATIC_WINDOWS.items():
            if norm.startswith(key) and len(key) > best_keylen:
                best = win
                best_keylen = len(key)
    return best


def _is_explicit_openrouter_slug(name: str) -> bool:
    """Identify a caller-supplied OpenRouter slug, without family heuristics."""
    return bool(_explicit_openrouter_slug(name))


def metadata_source(name: str) -> str:
    """Return metadata provenance: live, stale-live, catalog, or unknown.

    Id-only OpenRouter cache rows (slug present, no ``context_length``) are
    treated as ``unknown`` — they must not claim stale-live richness or unlock
    an unsafe static family fallback.
    """
    try:
        if _resolve_live_window(name) > 0:
            return "live"
    except Exception:
        pass
    if _is_explicit_openrouter_slug(name):
        try:
            meta = _cached_openrouter_metadata(name)
            if _rich_openrouter_context(meta) > 0:
                return "stale-live"
        except Exception:
            pass
        return "unknown"
    try:
        if _entry(name).get("context_window"):
            return "catalog"
    except Exception:
        pass
    return "unknown"


def apply_context_window(name: str, *, default: int = _CW_FLOOR) -> int:
    """Resolve the active driver's context budget; fail closed for explicit OpenRouter slugs.

    When cached OpenRouter metadata is missing or id-only, attempt one rich
    catalog refresh via the existing model-fetch seam before failing closed.
    Never substitutes a generic static family window (e.g. 128K) for an
    explicit OpenRouter slug.
    """
    if _is_explicit_openrouter_slug(name) and metadata_source(name) == "unknown":
        _try_refresh_openrouter_rich_metadata(name)
        if metadata_source(name) == "unknown":
            raise ValueError(f"OpenRouter metadata unavailable for {name!r}")
    window = context_window(name, default=default)
    if _is_explicit_openrouter_slug(name) and window <= 0:
        _try_refresh_openrouter_rich_metadata(name)
        window = context_window(name, default=default)
        if window <= 0:
            raise ValueError(f"OpenRouter context window unavailable for {name!r}")
    return window


def _published_window(name: str) -> int:
    """The window the spec's own provider publishes (cached list or models.dev).

    A provider can serve a model that OpenRouter does not have, or serve it with
    another window (the ChatGPT plan), so a match in the OpenRouter map is a
    second choice. 0 when the spec has no provider or nothing is published."""
    provider, sep, model = (name or "").partition(":")
    if not sep or "/" in provider:
        return 0
    try:
        from harness.model_fetch import published_window
        return published_window(provider, model)
    except Exception:
        return 0


def context_window(name: str, default: int = _CW_FLOOR) -> int:
    """The model's real input context window (tokens). Resolves in order:
    the provider's own published window (cached) -> live OpenRouter /models map
    (cached) -> catalog `context_window` -> static offline fallback table ->
    `default` (a 200K floor). Lets the harness use each model's true capacity
    (opus 1M, gpt-5.4 1.05M, glm-5.2 1M) instead of a stale catalog value or a
    flat 96K -- even offline. Never raises."""
    published = _published_window(name)
    if published > 0:
        return published
    try:
        live = _resolve_live_window(name)
        if live > 0:
            return live
    except Exception:
        pass
    try:
        m = _entry(name)
        w = m.get("context_window")
        if w:
            return int(w)
    except Exception:
        pass
    if _is_explicit_openrouter_slug(name):
        # A new OpenRouter slug is not allowed to inherit a misleading static
        # family value or generic floor while its live metadata is unavailable.
        return 0
    try:
        static = _static_window(name)
        if static > 0:
            return static
    except Exception:
        pass
    return default


def build(name: str, *, reach: str = "openrouter") -> Driver:
    """Construct a Driver for a catalog model.

    reach='openrouter' routes through OpenRouter (one key for the whole field).
    reach='native' uses the provider's own endpoint where defined.
    """
    import os as _os
    _raw_mt = _os.environ.get("HARNESS_MAX_TOKENS", "").strip()
    try:
        _mt = max(0, int(_raw_mt)) if _raw_mt else 0
    except (TypeError, ValueError):
        _mt = 0
    _required_mt = _mt or 32000
    if name == "stub-oracle":
        return StubDriver()
    if name == "stub-oracle-mt":
        from .drivers.stub_multiturn import StubMultiTurnDriver
        return StubMultiTurnDriver()
    if name == "stub-oracle-v2":
        from .drivers.stub_v2 import StubV2Driver
        return StubV2Driver()

    cat = load_catalog()
    moa_presets = cat.get("moa_presets", {})
    if name in moa_presets or name.startswith("moa-"):
        preset = moa_presets.get(name, moa_presets.get("moa-planner"))
        if not preset:
            raise KeyError(f"MoA preset {name} not found and no default planner preset available")
        from .drivers.moa import MoADriver
        return MoADriver(
            name=name,
            proposers=preset["proposers"],
            aggregator=preset["aggregator"],
            reach=reach,
            builder=build,
        )

    m = _entry(name)

    if reach == "native":
        nat = m.get("native")
        if not nat:
            raise ValueError(
                f"{name} has no native endpoint defined; use reach='openrouter'"
            )
        if nat.get("driver") == "anthropic":
            from .drivers.anthropic import AnthropicDriver
            return AnthropicDriver(
                name=name, model=nat["model"],
                base_url=nat["base_url"], api_key_env=nat["api_key_env"],
                max_tokens=_required_mt,
            )
        if nat.get("driver") == "gemini":
            from .drivers.gemini import GeminiDriver
            return GeminiDriver(
                name=name, model=nat["model"],
                base_url=nat["base_url"], api_key_env=nat["api_key_env"],
                max_tokens=_mt,
            )
        return OpenAICompatDriver(
            name=name, model=nat["model"], base_url=nat["base_url"],
            api_key_env=nat["api_key_env"], max_tokens=_mt,
        )

    if reach == "openrouter":
        slug = m.get("openrouter")
        if not slug:
            raise ValueError(f"{name} has no OpenRouter slug")
        return OpenAICompatDriver(
            name=name, model=slug, base_url=OPENROUTER_BASE,
            api_key_env=OPENROUTER_KEY_ENV, max_tokens=_mt,
            extra_headers={
                "HTTP-Referer": "https://github.com/professorpalmer/marionette",
                "X-Title": "pm-harness driver eval",
            },
        )

    raise ValueError(f"unknown reach {reach!r}; use 'openrouter' or 'native'")


# Convenience: all driver names (incl. the offline oracle).
def all_driver_names() -> list:
    return ["stub-oracle"] + model_names()


