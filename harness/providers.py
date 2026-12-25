from __future__ import annotations

"""Provider registry for the swappable PILOT.

The pilot is the model the user converses with; it must span whatever provider
keys the user actually has (Anthropic / OpenAI / OpenRouter / DeepSeek / Gemini /
Z.AI / MiniMax / xAI / Nvidia / ...). This module declares each provider's auth +
endpoint + API shape, detects which are available from the environment, and
builds the right thin driver.

PROVENANCE: the provider PROFILE DATA below (env-var names, base URLs, API modes,
aliases) is adapted from the Hermes Agent project's declarative provider profiles
(`providers/` + `plugins/model-providers/`), MIT License, Copyright (c) Nous Research.
We borrow the declarative profile DATA and shape only -- not Hermes's
transport/agent core, which is coupled to its conversation loop and prompt-cache
machinery the bounded pilot does not need. Our transport stays the thin
OpenAICompatDriver / AnthropicDriver already in pmharness/drivers/.

cursor-cli is Marionette-native (no Hermes profile): local `agent` CLI
stream-json + `agent login` and/or CURSOR_API_KEY (the CLI reads that env).
Not CredentialPool bearer rotate.

claude-code is also Marionette-native: local `claude --print` +
`claude auth login` / ~/.claude.json oauthAccount. Distinct from the
Anthropic Messages API key provider. Child processes drop ANTHROPIC_API_KEY.

MIT License text: https://github.com/NousResearch/hermes-agent (LICENSE).
"""

import os
from dataclasses import dataclass
from functools import partial
from typing import Any, Optional

from . import opencode_go as _opencode_go
from . import opencode_zen as _opencode_zen
from .opencode_common import REQUIRED_MAX_OUTPUT_TOKENS

# GLM Coding Plan (subscription credits) vs pay-as-you-go API. Official docs:
# Coding Plan OpenAI Chat Completions must use /api/coding/paas/v4 — the
# general /api/paas/v4 host cannot burn weekly plan credits.
ZAI_CODING_BASE_URL = "https://api.z.ai/api/coding/paas/v4"
ZAI_PAYG_BASE_URL = "https://api.z.ai/api/paas/v4"
ZAI_BASE_URL_ENVS = ("ZAI_BASE_URL", "GLM_BASE_URL")


def zai_resolved_base_url() -> str:
    """Z.AI OpenAI-compat root: env override, else the Coding Plan host."""
    for ev in ZAI_BASE_URL_ENVS:
        override = (os.environ.get(ev) or "").strip()
        if override:
            return override.rstrip("/")
    return ZAI_CODING_BASE_URL


def zai_uses_coding_plan(base_url=None) -> bool:
    """True when the resolved Z.AI URL is the Coding Plan Chat Completions host."""
    url = (base_url or zai_resolved_base_url()).rstrip("/").lower()
    return "/coding/" in url


def ensure_zai_worker_base_url() -> None:
    """Stamp ZAI_BASE_URL so Puppetmaster workers share the pilot host.

    The desktop pin still defaults Z.AI to pay-as-you-go. Setting this env
    (when the user has not already overridden it) points workers at Coding
    Plan credits without waiting for a kernel bump.
    """
    if any((os.environ.get(ev) or "").strip() for ev in ZAI_BASE_URL_ENVS):
        return
    os.environ["ZAI_BASE_URL"] = ZAI_CODING_BASE_URL


