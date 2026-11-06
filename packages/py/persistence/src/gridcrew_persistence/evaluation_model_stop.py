"""Evaluation send-stop admission; immutable assignments are not a Task engine.

The Run row serializes model claim/send commits with persisted receipt updates.
All callers acquire it before operation/call/Task/budget locks, under READ COMMITTED.
Late receipts are never rejected by this gate; only a new send is denied.
"""

from uuid import UUID

from gridcrew_application import InvalidMutation
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRun
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.models import ActivityOperation


def evaluation_model_unknown(tenant: object, run: object) -> ColumnElement[bool]:
    assigned = EvaluationCaseTask.__table__.alias("unknown_case")
    calls, attempts = ModelCall.__table__, ModelCallAttempt.__table__
    operations = ActivityOperation.__table__
    return (
        select(calls.c.id)
        .select_from(
            calls.join(
                operations,
                and_(
                    operations.c.tenant_id == calls.c.tenant_id,
                    operations.c.operation_id == calls.c.operation_id,
                ),
            )
            .join(
                assigned,
                and_(
                    assigned.c.tenant_id == operations.c.tenant_id,
                    assigned.c.task_id == operations.c.task_id,
                ),
            )
            .outerjoin(
                attempts,
                and_(attempts.c.tenant_id == calls.c.tenant_id, attempts.c.call_id == calls.c.id),
            )
        )
        .where(
            assigned.c.tenant_id == tenant,
            assigned.c.run_id == run,
            operations.c.operation_type == "model_call",
            or_(calls.c.state == "unknown", attempts.c.state == "unknown"),
        )
        .exists()
    )


def evaluation_model_provider_unavailable(tenant: object, run: object) -> ColumnElement[bool]:
    """A received permanent HTTP failure stops this Run, without inventing unknown sends.

    A semantic-validation receipt is an ordinary decision-processing boundary;
    retryable provider responses retain the existing bounded fallback policy.
    """
    assigned = EvaluationCaseTask.__table__.alias("unavailable_case")
    calls, attempts = ModelCall.__table__, ModelCallAttempt.__table__
    operations, receipts = ActivityOperation.__table__, ModelCallStoredReceipt.__table__
    return (
        select(calls.c.id)
        .select_from(
            calls.join(
                operations,
                and_(
                    operations.c.tenant_id == calls.c.tenant_id,
                    operations.c.operation_id == calls.c.operation_id,
                ),
            )
            .join(
                assigned,
                and_(
                    assigned.c.tenant_id == operations.c.tenant_id,
                    assigned.c.task_id == operations.c.task_id,
                ),
            )
            .join(
                attempts,
                and_(attempts.c.tenant_id == calls.c.tenant_id, attempts.c.call_id == calls.c.id),
            )
            .join(
                receipts,
                and_(
                    receipts.c.tenant_id == attempts.c.tenant_id,
                    receipts.c.call_id == attempts.c.call_id,
                    receipts.c.attempt_number == attempts.c.number,
                ),
            )
        )
        .where(
            assigned.c.tenant_id == tenant,
            assigned.c.run_id == run,
            operations.c.operation_type == "model_call",
            calls.c.state == "received",
            attempts.c.state == "received",
            receipts.c.body["outcome"].astext == "failed",
            receipts.c.body["error"]["category"].astext == "permanent_dependency",
            receipts.c.body["error"]["reason_code"].astext == "wire.http_response_error",
        )
        .exists()
    )


async def lock_evaluation_model_run(
    session: AsyncSession, tenant: UUID, operation: UUID
) -> UUID | None:
    """Acquire the same Run lock as default/scoped start dispatch, before model locks."""
    run: UUID | None = await session.scalar(
        select(EvaluationRun.id)
        .join(
            EvaluationCaseTask,
            and_(
                EvaluationCaseTask.tenant_id == EvaluationRun.tenant_id,
                EvaluationCaseTask.run_id == EvaluationRun.id,
            ),
        )
        .join(
            ActivityOperation,
            and_(
                ActivityOperation.tenant_id == EvaluationCaseTask.tenant_id,
                ActivityOperation.task_id == EvaluationCaseTask.task_id,
            ),
        )
        .where(
            ActivityOperation.tenant_id == tenant,
            ActivityOperation.operation_id == operation,
            ActivityOperation.operation_type == "model_call",
        )
        .with_for_update(of=EvaluationRun)
    )
    return run


async def require_evaluation_model_sending(session: AsyncSession, call: ModelCall) -> None:
    """Only after lock_evaluation_model_run; never infer unknown from a timeout/lease."""
    assigned = await session.scalar(
        select(EvaluationCaseTask)
        .join(
            ActivityOperation,
            and_(
                ActivityOperation.tenant_id == EvaluationCaseTask.tenant_id,
                ActivityOperation.task_id == EvaluationCaseTask.task_id,
            ),
        )
        .where(
            ActivityOperation.tenant_id == call.tenant_id,
            ActivityOperation.operation_id == call.operation_id,
            ActivityOperation.operation_type == "model_call",
        )
    )
    if assigned is not None and await session.scalar(
        select(evaluation_model_unknown(assigned.tenant_id, assigned.run_id))
    ):
        raise InvalidMutation("Evaluation model sending stopped by an unknown result")
    if assigned is not None and await session.scalar(
        select(evaluation_model_provider_unavailable(assigned.tenant_id, assigned.run_id))
    ):
        raise InvalidMutation("Evaluation model sending stopped by a permanent provider failure")
