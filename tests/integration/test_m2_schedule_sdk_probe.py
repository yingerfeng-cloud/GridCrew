"""Pinned real Temporal Server Schedule semantics needed by M2 S4."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from typing import TypedDict
from uuid import uuid4

import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from gridcrew_contracts import ScheduleSpecInput
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_dispatcher.schedule_spec import temporal_schedule_spec
from temporalio import workflow
from temporalio.api.enums.v1 import ScheduleOverlapPolicy as ProtoScheduleOverlapPolicy
from temporalio.api.schedule.v1 import SchedulePatch, TriggerImmediatelyRequest
from temporalio.api.workflowservice.v1 import (
    ListScheduleMatchingTimesRequest,
    PatchScheduleRequest,
)
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionExecutionStartWorkflow,
    ScheduleActionStartWorkflow,
    ScheduleBackfill,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleState,
)
from temporalio.common import SearchAttributeKey
from temporalio.worker import Worker


class _CreatePausedArgs(TypedDict):
    temporal_schedule_id: str
    tenant_id: str
    schedule_id: str
    revision: int
    spec: ScheduleSpecInput
    payload_hash: str


@workflow.defn(name="GridCrewS4ScheduleProbeWorkflow")
class ScheduleProbeWorkflow:
    @workflow.run
    async def run(self) -> dict[str, str | None]:
        info = workflow.info()
        scheduled_by = info.typed_search_attributes.get(
            SearchAttributeKey.for_keyword("TemporalScheduledById")
        )
        scheduled_at = info.typed_search_attributes.get(
            SearchAttributeKey.for_datetime("TemporalScheduledStartTime")
        )
        return {
            "workflow_id": info.workflow_id,
            "scheduled_by": scheduled_by,
            "scheduled_at": scheduled_at.isoformat() if scheduled_at else None,
        }


@pytest.mark.integration
async def test_real_paused_schedule_create_verifies_uncertain_replay_and_identity() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-create-{uuid4().hex}"
    owner = TemporalScheduleClient(client)
    tenant_id = str(uuid4())
    binding_id = str(uuid4())
    spec = ScheduleSpecInput.model_validate(
        {
            "timing": {"kind": "daily", "hour": 9, "minute": 30},
            "time_zone": "Asia/Shanghai",
            "overlap_policy": "skip",
            "catchup_window_seconds": 300,
            "max_backfill_occurrences": 5,
        }
    )
    arguments: _CreatePausedArgs = {
        "temporal_schedule_id": schedule_id,
        "tenant_id": tenant_id,
        "schedule_id": binding_id,
        "revision": 1,
        "spec": spec,
        "payload_hash": "a" * 64,
    }
    try:
        await owner.create_paused(**arguments)
        await owner.create_paused(**arguments)
        description = await client.get_schedule_handle(schedule_id).describe()
        assert description.schedule.state.paused
        assert description.info.num_actions == 0
        with pytest.raises(ValueError, match="identity"):
            await owner.create_paused(
                temporal_schedule_id=schedule_id,
                tenant_id=tenant_id,
                schedule_id=binding_id,
                revision=1,
                spec=spec,
                payload_hash="b" * 64,
            )
    finally:
        await client.get_schedule_handle(schedule_id).delete()


@workflow.defn(name="GridCrewS4BlockingScheduleProbeWorkflow")
class BlockingScheduleProbeWorkflow:
    def __init__(self) -> None:
        self._released = False

    @workflow.run
    async def run(self) -> str:
        await workflow.wait_condition(lambda: self._released)
        return "released"

    @workflow.signal
    def release(self) -> None:
        self._released = True


@pytest.mark.integration
async def test_real_schedule_paused_manual_trigger_has_stable_source_metadata() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-probe-{uuid4().hex}"
    queue = f"gridcrew.s4.probe.{uuid4().hex}"
    async with Worker(client, task_queue=queue, workflows=[ScheduleProbeWorkflow]):
        handle = await client.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    ScheduleProbeWorkflow.run,
                    id=f"{schedule_id}-occurrence",
                    task_queue=queue,
                ),
                spec=ScheduleSpec(
                    intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))],
                    start_at=datetime.now(UTC) + timedelta(days=1),
                    time_zone_name="UTC",
                ),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(minutes=5),
                ),
                state=ScheduleState(paused=True, note="S4 probe starts paused"),
            ),
        )
        try:
            initial = await handle.describe()
            assert initial.schedule.state.paused
            assert initial.info.num_actions == 0
            await handle.trigger()
            for _ in range(100):
                description = await handle.describe()
                if description.info.recent_actions:
                    break
                await asyncio.sleep(0.1)
            assert len(description.info.recent_actions) == 1
            action = description.info.recent_actions[0]
            assert isinstance(action.action, ScheduleActionExecutionStartWorkflow)
            result = await asyncio.wait_for(
                client.get_workflow_handle(action.action.workflow_id).result(), timeout=20
            )
            assert result["workflow_id"] == action.action.workflow_id
            assert result["scheduled_by"] == schedule_id
            assert result["scheduled_at"] is not None
            assert abs(datetime.fromisoformat(result["scheduled_at"]) - action.scheduled_at) < (
                timedelta(seconds=1)
            )
            await handle.trigger()
            for _ in range(100):
                description = await handle.describe()
                if len(description.info.recent_actions) >= 2:
                    break
                await asyncio.sleep(0.1)
            assert len(description.info.recent_actions) == 2
            later = description.info.recent_actions[-1]
            assert isinstance(later.action, ScheduleActionExecutionStartWorkflow)
            assert later.action.first_execution_run_id != action.action.first_execution_run_id
            assert later.scheduled_at != action.scheduled_at
            later_result = await asyncio.wait_for(
                client.get_workflow_handle(
                    later.action.workflow_id,
                    run_id=later.action.first_execution_run_id,
                ).result(),
                timeout=20,
            )
            assert later_result["scheduled_by"] == schedule_id
            assert (await handle.describe()).schedule.state.paused
        finally:
            await handle.delete()


@pytest.mark.integration
async def test_real_schedule_patch_request_id_deduplicates_uncertain_trigger() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-probe-{uuid4().hex}"
    queue = f"gridcrew.s4.probe.{uuid4().hex}"
    async with Worker(client, task_queue=queue, workflows=[ScheduleProbeWorkflow]):
        handle = await client.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    ScheduleProbeWorkflow.run,
                    id=f"{schedule_id}-occurrence",
                    task_queue=queue,
                ),
                spec=ScheduleSpec(
                    intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))],
                    start_at=datetime.now(UTC) + timedelta(days=1),
                    time_zone_name="UTC",
                ),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(minutes=5),
                ),
                state=ScheduleState(paused=True),
            ),
        )
        try:
            manual_nominal_at = datetime.now(UTC).replace(microsecond=654321)
            manual_timestamp = Timestamp()
            manual_timestamp.FromDatetime(manual_nominal_at)
            request = PatchScheduleRequest(
                namespace=client.namespace,
                schedule_id=schedule_id,
                patch=SchedulePatch(
                    trigger_immediately=TriggerImmediatelyRequest(
                        overlap_policy=ProtoScheduleOverlapPolicy.SCHEDULE_OVERLAP_POLICY_SKIP,
                        scheduled_time=manual_timestamp,
                    ),
                ),
                identity=client.identity,
                request_id=str(uuid4()),
            )
            await client.workflow_service.patch_schedule(request, retry=True)
            await client.workflow_service.patch_schedule(request, retry=True)
            for _ in range(100):
                description = await handle.describe()
                if description.info.num_actions:
                    break
                await asyncio.sleep(0.1)
            assert description.info.num_actions == 1
            assert len(description.info.recent_actions) == 1
            assert description.info.recent_actions[0].scheduled_at == manual_nominal_at
            action = description.info.recent_actions[0].action
            assert isinstance(action, ScheduleActionExecutionStartWorkflow)
            history = await client.get_workflow_handle(
                action.workflow_id, run_id=action.first_execution_run_id
            ).fetch_history()
            started = history.events[0].workflow_execution_started_event_attributes
            raw_start_time = started.search_attributes.indexed_fields["TemporalScheduledStartTime"]
            assert json.loads(raw_start_time.data) == manual_nominal_at.replace(
                microsecond=0
            ).isoformat().replace("+00:00", "Z")
            raw_schedule_id = started.search_attributes.indexed_fields["TemporalScheduledById"]
            assert json.loads(raw_schedule_id.data) == schedule_id
            assert started.first_execution_run_id == action.first_execution_run_id
        finally:
            await handle.delete()


@pytest.mark.integration
async def test_real_schedule_same_window_backfill_preserves_nominal_occurrence_time() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-probe-{uuid4().hex}"
    queue = f"gridcrew.s4.probe.{uuid4().hex}"
    nominal_time = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=2)
    async with Worker(client, task_queue=queue, workflows=[ScheduleProbeWorkflow]):
        handle = await client.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    ScheduleProbeWorkflow.run,
                    id=f"{schedule_id}-occurrence",
                    task_queue=queue,
                ),
                spec=ScheduleSpec(
                    intervals=[ScheduleIntervalSpec(every=timedelta(minutes=1))],
                    start_at=nominal_time,
                    end_at=nominal_time + timedelta(minutes=5),
                    time_zone_name="UTC",
                ),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(minutes=5),
                ),
                state=ScheduleState(paused=True),
            ),
        )
        try:
            backfill = ScheduleBackfill(
                start_at=nominal_time - timedelta(seconds=1),
                end_at=nominal_time + timedelta(seconds=1),
            )
            await handle.backfill(backfill)
            for _ in range(100):
                description = await handle.describe()
                if description.info.num_actions:
                    break
                await asyncio.sleep(0.1)
            assert description.info.num_actions == 1
            first = description.info.recent_actions[-1]
            assert first.scheduled_at == nominal_time
            assert isinstance(first.action, ScheduleActionExecutionStartWorkflow)
            await client.get_workflow_handle(
                first.action.workflow_id,
                run_id=first.action.first_execution_run_id,
            ).result()
            await handle.backfill(backfill)
            for _ in range(100):
                description = await handle.describe()
                if description.info.num_actions >= 2:
                    break
                await asyncio.sleep(0.1)
            assert description.info.num_actions == 2
            second = description.info.recent_actions[-1]
            assert second.scheduled_at == nominal_time
            assert isinstance(second.action, ScheduleActionExecutionStartWorkflow)
            assert second.action.first_execution_run_id != first.action.first_execution_run_id
        finally:
            await handle.delete()


@pytest.mark.integration
async def test_real_schedule_periodic_action_uses_nominal_whole_second() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-probe-{uuid4().hex}"
    queue = f"gridcrew.s4.probe.{uuid4().hex}"
    now = datetime.now(UTC)
    async with Worker(client, task_queue=queue, workflows=[ScheduleProbeWorkflow]):
        handle = await client.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    ScheduleProbeWorkflow.run,
                    id=f"{schedule_id}-occurrence",
                    task_queue=queue,
                ),
                spec=ScheduleSpec(
                    intervals=[ScheduleIntervalSpec(every=timedelta(seconds=2))],
                    start_at=now + timedelta(seconds=1),
                    end_at=now + timedelta(seconds=7),
                    time_zone_name="UTC",
                ),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(minutes=5),
                ),
                state=ScheduleState(paused=False),
            ),
        )
        try:
            for _ in range(100):
                description = await handle.describe()
                if description.info.num_actions:
                    break
                await asyncio.sleep(0.1)
            assert description.info.num_actions >= 1
            action = description.info.recent_actions[0]
            assert action.scheduled_at.microsecond == 0
            assert isinstance(action.action, ScheduleActionExecutionStartWorkflow)
            result = await client.get_workflow_handle(
                action.action.workflow_id,
                run_id=action.action.first_execution_run_id,
            ).result()
            assert datetime.fromisoformat(result["scheduled_at"]) == action.scheduled_at
        finally:
            await handle.delete()


@pytest.mark.integration
async def test_real_schedule_recent_actions_are_bounded_to_ten() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-probe-{uuid4().hex}"
    queue = f"gridcrew.s4.probe.{uuid4().hex}"
    async with Worker(client, task_queue=queue, workflows=[ScheduleProbeWorkflow]):
        handle = await client.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    ScheduleProbeWorkflow.run,
                    id=f"{schedule_id}-occurrence",
                    task_queue=queue,
                ),
                spec=ScheduleSpec(
                    intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))],
                    start_at=datetime.now(UTC) + timedelta(days=1),
                    time_zone_name="UTC",
                ),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(minutes=5),
                ),
                state=ScheduleState(paused=True),
            ),
        )
        try:
            for count in range(1, 12):
                await handle.trigger()
                for _ in range(100):
                    description = await handle.describe()
                    if description.info.num_actions >= count:
                        break
                    await asyncio.sleep(0.1)
                assert description.info.num_actions == count
                last = description.info.recent_actions[-1]
                assert isinstance(last.action, ScheduleActionExecutionStartWorkflow)
                await client.get_workflow_handle(
                    last.action.workflow_id,
                    run_id=last.action.first_execution_run_id,
                ).result()
            assert len(description.info.recent_actions) == 10
            assert description.info.recent_actions[0] != description.info.recent_actions[-1]
        finally:
            await handle.delete()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("overlap_policy", "expected_actions"),
    [
        (ScheduleOverlapPolicy.SKIP, 1),
        (ScheduleOverlapPolicy.BUFFER_ONE, 2),
    ],
)
async def test_real_schedule_overlap_policy_controls_waiting_action(
    overlap_policy: ScheduleOverlapPolicy, expected_actions: int
) -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-probe-{uuid4().hex}"
    queue = f"gridcrew.s4.probe.{uuid4().hex}"
    async with Worker(client, task_queue=queue, workflows=[BlockingScheduleProbeWorkflow]):
        handle = await client.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    BlockingScheduleProbeWorkflow.run,
                    id=f"{schedule_id}-occurrence",
                    task_queue=queue,
                ),
                spec=ScheduleSpec(
                    intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))],
                    start_at=datetime.now(UTC) + timedelta(days=1),
                    time_zone_name="UTC",
                ),
                policy=SchedulePolicy(
                    overlap=overlap_policy,
                    catchup_window=timedelta(minutes=5),
                ),
                state=ScheduleState(paused=True),
            ),
        )
        try:
            await handle.trigger()
            for _ in range(100):
                description = await handle.describe()
                if description.info.running_actions:
                    break
                await asyncio.sleep(0.1)
            assert len(description.info.running_actions) == 1
            first = description.info.running_actions[0]
            assert isinstance(first, ScheduleActionExecutionStartWorkflow)
            await handle.trigger()
            if overlap_policy == ScheduleOverlapPolicy.SKIP:
                for _ in range(100):
                    description = await handle.describe()
                    if description.info.num_actions_skipped_overlap:
                        break
                    await asyncio.sleep(0.1)
                assert description.info.num_actions_skipped_overlap >= 1
            first_handle = client.get_workflow_handle(
                first.workflow_id,
                run_id=first.first_execution_run_id,
            )
            await first_handle.signal(BlockingScheduleProbeWorkflow.release)
            assert await first_handle.result() == "released"
            for _ in range(100):
                description = await handle.describe()
                if description.info.num_actions == expected_actions:
                    break
                await asyncio.sleep(0.1)
            assert description.info.num_actions == expected_actions
            if expected_actions == 2:
                second = description.info.recent_actions[-1].action
                assert isinstance(second, ScheduleActionExecutionStartWorkflow)
                assert second.first_execution_run_id != first.first_execution_run_id
                second_handle = client.get_workflow_handle(
                    second.workflow_id,
                    run_id=second.first_execution_run_id,
                )
                await second_handle.signal(BlockingScheduleProbeWorkflow.release)
                assert await second_handle.result() == "released"
        finally:
            await handle.delete()


@pytest.mark.integration
async def test_real_daily_calendar_preserves_local_time_across_dst() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-probe-{uuid4().hex}"
    start = Timestamp()
    start.FromDatetime(datetime(2026, 10, 31, tzinfo=UTC))
    end = Timestamp()
    end.FromDatetime(datetime(2026, 11, 3, tzinfo=UTC))
    handle = await client.create_schedule(
        schedule_id,
        Schedule(
            action=ScheduleActionStartWorkflow(
                ScheduleProbeWorkflow.run,
                id=f"{schedule_id}-occurrence",
                task_queue=f"gridcrew.s4.probe.{uuid4().hex}",
            ),
            spec=temporal_schedule_spec(
                ScheduleSpecInput.model_validate(
                    {
                        "timing": {"kind": "daily", "hour": 9, "minute": 30},
                        "time_zone": "America/New_York",
                    }
                )
            ),
            policy=SchedulePolicy(
                overlap=ScheduleOverlapPolicy.SKIP,
                catchup_window=timedelta(minutes=5),
            ),
            state=ScheduleState(paused=True),
        ),
    )
    try:
        response = await client.workflow_service.list_schedule_matching_times(
            ListScheduleMatchingTimesRequest(
                namespace=client.namespace,
                schedule_id=schedule_id,
                start_time=start,
                end_time=end,
            )
        )
        times = [item.ToDatetime(tzinfo=UTC) for item in response.start_time]
        assert times == [
            datetime(2026, 10, 31, 13, 30, tzinfo=UTC),
            datetime(2026, 11, 1, 14, 30, tzinfo=UTC),
            datetime(2026, 11, 2, 14, 30, tzinfo=UTC),
        ]
    finally:
        await handle.delete()


@pytest.mark.integration
async def test_real_interval_slots_use_epoch_phase_for_manual_identity_gap() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.skip("a pinned real Temporal Server address is required")
    client = await Client.connect(address)
    schedule_id = f"gc-s4-probe-{uuid4().hex}"
    start_at = datetime(2026, 9, 24, tzinfo=UTC)
    end_at = start_at + timedelta(minutes=5)
    start = Timestamp()
    start.FromDatetime(start_at)
    end = Timestamp()
    end.FromDatetime(end_at)
    handle = await client.create_schedule(
        schedule_id,
        Schedule(
            action=ScheduleActionStartWorkflow(
                ScheduleProbeWorkflow.run,
                id=f"{schedule_id}-occurrence",
                task_queue=f"gridcrew.s4.probe.{uuid4().hex}",
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(seconds=61))],
                time_zone_name="UTC",
            ),
            policy=SchedulePolicy(
                overlap=ScheduleOverlapPolicy.SKIP,
                catchup_window=timedelta(minutes=5),
            ),
            state=ScheduleState(paused=True),
        ),
    )
    try:
        response = await client.workflow_service.list_schedule_matching_times(
            ListScheduleMatchingTimesRequest(
                namespace=client.namespace,
                schedule_id=schedule_id,
                start_time=start,
                end_time=end,
            )
        )
        times = [item.ToDatetime(tzinfo=UTC) for item in response.start_time]
        assert len(times) >= 4
        assert all(item.microsecond == 0 for item in times)
        assert all(int(item.timestamp()) % 61 == 0 for item in times)
    finally:
        await handle.delete()