@dataclass(frozen=True)
class Provider:
    """Declarative provider profile (data adapted from Hermes, MIT)."""
    name: str
    env_vars: tuple              # candidate API-key env vars, first match wins
    base_url: str
    api_mode: str = "chat_completions"   # chat_completions | responses | codex_responses | anthropic_messages
    aliases: tuple = ()
    display_name: str = ""
    # curated pilot-capable models shown when a live catalog fetch isn't done.
    pilot_models: tuple = ()
    # A cheap vision-capable model on this provider. The vision sidecar uses it
    # to transcribe images with the SAME key the user already configured, so
    # image input works without a dedicated GEMINI/OPENROUTER key. Empty string
    # means this provider has no first-class vision model wired in this rig.
    vision_model: str = ""
    # How this account is billed: "metered" (pay per token), "plan" (a
    # subscription: usage is included, marginal cash $0) or "local". Read it
    # through ``billing``: one provider can hold either kind of credential.
    declared_billing: str = "metered"

    @property
    def billing(self) -> str:
        """Billing of the credential the pilot uses: the one source of truth
        for spend classification (harness.usage_ledger) and the picker."""
        if self.name == "anthropic":
            from .accounts import credential_billing
            return credential_billing(self, self.declared_billing)
        return self.declared_billing

    def _is_disconnected(self) -> bool:
        """True if the user explicitly disconnected this provider. Authoritative
        over the environment -- so a shell-exported key (re-injected by the
        desktop app's login-shell env capture) cannot resurrect a provider the
        user turned off. This is the single source of truth, checked at the key
        lookup itself so every downstream consumer (.available, get_provider_key,
        get_api_key_status, the picker) honors it regardless of scrub timing."""
        try:
            from .keys import get_disconnected
            return self.name in get_disconnected()
        except Exception:
            return False

    def key(self) -> Optional[str]:
        """The first present, non-empty key value across env_vars, or None.
        Returns None for an explicitly-disconnected provider even when its key
        is present in the environment."""
        if self._is_disconnected():
            return None
        if self.name == "bedrock":
            # Bearer OR (access key + secret); never treat a lone access key as
            # configured. Prefer the bearer token for the opaque "key" value.
            try:
                from .keys import bedrock_credential_token
                return bedrock_credential_token()
            except Exception:
                return None
        if self.name == "cursor-cli":
            # Sentinel only: real auth is `agent login` / `agent status`.
            try:
                from .cursor_cli_auth import login_token_if_ready
                return login_token_if_ready()
            except Exception:
                return None
        if self.name == "claude-code":
            try:
                from .claude_cli_auth import login_token_if_ready
                return login_token_if_ready()
            except Exception:
                return None
        for ev in self.env_vars:
            v = os.environ.get(ev, "").strip()
            if v:
                return v
        try:
            from .credential_pool import peek_token, peek_token_for_env
            for ev in self.env_vars:
                tok = peek_token_for_env(ev)
                if tok:
                    return tok
            tok = peek_token(self.name)
            if tok:
                return tok
        except Exception:
            pass
        return None

    def key_env(self) -> Optional[str]:
        if self._is_disconnected():
            return None
        if self.name == "bedrock":
            if (os.environ.get("AWS_BEARER_TOKEN_BEDROCK") or "").strip():
                return "AWS_BEARER_TOKEN_BEDROCK"
            if ((os.environ.get("AWS_ACCESS_KEY_ID") or "").strip()
                    and (os.environ.get("AWS_SECRET_ACCESS_KEY") or "").strip()):
                return "AWS_ACCESS_KEY_ID"
            return None
        if self.name == "cursor-cli":
            return "CURSOR_CLI_LOGIN" if self.key() else None
        if self.name == "claude-code":
            return "CLAUDE_CODE_LOGIN" if self.key() else None
        for ev in self.env_vars:
            if os.environ.get(ev, "").strip():
                return ev
        # Pool-only credentials still need a stable env name for drivers
        # (includes OAuth sibling pools, e.g. xai-oauth for XAI_API_KEY).
        try:
            from .credential_pool import credential_satisfied, has_healthy_credential
            for ev in self.env_vars:
                if credential_satisfied(ev):
                    return ev
            if has_healthy_credential(self.name) and self.env_vars:
                return self.env_vars[0]
        except Exception:
            pass
        return None

    @property
    def available(self) -> bool:
        if self._is_disconnected():
            return False
        if self.name == "local":
            try:
                from .local_model_manager import local_provider_available
                return local_provider_available()
            except Exception:
                return False
        return self.key() is not None

    def resolved_base_url(self) -> str:
        """Wire root for this provider, honoring Z.AI Coding Plan overrides."""
        if self.name == "zai":
            return zai_resolved_base_url()
        return self.base_url

