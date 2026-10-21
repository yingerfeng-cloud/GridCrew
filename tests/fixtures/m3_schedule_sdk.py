"""SDK/protobuf software port; never a Temporal Server, timer or native receipt."""

from typing import Any, cast

from gridcrew_temporal_workflows import DATA_CONVERTER
from temporalio.api.common.v1 import Memo
from temporalio.api.workflowservice.v1 import DescribeScheduleResponse
from temporalio.client import Client, Schedule, ScheduleDescription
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
        else:
            raise AssertionError("This software port only models declared state patches")
