from __future__ import annotations

"""Resolve exact native CLI pins (Codex, Claude Code) and enabled direct provider/model rows."""

import re
from dataclasses import dataclass
from typing import Any, Optional

from .diag import note as _diag

_PIN_PROVIDER_ALIASES = {
    "chatgpt-codex": "openai-codex",
    "codex-plan": "openai-codex",
    "claude-cli": "claude-code",
    "claude-max": "claude-code",
}

# Vendor programs that run a worker with their own sign-in.
NATIVE_CLI_ADAPTERS = ("codex", "claude-code")
_CLAUDE_SHORT_ID = re.compile(r"(?:opus|sonnet|haiku|fable)-\d", re.I)

# ChatGPT Codex OAuth (OPENAI_CODEX_TOKEN) rejects gpt-5.6-*-pro with HTTP 400.
# Luna/Sol/Terra Max = base id + reasoning_effort=max — never the -pro slug.
_CODEX_OAUTH_PRO_BASE = {
    "gpt-5.6-luna-pro": "gpt-5.6-luna",
    "gpt-5.6-sol-pro": "gpt-5.6-sol",
    "gpt-5.6-terra-pro": "gpt-5.6-terra",
}
_LUNA_MAX_PIN_ALIASES = frozenset({
    "luna max",
    "gpt luna max",
    "gpt-luna-max",
    "luna-max",
    "gpt-5.6-luna-max",
    "gpt-5-6-luna-max",
    "max-tier luna",
    "max tier luna",
})


def _bare_model_tail(pin: str) -> str:
    """Last path/colon segment of a pin, lowercased."""
    body = (pin or "").strip()
    if not body:
        return ""
    if ":" in body:
        body = body.split(":", 1)[1].strip() or body
    if "/" in body:
        body = body.rsplit("/", 1)[-1].strip() or body
    return body.lower()


def is_luna_max_pin(pin: str) -> bool:
    """True when the pilot/user named Luna Max (max effort), not Luna Pro."""
    raw = (pin or "").strip().lower()
    if not raw:
        return False
    if raw in _LUNA_MAX_PIN_ALIASES:
        return True
    compact = re.sub(r"[\s_]+", " ", raw).strip()
    if compact in _LUNA_MAX_PIN_ALIASES:
        return True
    bare = _bare_model_tail(pin)
    if bare in _LUNA_MAX_PIN_ALIASES or bare.endswith("luna-max"):
        return True
    # Free-text phrases inside longer pins / labels.
    if "luna max" in compact or "gpt luna max" in compact:
        return True
    return False


def remap_codex_oauth_pro_model(model_id: str) -> tuple[str, str]:
    """Remap ChatGPT Codex OAuth *-pro ids to the supported base slug.

    Returns ``(model, reason)``. Reason is empty when unchanged. Prefer remap
    over reject so Luna Max pins that wrongly resolved to luna-pro still
    dispatch as gpt-5.6-luna (caller keeps reasoning_effort).
    """
    raw = (model_id or "").strip()
    if not raw:
        return "", ""
    bare = _bare_model_tail(raw)
    base = _CODEX_OAUTH_PRO_BASE.get(bare)
    if not base:
        # Also catch hyphen/dot variants of the same pro tails.
        for pro, target in _CODEX_OAUTH_PRO_BASE.items():
            if bare == pro or bare.endswith("/" + pro) or bare.endswith(":" + pro):
                base = target
                break
    if not base:
        return raw, ""
    # Swap only the model tail: agentic/openai-codex/gpt-5.6-luna-pro, openrouter:openai/...
    head = raw[:max(raw.rfind("/"), raw.rfind(":")) + 1]
    return f"{head}{base}", f"codex_oauth_pro_remap:{bare}->{base}"


