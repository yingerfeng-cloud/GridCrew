"""PostgreSQL Outbox leases and durable Inbox/projection consumption."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    DeliveryLeaseLost,
    EventConsumerError,
    EventReplayNotAvailable,
    OutboxBacklog,
    OutboxEventRecord,
    OutboxReplayResult,
)
from gridcrew_domain import ActorType
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.models import (
    AccessRole,
    AuditEvent,
    InboxReceipt,
    OutboxEvent,
    Principal,
    ProjectionCheckpoint,
    RoleAssignment,
    Tenant,
    TenantMembership,
)

BASIC_AGGREGATE_TYPES = frozenset(
    {
        "access_role",
        "approval",
        "artifact",
        "artifact_evidence_link",
        "artifact_version",
        "digital_employee",
        "employee_assembly_draft",
        "employee_publication_operation",
        "employee_activation_operation",
        "knowledge_snapshot",
        "connector_environment",
        "connector_source_read",
        "connector_source_registration",
        "connector_source_intent",
        "prior_fault_intent",
        "prior_fault_observation",
        "prior_fault_case_binding",
        "evidence",
        "evaluation_dataset",
        "evaluation_result",
        "evaluation_run",
        "evaluation_journal_closing",
        "evaluation_suite",
        "organization",
        "organization_membership",
        "permission_policy",
        "position",
        "position_template",
        "skill",
        "skill_run",
        "workflow_definition",
        "tool",
        "tool_call",
        "connector",
        "model_policy",
        "autonomy_policy",
        "memory_policy",
        "data_scope_policy",
        "prompt_template",
        "role_assignment",
        "service_identity",
        "task",
        "task_command",
        "tenant",
        "tenant_membership",
        "workspace",
        "workspace_membership",
    }
)


class SqlOutboxDeliveryStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlOutboxDeliveryStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def claim(
        self,
        *,
        worker_id: str,
        batch_size: int,
        now: datetime,
        lease_duration: timedelta,
    ) -> tuple[OutboxEventRecord, ...]:
        async with self._session_factory() as session, session.begin():
            models = (
                await session.scalars(
                    select(OutboxEvent)
                    .where(
                        or_(
                            and_(
                                OutboxEvent.status == "pending",
                                OutboxEvent.available_at <= now,
                            ),
                            and_(
                                OutboxEvent.status == "leased",
                                OutboxEvent.lease_expires_at <= now,
                            ),
                        )
                    )
                    .order_by(
                        OutboxEvent.available_at, OutboxEvent.occurred_at, OutboxEvent.event_id
                    )
                    .limit(batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for model in models:
                model.status = "leased"
                model.attempt_count += 1
                model.lease_owner = worker_id
                model.lease_expires_at = now + lease_duration
            await session.flush()
            return tuple(_record(model) for model in models)

    async def mark_delivered(self, *, event_id: UUID, worker_id: str) -> None:
        async with self._session_factory() as session, session.begin():
            delivered_id = await session.scalar(
                update(OutboxEvent)
                .where(
                    OutboxEvent.event_id == event_id,
                    OutboxEvent.status == "leased",
                    OutboxEvent.lease_owner == worker_id,
                )
                .values(
                    status="delivered",
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error_code=None,
                )
                .returning(OutboxEvent.event_id)
            )
            if delivered_id is None:
                raise DeliveryLeaseLost("outbox delivery lease is no longer owned")

    async def mark_failed(
        self,
        *,
        event_id: UUID,
        worker_id: str,
        error_code: str,
        now: datetime,
        max_attempts: int,
        base_backoff: timedelta,
        max_backoff: timedelta,
    ) -> str:
        async with self._session_factory() as session, session.begin():
            model = await session.scalar(
                select(OutboxEvent)
                .where(
                    OutboxEvent.event_id == event_id,
                    OutboxEvent.status == "leased",
                    OutboxEvent.lease_owner == worker_id,
                )
                .with_for_update()
            )
            if model is None:
                raise DeliveryLeaseLost("outbox delivery lease is no longer owned")
            model.last_error_code = error_code
            model.lease_owner = None
            model.lease_expires_at = None
            if model.attempt_count >= max_attempts:
                model.status = "quarantined"
                await session.flush()
                return "quarantined"
            multiplier = 2 ** max(model.attempt_count - 1, 0)
            delay_seconds = min(
                base_backoff.total_seconds() * multiplier,
                max_backoff.total_seconds(),
            )
            model.status = "pending"
            model.available_at = now + timedelta(seconds=delay_seconds)
            await session.flush()
            return "pending"

    async def backlog(self) -> OutboxBacklog:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(OutboxEvent.status, func.count())
                    .where(OutboxEvent.status.in_(("pending", "leased", "quarantined")))
                    .group_by(OutboxEvent.status)
                )
            ).all()
        counts = {status: int(count) for status, count in rows}
        return OutboxBacklog(
            pending=counts.get("pending", 0),
            leased=counts.get("leased", 0),
            quarantined=counts.get("quarantined", 0),
        )


class SqlOutboxReplayStore:
    """Tenant-bound manual replay adapter with immutable audit evidence."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlOutboxReplayStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def load_maintenance_actor(
        self,
        *,
        tenant_id: UUID,
        principal_id: UUID,
        correlation_id: str,
        trace_id: str,
    ) -> ActorContext | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(TenantMembership.id, Principal.actor_type)
                    .join(Tenant, Tenant.id == TenantMembership.tenant_id)
                    .join(Principal, Principal.id == TenantMembership.principal_id)
                    .join(
                        RoleAssignment,
                        (RoleAssignment.tenant_id == TenantMembership.tenant_id)
                        & (RoleAssignment.principal_id == TenantMembership.principal_id),
                    )
                    .join(
                        AccessRole,
                        (AccessRole.tenant_id == RoleAssignment.tenant_id)
                        & (AccessRole.id == RoleAssignment.role_id),
                    )
                    .where(
                        TenantMembership.tenant_id == tenant_id,
                        TenantMembership.principal_id == principal_id,
                        TenantMembership.status == "active",
                        Tenant.status == "active",
                        Principal.status == "active",
                        Principal.actor_type == ActorType.HUMAN.value,
                        RoleAssignment.status == "active",
                        RoleAssignment.scope_type == "tenant",
                        AccessRole.status == "active",
                        AccessRole.business_key == "tenant_admin",
                    )
                )
            ).one_or_none()
        if row is None:
            return None
        return ActorContext(
            principal_id=principal_id,
            actor_type=ActorType(row.actor_type),
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=tenant_id,
            membership_id=row.id,
            policy_versions=("maintenance:outbox-replay",),
            correlation_id=correlation_id,
            trace_id=trace_id,
        )

    async def replay_quarantined(
        self,
        *,
        context: ActorContext,
        event_id: UUID,
        reason: str,
        now: datetime,
    ) -> OutboxReplayResult:
        async with self._session_factory() as session, session.begin():
            event = await session.scalar(
                select(OutboxEvent)
                .where(
                    OutboxEvent.tenant_id == context.tenant_id,
                    OutboxEvent.event_id == event_id,
                )
                .with_for_update()
            )
            if event is None or event.status != "quarantined":
                raise EventReplayNotAvailable("quarantined event is not available in this tenant")
            previous_attempt_count = event.attempt_count
            previous_error_code = event.last_error_code
            event.status = "pending"
            event.attempt_count = 0
            event.available_at = now
            event.lease_owner = None
            event.lease_expires_at = None
            event.last_error_code = None
            session.add(
                AuditEvent(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    organization_id=event.organization_id,
                    workspace_id=event.workspace_id,
                    actor_id=context.principal_id,
                    actor_type=context.actor_type.value,
                    action="outbox:replay",
                    object_type="outbox_event",
                    object_id=event.event_id,
                    before_summary={
                        "status": "quarantined",
                        "attempt_count": previous_attempt_count,
                        "error_code": previous_error_code,
                    },
                    after_summary={"status": "pending", "attempt_count": 0},
                    reason=reason,
                    result="success",
                    policy_versions=list(context.policy_versions),
                    schema_version=1,
                    correlation_id=context.correlation_id,
                    trace_id=context.trace_id,
                    occurred_at=now,
                )
            )
            await session.flush()
            return OutboxReplayResult(
                event_id=event.event_id,
                tenant_id=event.tenant_id,
                previous_attempt_count=previous_attempt_count,
                previous_error_code=previous_error_code,
                replayed_at=now,
            )


