"""Real pure encoding/measurement checks; no provider, account or model traffic."""

import hashlib
import json
from dataclasses import replace
from typing import cast
from uuid import uuid4

import httpx
import pytest
from gridcrew_contracts.model_input_estimates import (
    EstimatedModelInputBinding,
    ModelInputTokenEstimate,
    PreparedEstimatedModelExchange,
)
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_model_gateway.http_transport import (
    HttpModelTransport,
    ModelTransportInputError,
    encode_chat_payload,
)
from gridcrew_model_gateway.input_estimates import (
    encode_estimated_chat_payload,
    estimate_chat_input,
    model_input_estimator_checksum,
)
from pydantic import SecretStr, ValidationError

from tests.fixtures.m3_model_sending import prepared_exchange


def estimated_exchange(
    *, primary: bool = True
) -> tuple[PreparedEstimatedModelExchange, ModelSendSnapshot]:
    prepared, send = prepared_exchange(primary=primary)
    estimate = estimate_chat_input(prepared.request, prepared.target, prepared.messages_json)
    assert prepared.input_binding is not None
    binding = EstimatedModelInputBinding(
        tenant_id=send.tenant_id,
        call_id=send.call_id,
        attempt=send.attempt,
        fence=send.fence,
        request_hash=send.request_hash,
        evidence_id=prepared.input_binding.evidence_id,
        evidence_checksum=prepared.input_binding.evidence_checksum,
        messages_checksum=estimate.messages_checksum,
        payload_checksum=estimate.payload_checksum,
        input_estimate_checksum=hashlib.sha256(estimate.model_dump_json().encode()).hexdigest(),
    )
    return PreparedEstimatedModelExchange(
        prepared.request,
        prepared.target,
        prepared.messages_json,
        estimate,
        prepared.credential,
        binding,
    ), send


