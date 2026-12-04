"""Read-only, on-demand comparison with the Temporal Schedule authority."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from gridcrew_application import ScheduleRecord
from gridcrew_contracts import ScheduleSyncView, ScheduleWorkflowInput
from gridcrew_contracts.schedules import FormalScheduleTaskTemplate
from gridcrew_temporal_workflows import SCHEDULE_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from gridcrew_temporal_workflows.schedule_spec import (
    temporal_schedule_policy,
    temporal_schedule_spec,
)
from temporalio.api.common.v1 import Payload
from temporalio.client import Client, ScheduleActionStartWorkflow
from temporalio.service import RPCError, RPCStatusCode


async def inspect_schedule_sync(record: ScheduleRecord, client: Client | None) -> ScheduleSyncView:
    observed_at = datetime.now(UTC)
    if client is None:
        return _view(record, "unknown", None, None, observed_at, ["temporal_unavailable"])
    try:
        description = await asyncio.wait_for(
            client.get_schedule_handle(record.temporal_schedule_id).describe(), timeout=10
        )
    except RPCError as error:
        if error.status is RPCStatusCode.NOT_FOUND:
            return _view(
                record,
                "current" if record.status == "deleted" else "drifted",
                "absent",
                None,
                observed_at,
                [] if record.status == "deleted" else ["temporal_schedule_missing"],
            )
        return _view(record, "unknown", None, None, observed_at, ["temporal_query_failed"])
    except TimeoutError:
        return _view(record, "unknown", None, None, observed_at, ["temporal_query_timed_out"])
    temporal_status = "paused" if description.schedule.state.paused else "enabled"
    differences: list[str] = []
    if record.status == "deleted":
        differences.append("temporal_schedule_still_exists")
    elif temporal_status != record.status:
        differences.append("state")
    memo = dict(await description.memo())
    if (
        description.id != record.temporal_schedule_id
        or memo.get("gridcrew_tenant_id") != str(record.tenant_id)
        or memo.get("gridcrew_schedule_id") != str(record.id)
        or memo.get("gridcrew_payload_hash") != record.create_payload_hash
    ):
        differences.append("identity")
    temporal_revision: int | None = None
    action = description.schedule.action
    if (
        not isinstance(action, ScheduleActionStartWorkflow)
        or action.workflow != SCHEDULE_WORKFLOW_NAME
        or action.id != f"{record.temporal_schedule_id}-occurrence"
        or action.task_queue != TASK_WORKFLOW_TASK_QUEUE
        or len(action.args) != 1
        or not isinstance(action.args[0], Payload)
    ):
        differences.append("action")
    else:
        try:
            decoded = (
                await client.data_converter.decode([action.args[0]], [ScheduleWorkflowInput])
            )[0]
            workflow_input = ScheduleWorkflowInput.model_validate(decoded)
        except (IndexError, TypeError, ValueError):
            differences.append("action_input")
        else:
            temporal_revision = workflow_input.revision
            expected_input_version = (
                2 if isinstance(record.task_template, FormalScheduleTaskTemplate) else 1
            )
            if workflow_input.schema_version != expected_input_version:
                differences.append("action_input_version")
            if (
                workflow_input.tenant_id != record.tenant_id
                or workflow_input.schedule_id != record.id
                or workflow_input.revision != record.current_revision
            ):
                differences.append("revision_or_scope")
    if description.schedule.spec._to_proto() != temporal_schedule_spec(record.spec)._to_proto():
        differences.append("spec")
    if description.schedule.policy != temporal_schedule_policy(record.spec):
        differences.append("policy")
    status = (
        record.temporal_sync_status
        if record.temporal_sync_status in {"pending", "unknown"}
        else "drifted"
        if differences
        else "current"
    )
    return _view(record, status, temporal_status, temporal_revision, observed_at, differences)


def _view(
    record: ScheduleRecord,
    status: str,
    temporal_status: str | None,
    temporal_revision: int | None,
    observed_at: datetime,
    differences: list[str],
) -> ScheduleSyncView:
    return ScheduleSyncView.model_validate(
        {
            "schedule_id": record.id,
            "status": status,
            "binding_status": record.status,
            "temporal_status": temporal_status,
            "binding_revision": record.current_revision,
            "temporal_revision": temporal_revision,
            "observed_at": observed_at,
            "differences": differences,
        }
    )
