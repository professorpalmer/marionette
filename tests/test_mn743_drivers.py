"""Faults of the provider drivers that the Blood port found."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from harness import exec_cmd, model_visibility, reasoning_effort, vision
from harness.pilot_replacement import prepare_replacement
from harness.providers import build_pilot
from harness.request_snapshot import FrozenRequest, canonical_bytes
from pmharness.drivers import http_pool
from pmharness.drivers.abort import RequestAbort, request_scope
from pmharness.drivers.anthropic import _CLAUDE_CODE_IDENTITY, AnthropicDriver
from pmharness.drivers.base import DriverResponse
from pmharness.drivers.bedrock import BedrockDriver
from pmharness.drivers.cassette import CassetteDriver
from pmharness.drivers.claude_cli import ClaudeCliDriver
from pmharness.drivers.codex_responses import CodexResponsesDriver
from pmharness.drivers.cursor_cli import CursorCliDriver, _agent_child_env, _messages_to_prompt
from pmharness.drivers.openai_compat import OpenAICompatDriver
from pmharness.drivers.reasoning_envelope import capture_reasoning, retain_reasoning

LIMIT = 20.0
USER = [{"role": "user", "content": "hi"}]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))


class _Reply:
    """A 200 of a chat completion, as one body or as a stream."""

    def __init__(self, body: dict) -> None:
        choice = {"finish_reason": "stop"}
        if body.get("stream"):
            choice["delta"] = {"content": "ok"}
            self._data = b"data: %s\n\ndata: [DONE]\n\n" % json.dumps({"choices": [choice]}).encode()
        else:
            choice["message"] = {"content": "ok"}
            self._data = json.dumps({"choices": [choice]}).encode()

    def read(self) -> bytes:
        return self._data

    def __iter__(self):
        return iter(self._data.splitlines(keepends=True))

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def _refusing_server(monkeypatch, field: str) -> list:
    """A server that does not know *field*. Returns the list of request bodies."""
    bodies: list = []

    def urlopen(req, timeout=None):
        body = json.loads(req.data)
        bodies.append(body)
        if field in body:
            detail = json.dumps({"error": {"param": field, "message": "Unknown parameter: '%s'." % field}})
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(detail.encode()))
        return _Reply(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return bodies


def _turn(driver, name: str = "chat_stream"):
    """One model call as the send loop makes it: the request is frozen first."""
    request = FrozenRequest.capture(getattr(driver, name), USER, {}, driver.model)
    messages, kwargs = request.materialize()
    if name == "chat_stream":
        kwargs["on_delta"] = lambda _t: None
    return request.method(messages, **kwargs), request.wire_receipt()


# --- a refused field, the effort of the session ---------------------------------

@pytest.mark.parametrize("name", ["chat", "chat_stream"])
@pytest.mark.parametrize("field", ["reasoning_effort", "thinking"])
def test_a_refused_field_stays_away_in_the_turn_and_in_the_next_ones(monkeypatch, field, name):
    monkeypatch.setenv("TEST_KEY", "k")
    bodies = _refusing_server(monkeypatch, field)
    driver = OpenAICompatDriver("t", "m", "https://example.invalid/v1", "TEST_KEY",
                                extra_body={"thinking": {"type": "enabled"}, "reasoning_effort": "max"})
    first, receipt = _turn(driver, name)
    assert (first.error, first.text) == (None, "ok")
    assert receipt["wire_status"] == "verified"
    second, _receipt = _turn(driver, name)
    assert second.error is None
    assert [field in body for body in bodies] == [True, False, False]


def test_a_refused_reasoning_field_is_not_sent_in_the_next_turn(monkeypatch):
    monkeypatch.setenv("TEST_KEY", "k")
    bodies = _refusing_server(monkeypatch, "reasoning")
    driver = OpenAICompatDriver("t", "m", "https://example.invalid/v1", "TEST_KEY", enable_reasoning=True)
    assert _turn(driver)[0].error is None
    assert _turn(driver)[0].error is None
    assert ["reasoning" in body for body in bodies] == [True, False, False]


@pytest.mark.parametrize("spec,key,field,values", [
    ("zai:glm-5.3", "GLM_API_KEY", "reasoning_effort", ("max", "high")),
    ("opencode-go:glm-5.3", "OPENCODE_GO_API_KEY", "reasoning_effort", ("max", "high")),
    ("opencode-go:kimi-k2.6", "OPENCODE_GO_API_KEY", "reasoning_effort", ("high", "medium")),
    ("opencode-go:deepseek-v4-pro", "OPENCODE_GO_API_KEY", "reasoning_effort", ("max", "medium")),
])
def test_the_effort_of_the_session_reaches_the_request(monkeypatch, spec, key, field, values):
    monkeypatch.setenv(key, "k")
    driver = build_pilot(spec)
    for effort, expected in zip(("max", "medium"), values):
        token = reasoning_effort._turn_effort.set(effort)
        try:
            body = driver._build_chat_body(USER, stream=True)
        finally:
            reasoning_effort._turn_effort.reset(token)
        assert body[field] == expected


def test_a_refused_effort_field_does_not_come_back_with_the_effort_of_the_session(monkeypatch):
    monkeypatch.setenv("GLM_API_KEY", "k")
    bodies = _refusing_server(monkeypatch, "thinking")
    driver = build_pilot("zai:glm-5.3")
    assert _turn(driver)[0].error is None
    assert _turn(driver)[0].error is None
    assert ["thinking" in body for body in bodies] == [True, False, False]
    assert bodies[-1]["reasoning_effort"] == "low"


# --- Claude ----------------------------------------------------------------------

@pytest.mark.parametrize("name", ["chat", "chat_stream"])
@pytest.mark.parametrize("system", ["be brief", None])
def test_a_sign_in_token_after_an_api_key_gets_the_claude_code_identity(monkeypatch, name, system):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-first")
    driver = AnthropicDriver("t", "claude-opus-5-5")
    kwargs = {"system": system} if system else {}
    request = FrozenRequest.capture(getattr(driver, name), USER, kwargs, driver.model)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-oat01-second")
    sent: list = []

    def urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        raise OSError("enough")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr("pmharness.drivers.retry.time.sleep", lambda _s: None)
    messages, kwargs = request.materialize()
    request.method(messages, **kwargs)
    assert sent[0]["system"][0] == {"type": "text", "text": _CLAUDE_CODE_IDENTITY}
    assert ("be brief" in json.dumps(sent[0]["system"])) is bool(system)
    receipt = request.wire_receipt()
    assert receipt["wire_status"] != "mismatch"
    assert receipt["fallback_wire"][0]["wire_status"] == "verified"


@pytest.mark.parametrize("tail", [[], [{"type": "text", "text": " \n"}]])
def test_a_reply_that_ends_with_a_thought_goes_back_as_a_usual_row(tail):
    driver = AnthropicDriver("t", "claude-opus-5-5")
    blocks = [{"type": "text", "text": "answer"},
              {"type": "thinking", "thinking": "hm", "signature": "s"}] + tail
    row = {"role": "assistant", "content": "answer"}
    retain_reasoning(row, capture_reasoning("anthropic", driver.base_url, driver.model, blocks))
    body = driver._build_body(USER + [row] + USER)
    assert [b["type"] for b in body["messages"][1]["content"]] == ["text"]


# --- the pool of the Responses driver ---------------------------------------------

def test_the_next_pool_key_does_not_go_to_the_address_of_the_one_before(monkeypatch):
    entries = [SimpleNamespace(id="a", runtime_token="one", base_url="https://relay.invalid/v1", extra={}),
               SimpleNamespace(id="b", runtime_token="two", base_url="", extra={})]
    monkeypatch.setattr("harness.credential_pool.resolve_entry", lambda *_a: entries.pop(0))
    driver = CodexResponsesDriver("t", "gpt-5.5", base_url="https://own.invalid/v1")
    assert (driver._key(), driver.base_url) == ("one", "https://relay.invalid/v1")
    assert (driver._key(), driver.base_url) == ("two", "https://own.invalid/v1")


# --- Bedrock ----------------------------------------------------------------------

CLAUDE_ON_BEDROCK = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"


def _bedrock(monkeypatch, reply):
    """A driver whose requests go to *reply*, called with the Converse body."""
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "bedrock-secret-token")
    monkeypatch.setattr("puppetmaster.bedrock._post_bedrock",
                        lambda url, *, headers, body, timeout: reply(body))
    return BedrockDriver("t", CLAUDE_ON_BEDROCK, max_tokens=None)


def test_a_refusal_of_bedrock_says_why_and_shows_no_key(monkeypatch):
    from puppetmaster.providers import ProviderError

    def refuse(_body):
        raise ProviderError("HTTP 400", reason="http_status:400", status=400, body=json.dumps({
            "message": "Too many tools for arn:aws:iam::123456789012:user/me with bedrock-secret-token"}))

    error = _bedrock(monkeypatch, refuse).chat(USER).error
    assert error.startswith("HTTP 400: ") and "Too many tools" in error
    assert "bedrock-secret-token" not in error and "123456789012" not in error


def test_bedrock_gets_all_tool_results_in_one_message_and_no_blank_text(monkeypatch):
    sent: list = []

    def reply(body):
        sent.append(body)
        return {"output": {"message": {"content": [{"text": "ok"}]}}, "stopReason": "end_turn"}

    def call(name):
        return {"id": name, "type": "function", "function": {"name": "read_file", "arguments": "{}"}}

    history = USER + [
        {"role": "assistant", "content": " ", "tool_calls": [call("c1"), call("c2")]},
        {"role": "tool", "tool_call_id": "c1", "content": "one"},
        {"role": "tool", "tool_call_id": "c2", "content": ""},
        {"role": "user", "content": "go on"},
    ]
    assert _bedrock(monkeypatch, reply).chat(history).text == "ok"
    messages = sent[0]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert not [b for b in messages[1]["content"] if "text" in b]
    results = [b for b in messages[2]["content"] if "cachePoint" not in b]
    assert [b["toolResult"]["toolUseId"] for b in results[:2]] == ["c1", "c2"]
    assert results[0]["toolResult"]["content"] == [{"text": "one"}]
    assert results[1]["toolResult"]["content"][0]["text"].strip()
    assert results[2] == {"text": "go on"}
    assert history[2] == {"role": "tool", "tool_call_id": "c1", "content": "one"}


def test_bedrock_leaves_room_for_the_answer_after_the_thoughts(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", "high")
    sent: list = []

    def reply(body):
        sent.append(body)
        return {"output": {"message": {"content": [{"text": "ok"}]}}}

    _bedrock(monkeypatch, reply).chat(USER)
    budget = sent[0]["additionalModelRequestFields"]["thinking"]["budget_tokens"]
    assert sent[0]["inferenceConfig"]["maxTokens"] == budget + 4096


# --- images for a model with no image input ------------------------------------------

@pytest.fixture
def image(tmp_path):
    path = tmp_path / "shot.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    return str(path)


def test_a_claude_sign_in_is_not_sent_as_an_api_key(monkeypatch, image):
    monkeypatch.setenv("ANTHROPIC_TOKEN", "sk-ant-oat01-x")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: pytest.fail("the sign-in went out"))
    sidecar = vision.AnthropicVisionSidecar(model="m", api_key_env="ANTHROPIC_TOKEN")
    assert "API key" in sidecar.transcribe(image).error


@pytest.mark.parametrize("kind", [vision.AnthropicVisionSidecar, vision.OpenAICompatVisionSidecar])
def test_an_image_reader_cannot_show_the_key(monkeypatch, image, kind):
    monkeypatch.setenv("READER_KEY", "reader-secret-key")
    reply = b'["the key reader-secret-key is not good"]'
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(reply))
    result = kind(model="m", base_url="https://example.invalid", api_key_env="READER_KEY").transcribe(image)
    assert "is not good" in result.error
    assert "reader-secret-key" not in result.error


@pytest.mark.parametrize("kind", [vision.AnthropicVisionSidecar, vision.OpenAICompatVisionSidecar])
def test_an_image_that_cannot_be_read_is_an_error_and_no_exception(monkeypatch, tmp_path, kind):
    monkeypatch.setenv("READER_KEY", "k")
    sidecar = kind(model="m", base_url="https://example.invalid", api_key_env="READER_KEY")
    assert sidecar.transcribe(str(tmp_path / "gone.png")).error


def test_an_image_that_does_not_fit_is_an_error_and_no_exception(monkeypatch, image):
    monkeypatch.setenv("READER_KEY", "k")
    monkeypatch.setattr("harness.image_fit.fit_image_bytes", lambda *_a: None)
    sidecar = vision.OpenAICompatVisionSidecar(
        model="m", base_url="https://example.invalid", api_key_env="READER_KEY")
    assert "shot.png" in sidecar.transcribe(image).error


def test_the_text_of_an_image_can_come_in_parts(monkeypatch, image):
    monkeypatch.setenv("READER_KEY", "k")
    content = [{"type": "text", "text": "a "}, {"type": "text", "text": "cat"}]
    reply = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(reply))
    sidecar = vision.OpenAICompatVisionSidecar(
        model="m", base_url="https://example.invalid", api_key_env="READER_KEY")
    assert sidecar.transcribe(image).text == "a cat"


def test_two_images_are_read_inside_the_scope_of_the_turn():
    from pmharness.drivers.abort import _scope

    seen: list = []
    sidecar = SimpleNamespace(transcribe=lambda _path: seen.append(_scope.get()))
    scope = RequestAbort()
    with request_scope(scope):
        vision.transcribe_images(["a", "b"], sidecar=sidecar)
    assert seen == [scope, scope]


# --- the programs of Cursor and Claude --------------------------------------------------

# Answers with its last argument, and with the text of the file that it names.
ECHO = r"""
import json, os, re, sys
prompt = sys.argv[-1]
path = re.search(r"\S*pmh-cursor-cli-\w+\.txt", prompt)
print(json.dumps({"type": "result", "session_id": "native", "result": json.dumps({
    "prompt": prompt, "file": open(path.group(0), encoding="utf-8").read() if path else ""})}))
