"""Bind SDK worker stamps to the native queue response retained by registration."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from google.protobuf.message import DecodeError
from gridcrew_contracts.evaluation_history_member_claims import HistoryWorkerPoller
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse

from gridcrew_application import InvalidMutation


def registered_pollers(
    payload: Mapping[str, Any], raw: bytes, *, workers: set[str]
) -> tuple[HistoryWorkerPoller, ...]:
    """Only a fresh server row for an independently observed worker can supply its build."""
    kinds: dict[int, Literal["workflow", "activity"]] = {
        TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW: "workflow",
        TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY: "activity",
    }
    try:
        if len(raw) > 65536 or type(payload["queue_type"]) is not int:
            raise ValueError
        kind = kinds[payload["queue_type"]]
        queue = payload["queue"]
        if not isinstance(queue, str) or not queue or len(queue) > 512:
            raise ValueError
        moment = datetime.fromisoformat(payload["observed_at"])
        response = DescribeTaskQueueResponse.FromString(raw)
        if moment.tzinfo is None or not 1 <= len(response.pollers) <= 256:
            raise ValueError
        result = []
        for poller in response.pollers:
            if poller.identity not in workers or not poller.HasField("last_access_time"):
                continue
            age = (moment - poller.last_access_time.ToDatetime(tzinfo=UTC)).total_seconds()
            build = poller.worker_version_capabilities.build_id
            if -5 <= age <= 90 and build:
                result.append(
                    HistoryWorkerPoller(
                        task_queue=queue, queue_type=kind, identity=poller.identity, build_id=build
                    )
                )
        return tuple(result)
    except (DecodeError, KeyError, OverflowError, TypeError, ValueError) as error:
        raise InvalidMutation("Registered native queue response is invalid") from error
