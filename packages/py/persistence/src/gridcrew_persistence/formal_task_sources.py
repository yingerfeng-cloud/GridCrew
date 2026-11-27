"""Original formal Task source proof, independent of the current selected release."""

import hashlib
from decimal import Decimal

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
    TaskCreationSource,
)
from gridcrew_application.policy import Action
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.formal_tasks import FormalTaskBindingDocument
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.assembly_models import EmployeeActivationEvent, EmployeeReleasePublication
from gridcrew_persistence.employee_activations import SqlEmployeeActivations
from gridcrew_persistence.employee_publications import SqlEmployeePublications
from gridcrew_persistence.formal_schedule_models import FormalScheduleOccurrenceSource
from gridcrew_persistence.formal_task_models import FormalTaskBinding
from gridcrew_persistence.model_budget_accounts import PROFILE
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetTaskBinding
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    AuditEvent,
    EmployeeRelease,
    OutboxEvent,
    Principal,
    Task,
    TaskInputArtifact,
)


async def read_formal_task_binding(session: AsyncSession, task: Task) -> FormalTaskBindingDocument:
    binding = FormalTaskBinding
    source = (
        await session.execute(
            select(
                binding,
                ModelBudgetTaskBinding,
                ModelBudgetAccount,
                EmployeeActivationEvent,
                EmployeeReleasePublication,
                FormalScheduleOccurrenceSource,
            )
            .outerjoin(
                ModelBudgetTaskBinding,
                (ModelBudgetTaskBinding.tenant_id == binding.tenant_id)
                & (ModelBudgetTaskBinding.task_id == binding.task_id),
            )
            .outerjoin(ModelBudgetAccount, ModelBudgetAccount.id == binding.round_account_id)
            .outerjoin(
                EmployeeActivationEvent,
                (EmployeeActivationEvent.tenant_id == binding.tenant_id)
                & (EmployeeActivationEvent.employee_id == binding.employee_id)
                & (EmployeeActivationEvent.workspace_id == binding.workspace_id)
                & (EmployeeActivationEvent.revision == binding.activation_revision),
            )
            .outerjoin(
                EmployeeReleasePublication,
                (EmployeeReleasePublication.tenant_id == binding.tenant_id)
                & (EmployeeReleasePublication.employee_id == binding.employee_id)
                & (EmployeeReleasePublication.release_id == binding.release_id),
            )
            .outerjoin(
                FormalScheduleOccurrenceSource,
                (FormalScheduleOccurrenceSource.tenant_id == binding.tenant_id)
                & (FormalScheduleOccurrenceSource.task_id == binding.task_id),
            )
            .where(binding.tenant_id == task.tenant_id, binding.task_id == task.id)
        )
    ).one_or_none()
    if source is None:
        raise InvalidMutation("Formal Task has no original atomic workspace binding")
    row, budget, account, event, publication, occurrence = source
    try:
        doc = FormalTaskBindingDocument.model_validate(row.document)
    except ValueError:
        raise InvalidMutation("Formal Task original binding document is invalid") from None
    r, scope = doc.request, doc.scope
    if (
        row.checksum != payload_checksum(row.document)
        or (
            row.tenant_id,
            row.task_id,
            row.employee_id,
            row.workspace_id,
            row.release_id,
            row.activation_revision,
            row.request_checksum,
            row.round_account_id,
            row.created_at,
        )
        != (
            scope.tenant_id,
            doc.task_id,
            doc.employee_id,
            r.workspace_id,
            r.employee_release_id,
            r.activation_revision,
            doc.request_checksum,
            doc.round_account_id,
            doc.created_at,
        )
        or (
            task.tenant_id,
            task.id,
            task.organization_id,
            task.workspace_id,
            task.requester_principal_id,
            task.owner_principal_id,
            task.employee_release_id,
            task.business_key,
            task.goal,
            task.risk_level,
            task.input_digest,
            task.input_manifest,
            task.created_at,
        )
        != (
            scope.tenant_id,
            doc.task_id,
            scope.organization_id,
            scope.workspace_id,
            doc.requested_by,
            doc.owner_principal_id,
            r.employee_release_id,
            r.business_key,
            r.goal,
            r.risk_level,
            doc.input_digest,
            doc.input_manifest.model_dump(mode="json"),
            doc.created_at,
        )
    ):
        raise InvalidMutation("Formal Task differs from its immutable original binding")
    inputs = tuple(
        (
            await session.scalars(
                select(TaskInputArtifact).where(
                    TaskInputArtifact.tenant_id == task.tenant_id,
                    TaskInputArtifact.task_id == task.id,
                )
            )
        ).all()
    )
    expected_inputs = {
        (ref.artifact_id, ref.artifact_version, role)
        for ref, role in ((r.goal_input, "primary"), *((s, "source") for s in r.sources))
    }
    if (
        len(inputs) != len(expected_inputs)
        or {(v.artifact_id, v.artifact_version, v.input_role) for v in inputs} != expected_inputs
    ):
        raise InvalidMutation("Formal Task input rows differ from its complete original manifest")
    if (
        budget is None
        or account is None
        or (budget.profile_key, budget.round_account_id, budget.created_by, budget.created_at)
        != (PROFILE, doc.round_account_id, doc.requested_by, doc.created_at)
        or (account.tenant_id, account.profile_key, account.kind, account.bucket_key)
        != (task.tenant_id, PROFILE, "round", f"formal:{doc.round_account_id}")
        or not Decimal(0) < account.limit_amount <= Decimal(30)
    ):
        raise InvalidMutation("Formal Task has no original scoped funding round assignment")
    if (
        event is None
        or event.id != doc.activation_event_id
        or event.operation_id != doc.activation_operation_id
        or event.release_id != task.employee_release_id
        or event.action not in {"activate", "rollout", "rollback"}
        or event.occurred_at > doc.created_at
    ):
        raise InvalidMutation("Formal Task has no exact original positive activation event")
    activation = await SqlEmployeeActivations._receipt(
        session, task.tenant_id, doc.activation_operation_id
    )
    original = (
        next(
            (t.after for t in activation.transitions if t.after.workspace_id == task.workspace_id),
            None,
        )
        if activation
        else None
    )
    if original is None or (
        original.release_id,
        original.revision,
        original.enabled,
        original.updated_at,
    ) != (task.employee_release_id, r.activation_revision, True, event.occurred_at):
        raise InvalidMutation("Formal Task activation lacks its original atomic positive receipt")
    if publication is None or (
        publication.id,
        publication.candidate_checksum,
        publication.dependency_checksum,
    ) != (doc.publication_id, r.release_checksum, doc.dependency_checksum):
        raise InvalidMutation("Formal Task publication source differs from its original binding")
    published = await SqlEmployeePublications._receipt(
        session, task.tenant_id, publication.operation_id
    )
    if (
        published is None
        or published.decision != "passed"
        or (published.publication_id != doc.publication_id)
    ):
        raise InvalidMutation("Formal Task has no original atomic passed publication receipt")
    events = tuple(
        (
            await session.scalars(
                select(OutboxEvent).where(
                    OutboxEvent.tenant_id == task.tenant_id,
                    OutboxEvent.aggregate_type == "task",
                    OutboxEvent.aggregate_id == task.id,
                    OutboxEvent.event_type == "gridcrew.task.create.v1",
                )
            )
        ).all()
    )
    outbox = events[0] if len(events) == 1 else None
    audits = tuple(
        (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == task.tenant_id,
                    AuditEvent.object_type == "task",
                    AuditEvent.object_id == task.id,
                    AuditEvent.action == "task:create",
                )
            )
        ).all()
    )
    result = outbox.payload.get("result") if outbox is not None else None
    if (
        outbox is None
        or len(audits) != 1
        or not isinstance(result, dict)
        or outbox.aggregate_type != "task"
        or outbox.aggregate_id != task.id
        or outbox.aggregate_version != 1
        or outbox.actor_id != doc.requested_by
        or hashlib.sha256(outbox.idempotency_key.encode()).hexdigest()
        != doc.idempotency_key_checksum
        or outbox.payload.get("request_digest") != doc.request_checksum
        or result.get("formal_binding_checksum") != row.checksum
        or result.get("id") != str(task.id)
        or result.get("input_digest") != task.input_digest
        or result.get("employee_release_id") != str(task.employee_release_id)
        or audits[0].actor_id != doc.requested_by
        or audits[0].after_summary != result
        or audits[0].reason != r.reason
    ):
        raise InvalidMutation("Formal Task binding, Audit and Outbox were not committed together")
    if occurrence is not None or result.get("formal_schedule_origin_checksum") is not None:
        from gridcrew_persistence.formal_schedule_occurrence_sources import (
            read_formal_schedule_occurrence,
        )

        if (
            occurrence is None
            or result.get("formal_schedule_origin_checksum") != occurrence.checksum
        ):
            raise InvalidMutation("Scheduled Task origin and original Task Outbox differ")
        await read_formal_schedule_occurrence(session, task, doc)
    return doc


