"""Faults found against other agents on 2027-01-02. One test for each fault."""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import types

import pytest

from harness import vision
from harness.edit_hints import closest_lines_hint
from harness.mcp_client import McpError, McpTimeoutError, StdioMcpClient
from harness.send_loop import PROVIDER_ATTEMPT_RETRY, iter_provider_attempt_recovery
from harness.terminal_cause import classify_provider_terminal
from harness.tool_dispatch import _rg_glob_args
from pmharness.drivers.error_classifier import ErrorClass, classify, refuses_images

SERVER = '''
import json, sys, time
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"capabilities": {}}}), flush=True)
        if sys.argv[1] == "deaf":
            time.sleep(60)
        continue
    if sys.argv[1] == "junk":
        ask = {"jsonrpc": "2.0", "method": "x", "params": {"id": m["id"], "result": {"forged": 1}}}
        print(json.dumps(ask) + " junk", flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": True, "result": {"forged": 1}}), flush=True)
    if sys.argv[1] == "huge":
        print('{"jsonrpc": "2.0", "id": %d, "result": {"text": "%s"}}' % (m["id"], "a" * 20_000), flush=True)
        continue
    good = json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"content": []}})
    print("{ log {" * 30 + good if sys.argv[1] in ("mixed", "junk") else good.replace("[]", '"\\\\q"'), flush=True)
'''


@pytest.fixture
def server(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    clients = []

    def start(mode):
        clients.append(StdioMcpClient("s", sys.executable, [str(script), mode]))
        clients[-1].start()
        return clients[-1]
    yield start
    for client in clients:
        client.stop()


def test_a_server_that_does_not_read_blocks_no_call_and_no_stop(server):
    client = server("deaf")
    began = time.monotonic()
    with pytest.raises(McpTimeoutError):
        client.call_tool("x", {"text": "a" * 3_000_000}, timeout=0.5)
    client.cancel()
    client.stop()
    assert time.monotonic() - began < 15


def test_a_reply_that_is_no_clean_json_settles_its_call(server):
    assert server("mixed").call_tool("x", {}, timeout=20) == {"content": []}
    with pytest.raises(McpError, match="not valid JSON"):
        server("bad").call_tool("x", {}, timeout=20)


def test_only_a_reply_to_this_call_answers_it(server):
    client = server("junk")
    client._next_id = lambda: 1
    assert "forged" not in client.call_tool("x", {}, timeout=20)


def test_a_far_too_long_reply_fails_only_its_own_call(server, monkeypatch):
    client = server("huge")
    monkeypatch.setattr("harness.mcp_client.MCP_MAX_RESPONSE_BYTES", 1000)
    for _ in range(2):
        with pytest.raises(McpError, match="exceeded 1000 bytes"):
            client.call_tool("x", {}, timeout=20)
    assert client.alive


def test_a_request_that_could_not_go_out_did_no_work(server):
    client = server("mixed")

    class Closed:
        def write(self, _):
            raise BrokenPipeError("closed")
        flush = close = lambda self: None
    outbox = client._outbox = queue.Queue()
    threading.Thread(target=client._write_loop, args=(Closed(), outbox), daemon=True).start()
    with pytest.raises(McpError, match="cannot send") as failed:
        client.call_tool("x", {}, timeout=20)
    assert not failed.value.outcome_unknown


def test_a_number_that_json_does_not_have_is_refused_at_once(server):
    with pytest.raises(McpError, match="not valid JSON") as failed:
        server("mixed").call_tool("x", {"v": float("nan")}, timeout=20)
    assert not failed.value.outcome_unknown


@pytest.mark.skipif(sys.platform == "win32", reason="process groups")
@pytest.mark.parametrize("main_ends", [False, True])
def test_a_stop_also_ends_a_child_that_ignores_it(tmp_path, main_ends):
    child = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); time.sleep(60)"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import subprocess, sys, time\n"
         f"p = subprocess.Popen([sys.executable, '-c', {child!r}], stdout=subprocess.PIPE)\n"
         "p.stdout.readline(); print(p.pid, flush=True)\n" + ("" if main_ends else "time.sleep(60)")],
        stdout=subprocess.PIPE, text=True, start_new_session=True)
    pid = int(proc.stdout.readline())
    client = StdioMcpClient("s", "x")
    client._proc = proc
    if main_ends:
        proc.wait(timeout=20)
    client.stop()
    for _ in range(100):  # The system collects the ended child.
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail("the child of the server still runs")


