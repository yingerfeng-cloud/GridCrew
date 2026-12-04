"""Real ASGI/Artifact/IAM boundaries with in-memory persistence and auth lookup ports.

No database, identity provider, model, or object-storage service is contacted.
"""

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import httpx
import pytest
from gridcrew_api import create_app
from gridcrew_api.app import _platform_subject
from gridcrew_application import ActorContext, ArtifactService, EvidenceRecord, MutationMetadata
from gridcrew_application.artifacts import ArtifactObjectStore, ArtifactStore
from gridcrew_application.policy import policy_checksum
from gridcrew_contracts.approval_authorizations import ApprovalDecisionAuthorizationDocument
from gridcrew_contracts.file_tool_authorizations import FileToolAuthorizationDocument
from gridcrew_contracts.model_authorizations import ModelAuthorizationDocument
from gridcrew_contracts.publication_authorizations import (
    PublicationAuthorizationDocument,
    PublicationAuthorizationPhase,
)
from gridcrew_contracts.tool_authorizations import DocumentToolAuthorizationDocument

from apps.api.tests.test_app import FakeRuntime, settings
from tests.fixtures.artifact_download_race import DownloadRace
from tests.fixtures.m3_calibration import plan


class EvidenceStore:
    def __init__(self, iam: DownloadRace) -> None:
        self.iam = iam
        self.document = ModelAuthorizationDocument(
            tenant_id=iam.subject.tenant_id,
            organization_id=iam.organization,
            workspace_id=iam.workspace,
            call_id=uuid4(),
            attempt=1,
            fence=1,
            request_hash="a" * 64,
            target=plan().tasks[0].target,
            input_evidence_id=uuid4(),
            input_evidence_checksum="b" * 64,
            input_payload_checksum="c" * 64,
            requester_principal_id=uuid4(),
            confirmed_at=datetime.now(UTC),
            evaluator_checksum="d" * 64,
            check_count=5,
            object_key="test/private-authorization-original-sentinel",
            body_checksum="e" * 64,
            body_bytes=4096,
        )
        self.record = EvidenceRecord(
            id=uuid4(),
            tenant_id=iam.subject.tenant_id,
            organization_id=iam.organization,
            workspace_id=iam.workspace,
            source_kind="model_send_authorization_v1",
            source="gridcrew.model-gateway.authorization.v1",
            request_id=str(uuid4()),
            service_or_model_version=self.document.target.model,
            data_time=self.document.confirmed_at,
            checksum="f" * 64,
            verification_status="verified",
            verification_details=self.document.model_dump(mode="json"),
            schema_version=1,
            actor_id=iam.subject.principal_id,
            correlation_id="software-evidence",
            trace_id="software-evidence",
            created_at=self.document.confirmed_at,
        )
        self.creations = 0

    def use_tool_authorization(
        self, *, file_tool: bool = False
    ) -> DocumentToolAuthorizationDocument | FileToolAuthorizationDocument:
        document_type = (
            FileToolAuthorizationDocument if file_tool else DocumentToolAuthorizationDocument
        )
        doc = document_type(
            tenant_id=self.record.tenant_id,
            organization_id=self.record.organization_id,
            workspace_id=self.record.workspace_id,
            task_id=uuid4(),
            dispatch_id=uuid4(),
            dispatch_checksum="a" * 64,
            request_checksum="b" * 64,
            attempt_id=uuid4(),
            actor_principal_id=uuid4(),
            confirmed_at=self.document.confirmed_at,
            evaluator_checksum="c" * 64,
            check_count=5,
            object_key="test/private-tool-authorization-original-sentinel",
            body_checksum="d" * 64,
            body_bytes=2048,
        )
        self.record = replace(
            self.record,
            source_kind=(
                "file_tool_read_authorization_v1" if file_tool else "tool_send_authorization_v1"
            ),
            source=(
                "gridcrew.file-tool-gateway.authorization.v1"
                if file_tool
                else "gridcrew.tool-gateway.authorization.v1"
            ),
            service_or_model_version=(
                "gridcrew.m3.artifact.inspect.tool.v1"
                if file_tool
                else "gridcrew.m3.document.read.tool.v1"
            ),
            verification_details=doc.model_dump(mode="json"),
        )
        return doc

    def use_publication_authorization(
        self, phase: PublicationAuthorizationPhase = "preview"
    ) -> PublicationAuthorizationDocument:
        document = PublicationAuthorizationDocument(
            tenant_id=self.record.tenant_id,
            organization_id=self.record.organization_id,
            workspace_id=self.record.workspace_id,
            task_id=uuid4(),
            dispatch_id=uuid4(),
            dispatch_checksum="a" * 64,
            request_checksum="b" * 64,
            native_checksum="c" * 64,
            actor_principal_id=uuid4(),
            physical_phase=phase,
            authority_phase=phase,
            intent_checksum="d" * 64,
            confirmed_at=self.document.confirmed_at,
            evaluator_checksum="e" * 64,
            check_count=12,
            object_key="test/private-publication-authorization-original-sentinel",
            body_checksum="f" * 64,
            body_bytes=4096,
        )
        self.record = replace(
            self.record,
            source_kind="publication_send_authorization_v1",
            source="gridcrew.publication-gateway.authorization.v1",
            service_or_model_version="gridcrew.m3.document.publish.tool.v1",
            verification_details=document.model_dump(mode="json"),
        )
        return document

    def use_approval_authorization(self) -> ApprovalDecisionAuthorizationDocument:
        document = ApprovalDecisionAuthorizationDocument(
            tenant_id=self.record.tenant_id,
            organization_id=self.record.organization_id,
            workspace_id=self.record.workspace_id,
            task_id=uuid4(),
            approval_id=uuid4(),
            round=1,
            command_id=uuid4(),
            decision_id=uuid4(),
            actor_principal_id=uuid4(),
            decision="approved",
            subject_digest="a" * 64,
            command_checksum="b" * 64,
            outcome_checksum="c" * 64,
            source_checksum="d" * 64,
            workflow_id="synthetic-private-approval-workflow",
            run_id="synthetic-private-approval-run",
            confirmed_at=self.document.confirmed_at,
            evaluator_checksum="e" * 64,
            check_count=3,
            object_key="test/private-decision-authorization-original-sentinel",
            body_checksum="f" * 64,
            body_bytes=4096,
        )
        self.record = replace(
            self.record,
            source_kind="approval_decision_authorization_v1",
            source="gridcrew.approval.authorization.v1",
            service_or_model_version=None,
            verification_details=document.model_dump(mode="json"),
        )
        return document

    async def list_evidence(self, tenant_id: UUID) -> tuple[EvidenceRecord, ...]:
        return (self.record,) if tenant_id == self.record.tenant_id else ()

    async def get_evidence(self, tenant_id: UUID, evidence_id: UUID) -> EvidenceRecord | None:
        return (
            self.record
            if (tenant_id, evidence_id) == (self.record.tenant_id, self.record.id)
            else None
        )

    async def create_evidence(
        self,
        *,
        context: ActorContext,
        organization_id: UUID | None,
        workspace_id: UUID | None,
        source_kind: str,
        source: str,
        request_id: str | None,
        service_or_model_version: str | None,
        data_time: datetime | None,
        checksum: str,
        metadata: MutationMetadata,
    ) -> EvidenceRecord:
        assert metadata.action == "evidence:create"
        self.creations += 1
        self.record = replace(
            self.record,
            id=uuid4(),
            organization_id=organization_id,
            workspace_id=workspace_id,
            source_kind=source_kind,
            source=source,
            request_id=request_id,
            service_or_model_version=service_or_model_version,
            data_time=data_time,
            checksum=checksum,
            actor_id=context.principal_id,
            verification_status="unverified",
            verification_details={
                "user_claim": {"source_kind": source_kind, "source": source, "checksum": checksum},
                "system_verification": {"status": "not_performed"},
            },
        )
        return self.record


