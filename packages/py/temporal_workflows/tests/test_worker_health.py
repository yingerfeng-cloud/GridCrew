"""Native protobuf poller predicate units, not execution/History evidence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from gridcrew_temporal_workflows.worker_health import has_recent_native_poller
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse


@pytest.mark.parametrize("age", [0, 60, 89, -4])
def test_current_own_poller_is_recent_and_other_identity_is_not_ours(age: int) -> None:
    stamp = Timestamp()
    stamp.FromDatetime(datetime.now(UTC) - timedelta(seconds=age))
    response = DescribeTaskQueueResponse(
        pollers=[PollerInfo(identity="owned", last_access_time=stamp)]
    )
    assert has_recent_native_poller(response)
    assert has_recent_native_poller(response, identity="owned")
    assert not has_recent_native_poller(response, identity="other-process")


@pytest.mark.parametrize("age", [91, 120, -10])
def test_stale_or_future_poller_is_not_readiness(age: int) -> None:
    stamp = Timestamp()
    stamp.FromDatetime(datetime.now(UTC) - timedelta(seconds=age))
    response = DescribeTaskQueueResponse(
        pollers=[PollerInfo(identity="owned", last_access_time=stamp)]
    )
    assert not has_recent_native_poller(response)


def test_absent_access_timestamp_and_absent_pollers_are_unknown_not_ready() -> None:
    assert not has_recent_native_poller(DescribeTaskQueueResponse())
    assert not has_recent_native_poller(
        DescribeTaskQueueResponse(pollers=[PollerInfo(identity="owned")])
    )