# ── Provider profiles (data adapted from Hermes model-provider plugins, MIT) ──
# OpenRouter intentionally first: one key fans out to the whole open field.
PROVIDERS = (
    Provider(
        name="openrouter", aliases=("or",),
        env_vars=("OPENROUTER_API_KEY",),
        base_url="https://openrouter.ai/api/v1",
        api_mode="chat_completions", display_name="OpenRouter",
        pilot_models=("z-ai/glm-5.2",
                      "deepseek/deepseek-v4-pro", "moonshotai/kimi-k3",
                      "anthropic/claude-opus-4.8", "openai/gpt-5.6-sol",
                      "openai/gpt-5.6-terra", "openai/gpt-5.5"),
        vision_model="qwen/qwen3-vl-30b-a3b-instruct",
    ),
    Provider(
        name="anthropic", aliases=("claude",),
        env_vars=("ANTHROPIC_API_KEY", "ANTHROPIC_TOKEN"),
        base_url="https://api.anthropic.com",
        api_mode="anthropic_messages", display_name="Anthropic",
        # Older ids stay after the 5.5 family: saved bare pilot names
        # resolve against this list, and the API still serves them.
        pilot_models=("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
                      "claude-fable-5-1", "claude-opus-4-8", "claude-sonnet-4-5",
                      "claude-haiku-4-5"),
        vision_model="claude-haiku-5-5",
    ),
    Provider(
        name="openai", aliases=("oai",),
        env_vars=("OPENAI_API_KEY",),
        base_url="https://api.openai.com/v1",
        api_mode="responses", display_name="OpenAI",
        # GPT-5.6 Sol/Terra/Luna (GA 2026-07-09). Some accounts still see
        # limited-preview 404 until OpenAI finishes rollout; live probe
        # via model_fetch still wins when /v1/models lists them.
        pilot_models=(
            "gpt-5.6-sol",
            "gpt-5.6-terra",
            "gpt-5.6-luna",
            "gpt-5.5",
            "gpt-5.4",
            "gpt-5.4-mini",
        ),
        vision_model="gpt-5.6-luna",
    ),
    Provider(
        name="openai-codex", aliases=("codex-plan", "chatgpt-codex"),
        env_vars=("OPENAI_CODEX_TOKEN",),
        base_url="https://chatgpt.com/backend-api/codex",
        api_mode="codex_responses", display_name="ChatGPT Codex (OAuth)",
        # ChatGPT Codex OAuth catalog (Hermes-aligned). Live fetch from
        # chatgpt.com/backend-api/codex/models wins when signed in. Do NOT list
        # gpt-5.6-*-pro here: ChatGPT accounts reject those ids with HTTP 400
        # ("not supported when using Codex with a ChatGPT account"). Luna Max
        # is gpt-5.6-luna + reasoning_effort=max, never luna-pro.
        pilot_models=(
            "gpt-5.6-sol",
            "gpt-5.6-terra",
            "gpt-5.6-luna",
            "gpt-5.5",
            "gpt-5.4",
            "gpt-5.4-mini",
            "gpt-5.3-codex",
            "gpt-5.3-codex-spark",
            "o3",
            "o4-mini",
        ),
        vision_model="gpt-5.4",
        declared_billing="plan",
    ),
    # Claude Code CLI plan pilot. Distinct from the Anthropic Messages API
    # key provider. Availability = `claude` binary + oauthAccount login.
    Provider(
        name="claude-code", aliases=("claude-cli", "claude-max"),
        env_vars=("CLAUDE_CODE_LOGIN",),
        base_url="",
        api_mode="claude_cli", display_name="Claude Code (Max)",
        pilot_models=(
            "claude-opus-5-5",
            "claude-sonnet-5-5",
            "claude-haiku-5-5",
            "claude-fable-5-1",
            "claude-opus-5",
            "claude-opus-4-8",
            "claude-sonnet-4-5",
            "claude-haiku-4-5",
            "claude-opus-4-6",
        ),
        vision_model="claude-sonnet-5-5",
        declared_billing="plan",
    ),
    # Cursor Agent CLI plan pilot. Distinct from platform which('cursor') and
    # from CURSOR_API_KEY credential pools. Availability = agent binary + login.
    Provider(
        name="cursor-cli", aliases=("cursor-agent",),
        env_vars=("CURSOR_CLI_LOGIN",),
        base_url="",
        api_mode="cursor_cli", display_name="Cursor CLI (plan)",
        pilot_models=(
            "composer-2.5",
            "composer-2.5-fast",
            "cursor-grok-4.6-high",
            "cursor-grok-4.6-high-fast",
            "cursor-grok-4.6-medium",
            "cursor-grok-4.6-low",
            "cursor-grok-4.5-high",
            "cursor-grok-4.5-high-fast",
            "cursor-grok-4.5-medium",
            "cursor-grok-4.5-low",
            "claude-opus-5-high",
            "claude-opus-5-high-fast",
            "claude-opus-5-thinking-high",
            "claude-opus-5-thinking-high-fast",
            "claude-opus-4-8-thinking-high",
            "claude-opus-4-8-high",
            "gpt-5.5-high",
            "gpt-5.6-sol-medium",
            "gpt-5.4-high",
            "claude-4.5-sonnet-thinking",
            "claude-4.5-sonnet",
            "sonnet-4",
            "sonnet-4-thinking",
            "gpt-5",
            "composer-1",
        ),
        declared_billing="plan",
    ),
    Provider(
        name="nous", aliases=("nousresearch",),
        env_vars=("NOUS_API_KEY",),
        base_url="https://inference-api.nousresearch.com/v1",
        api_mode="chat_completions", display_name="Nous Portal (OAuth)",
        pilot_models=("Hermes-3-Llama-3.1-70B", "Hermes-4-70B"),
        declared_billing="plan",
    ),
    Provider(
        name="gemini", aliases=("google", "google-gemini"),
        env_vars=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_mode="gemini_native", display_name="Google Gemini",
        # use -latest aliases so the picker tracks Google's current models
        # without pinning a version that may rotate out.
        pilot_models=("gemini-3.5-flash", "gemini-flash-latest", "gemini-pro-latest"),
        vision_model="gemini-flash-latest",
    ),
    Provider(
        name="deepseek", aliases=("deepseek-chat",),
        env_vars=("DEEPSEEK_API_KEY",),
        base_url="https://api.deepseek.com/v1",
        api_mode="chat_completions", display_name="DeepSeek",
        pilot_models=("deepseek-chat", "deepseek-reasoner"),
    ),
    Provider(
        name="zai", aliases=("glm", "z-ai", "zhipu"),
        env_vars=("GLM_API_KEY", "ZAI_API_KEY", "Z_AI_API_KEY"),
        base_url=ZAI_CODING_BASE_URL,
        api_mode="chat_completions", display_name="Z.AI (GLM)",
        pilot_models=("glm-5.3", "glm-5.2", "glm-4.7-flash"),
    ),
    Provider(
        name="minimax", aliases=("mini-max",),
        env_vars=("MINIMAX_API_KEY",),
        base_url="https://api.minimax.io/anthropic",
        api_mode="anthropic_messages", display_name="MiniMax",
        pilot_models=("MiniMax-M3", "MiniMax-M2.7"),
    ),
    Provider(
        name="xai", aliases=("grok", "x-ai"),
        env_vars=("XAI_API_KEY",),
        base_url="https://api.x.ai/v1",
        api_mode="chat_completions", display_name="xAI Grok",
        pilot_models=("grok-4.6", "grok-4.6-fast", "grok-4", "grok-4-fast"),
        vision_model="grok-4.6",
    ),
    Provider(
        name="nvidia", aliases=("nvidia-nim",),
        env_vars=("NVIDIA_API_KEY",),
        base_url="https://integrate.api.nvidia.com/v1",
        api_mode="chat_completions", display_name="NVIDIA NIM",
        pilot_models=("qwen/qwen3-coder-480b", "deepseek-ai/deepseek-v3.1"),
    ),
    # OpenCode Go: one subscription key, a flat model namespace, and a wire
    # protocol that changes per model -- see harness.opencode_go for the
    # endpoint table and the curated fallback catalog. Listed after the direct
    # vendors so a bare 'glm-5.2' / 'deepseek-v4-flash' still resolves to the
    # vendor's own API when the user has that key too.
    Provider(
        name="opencode-go", aliases=("opencode_go", "opencode-go-sub"),
        env_vars=(_opencode_go.API_KEY_ENV,),
        base_url=_opencode_go.BASE_URL,
        api_mode="opencode_go", display_name="OpenCode Go",
        pilot_models=_opencode_go.CURATED_MODELS,
        declared_billing="plan",
    ),
    # OpenCode Zen: same account key can list both catalogs, but Settings
    # identity and the live /models host stay separate from Go.
    Provider(
        name="opencode-zen", aliases=("opencode_zen", "zen"),
        env_vars=_opencode_zen.API_KEY_ENVS,
        base_url=_opencode_zen.BASE_URL,
        api_mode="opencode_zen", display_name="OpenCode Zen",
        pilot_models=_opencode_zen.CURATED_FREE_MODELS,
    ),
    # AWS Bedrock: auth is multi-env (bearer OR access-key pair + region).
    # Interactive pilot uses BedrockDriver (puppetmaster.bedrock.bedrock_chat);
    # Marionette stores credentials and injects AWS_* / BEDROCK_* into the env.
    Provider(
        name="local", aliases=("llama-cpp", "llamacpp", "local-llm"),
        env_vars=("LOCAL_MODEL_API_KEY", "LLAMA_CPP_API_KEY"),
        base_url="",
        api_mode="chat_completions", display_name="Local",
        pilot_models=(),
        declared_billing="local",
    ),
    Provider(
        name="bedrock", aliases=("aws-bedrock", "aws"),
        env_vars=("AWS_BEARER_TOKEN_BEDROCK", "AWS_ACCESS_KEY_ID"),
        base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
        api_mode="bedrock", display_name="AWS Bedrock",
        pilot_models=(
            # Curated fallback only — live ListFoundationModels/ListInferenceProfiles
            # replaces this when AWS creds work (see harness.model_fetch).
            "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
            "us.anthropic.claude-haiku-4-5-20251001-v1:0",
            "amazon.nova-micro-v1:0",
            "amazon.nova-lite-v1:0",
            "deepseek.v3.2",
            "zai.glm-4.7-flash",
            "moonshotai.kimi-k2.5",
            "qwen.qwen3-coder-30b-a3b-v1:0",
            "meta.llama3-1-8b-instruct-v1:0",
            "mistral.mistral-7b-instruct-v0:2",
            "minimax.minimax-m2.5",
        ),
    ),
)

