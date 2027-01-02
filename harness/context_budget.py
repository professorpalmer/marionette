import os
import copy
import json
import math
import re
import hashlib
import logging
from dataclasses import dataclass, field
from typing import Tuple, List, Dict, Optional, Any, Callable, Union

CompactionCallback = Callable[[int, int, str], None]

logger = logging.getLogger(__name__)

PERSISTED_OUTPUT_TAG = "<persisted-output>"
PERSISTED_OUTPUT_CLOSING_TAG = "</persisted-output>"

# Token<->char conversion and window fractions adapted from Hermes
# budget_for_context_window. Caps stay Marionette's historical defaults.
_CHARS_PER_TOKEN: int = 4
_PER_RESULT_WINDOW_FRACTION: float = 0.15
_PER_TURN_WINDOW_FRACTION: float = 0.30

# Large-window growth: 2% of the window per result (16k chars at 200k
# tokens), 12% per tool batch, read_file twice the result cap.
_LARGE_RESULT_FRACTION: float = 0.02
_LARGE_RESULT_CEILING: int = 16_000
_LARGE_TURN_FRACTION: float = 0.12
_LARGE_TURN_CEILING: int = 96_000
_READ_FILE_FACTOR: int = 2

# Floors keep a usable preview under tiny windows. Lower than Hermes's
# 8K/16K so both dimensions can still scale under Marionette's 8K/48K caps.
_MIN_RESULT_SIZE_CHARS: int = 2_000
_MIN_TURN_BUDGET_CHARS: int = 8_000

_MEDIA_MARKERS = (
    "data:image/",
    "content-type: image/",
    "<img ",
    "![",
)


def truncate_bytes(content: str, max_bytes: int) -> str:
    """Truncate content to at most max_bytes UTF-8 bytes without splitting a
    multibyte character. Always returns valid text."""
    if max_bytes <= 0:
        return ""
    encoded = content.encode("utf-8")
    if len(encoded) <= max_bytes:
        return content
    # Decode the leading max_bytes, dropping any partial trailing character.
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def serialized_history_bytes(messages: Any) -> int:
    """UTF-8 byte length of json-serialized history. Never raises.

    HTTP 413 is a byte-size error. Inline data-URL image payloads dominate
    that budget and must be counted exactly — token heuristics price images
    cheap and will report "no progress" after a compact that freed megabytes.
    """
    try:
        if not isinstance(messages, (list, tuple)):
            return 0
        payload = json.dumps(messages, default=str, ensure_ascii=False)
        return len(payload.encode("utf-8"))
    except Exception:
        return 0


_IMAGE_REMOVED_DURING_COMPACTION = "[image removed during compaction]"


def _is_image_url_part(part: Any) -> bool:
    return isinstance(part, dict) and part.get("type") == "image_url"


def age_history_images(messages: Any, keep_last_user: bool = True) -> list:
    """Replace stale ``image_url`` parts with a text marker. Copies only.

    Walks each message; list-of-parts content has ``image_url`` parts swapped
    for ``{"type": "text", "text": "[image removed during compaction]"}``.
    When ``keep_last_user`` is True, image parts on the most recent user
    message are kept (the live tail the model still needs to see).
    """
    if not isinstance(messages, list):
        return []
    try:
        last_user_idx = -1
        if keep_last_user:
            for i in range(len(messages) - 1, -1, -1):
                msg = messages[i]
                if isinstance(msg, dict) and msg.get("role") == "user":
                    last_user_idx = i
                    break
        aged: list = []
        for i, msg in enumerate(messages):
            if not isinstance(msg, dict):
                aged.append(copy.deepcopy(msg))
                continue
            cloned = copy.deepcopy(msg)
            if keep_last_user and i == last_user_idx:
                aged.append(cloned)
                continue
            content = cloned.get("content")
            if isinstance(content, list):
                cloned["content"] = [
                    (
                        {"type": "text", "text": _IMAGE_REMOVED_DURING_COMPACTION}
                        if _is_image_url_part(part)
                        else part
                    )
                    for part in content
                ]
            aged.append(cloned)
        return aged
    except Exception:
        # Never hand the caller an empty list for a non-empty history
        # (emergency compact assigns this onto `_history`).
        return list(messages) if isinstance(messages, list) else []