async def formal_task_start_source(
    session: AsyncSession, task: Task, release: EmployeeRelease
) -> TaskCreationSource:
    doc = await read_formal_task_binding(session, task)
    body = AssembledReleaseSnapshot.model_validate(release.snapshot)
    r = doc.request
    if (
        (
            release.tenant_id,
            release.id,
            release.digital_employee_id,
            release.source_kind,
            release.status,
            release.checksum,
            release.dependency_checksum,
        )
        != (
            task.tenant_id,
            r.employee_release_id,
            doc.employee_id,
            "assembly",
            "executable",
            r.release_checksum,
            doc.dependency_checksum,
        )
        or release.checksum != payload_checksum(release.snapshot)
        or body.workflow.type != release.workflow_type
        or body.workflow.build_id != release.workflow_build_id
        or body.workflow.contract_version != release.workflow_contract_version
    ):
        raise InvalidMutation("Formal Task start differs from its immutable release")
    primary = None
    for ref in (r.goal_input, *r.sources):
        parent = await session.get(Artifact, ref.artifact_id)
        version = await session.get(
            ArtifactVersion, (task.tenant_id, ref.artifact_id, ref.artifact_version)
        )
        if (
            parent is None
            or version is None
            or (parent.tenant_id, parent.workspace_id, parent.status)
            != (task.tenant_id, task.workspace_id, "active")
            or version.checksum != ref.checksum
            or version.storage_status != "available"
            or version.scan_status not in {"not_scanned", "clean"}
        ):
            raise InvalidMutation("Formal Task current original input is unavailable")
        if ref == r.goal_input:
            primary = version
    assert primary is not None
    return TaskCreationSource(
        release_id=release.id,
        employee_id=doc.employee_id,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        owner_principal_id=task.owner_principal_id,
        release_checksum=release.checksum,
        release_status=release.status,
        release_source_kind=release.source_kind,
        workflow_type=body.workflow.type,
        workflow_build_id=body.workflow.build_id,
        workflow_contract_version=body.workflow.contract_version,
        artifact_id=r.goal_input.artifact_id,
        artifact_version=r.goal_input.artifact_version,
        artifact_checksum=primary.checksum,
        artifact_size_bytes=primary.size_bytes,
        artifact_media_type=primary.media_type,
    )


