"""Multi-credential pools for Marionette (Hermes-style, standalone).

Same-provider rotation when a key hits rate limit / plan quota / billing.
OAuth and API-key entries share one pool per provider. Design lifted from
Hermes ``agent/credential_pool.py``; Marionette-owned storage under
``~/.pmharness/state/auth_pool.json`` (or ``HARNESS_STATE_DIR``).
"""

from __future__ import annotations

import os
import random
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from pmharness.drivers.error_classifier import is_quota_message, quota_reset_seconds

from . import private_files
from .config import default_state_dir
from .diag import note as _diag

AUTH_TYPE_OAUTH = "oauth"
AUTH_TYPE_API_KEY = "api_key"

STATUS_OK = "ok"
STATUS_EXHAUSTED = "exhausted"
STATUS_DEAD = "dead"

STRATEGY_FILL_FIRST = "fill_first"
STRATEGY_ROUND_ROBIN = "round_robin"
STRATEGY_LEAST_USED = "least_used"
STRATEGY_RANDOM = "random"
SUPPORTED_STRATEGIES = frozenset({
    STRATEGY_FILL_FIRST,
    STRATEGY_ROUND_ROBIN,
    STRATEGY_LEAST_USED,
    STRATEGY_RANDOM,
})

EXHAUSTED_TTL_401 = 5 * 60
EXHAUSTED_TTL_429 = 60 * 60
EXHAUSTED_TTL_DEFAULT = 60 * 60

# A plain 429 is often a limit on one model, not on the key. The key then
# cools only for that model: Retry-After when given, else this default.
MODEL_COOLDOWN_429 = 60
MODEL_COOLDOWNS = "model_cooldowns"

# Providers that can hold OAuth (browser / device-code) entries.
OAUTH_CAPABLE = frozenset({
    "anthropic",
    "openai-codex",
    "nous",
    "xai-oauth",
    "qwen-oauth",
    "minimax-oauth",
})

# API-key (and Cursor plan-key) pools.
API_KEY_PROVIDERS = frozenset({
    "openrouter",
    "openai",
    "anthropic",
    "cursor",
    "xai",
    "google",
    "groq",
    "deepseek",
    "mistral",
    "opencode-go",
    "opencode-zen",
})


_lock = threading.RLock()
_pools: Dict[str, "CredentialPool"] = {}
# Entry ids this process removed, so a merge with the disk copy does not
# bring them back. The pool file has them too, for the other processes.
_removed_ids: set = set()
# True while a change is only in the memory, because the last save failed.
_save_failed = False
_rr_index: Dict[str, int] = {}
_strategies: Dict[str, str] = {}


def _pool_path() -> str:
    state_dir = os.environ.get("HARNESS_STATE_DIR", "").strip()
    if state_dir:
        return os.path.join(state_dir, "auth_pool.json")
    return os.path.join(default_state_dir(), "auth_pool.json")


@dataclass
class PooledCredential:
    provider: str
    id: str
    label: str
    auth_type: str
    source: str
    access_token: str
    refresh_token: Optional[str] = None
    priority: int = 0
    last_status: Optional[str] = STATUS_OK
    last_status_at: Optional[float] = None
    last_error_code: Optional[int] = None
    last_error_message: Optional[str] = None
    expires_at_ms: Optional[int] = None
    request_count: int = 0
    base_url: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def runtime_token(self) -> str:
        return (self.access_token or "").strip()

    def to_public_dict(self) -> Dict[str, Any]:
        tok = self.runtime_token
        masked = ""
        if tok:
            masked = (tok[:4] + "…" + tok[-4:]) if len(tok) > 10 else "****"
        return {
            "id": self.id,
            "label": self.label,
            "auth_type": self.auth_type,
            "source": self.source,
            "priority": self.priority,
            "last_status": self.last_status or STATUS_OK,
            "last_error_code": self.last_error_code,
            "last_error_message": (self.last_error_message or "")[:200] or None,
            "request_count": self.request_count,
            "masked": masked,
            "has_refresh": bool(self.refresh_token),
        }

    def to_store_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["last_error_message"] = self._message_for_disk()
        return d

    def _message_for_disk(self) -> Optional[str]:
        """The failure text, without the provider's words when sessions are encrypted.

        A provider can repeat the text of the user in a refusal, and the pool
        does not know which session sent the request. The stated reset stays,
        because the cooldown is read from this text.
        """
        message = self.last_error_message
        if not message or message in (SIGN_IN_AGAIN, SIGN_IN_EXPIRED):
            return message
        from .seal import read_config
        if not read_config().get("key_id"):
            return message
        stated = quota_reset_seconds(message, now=self.last_status_at)
        return REFUSED + (f" Resets in {int(stated)}s" if stated is not None else "")

    @classmethod
    def from_store_dict(cls, provider: str, payload: Dict[str, Any]) -> "PooledCredential":
        token = str(payload.get("access_token") or "")
        auth_type = str(payload.get("auth_type") or AUTH_TYPE_API_KEY)
        # Older builds stored a Claude sign-in token as an api_key entry.
        if auth_type == AUTH_TYPE_API_KEY:
            auth_type = _auth_type_for(provider, token.strip())
        return cls(
            provider=provider,
            id=str(payload.get("id") or uuid.uuid4().hex[:8]),
            label=str(payload.get("label") or provider),
            auth_type=auth_type,
            source=str(payload.get("source") or "manual"),
            access_token=token,
            refresh_token=payload.get("refresh_token"),
            priority=int(payload.get("priority") or 0),
            last_status=payload.get("last_status") or STATUS_OK,
            last_status_at=payload.get("last_status_at"),
            last_error_code=payload.get("last_error_code"),
            last_error_message=payload.get("last_error_message"),
            expires_at_ms=payload.get("expires_at_ms"),
            request_count=int(payload.get("request_count") or 0),
            base_url=payload.get("base_url"),
            extra=dict(payload.get("extra") or {}),
        )


