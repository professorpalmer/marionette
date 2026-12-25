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


def test_the_diagnostics_log_hides_the_proxy_password():
    from harness import diag

    lines = []

    class Logger:
        warning = info = staticmethod(lambda form, *args: lines.append(form % args))

    old, diag._logger = diag._logger, Logger()
    try:
        diag.note("a.place", ValueError(f"proxy URL with no authority: {PROXY!r}"), msg="50% done")
        diag.note("a.place", msg=f"address {PROXY}")
    finally:
        diag._logger = old
    assert len(lines) == 2 and "50% done" in lines[0]
    assert "word" not in "".join(lines)


def test_a_wiki_error_hides_the_proxy_password(bad_proxy, state, monkeypatch):
    from harness import wiki

    def fail(*_args, **_kwargs):
        raise ValueError(f"proxy URL with no authority: {PROXY!r}")

    monkeypatch.setattr(wiki, "_wiki_safe_urlopen", fail)
    client = wiki.WikiClient(base_url="https://wiki.example.com")
    texts = [str(client.query("a question")), json.dumps(client.graph())]
    assert "word" not in "".join(texts), texts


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

    seen = {}

    def run(_cmd, **kwargs):
        seen.update(kwargs)
        text = f"function    token_word\n  {shown}:1\n  () -> secret_line\n"
        return subprocess.CompletedProcess([], 0, stdout=text)

    monkeypatch.setenv("HARNESS_TOKEN", "the-token")
    monkeypatch.setattr(lsp.subprocess, "run", run)
    ok, text = lsp._codegraph_references(
        "token_word", str(closed_repo / "secrets"), timeout_s=5, state_dir=str(state), repo=str(closed_repo))
    assert not ok and "secret_line" not in text
    assert "HARNESS_TOKEN" not in seen["env"]


# -- damaged files ------------------------------------------------------------


def test_a_damaged_spending_limit_keeps_a_copy(state):
    from harness import billing_envelope

    (state / "billing_envelope.json").write_text('{"cap_usd": 25,', encoding="utf-8")
    billing_envelope.sync_spent(1.0)
    copies = list(state.glob("billing_envelope.json.unreadable-*"))
    assert [c.read_text(encoding="utf-8") for c in copies] == ['{"cap_usd": 25,']


@pytest.mark.parametrize("active", [5, ["a"], {"a": 1}])
def test_a_session_file_with_an_odd_active_session_opens(state, active):
    from harness.sessions import SessionStore

    path = state / "harness_sessions.json"
    path.write_text(json.dumps({"sessions": None, "active": active}), encoding="utf-8")
    store = SessionStore(str(path))
    assert store.active is None and store.rows() == []


def test_a_journal_of_zero_bytes_is_put_aside(state):
    from harness.history_compaction_journal import recover_compaction_commit

    path = state / "history_compaction.sqlite"
    path.write_bytes(bytes(4096))
    assert recover_compaction_commit(str(state), "a-session") == "none"
    assert [p.read_bytes() for p in state.glob("history_compaction.sqlite.unreadable-*")] == [bytes(4096)]
    assert path.read_bytes().startswith(b"SQLite format 3")


# -- settings -----------------------------------------------------------------


@pytest.mark.parametrize("reach", ["a\0b", None, 5, "", "a=b", ["x"]])
def test_an_odd_provider_name_saves_no_key(reach):
    from types import SimpleNamespace

    from harness.api.settings import post_settings

    saved = []
    svc = SimpleNamespace(
        cfg=SimpleNamespace(reach="openrouter", driver="stub"), get_pilot=lambda: None,
        set_api_key=lambda *args: saved.append(args))
    status, body = post_settings({"reach": reach, "api_key": "x"}, svc)
    assert status == 400 and "reach" in body["error"] and not saved


# -- a moved session ----------------------------------------------------------


def _runner(folder):
    from types import SimpleNamespace

    return SimpleNamespace(
        config=SimpleNamespace(repo=folder), _checkpoint_store_for_repo=lambda: None)


def test_the_runner_of_a_moved_session_works_in_the_new_folder(tmp_path):
    from types import SimpleNamespace

    from harness.api.sessions import _move_runner

    faults = []
    svc = SimpleNamespace(diag=lambda *args: faults.append(args))
    runner = _runner("/old")
    _move_runner(runner, {"id": "a"}, "/new", svc)
    assert runner.config.repo == "/new"

    child = _runner("/worktree")
    _move_runner(child, {"id": "b", "nest": {"worktree": str(tmp_path)}}, "/new", svc)
    assert child.config.repo == "/worktree"
    assert faults == []


