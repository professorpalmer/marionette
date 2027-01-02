from __future__ import annotations

"""Deterministic error classification for driver HTTP failures.

The harness drivers talk to many OpenAI-compatible and Anthropic endpoints over
plain urllib. A failure is one of a few kinds, and the right response differs
per kind: a transient 503 should be retried with backoff, a 429 should be
retried with a LONGER backoff (honoring Retry-After when present), a
context-overflow 400 should trigger history compaction then one retry, and an
auth/permission/not-found error is fatal and must stop immediately rather than
hammering a doomed request.

Pure and stdlib-only: classification is a function of (http_status, message),
so it unit-tests fast and hermetically. No network, no logging, no secrets.
"""

import datetime
import email.utils
import math
import re
import time
from enum import Enum
from typing import Optional


class ErrorClass(str, Enum):
    RETRYABLE = "retryable"            # transient server/network; retry w/ backoff
    RATE_LIMIT = "rate_limit"         # 429; retry w/ longer backoff + Retry-After
    CONTEXT_OVERFLOW = "context_overflow"  # prompt too long; compact then retry
    AUTH = "auth"  # 401/403; fatal, do not retry
    QUOTA = "quota"                   # credit or plan quota used up; do not retry, bench the key
    FATAL = "fatal"                   # 400 (non-context)/404/other; do not retry


# Account credit or plan quota is used up. A retry cannot succeed until the
# user tops up or the plan window resets, and every model on the key fails.
# Plain per-minute limits ("rate_limit_exceeded", "too many requests") are
# not here: they are RATE_LIMIT and cool only the model that hit them.
# A gateway or proxy spend cap that its administrator set: OpenAI-style
# gateways send code spend_limit_reached, LiteLLM a key, token or user budget.
_SPEND_LIMIT_PATTERNS = [
    "spend_limit_reached", "reached your spend limit", "budget has been exceeded",
    "exceededbudget", "exceededtokenbudget", "budget_exceeded",
]

_QUOTA_PATTERNS = [
    "insufficient_quota", "exceeded your current quota", "quota exceeded",
    "credit balance is too low", "insufficient credit", "out of credits",
    "usage limit reached", "hit your usage limit", "plan limit",
    "billing hard limit", "check your plan and billing",
    "insufficient balance",
    # OpenCode Go: {"error":{"type":"GoUsageLimitError","message":"Go usage limit exceeded"}}.
    "gousagelimiterror",
] + _SPEND_LIMIT_PATTERNS


def is_spend_limit_message(message: Optional[str]) -> bool:
    """True when a gateway or proxy names a spend cap that its administrator set."""
    msg = _norm(message)
    return any(p in msg for p in _SPEND_LIMIT_PATTERNS)


_USAGE_LIMIT = re.compile(r"usage ?limit", re.IGNORECASE)
_LIMIT_WINDOW = re.compile(
    r'"limitname"\s*:\s*"([\w -]{1,24})"'
    r"|\b(hourly|daily|weekly|monthly|\d{1,2}[ -]hour)\s+usage limit")


def plan_window(message: Optional[str]) -> Optional[str]:
    """The window of a used-up plan ("weekly", "5 hour"), "" when the text names
    none, or None when *message* is not about a usage limit."""
    if not is_quota_message(message) or not _USAGE_LIMIT.search(message or ""):
        return None
    match = _LIMIT_WINDOW.search(_norm(message))
    return (match.group(1) or match.group(2)) if match else ""


_AFFORDABLE_OUTPUT = re.compile(r"can only afford (\d+)", re.IGNORECASE)


def affordable_output_tokens(message: Optional[str]) -> Optional[int]:
    """Output tokens that a credit-limited 402 says the account can pay for.

    OpenRouter: "You requested up to 65536 tokens, but can only afford 56272."
    """
    match = _AFFORDABLE_OUTPUT.search(message or "")
    return int(match.group(1)) if match else None


# A quota on a short window clears by itself. Vertex AI answers a per-minute
# token quota with "Quota exceeded for ..._tokens_per_minute...", and the
# Gemini API names "...PerMinute..." in its quotaId. These are rate limits.
# Lowercased, a quotaId glues the next word on ("perminuteperproject"), so a
# following "per" also ends the window word.
_SHORT_WINDOW = re.compile(r"per[ _-]?(?:minute|min|second|sec)(?:(?![a-z])|(?=per))|(?<![a-z])(?:tpm|rpm|qpm)(?![a-z])")