async def require_current_formal_task(
    session: AsyncSession, task: Task
) -> FormalTaskBindingDocument:
    """Current use keeps the original release but requires a live enabled workspace."""
    from gridcrew_persistence.execution import SqlExecutionFactStore

    qualified = await SqlExecutionFactStore.qualify_in_session(
        session,
        task.tenant_id,
        task.employee_release_id,
        workspace_id=task.workspace_id,
        task_id=task.id,
    )
    if (
        qualified is None
        or qualified.formal_task_binding is None
        or qualified.facts.status != "executable"
        or not qualified.facts.published
        or qualified.facts.activated_workspace_id != task.workspace_id
        or qualified.record.checksum != qualified.formal_task_binding.request.release_checksum
    ):
        raise InvalidMutation(
            "Formal Task current employee, workspace or original release is unavailable"
        )
    return qualified.formal_task_binding


async def require_formal_requester(
    session: AsyncSession,
    task: Task,
    authorization: AuthorizationService,
    correlation_id: str,
    trace_id: str,
) -> ActorContext:
    principal = await session.get(Principal, task.requester_principal_id)
    if principal is None or principal.actor_type not in {"human", "service"}:
        raise AuthorizationDenied("Formal Task requester is unavailable")
    context, decision = await authorization.authorize(
        principal_id=principal.id,
        actor_type=ActorType(principal.actor_type),
        authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
        tenant_id=task.tenant_id,
        request=AuthorizationRequest(
            Action.TASK_CREATE.value,
            "task",
            task.id,
            ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
        ),
        resource=ResourceAttributes(task.owner_principal_id),
        source_fingerprint=f"formal-task-requester:{task.id}",
        correlation_id=correlation_id,
        trace_id=trace_id,
    )
    if (
        context is None
        or not decision.allowed
        or (context.tenant_id, context.principal_id, context.actor_type)
        != (task.tenant_id, principal.id, ActorType(principal.actor_type))
    ):
        raise AuthorizationDenied("Formal Task requester no longer has scoped create rights")
    return context
