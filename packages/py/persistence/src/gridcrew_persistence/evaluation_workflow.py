"""Fixed evaluation start intent and leases in the existing Temporal transport table."""

from datetime import UTC, datetime, timedelta

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.authorization import ActorContext
from gridcrew_application.evaluation_workflow import (
    EvaluationWorkflowIntent,
    EvaluationWorkflowStart,
)
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_DISPATCH_KIND,
    EvaluationWorkflowReference,
    evaluation_command_id,
    evaluation_dispatch_id,
    evaluation_workflow_id,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError
from sqlalchemy import and_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_dispatch_scope import EvaluationDispatchScope
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.models import Principal, TemporalDispatchRecord


def evaluation_start_intent(
    run: EvaluationRun, context: ActorContext, now: datetime
) -> TemporalDispatchRecord:
    reference = EvaluationWorkflowReference(
        tenant_id=run.tenant_id,
        run_id=run.id,
        run_checksum=run.checksum,
        command_id=evaluation_command_id(run.id),
    )
    payload: dict[str, object] = {
        "reference": reference.model_dump(mode="json"),
        "actor_type": context.actor_type.value,
        "correlation_id": context.correlation_id,
        "trace_id": context.trace_id,
    }
    return TemporalDispatchRecord(
        id=evaluation_dispatch_id(run.id),
        tenant_id=run.tenant_id,
        kind=EVALUATION_DISPATCH_KIND,
        target_id=run.id,
        command_id=reference.command_id,
        actor_id=context.principal_id,
        payload=payload,
        payload_hash=payload_checksum(payload),
        expires_at=now + timedelta(hours=24),
        status="pending",
        attempt_count=0,
        available_at=now,
    )


def original_evaluation_reference(
    row: TemporalDispatchRecord, run: EvaluationRun | None
) -> EvaluationWorkflowReference:
    """Immutable origin only; read access never impersonates/reactivates the original actor."""
    try:
        reference = EvaluationWorkflowReference.model_validate(row.payload.get("reference"))
        ActorType(str(row.payload.get("actor_type")))
    except (ValidationError, ValueError):
        raise InvalidMutation("Persisted evaluation command has an invalid reference") from None
    if (
        run is None
        or row.kind != EVALUATION_DISPATCH_KIND
        or row.id != evaluation_dispatch_id(reference.run_id)
        or row.command_id != reference.command_id
        or (row.tenant_id, row.target_id, row.actor_id)
        != (reference.tenant_id, reference.run_id, run.requested_by)
        or run.checksum != reference.run_checksum
        or payload_checksum(run.snapshot) != run.checksum
        or set(row.payload) != {"reference", "actor_type", "correlation_id", "trace_id"}
        or row.payload_hash != payload_checksum(row.payload)
        or any(
            not isinstance(row.payload.get(k), str)
            or not str(row.payload[k]).strip()
            or len(str(row.payload[k])) > 256
            for k in ("correlation_id", "trace_id")
        )
    ):
        raise InvalidMutation("Persisted evaluation start differs from its original Run")
    return reference