def lifetime_seconds(expires_in: Any) -> Optional[int]:
    """Seconds of an ``expires_in`` field, or None for an odd value.

    Never raises: the server already spent the code or the refresh token, so
    an error here would lose the new sign-in.
    """
    try:
        seconds = int(expires_in)
    except (TypeError, ValueError, OverflowError):
        return None
    return seconds if seconds > 0 else None


def _is_subscription_token(provider: str, token: str) -> bool:
    """True for a plan sign-in token (Claude Max OAuth) stored as a plain key."""
    if provider != "anthropic":
        return False
    from .oauth_anthropic import is_anthropic_oauth_token
    return is_anthropic_oauth_token(token)


def _auth_type_for(provider: str, token: str) -> str:
    return AUTH_TYPE_OAUTH if _is_subscription_token(provider, token) else AUTH_TYPE_API_KEY


def _exhausted_ttl(error_code: Optional[int], message: Optional[str] = None,
                   marked_at: Optional[float] = None) -> float:
    if error_code == 401:
        return EXHAUSTED_TTL_401
    # A quota that names its reset clears then, not after a fixed hour.
    # A reset clock time counts from the moment the key was marked.
    stated = quota_reset_seconds(message, now=marked_at)
    if stated is not None:
        return stated
    if error_code == 429:
        return EXHAUSTED_TTL_429
    return EXHAUSTED_TTL_DEFAULT


def _short_message(message: str, now: float) -> str:
    """The first part of a failure text. A reset that the cut would lose goes first."""
    short = message[:500]
    stated = quota_reset_seconds(message, now=now)
    if stated is not None and quota_reset_seconds(short, now=now) != stated:
        return f"Resets in {int(stated)}s. {short}"
    # A cut inside a word can make a reset: "resets in 5 m|onths".
    while stated is None and quota_reset_seconds(short, now=now) is not None:
        short = short.rsplit(None, 1)[0]
    return short


def _model_cooling(entry: PooledCredential, model: Optional[str], now: float) -> bool:
    if not model:
        return False
    until = (entry.extra.get(MODEL_COOLDOWNS) or {}).get(model)
    try:
        return float(until) > now
    except (TypeError, ValueError):
        return False


def is_plan_limit_message(message: str) -> bool:
    return is_quota_message(message)


def waiting_limit(entry: PooledCredential, model: Optional[str] = None) -> Optional[tuple]:
    """(failure text, time it came) of a key that waits for a limit now, or None.

    A key that only rests for ``model`` has no stored text, so the text is made
    from the end of its rest.
    """
    now = time.time()
    text = entry.last_error_message or ""
    if entry.last_status == STATUS_EXHAUSTED and (
        entry.last_error_code in (402, 429) or is_plan_limit_message(text)
    ):
        since = float(entry.last_status_at or 0)
        ttl = _exhausted_ttl(entry.last_error_code, entry.last_error_message, since or None)
        if since and now - since < ttl:
            return text, since
    if entry.last_status != STATUS_DEAD and _model_cooling(entry, model, now):
        left = float(entry.extra[MODEL_COOLDOWNS][model]) - now
        return f"HTTP 429: too many requests, retry after {max(1, round(left))} seconds", now
    return None


def _fixed_order_pick(healthy: List[PooledCredential], strategy: str) -> Optional[PooledCredential]:
    """The entry the next request takes, or None when the strategy has no fixed order.

    ``select`` and the Settings list use this one function, so the entry that
    Settings marks as first is the entry that the pilot takes.
    """
    if not healthy or strategy in (STRATEGY_ROUND_ROBIN, STRATEGY_RANDOM):
        return None
    if strategy == STRATEGY_LEAST_USED:
        return min(healthy, key=lambda e: (e.request_count, e.priority))
    return min(healthy, key=lambda e: e.priority)