def normalize_swarm_model_pin_request(pin: str) -> tuple[str, dict[str, str]]:
    """Normalize pilot-supplied swarm pins before catalog resolution.

    - Luna Max / GPT Luna Max → gpt-5.6-luna (effort=max is separate).
    - ChatGPT Codex OAuth *-pro → base family id (keep effort).
    """
    requested = (pin or "").strip()
    meta: dict[str, str] = {}
    if not requested:
        return "", meta
    if _parse_pin_provider_model(requested)[0] in NATIVE_CLI_ADAPTERS:
        return requested, meta
    if is_luna_max_pin(requested):
        # Keep the provider that the pin names, and the vendor in the model id.
        prov, model = _parse_pin_provider_model(requested)
        if prov:
            out = f"{prov}:{model[:model.rfind('/') + 1]}gpt-5.6-luna"
        elif requested.lower().startswith("agentic/"):
            out = "agentic/gpt-5.6-luna"
        else:
            out = "gpt-5.6-luna"
        meta["luna_max"] = "1"
        meta["reasoning_effort_hint"] = "max"
        meta["normalize"] = f"luna_max->{out}"
        _diag("swarm_model_pin.luna_max", msg=meta["normalize"])
        return out, meta
    remapped, reason = remap_codex_oauth_pro_model(requested)
    if reason:
        meta["codex_pro_remap"] = reason
        _diag("swarm_model_pin.codex_pro_remap", msg=reason)
        return remapped, meta
    return requested, meta


@dataclass(frozen=True)
class AgenticModelPin:
    """Immutable worker identity; direct providers default to the agentic adapter."""

    requested: str
    provider: str
    model: str
    router_model_id: str
    reason: str = "exact"
    policy: str = "explicit_pin"
    adapter: str = "agentic"
    reasoning_effort: str = ""

    def payload_fields(self) -> dict[str, Any]:
        if self.adapter in NATIVE_CLI_ADAPTERS:
            return {
                **(_claude_run_fields() if self.adapter == "claude-code" else {}),
                "model": self.model, "auto_route": False,
                "allowed_adapters": [self.adapter], "pinned_adapter": self.adapter,
                "pinned_model": self.router_model_id,
                "pinned_adapter_model_name": self.model,
                "requested_model": self.requested, "pin_policy": self.policy,
                **({"reasoning_effort": self.reasoning_effort} if self.reasoning_effort else {}),
            }
        return {
            "provider": self.provider,
            "model": self.model,
            "auto_route": False,
            "allowed_adapters": ["agentic"],
            "pinned_adapter": "agentic",
            "pinned_model": self.router_model_id,
            "pinned_adapter_model_name": self.model,
            "pin_policy": self.policy,
            "requested_model": self.requested,
        }


def _claude_run_fields() -> dict[str, Any]:
    """The plan sign-in of Claude Code, and the program itself: an app that the
    desktop starts can have no ``claude`` on its PATH."""
    from pmharness.drivers.claude_cli import resolve_claude_binary
    binary = resolve_claude_binary()
    return {"billing": "plan", **({"executable": [binary]} if binary else {})}


def _normalize_pin_provider(provider: str) -> str:
    raw = (provider or "").strip().lower()
    return _PIN_PROVIDER_ALIASES.get(raw, raw)


def _parse_pin_provider_model(pin: str) -> tuple[str, str]:
    """Best-effort ``(provider, model)`` from a pilot-supplied pin."""
    body = (pin or "").strip()
    if body.lower().startswith("agentic/"):
        body = body.split("/", 1)[1].strip()
    known = {
        "cursor",
        "cursor-cli",
        "codex",
        "claude-code",
        *_PIN_PROVIDER_ALIASES,
        "openai",
        "openai-codex",
        "opencode-go",
        "opencode-zen",
        "openrouter",
        "native",
    }
    if "/" in body:
        head, rest = body.split("/", 1)
        if head.lower() in known:
            return _normalize_pin_provider(head), rest.strip()
    provider, colon, model = body.partition(":")
    if colon and "/" not in provider:  # "vendor/model:free" names no provider
        return _normalize_pin_provider(provider), model.strip()
    return "", body


