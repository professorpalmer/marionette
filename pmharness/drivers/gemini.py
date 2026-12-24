from __future__ import annotations

"""GeminiDriver: Google Gemini's native generateContent REST API is NOT
OpenAI-compatible, so it gets a dedicated driver. stdlib-only.
"""

import io
import json
import os
import re
import time
import uuid
from typing import Any, Callable, Optional
import urllib.request
import urllib.error

from . import error_classifier, http_pool
from .base import (
    http_error_excerpt, tool_result_content, DriverResponse, SYSTEM_PROMPT,
    stream_error_text, stream_with_length_continue,
)
from .retry import with_retry
from .metering import metered


# `harness exec --gemini-base-url` sets this: the gemini provider then sends to
# that host (a gateway in front of the Gemini API), not to Google.
GEMINI_BASE_URL_ENV = "HARNESS_GEMINI_BASE_URL"
# Finishes that cut a reply before its end. CONTINUATION is the per-request
# token limit: the reply is cut as at MAX_TOKENS.
GEMINI_CUT_REASONS = ("MAX_TOKENS", "CONTINUATION")

# thinkingLevel for each reasoning effort. Gemini 4 has no level above XHIGH.
# "none" sends no level. thinkingBudget is never sent: Gemini 4 Argon gives
# 400 on any budget.
_THINKING_LEVELS = {
    "low": "LOW", "medium": "MEDIUM", "high": "HIGH", "xhigh": "XHIGH", "max": "XHIGH",
}


def thinking_level(effort: Optional[str]) -> Optional[str]:
    return _THINKING_LEVELS.get((effort or "").strip().lower())


def native_base_url(url: str) -> str:
    """The API root with its version. Gateways give the root with no version."""
    base = url.strip().rstrip("/")
    if re.search(r"/v1(?:beta\d*|alpha\d*)?$", base):
        return base
    return base + "/v1beta"


def malformed_stop_error(finish_reason: str, produced: bool) -> str:
    """Return the error text for a MALFORMED_RESPONSE stop that gave nothing.

    Gemini ends a generation this way for a fault on its side, and the same
    request can pass the next time. ``error_classifier`` has the text in its
    retry list. MALFORMED_FUNCTION_CALL is invalid model output, not this.
    """
    if finish_reason != "MALFORMED_RESPONSE" or produced:
        return ""
    return "Gemini stopped with MALFORMED_RESPONSE and gave no reply"


def output_tokens(usage: dict) -> int:
    """Output tokens that Gemini bills: the reply plus the thinking tokens."""
    return int(usage.get("candidatesTokenCount", 0) or 0) + int(
        usage.get("thoughtsTokenCount", 0) or 0
    )


def body_error(raw) -> str:
    """Return the error text of a 200 reply that holds an ``error`` object.

    A gateway in front of Gemini can send an upstream failure this way.
    """
    if not isinstance(raw, dict):
        return ""
    return stream_error_text(raw.get("error")) or ""


def prompt_block_error(raw) -> str:
    """Return the error text when Gemini refused the prompt itself.

    Gemini answers a blocked prompt with HTTP 200, no candidates, and
    ``promptFeedback.blockReason``. That is not an empty reply: the same
    prompt is blocked again, so the turn must stop with the reason.
    """
    feedback = raw.get("promptFeedback") if isinstance(raw, dict) else None
    if not isinstance(feedback, dict) or raw.get("candidates"):
        return ""
    reason = str(feedback.get("blockReason") or "").strip()
    if not reason:
        return ""
    detail = str(feedback.get("blockReasonMessage") or "").strip()
    text = f"Gemini blocked the prompt (blockReason {reason})"
    return f"{text}: {detail}" if detail else text