_BY_NAME = {p.name: p for p in PROVIDERS}
for _p in PROVIDERS:
    for _a in _p.aliases:
        _BY_NAME.setdefault(_a, _p)


def get_provider(name: str) -> Optional[Provider]:
    return _BY_NAME.get((name or "").lower())


def available_providers() -> list:
    """Providers with a usable key in the current environment, EXCLUDING any the
    user explicitly disconnected (authoritative over a shell-exported key)."""
    try:
        from .keys import get_disconnected
        disconnected = get_disconnected()
    except Exception:
        disconnected = set()
    seen = set()
    out = []
    for p in PROVIDERS:
        if p.name in seen:
            continue
        if p.name in disconnected:
            continue
        if p.available:
            out.append(p)
            seen.add(p.name)
    return out


def available_pilots() -> list:
    """[(provider_name, model)] for every provider that has a key, as
    'provider:model' picker entries. OpenRouter expands its open field."""
    entries = []
    for p in available_providers():
        for m in p.pilot_models:
            entries.append(f"{p.name}:{m}")
        # Honor an explicit BEDROCK_MODEL_ID as an extra pilot entry when set.
        if p.name == "bedrock":
            extra = (os.environ.get("BEDROCK_MODEL_ID") or "").strip()
            if not extra:
                try:
                    from .keys import get_bedrock_status
                    extra = (get_bedrock_status().get("model_id") or "").strip()
                except Exception:
                    extra = ""
            if extra:
                spec = f"bedrock:{extra}"
                if spec not in entries:
                    entries.append(spec)

    # NOTE: MoA presets are deliberately NOT offered as pilots. MoA is a
    # planner/review virtual model (Mixture-of-Agents) and cannot act as the
    # tool-calling executor -- selecting it as the pilot produced a hard runtime
    # error ("MoA is a planner/review virtual-model and cannot be used as the
    # tool-calling executor"). It remains usable where a planner/reviewer fits,
    # just not as the interactive driver.
    return entries


