"""Complete original cognition-return inventory under the existing source read fences."""

import json
from typing import Any

from gridcrew_application import InvalidMutation, ResourceConflict
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_preparations import HistoricalTaskCognition
from gridcrew_contracts.task_agent_cognition import COGNITION_OPERATION
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_model_sources import _value
from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.task_agent_cognition import read_cognition_document


def _stamp(row: Any) -> str:
    return payload_checksum(
        {key: _value(getattr(row, key)) for key in row.__mapper__.column_attrs.keys()}
    )


async def read_cognitions(
    session: AsyncSession, task: Task, native: EvaluationCaseNativeSources
) -> tuple[tuple[HistoricalTaskCognition, ...], tuple[str, ...]]:
    rows = tuple(
        await session.scalars(
            select(ActivityOperation)
            .where(
                ActivityOperation.tenant_id == task.tenant_id,
                ActivityOperation.task_id == task.id,
                ActivityOperation.operation_type == COGNITION_OPERATION,
            )
            .order_by(ActivityOperation.operation_id)
            .limit(65)
            .execution_options(populate_existing=True)
        )
    )
    if len(rows) > 64 or len({row.operation_id for row in rows}) != len(rows):
        raise InvalidMutation("Original cognition return inventory exceeds its complete bound")
    total, results = 0, []
    targets = {run.target.run_id: run.target for run in native.runs}
    for row in rows:
        length = len(json.dumps(row.external_receipt, ensure_ascii=False).encode())
        total += length
        if length > 262144 or total > 8388608:
            raise InvalidMutation("Original cognition returns exceed their complete byte bound")
        try:
            doc = read_cognition_document(row, task)
            item = HistoricalTaskCognition(
                operation_id=row.operation_id,
                receipt_checksum=payload_checksum(doc.model_dump(mode="json")),
                row_checksum=_stamp(row),
                document=doc,
            )
            item.validate_target(targets[doc.binding.run_id])
        except (ResourceConflict, ValueError, KeyError):
            raise InvalidMutation("Original cognition return scope or receipt differs") from None
        results.append(item)
    return tuple(results), tuple(item.row_checksum for item in results)
