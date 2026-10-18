"""Production approval/send facts; SQL/native/predecessor and HTTP are explicit ports."""

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.capability_identity import capability_operation_id
from gridcrew_contracts.document_publications import (
    DocumentPublicationReceipt,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_SEND_OPERATION,
    TaskPublicationResponseDocument,
)
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.models import AuditEvent
from gridcrew_persistence.task_publication_dispatches import BoundPublicationWriteAuthority
from gridcrew_persistence.tool_operation_budget import used_tool_operations
from gridcrew_testing.m3_documents import DocumentStore
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_tool_gateway import document_publications as gateway_module
from gridcrew_tool_gateway.document_publications import (
    DocumentPublicationGateway,
    PublicationOutcomeUnknown,
)

from tests.fixtures.m3_publication_writes import PublicationWriteFixture


class ServiceTransportDouble:
    """Direct service algorithm/SQLite only; this is not a real HTTP probe."""

    def __init__(self, path: Path) -> None:
        self.service = PublicationStore(DocumentStore(path, create=True))
        self.phases: list[str] = []
        self.fail_after_write = False
        self.after_write: Any = None
        self.write_response: tuple[bytes, datetime] | None = None

    async def __call__(
        self, permit: Any, credential: str, method: str, path: str, **kwargs: Any
    ) -> tuple[int, bytes, datetime]:
        assert credential == "fixture-only"
        if path.endswith("/preview"):
            phase = "preview"
            status, body = self.service.preview(
                path.split("/")[-2], kwargs["headers"]["X-GridCrew-Publication-Intent"]
            )
        elif method == "GET":
            phase = "lookup"
            status, body = self.service.lookup(
                path.split("/")[-1], kwargs["headers"]["X-GridCrew-Intent-Checksum"]
            )
        else:
            phase = "write"
            status, body = self.service.write(path.split("/")[-1], kwargs["content"])
        self.phases.append(phase)
        raw, observed = assembly_bytes(body), datetime.now(UTC)
        if phase == "write":
            self.write_response = raw, observed
            if self.after_write is not None:
                self.after_write()
            if self.fail_after_write:
                raise PublicationOutcomeUnknown("synthetic.committed_response_lost")
        assert status in {200, 404}, body
        return status, raw, observed


