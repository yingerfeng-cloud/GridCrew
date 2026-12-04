"""SDK/protobuf software port; never a Temporal Server, timer or native receipt."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

from google.protobuf.timestamp_pb2 import Timestamp
from gridcrew_temporal_workflows import DATA_CONVERTER
from temporalio.api.common.v1 import Memo, Payload, Payloads, WorkflowType
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import (
    HistoryEvent,
    WorkflowExecutionSignaledEventAttributes,
    WorkflowExecutionStartedEventAttributes,
)
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import (
    DescribeScheduleResponse,
    ListScheduleMatchingTimesResponse,
)
from temporalio.client import Client, Schedule, ScheduleDescription, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode


class ScheduleSdkPort:
    namespace = "software-schedule-sdk"
    identity = "declared-sdk-software-port"
    data_converter = DATA_CONVERTER

    def __init__(self) -> None:
        self.values: dict[str, DescribeScheduleResponse] = {}
        self.mutations: list[str] = []
        self.observations = 0
        self.lose_create_ack = False
        self.lose_update_ack = False
        self.lose_patch_ack = False
        self.histories: dict[str, list[HistoryEvent]] = {}
        self.runs: dict[str, str] = {}
        self.patches: list[Any] = []
        self.workflow_service = self

    async def create_schedule(
        self, identity: str, schedule: Schedule, *, memo: dict[str, object]
    ) -> None:
        from temporalio.client import ScheduleAlreadyRunningError

        if identity in self.values:
            raise ScheduleAlreadyRunningError()
        fields = {k: (await self.data_converter.encode([v]))[0] for k, v in memo.items()}
        self.values[identity] = DescribeScheduleResponse(
            schedule=await schedule._to_proto(cast(Client, self)),
            memo=Memo(fields=fields),
            conflict_token=b"software-conflict-1",
        )
        self.mutations.append("create")
        workflow_id = "temporal-sys-scheduler:" + identity
        run_id = str(uuid4())
        self.runs[workflow_id] = run_id
        time = Timestamp()
        time.FromDatetime(datetime.now(UTC))
        self.histories[workflow_id] = [
            HistoryEvent(
                event_id=1,
                event_time=time,
                event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
                workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(
                    workflow_id=workflow_id,
                    workflow_type=WorkflowType(name="temporal-sys-scheduler-workflow"),
                    task_queue=TaskQueue(name="temporal-sys-per-ns-tq"),
                    original_execution_run_id=run_id,
                    first_execution_run_id=run_id,
                    attempt=1,
                    memo=Memo(fields=fields),
                ),
            )
        ]
        if self.lose_create_ack:
            self.lose_create_ack = False
            raise RuntimeError("Explicit SDK create acknowledgement loss after application")

    def get_schedule_handle(self, identity: str) -> Any:
        port = self

        class Handle:
            async def describe(self) -> ScheduleDescription:
                port.observations += 1
                if identity not in port.values:
                    raise RPCError("Software Schedule not found", RPCStatusCode.NOT_FOUND, b"")
                return ScheduleDescription._from_proto(
                    identity, port.values[identity], port.data_converter
                )

            async def delete(self) -> None:
                port.mutations.append("delete")
                port.values.pop(identity, None)

        return Handle()

    def get_workflow_handle(self, identity: str, *, run_id: str | None = None) -> Any:
        port = self

        class Handle:
            async def describe(self, **args: Any) -> Any:
                if identity not in port.histories:
                    raise RPCError("Software history missing", RPCStatusCode.NOT_FOUND, b"")
                return SimpleNamespace(
                    id=identity,
                    namespace=port.namespace,
                    workflow_type="temporal-sys-scheduler-workflow",
                    task_queue="temporal-sys-per-ns-tq",
                    status=WorkflowExecutionStatus.RUNNING,
                    run_id=port.runs[identity],
                    raw_description=SimpleNamespace(
                        workflow_execution_info=SimpleNamespace(first_run_id=port.runs[identity])
                    ),
                )

            async def fetch_history_events(self, **args: Any) -> Any:
                if identity not in port.histories or run_id != port.runs[identity]:
                    raise RPCError("Software history missing", RPCStatusCode.NOT_FOUND, b"")
                for event in tuple(port.histories[identity]):
                    yield event

        return Handle()

    async def list_schedule_matching_times(self, request: Any, *, retry: bool) -> Any:
        assert retry and request.namespace == self.namespace
        # Explicit one-slot software response; actual native slot matching has a separate test.
        return ListScheduleMatchingTimesResponse(start_time=[request.start_time])

    async def update_schedule(self, request: Any, *, retry: bool) -> None:
        assert retry and request.namespace == self.namespace
        current = self.values[request.schedule_id]
        assert request.conflict_token == current.conflict_token
        current.schedule.CopyFrom(request.schedule)
        current.conflict_token = b"software-conflict-next"
        self.mutations.append("revise")
        if self.lose_update_ack:
            self.lose_update_ack = False
            raise RuntimeError("Explicit SDK revision acknowledgement loss after application")

    async def patch_schedule(self, request: Any, *, retry: bool) -> None:
        assert retry and request.namespace == self.namespace
        current = self.values[request.schedule_id]
        if request.patch.pause:
            current.schedule.state.paused = True
            current.schedule.state.notes = request.patch.pause
            self.mutations.append("pause")
        elif request.patch.unpause:
            current.schedule.state.paused = False
            current.schedule.state.notes = request.patch.unpause
            self.mutations.append("enable")
        elif request.patch.HasField("trigger_immediately"):
            self.mutations.append("trigger")
        elif request.patch.backfill_request:
            self.mutations.append("backfill")
        else:
            raise AssertionError("Unsupported software Schedule patch")
        self.patches.append(request)
        events = self.histories["temporal-sys-scheduler:" + request.schedule_id]
        time = Timestamp()
        time.FromDatetime(datetime.now(UTC))
        events.append(
            HistoryEvent(
                event_id=len(events) + 1,
                event_time=time,
                event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_SIGNALED,
                workflow_execution_signaled_event_attributes=WorkflowExecutionSignaledEventAttributes(
                    signal_name="patch",
                    identity=request.identity,
                    input=Payloads(
                        payloads=[
                            Payload(
                                metadata={
                                    "encoding": b"binary/protobuf",
                                    "messageType": b"temporal.api.schedule.v1.SchedulePatch",
                                },
                                data=request.patch.SerializeToString(),
                            )
                        ]
                    ),
                ),
            )
        )
        if self.lose_patch_ack:
            self.lose_patch_ack = False
            raise RuntimeError("Explicit SDK patch acknowledgement loss after native application")
