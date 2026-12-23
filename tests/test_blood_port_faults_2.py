"""More faults that the Blood port of the backend found in this one."""
from __future__ import annotations

import io
import json
import os
import socket
import sqlite3
import subprocess
import threading
import urllib.error
from types import SimpleNamespace

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.reasoning_effort import anthropic_thinking_fields, apply_anthropic_thinking
from pmharness.drivers.anthropic import AnthropicDriver
from pmharness.drivers.codex_responses import _consume_codex_sse


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "0")
    for name in ("repo", "state"):
        (tmp_path / name).mkdir()
    return ConversationalSession(HarnessConfig(
        repo=os.path.realpath(tmp_path / "repo"), swarm_adapter="demo",
        state_dir=str(tmp_path / "state")))


# --- Claude request -------------------------------------------------------

@pytest.mark.parametrize("model,effort,expected", [
    ("claude-opus-5-6", "high", ("adaptive", "high")),
    ("claude-opus-4-7", "xhigh", ("adaptive", "xhigh")),
    ("claude-sonnet-4-6", "xhigh", ("adaptive", "high")),
    ("us.anthropic.claude-opus-4-6-v1:0", "max", ("adaptive", "max")),
    ("claude-haiku-5-5", "low", ("adaptive", "low")),
    ("claude-fable-5-2", "medium", ("adaptive", "medium")),
    ("claude-opus-5-6", "none", (None, "low")),
    ("claude-opus-5", "none", ("disabled", None)),
    ("claude-opus-4-7", "none", (None, None)),
    ("claude-sonnet-4-5-20250929", "high", ("enabled", None)),
    ("claude-sonnet-4-20250514", "high", ("enabled", None)),
    ("claude-haiku-4-5", "high", (None, None)),
    ("qwen3.8-max", "high", (None, None)),
])
def test_the_effort_goes_out_in_the_form_the_model_takes(monkeypatch, model, effort, expected):
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", effort)
    fields = anthropic_thinking_fields(model)
    thinking = fields.get("thinking") or {}
    assert (thinking.get("type"), (fields.get("output_config") or {}).get("effort")) == expected
    assert ("budget_tokens" in thinking) == (expected[0] == "enabled")


