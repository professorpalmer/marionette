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


def test_opencode_go_upstream_block_preserves_detail():
    """OpenCode Go 401 AuthError 'blocked by upstream' is not a dead local key."""
    s = _s()
    raw = (
        'HTTP 401: {"error":{"message":"Request blocked by upstream provider",'
        '"type":"AuthError"}}'
    )
    out = s._humanize_pilot_error(raw)
    assert "upstream provider blocked" in out.lower()
    assert "authentication failed" not in out.lower()
    assert "blocked by upstream provider" in out.lower()
    assert "sk-" not in out.lower()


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


def test_max_tokens_parameter_reject_is_not_overflow():
    s = _s()
    out = s._humanize_pilot_error(
        'HTTP 400: {"error":{"message":"max_tokens is too large"}}'
    )
    assert "context window" not in out.lower()
    assert "pilot:" in out


def test_opencode_responses_stream_death_does_not_say_codex():
    s = _s()
    s.config.driver = "opencode-go:muse-spark-1.2-contributor"
    raw = (
        "OpenCode Responses stream did not emit a terminal response "
        "(last event: response.output_item.added)"
    )
    out = s._humanize_pilot_error(raw)
    assert out.startswith("pilot:")
    assert "opencode go" in out.lower()
    assert "continue" in out.lower()
    assert "codex" not in out.lower()
    assert "response.output_item.added" in out


def test_legacy_codex_stream_death_on_muse_driver_is_rewritten():
    s = _s()
    s.config.driver = "opencode-go:muse-spark-1.2-contributor"
    out = s._humanize_pilot_error(
        "Codex Responses stream did not emit a terminal response"
    )
    assert "opencode go" in out.lower()
    assert "continue" in out.lower()
    assert "codex" not in out.lower()


def test_codex_stream_death_on_codex_driver_keeps_codex_host():
    s = _s()
    s.config.driver = "openai-codex:gpt-5.5"
    out = s._humanize_pilot_error(
        "Codex Responses stream did not emit a terminal response"
    )
    assert "codex closed the stream" in out.lower()
    assert "continue" in out.lower()


def test_stream_idle_stuck_offers_continue():
    from harness.send_loop_phases import STREAM_IDLE_STUCK_MESSAGE

    s = _s()
    out = s._humanize_pilot_error(STREAM_IDLE_STUCK_MESSAGE)
    assert "silent" in out.lower()
    assert "continue" in out.lower()


def test_stream_repetition_offers_retry():
    from harness.send_loop_phases import STREAM_REPETITION_MESSAGE

    out = _s()._humanize_pilot_error(STREAM_REPETITION_MESSAGE)
    assert "repeat" in out.lower()
    assert "retry" in out.lower()


def test_empty_error_has_message():
    s = _s()
    out = s._humanize_pilot_error("")
    assert out and "pilot:" in out


def test_truly_generic_error_passes_through():
    s = _s()
    out = s._humanize_pilot_error("something weird happened xyz")
    assert out == "pilot: something weird happened xyz"


def test_empty_chat_completion_400_stub_is_humanized():
    s = _s()
    raw = (
        'HTTP 400: {"id":"chatcmpl_8msks0tuby4","object":"chatcompletion",'
        '"created":1787293566,"model":"muse-spark-1.2-contributor",'
        '"choices":[{"index":0,"message":{"role":"assistant"},'
        '"finish_reason":null}]}'
    )
    out = s._humanize_pilot_error(raw)
    assert "rejected" in out.lower()
    assert "protocol" in out.lower()
    assert "fresh session" in out.lower()
    assert "chatcmpl" not in out
    assert "{" not in out
    assert "provider said" not in out.lower()


def test_empty_chat_completion_dotted_object_400_is_humanized():
    s = _s()
    raw = (
        'HTTP 400: {"id":"chatcmpl_x","object":"chat.completion",'
        '"choices":[{"index":0,"message":{"role":"assistant"}}]}'
    )
    out = s._humanize_pilot_error(raw)
    assert "history protocol" in out.lower()
    assert "chatcmpl" not in out


def test_real_http_400_stays_actionable():
    s = _s()
    raw = 'HTTP 400: {"error":{"message":"max_tokens is too large"}}'
    out = s._humanize_pilot_error(raw)
    assert "max_tokens is too large" in out
    assert "rejected this request" not in out.lower()
    assert "history protocol" not in out.lower()


