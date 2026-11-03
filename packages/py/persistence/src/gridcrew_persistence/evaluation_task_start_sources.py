"""Original start projection, called only inside the current Task/execution read fences."""

import json
from typing import Any

from gridcrew_application import InvalidMutation
from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY, _digest
from gridcrew_application.tasks import TaskRecord
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget
from gridcrew_contracts.evaluation_preparations import HistoricalTaskStart
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_model_sources import _value
from gridcrew_persistence.models import Task, TemporalDispatchRecord

_REQUIRED = frozenset(
    {
        "schema_version",
        "command_id",
        "tenant_id",
        "task_id",
        "workflow_id",
        "workflow_type",
        "workflow_build_id",
        "workflow_contract_version",
        "task_queue",
        "actor_id",
        "organization_id",
        "workspace_id",
        "release_id",
        "release_checksum",
        "input_digest",
        "correlation_id",
        "trace_id",
    }
)


def _stamp(row: Any) -> str:
    return payload_checksum(
        {key: _value(getattr(row, key)) for key in row.__mapper__.column_attrs.keys()}
    )


async def read_task_start(
    session: AsyncSession, task: Task, record: TaskRecord, target: EvaluationNativeTarget
) -> tuple[HistoricalTaskStart | None, tuple[str, ...]]:
    rows = tuple(
        await session.scalars(
            select(TemporalDispatchRecord)
            .where(
                TemporalDispatchRecord.tenant_id == task.tenant_id,
                TemporalDispatchRecord.target_id == task.id,
                TemporalDispatchRecord.kind == "start",
            )
            .order_by(TemporalDispatchRecord.id)
            .limit(2)
            .execution_options(populate_existing=True)
        )
    )
    if len(rows) > 1:
        raise InvalidMutation("Original Task start dispatch inventory is ambiguous")
    if not rows:
        return None, ()
    row = rows[0]
    p = row.payload
    if not isinstance(p, dict):
        raise InvalidMutation("Original Task start source is not a complete command document")
    if len(json.dumps(p, ensure_ascii=False).encode()) > 16384:
        raise InvalidMutation("Original Task start source exceeds its complete byte bound")
    if (
        not _REQUIRED <= p.keys()
        or p.keys() - _REQUIRED - {"trace_parent", "evaluation_dispatch_policy"}
        or (
            "evaluation_dispatch_policy" in p
            and (
                not isinstance(p["evaluation_dispatch_policy"], dict)
                or _digest(p["evaluation_dispatch_policy"])
                != _digest(EVALUATION_DISPATCH_POLICY.document())
            )
        )
        or any(
            type(p[name]) is not str
            for name in _REQUIRED - {"schema_version", "workflow_contract_version"}
        )
        or type(p["schema_version"]) is not int
        or p["schema_version"] != 1
        or type(p["workflow_contract_version"]) is not int
        or p["workflow_contract_version"] != 1
        or row.payload_hash != _digest(p)
        or row.temporal_request_id != str(row.command_id)
        or (
            row.id,
            row.tenant_id,
            row.target_id,
            row.actor_id,
            row.kind,
            row.status,
            row.acknowledged_run_id,
        )
        != (
            record.dispatch_id,
            task.tenant_id,
            task.id,
            task.requester_principal_id,
            "start",
            "acknowledged",
            target.run_id,
        )
        or target.run_generation != 1
        or (
            p["command_id"],
            p["tenant_id"],
            p["task_id"],
            p["organization_id"],
            p["workspace_id"],
            p["actor_id"],
            p["release_id"],
            p["release_checksum"],
            p["input_digest"],
            p["workflow_id"],
            p["workflow_build_id"],
            p["workflow_type"],
            p["task_queue"],
        )
        != (
            str(row.command_id),
            str(task.tenant_id),
            str(task.id),
            str(task.organization_id),
            str(task.workspace_id),
            str(task.requester_principal_id),
            str(task.employee_release_id),
            target.release_checksum,
            task.input_digest,
            target.workflow_id,
            target.workflow_build_id,
            "DigitalEmployeeTaskWorkflow",
            "gridcrew.execution.workflow.v1",
        )
    ):
        raise InvalidMutation("Original Task start dispatch differs from its acknowledged source")
    stamp = _stamp(row)
    return HistoricalTaskStart(
        dispatch_id=row.id,
        scope=AssetScopeContract(
            tenant_id=task.tenant_id,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
        ),
        requester_principal_id=row.actor_id,
        first_run_id=target.run_id,
        workflow_id=target.workflow_id,
        workflow_build_id=target.workflow_build_id,
        release_checksum=target.release_checksum,
        input_digest=task.input_digest,
        payload_checksum=row.payload_hash,
        row_checksum=stamp,
        # Independent reconstruction of the actual sender's complete projection.
        request=TaskWorkflowInput(
            tenant_id=task.tenant_id,
            task_id=task.id,
            correlation_id=str(p["correlation_id"]),
            trace_id=str(p["trace_id"]),
        ),
    ), (stamp,)