@pytest.mark.parametrize("primary", [True, False])
def test_estimate_binds_the_complete_visible_wire_and_remains_explicitly_unverified(
    primary: bool,
) -> None:
    prepared, _ = prepared_exchange(primary=primary)
    args = prepared.request, prepared.target, prepared.messages_json
    estimate = estimate_chat_input(*args)
    assert estimate == estimate_chat_input(*args)
    with pytest.raises(ModelTransportInputError, match="estimated_input_mode_disabled"):
        encode_estimated_chat_payload(*args, estimate)
    body = encode_estimated_chat_payload(*args, estimate, enabled=True)
    wire = json.loads(body)
    assert estimate.payload_checksum == hashlib.sha256(body).hexdigest()
    assert estimate.messages_checksum == hashlib.sha256(prepared.messages_json).hexdigest()
    assert estimate.visible_request_bytes == len(body)
    assert estimate.estimator_checksum == model_input_estimator_checksum()
    assert estimate.measurement == "estimated" and estimate.chat_framing == "unverified"
    assert "input_token_upper_bound" not in estimate.model_dump()
    assert "includes_chat_framing" not in estimate.model_dump()
    assert prepared.messages_json.decode() not in repr(estimate)
    assert prepared.credential.get_secret_value() not in body.decode()
    assert wire["max_completion_tokens"] == prepared.request.max_output_tokens - (
        10 if primary else 0
    )
    if primary:
        assert wire["enable_thinking"] is False and "service_tier" not in wire
        assert body == encode_chat_payload(*args, prepared.token_count)
    else:
        assert wire["thinking"] == {"type": "disabled"}
        assert wire["service_tier"] == "default"
        legacy = json.loads(encode_chat_payload(*args, prepared.token_count))
        assert "service_tier" not in legacy
        assert legacy == {key: value for key, value in wire.items() if key != "service_tier"}


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
def test_estimated_encoding_requires_an_actual_explicit_boolean(enabled: object) -> None:
    prepared, _ = prepared_exchange()
    args = prepared.request, prepared.target, prepared.messages_json
    with pytest.raises(ModelTransportInputError, match="estimated_input_mode_disabled"):
        encode_estimated_chat_payload(
            *args, estimate_chat_input(*args), enabled=cast(bool, enabled)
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
def test_every_input_estimate_field_is_recomputed_before_encoding(
    field: str, value: object
) -> None:
    prepared, _ = prepared_exchange()
    args = prepared.request, prepared.target, prepared.messages_json
    estimate = estimate_chat_input(*args).model_copy(update={field: value})
    with pytest.raises(ModelTransportInputError, match="input_estimate_differs_from_exact_request"):
        encode_estimated_chat_payload(*args, estimate, enabled=True)


def test_changed_messages_target_inventory_and_output_parameter_invalidate_the_old_estimate() -> (
    None
):
    prepared, _ = prepared_exchange()
    estimate = estimate_chat_input(prepared.request, prepared.target, prepared.messages_json)
    messages = json.loads(prepared.messages_json)
    messages.append({"role": "assistant", "content": "合成上一轮回复,必须计入估算。"})
    changed_messages = json.dumps(messages, ensure_ascii=False).encode()
    options = (
        (prepared.request, prepared.target, changed_messages),
        (
            prepared.request,
            prepared.target.model_copy(update={"credential_binding_id": uuid4()}),
            prepared.messages_json,
        ),
        (
            prepared.request.model_copy(update={"max_output_tokens": 1500}),
            prepared.target,
            prepared.messages_json,
        ),
    )
    for args in options:
        with pytest.raises(
            ModelTransportInputError, match="input_estimate_differs_from_exact_request"
        ):
            encode_estimated_chat_payload(*args, estimate, enabled=True)


def test_large_visible_input_keeps_its_estimate_but_cannot_be_encoded_for_admission() -> None:
    prepared, _ = prepared_exchange()
    messages = json.loads(prepared.messages_json)
    messages[1]["content"] = "合成" * 7000
    raw = json.dumps(messages, ensure_ascii=False).encode()
    estimate = estimate_chat_input(prepared.request, prepared.target, raw)
    assert estimate.estimated_input_tokens > prepared.request.max_input_tokens
    with pytest.raises(ModelTransportInputError, match="estimated_input_limit_exceeded"):
        encode_estimated_chat_payload(
            prepared.request, prepared.target, raw, estimate, enabled=True
        )


@pytest.mark.parametrize(
    "raw",
    [
        b'[{"role":"system","role":"user","content":"synthetic-private"},{}]',
        b'[{"role":"system","content":"synthetic-private","tools":[]},{}]',
        b'[{"role":"system","content":"synthetic-private"}]',
        b"synthetic-private" * 10000,
        b"\xff",
    ],
)
def test_malformed_or_unbounded_input_has_fixed_errors_without_private_text(raw: bytes) -> None:
    prepared, _ = prepared_exchange()
    with pytest.raises(ModelTransportInputError) as caught:
        estimate_chat_input(prepared.request, prepared.target, raw)
    assert "synthetic-private" not in str(caught.value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("target_key", "unapproved.target"),
        ("base_url", "https://synthetic-private.invalid/v1"),
        ("provider_profile", "unapproved.profile"),
        ("model", "unapproved-model"),
        ("credential_ref", "env:UNAPPROVED_MODEL_KEY"),
        ("region", "unapproved-region"),
        ("interface", "responses"),
        ("thinking", "enabled"),
        ("modality", "audio"),
    ],
)
def test_estimated_mode_keeps_the_exact_existing_target_and_text_scope(
    field: str, value: str
) -> None:
    prepared, _ = prepared_exchange(primary=False)
    target = prepared.target.model_copy(update={field: value})
    with pytest.raises(ModelTransportInputError, match="approved_exact_model_endpoint_required"):
        estimate_chat_input(prepared.request, target, prepared.messages_json)


@pytest.mark.parametrize(
    "field,value", [("estimated_input_tokens", True), ("visible_request_bytes", False)]
)
def test_estimate_contract_never_coerces_boolean_counts(field: str, value: object) -> None:
    prepared, _ = prepared_exchange()
    estimate = estimate_chat_input(prepared.request, prepared.target, prepared.messages_json)
    with pytest.raises(ValidationError):
        ModelInputTokenEstimate.model_validate(estimate.model_dump() | {field: value})


async def test_new_estimate_cannot_masquerade_as_the_existing_transport_count() -> None:
    prepared, send = prepared_exchange()
    estimate = estimate_chat_input(prepared.request, prepared.target, prepared.messages_json)
    with pytest.raises(ValidationError):
        ModelInputTokenCount.model_validate(estimate.model_dump())
    calls = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("an estimate is not an existing physical-send permit")

    forged = replace(prepared, token_count=cast(ModelInputTokenCount, estimate))
    with pytest.raises(ModelTransportInputError, match="complete_chat_token_count_required"):
        await HttpModelTransport(transport=httpx.MockTransport(forbidden)).exchange(forged, send)
    assert calls == []


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_physical_estimated_mode_is_closed_without_an_explicit_true(enabled: object) -> None:
    prepared, send = estimated_exchange()
    calls = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("a disabled mode cannot contact a provider")

    with pytest.raises(ModelTransportInputError, match="estimated_input_mode_disabled"):
        await HttpModelTransport(
            transport=httpx.MockTransport(forbidden), estimated_inputs_enabled=cast(bool, enabled)
        ).exchange(prepared, send)
    assert not calls


