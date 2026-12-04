"""Bounded, read-only receipt adapter for the locked native Schedule implementation.

This observes acceptance of an original patch, never Task creation or completion.
Unsupported/missing history stays unknown; absence does not prove non-execution.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

from google.protobuf.message import DecodeError
from google.protobuf.timestamp_pb2 import Timestamp
from gridcrew_contracts import ScheduleSpecInput
from temporalio.api.enums.v1 import ScheduleOverlapPolicy
from temporalio.api.history.v1 import HistoryEvent
from temporalio.api.schedule.v1 import BackfillRequest, SchedulePatch, TriggerImmediatelyRequest
from temporalio.client import Client, WorkflowExecutionStatus

MAX_RUNS = 8
MAX_EVENTS = 8192
MAX_BYTES = 8 * 1024 * 1024


def trigger_patch(nominal_at: datetime) -> SchedulePatch:
    if nominal_at.tzinfo is None or nominal_at.microsecond != 0:
        raise ValueError("manual Schedule occurrence must have a unique whole-second identity")
    time = Timestamp()
    time.FromDatetime(nominal_at.astimezone(UTC))
    return SchedulePatch(trigger_immediately=TriggerImmediatelyRequest(scheduled_time=time))


def backfill_patch(spec: ScheduleSpecInput, start_at: datetime, end_at: datetime) -> SchedulePatch:
    if start_at.tzinfo is None or end_at.tzinfo is None or end_at <= start_at:
        raise ValueError("backfill window is invalid")
    start, end = Timestamp(), Timestamp()
    start.FromDatetime(start_at.astimezone(UTC))
    end.FromDatetime(end_at.astimezone(UTC))
    return SchedulePatch(
        backfill_request=[
            BackfillRequest(
                start_time=start,
                end_time=end,
                overlap_policy=ScheduleOverlapPolicy.SCHEDULE_OVERLAP_POLICY_SKIP
                if spec.overlap_policy == "skip"
                else ScheduleOverlapPolicy.SCHEDULE_OVERLAP_POLICY_BUFFER_ONE,
            )
        ]
    )


def patch_identity(request_id: str) -> str:
    """Technical transport identity; business actors remain in the original command."""
    if str(UUID(request_id)) != request_id:
        raise ValueError("Schedule receipt requires its original canonical command UUID")
    return f"gridcrew-schedule-patch-v1/{request_id}"


async def observe_patch(
    client: Client,
    *,
    temporal_schedule_id: str,
    tenant_id: str,
    schedule_id: str,
    create_payload_hash: str,
    request_id: str,
    expected: SchedulePatch,
) -> bool:
    async with asyncio.timeout(20):
        return await _observe_patch(
            client,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=create_payload_hash,
            request_id=request_id,
            expected=expected,
        )


async def _observe_patch(
    client: Client,
    *,
    temporal_schedule_id: str,
    tenant_id: str,
    schedule_id: str,
    create_payload_hash: str,
    request_id: str,
    expected: SchedulePatch,
) -> bool:
    identity = patch_identity(request_id)
    workflow_id = f"temporal-sys-scheduler:{temporal_schedule_id}"
    description = await client.get_workflow_handle(workflow_id).describe(
        rpc_timeout=timedelta(seconds=5)
    )
    if (
        description.id != workflow_id
        or description.namespace != client.namespace
        or description.workflow_type != "temporal-sys-scheduler-workflow"
        or description.task_queue != "temporal-sys-per-ns-tq"
    ):
        raise ValueError("Native Schedule receipt has another execution identity")
    if description.status != WorkflowExecutionStatus.RUNNING:
        raise RuntimeError("Native Schedule receipt execution is unavailable")
    run_id = description.run_id
    first_run = description.raw_description.workflow_execution_info.first_run_id
    if not first_run:
        raise RuntimeError("Native Schedule receipt chain is unsupported")
    seen: set[str] = set()
    total_events = total_bytes = 0
    successor: str | None = None
    successor_start: tuple[int, int] | None = None
    for _ in range(MAX_RUNS):
        if str(UUID(run_id)) != run_id or run_id in seen:
            raise ValueError("Native Schedule receipt has an invalid run chain")
        seen.add(run_id)
        events: list[HistoryEvent] = []
        async for event in client.get_workflow_handle(
            workflow_id, run_id=run_id
        ).fetch_history_events(page_size=128, rpc_timeout=timedelta(seconds=5)):
            total_events += 1
            total_bytes += event.ByteSize()
            if total_events > MAX_EVENTS or total_bytes > MAX_BYTES:
                raise RuntimeError("Native Schedule receipt exceeds the bounded history window")
            if event.event_id != len(events) + 1 or not event.HasField("event_time"):
                raise ValueError("Native Schedule receipt history is incomplete")
            if events and (event.event_time.seconds, event.event_time.nanos) < (
                events[-1].event_time.seconds,
                events[-1].event_time.nanos,
            ):
                raise ValueError("Native Schedule receipt history time has drifted")
            events.append(event)
        if not events or not events[0].HasField("workflow_execution_started_event_attributes"):
            raise RuntimeError("Native Schedule receipt start is unavailable")
        start = events[0].workflow_execution_started_event_attributes
        if (
            start.workflow_id != workflow_id
            or start.workflow_type.name != "temporal-sys-scheduler-workflow"
            or start.task_queue.name != "temporal-sys-per-ns-tq"
            or start.original_execution_run_id != run_id
            or start.first_execution_run_id != first_run
            or start.attempt != 1
            or start.parent_workflow_execution.workflow_id
            or start.cron_schedule
        ):
            raise ValueError("Native Schedule receipt start or chain has drifted")
        for key, value in (
            ("gridcrew_tenant_id", tenant_id),
            ("gridcrew_schedule_id", schedule_id),
            ("gridcrew_payload_hash", create_payload_hash),
        ):
            if key not in start.memo.fields:
                raise ValueError("Native Schedule receipt scope is missing")
            actual = await client.data_converter.decode([start.memo.fields[key]])
            if actual != [value]:
                raise ValueError("Native Schedule receipt belongs to another original scope")
        if successor is not None:
            if (
                not events[-1].HasField("workflow_execution_continued_as_new_event_attributes")
                or events[
                    -1
                ].workflow_execution_continued_as_new_event_attributes.new_execution_run_id
                != successor
            ):
                raise ValueError(
                    "Native Schedule receipt predecessor does not confirm its successor"
                )
            if (
                successor_start is None
                or (
                    events[-1].event_time.seconds,
                    events[-1].event_time.nanos,
                )
                > successor_start
            ):
                raise ValueError("Native Schedule receipt continuation time has drifted")
        previous = start.continued_execution_run_id
        if (not previous and run_id != first_run) or (previous and run_id == first_run):
            raise ValueError("Native Schedule receipt root differs from its original chain")
        if previous and (str(UUID(previous)) != previous or previous in seen):
            raise ValueError("Native Schedule receipt predecessor is invalid")
        found = False
        for event in events:
            if not event.HasField("workflow_execution_signaled_event_attributes"):
                continue
            signal = event.workflow_execution_signaled_event_attributes
            if signal.identity != identity:
                continue
            if (
                signal.signal_name != "patch"
                or len(signal.input.payloads) != 1
                or signal.external_workflow_execution.workflow_id
            ):
                raise ValueError("Native Schedule original command has another signal")
            payload = signal.input.payloads[0]
            if dict(payload.metadata) != {
                "encoding": b"binary/protobuf",
                "messageType": b"temporal.api.schedule.v1.SchedulePatch",
            }:
                raise ValueError("Native Schedule original command has another encoding")
            try:
                actual_patch = SchedulePatch.FromString(payload.data)
            except DecodeError as error:
                raise ValueError("Native Schedule original patch is corrupt") from error
            if actual_patch != expected:
                raise ValueError("Native Schedule original command payload differs")
            found = True
        if found:
            return True
        if not previous:
            return False
        successor_start = (events[0].event_time.seconds, events[0].event_time.nanos)
        successor, run_id = run_id, previous
    raise RuntimeError("Native Schedule receipt exceeds the bounded run window")
