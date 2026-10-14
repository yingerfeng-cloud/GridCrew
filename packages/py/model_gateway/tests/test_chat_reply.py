"""Synthetic wire bytes only; no HTTP, accounts, credentials or observed provider calls."""

import hashlib
import json
from typing import Any, cast

import pytest
from gridcrew_model_gateway.chat_reply import Profile, decode_chat_reply


def reply() -> dict[str, Any]:
    return {
        "id": "software-completion",
        "model": "software-model",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": '{"decision":"synthetic"}'},
            }
        ],
        "usage": {
            "prompt_tokens": 40,
            "completion_tokens": 10,
            "total_tokens": 50,
            "prompt_tokens_details": {"cached_tokens": 5},
            "completion_tokens_details": {"reasoning_tokens": 0},
        },
    }


def encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True).encode()


@pytest.mark.parametrize("profile", ["bailian_cn_chat_v1", "ark_cn_chat_v3"])
def test_normalizes_reported_usage_without_claiming_decision_or_billing(profile: Profile) -> None:
    body = encoded(reply())
    observed = decode_chat_reply(profile, 200, body, provider_request_id="software-http-request")
    assert observed.disposition == "candidate" and observed.content == b'{"decision":"synthetic"}'
    assert observed.response_checksum == hashlib.sha256(body).hexdigest()
    assert observed.completion_id == "software-completion"
    assert observed.provider_request_id == "software-http-request"
    assert observed.usage.input_tokens == 40 and observed.usage.cached_input_tokens == 5
    assert observed.usage.output_tokens == 10 and observed.usage.reasoning_output_tokens == 0
    assert observed.usage_status == "reported"
    assert observed.cost.status == "unknown" and observed.cost.actual_amount is None


@pytest.mark.parametrize("variant", ["missing", "null", "partial", "explicit_zero"])
def test_missing_and_reported_zero_usage_remain_different(variant: str) -> None:
    value = reply()
    if variant == "missing":
        value.pop("usage")
    elif variant == "null":
        value["usage"] = None
    elif variant == "partial":
        value["usage"] = {"prompt_tokens": 40}
    else:
        value["usage"] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    observed = decode_chat_reply("ark_cn_chat_v3", 200, encoded(value))
    assert observed.disposition == "candidate" and observed.cost.actual_amount is None
    assert observed.usage_status == (
        "reported"
        if variant == "explicit_zero"
        else "partial"
        if variant == "partial"
        else "missing"
    )
    assert observed.usage.output_tokens == (0 if variant == "explicit_zero" else None)


@pytest.mark.parametrize(
    "usage",
    [
        [],
        {"prompt_tokens": True},
        {"completion_tokens": -1},
        {"prompt_tokens": 1.0},
        {"prompt_tokens": 2147483648},
        {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 4},
        {"prompt_tokens": 2, "prompt_tokens_details": {"cached_tokens": 3}},
        {"completion_tokens": 2, "completion_tokens_details": {"reasoning_tokens": 3}},
        {"prompt_tokens_details": "private-provider-content"},
    ],
)
def test_invalid_counters_are_not_zeroed_or_used_as_a_candidate(usage: object) -> None:
    value = reply()
    value["usage"] = usage
    observed = decode_chat_reply("bailian_cn_chat_v1", 200, encoded(value))
    assert observed.disposition == "blocked" and observed.usage_status == "invalid"
    assert observed.usage.input_tokens is None and observed.content is None
    assert observed.cost.actual_amount is None


@pytest.mark.parametrize(
    "change,disposition",
    [
        ("native_tool", "blocked"),
        ("native_function", "blocked"),
        ("refusal", "blocked"),
        ("reasoning_content", "blocked"),
        ("reasoning_tokens", "blocked"),
        ("truncated", "incomplete"),
        ("filter", "blocked"),
        ("multimodal", "malformed"),
        ("role", "malformed"),
        ("missing_model", "malformed"),
        ("boolean_index", "malformed"),
        ("multiple_choices", "malformed"),
        ("stream_chunk", "malformed"),
    ],
)
def test_unaccepted_wire_results_never_expose_an_executable_candidate(
    change: str, disposition: str
) -> None:
    value = reply()
    choice = value["choices"][0]
    message = choice["message"]
    if change == "native_tool":
        message["tool_calls"] = [{"function": {"name": "untrusted"}}]
    elif change == "native_function":
        message["function_call"] = {"name": "untrusted"}
    elif change == "refusal":
        message["refusal"] = "provider refusal"
    elif change == "reasoning_content":
        message["reasoning_content"] = "untrusted reasoning"
    elif change == "reasoning_tokens":
        value["usage"]["completion_tokens_details"]["reasoning_tokens"] = 1
    elif change == "truncated":
        choice["finish_reason"] = "length"
    elif change == "filter":
        choice["finish_reason"] = "content_filter"
    elif change == "multimodal":
        message["content"] = [{"type": "text", "text": "untrusted"}]
    elif change == "role":
        message["role"] = "tool"
    elif change == "missing_model":
        value.pop("model")
    elif change == "boolean_index":
        choice["index"] = False
    elif change == "multiple_choices":
        value["choices"].append(choice.copy())
    else:
        value["object"] = "chat.completion.chunk"
    observed = decode_chat_reply("ark_cn_chat_v3", 200, encoded(value))
    assert observed.disposition == disposition and observed.content is None
    assert observed.usage.output_tokens == 10 and observed.cost.status == "unknown"