def test_a_new_claude_model_gets_no_temperature_and_room_to_think(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", "high")
    body = apply_anthropic_thinking(
        {"max_tokens": 1024, "temperature": 0.2}, "claude-opus-5-6", max_tokens=1024)
    assert "temperature" not in body and body["max_tokens"] > 16_000
    assert body["thinking"]["display"] == "summarized"


def _claude(monkeypatch, replies):
    """A Claude driver whose HTTP calls give *replies* in turn."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setattr("pmharness.drivers.retry.random.uniform", lambda *_: 0.0)
    bodies = []

    def urlopen(request, *args, **kwargs):
        bodies.append(json.loads(request.data))
        reply = replies[min(len(bodies), len(replies)) - 1]
        if isinstance(reply, tuple):
            code, message = reply
            raise urllib.error.HTTPError(
                request.full_url, code, "error", {},
                io.BytesIO(json.dumps({"error": {"message": message}}).encode()))
        return io.BytesIO("".join(f"data: {json.dumps(e)}\n\n" for e in reply).encode())

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    driver = AnthropicDriver("anthropic:claude-opus-5-6", "claude-opus-5-6",
                             base_url="https://api.anthropic.com/v1", max_tokens=32000)
    return driver, bodies


_REPLY = [
    {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Done."}},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
]


@pytest.mark.parametrize("first", [
    (529, "Overloaded"),
    [{"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}],
])
def test_a_busy_claude_is_asked_again_before_the_first_word(monkeypatch, first):
    driver, bodies = _claude(monkeypatch, [first, _REPLY])
    reply = driver.chat_stream([{"role": "user", "content": "hi"}])
    assert (reply.text, reply.error, len(bodies)) == ("Done.", None, 2)


def test_a_claude_stream_that_broke_after_a_thought_is_not_sent_twice(monkeypatch):
    broken = [
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Hm"}},
        {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
    ]
    driver, bodies = _claude(monkeypatch, [broken, _REPLY])
    assert driver.chat_stream([{"role": "user", "content": "hi"}]).error
    assert len(bodies) == 1


def test_thinking_refused_for_a_changed_history_is_left_out(monkeypatch):
    from harness.request_snapshot import FrozenRequest

    refused = (400, "messages.1.content.0: thinking block is bound to a different conversation")
    driver, bodies = _claude(monkeypatch, [refused, _REPLY])
    row = {"role": "assistant", "content": "One."}
    row["reasoning_envelope"] = {
        "version": 1, "provider": "anthropic", "endpoint": driver.base_url, "model": driver.model,
        "canonical": {"role": "assistant", "content": "One."},
        "output": [{"type": "thinking", "thinking": "", "signature": "s"},
                   {"type": "text", "text": "One."}]}
    messages = [{"role": "user", "content": "a"}, row, {"role": "user", "content": "b"}]
    frozen = FrozenRequest.capture(driver.chat_stream, messages, {}, driver.model)
    value, kwargs = frozen.materialize()
    assert frozen.method(value, **kwargs).text == "Done."
    assert [b["type"] for b in bodies[0]["messages"][1]["content"]] == ["thinking", "text"]
    assert [b["type"] for b in bodies[1]["messages"][1]["content"]] == ["text"]
    assert frozen.wire_receipt()["wire_status"] == "verified"


def test_a_blank_message_is_no_blank_text_block_for_claude(monkeypatch):
    driver, _ = _claude(monkeypatch, [_REPLY])
    body = driver._build_body([
        {"role": "user", "content": "a"}, {"role": "assistant", "content": ""},
        {"role": "user", "content": [{"type": "text", "text": " "}, {"type": "text", "text": "b"}]},
    ], None, None)
    texts = [b["text"] for m in body["messages"] for b in m["content"]]
    assert texts == ["a", "b"]


def test_the_session_driver_knows_the_cache_of_a_frozen_turn(monkeypatch):
    from harness.request_snapshot import FrozenRequest
    from harness.tool_result_aging import cache_is_cold

    driver, _ = _claude(monkeypatch, [_REPLY])
    frozen = FrozenRequest.capture(
        driver.chat_stream, [{"role": "user", "content": "a"}], {"system": "s" * 9000}, driver.model)
    value, kwargs = frozen.materialize()
    assert not frozen.method(value, **kwargs).error
    started = driver.cache_snapshot().started
    session = SimpleNamespace(pilot=driver, _last_provider_request_at=started)
    assert not cache_is_cold(session, started + 1)
    # The request asked for a cache lifetime of one hour.
    assert not cache_is_cold(session, started + 3000)
    assert cache_is_cold(session, started + 3601)


# --- other providers ------------------------------------------------------

class _QuietHost:
    """A Responses host that is silent for some seconds between two events."""

    def __init__(self, *steps):
        self.steps, self.timeout, self.sock = iter(steps), 90.0, self

    def settimeout(self, seconds):
        self.timeout = seconds

    def __iter__(self):
        return self

    def __next__(self):
        step = next(self.steps)
        if isinstance(step, (int, float)):
            if step >= self.timeout:
                raise socket.timeout("timed out")
            return b"\n"
        return f"data: {json.dumps(step)}\n".encode()


def _item(kind, index, itype, **more):
    return {"type": f"response.output_item.{kind}", "output_index": index,
            "item": {"id": f"i{index}", "type": itype, **more}}


def test_a_pause_inside_a_tool_call_does_not_cut_it():
    host = _QuietHost(
        _item("added", 0, "function_call", name="write_file", call_id="c"),
        {"type": "response.function_call_arguments.delta", "output_index": 0, "item_id": "i0", "delta": "{"},
        15,
        {"type": "response.function_call_arguments.delta", "output_index": 0, "item_id": "i0", "delta": "}"},
        _item("done", 0, "function_call", name="write_file", call_id="c", arguments="{}"),
        5,
        {"type": "response.completed", "response": {"status": "completed"}},
    )
    raw = _consume_codex_sse(host, chatgpt_backend=False, stream_label="Host")
    assert raw["status"] == "completed" and not raw.get("error")


def test_a_host_that_never_closes_a_finished_answer_still_ends():
    host = _QuietHost(
        _item("added", 0, "message"),
        {"type": "response.output_text.delta", "output_index": 0, "item_id": "i0", "delta": "Four."},
        _item("done", 0, "message", content=[{"type": "output_text", "text": "Four."}]),
        3,
        {"type": "response.completed", "response": {"status": "completed"}},
    )
    assert _consume_codex_sse(host, chatgpt_backend=False)["status"] != "completed"


def test_gemini_call_ids_do_not_come_back_in_a_later_step(monkeypatch):
    from pmharness.drivers.gemini import GeminiDriver

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    reply = {"candidates": [{"content": {"parts": [
        {"functionCall": {"name": "read_file", "args": {"path": "a"}}}]}, "finishReason": "STOP"}]}
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps(reply).encode()))
    driver = GeminiDriver("gemini", "gemini-3-pro")
    ids = [driver.chat([{"role": "user", "content": "a"}]).meta["tool_calls"][0]["id"] for _ in range(2)]
    assert ids[0] != ids[1]


def test_an_image_in_the_history_counts_as_an_image():
    from harness.memory_layers import _message_char_len

    row = {"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 2_000_000}}]}
    assert _message_char_len(row) < 10_000


# --- tools ----------------------------------------------------------------

@pytest.mark.parametrize("args", [
    {"command": "ls", "args": ["-la"]},
    {"name": "echo", "arguments": {"text": "x"}},
])
def test_an_mcp_tool_gets_all_its_fields(args):
    from harness.pilot import _tool_name_to_action

    assert _tool_name_to_action("mcp_server_run", args).arguments == args


def test_an_mcp_server_on_the_second_address_of_a_host_is_reached(monkeypatch):
    from harness.mcp_http_client import _PinnedIPHTTPConnection

    server = socket.create_server(("127.0.0.1", 0))
    port = server.getsockname()[1]
    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if host != "tools.local":
            return real(host, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
                for ip in ("169.254.169.254", "127.0.0.1")]

    open_socket = socket.create_connection

    def connect(address, *args, **kwargs):
        assert address[0] != "169.254.169.254", "a metadata address was tried"
        if address[0] == "::1":
            raise ConnectionRefusedError("nothing listens there")
        return open_socket(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", connect)
    connection = _PinnedIPHTTPConnection("tools.local", port, pinned_ip="::1", timeout=5)
    try:
        connection.connect()
        assert connection.sock.getpeername()[0] == "127.0.0.1"
    finally:
        connection.close()
        server.close()


def test_a_public_pin_never_falls_back_to_a_private_address(monkeypatch):
    from harness.web_tools import connect_pinned

    tried = []

    def connect(address, *args, **kwargs):
        tried.append(address[0])
        raise ConnectionRefusedError("no")

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 80)) for ip in ("127.0.0.1", "10.0.0.8")])
    monkeypatch.setattr(socket, "create_connection", connect)
    with pytest.raises(ConnectionRefusedError):
        connect_pinned(SimpleNamespace(
            _pinned_ip="93.184.216.34", host="x.test", port=80, timeout=1, source_address=None))
    assert tried == ["93.184.216.34"]


@pytest.mark.parametrize("kind", ["search", "context"])
def test_a_code_search_never_reads_a_query_as_an_option(session, monkeypatch, kind):
    from harness import codegraph_inject, tool_dispatch
    from harness.pilot import from_wire

    seen = []
    monkeypatch.setattr(codegraph_inject, "index_in_scope", lambda repo: True)
    monkeypatch.setattr(tool_dispatch.subprocess, "run", lambda cmd, **k: (
        seen.append(cmd), subprocess.CompletedProcess(cmd, 0, "ok", ""))[1])
    session._do_search_codegraph(
        from_wire("search_codegraph", {"query": "--cwd=/", "kind": kind}))
    assert seen[0][-2:] == ["--", "--cwd=/"]


# --- sessions -------------------------------------------------------------

def test_a_deleted_session_stops_its_batches_before_their_commands(monkeypatch):
    from harness import command_batches, command_live
    from harness.api.sessions import _drop_runner

    order = []
    runner = SimpleNamespace(
        _local_jobs={"b": {"job_kind": command_batches.COMMAND_BATCH_KIND}, "c": {"job_kind": "command"}},
        _local_jobs_lock=threading.Lock())
    monkeypatch.setattr(command_batches, "cancel_command_batch",
                        lambda s, batch_id: order.append(batch_id))
    monkeypatch.setattr(command_live, "stop_session_commands", lambda sid: order.append("commands"))
    _drop_runner("s", SimpleNamespace(
        runners=SimpleNamespace(get=lambda sid: runner, status=lambda sid: "idle", drop=lambda sid: None),
        diag=lambda *a: pytest.fail(str(a))), "key")
    assert order == ["b", "commands"]


def test_an_unknown_image_name_is_a_refusal_and_not_a_crash(session, tmp_path):
    from harness.api.session_control import _validate_upload_images

    session.harness_session_id = "abc"
    images, refusal = _validate_upload_images(
        ["input:nothing/0"], str(tmp_path), session=session)
    assert images is None
    assert refusal[0] == 409 and refusal[1]["code"]


def test_a_deleted_chat_leaves_no_words_in_the_search_file(tmp_path):
    from harness import session_fts

    state = str(tmp_path)
    for sid, word in (("one", "zanzibar"), ("two", "quokka")):
        session_fts.index_session_transcript(
            state, sid, {"display": [{"role": "user", "content": f"the {word} plan"}]})
    path = session_fts._db_path(state)

    def raw():
        with sqlite3.connect(path) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with open(path, "rb") as f:
            return f.read()

    assert b"zanzibar" in raw()
    assert session_fts.remove_session_from_index(state, "one")
    data = raw()
    assert b"zanzibar" not in data and b"quokka" in data


# --- checkpoints ----------------------------------------------------------

def _git(repo, *args):
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                   cwd=repo, check=True, capture_output=True)


@pytest.fixture
def store(session):
    _git(session.config.repo, "init")
    session.harness_session_id = "s"
    return session._checkpoint_store_for_repo()


def _write(store, name, text):
    path = os.path.join(store.repo, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _read(store, name):
    with open(os.path.join(store.repo, name), encoding="utf-8") as f:
        return f.read()


def test_the_checkpoint_of_a_replaced_turn_is_not_used_again(session, store):
    _write(store, "a.txt", "old")
    session._display_transcript.append({"role": "user", "content": "one"})
    kept = store.snapshot("before", "test", user_ordinal=0)
    session._rewind_stash = {"display": [1]}
    session.clear_rewind_stash()
    assert session._rewind_stash is None
    assert store.find_rewind_checkpoint(0, session_id="s") is None
    assert [row["id"] for row in store.list()] == [kept]


def test_a_new_message_forgets_the_rewind(session, store, monkeypatch):
    calls = []
    monkeypatch.setattr(session, "clear_rewind_stash", lambda: calls.append(session._current_user_ordinal()))
    list(session.send("hello"))
    assert calls == [0]


def test_a_restore_removes_a_new_file_with_a_name_that_git_quotes(store):
    _write(store, "a.txt", "a")
    checkpoint = store.snapshot("before", "test")
    names = ["caf\u00e9.txt", "two words.txt"]
    for name in names:
        _write(store, name, "new")
    assert store.restore(checkpoint)["ok"]
    assert [n for n in names if os.path.exists(os.path.join(store.repo, n))] == []
    assert _read(store, "a.txt") == "a"


def test_a_checkpoint_keeps_a_tracked_file_that_is_ignored(store):
    _write(store, "config.local", "first")
    _git(store.repo, "add", "config.local")
    _git(store.repo, "commit", "-m", "one")
    _write(store, ".gitignore", "*.local\n")
    _write(store, "config.local", "second")
    checkpoint = store.snapshot("before", "test")
    _write(store, "config.local", "third")
    assert store.restore(checkpoint)["ok"]
    assert _read(store, "config.local") == "second"


@pytest.mark.skipif(os.name == "nt", reason="A symlink needs a privilege on Windows.")
def test_a_restore_removes_a_new_link_and_not_its_target(store):
    _write(store, "a.txt", "a")
    checkpoint = store.snapshot("before", "test")
    os.symlink("a.txt", os.path.join(store.repo, "link"))
    assert store.restore(checkpoint)["ok"]
    assert not os.path.lexists(os.path.join(store.repo, "link"))
    assert _read(store, "a.txt") == "a"


def test_a_diff_names_the_files_that_changed(store):
    _write(store, "a.txt", "a\n")
    _write(store, "gone.txt", "x\n")
    checkpoint = store.snapshot("before", "test")
    _write(store, "a.txt", "b\n")
    _write(store, "caf\u00e9.txt", "new\n")
    os.remove(os.path.join(store.repo, "gone.txt"))
    text = json.dumps(store.diff(checkpoint), ensure_ascii=False)
    assert all(name in text for name in ("a.txt", "caf\u00e9.txt", "gone.txt"))


def test_the_first_checkpoint_of_a_long_turn_stays(store):
    _write(store, "a.txt", "0")
    first = store.snapshot("before", "test", user_ordinal=0)
    for n in range(1, 56):
        _write(store, "a.txt", str(n))
        store.snapshot("step", "test", user_ordinal=0)
    assert store.find_rewind_checkpoint(0)["id"] == first