def _finalize_driver(driver):
    """Optional cassette record/replay wrapper (HARNESS_CASSETTE_MODE)."""
    from pmharness.drivers.cassette import maybe_wrap_cassette

    return maybe_wrap_cassette(driver)


def resolve_bare_model(model: str) -> tuple:
    """Deterministic provider for a BARE model id (no 'provider:' prefix).

    Resolution is CANONICAL, not key-order-dependent: the first candidate in
    PROVIDERS declaration order that serves the model wins, with one stable
    preference (openai-codex over openai for a shared id). Transient key
    presence never reroutes an id to a different backend across sessions --
    when the canonical provider is not currently keyed we FAIL LOUDLY with the
    provider to enable instead of silently falling back (e.g. to OpenRouter).
    Returns (provider, model) and raises ProviderError when nothing serves it.
    """
    candidates = [p for p in PROVIDERS if model in p.pilot_models]
    if not candidates:
        return (None, model)
    for preferred in ("openai-codex",):
        for p in candidates:
            if p.name == preferred:
                return (p, model)
    return (candidates[0], model)


_UNLIMITED_MAX_TOKENS = frozenset({"0", "off", "none", "unlimited"})
_REQUIRED_MAX_TOKENS_FALLBACK = REQUIRED_MAX_OUTPUT_TOKENS


# Room for the answer after a forced end of thinking. A request that omits
# max_tokens gets the server's own output limit, which can be smaller than the
# reasoning budget (Bonsai's launcher used 24576 while clients sent 40960), so
# the reply was cut off inside its thinking.
REASONING_ANSWER_HEADROOM = 4096


_LOCAL_NOT_USABLE = "local endpoint %r is not usable. Start the managed server or save an external endpoint."


def local_output_limit(max_tokens: Optional[int], sampling: dict) -> Optional[int]:
    """The output limit for a local request that carries a reasoning budget.

    An explicit limit (HARNESS_MAX_TOKENS or a session goal cap) is the
    user's and stays. Otherwise the limit covers the budget plus the answer.
    """
    budget = sampling.get("reasoning_budget_tokens")
    if max_tokens is not None or type(budget) is not int or budget <= 0:
        return max_tokens
    return budget + REASONING_ANSWER_HEADROOM