@pytest.mark.parametrize("status", [400, 401, 429, 500, 503])
def test_http_errors_keep_reported_usage_and_do_not_declare_free_or_retry_safe(status: int) -> None:
    observed = decode_chat_reply("bailian_cn_chat_v1", status, encoded(reply()))
    assert observed.disposition == "http_error" and observed.content is None
    assert observed.usage.input_tokens == 40 and observed.cost.actual_amount is None


@pytest.mark.parametrize(
    "body",
    [
        b"private-provider-content",
        b'{"usage":{},"usage":{}}',
        b'{"usage":{"prompt_tokens":NaN}}',
        b"\xff",
        b"[]",
        b" " * 262145,
    ],
)
def test_malformed_unbounded_or_ambiguous_json_has_only_bounded_reasons(body: bytes) -> None:
    observed = decode_chat_reply("ark_cn_chat_v3", 200, body)
    assert observed.disposition == "malformed" and observed.content is None
    assert "private-provider-content" not in repr(observed)


def test_candidate_is_untrusted_text_and_not_an_agent_schema_pass() -> None:
    value = reply()
    value["choices"][0]["message"]["content"] = "not JSON, not a decision"
    observed = decode_chat_reply("ark_cn_chat_v3", 200, encoded(value))
    assert observed.disposition == "candidate" and observed.content == b"not JSON, not a decision"
    assert not hasattr(observed, "validated_contract")


def test_supplier_text_and_identifiers_are_hidden_from_repr() -> None:
    marker = "software-private-marker"
    value = reply()
    value["id"] = value["model"] = marker
    value["choices"][0]["message"]["content"] = marker
    observed = decode_chat_reply("ark_cn_chat_v3", 200, encoded(value), provider_request_id=marker)
    assert marker not in repr(observed)
    assert observed.provider_request_id == marker and observed.completion_id == marker


@pytest.mark.parametrize("status", [True, 0, 199, 600])
def test_invalid_envelope_is_not_treated_as_an_http_exchange(status: object) -> None:
    with pytest.raises(ValueError, match="invalid_provider_response_envelope"):
        decode_chat_reply("ark_cn_chat_v3", cast(int, status), b"{}")


def test_http_request_id_does_not_replace_a_missing_completion_id() -> None:
    value = reply()
    value.pop("id")
    observed = decode_chat_reply(
        "ark_cn_chat_v3", 200, encoded(value), provider_request_id="http-only"
    )
    assert observed.disposition == "malformed" and observed.completion_id is None
    assert observed.provider_request_id == "http-only" and observed.content is None


@pytest.mark.parametrize("shape", ["depth", "nodes"])
def test_nested_and_wide_vendor_metadata_cannot_bypass_structural_limits(shape: str) -> None:
    value = reply()
    nested: object = []
    if shape == "depth":
        for _ in range(20):
            nested = {"nested": nested}
    else:
        nested = list(range(9000))
    value["vendor_extra"] = nested
    observed = decode_chat_reply("ark_cn_chat_v3", 200, encoded(value))
    assert observed.disposition == "malformed" and observed.content is None


def test_invalid_unicode_content_is_not_returned_or_echoed() -> None:
    value = reply()
    value["choices"][0]["message"]["content"] = "\ud800"
    observed = decode_chat_reply("bailian_cn_chat_v1", 200, encoded(value))
    # The shared JSON decoder rejects surrogate strings before text normalization.
    assert observed.reason_code == "wire.invalid_json" and observed.content is None


def test_unknown_profile_is_not_silently_treated_as_an_approved_provider() -> None:
    with pytest.raises(ValueError, match="invalid_provider_response_envelope"):
        decode_chat_reply(cast(Profile, "unapproved"), 200, encoded(reply()))


def test_text_body_is_not_implicitly_reencoded_as_original_response_bytes() -> None:
    with pytest.raises(ValueError, match="provider_response_bytes_required"):
        decode_chat_reply("ark_cn_chat_v3", 200, cast(bytes, "{}"))
