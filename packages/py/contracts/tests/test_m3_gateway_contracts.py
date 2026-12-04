"""Descriptive call-shape tests, not live authorization, model or tool evidence."""

from decimal import Decimal

import pytest
from gridcrew_contracts.gateways import (
    CallCost,
    ModelCallReceipt,
    ModelCallRequest,
    TokenUsage,
    ToolCallReceipt,
    ToolCallRequest,
)
from pydantic import ValidationError


def unknown_model() -> dict[str, object]:
    return {
        "call_key": "software-test-1",
        "request_hash": "a" * 64,
        "attempt": 1,
        "outcome": "unknown",
        "provider_key": "synthetic.provider",
        "requested_target": "test-main",
        "usage": {},
        "cost": {"status": "unknown"},
        "error": {"category": "outcome_unknown", "reason_code": "receipt.unavailable"},
    }


def test_unknown_usage_and_fee_remain_unknown_through_json() -> None:
    receipt = ModelCallReceipt.model_validate(unknown_model())
    assert receipt.usage.input_tokens is None and receipt.usage.output_tokens is None
    assert receipt.cost.actual_amount is None and receipt.actual_model is None
    restored = ModelCallReceipt.model_validate_json(receipt.model_dump_json())
    assert restored == receipt
    assert restored.cost.status == "unknown"


def test_completed_model_requires_validated_response_evidence() -> None:
    payload = unknown_model()
    payload.update(outcome="completed", error=None)
    with pytest.raises(ValidationError, match="validated"):
        ModelCallReceipt.model_validate(payload)


def test_unknown_result_cannot_be_marked_validated() -> None:
    with pytest.raises(ValidationError, match="validated decision"):
        ModelCallReceipt.model_validate({**unknown_model(), "schema_validation": "valid"})


