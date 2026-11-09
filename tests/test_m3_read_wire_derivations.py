"""Use actual codecs with synthetic fixed input; never a real model or admission proof."""

import json
from typing import Any

import pytest
from gridcrew_model_gateway import input_estimates as original
from gridcrew_model_gateway import read_derivations as read
from gridcrew_model_gateway.http_transport import ModelTransportInputError, encode_chat_payload
from gridcrew_model_gateway.read_derivation_scope import activity_read_derivations

from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_openai_provider import target as openai_target
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


@pytest.mark.parametrize("primary", [True, False])
def test_original_wire_and_estimator_identity_are_preserved(primary: bool) -> None:
    p, _ = prepared_exchange(primary=primary)
    args = p.request, p.target, p.messages_json
    count_wire = encode_chat_payload(*args, p.token_count)
    estimate = original.estimate_chat_input(*args)
    estimated_wire = original.encode_estimated_chat_payload(*args, estimate, enabled=True)
    with activity_read_derivations():
        for _ in range(3):
            assert read.encode_chat_payload_for_read(*args, p.token_count) == count_wire
            assert read.VisibleChatReadEstimator().estimate(*args) == estimate
            assert (
                read.encode_estimated_chat_payload_for_read(*args, estimate, enabled=True)
                == estimated_wire
            )


def test_unchanged_native_schema_is_reused_but_full_mutated_values_are_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture, approved = bound_fixture(version=26)
    m = fixture.m
    messages = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v20",
    )
    target = openai_target()
    args = m.request, target, messages
    estimate = original.estimate_chat_input(*args)
    expected = original.encode_estimated_chat_payload(*args, estimate, enabled=True)
    calls = 0
    encoder = original.encode_estimated_chat_payload

    def counted(*args: Any, **kwargs: Any) -> bytes:
        nonlocal calls
        calls += 1
        return encoder(*args, **kwargs)

    monkeypatch.setattr(read, "encode_estimated_chat_payload", counted)
    with activity_read_derivations():
        for _ in range(5):
            assert (
                read.encode_estimated_chat_payload_for_read(*args, estimate, enabled=True)
                == expected
            )
        assert calls == 1
        # Keep the claimed request_hash unchanged: complete values must still invalidate reuse.
        changed = m.request.model_copy(update={"max_output_tokens": 1500})
        new_estimate = original.estimate_chat_input(changed, target, messages)
        body = read.encode_estimated_chat_payload_for_read(
            changed, target, messages, new_estimate, enabled=True
        )
        assert json.loads(body)["max_completion_tokens"] == 1500 and calls == 2
        with pytest.raises(
            ModelTransportInputError, match="approved_exact_model_endpoint_required"
        ):
            read.encode_estimated_chat_payload_for_read(
                m.request,
                target.model_copy(update={"base_url": "https://unapproved.invalid"}),
                messages,
                estimate,
                enabled=True,
            )


@pytest.mark.parametrize(
    "field,value",
    [
        ("request_hash", "f" * 64),
        ("messages_checksum", "f" * 64),
        ("payload_checksum", "f" * 64),
        ("estimator_checksum", "f" * 64),
        ("visible_request_bytes", 1),
        ("estimated_input_tokens", 1),
        ("measurement", "exact"),
        ("chat_framing", "verified"),
    ],
)
def test_warm_scope_still_rejects_each_changed_estimate_field(field: str, value: object) -> None:
    p, _ = prepared_exchange()
    args = p.request, p.target, p.messages_json
    estimate = original.estimate_chat_input(*args)
    with activity_read_derivations():
        read.encode_estimated_chat_payload_for_read(*args, estimate, enabled=True)
        with pytest.raises(ModelTransportInputError, match="input_estimate_differs"):
            read.encode_estimated_chat_payload_for_read(
                *args, estimate.model_copy(update={field: value}), enabled=True
            )


def test_current_algorithm_identity_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    p, _ = prepared_exchange()
    args = p.request, p.target, p.messages_json
    with activity_read_derivations():
        old = read.VisibleChatReadEstimator().estimate(*args)
        read.encode_estimated_chat_payload_for_read(*args, old, enabled=True)
        monkeypatch.setattr(original, "model_input_estimator_checksum", lambda: "b" * 64)
        monkeypatch.setattr(read, "model_input_estimator_checksum", lambda: "b" * 64)
        assert read.VisibleChatReadEstimator().estimate(*args).estimator_checksum == "b" * 64
        with pytest.raises(ModelTransportInputError, match="input_estimate_differs"):
            read.encode_estimated_chat_payload_for_read(*args, old, enabled=True)


def test_warmed_codec_does_not_borrow_old_input_limits() -> None:
    p, _ = prepared_exchange()
    args = p.request, p.target, p.messages_json
    estimate = original.estimate_chat_input(*args)
    with activity_read_derivations():
        read.encode_chat_payload_for_read(*args, p.token_count)
        read.encode_estimated_chat_payload_for_read(*args, estimate, enabled=True)
        limited = p.request.model_copy(update={"max_input_tokens": 1})
        with pytest.raises(ModelTransportInputError, match="bounded_current_request_required"):
            read.encode_chat_payload_for_read(limited, p.target, p.messages_json, p.token_count)
        with pytest.raises(ModelTransportInputError, match="estimated_input_limit_exceeded"):
            read.encode_estimated_chat_payload_for_read(
                limited, p.target, p.messages_json, estimate, enabled=True
            )


@pytest.mark.parametrize("luna", [False, True])
def test_openai_targets_keep_exact_body_and_target_boundaries(luna: bool) -> None:
    p, _ = prepared_exchange()
    t = openai_target()
    if luna:
        t = t.model_copy(
            update={
                "target_key": "openai.global.luna6.v1",
                "model": "gpt-6-luna",
                "thinking": "none",
            }
        )
    count = p.token_count.model_copy(update={"target": t})
    args = p.request, t, p.messages_json
    expected = encode_chat_payload(*args, count)
    estimate = original.estimate_chat_input(*args)
    with activity_read_derivations():
        assert read.encode_chat_payload_for_read(*args, count) == expected
        assert read.encode_estimated_chat_payload_for_read(
            *args, estimate, enabled=True
        ) == original.encode_estimated_chat_payload(*args, estimate, enabled=True)


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
def test_warmed_estimated_encoder_still_requires_explicit_true(enabled: Any) -> None:
    p, _ = prepared_exchange()
    args = p.request, p.target, p.messages_json
    estimate = original.estimate_chat_input(*args)
    with activity_read_derivations():
        read.encode_estimated_chat_payload_for_read(*args, estimate, enabled=True)
        with pytest.raises(ModelTransportInputError, match="estimated_input_mode_disabled"):
            read.encode_estimated_chat_payload_for_read(*args, estimate, enabled=enabled)
