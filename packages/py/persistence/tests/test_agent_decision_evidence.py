"""Actual codec/producer composition with SQL, native, preparation and token doubles."""

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.agent_decisions import AgentDecisionChecker
from gridcrew_contracts.agent_evidence import (
    AgentDecisionEvidenceDocument,
)
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.model_observations import ModelObservationDocument
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument
from gridcrew_model_gateway.transport_receipt import ModelCandidateDecoder
from gridcrew_persistence.agent_decision_evidence import KIND, SqlAgentDecisionEvidence
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture


async def test_actual_stored_input_and_response_produce_private_decision_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    result = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert result.evidence.result == "checked_candidate" and result.checked is not None
    row = f.evidence[result.evidence.evidence_id]
    assert row.source_kind == KIND and row.verification_status == "verified"
    doc = AgentDecisionEvidenceDocument.model_validate(row.verification_details)
    bundle = json.loads(f.blobs.data[doc.object_key])
    assert json.loads(base64.b64decode(bundle["candidate_b64"])) == f.d.decision
    assert bundle["parsed_decision"] == result.checked.proposal.model_dump(mode="json")
    assert "goal_summary" not in json.dumps(row.verification_details)
    assert f.call.state == "received" and len(f.receipts) == 1
    repeated = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert repeated.evidence == result.evidence
    assert len([row for row in f.evidence.values() if row.source_kind == KIND]) == 1


async def test_capture_and_validation_never_read_provider_credential_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)

    def forbidden(_: SecretStr) -> str:
        raise AssertionError("credential getter must not be read for evidence validation")

    monkeypatch.setattr(SecretStr, "get_secret_value", forbidden)
    receipt_id = await f.capture_receipt()
    result = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert result.evidence.result == "checked_candidate"


async def test_changed_handler_count_creates_new_validation_without_resending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    first = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    contracts = tuple(replace(c, tool_operations=2) for c in f.d.contracts)
    checker = AgentDecisionChecker(
        f.d.checker._registry,
        f.d.checker._policies,
        f.d.checker._artifacts,
        f.d,
        contracts,
        f.d.checker._deployment,
    )
    producer = SqlAgentDecisionEvidence(
        cast(async_sessionmaker[AsyncSession], f),
        cast(SqlTaskModelBudgetAdmission, f),
        f.execution,
        f.authorization,
        f.collector,
        checker,
        f.proof,
        f.inputs,
        ModelCandidateDecoder(),
        f.blobs,
        environment="test",
    )
    second = await producer.record(f.prepared.request, f.call.id, receipt_id)
    assert first.evidence.evidence_id != second.evidence.evidence_id
    assert second.checked is not None and second.checked.planned_tool_operations == 2
    assert len(f.receipts) == 1 and f.call.attempt_count == 1


