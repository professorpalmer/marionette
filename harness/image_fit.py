"""Fit inline images under provider size limits.

Anthropic refuses a base64 image over 10 MB, and a refused image in history
makes every later turn fail. A view_image of a 10.6 MB PNG screenshot did
that. It also refuses a side over 3,000 pixels in a request with more than 20
images, and the images of earlier turns count. Images over
``MAX_INLINE_IMAGE_BYTES`` or ``MAX_IMAGE_EDGE`` are re-encoded (JPEG) and
downscaled until they fit. macOS ``sips`` does the work; Pillow is used when
it is installed. Without either, the caller gets ``None`` and must not send
the original bytes, but an image that is only too tall or wide stays while
the request has few images.
"""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Optional

# Raw bytes. Base64 adds a third (6.7 MB), under Anthropic's 10 MB and the
# 20 MB of OpenAI and Gemini inline images.
MAX_INLINE_IMAGE_BYTES = 5 * 1024 * 1024
# Pixels on the longest side. Claude scales larger images down itself, so nothing is lost.
MAX_IMAGE_EDGE = 3000
# With this many images or fewer, Claude takes a side of up to 8,000 pixels.
_FEW_IMAGES = 20
_FEW_IMAGES_EDGE = 8000
# (long edge or None for full size, JPEG quality), tried in order.
_FIT_STEPS = ((None, 85), (2048, 85), (1568, 80), (1024, 75))
# Rough provider cost of one image, for estimates only (Anthropic: about
# width * height / 750 tokens, near 1600 at the 1568 px long edge).
IMAGE_TOKEN_ESTIMATE = 1600

_DATA_URL_RE = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]+")

_IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)
# Base64 characters that hold the first 12 bytes, enough for each magic.
_MAGIC_B64_CHARS = 16
# Base64 characters that hold the size in nearly each file (a JPEG has it after its metadata).
_SIZE_B64_CHARS = 128 * 1024


