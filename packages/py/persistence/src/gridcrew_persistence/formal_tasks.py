"""Atomic formal Task, original activation pin, funding assignment and Temporal intent."""

import hashlib
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    TaskRecord,
)
from gridcrew_application.formal_tasks import (
    FormalTaskAuthorization,
    FormalTaskInput,
    FormalTaskSource,
    FormalTaskTargetHeader,
)
from gridcrew_application.tasks import task_workflow_id
from gridcrew_application.workforce import DigitalEmployeeRecord
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.formal_schedules import (
    FormalScheduleOccurrenceOrigin,
    FormalScheduleRevisionDocument,
    occurrence_identity,
    occurrence_task_request,
)
from gridcrew_contracts.formal_tasks import (
    FORMAL_TASK_NAMESPACE,
    CreateFormalTaskRequest,
    FormalTaskBindingDocument,
    formal_round_identity,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.assembly_candidates import candidate_history, lock_dependency_manifest
from gridcrew_persistence.assembly_models import (
    EmployeeActivationEvent,
    EmployeeEvaluationContext,
    EmployeeWorkspaceActivation,
)
from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.employee_activations import SqlEmployeeActivations, activation_view
from gridcrew_persistence.employee_publications import lock_publication_iam
from gridcrew_persistence.formal_schedule_models import FormalScheduleOccurrenceSource
from gridcrew_persistence.formal_schedule_sources import (
    read_formal_schedule_revision,
    require_schedule_requester,
)
from gridcrew_persistence.formal_schedule_stops import require_occurrence_allowed
from gridcrew_persistence.formal_task_models import FormalTaskBinding
from gridcrew_persistence.formal_task_sources import read_formal_task_binding
from gridcrew_persistence.model_budget_accounts import PROFILE, policy_caps
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    DigitalEmployee,
    EmployeeRelease,
    Position,
    Principal,
    ScheduleOccurrence,
    Task,
    TaskInputArtifact,
    TemporalDispatchRecord,
    Workspace,
)
from gridcrew_persistence.tasks import _digest, _task_payload, _task_record
from gridcrew_persistence.workforce import _employee_record


