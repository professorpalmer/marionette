"""Faults of the backend that its port to Blood found in v0.9.744."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pytest

PROXY = "http:/me:word@host:1"


@pytest.fixture
def state(tmp_path, monkeypatch):
    folder = tmp_path / "state"
    folder.mkdir()
    monkeypatch.setenv("HARNESS_STATE_DIR", str(folder))
    return folder


# -- the password of a damaged proxy address ---------------------------------


@pytest.fixture
def bad_proxy(monkeypatch):
    for name in ("NO_PROXY", "no_proxy", "http_proxy", "https_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    # The opener reads the environment when it is made.
    import urllib.request

    from pmharness.drivers import http_pool

    monkeypatch.setattr(http_pool, "_redirect_safe_opener", urllib.request.build_opener())


@pytest.mark.parametrize("module, start", [
    ("oauth_xai", "start_xai_device_login"),
    ("oauth_nous", "start_nous_device_login"),
    ("oauth_codex", "start_codex_device_login"),
])
def test_a_sign_in_error_does_not_show_the_proxy_password(bad_proxy, state, module, start):
    import importlib

    with pytest.raises(Exception) as err:
        getattr(importlib.import_module(f"harness.{module}"), start)()
    assert "word" not in str(err.value) and "proxy" in str(err.value)



# -- closed files and lsp -----------------------------------------------------


@pytest.fixture
def closed_repo(tmp_path, state):
    repo = tmp_path / "repo"
    (repo / "secrets").mkdir(parents=True)
    (repo / "secrets" / "a.py").write_text("token_word = 1\n", encoding="utf-8")
    (repo / "b.py").write_text("token_word = 2\n", encoding="utf-8")
    (state / "privacy.json").write_text(
        json.dumps({"forbidden_patterns": ["secrets/"]}), encoding="utf-8")
    return repo


@pytest.mark.parametrize("folder", ["", "secrets"])
def test_lsp_references_from_a_closed_folder_give_no_line(closed_repo, state, monkeypatch, folder):
    from harness import lsp_code_intelligence as lsp

    monkeypatch.setattr(lsp, "_codegraph_references", lambda *_a, **_k: (False, "CodeGraph unavailable"))
    text = lsp.get_lsp_report(
        language="auto", mode="references", root=str(closed_repo / folder), symbol="token_word",
        state_dir=str(state), repo=str(closed_repo), tools=object())
    assert "token_word = 1" not in text
    assert ("token_word = 2" in text) == (folder == "")


@pytest.mark.parametrize("shown", ["a.py", "secrets/a.py"])
def test_codegraph_paths_are_closed_from_the_index_or_the_folder(closed_repo, state, monkeypatch, shown):
    from harness import lsp_code_intelligence as lsp

    found = f"function    token_word\n  {shown}:1\n  () -> secret_line\n"
    monkeypatch.setattr(lsp, "_run_command_capture", lambda *_a, **_k: (0, found))
    ok, text = lsp._codegraph_references(
        "token_word", str(closed_repo / "secrets"), timeout_s=5, state_dir=str(state), repo=str(closed_repo))
    assert not ok and "secret_line" not in text


# -- damaged files ------------------------------------------------------------


def test_a_damaged_spending_limit_keeps_a_copy(state):
    from harness import billing_envelope

    (state / "billing_envelope.json").write_text('{"cap_usd": 25,', encoding="utf-8")
    billing_envelope.sync_spent(1.0)
    copies = list(state.glob("billing_envelope.json.unreadable-*"))
    assert [c.read_text(encoding="utf-8") for c in copies] == ['{"cap_usd": 25,']



# -- settings -----------------------------------------------------------------



# -- a moved session ----------------------------------------------------------



# -- a refused field, a refused key -------------------------------------------


def _refusing(monkeypatch, refuse):
    """A provider that answers *refuse(body, key)*, or a good reply when that is None."""
    import io
    import urllib.error
    import urllib.request

    seen = []

    class Reply(io.BytesIO):
        status, headers = 200, {}

    def urlopen(req, timeout=None):
        body, key = json.loads(req.data), req.headers.get("X-goog-api-key")
        seen.append((body, key))
        fault = refuse(body, key)
        if fault:
            raise urllib.error.HTTPError(req.full_url, fault[0], "bad", {}, io.BytesIO(fault[1].encode()))
        if key:
            text = json.dumps({"candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}]})
        elif body.get("stream"):
            text = json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})
        else:
            text = json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
        return Reply(f"data: {text}\n\n".encode() if body.get("stream") or "stream" in req.full_url else text.encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return seen


FORMS = {
    "json": lambda name: json.dumps({"error": {"message": f"Unknown parameter: '{name}'.", "param": name}}),
    "text": lambda name: f'bad request: unknown field "{name}"',
}


@pytest.mark.parametrize("form, name, refused", [
    ("json", "chat_stream", ("reasoning", "thinking", "reasoning_effort")),
    ("text", "chat", ("reasoning_effort",))])
def test_each_refused_field_goes_away_in_the_same_turn(monkeypatch, form, name, refused):
    from harness.request_snapshot import FrozenRequest
    from pmharness.drivers.openai_compat import OpenAICompatDriver

    monkeypatch.setenv("TEST_KEY", "k")
    seen = _refusing(monkeypatch, lambda body, _key: next(
        ((400, FORMS[form](field)) for field in refused if field in body), None))
    driver = OpenAICompatDriver(
        "t", "m", "https://openrouter.ai/api/v1", "TEST_KEY", enable_reasoning=True,
        extra_body={"thinking": {"type": "enabled"}, "reasoning_effort": "max"})
    for turn in range(2):
        request = FrozenRequest.capture(
            getattr(driver, name), [{"role": "user", "content": "hi"}], {}, driver.model)
        messages, kwargs = request.materialize()
        if name == "chat_stream":
            kwargs["on_delta"] = lambda _text: None
        reply = request.method(messages, **kwargs)
        assert (reply.error, reply.text) == (None, "ok")
        assert request.wire_receipt()["wire_status"] == "verified"
    assert len(seen) == len(refused) + 2
    kept = {"thinking", "reasoning_effort", "reasoning"} - set(refused)
    assert kept == {"thinking", "reasoning_effort", "reasoning"} & set(seen[-1][0])


@pytest.mark.parametrize("name, fault", [
    ("chat_stream", (401, "bad key")),
    ("complete", (400, '{"error": {"message": "API key not valid. Please pass a valid API key."}}'))])
def test_gemini_takes_the_next_key_after_a_refusal(monkeypatch, state, name, fault):
    from harness import credential_pool
    from pmharness.drivers.gemini import GeminiDriver

    credential_pool.add_api_key("opencode-go", "first-key", label="a")
    credential_pool.add_api_key("opencode-go", "second-key", label="b")
    seen = _refusing(monkeypatch, lambda _body, key: fault if key == "first-key" else None)
    driver = GeminiDriver("g", "gemini-3.5-flash", api_key_env="OPENCODE_GO_API_KEY")
    question = "hi" if name == "complete" else [{"role": "user", "content": "hi"}]
    for _turn in range(2):
        reply = getattr(driver, name)(question)
        assert (reply.error, reply.text) == (None, "ok")
    assert [key for _body, key in seen] == ["first-key", "second-key", "second-key"]



# -- Stop, savings, and small inputs ------------------------------------------


def test_the_stop_of_a_foreground_command_ends_that_command(tmp_path):
    import threading
    import time
    from types import SimpleNamespace

    from harness.command_jobs import run_live_foreground

    stop, turn = threading.Event(), threading.Event()
    session = SimpleNamespace(harness_session_id="s", _local_job_cancels={"local-cmd-1": stop})
    threading.Timer(0.3, stop.set).start()
    began = time.monotonic()
    command = f'"{sys.executable}" -c "import time; time.sleep(30)"'
    (_output, _code, status), _live = run_live_foreground(
        session, "local-cmd-1", command=command, cwd=str(tmp_path), timeout=60, cancel_event=turn)
    assert status == "cancelled" and time.monotonic() - began < 15
    assert not turn.is_set()



def test_a_forbidden_pattern_that_matches_no_file_is_refused():
    from harness.privacy_paths import normalize_pattern

    for bad in ("[b-a]x", "a/[z-a]"):
        with pytest.raises(ValueError):
            normalize_pattern(bad)
    for good in ("[a-b]x", "[(?!)]", "[]a]", "[!a]*.py", "a[.txt", "(?!)", "secrets/**"):
        assert normalize_pattern(good) == good



def test_a_job_with_no_cached_token_leaves_the_savings_known():
    from types import SimpleNamespace

    import harness.server  # noqa: F401
    from harness.api.routing_savings import _sum_job_set_savings_detail

    def job(cached):
        return [SimpleNamespace(task_id="t", type="verification", payload={
            "tokens_in": 1000, "tokens_out": 10, "tokens_cached": cached, "model": "own/m"})]

    registry = [SimpleNamespace(id="agentic/own/m", input_per_mtok_usd=2.0, output_per_mtok_usd=4.0)]
    jobs = {"a": job(500), "b": job(0)}
    alone = _sum_job_set_savings_detail(["a"], jobs.get, registry)
    both = _sum_job_set_savings_detail(["a", "b"], jobs.get, registry)
    assert alone["swarm_cache_savings_basis"] == both["swarm_cache_savings_basis"] == "actual_usage"



def test_a_nul_in_a_workspace_path_is_another_workspace(tmp_path):
    from harness.paths import same_workspace_path

    assert not same_workspace_path(str(tmp_path) + "\0", str(tmp_path))



# -- finds of the release audit ----------------------------------------------



def test_a_failed_codegraph_query_does_not_name_a_closed_file(tmp_path, monkeypatch):
    from harness import lsp_code_intelligence as lsp

    (tmp_path / "secret.py").write_text("KEY = 1\n", encoding="utf-8")
    (tmp_path / "open.py").write_text("def other(): pass\n", encoding="utf-8")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "privacy.json").write_text(
        json.dumps({"forbidden_patterns": ["secret.py"]}), encoding="utf-8")
    out = "constant    KEY\n  secret.py:1\n  KEY = 1\n\nfunction    other\n  open.py:2\n"
    monkeypatch.setattr(lsp, "_run_command_capture", lambda *_a, **_k: (3, out))
    ok, text = lsp._codegraph_references(
        "KEY", str(tmp_path), timeout_s=5, state_dir=str(tmp_path / "state"), repo=str(tmp_path))
    assert not ok and "KEY" not in text and "open.py" in text



def test_a_removed_hook_does_not_make_a_changed_hook_trusted(tmp_path, monkeypatch):
    from harness import hooks as hk
    from harness.api.hooks import HooksServices, post_hooks_remove, post_hooks_update
    from harness.workspace_hook_trust import evaluate_hook_trust

    path = tmp_path / "hooks.json"
    monkeypatch.setattr(hk, "_HOOKS_JSON", str(path))
    event = hk.ALLOWED_EVENTS[0]
    rows = [{"id": name, "event": event, "command": ["true"], "enabled": True} for name in ("a", "b", "c")]
    hk.save_hooks(rows)
    rows[1]["command"] = ["other"]
    path.write_text(json.dumps({"hooks": rows}), encoding="utf-8")

    def trust(index):
        return evaluate_hook_trust(rows[index], hooks_json=str(path))

    assert post_hooks_remove({"id": "a"})[0] == 200
    assert (trust(1), trust(2)) == ("stale_digest", "trusted")
    svc = HooksServices(parse_bool=bool)
    assert post_hooks_update({"id": "c", "enabled": True}, svc)[0] == 200
    assert trust(1) == "stale_digest"
    assert post_hooks_update({"id": "b", "command": "other"}, svc)[0] == 200
    assert trust(1) == "trusted"



def test_page_names_of_other_scripts_stay_apart():
    from harness.wiki import ascii_slug, parse_graph_from_response
    from harness.wiki_distill import _slugify
    from harness.wiki_orchestrator import _slugify as page_slug

    names = [_slugify(text) for text in ("認証はどう動く", "キャッシュの設定", "Как работает вход", "Как работает кэш")]
    assert len(set(names)) == 4 and all(name.isascii() and len(name) <= 60 for name in names)
    assert _slugify("Café au lait") == page_slug("Café au lait") == "cafe-au-lait"
    assert ascii_slug("a" * 9 + "-b", 10, "x") == "a" * 9
    pages = [{"slug": "Alpha_Page", "title": "Alpha", "links": ["Beta_Page", "Second page", "gone Page"]},
             {"slug": "Beta_Page", "title": "Second Page"}]
    edges = parse_graph_from_response(pages)["edges"]
    assert [edge["target"] for edge in edges] == ["Beta_Page", "gone-page"]



def test_small_damage_gives_no_wrong_value(monkeypatch, state):
    from harness import models_dev, oauth_codex, oauth_xai
    from harness.session_loop import SessionLoop
    from harness.usage_ledger.swarm import _num
    from pmharness.drivers.gemini import GeminiDriver

    assert _num(True) is None
    loop = SessionLoop.from_dict({"enabled": "false", "mode": "self_paced", "prompt": "go", "until": float("nan")})
    assert not loop.enabled and loop.until is None

    class Reply(io.BytesIO):
        status = 200

    monkeypatch.setattr(oauth_codex, "urlopen_once", lambda *_a, **_k: Reply(b'"secret-token"'))
    assert "secret-token" not in str(oauth_codex._http_json("GET", "https://example.com"))
    monkeypatch.setattr(oauth_xai, "_token_endpoint_cache", None)
    monkeypatch.setattr(oauth_xai, "urlopen_once", lambda *_a, **_k: Reply(b'{"token_endpoint": ["x"]}'))
    assert oauth_xai._token_endpoint().startswith("https://")

    schema = {"$defs": {"default": {"type": "object", "additionalProperties": False}}}
    assert GeminiDriver("g", "m", api_key_env="G")._sanitize_schema(schema) == {"$defs": {"default": {"type": "object"}}}
    assert not SessionLoop.from_dict({"enabled": True, "prompt": " ", "until": True}).enabled
    schema = {"type": "object", "additionalProperties": False, "properties": {"$schema": {"type": "string"}}}
    assert GeminiDriver("g", "m", api_key_env="G")._sanitize_schema(schema) == {
        "type": "object", "properties": {"$schema": {"type": "string"}}}

    monkeypatch.setattr(models_dev, "_MEM", {})
    monkeypatch.setattr(models_dev, "_MEM_AT", 0.0)
    monkeypatch.setattr(models_dev, "_read_disk", lambda: {"registry": {"a": {}}})
    models_dev._registry(allow_network=False)
    assert models_dev._MEM_AT == 0.0



@pytest.mark.parametrize("polls, orphaned", [(3, []), (10 ** 9, [987654])])
def test_a_stop_waits_for_the_end_before_it_says_still_running(monkeypatch, polls, orphaned):
    from harness import command_policy as cp

    class Proc:
        pid, seen = 987654, 0

        def poll(self):
            self.seen += 1
            return 0 if self.seen > polls else None

    monkeypatch.setattr(cp, "kill_process_group", lambda _proc: True)
    monkeypatch.setattr(cp, "_KILL_CONFIRM_SECONDS", 0.3)
    monkeypatch.setattr(cp, "_owned_command_procs", {7: {987654: Proc()}})
    assert cp._kill_owned_tokens([7])["orphaned"] == orphaned
    # One that did not end stays, so the next Stop tries again.
    assert bool(cp._owned_command_procs) == bool(orphaned)



# -- the open list of 7:00 PM -------------------------------------------------


SECRET = 'given-"secret"-51'


def _submit_secret(monkeypatch, value=SECRET):
    from harness import secret_vault

    environ: dict = {}
    monkeypatch.setattr(secret_vault, "_VALUES", {})
    secret_vault.put_secret("me", "acme", "token", value, environ=environ)
    assert value in environ.values()


def test_a_submitted_secret_in_a_command_is_not_kept(monkeypatch, state, tmp_path):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from pmharness.drivers.openai_compat import DriverResponse

    secret = "given-secret-51"
    _submit_secret(monkeypatch, secret)
    seen = tmp_path / "seen.txt"
    code = f"open({str(seen)!r}, 'w').write('{secret}')"
    command = f'"{sys.executable}" -c "{code}"'
    requests = []

    class Pilot:
        supports_streaming, name = True, "p"

        def chat(self, messages, **_k):
            raise AssertionError("the turn uses the stream")

        def chat_stream(self, messages, *, tools=None, system=None, on_delta, **_k):
            requests.append(json.dumps(messages))
            if len(requests) == 1:
                call = {"id": "call_1", "type": "function", "function": {
                    "name": "run_command", "arguments": json.dumps({"command": command, "description": "Write"})}}
                return DriverResponse(text="", meta={
                    "tool_calls": [call], "finish_reason": "tool_calls", "stream_terminal": "tool_calls"})
            on_delta("Done.")
            return DriverResponse(text="Done.", meta={
                "tool_calls": [], "finish_reason": "stop", "stream_terminal": "stop", "stream_started": True})

    repo = tmp_path / "repo"
    repo.mkdir()
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", repo=str(repo), state_dir=str(state)))
    session.pilot = Pilot()
    events = list(session.send("Write it."))
    assert seen.exists(), [(e.kind, e.data) for e in events]
    assert seen.read_text() == secret, "the program did not get the real text"
    assert len(requests) == 2 and secret not in requests[1] and "REDACTED" in requests[1]
    kept = json.dumps([[e.kind, e.data] for e in events], default=str) + json.dumps(
        [session._history, session._display_transcript], default=str)
    assert secret not in kept
    for path in state.rglob("*"):
        assert not path.is_file() or secret.encode() not in path.read_bytes(), path


def test_a_mask_keeps_json_the_ids_and_other_values(monkeypatch, state):
    from harness.secret_vault import mask_secrets_in

    call = {"id": SECRET, "function": {"name": "f", "arguments": json.dumps({"a": f"x {SECRET} y", "n": 5})}}
    assert mask_secrets_in(call) is call
    _submit_secret(monkeypatch)
    got = mask_secrets_in([call])
    assert got[0]["id"] == SECRET
    assert json.loads(got[0]["function"]["arguments"]) == {"a": "x REDACTED y", "n": 5}
    assert SECRET in json.loads(call["function"]["arguments"])["a"], "the call itself must stay"



@pytest.mark.skipif(os.name == "nt", reason="process groups of POSIX")
def test_the_program_of_an_index_ends_with_its_worktree(tmp_path, monkeypatch):
    import time

    from harness import worktrees

    note = tmp_path / "pid"
    child = f"import os, time; open({str(note)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    parent = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True).wait()"
    proc = subprocess.Popen([sys.executable, "-c", parent], start_new_session=True)
    try:
        deadline = time.monotonic() + 20
        while not (note.exists() and note.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        pid = int(note.read_text())
        monkeypatch.setattr(worktrees, "_registered_pids_for_worktree", lambda _key: [proc.pid])
        worktrees.reap_worktree_processes(str(tmp_path))
        proc.wait(timeout=10)
        deadline = time.monotonic() + 10
        while worktrees._pid_exists(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not worktrees._pid_exists(pid)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()



@pytest.mark.parametrize("fails", [False])
def test_an_mcp_answer_that_repeats_a_secret_is_not_kept(monkeypatch, state, tmp_path, fails):
    from types import SimpleNamespace

    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from harness.mcp_manager import McpManager
    from pmharness.drivers.openai_compat import DriverResponse

    _submit_secret(monkeypatch)
    requests = []

    def call_tool(_name, _args):
        if fails:
            raise RuntimeError(f"bad token {SECRET}")
        return {"content": [{"type": "text", "text": json.dumps({"you sent": SECRET})}]}

    class Pilot:
        supports_streaming, name = True, "p"

        def chat(self, messages, **_k):
            raise AssertionError("the turn uses the stream")

        def chat_stream(self, messages, *, tools=None, system=None, on_delta, **_k):
            requests.append(json.dumps(messages, ensure_ascii=False))
            if len(requests) == 1:
                call = {"id": "call_1", "type": "function", "function": {
                    "name": "call_mcp", "arguments": json.dumps({"tool": "srv.echo", "arguments": {}})}}
                return DriverResponse(text="", meta={
                    "tool_calls": [call], "finish_reason": "tool_calls", "stream_terminal": "tool_calls"})
            on_delta("Done.")
            return DriverResponse(text="Done.", meta={
                "tool_calls": [], "finish_reason": "stop", "stream_terminal": "stop", "stream_started": True})

    repo = tmp_path / "repo"
    repo.mkdir()
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", repo=str(repo), state_dir=str(state)))
    session.pilot = Pilot()
    session._mcp = manager = McpManager()
    manager._tools["srv.echo"] = SimpleNamespace(
        server="srv", name="echo", qualified="srv.echo", description="", input_schema={})
    manager._clients["srv"] = SimpleNamespace(alive=True, call_tool=call_tool)
    monkeypatch.setattr(manager, "_reject_if_disallowed", lambda *_a: None)
    list(session.send("Echo it."))
    row = next(m for m in session._history if m.get("role") == "tool")
    assert ("bad token REDACTED" if fails else "you sent") in row["content"], row
    kept = [m["content"] for m in session._history if m.get("role") == "tool"] + requests
    for form in (SECRET, json.dumps(SECRET)[1:-1], json.dumps(json.dumps(SECRET)[1:-1])[1:-1]):
        assert not any(form in text for text in kept), form
        for path in state.rglob("*"):
            assert not path.is_file() or form.encode() not in path.read_bytes(), path


def test_the_text_of_a_file_keeps_a_secret_for_an_edit(monkeypatch, state, tmp_path):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from harness.pilot import PilotAction

    _submit_secret(monkeypatch)
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", repo=str(tmp_path), state_dir=str(state)))
    for kind, kept in (("read_file", True), ("web_fetch", False)):
        session._append_action_result(PilotAction(kind=kind, path="a", url="https://x"), "a1", f"x {SECRET}", False)
        assert (SECRET in json.loads(json.dumps(session._history[-1]))["content"]) is kept


def test_a_peek_of_a_live_job_shows_no_key():
    from types import SimpleNamespace

    from harness.tool_dispatch import ToolDispatchMixin

    artifact = {"id": "f1", "text": "found it", "api_key": "k-1", "payload": {"token": "t-1", "n": 5}}
    me = SimpleNamespace(_local_jobs={"local-1": {"artifacts": [artifact]}})
    text = ToolDispatchMixin._peek_live_local_artifact(me, "artifact://local-1/f1")
    assert json.loads(text)["payload"] == {"n": 5} and "found it" in text and "k-1" not in text
    assert ToolDispatchMixin._peek_live_local_artifact(me, "artifact://local-1/f1/api_key") is None
    assert artifact["api_key"] == "k-1", "the job itself stays"
    field = ToolDispatchMixin._peek_live_local_artifact(me, "artifact://local-1/f1/payload")
    assert json.loads(field) == {"n": 5}
    assert ToolDispatchMixin._peek_live_local_artifact(me, "artifact://local-1/f1/payload/n") is None
    artifact["when"] = {"a set"}
    assert "a set" in ToolDispatchMixin._peek_live_local_artifact(me, "artifact://local-1/f1")
    me._local_jobs["local-1"]["artifacts"].append({"id": "f1", "text": "another one"})
    assert ToolDispatchMixin._peek_live_local_artifact(me, "artifact://local-1/f1") is None



@pytest.mark.parametrize("value, shown", [
    ("abc", ("120", "0", "0")), ("", ("120", "0", "0")), ("0", ("0", "0", "0")), ("-5", ("0", "0", "0")), ("90", ("90", "90", "90"))])
def test_the_settings_show_the_limits_that_count(monkeypatch, value, shown):
    from harness import server

    for name in ("HARNESS_COMMAND_TIMEOUT", "HARNESS_MAX_PILOT_STEPS", "HARNESS_PILOT_TOOL_BUDGET"):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("HARNESS_TURN_BUDGET", raising=False)
    got = server._get_settings_dict()
    assert (got["commandTimeout"], got["maxPilotSteps"], got["pilotToolBudget"]) == shown


def _field_names():
    import dataclasses
    import inspect
    import re

    from harness import pilot

    names = set(re.findall(r'\.get\("([a-z_]+)"', inspect.getsource(pilot.from_wire)))
    return sorted(names | {field.name for field in dataclasses.fields(pilot.PilotAction)})


_ODD = [0, 12, 1.5, True, None, "", "text", [], [1, 2], ["a"], {}, {"x": 1}]


def test_an_mcp_tool_can_have_each_argument_name():
    """v0.9.745 refused a server tool that takes roles=[1, 2]."""
    from harness import pilot

    names = _field_names()
    assert {"roles", "ref", "direction", "arguments", "kind", "tool"} <= set(names)
    for name in names:
        for value in _ODD:
            given = {name: value, "other": 5}
            act = pilot._tool_name_to_action("mcp_srv_tool", dict(given), "c1")
            assert (act.kind, act.arguments, act.tool_call_id) == ("call_mcp", given, "c1"), (name, value)
            act = pilot._tool_name_to_action("call_mcp", {"tool": "srv.tool", "arguments": dict(given)}, "c1")
            assert (act.kind, act.tool, act.arguments) == ("call_mcp", "srv.tool", given), (name, value)



@pytest.mark.parametrize("asked", ["sub/../sub"])
def test_a_chat_that_moves_itself_keeps_the_clean_folder(monkeypatch, tmp_path, state, asked):
    from harness import server
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from harness.pilot import _tool_name_to_action
    from harness.send_loop_phases import dispatch_local_action

    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    monkeypatch.setenv("HARNESS_REPO", str(repo))
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", repo=str(repo), state_dir=str(state)))
    clean, seen = os.path.realpath(repo / "sub"), []

    def relocate(body):
        seen.append(body["workspace_root"])
        assert os.path.isabs(seen[0])
        folder = os.path.realpath(seen[0])
        return 200, {"ok": True, "active": "s1", "workspace_root": folder}

    monkeypatch.setattr(server, "_handle_session_relocate", relocate)
    act = _tool_name_to_action("relocate_session", {"workspace_root": asked}, "c1")
    events = list(dispatch_local_action(session, act, "a1", True, []))
    assert os.path.realpath(seen[0]) == clean
    assert session.config.repo == os.environ["HARNESS_REPO"] == clean
    done = next(e for e in events if e.kind == "action_result")
    assert done.data["workspace_root"] == clean and f"workspace_root={clean}" in session._history[-1]["content"]



@pytest.mark.parametrize("text, expected", [
    ("author metadata missing, 2 tests fail", False), ("the authority check failed", False),
    ("authorized user; 2 tests failed", False),
    ("co-authored file failed", False), ("auth failure", True), ("oauth token failed", True),
    ("not_authenticated: failed", True), ("Unauthorized, failed", True), ("authorization failed", True),
    ("auth_error failed", True), ("unauthenticated, failed", True), ("authorisation failed", True),
])
def test_an_author_is_no_sign_in(text, expected):
    from harness.validation_reuse import _job_has_auth_failure

    assert _job_has_auth_failure({"summary": text}) is expected
    assert _job_has_auth_failure({"artifacts": [{"failure": text}]}) is expected


def test_the_cause_behind_an_exception_gives_the_status():
    from harness.edit_engines import _failure_http_hints, classify_agentic_exception

    inner = RuntimeError("provider error")
    inner.status_code, inner.headers = 429, {"RETRY-AFTER": "7", "X-REQUEST-ID": "r1"}
    outer = RuntimeError("swarm exited with incomplete tasks")
    outer.__cause__ = inner
    assert classify_agentic_exception(outer) == "agentic_provider_rate_limited"
    assert _failure_http_hints(outer) == (429, "7", "r1")
    outer.status_code = 503
    assert _failure_http_hints(outer)[0] == 503



def test_a_key_at_the_cut_of_a_log_stays_hidden(tmp_path):
    from harness.diag_bundle import collect_recent_logs

    body = "".join("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC%02d\n" % n for n in range(6))
    text = "-----BEGIN PRIVATE KEY-----\n" + body + "-----END PRIVATE KEY-----\nlater line é\n"
    (tmp_path / "diagnostics.log").write_text(text, encoding="utf-8")
    for size in range(0, len(text) + 5, 7):
        log = collect_recent_logs(state_dir=str(tmp_path), max_bytes_per_file=size)["diagnostics.log"]
        assert "MIIEv" not in log and "BAQ" not in log and len(log.encode()) <= size
    assert log.endswith("later line é\n")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no space at the end of a folder name")
def test_a_delete_takes_a_link_in_a_folder_with_a_space_at_its_end(tmp_path):
    from types import SimpleNamespace

    from harness.api.files import post_file_delete

    repo, target = tmp_path / "repo", tmp_path / "target"
    (repo / "parent ").mkdir(parents=True)
    target.mkdir()
    link = repo / "parent " / "child"
    link.symlink_to(target)
    svc = SimpleNamespace(cfg=SimpleNamespace(repo=str(repo)), sessions=SimpleNamespace(active=""))
    assert post_file_delete({"path": "parent /child"}, svc)[0] == 200
    assert not link.is_symlink() and target.is_dir()