@pytest.fixture
async def evidence_http() -> AsyncIterator[tuple[EvidenceStore, DownloadRace, httpx.AsyncClient]]:
    # Reuse the real AuthorizationService with its mutable IAM software port.
    iam = DownloadRace()
    actions = ("evidence:read", "evidence:create")
    iam.grant = replace(
        iam.grant,
        actions=actions,
        conditions={},
        checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
    )
    store = EvidenceStore(iam)
    runtime = FakeRuntime()
    runtime.authorization = iam.authorization
    runtime.artifacts = ArtifactService(
        iam.authorization,
        cast(ArtifactStore, store),
        cast(ArtifactObjectStore, object()),
        environment="test",
        max_upload_bytes=65536,
    )
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: iam.subject
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://software.invalid"
        ) as client:
            yield store, iam, client


@pytest.mark.parametrize("listing", [False, True])
@pytest.mark.parametrize("damage", [None, "extra_field", "missing_field", "nested_extra"])
async def test_authorization_evidence_serializes_only_typed_safe_facts(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
    listing: bool,
    damage: str | None,
) -> None:
    store, _, client = evidence_http
    details = dict(store.record.verification_details)
    if damage == "extra_field":
        details["private_original"] = "synthetic-private-body-must-not-escape"
    elif damage == "missing_field":
        details.pop("body_checksum")
    elif damage == "nested_extra":
        details["target"] = {
            **store.document.target.model_dump(mode="json"),
            "private_original": "synthetic-private-body-must-not-escape",
        }
    store.record = replace(store.record, verification_details=details)
    original = json.dumps(details, sort_keys=True)
    response = await client.get(
        "/api/v1/evidence" if listing else f"/api/v1/evidence/{store.record.id}"
    )
    assert response.status_code == 200
    result = response.json()["items"][0] if listing else response.json()
    expected = (
        {"details_status": "unavailable"}
        if damage
        else {
            name: store.document.model_dump(mode="json")[name]
            for name in (
                "profile",
                "call_id",
                "attempt",
                "fence",
                "request_hash",
                "confirmed_at",
                "body_checksum",
                "body_bytes",
            )
        }
    )
    assert result["verification_details"] == expected
    for value in (
        store.document.object_key,
        store.document.target.base_url,
        store.document.target.credential_ref,
        str(store.document.target.credential_binding_id),
        str(store.document.requester_principal_id),
        str(store.document.input_evidence_id),
        "synthetic-private-body-must-not-escape",
        "object_key",
        "credential_ref",
        "target",
    ):
        assert value not in response.text
    assert json.dumps(store.record.verification_details, sort_keys=True) == original


