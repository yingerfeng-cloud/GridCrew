"""Production source, dispatch and M1 capture with explicit SQL/native/transport doubles."""

import base64
import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid5

import pytest
from gridcrew_api.private_evidence import public_evidence_details
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    DocumentPublicationPreview,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.publication_authorizations import PUBLICATION_AUTHORIZATION_KIND
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_contracts.task_publication_previews import PREVIEW_EVIDENCE_KIND
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.models import ArtifactEvidenceLink, OutboxEvent
from gridcrew_tool_gateway import document_publications

from tests.fixtures.m3_publication_previews import PreviewFixture


def transport_double(monkeypatch: pytest.MonkeyPatch, f: PreviewFixture) -> list[str]:
    calls: list[str] = []

    async def http(
        permit: Any, credential: str, method: str, path: str, **kwargs: Any
    ) -> tuple[int, bytes, datetime]:
        assert method == "GET" and path.endswith("/preview") and credential == "fixture-only"
        calls.append(method)
        intent = DocumentPublicationIntent.model_validate_json(
            base64.b64decode(kwargs["headers"]["X-GridCrew-Publication-Intent"])
        )
        preview = DocumentPublicationPreview(
            operation_id=intent.operation_id,
            intent_checksum=intent.checksum,
            receipt_id=uuid5(intent.operation_id, "unit-transport-receipt"),
            publication_key=intent.parameters.publication_key,
            current_version=0,
            current_checksum=None,
            next_version=1,
            source_checksum=intent.parameters.source.checksum,
            size_bytes=intent.size_bytes,
            observed_at=datetime.now(UTC),
            expires_at=intent.expires_at,
        )
        raw = assembly_bytes(preview.model_dump(mode="json"))
        return 200, raw, datetime.now(UTC)

    monkeypatch.setattr(document_publications, "_http", http)
    return calls


async def test_preview_preparation_rebuilds_actual_source_without_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    checked = await f.store.prepare(f.request)
    assert checked.planned_tool_operations == 4
    assert checked.intent.parameters.source in f.request.opening.decision.inputs.input_references
    assert f.credential_calls == 0


@pytest.mark.parametrize("revoke_after_policy_io", [False, True])
async def test_preview_batches_every_resource_and_both_groups_with_a_fresh_final_iam(
    monkeypatch: pytest.MonkeyPatch,
    revoke_after_policy_io: bool,
) -> None:
    from gridcrew_persistence import publication_preview_checks, selected_permissions
    from gridcrew_persistence.runtime_policies import _permission
    from gridcrew_persistence.selected_permissions import require_selected_permission_sets

    f = await PreviewFixture.create(monkeypatch)
    actual = require_selected_permission_sets
    original_policy = _permission
    calls: list[Any] = []

    async def policy(*args: Any, **kwargs: Any) -> Any:
        value = await original_policy(*args, **kwargs)
        if revoke_after_policy_io:
            f.iam.denied.add("artifact:download")
        return value

    async def grouped(
        session: Any, authorization: Any, subject: Any, groups: Any, targets: Any
    ) -> Any:
        calls.append((groups, targets))
        with monkeypatch.context() as local:
            local.setattr(selected_permissions, "_permission", policy)
            return await actual(session, authorization, subject, groups, targets)

    monkeypatch.setattr(publication_preview_checks, "require_selected_permission_sets", grouped)
    async with f.checks.sessions() as session:
        if revoke_after_policy_io:
            with pytest.raises(AuthorizationDenied):
                await f.checks.current(session, f.request)
        else:
            assert (await f.checks.current(session, f.request)).planned_tool_operations == 4
    assert len(calls) == 1 and all(len(group) > 0 for group in calls[0][0])
    groups, targets = calls[0]
    assert len(groups) == 2
    assert [target.action for target, _ in targets] == [
        "workspace:read",
        "model_input:export",
        "execution:operate",
        "employee_release:read",
        "tool:read",
        "connector:read",
        "connector:read",
        "artifact:read",
        "artifact:download",
    ]
    assert f.credential_calls == 0