class CredentialPool:
    def __init__(self, provider: str, entries: Optional[List[PooledCredential]] = None):
        self.provider = provider
        self._entries: List[PooledCredential] = list(entries or [])

    def entries(self) -> List[PooledCredential]:
        return list(self._entries)

    def add_entry(self, entry: PooledCredential) -> PooledCredential:
        if not entry.id:
            entry.id = uuid.uuid4().hex[:8]
        if entry.priority <= 0 and self._entries:
            entry.priority = max(e.priority for e in self._entries) + 1
        self._entries.append(entry)
        _persist_all()
        return entry

    def remove_entry(self, entry_id: str) -> bool:
        before = len(self._entries)
        self._entries = [e for e in self._entries if e.id != entry_id]
        if len(self._entries) != before:
            _removed_ids.add(entry_id)
            _persist_all()
            return True
        return False

    def _healthy(self, entry: PooledCredential, now: float) -> bool:
        status = entry.last_status or STATUS_OK
        if status == STATUS_DEAD:
            return False
        if status != STATUS_EXHAUSTED:
            return True
        # Cooldown elapsed?
        started = float(entry.last_status_at or 0)
        ttl = _exhausted_ttl(entry.last_error_code, entry.last_error_message, started or None)
        if started and (now - started) >= ttl:
            entry.last_status = STATUS_OK
            entry.last_error_code = None
            entry.last_error_message = None
            return True
        return False

    def select(self, model: Optional[str] = None, *, take: bool = True) -> Optional[PooledCredential]:
        """The entry for the next request. ``take=False`` only looks: it counts no use."""
        with _lock:
            now = time.time()
            healthy = [
                e for e in self._entries
                if e.runtime_token and self._healthy(e, now)
                and not _model_cooling(e, model, now)
            ]
            if not healthy:
                return None
            strategy = _strategies.get(self.provider, STRATEGY_FILL_FIRST)
            if strategy == STRATEGY_ROUND_ROBIN:
                idx = _rr_index.get(self.provider, 0) % len(healthy)
                if take:
                    _rr_index[self.provider] = idx + 1
                chosen = healthy[idx]
            elif strategy == STRATEGY_RANDOM:
                chosen = random.choice(healthy)
            else:
                chosen = _fixed_order_pick(healthy, strategy)
            if take:
                chosen.request_count += 1
            return chosen

    def mark_exhausted_and_rotate(
        self,
        entry_id: str,
        *,
        error_code: Optional[int] = None,
        message: str = "",
        immediate: bool = False,
        model: Optional[str] = None,
    ) -> Optional[PooledCredential]:
        """Mark ``entry_id`` exhausted and return the next credential for ``model``."""
        with _lock:
            now = time.time()
            for e in self._entries:
                if e.id == entry_id and e.last_status != STATUS_DEAD:
                    e.last_status = STATUS_EXHAUSTED
                    e.last_status_at = now
                    e.last_error_code = error_code
                    e.last_error_message = _short_message(message or "", now)
                    break
            _persist_all()
            return self.select(model, take=False)

    def mark_model_cooldown_and_rotate(
        self,
        entry_id: str,
        model: str,
        *,
        seconds: float,
    ) -> Optional[PooledCredential]:
        """Cool ``entry_id`` for ``model`` only and return the next entry for it."""
        with _lock:
            now = time.time()
            until = now + seconds
            for e in self._entries:
                if e.id == entry_id:
                    cooling = {
                        m: u for m, u in (e.extra.get(MODEL_COOLDOWNS) or {}).items()
                        if _model_cooling(e, m, now)
                    }
                    cooling[model] = max(until, float(cooling.get(model) or 0))
                    e.extra = {**e.extra, MODEL_COOLDOWNS: cooling}
                    break
            _persist_all()
            return self.select(model, take=False)

    def reset_cooldowns(self) -> None:
        with _lock:
            for e in self._entries:
                if e.last_status == STATUS_EXHAUSTED:
                    e.last_status = STATUS_OK
                    e.last_error_code = None
                    e.last_error_message = None
                    e.last_status_at = None
            _persist_all()


def _load_store() -> Dict[str, Any]:
    """The saved pools. A part of the file with a wrong type counts as absent."""
    return {"version": 1, **merge_stores({}, private_files.read(_pool_path(), merge_stores))}


def merge_stores(sealed: Dict[str, Any], plain: Dict[str, Any]) -> Dict[str, Any]:
    """A plain store that was saved after the sealed one: its entries win, by id."""
    def part(store: Dict[str, Any], key: str, kind: type) -> Any:
        value = store.get(key)
        return value if isinstance(value, kind) else kind()

    # An id is never used again, so a removal in one of the two is final.
    removed = {i for s in (sealed, plain) for i in part(s, "removed", list) if isinstance(i, str)}
    pools: Dict[str, Any] = {}
    for store in (sealed, plain):
        for provider, entries in part(store, "pools", dict).items():
            if isinstance(entries, list):
                rows = pools.setdefault(provider, {})
                rows.update({str(e.get("id") or e.get("access_token")): e for e in entries
                             if isinstance(e, dict) and str(e.get("id")) not in removed})
    return {
        **sealed, **plain,
        "pools": {provider: list(rows.values()) for provider, rows in pools.items()},
        "strategies": {**part(sealed, "strategies", dict), **part(plain, "strategies", dict)},
        "removed": sorted(removed),
    }


def reload_after_unlock() -> None:
    """The store opened: the pools of this process came from an empty view of it."""
    with _lock:
        _pools.clear()
        _rr_index.clear()
        _strategies.clear()


def _take_newer_token(entry: PooledCredential, stored: Dict[str, Any]) -> bool:
    """Take the token of the disk copy when another process renewed it later.

    The server takes a refresh token one time, so the older copy in this
    process is of no use, also when the newer token is expired by now.
    """
    token = str(stored.get("access_token") or "").strip()
    expires = stored.get("expires_at_ms")
    mine = entry.expires_at_ms if isinstance(entry.expires_at_ms, int) else 0
    if not token or token == entry.access_token or not isinstance(expires, int) or expires <= mine:
        return False
    old = entry.access_token
    entry.access_token = token
    entry.refresh_token = stored.get("refresh_token") or entry.refresh_token
    entry.expires_at_ms = expires
    entry.last_status = stored.get("last_status") or STATUS_OK
    entry.last_status_at = stored.get("last_status_at")
    entry.last_error_code = stored.get("last_error_code")
    entry.last_error_message = stored.get("last_error_message")
    _replace_mirrored_token(entry.provider, old, token)
    if entry.last_status == STATUS_DEAD:
        _drop_dead_copies(entry)
    return True


def _merge_disk_entries(pool: CredentialPool, stored: List[Any]) -> None:
    """Take what another process saved: new entries, newer tokens and removals."""
    pool._entries = [e for e in pool._entries if e.id not in _removed_ids]
    known = {e.id: e for e in pool.entries()}
    for raw in stored:
        if not isinstance(raw, dict):
            continue
        entry_id = str(raw.get("id") or "")
        if entry_id in known:
            _take_newer_token(known[entry_id], raw)
            continue
        if not entry_id or entry_id in _removed_ids:
            continue
        known[entry_id] = PooledCredential.from_store_dict(pool.provider, raw)
        pool._entries.append(known[entry_id])


