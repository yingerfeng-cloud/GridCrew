"""Historical Schedule selection proof and canonical native occurrence identities."""

import hashlib
from uuid import UUID, uuid5

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_contracts.formal_schedules import (
    CreateFormalScheduleRequest,
    FormalScheduleRevisionDocument,
    ReviseFormalScheduleRequest,
    formal_schedule_request_checksum,
)
from gridcrew_contracts.schedules import FormalScheduleTaskTemplate, ScheduleSpecInput
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.assembly_models import EmployeeActivationEvent, EmployeeReleasePublication
from gridcrew_persistence.employee_activations import SqlEmployeeActivations
from gridcrew_persistence.employee_publications import SqlEmployeePublications
from gridcrew_persistence.formal_schedule_models import FormalScheduleRevisionBinding
from gridcrew_persistence.models import (
    AuditEvent,
    OutboxEvent,
    ScheduleBinding,
    ScheduleRevision,
    TemporalDispatchRecord,
)


async def require_schedule_requester(
    session: AsyncSession, tenant: UUID, principal: UUID, workspace: UUID
) -> None:
    from gridcrew_persistence.models import (
        Principal,
        ServiceIdentity,
        TenantMembership,
        WorkspaceMembership,
    )

    actual = await session.scalar(
        select(ServiceIdentity.id)
        .join(Principal, Principal.id == ServiceIdentity.principal_id)
        .join(
            TenantMembership,
            (TenantMembership.principal_id == Principal.id)
            & (TenantMembership.tenant_id == tenant),
        )
        .join(
            WorkspaceMembership,
            (WorkspaceMembership.principal_id == Principal.id)
            & (WorkspaceMembership.tenant_id == tenant)
            & (WorkspaceMembership.workspace_id == workspace),
        )
        .where(
            ServiceIdentity.tenant_id == tenant,
            ServiceIdentity.principal_id == principal,
            ServiceIdentity.status == "active",
            Principal.actor_type == "service",
            Principal.status == "active",
            TenantMembership.status == "active",
            WorkspaceMembership.status == "active",
        )
    )
    if actual is None:
        raise InvalidMutation("Schedule requester or its current scope membership is unavailable")


async def require_current_schedule_source(
    session: AsyncSession, tenant: UUID, schedule: UUID, revision: int
) -> None:
    from gridcrew_persistence.execution import SqlExecutionFactStore

    original = await read_formal_schedule_revision(session, tenant, schedule, revision)
    qualified = await SqlExecutionFactStore.qualify_in_session(
        session,
        tenant,
        original.request.employee_release_id,
        workspace_id=original.request.workspace_id,
        schedule_id=schedule,
        schedule_revision=revision,
    )
    if qualified is None or qualified.facts.activated_workspace_id != original.request.workspace_id:
        raise InvalidMutation(
            "Formal Schedule has no current original-version execution eligibility"
        )
    await require_schedule_requester(
        session, tenant, original.service_principal_id, original.request.workspace_id
    )


def occurrence_identity(tenant: UUID, schedule: UUID, key: str) -> tuple[str, str]:
    digest = hashlib.sha256(f"{tenant}:{schedule}:{key}".encode()).hexdigest()
    return f"schedule-{schedule.hex}-{digest[:32]}", f"schedule-occurrence-{digest}"