@pytest.mark.parametrize(
    "content,reason",
    [
        ("not-json", "agent.structure.invalid_json"),
        ('{"approved":true}', "agent.structure.schema_validation"),
        ('{"x":1,"x":2}', "agent.structure.duplicate_key"),
    ],
)
async def test_invalid_text_keeps_original_bytes_and_reason_without_a_checked_decision(
    monkeypatch: pytest.MonkeyPatch,
    content: str,
    reason: str,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt(content=content)
    result = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert result.checked is None and result.evidence.result == "invalid"
    assert result.evidence.reason_code == reason
    doc = AgentDecisionEvidenceDocument.model_validate(
        f.evidence[result.evidence.evidence_id].verification_details
    )
    bundle = json.loads(f.blobs.data[doc.object_key])
    assert base64.b64decode(bundle["candidate_b64"]).decode() == content
    assert bundle["parsed_decision"] is None and doc.requires_approval is None
    assert f.receipts[-1].body["outcome"] == "failed" and len(f.receipts) == 1


async def test_semantic_failure_records_bounded_reason_not_model_invented_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    f.d.decision["identity"]["input_digest"] = "f" * 64
    receipt_id = await f.capture_receipt()
    result = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert result.checked is None and result.evidence.reason_code == "agent.context_mismatch"


@pytest.mark.parametrize(
    "change",
    ["receipt_id", "call", "receipt_hash", "receipt_tenant", "request", "operation", "release"],
)
async def test_caller_or_stored_binding_mismatch_never_creates_decision_evidence(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    request = f.prepared.request
    call_id = f.call.id
    if change == "receipt_id":
        receipt_id = uuid4()
    elif change == "call":
        call_id = uuid4()
    elif change == "receipt_hash":
        f.receipts[-1].checksum = "f" * 64
    elif change == "receipt_tenant":
        f.receipts[-1].tenant_id = uuid4()
    elif change == "request":
        request = request.model_copy(update={"request_hash": "f" * 64})
    elif change == "operation":
        f.operation.request_hash = "f" * 64
    else:
        f.release.checksum = "f" * 64
    count = len(f.evidence)
    with pytest.raises((InvalidMutation, ResourceNotFound)):
        await f.producer.record(request, call_id, receipt_id)
    assert len(f.evidence) == count


@pytest.mark.parametrize(
    "change", ["original", "original_read", "collector", "native", "closed", "generation", "legacy"]
)
async def test_current_permission_execution_and_input_are_required(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    if change == "original":
        f.deny_original = True
    elif change == "original_read":
        f.original_grants = ()
    elif change == "collector":
        f.grants = ()
    elif change == "native":
        f.cancel_on = 1
    elif change == "closed":
        f.run.close_status = "completed"
    elif change == "generation":
        f.chain.current_generation += 1
    else:
        f.binding.input_evidence_id = None
    count = len(f.evidence)
    with pytest.raises((AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected)):
        await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert len(f.evidence) == count


@pytest.mark.parametrize("change", ["response_bytes", "input_bytes", "input_hash", "response_doc"])
async def test_raw_input_and_response_are_reverified_before_checking_candidate(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    receipt = ModelCallReceipt.model_validate(f.receipts[-1].body)
    observed = f.evidence[receipt.evidence_ids[0]]
    if change == "response_bytes":
        key = ModelObservationDocument.model_validate(observed.verification_details).object_key
        data = f.blobs.data[key]
        f.blobs.data[key] = data[:-1] + bytes([data[-1] ^ 1])
    elif change == "input_bytes":
        assert f.binding.input_evidence_id is not None
        row = f.evidence[f.binding.input_evidence_id]
        key = ModelInputEnvelopeDocument.model_validate(row.verification_details).object_key
        data = f.blobs.data[key]
        f.blobs.data[key] = data[:-1] + bytes([data[-1] ^ 1])
    elif change == "input_hash":
        f.binding.input_evidence_checksum = "f" * 64
    else:
        observed.checksum = "f" * 64
    with pytest.raises(InvalidMutation):
        await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert not any(row.source_kind == KIND for row in f.evidence.values())


@pytest.mark.parametrize("change", ["original", "collector", "cancel", "storage"])
async def test_revoke_cancel_or_corrupt_during_decision_storage_does_not_persist_validation(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    original = f.blobs.put_bytes

    def put(key: str, payload: bytes, *, media_type: str, checksum: str | None = None) -> None:
        original(key, payload, media_type=media_type, checksum=checksum)
        if "/agent-decisions/" in key:
            if change == "original":
                f.deny_original = True
            elif change == "collector":
                f.grants = ()
            elif change == "cancel":
                f.cancel_on = 2
            else:
                f.blobs.data[key] = b"wrong"

    monkeypatch.setattr(f.blobs, "put_bytes", put)
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert not any(row.source_kind == KIND for row in f.evidence.values())


@pytest.mark.parametrize("change", ["metadata", "raw_bytes", "scope", "time"])
async def test_repeated_validation_does_not_overwrite_tampered_previous_evidence(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    result = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    row = f.evidence[result.evidence.evidence_id]
    doc = AgentDecisionEvidenceDocument.model_validate(row.verification_details)
    if change == "metadata":
        row.checksum = "f" * 64
    elif change == "raw_bytes":
        f.blobs.data[doc.object_key] = b"wrong"
    elif change == "scope":
        row.workspace_id = uuid4()
    else:
        row.verification_details["checked_at"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    with pytest.raises((InvalidMutation, IdempotencyConflict)):
        await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert len([row for row in f.evidence.values() if row.source_kind == KIND]) == 1