@pytest.mark.parametrize("listing", [False, True])
@pytest.mark.parametrize(
    "source_kind",
    [
        "model_send_authorization_v1",
        "tool_send_authorization_v1",
        "file_tool_read_authorization_v1",
        "publication_send_authorization_v1",
        "approval_decision_authorization_v1",
    ],
)
async def test_authorization_evidence_projection_keeps_current_read_permission(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
    listing: bool,
    source_kind: str,
) -> None:
    store, iam, client = evidence_http
    if source_kind == "approval_decision_authorization_v1":
        store.use_approval_authorization()
    elif source_kind == "publication_send_authorization_v1":
        store.use_publication_authorization()
    elif source_kind != "model_send_authorization_v1":
        store.use_tool_authorization(file_tool=source_kind == "file_tool_read_authorization_v1")
    iam.enabled = False
    response = await client.get(
        "/api/v1/evidence" if listing else f"/api/v1/evidence/{store.record.id}"
    )
    assert response.status_code == 403
    assert store.document.object_key not in response.text
    assert "verification_details" not in response.text


@pytest.mark.parametrize("listing", [False, True])
@pytest.mark.parametrize("damage", [None, "extra_field", "missing_field", "wrong_profile"])
@pytest.mark.parametrize("file_tool", [False, True])
async def test_tool_authorization_evidence_serializes_only_typed_safe_facts(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
    listing: bool,
    damage: str | None,
    file_tool: bool,
) -> None:
    store, _, client = evidence_http
    document = store.use_tool_authorization(file_tool=file_tool)
    details = dict(store.record.verification_details)
    if damage == "extra_field":
        details["iam"] = {"private_original": "synthetic-private-iam-must-not-escape"}
    elif damage == "missing_field":
        details.pop("body_checksum")
    elif damage == "wrong_profile":
        details["profile"] = "synthetic-private-profile-must-not-escape"
    store.record = replace(store.record, verification_details=details)
    original = json.dumps(details, sort_keys=True)
    response = await client.get(
        "/api/v1/evidence" if listing else f"/api/v1/evidence/{store.record.id}"
    )
    assert response.status_code == 200
    result = response.json()["items"][0] if listing else response.json()
    expected = (
        {"details_status": "unavailable"}
        if damage
        else {
            name: document.model_dump(mode="json")[name]
            for name in ("profile", "task_id", "confirmed_at", "body_checksum", "body_bytes")
        }
    )
    assert result["verification_details"] == expected
    for value in (
        document.object_key,
        str(document.actor_principal_id),
        str(document.dispatch_id),
        str(document.attempt_id),
        "synthetic-private-iam-must-not-escape",
        "synthetic-private-profile-must-not-escape",
        "object_key",
        "evaluator_checksum",
        "request_checksum",
    ):
        assert value not in response.text
    assert json.dumps(store.record.verification_details, sort_keys=True) == original


