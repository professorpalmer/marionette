from __future__ import annotations

"""AnthropicDriver: Claude's native Messages API (/v1/messages) is NOT
OpenAI-compatible (different auth header, request shape, and response shape), so
it gets a dedicated driver. stdlib-only. Key read from env at call time.
"""

import json
import os
import re
import subprocess
import time
import urllib.request
import urllib.error
import copy

from . import http_pool
from .request_boundary import http_request
from .reasoning_envelope import capture_reasoning, replay_reasoning
from .cache_refresh import CacheRefreshDriver, cache_foreground
from .base import (
    http_error_excerpt, tool_result_content, tool_result_semantics, DriverResponse, SYSTEM_PROMPT,
    stream_with_length_continue,
)
from .prompt_cache import (
    _can_carry_marker,
    _mark_content_block,
    _tool_schema_can_carry,
    cache_control as _cache_control,
    history_cache_carriers,
    prompt_cache_enabled,
)
from .retry import with_retry
from pmharness.reasoning import extract_reasoning, strip_think_blocks
from .metering import metered
from .tool_args import settle_tool_arguments


# OAuth requests identify as Claude Code. The API refuses a model to a client
# older than it requires (error_code claude_code_version_too_old), so send the
# installed CLI version, never below this floor.
_CLAUDE_CODE_VERSION_FLOOR = "2.1.283"
_claude_code_version: str | None = None
# A Claude Max OAuth token gets HTTP 429 "Error" unless the first system
# block is this identity (same token and headers return 200 with it).
_CLAUDE_CODE_IDENTITY = "You are Claude Code, Anthropic's official CLI for Claude."
_REQUIRED_VERSION_RE = re.compile(r"version (\d+\.\d+\.\d+) or newer is required")


# Opus 5.6 and Sonnet 5.6 send no thinking text while they think. With this beta
# their empty events carry a token estimate, so the live line can show progress.
_TOKEN_COUNT_BETA = "thinking-token-count-2026-05-13"
# The addresses that refused it. Each step sends with a new driver, so the class cannot keep this.
_TOKEN_COUNT_REFUSED: set = set()
_LIFE_NOTICE_SEC = 2.0


class _SignOfLife:
    """Status lines for the stream events that carry nothing to show.

    A model that thinks, or that writes a long tool input, sends such events for
    a long time. Without a line the reply looks stopped, and after 5 minutes the
    send loop ends it as stuck.
    """

    def __init__(self, on_wait_notice) -> None:
        self._notify = on_wait_notice
        self._last: float | None = None
        self._thinking = 0
        self._input = 0
        self._block: int | None = None

    def thinking(self, delta: dict) -> None:
        tokens = delta.get("estimated_tokens")
        if isinstance(tokens, (int, float)) and tokens > 0:
            self._thinking += int(tokens)
        self._show("Thinking", self._thinking, "tokens")

    def tool_input(self, piece: str, block: int = 0) -> None:
        if block != self._block:
            # The time starts again with each call: a short input needs no line.
            self._block, self._input, self._last = block, 0, time.monotonic()
        self._input += len(piece)
        self._show("Writing the tool input", self._input, "characters")

    def _show(self, what: str, count: int, unit: str) -> None:
        now = time.monotonic()
        if self._notify is None or (self._last is not None and now - self._last < _LIFE_NOTICE_SEC):
            return
        self._last = now
        self._notify(f"{what}, about {count:,} {unit}" if count else what)


def _version_key(version: str) -> tuple:
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def claude_code_version() -> str:
    """The Claude Code version for OAuth headers: installed CLI or the floor."""
    global _claude_code_version
    if _claude_code_version is None:
        installed = ""
        try:
            from harness.claude_cli_auth import resolve_claude_binary
            binary = resolve_claude_binary()
            if binary:
                out = subprocess.run([binary, "--version"], capture_output=True,
                                     text=True, timeout=10).stdout
                match = re.match(r"\s*(\d+\.\d+\.\d+)", out or "")
                installed = match.group(1) if match else ""
        except Exception:
            installed = ""
        _claude_code_version = max([_CLAUDE_CODE_VERSION_FLOOR, installed or _CLAUDE_CODE_VERSION_FLOOR],
                                   key=_version_key)
    return _claude_code_version


def adopt_required_claude_code_version(detail: str) -> bool:
    """Take the version a ``claude_code_version_too_old`` error names. True when it is newer."""
    global _claude_code_version
    match = _REQUIRED_VERSION_RE.search(detail or "")
    if not match or _version_key(match.group(1)) <= _version_key(claude_code_version()):
        return False
    _claude_code_version = match.group(1)
    return True


def _text_blocks(text) -> list:
    """One text block, or none: the Messages API refuses a blank text block."""
    text = text if isinstance(text, str) else str(text or "")
    return [{"type": "text", "text": text}] if text.strip() else []