def _same_pin_model(left: str, right: str, provider: str) -> bool:
    """Exact model id, or, at OpenCode Go, the DeepSeek flash live/curated pair."""
    a = (left or "").strip().lower()
    b = (right or "").strip().lower()
    if not a or not b:
        return False
    if a == b or provider != "opencode-go":
        return a == b
    try:
        from .opencode_go import same_go_flash_model
        return same_go_flash_model(a, b)
    except Exception:
        return False


def _registry_rows(*, adapters: Optional[set[str]] = None) -> list[dict]:
    try:
        from .registry_wizard import get_models_file_path
        import json
        import os

        path = get_models_file_path()
        if not path or not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return []
        allow = adapters
        out: list[dict] = []
        for row in models:
            if not isinstance(row, dict):
                continue
            adapter = str(row.get("adapter") or "").strip().lower()
            if allow is not None and adapter not in allow:
                continue
            out.append(row)
        return out
    except Exception as e:
        _diag("swarm_model_pin.registry_rows", e)
        return []


def _row_is_keyed_agentic(row: dict, keyed: set) -> bool:
    adapter = str(row.get("adapter") or "").strip().lower()
    if adapter != "agentic":
        return True
    defaults = row.get("payload_defaults")
    provider = ""
    if isinstance(defaults, dict):
        provider = str(defaults.get("provider") or "").strip()
    # An empty keyed set is authoritative: an agentic row is never usable
    # merely because it exists in the static registry.
    return bool(provider) and provider in {
        str(item).strip().lower() for item in (keyed or set()) if str(item).strip()
    }


def _settings_enabled_specs() -> Optional[list[str]]:
    """Return curated settings, preserving the distinction from unset."""
    try:
        from . import model_visibility
        current = model_visibility.get_enabled()
        if current:
            return [str(x).strip() for x in current if str(x).strip()]
        data = model_visibility._load()
        if isinstance(data, dict) and "enabled" in data:
            enabled = data.get("enabled")
            if isinstance(enabled, list):
                return [str(x).strip() for x in enabled if str(x).strip()]
            return []
    except Exception as exc:
        _diag("swarm_model_pin.settings_state", exc)
        return []
    return None


def _row_matches_enabled_settings(row: dict, enabled: Optional[list[str]]) -> bool:
    """Require an exact provider/model Settings pair when curated."""
    if enabled is None:
        return True
    defaults = row.get("payload_defaults")
    if not isinstance(defaults, dict):
        return False
    provider = str(defaults.get("provider") or "").strip().lower()
    model = str(row.get("adapter_model_name") or defaults.get("model") or "").strip().lower()
    if not provider or not model:
        return False
    return any(
        _normalize_pin_provider(_provider) == provider and _same_pin_model(_model, model, provider)
        for spec in enabled
        if ":" in str(spec)
        for _provider, _model in [str(spec).split(":", 1)]
    )


def _usable_registry_rows(
    *, adapters: Optional[set[str]] = None,
    enabled_specs: Optional[list[str]] = None,
) -> list[dict]:
    try:
        from .auto_registry import keyed_agentic_providers

        keyed = keyed_agentic_providers()
    except Exception as e:
        _diag("swarm_model_pin.keyed_rows", e)
        keyed = set()
    out: list[dict] = []
    seen: set[str] = set()
    enabled = _settings_enabled_specs() if enabled_specs is None else enabled_specs
    for row in _registry_rows(adapters=adapters):
        mid = str(row.get("id") or "").strip()
        if not mid or mid.lower() in seen:
            continue
        if not _row_is_keyed_agentic(row, keyed):
            continue
        if row.get("enabled", True) is not True or row.get("retired", False) is True:
            continue
        if not _row_matches_enabled_settings(row, enabled):
            continue
        seen.add(mid.lower())
        out.append(row)
    return out


