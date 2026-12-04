"""PostgreSQL Task facts and reliable Temporal start dispatch persistence."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_application import (
    ActorContext,
    InvalidCursor,
    InvalidMutation,
    MutationMetadata,
    Page,
    ResourceConflict,
    ResourceNotFound,
    TaskCreationSource,
    TaskDeliverableRecord,
    TaskInputRecord,
    TaskProjectionRecord,
    TaskRecord,
    TaskTimelineRecord,
    WorkerBuildObservation,
    WorkflowExecutionRecord,
    WorkflowExecutionRunRecord,
    task_workflow_id,
)
from gridcrew_application.execution import (
    BUILTIN_TASK_INPUT_SCHEMA,
    BUILTIN_TASK_OUTPUT_SCHEMA,
)
from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    CompensationReceipt,
    DigitalEmployee,
    EmployeeRelease,
    Evidence,
    ExecutionProjection,
    ExecutionTimelineEvent,
    Position,
    Task,
    TaskDeliverable,
    TaskInputArtifact,
    TemporalDispatchRecord,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
    WorkflowWorkerBuildObservation,
    Workspace,
)

_START_COMMAND_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m2/task-start-command/v1")


class SqlTaskStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlTaskStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def resolve_creation_source(
        self,
        *,
        tenant_id: UUID,
        workspace_id: UUID,
        employee_release_id: UUID,
        artifact_id: UUID,
        artifact_version: int,
    ) -> TaskCreationSource | None:
        async with self._session_factory() as session:
            return await _resolve_creation_source(
                session,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                employee_release_id=employee_release_id,
                artifact_id=artifact_id,
                artifact_version=artifact_version,
            )

    async def list_tasks(self, tenant_id: UUID) -> tuple[TaskRecord, ...]:
        async with self._session_factory() as session:
            tasks = (
                await session.scalars(
                    select(Task)
                    .where(Task.tenant_id == tenant_id)
                    .order_by(Task.business_key, Task.id)
                )
            ).all()
            return tuple([await _task_record(session, task) for task in tasks])

    async def get_task(self, tenant_id: UUID, task_id: UUID) -> TaskRecord | None:
        async with self._session_factory() as session:
            task = await session.scalar(
                select(Task).where(Task.tenant_id == tenant_id, Task.id == task_id)
            )
            return await _task_record(session, task) if task is not None else None

    async def list_timeline(
        self, tenant_id: UUID, task_id: UUID, *, limit: int, cursor: str | None
    ) -> Page[TaskTimelineRecord]:
        if not 1 <= limit <= 100:
            raise InvalidCursor("limit must be between 1 and 100")
        after = 0
        if cursor is not None:
            try:
                if len(cursor) > 64:
                    raise ValueError("cursor is too long")
                raw = base64.b64decode(
                    cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
                )
                if len(raw) != 24 or UUID(bytes=raw[:16]) != task_id:
                    raise ValueError("cursor belongs to another task")
                after = int.from_bytes(raw[16:], "big")
                if not 1 <= after <= 2_147_483_647:
                    raise ValueError("invalid timeline sequence")
            except (ValueError, TypeError) as error:
                raise InvalidCursor("timeline cursor is invalid") from error
        async with self._session_factory() as session:
            filters = (
                ExecutionTimelineEvent.tenant_id == tenant_id,
                ExecutionTimelineEvent.task_id == task_id,
            )
            if (
                after
                and await session.scalar(
                    select(ExecutionTimelineEvent.id).where(
                        *filters, ExecutionTimelineEvent.chain_sequence == after
                    )
                )
                is None
            ):
                raise InvalidCursor("timeline cursor is not from this task")
            total = await session.scalar(
                select(func.count()).select_from(ExecutionTimelineEvent).where(*filters)
            )
            rows = list(
                (
                    await session.scalars(
                        select(ExecutionTimelineEvent)
                        .where(*filters, ExecutionTimelineEvent.chain_sequence > after)
                        .order_by(ExecutionTimelineEvent.chain_sequence)
                        .limit(limit + 1)
                    )
                ).all()
            )
            page = rows[:limit]
            next_cursor = (
                base64.urlsafe_b64encode(task_id.bytes + page[-1].chain_sequence.to_bytes(8, "big"))
                .rstrip(b"=")
                .decode()
                if len(rows) > limit
                else None
            )
            # Explicit public metadata only: never return arbitrary summary or History payload.
            return Page(
                items=tuple(
                    TaskTimelineRecord(
                        id=row.id,
                        task_id=row.task_id,
                        chain_sequence=row.chain_sequence,
                        run_id=row.run_id,
                        run_generation=row.run_generation,
                        run_sequence=row.run_sequence,
                        event_type=row.event_type,
                        source=row.source,
                        occurred_at=row.occurred_at,
                        observed_at=row.observed_at,
                    )
                    for row in page
                ),
                total=total or 0,
                next_cursor=next_cursor,
            )

    async def get_task_by_business_key(
        self, tenant_id: UUID, business_key: str
    ) -> TaskRecord | None:
        async with self._session_factory() as session:
            task = await session.scalar(
                select(Task).where(
                    Task.tenant_id == tenant_id,
                    Task.business_key == business_key,
                )
            )
            return await _task_record(session, task) if task is not None else None

    async def get_execution(self, tenant_id: UUID, task_id: UUID) -> WorkflowExecutionRecord | None:
        async with self._session_factory() as session:
            chain = await session.scalar(
                select(WorkflowExecutionChain).where(
                    WorkflowExecutionChain.tenant_id == tenant_id,
                    WorkflowExecutionChain.task_id == task_id,
                )
            )
            if chain is None:
                return None
            runs = (
                await session.scalars(
                    select(WorkflowExecutionRun)
                    .where(
                        WorkflowExecutionRun.tenant_id == tenant_id,
                        WorkflowExecutionRun.task_id == task_id,
                    )
                    .order_by(WorkflowExecutionRun.run_generation)
                )
            ).all()
            observations = (
                await session.scalars(
                    select(WorkflowWorkerBuildObservation)
                    .where(
                        WorkflowWorkerBuildObservation.tenant_id == tenant_id,
                        WorkflowWorkerBuildObservation.task_id == task_id,
                    )
                    .order_by(WorkflowWorkerBuildObservation.event_id)
                )
            ).all()
            workflow_build_id = await session.scalar(
                select(EmployeeRelease.workflow_build_id)
                .join(
                    Task,
                    (Task.tenant_id == EmployeeRelease.tenant_id)
                    & (Task.employee_release_id == EmployeeRelease.id),
                )
                .where(Task.tenant_id == tenant_id, Task.id == task_id)
            )
            return WorkflowExecutionRecord(
                task_id=chain.task_id,
                namespace=chain.namespace,
                workflow_id=chain.workflow_id,
                workflow_type=chain.workflow_type,
                task_queue=chain.task_queue,
                first_run_id=chain.first_run_id,
                current_run_id=chain.current_run_id,
                current_generation=chain.current_generation,
                worker_build_id=chain.worker_build_id,
                workflow_build_id=workflow_build_id,
                runs=tuple(
                    WorkflowExecutionRunRecord(
                        run_generation=run.run_generation,
                        run_id=run.run_id,
                        parent_run_id=run.parent_run_id,
                        worker_build_id=run.worker_build_id,
                        started_at=run.started_at,
                        closed_at=run.closed_at,
                        close_status=run.close_status,
                        worker_build_observations=tuple(
                            WorkerBuildObservation(row.event_id, row.build_id, row.observed_at)
                            for row in observations
                            if row.run_id == run.run_id
                        ),
                    )
                    for run in runs
                ),
            )

    async def create_task(
        self,
        *,
        context: ActorContext,
        source: TaskCreationSource,
        business_key: str,
        goal: str,
        risk_level: str,
        input_manifest: dict[str, object],
        input_digest: str,
        metadata: MutationMetadata,
    ) -> TaskRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "task")
                if replay is not None:
                    task = await session.scalar(
                        select(Task).where(
                            Task.tenant_id == context.tenant_id,
                            Task.id == UUID(str(replay["id"])),
                        )
                    )
                    if task is None:
                        raise ResourceConflict("idempotent task result is missing")
                    return await _task_record(session, task)
                trusted = await _resolve_creation_source(
                    session,
                    tenant_id=context.tenant_id,
                    workspace_id=source.workspace_id,
                    employee_release_id=source.release_id,
                    artifact_id=source.artifact_id,
                    artifact_version=source.artifact_version,
                    for_update=True,
                )
                if trusted is None or trusted != source:
                    raise ResourceConflict("task source changed before commit")
                now = datetime.now(UTC)
                task_id = uuid4()
                workflow_id = task_workflow_id(context.tenant_id, task_id)
                command_id = uuid5(
                    _START_COMMAND_NAMESPACE,
                    f"{context.tenant_id}:{metadata.idempotency_key}",
                )
                dispatch_id = uuid4()
                payload: dict[str, object] = {
                    "schema_version": 1,
                    "command_id": str(command_id),
                    "tenant_id": str(context.tenant_id),
                    "task_id": str(task_id),
                    "workflow_id": workflow_id,
                    "workflow_type": source.workflow_type,
                    "workflow_build_id": source.workflow_build_id,
                    "workflow_contract_version": source.workflow_contract_version,
                    "task_queue": "gridcrew.execution.workflow.v1",
                    "actor_id": str(context.principal_id),
                    "organization_id": str(source.organization_id),
                    "workspace_id": str(source.workspace_id),
                    "release_id": str(source.release_id),
                    "release_checksum": source.release_checksum,
                    "input_digest": input_digest,
                    "correlation_id": context.correlation_id,
                    "trace_id": context.trace_id,
                }
                if context.trace_parent is not None:
                    payload["trace_parent"] = context.trace_parent
                task = Task(
                    id=task_id,
                    tenant_id=context.tenant_id,
                    business_key=business_key,
                    organization_id=source.organization_id,
                    workspace_id=source.workspace_id,
                    requester_principal_id=context.principal_id,
                    owner_principal_id=source.owner_principal_id,
                    employee_release_id=source.release_id,
                    goal=goal,
                    risk_level=risk_level,
                    input_manifest=input_manifest,
                    input_digest=input_digest,
                )
                session.add_all(
                    [
                        task,
                        TaskInputArtifact(
                            tenant_id=context.tenant_id,
                            task_id=task_id,
                            artifact_id=source.artifact_id,
                            artifact_version=source.artifact_version,
                            input_role="primary",
                        ),
                        TemporalDispatchRecord(
                            id=dispatch_id,
                            tenant_id=context.tenant_id,
                            kind="start",
                            target_id=task_id,
                            command_id=command_id,
                            payload=payload,
                            payload_hash=_digest(payload),
                            actor_id=context.principal_id,
                            expires_at=now + timedelta(hours=1),
                            status="pending",
                            attempt_count=0,
                            available_at=now,
                        ),
                    ]
                )
                await session.flush()
                record = await _task_record(session, task)
                result = _task_payload(record)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="task",
                    object_id=task.id,
                    object_version=task.version,
                    result=result,
                    before=None,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                )
                return record
        except IntegrityError as error:
            raise ResourceConflict("task conflicts with persisted facts") from error


async def _resolve_creation_source(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    employee_release_id: UUID,
    artifact_id: UUID,
    artifact_version: int,
    for_update: bool = False,
) -> TaskCreationSource | None:
    statement = (
        select(
            EmployeeRelease,
            DigitalEmployee,
            Position,
            Workspace,
            Artifact,
            ArtifactVersion,
        )
        .join(
            DigitalEmployee,
            (DigitalEmployee.tenant_id == EmployeeRelease.tenant_id)
            & (DigitalEmployee.id == EmployeeRelease.digital_employee_id),
        )
        .join(
            Position,
            (Position.tenant_id == DigitalEmployee.tenant_id)
            & (Position.id == DigitalEmployee.position_id),
        )
        .join(
            Workspace,
            (Workspace.tenant_id == EmployeeRelease.tenant_id) & (Workspace.id == workspace_id),
        )
        .join(
            Artifact,
            (Artifact.tenant_id == EmployeeRelease.tenant_id)
            & (Artifact.id == artifact_id)
            & (Artifact.workspace_id == Workspace.id),
        )
        .join(
            ArtifactVersion,
            (ArtifactVersion.tenant_id == Artifact.tenant_id)
            & (ArtifactVersion.artifact_id == Artifact.id)
            & (ArtifactVersion.version == artifact_version),
        )
        .where(
            EmployeeRelease.tenant_id == tenant_id,
            EmployeeRelease.id == employee_release_id,
            EmployeeRelease.status == "executable",
            DigitalEmployee.status == "active",
            Position.status == "active",
            Position.organization_id == Workspace.organization_id,
            Workspace.status == "active",
            Artifact.status == "active",
            ArtifactVersion.storage_status == "available",
            ArtifactVersion.scan_status.in_(("not_scanned", "clean")),
        )
    )
    if for_update:
        statement = statement.with_for_update()
    row = (await session.execute(statement)).one_or_none()
    if row is None:
        return None
    release, employee, position, workspace, artifact, version = row
    if release.source_kind != "acceptance_import":
        raise InvalidMutation("assembly releases cannot use the legacy acceptance task path")
    if _snapshot_checksum(release.snapshot) != release.checksum:
        raise InvalidMutation("employee release snapshot checksum is invalid")
    if (
        release.input_schema != BUILTIN_TASK_INPUT_SCHEMA
        or release.output_schema != BUILTIN_TASK_OUTPUT_SCHEMA
        or release.snapshot.get("input_schema") != BUILTIN_TASK_INPUT_SCHEMA
        or release.snapshot.get("output_schema") != BUILTIN_TASK_OUTPUT_SCHEMA
    ):
        raise InvalidMutation("employee release verifier schema is incompatible")
    workflow = release.snapshot.get("workflow")
    if not isinstance(workflow, dict) or (
        workflow.get("type") != release.workflow_type
        or workflow.get("build_id") != release.workflow_build_id
        or workflow.get("contract_version") != release.workflow_contract_version
    ):
        raise InvalidMutation("employee release snapshot does not match executable fields")
    return TaskCreationSource(
        release_id=release.id,
        employee_id=employee.id,
        organization_id=position.organization_id,
        workspace_id=workspace.id,
        owner_principal_id=employee.owner_principal_id,
        release_checksum=release.checksum,
        release_status=release.status,
        release_source_kind=release.source_kind,
        workflow_type=release.workflow_type,
        workflow_build_id=release.workflow_build_id,
        workflow_contract_version=release.workflow_contract_version,
        artifact_id=artifact.id,
        artifact_version=version.version,
        artifact_checksum=version.checksum,
        artifact_size_bytes=version.size_bytes,
        artifact_media_type=version.media_type,
    )


def _task_deliverable_link_matches(task: Task) -> ColumnElement[bool]:
    """Keep legacy verification links and bind Agent metadata to its actual delivery receipt."""
    receipt = ActivityOperation.external_receipt
    proof = Evidence.verification_details
    agent_operation = (
        select(ActivityOperation.operation_id)
        .where(
            ActivityOperation.tenant_id == task.tenant_id,
            ActivityOperation.task_id == task.id,
            ActivityOperation.operation_type == "agent_delivery",
            ActivityOperation.target_type == "task",
            ActivityOperation.target_id == task.id,
            ActivityOperation.state.in_(("applied", "compensated")),
            receipt["task_id"].as_string() == str(task.id),
            receipt["evidence_id"].as_string() == cast(ArtifactEvidenceLink.evidence_id, String),
            receipt["output_artifact_id"].as_string() == cast(TaskDeliverable.artifact_id, String),
            receipt["output_artifact_version"].as_integer() == TaskDeliverable.artifact_version,
            receipt["output_checksum"].as_string() == ArtifactVersion.checksum,
        )
        .correlate(TaskDeliverable, ArtifactVersion, ArtifactEvidenceLink)
        .exists()
    )
    agent_evidence = (
        select(Evidence.id)
        .where(
            Evidence.tenant_id == task.tenant_id,
            Evidence.id == ArtifactEvidenceLink.evidence_id,
            Evidence.organization_id == task.organization_id,
            Evidence.workspace_id == task.workspace_id,
            Evidence.source_kind == "task_agent_delivery_v1",
            Evidence.source == "gridcrew.task.agent.delivery.v1",
            Evidence.verification_status == "verified",
            proof["profile"].as_string() == "gridcrew.task.agent.delivery.v1",
            proof["task_id"].as_string() == str(task.id),
            proof["output"]["artifact_id"].as_string() == cast(TaskDeliverable.artifact_id, String),
            proof["output"]["artifact_version"].as_integer() == TaskDeliverable.artifact_version,
            proof["output"]["checksum"].as_string() == ArtifactVersion.checksum,
        )
        .correlate(TaskDeliverable, ArtifactVersion, ArtifactEvidenceLink)
        .exists()
    )
    return or_(
        and_(
            TaskDeliverable.relation_type == "verification_result",
            ArtifactEvidenceLink.relation_type == "verification_result",
        ),
        and_(
            TaskDeliverable.relation_type == "agent_result",
            ArtifactEvidenceLink.relation_type == "supports",
            agent_operation,
            agent_evidence,
        ),
    )


async def _task_record(session: AsyncSession, task: Task) -> TaskRecord:
    dispatch = await session.scalar(
        select(TemporalDispatchRecord).where(
            TemporalDispatchRecord.tenant_id == task.tenant_id,
            TemporalDispatchRecord.kind.in_(("start", "calibration")),
            TemporalDispatchRecord.target_id == task.id,
        )
    )
    if dispatch is None:
        raise ResourceNotFound("task start dispatch is missing")
    inputs = (
        await session.scalars(
            select(TaskInputArtifact)
            .where(
                TaskInputArtifact.tenant_id == task.tenant_id,
                TaskInputArtifact.task_id == task.id,
            )
            .order_by(TaskInputArtifact.input_role, TaskInputArtifact.artifact_id)
        )
    ).all()
    deliverable_rows = (
        await session.execute(
            select(TaskDeliverable, ArtifactVersion, ArtifactEvidenceLink)
            .join(
                ArtifactVersion,
                (ArtifactVersion.tenant_id == TaskDeliverable.tenant_id)
                & (ArtifactVersion.artifact_id == TaskDeliverable.artifact_id)
                & (ArtifactVersion.version == TaskDeliverable.artifact_version),
            )
            .join(
                ArtifactEvidenceLink,
                (ArtifactEvidenceLink.tenant_id == TaskDeliverable.tenant_id)
                & (ArtifactEvidenceLink.artifact_id == TaskDeliverable.artifact_id)
                & (ArtifactEvidenceLink.artifact_version == TaskDeliverable.artifact_version)
                & (ArtifactEvidenceLink.status == "active")
                & _task_deliverable_link_matches(task),
            )
            .where(
                TaskDeliverable.tenant_id == task.tenant_id,
                TaskDeliverable.task_id == task.id,
            )
            .order_by(TaskDeliverable.created_at, TaskDeliverable.artifact_id)
        )
    ).all()
    abandoned = (
        await session.execute(
            select(CompensationReceipt, ActivityOperation)
            .join(
                ActivityOperation,
                (ActivityOperation.tenant_id == CompensationReceipt.tenant_id)
                & (ActivityOperation.operation_id == CompensationReceipt.original_operation_id),
            )
            .where(
                CompensationReceipt.tenant_id == task.tenant_id,
                CompensationReceipt.task_id == task.id,
                or_(
                    and_(
                        CompensationReceipt.action == "abandon_verification_delivery",
                        ActivityOperation.operation_type == "inspect_artifact",
                    ),
                    and_(
                        CompensationReceipt.action == "abandon_agent_delivery",
                        ActivityOperation.operation_type == "agent_delivery",
                    ),
                ),
                CompensationReceipt.result == "completed",
                ActivityOperation.task_id == task.id,
                ActivityOperation.state == "compensated",
            )
        )
    ).all()
    compensation_by_artifact = {
        str(operation.external_receipt["output_artifact_id"]): receipt.compensation_operation_id
        for receipt, operation in abandoned
        if operation.external_receipt is not None
    }
    projection = await session.scalar(
        select(ExecutionProjection).where(
            ExecutionProjection.tenant_id == task.tenant_id,
            ExecutionProjection.task_id == task.id,
        )
    )
    return TaskRecord(
        id=task.id,
        tenant_id=task.tenant_id,
        business_key=task.business_key,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        requester_principal_id=task.requester_principal_id,
        owner_principal_id=task.owner_principal_id,
        employee_release_id=task.employee_release_id,
        goal=task.goal,
        risk_level=task.risk_level,
        input_manifest=task.input_manifest,
        input_digest=task.input_digest,
        version=task.version,
        created_at=task.created_at,
        dispatch_id=dispatch.id,
        dispatch_status=dispatch.status,
        inputs=tuple(
            TaskInputRecord(
                artifact_id=item.artifact_id,
                artifact_version=item.artifact_version,
                input_role=item.input_role,
            )
            for item in inputs
        ),
        deliverables=tuple(
            TaskDeliverableRecord(
                artifact_id=deliverable.artifact_id,
                artifact_version=deliverable.artifact_version,
                relation_type=deliverable.relation_type,
                checksum=version.checksum,
                evidence_id=link.evidence_id,
                delivery_status="abandoned"
                if str(deliverable.artifact_id) in compensation_by_artifact
                else "delivered",
                compensation_operation_id=compensation_by_artifact.get(
                    str(deliverable.artifact_id)
                ),
            )
            for deliverable, version, link in deliverable_rows
        ),
        execution=(
            TaskProjectionRecord(
                state=projection.state,
                detail_code=projection.detail_code,
                namespace=projection.namespace,
                workflow_id=projection.workflow_id,
                run_id=projection.run_id,
                run_generation=projection.run_generation,
                run_sequence=projection.run_sequence,
                chain_sequence=projection.chain_sequence,
                progress=projection.progress,
                source=projection.source,
                observed_at=projection.observed_at,
                synchronized_at=projection.synchronized_at,
                sync_status=projection.sync_status,
            )
            if projection is not None
            else None
        ),
    )


def _task_payload(record: TaskRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "business_key": record.business_key,
        "organization_id": str(record.organization_id),
        "workspace_id": str(record.workspace_id),
        "requester_principal_id": str(record.requester_principal_id),
        "owner_principal_id": str(record.owner_principal_id),
        "employee_release_id": str(record.employee_release_id),
        "goal": record.goal,
        "risk_level": record.risk_level,
        "input_manifest": record.input_manifest,
        "input_digest": record.input_digest,
        "version": record.version,
        "created_at": record.created_at.isoformat(),
        "dispatch_id": str(record.dispatch_id),
        "dispatch_status": record.dispatch_status,
    }


def _snapshot_checksum(snapshot: dict[str, object]) -> str:
    return _digest(snapshot)


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
