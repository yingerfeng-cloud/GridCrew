"""Bounded complete result-registration inventory within the existing read/IAM fences."""

import json
from typing import Any

from gridcrew_application import InvalidMutation, ResourceConflict
from gridcrew_application.task_delivery import task_delivery_operation_id
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_preparations import HistoricalTaskRegistration
from gridcrew_contracts.task_agent_registration import (
    REGISTRATION_OPERATION,
    task_registration_operation_id,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_model_sources import _value
from gridcrew_persistence.models import ActivityOperation, ExecutionTimelineEvent, Task
from gridcrew_persistence.task_agent_registration import read_registration_document


def _stamp(row: Any) -> str:
    return payload_checksum(
        {key: _value(getattr(row, key)) for key in row.__mapper__.column_attrs.keys()}
    )


async def read_task_registration(
    session: AsyncSession, task: Task, native: EvaluationCaseNativeSources
) -> tuple[HistoricalTaskRegistration | None, tuple[str, ...]]:
    rows = tuple(
        await session.scalars(
            select(ActivityOperation)
            .where(
                ActivityOperation.tenant_id == task.tenant_id,
                ActivityOperation.task_id == task.id,
                or_(
                    ActivityOperation.operation_type == REGISTRATION_OPERATION,
                    ActivityOperation.operation_id
                    == task_registration_operation_id(task.tenant_id, task.id),
                ),
            )
            .order_by(ActivityOperation.operation_id)
            .limit(2)
            .execution_options(populate_existing=True)
        )
    )
    if not rows:
        return None, ()
    if len(rows) != 1:
        raise InvalidMutation("Original Task registration inventory is ambiguous")
    row = rows[0]
    if len(json.dumps(row.external_receipt, ensure_ascii=False).encode()) > 262144:
        raise InvalidMutation("Original Task registration exceeds its complete byte bound")
    try:
        doc = read_registration_document(row, task)
        target = next(r.target for r in native.runs if r.target.run_id == doc.run_id)
    except (ResourceConflict, StopIteration, ValueError):
        raise InvalidMutation("Original Task registration scope or receipt differs") from None
    event_id = f"activity:agent-record:{task_delivery_operation_id(task.tenant_id, task.id)}"
    events = tuple(
        await session.scalars(
            select(ExecutionTimelineEvent)
            .where(
                ExecutionTimelineEvent.tenant_id == task.tenant_id,
                ExecutionTimelineEvent.task_id == task.id,
                ExecutionTimelineEvent.source_event_id == event_id,
            )
            .order_by(ExecutionTimelineEvent.id)
            .limit(2)
            .execution_options(populate_existing=True)
        )
    )
    if len(events) != 1:
        raise InvalidMutation("Original Task registration lacks its unique committed projection")
    event = events[0]
    if (
        event.tenant_id,
        event.task_id,
        event.run_id,
        event.run_generation,
        event.run_sequence,
        event.event_type,
        event.source,
        event.source_event_id,
        event.summary,
    ) != (
        task.tenant_id,
        task.id,
        doc.run_id,
        doc.request.request.run_generation,
        doc.request.request.projection_sequence,
        "result_recorded",
        "workflow_activity",
        event_id,
        {"state": "result_recorded", "detail_code": None, "progress": 95},
    ):
        raise InvalidMutation("Original Task registration projection differs")
    timeline_sha = _stamp(event)
    item = HistoricalTaskRegistration(
        operation_id=row.operation_id,
        receipt_checksum=payload_checksum(doc.model_dump(mode="json")),
        row_checksum=_stamp(row),
        timeline_checksum=timeline_sha,
        document=doc,
    )
    try:
        item.validate_target(target)
    except ValueError:
        raise InvalidMutation("Original Task registration scope or receipt differs") from None
    return item, (item.row_checksum, timeline_sha)
