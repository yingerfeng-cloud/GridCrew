"""Wire facts are never semantic approval or actual settlement."""

import json

import pytest
from gridcrew_contracts.agent_evidence import ModelCandidateUnavailable
from gridcrew_contracts.model_observations import ModelWireContext
from gridcrew_model_gateway.transport_receipt import (
    ModelCandidateDecoder,
    normalize_transport_receipt,
)
from pydantic import ValidationError

from tests.fixtures.m3_model_observations import wire_fixture


def test_candidate_extraction_preserves_exact_text_without_changing_original_receipt() -> None:
    context, body = wire_fixture()
    before = normalize_transport_receipt(context, body)
    decoder = ModelCandidateDecoder()
    assert decoder.extract(context, body) == b"untrusted-private-software-text"
    assert len(decoder.checksum) == 64
    assert normalize_transport_receipt(context, body) == before


@pytest.mark.parametrize(
    "change",
    [
        "http",
        "model",
        "truncated",
        "native_tool",
        "missing_model",
        "input_limit",
        "output_limit",
        "late",
    ],
)
def test_candidate_extraction_rejects_noncomplete_or_out_of_policy_reply(change: str) -> None:
    context, body = wire_fixture()
    value = json.loads(body)
    if change == "http":
        context = context.model_copy(update={"http_status": 429})
    elif change == "model":
        value["model"] = "other-model"
    elif change == "truncated":
        value["choices"][0]["finish_reason"] = "length"
    elif change == "native_tool":
        value["choices"][0]["message"]["tool_calls"] = [{"name": "unapproved"}]
    elif change == "missing_model":
        del value["model"]
    elif change.endswith("limit"):
        field = "prompt_tokens" if change == "input_limit" else "completion_tokens"
        value["usage"][field] = 99999
        value["usage"]["total_tokens"] = sum(
            value["usage"][f] for f in ("prompt_tokens", "completion_tokens")
        )
    else:
        context = context.model_copy(update={"received_at": context.request.deadline})
    with pytest.raises(ModelCandidateUnavailable):
        ModelCandidateDecoder().extract(context, json.dumps(value).encode())


def test_valid_text_is_still_failed_until_separate_semantic_validation() -> None:
    context, body = wire_fixture()
    receipt = normalize_transport_receipt(context, body)
    assert receipt.outcome == "failed" and receipt.schema_validation == "not_checked"
    assert receipt.response is None and receipt.validated_contract is None
    assert receipt.error and receipt.error.reason_code == "model.semantic_validation_required"
    assert receipt.usage.input_tokens == 0 and receipt.usage.output_tokens == 2
    assert receipt.cost.status == "unknown" and receipt.cost.actual_amount is None
    assert receipt.provider_request_id == "software-request-id" and not receipt.evidence_ids


@pytest.mark.parametrize(
    "error", ["timeout", "connection_lost", "cancelled_after_send", "process_interrupted"]
)
def test_no_response_remains_unknown_without_zero_usage_or_cost(error: str) -> None:
    context, _ = wire_fixture()
    data = context.model_dump()
    data.update(http_status=None, received_at=None, provider_request_id=None, transport_error=error)
    unknown = ModelWireContext.model_validate(data)
    receipt = normalize_transport_receipt(unknown, b"")
    assert receipt.outcome == "unknown" and receipt.received_at is None
    assert receipt.usage.input_tokens is None and receipt.usage.output_tokens is None
    assert receipt.cost.actual_amount is None
    with pytest.raises(ValueError, match="cannot_claim_response_bytes"):
        normalize_transport_receipt(unknown, b"not an actual response")


@pytest.mark.parametrize("status", [401, 429, 503])
def test_error_http_response_is_observed_but_not_declared_free_or_retry_safe(status: int) -> None:
    context, body = wire_fixture()
    receipt = normalize_transport_receipt(context.model_copy(update={"http_status": status}), body)
    assert receipt.outcome == "failed" and receipt.received_at == context.received_at
    assert receipt.cost.status == "unknown" and receipt.usage.output_tokens == 2
    assert receipt.error and receipt.error.category == (
        "permanent_dependency" if status == 401 else "transient_dependency"
    )


@pytest.mark.parametrize(
    "change",
    [
        "unknown_with_response",
        "http_without_received",
        "before_send",
        "after_observation",
        "other_tenant",
    ],
)
def test_capture_cannot_claim_inconsistent_identity_or_response_timing(change: str) -> None:
    context, _ = wire_fixture()
    data = context.model_dump()
    if change == "unknown_with_response":
        data.update(http_status=None, transport_error="timeout")
    elif change == "http_without_received":
        data["received_at"] = None
    elif change == "before_send":
        data["observed_at"] = context.send.sent_at.replace(year=2025)
    elif change == "after_observation":
        data["received_at"] = context.request.deadline
    else:
        data["send"]["tenant_id"] = "00000000-0000-0000-0000-000000000001"
    with pytest.raises(ValidationError):
        ModelWireContext.model_validate(data)


def test_malformed_response_does_not_fabricate_a_result() -> None:
    context, _ = wire_fixture()
    receipt = normalize_transport_receipt(context, b"untrusted-private-software-text")
    assert receipt.outcome == "failed" and receipt.actual_model is None and receipt.response is None
    assert receipt.error and receipt.error.reason_code == "wire.invalid_json"


def test_response_from_a_different_actual_model_is_a_dependency_failure() -> None:
    context, body = wire_fixture()
    data = json.loads(body)
    data["model"] = "another-model"
    receipt = normalize_transport_receipt(context, json.dumps(data).encode())
    assert receipt.error and receipt.error.reason_code == "model.actual_model_mismatch"
    assert receipt.error.category == "permanent_dependency" and receipt.cost.status == "unknown"
