"""Read only same-task model facts with bounded stable-key pagination and safe projections."""

from __future__ import annotations

from uuid import UUID

from gridcrew_application.platform import InvalidCursor, InvalidMutation, ResourceNotFound
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_call_views import (
    TaskModelCallList,
    TaskModelCallView,
    TaskModelReceiptList,
    TaskModelReceiptView,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import load_only
from sqlalchemy.sql import Select

from gridcrew_persistence.model_call_models import ModelCall, ModelCallStoredReceipt
from gridcrew_persistence.models import ActivityOperation


def _calls(tenant: UUID, task: UUID) -> Select[tuple[ModelCall]]:
    return (
        select(ModelCall)
        .join(
            ActivityOperation,
            (ActivityOperation.tenant_id == ModelCall.tenant_id)
            & (ActivityOperation.operation_id == ModelCall.operation_id),
        )
        .where(ModelCall.tenant_id == tenant, ActivityOperation.task_id == task)
        .options(
            load_only(
                ModelCall.id,
                ModelCall.tenant_id,
                ModelCall.call_key,
                ModelCall.request_hash,
                ModelCall.state,
                ModelCall.attempt_count,
                ModelCall.created_at,
                ModelCall.deadline,
            )
        )
    )


def _call_view(row: ModelCall, task: UUID) -> TaskModelCallView:
    return TaskModelCallView.model_validate(
        {
            "id": row.id,
            "task_id": task,
            "state": row.state,
            "attempt_count": row.attempt_count,
            "created_at": row.created_at,
            "deadline": row.deadline,
        }
    )


def receipt_view(row: ModelCallStoredReceipt, call: ModelCall) -> TaskModelReceiptView:
    try:
        receipt = ModelCallReceipt.model_validate(row.body)
    except ValueError:
        raise InvalidMutation("Stored model receipt is invalid") from None
    if (
        row.tenant_id != call.tenant_id
        or row.call_id != call.id
        or receipt.call_key != call.call_key
        or receipt.request_hash != call.request_hash
        or receipt.attempt != row.attempt_number
        or payload_checksum(row.body) != row.checksum
    ):
        raise InvalidMutation("Stored model receipt identity or checksum does not match")
    return TaskModelReceiptView(
        id=row.id,
        call_id=call.id,
        attempt=receipt.attempt,
        recorded_at=row.created_at,
        outcome=receipt.outcome,
        schema_validation=receipt.schema_validation,
        cancelled_late=receipt.cancelled_late,
        usage=receipt.usage,
        cost_status=receipt.cost.status,
        currency=receipt.cost.currency,
        estimated_amount=receipt.cost.estimated_amount,
        actual_amount=receipt.cost.actual_amount,
        sent_at=receipt.sent_at,
        received_at=receipt.received_at,
        error_category=receipt.error.category if receipt.error else None,
    )


class SqlTaskModelCallStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlTaskModelCallStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def calls(
        self, tenant: UUID, task: UUID, limit: int, cursor: UUID | None
    ) -> TaskModelCallList:
        _limit(limit)
        async with self._sessions() as session:
            query = _calls(tenant, task)
            if cursor is not None:
                prior = await session.scalar(query.where(ModelCall.id == cursor))
                if prior is None:
                    raise InvalidCursor("Model history cursor is unavailable for this task")
                query = query.where(
                    or_(
                        ModelCall.created_at < prior.created_at,
                        and_(ModelCall.created_at == prior.created_at, ModelCall.id < prior.id),
                    )
                )
            rows = list(
                await session.scalars(
                    query.order_by(ModelCall.created_at.desc(), ModelCall.id.desc()).limit(
                        limit + 1
                    )
                )
            )
            return TaskModelCallList(
                tenant_id=tenant,
                task_id=task,
                items=tuple(_call_view(row, task) for row in rows[:limit]),
                next_cursor=rows[limit - 1].id if len(rows) > limit else None,
            )

    async def receipts(
        self, tenant: UUID, task: UUID, call: UUID, limit: int, cursor: UUID | None
    ) -> TaskModelReceiptList:
        _limit(limit)
        async with self._sessions() as session:
            parent = await session.scalar(_calls(tenant, task).where(ModelCall.id == call))
            if parent is None:
                raise ResourceNotFound("Model call not found in this task")
            query = select(ModelCallStoredReceipt).where(
                ModelCallStoredReceipt.tenant_id == tenant, ModelCallStoredReceipt.call_id == call
            )
            if cursor is not None:
                prior = await session.scalar(query.where(ModelCallStoredReceipt.id == cursor))
                if prior is None:
                    raise InvalidCursor("Model receipt cursor is unavailable for this call")
                query = query.where(
                    or_(
                        ModelCallStoredReceipt.created_at < prior.created_at,
                        and_(
                            ModelCallStoredReceipt.created_at == prior.created_at,
                            ModelCallStoredReceipt.id < prior.id,
                        ),
                    )
                )
            rows = list(
                await session.scalars(
                    query.order_by(
                        ModelCallStoredReceipt.created_at.desc(), ModelCallStoredReceipt.id.desc()
                    ).limit(limit + 1)
                )
            )
            return TaskModelReceiptList(
                tenant_id=tenant,
                task_id=task,
                call_id=call,
                items=tuple(receipt_view(row, parent) for row in rows[:limit]),
                next_cursor=rows[limit - 1].id if len(rows) > limit else None,
            )


def _limit(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 50:
        raise InvalidMutation("Model history page is outside its bound")