def requested_max_output_tokens() -> Optional[int]:
    """HARNESS_MAX_TOKENS as a request-time ceiling.

    None means omit ``max_tokens`` on hosts that allow it. The factory default
    lets the provider choose its model-specific output limit; APIs that require
    a field receive ``_REQUIRED_MAX_TOKENS_FALLBACK`` instead.
    """
    raw = (os.environ.get("HARNESS_MAX_TOKENS") or "").strip()
    if not raw:
        return None
    if raw.lower() in _UNLIMITED_MAX_TOKENS:
        return None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return n


def _goal_output_token_cap(session: Optional[Any]) -> Optional[int]:
    if session is None:
        return None
    try:
        goal = getattr(session, "_session_goal", None)
        cap = getattr(goal, "output_token_cap", None) if goal is not None else None
        if isinstance(cap, int) and cap > 0:
            return cap
    except Exception:
        return None
    return None


def effective_max_output_tokens(session: Optional[Any] = None) -> Optional[int]:
    """Tighter of HARNESS_MAX_TOKENS and SessionGoal.output_token_cap."""
    caps = [
        cap
        for cap in (requested_max_output_tokens(), _goal_output_token_cap(session))
        if isinstance(cap, int) and cap > 0
    ]
    if not caps:
        return None
    return min(caps)


def apply_session_output_cap(session: Optional[Any]) -> Optional[int]:
    """Stamp the live pilot max_tokens for this request. Best-effort.

    Remembers the factory ceiling on first call so a later None cap
    (cleared goal, no HARNESS_MAX_TOKENS) can restore it instead of
    leaving a tighter stamp behind.
    """
    try:
        if session is None:
            return None
        pilot = session.pilot
        if not hasattr(pilot, "_factory_max_tokens"):
            pilot._factory_max_tokens = getattr(pilot, "max_tokens", None)
        cap = effective_max_output_tokens(session)
        if cap is None:
            pilot.max_tokens = getattr(pilot, "_factory_max_tokens", None)
            return None
        pilot.max_tokens = cap
        return cap
    except Exception:
        return None


def _required_max_tokens(max_tokens: Optional[int]) -> int:
    """APIs that reject a missing ceiling get a high fallback, not a silent 0."""
    if max_tokens is None:
        return _REQUIRED_MAX_TOKENS_FALLBACK
    try:
        n = int(max_tokens)
    except (TypeError, ValueError):
        return _REQUIRED_MAX_TOKENS_FALLBACK
    return n if n > 0 else _REQUIRED_MAX_TOKENS_FALLBACK