async def test_actual_M1_capture_then_original_approval_preparer_reads_verified_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls = transport_double(monkeypatch, f)
    before = set(f.base.evidence)
    reference = await f.executor.execute(f.request)
    assert calls == ["GET"] and len(f.metadata.uploads) == 3
    added = [row for identity, row in f.base.evidence.items() if identity not in before]
    assert sorted(row.source_kind for row in added) == sorted(
        [PREVIEW_EVIDENCE_KIND, PUBLICATION_AUTHORIZATION_KIND]
    )
    assert len(f.database.rows[ArtifactEvidenceLink]) == 3
    assert len(f.database.rows[ToolCall]) == 1
    source = await f.store.prepare(f.request)
    assert reference.target.checksum != source.intent.target_checksum
    target = await f.artifacts.download(
        f.base.collector, reference.target.artifact_id, reference.target.artifact_version
    )
    assert b"127.0.0.1" not in target.content and b"credential_ref" not in target.content
    assert hashlib.sha256(target.content).hexdigest() == reference.target.checksum
    facts = [r for r in f.base.evidence.values() if r.source_kind == PREVIEW_EVIDENCE_KIND]
    assert len(facts) == 1 and facts[0].id == reference.evidence_id
    assert await f.executor.execute(f.request) == reference
    assert calls == ["GET"] and len(f.metadata.uploads) == 3
    prepared = await f.approvals.prepare(f.base.request)
    operation = f.base.subject_operations[prepared.operation_id]
    document = TaskAgentApprovalDocument.model_validate(operation.external_receipt)
    assert document.subject.steps[1].preview == reference
    assert (
        document.subject.steps[1].effect == "write"
        and document.subject.steps[1].risk_level == "high"
    )
    assert calls == ["GET"]