def sniff_image_type(data: bytes) -> Optional[str]:
    """The media type that the first bytes of *data* show, or None."""
    for magic, kind in _IMAGE_MAGIC:
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def image_edge(data: bytes) -> int:
    """The longest side in pixels that the header of *data* states, or 0 when it is not found."""
    kind = sniff_image_type(data)
    if kind == "image/png":
        if data[12:16] != b"IHDR":
            return 0
        return max(int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))
    if kind == "image/gif":
        return max(int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little"))
    if kind == "image/webp":
        if data[12:16] == b"VP8X":
            return 1 + max(int.from_bytes(data[24:27], "little"), int.from_bytes(data[27:30], "little"))
        if data[12:16] == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return 1 + max(bits & 0x3FFF, (bits >> 14) & 0x3FFF)
        return max(int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF)
    at = 2
    while kind == "image/jpeg" and at + 9 <= len(data) and data[at] == 0xFF:
        marker = data[at + 1]
        if marker == 0xFF:  # A fill byte.
            at += 1
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return max(int.from_bytes(data[at + 5:at + 7], "big"), int.from_bytes(data[at + 7:at + 9], "big"))
        else:
            at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    return 0


def _fit_steps(data: bytes) -> tuple:
    first = MAX_IMAGE_EDGE if image_edge(data) > MAX_IMAGE_EDGE else None
    return ((first, _FIT_STEPS[0][1]),) + _FIT_STEPS[1:]


def _fit_with_sips(data: bytes) -> Optional[bytes]:
    if sys.platform != "darwin" or not shutil.which("sips"):
        return None
    with tempfile.TemporaryDirectory(prefix="pm-image-fit-") as tmp:
        src = os.path.join(tmp, "in")
        with open(src, "wb") as fh:
            fh.write(data)
        for step, (edge, quality) in enumerate(_fit_steps(data)):
            out = os.path.join(tmp, f"out{step}.jpg")
            cmd = ["sips", "-s", "format", "jpeg", "-s", "formatOptions", str(quality)]
            if edge:
                cmd += ["-Z", str(edge)]
            cmd += [src, "--out", out]
            try:
                subprocess.run(cmd, capture_output=True, timeout=30, check=True)
                with open(out, "rb") as fh:
                    fitted = fh.read()
            except (OSError, subprocess.SubprocessError):
                return None
            if 0 < len(fitted) <= MAX_INLINE_IMAGE_BYTES:
                return fitted
    return None


def _fit_with_pillow(data: bytes) -> Optional[bytes]:
    try:
        import io

        from PIL import Image  # type: ignore[import-not-found]
    except Exception:
        return None
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return None
    for edge, quality in _fit_steps(data):
        candidate = img.copy()
        if edge:
            candidate.thumbnail((edge, edge))
        buf = io.BytesIO()
        candidate.save(buf, format="JPEG", quality=quality)
        fitted = buf.getvalue()
        if len(fitted) <= MAX_INLINE_IMAGE_BYTES:
            return fitted
    return None


def fit_image_bytes(data: bytes, media_type: str) -> Optional[tuple[bytes, str]]:
    """Return ``(bytes, media_type)`` under the limits of size and pixels.

    Small images pass through unchanged. ``None`` means the image does not
    fit and no resize tool is available.
    """
    edge = image_edge(data)
    if len(data) <= MAX_INLINE_IMAGE_BYTES and edge <= MAX_IMAGE_EDGE:
        return data, media_type
    fitted = _fit_with_sips(data) or _fit_with_pillow(data)
    if fitted is None:
        if len(data) <= MAX_INLINE_IMAGE_BYTES and edge <= _FEW_IMAGES_EDGE:
            return data, media_type  # `fit_history_images` takes it out when the images are many.
        return None
    return fitted, "image/jpeg"


def image_too_large_text(size_bytes: int, label: str = "") -> str:
    where = f" {label}" if label else ""
    return (
        f"[image{where} ({size_bytes / 1_048_576:.1f} MB) not attached: an image can have at most "
        f"{MAX_INLINE_IMAGE_BYTES // 1_048_576} MB and {MAX_IMAGE_EDGE} pixels a side, and no resize tool "
        "is available. Crop or downscale it, then view it again.]"
    )


def fit_history_images(messages: Any) -> int:
    """Fit every oversized ``image_url`` data URL in ``messages`` in place.

    A data URL whose stated type does not match its bytes gets the type of
    the bytes. A part that cannot be fitted becomes a text part. Returns the number of
    parts changed. Small images cost one length check each.
    """
    changed = 0
    if not isinstance(messages, list):
        return 0
    limit = (MAX_INLINE_IMAGE_BYTES * 4) // 3
    few = sum(
        isinstance(part, dict) and part.get("type") == "image_url"
        for msg in messages if isinstance(msg, dict) and isinstance(msg.get("content"), list)
        for part in msg["content"]
    ) <= _FEW_IMAGES
    for msg in messages:
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for idx, part in enumerate(content):
            if not isinstance(part, dict) or part.get("type") != "image_url":
                continue
            image = part.get("image_url")
            url = image.get("url") if isinstance(image, dict) else image
            if not isinstance(url, str):
                continue
            if not url.startswith("data:image/") or ";base64," not in url:
                continue
            head, b64 = url.split(",", 1)
            media_type = head[len("data:"):].split(";", 1)[0]
            # A stored image with the wrong stated type fails each later call.
            try:
                actual = sniff_image_type(base64.b64decode(b64[:_MAGIC_B64_CHARS]))
            except Exception:
                actual = None
            retyped = bool(actual) and actual != media_type
            if retyped:
                media_type = actual
                content[idx] = _with_url(part, image, f"data:{actual};base64,{b64}")
            small = len(url) <= limit or (
                len(b64) * 3 // 4 - (len(b64) - len(b64.rstrip("="))) <= MAX_INLINE_IMAGE_BYTES
            )
            if small and _edge_of_b64(b64) <= MAX_IMAGE_EDGE:
                changed += retyped
                continue
            try:
                raw = base64.b64decode(b64)
            except Exception:
                content[idx] = {"type": "text", "text": image_too_large_text(len(b64) * 3 // 4)}
                changed += 1
                continue
            fitted = fit_image_bytes(raw, media_type)
            if fitted is not None and fitted[0] is raw and few:
                changed += retyped
                continue
            if fitted is None or fitted[0] is raw:
                content[idx] = {"type": "text", "text": image_too_large_text(len(raw))}
            else:
                data, kind = fitted
                content[idx] = _with_url(
                    part, image, f"data:{kind};base64,{base64.b64encode(data).decode()}",
                )
            changed += 1
    return changed


def _edge_of_b64(b64: str) -> int:
    try:
        edge = image_edge(base64.b64decode(b64[:_SIZE_B64_CHARS]))
        return edge or (image_edge(base64.b64decode(b64 + "=" * (-len(b64) % 4))) if len(b64) > _SIZE_B64_CHARS else 0)
    except Exception:
        return 0


def _with_url(part: dict, image: Any, url: str) -> dict:
    if isinstance(image, dict):
        return {**part, "image_url": {**image, "url": url}}
    return {**part, "image_url": url}


def estimate_text_tokens(text: str) -> int:
    """chars // 4, with each inline base64 image counted as one image."""
    if not text:
        return 0
    images = 0

    def _drop(_match: "re.Match[str]") -> str:
        nonlocal images
        images += 1
        return ""

    rest = _DATA_URL_RE.sub(_drop, text) if "data:image/" in text else text
    return len(rest) // 4 + images * IMAGE_TOKEN_ESTIMATE
