"""Declared protobuf vectors for the bounded reader; actual server proof is separate."""

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from gridcrew_dispatcher import schedule_receipts
from gridcrew_dispatcher.schedule_receipts import observe_patch, patch_identity, trigger_patch
from gridcrew_temporal_workflows import DATA_CONVERTER
from temporalio.api.common.v1 import Memo, Payload, Payloads, WorkflowType
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import (
    HistoryEvent,
    WorkflowExecutionContinuedAsNewEventAttributes,
    WorkflowExecutionSignaledEventAttributes,
    WorkflowExecutionStartedEventAttributes,
)
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.client import Client, WorkflowExecutionStatus


class HistoryPort:
    namespace = "software-history-scope"
    data_converter = DATA_CONVERTER

    def __init__(self) -> None:
        self.root = self.current = str(uuid4())
        self.workflow_id = "temporal-sys-scheduler:owned-software-schedule"
        self.command_id = str(uuid4())
        self.history: dict[str, list[HistoryEvent]] = {}
        self.reads: list[str] = []
        self.description = SimpleNamespace(
            id=self.workflow_id,
            namespace=self.namespace,
            workflow_type="temporal-sys-scheduler-workflow",
            task_queue="temporal-sys-per-ns-tq",
            status=WorkflowExecutionStatus.RUNNING,
            run_id=self.current,
            raw_description=SimpleNamespace(
                workflow_execution_info=SimpleNamespace(first_run_id=self.root)
            ),
        )
        self.patch = trigger_patch(datetime(2026, 10, 21, 8, 1, 11, tzinfo=UTC))

    def get_workflow_handle(self, identity: str, *, run_id: str | None = None) -> Any:
        assert identity == self.workflow_id
        port = self

        class Handle:
            async def describe(self, **kwargs: Any) -> Any:
                return port.description

            async def fetch_history_events(self, **kwargs: Any) -> Any:
                assert kwargs["page_size"] == 128
                assert run_id is not None
                port.reads.append(run_id)
                if run_id not in port.history:
                    raise RuntimeError("Explicit retained history unavailable")
                for event in port.history[run_id]:
                    yield event

        return Handle()

    async def start(self, run_id: str, previous: str = "", *, offset: int = 0) -> HistoryEvent:
        fields = {
            k: (await DATA_CONVERTER.encode([v]))[0]
            for k, v in {
                "gridcrew_tenant_id": "software-tenant",
                "gridcrew_schedule_id": "software-schedule",
                "gridcrew_payload_hash": "a" * 64,
            }.items()
        }
        return HistoryEvent(
            event_id=1,
            event_time=Timestamp(seconds=1_000_000 + offset),
            event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
            workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(
                workflow_id=self.workflow_id,
                workflow_type=WorkflowType(name="temporal-sys-scheduler-workflow"),
                task_queue=TaskQueue(name="temporal-sys-per-ns-tq"),
                original_execution_run_id=run_id,
                first_execution_run_id=self.root,
                continued_execution_run_id=previous,
                attempt=1,
                memo=Memo(fields=fields),
            ),
        )

    def signal(self) -> HistoryEvent:
        return HistoryEvent(
            event_id=2,
            event_time=Timestamp(seconds=1_000_001),
            event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_SIGNALED,
            workflow_execution_signaled_event_attributes=WorkflowExecutionSignaledEventAttributes(
                signal_name="patch",
                identity=patch_identity(self.command_id),
                input=Payloads(
                    payloads=[
                        Payload(
                            metadata={
                                "encoding": b"binary/protobuf",
                                "messageType": b"temporal.api.schedule.v1.SchedulePatch",
                            },
                            data=self.patch.SerializeToString(),
                        )
                    ]
                ),
            ),
        )

    async def rotate(self) -> None:
        previous = self.current
        self.current = str(uuid4())
        self.description.run_id = self.current
        prior_events = self.history[previous]
        offset = prior_events[-1].event_time.seconds - 1_000_000 + 2
        prior_events.append(
            HistoryEvent(
                event_id=len(prior_events) + 1,
                event_time=Timestamp(seconds=1_000_000 + offset - 1),
                event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW,
                workflow_execution_continued_as_new_event_attributes=(
                    WorkflowExecutionContinuedAsNewEventAttributes(
                        new_execution_run_id=self.current
                    )
                ),
            )
        )
        self.history[self.current] = [await self.start(self.current, previous, offset=offset)]

    async def observe(self) -> bool:
        return await observe_patch(
            cast(Client, self),
            temporal_schedule_id="owned-software-schedule",
            tenant_id="software-tenant",
            schedule_id="software-schedule",
            create_payload_hash="a" * 64,
            request_id=self.command_id,
            expected=self.patch,
        )


async def port() -> HistoryPort:
    value = HistoryPort()
    value.history[value.root] = [await value.start(value.root), value.signal()]
    return value


