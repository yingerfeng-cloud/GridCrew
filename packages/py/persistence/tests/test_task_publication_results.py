"""Actual File Skill/result and approved publication; SQL/native/blob/HTTP are ports."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_api.app import _evidence_view
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable, EvidenceRecord
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument
from gridcrew_contracts.task_publication_results import TaskPublicationResultDocument
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.models import ArtifactEvidenceLink, AuditEvent, Evidence, OutboxEvent
from gridcrew_persistence.task_publication_dispatches import BoundPublicationWriteAuthority
from gridcrew_persistence.tool_operation_budget import used_tool_operations
from gridcrew_tool_gateway import document_publications as gateway_module
from gridcrew_tool_gateway.document_publications import (
    DocumentPublicationGateway,
    PublicationOutcomeUnknown,
)

from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.fixtures.m3_publication_transport import ServiceTransportDouble


async def result_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # type: ignore[no-untyped-def]
    f = await PublicationExecutionFixture.create(monkeypatch)
    transport = ServiceTransportDouble(tmp_path / "result-service")
    monkeypatch.setattr(gateway_module, "_http", transport)
    await f.p.executor.execute(f.p.request)
    await f.approved()
    return f, transport


async def test_actual_preceding_skill_publication_result_and_final_delivery(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f, transport = await result_fixture(monkeypatch, tmp_path)
    rows = f.database.rows
    assert len(rows[ToolCallResult]) == len(rows[SkillRunResult]) == 1
    assert len(rows[ToolCallAttempt]) == len(rows[SkillAttempt]) == 1
    before = f.base.task.version, f.base.task.input_digest
    receipt = await f.executor.execute(f.request)
    assert transport.phases == ["preview", "lookup", "write"]
    root = next(r for r in rows[ToolCall] if r.id == receipt.execution_id)
    evidence = next(r for r in rows[Evidence] if r.id == receipt.evidence_id)
    document = TaskPublicationResultDocument.model_validate(evidence.verification_details)
    assert document.task_receipt() == receipt and document.registration_id == root.id
    assert document.collector_principal_id != root.created_by
    assert len([r for r in rows[ArtifactEvidenceLink] if r.evidence_id == evidence.id]) == 2
    assert len(rows[ToolCallAttempt]) == 1  # Physical publication sends use their own records.
    c = f.request.decision.inputs.context
    assert await used_tool_operations(f.database, c.scope.tenant_id, c.owner_id) == 4
    assert (f.base.task.version, f.base.task.input_digest) == before
    counts, uploads = {m: len(rs) for m, rs in rows.items()}, len(f.p.metadata.uploads)
    assert await f.executor.execute(f.request) == receipt
    assert {m: len(rs) for m, rs in rows.items()} == counts
    assert len(f.p.metadata.uploads) == uploads
    publisher = f.delivery(receipt)
    # Delivery proves its own Activity. It must not invoke the step verifier.
    f.f.native.denied = True
    delivered = await publisher.deliver(f.delivery_request)
    version = f.p.metadata.versions[delivered.output_artifact_id, delivered.output_artifact_version]
    manifest = TaskAgentDeliveryDocument.model_validate_json(f.p.blobs.data[version.object_key][0])
    published = next(r for r in manifest.results if r.receipt.step_key == "publish")
    assert published.result.kind == "document_publication"
    assert published.result.facts == document.receipt
    assert transport.phases == ["preview", "lookup", "write"]


async def test_publication_result_batches_every_resource_and_both_policy_groups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from gridcrew_persistence import publication_result_reader
    from gridcrew_persistence.selected_permissions import require_selected_permission_sets

    f, transport = await result_fixture(monkeypatch, tmp_path)
    receipt = await f.executor.execute(f.request)
    document = TaskPublicationResultDocument.model_validate(
        f.base.evidence[receipt.evidence_id].verification_details
    )
    actual = require_selected_permission_sets
    calls: list[Any] = []

    async def grouped(
        session: Any, authorization: Any, subject: Any, groups: Any, targets: Any
    ) -> Any:
        calls.append((groups, targets))
        return await actual(session, authorization, subject, groups, targets)

    monkeypatch.setattr(publication_result_reader, "require_selected_permission_sets", grouped)
    await f.outputs.read_result(f.request, receipt)
    assert calls
    for groups, targets in calls:
        assert len(groups) == 2 and all(groups)
        assert {(target.action, target.resource_id) for target, _ in targets} == {
            ("execution:read", f.base.task.id),
            ("artifact:read", document.raw.artifact_id),
            ("artifact:download", document.raw.artifact_id),
            ("artifact:read", document.output.artifact_id),
            ("artifact:download", document.output.artifact_id),
            ("evidence:read", document.evidence_id),
        }
    assert transport.phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize("model", [Evidence, ArtifactEvidenceLink, AuditEvent, OutboxEvent])
async def test_result_graph_is_atomic_and_capture_retry_does_not_resend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: type[object]
) -> None:
    f, transport = await result_fixture(monkeypatch, tmp_path)
    checked = await f.store.prepare(f.request)
    observed = await DocumentPublicationGateway(
        BoundPublicationWriteAuthority(f.store, f.request), f.p.artifacts, f.p.credentials
    ).publish(checked.approved.subject, checked.intent)
    counts = {m: len(rs) for m, rs in f.database.rows.items()}
    uploads = len(f.p.metadata.uploads)
    f.database.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.preview\.transaction"):
        await f.results.capture(f.request, observed)
    assert {m: len(rs) for m, rs in f.database.rows.items()} == counts
    assert len(f.p.metadata.uploads) == uploads + 2  # Ordinary M1 uploads are reusable.
    f.database.fail_on = None
    receipt = await f.executor.execute(f.request)
    assert await f.results.capture(f.request, observed) == receipt
    assert transport.phases == ["preview", "lookup", "write"]
    assert len(f.p.metadata.uploads) == uploads + 2


@pytest.mark.parametrize("phase", ["step", "delivery"])
@pytest.mark.parametrize(
    "change",
    [
        "evidence",
        "scope",
        "collector",
        "raw_link",
        "output_version",
        "raw_bytes",
        "physical_response",
        "predecessor",
        "approval_receipt",
        "preview",
        "workspace",
        "iam",
    ],
)
async def test_result_read_revalidates_actual_complete_graph_and_current_authority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, phase: str, change: str
) -> None:
    f, transport = await result_fixture(monkeypatch, tmp_path)
    receipt = await f.executor.execute(f.request)
    row = f.base.evidence[receipt.evidence_id]
    document = TaskPublicationResultDocument.model_validate(row.verification_details)
    publisher = f.delivery(receipt)
    if change == "evidence":
        row.checksum = "1" * 64
    elif change == "scope":
        row.workspace_id = uuid4()
    elif change == "collector":
        f.base.principals[document.collector_principal_id].status = "disabled"
    elif change == "raw_link":
        next(
            r
            for r in f.database.rows[ArtifactEvidenceLink]
            if r.artifact_id == document.raw.artifact_id
        ).status = "removed"
    elif change == "output_version":
        key = document.output.artifact_id, document.output.artifact_version
        f.p.metadata.versions[key] = replace(
            f.p.metadata.versions[key], created_by=f.base.task.owner_principal_id
        )
    elif change == "raw_bytes":
        key = f.p.metadata.versions[
            document.raw.artifact_id, document.raw.artifact_version
        ].object_key
        f.p.blobs.data[key] = b"{}", "application/json"
    elif change == "physical_response":
        write = f.base.subject_operations[document.write.operation_id]
        write.result_digest = "1" * 64
    elif change == "predecessor":
        f.database.rows[SkillRunResult][0].checksum = "1" * 64
    elif change == "approval_receipt":
        next(r for r in f.base.command_receipts if r.phase == "completed").result_code = "rejected"
    elif change == "preview":
        f.base.evidence[document.preview.evidence_id].checksum = "1" * 64
    elif change == "workspace":
        f.f.workspace = replace(f.f.workspace, status="disabled")
    elif change == "iam":
        f.p.iam.denied.add("artifact:download")
    else:
        raise AssertionError(change)
    with pytest.raises(
        (
            InvalidMutation,
            IdempotencyConflict,
            AuthorizationDenied,
            ArtifactStorageUnavailable,
            ValueError,
        )
    ):
        if phase == "delivery":
            await publisher.deliver(f.delivery_request)
        else:
            await f.outputs.read_result(f.request, receipt)
    assert transport.phases == ["preview", "lookup", "write"]


async def test_cancellation_after_actual_write_keeps_facts_without_returning_task_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f, transport = await result_fixture(monkeypatch, tmp_path)
    transport.after_write = lambda: setattr(f.f.native, "denied", True)
    with pytest.raises(ModelExecutionProofRejected):
        await f.executor.execute(f.request)
    assert transport.phases == ["preview", "lookup", "write"]
    async with f.sessions() as session:
        physical = await f.store.physical_result(session, f.request)
    assert physical is not None
    assert (physical.operation.external_receipt or {}).get("result") is not None
    assert f.base.task.version == 1
    # A new Task execution cannot reuse that fact as a native execution permit.
    with pytest.raises(ModelExecutionProofRejected):
        await f.executor.execute(f.request)
    assert transport.phases == ["preview", "lookup", "write"]


async def test_missing_collector_permission_stops_before_any_publication_http(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f, transport = await result_fixture(monkeypatch, tmp_path)
    f.p.iam.identities_denied.add(f.base.collector.principal_id)
    with pytest.raises(AuthorizationDenied):
        await f.executor.execute(f.request)
    assert transport.phases == ["preview"]


async def test_lost_write_response_stays_unknown_and_never_creates_a_success_result(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f, transport = await result_fixture(monkeypatch, tmp_path)
    transport.fail_after_write = True
    with pytest.raises(PublicationOutcomeUnknown):
        await f.executor.execute(f.request)
    assert await f.results.existing(f.request) is None
    f.f.native.attempt += 1
    with pytest.raises(InvalidMutation, match="Tool operation budget is exhausted"):
        await f.executor.execute(f.request)
    assert transport.phases == ["preview", "lookup", "write"]
    assert f.base.task.version == 1


async def test_api_publication_evidence_projection_does_not_expose_private_graph(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f, _ = await result_fixture(monkeypatch, tmp_path)
    receipt = await f.executor.execute(f.request)
    row = f.base.evidence[receipt.evidence_id]
    values: dict[str, Any] = {
        name: getattr(row, name) if name != "created_at" else datetime.now(UTC)
        for name in EvidenceRecord.__dataclass_fields__
    }
    record = EvidenceRecord(**values)
    view = _evidence_view(record)
    assert set(view.verification_details) == {"profile", "body_bytes", "received_at"}
    public = view.model_dump_json()
    assert all(
        key not in public
        for key in (
            "intent",
            "lookup",
            "credential_ref",
            "raw_base64",
            "publication_key",
            "preparation_checksum",
        )
    )
    broken = replace(
        record,
        verification_details={**record.verification_details, "private_text": "must-not-escape"},
    )
    assert _evidence_view(broken).verification_details == {"details_status": "unavailable"}