def test_a_session_that_is_still_in_build_moves_too():
    from types import SimpleNamespace

    from harness.api.sessions import _move_runner
    from harness.deferred_attach import DeferredPilotPlaceholder

    real = _runner("/old")
    placeholder = DeferredPilotPlaceholder(session_id="a", state_dir="", transcript=[])
    placeholder.mark_ready(real)
    _move_runner(placeholder, {"id": "a"}, "/new", SimpleNamespace(diag=lambda *a: pytest.fail(str(a))))
    assert real.config.repo == "/new"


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


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("name", ["chat", "chat_stream"])
@pytest.mark.parametrize("refused", [
    ("thinking", "reasoning_effort"), ("reasoning",), ("reasoning_effort",),
    ("reasoning", "thinking", "reasoning_effort")])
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


@pytest.mark.parametrize("name", ["complete", "chat", "chat_stream"])
@pytest.mark.parametrize("fault", [
    (401, "bad key"), (400, '{"error": {"message": "API key not valid. Please pass a valid API key."}}')])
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


def test_gemini_ends_when_each_key_is_refused(monkeypatch, state):
    from harness import credential_pool
    from pmharness.drivers.gemini import GeminiDriver

    for key in ("first-key", "second-key"):
        credential_pool.add_api_key("opencode-go", key, label=key)
    seen = _refusing(monkeypatch, lambda _body, _key: (401, "bad key"))
    reply = GeminiDriver("g", "gemini-3.5-flash", api_key_env="OPENCODE_GO_API_KEY", sleep=lambda _s: None).chat([{"role": "user", "content": "hi"}])
    assert reply.error == "HTTP 401: bad key" and len(seen) == 2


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


def test_a_swarm_of_the_first_second_counts(monkeypatch):
    from datetime import datetime, timezone

    import harness.server  # noqa: F401  (usage_meters loads through it)
    from harness.api import usage_meters

    monkeypatch.setattr(usage_meters, "_COST_EPOCH", datetime(2026, 1, 1, 12, 0, 0, 400000, timezone.utc))
    assert usage_meters._job_in_cost_window("2026-01-01T12:00:00+00:00")
    assert not usage_meters._job_in_cost_window("2026-01-01T12:00:00.300000+00:00")
    assert not usage_meters._job_in_cost_window("2026-01-01T11:59:59+00:00")


def test_a_worker_gets_the_new_key(monkeypatch, state):
    from harness import credential_pool, keys

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    credential_pool.add_api_key("anthropic", "old-key-1234567890")
    keys.set_api_key("anthropic", "new-key-1234567890")
    assert os.environ["ANTHROPIC_API_KEY"] == "new-key-1234567890"
    credential_pool._mirror_pool_token_to_env("anthropic")
    assert os.environ["ANTHROPIC_API_KEY"] == "new-key-1234567890"


def test_a_schedule_with_a_zone_of_spaces_has_its_next_times():
    from harness.api.schedules import _next_fire_previews
    from harness.schedule_core import Schedule

    row = {"id": "a", "name": "n", "objective": "o", "cron": "0 9 * * *", "timezone": "  ", "enabled": 1}
    schedule = Schedule.from_row(row)
    assert schedule.timezone == "" and len(_next_fire_previews(schedule)) == 3
    schedule.timezone = "  "
    assert _next_fire_previews(schedule) == []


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


@pytest.mark.parametrize("value", [5, None, ["a"], True])
def test_a_path_or_an_id_of_another_type_is_a_bad_request(state, value):
    from harness.api.hooks import HooksServices, post_hooks_add, post_hooks_remove, post_hooks_update
    from harness.api.workspace import post_workspace_open

    assert post_hooks_add({"event": value, "command": "true"})[0] == 400
    assert post_hooks_update({"id": value}, HooksServices(parse_bool=bool))[0] == 400
    assert post_workspace_open({"path": value}, None)[0] == 400
    assert post_hooks_remove({"id": value})[0] == 400


def test_a_forbidden_pattern_that_matches_no_file_is_refused():
    from harness.privacy_paths import normalize_pattern

    for bad in ("[b-a]x", "a/[z-a]"):
        with pytest.raises(ValueError):
            normalize_pattern(bad)
    for good in ("[a-b]x", "[(?!)]", "[]a]", "[!a]*.py", "a[.txt", "(?!)", "secrets/**"):
        assert normalize_pattern(good) == good


def test_a_wiki_address_keeps_its_text():
    from harness.wiki_config import parse_wiki_connection_string

    first = parse_wiki_connection_string("https://example.org/a;b/c;d/")["api_base"]
    assert first == parse_wiki_connection_string(first)["api_base"] == "https://example.org/a;b/c;d"