def is_quota_message(message: Optional[str]) -> bool:
    msg = _norm(message)
    return any(p in msg for p in _QUOTA_PATTERNS) and not _SHORT_WINDOW.search(msg)


# A quota failure often names when it clears: "Resets in 3h24m21s",
# "try again in 2 hours", "resets at 2026-12-03T05:00:00Z".
_UNIT_SECONDS = {"d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0}
_DURATION_PART = re.compile(
    r"(\d+(?:\.\d+)?)\s*(days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|d|h|m|s)(?![a-z])")
_RESET_IN = re.compile(
    r"(?:resets?|try again|available again)\s+(?:in|after)\s+"
    r"((?:\d+(?:\.\d+)?\s*(?:days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|d|h|m|s)(?![a-z])[\s,]*(?:and\s+)?)+)")
_RESET_AT = re.compile(
    r"resets?\s+(?:at|on)\s+(\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?)"
    r"(?:\s?(z|[+-]\d{2}(?::?\d{2})?)(?![\d:]))?")
QUOTA_RESET_MIN_SECONDS = 60.0
QUOTA_RESET_MAX_SECONDS = 24 * 3600.0


def quota_reset_seconds(message: Optional[str], now: Optional[float] = None) -> Optional[float]:
    """Seconds until the quota that *message* names clears, or None.

    Kept between one minute and one day, so a bad value cannot bench a key
    for longer or make the pool try it again at once.
    """
    seconds = _stated_reset_seconds(message, now)
    if seconds is None:
        return None
    return min(max(seconds, QUOTA_RESET_MIN_SECONDS), QUOTA_RESET_MAX_SECONDS)


def _utc_offset(text: Optional[str]) -> datetime.timezone:
    """``z``, ``+05``, ``+0530`` or ``-05:30`` as a timezone. None is UTC."""
    if not text or text == "z":
        return datetime.timezone.utc
    digits = text[1:].replace(":", "")
    hours, mins = int(digits[:2]), int(digits[2:4] or 0)
    if hours >= 24 or mins >= 60:
        raise ValueError("offset out of range")
    minutes = hours * 60 + mins
    return datetime.timezone(datetime.timedelta(minutes=-minutes if text[0] == "-" else minutes))


def _stated_reset_seconds(message: Optional[str], now: Optional[float]) -> Optional[float]:
    msg = _norm(message)
    seconds: Optional[float] = None
    match = _RESET_IN.search(msg)
    if match:
        seconds = sum(float(n) * _UNIT_SECONDS[unit[0]] for n, unit in _DURATION_PART.findall(match.group(1)))
    else:
        match = _RESET_AT.search(msg)
        if match:
            try:
                when = datetime.datetime.fromisoformat(match.group(1).upper().replace("T", " "))
                when = when.replace(tzinfo=_utc_offset(match.group(2)))
            except ValueError:
                return None
            seconds = when.timestamp() - (time.time() if now is None else now)
    return seconds


# The provider refused the content. The same request fails again, but the key
# is fine. These messages often end with "try again", which is not a retry hint.
_POLICY_PATTERNS = [
    "content_policy_violation", "violating our usage policy",
    "violates our usage policy", "inference_hook_denied",
    # NewAPI relays send this one as HTTP 500.
    "sensitive_words_detected", "cyber_policy", "moderation_blocked",
    "datainspectionfailed", "prohibited_content",
]

# A 401 or 403 that is not about the key: a CDN or WAF challenge page, a
# region refusal, or a relay that could not reach its upstream. Another key
# gets the same answer, so the pool must not bench or skip the key.
_NOT_THE_KEY_PATTERNS = [
    "cloudflare ray id", "attention required! | cloudflare",
    "just a moment...", "request blocked by the web application firewall",
    "unsupported_country_region_territory", "not available in your region",
    "country, region, or territory not supported", "user location is not supported",
]
_RELAY_CONNECT_PATTERNS = [
    "all connection attempts failed", "failed to connect to upstream",
    "upstream connect error",
]

# A relay can put the fault of its upstream in a 401 or 403: the status that
# the upstream gave (429 or 5xx), or a limit on concurrent requests. The key
# is good, and a wait clears the fault.
_WRAPPED_STATUS = re.compile(
    r"(?:status(?:[ _-]?code)?|upstream(?: error| returned| responded(?: with)?)?|returned)"
    r"\W{0,8}(429|5\d\d)(?!\d)")
_WRAPPED_LIMIT_PATTERNS = ["too many concurrent requests", "too many requests"]
_WRAPPED_OUTAGE_PATTERNS = ["bad gateway", "service unavailable", "gateway timeout"]
# The body names the key as the fault, so the status around it changes nothing.
_KEY_REJECTED_PATTERNS = [
    "invalid api key", "invalid_api_key", "incorrect api key", "invalid x-api-key",
    "api key not valid",
]


def _wrapped_upstream_fault(msg: str) -> Optional[ErrorClass]:
    """The transient class that a 401 or 403 body wraps, or None."""
    if any(p in msg for p in _KEY_REJECTED_PATTERNS):
        return None
    wrapped = _WRAPPED_STATUS.search(msg)
    code = wrapped.group(1) if wrapped else ""
    if code == "429" or any(p in msg for p in _WRAPPED_LIMIT_PATTERNS):
        return ErrorClass.RATE_LIMIT
    if code or any(p in msg for p in _WRAPPED_OUTAGE_PATTERNS):
        return ErrorClass.RETRYABLE
    return None



# Phrases that mean "the prompt exceeded the model's context window" across
# OpenAI, Anthropic, OpenRouter, z.ai, Moonshot, and most compat providers.
# Do NOT match bare ``max_tokens`` / ``exceeds the maximum``: those fire on
# completion-limit 400s (Kimi/GLM accept a large max_tokens; other models
# reject the same request). Compacting history cannot fix that, and the UI
# then lies with "overflow persists" on a 1% window.
_CONTEXT_PATTERNS = [
    "context length", "context window", "maximum context",
    "too many tokens", "reduce the length of the messages",
    "reduce the length of the prompt",
    "prompt is too long", "input is too long",
    "exceeds the maximum context", "exceeded the context",
    "context_length_exceeded", "request too large",
    # OpenCode Go 400: "Input too long: model context limit 1048576 tokens
    # exceeded" and "This text request is too large for the model's configured
    # input limit." (texts from Hermes Agent, MIT, Nous Research). TokenHub:
    # "Input tokens (N) exceed the model context limit" (OpenCode, MIT).
    "input too long: model context limit", "configured input limit",
    "the model context limit",
    # llama.cpp server: "request (52011 tokens) exceeds the available context
    # size (32768 tokens), try increasing it", type exceed_context_size_error.
    # vLLM: "The decoder prompt (length 9000) is longer than the maximum model
    # length of 8192." (Idea from domyn-agents, Apache-2.0.)
    "exceeds the available context size", "exceed_context_size_error",
]
# More hosts that name the window in their own words (texts from Hermes Agent,
# MIT, Nous Research): LM Studio, Z.AI, BytePlus, DashScope, DeepInfra,
# Together, SGLang, SiliconFlow, TGI. And a cap on the number of messages
# (Azure 2048, OpenAI 16384): a smaller history fixes that too.
_CONTEXT_TEXTS = re.compile(
    r"cannot truncate prompt with n_keep|prompt too long|input exceeds the context limit"
    r"|range of input length should be|exceeds maximum input length|maximum allowed input length"
    r"|input length \(\d+ tokens\) exceeds|prompt\S*(?: length| \(\d+\))? must be less than max_seq_len"
    r"|`?inputs`? must have less than \d+ tokens"
    r"|invalid '(?:messages|input)': array too long")
# The encoder prompt of vLLM is a picture or a sound: a smaller history does not fix it.
_DECODER_PROMPT_TOO_LONG = re.compile(
    r"\bdecoder prompt \(length \d+\) is longer than the maximum model length")

# A request over a provider cap on images or on body bytes. These come as a
# 400 that names no context window, and the same images fail the next turn
# too. Overflow recovery removes earlier history images before it compacts.
_MEDIA_COUNT_LIMIT = re.compile(
    r"too (?:many|much) (?:total )?(?:images?|media|pdfs?|documents?)"
    r"|(?:number of|count of) (?:the )?(?:input )?images?\b.{0,40}exceed"
    r"|image count exceeds"
    r"|\d+ images?\b[^.]{0,20}exceed"
    r"|maximum (?:number )?of (?:\(?\d+\)? )?images?"
    r"|at most \d+ images?"
)
_BODY_BYTES_LIMIT = re.compile(
    r"requestsize\(bytes\)"
    r"|(?<!response )\brequest ?size (?:is )?(?:exceed|too large)"
    r"|(?<!response )\brequest (?:body|entity) (?:is )?too large"
    r"|\bpayload (?:is )?too large"
    # OpenCode Go 400: "decoded body exceeds 50331648 bytes".
    r"|\b(?:decoded|request) body exceeds \d+ bytes"
    # Hosted 400 "The message size (N bytes) exceeds 30.000MB limit." and
    # NVIDIA NIM "make sure your payload is below N bytes" (idea from Hermes
    # Agent, MIT, Nous Research).
    r"|\bmessage size \(\d+ bytes\) exceeds"
    r"|\bpayload (?:is |must be )?below \d+ bytes"
)


# A cap on the response, not on the request: a smaller history cannot fix it.
# A tool or function response is part of the request, so it keeps its match.
# Idea from Hermes Agent (MIT, Nous Research).
_RESPONSE_SUBJECT = re.compile(
    r"(?<!tool )(?<!function )(?<![/._])\bresponse(?:\s+|:\s*)(?:decoded\s+)?(?:body|payload|content[- ]length)\b")


def media_or_size_limit(message: Optional[str]) -> bool:
    """True when the error names a cap on images or on request bytes.

    A text that counts tokens is a token cap, not this.
    """
    msg = _norm(message)
    if "token" in msg:
        return False
    return bool(_MEDIA_COUNT_LIMIT.search(msg) or _BODY_BYTES_LIMIT.search(_RESPONSE_SUBJECT.sub(" ", msg)))

# A throttle that names tokens, such as the Bedrock "ThrottlingException: Too
# many tokens, please wait before trying again." The prompt fits the window.
# A smaller history does not help, and a wait does.
_THROTTLE_PATTERNS = [
    "throttling", "please wait before trying again",
]

# The model server has no memory for the model (Ollama, llama-server, vLLM).
# The same request fails the same way, also when the status is 500.
_MODEL_MEMORY_PATTERNS = [
    "requires more system memory", "out of memory", "failed to allocate",
    "unable to allocate",
]

# A rate limit named in a body with no HTTP status: a mid-stream error frame
# (LiteLLM proxy, Vertex RESOURCE_EXHAUSTED) or a stream failure event.
_RATE_LIMIT_PATTERNS = [
    "rate limit", "rate_limit", "ratelimit", "too many requests",
    "resource exhausted", "resource_exhausted",
]

# Transient signals that appear in 5xx bodies or network exception reprs.
_RETRYABLE_PATTERNS = [
    "overloaded", "timeout", "timed out", "temporarily unavailable",
    "service unavailable", "bad gateway", "gateway timeout",
    "connection reset", "connection aborted", "connection refused",
    "econnreset", "read timed out", "remotedisconnected",
    "try again", "please retry", "internal server error",
    # A connection or a relay that ended before the reply was complete.
    "incompleteread", "connection closed", "other side closed",
    "socket hang up", "broken pipe", "upstream connect error",
    "failed to connect to upstream", "upstream sse stream failed",
    "upstream_stream_read_error", "stream was interrupted",
    # A provider stop for a fault on its side, with no reply (Gemini).
    "malformed_response",
]

# OpenCode Go (and similar relays) can return HTTP 401 AuthError when the
# upstream vendor blocks a request even though GET /models and the local key
# are fine. Treat as transient — not a dead/revoked key.
_UPSTREAM_BLOCK_PATTERNS = [
    "blocked by upstream provider",
    "request blocked by upstream",
]


def _norm(message: Optional[str]) -> str:
    return (message or "").lower()


def is_upstream_provider_block(message: Optional[str] = None) -> bool:
    """True when the body describes an upstream-vendor block, not a bad key."""
    msg = _norm(message)
    return any(p in msg for p in _UPSTREAM_BLOCK_PATTERNS)


# A 403 can refuse the request (moderation, region, a model without access) or
# the account of the key. Only these bodies name the account. OpenCode Go sends
# the first one for a key whose workspace has no active plan (seen 2026-11-22).
_ACCOUNT_DENIAL_PATTERNS = [
    "subscription is required",
]


# The model takes text only. The sentence must end after the word for the
# picture: a text about the format, the size or the address of one picture, or
# about a model that cannot draw, is another fault.
_PICTURES = r"(?:images?|image_url|vision|multimodal)(?:[ _](?:inputs?|contents?|parts?|messages?|data|understanding|modality|capabilit(?:y|ies)))*"
_SENTENCE_ENDS = r"(?=\W*$|[.,;!)\]}\"'`\\]|: ?[\"'{\[]| (?:for|by|on|with|in) (?:this|the) )"
_IMAGES_REFUSED = re.compile(
    r"(?:does(?: not|n't)|do not|cannot|not) (?:currently )?(?:support|accept|take)(?:ing)? "
    r"(?:\w+ ){0,2}" + _PICTURES + _SENTENCE_ENDS +
    r"|images?(?:_url)?(?: (?:inputs?|content|parts?|understanding))? (?:is|are) not (?:supported|accepted|allowed|enabled)"
    r"|no endpoints found that support image"
    r"|unknown variant `?image_url|image_url is only supported by"
    r"|(?:is )?not a multimodal model")


def refuses_images(http_status: Optional[int], message: Optional[str] = None) -> bool:
    """True when the provider says that this model takes no pictures."""
    return http_status not in (401, 403, 429) and bool(_IMAGES_REFUSED.search(_norm(message)))


def is_certificate_fault(message: Optional[str]) -> bool:
    """True when the certificate of the host did not pass. Each retry fails the same way."""
    msg = _norm(message)
    return "certificate_verify_failed" in msg or "certificate verify failed" in msg


def key_scoped_failure(http_status: Optional[int], message: Optional[str] = None) -> bool:
    """True when the failure belongs to the key, so a pool can try its next key."""
    if http_status in (402, 429):
        # A refused request fails the same way on every key.
        return not any(p in _norm(message) for p in _POLICY_PATTERNS)
    if http_status == 400:
        # A 400 for used-up credit fails on this key only.
        return classify(http_status, message) == ErrorClass.QUOTA
    if http_status not in (401, 403) or classify(http_status, message) != ErrorClass.AUTH:
        return False
    return http_status == 401 or any(p in _norm(message) for p in _ACCOUNT_DENIAL_PATTERNS)


def classify(http_status: Optional[int] = None, message: Optional[str] = None) -> ErrorClass:
    """Map an HTTP status and/or error message to an ErrorClass.

    Either argument may be None: a urllib URLError (network failure, no HTTP
    response) has status=None and is classified from the message alone; an
    HTTPError carries a status that dominates the decision.
    """
    msg = _norm(message)

    # Context-overflow can surface as a 400 OR (rarely) a 413; the body text is
    # the reliable signal, so check it before the generic 400=fatal rule.
    throttled = any(p in msg for p in _THROTTLE_PATTERNS) or (
        # "Too many tokens processed per minute" is a rate, not a history that
        # is too long. "Request too large ... per min" can never fit.
        "too many tokens" in msg and "request too large" not in msg
        and _SHORT_WINDOW.search(msg) is not None
    )
    if not throttled and (
        any(p in msg for p in _CONTEXT_PATTERNS) or media_or_size_limit(msg)
        or _DECODER_PROMPT_TOO_LONG.search(msg) or _CONTEXT_TEXTS.search(msg)
    ):
        # Guard: a 401 mentioning a context hint is still auth.
        if http_status not in (401, 403):
            return ErrorClass.CONTEXT_OVERFLOW

    # A refused request fails the same way again, also when a relay sends it
    # with a 5xx status. The key is fine.
    if any(p in msg for p in _POLICY_PATTERNS) or (http_status is None and is_certificate_fault(msg)):
        return ErrorClass.FATAL

    if (http_status is None or http_status >= 500) and any(
        p in msg for p in _MODEL_MEMORY_PATTERNS
    ):
        return ErrorClass.FATAL

    if throttled and http_status not in (401, 402, 403) and not is_quota_message(message):
        return ErrorClass.RATE_LIMIT

    if http_status is not None:
        # Anthropic answers an empty credit balance with a 400.
        if http_status in (400, 402, 429) and is_quota_message(message):
            return ErrorClass.QUOTA
        # A gateway can send its spend cap with a 403. It is a cap, not a bad key.
        if http_status == 403 and is_spend_limit_message(message):
            return ErrorClass.QUOTA
        if http_status == 429:
            return ErrorClass.RATE_LIMIT
        if http_status in (401, 403):
            # Relay 401 "blocked by upstream" is not a rejected local key.
            if is_upstream_provider_block(message) or any(p in msg for p in _RELAY_CONNECT_PATTERNS):
                return ErrorClass.RETRYABLE
            if any(p in msg for p in _NOT_THE_KEY_PATTERNS):
                return ErrorClass.FATAL
            if not is_quota_message(message):
                wrapped = _wrapped_upstream_fault(msg)
                if wrapped is not None:
                    return wrapped
            return ErrorClass.AUTH
        if http_status == 413:
            return ErrorClass.CONTEXT_OVERFLOW
        if http_status >= 500:
            return ErrorClass.RETRYABLE
        if http_status == 408:
            return ErrorClass.RETRYABLE
        if http_status == 404:
            return ErrorClass.FATAL
        if http_status == 400:
            return ErrorClass.FATAL
        # Other 4xx: not retryable.
        if 400 <= http_status < 500:
            return ErrorClass.FATAL

    # No HTTP status: a stream failure event or a network exception. Terminal
    # text comes before the retry text that these messages often include.
    if is_quota_message(message):
        return ErrorClass.QUOTA
    if is_upstream_provider_block(message):
        return ErrorClass.RETRYABLE
    if any(p in msg for p in _RATE_LIMIT_PATTERNS):
        return ErrorClass.RATE_LIMIT
    # A quota text that is_quota_message refused names a short window, which
    # clears by itself.
    if any(p in msg for p in _QUOTA_PATTERNS):
        return ErrorClass.RATE_LIMIT
    if any(p in msg for p in _RETRYABLE_PATTERNS):
        return ErrorClass.RETRYABLE

    # Unknown shape with no status: treat a bare network error repr as
    # retryable (urlopen raised URLError/socket.timeout), else fatal.
    if any(tok in msg for tok in ("urlerror", "timeout", "socket", "ssl", "httplib", "http.client")):
        return ErrorClass.RETRYABLE

    return ErrorClass.FATAL


def is_retryable(cls: ErrorClass) -> bool:
    """Whether the retry loop should attempt this class again (with backoff)."""
    return cls in (ErrorClass.RETRYABLE, ErrorClass.RATE_LIMIT)


_PLAIN_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_RETRY_AFTER_NOTE = re.compile(r"\[retry-after header: (\d+(?:\.\d+)?) s\]")


def retry_after_header_seconds(headers, now: Optional[float] = None) -> Optional[float]:
    """Seconds the provider told the client to wait, from the response headers.

    ``retry-after-ms`` (milliseconds) comes before ``Retry-After`` (seconds or
    an HTTP date). A number is ASCII digits with an optional fraction. A value
    that is not a finite wait of 1 ms or more gives None.
    """
    if headers is None:
        return None
    named = {str(k).lower(): str(v).strip() for k, v in headers.items()}
    millis = named.get("retry-after-ms") or ""
    value = named.get("retry-after") or ""
    if _PLAIN_NUMBER.fullmatch(millis) and float(millis) >= 1.0:
        seconds = float(millis) / 1000.0
    elif _PLAIN_NUMBER.fullmatch(value):
        seconds = float(value)
    else:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        seconds = when.timestamp() - (time.time() if now is None else now)
    if not math.isfinite(seconds) or seconds < 0.001:
        return None
    return seconds


def retry_after_note(headers) -> str:
    """The text that carries the header wait in an error string, or ''."""
    seconds = retry_after_header_seconds(headers)
    return "" if seconds is None else f" [retry-after header: {seconds:.3f} s]"


def header_retry_after(message: Optional[str]) -> Optional[float]:
    """Seconds from the ``retry_after_note`` in an error string, or None.

    The note comes after the provider body, so the last one is the header.
    """
    notes = _RETRY_AFTER_NOTE.findall(message or "")
    return float(notes[-1]) if notes else None


_WAIT_UNITS = r"milliseconds?|msecs?|ms|days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|d|h|m|s"
_WAIT_PART = re.compile(r"(\d+(?:\.\d+)?)\s*(%s)(?![a-z])" % _WAIT_UNITS)
_WAIT_RUN = r"((?:\d+(?:\.\d+)?\s*(?:%s)(?![a-z])[\s,]*(?:and\s+)?)+)" % _WAIT_UNITS
# In order of trust. Group 1 is a run of numbers with units ("1m30s",
# "500ms", "5 minutes"). Group 2, where present, is a number with no unit
# and no word or digit group after it ("retry after 3 requests" and
# "retry-after: 1,000" are not waits).
_BODY_WAITS = [re.compile(p) for p in (
    r"retry[- ]after[:\s]+(?:" + _WAIT_RUN + r"|(\d+(?:\.\d+)?)(?!\.?\d|,\d|[ \t]*[a-z]))",
    r"try again in\s+" + _WAIT_RUN,
    # Gemini: "Please retry in 34.07s." and RetryInfo "retryDelay": "34s".
    r"retry in\s+" + _WAIT_RUN,
    r"retrydelay\W{1,4}" + _WAIT_RUN,
    r"\bin\s+(\d+(?:\.\d+)?\s*seconds)",
)]


def _wait_run_seconds(run: str) -> float:
    return sum(
        float(n) * (0.001 if unit.startswith(("ms", "mil")) else _UNIT_SECONDS[unit[0]])
        for n, unit in _WAIT_PART.findall(run)
    )


def parse_retry_after(message: Optional[str], now: Optional[float] = None) -> Optional[float]:
    """Best-effort Retry-After seconds parsed from a 429 body/header text.

    The response header (``retry_after_note``) comes first. Then the body:
    'retry-after: 12', 'retry-after: 500ms', 'try again in 8s', 'retry after
    5 minutes'. A number with a unit is converted to seconds. A number with
    no unit after 'retry-after' is seconds. Returns None when no explicit
    delay is present. ``now`` is the time the message came, for a reset that
    is a clock time.
    """
    stated = header_retry_after(message)
    if stated is not None:
        return stated
    msg = _norm(message)
    for pattern in _BODY_WAITS:
        m = pattern.search(msg)
        if not m:
            continue
        if m.group(1):
            return _wait_run_seconds(m.group(1))
        return float(m.group(2))
    return _body_reset_seconds(msg, now)


# Reset fields of a usage-limit body. ChatGPT (Codex sign-in) sends
# {"type": "usage_limit_reached", "resets_at": <epoch s>}, some relays add
# "resets_in_seconds". Idea from Hermes Agent (MIT, Nous Research).
_RESETS_IN_FIELD = re.compile(r'"resets_in_seconds"\s*:\s*"?(-?\d+(?:\.\d+)?(?:e[+-]?\d+)?)"?')
_RESETS_AT_FIELD = re.compile(r'"resets?_at"\s*:\s*(?:(\d+(?:\.\d+)?)|"([^"]{1,64})")')


def _body_reset_seconds(msg: str, now: Optional[float] = None) -> Optional[float]:
    """Seconds until the reset that a JSON body field names, or None.

    A field that is not a time in the future is skipped, so it cannot hide
    a usable field after it.
    """
    base = time.time() if now is None else now
    for m in _RESETS_IN_FIELD.finditer(msg):
        seconds = float(m.group(1))
        if 0 < seconds < math.inf:
            return seconds
    for m in _RESETS_AT_FIELD.finditer(msg):
        when = _instant(m.group(1) or m.group(2))
        if when is not None and when > base:
            return when - base
    return None


def _instant(text: str) -> Optional[float]:
    """Epoch seconds from epoch seconds, epoch milliseconds or an ISO time."""
    text = text.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        value = float(text)
        if not value < math.inf:
            return None
        return value / 1000.0 if value > 1e11 else value
    try:
        when = datetime.datetime.fromisoformat(text.upper().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.timestamp()


def retry_at_text(message: Optional[str], now: Optional[float] = None) -> str:
    """" Try again at <UTC time>." from the wait that *message* states, or ''.

    The response header note wins, then a body wait, then a stated quota reset.
    A wait over a week is not believed.
    """
    seconds = parse_retry_after(message, now)
    if seconds is None:
        seconds = _stated_reset_seconds(message, now)
    if seconds is None or not 0 < seconds <= 7 * 86400:
        return ""
    base = time.time() if now is None else now
    when = datetime.datetime.fromtimestamp(math.ceil(base + seconds), datetime.timezone.utc)
    return " Try again at %s UTC." % when.strftime("%Y-%m-%d %H:%M:%S")
