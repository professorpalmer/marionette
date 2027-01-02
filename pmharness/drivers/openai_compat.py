from __future__ import annotations

"""OpenAICompatDriver: drives any OpenAI-compatible chat endpoint. Kimi
(Moonshot), GLM (z.ai), OpenAI, and most open-weights providers all expose this
schema, so one driver covers the whole registry. stdlib-only (urllib) to keep
the rig dependency-light and auditable.

Keys are read from the environment at call time and never logged.
"""

import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from . import error_classifier, http_pool
from .request_boundary import http_request
from .base import (
    http_error_excerpt, DriverResponse, SYSTEM_PROMPT, chat_completions_messages,
    LENGTH_CONTINUE_PROMPT, length_attempt_meta, stream_error_text,
    TOOL_ARGUMENT_BLANK_LIMIT, TOOL_ARGUMENT_RUNAWAY_ERROR, trailing_blank_run,
)
from .prompt_cache import (
    apply_openai_compat_cache_control,
    maybe_attach_openrouter_session_id,
    maybe_attach_opencode_session_header,
)
from .retry import (
    with_retry, is_transport_timeout, merge_recovery_response,
    recovery_response_is_authoritative,
)
from pmharness.reasoning import extract_reasoning, strip_think_blocks
from pmharness.think_scrubber import StreamingThinkScrubber
from pmharness.stream_snapshot import absorb_stream_snapshot
from .metering import metered
from .tool_args import settle_tool_arguments

_SUCCESS_CHAT_FINISH = frozenset({"stop", "stop_sequence", "end_turn", "eos", "end"})
_TOOL_CHAT_FINISH = frozenset({"tool_calls", "tool_call", "function_call"})
# The provider ended the reply for a fault on its side, so the same request can
# work a moment later (list from Hermes Agent, MIT, Nous Research).
_FAULT_CHAT_FINISH = frozenset({
    "insufficient_system_resource", "aborted", "network_error", "error_finish"})

# llama-server sends one progress chunk per prompt batch while it reads a long
# prompt and emits no tokens. The drain needs a sign of life well inside its
# 9 s idle notice, and the UI needs no more than one status line per 2 s.
PROMPT_PROGRESS_NOTICE_SEC = 2.0


