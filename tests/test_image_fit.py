"""Inline images stay under provider limits; estimates ignore base64 bytes."""
from __future__ import annotations

import base64
import os
import struct
import sys
import zlib
from types import SimpleNamespace

import pytest

from harness import image_fit
from harness.image_fit import (
    IMAGE_TOKEN_ESTIMATE,
    MAX_INLINE_IMAGE_BYTES,
    fit_history_images,
)


def _noise_png(width: int, height: int) -> bytes:
    """A PNG that does not compress (random RGB), so its size is about w*h*3."""
    raw = b"".join(b"\x00" + os.urandom(width * 3) for _ in range(height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


def _row(url: str) -> dict:
    return {"role": "user", "content": [
        {"type": "text", "text": "[native vision: contents of big.png]"},
        {"type": "image_url", "image_url": {"url": url}},
    ]}



def test_oversized_history_image_is_fitted(monkeypatch):
    big = b"x" * (MAX_INLINE_IMAGE_BYTES + 1)
    monkeypatch.setattr(image_fit, "_fit_with_sips", lambda data: b"jpeg-bytes")
    history = [_row("data:image/png;base64," + base64.b64encode(big).decode())]
    assert fit_history_images(history) == 1
    url = history[0]["content"][1]["image_url"]["url"]
    assert url == "data:image/jpeg;base64," + base64.b64encode(b"jpeg-bytes").decode()
    # A second pass changes nothing.
    assert fit_history_images(history) == 0


def test_unfittable_history_image_becomes_text(monkeypatch):
    big = b"x" * (MAX_INLINE_IMAGE_BYTES + 1)
    monkeypatch.setattr(image_fit, "_fit_with_sips", lambda data: None)
    monkeypatch.setattr(image_fit, "_fit_with_pillow", lambda data: None)
    history = [_row("data:image/png;base64," + base64.b64encode(big).decode())]
    assert fit_history_images(history) == 1
    part = history[0]["content"][1]
    assert part["type"] == "text"
    assert "not attached" in part["text"]



@pytest.mark.skipif(sys.platform != "darwin", reason="sips is macOS only")
def test_sips_fits_a_real_oversized_png(tmp_path):
    from harness.vision import _read_data_url

    path = tmp_path / "tour_sheet.png"
    path.write_bytes(_noise_png(1800, 1100))
    assert path.stat().st_size > MAX_INLINE_IMAGE_BYTES
    url = _read_data_url(str(path))
    head, b64 = url.split(",", 1)
    assert head == "data:image/jpeg;base64"
    assert len(base64.b64decode(b64)) <= MAX_INLINE_IMAGE_BYTES



def test_an_image_request_does_not_inflate_the_prompt_clock():
    from harness.send_loop_phases import meter_pilot_step

    session = SimpleNamespace(
        _tokens_used=0, _tokens_out=0, _turn_output_tokens=0, _tokens_in=0,
        _last_prompt_tokens=0, _last_prompt_heuristic=0, _tokens_cached=0,
        _tokens_cache_write=0, _tokens_cache_write_5m=0, _tokens_cache_write_1h=0,
        _last_turn_cache_read_tokens=0, _last_prompt_cache_activity_at=0.0,
        _plan_billing=True, _price_source="", _provider_cost_usd=0.0,
        _provider_billed_tokens_in=0, _provider_billed_tokens_out=0,
        _provider_billed_tokens_cached=0, _provider_billed_tokens_cache_write=0,
        _provider_billed_tokens_cache_write_5m=0, _provider_billed_tokens_cache_write_1h=0,
        _history=[], config=SimpleNamespace(driver="anthropic:claude-opus-5-5"),
        _accumulate_session_meters=lambda **kw: None,
    )
    prompt = "ask " + "data:image/png;base64," + "A" * 14_000_000
    meter_pilot_step(session, SimpleNamespace(tokens_out=0, tokens_in=0, meta={}, error="HTTP 400"), prompt=prompt)
    assert session._tokens_in == session._last_prompt_tokens == 0  # A refused request used nothing.
    meter_pilot_step(session, SimpleNamespace(tokens_out=0, tokens_in=0, meta={}, error=None), prompt=prompt)
    # Before: len(prompt) // 4, about 3.5M tokens for a 14 MB image.
    assert session._tokens_in == len("ask ") // 4 + IMAGE_TOKEN_ESTIMATE
    assert session._last_prompt_tokens == session._tokens_in


_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_GIF = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"
_WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8 \x0e\x00\x00\x00"


@pytest.mark.parametrize("data,kind", [
    (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "image/png"),
    (_JPEG, "image/jpeg"),
    (_GIF, "image/gif"),
    (_WEBP, "image/webp"),
    (b"BM\x00\x00", None),
    (b"", None),
])
def test_the_bytes_name_the_image_type(data, kind):
    assert image_fit.sniff_image_type(data) == kind



def test_a_history_image_with_the_wrong_stated_type_gets_the_type_of_its_bytes():
    history = [_row("data:image/png;base64," + base64.b64encode(_JPEG).decode())]
    assert fit_history_images(history) == 1
    url = history[0]["content"][1]["image_url"]["url"]
    assert url == "data:image/jpeg;base64," + base64.b64encode(_JPEG).decode()
    assert fit_history_images(history) == 0


def _sized(kind: str, width: int, height: int) -> bytes:
    if kind == "png":
        return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)
    if kind == "gif":
        return b"GIF89a" + struct.pack("<HH", width, height)
    if kind == "jpeg":  # The size stands after a block of metadata.
        return (b"\xff\xd8\xff\xe1" + struct.pack(">H", 60_002) + b"\xff\xc0" * 30_000
                + b"\xff\xc2\x00\x11\x08" + struct.pack(">HH", height, width))
    if kind == "webp-x":
        return (b"RIFF\x00\x00\x00\x00WEBPVP8X" + b"\x00" * 8
                + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little"))
    if kind == "webp-l":
        return (b"RIFF\x00\x00\x00\x00WEBPVP8L" + b"\x00" * 4 + b"\x2f"
                + ((width - 1) | (height - 1) << 14).to_bytes(4, "little"))
    return (b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 7 + b"\x9d\x01\x2a"
            + struct.pack("<HH", width, height))


@pytest.mark.parametrize("kind", ["png", "gif", "jpeg", "webp-x", "webp-l", "webp"])
def test_the_header_gives_the_longest_side(kind):
    assert image_fit.image_edge(_sized(kind, 1200, 4200)) == 4200
    assert image_fit.image_edge(_sized(kind, 4200, 1200)) == 4200


@pytest.mark.parametrize("tool", [True, False])
@pytest.mark.parametrize("count", [20, 21])
def test_a_tall_image_does_not_stop_a_chat_with_many_images(monkeypatch, tool, count):
    """Claude: HTTP 400, "exceed max allowed size for many-image requests: 3000 pixels"."""
    monkeypatch.setattr(image_fit, "_fit_with_sips", lambda data: _JPEG if tool else None)
    monkeypatch.setattr(image_fit, "_fit_with_pillow", lambda data: None)
    ok = "data:image/png;base64," + base64.b64encode(_sized("png", 1200, 3000)).decode()
    tall = "data:image/png;base64," + base64.b64encode(_sized("png", 1200, 4200)).decode()
    history = [_row(ok) for _ in range(count - 1)] + [_row(tall)]
    fit_history_images(history)
    assert all(row["content"][1]["image_url"]["url"] == ok for row in history[:-1])
    part = history[-1]["content"][1]
    if tool:
        assert part["image_url"]["url"].startswith("data:image/jpeg")
    else:  # With no tool the image stays as long as the provider takes it.
        assert part["type"] == ("image_url" if count == 20 else "text")


@pytest.mark.skipif(sys.platform != "darwin", reason="sips is macOS only")
def test_sips_makes_a_tall_page_fit():
    data, kind = image_fit.fit_image_bytes(_noise_png(100, 3400), "image/png")
    assert kind == "image/jpeg" and image_fit.image_edge(data) == 3000
