"""Read the original acknowledged withdrawal and its completed lifecycle receipts."""

from collections.abc import Sequence
from itertools import groupby

from gridcrew_application import InvalidMutation, ResourceConflict
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, EvaluationNativeTarget
from gridcrew_contracts.evaluation_preparations import HistoricalTaskWithdrawal
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_model_sources import _value
from gridcrew_persistence.models import CommandReceipt, Task, TaskCommand, TemporalDispatchRecord
from gridcrew_persistence.task_commands import _digest
from gridcrew_persistence.task_lifecycle_payloads import validate_lifecycle_payload


def original_withdrawal(
    task: Task,
    target: EvaluationNativeTarget,
    command: TaskCommand,
    dispatch: TemporalDispatchRecord,
    receipts: Sequence[CommandReceipt],
) -> HistoricalTaskWithdrawal:
    try:
        validate_lifecycle_payload(command, task)
    except ResourceConflict:
        raise InvalidMutation("Original withdrawal command differs from its digest") from None
    sent = dispatch.payload
    expected = {
        "schema_version": 1,
        "kind": "cancel",
        "tenant_id": str(task.tenant_id),
        "task_id": str(task.id),
        "command_id": str(command.command_id),
        "workflow_id": target.workflow_id,
        "run_id": target.run_id,
        "correlation_id": command.correlation_id,
        "trace_id": command.trace_id,
    }
    if (
        (task.tenant_id, task.organization_id, task.workspace_id, task.id)
        != (target.tenant_id, target.organization_id, target.workspace_id, target.task_id)
        or (command.tenant_id, command.organization_id, command.workspace_id, command.task_id)
        != (task.tenant_id, task.organization_id, task.workspace_id, task.id)
        or (
            command.command_type,
            command.schema_version,
            command.target_input_round,
            command.target_approval_round,
        )
        != ("cancel", 1, None, None)
        or (
            dispatch.tenant_id,
            dispatch.target_id,
            dispatch.command_id,
            dispatch.actor_id,
            dispatch.kind,
            dispatch.status,
            dispatch.temporal_request_id,
        )
        != (
            task.tenant_id,
            task.id,
            command.command_id,
            command.actor_id,
            "update",
            "acknowledged",
            str(command.command_id),
        )
        or {k: v for k, v in sent.items() if k != "trace_parent"} != expected
        or type(sent.get("schema_version")) is not int
        or dispatch.acknowledged_run_id not in {None, target.run_id}
        or _digest(sent) != dispatch.payload_hash
    ):
        raise InvalidMutation("Original withdrawal differs from the acknowledged Task Run")
    phases = [r.phase for r in receipts]
    if (
        not phases
        or phases[0] != "persisted"
        or phases[-2:] != ["accepted", "completed"]
        or any(p != "delivery_unknown" for p in phases[1:-2])
        or any(
            (r.tenant_id, r.command_id, r.run_id, r.run_generation, r.receipt_sequence)
            != (task.tenant_id, command.command_id, target.run_id, target.run_generation, i)
            for i, r in enumerate(receipts, start=1)
        )
    ):
        raise InvalidMutation("Withdrawal receipt sequence differs from the original Task Run")
    accepted, final = receipts[-2:]
    summary = final.result_summary
    if (
        receipts[0].source_event_id != f"command:persisted:{task.tenant_id}:{command.command_id}"
        or accepted.source_event_id
        != f"lifecycle:{command.command_id}:accepted:{accepted.receipt_sequence}"
        or final.source_event_id
        != f"lifecycle:{command.command_id}:completed:{final.receipt_sequence}"
        or accepted.result_code != "command_accepted"
        or accepted.accepted_at is None
        or final.accepted_at != accepted.accepted_at
        or final.completed_at is None
        or final.completed_at < accepted.accepted_at
        or final.result_code != "cancel_requested"
        or set(summary) != {"run_id", "cancel_event_id"}
        or summary["run_id"] != target.run_id
        or type(summary["cancel_event_id"]) is not int
        or summary["cancel_event_id"] < 1
    ):
        raise InvalidMutation("Withdrawal lacks the completed native cancellation receipt")
    return HistoricalTaskWithdrawal(
        scope=AssetScopeContract(
            tenant_id=task.tenant_id,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
        ),
        task_id=task.id,
        command_id=command.command_id,
        workflow_id=target.workflow_id,
        native_run_id=target.run_id,
        run_generation=target.run_generation,
        cancel_event_id=summary["cancel_event_id"],
        source_checksum=payload_checksum(
            [
                {c.key: _value(getattr(row, c.key)) for c in row.__mapper__.column_attrs}
                for row in (command, dispatch, *receipts)
            ]
        ),
    )


async def read_withdrawals(
    session: AsyncSession, task: Task, native: EvaluationCaseNativeSources
) -> tuple[HistoricalTaskWithdrawal, ...]:
    canceled = {r.target.run_id: r.target for r in native.runs if r.status == "canceled"}
    if not canceled:
        return ()
    rows = (
        await session.execute(
            select(TaskCommand, TemporalDispatchRecord, CommandReceipt)
            .join(
                TemporalDispatchRecord,
                and_(
                    TemporalDispatchRecord.tenant_id == TaskCommand.tenant_id,
                    TemporalDispatchRecord.command_id == TaskCommand.command_id,
                    TemporalDispatchRecord.target_id == TaskCommand.task_id,
                ),
            )
            .join(
                CommandReceipt,
                and_(
                    CommandReceipt.tenant_id == TaskCommand.tenant_id,
                    CommandReceipt.command_id == TaskCommand.command_id,
                ),
            )
            .where(
                TaskCommand.tenant_id == task.tenant_id,
                TaskCommand.task_id == task.id,
                TaskCommand.command_type == "cancel",
                TemporalDispatchRecord.kind == "update",
                TemporalDispatchRecord.status == "acknowledged",
            )
            .order_by(TaskCommand.command_id, CommandReceipt.receipt_sequence)
            .limit(1025)
            .execution_options(populate_existing=True)
        )
    ).all()
    if len(rows) > 1024:
        raise InvalidMutation("Withdrawal receipt inventory exceeds its complete bound")
    originals = []
    for _, group in groupby(rows, key=lambda row: row[0].command_id):
        entries = list(group)
        command, dispatch, last = entries[-1]
        target = canceled.get(last.run_id or "")
        if target and last.phase == "completed" and last.result_code == "cancel_requested":
            originals.append(
                original_withdrawal(task, target, command, dispatch, [r[2] for r in entries])
            )
    return tuple(originals)