@pytest.mark.parametrize("padding", ["", " "])
@pytest.mark.parametrize(
    "source_kind",
    [
        "model_send_authorization_v1",
        "tool_send_authorization_v1",
        "file_tool_read_authorization_v1",
        "publication_send_authorization_v1",
        "approval_decision_authorization_v1",
        "task_delivery_authorization_v1",
    ],
)
async def test_public_evidence_api_cannot_create_reserved_authorization_source(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
    padding: str,
    source_kind: str,
) -> None:
    store, _, client = evidence_http
    original = store.record
    response = await client.post(
        "/api/v1/evidence",
        headers={"Idempotency-Key": "synthetic-reserved-creation"},
        json={
            "source_kind": padding + source_kind + padding,
            "source": "user-declared",
            "checksum": "a" * 64,
        },
    )
    assert response.status_code == 422
    assert store.creations == 0 and store.record == original


async def test_custom_evidence_creation_and_reads_preserve_unverified_user_claims(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
) -> None:
    store, _, client = evidence_http
    claimed = {"source_kind": "custom_operator_note", "source": "manual", "checksum": "a" * 64}
    created = await client.post(
        "/api/v1/evidence",
        headers={"Idempotency-Key": "synthetic-custom-creation"},
        json=claimed,
    )
    assert created.status_code == 201
    assert store.creations == 1
    expected = {
        "user_claim": claimed,
        "system_verification": {"status": "not_performed"},
    }
    for response in (
        created,
        await client.get(f"/api/v1/evidence/{store.record.id}"),
        await client.get("/api/v1/evidence"),
    ):
        assert response.status_code in {200, 201}
        data = response.json()
        record = data["items"][0] if "items" in data else data
        assert record["verification_status"] == "unverified"
        assert record["verification_details"] == expected


@pytest.mark.parametrize("listing", [False, True])
@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
@pytest.mark.parametrize("damage", [None, "extra_field", "missing_field", "wrong_profile"])
async def test_publication_authorization_evidence_has_no_private_approval_or_target_data(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
    listing: bool,
    phase: PublicationAuthorizationPhase,
    damage: str | None,
) -> None:
    store, _, client = evidence_http
    document = store.use_publication_authorization(phase)
    details = dict(store.record.verification_details)
    if damage == "extra_field":
        details["approval_document"] = {"private": "synthetic-private-approval-must-not-escape"}
    elif damage == "missing_field":
        details.pop("native_checksum")
    elif damage == "wrong_profile":
        details["profile"] = "synthetic-private-profile-must-not-escape"
    store.record = replace(store.record, verification_details=details)
    original = json.dumps(details, sort_keys=True)
    response = await client.get(
        "/api/v1/evidence" if listing else f"/api/v1/evidence/{store.record.id}"
    )
    assert response.status_code == 200
    result = response.json()["items"][0] if listing else response.json()
    assert result["verification_details"] == (
        {"details_status": "unavailable"}
        if damage
        else {
            name: document.model_dump(mode="json")[name]
            for name in ("profile", "task_id", "confirmed_at", "body_checksum", "body_bytes")
        }
    )
    for private in (
        document.object_key,
        str(document.actor_principal_id),
        str(document.dispatch_id),
        "native_checksum",
        "intent_checksum",
        "evaluator_checksum",
        "synthetic-private-approval-must-not-escape",
        "synthetic-private-profile-must-not-escape",
        "object_key",
        "approval_document",
        "credential_ref",
    ):
        assert private not in response.text
    assert json.dumps(store.record.verification_details, sort_keys=True) == original


