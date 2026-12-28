"""Direct Codex cache token stamping and pilot meter integration."""
from __future__ import annotations

import json
from types import SimpleNamespace


from harness.api.cost_accounting import _cache_savings
from harness.send_loop_phases import meter_pilot_step
from pmharness.drivers.codex_responses import CodexResponsesDriver
from tests.test_input_receipts_integration import session  # noqa: F401


def test_plan_value_persists_at_each_calls_rates(session, tmp_path, monkeypatch):
    from harness.sessions import SessionStore
    from harness.api.cost_accounting import _session_cost
    store = SessionStore(str(tmp_path / "sessions.json"))
    sid = store.create()["id"]
    session.harness_session_id = sid
    session._session_store = store
    rate = [3.0]
    monkeypatch.setattr("pmharness.registry.resolve_price_with_source", lambda _: (rate[0], 15.0, "catalog"))
    monkeypatch.setattr("harness.server._session_cost", _session_cost)
    response = SimpleNamespace(tokens_in=10_000, tokens_out=200,
                               meta={"billing": "plan", "cache_read_tokens": 8_000,
                                     "provider_cost_usd": 0})
    meter_pilot_step(session, response, "hello")
    first_nominal = _session_cost(10_000, 200, 8_000, 3, 15)
    first_value = _cache_savings(8_000, 3)
    rate[0] = 6
    meter_pilot_step(session, response, "hello")
    row = SessionStore(store.path).list()[0]
    assert row["estimated_cost_usd"] == 0
    assert row["nominal_cost_usd"] == round(first_nominal + _session_cost(10_000, 200, 8_000, 6, 15), 6)
    assert row["cache_savings_usd"] == round(first_value + _cache_savings(8_000, 6), 6)
    assert row["plan_calls"] == 2


_ABSENT = "absent"



def test_continuation_aggregates_explicit_zero_cache_provenance(monkeypatch):
    """Continuation sums keep explicit zeros and omit never-reported fields."""
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "off")
    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5")
    monkeypatch.setattr(driver, "_key", lambda: "tok-test")
    monkeypatch.setenv("OPENAI_CODEX_TOKEN", "tok-test")

    calls = {"n": 0}

    def _sse_lines(usage: dict, text: str, *, incomplete: bool):
        item = {
            "type": "message",
            "id": "msg",
            "content": [{"type": "output_text", "text": text}],
        }
        terminal_type = (
            "response.incomplete" if incomplete else "response.completed"
        )
        terminal = {
            "type": terminal_type,
            "response": {
                "status": "incomplete" if incomplete else "completed",
                "incomplete_details": (
                    {"reason": "max_output_tokens"} if incomplete else None
                ),
                "usage": usage,
            },
        }
        if not incomplete:
            terminal["response"].pop("incomplete_details", None)
        done = {"type": "response.output_item.done", "item": item}
        return [
            f"data: {json.dumps(done)}\n".encode("utf-8"),
            f"data: {json.dumps(terminal)}\n".encode("utf-8"),
        ]

    class _Resp:
        def __init__(self, lines):
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            yield from self._lines

    def fake_urlopen(req, timeout=0):  # noqa: ARG001
        calls["n"] += 1
        if calls["n"] == 1:
            return _Resp(
                _sse_lines(
                    {
                        "input_tokens": 10,
                        "output_tokens": 1,
                        "input_tokens_details": {"cached_tokens": 0},
                        "cache_write_tokens": 0,
                    },
                    "part-",
                    incomplete=True,
                )
            )
        return _Resp(
            _sse_lines(
                {
                    "input_tokens": 12,
                    "output_tokens": 2,
                    "input_tokens_details": {"cached_tokens": 0},
                    "cache_write_tokens": 0,
                },
                "done",
                incomplete=False,
            )
        )

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    body = driver._build_body(
        [{"role": "user", "content": "hi"}],
        session_id="cache-zero-cont",
    )
    resp = driver._post_stream(body)
    assert resp.error is None
    assert calls["n"] == 2
    assert resp.meta["cache_read_tokens"] == 0
    assert resp.meta["cache_write_tokens"] == 0
    assert resp.text == "part-done"


def test_continuation_omits_cache_when_provider_never_reports(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_PROMPT_CACHE_BREAKPOINT", "off")
    driver = CodexResponsesDriver(name="openai-codex/test", model="gpt-5")
    monkeypatch.setattr(driver, "_key", lambda: "tok-test")
    monkeypatch.setenv("OPENAI_CODEX_TOKEN", "tok-test")

    calls = {"n": 0}

    def _sse_lines(usage: dict, text: str, *, incomplete: bool):
        item = {
            "type": "message",
            "id": "msg",
            "content": [{"type": "output_text", "text": text}],
        }
        terminal = {
            "type": (
                "response.incomplete" if incomplete else "response.completed"
            ),
            "response": {
                "status": "incomplete" if incomplete else "completed",
                "usage": usage,
            },
        }
        if incomplete:
            terminal["response"]["incomplete_details"] = {
                "reason": "max_output_tokens"
            }
        done = {"type": "response.output_item.done", "item": item}
        return [
            f"data: {json.dumps(done)}\n".encode("utf-8"),
            f"data: {json.dumps(terminal)}\n".encode("utf-8"),
        ]

    class _Resp:
        def __init__(self, lines):
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            yield from self._lines

    def fake_urlopen(req, timeout=0):  # noqa: ARG001
        calls["n"] += 1
        if calls["n"] == 1:
            return _Resp(
                _sse_lines(
                    {"input_tokens": 10, "output_tokens": 1},
                    "a",
                    incomplete=True,
                )
            )
        return _Resp(
            _sse_lines(
                {"input_tokens": 11, "output_tokens": 1},
                "b",
                incomplete=False,
            )
        )

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    body = driver._build_body(
        [{"role": "user", "content": "hi"}],
        session_id="cache-absent-cont",
    )
    resp = driver._post_stream(body)
    assert resp.error is None
    assert "cache_read_tokens" not in resp.meta
    assert "cache_write_tokens" not in resp.meta
    assert resp.meta["raw_usage"] == {"input_tokens": 11, "output_tokens": 1}
