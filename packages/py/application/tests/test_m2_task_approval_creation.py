"""S3 task creation refuses unsafe approval assignments before dispatch."""

from __future__ import annotations

from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    TaskCreationSource,
    TaskRecord,
    TaskService,
    TaskStore,
)
from gridcrew_domain import ActorType


class _AllowAuthorization:
    def __init__(self, context: ActorContext) -> None:
        self.context = context

    async def authorize(self, **_: object) -> tuple[ActorContext, AuthorizationDecision]:
        return self.context, AuthorizationDecision(True, ("policy:1",), "policy_allow")


class _TaskStore:
    def __init__(self, source: TaskCreationSource) -> None:
        self.source = source
        self.created: dict[str, object] | None = None

    async def resolve_creation_source(self, **_: object) -> TaskCreationSource:
        return self.source

    async def create_task(self, **values: object) -> TaskRecord:
        self.created = values
        return cast(TaskRecord, object())


def _fixture() -> tuple[TaskService, _TaskStore, AuthorizationSubject, TaskCreationSource]:
    tenant_id = uuid4()
    principal_id = uuid4()
    subject = AuthorizationSubject(
        principal_id=principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        source_fingerprint="s3-test",
        correlation_id="s3-test",
        trace_id="a" * 32,
    )
    context = ActorContext(
        principal_id=principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        membership_id=uuid4(),
        correlation_id="s3-test",
        trace_id="a" * 32,
    )
    source = TaskCreationSource(
        release_id=uuid4(),
        employee_id=uuid4(),
        organization_id=uuid4(),
        workspace_id=uuid4(),
        owner_principal_id=uuid4(),
        release_checksum="b" * 64,
        release_status="executable",
        release_source_kind="acceptance_import",
        workflow_type="DigitalEmployeeTaskWorkflow",
        workflow_build_id="gridcrew-m2-file-verifier-v1",
        workflow_contract_version=1,
        artifact_id=uuid4(),
        artifact_version=1,
        artifact_checksum="c" * 64,
        artifact_size_bytes=12,
        artifact_media_type="text/plain",
    )
    store = _TaskStore(source)
    service = TaskService(
        cast(AuthorizationService, _AllowAuthorization(context)),
        cast(TaskStore, store),
        environment="test",
    )
    return service, store, subject, source


async def _create(
    service: TaskService,
    subject: AuthorizationSubject,
    source: TaskCreationSource,
    *,
    risk_level: str = "low",
    require_approval: bool = False,
    approver_principal_id: UUID | None = None,
    escalation_principal_id: UUID | None = None,
) -> TaskRecord:
    return await service.create_task(
        subject,
        business_key="s3-approval-test",
        workspace_id=source.workspace_id,
        employee_release_id=source.release_id,
        goal="Verify input",
        risk_level=risk_level,
        artifact_id=source.artifact_id,
        artifact_version=1,
        expected_checksum=source.artifact_checksum,
        require_approval=require_approval,
        approver_principal_id=approver_principal_id,
        escalation_principal_id=escalation_principal_id,
        reason="S3 safety test",
        idempotency_key="s3-approval-test",
    )


async def test_high_risk_requires_named_approver_and_keeps_assignment_in_digest() -> None:
    service, store, subject, source = _fixture()
    with pytest.raises(InvalidMutation, match="high-risk"):
        await _create(service, subject, source, risk_level="high")

    approver = uuid4()
    escalation = uuid4()
    await _create(
        service,
        subject,
        source,
        risk_level="critical",
        require_approval=True,
        approver_principal_id=approver,
        escalation_principal_id=escalation,
    )
    assert store.created is not None
    assert store.created["input_manifest"] == {
        "schema_version": 1,
        "artifact": {
            "id": str(source.artifact_id),
            "version": 1,
            "expected_checksum": source.artifact_checksum,
            "size_bytes": 12,
            "media_type": "text/plain",
        },
        "require_approval": True,
        "approver_principal_id": str(approver),
        "escalation_principal_id": str(escalation),
    }


async def test_self_approval_and_invalid_escalation_are_rejected() -> None:
    service, store, subject, source = _fixture()
    with pytest.raises(AuthorizationDenied, match="own task"):
        await _create(
            service,
            subject,
            source,
            require_approval=True,
            approver_principal_id=subject.principal_id,
        )
    with pytest.raises(AuthorizationDenied, match="independent"):
        await _create(
            service,
            subject,
            source,
            require_approval=True,
            approver_principal_id=uuid4(),
            escalation_principal_id=subject.principal_id,
        )
    assert store.created is None


async def test_no_approval_keeps_s2_manifest_shape() -> None:
    service, store, subject, source = _fixture()
    await _create(service, subject, source)
    assert store.created is not None
    manifest = cast(dict[str, object], store.created["input_manifest"])
    assert set(manifest) == {"schema_version", "artifact", "require_approval"}
    assert manifest["require_approval"] is False


async def test_assembly_candidate_cannot_enter_legacy_task_path() -> None:
    from dataclasses import replace

    service, store, subject, source = _fixture()
    store.source = replace(source, release_source_kind="assembly")
    with pytest.raises(AuthorizationDenied, match="qualified execution purpose"):
        await _create(service, subject, source)
    assert store.created is None