def test_nonempty_chat_completion_400_is_not_misclassified():
    s = _s()
    raw = (
        'HTTP 400: {"object":"chat.completion","choices":[{"index":0,'
        '"message":{"role":"assistant","content":"provider detail"},'
        '"finish_reason":"stop"}]}'
    )
    out = s._humanize_pilot_error(raw)
    assert "provider detail" in out
    assert "history protocol" not in out.lower()


# The real OpenRouter body for a batch-only variant (2026-11-13 regression pass),
# with the account id replaced by a fake of the same shape.
_BATCH_404 = (
    'HTTP 404: {"error":{"message":"deepseek/deepseek-v4.1-flash-1017:batch cannot be used '
    'with the chat/completions endpoint (adapter SailResearchBatchAdapter).","code":404},'
    '"user_id":"user_2ZZtestAccountId0000000000"}'
)


def test_batch_variant_404_is_one_plain_sentence():
    s = _s()
    s.config.driver = "openrouter:deepseek/deepseek-v4.1-flash-1017:batch"
    out = s._humanize_pilot_error(_BATCH_404)
    assert out.startswith("pilot: the selected model")
    assert "does not take chat requests" in out
    assert "Pick another model" in out
    assert "{" not in out
    assert "user_2ZZ" not in out and "user_id" not in out


def test_unknown_json_error_shows_the_message_not_the_body():
    s = _s()
    out = s._humanize_pilot_error(
        'HTTP 418: {"error":{"message":"teapot is busy","code":418},"user_id":"user_2ZZtestAccountId0000000000"}'
    )
    assert out == "pilot: the provider returned HTTP 418: teapot is busy"


def test_account_ids_never_reach_the_error_line():
    s = _s()
    out = s._humanize_pilot_error("upstream said no; organization_id=org-ZZ9 account_id: acct_ZZ9")
    assert "org-ZZ9" not in out and "acct_ZZ9" not in out


@pytest.mark.parametrize("raw", [
    "HTTP 400: {\"error\":{\"message\":\"model 'Foo-Q4_K_M' not found\"}}",
    'HTTP 400: model "qwen3-coder:30b" not found',
    "HTTP 400: model `gemma-5` was not found",
])
def test_a_quoted_model_id_that_is_not_found_names_the_model(raw):
    s = _s()
    s.config.driver = "local:Foo-Q4_K_M"
    out = s._humanize_pilot_error(raw)
    assert "isn't available on your current" in out
    assert "Switch to a model" in out


def test_a_quoted_tool_that_is_not_found_is_not_a_missing_model():
    s = _s()
    out = s._humanize_pilot_error("HTTP 400: {\"error\":{\"message\":\"tool 'x' not found\"}}")
    assert "isn't available on your current" not in out


def test_an_empty_provider_message_says_there_is_no_message():
    out = _s()._humanize_pilot_error('HTTP 400: {"error":{"message":"","type":"x"}}')
    assert "with no message" in out
    assert not out.rstrip().endswith(":")


@pytest.mark.parametrize("raw", [
    "HTTP 404: model temporarily unavailable",
    "HTTP 400: Invalid request: tool 'x' does not exist for model",
    "HTTP 402: insufficient credit; model not permitted until you top up",
    "HTTP 400: Invalid model parameter temperature",
    "The model is currently unavailable, please try again later",
])
def test_a_transient_missing_tool_or_quota_error_is_not_a_model_access_gap(raw):
    out = _s()._humanize_pilot_error(raw)
    assert "isn't available on your current" not in out


def test_an_invalid_model_id_is_still_a_model_access_gap():
    out = _s()._humanize_pilot_error("HTTP 400: invalid model: claude-9")
    assert "isn't available on your current" in out


def test_a_field_named_credit_card_is_not_a_billing_error():
    out = _s()._humanize_pilot_error("HTTP 400: invalid request: credit_card field")
    assert "credit/quota" not in out


def test_a_provider_message_with_newlines_is_one_line():
    s = _s()
    assert "\n" not in s._humanize_pilot_error('HTTP 400: {"error":{"message":"bad\\nline"}}')
    assert "\n" not in s._humanize_pilot_error("odd failure\nsecond line")


def test_a_long_history_is_not_a_missing_model():
    text = _s()._humanize_pilot_error(
        "HTTP 413: Request too large for model, service unavailable for this size. "
        "Reduce the length of the messages.")
    assert "/compact" in text


def test_a_refused_key_is_not_a_missing_model():
    text = _s()._humanize_pilot_error("HTTP 401: Invalid API key. The model does not exist")
    assert "isn't available" not in text
    text = _s()._humanize_pilot_error("HTTP 401: This key does not have access to model x")
    assert "isn't available" in text