@pytest.mark.parametrize("listing", [False, True])
@pytest.mark.parametrize("damage", [None, "extra_field", "missing_field", "wrong_profile"])
async def test_approval_authorization_evidence_exposes_only_safe_summary(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
    listing: bool,
    damage: str | None,
) -> None:
    store, _, client = evidence_http
    document = store.use_approval_authorization()
    details = dict(store.record.verification_details)
    if damage == "extra_field":
        details["iam"] = {"conditions": "synthetic-private-approval-iam"}
    elif damage == "missing_field":
        details.pop("command_checksum")
    elif damage == "wrong_profile":
        details["profile"] = "synthetic-private-profile"
    store.record = replace(store.record, verification_details=details)
    original = json.dumps(details, sort_keys=True)
    response = await client.get(
        "/api/v1/evidence" if listing else f"/api/v1/evidence/{store.record.id}"
    )
    assert response.status_code == 200
    result = response.json()["items"][0] if listing else response.json()
    assert result["verification_details"] == (
        {"details_status": "unavailable"}
        if damage
        else {
            key: document.model_dump(mode="json")[key]
            for key in ("profile", "task_id", "confirmed_at", "body_checksum", "body_bytes")
        }
    )
    for private in (
        document.object_key,
        document.workflow_id,
        document.run_id,
        str(document.actor_principal_id),
        str(document.approval_id),
        str(document.command_id),
        str(document.decision_id),
        "command_checksum",
        "subject_digest",
        "synthetic-private-approval-iam",
        "synthetic-private-profile",
    ):
        assert private not in response.text
    assert json.dumps(store.record.verification_details, sort_keys=True) == original


async def use_actual_delivery_evidence(
    store: EvidenceStore, monkeypatch: pytest.MonkeyPatch, source_kind: str
) -> dict[str, object]:
    from gridcrew_persistence.models import Evidence

    from tests.fixtures.m3_task_delivery_publication import publication_fixture

    fixture, publisher = await publication_fixture(monkeypatch)
    await publisher.deliver(fixture.request)
    evidence = next(e for e in fixture.f.f.f.rows[Evidence] if e.source_kind == source_kind)
    store.record = replace(
        store.record,
        source_kind=evidence.source_kind,
        source=evidence.source,
        checksum=evidence.checksum,
        verification_details=dict(evidence.verification_details),
    )
    return dict(evidence.verification_details)


@pytest.mark.parametrize("listing", [False, True])
@pytest.mark.parametrize(
    "source_kind", ["task_agent_delivery_v1", "task_delivery_authorization_v1"]
)
@pytest.mark.parametrize("damage", [None, "extra_field", "missing_field", "wrong_profile"])
async def test_actual_delivery_evidence_uses_typed_safe_projection(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    listing: bool,
    source_kind: str,
    damage: str | None,
) -> None:
    store, _, client = evidence_http
    original = await use_actual_delivery_evidence(store, monkeypatch, source_kind)
    details = dict(original)
    if damage == "extra_field":
        details["iam"] = {"conditions": "synthetic-private-delivery-iam"}
    elif damage == "missing_field":
        details.pop("task_id")
    elif damage == "wrong_profile":
        details["profile"] = "synthetic-private-delivery-profile"
    store.record = replace(store.record, verification_details=details)
    before = json.dumps(details, sort_keys=True)
    response = await client.get(
        "/api/v1/evidence" if listing else f"/api/v1/evidence/{store.record.id}"
    )
    assert response.status_code == 200
    result = response.json()["items"][0] if listing else response.json()
    assert result["verification_details"] == (
        {"details_status": "unavailable"}
        if damage
        else {
            key: original[key]
            for key in ("profile", "task_id", "confirmed_at", "body_checksum", "body_bytes")
            if key in original
        }
    )
    for private in (
        "object_key",
        "snapshots",
        "grants",
        "original_authorization",
        "collector_principal_id",
        "requester_principal_id",
        "synthetic-private-delivery-iam",
        "synthetic-private-delivery-profile",
    ):
        assert private not in response.text
    assert json.dumps(store.record.verification_details, sort_keys=True) == before


@pytest.mark.parametrize("listing", [False, True])
@pytest.mark.parametrize(
    "source_kind", ["task_agent_delivery_v1", "task_delivery_authorization_v1"]
)
async def test_actual_delivery_private_projection_requires_current_read_permission(
    evidence_http: tuple[EvidenceStore, DownloadRace, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    listing: bool,
    source_kind: str,
) -> None:
    store, iam, client = evidence_http
    await use_actual_delivery_evidence(store, monkeypatch, source_kind)
    iam.enabled = False
    response = await client.get(
        "/api/v1/evidence" if listing else f"/api/v1/evidence/{store.record.id}"
    )
    assert response.status_code == 403
    assert "verification_details" not in response.text