def content_hash(content: str, length: int = 12) -> str:
    """Stable short hex hash of content for dedupe of identical large outputs."""
    if not isinstance(content, str):
        content = "" if content is None else str(content)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return digest[:length]


def _default_max_result() -> int:
    try:
        return int(os.environ.get("HARNESS_MAX_TOOL_RESULT_CHARS", "8000"))
    except ValueError:
        return 8000


def _default_turn_budget() -> int:
    try:
        return int(os.environ.get("HARNESS_TURN_BUDGET_CHARS", "48000"))
    except ValueError:
        return 48000


@dataclass(frozen=True)
class BudgetConfig:
    max_result_chars: int = field(default_factory=_default_max_result)
    turn_budget_chars: int = field(default_factory=_default_turn_budget)
    preview_chars: int = 1500
    tool_overrides: Dict[str, Union[int, float]] = field(default_factory=dict)

    def resolve_threshold(self, tool_name: str) -> Union[int, float]:
        """Resolve the Layer-2 persistence threshold for a tool.

        Callers may explicitly opt a tool out of persistence with an infinite
        override. No tool is unbounded by default because that would bypass the
        savings gate for ordinary large results.
        """
        name = (tool_name or "").strip()
        if name in self.tool_overrides:
            return self.tool_overrides[name]
        return self.max_result_chars


def _scaled_cap(env_name: str, env_default: Callable[[], int], window_chars: int,
                fraction: float, ceiling: int) -> int:
    """Cap that grows with the window, unless the operator pinned it in env."""
    legacy = env_default()
    if os.environ.get(env_name, "").strip():
        return legacy
    return max(legacy, min(int(window_chars * fraction), ceiling))


def budget_for_context_window(context_length: Optional[int]) -> BudgetConfig:
    """Return a BudgetConfig scaled to the active model's context window.

    Small windows shrink proportionally (Hermes fractions), floored so a
    usable preview always survives. Large windows grow the caps up to
    ``_LARGE_RESULT_CEILING`` / ``_LARGE_TURN_CEILING``: a spilled result costs
    one more provider step to read back, and on a 200k window a 16k-char
    result is 2% of the context. ``read_file`` gets ``_READ_FILE_FACTOR`` times
    the result cap because the model asked for that text. An env cap
    (``HARNESS_MAX_TOOL_RESULT_CHARS`` / ``HARNESS_TURN_BUDGET_CHARS``) pins the
    cap. Invalid / missing lengths keep the historical defaults.
    """
    if not context_length or context_length <= 0:
        return BudgetConfig(max_result_chars=_default_max_result(),
                            turn_budget_chars=_default_turn_budget())

    window_chars = int(context_length) * _CHARS_PER_TOKEN
    cap_result = _scaled_cap("HARNESS_MAX_TOOL_RESULT_CHARS", _default_max_result, window_chars,
                             _LARGE_RESULT_FRACTION, _LARGE_RESULT_CEILING)
    cap_turn = _scaled_cap("HARNESS_TURN_BUDGET_CHARS", _default_turn_budget, window_chars,
                           _LARGE_TURN_FRACTION, _LARGE_TURN_CEILING)
    per_result = int(window_chars * _PER_RESULT_WINDOW_FRACTION)
    per_turn = int(window_chars * _PER_TURN_WINDOW_FRACTION)

    per_result = max(_MIN_RESULT_SIZE_CHARS, min(per_result, cap_result))
    per_turn = max(_MIN_TURN_BUDGET_CHARS, min(per_turn, cap_turn))
    read_cap = min(per_result * _READ_FILE_FACTOR, max(per_turn, per_result))

    return BudgetConfig(
        max_result_chars=per_result,
        turn_budget_chars=per_turn,
        preview_chars=1500,
        tool_overrides={"read_file": read_cap} if read_cap > per_result else {},
    )