def _enabled_registry_ids(rows: list[dict]) -> list[str]:
    """Order eligible registry rows by their exact Settings provider/model pair."""
    enabled = _settings_enabled_specs() or []
    out: list[str] = []
    for spec in enabled:
        for row in rows:
            model_id = str(row.get("id") or "").strip()
            if model_id and model_id not in out and _row_matches_enabled_settings(row, [spec]):
                out.append(model_id)
    return out


def _ids_from_rows(rows: list[dict], limit: int) -> list[str]:
    out: list[str] = []
    for row in rows:
        mid = str(row.get("id") or "").strip()
        if not mid:
            continue
        out.append(mid)
        if len(out) >= max(1, int(limit)):
            break
    return out


def list_available_agentic_worker_models(*, limit: int = 24) -> list[str]:
    """Registry ids the agentic swarm router can actually pick right now."""
    rows = _usable_registry_rows(adapters={"agentic"})
    preferred = _enabled_registry_ids(rows)
    if preferred:
        return preferred[: max(1, int(limit))]
    return _ids_from_rows(rows, limit)


def list_available_worker_models(
    *,
    limit: int = 24,
    adapters: Optional[set[str]] = None,
) -> list[str]:
    """Registry ids across the allowed worker adapter union."""
    allow = set(adapters) if adapters is not None else None
    rows = _usable_registry_rows(adapters=allow)
    preferred = _enabled_registry_ids(rows)
    if preferred:
        return preferred[: max(1, int(limit))]
    return _ids_from_rows(rows, limit)


def swarm_model_pin_hint(*, limit: int = 16) -> str:
    """Describe the exact model choices available to product workers."""
    try:
        from .swarm_worker_allowlist import resolve_swarm_worker_allowlist
        allow = set(resolve_swarm_worker_allowlist().get("allowed_adapters") or [])
    except Exception:
        allow = set()
    available = list_available_worker_models(limit=limit, adapters=allow)
    rule = (
        "Explicit codex/model pins use the native Codex CLI when allowed and available. "
        "openai-codex:model uses the direct agentic provider. "
        "claude-code/model pins use the Claude Code program and the user's Claude plan. "
        "Omit model for auto-routing within "
        "enabled, available provider/model pairs. An explicit model must match "
        "an enabled provider:model pair or registry ID; unavailable pins fail "
        "without choosing a different model."
    )
    from .swarm_worker_allowlist import native_claude_available
    if native_claude_available():
        rule += " Claude plan models: " + ", ".join(claude_plan_worker_pins()) + "."
    if not available:
        return rule + " No eligible worker models are currently available."
    return rule + " Live catalog: " + ", ".join(available) + "."


def _exact_registry_pin(pin: str, rows: list[dict]) -> Optional[dict[str, Any]]:
    """Return payload fields for one exact agentic registry row."""
    requested = (pin or "").strip()
    wanted_id = requested.lower()
    # Canonical ids are opaque. In particular, agentic/vendor/model must not
    # be interpreted as provider=vendor when the registry row says the wire
    # provider is something else (OpenRouter and OpenCode Go do this).
    for row in rows:
        row_id = str(row.get("id") or "").strip()
        if row_id and row_id.lower() == wanted_id:
            defaults = row.get("payload_defaults")
            if not isinstance(defaults, dict):
                return None
            provider = str(defaults.get("provider") or "").strip().lower()
            model = str(row.get("adapter_model_name") or defaults.get("model") or "").strip()
            if provider and model:
                return {
                    "provider": provider,
                    "model": model,
                    "pinned_model": row_id,
                    "pinned_adapter_model_name": model,
                    "_registry_row": row,
                }
            return None
    provider, model = _parse_pin_provider_model(requested)
    found = _registry_matches(provider, model, rows)
    if not found and provider:
        # "qwen3:8b" is one model id. Only that exact id counts: a named provider never changes.
        whole = re.sub(r"^agentic/", "", requested, flags=re.I)
        found = [match for match in _registry_matches("", whole, rows)
                 if match["model"].lower() == whole.lower()]
    if not found and not provider and "/" in model:
        # "groq/model": a provider that the parser has no name for.
        provider, model = model.split("/", 1)
        found = _registry_matches(_normalize_pin_provider(provider), model.strip(), rows)
    return found[0] if len(found) == 1 else None