def _persist_all(strategy_for: str = "") -> None:
    """Write every pool. Each process writes the whole file, so pools this
    process did not load and entries another process added are kept. So is each
    saved strategy, except the one of ``strategy_for``, which this call sets."""
    global _save_failed
    try:
        disk = _load_store()
        removed = disk.get("removed")
        if isinstance(removed, list):
            _removed_ids.update(i for i in removed if isinstance(i, str))
        pools = {
            prov: list(entries)
            for prov, entries in (disk.get("pools") or {}).items()
            if isinstance(entries, list)
        }
        for prov, pool in _pools.items():
            _merge_disk_entries(pool, pools.get(prov) or [])
            pools[prov] = [e.to_store_dict() for e in pool.entries()]
        strategies = dict(_strategies)
        strategies.update({
            k: v for k, v in (disk.get("strategies") or {}).items()
            if v in SUPPORTED_STRATEGIES and k != strategy_for
        })
        payload = {"version": 1, "pools": pools, "strategies": strategies,
                   "removed": sorted(_removed_ids)}
        # The pool file holds raw access/refresh tokens, like keys.json.
        from .keys import _write_keys_file
        _write_keys_file(_pool_path(), payload)
        _save_failed = False
    except Exception as e:
        _save_failed = True
        _diag("credential_pool.persist", e)


def load_pool(provider: str) -> CredentialPool:
    """Return the in-memory pool for ``provider``, loading from disk once."""
    with _lock:
        if provider in _pools:
            return _pools[provider]
        store = _load_store()
        _strategies.update({
            k: v for k, v in (store.get("strategies") or {}).items()
            if v in SUPPORTED_STRATEGIES
        })
        raw_pools = store.get("pools") or {}
        entries_raw = raw_pools.get(provider) or []
        entries = [
            PooledCredential.from_store_dict(provider, e)
            for e in entries_raw
            if isinstance(e, dict)
        ]
        pool = CredentialPool(provider, entries)
        _pools[provider] = pool
        if not entries:
            _seed_from_env_and_keys(pool)
        # Export a healthy token into process env so Session.preflight and
        # classic env-only checks see OAuth pool credentials after restart.
        _mirror_pool_token_to_env(provider, pool)
        return pool


def set_strategy(provider: str, strategy: str) -> None:
    if strategy not in SUPPORTED_STRATEGIES:
        raise ValueError(f"unsupported strategy: {strategy}")
    with _lock:
        _strategies[provider] = strategy
        _persist_all(strategy_for=provider)


def get_strategy(provider: str) -> str:
    return _strategies.get(provider, STRATEGY_FILL_FIRST)


def list_pool_public(provider: str) -> Dict[str, Any]:
    """Every entry of one pool in the order the pilot tries them.

    ``usable`` is false while an entry is refused or on a cooldown. ``first``
    marks the entry that the next request takes. No entry is ``first`` when the
    strategy has no fixed order (round robin, random).
    """
    with _lock:
        pool = load_pool(provider)
        now = time.time()
        strategy = get_strategy(provider)
        ordered = sorted(pool.entries(), key=lambda e: e.priority)
        usable = [e for e in ordered if e.runtime_token and pool._healthy(e, now)]
        first = _fixed_order_pick(usable, strategy)
        usable_ids = {e.id for e in usable}
        entries = [
            {**e.to_public_dict(), "usable": e.id in usable_ids, "first": e is first}
            for e in ordered
        ]
    return {
        "provider": provider,
        "strategy": strategy,
        "oauth_capable": provider in OAUTH_CAPABLE or provider == "anthropic",
        "entries": entries,
    }


def _move_first(pool: CredentialPool, entry: PooledCredential) -> None:
    """Put ``entry`` before every other entry and clear its failure mark."""
    others = [e.priority for e in pool.entries() if e.id != entry.id]
    if others and entry.priority >= min(others):
        entry.priority = min(others) - 1
    entry.last_status = STATUS_OK
    entry.last_status_at = None
    entry.last_error_code = None
    entry.last_error_message = None
    entry.extra = {k: v for k, v in entry.extra.items() if k != MODEL_COOLDOWNS}
    _persist_all()


def add_api_key(
    provider: str,
    api_key: str,
    *,
    label: str = "",
    first: bool = False,
) -> PooledCredential:
    """Add a key to the pool. The same key is stored one time only.

    ``first`` is for the key that the user saves as the key of the provider:
    the pilot tries it before the older keys. Without it the key goes last.
    """
    key = (api_key or "").strip()
    if not key:
        raise ValueError("api_key required")
    from .keys import _UNUSABLE_KEY, _env_can_hold
    if not _env_can_hold(key):
        raise ValueError(_UNUSABLE_KEY)
    pool = load_pool(provider)
    for existing in pool.entries():
        if existing.runtime_token == key:
            if first:
                with _lock:
                    _move_first(pool, existing)
                _mirror_pool_token_to_env(provider, pool)
            return existing
    entry = PooledCredential(
        provider=provider,
        id=uuid.uuid4().hex[:8],
        label=(label or f"{provider}-{len(pool.entries()) + 1}").strip(),
        auth_type=_auth_type_for(provider, key),
        source="manual",
        access_token=key,
        priority=max((e.priority for e in pool.entries()), default=-1) + 1,
    )
    with _lock:
        pool.add_entry(entry)
        if first:
            _move_first(pool, entry)
    if first:
        _mirror_pool_token_to_env(provider, pool)
    return entry


def _forget_stored_token(provider: str, token: str) -> None:
    """Drop the keys.json copy of a token that left the pool."""
    try:
        from .keys import forget_stored_key
        forget_stored_key(provider, token)
    except Exception as e:
        _diag("credential_pool.forget_stored_token", e)


def remove_entry(provider: str, entry_id: str) -> bool:
    """Remove one entry. The env and keys.json copies of its token go too.

    A copy that stays would bring the removed key back: the pool seeds itself
    from keys.json when it is empty.
    """
    with _lock:
        pool = load_pool(provider)
        removed = next((e.runtime_token for e in pool.entries() if e.id == entry_id), "")
        ok = pool.remove_entry(entry_id)
        if not ok:
            return False
        rest = sorted(pool.entries(), key=lambda e: e.priority)
        if rest:
            nxt = peek_token(provider) or rest[0].runtime_token
            if removed and nxt:
                _replace_mirrored_token(provider, removed, nxt)
            _mirror_pool_token_to_env(provider, pool)
        else:
            _clear_mirrored_env_for_provider(provider, removed)
            _forget_stored_token(provider, removed)
        return True


