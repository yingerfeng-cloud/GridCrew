"""Usage/estimate production with explicit account/SQL/blob boundaries; no real model billing."""

import json
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Self, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_api.private_evidence import public_evidence_details
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_contracts.model_usage import USAGE_KIND, ModelUsageEstimateDocument
from gridcrew_domain.model_prices import estimate_observed_usage
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.model_charges import charge_document
from gridcrew_persistence.models import AuditEvent, Evidence, OutboxEvent
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_cognitive_composition import closed_composition
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_usage import UsageFixture


def usage_row(f: UsageFixture) -> Evidence:
    return next(e for e in f.evidence.values() if e.source_kind == USAGE_KIND)


def public(row: Evidence) -> dict[str, object]:
    value = {f.name: getattr(row, f.name) for f in fields(EvidenceRecord)}
    return public_evidence_details(EvidenceRecord(**value))


async def test_actual_response_and_pinned_quote_append_estimate_without_actual_charge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = UsageFixture(monkeypatch)
    body = json.loads(f.body)
    body["usage"] = {
        "prompt_tokens": 20,
        "completion_tokens": 10,
        "total_tokens": 30,
        "prompt_tokens_details": {"cached_tokens": 4},
        "completion_tokens_details": {"reasoning_tokens": 3},
    }
    f.body = json.dumps(body).encode()
    receipt = await f.record()
    row = usage_row(f)
    doc = ModelUsageEstimateDocument.model_validate(row.verification_details)
    assert doc.status == "estimated" and doc.estimated_amount_cny == Decimal("0.00004000")
    assert doc.actual_amount_cny is None and doc.actual_cost_status == "unknown"
    assert doc.usage.cached_input_tokens == 4 and doc.usage.reasoning_output_tokens == 3
    assert receipt.cost.status == "unknown" and receipt.cost.actual_amount is None
    assert len(receipt.evidence_ids) == 1 and receipt.evidence_ids[0] == doc.observation_evidence_id
    assert len(f.usage_events) == 2 and isinstance(f.usage_events[0], AuditEvent)
    assert f.usage_events[0].action == "model_call:usage_estimated"
    before = len(f.evidence), len(f.audit), len(f.usage_events)
    assert await f.record() == receipt
    assert before == (len(f.evidence), len(f.audit), len(f.usage_events))
    assert f.reservation.state == "held" and f.reservation.sent_at is not None
    with pytest.raises(InvalidMutation):
        charge_document(row)


