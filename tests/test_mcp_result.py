from __future__ import annotations

import base64
import json
import zlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import harness.vision as vision
from harness.mcp_result import mcp_result_parts
from harness.pilot import PilotAction
from harness.send_loop_phases import dispatch_local_action


def _png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return len(data).to_bytes(4, "big") + body + zlib.crc32(body).to_bytes(4, "big")

    ihdr = (1).to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0])
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


PNG = _png()


def test_structured_content_goes_first_when_no_text_repeats_it():
    out = {"structuredContent": {"n": 2}, "content": [{"type": "text", "text": "two items"}]}
    text, images = mcp_result_parts(out)
    assert json.loads(text.split("\n}")[0] + "\n}") == {"n": 2}
    assert text.endswith("two items")
    assert images == []


def test_text_that_repeats_the_structured_json_is_not_doubled():
    out = {"structuredContent": {"n": 2}, "content": [{"type": "text", "text": '{"n": 2}'}]}
    assert mcp_result_parts(out)[0] == '{"n": 2}'


def test_blocks_other_than_text_get_a_note():
    out = {"content": [
        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(PNG).decode()},
        {"type": "image", "mimeType": "image/png", "data": "!!not base64"},
        {"type": "audio", "mimeType": "audio/wav", "data": "AAAA"},
        {"type": "resource", "resource": {"uri": "file:///a.txt", "text": "alpha"}},
        {"type": "resource", "resource": {"uri": "file:///b.bin", "mimeType": "application/zip", "blob": "AAAA"}},
        {"type": "resource_link", "uri": "file:///c.md", "name": "c.md"},
    ]}
    text, images = mcp_result_parts(out)
    assert images == [("image/png", PNG)]
    lines = text.split("\n")
    assert lines[0] == f"[image 1: image/png, {len(PNG)} bytes]"
    assert lines[1] == "[image: image/png, data not readable]"
    assert lines[2] == "[audio: audio/wav, not shown]"
    assert lines[3:5] == ["[resource file:///a.txt]", "alpha"]
    assert lines[5] == "[resource file:///b.bin: application/zip, not shown]"
    assert lines[6] == "[resource link: c.md file:///c.md]"
    assert "AAAA" not in text


def test_image_only_result_does_not_dump_the_base64():
    data = base64.b64encode(PNG).decode()
    text, _ = mcp_result_parts({"content": [{"type": "image", "mimeType": "image/png", "data": data}]})
    assert data not in text


def _dispatch(out, monkeypatch, *, vision_pilot):
    monkeypatch.setattr(vision, "session_supports_native_images", lambda session: vision_pilot)
    session = SimpleNamespace(
        _mcp=SimpleNamespace(call=lambda tool, args: out),
        _append_action_result=MagicMock(),
        _tool_catalog=SimpleNamespace(activate=MagicMock()),
        _history=[],
    )
    act = PilotAction(kind="call_mcp", tool="srv.t", arguments={})
    events = list(dispatch_local_action(session, act, "a1", True, []))
    assert not events[0].data.get("error")
    return session


def test_a_long_result_reaches_the_spill_path_whole(monkeypatch):
    body = "".join(f"line {i}\n" for i in range(2000))
    session = _dispatch({"content": [{"type": "text", "text": body}]}, monkeypatch, vision_pilot=False)
    content = session._append_action_result.call_args.args[2]
    assert content == f"(mcp srv.t returned)\n{body}"


def test_a_vision_pilot_gets_the_pixels(monkeypatch):
    out = {"content": [
        {"type": "text", "text": "shot"},
        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(PNG).decode()},
    ]}
    session = _dispatch(out, monkeypatch, vision_pilot=True)
    assert "cannot see images" not in session._append_action_result.call_args.args[2]
    (msg,) = session._history
    assert msg["role"] == "user"
    urls = [p["image_url"]["url"] for p in msg["content"] if p.get("type") == "image_url"]
    assert urls == ["data:image/png;base64," + base64.b64encode(PNG).decode()]


def test_a_text_pilot_is_told_the_images_are_not_shown(monkeypatch):
    out = {"content": [{"type": "image", "mimeType": "image/png", "data": base64.b64encode(PNG).decode()}]}
    session = _dispatch(out, monkeypatch, vision_pilot=False)
    assert "cannot see images, so 1 image(s) are not shown" in session._append_action_result.call_args.args[2]
    assert session._history == []


def test_same_json_compares_json_not_python_values():
    from harness.mcp_result import _same_json

    assert not _same_json("true", 1)
    assert not _same_json("[" * 100000, 1)
    text, _ = mcp_result_parts({"content": [{"type": "text", "text": "true"}], "structuredContent": 1})
    assert text.startswith("1")


def test_same_json_reads_one_number_in_each_form():
    from harness.mcp_result import _same_json

    assert _same_json("100.0", 100) and _same_json("1e2", 100)
    assert not _same_json("1", True)


def test_same_json_reads_nan_as_the_same_value():
    from harness.mcp_result import _same_json

    assert _same_json("[NaN]", [float("nan")])