def remove_saved_key(provider: str, tokens: List[str]) -> None:
    """Remove the entries of a key that the user cleared in Settings.

    ``set_api_key`` makes a "manual" entry, and the seed copies the key from
    the env or keys.json. Sign-ins and the other keys of the pool stay.
    """
    with _lock:
        for entry in load_pool(provider).entries():
            if (entry.source.startswith(("env:", "keys.json"))
                    or (entry.source == "manual" and entry.runtime_token in tokens)):
                remove_entry(provider, entry.id)


def list_all_pools_public() -> Dict[str, Any]:
    """Public snapshot of every pool that holds a credential."""
    with _lock:
        names = set(known_pool_providers()) | set(_pools)
        names.update(
            prov for prov, entries in (_load_store().get("pools") or {}).items()
            if isinstance(entries, list) and entries
        )
    out = []
    for prov in sorted(names):
        pub = list_pool_public(prov)
        if pub["entries"]:
            out.append(pub)
    return {"pools": out, "strategies": list(SUPPORTED_STRATEGIES)}


def add_oauth_entry(
    provider: str,
    *,
    access_token: str,
    refresh_token: Optional[str] = None,
    label: str = "",
    expires_at_ms: Optional[int] = None,
    source: str = "manual:oauth",
    extra: Optional[Dict[str, Any]] = None,
) -> PooledCredential:
    pool = load_pool(provider)
    entry = PooledCredential(
        provider=provider,
        id=uuid.uuid4().hex[:8],
        label=(label or f"{provider}-oauth-{len(pool.entries()) + 1}").strip(),
        auth_type=AUTH_TYPE_OAUTH,
        source=source,
        access_token=(access_token or "").strip(),
        refresh_token=refresh_token,
        expires_at_ms=expires_at_ms,
        priority=len(pool.entries()),
        extra=dict(extra or {}),
    )
    if not entry.access_token:
        raise ValueError("access_token required")
    # Successful OAuth is an explicit reconnect: paste-key path already clears
    # disconnected via set_api_key, but device/PKCE login only hits the pool.
    # Without this, re-auth after a Settings toggle (or a 401 scare) leaves
    # credentials healthy in auth_pool.json while Provider.key() stays None.
    try:
        from .keys import unmark_disconnected
        unmark_disconnected(_POOL_OWNER.get(provider, provider))
        if provider in _POOL_OWNER:
            unmark_disconnected(provider)
    except Exception as e:
        _diag("credential_pool.oauth_unmark", e)
    with _lock:
        # A new sign-in replaces what can never work again: dead entries and
        # sign-in tokens without a refresh token. It goes first, so the pilot
        # uses it before any older entry.
        for old in pool.entries():
            if old.last_status == STATUS_DEAD or (
                    old.auth_type == AUTH_TYPE_OAUTH and not old.refresh_token):
                pool._entries.remove(old)
                _removed_ids.add(old.id)
                _replace_mirrored_token(provider, old.runtime_token, entry.access_token)
        entry.priority = 0
        for i, other in enumerate(sorted(pool.entries(), key=lambda e: e.priority)):
            other.priority = i + 1
        pool._entries.insert(0, entry)
        _persist_all()
        _mirror_pool_token_to_env(provider, pool)
    return entry


def has_healthy_credential(provider: str) -> bool:
    """True when the pool has a usable token (does not bump request_count)."""
    with _lock:
        pool = load_pool(provider)
        now = time.time()
        return any(
            e.runtime_token and pool._healthy(e, now) for e in pool.entries()
        )


def peek_token(provider: str) -> Optional[str]:
    """Return a healthy token without marking a request (availability checks)."""
    with _lock:
        pool = load_pool(provider)
        now = time.time()
        healthy = [
            e for e in pool.entries() if e.runtime_token and pool._healthy(e, now)
        ]
        if not healthy:
            return None
        strategy = _strategies.get(provider, STRATEGY_FILL_FIRST)
        chosen = (_fixed_order_pick(healthy, strategy)
                  or min(healthy, key=lambda e: e.priority))
        return chosen.runtime_token


# Refresh an OAuth access token this long before it expires.
_OAUTH_REFRESH_MARGIN_MS = 60_000
# After a failed refresh (network or server), wait this long before the next
# try. The refresh holds the pool lock, so a retry on every request stalls
# credential lookups for every provider.
_OAUTH_REFRESH_RETRY_SECONDS = 60.0
_refresh_retry_at: Dict[str, float] = {}
# When a 401 renewed an entry (monotonic). A provider can refuse the new token
# too: a second 401 inside the cooldown rests the entry like a refused key.
_renewed_after_401: Dict[str, float] = {}
# ``last`` is the (entry id, token) that this thread took last. A driver reports
# a refusal in the thread that took the key, but it does not say which token.
_taken = threading.local()
REFUSED = "The provider refused this key."
SIGN_IN_AGAIN = "Sign-in expired: the refresh token was rejected. Sign in again."
SIGN_IN_EXPIRED = "Sign-in expired: this token has no refresh token. Sign in again."


def _oauth_refresher(provider: str):
    """Token refresh call for providers whose pool entries can renew."""
    if provider == "anthropic":
        from .oauth_anthropic import refresh_anthropic_tokens
        return refresh_anthropic_tokens
    return None


def _adopt_newer_disk_token(entry: PooledCredential) -> bool:
    """Take a token that another process already refreshed. True when it still works.

    Without this, two processes can spend the same refresh token, and the
    server can reject the second use.
    """
    raw = (_load_store().get("pools") or {}).get(entry.provider) or []
    for stored in raw:
        if isinstance(stored, dict) and stored.get("id") == entry.id:
            return (_take_newer_token(entry, stored)
                    and entry.last_status != STATUS_DEAD and not _expires_soon(entry))
    return False


