"""Actual codec/producer composition with SQL, native, preparation and token doubles."""

import asyncio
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
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.model_observations import ModelObservationDocument
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.transport_receipt import ModelCandidateDecoder
from gridcrew_persistence.agent_decision_evidence import (
    KIND,
    RecordedAgentDecision,
    SqlAgentDecisionEvidence,
)
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_call_models import ModelCallStoredReceipt
from gridcrew_persistence.model_observations import VerifiedModelObservation
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture


async def test_consistent_observation_preserves_decision_bytes_with_one_transport_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt_id = await f.capture_receipt()
    reads: list[str] = []
    original_get = f.blobs.get_bytes_bounded

    def get(key: str, max_bytes: int) -> bytes:
        if "/model-observations/" in key:
            reads.append(key)
        return original_get(key, max_bytes)

    monkeypatch.setattr(f.blobs, "get_bytes_bounded", get)
    combined = f.proof.read_consistent_observation

    async def original_double_read(
        session: AsyncSession, request: ModelCallRequest, receipt: ModelCallReceipt
    ) -> VerifiedModelObservation:
        original = await f.proof.read_observation(session, request, receipt)
        await combined(session, request, receipt)
        return original

    with monkeypatch.context() as previous:
        previous.setattr(f.proof, "read_consistent_observation", original_double_read)
        original = await f.producer.record(f.prepared.request, f.call.id, receipt_id)
    assert len(reads) == 2
    decision = f.evidence[original.evidence.evidence_id]
    doc = AgentDecisionEvidenceDocument.model_validate(decision.verification_details)
    body = f.blobs.data[doc.object_key]
    evidence_count, writes = len(f.evidence), f.blobs.writes
    reads.clear()

    repeated = await f.producer.record(
        f.prepared.request, f.call.id, receipt_id, expected=original.evidence
    )
    assert repeated == original and len(reads) == 1
    assert f.blobs.data[doc.object_key] == body
    assert len(f.evidence) == evidence_count and f.blobs.writes == writes