class SqlFormalTasks:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self.sessions = sessions
        self.activations = SqlEmployeeActivations(sessions, authorization)

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, authorization: AuthorizationService
    ) -> "SqlFormalTasks":
        return cls(async_sessionmaker(engine, expire_on_commit=False), authorization)

    async def target_headers(
        self, tenant: UUID, workspace: UUID, *, limit: int, after: UUID | None
    ) -> tuple[FormalTaskTargetHeader, ...]:
        query = (
            select(
                DigitalEmployee, Principal, Position, EmployeeWorkspaceActivation, EmployeeRelease
            )
            .join(Principal, Principal.id == DigitalEmployee.principal_id)
            .join(
                Position,
                (Position.tenant_id == DigitalEmployee.tenant_id)
                & (Position.id == DigitalEmployee.position_id),
            )
            .join(
                Workspace,
                (Workspace.tenant_id == DigitalEmployee.tenant_id)
                & (Workspace.organization_id == Position.organization_id)
                & (Workspace.id == workspace),
            )
            .join(
                EmployeeWorkspaceActivation,
                (EmployeeWorkspaceActivation.tenant_id == DigitalEmployee.tenant_id)
                & (EmployeeWorkspaceActivation.employee_id == DigitalEmployee.id)
                & (EmployeeWorkspaceActivation.workspace_id == Workspace.id)
                & (EmployeeWorkspaceActivation.organization_id == Position.organization_id),
            )
            .join(
                EmployeeRelease,
                (EmployeeRelease.tenant_id == DigitalEmployee.tenant_id)
                & (EmployeeRelease.digital_employee_id == DigitalEmployee.id)
                & (EmployeeRelease.id == EmployeeWorkspaceActivation.release_id),
            )
            .where(
                DigitalEmployee.tenant_id == tenant,
                DigitalEmployee.status == "active",
                Principal.status == "active",
                Position.status == "active",
                Workspace.status == "active",
                EmployeeWorkspaceActivation.enabled.is_(True),
                EmployeeRelease.source_kind == "assembly",
                EmployeeRelease.status == "executable",
            )
            .order_by(DigitalEmployee.id)
            .limit(limit)
        )
        if after is not None:
            query = query.where(DigitalEmployee.id > after)
        async with self.sessions() as session:
            return tuple(
                FormalTaskTargetHeader(
                    _employee_record(e, principal, position.organization_id),
                    activation_view(mapping),
                    release.release_version,
                    release.checksum,
                )
                for e, principal, position, mapping, release in (await session.execute(query)).all()
            )

    async def verify_target(self, header: FormalTaskTargetHeader) -> None:
        e, a = header.employee, header.activation
        async with self.sessions() as session:
            loaded = await self.activations._inventory(session, e.tenant_id, e.id)
            candidate = await candidate_history(session, e.tenant_id, a.release_id)
            if (
                loaded is None
                or loaded[0].employee != e
                or a not in loaded[0].activations
                or candidate is None
                or candidate.receipt.checksum != header.release_checksum
                or candidate.receipt.snapshot.release_version != header.release_version
            ):
                raise ResourceConflict("Formal Task target changed during source selection")
            await self.activations._published(session, e, a.release_id, candidate)
            event = await session.scalar(
                select(EmployeeActivationEvent).where(
                    EmployeeActivationEvent.tenant_id == e.tenant_id,
                    EmployeeActivationEvent.employee_id == e.id,
                    EmployeeActivationEvent.workspace_id == a.workspace_id,
                    EmployeeActivationEvent.revision == a.revision,
                )
            )
            receipt = (
                await self.activations._receipt(session, e.tenant_id, event.operation_id)
                if event
                else None
            )
            if (
                event is None
                or event.action not in {"activate", "rollout", "rollback"}
                or not receipt
                or not any(t.after == a for t in receipt.transitions)
            ):
                raise InvalidMutation(
                    "Formal Task target has no original atomic activation receipt"
                )

    async def target(
        self, tenant: UUID, employee: UUID, workspace: UUID
    ) -> DigitalEmployeeRecord | None:
        async with self.sessions() as session:
            # Resolve only the actual target header before authorizing detailed
            # employee configuration. An unrelated mapping must not disclose it.
            row = (
                await session.execute(
                    select(DigitalEmployee, Principal, Position)
                    .join(Principal, Principal.id == DigitalEmployee.principal_id)
                    .join(
                        Position,
                        (Position.tenant_id == DigitalEmployee.tenant_id)
                        & (Position.id == DigitalEmployee.position_id),
                    )
                    .join(
                        Workspace,
                        (Workspace.id == workspace)
                        & (Workspace.tenant_id == DigitalEmployee.tenant_id)
                        & (Workspace.organization_id == Position.organization_id),
                    )
                    .join(
                        EmployeeWorkspaceActivation,
                        (EmployeeWorkspaceActivation.tenant_id == DigitalEmployee.tenant_id)
                        & (EmployeeWorkspaceActivation.employee_id == DigitalEmployee.id)
                        & (EmployeeWorkspaceActivation.workspace_id == Workspace.id)
                        & (EmployeeWorkspaceActivation.organization_id == Position.organization_id),
                    )
                    .where(DigitalEmployee.tenant_id == tenant, DigitalEmployee.id == employee)
                )
            ).one_or_none()
            return _employee_record(row[0], row[1], row[2].organization_id) if row else None

    async def _source(
        self,
        session: AsyncSession,
        tenant: UUID,
        r: CreateFormalTaskRequest,
        *,
        locked: bool = False,
        schedule: FormalScheduleRevisionDocument | None = None,
    ) -> FormalTaskSource:
        loaded = await self.activations._inventory(session, tenant, r.employee_id, locked=locked)
        if loaded is None:
            raise ResourceNotFound("Formal Task employee is unavailable")
        employee = loaded[0].employee
        mapping = next((a for a in loaded[0].activations if a.workspace_id == r.workspace_id), None)
        query = select(Workspace).where(
            Workspace.tenant_id == tenant, Workspace.id == r.workspace_id
        )
        workspace = await session.scalar(query.with_for_update() if locked else query)
        evaluation = await session.scalar(
            select(EmployeeEvaluationContext.id).where(
                EmployeeEvaluationContext.tenant_id == tenant,
                EmployeeEvaluationContext.workspace_id == r.workspace_id,
            )
        )
        selected = mapping
        selection_matches = mapping is not None and (
            mapping.release_id,
            mapping.revision,
            mapping.enabled,
        ) == (r.employee_release_id, r.activation_revision, True)
        if schedule is not None:
            original = await read_formal_schedule_revision(
                session, tenant, schedule.schedule_id, schedule.revision
            )
            if (
                original != schedule
                or (employee.principal_id, employee.owner_principal_id)
                != (original.execution_principal_id, original.owner_principal_id)
                or CreateFormalTaskRequest.model_validate(
                    {
                        **r.model_dump(),
                        "business_key": original.request.business_key,
                        "reason": original.request.reason,
                    }
                )
                != original.request
            ):
                raise InvalidMutation("Scheduled Task differs from its exact original template")
            receipt = await self.activations._receipt(
                session, tenant, original.activation_operation_id
            )
            selected = (
                next(
                    (
                        v.after
                        for v in receipt.transitions
                        if v.after.workspace_id == r.workspace_id
                    ),
                    None,
                )
                if receipt
                else None
            )
            selection_matches = (
                mapping is not None
                and mapping.enabled
                and mapping.revision >= r.activation_revision
                and selected is not None
                and selected.enabled
                and (selected.release_id, selected.revision)
                == (r.employee_release_id, r.activation_revision)
            )
        if (
            mapping is None
            or workspace is None
            or evaluation is not None
            or not selection_matches
            or (workspace.organization_id, workspace.status) != (employee.organization_id, "active")
        ):
            raise ResourceConflict("Formal Task workspace selection is unavailable or changed")
        if selected is None:
            raise InvalidMutation("Formal Task has no exact original activation source")
        candidate = await candidate_history(session, tenant, r.employee_release_id)
        if candidate is None or (
            candidate.receipt.snapshot.employee_id != employee.id
            or candidate.receipt.checksum != r.release_checksum
        ):
            raise ResourceConflict("Formal Task version is not the original selected employee")
        values = {}
        for ref in sorted(
            (r.goal_input, *r.sources), key=lambda v: (v.artifact_id, v.artifact_version)
        ):
            input_query = (
                select(Artifact, ArtifactVersion)
                .join(
                    ArtifactVersion,
                    (ArtifactVersion.tenant_id == Artifact.tenant_id)
                    & (ArtifactVersion.artifact_id == Artifact.id)
                    & (ArtifactVersion.version == ref.artifact_version),
                )
                .where(
                    Artifact.tenant_id == tenant,
                    Artifact.id == ref.artifact_id,
                    Artifact.workspace_id == r.workspace_id,
                    Artifact.status == "active",
                    ArtifactVersion.checksum == ref.checksum,
                    ArtifactVersion.storage_status == "available",
                    ArtifactVersion.scan_status.in_(("not_scanned", "clean")),
                )
            )
            row = (
                await session.execute(input_query.with_for_update() if locked else input_query)
            ).one_or_none()
            if row is None:
                raise ResourceNotFound(
                    "Formal Task input version is unavailable in its exact scope"
                )
            artifact, version = row
            values[(ref.artifact_id, ref.artifact_version)] = FormalTaskInput(
                ref, artifact.created_by, version.size_bytes, version.media_type
            )
        return FormalTaskSource(
            employee,
            candidate,
            selected,
            tuple(values[(v.artifact_id, v.artifact_version)] for v in (r.goal_input, *r.sources)),
        )

    async def source(self, tenant: UUID, request: CreateFormalTaskRequest) -> FormalTaskSource:
        async with self.sessions() as session:
            return await self._source(session, tenant, request)

    async def source_for_schedule(
        self,
        tenant: UUID,
        request: CreateFormalTaskRequest,
        revision: FormalScheduleRevisionDocument,
    ) -> FormalTaskSource:
        async with self.sessions() as session:
            return await self._source(session, tenant, request, schedule=revision)

    async def existing(
        self, tenant: UUID, identity: UUID
    ) -> tuple[TaskRecord, FormalTaskBindingDocument] | None:
        async with self.sessions() as session:
            task = await session.get(Task, identity)
            if task is None:
                return None
            if task.tenant_id != tenant:
                raise IdempotencyConflict("Formal Task identity belongs to another scope")
            binding = await read_formal_task_binding(session, task)
            return await _task_record(session, task), binding

    async def create(
        self,
        subject: AuthorizationSubject,
        task_id: UUID,
        request: CreateFormalTaskRequest,
        source: FormalTaskSource,
        authority: FormalTaskAuthorization,
        key: str,
        verify_current: Callable[[], Awaitable[FormalTaskAuthorization]],
        *,
        origin: FormalScheduleOccurrenceOrigin | None = None,
        verify_native: Callable[[], Awaitable[FormalScheduleOccurrenceOrigin]] | None = None,
    ) -> TaskRecord:
        context = authority.context
        digest = payload_checksum(request.model_dump(mode="json"))
        metadata = MutationMetadata(
            "task:create", key, digest, context.policy_versions, request.reason
        )
        try:
            async with self.sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                await lock_publication_iam(session, subject.tenant_id, subject.principal_id)
                schedule = None
                if origin is not None:
                    schedule = await read_formal_schedule_revision(
                        session, subject.tenant_id, origin.schedule_id, origin.revision
                    )
                    await require_schedule_requester(
                        session,
                        subject.tenant_id,
                        schedule.service_principal_id,
                        schedule.request.workspace_id,
                    )
                    _, original_key = occurrence_identity(
                        subject.tenant_id, origin.schedule_id, origin.occurrence_key
                    )
                    if (
                        key != original_key
                        or schedule.service_principal_id != subject.principal_id
                        or occurrence_task_request(schedule, origin) != request
                        or verify_native is None
                    ):
                        raise InvalidMutation(
                            "Formal occurrence requires its exact native source and requester"
                        )
                elif verify_native is not None:
                    raise InvalidMutation(
                        "Native verification requires the actual occurrence source"
                    )
                replay = await replay_result(session, context, metadata, "task")
                if replay is not None:
                    task = await session.get(Task, task_id)
                    if task is None:
                        raise IdempotencyConflict("Original formal Task result is missing")
                    original = await read_formal_task_binding(session, task)
                    if original.request != request or original.requested_by != subject.principal_id:
                        raise IdempotencyConflict(
                            "Formal Task already has different original input"
                        )
                    return await _task_record(session, task)
                if origin is not None:
                    # Serialize this new-use decision with stop registration. Past commits
                    # recover above and never acquire new Task/budget/start facts.
                    await require_occurrence_allowed(session, origin)
                pool = await session.scalar(
                    select(ModelBudgetPool)
                    .where(ModelBudgetPool.profile_key == PROFILE)
                    .with_for_update()
                )
                if pool is None or pool.tenant_id != subject.tenant_id:
                    raise ResourceNotFound(
                        "Formal Task requires the existing approved funding pool"
                    )
                trusted = await self._source(
                    session, subject.tenant_id, request, locked=True, schedule=schedule
                )
                if trusted != source:
                    raise ResourceConflict("Formal Task sources changed before atomic selection")
                await lock_dependency_manifest(
                    session, context, source.candidate.receipt.snapshot.dependency_manifest
                )
                await self.activations._published(
                    session, source.employee, request.employee_release_id, source.candidate
                )
                event = await session.scalar(
                    select(EmployeeActivationEvent).where(
                        EmployeeActivationEvent.tenant_id == subject.tenant_id,
                        EmployeeActivationEvent.employee_id == request.employee_id,
                        EmployeeActivationEvent.workspace_id == request.workspace_id,
                        EmployeeActivationEvent.revision == request.activation_revision,
                    )
                )
                if event is None or event.action not in {"activate", "rollout", "rollback"}:
                    raise InvalidMutation(
                        "Formal Task requires the original positive activation event"
                    )
                receipt = await self.activations._receipt(
                    session, subject.tenant_id, event.operation_id
                )
                selected = (
                    next(
                        (
                            v.after
                            for v in receipt.transitions
                            if v.after.workspace_id == request.workspace_id
                        ),
                        None,
                    )
                    if receipt
                    else None
                )
                if selected != source.activation:
                    raise InvalidMutation("Formal Task selection has no original atomic receipt")
                account_id = formal_round_identity(
                    subject.tenant_id,
                    request.employee_id,
                    request.workspace_id,
                    request.budget_round_key,
                )
                cap = policy_caps(authority.model_policy)["round"]
                account = await session.get(ModelBudgetAccount, account_id)
                if account is not None and (
                    (account.tenant_id, account.profile_key, account.kind, account.bucket_key)
                    != (subject.tenant_id, PROFILE, "round", f"formal:{account_id}")
                    or not Decimal(0) < account.limit_amount <= cap
                ):
                    raise InvalidMutation("Formal funding group differs from its scope or policy")
                # Finish all current authorization/source I/O before the first business write.
                if await verify_current() != authority:
                    raise ResourceConflict("Formal Task authority changed during selection")
                if (
                    await self._source(
                        session, subject.tenant_id, request, locked=True, schedule=schedule
                    )
                    != source
                ):
                    raise ResourceConflict("Formal Task source changed at the final commit fence")
                if origin is not None and (
                    verify_native is None or await verify_native() != origin
                ):
                    raise ResourceConflict(
                        "Schedule native occurrence changed before atomic Task creation"
                    )
                if origin is not None:
                    await require_occurrence_allowed(session, origin)
                now = await session.scalar(text("SELECT clock_timestamp()"))
                if not isinstance(now, datetime) or now.tzinfo is None:
                    raise InvalidMutation("Formal Task creation requires aware database time")
                if account is None:
                    session.add(
                        ModelBudgetAccount(
                            id=account_id,
                            tenant_id=subject.tenant_id,
                            profile_key=PROFILE,
                            kind="round",
                            bucket_key=f"formal:{account_id}",
                            limit_amount=cap,
                            held_amount=Decimal(0),
                            settled_amount=Decimal(0),
                        )
                    )
                    await session.flush()
                manifest = TaskAgentInputManifest(
                    purpose="formal",
                    employee_id=source.employee.id,
                    execution_principal_id=source.employee.principal_id,
                    goal_input=request.goal_input,
                    sources=request.sources,
                    require_approval=request.require_approval,
                    approver_principal_id=request.approver_principal_id,
                    escalation_principal_id=request.escalation_principal_id,
                )
                snapshot = source.candidate.receipt.snapshot
                publication_id = source.candidate.publication_id
                if publication_id is None:
                    raise InvalidMutation("Formal Task lost its original publication fact")
                binding = FormalTaskBindingDocument(
                    task_id=task_id,
                    scope=AssetScopeContract(
                        tenant_id=subject.tenant_id,
                        organization_id=source.employee.organization_id,
                        workspace_id=request.workspace_id,
                    ),
                    employee_id=source.employee.id,
                    employee_version=source.employee.version,
                    execution_principal_id=source.employee.principal_id,
                    owner_principal_id=source.employee.owner_principal_id,
                    requested_by=subject.principal_id,
                    request_checksum=digest,
                    request=request,
                    idempotency_key_checksum=hashlib.sha256(key.encode()).hexdigest(),
                    input_manifest=manifest,
                    input_digest=payload_checksum(manifest.model_dump(mode="json")),
                    release_version=snapshot.release_version,
                    dependency_checksum=snapshot.dependency_checksum,
                    publication_id=publication_id,
                    activation_event_id=event.id,
                    activation_operation_id=event.operation_id,
                    round_account_id=account_id,
                    created_at=now,
                )
                task = Task(
                    id=task_id,
                    tenant_id=subject.tenant_id,
                    business_key=request.business_key,
                    organization_id=source.employee.organization_id,
                    workspace_id=request.workspace_id,
                    requester_principal_id=subject.principal_id,
                    owner_principal_id=source.employee.owner_principal_id,
                    employee_release_id=request.employee_release_id,
                    goal=request.goal,
                    risk_level=request.risk_level,
                    input_manifest=manifest.model_dump(mode="json"),
                    input_digest=binding.input_digest,
                    created_at=now,
                )
                session.add(task)
                await session.flush()
                origin_checksum = None
                if origin is not None and schedule is not None:
                    origin_payload = origin.model_dump(mode="json")
                    origin_checksum = payload_checksum(origin_payload)
                    session.add(
                        ScheduleOccurrence(
                            id=uuid5(FORMAL_TASK_NAMESPACE, f"{task_id}:schedule-occurrence"),
                            tenant_id=subject.tenant_id,
                            schedule_id=origin.schedule_id,
                            occurrence_key=origin.occurrence_key,
                            scheduled_at=origin.scheduled_at,
                            trigger_kind=origin.trigger_kind,
                            task_id=task_id,
                            workflow_id=origin.workflow_id,
                            run_id=origin.run_id,
                            result="task_created",
                            created_at=now,
                        )
                    )
                    await session.flush()
                    session.add(
                        FormalScheduleOccurrenceSource(
                            tenant_id=subject.tenant_id,
                            task_id=task_id,
                            schedule_id=origin.schedule_id,
                            revision=origin.revision,
                            occurrence_key=origin.occurrence_key,
                            origin=origin_payload,
                            checksum=origin_checksum,
                            revision_checksum=payload_checksum(schedule.model_dump(mode="json")),
                            created_at=now,
                        )
                    )
                document = binding.model_dump(mode="json")
                bound_checksum = payload_checksum(document)
                session.add(
                    FormalTaskBinding(
                        tenant_id=subject.tenant_id,
                        task_id=task_id,
                        employee_id=source.employee.id,
                        workspace_id=request.workspace_id,
                        release_id=request.employee_release_id,
                        activation_revision=request.activation_revision,
                        round_account_id=account_id,
                        request_checksum=digest,
                        document=document,
                        checksum=bound_checksum,
                        created_at=now,
                    )
                )
                session.add(
                    ModelBudgetTaskBinding(
                        tenant_id=subject.tenant_id,
                        task_id=task_id,
                        profile_key=PROFILE,
                        round_account_id=account_id,
                        created_by=subject.principal_id,
                        created_at=now,
                    )
                )
                for ref, role in (
                    (request.goal_input, "primary"),
                    *((s, "source") for s in request.sources),
                ):
                    session.add(
                        TaskInputArtifact(
                            tenant_id=subject.tenant_id,
                            task_id=task_id,
                            artifact_id=ref.artifact_id,
                            artifact_version=ref.artifact_version,
                            input_role=role,
                        )
                    )
                command_id = uuid5(FORMAL_TASK_NAMESPACE, f"{task_id}:start")
                payload: dict[str, object] = {
                    "schema_version": 1,
                    "command_id": str(command_id),
                    "tenant_id": str(subject.tenant_id),
                    "task_id": str(task_id),
                    "workflow_id": task_workflow_id(subject.tenant_id, task_id),
                    "workflow_type": snapshot.workflow.type,
                    "workflow_build_id": snapshot.workflow.build_id,
                    "workflow_contract_version": snapshot.workflow.contract_version,
                    "task_queue": "gridcrew.execution.workflow.v1",
                    "actor_id": str(subject.principal_id),
                    "organization_id": str(task.organization_id),
                    "workspace_id": str(task.workspace_id),
                    "release_id": str(task.employee_release_id),
                    "release_checksum": request.release_checksum,
                    "input_digest": task.input_digest,
                    "correlation_id": context.correlation_id,
                    "trace_id": context.trace_id,
                }
                if context.trace_parent is not None:
                    payload["trace_parent"] = context.trace_parent
                session.add(
                    TemporalDispatchRecord(
                        id=uuid5(FORMAL_TASK_NAMESPACE, f"{task_id}:dispatch"),
                        tenant_id=subject.tenant_id,
                        kind="start",
                        target_id=task_id,
                        command_id=command_id,
                        payload=payload,
                        payload_hash=_digest(payload),
                        actor_id=subject.principal_id,
                        expires_at=now + timedelta(hours=1),
                        status="pending",
                        attempt_count=0,
                        available_at=now,
                    )
                )
                await session.flush()
                record = await _task_record(session, task)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="task",
                    object_id=task_id,
                    object_version=record.version,
                    result={
                        **_task_payload(record),
                        "formal_binding_checksum": bound_checksum,
                        **(
                            {"formal_schedule_origin_checksum": origin_checksum}
                            if origin_checksum is not None
                            else {}
                        ),
                    },
                    before=None,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                )
                await session.flush()
                await read_formal_task_binding(session, task)
                return record
        except IntegrityError as error:
            raise ResourceConflict("Formal Task conflicts with persisted source facts") from error