def without_thinking(body: dict) -> dict:
    """The same request with no thinking block in its history.

    A Claude model refuses a thinking block whose earlier messages, tools or
    system prompt changed after it wrote the block ("bound to a different
    conversation"). Leaving out all of them is always allowed.
    """
    messages = []
    for message in body.get("messages") or []:
        content = message.get("content")
        if isinstance(content, list):
            content = [b for b in content if not (
                isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"))]
            if not content:
                continue
            message = {**message, "content": content}
        messages.append(message)
    return {**body, "messages": messages}


def with_claude_code_identity(body: dict) -> dict:
    """The same request with the system prompt led by the Claude Code identity."""
    identity = {"type": "text", "text": _CLAUDE_CODE_IDENTITY}
    system = body.get("system") or []
    if isinstance(system, str):
        system = [{"type": "text", "text": system}]
    if system[:1] == [identity]:
        return body
    return {**body, "system": [identity, *system]}


def _for_credential(body: dict, headers: dict) -> dict:
    """*body* for the credential in *headers*. The pool can give a sign-in
    token after the body was built for an API key."""
    return with_claude_code_identity(body) if "Authorization" in headers else body


def _refused_thinking_history(code: int, detail: str) -> bool:
    return code == 400 and "bound to a different conversation" in (detail or "").lower()


def _openai_user_content_to_anthropic(content) -> list:
    """Map OpenAI-shaped user content (str or multimodal list) to Anthropic blocks."""
    if isinstance(content, list):
        blocks = []
        for part in content:
            if not isinstance(part, dict):
                continue
            ptype = part.get("type")
            if ptype == "text":
                blocks.extend(_text_blocks(part.get("text")))
            elif ptype == "image_url":
                url = ""
                image = part.get("image_url")
                if isinstance(image, dict):
                    url = str(image.get("url") or "")
                elif isinstance(image, str):
                    url = image
                if url.startswith("data:") and ";base64," in url:
                    header, b64 = url.split(";base64,", 1)
                    media = header[5:] if header.startswith("data:") else "image/png"
                    blocks.append({
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media or "image/png",
                            "data": b64,
                        },
                    })
            elif ptype == "image" and isinstance(part.get("source"), dict):
                blocks.append(part)
        return blocks
    return _text_blocks(content)


def _image_after_tool_result(prev_blocks: list, blocks: list) -> bool:
    """True when *blocks* carry an image and would join a tool_result turn.

    Such a turn stays a separate user message (the API combines consecutive
    user turns). The Qwen relay on OpenCode Go drops an image that shares a
    user turn with tool_result blocks, so a mid-turn image steer was lost.
    """
    return (any(b.get("type") == "image" for b in blocks)
            and any(b.get("type") == "tool_result" for b in prev_blocks))


def _anthropic_usage_fields(usage: dict | None) -> dict:
    """Normalize Anthropic usage into inclusive prompt totals + TTL write splits.

    Anthropic reports a *disjoint* partition:
      input_tokens + cache_creation_input_tokens + cache_read_input_tokens
    Our session cost meters expect an inclusive ``tokens_in`` (sum of all three)
    with cache read/write peeled back out at their published multipliers.

    Measured cache-read / cache-write totals stay provider-only (never invented
    when those fields are absent). When ``cache_creation`` TTL splits are
    omitted, we still infer 5m/1h for cost estimation, but stamp
    ``cache_write_ttl_basis="inferred"`` so meters do not treat the split as
    provider-measured.
    """
    usage = usage or {}
    uncached = int(usage.get("input_tokens", 0) or 0)
    # Only credit write/read when the provider actually reported the field.
    # Missing keys stay 0 (provider-absent), not locally invented.
    cache_write = (
        int(usage.get("cache_creation_input_tokens") or 0)
        if "cache_creation_input_tokens" in usage
        else 0
    )
    cache_read = (
        int(usage.get("cache_read_input_tokens") or 0)
        if "cache_read_input_tokens" in usage
        else 0
    )
    creation = usage.get("cache_creation")
    if not isinstance(creation, dict):
        creation = {}
    write_5m = int(creation.get("ephemeral_5m_input_tokens", 0) or 0)
    write_1h = int(creation.get("ephemeral_1h_input_tokens", 0) or 0)
    if write_5m or write_1h:
        ttl_basis = "provider"
    elif cache_write:
        # API omitted the TTL breakdown -- infer from our request default
        # (HARNESS_ANTHROPIC_CACHE_TTL, default 1h) for cost estimation only.
        ttl = (os.environ.get("HARNESS_ANTHROPIC_CACHE_TTL") or "1h").strip().lower()
        if ttl in ("5m", "5min", "off", "0", "false", "no"):
            write_5m = cache_write
        else:
            write_1h = cache_write
        ttl_basis = "inferred"
    else:
        ttl_basis = "absent"
    return {
        "tokens_in": uncached + cache_write + cache_read,
        "tokens_out": int(usage.get("output_tokens", 0) or 0),
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "cache_write_5m_tokens": write_5m,
        "cache_write_1h_tokens": write_1h,
        "cache_write_ttl_basis": ttl_basis,
        "cache_read_basis": "provider" if "cache_read_input_tokens" in usage else "absent",
        "cache_write_basis": (
            "provider" if "cache_creation_input_tokens" in usage else "absent"
        ),
        "raw_usage": usage,
    }


def _anthropic_cache_meta(usage_fields: dict) -> dict:
    """Cache + provenance fields for Anthropic DriverResponse.meta."""
    return {
        "cache_write_tokens": usage_fields["cache_write_tokens"],
        "cache_read_tokens": usage_fields["cache_read_tokens"],
        "cache_write_5m_tokens": usage_fields["cache_write_5m_tokens"],
        "cache_write_1h_tokens": usage_fields["cache_write_1h_tokens"],
        "cache_write_ttl_basis": usage_fields["cache_write_ttl_basis"],
        "cache_read_basis": usage_fields["cache_read_basis"],
        "cache_write_basis": usage_fields["cache_write_basis"],
        "raw_usage": usage_fields.get("raw_usage") or {},
    }


@metered
class AnthropicDriver(CacheRefreshDriver):
    supports_streaming = True
    requires_explicit_terminal = True

    def __init__(self, name: str, model: str, *,
                 base_url: str = "https://api.anthropic.com/v1",
                 api_key_env: str = "ANTHROPIC_API_KEY",
                 version: str = "2023-06-01",
                 max_tokens: int = 1024, temperature: float = 0.0, timeout: int = 90,
                 send_temperature: bool = False,
                 enable_prompt_cache: bool = True) -> None:
        self.name = name
        self.init_cache_refresh()
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self.version = version
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.send_temperature = send_temperature
        self.timeout = timeout
        self.enable_prompt_cache = enable_prompt_cache
        self._pool_provider: str | None = None
        self._pool_entry_id: str | None = None

    def _counts_thinking(self) -> bool:
        """Ask for thinking token estimates. A relay can refuse a beta that it does not know."""
        if self.base_url in _TOKEN_COUNT_REFUSED or "api.anthropic.com" not in self.base_url.lower():
            return False
        try:
            from harness.reasoning_effort import anthropic_thinks_in_silence
            return anthropic_thinks_in_silence(self.model)
        except Exception:
            return False

    def _prompt_cache_on(self) -> bool:
        return bool(self.enable_prompt_cache) and prompt_cache_enabled()

    def _key(self) -> str:
        """Resolve API key: credential pool first, then process env."""
        self._pool_provider = None
        self._pool_entry_id = None
        try:
            from harness.credential_pool import resolve_entry_for_env
            entry = resolve_entry_for_env(self.api_key_env, self.model)
            if entry is not None and entry.runtime_token:
                self._pool_provider = entry.provider
                self._pool_entry_id = entry.id
                return entry.runtime_token
        except Exception:
            pass
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise RuntimeError(f"missing API key in env var {self.api_key_env}")
        return key

    def _uses_oauth(self) -> bool:
        """True when the credential this driver sends is an OAuth token (no pool side effects)."""
        try:
            from harness.credential_pool import peek_token_for_env
            from harness.oauth_anthropic import is_anthropic_oauth_token
            key = peek_token_for_env(self.api_key_env) or os.environ.get(self.api_key_env, "")
            return is_anthropic_oauth_token((key or "").strip())
        except Exception:
            return False

    def _system_field(self, system: str | None):
        """The body ``system`` value: cache-marked when eligible, and led by
        the Claude Code identity block for an OAuth token."""
        oauth = self._uses_oauth()
        identity = {"type": "text", "text": _CLAUDE_CODE_IDENTITY}
        if not system:
            return [identity] if oauth else None
        if self._prompt_cache_on() and _can_carry_marker({"content": system}):
            block = {"type": "text", "text": system, "cache_control": _cache_control(stable=True)}
        elif oauth:
            block = {"type": "text", "text": system}
        else:
            return system
        return [identity, block] if oauth else [block]

    def _retry_after_http_error(self, code: int, detail: str) -> bool:
        """True when one more attempt can succeed: a newer required Claude
        Code version was taken, or the credential pool gave a usable token."""
        if code == 400 and adopt_required_claude_code_version(detail):
            return True
        if code == 400 and _TOKEN_COUNT_BETA in detail and self.base_url not in _TOKEN_COUNT_REFUSED:
            _TOKEN_COUNT_REFUSED.add(self.base_url)
            return True
        if not self._pool_provider or not self._pool_entry_id:
            return False
        try:
            from harness.credential_pool import report_failure
            from .error_classifier import key_scoped_failure, parse_retry_after
            if not key_scoped_failure(code, detail):
                return False
            nxt = report_failure(
                self._pool_provider,
                self._pool_entry_id,
                status_code=code,
                message=detail or "",
                model=self.model,
                retry_after=parse_retry_after(detail) if code == 429 else None,
            )
            if nxt:
                self._key()
                return True
        except Exception:
            pass
        return False

    def complete(self, task_prompt: str, *, system: str = SYSTEM_PROMPT) -> DriverResponse:
        url = f"{self.base_url}/messages"
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": task_prompt}],
        }
        system_field = self._system_field(system)
        if system_field:
            body["system"] = system_field

        # Some Anthropic models (Opus 4.x) reject an explicit temperature.
        if self.temperature is not None and self.send_temperature:
            body["temperature"] = self.temperature

        def _call() -> DriverResponse:
            headers = self._headers()
            t0 = time.time()
            raw = None
            for attempt in range(2):
                try:
                    data = json.dumps(_for_credential(body, headers)).encode("utf-8")
                    req = http_request(
                        self,
                        url, data=data, headers=headers, method="POST",
                    )
                    with http_pool.urlopen(req, timeout=self.timeout) as resp:
                        raw = json.loads(resp.read().decode("utf-8"))
                    break
                except urllib.error.HTTPError as e:
                    detail = http_error_excerpt(e, headers, 500)
                    if attempt == 0:
                        nxt = self._retry_after_http_error(e.code, detail)
                        if nxt:
                            headers = self._headers()
                            continue
                    return DriverResponse(
                        text="", model=self.name,
                        error=f"HTTP {e.code}: {detail}",
                        latency_ms=(time.time() - t0) * 1000.0,
                    )
                except Exception as e:
                    return DriverResponse(
                        text="", model=self.name, error=repr(e),
                        latency_ms=(time.time() - t0) * 1000.0,
                    )
            if raw is None:
                return DriverResponse(
                    text="", model=self.name, error="empty response",
                    latency_ms=(time.time() - t0) * 1000.0,
                )
            latency = (time.time() - t0) * 1000.0
            try:
                # content is a list of blocks; take the first text block
                blocks = raw.get("content", [])
                text = ""
                for b in blocks:
                    if b.get("type") == "text":
                        text = b.get("text", "")
                        break
            except (AttributeError, TypeError):
                return DriverResponse(text="", model=self.name,
                                      error=f"unexpected response: {str(raw)[:300]}", latency_ms=latency)
            usage_fields = _anthropic_usage_fields(raw.get("usage", {}) or {})
            meta = _anthropic_cache_meta(usage_fields)
            meta["stop_reason"] = raw.get("stop_reason")
            return DriverResponse(
                text=text,
                tokens_in=usage_fields["tokens_in"],
                tokens_out=usage_fields["tokens_out"],
                latency_ms=latency, model=self.name,
                meta=meta,
            )

        return with_retry(_call)

    def _build_body(
        self,
        messages: list,
        tools: list | None = None,
        system: str | None = None,
        *,
        session_id: str | None = None,
    ) -> dict:
        """Build the Anthropic /v1/messages request body (messages + tools +
        system). Shared by chat() and chat_stream() so both speak the same
        native tool-calling protocol -- only streaming vs blocking differs.

        ``session_id`` is accepted like the other drivers' builders, because
        the request snapshot sends the chat keywords here. It goes into
        headers (``_headers``), not the body."""
        anthropic_msgs = []
        for msg in messages:
            role = msg.get("role")
            if role == "system":
                continue

            blocks = []
            if role == "assistant":
                blocks.extend(_text_blocks(msg.get("content")))
                tool_calls = msg.get("tool_calls") or []
                for tc in tool_calls:
                    tc_id = tc.get("id") or ""
                    func = tc.get("function") or {}
                    name = func.get("name") or ""
                    raw_args = func.get("arguments") or {}
                    if isinstance(raw_args, str):
                        try:
                            args = json.loads(raw_args)
                        except Exception:
                            args = {}
                    else:
                        args = raw_args
                    if not isinstance(args, dict):
                        args = {}  # The API takes only an object.
                    blocks.append({
                        "type": "tool_use",
                        "id": tc_id,
                        "name": name,
                        "input": args
                    })
                anth_role = "assistant"
                replay = replay_reasoning(msg, "anthropic", self.base_url, self.model)
                if replay is not None:
                    replay = [b for b in replay
                              if b.get("type") != "text" or str(b.get("text") or "").strip()]
                    # The API refuses an assistant message that ends with a thought.
                    if replay and replay[-1].get("type") not in ("thinking", "redacted_thinking"):
                        blocks = replay

            elif role == "tool":
                tc_id = msg.get("tool_call_id") or ""
                content_val = tool_result_content(msg)
                blocks.append({
                    "type": "tool_result",
                    "tool_use_id": tc_id,
                    "content": content_val
                })
                semantics = tool_result_semantics(content_val)
                is_error = semantics.get("is_error", msg.get("is_error"))
                if isinstance(is_error, bool):
                    blocks[-1]["is_error"] = is_error
                anth_role = "user"

            else:
                blocks.extend(_openai_user_content_to_anthropic(msg.get("content")))
                anth_role = "user"

            if anthropic_msgs and anthropic_msgs[-1]["role"] == anth_role and not _image_after_tool_result(
                    anthropic_msgs[-1]["content"], blocks):
                anthropic_msgs[-1]["content"].extend(blocks)
            else:
                if not blocks:
                    if anth_role == "assistant":
                        continue
                    blocks = _text_blocks("(empty message)")
                anthropic_msgs.append({
                    "role": anth_role,
                    "content": blocks
                })

        anthropic_tools = []
        if tools:
            for t in tools:
                if not isinstance(t, dict):
                    continue
                func = t.get("function") or {}
                name = func.get("name") or ""
                desc = func.get("description") or ""
                schema = func.get("parameters") or {"type": "object", "properties": {}, "required": []}
                anthropic_tools.append({
                    "name": name,
                    "description": desc,
                    "input_schema": schema
                })

        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": anthropic_msgs,
        }

        # Shared eligibility with OpenAI-compat: whitespace/empty system text
        # must not receive cache_control (provider rejects empty text breakpoints
        # and it would burn one of the ≤4 slots).
        system_field = self._system_field(system)
        if system_field:
            body["system"] = system_field

        if self.temperature is not None and self.send_temperature:
            body["temperature"] = self.temperature

        if anthropic_tools:
            # Prompt-cache the tool schema too. It is large (~15 rich tool defs)
            # and IDENTICAL every turn, so without a breakpoint here we re-bill the
            # whole schema on every call. Anthropic caches the prefix up to the
            # LAST cache_control marker, so marking the final *eligible* tool
            # caches system + tools together -- the big-dog multi-turn cost win.
            # Walk back past empty/invalid schemas (shared ``_tool_schema_can_carry``)
            # so they never receive a marker or consume the ≤4 budget.
            if self._prompt_cache_on():
                for i in range(len(anthropic_tools) - 1, -1, -1):
                    if _tool_schema_can_carry(anthropic_tools[i]):
                        anthropic_tools[i] = {
                            **anthropic_tools[i],
                            "cache_control": _cache_control(stable=True),
                        }
                        break
            body["tools"] = anthropic_tools
            body["tool_choice"] = {"type": "auto"}

        # Cache the stable conversation-history PREFIX. Anthropic caches the
        # prefix up to each cache_control marker and allows up to 4 markers; we
        # use system + last-tool, leaving room for TWO history breakpoints.
        #
        # Why two, not one: a single marker on the LAST message moves to a new
        # position every turn, so the marker never sits at a point that is stable
        # across turns -- each turn writes a fresh cache entry (a 25% write
        # surcharge) and the longest reusable prefix from the PREVIOUS turn ended
        # one message earlier, which this turn's single moving marker does not
        # reuse. Placing a SECOND marker on the second-to-last *carrier*
        # pins a breakpoint that WAS the last message last turn (already cached)
        # so the bulk of the growing transcript is served as a cache READ (~10%)
        # this turn, while the moving last-carrier marker extends the cache to
        # include the newest suffix for next turn. Empty/whitespace tail
        # envelopes are walked back via shared ``history_cache_carriers`` so they
        # never waste a history breakpoint slot (same plane as OpenAI-compat).
        #
        # AGNT-style all-1h: history markers get the same ttl:1h as stable
        # system/tool breakpoints (override via HARNESS_ANTHROPIC_CACHE_TTL).
        if self._prompt_cache_on() and anthropic_msgs:
            history_cc = _cache_control(stable=False)
            for msg in history_cache_carriers(anthropic_msgs, limit=2):
                _mark_content_block(msg, history_cc)

        # Extended thinking: request when effort != none and model supports it.
        # Streams already emit thinking_delta → on_reasoning_delta.
        try:
            from harness.reasoning_effort import apply_anthropic_thinking
            apply_anthropic_thinking(body, self.model, max_tokens=self.max_tokens)
        except Exception:
            pass

        return body

    def _headers(self, session_id: str | None = None) -> dict:
        key = self._key()
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": self.version,
        }
        if "opencode.ai" in self.base_url.lower():
            # OpenCode Go's relay rejects urllib's default user agent at its
            # edge before the request reaches model or credential validation.
            headers["User-Agent"] = "Marionette"
        # OAuth / setup tokens need Bearer + beta; API keys use x-api-key.
        try:
            from harness.oauth_anthropic import is_anthropic_oauth_token
            oauth = is_anthropic_oauth_token(key)
        except Exception:
            oauth = key.startswith("sk-ant-oat") or key.startswith("eyJ") or key.startswith("cc-")
        budget_thinking = False
        try:
            # Adaptive models interleave thinking and tools with no beta.
            from harness.reasoning_effort import anthropic_uses_thinking_budget
            budget_thinking = anthropic_uses_thinking_budget(self.model)
        except Exception:
            budget_thinking = False
        if oauth:
            headers["Authorization"] = f"Bearer {key}"
            headers["x-app"] = "cli"
            headers["User-Agent"] = f"claude-code/{claude_code_version()}"
            betas = ["claude-code-20250219", "oauth-2025-04-20"]
            if self._prompt_cache_on():
                betas.append("prompt-caching-2024-07-31")
            if budget_thinking:
                # Tools + thinking need interleaved thinking on current Claude.
                betas.append("interleaved-thinking-2025-05-14")
            if self._counts_thinking():
                betas.append(_TOKEN_COUNT_BETA)
            headers["anthropic-beta"] = ",".join(betas)
        else:
            headers["x-api-key"] = key
            betas = []
            if self._prompt_cache_on():
                betas.append("prompt-caching-2024-07-31")
            if budget_thinking:
                betas.append("interleaved-thinking-2025-05-14")
            if self._counts_thinking():
                betas.append(_TOKEN_COUNT_BETA)
            if betas:
                headers["anthropic-beta"] = ",".join(betas)
        try:
            from .prompt_cache import maybe_attach_opencode_session_header
            maybe_attach_opencode_session_header(
                headers,
                base_url=self.base_url,
                session_id=session_id,
            )
        except Exception:
            pass
        return headers

    @cache_foreground
    def chat(self, messages: list, *, tools: list | None = None, system: str | None = None, session_id: str | None = None) -> DriverResponse:
        self._cache_snapshot = None
        url = f"{self.base_url}/messages"
        body = self._build_body(messages, tools, system)

        def _call() -> DriverResponse:
            nonlocal body
            headers = self._headers(session_id=session_id)
            t0 = time.time()
            raw = None
            for attempt in range(2):
                try:
                    body = _for_credential(body, headers)
                    data = json.dumps(body).encode("utf-8")
                    request_started = time.monotonic()
                    req = http_request(
                        self,
                        url, data=data, headers=headers, method="POST",
                    )
                    with http_pool.urlopen(req, timeout=self.timeout) as resp:
                        raw = json.loads(resp.read().decode("utf-8"))
                    break
                except urllib.error.HTTPError as e:
                    detail = http_error_excerpt(e, headers, 500)
                    if attempt == 0:
                        if _refused_thinking_history(e.code, detail):
                            body = without_thinking(body)
                            continue
                        nxt = self._retry_after_http_error(e.code, detail)
                        if nxt:
                            headers = self._headers(session_id=session_id)
                            continue
                    return DriverResponse(
                        text="", model=self.name,
                        error=f"HTTP {e.code}: {detail}",
                        latency_ms=(time.time() - t0) * 1000.0,
                    )
                except Exception as e:
                    return DriverResponse(
                        text="", model=self.name, error=repr(e),
                        latency_ms=(time.time() - t0) * 1000.0,
                    )
            if raw is None:
                return DriverResponse(
                    text="", model=self.name, error="empty response",
                    latency_ms=(time.time() - t0) * 1000.0,
                )

            latency = (time.time() - t0) * 1000.0

            try:
                blocks = raw.get("content") or []
                text_pieces = []
                tool_calls = []

                for b in blocks:
                    if not isinstance(b, dict):
                        continue
                    b_type = b.get("type")
                    if b_type == "text":
                        text_pieces.append(b.get("text") or "")
                    elif b_type == "tool_use":
                        tc_id = b.get("id") or ""
                        name = b.get("name") or ""
                        input_dict = b.get("input") or {}
                        tool_calls.append({
                            "id": tc_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(input_dict)
                            }
                        })

                full_text = "".join(text_pieces)

            except (AttributeError, TypeError):
                return DriverResponse(
                    text="", model=self.name,
                    error=f"unexpected response: {str(raw)[:300]}", latency_ms=latency
                )

            message_obj = {"content": blocks}
            reasoning = extract_reasoning(message_obj)
            if not reasoning:
                reasoning = extract_reasoning({"content": full_text})

            pure_text = strip_think_blocks(full_text)

            usage_fields = _anthropic_usage_fields(raw.get("usage", {}) or {})
            meta = _anthropic_cache_meta(usage_fields)
            meta.update({
                "tool_calls": tool_calls,
                "reasoning": reasoning,
                "finish_reason": raw.get("stop_reason") or "",
            })
            self.remember_cache_request("anthropic", body, headers, request_started, raw.get("usage"))
            return DriverResponse(
                text=pure_text,
                tokens_in=usage_fields["tokens_in"],
                tokens_out=usage_fields["tokens_out"],
                latency_ms=latency,
                model=self.name,
                meta=meta,
                reasoning_envelope=capture_reasoning("anthropic", self.base_url, self.model, blocks),
            )

        return with_retry(_call)

    @cache_foreground
    def chat_stream(
        self,
        messages: list,
        *,
        tools: list | None = None,
        system: str | None = None,
        on_delta=None,
        on_reasoning_delta=None,
        on_tool_hint=None,
        session_id: str | None = None,
        is_cancelled=None,
        on_wait_notice=None,
    ) -> DriverResponse:
        """Stream one reply. A text reply cut at ``max_tokens`` is continued.

        A failure before the first part (429, 529, a cut connection) retries
        with backoff. After output, the error goes to the send loop, which
        retries the step.
        """
        return stream_with_length_continue(
            lambda msgs, tee: with_retry(
                lambda: self._stream_once(
                    msgs, tools=tools, system=system, on_delta=tee,
                    on_reasoning_delta=on_reasoning_delta, on_tool_hint=on_tool_hint,
                    session_id=session_id, on_wait_notice=on_wait_notice,
                ),
                is_cancelled=is_cancelled,
            ),
            messages, cut_reasons=("max_tokens",), model=self.name,
            on_delta=on_delta, is_cancelled=is_cancelled,
        )

    def _stream_once(
        self,
        messages: list,
        *,
        tools: list | None = None,
        system: str | None = None,
        on_delta=None,
        on_reasoning_delta=None,
        on_tool_hint=None,
        session_id: str | None = None,
        drop_thinking: bool = False,
        on_wait_notice=None,
    ) -> DriverResponse:
        """One request over Anthropic's SSE Messages API.
        Emits text deltas via on_delta(str) as they arrive, while assembling the
        full text + native tool_use calls so the return value matches chat()
        exactly. This is what makes Claude prose render token-by-token instead of
        dumping after the full response, and it preserves native tool calling."""
        url = f"{self.base_url}/messages"
        body = self._build_body(messages, tools, system)
        if drop_thinking:
            body = without_thinking(body)
        body["stream"] = True
        self._cache_snapshot = None
        headers = self._headers(session_id=session_id)
        body = _for_credential(body, headers)
        data = json.dumps(body).encode("utf-8")
        if on_delta is None:
            on_delta = lambda _t: None

        t0 = time.time()
        request_started = time.monotonic()
        full_text_pieces = []
        reasoning_pieces = []
        # tool_use blocks assembled by content-block index.
        tool_blocks: dict = {}
        native_blocks: dict = {}
        usage_fields = _anthropic_usage_fields({})
        stop_reason = ""
        ended = False
        life = _SignOfLife(on_wait_notice)

        try:
            req = http_request(self, url, data=data, headers=headers, method="POST")
            with http_pool.urlopen(req, timeout=self.timeout) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload:
                        continue
                    try:
                        evt = json.loads(payload)
                    except Exception:
                        continue
                    etype = evt.get("type")

                    if etype == "message_start":
                        usage = (evt.get("message") or {}).get("usage") or {}
                        usage_fields = _anthropic_usage_fields(usage)

                    elif etype == "content_block_start":
                        idx = evt.get("index")
                        block = evt.get("content_block") or {}
                        native_blocks[idx] = copy.deepcopy(block)
                        if block.get("type") == "tool_use":
                            tool_blocks[idx] = {
                                "id": block.get("id") or "",
                                "name": block.get("name") or "",
                                "args": "",
                            }
                            _hint = tool_blocks[idx]["name"]
                            if _hint and on_tool_hint is not None:
                                on_tool_hint(_hint)

                    elif etype == "content_block_delta":
                        idx = evt.get("index")
                        delta = evt.get("delta") or {}
                        dtype = delta.get("type")
                        native = native_blocks.get(idx)
                        field = {"text_delta": "text", "thinking_delta": "thinking", "signature_delta": "signature"}.get(dtype)
                        if native is not None and field:
                            native[field] = native.get(field, "") + (delta.get(field) or "")
                        if dtype == "text_delta":
                            piece = delta.get("text") or ""
                            if piece:
                                full_text_pieces.append(piece)
                                on_delta(piece)
                        elif dtype == "thinking_delta":
                            piece = delta.get("thinking") or ""
                            if piece:
                                reasoning_pieces.append(piece)
                                if on_reasoning_delta is not None:
                                    on_reasoning_delta(piece)
                            else:
                                life.thinking(delta)
                        elif dtype == "input_json_delta":
                            # Streamed tool-call arguments (partial JSON).
                            if idx in tool_blocks:
                                piece = delta.get("partial_json") or ""
                                tool_blocks[idx]["args"] += piece
                                life.tool_input(piece, idx)

                    elif etype == "message_delta":
                        usage = evt.get("usage") or {}
                        if usage.get("output_tokens") is not None:
                            usage_fields["tokens_out"] = int(
                                usage.get("output_tokens", 0) or 0
                            )
                        # Some streams only finalize cache counters on delta.
                        if (
                            usage.get("cache_creation_input_tokens") is not None
                            or usage.get("cache_read_input_tokens") is not None
                            or usage.get("input_tokens") is not None
                        ):
                            # Carry forward only provider-reported cache keys so
                            # stream deltas that omit them do not invent measured
                            # activity (or flip basis to "provider" via defaults).
                            prev_raw = usage_fields.get("raw_usage") or {}
                            merged = {
                                "input_tokens": usage.get(
                                    "input_tokens",
                                    max(
                                        0,
                                        usage_fields["tokens_in"]
                                        - usage_fields["cache_write_tokens"]
                                        - usage_fields["cache_read_tokens"],
                                    ),
                                ),
                                "output_tokens": usage_fields["tokens_out"],
                            }
                            if "cache_creation_input_tokens" in usage:
                                merged["cache_creation_input_tokens"] = usage[
                                    "cache_creation_input_tokens"
                                ]
                            elif "cache_creation_input_tokens" in prev_raw:
                                merged["cache_creation_input_tokens"] = prev_raw[
                                    "cache_creation_input_tokens"
                                ]
                            if "cache_read_input_tokens" in usage:
                                merged["cache_read_input_tokens"] = usage[
                                    "cache_read_input_tokens"
                                ]
                            elif "cache_read_input_tokens" in prev_raw:
                                merged["cache_read_input_tokens"] = prev_raw[
                                    "cache_read_input_tokens"
                                ]
                            if "cache_creation" in usage:
                                merged["cache_creation"] = usage.get("cache_creation")
                            elif "cache_creation" in prev_raw:
                                merged["cache_creation"] = prev_raw.get(
                                    "cache_creation"
                                )
                            out_keep = usage_fields["tokens_out"]
                            usage_fields = _anthropic_usage_fields(merged)
                            usage_fields["tokens_out"] = int(
                                usage.get("output_tokens", out_keep) or out_keep
                            )
                        sr = (evt.get("delta") or {}).get("stop_reason")
                        if sr:
                            stop_reason = sr

                    elif etype == "message_stop":
                        ended = True

                    elif etype == "error":
                        err = evt.get("error") or {}
                        return DriverResponse(
                            text="", model=self.name,
                            error=f"{err.get('type','error')}: {err.get('message','')}",
                            latency_ms=(time.time() - t0) * 1000.0,
                            meta={"stream_started": bool(full_text_pieces or reasoning_pieces or tool_blocks)},
                        )

        except urllib.error.HTTPError as e:
            detail = http_error_excerpt(e, headers, 500)
            if not full_text_pieces:
                refused = _refused_thinking_history(e.code, detail) and not drop_thinking
                nxt = refused or self._retry_after_http_error(e.code, detail)
                if nxt:
                    return self._stream_once(
                        messages,
                        tools=tools,
                        system=system,
                        on_delta=on_delta,
                        on_reasoning_delta=on_reasoning_delta,
                        on_tool_hint=on_tool_hint,
                        session_id=session_id,
                        drop_thinking=drop_thinking or refused,
                        on_wait_notice=on_wait_notice,
                    )
            return DriverResponse(
                text="", model=self.name, error=f"HTTP {e.code}: {detail}",
                latency_ms=(time.time() - t0) * 1000.0,
                meta={"stream_started": bool(full_text_pieces or reasoning_pieces or tool_blocks)},
            )
        except Exception as e:
            return DriverResponse(
                text="", model=self.name, error=repr(e),
                latency_ms=(time.time() - t0) * 1000.0,
                meta={"stream_started": bool(full_text_pieces or reasoning_pieces or tool_blocks)},
            )

        latency = (time.time() - t0) * 1000.0
        full_text = "".join(full_text_pieces)

        if tool_blocks and not stop_reason and not ended:
            # The connection closed inside the reply: a tool call in it can be
            # half a call, and it must not run (idea from Hermes Agent, MIT).
            return DriverResponse(
                text=strip_think_blocks(full_text), model=self.name,
                error="Anthropic stream was interrupted before the tool call was complete",
                latency_ms=latency,
                meta={"stream_started": True, "incomplete_tool_calls": [
                    {"id": tb["id"], "type": "function", "function": {"name": tb["name"], "arguments": tb["args"]}}
                    for _idx, tb in sorted(tool_blocks.items())]},
            )

        tool_calls = []
        for idx in sorted(tool_blocks.keys()):
            tb = tool_blocks[idx]
            args = tb["args"] or "{}"
            # Cut JSON (for example max_tokens in a large edit_file) stays as it
            # is, so parse_tool_calls reports a cut call and not an empty one.
            args = settle_tool_arguments(args) or args
            tool_calls.append({
                "id": tb["id"],
                "type": "function",
                "function": {"name": tb["name"], "arguments": args},
            })
            try:
                native_blocks[idx]["input"] = json.loads(args)
            except (ValueError, KeyError):
                native_blocks = {}

        reasoning = "".join(reasoning_pieces)
        if not reasoning:
            reasoning = extract_reasoning({"content": full_text})
        pure_text = strip_think_blocks(full_text)

        meta = _anthropic_cache_meta(usage_fields)
        meta.update({
            "tool_calls": tool_calls,
            "reasoning": reasoning,
            "finish_reason": stop_reason,
            "stream_started": bool(full_text_pieces or reasoning_pieces or tool_blocks),
        })
        if stop_reason:
            self.remember_cache_request("anthropic", body, headers, request_started, usage_fields.get("raw_usage"))
        return DriverResponse(
            text=pure_text,
            tokens_in=usage_fields["tokens_in"],
            tokens_out=usage_fields["tokens_out"],
            latency_ms=latency,
            model=self.name,
            meta=meta,
            reasoning_envelope=capture_reasoning("anthropic", self.base_url, self.model,
                                                 [native_blocks[i] for i in sorted(native_blocks)]) if stop_reason else None,
        )