def _registry_matches(provider: str, model: str, rows: list[dict]) -> list[dict]:
    """Each row that serves this model, at this provider when one is named."""
    matches: list[dict] = []
    for row in rows:
        defaults = row.get("payload_defaults")
        if not isinstance(defaults, dict):
            continue
        row_provider = str(defaults.get("provider") or "").strip().lower()
        row_model = str(row.get("adapter_model_name") or "").strip()
        if not row_model:
            row_model = str(defaults.get("model") or "").strip()
        row_id = str(row.get("id") or "").strip()
        if not row_id or not _same_pin_model(row_model, model, row_provider):
            continue
        if provider and row_provider != provider:
            continue
        matches.append({
            "provider": row_provider,
            "model": row_model,
            "pinned_model": row_id,
            "pinned_adapter_model_name": row_model,
            "_registry_row": row,
        })
    return matches


def _apply_exact_registry_pin(row: dict) -> dict[str, Any]:
    """Stamp the same eligible registry snapshot used to resolve the pin."""
    from puppetmaster.model_registry import ModelSpec, apply_model_pin

    spec = ModelSpec(**{
        key: value for key, value in row.items()
        if key in ModelSpec.__dataclass_fields__
    })
    stamped = apply_model_pin({}, spec.id, adapter="agentic", registry=[spec])
    if stamped.get("pinned_model") != spec.id:
        raise ValueError(f"Could not stamp selected worker model {spec.id!r}")
    # Puppetmaster also stamps its own default effort. That is not a choice of
    # this pin: kept, it wins over the pilot's effort and the Settings level.
    # Puppetmaster stamps it again at launch when nobody chose one.
    for key in ("reasoning_effort", "requested_reasoning_effort", "reasoning_effort_source"):
        stamped.pop(key, None)
    return stamped


def _allowed_pin_adapters(
    allowed_adapters: Optional[list[str] | set[str] | tuple[str, ...]],
) -> list[str]:
    if allowed_adapters is None:
        try:
            from .swarm_worker_allowlist import resolve_swarm_worker_allowlist
            allowed_adapters = resolve_swarm_worker_allowlist().get("allowed_adapters") or []
        except Exception:
            return []
    return [a for a in ("agentic", *NATIVE_CLI_ADAPTERS) if a in allowed_adapters]


def claude_plan_worker_pins(limit: int = 3) -> list[str]:
    """Pins that run on the Claude plan, in the order of the chat's model list."""
    from pmharness.drivers.claude_cli import DEFAULT_CLAUDE_CLI_MODELS
    return [f"claude-code/{model}" for model in DEFAULT_CLAUDE_CLI_MODELS[:limit]]


def is_claude_model(model: str) -> bool:
    """True for ``claude-opus-5-6``, ``anthropic/claude-opus-5-6`` and ``opus-5-6``."""
    body = (model or "").strip().lower().removeprefix("anthropic/")
    return body.startswith("claude-") or bool(_CLAUDE_SHORT_ID.match(body))


def native_cli_for_pin(pin: str) -> tuple[str, str]:
    """``(adapter, model)`` when a vendor program runs this pin, else ``("", "")``.

    ``codex/model`` and ``claude-code/model`` name their program. A plain Claude
    pin goes to Claude Code when Anthropic gives this app no worker key: the
    model stays the same, and the plan sign-in of that program is allowed to run it.
    """
    provider, model = _parse_pin_provider_model(normalize_swarm_model_pin_request(pin)[0])
    if provider == "codex":
        return provider, model
    model = model[10:] if model.lower().startswith("anthropic/") else model
    if provider == "claude-code":
        return provider, f"claude-{model}" if _CLAUDE_SHORT_ID.match(model) else model
    if provider not in ("", "anthropic") or not model.lower().startswith("claude"):
        return "", ""
    try:
        from .auto_registry import keyed_agentic_providers
        from .swarm_worker_allowlist import native_claude_available
        if "anthropic" in keyed_agentic_providers() or not native_claude_available():
            return "", ""
    except Exception as e:
        _diag("swarm_model_pin.native_cli", e)
        return "", ""
    if _exact_registry_pin(pin, _usable_registry_rows(adapters={"agentic"})):
        return "", ""
    return "claude-code", model


