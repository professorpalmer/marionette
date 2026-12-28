"""Provider errors must read as clear, actionable guidance -- not raw JSON.

Real report: selecting a model not on the user's key (e.g. Fable 5 on an
enterprise key that doesn't include it) produced a cryptic 400/404 that read as
"something broke." The pilot now names the real cause and the fix.

Hermetic: exercises the humanizer directly, no model/network.
"""
import tempfile

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _s():
    return ConversationalSession(HarnessConfig(state_dir=tempfile.mkdtemp()))


def test_model_not_available_is_explained():
    s = _s()
    s.config.driver = "claude-fable-5"
    out = s._humanize_pilot_error('HTTP 404: {"error":{"message":"model claude-fable-5 not found"}}')
    assert "isn't available on your current" in out
    assert "claude-fable-5" in out
    assert "Switch to a model" in out


def test_auth_error_is_explained():
    s = _s()
    out = s._humanize_pilot_error(
        "HTTP 401: invalid_api_key sk-or-v1-shouldneverappear0123456789"
    )
    assert "authentication failed" in out.lower()
    assert "Settings" in out
    assert "sk-or-v1-shouldneverappear0123456789" not in out
    assert "provider said" not in out.lower()



def test_opencode_go_region_error_explains_opt_in_instead_of_bad_key():
    s = _s()
    raw = (
        'HTTP 403: {"type":"error","error":{"type":"RegionError","message":'
        '"The latest version of this model is only available hosted in China '
        'and requires explicit opt in: '
        'https://opencode.ai/workspace/wrk_example/go"}}'
    )
    out = s._humanize_pilot_error(raw)
    assert "workspace region" in out.lower()
    assert "api key is valid" in out.lower()
    assert "opt in" in out.lower()
    assert "https://opencode.ai/workspace/wrk_example/go" in out
    assert "authentication failed" not in out.lower()


@pytest.mark.parametrize(
    "raw,all_of,any_of",
    [
        pytest.param("HTTP 429: rate limit exceeded", ("rate-limiting",), (), id="rate_limit"),
        pytest.param(
            'HTTP 400: {"error":{"message":"prompt is too long: 250000 tokens > 200000 maximum"}}',
            ("context window",), (), id="context_overflow",
        ),
        pytest.param("HTTP 503: service unavailable", ("transient", "retry"), (), id="server_error"),
        pytest.param(
            'HTTP 400: {"error":{"message":"insufficient quota / billing"}}',
            (), ("credit", "quota"), id="quota_exhaustion",
        ),
    ],
)
def test_error_class_is_explained(tmp_path, raw, all_of, any_of):
    s = ConversationalSession(HarnessConfig(state_dir=str(tmp_path)))
    out = s._humanize_pilot_error(raw).lower()
    for word in all_of:
        assert word in out
    if any_of:
        assert any(word in out for word in any_of)



def test_codex_stream_death_on_codex_driver_keeps_codex_host():
    s = _s()
    s.config.driver = "openai-codex:gpt-5.5"
    out = s._humanize_pilot_error(
        "Codex Responses stream did not emit a terminal response"
    )
    assert "codex closed the stream" in out.lower()
    assert "continue" in out.lower()



def test_empty_chat_completion_dotted_object_400_is_humanized():
    s = _s()
    raw = (
        'HTTP 400: {"id":"chatcmpl_x","object":"chat.completion",'
        '"choices":[{"index":0,"message":{"role":"assistant"}}]}'
    )
    out = s._humanize_pilot_error(raw)
    assert "history protocol" in out.lower()
    assert "chatcmpl" not in out



# The real OpenRouter body for a batch-only variant (2026-11-13 regression pass),
# with the account id replaced by a fake of the same shape.
_BATCH_404 = (
    'HTTP 404: {"error":{"message":"deepseek/deepseek-v4.1-flash-1017:batch cannot be used '
    'with the chat/completions endpoint (adapter SailResearchBatchAdapter).","code":404},'
    '"user_id":"user_2ZZtestAccountId0000000000"}'
)