def _env_names_with(provider: str, token: str) -> List[str]:
    """The env vars of ``provider`` that hold ``token``."""
    names = [env_var_for_provider(provider), *_PROVIDER_TO_ENV_EXTRAS.get(provider, ()),
             *(name for name, pool in _ENV_TO_PROVIDER.items() if pool == provider)]
    names = list(dict.fromkeys(names)) if token else []
    return [name for name in names if name and (os.environ.get(name) or "").strip() == token]


def _drop_dead_copies(entry: PooledCredential) -> None:
    """Take a dead token out of the env and keys.json.

    A driver reads the env when the pool has no key, so a copy that stays is
    sent again. The next healthy token of the pool takes its place.
    """
    token = entry.runtime_token
    following = peek_token(entry.provider)
    if following:
        _replace_mirrored_token(entry.provider, token, following)
        return
    for env_name in _env_names_with(entry.provider, token):
        del os.environ[env_name]
    _forget_stored_token(entry.provider, token)


def _replace_mirrored_token(provider: str, old: str, new: str) -> None:
    """Point env vars and keys.json that held the old access token at the new one."""
    for env_name in _env_names_with(provider, old):
        os.environ[env_name] = new
    try:
        from .keys import _read_keys, _write_keys
        keys = _read_keys()
        if keys.get(provider) == old:
            keys[provider] = new
            _write_keys(keys)
    except Exception as e:
        _diag("credential_pool.refresh_keys_mirror", e)


def _renew_from_server(entry: PooledCredential, refresher, now_ms: int) -> bool:
    """Spend the entry's refresh token. True when the entry holds a fresh token."""
    if entry.last_status == STATUS_DEAD:
        return False
    if time.monotonic() < _refresh_retry_at.get(entry.id, 0.0):
        return False
    from .oauth_anthropic import RefreshTokenRejected
    try:
        result = refresher(entry.refresh_token)
    except RefreshTokenRejected:
        # Another process can spend and rotate the token first.
        if _adopt_newer_disk_token(entry):
            return True
        _mark_sign_in_expired(entry, SIGN_IN_AGAIN)
        return False
    if not result:
        _refresh_retry_at[entry.id] = time.monotonic() + _OAUTH_REFRESH_RETRY_SECONDS
        return False
    entry.access_token = result["access_token"]
    if result.get("refresh_token"):
        entry.refresh_token = result["refresh_token"]
    # _take_newer_token knows the newer token by its later end. A renewal that
    # states a short life must not look older than the token it replaced.
    before = entry.expires_at_ms if isinstance(entry.expires_at_ms, int) else 0
    entry.expires_at_ms = max(now_ms + int(result["expires_in"]) * 1000, before + 1)
    return True


def refresh_oauth_entry(entry: PooledCredential) -> bool:
    """Renew an OAuth entry's access token in place. True when it is fresh."""
    refresher = _oauth_refresher(entry.provider)
    if refresher is None or entry.auth_type != AUTH_TYPE_OAUTH or not entry.refresh_token:
        return False
    with _lock:
        old = entry.access_token
        now_ms = int(time.time() * 1000)
        if not (_adopt_newer_disk_token(entry)
                or _renew_from_server(entry, refresher, now_ms)):
            return False
        _refresh_retry_at.pop(entry.id, None)
        entry.last_status = STATUS_OK
        entry.last_status_at = None
        entry.last_error_code = None
        entry.last_error_message = None
        _persist_all()
        _replace_mirrored_token(entry.provider, old, entry.access_token)
        return True


def _cannot_recover(entry: PooledCredential) -> bool:
    """True when only a new sign-in can make this entry work."""
    if entry.last_status == STATUS_DEAD:
        return True
    if entry.auth_type != AUTH_TYPE_OAUTH:
        return False
    # Codex, Nous and xAI store a refresh token, but no code here renews it.
    return not entry.refresh_token or _oauth_refresher(entry.provider) is None


def _mark_sign_in_expired(entry: PooledCredential, message: str) -> None:
    entry.last_status = STATUS_DEAD
    entry.last_status_at = time.time()
    entry.last_error_code = 401
    entry.last_error_message = (message or SIGN_IN_EXPIRED)[:500]
    _persist_all()
    _drop_dead_copies(entry)


def _expires_soon(entry: PooledCredential) -> bool:
    expires = entry.expires_at_ms
    return (isinstance(expires, int)
            and expires - int(time.time() * 1000) < _OAUTH_REFRESH_MARGIN_MS)


def resolve_entry(provider: str, model: Optional[str] = None) -> Optional[PooledCredential]:
    with _lock:
        if _save_failed:
            _persist_all()
        pool = load_pool(provider)
        while True:
            entry = pool.select(model)
            if entry is None:
                return None
            if entry.auth_type == AUTH_TYPE_OAUTH and _expires_soon(entry):
                refresh_oauth_entry(entry)
            # A refused refresh token makes the entry dead: take the next one.
            if pool._healthy(entry, time.time()):
                _taken.last = (entry.id, entry.access_token)
                return entry