async def prepared(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # type: ignore[no-untyped-def]
    f = await PublicationWriteFixture.create(monkeypatch)
    transport = ServiceTransportDouble(tmp_path / "publication-algorithm")
    monkeypatch.setattr(gateway_module, "_http", transport)
    await f.p.executor.execute(f.p.request)
    await f.approve()
    # Explicit predecessor execution slot, paired with the labelled predecessor port.
    c = f.request.decision.inputs.context
    f.p.database.rows[ToolCallAttempt] = [
        SimpleNamespace(tenant_id=c.scope.tenant_id, task_id=c.owner_id)
    ]
    checked = await f.store.prepare(f.request)
    authority = BoundPublicationWriteAuthority(f.store, f.request)
    gateway = DocumentPublicationGateway(authority, f.p.artifacts, f.p.credentials)
    return f, transport, checked, authority, gateway


async def test_original_completed_approval_and_actual_preview_license_each_physical_send(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f, transport, checked, authority, gateway = await prepared(monkeypatch, tmp_path)
    assert transport.phases == ["preview"]
    before = len(f.base.evidence), len(f.p.metadata.uploads)
    task_before = {k: v for k, v in vars(f.base.task).items() if k != "_sa_instance_state"}
    actual = await gateway.publish(checked.approved.subject, checked.intent)
    assert isinstance(actual.value, DocumentPublicationReceipt)
    assert transport.phases == ["preview", "lookup", "write"]
    assert (len(f.base.evidence), len(f.p.metadata.uploads)) == before
    assert await f.store.captured(f.request) == actual
    assert transport.phases == ["preview", "lookup", "write"]
    c = f.request.decision.inputs.context
    assert await used_tool_operations(f.p.database, c.scope.tenant_id, c.owner_id) == 4
    sends = [
        r
        for r in f.base.subject_operations.values()
        if r.operation_type == PUBLICATION_SEND_OPERATION
    ]
    assert len(sends) == 2 and all(r.state == "applied" for r in sends)
    assert set(authority._sends) == {"lookup", "write"}
    assert f.base.subject_operations[capability_operation_id(f.request)].state == "outcome_unknown"
    # The physical fact is ready for a result publisher; there is no Task success here.
    assert {k: v for k, v in vars(f.base.task).items() if k != "_sa_instance_state"} == task_before


@pytest.mark.parametrize(
    "failure",
    [
        "permission",
        "human_permission",
        "command",
        "allowed",
        "receipt",
        "preview_link",
        "environment",
        "workspace",
        "source_bytes",
        "native",
        "egress",
        "predecessor",
        "parameters",
        "approval_id",
        "conditions",
    ],
)
async def test_current_approval_and_resources_reject_before_any_new_HTTP(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str,
) -> None:
    f, transport, checked, _authority, gateway = await prepared(monkeypatch, tmp_path)
    if failure == "permission":
        f.p.iam.denied.add("execution:operate")
    elif failure == "human_permission":
        f.p.iam.denied.add("approval:decide")
    elif failure == "command":
        command = f.base.commands[f.base.decisions[0].command_id]
        command.payload = {**command.payload, "decision": "rejected"}
    elif failure == "allowed":
        f.base.decisions[0].authorization_result = {"allowed": False}
    elif failure == "receipt":
        f.base.command_receipts.clear()
    elif failure == "preview_link":
        from gridcrew_persistence.models import ArtifactEvidenceLink

        f.p.database.rows[ArtifactEvidenceLink][0].status = "revoked"
    elif failure == "environment":
        obj = f.p.environment.object
        f.p.environments.objects[obj.id] = replace(obj, status="disabled")
    elif failure == "workspace":
        f.workspace = replace(f.workspace, status="disabled")
    elif failure == "source_bytes":
        source = checked.intent.parameters.source
        key = f.p.metadata.versions[source.artifact_id, source.artifact_version].object_key
        f.p.blobs.data[key] = b"changed", "text/plain"
    elif failure == "native":
        f.native.denied = True
    elif failure == "egress":
        f.p.export_denied = True
    elif failure == "predecessor":
        f.predecessor.denied = True
    else:
        ref = f.request.approval
        assert ref is not None
        changed = {
            "parameters": {"preparation_checksum": "f" * 64},
            "approval_id": {"approval_id": f.base.task.id},
            "conditions": {"max_output_bytes": 8191},
        }[failure]
        altered = f.request.model_copy(update={"approval": ref.model_copy(update=changed)})
        gateway.authority = BoundPublicationWriteAuthority(f.store, altered)
    with pytest.raises(
        (
            InvalidMutation,
            AuthorizationDenied,
            ModelExecutionProofRejected,
            ArtifactStorageUnavailable,
            ValueError,
        )
    ):
        await gateway.publish(checked.approved.subject, checked.intent)
    assert transport.phases == ["preview"]


async def test_dispatched_lookup_without_actual_absence_response_cannot_license_PUT(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _f, transport, checked, authority, _gateway = await prepared(monkeypatch, tmp_path)
    with pytest.raises(InvalidMutation, match="verified absence"):
        await authority.dispatch(checked.approved.subject, checked.intent, checked.permit, "write")
    await authority.dispatch(checked.approved.subject, checked.intent, checked.permit, "lookup")
    with pytest.raises(InvalidMutation, match="absence response"):
        await authority.dispatch(checked.approved.subject, checked.intent, checked.permit, "write")
    assert transport.phases == ["preview"]


async def test_credential_time_revocation_still_prevents_lookup_and_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f, transport, checked, _, gateway = await prepared(monkeypatch, tmp_path)
    f.p.credential_revoke = True
    with pytest.raises(AuthorizationDenied):
        await gateway.publish(checked.approved.subject, checked.intent)
    assert transport.phases == ["preview"]


async def test_committed_but_lost_response_keeps_unknown_and_cannot_exceed_shared_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f, transport, checked, _, gateway = await prepared(monkeypatch, tmp_path)
    transport.fail_after_write = True
    with pytest.raises(PublicationOutcomeUnknown):
        await gateway.publish(checked.approved.subject, checked.intent)
    assert await f.store.captured(f.request) is None
    f.native.attempt = 2
    fresh = DocumentPublicationGateway(
        BoundPublicationWriteAuthority(f.store, f.request), f.p.artifacts, f.p.credentials
    )
    with pytest.raises(InvalidMutation, match="budget is exhausted"):
        await fresh.publish(checked.approved.subject, checked.intent)
    assert transport.phases == ["preview", "lookup", "write"]
    with transport.service.source.connect() as connection:
        assert connection.execute("SELECT count(*) FROM publication_receipts").fetchone()[0] == 1


async def test_late_actual_receipt_survives_cancel_but_is_not_a_current_Task_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f, transport, checked, _, gateway = await prepared(monkeypatch, tmp_path)
    transport.after_write = lambda: setattr(f.native, "denied", True)
    observed = await gateway.publish(checked.approved.subject, checked.intent)
    assert isinstance(observed.value, DocumentPublicationReceipt)
    assert transport.phases == ["preview", "lookup", "write"]
    with pytest.raises(ModelExecutionProofRejected):
        await f.store.captured(f.request)
    sends = [
        r
        for r in f.base.subject_operations.values()
        if r.operation_type == PUBLICATION_SEND_OPERATION
    ]
    assert len(sends) == 2 and all(r.state == "applied" for r in sends)


async def test_capture_transaction_failure_repairs_same_observation_without_a_new_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f, transport, checked, authority, gateway = await prepared(monkeypatch, tmp_path)
    transport.after_write = lambda: setattr(f.p.database, "fail_on", AuditEvent)
    with pytest.raises(RuntimeError, match=r"synthetic\.preview\.transaction"):
        await gateway.publish(checked.approved.subject, checked.intent)
    assert await f.store.captured(f.request) is None
    f.p.database.fail_on = None
    assert transport.write_response is not None
    raw, at = transport.write_response
    await authority.observe(
        checked.approved.subject, checked.intent, checked.permit, "write", 200, raw, at
    )
    assert (await f.store.captured(f.request)) is not None
    assert transport.phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize(
    "field",
    [
        "write_checksum",
        "preview_checksum",
        "preview_receipt_id",
        "approval_id",
        "approval_subject_digest",
        "publication_key",
        "version",
        "checksum",
        "media_type",
        "size_bytes",
    ],
)
async def test_self_consistent_SQL_hashes_do_not_replace_actual_approved_receipt_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
) -> None:
    f, transport, checked, _authority, gateway = await prepared(monkeypatch, tmp_path)
    await gateway.publish(checked.approved.subject, checked.intent)
    rows = [
        r
        for r in f.base.subject_operations.values()
        if r.operation_type == PUBLICATION_SEND_OPERATION
    ]
    row = next(r for r in rows if r.external_receipt["dispatch"]["phase"] == "write")
    saved = row.external_receipt
    old = TaskPublicationResponseDocument.model_validate(saved["response"])
    wire = json.loads(old.raw_response)
    wire[field] = {
        "write_checksum": "e" * 64,
        "preview_checksum": "e" * 64,
        "preview_receipt_id": str(f.base.task.id),
        "approval_id": str(f.base.task.id),
        "approval_subject_digest": "e" * 64,
        "publication_key": "other.target",
        "version": 2,
        "checksum": "e" * 64,
        "media_type": "text/plain"
        if checked.intent.media_type == "application/json"
        else "application/json",
        "size_bytes": checked.intent.size_bytes + 1,
    }[field]
    assert wire[field] != json.loads(old.raw_response)[field]
    changed = old.model_copy(update={"raw_base64": base64.b64encode(assembly_bytes(wire)).decode()})
    row.external_receipt = {**saved, "response": changed.model_dump(mode="json")}
    row.result_digest = publication_checksum(changed)
    with pytest.raises((InvalidMutation, ValueError)):
        await f.store.captured(f.request)
    assert transport.phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize("field", ["first_run_id", "state", "attempt_count", "result_digest"])
async def test_registration_flags_cannot_override_the_actual_unapplied_write_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
) -> None:
    f, transport, checked, _authority, gateway = await prepared(monkeypatch, tmp_path)
    row = f.base.subject_operations[capability_operation_id(f.request)]
    setattr(
        row,
        field,
        {
            "first_run_id": "another-run",
            "state": "applied",
            "attempt_count": 1,
            "result_digest": "f" * 64,
        }[field],
    )
    with pytest.raises((InvalidMutation, ValueError)):
        await gateway.publish(checked.approved.subject, checked.intent)
    assert transport.phases == ["preview"]