@pytest.mark.parametrize("fault", ["missing", "too_many", "checksum", "conflicting_response"])
async def test_combined_observation_still_requires_unambiguous_committed_receipts(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    await f.capture_receipt()
    row = f.receipts[-1]
    receipt = ModelCallReceipt.model_validate(row.body)
    if fault == "missing":
        f.receipts.clear()
    else:
        other = (
            receipt.model_copy(update={"provider_request_id": "different-software-response"})
            if fault == "conflicting_response"
            else receipt
        )
        for _ in range(2 if fault == "too_many" else 1):
            f.receipts.append(
                ModelCallStoredReceipt(
                    id=uuid4(),
                    tenant_id=row.tenant_id,
                    call_id=row.call_id,
                    attempt_number=row.attempt_number,
                    body=other.model_dump(mode="json"),
                    checksum="f" * 64
                    if fault == "checksum"
                    else payload_checksum(other.model_dump(mode="json")),
                    created_at=row.created_at,
                )
            )
    count, writes = len(f.evidence), f.blobs.writes
    with pytest.raises(InvalidMutation):
        await f.proof.read_consistent_observation(
            cast(AsyncSession, f), f.prepared.request, receipt
        )
    assert len(f.evidence) == count and f.blobs.writes == writes


async def test_combined_observation_has_no_cross_read_transport_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    await f.capture_receipt()
    receipt = ModelCallReceipt.model_validate(f.receipts[-1].body)
    observed = await f.proof.read_consistent_observation(
        cast(AsyncSession, f), f.prepared.request, receipt
    )
    assert observed.body == f.body
    evidence = f.evidence[receipt.evidence_ids[0]]
    doc = ModelObservationDocument.model_validate(evidence.verification_details)
    data = f.blobs.data[doc.object_key]
    f.blobs.data[doc.object_key] = data[:-1] + bytes([data[-1] ^ 1])
    with pytest.raises(InvalidMutation):
        await f.proof.read_consistent_observation(
            cast(AsyncSession, f), f.prepared.request, receipt
        )


async def test_borrowed_decision_reader_retains_native_proof_and_requires_original_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt = await f.capture_receipt()
    original = await f.producer.record(f.prepared.request, f.call.id, receipt)
    sessions, evidence_count = f.producer._sessions, len(f.evidence)
    observed: list[AsyncSession] = []

    async def data_port(
        reader: SqlAgentDecisionEvidence, session: AsyncSession, *_: object, **kwargs: object
    ) -> RecordedAgentDecision:
        assert reader._read_only and kwargs["expected"] == original.evidence
        observed.append(session)
        return original

    monkeypatch.setattr(SqlAgentDecisionEvidence, "_record_in_session", data_port)
    async with AsyncSession() as session:
        with pytest.raises(InvalidMutation, match="active caller transaction"):
            f.producer.with_session(session)
        async with session.begin() as transaction:
            bound = f.producer.with_session(session)
            native = bound.with_native(f.d)
            assert native._bound_session is session
            assert native._bound_transaction is transaction and native._read_only
            for reader in (bound, native):
                with pytest.raises(InvalidMutation, match="exact existing"):
                    await reader.record(f.prepared.request, f.call.id, receipt)
                wrong = original.evidence.model_copy(update={"call_id": uuid4()})
                with pytest.raises(InvalidMutation, match="exact original"):
                    await reader.record(f.prepared.request, f.call.id, receipt, expected=wrong)
                assert (
                    await reader.record(
                        f.prepared.request, f.call.id, receipt, expected=original.evidence
                    )
                    is original
                )
            assert session.get_transaction() is transaction and transaction.is_active
        assert observed == [session, session]
    assert f.producer._sessions is sessions and not f.producer._read_only
    assert f.producer._bound_session is None and len(f.evidence) == evidence_count


@pytest.mark.parametrize("finish", ["commit", "rollback", "close"])
async def test_borrowed_reader_rejects_finished_or_replaced_root_transaction(
    monkeypatch: pytest.MonkeyPatch, finish: str
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt = await f.capture_receipt()
    original = await f.producer.record(f.prepared.request, f.call.id, receipt)
    async with AsyncSession() as session:
        transaction = await session.begin()
        bound = f.producer.with_session(session)
        await getattr(session, finish)()
        assert not transaction.is_active
        for replaced in (False, True):
            if replaced:
                await session.begin()
            with pytest.raises(InvalidMutation, match="no longer active"):
                await bound.record(
                    f.prepared.request, f.call.id, receipt, expected=original.evidence
                )
            with pytest.raises(InvalidMutation, match="no longer active"):
                bound.with_session(session)


async def test_borrowed_reader_rejects_root_transaction_ended_during_revalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt = await f.capture_receipt()
    original = await f.producer.record(f.prepared.request, f.call.id, receipt)

    async def data_port(
        _: SqlAgentDecisionEvidence, session: AsyncSession, *args: object, **kwargs: object
    ) -> RecordedAgentDecision:
        await session.rollback()
        return original

    monkeypatch.setattr(SqlAgentDecisionEvidence, "_record_in_session", data_port)
    async with AsyncSession() as session:
        await session.begin()
        bound = f.producer.with_session(session)
        with pytest.raises(InvalidMutation, match="no longer active"):
            await bound.record(f.prepared.request, f.call.id, receipt, expected=original.evidence)


async def test_parallel_borrowed_readers_do_not_share_transactions_or_mutate_producer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt = await f.capture_receipt()
    original = await f.producer.record(f.prepared.request, f.call.id, receipt)
    reached = asyncio.Event()
    observed: list[tuple[SqlAgentDecisionEvidence, AsyncSession]] = []

    async def data_port(
        reader: SqlAgentDecisionEvidence, session: AsyncSession, *args: object, **kwargs: object
    ) -> RecordedAgentDecision:
        observed.append((reader, session))
        if len(observed) == 2:
            reached.set()
        await asyncio.wait_for(reached.wait(), timeout=2)
        assert reader._bound_session is session
        return original

    monkeypatch.setattr(SqlAgentDecisionEvidence, "_record_in_session", data_port)

    async def read() -> None:
        async with AsyncSession() as session, session.begin():
            bound = f.producer.with_session(session).with_native(f.d)
            assert (
                await bound.record(
                    f.prepared.request, f.call.id, receipt, expected=original.evidence
                )
                is original
            )

    await asyncio.gather(read(), read())
    assert observed[0][0] is not observed[1][0] and observed[0][1] is not observed[1][1]
    assert f.producer._bound_session is None and not f.producer._read_only


async def test_borrowed_reader_rechecks_original_invalid_repair_source_without_new_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    receipt = await f.capture_receipt(content="not-json")
    original = await f.producer.record(f.prepared.request, f.call.id, receipt)
    count, writes = len(f.evidence), f.blobs.writes
    # Only the transaction lifetime is a double; all stored model/input/response checks run.
    async with AsyncSession() as transaction_owner, transaction_owner.begin():
        monkeypatch.setattr(f, "get_transaction", transaction_owner.get_transaction, raising=False)
        session = cast(AsyncSession, f)
        bound = f.producer.with_session(session).with_native(f.d)
        async with AsyncSession() as wrong, wrong.begin():
            with pytest.raises(InvalidMutation, match="no longer active"):
                await bound._record_in_session(
                    wrong, f.prepared.request, f.call.id, receipt, expected=original.evidence
                )
        doc = await bound.verify_invalid(session, f.prepared.request, original.evidence)
        assert doc.result == "invalid" and doc.reason_code == "agent.structure.invalid_json"
    assert len(f.evidence) == count and f.blobs.writes == writes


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
