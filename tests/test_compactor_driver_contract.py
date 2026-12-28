"""Real driver transports under abandoned summarizer/live request overlap."""
import copy
import io
import json
import threading
import time
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from pmharness.drivers.compaction import compaction_driver
from pmharness.drivers.openai_compat import OpenAICompatDriver
from pmharness.drivers.anthropic import AnthropicDriver
from pmharness.drivers.codex_responses import CodexResponsesDriver
from pmharness.drivers.gemini import GeminiDriver
from pmharness.drivers.base import DriverResponse


def fat_session(tmp_path, monkeypatch, driver):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    monkeypatch.setenv("HARNESS_COMPACTION_RESIDUAL", "summary")
    monkeypatch.setenv("HARNESS_COMPACTION_MODEL", "summary-model")
    session = ConversationalSession(HarnessConfig(
        driver="stub-oracle-v2", state_dir=str(tmp_path), max_context_tokens=4000,
    ))
    session.pilot = driver
    session._history = [{"role": "system", "content": "system"}] + [
        {"role": "user", "content": f"message {i} " + "x" * 500} for i in range(30)
    ]
    return session


def timeout_threads(monkeypatch, entered):
    """Each join times out at once and moves a fake clock by its timeout.

    The summarizer wait has a monotonic deadline. A join that returned with
    no time passed made that loop spin for the real deadline.
    """
    real = threading.Thread
    workers = []
    clock = SimpleNamespace(now=time.monotonic())

    class TimeoutThread(real):
        def join(self, timeout=None):
            if self not in workers:
                workers.append(self)
            assert entered.wait(5)
            clock.now += timeout or 0

    class FakeTime:
        def monotonic(self):
            return clock.now

        def __getattr__(self, name):
            return getattr(time, name)

    monkeypatch.setattr("harness.compaction_mixin.threading", SimpleNamespace(Thread=TimeoutThread))
    monkeypatch.setattr("harness.compaction_mixin.time", FakeTime())
    return workers, real


def make_http(kind):
    args = dict(name="live", model="live-model", base_url="https://example.invalid/v1",
                api_key_env="UNUSED_TEST_KEY", max_tokens=987, timeout=13)
    if kind == "openai":
        return OpenAICompatDriver(**args, extra_headers={"X-Test": "preserved"},
                                  extra_body={"metadata": {"purpose": "original"}})
    if kind == "anthropic":
        return AnthropicDriver(**args, version="2023-06-01", enable_prompt_cache=False)
    if kind == "codex":
        return CodexResponsesDriver(**args, chatgpt_backend=False)
    return GeminiDriver(**args)


def response_bytes(kind, text):
    if kind == "openai":
        raw = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
    elif kind == "anthropic":
        raw = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
    elif kind == "gemini":
        raw = {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]}
    else:
        raw = {"type": "response.completed", "response": {"status": "completed",
               "output": [{"type": "message", "role": "assistant", "content": [
                   {"type": "output_text", "text": text}]}]}}
        delta = {"type": "response.output_text.delta", "delta": text}
        return ("data: " + json.dumps(delta) + "\n\ndata: " + json.dumps(raw) + "\n\n").encode()
    return json.dumps(raw).encode()


@pytest.mark.parametrize("kind,late_error", [("openai", False), ("openai", True), ("codex", False)])
def test_http_timeout_overlap(tmp_path, monkeypatch, kind, late_error):
    driver = make_http(kind)
    monkeypatch.setattr(type(driver), "_key", lambda self: "local-test-token")
    entered, finish = threading.Event(), threading.Event()
    seen, observed = [], []
    driver._request_body_observer = observed.append

    def transport(request, timeout):
        body = json.loads(request.data)
        model = body.get("model") or request.full_url.split("/models/")[1].split(":")[0]
        seen.append((model, body, dict(request.header_items()), timeout))
        if model == "summary-model":
            entered.set()
            finish.wait()  # Released by the test's finally, not a transport deadline.
            if late_error:
                raise ValueError("late local transport failure")
        return io.BytesIO(response_bytes(kind, model))

    monkeypatch.setattr("urllib.request.urlopen", transport)
    session = fat_session(tmp_path, monkeypatch, driver)
    workers, real = timeout_threads(monkeypatch, entered)
    try:
        events = list(session._maybe_compact_history(force=True))
        assert events[-1].data["mode"] == "extractive"
        session._busy_gen += 1
        session._history.append({"role": "user", "content": "new owner"})
        after = copy.deepcopy(session._history)
        driver.model = "new-model"
        result = driver.chat([{"role": "user", "content": "new owner"}], system="new system")
        assert result.error is None
        assert result.text == "new-model"
    finally:
        finish.set()
        for worker in workers:
            real.join(worker, 5)
            assert not worker.is_alive()
    assert driver.model == "new-model"
    assert session._history == after
    assert [item[0] for item in seen] == ["summary-model", "new-model"]
    assert all(item[3] == 13 for item in seen)
    if kind != "gemini":
        assert len(observed) == 1
        assert json.loads(observed[0])["model"] == "new-model"
    if kind == "openai":
        assert seen[0][1]["metadata"] == {"purpose": "original"}
        assert seen[0][2]["X-test"] == "preserved"
    if kind == "codex":
        assert seen[0][1]["max_output_tokens"] == 987
        assert "client_metadata" not in seen[0][1]



def test_moa_children_and_cassette_record_are_separate(tmp_path, monkeypatch):
    from pmharness.drivers.moa import MoADriver
    from pmharness.drivers.cassette import CassetteDriver
    moa = MoADriver("moa", ["a", "b"], "c", builder=lambda *a, **k: make_http("openai"))
    cassette = CassetteDriver(moa, mode="record", cassette_dir=str(tmp_path))
    with ExitStack() as resources:
        local = compaction_driver(cassette, "", resources)
        assert local._inner is not moa
        for a, b in zip(local._inner.proposer_drivers, moa.proposer_drivers):
            assert a is not b
            assert a.extra_body is not b.extra_body
        assert local._inner.aggregator_driver is not moa.aggregator_driver
        assert local._data is not cassette._data
        local._record("summary", "chat", {}, DriverResponse(text="summary"))
        cassette._record("live", "chat", {}, DriverResponse(text="live"))
        assert [i["request_hash"] for i in json.loads(open(cassette._path).read())["interactions"]] == ["summary", "live"]
        with pytest.raises(ValueError, match="no single model"):
            compaction_driver(moa, "summary-model", resources)



def test_cassette_override_records_and_replays_actual_model(tmp_path, monkeypatch):
    from pmharness.drivers.cassette import CassetteDriver
    pilot = make_http("openai")
    monkeypatch.setattr(OpenAICompatDriver, "_key", lambda self: "local-test-token")
    captured = []
    def transport(request, timeout):
        captured.append(json.loads(request.data)["model"])
        return io.BytesIO(response_bytes("openai", "recorded summary"))
    monkeypatch.setattr("urllib.request.urlopen", transport)
    recorder = CassetteDriver(pilot, mode="record", cassette_dir=str(tmp_path))
    messages = [{"role": "user", "content": "summarize"}]
    with ExitStack() as resources:
        local = compaction_driver(recorder, "summary-model", resources)
        assert local.chat(messages).text == "recorded summary"
    replay = CassetteDriver(pilot, mode="replay", cassette_dir=str(tmp_path))
    with ExitStack() as resources:
        local = compaction_driver(replay, "summary-model", resources)
        assert local.chat(messages).text == "recorded summary"
    assert captured == ["summary-model"]
    assert recorder.model == "live-model"