def test_one_damaged_worker_leaves_the_others_in_the_ledger():
    from harness.usage_ledger.swarm import swarm_events

    tasks = [{"tokens_in": "x", "model_id": "a/b"}, "damage", {"tokens_in": float("inf")},
             {"tokens_in": 7, "tokens_out": 2, "model_id": "a/b"}]
    rows = list(swarm_events("s", [("job", {"actual_cost": {"tasks": tasks}})]))
    assert [(row.input_uncached, row.output) for row in rows] == [(0, 0), (0, 0), (7, 2)]


@pytest.mark.parametrize("headers", [{"X": None}, 5, {"Bad Name:": "x"}, {"": "x"}, {"X": "caf\u20ac"}, {"X": "a\0b"}, {"X": "a\nb"}, ["X"], {"X": 5}])
def test_an_odd_mcp_header_is_not_saved(headers):
    from harness.mcp_manager import McpManager

    manager = McpManager.__new__(McpManager)
    manager._write_config = lambda _data: pytest.fail("it was saved")
    with pytest.raises(ValueError):
        manager.save_server("a", {"url": "https://example.com", "headers": headers})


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


def test_a_loop_time_that_is_too_large_is_a_bad_request():
    from harness.session_loop import SessionLoop, SessionLoopError

    for fields in ({"interval_seconds": 10 ** 400}, {"interval_seconds": 5, "until": 10 ** 400}):
        with pytest.raises(SessionLoopError):
            SessionLoop().start(mode="interval", prompt="go", **fields)


def test_a_worker_role_that_is_no_name_is_a_tool_error():
    from harness.pilot import PilotAction, PilotError

    with pytest.raises(PilotError, match="roles"):
        PilotAction(kind="run_swarm", goal="look", roles=["explore", 5]).validate()
    PilotAction(kind="run_swarm", goal="look", roles=["explore"]).validate()


def test_a_nul_in_a_workspace_path_is_another_workspace(tmp_path):
    from harness.paths import same_workspace_path

    assert not same_workspace_path(str(tmp_path) + "\0", str(tmp_path))


def test_a_damaged_time_in_the_model_list_is_an_old_time(state, monkeypatch):
    from harness import models_dev

    monkeypatch.setattr(models_dev, "_MEM", {})
    monkeypatch.setattr(models_dev, "_read_disk", lambda: {"fetched_at": "x", "registry": {"a": {}}})
    assert models_dev._registry(allow_network=False) == {"a": {}}


def test_a_body_with_too_many_levels_is_a_bad_request():
    import io
    from types import SimpleNamespace

    from harness.server import Handler

    body = b"[" * 100_000
    request = SimpleNamespace(headers={"Content-Length": str(len(body))}, rfile=io.BytesIO(body))
    with pytest.raises(json.JSONDecodeError):
        Handler._read_json(request)