_ERROR_LINE = re.compile(
    r"^[ \t]*(?:(?:E  |error\b|fatal\b|panic\b|FAILED\b|FAIL\b|Traceback \(most recent)"
    r"|[\w.]*(?:Error|Exception):"
    r"|(?:[A-Z]:)?[^\s:]+(?::\d+(?::\d+)?:?|\(\d+(?:,\d+)?\):) (?:fatal )?error\b).*",
    re.MULTILINE | re.IGNORECASE,
)


def hidden_error_lines(text: str, start: int, end: int, max_chars: int = 600) -> str:
    """The first and last error lines of ``text[start:end]`` with line numbers, or "".

    A preview keeps the head and the tail of command output. A compiler or a
    test runner can print the cause between them (idea from OpenClaw, MIT).
    """
    keep = min(5, (max_chars - 60) // 30)
    if keep < 1 or start >= end:
        return ""
    # Whole lines: an offset in a line would cut a word, and "errors" is no "error".
    start = text.rfind("\n", 0, start) + 1
    first: List[Any] = []
    last: List[Any] = []
    for match in _ERROR_LINE.finditer(text, start):
        if match.start() >= end:
            break
        if len(first) < min(3, keep):
            first.append(match)
        elif keep > 1:
            last = [*last, match][-max(1, keep - 3):]
    if not first:
        return ""
    shown = first[:keep - len(last)] + last
    room = (max_chars - 60) // len(shown) - 10
    rows = [f"{text.count(chr(10), 0, m.start()) + 1}: {m.group().strip()[:room]}" for m in shown]
    return "Error lines in the omitted part (line: text):\n" + "\n".join(rows)


def generate_preview(
    content: str,
    max_chars: int = 1500,
    head_tail: bool = False,
    tail_chars: Optional[int] = None,
) -> Tuple[str, bool]:
    """Truncate content to a preview. Returns (preview, has_more).

    Default (head_tail=False): keep the head, truncating at the last newline
    within max_chars. Backward-compatible with the original behavior.

    head_tail=True: keep the first N and last M lines/chars so the error at the
    end of command output is preserved. When tail_chars is None it defaults to
    a third of max_chars. The two halves are joined with an elision marker.
    """
    if len(content) <= max_chars:
        return content, False

    if not head_tail:
        truncated = content[:max_chars]
        last_nl = truncated.rfind("\n")
        if last_nl > max_chars // 2:
            truncated = truncated[:last_nl + 1]
        return truncated, True

    tail = tail_chars if tail_chars is not None else max(1, max_chars // 3)
    tail = min(tail, max_chars)
    head_budget = max_chars - tail

    def cut_head(budget: int) -> str:
        head = content[:budget]
        head_nl = head.rfind("\n")
        return head[:head_nl + 1] if head_nl > budget // 2 else head

    room = head_budget // 2
    head = cut_head(head_budget)
    errors = hidden_error_lines(content, len(head), len(content) - tail, room)
    if errors:
        # The error lines take their room from the head, which then hides more.
        head = cut_head(head_budget - room)
        errors = hidden_error_lines(content, len(head), len(content) - tail, room)

    tail_part = content[-tail:] if tail > 0 else ""
    tail_nl = tail_part.find("\n")
    # A window that starts at a line start has no cut line to drop.
    if 0 <= tail_nl < tail // 2 and content[-tail - 1] != "\n":
        tail_part = tail_part[tail_nl + 1:]

    omitted = len(content) - len(head) - len(tail_part)
    marker = f"\n... [omitted {omitted:,} characters] ...\n"
    if errors:
        marker += errors + "\n...\n"
    return head + marker + tail_part, True


# Tools whose failure summary lands at the end of the output.
_COMMAND_OUTPUT_TOOLS = frozenset({"run_command", "run_command_batch", "run_ipython", "show_kernel"})


def _looks_like_command_result(result_id: str) -> bool:
    """Heuristic: command-like results benefit from head+tail preview because
    the failure usually lands at the end of the output."""
    rid = (result_id or "").lower()
    return any(tok in rid for tok in ("command", "cmd", "shell", "bash", "exec", "run"))


def _index_hash(digest: str, session_id: str) -> str:
    """Spill index hash: keyed for a sealed session, ``digest`` unchanged otherwise."""
    from harness import seal

    codec = seal.codec_for(session_id) if session_id else None
    return codec.name_tag(digest) if codec is not None else digest


_FILE_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def _file_stem(result_id: str) -> str:
    """The result id when it is a safe file name, else a hash of it.

    A Gemini tool call id through LiteLLM holds a base64 thought signature
    ("/", "+", "=") and can be longer than a file name may be.
    """
    if _FILE_SAFE_ID.match(result_id) and result_id not in (".", ".."):
        return result_id
    return "call-" + hashlib.sha256(result_id.encode("utf-8", "replace")).hexdigest()[:24]


def spill_to_disk(
    content: str,
    result_id: str,
    state_dir: str,
    dedupe: bool = False,
    session_id: str = "",
) -> str:
    """Write FULL content to {state_dir}/pmharness-results/{result_id}.txt.

    When dedupe is True a stable content-hash suffix is appended to the file
    name so identical large outputs collapse onto a single file on disk. A
    sealed session writes a sealed file (read back with ``seal.read_file``)
    and names it with a keyed tag instead of the plaintext hash.
    """
    from harness import seal

    codec = seal.codec_for(session_id) if session_id else None
    abs_state_dir = os.path.abspath(state_dir)
    target_dir = os.path.join(abs_state_dir, "pmharness-results")
    os.makedirs(target_dir, exist_ok=True)
    stem = _file_stem(result_id)
    if dedupe:
        digest = content_hash(content)
        file_name = f"{stem}-{codec.name_tag(digest) if codec else digest}.txt"
    else:
        file_name = f"{stem}.txt"
    file_path = os.path.join(target_dir, file_name)
    if codec is not None:
        seal.write_file(codec, file_path, content.encode("utf-8", errors="replace"))
    else:
        with open(file_path, "w", encoding="utf-8", errors="replace") as f:
            f.write(content)
    # Forward slashes everywhere: the path is echoed to the model (which reads
    # it back via read_file), and Windows accepts both separators anyway.
    return file_path.replace(os.sep, "/")


def build_persisted_message(
    preview: str,
    has_more: bool,
    original_size: int,
    file_path: str,
    spill_uri: Optional[str] = None,
    head_tail: Optional[bool] = None,
    shared_limit: int = 0,
) -> str:
    """Build the <persisted-output> replacement block.

    shared_limit: the limit of all results of one step, when that limit and not
    the size of this result is the reason.

    head_tail: the preview shape that generate_preview used. When None the
    shape is guessed from the elision marker, which content can also hold.

    The preview is passed through verbatim; because generate_preview slices on
    character boundaries the preview never splits a multibyte character.
    """
    size_kb = original_size / 1024
    if round(size_kb, 1) >= 1024:
        size_str = f"{size_kb / 1024:.1f} MB"
    else:
        size_str = f"{size_kb:.1f} KB"

    if head_tail is None:
        head_tail = "... [omitted" in preview
    label = "head and tail" if head_tail else f"first {len(preview)} chars"

    msg = f"{PERSISTED_OUTPUT_TAG}\n"
    if shared_limit:
        msg += (
            f"The results of this step together passed {shared_limit:,} characters, so this one "
            f"({original_size:,} characters, {size_str}) was cut. Read less in one step.\n"
        )
    else:
        msg += f"This tool result was too large ({original_size:,} characters, {size_str}).\n"
    msg += f"Full output saved to: {file_path}\n"
    if spill_uri:
        msg += f"Also addressable as: {spill_uri} (read_file works on this URI; search_state finds it)\n"
    msg += "Use read_file with start_line and limit to read specific sections\n\n"
    msg += f"Preview ({label}):\n"
    msg += preview
    if has_more:
        msg += "\n..."
    msg += f"\n{PERSISTED_OUTPUT_CLOSING_TAG}"
    return msg


_PREVIEW_START = re.compile(r"sections\n\nPreview \([^\n]*\):\n")


def persisted_preview(block: str) -> Optional[str]:
    """The preview text of a block from build_persisted_message, else None."""
    if not block.startswith(PERSISTED_OUTPUT_TAG + "\n"):
        return None
    start = _PREVIEW_START.search(block)
    return block[start.end():] if start else None


def truncate_spill_read(content: str, max_chars: Union[int, float], path: str) -> str:
    """Inline cut of a read of an already spilled file. Writes no new file."""
    if len(content) <= max_chars:
        return content
    head, _ = generate_preview(content, max_chars=int(max_chars))
    return (
        f"{head}\n... [read cut at {len(head):,} of {len(content):,} characters. "
        f"The full text stays at {path}: read_file it again with start_line and limit "
        f"for the rest.]"
    )


def _notify_compaction(
    on_compaction: Optional[CompactionCallback],
    original_chars: int,
    compact_chars: int,
    reason: str,
) -> None:
    if on_compaction is None or compact_chars >= original_chars:
        return
    try:
        on_compaction(original_chars, compact_chars, reason)
    except Exception:
        pass


def looks_like_media(content: str) -> bool:
    head = (content or "")[:4000]
    lowered = head.lower()
    return any(
        marker in (head if marker == "![" else lowered)
        for marker in _MEDIA_MARKERS
    )


def sensitive_tool_names() -> frozenset:
    raw = os.environ.get("HARNESS_SPILL_SENSITIVE_TOOLS", "")
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def can_externalize(
    content: str,
    tool_name: Optional[str] = None,
    *,
    has_read_tool: bool = True,
) -> bool:
    """Leave media, sensitive tools, and read-less sessions inline."""
    if not has_read_tool:
        return False
    if looks_like_media(content):
        return False
    if (tool_name or "") in sensitive_tool_names():
        return False
    return True


def maybe_persist_result(
    content: str,
    result_id: str,
    state_dir: str,
    config: BudgetConfig,
    threshold: Optional[Union[int, float]] = None,
    head_tail: Optional[bool] = None,
    dedupe: bool = False,
    on_compaction: Optional[CompactionCallback] = None,
    spill_session_id: Optional[str] = None,
    tool_name: Optional[str] = None,
    has_read_tool: bool = True,
    shared_limit: int = 0,
) -> str:
    """Layer 2: persist oversized result, return preview + path. Falls back to inline truncation if write fails.

    spill_session_id: when set, the spilled file is indexed in the spill
    registry and the replacement message carries a durable spill:// URI in
    addition to the filesystem path. Registration failures are silent -- the
    path fallback always remains usable.

    head_tail: when True the preview shows the first and last lines of the
    output; when None (default) a smart default is used that enables head+tail
    for command-like results so the trailing error is visible.
    dedupe: when True the persisted file name carries a content-hash suffix so
    identical large outputs share one file.
    tool_name: optional tool kind for a configured per-tool override.
    has_read_tool: when False, keep oversized output inline because the
    model cannot retrieve a spill URI.
    """
    if threshold is not None:
        effective_threshold = threshold
    else:
        resolved_name = (tool_name or "").strip()
        effective_threshold = config.resolve_threshold(resolved_name)

    # Explicit unbounded thresholds skip persistence.
    if isinstance(effective_threshold, float) and math.isinf(effective_threshold):
        return content

    if len(content) <= effective_threshold:
        return content

    if not can_externalize(content, tool_name, has_read_tool=has_read_tool):
        return content

    if head_tail is None:
        # Provider tool-call ids (call_*, toolu_*) are random; the tool kind
        # is the real signal. The id heuristic only serves callers without it.
        name = (tool_name or "").strip()
        head_tail = name in _COMMAND_OUTPUT_TOOLS if name else _looks_like_command_result(result_id)

    preview, has_more = generate_preview(
        content, max_chars=config.preview_chars, head_tail=head_tail
    )

    original_len = len(content)
    estimated_path = os.path.join(
        os.path.abspath(state_dir), "pmharness-results", f"{_file_stem(result_id)}.txt"
    ).replace(os.sep, "/")
    estimated_uri = None
    if spill_session_id:
        try:
            from harness.spill_registry import spill_uri

            estimated_uri = spill_uri(spill_session_id, result_id)
        except Exception:
            estimated_uri = None
    shown_head_tail = bool(head_tail and has_more)
    estimated_result = build_persisted_message(
        preview, has_more, original_len, estimated_path, spill_uri=estimated_uri,
        head_tail=shown_head_tail, shared_limit=shared_limit,
    )
    try:
        from harness.offload_policy import should_offload

        if not should_offload(original_len, len(estimated_result)):
            return content
    except Exception:
        return content

    try:
        file_path = spill_to_disk(content, result_id, state_dir, dedupe=dedupe,
                                  session_id=spill_session_id or "")
        uri = None
        if spill_session_id:
            from harness.spill_registry import register_spill, spill_uri

            uri = spill_uri(spill_session_id, result_id)
            if uri is not None:
                registered = register_spill(
                    state_dir=state_dir,
                    session_id=spill_session_id,
                    tool_call_id=result_id,
                    path=file_path,
                    chars=original_len,
                    content_hash=_index_hash(content_hash(content), spill_session_id) if dedupe else "",
                )
                if not registered:
                    uri = None
        result = build_persisted_message(preview, has_more, original_len, file_path, spill_uri=uri,
                                         head_tail=shown_head_tail, shared_limit=shared_limit)
        _notify_compaction(on_compaction, original_len, len(result), "persist")
        return result
    except Exception as e:
        logger.warning("Spill to disk failed for %s: %s", result_id, e)
        fallback_msg = (
            f"{preview}\n\n"
            f"[Truncated: tool response was {original_len:,} chars. "
            f"Full output could not be saved: {e}]"
        )
        try:
            from harness.offload_policy import should_offload

            if not should_offload(original_len, len(fallback_msg)):
                return content
        except Exception:
            return content
        _notify_compaction(on_compaction, original_len, len(fallback_msg), "truncate_fallback")
        return fallback_msg


def enforce_turn_budget(
    tool_messages: List[Dict[str, Any]],
    state_dir: str,
    config: BudgetConfig,
    on_compaction: Optional[CompactionCallback] = None,
    *,
    savings_session_id: Optional[str] = None,
    savings_job_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Layer 3: enforce aggregate budget across all tool results in a turn."""
    candidates = []
    total_size = 0
    for i, msg in enumerate(tool_messages):
        content = msg.get("content", "")
        if not isinstance(content, str):
            content = str(content) if content is not None else ""
        size = len(content)
        total_size += size
        if PERSISTED_OUTPUT_TAG not in content:
            candidates.append((i, size))

    if total_size <= config.turn_budget_chars:
        return tool_messages

    candidates.sort(key=lambda x: x[1], reverse=True)

    for idx, size in candidates:
        if total_size <= config.turn_budget_chars:
            break
        msg = tool_messages[idx]
        content = msg.get("content", "")
        if not isinstance(content, str):
            content = str(content) if content is not None else ""
        
        tc_id = msg.get("tool_call_id") or f"turn_budget_{idx}"

        per_msg_compaction = on_compaction
        if savings_session_id is not None:
            try:
                from harness.tool_output_savings import make_compaction_callback

                per_msg_compaction = make_compaction_callback(
                    state_dir=state_dir,
                    session_id=savings_session_id,
                    tool_call_id=tc_id,
                    job_id=savings_job_id,
                )
            except Exception:
                pass

        replacement = maybe_persist_result(
            content=content,
            result_id=tc_id,
            state_dir=state_dir,
            config=config,
            threshold=0,
            on_compaction=per_msg_compaction,
            spill_session_id=savings_session_id,
            tool_name=msg.get("_spill_tool") or msg.get("tool_name"),
            has_read_tool=msg.get("_has_read_tool", True),
            shared_limit=config.turn_budget_chars,
        )
        if replacement != content:
            total_size -= size
            total_size += len(replacement)
            tool_messages[idx]["content"] = replacement
            logger.info("Turn budget enforcement: persisted tool result %s (%d chars)", tc_id, size)

    return tool_messages