@metered
class GeminiDriver:
    supports_streaming = True
    requires_explicit_terminal = True

    def __init__(self, name: str, model: str, *,
                 base_url: str = "https://generativelanguage.googleapis.com/v1beta",
                 api_key_env: str = "GEMINI_API_KEY",
                 max_tokens: Optional[int] = 8000,
                 temperature: float = 0.0,
                 timeout: int = 90,
                 send_temperature: bool = False,
                 extra_headers: Optional[dict] = None,
                 thinking_level: Optional[str] = None,
                 sleep=None) -> None:
        self.name = name
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.timeout = timeout
        self.send_temperature = send_temperature
        self.extra_headers = dict(extra_headers or {})
        self.thinking_level = thinking_level
        self._sleep = sleep or time.sleep
        self._pool_entry: tuple | None = None

    def _key(self) -> str:
        """Resolve API key: credential pool first, then process env."""
        self._pool_entry = None
        try:
            from harness.credential_pool import resolve_entry_for_env
            entry = resolve_entry_for_env(self.api_key_env, self.model)
            if entry is not None and entry.runtime_token:
                self._pool_entry = (entry.provider, entry.id)
                return entry.runtime_token
        except Exception:
            pass
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise RuntimeError(f"missing API key in env var {self.api_key_env}")
        return key

    def _next_key(self, code: int, detail: str) -> str | None:
        """The next key of the pool after a refusal that is about the key."""
        if code == 400 and re.search(r"api[ _]key[ _](?:not valid|invalid|expired)", detail, re.I):
            code = 401  # Google gives 400 for a bad key.
        if self._pool_entry is None or not error_classifier.key_scoped_failure(code, detail):
            return None
        failed = self._pool_entry
        try:
            from harness.credential_pool import report_failure
            if not report_failure(
                *failed, status_code=code, message=detail, model=self.model,
                retry_after=error_classifier.parse_retry_after(detail) if code == 429 else None,
            ):
                return None
            return self._key()
        except Exception:
            return None

    def _open(self, url: str, data: bytes, headers: dict) -> Any:
        """Send the request. A refused key gives its place to the next one of
        the pool, which goes into *headers*. Raises the last ``HTTPError``."""
        tried = set()
        while True:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                return http_pool.urlopen(req, timeout=self.timeout)
            except urllib.error.HTTPError as err:
                body = err.read()

                def again() -> urllib.error.HTTPError:
                    return urllib.error.HTTPError(
                        err.url, err.code, err.msg, err.headers, io.BytesIO(body))

                tried.add(headers["x-goog-api-key"])
                key = self._next_key(err.code, http_error_excerpt(again(), headers, 500))
                if not key or key in tried:
                    raise again() from None
                headers["x-goog-api-key"] = key

    def _headers(self, *, session_id: str | None = None, messages: list | None = None,
                 system: str | None = None) -> dict:
        """The key goes in ``x-goog-api-key``, never the URL (logs, error text).

        OpenCode Go/Zen relay Gemini too and refuse a request without
        ``x-opencode-session``.
        """
        from .prompt_cache import maybe_attach_opencode_session_header
        headers = {"Content-Type": "application/json", "x-goog-api-key": self._key(),
                   **self.extra_headers}
        maybe_attach_opencode_session_header(headers, base_url=self.base_url,
                                             session_id=session_id, messages=messages,
                                             system=system)
        return headers

    def _sanitize_schema(self, schema: dict) -> dict:
        if not isinstance(schema, dict):
            return schema
        new_schema = {}
        for k, v in schema.items():
            if k in ("$schema", "additionalProperties"):
                continue
            if k in ("default", "const", "enum", "example", "examples"):  # Values, not schemas.
                new_schema[k] = v
                continue
            if k in ("properties", "patternProperties", "$defs", "definitions") and isinstance(v, dict):
                # The keys are names, not schema words.
                new_schema[k] = {name: self._sanitize_schema(item) for name, item in v.items()}
            elif isinstance(v, dict):
                new_schema[k] = self._sanitize_schema(v)
            elif isinstance(v, list):
                new_schema[k] = [self._sanitize_schema(item) if isinstance(item, dict) else item for item in v]
            else:
                new_schema[k] = v
        return new_schema

    def _generation_config(self, *, include_thoughts: bool = False) -> dict[str, Any]:
        gen_config: dict[str, Any] = {}
        if isinstance(self.max_tokens, int) and self.max_tokens > 0:
            gen_config["maxOutputTokens"] = self.max_tokens
        if self.send_temperature and self.temperature is not None:
            gen_config["temperature"] = self.temperature
        thinking: dict[str, Any] = {}
        if include_thoughts:
            # Surface thought summaries so chat_stream can emit on_reasoning_delta
            # mid-turn (Gemini 2.5+/3 thinking models).
            thinking["includeThoughts"] = True
        if self.thinking_level:
            thinking["thinkingLevel"] = self.thinking_level
        if thinking:
            gen_config["thinkingConfig"] = thinking
        return gen_config

    def _build_contents(self, messages: list) -> list:
        gemini_contents = []
        tool_id_to_name = {}

        for msg in messages:
            role = msg.get("role")
            if role == "system":
                continue

            parts = []
            if role == "assistant":
                text = msg.get("content") or ""
                if text:
                    parts.append({"text": text})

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
                    if tc_id and name:
                        tool_id_to_name[tc_id] = name
                    fc_part = {
                        "functionCall": {
                            "name": name,
                            "args": args
                        }
                    }
                    # Echo back the thoughtSignature Gemini gave us for this call
                    # (required by Gemini 3+ or the request 400s). Stored on the
                    # tool_call when we parsed the model's response.
                    sig = tc.get("thought_signature")
                    if sig:
                        fc_part["thoughtSignature"] = sig
                    parts.append(fc_part)
                gemini_role = "model"

            elif role == "tool":
                tc_id = msg.get("tool_call_id") or ""
                content_val = tool_result_content(msg)
                try:
                    response = json.loads(content_val)
                except (ValueError, TypeError):
                    response = None
                if not isinstance(response, dict):
                    response = {"content": content_val}
                name = tool_id_to_name.get(tc_id, tc_id)
                parts.append({
                    "functionResponse": {
                        "name": name,
                        "response": response
                    }
                })
                gemini_role = "user"

            else:
                content = msg.get("content")
                if isinstance(content, list):
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        ptype = part.get("type")
                        if ptype == "text":
                            parts.append({"text": part.get("text") or ""})
                        elif ptype == "image_url":
                            url = ""
                            image = part.get("image_url")
                            if isinstance(image, dict):
                                url = str(image.get("url") or "")
                            elif isinstance(image, str):
                                url = image
                            if url.startswith("data:") and ";base64," in url:
                                header, b64 = url.split(";base64,", 1)
                                media = (
                                    header[5:] if header.startswith("data:")
                                    else "image/png"
                                )
                                parts.append({
                                    "inline_data": {
                                        "mime_type": media or "image/png",
                                        "data": b64,
                                    },
                                })
                else:
                    parts.append({"text": content or ""})
                gemini_role = "user"

            if not parts:
                continue

            if gemini_contents and gemini_contents[-1]["role"] == gemini_role:
                gemini_contents[-1]["parts"].extend(parts)
            else:
                gemini_contents.append({
                    "role": gemini_role,
                    "parts": parts
                })

        return gemini_contents

    def _build_gemini_tools(self, tools: list | None) -> list:
        gemini_tools = []
        if not tools:
            return gemini_tools
        declarations = []
        for t in tools:
            if not isinstance(t, dict):
                continue
            func = t.get("function") or {}
            name = func.get("name") or ""
            desc = func.get("description") or ""
            params = func.get("parameters") or {"type": "object", "properties": {}, "required": []}
            sanitized_params = self._sanitize_schema(params)
            declarations.append({
                "name": name,
                "description": desc,
                "parameters": sanitized_params
            })
        if declarations:
            gemini_tools.append({
                "function_declarations": declarations
            })
        return gemini_tools

    def _chat_body(
        self,
        messages: list,
        tools: list | None,
        system: str | None,
        *,
        include_thoughts: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "contents": self._build_contents(messages),
            "generationConfig": self._generation_config(include_thoughts=include_thoughts),
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        gemini_tools = self._build_gemini_tools(tools)
        if gemini_tools:
            body["tools"] = gemini_tools
            body["tool_config"] = {
                "function_calling_config": {
                    "mode": "AUTO"
                }
            }
        return body

    def _ingest_parts(
        self,
        parts: list,
        *,
        text_pieces: list,
        reasoning_pieces: list,
        tool_calls: list,
        part_offset: int,
        on_delta: Optional[Callable[[str], None]] = None,
        on_reasoning_delta: Optional[Callable[[str], None]] = None,
        on_tool_hint: Optional[Callable[[str], None]] = None,
    ) -> int:
        """Parse Gemini content parts; return next part_offset for stable tool ids."""
        for i, p in enumerate(parts):
            if not isinstance(p, dict):
                continue
            idx = part_offset + i
            if p.get("thought") and "text" in p:
                piece = p.get("text") or ""
                if piece:
                    reasoning_pieces.append(piece)
                    if on_reasoning_delta is not None:
                        on_reasoning_delta(piece)
            elif "text" in p:
                piece = p.get("text") or ""
                if piece:
                    text_pieces.append(piece)
                    if on_delta is not None:
                        on_delta(piece)
            elif "functionCall" in p:
                fc = p["functionCall"] or {}
                name = fc.get("name") or ""
                args = fc.get("args") or {}
                # Gemini gives no id. Spills, batches and aged results are kept
                # by call id, so an id must not come back in a later step.
                tc_id = f"call_{name}_{uuid.uuid4().hex[:12]}"
                tc_entry = {
                    "id": tc_id,
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(args)
                    }
                }
                # Gemini 3+ returns a thoughtSignature with each functionCall
                # and REQUIRES it echoed back in the next turn's history.
                sig = p.get("thoughtSignature") or fc.get("thoughtSignature")
                if sig:
                    tc_entry["thought_signature"] = sig
                tool_calls.append(tc_entry)
                if name and on_tool_hint is not None:
                    on_tool_hint(name)
        return part_offset + len(parts)

    def complete(self, task_prompt: str, *, system: str = SYSTEM_PROMPT) -> DriverResponse:
        url = f"{self.base_url}/models/{self.model}:generateContent"

        gen_config = self._generation_config()

        body = {
            "contents": [{"role": "user", "parts": [{"text": task_prompt}]}],
            "generationConfig": gen_config
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        data = json.dumps(body).encode("utf-8")
        headers = self._headers(messages=body["contents"], system=system)

        def _call() -> DriverResponse:
            t0 = time.time()
            try:
                with self._open(url, data, headers) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = http_error_excerpt(e, headers, 500)
                return DriverResponse(
                    text="", model=self.name, error=f"HTTP {e.code}: {detail}",
                    latency_ms=(time.time() - t0) * 1000.0
                )
            except Exception as e:
                return DriverResponse(
                    text="", model=self.name, error=repr(e),
                    latency_ms=(time.time() - t0) * 1000.0
                )

            latency = (time.time() - t0) * 1000.0
            failed = body_error(raw)
            if failed:
                return DriverResponse(text="", model=self.name, error=failed, latency_ms=latency)
            blocked = prompt_block_error(raw)
            if blocked:
                return DriverResponse(
                    text="", model=self.name, error=blocked, latency_ms=latency,
                    meta={"finish_reason": "prompt_blocked"},
                )

            try:
                candidates = raw.get("candidates") or []
                text_pieces = []
                finish_reason = ""
                if candidates:
                    finish_reason = candidates[0].get("finishReason") or ""
                    parts = (candidates[0].get("content") or {}).get("parts") or []
                    for p in parts:
                        if isinstance(p, dict) and "text" in p and not p.get("thought"):
                            text_pieces.append(p["text"] or "")
                text = "".join(text_pieces)
            except (AttributeError, TypeError, IndexError):
                return DriverResponse(
                    text="", model=self.name,
                    error=f"unexpected response: {str(raw)[:300]}", latency_ms=latency
                )
            malformed = malformed_stop_error(finish_reason, bool(text))
            if malformed:
                return DriverResponse(
                    text="", model=self.name, error=malformed, latency_ms=latency,
                )

            usage = raw.get("usageMetadata", {}) or {}
            tokens_in = int(usage.get("promptTokenCount", 0) or 0)
            tokens_out = output_tokens(usage)
            # Gemini 2.5 caches stable prompt prefixes IMPLICITLY (no request
            # flag needed). Surface the cached-token count so the cost meter can
            # credit the savings, matching the OpenAI driver's cache_read_tokens.
            cache_read = int(usage.get("cachedContentTokenCount", 0) or 0)

            meta = {"finish_reason": finish_reason} if finish_reason else {}
            if cache_read:
                meta["cache_read_tokens"] = cache_read
            return DriverResponse(
                text=text,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency,
                model=self.name,
                meta=meta,
            )

        return with_retry(_call, sleep=self._sleep)

    def chat(self, messages: list, *, tools: list | None = None, system: str | None = None,
             session_id: str | None = None) -> DriverResponse:
        url = f"{self.base_url}/models/{self.model}:generateContent"
        body = self._chat_body(messages, tools, system)
        data = json.dumps(body).encode("utf-8")
        headers = self._headers(session_id=session_id, messages=messages, system=system)

        def _call() -> DriverResponse:
            t0 = time.time()
            try:
                with self._open(url, data, headers) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = http_error_excerpt(e, headers, 500)
                return DriverResponse(
                    text="", model=self.name, error=f"HTTP {e.code}: {detail}",
                    latency_ms=(time.time() - t0) * 1000.0
                )
            except Exception as e:
                return DriverResponse(
                    text="", model=self.name, error=repr(e),
                    latency_ms=(time.time() - t0) * 1000.0
                )

            latency = (time.time() - t0) * 1000.0
            failed = body_error(raw)
            if failed:
                return DriverResponse(text="", model=self.name, error=failed, latency_ms=latency)
            blocked = prompt_block_error(raw)
            if blocked:
                return DriverResponse(
                    text="", model=self.name, error=blocked, latency_ms=latency,
                    meta={"finish_reason": "prompt_blocked"},
                )

            try:
                candidates = raw.get("candidates") or []
                text_pieces: list = []
                reasoning_pieces: list = []
                tool_calls: list = []
                finish_reason = ""

                if candidates:
                    cand = candidates[0] or {}
                    finish_reason = cand.get("finishReason") or ""
                    parts = (cand.get("content") or {}).get("parts") or []
                    self._ingest_parts(
                        parts,
                        text_pieces=text_pieces,
                        reasoning_pieces=reasoning_pieces,
                        tool_calls=tool_calls,
                        part_offset=0,
                    )
                full_text = "".join(text_pieces)
            except (AttributeError, TypeError, IndexError):
                return DriverResponse(
                    text="", model=self.name,
                    error=f"unexpected response: {str(raw)[:300]}", latency_ms=latency
                )
            malformed = malformed_stop_error(
                finish_reason, bool(full_text or reasoning_pieces or tool_calls),
            )
            if malformed:
                return DriverResponse(
                    text="", model=self.name, error=malformed, latency_ms=latency,
                )

            usage = raw.get("usageMetadata", {}) or {}
            tokens_in = int(usage.get("promptTokenCount", 0) or 0)
            tokens_out = output_tokens(usage)
            # Implicit-cache credit (see chat()): surface cached prefix tokens.
            cache_read = int(usage.get("cachedContentTokenCount", 0) or 0)

            return DriverResponse(
                text=full_text,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency,
                model=self.name,
                meta={
                    "tool_calls": tool_calls,
                    "finish_reason": finish_reason,
                    "reasoning": "".join(reasoning_pieces),
                    "cache_read_tokens": cache_read,
                }
            )

        return with_retry(_call, sleep=self._sleep)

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
    ) -> DriverResponse:
        """Stream one reply. A text reply cut at ``MAX_TOKENS`` is continued.

        A failure before the first part retries with backoff (a 429 waits
        under the headless wait budget). After output, the error goes to the
        send loop, which retries the step.
        """
        return stream_with_length_continue(
            lambda msgs, tee: with_retry(
                lambda: self._stream_once(
                    msgs, tools=tools, system=system, on_delta=tee,
                    on_reasoning_delta=on_reasoning_delta, on_tool_hint=on_tool_hint,
                    session_id=session_id,
                ),
                sleep=self._sleep, is_cancelled=is_cancelled,
            ),
            messages, cut_reasons=GEMINI_CUT_REASONS, model=self.name,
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
    ) -> DriverResponse:
        """Streaming counterpart of chat() over Gemini's streamGenerateContent SSE.

        Uses ``:streamGenerateContent?alt=sse`` so each chunk is a full GenerateContent
        JSON object on a ``data:`` line. Emits text via on_delta, thought summaries
        (parts with ``thought: true``) via on_reasoning_delta, and functionCall names
        via on_tool_hint — matching ConversationalSession's stream thread contract.
        """
        url = (
            f"{self.base_url}/models/{self.model}:streamGenerateContent?alt=sse"
        )
        body = self._chat_body(messages, tools, system, include_thoughts=True)
        data = json.dumps(body).encode("utf-8")
        headers = self._headers(session_id=session_id, messages=messages, system=system)
        if on_delta is None:
            on_delta = lambda _t: None

        t0 = time.time()
        text_pieces: list = []
        reasoning_pieces: list = []
        tool_calls: list = []
        finish_reason = ""
        tokens_in = 0
        tokens_out = 0
        cache_read = 0
        part_offset = 0
        stream_started = False
        blocked = ""
        frame_error = None

        try:
            with self._open(url, data, headers) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(payload)
                    except Exception:
                        continue
                    if not isinstance(chunk, dict):
                        continue
                    # A gateway reports an upstream failure after the stream
                    # opened as one error frame, then may keep the socket open.
                    frame_error = stream_error_text(chunk.get("error"))
                    if frame_error:
                        break

                    usage = chunk.get("usageMetadata") or {}
                    if usage:
                        tokens_in = int(usage.get("promptTokenCount", tokens_in) or tokens_in)
                        tokens_out = output_tokens(usage) or tokens_out
                        cache_read = int(
                            usage.get("cachedContentTokenCount", cache_read) or cache_read
                        )

                    blocked = blocked or prompt_block_error(chunk)
                    candidates = chunk.get("candidates") or []
                    if not candidates:
                        continue
                    cand = candidates[0] or {}
                    fr = cand.get("finishReason") or ""
                    if fr:
                        finish_reason = fr
                    parts = (cand.get("content") or {}).get("parts") or []
                    if not parts:
                        continue

                    before_text = len(text_pieces)
                    before_reason = len(reasoning_pieces)
                    before_tools = len(tool_calls)
                    part_offset = self._ingest_parts(
                        parts,
                        text_pieces=text_pieces,
                        reasoning_pieces=reasoning_pieces,
                        tool_calls=tool_calls,
                        part_offset=part_offset,
                        on_delta=on_delta,
                        on_reasoning_delta=on_reasoning_delta,
                        on_tool_hint=on_tool_hint,
                    )
                    if (
                        len(text_pieces) > before_text
                        or len(reasoning_pieces) > before_reason
                        or len(tool_calls) > before_tools
                    ):
                        stream_started = True

        except urllib.error.HTTPError as e:
            detail = http_error_excerpt(e, headers, 500)
            return DriverResponse(
                text="".join(text_pieces),
                model=self.name,
                error=f"HTTP {e.code}: {detail}",
                latency_ms=(time.time() - t0) * 1000.0,
                meta={"stream_started": stream_started},
            )
        except Exception as e:
            return DriverResponse(
                text="".join(text_pieces),
                model=self.name,
                error=repr(e),
                latency_ms=(time.time() - t0) * 1000.0,
                meta={"stream_started": stream_started},
            )

        latency = (time.time() - t0) * 1000.0
        if frame_error:
            return DriverResponse(
                text="".join(text_pieces), model=self.name, error=frame_error,
                latency_ms=latency, tokens_in=tokens_in, tokens_out=tokens_out,
                meta={"stream_started": stream_started, "stream_terminal": "error"},
            )
        if blocked and not stream_started:
            return DriverResponse(
                text="", model=self.name, error=blocked, latency_ms=latency,
                tokens_in=tokens_in,
                meta={"finish_reason": "prompt_blocked", "stream_started": False},
            )
        malformed = malformed_stop_error(finish_reason, stream_started)
        if malformed:
            return DriverResponse(
                text="", model=self.name, error=malformed, latency_ms=latency,
                tokens_in=tokens_in, meta={"stream_started": False},
            )
        return DriverResponse(
            text="".join(text_pieces),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency,
            model=self.name,
            meta={
                "tool_calls": tool_calls,
                "finish_reason": finish_reason,
                "reasoning": "".join(reasoning_pieces),
                "cache_read_tokens": cache_read,
                "stream_started": stream_started,
            },
        )
