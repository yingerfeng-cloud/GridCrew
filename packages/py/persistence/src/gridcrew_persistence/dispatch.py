"""Leased Temporal start transport and trusted execution close facts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from gridcrew_application import (
    InvalidMutation,
    OpenWorkflowExecution,
    ResourceConflict,
    StartDispatch,
    WorkflowCloseReceipt,
    WorkflowStartReceipt,
)
from gridcrew_domain import ActorType
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.models import (
    Approval,
    ApprovalRound,
    AuditEvent,
    EmployeeRelease,
    ExecutionProjection,
    ExecutionTimelineEvent,
    InputRequest,
    OutboxEvent,
    Principal,
    Task,
    TaskInputArtifact,
    TemporalDispatchRecord,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.tasks import _resolve_creation_source


class SqlTemporalDispatchStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlTemporalDispatchStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def claim_starts(
        self,
        *,
        worker_id: str,
        now: datetime,
        lease_duration: timedelta,
        batch_size: int,
    ) -> tuple[StartDispatch, ...]:
        async with self._session_factory() as session, session.begin():
            records = (
                await session.scalars(
                    select(TemporalDispatchRecord)
                    .where(
                        TemporalDispatchRecord.kind == "start",
                        or_(
                            and_(
                                TemporalDispatchRecord.status.in_(("pending", "outcome_unknown")),
                                TemporalDispatchRecord.available_at <= now,
                            ),
                            and_(
                                TemporalDispatchRecord.status == "leased",
                                TemporalDispatchRecord.lease_expires_at <= now,
                            ),
                        ),
                    )
                    .order_by(
                        TemporalDispatchRecord.available_at,
                        TemporalDispatchRecord.created_at,
                        TemporalDispatchRecord.id,
                    )
                    .limit(batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            claimed: list[StartDispatch] = []
            for record in records:
                task = await session.scalar(
                    select(Task).where(
                        Task.tenant_id == record.tenant_id,
                        Task.id == record.target_id,
                    )
                )
                release = (
                    await session.scalar(
                        select(EmployeeRelease).where(
                            EmployeeRelease.tenant_id == record.tenant_id,
                            EmployeeRelease.id == task.employee_release_id,
                        )
                    )
                    if task is not None
                    else None
                )
                principal = await session.scalar(
                    select(Principal).where(
                        Principal.id == record.actor_id,
                        Principal.status == "active",
                    )
                )
                input_artifact = (
                    await session.scalar(
                        select(TaskInputArtifact).where(
                            TaskInputArtifact.tenant_id == record.tenant_id,
                            TaskInputArtifact.task_id == task.id,
                            TaskInputArtifact.input_role == "primary",
                        )
                    )
                    if task is not None
                    else None
                )
                try:
                    source = (
                        await _resolve_creation_source(
                            session,
                            tenant_id=record.tenant_id,
                            workspace_id=task.workspace_id,
                            employee_release_id=task.employee_release_id,
                            artifact_id=input_artifact.artifact_id,
                            artifact_version=input_artifact.artifact_version,
                        )
                        if task is not None and input_artifact is not None
                        else None
                    )
                except InvalidMutation:
                    source = None
                if task is None or release is None or principal is None or source is None:
                    record.status = "rejected"
                    record.last_error_code = "dispatch_reference_invalid"
                    await _audit_dispatch_rejection(
                        session, record, "dispatch_reference_invalid", now
                    )
                    continue
                record.status = "leased"
                record.attempt_count += 1
                record.lease_owner = worker_id
                record.lease_expires_at = now + lease_duration
                claimed.append(
                    StartDispatch(
                        id=record.id,
                        tenant_id=record.tenant_id,
                        task_id=record.target_id,
                        command_id=record.command_id,
                        actor_id=record.actor_id,
                        actor_type=ActorType(principal.actor_type),
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        owner_principal_id=task.owner_principal_id,
                        release_status=release.status,
                        release_source_kind=release.source_kind,
                        release_checksum=release.checksum,
                        payload=record.payload,
                        payload_hash=record.payload_hash,
                        attempt_count=record.attempt_count,
                        expires_at=record.expires_at,
                    )
                )
            await session.flush()
            return tuple(claimed)

    async def acknowledge_start(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        receipt: WorkflowStartReceipt,
        now: datetime,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            dispatch = await session.scalar(
                select(TemporalDispatchRecord)
                .where(
                    TemporalDispatchRecord.id == dispatch_id,
                    TemporalDispatchRecord.status == "leased",
                    TemporalDispatchRecord.lease_owner == worker_id,
                )
                .with_for_update()
            )
            if dispatch is None:
                return
            expected = dispatch.payload
            if (
                receipt.workflow_id != expected.get("workflow_id")
                or receipt.workflow_type != expected.get("workflow_type")
                or receipt.task_queue != expected.get("task_queue")
                or receipt.worker_build_id != expected.get("workflow_build_id")
            ):
                dispatch.status = "quarantined"
                dispatch.last_error_code = "temporal_execution_identity_mismatch"
                dispatch.lease_owner = None
                dispatch.lease_expires_at = None
                return
            chain = await session.scalar(
                select(WorkflowExecutionChain)
                .where(
                    WorkflowExecutionChain.tenant_id == dispatch.tenant_id,
                    WorkflowExecutionChain.task_id == dispatch.target_id,
                )
                .with_for_update()
            )
            if chain is None:
                chain = WorkflowExecutionChain(
                    tenant_id=dispatch.tenant_id,
                    task_id=dispatch.target_id,
                    namespace=receipt.namespace,
                    workflow_id=receipt.workflow_id,
                    workflow_type=receipt.workflow_type,
                    task_queue=receipt.task_queue,
                    first_run_id=receipt.run_id,
                    current_run_id=receipt.run_id,
                    current_generation=1,
                    worker_build_id=receipt.worker_build_id,
                )
                session.add(chain)
                session.add(
                    WorkflowExecutionRun(
                        tenant_id=dispatch.tenant_id,
                        task_id=dispatch.target_id,
                        run_generation=1,
                        run_id=receipt.run_id,
                        parent_run_id=None,
                        worker_build_id=receipt.worker_build_id,
                        started_at=receipt.started_at,
                    )
                )
            elif (
                chain.workflow_id != receipt.workflow_id
                or chain.first_run_id != receipt.run_id
                or chain.current_run_id != receipt.run_id
            ):
                dispatch.status = "quarantined"
                dispatch.last_error_code = "persisted_execution_identity_mismatch"
                dispatch.lease_owner = None
                dispatch.lease_expires_at = None
                return
            dispatch.status = "acknowledged"
            dispatch.temporal_request_id = str(dispatch.command_id)
            dispatch.acknowledged_run_id = receipt.run_id
            dispatch.last_error_code = None
            dispatch.lease_owner = None
            dispatch.lease_expires_at = None
            await _append_execution_event(
                session,
                tenant_id=dispatch.tenant_id,
                task_id=dispatch.target_id,
                namespace=receipt.namespace,
                workflow_id=receipt.workflow_id,
                run_id=receipt.run_id,
                state="started",
                progress=5,
                source="temporal_dispatch",
                source_event_id=f"temporal:start:{receipt.run_id}",
                observed_at=receipt.started_at,
                actor_id=dispatch.actor_id,
                correlation_id=str(dispatch.payload["correlation_id"]),
                trace_id=str(dispatch.payload["trace_id"]),
                detail_code=None,
            )
            await session.flush()

    async def mark_start_failed(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        error_code: str,
        now: datetime,
        outcome_unknown: bool,
    ) -> str:
        async with self._session_factory() as session, session.begin():
            dispatch = await session.scalar(
                select(TemporalDispatchRecord)
                .where(
                    TemporalDispatchRecord.id == dispatch_id,
                    TemporalDispatchRecord.status == "leased",
                    TemporalDispatchRecord.lease_owner == worker_id,
                )
                .with_for_update()
            )
            if dispatch is None:
                return "lease_lost"
            dispatch.last_error_code = error_code
            dispatch.lease_owner = None
            dispatch.lease_expires_at = None
            if error_code in {
                "dispatch_expired",
                "employee_release_not_executable",
                "acceptance_release_production_forbidden",
                "dispatch_payload_invalid",
                "employee_release_changed",
                "authorization_revoked",
            }:
                dispatch.status = "rejected"
                await _audit_dispatch_rejection(session, dispatch, error_code, now)
            elif outcome_unknown:
                dispatch.status = "outcome_unknown"
                dispatch.available_at = now + timedelta(seconds=1)
            elif dispatch.attempt_count >= 5:
                dispatch.status = "quarantined"
            else:
                dispatch.status = "pending"
                dispatch.available_at = now + timedelta(
                    seconds=min(2 ** max(dispatch.attempt_count - 1, 0), 30)
                )
            await session.flush()
            return dispatch.status

    async def open_executions(self, *, limit: int) -> tuple[OpenWorkflowExecution, ...]:
        async with self._session_factory() as session, session.begin():
            rows = (
                await session.execute(
                    select(WorkflowExecutionChain, WorkflowExecutionRun)
                    .join(
                        WorkflowExecutionRun,
                        (WorkflowExecutionRun.tenant_id == WorkflowExecutionChain.tenant_id)
                        & (WorkflowExecutionRun.task_id == WorkflowExecutionChain.task_id)
                        & (
                            WorkflowExecutionRun.run_generation
                            == WorkflowExecutionChain.current_generation
                        ),
                    )
                    .where(WorkflowExecutionRun.close_status.is_(None))
                    .order_by(
                        WorkflowExecutionRun.last_reconcile_attempt_at.asc().nulls_first(),
                        WorkflowExecutionRun.started_at,
                    )
                    .limit(limit)
                    .with_for_update(of=WorkflowExecutionRun, skip_locked=True)
                )
            ).all()
            now = datetime.now(UTC)
            for _, run in rows:
                run.last_reconcile_attempt_at = now
            return tuple(
                OpenWorkflowExecution(
                    tenant_id=chain.tenant_id,
                    task_id=chain.task_id,
                    namespace=chain.namespace,
                    workflow_id=chain.workflow_id,
                    run_id=run.run_id,
                )
                for chain, run in rows
            )

    async def record_close(
        self,
        execution: OpenWorkflowExecution,
        receipt: WorkflowCloseReceipt,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            chain = await session.scalar(
                select(WorkflowExecutionChain)
                .where(
                    WorkflowExecutionChain.tenant_id == execution.tenant_id,
                    WorkflowExecutionChain.task_id == execution.task_id,
                    WorkflowExecutionChain.namespace == execution.namespace,
                    WorkflowExecutionChain.workflow_id == execution.workflow_id,
                )
                .with_for_update()
            )
            if chain is None:
                raise ResourceConflict("close receipt belongs to another execution chain")
            run = await session.scalar(
                select(WorkflowExecutionRun)
                .where(
                    WorkflowExecutionRun.tenant_id == execution.tenant_id,
                    WorkflowExecutionRun.task_id == execution.task_id,
                    WorkflowExecutionRun.run_id == execution.run_id,
                )
                .with_for_update()
            )
            if run is None:
                raise ResourceConflict("close receipt has no acknowledged Task Run")
            if run.close_status is not None:
                if (
                    run.close_status != receipt.close_status
                    or run.close_event_id != receipt.close_event_id
                    or run.closed_at != receipt.closed_at
                ):
                    raise ResourceConflict("verified Run close receipt changed")
                return
            task = await session.scalar(
                select(Task).where(
                    Task.tenant_id == execution.tenant_id,
                    Task.id == execution.task_id,
                )
            )
            if task is None:
                return
            run.closed_at = receipt.closed_at
            run.close_status = receipt.close_status
            run.close_event_id = receipt.close_event_id
            if receipt.close_status == "cancelled" and chain.current_run_id == execution.run_id:
                # The parent Temporal close is authoritative. These rows are
                # query/command guards, not a second cancellation engine.
                await session.execute(
                    update(ApprovalRound)
                    .where(
                        ApprovalRound.tenant_id == execution.tenant_id,
                        ApprovalRound.approval_id.in_(
                            select(Approval.id).where(
                                Approval.tenant_id == execution.tenant_id,
                                Approval.task_id == execution.task_id,
                            )
                        ),
                        ApprovalRound.status_view == "pending",
                    )
                    .values(status_view="cancelled")
                )
                await session.execute(
                    update(InputRequest)
                    .where(
                        InputRequest.tenant_id == execution.tenant_id,
                        InputRequest.task_id == execution.task_id,
                        InputRequest.close_reason.is_(None),
                    )
                    .values(close_reason="cancelled", closed_at=receipt.closed_at)
                )
            await _append_execution_event(
                session,
                tenant_id=execution.tenant_id,
                task_id=execution.task_id,
                namespace=execution.namespace,
                workflow_id=execution.workflow_id,
                run_id=execution.run_id,
                state=receipt.close_status,
                progress=100 if receipt.close_status == "completed" else 95,
                source="temporal_history",
                source_event_id=(f"temporal:close:{execution.run_id}:{receipt.close_event_id}"),
                observed_at=receipt.closed_at,
                actor_id=task.requester_principal_id,
                correlation_id=f"task-{task.id}",
                trace_id=task.input_digest,
                detail_code=None,
            )
            await session.flush()

    async def mark_history_unavailable(self, execution: OpenWorkflowExecution) -> None:
        async with self._session_factory() as session, session.begin():
            run = await session.scalar(
                select(WorkflowExecutionRun).where(
                    WorkflowExecutionRun.tenant_id == execution.tenant_id,
                    WorkflowExecutionRun.task_id == execution.task_id,
                    WorkflowExecutionRun.run_id == execution.run_id,
                )
            )
            if run is None or run.close_status is not None:
                return
            projection = await session.scalar(
                select(ExecutionProjection)
                .where(
                    ExecutionProjection.tenant_id == execution.tenant_id,
                    ExecutionProjection.task_id == execution.task_id,
                    ExecutionProjection.run_id == execution.run_id,
                )
                .with_for_update()
            )
            if projection is not None:
                projection.sync_status = "unknown"


async def _audit_dispatch_rejection(
    session: AsyncSession,
    dispatch: TemporalDispatchRecord,
    error_code: str,
    now: datetime,
) -> None:
    task = await session.scalar(
        select(Task).where(Task.tenant_id == dispatch.tenant_id, Task.id == dispatch.target_id)
    )
    principal = await session.scalar(select(Principal).where(Principal.id == dispatch.actor_id))
    if principal is None:
        return
    session.add(
        AuditEvent(
            id=uuid4(),
            tenant_id=dispatch.tenant_id,
            organization_id=task.organization_id if task else None,
            workspace_id=task.workspace_id if task else None,
            actor_id=dispatch.actor_id,
            actor_type=principal.actor_type,
            action="task:dispatch",
            object_type="task",
            object_id=dispatch.target_id,
            before_summary={"dispatch_status": "leased"},
            after_summary={"dispatch_status": "rejected", "error_code": error_code},
            reason="server-side Temporal start guard",
            result="denied",
            policy_versions=["m2:temporal-dispatch-guard-v1"],
            schema_version=1,
            correlation_id=str(dispatch.payload.get("correlation_id", dispatch.command_id))[:256],
            trace_id=str(dispatch.payload.get("trace_id", dispatch.command_id))[:64],
            occurred_at=now,
        )
    )


async def _append_execution_event(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    task_id: UUID,
    namespace: str,
    workflow_id: str,
    run_id: str,
    state: str,
    progress: int,
    source: str,
    source_event_id: str,
    observed_at: datetime,
    actor_id: UUID,
    correlation_id: str,
    trace_id: str,
    detail_code: str | None,
    run_sequence: int | None = None,
) -> None:
    chain = await session.scalar(
        select(WorkflowExecutionChain)
        .where(
            WorkflowExecutionChain.tenant_id == tenant_id,
            WorkflowExecutionChain.task_id == task_id,
        )
        .with_for_update()
    )
    if chain is None or chain.namespace != namespace or chain.workflow_id != workflow_id:
        raise ResourceConflict("execution event belongs to another execution chain")
    existing = await session.scalar(
        select(ExecutionTimelineEvent).where(
            ExecutionTimelineEvent.tenant_id == tenant_id,
            ExecutionTimelineEvent.source_event_id == source_event_id,
        )
    )
    if existing is not None:
        if (
            existing.task_id != task_id
            or existing.run_id != run_id
            or existing.event_type != state
            or existing.summary
            != {"state": state, "detail_code": detail_code, "progress": progress}
            or existing.source != source
            or (run_sequence is not None and existing.run_sequence != run_sequence)
        ):
            raise ResourceConflict("execution source event was reused with different contents")
        return
    run = await session.scalar(
        select(WorkflowExecutionRun).where(
            WorkflowExecutionRun.tenant_id == tenant_id,
            WorkflowExecutionRun.task_id == task_id,
            WorkflowExecutionRun.run_id == run_id,
        )
    )
    if (
        chain is None
        or run is None
        or chain.namespace != namespace
        or chain.workflow_id != workflow_id
    ):
        raise ResourceConflict("execution event has no acknowledged Task Run")
    if run_sequence is not None and (type(run_sequence) is not int or run_sequence < 1):
        raise ResourceConflict("execution event sequence is invalid")
    task = await session.scalar(select(Task).where(Task.tenant_id == tenant_id, Task.id == task_id))
    if task is None:
        return
    principal = await session.scalar(select(Principal).where(Principal.id == actor_id))
    if principal is None:
        return
    projection = await session.scalar(
        select(ExecutionProjection)
        .where(
            ExecutionProjection.tenant_id == tenant_id,
            ExecutionProjection.task_id == task_id,
        )
        .with_for_update()
    )
    if (
        chain.current_run_id != run_id
        or chain.current_generation != run.run_generation
        or (run.close_status is not None and source != "temporal_history")
        or (
            projection is not None
            and projection.run_generation == run.run_generation
            and run_sequence is not None
            and run_sequence <= projection.run_sequence
        )
    ):
        await _audit_late_execution_event(
            session,
            task=task,
            principal=principal,
            namespace=namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            run_generation=run.run_generation,
            run_sequence=run_sequence,
            state=state,
            progress=progress,
            source=source,
            source_event_id=source_event_id,
            detail_code=detail_code,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        return
    if run.close_status is not None and run.close_status != state:
        raise ResourceConflict("close projection disagrees with the verified Run close")
    chain_sequence = projection.chain_sequence + 1 if projection else 1
    run_sequence = run_sequence or (
        projection.run_sequence + 1 if projection and projection.run_id == run_id else 1
    )
    now = datetime.now(UTC)
    if projection is None:
        projection = ExecutionProjection(
            tenant_id=tenant_id,
            task_id=task_id,
            state=state,
            detail_code=detail_code,
            namespace=namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            run_generation=run.run_generation,
            run_sequence=run_sequence,
            chain_sequence=chain_sequence,
            progress=progress,
            source=source,
            source_event_id=source_event_id,
            observed_at=observed_at,
            synchronized_at=now,
            sync_status="current",
        )
        session.add(projection)
    else:
        projection.state = state
        projection.detail_code = detail_code
        projection.run_id = run_id
        projection.run_generation = run.run_generation
        projection.run_sequence = run_sequence
        projection.chain_sequence = chain_sequence
        projection.progress = progress
        projection.source = source
        projection.source_event_id = source_event_id
        projection.observed_at = observed_at
        projection.synchronized_at = now
        projection.sync_status = "current"
    session.add(
        ExecutionTimelineEvent(
            id=uuid4(),
            tenant_id=tenant_id,
            task_id=task_id,
            chain_sequence=chain_sequence,
            run_id=run_id,
            run_generation=run.run_generation,
            run_sequence=run_sequence,
            event_type=state,
            summary={"state": state, "detail_code": detail_code, "progress": progress},
            source=source,
            source_event_id=source_event_id,
            occurred_at=observed_at,
            observed_at=now,
        )
    )
    event_id = uuid4()
    session.add_all(
        [
            AuditEvent(
                id=uuid4(),
                tenant_id=tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=actor_id,
                actor_type=principal.actor_type,
                action="execution:project",
                object_type="task",
                object_id=task_id,
                before_summary=None,
                after_summary={
                    "state": state,
                    "workflow_id": workflow_id,
                    "run_id": run_id,
                    "chain_sequence": chain_sequence,
                    "source": source,
                },
                reason="trusted Temporal execution fact",
                result="success",
                policy_versions=["m2:trusted-execution-fact-v1"],
                schema_version=1,
                correlation_id=correlation_id,
                trace_id=trace_id,
                occurred_at=now,
            ),
            OutboxEvent(
                event_id=event_id,
                event_type="gridcrew.execution.projected.v1",
                schema_version=1,
                tenant_id=tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=actor_id,
                actor_type=principal.actor_type,
                occurred_at=now,
                producer="gridcrew-temporal-dispatcher",
                correlation_id=correlation_id,
                causation_id=None,
                trace_id=trace_id,
                idempotency_key=f"execution-projection:{source_event_id}",
                aggregate_type="task",
                aggregate_id=task_id,
                aggregate_version=task.version,
                payload={
                    "aggregate_id": str(task_id),
                    "aggregate_version": task.version,
                    "state": state,
                    "workflow_id": workflow_id,
                    "run_id": run_id,
                    "chain_sequence": chain_sequence,
                    "source": source,
                },
                status="pending",
                attempt_count=0,
                available_at=now,
            ),
        ]
    )


async def _audit_late_execution_event(
    session: AsyncSession,
    *,
    task: Task,
    principal: Principal,
    namespace: str,
    workflow_id: str,
    run_id: str,
    run_generation: int,
    run_sequence: int | None,
    state: str,
    progress: int,
    source: str,
    source_event_id: str,
    detail_code: str | None,
    correlation_id: str,
    trace_id: str,
) -> None:
    summary: dict[str, object] = {
        "namespace": namespace,
        "workflow_id": workflow_id,
        "run_id": run_id,
        "run_generation": run_generation,
        "run_sequence": run_sequence,
        "state": state,
        "progress": progress,
        "source": source,
        "source_event_id": source_event_id,
        "detail_code": detail_code,
    }
    existing = await session.scalar(
        select(AuditEvent).where(
            AuditEvent.tenant_id == task.tenant_id,
            AuditEvent.action == "execution:late_event",
            AuditEvent.after_summary["source_event_id"].as_string() == source_event_id,
        )
    )
    if existing is not None:
        if existing.object_id != task.id or existing.after_summary != summary:
            raise ResourceConflict("late source event was reused with different contents")
        return
    session.add(
        AuditEvent(
            id=uuid4(),
            tenant_id=task.tenant_id,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
            actor_id=principal.id,
            actor_type=principal.actor_type,
            action="execution:late_event",
            object_type="task",
            object_id=task.id,
            before_summary=None,
            after_summary=summary,
            reason="late trusted execution event retained without projection mutation",
            result="success",
            policy_versions=["m2:trusted-execution-fact-v1"],
            schema_version=1,
            correlation_id=correlation_id,
            trace_id=trace_id,
            occurred_at=datetime.now(UTC),
        )
    )
