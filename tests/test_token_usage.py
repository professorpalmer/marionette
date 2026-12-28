"""coerce_token_usage shape coverage."""

from pmharness.drivers.token_usage import (
    ModalityBucket,
    attach_modality_fields,
    coerce_token_usage_record,
)



def test_coerce_anthropic_uncached_plus_cache_creation():
    detail = coerce_token_usage_record(
        {
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "cache_read_input_tokens": 5_000,
                "cache_creation_input_tokens": 200,
            }
        }
    )
    tin, tout, _cost, cached, write = detail.as_tuple()
    assert tin == 100 + 5_000 + 200
    assert detail.tokens_in == tin
    assert (cached, write) == (5_000, 200)
    assert tout == 20
    assert detail.reasoning_tokens.basis == "absent"
    assert detail.image_tokens.basis == "absent"
    assert detail.encrypted_opaque_tokens.basis == "absent"
    assert detail.modality_dict() == {}



def test_openai_image_tokens_in_prompt_details():
    usage = {
        "usage": {
            "prompt_tokens": 200,
            "completion_tokens": 10,
            "prompt_tokens_details": {"image_tokens": 128, "cached_tokens": 50},
        }
    }
    detail = coerce_token_usage_record(usage)
    tin, tout, _cost, cached, _write = detail.as_tuple()
    assert (tin, tout, cached) == (200, 10, 50)
    assert detail.image_tokens == ModalityBucket(basis="provider", count=128)
    assert detail.cached_tokens_detail == ModalityBucket(basis="provider", count=50)
    meta: dict = {}
    attach_modality_fields(meta, detail)
    assert meta["image_tokens"] == 128
    assert meta["cached_tokens_detail"] == 50
    assert "encrypted_opaque_tokens" not in meta



def test_provider_reported_zero_reasoning_is_preserved():
    detail = coerce_token_usage_record(
        {"usage": {"prompt_tokens": 1, "completion_tokens_details": {"reasoning_tokens": 0}}}
    )
    assert detail.reasoning_tokens == ModalityBucket(basis="provider", count=0)
    assert detail.modality_dict()["reasoning_tokens"] == 0



def test_openrouter_gemini_overlapping_cache_buckets_are_not_added_back():
    # Real OpenRouter usage for google/gemini-3.8-flash with a cache marker:
    # the same 10,996 tokens are reported as both read and write, inside
    # prompt_tokens_details, so they are a subset of prompt_tokens.
    usage = {"usage": {
        "prompt_tokens": 11564, "completion_tokens": 1, "cost": 0.0017,
        "prompt_tokens_details": {"cached_tokens": 10996, "cache_write_tokens": 10996},
    }}
    tin, tout, cost, cached, write = coerce_token_usage_record(usage).as_tuple()
    assert (tin, cached, write) == (11564, 10996, 10996)
    assert coerce_token_usage_record(usage).tokens_in == 11564