async def read_formal_schedule_revision(
    session: AsyncSession, tenant: UUID, schedule: UUID, revision: int
) -> FormalScheduleRevisionDocument:
    from gridcrew_persistence.schedules import _SCHEDULE_COMMAND_NAMESPACE, _digest

    row = await session.get(FormalScheduleRevisionBinding, (tenant, schedule, revision))
    binding = await session.get(ScheduleBinding, schedule)
    stored = await session.get(ScheduleRevision, (tenant, schedule, revision))
    if row is None or binding is None or stored is None or binding.tenant_id != tenant:
        raise ResourceNotFound("Formal Schedule has no exact original revision binding")
    try:
        doc = FormalScheduleRevisionDocument.model_validate(row.document)
        template = FormalScheduleTaskTemplate.model_validate(stored.input_manifest)
        spec = ScheduleSpecInput.model_validate(stored.spec)
    except ValueError:
        raise InvalidMutation("Formal Schedule original revision document is invalid") from None
    q, scope = doc.request, doc.scope
    source_request: CreateFormalScheduleRequest | ReviseFormalScheduleRequest
    if doc.operation == "create":
        source_request = CreateFormalScheduleRequest(
            service_principal_id=doc.service_principal_id, spec=doc.spec, task=q
        )
    else:
        if doc.expected_version is None:
            raise InvalidMutation("Formal Schedule revision has no original expected version")
        source_request = ReviseFormalScheduleRequest(
            expected_version=doc.expected_version, spec=doc.spec, task=q
        )
    if (
        row.checksum != payload_checksum(row.document)
        or doc.request_checksum
        != formal_schedule_request_checksum(
            source_request, schedule if doc.operation == "revise" else None
        )
        or (
            row.tenant_id,
            row.schedule_id,
            row.revision,
            row.employee_id,
            row.workspace_id,
            row.release_id,
            row.activation_revision,
            row.service_principal_id,
            row.request_checksum,
            row.created_at,
        )
        != (
            tenant,
            schedule,
            revision,
            doc.employee_id,
            q.workspace_id,
            q.employee_release_id,
            q.activation_revision,
            doc.service_principal_id,
            doc.request_checksum,
            doc.created_at,
        )
        or (
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
            q.business_key,
            doc.service_principal_id,
        )
        != (
            tenant,
            binding.organization_id,
            binding.workspace_id,
            binding.business_key,
            binding.service_principal_id,
        )
        or (
            stored.revision,
            template.task,
            spec,
            stored.input_digest,
            stored.created_by,
            stored.created_at,
        )
        != (revision, q, doc.spec, _digest(stored.input_manifest), doc.requested_by, doc.created_at)
        or (
            binding.current_revision == revision
            and binding.employee_release_id != q.employee_release_id
        )
        or (
            stored.time_zone,
            stored.start_at,
            stored.end_at,
            stored.overlap_policy,
            stored.catchup_window_seconds,
            stored.max_backfill_occurrences,
        )
        != (
            spec.time_zone,
            spec.start_at,
            spec.end_at,
            spec.overlap_policy,
            spec.catchup_window_seconds,
            spec.max_backfill_occurrences,
        )
    ):
        raise InvalidMutation("Formal Schedule revision differs from its immutable original source")
    event = await session.scalar(
        select(EmployeeActivationEvent).where(
            EmployeeActivationEvent.tenant_id == tenant,
            EmployeeActivationEvent.employee_id == doc.employee_id,
            EmployeeActivationEvent.workspace_id == scope.workspace_id,
            EmployeeActivationEvent.revision == q.activation_revision,
        )
    )
    receipt = await SqlEmployeeActivations._receipt(session, tenant, doc.activation_operation_id)
    if (
        event is None
        or event.id != doc.activation_event_id
        or event.operation_id != doc.activation_operation_id
        or (
            event.release_id != q.employee_release_id
            or event.action not in {"activate", "rollout", "rollback"}
            or event.occurred_at > doc.created_at
        )
        or receipt is None
        or not any(
            t.after.workspace_id == scope.workspace_id
            and t.after.release_id == q.employee_release_id
            and t.after.revision == q.activation_revision
            and t.after.enabled
            for t in receipt.transitions
        )
    ):
        raise InvalidMutation("Formal Schedule original activation has no full atomic receipt")
    publication = await session.scalar(
        select(EmployeeReleasePublication).where(
            EmployeeReleasePublication.tenant_id == tenant,
            EmployeeReleasePublication.employee_id == doc.employee_id,
            EmployeeReleasePublication.release_id == q.employee_release_id,
        )
    )
    if publication is None or (
        publication.id,
        publication.candidate_checksum,
        publication.dependency_checksum,
    ) != (doc.publication_id, q.release_checksum, doc.dependency_checksum):
        raise InvalidMutation("Formal Schedule original publication has no full passed receipt")
    published = await SqlEmployeePublications._receipt(session, tenant, publication.operation_id)
    if (
        published is None
        or published.decision != "passed"
        or published.publication_id != doc.publication_id
    ):
        raise InvalidMutation("Formal Schedule original publication has no full passed receipt")
    command = await session.scalar(
        select(TemporalDispatchRecord).where(
            TemporalDispatchRecord.tenant_id == tenant,
            TemporalDispatchRecord.kind == "schedule_control",
            TemporalDispatchRecord.target_id == schedule,
            TemporalDispatchRecord.command_id == doc.command_id,
        )
    )
    if command is None or (
        command.actor_id != doc.requested_by
        or command.payload_hash != _digest(command.payload)
        or command.payload.get("formal_revision_checksum") != row.checksum
        or command.payload.get("task_template") != stored.input_manifest
        or command.payload.get("spec") != stored.spec
        or command.payload.get("operation") != doc.operation
        or command.payload.get("input_digest") != stored.input_digest
        or command.payload.get("tenant_id") != str(tenant)
        or command.payload.get("schedule_id") != str(schedule)
        or command.payload.get("service_principal_id") != str(doc.service_principal_id)
        or command.payload.get("organization_id") != str(scope.organization_id)
        or command.payload.get("workspace_id") != str(scope.workspace_id)
        or command.payload.get("workflow_input_version") != 2
        or command.payload.get("temporal_schedule_id") != binding.temporal_schedule_id
        or (
            doc.operation == "create"
            and (
                command.payload.get("revision") != 1
                or command.payload.get("version") != 1
                or command.payload.get("employee_release_id") != str(q.employee_release_id)
            )
        )
        or (
            doc.operation == "revise"
            and (
                command.payload.get("next_revision") != revision
                or command.payload.get("expected_version") != doc.expected_version
                or command.payload.get("next_employee_release_id") != str(q.employee_release_id)
            )
        )
    ):
        raise InvalidMutation("Formal Schedule has no original atomic control command")
    events = tuple(
        (
            await session.scalars(
                select(OutboxEvent).where(
                    OutboxEvent.tenant_id == tenant,
                    OutboxEvent.aggregate_type == "schedule_binding",
                    OutboxEvent.aggregate_id == schedule,
                )
            )
        ).all()
    )
    matching = []
    for v in events:
        result = v.payload.get("result")
        if isinstance(result, dict) and result.get("formal_revision_checksum") == row.checksum:
            matching.append(v)
    if len(matching) != 1:
        raise InvalidMutation("Formal Schedule original control has no unique Outbox result")
    outbox = matching[0]
    key = outbox.idempotency_key
    audit = await session.scalar(
        select(AuditEvent).where(
            AuditEvent.tenant_id == tenant,
            AuditEvent.object_type == "schedule_binding",
            AuditEvent.object_id == schedule,
            AuditEvent.actor_id == doc.requested_by,
            AuditEvent.action == "schedule:manage",
            AuditEvent.after_summary == outbox.payload["result"],
        )
    )
    if (
        not isinstance(key, str)
        or hashlib.sha256(key.encode()).hexdigest() != doc.idempotency_key_checksum
        or (
            uuid5(_SCHEDULE_COMMAND_NAMESPACE, f"{tenant}:{key}") != doc.command_id
            or outbox.actor_id != doc.requested_by
            or outbox.payload.get("request_digest") != doc.request_checksum
            or outbox.organization_id != scope.organization_id
            or outbox.workspace_id != scope.workspace_id
            or outbox.event_type != "gridcrew.schedule.manage.v1"
            or audit is None
            or audit.reason != q.reason
            or audit.organization_id != scope.organization_id
            or audit.workspace_id != scope.workspace_id
            or audit.result != "success"
            or audit.actor_type != outbox.actor_type
            or command.payload.get("actor_type") != audit.actor_type
        )
    ):
        raise InvalidMutation(
            "Formal Schedule binding, Audit and Outbox were not committed together"
        )
    return doc