def build_pilot(spec: str, *, max_tokens: int | None = None):
    """Build a thin driver for a pilot spec.

    spec forms:
      'provider:model'  -> explicit provider + model (e.g. 'anthropic:claude-opus-4-8')
      'model'           -> resolved against the first available provider whose
                           pilot_models contains it, else OpenRouter slug.
    Returns a driver exposing .complete(prompt, system=...). Transport is OURS
    (pmharness drivers); only the routing DATA is Hermes-derived.
    """
    # Optional output-token ceiling. The factory default omits it where the API
    # allows so reasoning and tool-call JSON are not cut off by Marionette.
    # Providers that require a field receive a 32K fallback below.
    if max_tokens is None:
        max_tokens = requested_max_output_tokens()
    # "anthropic: claude-opus-4-8" means "anthropic:claude-opus-4-8".
    spec = ":".join(part.strip() for part in spec.split(":", 1))
    if not spec:
        raise ProviderError("No model is selected. Pick a model in the model menu.")

    preset_name = spec
    if spec.startswith("moa:"):
        preset_name = spec[4:]

    try:
        from pmharness.registry import load_catalog
        moa_presets = load_catalog().get("moa_presets", {})
    except Exception:
        moa_presets = {}

    if preset_name in moa_presets or spec.startswith("moa-") or preset_name.startswith("moa-"):
        if not os.environ.get("OPENROUTER_API_KEY", "").strip():
            raise ProviderError(
                f"no provider key available for pilot {spec!r}. Set: OPENROUTER_API_KEY"
            )
        from pmharness.registry import build as registry_build
        return _finalize_driver(registry_build(preset_name, reach="openrouter"))

    from pmharness.drivers.openai_compat import OpenAICompatDriver
    from pmharness.drivers.anthropic import AnthropicDriver

    provider = None
    model = spec
    if ":" in spec:
        pname, rest = spec.split(":", 1)
        provider = get_provider(pname)
        # An unknown prefix is part of a bare slug (e.g. OpenRouter ':free').
        if provider is not None:
            model = rest
    if provider is None:
        # Resolve a bare model name against the CANONICAL provider table (see
        # resolve_bare_model): stable winner independent of which keys happen
        # to be present, so the same spec never silently lands on a different
        # backend (or an OpenRouter fallback) between sessions.
        canonical, model = resolve_bare_model(model)
        if canonical is not None:
            if not canonical.available:
                raise ProviderError(
                    f"pilot {spec!r} resolves to {canonical.display_name} "
                    f"(canonical provider for model {model!r}), but no key is "
                    f"configured. Set: {' or '.join(canonical.env_vars)}. "
                    "Marionette does not silently reroute an explicit selection."
                )
            provider = canonical
    if provider is None:
        # last resort: OpenRouter (one key, whole field) if present.
        # Translate a catalog short-name (e.g. "glm-5.2") to its real
        # OpenRouter slug so we don't send an invalid model ID.
        provider = get_provider("openrouter")
        if provider is not None and "/" not in model:
            try:
                from pmharness.registry import _entry as _cat_entry
                slug = _cat_entry(model).get("openrouter")
                if slug:
                    model = slug
            except Exception:
                pass
    if provider is not None and provider.name == "local" and not provider.available:
        raise ProviderError(_LOCAL_NOT_USABLE % spec)
    if provider is None or not provider.available:
        raise ProviderError(
            f"no provider key available for pilot {spec!r}. Set one of: "
            + ", ".join(sorted({ev for p in PROVIDERS for ev in p.env_vars}))
        )

    key_env = provider.key_env() or ""
    if provider.api_mode == "gemini_native":
        from pmharness.drivers.gemini import (
            GEMINI_BASE_URL_ENV, GeminiDriver, native_base_url, thinking_level,
        )
        from .reasoning_effort import endpoint_reasoning_effort

        burl = provider.base_url
        kwargs = {"thinking_level": thinking_level(endpoint_reasoning_effort())}
        override = os.environ.get(GEMINI_BASE_URL_ENV, "").strip()
        if override:
            kwargs["base_url"] = native_base_url(override)
        elif burl and burl.rstrip("/").endswith("v1beta"):
            kwargs["base_url"] = burl
        return _finalize_driver(
            GeminiDriver(name=spec, model=model, api_key_env=key_env, max_tokens=max_tokens, **kwargs)
        )

    if provider.api_mode == "anthropic_messages":
        # AnthropicDriver appends /messages, so the base must end in the version
        # segment (.../v1 for Anthropic native, .../anthropic for MiniMax).
        burl = provider.base_url
        if burl.rstrip("/").endswith("anthropic.com"):
            burl = burl.rstrip("/") + "/v1"
        return _finalize_driver(
            AnthropicDriver(name=spec, model=model, base_url=burl,
                            api_key_env=key_env, max_tokens=_required_max_tokens(max_tokens))
        )
    if provider.api_mode == "opencode_go":
        # Go's protocol is per model, not per provider: the driver (and the
        # output ceiling) come from the endpoint table, not this profile.
        driver = _opencode_go.build_driver(
            spec=spec,
            model=model,
            api_key_env=key_env or _opencode_go.API_KEY_ENV,
            max_tokens=max_tokens,
            base_url=provider.base_url,
        )
        if isinstance(driver, OpenAICompatDriver):
            driver.effort_fields = partial(_opencode_go.reasoning_body_extras, go_relay=True)
        return _finalize_driver(driver)
    if provider.api_mode == "opencode_zen":
        return _finalize_driver(
            _opencode_zen.build_driver(
                spec=spec,
                model=model,
                api_key_env=key_env or _opencode_zen.API_KEY_ENV,
                max_tokens=max_tokens,
                base_url=provider.base_url,
            )
        )
    if provider.api_mode == "bedrock":
        from pmharness.drivers.bedrock import BedrockDriver
        return _finalize_driver(
            BedrockDriver(name=spec, model=model, max_tokens=max_tokens)
        )
    if provider.api_mode in ("codex_responses", "responses"):
        from pmharness.drivers.codex_responses import CodexResponsesDriver
        default_key_env = (
            "OPENAI_CODEX_TOKEN"
            if provider.api_mode == "codex_responses"
            else "OPENAI_API_KEY"
        )
        return _finalize_driver(
            CodexResponsesDriver(
                name=spec,
                model=model,
                base_url=provider.base_url,
                api_key_env=key_env or default_key_env,
                max_tokens=max_tokens,
                chatgpt_backend=(provider.api_mode == "codex_responses"),
            )
        )
    if provider.api_mode == "claude_cli":
        cwd = (os.environ.get("HARNESS_REPO") or "").strip() or None
        from pmharness.drivers.claude_cli import ClaudeCliDriver
        return _finalize_driver(
            ClaudeCliDriver(
                name=spec, model=model, max_tokens=max_tokens, cwd=cwd,
            )
        )
    if provider.api_mode == "cursor_cli":
        # Workspace trust / --workspace follow the open project (HARNESS_REPO).
        cwd = (os.environ.get("HARNESS_REPO") or "").strip() or None
        # ACP is opt-in (HARNESS_CURSOR_ACP=1) and only for auto/empty.
        # Explicit picker models always use --print --model so served
        # identity can be verified. ACP does not pin or report the model.
        from pmharness.drivers.cursor_acp import CursorAcpDriver, cursor_acp_enabled
        if cursor_acp_enabled(model):
            return _finalize_driver(
                CursorAcpDriver(
                    name=spec, model=model, max_tokens=max_tokens, cwd=cwd,
                )
            )
        from pmharness.drivers.cursor_cli import CursorCliDriver
        return _finalize_driver(
            CursorCliDriver(
                name=spec, model=model, max_tokens=max_tokens, cwd=cwd,
            )
        )
    extra_body = None
    effort_fields = None
    bare = (model or "").lower().replace("_", "-")
    if any(tok in bare for tok in ("glm-5.3", "glm-5-3", "glm-5p3")):
        effort_fields = _opencode_go.reasoning_body_extras
        extra_body = _opencode_go.reasoning_body_extras(model) or None
    timeout = 90
    base_url = provider.resolved_base_url()
    driver_name = spec
    if provider.name == "local":
        from .local_model_manager import get_manager
        from .keys import get_env_var_for_reach
        full_spec = spec if spec.startswith("local:") else "local:%s" % model
        manager = get_manager()
        resolved = manager.resolve_spec(full_spec)
        if not resolved or not resolved.get("base_url"):
            raise ProviderError(
                _LOCAL_NOT_USABLE
                % full_spec
            )
        base_url = resolved["base_url"]
        model = resolved.get("model") or model
        timeout = int(resolved.get("timeout") or 600)
        secret_reach = resolved.get("secret_reach") or "local"
        try:
            from .keys import hydrate_reach_key
            hydrate_reach_key(secret_reach)
        except Exception:
            pass
        key_env = get_env_var_for_reach(secret_reach) or key_env or "LOCAL_MODEL_API_KEY"
        vendor = str(resolved.get("vendor") or "")
        if vendor == "llama.cpp":
            # Marionette runs every tool itself. A llama.cpp front with its own tool loop (the Bonsai layer offers
            # a sandboxed run_python to requests without tools: compaction, wiki, side calls) would answer from its
            # sandbox, not the repo. llama-server ignores the field.
            extra_body = {"code_interpreter": False, **(extra_body or {})}
        sampling = resolved.get("sampling") or {}
        if sampling:
            extra_body = {**(extra_body or {}), **sampling}
        from .reasoning_effort import endpoint_reasoning_effort
        effort = endpoint_reasoning_effort()
        if effort:
            extra_body = {**(extra_body or {}), "reasoning_effort": effort}
        max_tokens = local_output_limit(max_tokens, sampling)
        if vendor == "llama.cpp":
            driver_name = "llama-cpp:%s" % model
        requires_key = bool(resolved.get("requires_key"))
        if requires_key:
            # Live env after hydrate only. Persisted has_key is stale metadata
            # once the secret is cleared or hydration fails.
            have_key = bool(os.environ.get(key_env, "").strip())
            if not have_key:
                raise ProviderError(
                    "public local endpoint %r requires an API key" % full_spec
                )
        driver_type = OpenAICompatDriver
        managed_options = {}
        if resolved.get("managed_owned"):
            from .managed_local_driver import ManagedLocalDriver
            driver_type = ManagedLocalDriver
            managed_options = {"manager": manager, "spec": full_spec}
        return _finalize_driver(
            driver_type(
                **managed_options,
                name=driver_name,
                model=model,
                base_url=base_url,
                api_key_env=key_env,
                max_tokens=max_tokens,
                extra_body=extra_body,
                timeout=timeout,
                vendor=vendor,
                allow_keyless=not requires_key,
            )
        )
    driver = OpenAICompatDriver(
        name=driver_name,
        model=model,
        base_url=base_url,
        api_key_env=key_env,
        max_tokens=max_tokens,
        extra_body=extra_body,
        timeout=timeout,
    )
    driver.effort_fields = effort_fields
    return _finalize_driver(driver)


def build_doctor_driver(spec: str, *, reach: str = ""):
    """Build a driver for doctor/diagnostics health checks.

    Stub drivers stay on the eval registry; everything else uses build_pilot so
    catalog-unknown OpenRouter slugs the live loop accepts are not KeyError'd.
    """
    if spec.startswith("stub"):
        from pmharness import registry as reg

        return reg.build(spec)
    return build_pilot(spec)


class ProviderError(RuntimeError):
    pass