def report_failure(
    provider: str,
    entry_id: str,
    *,
    status_code: Optional[int] = None,
    message: str = "",
    model: Optional[str] = None,
    retry_after: Optional[float] = None,
) -> Optional[str]:
    """Mark failure and return next token if any.

    A 429 that is not a plan limit cools the entry for ``model`` only, so
    the key keeps serving other models.

    Upstream-vendor blocks (e.g. OpenCode Go 401 AuthError "Request blocked by
    upstream provider") leave the credential healthy — the local key is fine.
    """
    try:
        from pmharness.drivers.error_classifier import is_upstream_provider_block
    except Exception:
        is_upstream_provider_block = lambda _m: False  # type: ignore[assignment]
    if is_upstream_provider_block(message):
        return None
    if status_code == 401:
        # An expired OAuth access token is not a dead credential: renew it.
        # A sign-in token that cannot renew stays expired until a new sign-in.
        with _lock:
            for entry in load_pool(provider).entries():
                if entry.id != entry_id:
                    continue
                taken_id, refused = getattr(_taken, "last", ("", ""))
                if (taken_id == entry_id and refused != entry.access_token
                        and load_pool(provider)._healthy(entry, time.time())):
                    # Another call renewed the entry while this one ran.
                    return entry.runtime_token
                now = time.monotonic()
                renewed = _renewed_after_401.get(entry_id)
                if ((renewed is None or now - renewed >= EXHAUSTED_TTL_401)
                        and refresh_oauth_entry(entry)):
                    _renewed_after_401[entry_id] = now
                    return entry.runtime_token
                if _cannot_recover(entry):
                    if entry.last_status != STATUS_DEAD:
                        _mark_sign_in_expired(entry, SIGN_IN_EXPIRED)
                    nxt = load_pool(provider).select(model, take=False)
                    return nxt.runtime_token if nxt else None
    immediate = False
    if status_code in (402,):
        immediate = True
    if status_code == 429 and is_plan_limit_message(message):
        immediate = True
    elif status_code == 429 and model:
        seconds = MODEL_COOLDOWN_429 if retry_after is None else retry_after
        seconds = min(max(float(seconds), 1.0), float(EXHAUSTED_TTL_429))
        with _lock:
            nxt = load_pool(provider).mark_model_cooldown_and_rotate(
                entry_id, model, seconds=seconds,
            )
            return nxt.runtime_token if nxt else None
    with _lock:
        pool = load_pool(provider)
        nxt = pool.mark_exhausted_and_rotate(
            entry_id,
            error_code=status_code,
            message=message,
            immediate=immediate,
            model=model,
        )
        return nxt.runtime_token if nxt else None


def _seed_from_env_and_keys(pool: CredentialPool) -> None:
    """Hermes-style: auto-discover a single env/keys.json credential."""
    if pool.entries():
        return
    # Keep unit tests hermetic -- fixtures set HARNESS_STATE_DIR but the
    # developer's shell may still export real provider keys.
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    provider = pool.provider
    env_map = {
        "openrouter": "OPENROUTER_API_KEY",
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "cursor": "CURSOR_API_KEY",
        "xai": "XAI_API_KEY",
        "google": "GOOGLE_API_KEY",
        "groq": "GROQ_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "mistral": "MISTRAL_API_KEY",
    }
    from .keys import get_keys_file_path, is_placeholder_credential
    env_name = env_map.get(provider)
    token = ""
    source = ""
    if env_name:
        token = (os.environ.get(env_name) or "").strip()
        if is_placeholder_credential(token):
            token = ""
        if token:
            source = f"env:{env_name}"
    if not token:
        try:
            raw = private_files.read(get_keys_file_path()).get(provider)
            if isinstance(raw, str) and raw.strip() and not is_placeholder_credential(raw):
                token = raw.strip()
                source = "keys.json"
        except Exception as e:
            _diag("credential_pool.seed_keys", e)
    if token:
        pool._entries.append(PooledCredential(
            provider=provider,
            id=uuid.uuid4().hex[:8],
            label=source or provider,
            auth_type=_auth_type_for(provider, token),
            source=source or "seed",
            access_token=token,
            priority=0,
        ))
        _persist_all()


def clear_pools_for_tests() -> None:
    """Test helper: drop in-memory state (does not delete disk)."""
    global _save_failed
    with _lock:
        _save_failed = False
        _renewed_after_401.clear()
        _taken.last = ("", "")
        _pools.clear()
        _rr_index.clear()
        _strategies.clear()
        _refresh_retry_at.clear()
        _removed_ids.clear()


_ENV_TO_PROVIDER = {
    "OPENROUTER_API_KEY": "openrouter",
    "OPENAI_API_KEY": "openai",
    "ANTHROPIC_API_KEY": "anthropic",
    "ANTHROPIC_TOKEN": "anthropic",
    "CURSOR_API_KEY": "cursor",
    "OPENAI_CODEX_TOKEN": "openai-codex",
    "XAI_API_KEY": "xai",
    "XAI_OAUTH_TOKEN": "xai-oauth",
    "NOUS_API_KEY": "nous",
    "GOOGLE_API_KEY": "google",
    "GEMINI_API_KEY": "google",
    "GROQ_API_KEY": "groq",
    "DEEPSEEK_API_KEY": "deepseek",
    "MISTRAL_API_KEY": "mistral",
    "OPENCODE_GO_API_KEY": "opencode-go",
    "OPENCODE_ZEN_API_KEY": "opencode-zen",
    "OPENCODE_API_KEY": "opencode-zen",
    "GLM_API_KEY": "zai",
    "ZAI_API_KEY": "zai",
    "Z_AI_API_KEY": "zai",
}

# Extra pools that also satisfy a driver env (OAuth sibling ids).
# Grok SuperGrok OAuth lives in ``xai-oauth`` but the pilot uses ``XAI_API_KEY``.
_ENV_FALLBACK_PROVIDERS: Dict[str, tuple[str, ...]] = {
    "XAI_API_KEY": ("xai-oauth",),
}

# Preferred env var to populate when a pool has a healthy token (OAuth burn).
_PROVIDER_TO_ENV = {
    "openai-codex": "OPENAI_CODEX_TOKEN",
    "anthropic": "ANTHROPIC_API_KEY",
    "xai-oauth": "XAI_OAUTH_TOKEN",
    "nous": "NOUS_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "openai": "OPENAI_API_KEY",
    "cursor": "CURSOR_API_KEY",
    "xai": "XAI_API_KEY",
    "opencode-go": "OPENCODE_GO_API_KEY",
    "opencode-zen": "OPENCODE_ZEN_API_KEY",
    "zai": "GLM_API_KEY",
}