def prompt_progress_notice(progress: dict) -> str | None:
    """Status text for one llama-server ``prompt_progress`` payload."""
    try:
        total = int(progress.get("total") or 0)
        done = int(progress.get("processed") or 0)
    except (TypeError, ValueError):
        return None
    if total <= 0:
        return None
    done = max(0, min(done, total))
    return "Reading prompt: %d of %d tokens (%d%%)" % (done, total, done * 100 // total)
# Below this, a credit-limited 402 is not worth a smaller resend.
_MIN_AFFORDABLE_OUTPUT = 512

_LENGTH_CHAT_FINISH = frozenset({"length", "max_tokens", "max_output_tokens"})
_FILTER_CHAT_FINISH = frozenset({"content_filter"})
_INCOMPLETE_CHAT_FINISH = frozenset({"incomplete", "empty", "error"})
_OPENAI_MAX_LENGTH_CONTINUES = 3
_LLAMA_CPP_USAGE_TAIL_SECONDS = 2.0
_LLAMA_CPP_USAGE_TAIL_BYTES = 64 * 1024
_LLAMA_CPP_USAGE_TAIL_KEEPALIVES = 8
_LLAMA_CPP_USAGE_TAIL_READ_BYTES = 4096


def _norm_chat_finish(finish) -> str:
    """Case-insensitive provider finish token. Empty stays empty."""
    if finish is None or isinstance(finish, bool):
        return ""
    try:
        return str(finish).strip().lower()
    except Exception:
        return ""


def _length_continue_eligible(resp: DriverResponse) -> bool:
    """True when a length stop can be continued without truncated tool JSON."""
    meta = resp.meta or {}
    if meta.get("incomplete_tool_calls"):
        return False
    terminal = _norm_chat_finish(
        meta.get("stream_terminal") or meta.get("finish_reason")
    )
    if terminal not in _LENGTH_CHAT_FINISH:
        return False
    return bool((resp.text or "").strip())


def _tool_call_extras_for(model: str, messages: list) -> list:
    """Keep tool-call ``extra_content`` only for a Gemini model.

    Gemini's OpenAI-compatible endpoint puts the thought signature of a tool
    call in ``extra_content.google.thought_signature`` and refuses the next
    turn without it. Another provider can refuse the unknown field after a
    model switch, and a signature is valid only for the model that made it.
    """
    if "gemini" in str(model or "").lower():
        return messages
    out = []
    for msg in messages:
        calls = msg.get("tool_calls") if isinstance(msg, dict) else None
        if isinstance(calls, list) and any(isinstance(c, dict) and "extra_content" in c for c in calls):
            msg = dict(msg, tool_calls=[
                {k: v for k, v in c.items() if k != "extra_content"} if isinstance(c, dict) else c
                for c in calls
            ])
        out.append(msg)
    return out


def _content_text(content) -> str:
    """The text of a reply. Some providers send it in parts, as in a request."""
    if isinstance(content, dict):
        content = [content]
    if isinstance(content, list):
        # A part of type "thinking" is reasoning and not a part of the answer.
        texts = (part if isinstance(part, str) else part.get("text") for part in content
                 if isinstance(part, str) or (isinstance(part, dict)
                                              and part.get("type") not in ("thinking", "reasoning")))
        return "".join(text for text in texts if isinstance(text, str))
    return content if isinstance(content, str) else str(content or "")


def _executable_stream_tool_calls(assembled: dict, finish_reason: str) -> list:
    """Return only tool calls that are safe to dispatch.

    Missing ids stay empty so the conversation layer can canonicalize them.
    Truncated arguments and length-capped / filtered streams never become
    executable ``tool_calls``. A tool close is executable when the finish is
    ``tool_calls`` / ``function_call`` *or* a clean ``stop`` (llama.cpp/Qwen
    often emit native ``delta.tool_calls`` then ``finish_reason=stop``) and
    arguments parse.
    """
    finish = _norm_chat_finish(finish_reason)
    if finish in _LENGTH_CHAT_FINISH or finish in _FILTER_CHAT_FINISH or finish in _INCOMPLETE_CHAT_FINISH:
        return []
    if finish not in _TOOL_CHAT_FINISH and finish not in _SUCCESS_CHAT_FINISH:
        return []
    out = []
    for idx in sorted(assembled.keys(), key=lambda k: (isinstance(k, int), k)):
        tc = assembled[idx]
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        arguments = settle_tool_arguments(fn.get("arguments") or "")
        if arguments is None:
            continue
        if arguments:
            fn["arguments"] = arguments
        out.append(tc)
    return out


def _split_chat_tool_calls(raw_calls) -> tuple[list, list]:
    """Split provider tool_calls into executable vs truncated/incomplete."""
    assembled: dict = {}
    if isinstance(raw_calls, list):
        for idx, tc in enumerate(raw_calls):
            if isinstance(tc, dict):
                assembled[idx] = tc
    elif isinstance(raw_calls, dict):
        assembled = raw_calls
    executable = _executable_stream_tool_calls(assembled, "tool_calls")
    return executable, _incomplete_stream_tool_calls(assembled, executable)


def _openai_chat_terminal(
    finish: str,
    *,
    executable: list | None = None,
    incomplete_tools: list | None = None,
    stream_started: bool = False,
    malformed_sse_chunks: int = 0,
    transport_error: str | None = None,
) -> tuple[str, str | None]:
    """Classify a chat Completions finish. Never invents a natural stop.

    Returns ``(stream_terminal, error)``. Known reasons are named truthfully.
    Truncated tool JSON is incomplete even when finish_reason is tool_calls.
    """
    if transport_error:
        return "error", transport_error
    finish_raw = "" if finish is None or isinstance(finish, bool) else str(finish).strip()
    finish = _norm_chat_finish(finish_raw)
    executable = executable or []
    incomplete_tools = incomplete_tools or []
    if finish in _LENGTH_CHAT_FINISH:
        return "length", f"OpenAI chat finished with finish_reason={finish_raw}"
    if finish in _FILTER_CHAT_FINISH:
        return "content_filter", f"OpenAI chat finished with finish_reason={finish_raw}"
    if finish in _INCOMPLETE_CHAT_FINISH:
        return "incomplete", f"OpenAI chat finished with finish_reason={finish_raw}"
    if executable and incomplete_tools and finish in _TOOL_CHAT_FINISH | _SUCCESS_CHAT_FINISH:
        # A part of the calls must not run while the cut one gets lost.
        return (
            "incomplete",
            f"OpenAI chat finished with finish_reason={finish_raw} "
            "but one of the tool calls was truncated, please retry",
        )
    if finish in _TOOL_CHAT_FINISH:
        if incomplete_tools:
            return (
                "incomplete",
                f"OpenAI chat finished with finish_reason={finish_raw} "
                "but tool arguments were truncated",
            )
        if executable:
            return "tool_calls", None
        return (
            "incomplete",
            f"OpenAI chat finished with finish_reason={finish_raw} "
            "but no executable tool calls",
        )
    if finish in _SUCCESS_CHAT_FINISH:
        if executable:
            return "tool_calls", None
        if incomplete_tools:
            return (
                "incomplete",
                f"OpenAI chat finished with finish_reason={finish_raw} "
                "but tool arguments were truncated",
            )
        return "stop", None
    if finish.replace("-", "_") in _FAULT_CHAT_FINISH:
        return "error", f"the provider stopped for a fault on its side (finish_reason={finish_raw}), please retry"
    if finish_raw:
        return (
            "incomplete",
            f"OpenAI chat finished with unrecognized finish_reason={finish_raw}",
        )
    if not stream_started:
        if malformed_sse_chunks:
            return "empty", "OpenAI chat stream had no valid chunks"
        return "empty", "OpenAI chat ended without a finish_reason"
    return "incomplete", "OpenAI chat stream ended without a finish_reason"


def _incomplete_stream_tool_calls(assembled: dict, executable: list) -> list:
    executable_ids = {id(tc) for tc in executable}
    return [
        assembled[idx]
        for idx in sorted(assembled.keys(), key=lambda k: (isinstance(k, int), k))
        if isinstance(assembled[idx], dict) and id(assembled[idx]) not in executable_ids
    ]


def reasoning_is_sealed(details) -> bool:
    """True when a provider signed or encrypted its reasoning.

    Routers (OpenRouter, the HF router) stream the model's reasoning as
    ``reasoning`` and do not send ``reasoning_content``. Plain-text reasoning
    goes back to the model as ``reasoning_content`` on the next tool-call
    request, so a thinking model keeps its plan across tool calls. Signed or
    encrypted reasoning (Claude, GPT through a router) is not plain text and
    is not sent back this way.
    """
    for item in details or ():
        if not isinstance(item, dict):
            continue
        if item.get("signature") or item.get("data") or item.get("type") == "reasoning.encrypted":
            return True
    return False


class _OpenAIChatSseAccumulator:
    """Host-agnostic OpenAI chat Completions SSE parser.

    Ox Alpha, OpenRouter, and OpenCode Go share this contract. Request-body
    host overlays (stream_options / parallel_tool_calls) stay outside.
    """

    def __init__(
        self,
        *,
        on_delta=None,
        on_reasoning_delta=None,
        on_tool_hint=None,
        on_prompt_progress=None,
        end_on_finish: bool = False,
    ) -> None:
        self.on_delta = on_delta
        self.on_reasoning_delta = on_reasoning_delta
        self.on_tool_hint = on_tool_hint
        self.on_prompt_progress = on_prompt_progress
        # llama.cpp may send finish_reason then keepalives without [DONE].
        self.end_on_finish = bool(end_on_finish)
        self.full_text = ""
        self.reasoning_pieces: list = []
        self.reasoning_content_pieces: list[str] = []
        self.reasoning_content_seen = False
        self.reasoning_sealed = False
        self.assembled_tool_calls: dict = {}
        self.last_tool_call_index = None
        # Wire index -> assembled slot, for a wire index reused by a new call.
        self.tool_call_index_slots: dict = {}
        self.finish_reason = ""
        self.tokens_in = 0
        self.tokens_out = 0
        self.cached_tokens = 0
        self.cache_write_tokens = 0
        self.stream_has_cache_read = False
        self.stream_has_cache_write = False
        self.provider_cost_usd = None
        self.stream_raw_usage = None
        self.served_model = None
        self.stream_started = False
        self.saw_done = False
        self.malformed_sse_chunks = 0
        # Error frame inside an open stream (LiteLLM proxy, OpenRouter).
        self.stream_error: str | None = None
        self._argument_blank_runs: dict = {}
        self.think_scrubber = StreamingThinkScrubber()
        # llama.cpp budget report: None until the server says (absent = unknown).
        self.reasoning_budget_exhausted = None
        self.reasoning_tokens = None

    def feed(self, line) -> bool:
        """Consume one SSE line. Return False after ``[DONE]``."""
        line_str = (
            line.decode("utf-8", "replace").strip()
            if isinstance(line, bytes)
            else str(line).strip()
        )
        if not line_str:
            return True
        if not line_str.startswith("data:"):
            return True
        data_str = line_str[5:].strip()
        if not data_str:
            return True
        if data_str == "[DONE]":
            self.saw_done = True
            return False
        try:
            chunk = json.loads(data_str)
        except Exception:
            self.malformed_sse_chunks += 1
            return True
        if not isinstance(chunk, dict):
            self.malformed_sse_chunks += 1
            return True

        frame_error = stream_error_text(chunk.get("error"))
        if frame_error:
            # The provider ends the turn here. Some proxies keep the socket
            # open after this frame, so stop reading now.
            self.stream_error = frame_error
            return False

        chunk_served = OpenAICompatDriver._served_model_from_payload(chunk)
        if chunk_served:
            self.served_model = chunk_served

        # Prompt reading is not stream output: stream_started stays False, so
        # a failure before the first token can still retry.
        progress = chunk.get("prompt_progress")
        if isinstance(progress, dict) and self.on_prompt_progress is not None:
            self.on_prompt_progress(progress)

        chunk_usage = chunk.get("usage")
        if chunk_usage:
            from .token_usage import coerce_token_usage_record

            usage_detail = coerce_token_usage_record(chunk_usage)
            self.tokens_in = int(usage_detail.tokens_in)
            self.tokens_out = int(usage_detail.tokens_out)
            if OpenAICompatDriver._usage_reports_cache_read(chunk_usage):
                self.stream_has_cache_read = True
                self.cached_tokens = int(usage_detail.cache_read)
            if OpenAICompatDriver._usage_reports_cache_write(chunk_usage):
                self.stream_has_cache_write = True
                self.cache_write_tokens = int(usage_detail.cache_write)
            self.stream_raw_usage = chunk_usage
            step_cost = OpenAICompatDriver._cost_from_usage(chunk_usage)
            if step_cost is not None:
                self.provider_cost_usd = step_cost

        exhausted, count = _budget_report(chunk_usage, chunk.get("timings"))
        if exhausted is not None:
            self.reasoning_budget_exhausted = exhausted
        if count is not None:
            self.reasoning_tokens = count

        choices = chunk.get("choices") or []
        if not choices:
            return True
        choice = choices[0]
        if not isinstance(choice, dict):
            return True
        delta = choice.get("delta") or {}
        if not isinstance(delta, dict):
            delta = {}

        # A delta can carry the last reasoning token and the first answer
        # token together (vLLM GLM). Reasoning came first in the model output.
        if "reasoning_content" in delta:
            self.reasoning_content_seen = True
            raw_reasoning_content = delta.get("reasoning_content")
            if raw_reasoning_content:
                rc_piece = absorb_stream_snapshot(
                    "".join(self.reasoning_content_pieces),
                    str(raw_reasoning_content),
                )
                if rc_piece:
                    self.reasoning_content_pieces.append(rc_piece)
            elif raw_reasoning_content is not None:
                self.reasoning_content_pieces.append(str(raw_reasoning_content))
        if reasoning_is_sealed(delta.get("reasoning_details")):
            self.reasoning_sealed = True
        reasoning_delta = delta.get("reasoning") or delta.get("reasoning_content") or ""
        if reasoning_delta:
            piece = absorb_stream_snapshot(
                "".join(self.reasoning_pieces),
                str(reasoning_delta),
            )
            self.stream_started = True
            if piece:
                self.reasoning_pieces.append(piece)
                if self.on_reasoning_delta is not None:
                    self.on_reasoning_delta(piece)

        content_delta = _content_text(delta.get("content"))
        if content_delta:
            piece = absorb_stream_snapshot(self.full_text, content_delta)
            self.stream_started = True
            if piece:
                self.full_text += piece
                visible = self.think_scrubber.feed(piece)
                if visible and self.on_delta is not None:
                    self.on_delta(visible)

        delta_tool_calls = delta.get("tool_calls") or []
        if delta_tool_calls:
            self.stream_started = True
        for chunk_pos, tc in enumerate(delta_tool_calls):
            if not isinstance(tc, dict):
                continue
            idx = OpenAICompatDriver._resolve_stream_tool_call_index(
                tc,
                self.assembled_tool_calls,
                chunk_pos=chunk_pos,
                chunk_count=len(delta_tool_calls),
                last_index=self.last_tool_call_index,
                index_slots=self.tool_call_index_slots,
            )
            self.last_tool_call_index = idx
            tc_func = tc.get("function") or {}
            name_piece = tc_func.get("name") or ""
            if idx not in self.assembled_tool_calls:
                self.assembled_tool_calls[idx] = {
                    "id": tc.get("id") or "",
                    "type": tc.get("type") or "function",
                    "function": {
                        "name": name_piece,
                        "arguments": tc_func.get("arguments") or "",
                    },
                }
                if isinstance(tc.get("extra_content"), dict):
                    self.assembled_tool_calls[idx]["extra_content"] = dict(tc["extra_content"])
            else:
                existing = self.assembled_tool_calls[idx]
                if tc.get("id"):
                    existing["id"] = tc.get("id")
                if tc.get("type"):
                    existing["type"] = tc.get("type")
                if name_piece:
                    existing["function"]["name"] += name_piece
                if tc_func.get("arguments"):
                    existing["function"]["arguments"] += tc_func["arguments"]
                if isinstance(tc.get("extra_content"), dict):
                    existing.setdefault("extra_content", {}).update(tc["extra_content"])
            hint = self.assembled_tool_calls[idx]["function"]["name"]
            if name_piece and hint and self.on_tool_hint is not None:
                self.on_tool_hint(hint)
            arguments_piece = tc_func.get("arguments")
            if isinstance(arguments_piece, str) and arguments_piece:
                run = trailing_blank_run(arguments_piece, self._argument_blank_runs.get(idx, 0))
                self._argument_blank_runs[idx] = run
                if run >= TOOL_ARGUMENT_BLANK_LIMIT:
                    self.stream_error = TOOL_ARGUMENT_RUNAWAY_ERROR
                    return False

        chunk_finish_reason = choice.get("finish_reason")
        if chunk_finish_reason:
            self.finish_reason = chunk_finish_reason
            if self.end_on_finish:
                return False
        return True

    def flush_scrubber(self) -> None:
        try:
            scrub_tail = self.think_scrubber.flush()
        except Exception:
            scrub_tail = ""
        if scrub_tail and self.on_delta is not None:
            self.on_delta(scrub_tail)

    def finalize(self, *, transport_error: str | None = None) -> dict:
        """Apply fail-closed terminal rules. Never drops accumulated progress."""
        self.flush_scrubber()
        message_obj = {"content": self.full_text}
        accumulated_reasoning = "".join(self.reasoning_pieces)
        if accumulated_reasoning:
            message_obj["reasoning"] = accumulated_reasoning
        reasoning_content = None
        if self.reasoning_content_seen:
            reasoning_content = "".join(self.reasoning_content_pieces)
            message_obj["reasoning_content"] = reasoning_content
        elif accumulated_reasoning and not self.reasoning_sealed:
            reasoning_content = accumulated_reasoning
        reasoning = extract_reasoning(message_obj)
        pure_text = strip_think_blocks(self.full_text)
        executable = _executable_stream_tool_calls(
            self.assembled_tool_calls, self.finish_reason,
        )
        incomplete_tools = _incomplete_stream_tool_calls(
            self.assembled_tool_calls, executable,
        )
        finish = str(self.finish_reason or "")
        stream_terminal, error = _openai_chat_terminal(
            finish,
            executable=executable,
            incomplete_tools=incomplete_tools,
            stream_started=self.stream_started,
            malformed_sse_chunks=self.malformed_sse_chunks,
            transport_error=transport_error or self.stream_error,
        )
        return {
            "text": pure_text,
            "reasoning": reasoning,
            "reasoning_content": reasoning_content,
            "tool_calls": executable,
            "incomplete_tool_calls": incomplete_tools,
            "finish_reason": finish,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "stream_started": self.stream_started,
            "saw_done": self.saw_done,
            "malformed_sse_chunks": self.malformed_sse_chunks,
            "stream_terminal": stream_terminal,
            "error": error,
            "served_model": self.served_model,
            "stream_raw_usage": self.stream_raw_usage,
            "stream_has_cache_read": self.stream_has_cache_read,
            "stream_has_cache_write": self.stream_has_cache_write,
            "cached_tokens": self.cached_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "provider_cost_usd": self.provider_cost_usd,
            "stream_performance": self.budget_performance(),
        }

    def budget_performance(self) -> dict:
        return _budget_performance(self.reasoning_budget_exhausted, self.reasoning_tokens)


def _nonneg_int(value):
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _budget_report(usage, timings):
    """(force-closed, reasoning tokens) from one llama.cpp payload. None is unknown."""
    exhausted = count = None
    if isinstance(usage, dict) and isinstance(usage.get("completion_tokens_details"), dict):
        count = _nonneg_int(usage["completion_tokens_details"].get("reasoning_tokens"))
    if isinstance(timings, dict):
        if isinstance(timings.get("reasoning_budget_exhausted"), bool):
            exhausted = timings["reasoning_budget_exhausted"]
        if _nonneg_int(timings.get("reasoning_n")) is not None:
            count = timings["reasoning_n"]
    return exhausted, count


def _budget_performance(exhausted, reasoning_tokens) -> dict:
    """Per-step reasoning-budget counts for the session receipt."""
    perf = {}
    if exhausted is not None:
        perf["reasoning_budget_reported_count"] = 1
        perf["reasoning_budget_exhausted_count"] = int(exhausted)
    if reasoning_tokens is not None:
        perf["reasoning_tokens"] = reasoning_tokens
    return perf


def _drain_llama_cpp_usage_tail(resp, acc: _OpenAIChatSseAccumulator) -> None:
    """Read only a bounded post-terminal usage event from llama.cpp."""
    read1 = getattr(resp, "read1", None)
    if not callable(read1):
        return

    candidates = [resp]
    seen = set()
    owned_socket = None
    while candidates:
        candidate = candidates.pop()
        ident = id(candidate)
        if ident in seen or candidate is None:
            continue
        seen.add(ident)
        if isinstance(candidate, socket.socket):
            owned_socket = candidate
            break
        try:
            nested_socket = getattr(candidate, "_sock", None)
        except Exception:
            nested_socket = None
        if callable(getattr(nested_socket, "shutdown", None)):
            owned_socket = nested_socket
            break
        for attr in ("fp", "raw"):
            try:
                nested = getattr(candidate, attr, None)
            except Exception:
                nested = None
            if nested is not None:
                candidates.append(nested)
    if owned_socket is None:
        return

    from pmharness.drivers.codex_responses import _arm_post_answer_idle_timeout

    deadline = time.monotonic() + _LLAMA_CPP_USAGE_TAIL_SECONDS
    pending = b""
    total = 0
    keepalives = 0

    def consume_event(event: bytes) -> bool:
        nonlocal keepalives
        data_lines = []
        saw_comment = False
        for raw_line in event.split(b"\n"):
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(b":"):
                saw_comment = True
                continue
            if line.startswith(b"data:"):
                data_lines.append(line[5:].strip())
                continue
            return True
        if not data_lines:
            if saw_comment:
                keepalives += 1
            return keepalives >= _LLAMA_CPP_USAGE_TAIL_KEEPALIVES
        keepalives = 0
        data = b"\n".join(data_lines)
        if data == b"[DONE]":
            acc.feed("data: [DONE]")
            return True
        try:
            payload = json.loads(data.decode("utf-8"))
        except Exception:
            return True
        if not isinstance(payload, dict):
            return True
        usage = payload.get("usage")
        if not isinstance(usage, dict) or not usage:
            return True
        tail = {"choices": [], "usage": usage}
        if isinstance(payload.get("timings"), dict):
            tail["timings"] = payload["timings"]
        acc.feed("data: " + json.dumps(tail))
        return True

    def interrupt_read() -> None:
        try:
            owned_socket.shutdown(socket.SHUT_RD)
        except Exception:
            pass

    watchdog = threading.Timer(_LLAMA_CPP_USAGE_TAIL_SECONDS, interrupt_read)
    watchdog.name = "llama-cpp-usage-tail-deadline"
    watchdog.daemon = True
    try:
        watchdog.start()
    except Exception:
        return
    try:
        while total < _LLAMA_CPP_USAGE_TAIL_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return
            if not _arm_post_answer_idle_timeout(resp, remaining):
                return
            try:
                chunk = read1(min(
                    _LLAMA_CPP_USAGE_TAIL_READ_BYTES,
                    _LLAMA_CPP_USAGE_TAIL_BYTES - total,
                ))
            except Exception:
                return
            if not chunk:
                if pending.strip():
                    consume_event(pending.replace(b"\r\n", b"\n"))
                return
            if not isinstance(chunk, bytes):
                try:
                    chunk = bytes(chunk)
                except Exception:
                    return
            total += len(chunk)
            pending = (pending + chunk).replace(b"\r\n", b"\n")
            while b"\n\n" in pending:
                event, pending = pending.split(b"\n\n", 1)
                if consume_event(event):
                    return
    finally:
        watchdog.cancel()
        try:
            watchdog.join()
        except Exception:
            pass


def _consume_openai_chat_sse(
    lines,
    *,
    on_delta=None,
    on_reasoning_delta=None,
    on_tool_hint=None,
    transport_error: str | None = None,
    end_on_finish: bool = False,
) -> dict:
    """Shared OpenAI chat Completions SSE parser used by every host."""
    acc = _OpenAIChatSseAccumulator(
        on_delta=on_delta,
        on_reasoning_delta=on_reasoning_delta,
        on_tool_hint=on_tool_hint,
        end_on_finish=end_on_finish,
    )
    for line in lines:
        if not acc.feed(line):
            break
    return acc.finalize(transport_error=transport_error)


def _effort_rank(level: object) -> int:
    from harness.reasoning_effort import _EFFORT_ORDER

    token = str(level or "").strip().lower()
    return _EFFORT_ORDER.index(token) if token in _EFFORT_ORDER else -1


@metered
class OpenAICompatDriver:
    # Explicit capability flag the conversation loop checks (is True) before using the
    # streaming path -- prevents MagicMock test doubles from accidentally streaming.
    supports_streaming = True
    # Network driver: never accept implicit JSON-envelope natural. Stamp an
    # explicit finish / stream_terminal or fail closed.
    requires_explicit_terminal = True
    # model -> the effort fields in the provider's own dialect. Asked for each
    # request: the effort of the session is known only during a send.
    effort_fields: Callable[[str], dict] | None = None

    def __init__(
        self,
        name: str,
        model: str,
        base_url: str,
        api_key_env: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = 1500,
        timeout: int = 90,
        extra_headers: dict | None = None,
        extra_body: dict | None = None,
        enable_reasoning: bool = False,
        session_id: str | None = None,
        vendor: str = "",
        allow_keyless: bool = False,
    ) -> None:
        self.name = name
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.extra_headers = extra_headers or {}
        # Provider-specific request fields (e.g. an OpenCode Go model's native
        # `thinking` / `reasoning_effort` dialect) merged into every request.
        # A copy: a dropped field must not change the caller's dict.
        self.extra_body = dict(extra_body or {})
        self.enable_reasoning = enable_reasoning
        self._omitted_provider_controls: set[str] = set()
        # What a refusal of the sent reasoning effort taught: "clamp" (a level),
        # "drop" (send none) and "sent" (the last level sent). One dict, so the
        # shallow driver copies of request snapshots share it.
        self._effort_state: dict = {}
        self._omit_stream_options = False
        self.session_id = session_id
        self.vendor = str(vendor or "")
        self.allow_keyless = bool(allow_keyless)
        # Set by _key() when a credential-pool entry is selected.
        self._pool_provider: str | None = None
        self._pool_entry_id: str | None = None

    def _stamp_output_token_limit(self, body: dict) -> None:
        """Omit max_tokens when unset or non-positive so hosts do not see 0."""
        limit = self.max_tokens
        if limit is None:
            return
        try:
            n = int(limit)
        except (TypeError, ValueError):
            return
        if n > 0:
            body[self._output_token_limit_field()] = n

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
            # Synthesize only for actual loopback or an explicit trusted-LAN
            # opt-in. Vendor/name llama.cpp on a public host is not keyless.
            if not self.requires_api_key:
                return "local"
            raise RuntimeError(f"missing API key in env var {self.api_key_env}")
        return key

    def _is_llama_cpp_host(self) -> bool:
        """True only for the llama.cpp driver/vendor, not every loopback host."""
        vendor = str(getattr(self, "vendor", "") or "").strip().lower().replace(" ", "")
        if vendor in {"llama.cpp", "llamacpp"}:
            return True
        name = str(self.name or "")
        return name.startswith("llama-cpp")

    @property
    def requires_api_key(self) -> bool:
        """False for loopback or an explicit keyless (trusted-LAN) endpoint."""
        return not (self.allow_keyless or self._is_loopback_base())

    def _is_loopback_base(self) -> bool:
        try:
            host = (urllib.parse.urlparse(self.base_url or "").hostname or "").lower()
        except Exception:
            return False
        return host in {"127.0.0.1", "localhost", "::1"}

    def _uses_openai_gpt5_chat_parameters(self) -> bool:
        return (
            self.base_url == "https://api.openai.com/v1"
            and self.model.lower().startswith("gpt-5")
        )

    def _is_openrouter_host(self) -> bool:
        try:
            host = (urllib.parse.urlparse(self.base_url or "").hostname or "").lower()
        except Exception:
            return False
        return host == "openrouter.ai" or host.endswith(".openrouter.ai")

    def _is_opencode_go_host(self) -> bool:
        """True for the OpenCode Go relay (``https://opencode.ai/zen/go/v1``)."""
        try:
            parsed = urllib.parse.urlparse(self.base_url or "")
        except Exception:
            return False
        host = (parsed.hostname or "").lower()
        if host != "opencode.ai" and not host.endswith(".opencode.ai"):
            return False
        path = (parsed.path or "").lower()
        return "/zen/go" in path

    def _incomplete_tool_retry_eligible(
        self, resp: DriverResponse, *, tools: list | None,
    ) -> bool:
        """Allow one silent Go-relay retry when a tool turn ends mid-call.

        OpenCode Go can close a streamed tool turn after emitting text or a
        partial call. The first response is already visible, so only the
        follow-up ``chat`` call may be used for execution. Keep this narrow to
        the known relay and to tool-bearing responses; other providers retain
        their fail-closed terminal behavior.
        """
        if not tools or not self._is_opencode_go_host():
            return False
        meta = resp.meta if isinstance(resp.meta, dict) else {}
        stream_terminal = _norm_chat_finish(meta.get("stream_terminal"))
        finish_reason = _norm_chat_finish(meta.get("finish_reason"))
        if (stream_terminal in {"error", "transport_error", "length", "content_filter"}
                or finish_reason in _LENGTH_CHAT_FINISH | _FILTER_CHAT_FINISH):
            return False
        if meta.get("incomplete_tool_calls"):
            return (
                stream_terminal == "incomplete"
                or finish_reason in _TOOL_CHAT_FINISH
            )
        return finish_reason in _TOOL_CHAT_FINISH and not meta.get("tool_calls")

    def _apply_openrouter_parallel_tool_calls(self, body: dict, tools) -> None:
        """OpenRouter accepts parallel_tool_calls; OpenCode Go/unknown relays do not."""
        if tools and self._is_openrouter_host():
            body["parallel_tool_calls"] = True
        else:
            body.pop("parallel_tool_calls", None)

    @staticmethod
    def _is_empty_chat_completion_400_stub(code: int, detail: str) -> bool:
        """True for the empty chat.completion HTTP 400 Muse/OpenCode Go returns.

        That stub is a completion-shaped JSON body (object chat.completion /
        chatcompletion) with no error message — not a real invalid_request
        explanation. Match narrowly so actionable 400s still surface.
        """
        if code != 400:
            return False
        text = str(detail or "").strip()
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return False
        try:
            obj = json.loads(text[start : end + 1])
        except Exception:
            return False
        if not isinstance(obj, dict):
            return False
        kind = str(obj.get("object") or "").lower()
        if kind not in ("chat.completion", "chatcompletion"):
            return False
        err = obj.get("error")
        if isinstance(err, dict) and str(err.get("message") or "").strip():
            return False
        if isinstance(err, str) and err.strip():
            return False
        choices = obj.get("choices")
        if not isinstance(choices, list) or not choices:
            return False
        first = choices[0]
        if not isinstance(first, dict) or first.get("finish_reason") not in (None, ""):
            return False
        message = first.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            return False
        if str(message.get("content") or "").strip():
            return False
        if message.get("tool_calls"):
            return False
        return True

    @staticmethod
    def _next_stream_tool_call_index(assembled: dict) -> int:
        ints = [idx for idx in assembled if isinstance(idx, int)]
        return (max(ints) + 1) if ints else 0

    @staticmethod
    def _resolve_stream_tool_call_index(
        tc: dict,
        assembled: dict,
        *,
        chunk_pos: int,
        chunk_count: int,
        last_index: int | None,
        index_slots: dict | None = None,
    ) -> int:
        """Pick the assembled-tool-call slot for one streamed tool_call delta.

        A nonempty id that matches an assembled call joins it. Otherwise an
        explicit ``index`` wins, unless its slot already holds a call with
        another id: some relays send every parallel call at index 0, and a
        merge would join two names and two argument strings into one call.
        Idless fragments at that index then follow the new call.
        Multiple indexless calls in one chunk stay distinct via chunk position.
        Idless name/argument fragments continue the sole or most recent call.
        New calls get the next deterministic index.
        """
        if not isinstance(tc, dict):
            return OpenAICompatDriver._next_stream_tool_call_index(assembled)
        slots = index_slots if index_slots is not None else {}
        call_id = tc.get("id") if isinstance(tc.get("id"), str) else ""
        raw_idx = tc.get("index")
        wire_idx = None
        if raw_idx is not None:
            try:
                wire_idx = int(raw_idx)
            except (TypeError, ValueError):
                wire_idx = None
        if call_id:
            for idx, existing in assembled.items():
                if isinstance(existing, dict) and existing.get("id") == call_id:
                    if wire_idx is not None:
                        slots[wire_idx] = idx
                    return idx
        if wire_idx is not None:
            slot = slots.get(wire_idx, wire_idx)
            held = assembled.get(slot)
            if call_id and isinstance(held, dict) and held.get("id"):
                slot = OpenAICompatDriver._next_stream_tool_call_index(assembled)
                slots[wire_idx] = slot
            return slot
        if chunk_count > 1:
            if chunk_pos not in assembled:
                return chunk_pos
            if not call_id:
                return chunk_pos
        if not call_id and assembled:
            if len(assembled) == 1:
                return next(iter(assembled))
            if last_index is not None:
                return last_index
            ints = [idx for idx in assembled if isinstance(idx, int)]
            if ints:
                return max(ints)
        return OpenAICompatDriver._next_stream_tool_call_index(assembled)

    def _output_token_limit_field(self) -> str:
        """Return the Chat Completions output-limit field for this endpoint/model."""
        return (
            "max_completion_tokens"
            if self._uses_openai_gpt5_chat_parameters()
            else "max_tokens"
        )

    def _apply_temperature(self, body: dict) -> None:
        if self.temperature is not None and not self._uses_openai_gpt5_chat_parameters():
            body["temperature"] = self.temperature

    def _apply_openai_gpt5_chat_constraints(self, body: dict) -> None:
        """Keep direct OpenAI GPT-5 Chat Completions on fields the API accepts.

        extra_body is applied first and can reintroduce legacy OpenAI /
        OpenRouter knobs (temperature, max_tokens, reasoning). Strip those
        after the merge so a GPT-5 request cannot 400 on rejected fields.
        """
        if not self._uses_openai_gpt5_chat_parameters() or not isinstance(body, dict):
            return
        body.pop("temperature", None)
        limit = body.pop("max_tokens", None)
        if limit is not None:
            body.setdefault("max_completion_tokens", limit)
        body.pop("reasoning", None)
        if body.get("tools"):
            if getattr(self, "_omit_reasoning_disable", False):
                raw = body.get("reasoning_effort")
                if raw is not None:
                    try:
                        token = str(raw).strip().lower()
                    except Exception:
                        token = ""
                    if token in ("none", "off", "0"):
                        body.pop("reasoning_effort", None)
            else:
                body["reasoning_effort"] = "none"

    def _pool_rotate_backoff(
        self,
        code: int,
        detail: str,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Pause after a pool rotate so the next key is not stampeded immediately.

        Rate limits honor Retry-After (capped); other rotate-eligible codes take
        a short fixed pause. Classification comes from error_classifier so the
        rotate path does not invent its own retry policy.
        """
        from . import error_classifier

        err_class = error_classifier.classify(code, detail)
        if err_class == error_classifier.ErrorClass.RATE_LIMIT:
            retry_after = error_classifier.parse_retry_after(detail)
            delay = float(retry_after) if retry_after is not None else 1.0
            sleep(min(max(delay, 0.5), 20.0))
            return
        sleep(0.25)

    def _pool_rotate_on_http_error(
        self,
        code: int,
        detail: str,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> str | None:
        """On 429 plan-limit / 402 / auth fail, rotate pool and return next key."""
        if not self._pool_provider or not self._pool_entry_id:
            return None
        if not error_classifier.key_scoped_failure(code, detail):
            return None
        try:
            from harness.credential_pool import report_failure
            from .error_classifier import parse_retry_after
            failed = self._pool_entry_id
            nxt = report_failure(
                self._pool_provider,
                failed,
                status_code=code,
                message=detail or "",
                model=self.model,
                retry_after=parse_retry_after(detail) if code == 429 else None,
            )
            if nxt:
                # Re-select so _pool_entry_id tracks the new entry
                self._key()
                if self._pool_entry_id != failed:
                    # Retry-After belongs to the failed key. Waiting it out
                    # also lets a model cooldown of the same length expire.
                    sleep(0.25)
                else:
                    self._pool_rotate_backoff(code, detail, sleep=sleep)
                return nxt
        except Exception:
            pass
        return None

    def _rejected_optional_field(self, code: int, detail: str, body: dict) -> str | None:
        """Name the optional request field a 400 rejected, if it is droppable.

        Droppable means the OpenRouter-style ``reasoning`` knob or a provider
        dialect extra from ``extra_body``. Relays drift (OpenCode Go began
        rejecting GLM-5.3 ``thinking`` in Sep 2026); dropping the named extra
        for the session keeps turns alive. Core fields are never dropped.
        """
        if code != 400:
            return None
        param = None
        try:
            err = json.loads(detail).get("error")
            if isinstance(err, dict):
                param = err.get("param")
        except (ValueError, AttributeError):
            pass
        if not param:
            match = re.search(r'unknown (?:field|parameter)[:\s]*\\?["\']?([A-Za-z_][\w.]*)', detail or "", re.I)
            param = match.group(1) if match else None
        extra = isinstance(param, str) and param in self.extra_body and param in body
        # "reasoning_effort" has the word "reasoning" in it, so the exact name goes first.
        # An error that names another field is not about reasoning.
        about_reasoning = not isinstance(param, str) or param.lower().startswith("reasoning")
        if (not extra and body.get("reasoning") is not None and about_reasoning
                and (param == "reasoning" or self._reasoning_unsupported(code, detail))):
            return "reasoning"
        if (self._is_llama_cpp_host() and "stream_options" in body
                and isinstance(param, str)):
            normalized = param.strip().lower()
            if (normalized in {"stream_options", "stream_options.include_usage"}
                    or (normalized == "include_usage"
                        and "stream_options" in (detail or "").lower())):
                return "stream_options"
        return param if extra else None

    def _drop_optional_field(self, field: str) -> None:
        if field == "reasoning":
            self.enable_reasoning = False
            self.extra_body.pop(field, None)
        elif field == "stream_options" and self._is_llama_cpp_host():
            self._omit_stream_options = True
            self.extra_body.pop(field, None)
        else:
            self.extra_body.pop(field, None)
        self._omitted_provider_controls.add(field)
        # A frozen request runs on a copy. The driver of the session must learn it too.
        parent = getattr(self, "_cache_parent", None)
        if parent is not None:
            parent._drop_optional_field(field)

    def _attach_omitted_provider_controls(
        self, response: DriverResponse, dispatched_body: dict | None,
    ) -> DriverResponse:
        response.meta = dict(response.meta or {})
        omitted = (
            self._omitted_provider_controls.difference(dispatched_body)
            if dispatched_body is not None else set()
        )
        if omitted:
            response.meta["omitted_provider_controls"] = sorted(omitted)
        else:
            response.meta.pop("omitted_provider_controls", None)
        return response

    def _reasoning_unsupported(self, code: int, detail: str) -> bool:
        """True when an endpoint rejected the OpenRouter-style `reasoning` field.

        Many OpenAI-compatible endpoints/models do not accept the `reasoning`
        parameter and return a 400 'Unknown parameter: reasoning'. When we see
        that, we disable reasoning for the rest of the session and let the caller
        retry once -- so a model that lacks reasoning support self-heals instead
        of hard-failing every pilot turn.
        """
        if code != 400 or not self.enable_reasoning:
            return False
        d = (detail or "").lower()
        return "reasoning" in d and ("unknown parameter" in d or "unsupported" in d
                                     or "invalid_request" in d or "not supported" in d
                                     or "unexpected" in d)

    def _finalize_http_headers(
        self,
        headers: dict,
        *,
        session_id: str | None = None,
        messages: list | None = None,
        system: str | None = None,
    ) -> dict:
        """Merge extra_headers + OpenCode Go/Zen session routing header."""
        headers.update(self.extra_headers)
        maybe_attach_opencode_session_header(
            headers,
            base_url=self.base_url,
            session_id=session_id if session_id is not None else self.session_id,
            messages=messages,
            system=system,
        )
        return headers

    def _prepare_body(
        self,
        body: dict,
        *,
        messages: list | None = None,
        system: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        """Stamp provider extras, explicit cache_control (Claude/Qwen/Gemini), and the
        OpenRouter session_id.

        Best-effort: never raises; automatic-cache models are left untouched.
        """
        if self.effort_fields is not None:
            fresh = self.effort_fields(self.model)
            self.extra_body = {
                **{k: v for k, v in self.extra_body.items()
                   if k not in ("thinking", "reasoning_effort")},
                **{k: v for k, v in fresh.items()
                   if k not in self._omitted_provider_controls},
            }
        for field, value in self.extra_body.items():
            # Conversation shape and streaming are the caller's; extras only add
            # provider-dialect knobs on top.
            if field not in ("model", "messages", "stream", "tools", "tool_choice"):
                body[field] = value
        self._omitted_provider_controls.difference_update(body)
        try:
            # The two helpers find "openrouter.ai" anywhere in the address, also in a path.
            openrouter_url = self.base_url if self._is_openrouter_host() else None
            if openrouter_url:
                # Ask OpenRouter for prompt_tokens_details (cached / cache_write).
                body.setdefault("usage", {"include": True})
            apply_openai_compat_cache_control(body, model=self.model, base_url=openrouter_url)
            maybe_attach_openrouter_session_id(
                body,
                base_url=openrouter_url,
                session_id=session_id if session_id is not None else self.session_id,
                messages=messages if messages is not None else body.get("messages"),
                system=system,
            )
        except Exception:
            pass
        self._apply_openai_gpt5_chat_constraints(body)
        self._apply_effort_limit(body)
        return body

    def _apply_effort_limit(self, body: dict) -> None:
        """Keep a reasoning effort that the server refused out of the request."""
        from harness.reasoning_effort import weaker_listed_level

        state = self._effort_state
        places = [(body, "reasoning_effort")]
        if isinstance(body.get("reasoning"), dict) and "effort" in body["reasoning"]:
            # A copy: the nested dict can be the one in self.extra_body.
            body["reasoning"] = dict(body["reasoning"])
            places.append((body["reasoning"], "effort"))
        sent = None
        for holder, key in places:
            level = holder.get(key)
            if level is None:
                continue
            if state.get("drop"):
                holder.pop(key, None)
                if holder is not body and not holder:
                    body.pop("reasoning")
                continue
            clamp = state.get("clamp")
            if clamp and weaker_listed_level(level, (clamp,)) == clamp:
                holder[key] = level = clamp
            # The strongest level sent is the one a refusal is about.
            if sent is None or _effort_rank(level) > _effort_rank(sent):
                sent = level
        state["sent"] = sent

    @staticmethod
    def _cache_fields_from_usage(usage: dict) -> tuple[int, int]:
        """Return (cache_read_tokens, cache_write_tokens) via shared normalization."""
        from .token_usage import coerce_token_usage_record

        detail = coerce_token_usage_record(usage or {})
        return int(detail.cache_read), int(detail.cache_write)

    @staticmethod
    def _cost_from_usage(usage: dict):
        """Return provider-billed USD from a usage blob, or None if absent.

        OpenRouter always includes ``usage.cost`` (credits charged to the
        account). Prefer this over token*catalog math -- cache-read multipliers
        and registry prices drift from what was actually billed.
        """
        usage = usage or {}
        raw = usage.get("cost")
        if raw is None:
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None
        if val != val or val < 0.0:  # NaN or negative
            return None
        return val

    @staticmethod
    def _usage_reports_cache_read(usage: dict) -> bool:
        """True when the provider usage blob explicitly carries a cache-read field."""
        if not isinstance(usage, dict):
            return False
        keys = (
            "cache_read_tokens",
            "cache_read_input_tokens",
            "cached_input_tokens",
            "cacheReadTokens",
            "cachedInputTokens",
            "cacheReadInputTokens",
            "cacheReadInputTokenCount",
            "cached_tokens",
            "cachedTokens",
            "tokens_cached",
        )
        if any(k in usage for k in keys):
            return True
        for nest_key in (
            "prompt_tokens_details",
            "input_tokens_details",
            "promptTokensDetails",
            "inputTokensDetails",
        ):
            nest = usage.get(nest_key)
            if isinstance(nest, dict) and OpenAICompatDriver._usage_reports_cache_read(nest):
                return True
        return False

    @staticmethod
    def _usage_reports_cache_write(usage: dict) -> bool:
        """True when the provider usage blob explicitly carries a cache-write field."""
        if not isinstance(usage, dict):
            return False
        keys = (
            "cache_write_tokens",
            "cache_creation_input_tokens",
            "cacheWriteTokens",
            "cacheWriteInputTokens",
            "cacheWriteInputTokenCount",
            "cache_write_input_tokens",
            "tokens_cache_write",
            "cache_creation_tokens",
            "cacheCreationTokens",
        )
        if any(k in usage for k in keys):
            return True
        for nest_key in (
            "prompt_tokens_details",
            "input_tokens_details",
            "promptTokensDetails",
            "inputTokensDetails",
        ):
            nest = usage.get(nest_key)
            if isinstance(nest, dict) and OpenAICompatDriver._usage_reports_cache_write(nest):
                return True
        return False

    @classmethod
    def _usage_meta(cls, usage: dict) -> dict:
        """Shared cache + billed-cost fields for DriverResponse.meta.

        Omits cache_read_tokens/cache_write_tokens when the provider usage
        blob has no corresponding field. Explicit provider zeros are kept.
        """
        from .token_usage import attach_modality_fields, coerce_token_usage_record

        usage = usage or {}
        detail = coerce_token_usage_record(usage)
        meta = {
            "raw_usage": usage,
        }
        if cls._usage_reports_cache_read(usage):
            meta["cache_read_tokens"] = int(detail.cache_read)
        if cls._usage_reports_cache_write(usage):
            meta["cache_write_tokens"] = int(detail.cache_write)
        cost = cls._cost_from_usage(usage)
        if cost is not None:
            meta["provider_cost_usd"] = cost
        attach_modality_fields(meta, detail)
        return meta

    @staticmethod
    def _served_model_from_payload(payload: dict) -> str | None:
        """Return non-empty response ``model`` when the provider reports one."""
        if not isinstance(payload, dict):
            return None
        model = payload.get("model")
        if isinstance(model, str) and model.strip():
            return model.strip()
        return None

    def complete(
        self,
        task_prompt: str,
        *,
        system: str = SYSTEM_PROMPT,
        session_id: str | None = None,
    ) -> DriverResponse:
        url = f"{self.base_url}/chat/completions"
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": task_prompt},
            ],
        }
        self._stamp_output_token_limit(body)
        self._apply_temperature(body)
        self._prepare_body(
            body,
            messages=body["messages"],
            system=system,
            session_id=session_id,
        )
        data = json.dumps(body).encode("utf-8")

        def _call() -> DriverResponse:
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._key()}",
            }
            self._finalize_http_headers(
                headers, session_id=session_id, messages=body["messages"], system=system,
            )
            t0 = time.time()
            raw = None
            last_err = None
            for attempt in range(2):
                try:
                    req = http_request(
                        self,
                        url, data=data, headers=headers, method="POST",
                    )
                    with http_pool.urlopen(req, timeout=self.timeout) as resp:
                        raw = json.loads(resp.read().decode("utf-8"))
                    last_err = None
                    break
                except urllib.error.HTTPError as e:
                    detail = http_error_excerpt(e, headers, 500)
                    last_err = (e.code, detail)
                    if attempt == 0:
                        nxt = self._pool_rotate_on_http_error(e.code, detail)
                        if nxt:
                            headers["Authorization"] = f"Bearer {self._key()}"
                            continue
                    return DriverResponse(
                        text="", model=self.name,
                        error=f"HTTP {e.code}: {detail}",
                        latency_ms=(time.time() - t0) * 1000.0,
                    )
                except Exception as e:  # network, timeout, json
                    return DriverResponse(
                        text="", model=self.name, error=repr(e),
                        latency_ms=(time.time() - t0) * 1000.0,
                    )
            if last_err is not None:
                code, detail = last_err
                return DriverResponse(
                    text="", model=self.name, error=f"HTTP {code}: {detail}",
                    latency_ms=(time.time() - t0) * 1000.0,
                )

            latency = (time.time() - t0) * 1000.0
            try:
                text = strip_think_blocks(_content_text(raw["choices"][0]["message"].get("content")))
            except (KeyError, IndexError, TypeError, AttributeError):
                return DriverResponse(
                    text="", model=self.name, error=f"unexpected response shape: {str(raw)[:300]}",
                    latency_ms=latency,
                )
            usage = raw.get("usage", {}) or {}
            meta = self._usage_meta(usage)
            meta["raw_finish"] = (
                raw["choices"][0].get("finish_reason") if raw.get("choices") else None
            )
            served = self._served_model_from_payload(raw if isinstance(raw, dict) else {})
            if served:
                meta["served_model"] = served
            budget = _budget_performance(*_budget_report(usage, raw.get("timings")))
            if budget:
                meta["stream_performance"] = budget
            from .token_usage import coerce_token_usage_record

            usage_detail = coerce_token_usage_record(usage)
            finish = _norm_chat_finish(meta["raw_finish"])
            cut = finish and finish not in _SUCCESS_CHAT_FINISH | _TOOL_CHAT_FINISH
            return DriverResponse(
                text=text,
                error=f"OpenAI chat finished with finish_reason={finish}" if cut else None,
                tokens_in=int(usage_detail.tokens_in),
                tokens_out=int(usage_detail.tokens_out),
                latency_ms=latency,
                model=self.name,
                meta=meta,
            )

        return with_retry(_call)

    def _build_chat_body(self, messages, *, tools=None, system=None,
                         session_id=None, stream=False):
        full_messages = []
        if system:
            full_messages.append({"role": "system", "content": system})
        full_messages.extend(_tool_call_extras_for(self.model, chat_completions_messages(messages)))

        body = {
            "model": self.model,
            "messages": full_messages,
        }
        self._stamp_output_token_limit(body)
        if stream and not self._omit_stream_options:
            body['stream'] = True
            body['stream_options'] = {'include_usage': True}
        elif stream:
            body['stream'] = True
        if stream and self._is_llama_cpp_host():
            body['return_progress'] = True
        self._apply_temperature(body)
        if self.enable_reasoning and not (
            tools and self._uses_openai_gpt5_chat_parameters()
        ):
            body["reasoning"] = {"max_tokens": 1024}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
            if self._uses_openai_gpt5_chat_parameters():
                body["reasoning_effort"] = "none"
        self._prepare_body(
            body,
            messages=full_messages,
            system=system,
            session_id=session_id,
        )
        if stream and self._is_opencode_go_host():
            body.pop('stream_options', None)
        self._apply_openrouter_parallel_tool_calls(body, tools)
        return body

    def chat(
        self,
        messages: list,
        *,
        tools: list | None = None,
        system: str | None = None,
        session_id: str | None = None,
        max_attempts: int = 4,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> DriverResponse:
        url = f"{self.base_url}/chat/completions"
        body = self._build_chat_body(
            messages, tools=tools, system=system, session_id=session_id,
        )

        data = json.dumps(body).encode("utf-8")
        request_attempts = 0
        refused_fields = 0
        fallback_attempted = False
        last_dispatched_body = None

        def _call() -> DriverResponse:
            nonlocal data, fallback_attempted, last_dispatched_body, refused_fields, request_attempts
            request_attempts += 1
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._key()}",
            }
            self._finalize_http_headers(
                headers, session_id=session_id, messages=messages, system=system,
            )
            t0 = time.time()
            raw = None
            try:
                req = http_request(self, url, data=data, headers=headers, method="POST")
                last_dispatched_body = dict(body)
                with http_pool.urlopen(req, timeout=self.timeout) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = http_error_excerpt(e, headers, 500)
                rejected = self._rejected_optional_field(e.code, detail, body)
                # Only refusals of a field so far: no such retry after a timeout.
                if rejected and request_attempts == 1 + refused_fields:
                    refused_fields += 1
                    # Drop the rejected optional field for the rest of the
                    # session and send again so the pilot turn succeeds. The
                    # body gets smaller each time, so this ends.
                    self._drop_optional_field(rejected)
                    body.pop(rejected, None)
                    data = json.dumps(body).encode("utf-8")
                    if is_cancelled is not None and is_cancelled():
                        return DriverResponse(
                            text="", model=self.name,
                            error="cancelled before provider fallback",
                            latency_ms=(time.time() - t0) * 1000.0,
                        )
                    fallback_attempted = True
                    again = _call()
                    if again.error:
                        again.meta = {**(again.meta or {}), "recovery_attempted": True,
                                      "retry_attempts": request_attempts}
                    return again
                else:
                    nxt = (
                        self._pool_rotate_on_http_error(e.code, detail)
                        if max_attempts > 1 and request_attempts == 1 else None
                    )
                    if nxt:
                        headers["Authorization"] = f"Bearer {self._key()}"
                        if is_cancelled is not None and is_cancelled():
                            return DriverResponse(
                                text="", model=self.name,
                                error="cancelled before provider fallback",
                                latency_ms=(time.time() - t0) * 1000.0,
                            )
                        try:
                            request_attempts += 1
                            fallback_attempted = True
                            req = http_request(
                                self,
                                url, data=data, headers=headers, method="POST",
                            )
                            last_dispatched_body = dict(body)
                            with http_pool.urlopen(req, timeout=self.timeout) as resp:
                                raw = json.loads(resp.read().decode("utf-8"))
                        except urllib.error.HTTPError as e2:
                            d2 = http_error_excerpt(e2, headers, 500)
                            return DriverResponse(
                                text="", model=self.name,
                                error=f"HTTP {e2.code}: {d2}",
                                latency_ms=(time.time() - t0) * 1000.0,
                                meta={"recovery_attempted": True,
                                      "retry_attempts": request_attempts},
                            )
                        except Exception as e2:
                            return DriverResponse(
                                text="", model=self.name, error=repr(e2),
                                latency_ms=(time.time() - t0) * 1000.0,
                                meta={"recovery_attempted": True,
                                      "retry_attempts": request_attempts},
                            )
                    else:
                        return DriverResponse(
                            text="", model=self.name, error=f"HTTP {e.code}: {detail}",
                            latency_ms=(time.time() - t0) * 1000.0,
                        )
            except Exception as e:
                return DriverResponse(
                    text="", model=self.name, error=repr(e),
                    latency_ms=(time.time() - t0) * 1000.0,
                )

            latency = (time.time() - t0) * 1000.0
            try:
                choice = raw["choices"][0]
                message_obj = choice["message"]
                text = _content_text(message_obj.get("content"))
                tool_calls = message_obj.get("tool_calls") or []
                finish_reason = str(choice.get("finish_reason") or "")
            except (KeyError, IndexError, TypeError, AttributeError):
                return DriverResponse(
                    text="", model=self.name, error=f"unexpected response shape: {str(raw)[:300]}",
                    latency_ms=latency,
                )

            if not tool_calls:
                legacy = message_obj.get("function_call")
                if isinstance(legacy, dict) and str(legacy.get("name") or "").strip():
                    tool_calls = [{
                        "id": str(message_obj.get("function_call_id") or ""),
                        "type": "function",
                        "function": legacy,
                    }]
                    if not finish_reason:
                        finish_reason = "function_call"

            reasoning = extract_reasoning(message_obj)
            pure_text = strip_think_blocks(text)
            executable, incomplete_tools = _split_chat_tool_calls(tool_calls)
            # A clean stop with whole calls counts, as in a stream (llama.cpp, Qwen).
            if _norm_chat_finish(finish_reason) not in _TOOL_CHAT_FINISH | _SUCCESS_CHAT_FINISH:
                executable, withheld = [], list(executable) + list(incomplete_tools)
                incomplete_tools = withheld
            stream_terminal, chat_error = _openai_chat_terminal(
                finish_reason,
                executable=executable,
                incomplete_tools=incomplete_tools,
                stream_started=bool(pure_text or executable or incomplete_tools or reasoning),
            )

            usage = raw.get("usage", {}) or {}
            meta = self._usage_meta(usage)
            meta.update({
                "tool_calls": executable,
                "reasoning": reasoning,
                "finish_reason": finish_reason,
                "stream_terminal": stream_terminal,
            })
            if "reasoning_content" in message_obj:
                raw_reasoning_content = message_obj.get("reasoning_content")
                meta["reasoning_content"] = (
                    "" if raw_reasoning_content is None
                    else str(raw_reasoning_content)
                )
            elif (isinstance(message_obj.get("reasoning"), str) and message_obj["reasoning"]
                  and not reasoning_is_sealed(message_obj.get("reasoning_details"))):
                meta["reasoning_content"] = message_obj["reasoning"]
            if incomplete_tools:
                meta["incomplete_tool_calls"] = incomplete_tools
            served = self._served_model_from_payload(raw if isinstance(raw, dict) else {})
            if served:
                meta["served_model"] = served
            budget = _budget_performance(*_budget_report(usage, raw.get("timings")))
            if budget:
                meta["stream_performance"] = budget
            from .token_usage import coerce_token_usage_record

            usage_detail = coerce_token_usage_record(usage)
            return DriverResponse(
                text=pure_text,
                tokens_in=int(usage_detail.tokens_in),
                tokens_out=int(usage_detail.tokens_out),
                latency_ms=latency,
                model=self.name,
                error=chat_error,
                meta=meta,
            )

        result = with_retry(
            _call, max_attempts=max_attempts, is_cancelled=is_cancelled,
        )
        result.meta = dict(result.meta or {})
        result.meta["retry_attempts"] = max(
            request_attempts, int(result.meta.get("retry_attempts", 0) or 0),
        )
        if fallback_attempted:
            result.meta["recovery_attempted"] = True
        return self._attach_omitted_provider_controls(result, last_dispatched_body)

    def chat_stream(
        self,
        messages: list,
        *,
        tools: list | None = None,
        system: str | None = None,
        on_delta: Callable[[str], None],
        session_id: str | None = None,
        on_reasoning_delta: Callable[[str], None] | None = None,
        on_tool_hint: Callable[[str], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        on_wait_notice: Callable[[str], None] | None = None,
    ) -> DriverResponse:
        url = f"{self.base_url}/chat/completions"
        last_progress_notice: list = [None]

        def _on_prompt_progress(progress: dict) -> None:
            now = time.monotonic()
            last = last_progress_notice[0]
            if last is not None and now - last < PROMPT_PROGRESS_NOTICE_SEC:
                return
            notice = prompt_progress_notice(progress)
            if notice and on_wait_notice is not None:
                last_progress_notice[0] = now
                on_wait_notice(notice)

        body: dict = {}
        data = b""
        stream_request_attempts = 0
        last_dispatched_body = None
        used_chat_fallback = False
        output_cap_lowered = False

        def _mark_http_fallback(response: DriverResponse) -> DriverResponse:
            nonlocal used_chat_fallback
            used_chat_fallback = True
            response.meta = dict(response.meta or {})
            nested_attempts = response.meta.get("retry_attempts", 1)
            if not isinstance(nested_attempts, int) or isinstance(nested_attempts, bool):
                nested_attempts = 1
            if nested_attempts == 0:
                response = self._attach_omitted_provider_controls(
                    response, last_dispatched_body,
                )
            response.meta["retry_attempts"] = stream_request_attempts + nested_attempts
            response.meta["recovery_attempted"] = True
            return response

        def _response_from_acc(
            acc: _OpenAIChatSseAccumulator,
            *,
            t0: float,
            transport_error: str | None = None,
        ) -> DriverResponse:
            parsed = acc.finalize(transport_error=transport_error)
            meta = {
                "tool_calls": parsed["tool_calls"],
                "reasoning": parsed["reasoning"],
                "finish_reason": parsed["finish_reason"],
                "stream_started": parsed["stream_started"],
                "stream_terminal": parsed["stream_terminal"],
                "malformed_sse_chunks": parsed["malformed_sse_chunks"],
                "saw_done": parsed["saw_done"],
            }
            if parsed["reasoning_content"] is not None:
                meta["reasoning_content"] = parsed["reasoning_content"]
            if parsed["incomplete_tool_calls"]:
                meta["incomplete_tool_calls"] = parsed["incomplete_tool_calls"]
            if parsed["stream_has_cache_read"]:
                meta["cache_read_tokens"] = parsed["cached_tokens"]
            if parsed["stream_has_cache_write"]:
                meta["cache_write_tokens"] = parsed["cache_write_tokens"]
            if parsed["stream_raw_usage"] is not None:
                meta["raw_usage"] = parsed["stream_raw_usage"]
            if parsed["provider_cost_usd"] is not None:
                meta["provider_cost_usd"] = parsed["provider_cost_usd"]
            if parsed["served_model"]:
                meta["served_model"] = parsed["served_model"]
            if parsed["stream_performance"]:
                meta["stream_performance"] = parsed["stream_performance"]
            return DriverResponse(
                text=parsed["text"],
                tokens_in=parsed["tokens_in"],
                tokens_out=parsed["tokens_out"],
                latency_ms=(time.time() - t0) * 1000.0,
                model=self.name,
                error=parsed["error"],
                meta=meta,
            )

        def _call() -> DriverResponse:
            nonlocal data, last_dispatched_body, output_cap_lowered
            nonlocal stream_request_attempts
            stream_request_attempts += 1
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._key()}",
            }
            self._finalize_http_headers(
                headers, session_id=session_id, messages=messages, system=system,
            )
            t0 = time.time()
            acc = _OpenAIChatSseAccumulator(
                on_delta=on_delta,
                on_reasoning_delta=on_reasoning_delta,
                on_tool_hint=on_tool_hint,
                on_prompt_progress=_on_prompt_progress if on_wait_notice is not None else None,
                end_on_finish=self._is_llama_cpp_host(),
            )

            req = http_request(self, url, data=data, headers=headers, method="POST")
            last_dispatched_body = dict(body)
            local_cutoff = ""
            idle_armed = False
            try:
                from pmharness.drivers.codex_responses import (
                    _arm_post_answer_idle_timeout,
                )

                with http_pool.urlopen(req, timeout=self.timeout) as resp:
                    idle_armed = False
                    keepalives = 0
                    # Go can pause between reasoning and its real terminal.
                    # Only local llama.cpp keeps the short post-answer cutoff.
                    arm_go_idle = (
                        self._is_llama_cpp_host()
                    )
                    for line in resp:
                        if not acc.feed(line):
                            stream_options = body.get("stream_options")
                            requested_usage = (
                                self._is_llama_cpp_host()
                                and isinstance(stream_options, dict)
                                and stream_options.get("include_usage") is True
                            )
                            if (requested_usage and bool(acc.finish_reason)
                                    and acc.stream_raw_usage is None):
                                _drain_llama_cpp_usage_tail(resp, acc)
                            break
                        if not acc.stream_started:
                            continue
                        if not arm_go_idle:
                            continue
                        raw = (
                            line.decode("utf-8", "replace").strip()
                            if isinstance(line, bytes)
                            else str(line).strip()
                        )
                        if not raw or not raw.startswith("data:"):
                            keepalives += 1
                            if keepalives >= 8:
                                local_cutoff = "local_keepalive_cutoff_count"
                                break
                            continue
                        keepalives = 0
                        idle_armed = _arm_post_answer_idle_timeout(resp, 2.0) or idle_armed
            except urllib.error.HTTPError as e:
                detail = http_error_excerpt(e, headers, 500)
                # Endpoint rejected an optional field: drop it for the
                # session and fall back to the non-streaming chat() (which shares
                # the retry path) so the turn still succeeds. Only safe before any
                # tokens streamed -- otherwise a partial stream would double-emit.
                rejected = self._rejected_optional_field(e.code, detail, body)
                if stream_request_attempts == 1 and not acc.stream_started and rejected:
                    self._drop_optional_field(rejected)
                    return _mark_http_fallback(self.chat(
                        messages, tools=tools, system=system, session_id=session_id,
                        max_attempts=1,
                        is_cancelled=is_cancelled,
                    ))
                # Muse/OpenCode Go sometimes 400s a stream with an empty
                # chat.completion stub and no error text. Retry once via
                # non-streaming chat() (drops stream-only fields) before any
                # content/reasoning/tool delta. Never after stream activity;
                # never for an actionable 400; never via chat_stream.
                if (stream_request_attempts == 1 and not acc.stream_started
                        and self._is_empty_chat_completion_400_stub(e.code, detail)):
                    return _mark_http_fallback(self.chat(
                        messages, tools=tools, system=system, session_id=session_id,
                        max_attempts=1,
                        is_cancelled=is_cancelled,
                    ))
                # A credit-limited 402 names the output the account can pay
                # for. Send the same request once more with that output cap.
                if e.code == 402 and not acc.stream_started and not output_cap_lowered:
                    field = self._output_token_limit_field()
                    afford = error_classifier.affordable_output_tokens(detail)
                    cap = body.get(field)
                    if (afford is not None and afford >= _MIN_AFFORDABLE_OUTPUT
                            and (not isinstance(cap, int) or afford < cap)):
                        output_cap_lowered = True
                        body[field] = afford
                        data = json.dumps(body).encode("utf-8")
                        return _call()
                # Pool rotate only before any tokens streamed (same safety rule).
                if stream_request_attempts == 1 and not acc.stream_started:
                    nxt = self._pool_rotate_on_http_error(e.code, detail)
                    if nxt:
                        return _mark_http_fallback(self.chat(
                            messages, tools=tools, system=system,
                            session_id=session_id, max_attempts=1,
                            is_cancelled=is_cancelled,
                        ))
                return _response_from_acc(
                    acc, t0=t0, transport_error=f"HTTP {e.code}: {detail}",
                )
            except Exception as e:
                result = _response_from_acc(acc, t0=t0, transport_error=repr(e))
                if idle_armed and isinstance(e, TimeoutError):
                    result.meta.setdefault("stream_performance", {})["local_idle_cutoff_count"] = 1
                return result

            result = _response_from_acc(acc, t0=t0)
            if local_cutoff:
                result.meta.setdefault("stream_performance", {})[local_cutoff] = 1
            return result

        def _one_stream(msgs: list) -> DriverResponse:
            nonlocal body, data, last_dispatched_body, messages
            nonlocal stream_request_attempts, used_chat_fallback
            messages = msgs
            stream_request_attempts = 0
            last_dispatched_body = None
            used_chat_fallback = False
            body = self._build_chat_body(
                msgs, tools=tools, system=system, session_id=session_id, stream=True,
            )
            data = json.dumps(body).encode("utf-8")
            response = with_retry(_call, is_cancelled=is_cancelled)
            if used_chat_fallback:
                return response
            return self._attach_omitted_provider_controls(
                response, last_dispatched_body,
            )

        def _recover_one_stream(
            first_response: DriverResponse, request_messages: list,
        ) -> tuple[DriverResponse, bool]:
            first_meta = first_response.meta or {}
            if (first_meta.get("recovery_attempted")
                    or first_meta.get("incomplete_retry_attempted")):
                return first_response, False
            tool_retry = self._incomplete_tool_retry_eligible(
                first_response, tools=tools,
            )
            missing_terminal = (
                self._is_opencode_go_host()
                and first_meta.get("stream_terminal") in {"incomplete", "empty"}
                and not first_meta.get("finish_reason")
                and not first_meta.get("tool_calls")
                and not first_meta.get("incomplete_tool_calls")
                and bool(first_response.text or first_meta.get("reasoning"))
            )
            if not (tool_retry or missing_terminal or is_transport_timeout(first_response)):
                return first_response, False
            if is_cancelled and is_cancelled():
                return first_response, False
            retry = self.chat(
                request_messages, tools=tools, system=system, session_id=session_id,
                max_attempts=1,
                is_cancelled=is_cancelled,
            )
            retry_meta = retry.meta or {}
            recovered = (
                retry.error is None
                and not retry_meta.get("incomplete_tool_calls")
                and retry_meta.get("stream_terminal") in {"stop", "tool_calls"}
                and (not tool_retry or bool(retry_meta.get("tool_calls")))
            ) if tool_retry else not retry.error
            authoritative = (
                recovered or recovery_response_is_authoritative(retry)
                if tool_retry else recovery_response_is_authoritative(retry)
            )
            result = merge_recovery_response(
                first_response, retry,
                recovered=recovered, prefer_retry=authoritative,
            )
            if tool_retry:
                result.meta["incomplete_retry_attempted"] = True
                result.meta["incomplete_retry_recovered"] = recovered
                if recovered and first_response.text:
                    result.text = ""
            return result, tool_retry

        first, tool_retry = _recover_one_stream(_one_stream(list(messages)), list(messages))
        if tool_retry:
            return first
        if not _length_continue_eligible(first):
            return first

        parts = [first.text]
        tin = first.tokens_in
        tout = first.tokens_out
        last = first
        attempts = [first]
        latency = first.latency_ms
        working = list(messages)
        for attempt in range(_OPENAI_MAX_LENGTH_CONTINUES):
            if is_cancelled is not None and is_cancelled():
                meta = length_attempt_meta(attempts, last)
                meta["length_continues"] = attempt
                return DriverResponse(
                    text="".join(parts),
                    tokens_in=tin,
                    tokens_out=tout,
                    latency_ms=latency,
                    model=self.name,
                    error=last.error,
                    meta=meta,
                )
            working = list(working)
            working.append({"role": "assistant", "content": last.text})
            working.append({"role": "user", "content": LENGTH_CONTINUE_PROMPT})
            prior = last
            nxt, tool_retry = _recover_one_stream(_one_stream(working), working)
            attempts.append(nxt)
            tin += nxt.tokens_in
            tout += nxt.tokens_out
            latency += nxt.latency_ms
            parts.append(nxt.text or "")
            last = nxt
            if tool_retry:
                meta = length_attempt_meta(attempts, nxt)
                meta["length_continues"] = attempt + 1
                return DriverResponse(
                    text="".join(parts), tokens_in=tin, tokens_out=tout,
                    latency_ms=latency, model=self.name, error=nxt.error,
                    meta=meta,
                )
            if (nxt.meta or {}).get("incomplete_tool_calls"):
                return DriverResponse(
                    text="".join(parts), tokens_in=tin, tokens_out=tout,
                    latency_ms=latency, model=self.name, error=nxt.error,
                    meta=length_attempt_meta(attempts, nxt),
                )
            if nxt.error and not _length_continue_eligible(nxt):
                authoritative = recovery_response_is_authoritative(nxt)
                terminal = nxt if authoritative else prior
                meta = length_attempt_meta(attempts, terminal)
                meta["length_continues"] = attempt
                if not authoritative:
                    meta["continuation_error"] = nxt.error
                return DriverResponse(
                    text="".join(parts),
                    tokens_in=tin,
                    tokens_out=tout,
                    latency_ms=latency,
                    model=self.name,
                    error=terminal.error,
                    meta=meta,
                )
            if not _length_continue_eligible(nxt):
                meta = length_attempt_meta(attempts, nxt)
                meta["length_continues"] = attempt + 1
                return DriverResponse(
                    text="".join(parts),
                    tokens_in=tin,
                    tokens_out=tout,
                    latency_ms=latency,
                    model=self.name,
                    error=nxt.error,
                    meta=meta,
                )
        meta = length_attempt_meta(attempts, last)
        meta["length_continues"] = _OPENAI_MAX_LENGTH_CONTINUES
        return DriverResponse(
            text="".join(parts),
            tokens_in=tin,
            tokens_out=tout,
            latency_ms=latency,
            model=self.name,
            error=(
                "response remained incomplete after "
                f"{_OPENAI_MAX_LENGTH_CONTINUES} continuation attempts"
            ),
            meta=meta,
        )
