"""Release audit v0.9.721: four confirmed bugs, one test each."""
from __future__ import annotations

import sys

from harness.mcp_client import StdioMcpClient
from pmharness.drivers.codex_responses import responses_error_text

# A server that sends a reply with a list id, then the real reply.
_SERVER = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": [1], "result": {}}) + "\n")
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "s", "version": "1"}}}) + "\n")
        sys.stdout.flush()
    elif msg.get("method") == "tools/list":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                     "result": {"tools": []}}) + "\n")
        sys.stdout.flush()
"""


def test_a_reply_with_a_list_id_does_not_stop_the_reader():
    client = StdioMcpClient("odd-id", sys.executable, ["-c", _SERVER], startup_timeout=10.0)
    try:
        client.start()
    finally:
        client.stop()


def test_a_param_inside_a_word_of_the_message_is_kept():
    text = responses_error_text({"message": "Invalid request", "param": "id"})
    assert text == "Invalid request (param: id)"


def test_type_and_param_survive_a_long_message():
    text = responses_error_text({"message": "x" * 2000, "type": "invalid_request_error",
                                 "param": "tools[0].name", "code": "429"})
    assert len(text) <= 800 and text.startswith("HTTP 429: x")
    assert text.endswith("(type: invalid_request_error, param: tools[0].name)")


def test_an_error_field_that_is_not_an_object_is_named():
    assert responses_error_text({"error": [1, 2]}) == "{} (fields left out: error)"