def native_cli_unavailable(adapter: str) -> str:
    """Why a pin of a vendor program cannot run."""
    if adapter == "claude-code":
        return (
            "A Claude Code pin needs the Claude Code program, signed in with a Claude plan, "
            "and claude-code on in Settings > Accounts > Worker platforms."
        )
    return "Native Codex pin requires an allowed, available Codex CLI/platform."


def _claude_plan_only_reason(provider: str, model: str) -> str:
    """Why a Claude pin has no worker when the app holds only a plan sign-in."""
    # A name such as "bedrock/claude-..." is another route with its own key.
    model = model[10:] if model.lower().startswith("anthropic/") else model
    if provider not in ("", "anthropic") or not model.lower().startswith("claude"):
        return ""
    try:
        from .auto_registry import is_plan_sign_in
        from .providers import get_provider
        from .registry_wizard import get_provider_key

        if not is_plan_sign_in(get_provider_key(get_provider("anthropic")) or ""):
            return ""
    except Exception as e:
        _diag("swarm_model_pin.plan_only", e)
        return ""
    return (
        f"{model!r} needs an Anthropic API key to run as a worker. This app has "
        "only a Claude plan sign-in, and Anthropic refuses that from workers. To run "
        "it on the plan, install Claude Code, sign in there, and turn on claude-code "
        "in Settings > Accounts > Worker platforms; "
    )


