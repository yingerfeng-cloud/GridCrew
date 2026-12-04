"""Protobuf wire operations for the immutable native evaluation evidence."""

from collections.abc import Iterable
from typing import Literal

from temporalio.api.common.v1 import Payloads, WorkflowExecution
from temporalio.api.enums.v1 import TaskQueueKind, TaskQueueType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse
from temporalio.contrib.pydantic import pydantic_data_converter


class TemporalHistoryWire:
    @staticmethod
    def event(data: bytes) -> HistoryEvent:
        return HistoryEvent.FromString(data)

    @staticmethod
    def payloads(value: object) -> Payloads:
        return Payloads(payloads=pydantic_data_converter.payload_converter.to_payloads([value]))

    @staticmethod
    def execution(*, workflow_id: str, run_id: str) -> WorkflowExecution:
        return WorkflowExecution(workflow_id=workflow_id, run_id=run_id)

    @staticmethod
    def is_sticky_queue(kind: int) -> bool:
        return kind == TaskQueueKind.TASK_QUEUE_KIND_STICKY

    @staticmethod
    def queue_type(kind: int) -> Literal["workflow", "activity"]:
        if kind == TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW:
            return "workflow"
        if kind == TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY:
            return "activity"
        raise KeyError(kind)

    @staticmethod
    def pollers(data: bytes) -> Iterable[PollerInfo]:
        return DescribeTaskQueueResponse.FromString(data).pollers