def test_disabled_estimated_mode_does_not_read_the_bound_credential() -> None:
    class ForbiddenRead(SecretStr):
        def get_secret_value(self) -> str:
            raise AssertionError("a disabled estimated mode must not read a credential")

    prepared, _ = estimated_exchange()
    prepared = replace(prepared, credential=ForbiddenRead("software-only-credential"))
    with pytest.raises(ModelTransportInputError, match="estimated_input_mode_disabled"):
        HttpModelTransport().validate(prepared)


@pytest.mark.parametrize("primary", [True, False])
async def test_enabled_estimated_transport_sends_once_with_its_separate_input_binding(
    primary: bool,
) -> None:
    prepared, send = estimated_exchange(primary=primary)
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert hashlib.sha256(request.content).hexdigest() == prepared.estimate.payload_checksum
        return httpx.Response(200, stream=httpx.ByteStream(b'{"synthetic":"response"}'))

    adapter = HttpModelTransport(
        transport=httpx.MockTransport(handle), estimated_inputs_enabled=True
    )
    adapter.validate(prepared)
    result = await adapter.exchange(prepared, send)
    assert len(calls) == 1 and result.context.send == send
    assert result.body == b'{"synthetic":"response"}'
    assert prepared.input_binding is not None
    assert "token_count_checksum" not in prepared.input_binding.model_dump()


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", uuid4()),
        ("call_id", uuid4()),
        ("attempt", 2),
        ("fence", 2),
        ("request_hash", "f" * 64),
        ("messages_checksum", "f" * 64),
        ("payload_checksum", "f" * 64),
        ("input_estimate_checksum", "f" * 64),
    ],
)
async def test_estimated_input_binding_must_match_the_actual_send_before_http(
    field: str, value: object
) -> None:
    prepared, send = estimated_exchange()
    assert prepared.input_binding is not None
    prepared = replace(
        prepared, input_binding=prepared.input_binding.model_copy(update={field: value})
    )
    calls = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("an altered private binding cannot reach HTTP")

    with pytest.raises(ModelTransportInputError, match="persisted_input_differs_from_actual_send"):
        await HttpModelTransport(
            transport=httpx.MockTransport(forbidden), estimated_inputs_enabled=True
        ).exchange(prepared, send)
    assert not calls


async def test_estimated_transport_does_not_accept_a_legacy_binding_or_missing_binding() -> None:
    prepared, send = estimated_exchange()
    legacy, _ = prepared_exchange()
    for wrong in (None, legacy.input_binding):
        value = replace(prepared, input_binding=cast(EstimatedModelInputBinding | None, wrong))
        with pytest.raises(
            ModelTransportInputError, match="persisted_input_differs_from_actual_send"
        ):
            await HttpModelTransport(estimated_inputs_enabled=True).exchange(value, send)


@pytest.mark.parametrize("primary", [True, False])
async def test_enabling_estimates_does_not_reencode_an_existing_complete_count_exchange(
    primary: bool,
) -> None:
    prepared, send = prepared_exchange(primary=primary)
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.content == encode_chat_payload(
            prepared.request, prepared.target, prepared.messages_json, prepared.token_count
        )
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    await HttpModelTransport(
        transport=httpx.MockTransport(handle), estimated_inputs_enabled=True
    ).exchange(prepared, send)
    assert len(calls) == 1


async def test_estimated_timeout_remains_unknown_and_is_never_automatically_retried() -> None:
    prepared, send = estimated_exchange()
    calls = []

    def fail(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ReadTimeout("synthetic-private-response", request=request)

    result = await HttpModelTransport(
        transport=httpx.MockTransport(fail), estimated_inputs_enabled=True
    ).exchange(prepared, send)
    assert len(calls) == 1 and not result.body
    assert result.context.transport_error == "timeout"
    assert "synthetic-private-response" not in repr(result)