def resolve_swarm_model_pin(
    pin: str,
    *,
    allowed_adapters: Optional[list[str] | set[str] | tuple[str, ...]] = None,
) -> dict[str, Any]:
    """Resolve a swarm model pin against one exact live agentic row.

    An unavailable explicit pin is returned as demoted for callers that need
    to render an actionable error; product dispatch must not auto-route it.

    Returns:
      {
        "pin_fields": dict,   # merged into worker payload when pinned
        "auto_route": bool,
        "requested": str,
        "resolved": str,      # empty when demoted
        "demoted": bool,
        "reason": str,
        "adapter": str,       # adapter that accepted the pin (or "")
      }
    """
    original = (pin or "").strip()
    requested, norm_meta = normalize_swarm_model_pin_request(original)
    empty = {
        "pin_fields": {},
        "auto_route": True,
        "requested": original,
        "resolved": "",
        "demoted": False,
        "reason": "empty",
        "adapter": "",
    }
    if not original:
        return empty
    if not requested:
        requested = original

    provider, model = _parse_pin_provider_model(requested)
    native, native_model = native_cli_for_pin(requested)
    if native and (allowed_adapters is None or provider in NATIVE_CLI_ADAPTERS):
        from .swarm_worker_allowlist import native_cli_available
        adapters = [native] if allowed_adapters is None else _allowed_pin_adapters(allowed_adapters)
        if native not in adapters or not native_cli_available(native) or not native_model:
            return {**empty, "auto_route": False, "demoted": True,
                    "reason": native_cli_unavailable(native)}
        if native == "claude-code":
            from .marionette_registry import ensure_claude_worker_row
            if not ensure_claude_worker_row(native_model):
                return {**empty, "auto_route": False, "demoted": True,
                        "reason": f"{native_model!r} is not a Claude model that Claude Code workers know."}
        native_pin = AgenticModelPin(
            requested=original, provider="", model=native_model,
            router_model_id=f"{native}/{native_model}", adapter=native,
        )
        return {**empty, "pin_fields": native_pin.payload_fields(),
                "auto_route": False, "resolved": native_pin.router_model_id,
                "adapter": native, "reason": f"exact_native_{native.replace('-', '_')}_pin"}

    # Refresh catalog against live keys so alias resolution sees OpenCode Go /
    # OpenRouter / etc. as they exist *now*, not a stale peer machine catalog.
    try:
        from .auto_registry import ensure_keyed_provider_registry_health

        ensure_keyed_provider_registry_health()
    except Exception as e:
        _diag("swarm_model_pin.health", e)

    adapters = _allowed_pin_adapters(allowed_adapters)
    if "agentic" in adapters:
        exact = _exact_registry_pin(requested, _usable_registry_rows(adapters={"agentic"}))
        if exact:
            row = exact.pop("_registry_row", {})
            pin_fields = {
                **_apply_exact_registry_pin(row),
                "auto_route": False,
                "pinned_adapter": "agentic",
            }
            # Fail closed: never dispatch ChatGPT Codex OAuth *-pro ids.
            for key in ("model", "pinned_adapter_model_name"):
                cur = str(pin_fields.get(key) or "").strip()
                remapped, reason = remap_codex_oauth_pro_model(cur)
                if reason and remapped:
                    pin_fields[key] = remapped
                    _diag("swarm_model_pin.codex_pro_remap_fields", msg=f"{key}:{reason}")
            provider = str(pin_fields.get("provider") or "").strip().lower()
            if provider in ("opencode-go", "opencode_go"):
                try:
                    from .opencode_go import wire_model_id
                    for key in ("model", "pinned_adapter_model_name"):
                        cur = str(pin_fields.get(key) or "").strip()
                        wired = wire_model_id(cur)
                        if wired and wired != cur:
                            pin_fields[key] = wired
                except Exception as exc:
                    _diag("swarm_model_pin.go_flash_wire", exc)
            if norm_meta.get("reasoning_effort_hint") and not pin_fields.get("reasoning_effort"):
                pin_fields["reasoning_effort"] = norm_meta["reasoning_effort_hint"]
            reason = "exact_registry_row"
            if norm_meta.get("normalize"):
                reason = f"{norm_meta['normalize']};{reason}"
            elif norm_meta.get("codex_pro_remap"):
                reason = f"{norm_meta['codex_pro_remap']};{reason}"
            return {
                "pin_fields": pin_fields,
                "auto_route": False,
                "requested": original,
                "resolved": str(pin_fields["pinned_model"]).strip(),
                "demoted": False,
                "reason": reason,
                "adapter": "agentic",
            }

    available = list_available_worker_models(limit=8, adapters=set(adapters))
    plan_only = _claude_plan_only_reason(provider, model)
    reason = (
        f"{plan_only}" if plan_only else
        f"pin {original!r} not in keyed worker registry "
        f"(adapters={adapters}); "
    ) + (
        f"choose an enabled model from {available or ['(none keyed)']}"
    )
    _diag("swarm_model_pin.demote", msg=reason)
    return {
        "pin_fields": {},
        "auto_route": True,
        "requested": original,
        "resolved": "",
        "demoted": True,
        "reason": reason,
        "adapter": "",
    }


def resolve_agentic_model_pin(pin: str) -> tuple[Optional[AgenticModelPin], str]:
    """Resolve an explicit agentic pin without swarm's auto-route demotion."""

    requested = (pin or "").strip()
    if not requested:
        return None, ""

    resolved = resolve_swarm_model_pin(
        requested,
        allowed_adapters=["agentic"],
    )
    if not resolved.get("demoted") and resolved.get("adapter") == "agentic":
        fields = dict(resolved.get("pin_fields") or {})
        provider = str(fields.get("provider") or "").strip().lower()
        model = str(
            fields.get("pinned_adapter_model_name")
            or fields.get("model")
            or ""
        ).strip()
        router_model_id = str(
            fields.get("pinned_model") or resolved.get("resolved") or ""
        ).strip()
        if provider and model and router_model_id:
            return AgenticModelPin(
                requested=requested,
                provider=provider,
                model=model,
                router_model_id=router_model_id,
                reason=str(resolved.get("reason") or "exact"),
                reasoning_effort=str(fields.get("reasoning_effort") or ""),
            ), ""

    available = list_available_agentic_worker_models(limit=8)
    reason = str(resolved.get("reason") or "").strip()
    if not reason:
        reason = f"pin {requested!r} is not available to the agentic adapter"
    hints = ", ".join(available) if available else "(none keyed)"
    return None, f"{reason}. Available agentic models: {hints}"