class SqlBasicProjectionConsumer:
    name = "m1-basic-object-projector"

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlBasicProjectionConsumer:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def consume(self, event: OutboxEventRecord) -> str:
        if event.aggregate_type not in BASIC_AGGREGATE_TYPES:
            raise EventConsumerError("unsupported_aggregate")
        async with self._session_factory() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"{event.tenant_id}:{self.name}:{event.event_id}"},
            )
            receipt = await session.scalar(
                select(InboxReceipt.event_id).where(
                    InboxReceipt.tenant_id == event.tenant_id,
                    InboxReceipt.consumer_name == self.name,
                    InboxReceipt.event_id == event.event_id,
                )
            )
            if receipt is not None:
                return "duplicate"
            inserted_checkpoint = await session.scalar(
                insert(ProjectionCheckpoint)
                .values(
                    tenant_id=event.tenant_id,
                    projector_name=self.name,
                    aggregate_type=event.aggregate_type,
                    aggregate_id=event.aggregate_id,
                    applied_version=event.aggregate_version,
                    updated_at=event.occurred_at,
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        ProjectionCheckpoint.tenant_id,
                        ProjectionCheckpoint.projector_name,
                        ProjectionCheckpoint.aggregate_type,
                        ProjectionCheckpoint.aggregate_id,
                    ]
                )
                .returning(ProjectionCheckpoint.aggregate_id)
            )
            result = "applied"
            if inserted_checkpoint is None:
                checkpoint = await session.scalar(
                    select(ProjectionCheckpoint)
                    .where(
                        ProjectionCheckpoint.tenant_id == event.tenant_id,
                        ProjectionCheckpoint.projector_name == self.name,
                        ProjectionCheckpoint.aggregate_type == event.aggregate_type,
                        ProjectionCheckpoint.aggregate_id == event.aggregate_id,
                    )
                    .with_for_update()
                )
                if checkpoint is None:
                    raise EventConsumerError("checkpoint_missing")
                if event.aggregate_version > checkpoint.applied_version:
                    checkpoint.applied_version = event.aggregate_version
                    checkpoint.updated_at = event.occurred_at
                else:
                    result = "ignored_stale"
            session.add(
                InboxReceipt(
                    tenant_id=event.tenant_id,
                    consumer_name=self.name,
                    event_id=event.event_id,
                    processed_at=event.occurred_at,
                    result=result,
                )
            )
            return result


def _record(model: OutboxEvent) -> OutboxEventRecord:
    return OutboxEventRecord(
        event_id=model.event_id,
        event_type=model.event_type,
        schema_version=model.schema_version,
        tenant_id=model.tenant_id,
        organization_id=model.organization_id,
        workspace_id=model.workspace_id,
        actor_id=model.actor_id,
        actor_type=model.actor_type,
        occurred_at=model.occurred_at,
        producer=model.producer,
        correlation_id=model.correlation_id,
        causation_id=model.causation_id,
        trace_id=model.trace_id,
        idempotency_key=model.idempotency_key,
        aggregate_type=model.aggregate_type,
        aggregate_id=model.aggregate_id,
        aggregate_version=model.aggregate_version,
        payload=model.payload,
        attempt_count=model.attempt_count,
    )