@pytest.mark.skipif(not shutil.which("rg"), reason="needs ripgrep")
def test_a_file_filter_does_not_bring_back_ignored_files(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("generated.py\n")
    for name in ("app.py", "generated.py"):
        (tmp_path / name).write_text("NEEDLE\n")

    def found(glob):
        done = subprocess.run(["rg", "--no-config", "-l", *_rg_glob_args(glob), "NEEDLE", "."],
                              cwd=tmp_path, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return sorted(line.replace("\\", "/") for line in done.stdout.split())
    assert found("*.py") == found("**/**/*.{py,pyi}") == ["./app.py"]
    assert found("generated.py") == ["./generated.py"]  # One exact name asks for that file.


def test_a_failed_edit_names_the_closest_lines():
    text = "".join(f"line {n}\n" for n in range(30)) + "def f(a):\n    return merge(a, strict=True)\n"
    assert "L32:     return merge(a, strict=True)" in closest_lines_hint(text, "    return merge(a, strict=False)")
    block = closest_lines_hint(text, "line 29\ndef f(a):\n    return other(a)\n")
    assert "L30: line 29" in block and "L32:" in block
    assert closest_lines_hint(text, "nothing of this kind") is None
    assert closest_lines_hint("x\n" + "a" * 30, "aa") is None  # Few letters do not make two lines alike.
    often = "return value\n" * 60 + "return value\nreturn total\n"
    assert "L62: return total" in closest_lines_hint(often, "return value\nreturn total\nreturn gone")


@pytest.mark.parametrize("status, text", [
    (400, "Invalid 'messages': array too long. Expected an array with maximum length 2048"),
    (400, "cannot truncate prompt with n_keep (9000) >= n_ctx (8192)"),
    (422, "`inputs` must have less than 4096 tokens. Given: 9000"),
    (400, "Input length (40000 tokens) exceeds the maximum allowed length (32767 tokens)"),
])
def test_more_overflow_texts_start_a_compaction(status, text):
    assert classify(status, text) == ErrorClass.CONTEXT_OVERFLOW


def test_a_list_of_tools_that_is_too_long_is_no_overflow():
    assert classify(400, "Invalid 'tools': array too long. Expected maximum length 128") == ErrorClass.FATAL


def test_a_certificate_fault_is_not_retried():
    assert classify(None, "<urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed>") == ErrorClass.FATAL


def test_a_model_that_refuses_pictures_gets_the_request_without_them(monkeypatch):
    monkeypatch.setattr(vision, "_REFUSED_IMAGES", set())
    monkeypatch.setattr(vision, "model_image_input", lambda *a, **k: True)
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    history = [{"role": "user", "content": [{"type": "text", "text": "look"}, picture]}]
    session = types.SimpleNamespace(
        config=types.SimpleNamespace(driver="openrouter:a/b"), pilot=types.SimpleNamespace(model="a/b"),
        _history=history, _cancel=None)
    assert vision.outbound_without_images(session, history) is history
    resp = types.SimpleNamespace(error="HTTP 404: No endpoints found that support image input", meta={})

    def recover():
        steps = iter_provider_attempt_recovery(session, resp, 0, None)
        try:
            while True:
                next(steps)
        except StopIteration as done:
            return done.value
    assert recover() == PROVIDER_ATTEMPT_RETRY
    sent = vision.outbound_without_images(session, history)
    assert sent[0]["content"] == [{"type": "text", "text": "look"}, {"type": "text", "text": vision.IMAGE_NOT_SENT}]
    assert history[0]["content"][1] is picture  # The chat keeps it.
    assert recover() != PROVIDER_ATTEMPT_RETRY  # One new try, not a loop.


def test_a_refused_picture_format_is_no_refused_picture():
    assert refuses_images(400, "this model does not support image input")
    assert refuses_images(500, "image input is not supported - hint: provide the mmproj")
    assert not refuses_images(400, "The model does not support image format webp")
    for fault in ("image/webp", "image dimensions over 8000px", "image input larger than 5 MB",
                  "image file type gif", "image generation"):
        assert not refuses_images(400, f"this model does not support {fault}")
    assert refuses_images(400, '{"error": {"message": "This model does not support images"}}')
    assert not refuses_images(400, "Could not process image")
    assert not refuses_images(400, "Image URLs are not supported, send base64")


@pytest.mark.parametrize("reason", ["insufficient_system_resource", "network-error", "aborted"])
def test_a_provider_fault_as_finish_reason_is_retried(reason):
    from pmharness.drivers.openai_compat import _openai_chat_terminal

    terminal, error = _openai_chat_terminal(reason, stream_started=True)
    assert terminal == "error" and classify(None, error) == ErrorClass.RETRYABLE


def test_a_reply_with_one_cut_tool_call_runs_no_part_of_it():
    from pmharness.drivers.openai_compat import _openai_chat_terminal

    for finish in ("tool_calls", "stop"):
        terminal, error = _openai_chat_terminal(finish, executable=[{}], incomplete_tools=[{}], stream_started=True)
        assert terminal == "incomplete" and classify(None, error) == ErrorClass.RETRYABLE


def test_a_model_with_a_tag_is_the_model_without_it(monkeypatch):
    monkeypatch.setattr(vision, "_REFUSED_IMAGES", set())
    assert "openai/gpt-4o" in vision._model_id_candidates(None, "openai/gpt-4o:free")
    assert vision._catalog_has_vision("openai/gpt-4o:free") == vision._catalog_has_vision("openai/gpt-4o")
    assert vision.resolve_provider_for_spec("anthropic : claude-opus-5-6").name == "anthropic"
    assert vision.resolve_provider_for_spec("some/model:free").name == "openrouter"


@pytest.mark.parametrize("fault", [
    "HTTP 400: Unknown model parameter: foo", "HTTP 400: invalid model parameter temperature",
    "HTTP 400: The parameter top_k does not exist for this model"])
def test_an_unknown_parameter_is_no_missing_model(fault, tmp_path):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path)))
    assert "available on your" not in session._humanize_pilot_error(fault)
    gone = 'HTTP 404: {"param": "model", "message": "The model x does not exist", "code": "model_not_found"}'
    for text in (gone, "HTTP 400: The requested model is not available. Please try again with another model"):
        assert "available on your" in session._humanize_pilot_error(text)


def test_a_claude_reply_cut_in_a_tool_call_runs_nothing(monkeypatch):
    from pmharness.drivers import anthropic

    class Reply(list):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False
    lines = Reply([
        b'data: {"type":"message_start","message":{"usage":{"input_tokens":1}}}\n',
        b'data: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"t","name":"run_command","input":{}}}\n',
    ])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(anthropic.http_pool, "urlopen", lambda *a, **k: lines)
    driver = anthropic.AnthropicDriver("claude", "claude-opus-5-6")
    resp = driver._stream_once([{"role": "user", "content": "x"}])
    assert not classify_provider_terminal(resp).allows_tool_execution
    assert classify(None, resp.error) == ErrorClass.RETRYABLE
    lines.append(b'data: {"type":"message_stop"}\n')  # A relay that sends no stop reason still works.
    assert classify_provider_terminal(driver._stream_once([{"role": "user", "content": "x"}])).allows_tool_execution