@pytest.mark.parametrize("mode", ["response", "totals", "partial", "preparation", "quote", "zero"])
async def test_missing_cost_basis_never_becomes_actual_zero(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    f = UsageFixture(monkeypatch)
    wire = json.loads(f.body)
    if mode == "response":
        f.context = f.context.model_copy(
            update={
                "http_status": None,
                "received_at": None,
                "provider_request_id": None,
                "transport_error": "timeout",
            }
        )
        f.body = b""
    elif mode in {"totals", "partial", "zero"}:
        wire["usage"] = (
            {}
            if mode == "totals"
            else {"prompt_tokens": 0}
            if mode == "partial"
            else {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        )
        f.body = json.dumps(wire).encode()
    elif mode == "preparation":
        f.operation = None
    else:
        del f.evidence[f.pins[0].price_evidence_id]
    await f.record()
    doc = ModelUsageEstimateDocument.model_validate(usage_row(f).verification_details)
    assert doc.actual_cost_status == "unknown" and doc.actual_amount_cny is None
    if mode == "zero":
        assert doc.status == "estimated" and doc.estimated_amount_cny == 0
    else:
        assert doc.status == "unknown" and doc.estimated_amount_cny is None


@pytest.mark.parametrize(
    "change", ["scope", "digest", "version", "quote_target", "expiry", "preparation"]
)
async def test_invalid_quote_cannot_produce_estimate_but_original_response_is_preserved(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = UsageFixture(monkeypatch)
    row = f.evidence[f.pins[0].price_evidence_id]
    if change == "scope":
        row.workspace_id = uuid4()
    elif change == "digest":
        row.checksum = "f" * 64
    elif change == "version":
        row.service_or_model_version = "foreign-model"
    elif change == "quote_target":
        row.verification_details = {**row.verification_details, "target": {}}
    elif change == "expiry":
        row.verification_details = {
            **row.verification_details,
            "expires_at": f.context.send.sent_at.isoformat(),
        }
    else:
        assert f.operation is not None
        f.operation.result_digest = "f" * 64
    receipt = await f.record()
    doc = ModelUsageEstimateDocument.model_validate(usage_row(f).verification_details)
    assert doc.status == "unknown" and doc.estimated_amount_cny is None
    assert doc.reason_code in {"usage.quote_invalid", "usage.preparation_invalid"}
    assert f.evidence[receipt.evidence_ids[0]].verification_status == "verified"


async def test_expired_now_quote_remains_valid_for_original_send_and_late_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = UsageFixture(monkeypatch)

    class LaterClock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Self:
            return cls.fromtimestamp((datetime.now(UTC) + timedelta(hours=2)).timestamp(), tz=tz)

    monkeypatch.setattr("gridcrew_persistence.model_observations.datetime", LaterClock)
    await f.record()
    assert (
        ModelUsageEstimateDocument.model_validate(usage_row(f).verification_details).status
        == "estimated"
    )


@pytest.mark.parametrize("field", ["input", "output"])
async def test_over_limit_response_usage_is_recorded_with_unknown_cost(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    f = UsageFixture(monkeypatch)
    wire = json.loads(f.body)
    wire["usage"] = {
        "prompt_tokens": 8001 if field == "input" else 1,
        "completion_tokens": 2001 if field == "output" else 1,
    }
    f.body = json.dumps(wire).encode()
    await f.record()
    doc = ModelUsageEstimateDocument.model_validate(usage_row(f).verification_details)
    assert doc.status == "unknown" and doc.reason_code == "usage.limit_exceeded"


@pytest.mark.parametrize("model", [AuditEvent, OutboxEvent])
async def test_response_and_usage_facts_rollback_together_on_append_failure(
    monkeypatch: pytest.MonkeyPatch,
    model: type[object],
) -> None:
    f = UsageFixture(monkeypatch)
    before = len(f.evidence), len(f.audit), len(f.usage_events)
    f.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.usage\.transaction"):
        await f.record()
    assert before == (len(f.evidence), len(f.audit), len(f.usage_events))
    assert f.blobs.writes == 1  # Unreferenced bytes are not a published response fact.


async def test_replay_does_not_repair_damaged_usage_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = UsageFixture(monkeypatch)
    await f.record()
    usage_row(f).checksum = "f" * 64
    with pytest.raises(IdempotencyConflict):
        await f.record()


async def test_collection_revocation_refuses_usage_write(monkeypatch: pytest.MonkeyPatch) -> None:
    f = UsageFixture(monkeypatch)
    f.grants = ()
    with pytest.raises(AuthorizationDenied):
        await f.record()
    assert not any(e.source_kind == USAGE_KIND for e in f.evidence.values())


async def test_public_details_filter_quote_credentials_and_fail_closed_on_bad_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = UsageFixture(monkeypatch)
    await f.record()
    row = usage_row(f)
    row.correlation_id, row.trace_id = "synthetic-usage", "synthetic-usage"
    details = public(row)
    assert details["status"] == "estimated" and details["actual_cost_status"] == "unknown"
    assert (
        "target" not in details
        and "quote_pin" not in details
        and "collector_principal_id" not in details
    )
    assert "credential" not in json.dumps(details)
    row.verification_details = {"private_body": "must not be exposed"}
    assert public(row) == {"details_status": "unavailable"}


async def test_factory_collects_late_usage_with_closed_inventory_and_no_new_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        result = await BoundedCognitiveRuntime(f.gateway, f.producer).run(f.prepared.request)
        assert result.invocation.receipt_id is not None
        receipt = next(r for r in f.receipts if r.id == result.invocation.receipt_id)
        from gridcrew_contracts.gateways import ModelCallReceipt
        from temporalio.client import Client

        observed = await f.proof.read_observation(
            cast(AsyncSession, f), f.prepared.request, ModelCallReceipt.model_validate(receipt.body)
        )
        graph = closed_composition(monkeypatch, f, cast(Client, None), native_double=True)
        source = cast(SqlAgentDecisionEvidence, graph._runtime._decisions)._observations
        assert source._usage is not None
        f.deny_original = True
        await source.record(observed.context, observed.body)
        assert f.posts == 1 and any(e.source_kind == USAGE_KIND for e in f.evidence.values())
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("field", ["input", "output"])
async def test_gateway_never_applies_decision_from_over_limit_observed_usage(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        wire = json.loads(f.body)
        wire["usage"] = {
            "prompt_tokens": 8001 if field == "input" else 1,
            "completion_tokens": 2001 if field == "output" else 1,
        }
        f.body = json.dumps(wire).encode()
        validate = AsyncMock(wraps=f.producer.validate)
        monkeypatch.setattr(f.producer, "validate", validate)
        runtime = BoundedCognitiveRuntime(f.gateway, f.producer)
        first = await runtime.run(f.prepared.request)
        assert (
            first.invocation.state == "failed"
            and first.invocation.reason_code == "model.usage_limit_exceeded"
        )
        assert first.decision is None and await runtime.run(f.prepared.request) == first
        validate.assert_not_awaited()
        assert f.posts == 1
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("value,expected", [(0, "0"), (1, "0.00000001"), (8000, "0.00000001")])
def test_usage_estimate_exact_decimal_quantum(value: int, expected: str) -> None:
    assert estimate_observed_usage(
        input_tokens=value,
        output_tokens=0,
        input_rate=Decimal("0.00000001"),
        output_rate=Decimal("0.00000001"),
    ) == Decimal(expected)


@pytest.mark.parametrize(
    "field,value",
    [
        ("input_tokens", True),
        ("input_tokens", -1),
        ("input_tokens", 8001),
        ("output_tokens", 4097),
        ("input_rate", Decimal("NaN")),
        ("input_rate", 0.5),
    ],
)
def test_unknown_unbounded_or_float_values_cannot_create_estimate(
    field: str, value: object
) -> None:
    data: dict[str, Any] = dict(
        input_tokens=1, output_tokens=1, input_rate=Decimal("1"), output_rate=Decimal("1")
    )
    with pytest.raises(ValueError):
        estimate_observed_usage(**{**data, field: value})