@pytest.mark.parametrize(
    "usage",
    [
        {"input_tokens": True},
        {"output_tokens": -1},
        {"input_tokens": "0"},
        {"input_tokens": 1, "cached_input_tokens": 2},
        {"output_tokens": 1, "reasoning_output_tokens": 2},
    ],
)
def test_usage_rejects_coercion_and_inconsistent_subsets(usage: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        TokenUsage.model_validate(usage)


@pytest.mark.parametrize(
    "cost",
    [
        {"status": "actual"},
        {"status": "unknown", "actual_amount": "0"},
        {"status": "estimated"},
        {"status": "actual", "currency": "CNY", "price_version": "v1", "actual_amount": "NaN"},
        {"status": "actual", "currency": "CNY", "price_version": "v1", "actual_amount": "-1"},
    ],
)
def test_fee_knowledge_and_finite_amount_are_required(cost: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CallCost.model_validate(cost)


def test_explicit_zero_is_distinct_from_unknown_and_cancelled_cost_is_preserved() -> None:
    zero = CallCost(
        status="actual", currency="CNY", price_version="test.v1", actual_amount=Decimal(0)
    )
    assert zero.actual_amount == Decimal(0)
    payload = unknown_model()
    payload.update(
        outcome="cancelled",
        cancelled_late=True,
        cost={
            "status": "actual",
            "currency": "CNY",
            "price_version": "test.v1",
            "actual_amount": "0.25",
        },
        error={"category": "cancelled", "reason_code": "late.response"},
    )
    assert ModelCallReceipt.model_validate(payload).cost.actual_amount == Decimal("0.25")


def test_tool_unknown_outcome_requires_a_real_reason_descriptor() -> None:
    payload = {
        "operation_id": "00000000-0000-0000-0000-000000000001",
        "request_hash": "a" * 64,
        "outcome": "unknown",
        "effect": "unknown",
        "supports_idempotency": False,
        "supports_receipt_query": False,
    }
    with pytest.raises(ValidationError, match="explicit unknown"):
        ToolCallReceipt.model_validate(payload)
    receipt = ToolCallReceipt.model_validate(
        {
            **payload,
            "error": {"category": "outcome_unknown", "reason_code": "transport.timeout"},
        }
    )
    assert receipt.result is None


def asset(kind: str) -> dict[str, object]:
    return {
        "kind": kind,
        "scope": {"tenant_id": "00000000-0000-0000-0000-000000000001"},
        "object_id": "00000000-0000-0000-0000-000000000002",
        "version": 1,
        "checksum": "a" * 64,
    }


def context() -> dict[str, object]:
    return {
        "scope": {"tenant_id": "00000000-0000-0000-0000-000000000001"},
        "owner_type": "task",
        "owner_id": "00000000-0000-0000-0000-000000000003",
        "release": asset("employee_release"),
        "purpose": "sandbox",
        "input_revision": 1,
        "input_digest": "a" * 64,
        "run_generation": 1,
        "logical_step": "test.step.1",
        "actor_principal_id": "00000000-0000-0000-0000-000000000004",
        "correlation_id": "00000000-0000-0000-0000-000000000005",
    }


def payload_reference() -> dict[str, object]:
    return {
        "artifact_id": "00000000-0000-0000-0000-000000000006",
        "artifact_version": 1,
        "checksum": "a" * 64,
    }


def model_request() -> dict[str, object]:
    return {
        "call_key": "software-test-1",
        "request_hash": "a" * 64,
        "context": context(),
        "policy": asset("model_policy"),
        "operation": "plan",
        "input_references": [payload_reference()],
        "output_contract": {"schema_key": "test.output", "schema_version": 1, "checksum": "a" * 64},
        "deadline": "2026-10-04T12:00:00Z",
        "max_input_tokens": 100,
        "max_output_tokens": 20,
        "budget_reservation_id": "00000000-0000-0000-0000-000000000007",
    }


def test_model_request_is_version_pinned_and_supplier_neutral() -> None:
    request = ModelCallRequest.model_validate(model_request())
    assert request.policy.version == 1
    assert ModelCallRequest.model_validate_json(request.model_dump_json()) == request
    with pytest.raises(ValidationError, match="Extra inputs"):
        ModelCallRequest.model_validate({**model_request(), "base_url": "https://invalid.example"})
    with pytest.raises(ValidationError, match="model_policy"):
        ModelCallRequest.model_validate({**model_request(), "policy": asset("tool")})
    with pytest.raises(ValidationError):
        ModelCallRequest.model_validate({**model_request(), "deadline": "2026-10-04T12:00:00"})


@pytest.mark.parametrize("version", [True, "1", 2])
def test_gateway_schema_version_is_not_coerced(version: object) -> None:
    with pytest.raises(ValidationError):
        ModelCallReceipt.model_validate({**unknown_model(), "schema_version": version})


def test_tool_request_requires_paired_approval_descriptors_for_write() -> None:
    payload = {
        "operation_id": "00000000-0000-0000-0000-000000000008",
        "request_hash": "a" * 64,
        "context": context(),
        "tool": asset("tool"),
        "connector": asset("connector"),
        "environment": asset("connector_environment"),
        "target": payload_reference(),
        "parameters": payload_reference(),
        "effect": "read",
        "deadline": "2026-10-04T12:00:00Z",
    }
    request = ToolCallRequest.model_validate(payload)
    assert request.approval_id is None
    with pytest.raises(ValidationError, match="approval"):
        ToolCallRequest.model_validate({**payload, "effect": "write"})
    with pytest.raises(ValidationError, match="together"):
        ToolCallRequest.model_validate({**payload, "approval_subject_digest": "a" * 64})
    write = ToolCallRequest.model_validate(
        {
            **payload,
            "effect": "write",
            "approval_id": "00000000-0000-0000-0000-000000000009",
            "approval_subject_digest": "a" * 64,
        }
    )
    assert write.effect == "write"  # Shape only, no approval is resolved or executed here.