async def test_exact_signal_proves_acceptance_without_request_id_or_task_actions() -> None:
    p = await port()
    assert not p.history[p.root][1].workflow_execution_signaled_event_attributes.request_id
    assert await p.observe()


async def test_same_payload_from_a_different_command_does_not_prove_original_acceptance() -> None:
    p = await port()
    p.command_id = str(uuid4())
    assert not await p.observe()


async def test_cross_run_receipt_requires_actual_predecessor_successor_links() -> None:
    p = await port()
    await p.rotate()
    await p.rotate()
    assert await p.observe()
    assert len(p.reads) == 3 and p.reads[-1] == p.root


async def test_current_exact_receipt_does_not_require_expired_ancient_history() -> None:
    p = await port()
    await p.rotate()
    signal = p.signal()
    signal.event_time.seconds = p.history[p.current][0].event_time.seconds + 1
    p.history[p.current].append(signal)
    p.history.pop(p.root)
    assert await p.observe()
    assert p.reads == [p.current]


@pytest.mark.parametrize(
    "corruption",
    [
        "namespace",
        "description_id",
        "description_type",
        "description_queue",
        "scope",
        "root_id",
        "original_run",
        "workflow_type",
        "workflow_id",
        "attempt",
        "event_gap",
        "time",
        "signal_name",
        "encoding",
        "message_type",
        "malformed",
        "payload",
        "ambiguous",
        "link",
        "cycle",
        "chain_time",
    ],
)
async def test_known_native_identity_or_original_payload_mismatch_fails(
    corruption: str,
) -> None:
    p = await port()
    events = p.history[p.root]
    start = events[0].workflow_execution_started_event_attributes
    signal = events[1].workflow_execution_signaled_event_attributes
    if corruption == "namespace":
        p.description.namespace = "another-namespace"
    elif corruption == "description_id":
        p.description.id = "another-id"
    elif corruption == "description_type":
        p.description.workflow_type = "another-type"
    elif corruption == "description_queue":
        p.description.task_queue = "another-queue"
    elif corruption == "scope":
        start.memo.fields.pop("gridcrew_tenant_id")
    elif corruption == "root_id":
        start.first_execution_run_id = str(uuid4())
    elif corruption == "original_run":
        start.original_execution_run_id = str(uuid4())
    elif corruption == "workflow_type":
        start.workflow_type.name = "another-type"
    elif corruption == "workflow_id":
        start.workflow_id = "another-id"
    elif corruption == "attempt":
        start.attempt = 2
    elif corruption == "event_gap":
        events[1].event_id = 3
    elif corruption == "time":
        events[1].event_time.seconds = 1
    elif corruption == "signal_name":
        signal.signal_name = "update"
    elif corruption == "encoding":
        signal.input.payloads[0].metadata["encoding"] = b"json/plain"
    elif corruption == "message_type":
        signal.input.payloads[0].metadata["messageType"] = b"another-protobuf"
    elif corruption == "malformed":
        signal.input.payloads[0].data = b"\xff"
    elif corruption == "payload":
        p.patch.trigger_immediately.scheduled_time.seconds += 1
    elif corruption == "ambiguous":
        duplicate = deepcopy(events[1])
        duplicate.event_id = 3
        duplicate.workflow_execution_signaled_event_attributes.input.payloads[0].data = b""
        events.append(duplicate)
    else:
        await p.rotate()
        if corruption == "link":
            events[
                -1
            ].workflow_execution_continued_as_new_event_attributes.new_execution_run_id = str(
                uuid4()
            )
        elif corruption == "cycle":
            p.history[p.current][
                0
            ].workflow_execution_started_event_attributes.continued_execution_run_id = p.current
        else:
            events[-1].event_time.seconds += 100
    with pytest.raises(ValueError):
        await p.observe()


@pytest.mark.parametrize("bound", ["MAX_EVENTS", "MAX_BYTES", "MAX_RUNS"])
async def test_history_resource_limit_does_not_become_negative_or_positive_receipt(
    monkeypatch: pytest.MonkeyPatch, bound: str
) -> None:
    p = await port()
    await p.rotate()
    monkeypatch.setattr(schedule_receipts, bound, 1)
    with pytest.raises(RuntimeError, match="bounded"):
        await p.observe()


async def test_missing_prior_history_keeps_unknown() -> None:
    p = await port()
    await p.rotate()
    p.history.pop(p.root)
    with pytest.raises(RuntimeError, match="unavailable"):
        await p.observe()


@pytest.mark.parametrize(
    "identity", ["not-a-uuid", pytest.param(str(uuid4()).upper(), id="uppercase_uuid")]
)
def test_noncanonical_original_request_identity_is_refused(identity: str) -> None:
    with pytest.raises(ValueError):
        patch_identity(identity)