# Additional env vars to mirror so classic pilots see OAuth tokens.
_PROVIDER_TO_ENV_EXTRAS: Dict[str, tuple[str, ...]] = {
    "xai-oauth": ("XAI_API_KEY",),
    "anthropic": ("ANTHROPIC_TOKEN",),
}


# The Settings provider that owns a pool, when the names differ.
_POOL_OWNER: Dict[str, str] = {"xai-oauth": "xai", "google": "gemini"}


def pool_owner(pool_name: str) -> str:
    """The Settings provider that owns ``pool_name``."""
    return _POOL_OWNER.get(pool_name, pool_name)


def _turned_off(pool_name: str) -> bool:
    """True when the user turned off the provider that owns this pool.

    The drivers read the pool before the env, so the switch must stop the
    pool too, or an "off" provider still drives the pilot.
    """
    try:
        from .keys import get_disconnected
        off = get_disconnected()
    except Exception:
        return False
    return pool_name in off or pool_owner(pool_name) in off


def provider_for_env_var(env_name: str) -> Optional[str]:
    """Map a driver ``api_key_env`` name to the primary pool provider id."""
    return _ENV_TO_PROVIDER.get((env_name or "").strip())


def providers_for_env_var(env_name: str) -> List[str]:
    """Primary + fallback pool ids that can satisfy ``env_name``."""
    key = (env_name or "").strip()
    primary = _ENV_TO_PROVIDER.get(key)
    out: List[str] = []
    if primary:
        out.append(primary)
    for extra in _ENV_FALLBACK_PROVIDERS.get(key, ()):
        if extra not in out:
            out.append(extra)
    return [name for name in out if not _turned_off(name)]


def env_var_for_provider(provider: str) -> Optional[str]:
    return _PROVIDER_TO_ENV.get((provider or "").strip())


def credential_satisfied(env_name: str) -> bool:
    """True when env has the key OR a matching credential pool is healthy."""
    if (os.environ.get(env_name) or "").strip():
        return True
    try:
        return any(has_healthy_credential(p) for p in providers_for_env_var(env_name))
    except Exception:
        return False


def peek_token_for_env(env_name: str) -> Optional[str]:
    """Peek a healthy token from any pool that satisfies ``env_name``."""
    for prov in providers_for_env_var(env_name):
        tok = peek_token(prov)
        if tok:
            return tok
    return None


def resolve_entry_for_env(
    env_name: str, model: Optional[str] = None,
) -> Optional[PooledCredential]:
    """Select a healthy pool entry for a driver env (tries OAuth aliases)."""
    for prov in providers_for_env_var(env_name):
        entry = resolve_entry(prov, model)
        if entry is not None and entry.runtime_token:
            return entry
    return None


def _mirror_pool_token_to_env(provider: str, pool: Optional[CredentialPool] = None) -> None:
    """Best-effort: put a healthy pool token into process env for preflight/UI.

    Set-only. Never clear env here — ``load_pool`` remirrors empty pools during
    ``add_api_key`` / oauth sibling flows, and wiping would race
    ``set_api_key`` / shared extras (xai-oauth → XAI_API_KEY). Sign-out clearing
    goes through ``remove_entry`` → ``_clear_mirrored_env_for_provider`` and
    Settings ``clearProviderKey``.
    """
    env_names = []
    primary = env_var_for_provider(provider)
    if primary:
        env_names.append(primary)
    for extra in _PROVIDER_TO_ENV_EXTRAS.get(provider, ()):
        if extra not in env_names:
            env_names.append(extra)
    if not env_names or _turned_off(provider):
        return
    try:
        p = pool if pool is not None else load_pool(provider)
        # A worker reads the env. It gets the key that the pilot takes next.
        entry = p.select(take=False)
        if entry is not None:
            for env_name in env_names:
                os.environ[env_name] = entry.runtime_token
    except Exception as e:
        _diag("credential_pool.mirror_env", e)


def _clear_mirrored_env_for_provider(provider: str, removed: str = "") -> None:
    """Clear env vars owned by ``provider`` after its pool becomes empty.

    Only clears an env var when no other known pool still has a healthy token
    that mirrors into the same name (avoids wiping XAI_API_KEY when removing
    an empty ``xai`` remirror while ``xai-oauth`` is still signed in).

    The env copy of the ``removed`` token goes before the other pools are
    read. An empty pool seeds itself from the env, so a copy that stays there
    becomes the token of that pool and keeps the env var.
    """
    owned: List[str] = []
    primary = env_var_for_provider(provider)
    if primary:
        owned.append(primary)
    for extra in _PROVIDER_TO_ENV_EXTRAS.get(provider, ()):
        if extra not in owned:
            owned.append(extra)
    for env_name in _env_names_with(provider, removed) if removed else ():
        os.environ.pop(env_name, None)
    for env_name in owned:
        still_needed = False
        for other in known_pool_providers():
            if other == provider:
                continue
            other_envs = []
            op = env_var_for_provider(other)
            if op:
                other_envs.append(op)
            other_envs.extend(_PROVIDER_TO_ENV_EXTRAS.get(other, ()))
            if env_name not in other_envs:
                continue
            try:
                if has_healthy_credential(other):
                    still_needed = True
                    if not os.environ.get(env_name):
                        _mirror_pool_token_to_env(other)
                    break
            except Exception:
                continue
        if not still_needed:
            os.environ.pop(env_name, None)


def known_pool_providers() -> List[str]:
    """Providers shown in Settings (union of OAuth + API-key pools)."""
    return sorted(OAUTH_CAPABLE | API_KEY_PROVIDERS)