def test_the_events_of_a_project_job_come_from_the_project(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness import cli_job_merge
    from harness.api import jobs
    from harness.state import DurableState

    own, project = DurableState(str(tmp_path / "own")), DurableState(str(tmp_path / "project"))
    job = project.store.create_job("look")
    monkeypatch.setattr(jobs, "_job_access_owned", lambda *_args: True)
    monkeypatch.setattr(cli_job_merge, "open_cli_durable_state", lambda _repo: project)
    monkeypatch.setattr(project, "events_since", lambda *_args, **_kw: {"events": ["seen"], "cursor": 1})
    svc = SimpleNamespace(cfg=SimpleNamespace(repo=str(tmp_path)),
                          get_session=lambda: SimpleNamespace(state=lambda: own))
    assert jobs.get_job_events({"job_id": [job.id]}, svc) == (200, {"events": ["seen"], "cursor": 1})


# -- finds of the release audit ----------------------------------------------


@pytest.mark.parametrize("module", ["cost", "cost_accounting", "usage_meters", "swarm_cost", "routing_savings"])
def test_each_cost_module_loads_alone(module, tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "HARNESS_STATE_DIR": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", f"import harness.api.{module}"],
                          env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("text", ["localhost:8000/wiki?t=secret", "http:///x?t=secret", "http://[x?t=secret"])
def test_a_wiki_address_without_a_host_does_not_keep_the_token(text):
    from harness.wiki_config import parse_wiki_connection_string

    assert "secret" not in parse_wiki_connection_string(text)["api_base"]


def test_a_failed_codegraph_query_does_not_name_a_closed_file(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness import lsp_code_intelligence as lsp

    (tmp_path / "secret.py").write_text("KEY = 1\n", encoding="utf-8")
    (tmp_path / "open.py").write_text("def other(): pass\n", encoding="utf-8")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "privacy.json").write_text(
        json.dumps({"forbidden_patterns": ["secret.py"]}), encoding="utf-8")
    out = "constant    KEY\n  secret.py:1\n  KEY = 1\n\nfunction    other\n  open.py:2\n"
    monkeypatch.setattr(lsp.subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=out, returncode=3))
    ok, text = lsp._codegraph_references(
        "KEY", str(tmp_path), timeout_s=5, state_dir=str(tmp_path / "state"), repo=str(tmp_path))
    assert not ok and "KEY" not in text and "open.py" in text


def test_a_refused_field_of_another_name_leaves_reasoning_on():
    from pmharness.drivers.openai_compat import OpenAICompatDriver

    driver = OpenAICompatDriver(name="x", model="m", base_url="https://example.com/v1", api_key_env="X")
    driver.enable_reasoning = True
    body = {"reasoning": {"effort": "high"}, "temperature": 0}

    def refused(param):
        return driver._rejected_optional_field(400, json.dumps({"error": {
            "param": param, "message": "unsupported with reasoning models"}}), body)

    assert refused("temperature") is None
    assert refused("reasoning.effort") == refused(None) == "reasoning"


def test_a_plain_reply_that_ends_with_stop_keeps_its_whole_calls(monkeypatch):
    from pmharness.drivers import openai_compat as oc

    def terminal(arguments):
        call = {"id": "1", "type": "function", "function": {"name": "look", "arguments": arguments}}
        reply = json.dumps({"choices": [{"finish_reason": "stop", "message": {
            "content": None, "tool_calls": [call]}}]}).encode()

        class Reply(io.BytesIO):
            headers, status = {}, 200

        monkeypatch.setattr(oc.http_pool, "urlopen", lambda *_a, **_k: Reply(reply))
        monkeypatch.setenv("X", "key")
        driver = oc.OpenAICompatDriver(name="x", model="m", base_url="https://example.com/v1", api_key_env="X")
        return driver.chat([{"role": "user", "content": "go"}])

    whole = terminal('{"a": 1}')
    assert whole.error is None and len(whole.meta["tool_calls"]) == 1
    cut = terminal('{"a": ')
    assert cut.error and not cut.meta["tool_calls"]


def test_a_saved_loop_with_no_possible_time_does_not_run():
    from harness.session_loop import SessionLoop

    for seconds in (-5, 0, float("nan"), float("inf")):
        loop = SessionLoop.from_dict({"enabled": True, "mode": "interval", "prompt": "go", "interval_seconds": seconds})
        assert loop.interval_seconds is None and not loop.due(idle=True, now=1e12)


def test_only_a_true_confirm_starts_a_local_mcp_program():
    from types import SimpleNamespace

    from harness.api.mcp import post_mcp_add

    svc = SimpleNamespace(mcp=SimpleNamespace(save_server=lambda *_a: pytest.fail("it was saved")))
    code, reply = post_mcp_add({"name": "x", "command": "echo", "confirm": "false"}, svc)
    assert code == 200 and not reply["ok"]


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


@pytest.mark.parametrize("content", [[{"type": "text", "text": "a"}, {"type": "text", "text": "b"}], "ab"])
def test_a_reply_in_parts_gives_its_text(monkeypatch, content):
    from pmharness.drivers import openai_compat as oc

    reply = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": content}}]}).encode()

    class Reply(io.BytesIO):
        headers, status = {}, 200

    monkeypatch.setattr(oc.http_pool, "urlopen", lambda *_a, **_k: Reply(reply))
    monkeypatch.setenv("X", "key")
    driver = oc.OpenAICompatDriver(name="x", model="m", base_url="https://example.com/v1", api_key_env="X")
    for got in (driver.chat([{"role": "user", "content": "go"}]), driver.complete("go")):
        assert (got.text, got.error) == ("ab", None)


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


def test_a_tool_argument_of_another_type_gives_an_answer(tmp_path):
    from types import SimpleNamespace

    from harness.pilot import PilotAction
    from harness.tool_dispatch import ToolDispatchMixin

    me = SimpleNamespace(config=SimpleNamespace(repo=str(tmp_path)), state_dir=str(tmp_path))
    act = PilotAction(kind="lsp", arguments={"mode": "References", "symbol": ["x", None]})
    assert len(ToolDispatchMixin._do_lsp(me, act)) == 3
    act = PilotAction(kind="lsp", arguments={"mode": "References"})
    assert ToolDispatchMixin._do_lsp(me, act)[1] == "invalid_arguments"
    act = PilotAction(kind="search_codegraph", query="x", arguments={"kind": ["search"]})
    assert len(ToolDispatchMixin._do_search_codegraph(me, act)) == 3


def test_a_session_with_workers_keeps_its_start():
    from harness.usage_ledger.summary import summarize
    from harness.usage_ledger.swarm import swarm_events

    worker = list(swarm_events("s", [("job", {"actual_cost": {"tasks": [{"tokens_in": 7}]}})]))
    assert summarize(worker)["since"] is None
    import dataclasses

    assert summarize([*worker, dataclasses.replace(worker[0], recorded_at=50.0)])["since"] == 50.0


def test_gemini_takes_the_key_of_the_google_pool(monkeypatch, state):
    from harness import credential_pool
    from pmharness.drivers.gemini import GeminiDriver

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    entry = credential_pool.add_api_key("google", "pool-key-1234567890")
    assert GeminiDriver("g", "gemini-3.5-flash", api_key_env="GEMINI_API_KEY")._key() == "pool-key-1234567890"
    os.environ["GEMINI_API_KEY"] = "pool-key-1234567890"
    credential_pool.remove_entry("google", entry.id)
    assert "GEMINI_API_KEY" not in os.environ


def test_a_cut_gemini_answer_says_so(monkeypatch):
    from pmharness.drivers.gemini import GeminiDriver

    reply = {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": None}, {"text": "par"}]}}]}
    monkeypatch.setenv("G", "k")
    driver = GeminiDriver("g", "gemini-3.5-flash", api_key_env="G")
    monkeypatch.setattr(driver, "_open", lambda *_a: io.BytesIO(json.dumps(reply).encode()))
    got = driver.complete("go")
    assert (got.text, got.meta["finish_reason"]) == ("par", "MAX_TOKENS")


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


def test_a_damaged_trust_file_gives_no_other_hook_trust(tmp_path, monkeypatch):
    from harness import hooks as hk
    from harness.workspace_hook_trust import evaluate_hook_trust, stale_hooks

    path = tmp_path / "hooks.json"
    monkeypatch.setattr(hk, "_HOOKS_JSON", str(path))
    event = hk.ALLOWED_EVENTS[0]
    rows = [{"id": name, "event": event, "command": ["true"], "enabled": True} for name in ("a", "b")]
    hk.save_hooks(rows)
    double = [{**rows[0], "command": ["other"]}, rows[0]]
    assert list(stale_hooks(str(path), double)) == ["a"]
    (tmp_path / "hook_trust.json").write_text("{", encoding="utf-8")
    hk.save_hooks(rows, only="a")
    assert [evaluate_hook_trust(row, hooks_json=str(path)) for row in rows] == ["trusted", "stale_digest"]


def test_an_env_copy_with_a_line_end_is_the_same_key(monkeypatch):
    from harness import credential_pool

    monkeypatch.setenv("GROQ_API_KEY", "key-1234567890\n")
    assert credential_pool._env_names_with("groq", "key-1234567890") == ["GROQ_API_KEY"]


def test_a_failed_fetch_keeps_the_old_model_list(monkeypatch):
    from harness import models_dev

    monkeypatch.setattr(models_dev, "_MEM", {"a": {}})
    monkeypatch.setattr(models_dev, "_MEM_AT", 0.0)
    monkeypatch.setattr(models_dev, "_read_disk", dict)
    monkeypatch.setattr(models_dev.urllib.request, "urlopen", lambda *_a, **_k: 1 / 0)
    assert models_dev._registry(allow_network=True) == {"a": {}}


@pytest.mark.parametrize("value", [[".env"], {"a": 1}, 5, None])
def test_a_forbidden_pattern_that_is_no_text_is_refused(value):
    from harness.privacy_paths import normalize_pattern

    with pytest.raises(ValueError):
        normalize_pattern(value)


def test_an_empty_wiki_link_makes_no_edge():
    from harness.wiki import parse_graph_from_response

    assert parse_graph_from_response([{"slug": "a", "content": "[[ ]] [[!!]]", "links": [""]},
                                      {"slug": "harness-session"}])["edges"] == []


@pytest.mark.parametrize("finish", ["stop", None, "length", "content_filter", "error", "other"])
def test_a_simple_question_gives_no_thought_and_names_a_cut(monkeypatch, finish):
    from pmharness.drivers import openai_compat as oc

    content = [{"type": "thinking", "text": "secret"}, {"type": "text", "text": "<think>plan</think>answer"}]
    reply = json.dumps({"choices": [{"finish_reason": finish, "message": {"content": content}}]}).encode()
    calls = []

    class Reply(io.BytesIO):
        headers, status = {}, 200

    monkeypatch.setattr(oc.http_pool, "urlopen", lambda *_a, **_k: calls.append(1) or Reply(reply))
    monkeypatch.setenv("X", "key")
    got = oc.OpenAICompatDriver(
        name="x", model="m", base_url="https://example.com/v1", api_key_env="X").complete("go")
    assert got.text == "answer" and len(calls) == 1
    assert finish in got.error if finish not in ("stop", None) else got.error is None


def test_an_mcp_server_with_no_address_keeps_the_old_one():
    from types import SimpleNamespace

    from harness.api.mcp import post_mcp_add

    svc = SimpleNamespace(mcp=SimpleNamespace(save_server=lambda *_a: pytest.fail("it was saved")))
    for body in ({"name": "x"}, {"name": "x", "url": " "}, {"name": "x", "command": " ", "confirm": True}, {"url": "https://example.com"}, {"name": 5, "url": "https://example.com"}):
        assert not post_mcp_add(body, svc)[1]["ok"]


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


def test_more_stuck_commands_do_not_make_a_stop_longer(monkeypatch):
    import time
    from types import SimpleNamespace

    from harness import command_policy as cp

    procs = {987000 + n: SimpleNamespace(poll=lambda: None) for n in range(20)}
    monkeypatch.setattr(cp, "kill_process_group", lambda _proc: True)
    monkeypatch.setattr(cp, "_KILL_CONFIRM_SECONDS", 0.3)
    monkeypatch.setattr(cp, "_owned_command_procs", {7: dict(procs)})
    began = time.monotonic()
    assert cp._kill_owned_tokens([7])["orphaned"] == list(procs)
    assert time.monotonic() - began < 3


def test_an_answer_with_no_content_is_an_empty_answer(monkeypatch):
    from pmharness.drivers import openai_compat as oc

    class Reply(io.BytesIO):
        headers, status = {}, 200

    reply = json.dumps({"choices": [{"finish_reason": "stop", "message": {"role": "assistant"}}]}).encode()
    monkeypatch.setattr(oc.http_pool, "urlopen", lambda *_a, **_k: Reply(reply))
    monkeypatch.setenv("X", "key")
    got = oc.OpenAICompatDriver(
        name="x", model="m", base_url="https://example.com/v1", api_key_env="X").complete("go")
    assert (got.text, got.error) == ("", None)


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


def test_a_peek_with_an_endless_size_gives_an_answer(tmp_path):
    from types import SimpleNamespace

    from harness.pilot import PilotAction
    from harness.tool_dispatch import ToolDispatchMixin

    me = SimpleNamespace(_peek_live_local_artifact=lambda _uri: "text")
    act = PilotAction(kind="peek_artifact", arguments={"uri": "artifact://a/b", "max_bytes": float("inf")})
    assert ToolDispatchMixin._do_peek_artifact(me, act)[0] is True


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


def test_the_key_text_names_the_live_model():
    from types import SimpleNamespace

    from harness.api.settings import get_config
    from tests.test_api_settings_peel import _svc

    svc = _svc()[0]
    svc.get_session().preflight = lambda: "the old model needs a key"
    assert get_config(svc)[1]["preflight"] == "the old model needs a key"
    svc.pilot_preflight = lambda: None
    assert get_config(svc)[1]["preflight"] is None


@pytest.mark.parametrize("size", [256, 1000, 5000])
def test_a_peek_keeps_its_size_in_bytes(size):
    from types import SimpleNamespace

    from harness.pilot import PilotAction
    from harness.tool_dispatch import ToolDispatchMixin

    me = SimpleNamespace(_peek_live_local_artifact=lambda _uri: "A" + "\u8a8d" * 9000 + "Z")
    act = PilotAction(kind="peek_artifact", arguments={"uri": "artifact://a/b", "max_bytes": size})
    body = ToolDispatchMixin._do_peek_artifact(me, act)[2].split("\n", 1)[1]
    assert body[0] == "A" and body[-1] == "Z" and len(body.encode()) <= size


def test_a_wish_after_praise_is_a_correction():
    from types import SimpleNamespace

    from harness.send_loop import SendLoopMixin

    me = SimpleNamespace(_total_tool_calls=1)
    for wish in ("no errors, changes to the title please", "no bugs and fixes for b.py next"):
        assert SendLoopMixin._is_correction(me, wish), wish
    for praise in ("no errors, bugs, changes needed", "no errors, bugs", "No errors, bugs and failures. Thanks"):
        assert not SendLoopMixin._is_correction(me, praise), praise


@pytest.mark.skipif(os.name == "nt", reason="process groups of POSIX")
def test_the_cleanup_of_a_worktree_never_signals_its_own_group(monkeypatch):
    from harness import worktrees

    sent = []
    leader = 987654
    monkeypatch.setattr(worktrees, "_registered_pids_for_worktree", lambda _key: [leader])
    monkeypatch.setattr(worktrees, "_leads_group", lambda _pid: True)
    monkeypatch.setattr(worktrees.os, "getpgrp", lambda: leader)
    monkeypatch.setattr(worktrees.os, "killpg", lambda *args: sent.append(args))
    monkeypatch.setattr(worktrees.os, "kill", lambda *_args: None)
    worktrees.reap_worktree_processes("/worktree")
    assert sent == []


def test_a_saved_loop_that_cannot_start_is_off():
    from harness.session_loop import SessionLoop

    good = {"enabled": True, "prompt": " go ", "mode": "interval", "interval_seconds": 5}
    assert SessionLoop.from_dict(good).enabled and SessionLoop.from_dict(good).prompt == "go"
    for change in ({"mode": "x"}, {"mode": None}, {"interval_seconds": None}, {"interval_seconds": "1_0"}):
        assert not SessionLoop.from_dict({**good, **change}).enabled, change


@pytest.mark.parametrize("fails", [False, True])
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


def test_an_mcp_server_is_saved_with_no_space_at_its_ends():
    from types import SimpleNamespace

    from harness.api.mcp import post_mcp_add

    saved = {}
    svc = SimpleNamespace(tools_changed=lambda: None, mcp=SimpleNamespace(
        save_server=lambda name, server: saved.update({name: server}), start_server=lambda _name: []))
    post_mcp_add({"name": "x", "command": " npx ", "url": " ", "confirm": True}, svc)
    assert saved == {"x": {"command": "npx"}}


@pytest.mark.parametrize("value, shown", [("abc", "unlimited"), ("-5", "unlimited"), ("OFF", "unlimited"), ("", "unlimited"), ("900", "900")])
def test_the_settings_show_the_reply_limit_that_counts(monkeypatch, value, shown):
    from harness import server

    monkeypatch.setenv("HARNESS_MAX_TOKENS", value)
    assert server._get_settings_dict()["maxOutputTokens"] == shown


@pytest.mark.parametrize("value, shown", [
    ("abc", ("120", "40", "25")), ("", ("120", "40", "25")), ("0", ("0", "0", "0")), ("-5", ("0", "0", "0")), ("90", ("90", "90", "90"))])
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


def test_no_odd_argument_breaks_the_reader_of_an_action():
    from harness import pilot

    for kind in pilot.VALID_ACTION_KINDS:
        for name in _field_names():
            for value in _ODD:
                try:
                    pilot._tool_name_to_action(kind, {"path": "a", name: value}, "c1")
                except pilot.PilotError:
                    pass  # A clear refusal, which the model can read.
    assert pilot._tool_name_to_action("browser_click", {"ref": 12}).ref == "12"
    assert pilot._tool_name_to_action("browser_type", {"ref": "e1", "text": 0}).text == "0"


@pytest.mark.parametrize("asked", ["sub", "./sub/", "sub/../sub"])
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


@pytest.mark.parametrize("text, named", [
    ("HTTP 429: slow down", True), ("status=429", True), ("(429)", True), ("error_http_429", True),
    ("HTTP429", True), ("got 429.", True), ("429", True), ("code:429,retry", True),
    ("edit task produced no diff (job_4a9429c1 worker w1)", False), ("job 1429", False),
    ("took 0.429 s", False), ("1,429 tokens", False), ("429.5 ms", False), ("4290", False), ("", False),
])
def test_a_status_number_inside_an_id_is_no_status(text, named):
    from harness import edit_engines, terminal_cause

    assert terminal_cause.names_http_status(text, 429) is named
    code = edit_engines.classify_agentic_exception(RuntimeError(text))
    assert (code == edit_engines.AGENTIC_PROVIDER_RATE_LIMITED) is named
    assert (edit_engines._failure_http_hints(RuntimeError(text))[0] == 429) is named
    if "http " not in text.lower():
        assert terminal_cause._looks_like_transport_error(text) is named


@pytest.mark.parametrize("name, given, expected", [
    ("browser_click", {"ref": 5}, ("5",)),
    ("browser_click", {"ref": "@e5"}, ("@e5",)),
    ("browser_type", {"ref": 5, "text": 0}, ("5", "0")),
    ("browser_type", {"ref": "e5", "value": "  two  "}, ("e5", "  two  ")),
    ("browser_scroll", {"direction": 1.5}, ("1.5",)),
    ("browser_scroll", {}, ("down",)),
    ("browser_navigate", {"url": 7}, ("7",)),
    ("browser_tab_activate", {"tab_id": 3}, ("3",)),
])
def test_the_browser_gets_each_value_as_text(monkeypatch, tmp_path, state, name, given, expected):
    from harness import browser
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from harness.pilot import _tool_name_to_action
    from harness.send_loop_phases import dispatch_local_action

    seen = []
    monkeypatch.setattr(browser, name, lambda *args, session_id="": seen.append(args) or "ok")
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", repo=str(tmp_path), state_dir=str(state)))
    list(dispatch_local_action(session, _tool_name_to_action(name, given, "c1"), "a1", True, []))
    assert seen == [expected]
    assert "ok" in session._history[-1]["content"]


@pytest.mark.parametrize("new_install", [True, False])
@pytest.mark.parametrize("in_the_app", [True, False])
def test_the_doctor_bundle_has_the_sessions_and_each_log(monkeypatch, tmp_path, new_install, in_the_app):
    from harness import diag_bundle

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    root = tmp_path / ".pmharness"
    folder = root / "state" if new_install else root
    folder.mkdir(parents=True)
    monkeypatch.setenv("HARNESS_STATE_DIR", str(folder)) if in_the_app else monkeypatch.delenv("HARNESS_STATE_DIR", raising=False)
    (folder / "harness_sessions.json").write_text(
        json.dumps({"active": "s1", "sessions": [{"id": "s1", "title": "My chat", "created": 1.0}]}))
    (root / "electron.log").write_text("from the window")
    (folder / "codegraph-index.log").write_text("from the index")
    (folder / "diagnostics.log").write_text("from the backend")
    if new_install:
        (root / "diagnostics.log").write_text("old one")
    assert [row["id"] for row in diag_bundle.collect_session_rows()] == ["s1"]
    assert diag_bundle.collect_recent_logs() == {
        "electron.log": "from the window", "codegraph-index.log": "from the index", "diagnostics.log": "from the backend"}


@pytest.mark.parametrize("failure, expected", [
    ("http_status:429", "agentic_provider_rate_limited"), ("timeout", "agentic_timeout"),
    ("http_status:500", "agentic_orchestrator_failed"), ("", "agentic_orchestrator_failed"),
])
def test_the_failure_of_the_worker_names_the_cause(failure, expected):
    from harness.edit_engines import classify_agentic_exception

    stopped = RuntimeError("swarm exited with incomplete tasks")
    assert classify_agentic_exception(stopped, {"worker_failure": failure}) == expected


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


@pytest.mark.parametrize("text, expected", [
    ("invalid preset value in classless config", False), ("", False), ("unknown model", False),
    ("ECONNRESET", True), ("ECONNREFUSED", True), ("Connection reset by peer", True), ("stream was reset", True), ("ReadTimeout", True),
    ("[SSL: WRONG_VERSION_NUMBER]", True), ("OpenSSL error", True), ("SSLError", True), ("HTTP 404 not found", True),
])
def test_a_preset_is_no_reset(text, expected):
    from harness.terminal_cause import _looks_like_transport_error

    assert _looks_like_transport_error(text) is expected


@pytest.mark.parametrize("text, expected", [
    ("HTTP 429 no retry-after header present", ""), ("HTTP 429, Retry-After: 30.", "30"),
    ("{'retry-after': '1.5'}", "1.5"), ("retry-after=20s", "20s"), ("HTTP 429", ""),
])
def test_only_a_number_is_a_wait(text, expected):
    from harness.edit_engines import _failure_http_hints

    assert _failure_http_hints(RuntimeError(text))[1] == expected


def test_a_key_at_the_cut_of_a_log_stays_hidden(tmp_path):
    from harness.diag_bundle import collect_recent_logs

    body = "".join("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC%02d\n" % n for n in range(6))
    text = "-----BEGIN PRIVATE KEY-----\n" + body + "-----END PRIVATE KEY-----\nlater line é\n"
    (tmp_path / "diagnostics.log").write_text(text, encoding="utf-8")
    for size in range(0, len(text) + 5, 7):
        log = collect_recent_logs(state_dir=str(tmp_path), max_bytes_per_file=size)["diagnostics.log"]
        assert "MIIEv" not in log and "BAQ" not in log and len(log.encode()) <= size
    assert log.endswith("later line é\n")