@pytest.mark.parametrize(
    "failure",
    [
        "execution:operate",
        "connector:read",
        "artifact:download",
        "model_input:export",
        "native",
        "egress",
        "collector",
    ],
)
async def test_current_source_and_permissions_reject_before_any_preview_request(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls = transport_double(monkeypatch, f)
    if failure == "native":
        f.native.denied = True
    elif failure == "egress":
        f.export_denied = True
    elif failure == "collector":
        f.iam.identities_denied.add(f.base.collector.principal_id)
    else:
        f.iam.denied.add(failure)
    with pytest.raises((AuthorizationDenied, InvalidMutation, ValueError)):
        await f.executor.execute(f.request)
    assert calls == []


async def test_revocation_during_credential_resolution_sends_no_HTTP(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls = transport_double(monkeypatch, f)
    f.credential_revoke = True
    with pytest.raises(AuthorizationDenied):
        await f.executor.execute(f.request)
    assert calls == [] and f.credential_calls == 1


async def test_preview_consumes_shared_tool_budget_before_HTTP(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls = transport_double(monkeypatch, f)
    c = f.request.opening.decision.inputs.context
    f.database.rows[ToolCallAttempt] = [
        ToolCallAttempt(tenant_id=c.scope.tenant_id, task_id=c.owner_id)
    ]
    with pytest.raises(InvalidMutation, match="remaining Tool"):
        await f.executor.execute(f.request)
    assert calls == []


async def test_response_loss_keeps_send_fact_and_never_blindly_resends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls: list[str] = []

    async def lost(*_: Any, **__: Any) -> Any:
        calls.append("GET")
        raise document_publications.PublicationOutcomeUnknown("synthetic.preview.wire_lost")

    monkeypatch.setattr(document_publications, "_http", lost)
    with pytest.raises(document_publications.PublicationOutcomeUnknown):
        await f.executor.execute(f.request)
    with pytest.raises(InvalidMutation, match="unresolved"):
        await f.executor.execute(f.request)
    operation = f.base.subject_operations[f.request.operation_id]
    assert operation.attempt_count == 1 and operation.state == "claimed"
    assert operation.external_receipt is not None and set(operation.external_receipt) == {
        "dispatch"
    }
    assert calls == ["GET"] and not f.metadata.uploads


async def test_cancelled_late_capture_keeps_physical_facts_without_returning_a_permit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls = transport_double(monkeypatch, f)
    original = f.evidence.capture

    async def late(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        f.native.denied = True
        return result

    monkeypatch.setattr(f.evidence, "capture", late)
    with pytest.raises(ValueError, match="cancelled"):
        await f.executor.execute(f.request)
    assert calls == ["GET"]
    assert f.base.subject_operations[f.request.operation_id].state == "applied"
    assert any(r.source_kind == PREVIEW_EVIDENCE_KIND for r in f.base.evidence.values())


async def test_capture_transaction_failure_keeps_dispatch_and_uploads_for_same_observation_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls = transport_double(monkeypatch, f)
    original = f.evidence.capture
    observations: list[Any] = []

    async def fail(*args: Any, **kwargs: Any) -> Any:
        observations.append(args[1])
        f.database.fail_on = OutboxEvent
        return await original(*args, **kwargs)

    monkeypatch.setattr(f.evidence, "capture", fail)
    with pytest.raises(RuntimeError, match="transaction"):
        await f.executor.execute(f.request)
    assert not any(r.source_kind == PREVIEW_EVIDENCE_KIND for r in f.base.evidence.values())
    assert f.base.subject_operations[f.request.operation_id].state == "claimed"
    f.database.fail_on = None
    reference = await original(f.request, observations[0])
    assert reference.evidence_id in f.base.evidence and calls == ["GET"]
    assert len(f.metadata.uploads) == 3


@pytest.mark.parametrize(
    "change",
    [
        "evidence_checksum",
        "evidence_kind",
        "evidence_scope",
        "link",
        "raw_bytes",
        "target_bytes",
        "parameters_bytes",
        "target_configuration",
        "environment_disabled",
        "Tool_disabled",
        "parameters",
        "original_dispatch",
        "result_digest",
        "source_bytes",
    ],
)
async def test_current_reader_cannot_approve_tampered_revoked_or_changed_previews(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls = transport_double(monkeypatch, f)
    reference = await f.executor.execute(f.request)
    operation = f.base.subject_operations[f.request.operation_id]
    row = f.base.evidence[reference.evidence_id]
    checked = await f.store.prepare(f.request)
    params = checked.intent.parameters
    if change == "evidence_checksum":
        row.checksum = "0" * 64
    elif change == "evidence_kind":
        row.source_kind = "user_upload"
    elif change == "evidence_scope":
        row.workspace_id = None
    elif change == "link":
        f.database.rows[ArtifactEvidenceLink][0].status = "revoked"
    elif change in {"raw_bytes", "target_bytes", "parameters_bytes"}:
        pin = (
            reference.target
            if change == "target_bytes"
            else reference.parameters
            if change == "parameters_bytes"
            else PayloadReference.model_validate(row.verification_details["raw"])
        )
        version = f.metadata.versions[pin.artifact_id, pin.artifact_version]
        f.blobs.data[version.object_key] = b"{}", "application/json"
    elif change == "target_configuration":
        f.environment_service._targets = DiscoverableConnectorTargets(
            (replace(f.target, origin="http://127.0.0.1:18392"),)
        )
    elif change == "environment_disabled":
        f.environments.objects[f.environment.object.id] = replace(
            f.environment.object, status="disabled"
        )
    elif change == "Tool_disabled":
        f.base.d.status = "disabled"
    elif change == "parameters":
        params = params.model_copy(update={"publication_key": "changed.publication"})
    elif change == "original_dispatch":
        assert operation.external_receipt is not None
        dispatch = dict(cast(dict[str, Any], operation.external_receipt["dispatch"]))
        native = dict(dispatch["native"])
        binding = dict(native["binding"])
        binding["run_id"] = "different-run"
        native["binding"] = binding
        dispatch["native"] = native
        operation.external_receipt = {**operation.external_receipt, "dispatch": dispatch}
    elif change == "source_bytes":
        version = f.metadata.versions[params.source.artifact_id, params.source.artifact_version]
        f.blobs.data[version.object_key] = b"{}", "application/json"
    else:
        operation.result_digest = "0" * 64
    before = len(f.metadata.uploads), len(f.base.evidence)
    with pytest.raises((PlatformApplicationError, ValueError)):
        await f.evidence.require(
            f.base.request,
            f.request.requirement.step_key,
            f.request.requirement.capability,
            params,
            checked.subject,
        )
    assert calls == ["GET"] and before == (len(f.metadata.uploads), len(f.base.evidence))


async def test_link_revoked_during_object_reads_is_rechecked_before_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    calls = transport_double(monkeypatch, f)
    reference = await f.executor.execute(f.request)
    checked = await f.store.prepare(f.request)
    raw = PayloadReference.model_validate(
        f.base.evidence[reference.evidence_id].verification_details["raw"]
    )
    raw_key = f.metadata.versions[raw.artifact_id, raw.artifact_version].object_key
    original = f.blobs.get_bytes_bounded

    def reading(key: str, max_bytes: int) -> bytes:
        if key == raw_key:
            f.database.rows[ArtifactEvidenceLink][0].status = "revoked"
        return original(key, max_bytes)

    monkeypatch.setattr(f.blobs, "get_bytes_bounded", reading)
    with pytest.raises(InvalidMutation, match="association"):
        await f.evidence.require(
            f.base.request,
            f.request.requirement.step_key,
            f.request.requirement.capability,
            checked.intent.parameters,
            checked.subject,
        )
    assert reference.evidence_id in f.base.evidence and calls == ["GET"]


async def test_private_preview_details_expose_only_bounded_safe_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await PreviewFixture.create(monkeypatch)
    transport_double(monkeypatch, f)
    reference = await f.executor.execute(f.request)
    row = f.base.evidence[reference.evidence_id]
    record = EvidenceRecord(
        **{name: getattr(row, name) for name in EvidenceRecord.__dataclass_fields__}
    )
    details = public_evidence_details(record)
    assert set(details) == {"profile", "received_at", "body_bytes"}
    assert isinstance(details["body_bytes"], int) and details["body_bytes"] > 0
    broken = replace(
        record,
        verification_details={
            **record.verification_details,
            "untrusted_private_body": "never-escape",
        },
    )
    assert public_evidence_details(broken) == {"details_status": "unavailable"}