def resolve_worker_model_pin(pin: str, reasoning_effort: str = "") -> tuple[Optional[AgenticModelPin], str]:
    """Resolve an explicit native CLI pin or a direct provider pin."""
    if not native_cli_for_pin(pin)[0]:
        return resolve_agentic_model_pin(pin)
    resolved = resolve_swarm_model_pin(pin)
    if resolved.get("demoted"):
        return None, str(resolved["reason"])
    fields = resolved["pin_fields"]
    return AgenticModelPin(
        requested=pin, provider="", model=fields["model"],
        router_model_id=resolved["resolved"], adapter=resolved["adapter"],
        reasoning_effort=reasoning_effort,
    ), ""


def codex_worker_payload(payload: dict, *, expects_diff: bool) -> dict:
    """Constrain the official CLI and translate effort to its config key."""
    from .reasoning_effort import DEFAULT_SWARM_REASONING_EFFORT, worker_effort_setting
    out = dict(payload)
    out.pop("provider", None)
    effort = str(out.get("reasoning_effort") or worker_effort_setting()
                 or DEFAULT_SWARM_REASONING_EFFORT)
    out.update(sandbox="workspace-write" if expects_diff else "read-only",
               approval_policy="never", auto_route=False,
               allowed_adapters=["codex"], reasoning_effort=effort,
               extra_args=["-c", f"model_reasoning_effort={effort}"])
    return out


def claude_worker_payload(payload: dict, *, expects_diff: bool) -> dict:
    """The permissions, the time limit and the effort flag of a Claude Code worker."""
    from .reasoning_effort import DEFAULT_SWARM_REASONING_EFFORT, worker_effort_setting
    out = dict(payload)
    out.pop("provider", None)
    effort = str(out.get("reasoning_effort") or worker_effort_setting()
                 or DEFAULT_SWARM_REASONING_EFFORT)
    effort = "low" if effort == "none" else effort  # The program has no lower level.
    out.update(permission_mode="acceptEdits" if expects_diff else "plan",
               auto_route=False, allowed_adapters=["claude-code"], reasoning_effort=effort,
               timeout_seconds=900, extra_args=["--effort", effort])
    return out


def native_worker_payload(adapter: str, payload: dict, *, expects_diff: bool, instruction: str = "") -> dict:
    """The payload for the vendor program ``adapter``.

    ``instruction``: the full text of a read-only worker. These programs read
    ``prompt`` first, and it holds only the goal of the job.
    """
    build = claude_worker_payload if adapter == "claude-code" else codex_worker_payload
    out = build(payload, expects_diff=expects_diff)
    if instruction:
        out["prompt"] = instruction
    return out


def agentic_pin_matches_routed_model(
    pin: Optional[AgenticModelPin],
    routed_model: str,
) -> bool:
    """Fail closed only when the provider reports a different known model."""

    if pin is None or not (routed_model or "").strip():
        return True

    def _normalized(value: str) -> str:
        text = (value or "").strip().lower()
        for prefix in ("agentic/", "claude-code/"):
            text = text[len(prefix):] if text.startswith(prefix) else text
        return text

    served = _normalized(routed_model)
    accepted = {
        _normalized(pin.router_model_id),
        _normalized(f"{pin.provider}/{pin.model}"),
        _normalized(pin.model),
    }
    return any(_same_pin_model(served, name, pin.provider) for name in accepted)