class SqlEvaluationWorkflowIntents:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        evaluation_scope: EvaluationDispatchScope | None = None,
    ) -> None:
        self.sessions = sessions
        self._evaluation_scope = evaluation_scope

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, *, evaluation_scope: EvaluationDispatchScope | None = None
    ) -> "SqlEvaluationWorkflowIntents":
        return cls(
            async_sessionmaker(engine, expire_on_commit=False), evaluation_scope=evaluation_scope
        )

    async def _intent(
        self, session: AsyncSession, row: TemporalDispatchRecord
    ) -> EvaluationWorkflowIntent:
        try:
            reference = EvaluationWorkflowReference.model_validate(row.payload.get("reference"))
        except (ValidationError, ValueError):
            raise InvalidMutation("Persisted evaluation command has an invalid reference") from None
        run = await session.scalar(
            select(EvaluationRun).where(
                EvaluationRun.id == reference.run_id,
                EvaluationRun.tenant_id == reference.tenant_id,
            )
        )
        principal = await session.scalar(select(Principal).where(Principal.id == row.actor_id))
        reference = original_evaluation_reference(row, run)
        if principal is None or principal.status != "active":
            raise AuthorizationDenied("Evaluation requester is no longer active")
        if row.payload["actor_type"] != principal.actor_type:
            raise InvalidMutation("Evaluation requester type changed")
        return EvaluationWorkflowIntent(
            reference=reference,
            subject=AuthorizationSubject(
                principal_id=principal.id,
                actor_type=ActorType(principal.actor_type),
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                tenant_id=reference.tenant_id,
                source_fingerprint="internal:evaluation-workflow",
                correlation_id=str(row.payload["correlation_id"]),
                trace_id=str(row.payload["trace_id"]),
            ),
            expires_at=row.expires_at,
            acknowledged_run_id=row.acknowledged_run_id,
        )

    async def load(self, reference: EvaluationWorkflowReference) -> EvaluationWorkflowIntent:
        async with self.sessions() as session:
            row = await session.scalar(
                select(TemporalDispatchRecord).where(
                    TemporalDispatchRecord.tenant_id == reference.tenant_id,
                    TemporalDispatchRecord.id == evaluation_dispatch_id(reference.run_id),
                    TemporalDispatchRecord.kind == EVALUATION_DISPATCH_KIND,
                )
            )
            if row is None:
                raise ResourceNotFound("Original evaluation workflow intent not found")
            intent = await self._intent(session, row)
            if intent.reference != reference:
                raise InvalidMutation(
                    "Evaluation input differs from its original persisted command"
                )
            return intent

    async def claim(
        self, worker_id: str, now: datetime, lease: timedelta, limit: int
    ) -> tuple[EvaluationWorkflowIntent, ...]:
        if (
            not worker_id
            or not 1 <= limit <= 20
            or not timedelta(seconds=20) <= lease <= timedelta(minutes=5)
        ):
            raise InvalidMutation("Evaluation transport lease exceeds its bound")
        async with self.sessions() as session, session.begin():
            rows = (
                await session.scalars(
                    select(TemporalDispatchRecord)
                    .where(
                        TemporalDispatchRecord.kind == EVALUATION_DISPATCH_KIND,
                        self._evaluation_scope.root(
                            TemporalDispatchRecord.tenant_id, TemporalDispatchRecord.target_id
                        )
                        if self._evaluation_scope is not None
                        else true(),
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
                    .order_by(TemporalDispatchRecord.available_at, TemporalDispatchRecord.id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            result = []
            for row in rows:
                try:
                    intent = await self._intent(session, row)
                except (InvalidMutation, AuthorizationDenied):
                    row.status = "quarantined"
                    row.last_error_code = "evaluation_command_invalid_or_inactive"
                    row.lease_owner = row.lease_expires_at = None
                    continue
                row.status, row.lease_owner = "leased", worker_id
                row.lease_expires_at = now + lease
                row.attempt_count += 1
                result.append(intent)
            await session.flush()
            return tuple(result)

    async def _leased(
        self, session: AsyncSession, intent: EvaluationWorkflowIntent, worker_id: str
    ) -> TemporalDispatchRecord:
        row = await session.scalar(
            select(TemporalDispatchRecord)
            .where(
                TemporalDispatchRecord.id == evaluation_dispatch_id(intent.reference.run_id),
                TemporalDispatchRecord.tenant_id == intent.reference.tenant_id,
                TemporalDispatchRecord.kind == EVALUATION_DISPATCH_KIND,
                TemporalDispatchRecord.status == "leased",
                TemporalDispatchRecord.lease_owner == worker_id,
            )
            .with_for_update()
        )
        if row is None:
            raise ResourceConflict("Evaluation transport lease lost")
        if (await self._intent(session, row)).reference != intent.reference:
            raise InvalidMutation("Leased evaluation command changed")
        return row

    async def acknowledge(
        self, intent: EvaluationWorkflowIntent, worker_id: str, receipt: EvaluationWorkflowStart
    ) -> None:
        if not receipt.first_run_id or len(receipt.first_run_id) > 64:
            raise InvalidMutation("Evaluation start has no concrete native first Run")
        async with self.sessions() as session, session.begin():
            row = await self._leased(session, intent, worker_id)
            if row.acknowledged_run_id not in {None, receipt.first_run_id}:
                raise InvalidMutation("Evaluation start receipt changed native chain")
            row.acknowledged_run_id = receipt.first_run_id
            row.temporal_request_id = evaluation_workflow_id(
                intent.reference.tenant_id, intent.reference.run_id
            )
            row.status, row.last_error_code = "acknowledged", None
            row.lease_owner = row.lease_expires_at = None
            await session.flush()

    async def fail(self, intent: EvaluationWorkflowIntent, worker_id: str, code: str) -> None:
        if code not in {"rejected", "outcome_unknown", "retry"}:
            raise InvalidMutation("Unexpected evaluation transport failure")
        async with self.sessions() as session, session.begin():
            # Recording a rejected/currently revoked command must not reauthorize it.
            row = await session.scalar(
                select(TemporalDispatchRecord)
                .where(
                    TemporalDispatchRecord.id == evaluation_dispatch_id(intent.reference.run_id),
                    TemporalDispatchRecord.tenant_id == intent.reference.tenant_id,
                    TemporalDispatchRecord.kind == EVALUATION_DISPATCH_KIND,
                    TemporalDispatchRecord.status == "leased",
                    TemporalDispatchRecord.lease_owner == worker_id,
                )
                .with_for_update()
            )
            if row is None:
                return
            row.status = (
                code if code != "retry" else "quarantined" if row.attempt_count >= 5 else "pending"
            )
            row.last_error_code = "evaluation_transport_" + code
            row.available_at = datetime.now(UTC) + timedelta(seconds=min(2**row.attempt_count, 30))
            row.lease_owner = row.lease_expires_at = None
            await session.flush()