"""

# Starts a child, names it in the file argv[1], and never ends.
WITH_CHILD = r"""
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open(sys.argv[1] + ".part", "w") as f:
    f.write(str(child.pid))
import os
os.replace(sys.argv[1] + ".part", sys.argv[1])
time.sleep(60)
"""


def _cursor(monkeypatch, code: str, *args: str, **options) -> CursorCliDriver:
    driver = CursorCliDriver("t", "composer-2.5", **options)
    monkeypatch.setattr(
        driver, "_build_cmd", lambda prompt, **_k: [sys.executable, "-c", code, *args, prompt])
    return driver


def _claude(monkeypatch, code: str, *args: str, **options) -> ClaudeCliDriver:
    driver = ClaudeCliDriver("t", "m", **options)
    monkeypatch.setattr(driver, "_build_cmd", lambda **_k: [sys.executable, "-c", code, *args])
    return driver


def _wait_for(condition) -> bool:
    end = time.monotonic() + LIMIT
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def _is_running(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid], capture_output=True, text=True).stdout
        return str(pid) in out
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return bool(out.strip()) and not out.strip().startswith("Z")


def test_the_cursor_program_gets_only_its_own_key(monkeypatch):
    for name in ("HARNESS_TOKEN", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "secret-of-another")
    monkeypatch.setenv("CURSOR_CLI_LOGIN", "cursor-key")
    env = _agent_child_env()
    assert env["CURSOR_API_KEY"] == "cursor-key"
    assert "secret-of-another" not in env.values()


def test_the_claude_program_gets_only_its_own_sign_in(monkeypatch):
    for name in ("HARNESS_TOKEN", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "secret-of-another")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "own-token")
    code = ("import json, os; print(json.dumps({'type': 'result', 'result': json.dumps(["
            "'secret-of-another' in os.environ.values(), os.environ.get('CLAUDE_CODE_OAUTH_TOKEN')])}))")
    assert json.loads(_claude(monkeypatch, code).complete("hi").text) == [False, "own-token"]


@pytest.mark.parametrize("length", [6_000, 40_000])
def test_the_end_of_a_long_message_reaches_the_cursor_program(monkeypatch, length):
    # The history makes the prompt too long for the command line in both cases.
    history = [{"role": "user", "content": "x" * 15_000}, {"role": "assistant", "content": "ok"}]
    message = "a" * length + " THE END"
    got = json.loads(_cursor(monkeypatch, ECHO).chat(history + [{"role": "user", "content": message}]).text)
    if length < 16_000:
        assert got["prompt"].startswith(message)
    else:
        assert got["file"].endswith(message)
        assert "Read that file" in got["prompt"] and "Do NOT" not in got["prompt"]


def test_a_message_that_names_an_invalid_tool_call_is_not_dropped():
    prompt = _messages_to_prompt(
        [{"role": "user", "content": "Why do I see: INVALID TOOL CALL 'x'?"}], None, lean=True)
    assert "Why do I see" in prompt


def test_each_message_after_the_last_reply_reaches_a_resumed_program(monkeypatch):
    turn = [{"role": "user", "content": "one"}, {"role": "assistant", "content": "done"},
            {"role": "user", "content": "first steer"}, {"role": "user", "content": "second steer"}]
    cursor = _cursor(monkeypatch, ECHO)
    cursor.chat(turn[:1], session_id="s")
    prompt = json.loads(cursor.chat(turn, session_id="s").text)["prompt"]
    assert "first steer" in prompt and "second steer" in prompt and "one" not in prompt

    code = ("import json, sys; print(json.dumps({'type': 'result', 'session_id': 'native',"
            " 'result': sys.stdin.read()}))")
    claude = _claude(monkeypatch, code)
    claude.chat(turn[:1], session_id="s")
    assert claude.chat(turn, session_id="s").text == "first steer\n\nsecond steer"


def test_a_long_first_steer_is_not_cut_in_a_new_cursor_talk():
    first = "b" * 20_000 + " END OF FIRST"
    prompt = _messages_to_prompt(
        [{"role": "user", "content": first}, {"role": "user", "content": "second"}], None, lean=True)
    assert first in prompt


@pytest.mark.parametrize("make", [_cursor, _claude])
def test_a_stop_ends_the_program_and_its_child(monkeypatch, tmp_path, make):
    pid_file = tmp_path / "child"
    driver = make(monkeypatch, WITH_CHILD, str(pid_file))
    scope, done = RequestAbort(), []

    def work():
        with request_scope(scope):
            done.append(driver.complete("hi"))

    threading.Thread(target=work, daemon=True).start()
    assert _wait_for(pid_file.exists)
    scope.abort()
    assert _wait_for(lambda: done) and done[0].error
    assert _wait_for(lambda: not _is_running(int(pid_file.read_text(encoding="utf-8"))))


@pytest.mark.parametrize("make", [_cursor, _claude])
def test_the_time_limit_counts_while_the_program_works(monkeypatch, tmp_path, make):
    pid_file = tmp_path / "child"
    driver = make(monkeypatch, WITH_CHILD, str(pid_file), timeout=2)
    done: list = []
    threading.Thread(target=lambda: done.append(driver.complete("hi")), daemon=True).start()
    assert _wait_for(lambda: done) and "timed out after 2s" in done[0].error
    assert _wait_for(lambda: not _is_running(int(pid_file.read_text(encoding="utf-8"))))


def test_much_error_output_does_not_stop_the_cursor_turn(monkeypatch):
    driver = _cursor(monkeypatch, "import sys\nsys.stderr.write('e' * 300000)\n" + ECHO, timeout=int(LIMIT))
    done: list = []
    threading.Thread(target=lambda: done.append(driver.complete("hi")), daemon=True).start()
    assert _wait_for(lambda: done) and done[0].error is None


# --- keys in error texts --------------------------------------------------------------

@pytest.mark.parametrize("call", [http_pool.urlopen, http_pool.urlopen_once])
def test_a_damaged_proxy_address_does_not_show_its_password(monkeypatch, call):
    proxies = {"https": "http:/me:pass-word@proxy.invalid:1"}
    monkeypatch.setattr(urllib.request, "getproxies", lambda: proxies)
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _h: False)
    monkeypatch.setattr(http_pool, "_redirect_safe_opener",
                        urllib.request.build_opener(urllib.request.ProxyHandler(proxies)))
    with pytest.raises(ValueError) as caught:
        call(urllib.request.Request("https://example.invalid/v1"), timeout=2)
    assert "proxy" in str(caught.value) and "pass" not in repr(caught.value)


@pytest.mark.parametrize("key", ["sk-secret-中", "sk-secret\nmore"])
def test_a_key_that_http_cannot_send_is_not_in_the_error(key):
    req = urllib.request.Request("http://127.0.0.1:9/v1", headers={"Authorization": "Bearer " + key})
    for call in (http_pool.urlopen, http_pool.urlopen_once):
        with pytest.raises(ValueError) as caught:
            call(req, timeout=2)
        assert "Authorization" in str(caught.value) and "secret" not in repr(caught.value)


# --- the session -----------------------------------------------------------------------

@pytest.mark.parametrize("text,clean", [(chr(0xD83D) + chr(0xDE00), "\U0001f600"),("cut \ud83d", "cut �")])
def test_half_of_an_emoji_does_not_stop_the_requests_of_a_session(text, clean):
    request = FrozenRequest.capture(lambda *_a: None, [{"role": "tool", "content": text}], {})
    assert request.materialize()[0][0]["content"] == clean
    assert canonical_bytes("café") == '"café"'.encode("utf-8")


def test_a_new_model_keeps_the_setting_for_thoughts(tmp_path):
    old = SimpleNamespace(harness_session_id="s", retain_reasoning=True)
    new = SimpleNamespace(harness_session_id="s", retain_reasoning=False)
    prepare_replacement(old, new, "s", str(tmp_path), None, actions_snapshot=None)
    assert new.retain_reasoning is True


@pytest.mark.parametrize("mode,refused", [("record", True), ("replay", False)])
def test_a_recording_is_refused_for_an_encrypted_session(tmp_path, mode, refused):
    inner = SimpleNamespace(name="t", chat=lambda *_a, **_k: DriverResponse(text="ok"))
    driver = CassetteDriver(inner, mode=mode, cassette_dir=str(tmp_path / "tapes"))
    assert driver.keeps_own_history is refused


# --- harness exec -----------------------------------------------------------------------

def test_exec_with_no_task_file_is_one_line(tmp_path, capsys):
    assert exec_cmd.run_exec(["--task-file", str(tmp_path / "gone.txt"), "--repo", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("harness exec: ") and err.count("\n") == 1


def test_exec_leaves_the_model_list_of_the_user_alone(monkeypatch, tmp_path):
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(tmp_path / "workers.json"))
    monkeypatch.setenv("HARNESS_EXEC_REPORT", "0")
    # Settings that run_exec writes into the environment.
    for name in ("HARNESS_PILOT_TOOL_BUDGET", "HARNESS_MAX_PILOT_STEPS",
                 "HARNESS_COMMAND_MAX_TIMEOUT", "HARNESS_RATE_LIMIT_WAIT_SECONDS"):
        monkeypatch.setenv(name, "0")
    model_visibility.set_enabled(["anthropic:mine", "openai:mine"])
    during: list = []

    class Session:
        def __init__(self, _cfg):
            during.extend(model_visibility.get_enabled())

        def send(self, _text, resume=False):
            return iter(())

        def drain_swarm_results(self):
            return iter(())

        def has_pending_swarms(self):
            return False

    monkeypatch.setattr("harness.conversation.ConversationalSession", Session)
    manager = SimpleNamespace(save_external=lambda *_a, **_k: {"externals": [{"id": "e", "selected_model": "m"}]})
    monkeypatch.setattr("harness.local_model_manager.get_manager", lambda: manager)
    assert exec_cmd.run_exec(["task", "--endpoint", "http://127.0.0.1:9/v1", "--model", "m",
                              "--repo", str(tmp_path)]) == 0
    assert during == ["openrouter:m"]
    assert model_visibility.get_enabled() == ["anthropic:mine", "openai:mine"]
