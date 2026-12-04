"""Actual owned loopback HTTP and production publication; native/SQL/blob are doubles."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload, ArtifactStorageUnavailable
from gridcrew_application.task_document_tools import DocumentToolDispatchPending
from gridcrew_contracts.capability_results import CAPABILITY_RESULT_KIND, CapabilityResultDocument
from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_contracts.tool_authorizations import TOOL_AUTHORIZATION_KIND
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.models import ArtifactEvidenceLink, AuditEvent, Evidence, OutboxEvent

from tests.fixtures.m3_document_results import document_result_fixture
from tests.integration.m3_document_service import SHA, Service
from tests.integration.m3_document_service import service as service

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("nested", [False, True])
async def test_real_http_publication_preserves_wire_and_reuses_completed_original_attempt(
    monkeypatch: pytest.MonkeyPatch, service: Service, nested: bool
) -> None:
    f, publisher, gateway = await document_result_fixture(
        monkeypatch, service.origin, SHA, nested=nested
    )
    receipt = await gateway.execute_and_publish(f.request, publisher)
    rows = f.f.f.rows
    result = CapabilityResultDocument.model_validate(rows[ToolCallResult][0].body)
    proof = DocumentTransportDocument.model_validate(rows[DocumentTransportRecord][0].body)
    version = f.store.versions[proof.raw.artifact_id, proof.raw.artifact_version]
    raw = f.blobs.data[version.object_key][0]
    assert DocumentReadOutput.model_validate_json(raw) == await f.outputs.read_result(
        f.request, receipt
    )
    assert proof.raw != result.output and proof.server_receipt_id is not None
    assert len(f.store.uploads) == len(rows[ArtifactEvidenceLink]) == 2
    assert len(rows[DocumentTransportRecord]) == 1
    assert len(rows[Evidence]) == 2
    assert {row.source_kind for row in rows[Evidence]} == {
        TOOL_AUTHORIZATION_KIND,
        CAPABILITY_RESULT_KIND,
    }
    assert rows[AuditEvent][-1].object_id == receipt.evidence_id
    assert rows[OutboxEvent][-1].aggregate_id == receipt.evidence_id
    assert all(limit is not None for _, limit in f.blobs.reads)
    f.f.f.native_number = 2
    if isinstance(f.request, TaskAgentNestedToolRequest):
        await f.attempts.admit(f.request.parent)
    assert await gateway.execute_and_publish(f.request, publisher) == receipt
    assert len(service.journal) == len(rows[ToolCallAttempt]) == 1
    assert len(rows[ToolCallResult]) == len(rows[DocumentToolDispatchRecord]) == 1


async def test_capture_retry_keeps_original_response_and_one_atomic_fact_graph(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    observation = await gateway.execute(f.request)
    first = await publisher.capture(observation)
    before = {model: len(rows) for model, rows in f.f.f.rows.items()}
    assert await publisher.capture(observation) == first
    assert before == {model: len(rows) for model, rows in f.f.f.rows.items()}
    proof = DocumentTransportDocument.model_validate(f.f.f.rows[DocumentTransportRecord][0].body)
    version = f.store.versions[proof.raw.artifact_id, proof.raw.artifact_version]
    assert f.blobs.data[version.object_key][0] == observation.raw_response
    assert len(f.store.uploads) == 2 and len(service.journal) == 1


@pytest.mark.parametrize(
    "model",
    [
        Evidence,
        ArtifactEvidenceLink,
        ToolCallResult,
        DocumentTransportRecord,
        AuditEvent,
        OutboxEvent,
    ],
)
async def test_failed_final_transaction_has_no_partial_result_or_http_proof(
    monkeypatch: pytest.MonkeyPatch, service: Service, model: type[object]
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    observation = await gateway.execute(f.request)
    audit, outbox = len(f.f.f.rows[AuditEvent]), len(f.f.f.rows[OutboxEvent])
    f.f.f.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.transaction"):
        await publisher.capture(observation)
    assert len(f.store.uploads) == 2
    assert not any(
        f.f.f.rows.get(m) for m in (ArtifactEvidenceLink, ToolCallResult, DocumentTransportRecord)
    )
    assert [row.source_kind for row in f.f.f.rows[Evidence]] == [TOOL_AUTHORIZATION_KIND]
    assert len(f.f.f.rows[AuditEvent]) == audit and len(f.f.f.rows[OutboxEvent]) == outbox
    f.f.f.fail_on = None
    with pytest.raises(DocumentToolDispatchPending):
        await gateway.execute_and_publish(f.request, publisher)
    await publisher.capture(observation)
    assert len(f.f.f.rows[DocumentTransportRecord]) == len(f.f.f.rows[ToolCallResult]) == 1
    assert len(service.journal) == 1 and len(f.store.uploads) == 2


@pytest.mark.parametrize("change", ["owner", "raw", "output", "time", "dispatch", "collector"])
async def test_unrelated_observation_is_rejected_before_upload(
    monkeypatch: pytest.MonkeyPatch, service: Service, change: str
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    observation = await gateway.execute(f.request)
    if change == "owner":
        observation = replace(
            observation, dispatch=replace(observation.dispatch, owner_token=uuid4())
        )
    elif change == "raw":
        observation = replace(observation, raw_response=b"{}")
    elif change == "output":
        observation = replace(
            observation, output=observation.output.model_copy(update={"receipt_id": uuid4()})
        )
    elif change == "time":
        observation = replace(
            observation,
            observed_at=observation.dispatch.document.dispatched_at - timedelta(seconds=1),
        )
    elif change == "dispatch":
        f.f.f.rows[DocumentToolDispatchRecord][0].checksum = "f" * 64
    else:
        publisher._collector = observation.dispatch.subject
    with pytest.raises((InvalidMutation, IdempotencyConflict, AuthorizationDenied)):
        await publisher.capture(observation)
    assert not f.store.uploads and not f.f.f.rows.get(ToolCallResult)


async def test_late_response_is_recorded_without_advancing_cancelled_task(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    observation = await gateway.execute(f.request)
    f.f.f.deny_native = True
    f.f.f.f.original_grants = (f.f.f.f.original_policy,)
    before = f.f.f.f.task.version, f.f.f.f.task.input_digest
    await publisher.capture(observation)
    assert (f.f.f.f.task.version, f.f.f.f.task.input_digest) == before
    with pytest.raises((AuthorizationDenied, ModelExecutionProofRejected)):
        await publisher.reuse(f.request)
    assert len(f.f.f.rows[DocumentTransportRecord]) == len(service.journal) == 1


@pytest.mark.parametrize(
    "change",
    [
        "proof",
        "receipt",
        "raw_link",
        "raw_relation",
        "raw_bytes",
        "dispatch",
        "environment",
        "permission",
    ],
)
async def test_known_result_requires_current_complete_http_proof_without_resending(
    monkeypatch: pytest.MonkeyPatch, service: Service, change: str
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    await gateway.execute_and_publish(f.request, publisher)
    record = f.f.f.rows[DocumentTransportRecord][0]
    proof = DocumentTransportDocument.model_validate(record.body)
    if change == "proof":
        f.f.f.rows[DocumentTransportRecord] = []
    elif change == "receipt":
        record.body = {**record.body, "server_receipt_id": str(uuid4())}
    elif change == "raw_link":
        next(
            r for r in f.f.f.rows[ArtifactEvidenceLink] if r.id == proof.raw_link_id
        ).status = "revoked"
    elif change == "raw_bytes":
        v = f.store.versions[proof.raw.artifact_id, proof.raw.artifact_version]
        f.blobs.data[v.object_key] = b"{}", "application/json"
    elif change == "raw_relation":
        next(
            r for r in f.f.f.rows[ArtifactEvidenceLink] if r.id == proof.raw_link_id
        ).relation_type = "attachment"
    elif change == "dispatch":
        f.f.f.rows[DocumentToolDispatchRecord] = []
    elif change == "environment":
        f.f.environments.get_version.return_value = replace(
            f.f.environments.get_version.return_value,
            object=replace(f.f.environments.get_version.return_value.object, status="disabled"),
        )
    else:
        f.f.f.f.original_grants = (f.f.f.f.original_policy,)
    with pytest.raises((InvalidMutation, AuthorizationDenied, ArtifactStorageUnavailable)):
        await gateway.execute_and_publish(f.request, publisher)
    assert len(service.journal) == len(f.f.f.rows[ToolCallAttempt]) == 1


async def test_collector_revoked_during_raw_read_rolls_back_entire_publication(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    observation = await gateway.execute(f.request)
    read = publisher._bytes
    count = 0

    async def revoke(*args: object) -> None:
        nonlocal count
        await read(*args)  # type: ignore[arg-type]
        count += 1
        if count == 2:
            f.f.f.f.grants = ()

    monkeypatch.setattr(publisher, "_bytes", revoke)
    with pytest.raises(AuthorizationDenied):
        await publisher.capture(observation)
    assert not f.f.f.rows.get(ToolCallResult) and not f.f.f.rows.get(DocumentTransportRecord)


@pytest.mark.parametrize("change", ["raw_link", "proof"])
async def test_repeated_capture_does_not_repair_revoked_or_missing_original_proof(
    monkeypatch: pytest.MonkeyPatch, service: Service, change: str
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    observation = await gateway.execute(f.request)
    await publisher.capture(observation)
    proof = DocumentTransportDocument.model_validate(f.f.f.rows[DocumentTransportRecord][0].body)
    if change == "raw_link":
        next(
            r for r in f.f.f.rows[ArtifactEvidenceLink] if r.id == proof.raw_link_id
        ).status = "revoked"
    else:
        f.f.f.rows[DocumentTransportRecord] = []
    with pytest.raises(IdempotencyConflict):
        await publisher.capture(observation)
    assert len(service.journal) == 1 and len(f.store.uploads) == 2


async def test_final_collector_recheck_covers_raw_proof_written_in_same_transaction(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    observation = await gateway.execute(f.request)
    check = publisher._collector_context

    async def revoke(*args: object, **kwargs: object) -> object:
        if f.f.f.rows.get(DocumentTransportRecord):
            f.f.f.f.grants = ()
        return await check(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(publisher, "_collector_context", revoke)
    with pytest.raises(AuthorizationDenied):
        await publisher.capture(observation)
    assert not any(
        f.f.f.rows.get(m) for m in (ArtifactEvidenceLink, ToolCallResult, DocumentTransportRecord)
    )
    assert [row.source_kind for row in f.f.f.rows[Evidence]] == [TOOL_AUTHORIZATION_KIND]


async def test_current_source_is_rechecked_after_new_publication_before_receipt_return(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    from gridcrew_application.task_document_tools import DocumentToolObservation
    from gridcrew_contracts.task_agent import TaskAgentReceipt

    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    capture = publisher.capture

    async def revoke(observation: DocumentToolObservation) -> TaskAgentReceipt:
        receipt = await capture(observation)
        f.f.f.deny_native = True
        return receipt

    monkeypatch.setattr(publisher, "capture", revoke)
    with pytest.raises(ModelExecutionProofRejected):
        await gateway.execute_and_publish(f.request, publisher)
    assert len(f.f.f.rows[DocumentTransportRecord]) == len(service.journal) == 1


async def test_environment_change_during_raw_read_is_denied_before_reusing_receipt(
    monkeypatch: pytest.MonkeyPatch, service: Service
) -> None:
    f, publisher, gateway = await document_result_fixture(monkeypatch, service.origin, SHA)
    await gateway.execute_and_publish(f.request, publisher)
    proof = DocumentTransportDocument.model_validate(f.f.f.rows[DocumentTransportRecord][0].body)
    download = f.artifacts.download_bounded

    async def change(*args: object, **kwargs: object) -> ArtifactDownload:
        value = await download(*args, **kwargs)  # type: ignore[arg-type]
        if value.checksum == proof.raw.checksum:
            current = f.f.environments.get_version.return_value
            f.f.environments.get_version.return_value = replace(
                current, object=replace(current.object, status="disabled")
            )
        return value

    monkeypatch.setattr(f.artifacts, "download_bounded", change)
    with pytest.raises(InvalidMutation, match="current environment"):
        await gateway.execute_and_publish(f.request, publisher)
    assert len(service.journal) == len(f.f.f.rows[ToolCallAttempt]) == 1
