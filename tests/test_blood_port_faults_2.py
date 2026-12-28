"""More faults that the Blood port of the backend found in this one."""
from __future__ import annotations

import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import urllib.error
from types import SimpleNamespace

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.reasoning_effort import anthropic_thinking_fields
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
    ("claude-3-7-sonnet-20250219", "high", ("enabled", None)),
    ("claude-3-5-sonnet-20241022", "high", (None, None)),
    ("us.anthropic.claude-3-opus-20240229-v1:0", "high", (None, None)),
    ("qwen3.8-max", "high", (None, None)),
])
def test_the_effort_goes_out_in_the_form_the_model_takes(monkeypatch, model, effort, expected):
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", effort)
    fields = anthropic_thinking_fields(model)
    thinking = fields.get("thinking") or {}
    assert (thinking.get("type"), (fields.get("output_config") or {}).get("effort")) == expected
    assert ("budget_tokens" in thinking) == (expected[0] == "enabled")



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
    {"arguments": {"text": "x"}},
])
def test_an_mcp_tool_gets_all_its_fields(args):
    from harness.pilot import _tool_name_to_action

    assert _tool_name_to_action("mcp_server_run", args).arguments == args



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



# --- sessions -------------------------------------------------------------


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



# --- faults that the release audit found ----------------------------------


def test_a_warning_of_the_code_graph_is_no_changed_file(tmp_path, monkeypatch):
    from harness import validation_reuse

    (tmp_path / "a.py").write_text("")
    real = subprocess.run
    script = "import sys; print('a.py'); print('warning: index is stale', file=sys.stderr)"
    monkeypatch.setattr(validation_reuse.subprocess, "run",
                        lambda cmd, **k: real([sys.executable, "-c", script], **k))
    assert validation_reuse.codegraph_affected_paths(str(tmp_path), ["a.py"]) == (["a.py"], "")



# --- checkpoints in a large folder ----------------------------------------


def test_a_folder_that_is_too_slow_stops_only_the_first_edit(store, monkeypatch):
    from harness import checkpoint_hunks, checkpoints

    monkeypatch.setattr(checkpoints, "_TOO_SLOW_UNTIL", {})
    real, calls, slow = subprocess.run, [], [True]

    def run(cmd, **k):
        if "add" in cmd:
            calls.append(cmd)
            if slow[0]:
                raise subprocess.TimeoutExpired(cmd, 30)
        return real(cmd, **k)

    monkeypatch.setattr(subprocess, "run", run)
    for name in ("a.txt", "b.txt"):
        # The steps of one edit in a turn. The second one makes its own store.
        assert store.snapshot("a", "write_file", user_ordinal=1) is None
        _write(store, name, "x")
        checkpoint_hunks.record_agent_write(store.repo, name, "s")
    checkpoint_hunks.fs_notify(store.repo, "a.txt", "s")
    assert len(calls) == 1

    # A checkpoint that the user asks for tries again.
    assert store.snapshot("a", "manual") is None
    assert len(calls) == 2
    # The pause ends, and it is for this folder only.
    slow[0] = False
    monkeypatch.setattr(checkpoints, "_TOO_SLOW_UNTIL", {store.repo: 1.0, "/other": float("inf")})
    assert store.snapshot("a", "write_file", user_ordinal=1)
