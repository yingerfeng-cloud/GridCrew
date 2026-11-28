"""Pending native row decoding, scheduling relations and safe missing-source behavior."""

import asyncio
import base64
import json
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_member_claims import _framework_semantic
from gridcrew_application.evaluation_history_task_starts import (
    _state_type,
    cached_workflow_record,
    matched_task_start,
    pending_child,
    persisted_task_start,
)
from gridcrew_contracts.evaluation_history_member_claims import HistoryRuntimeMemberSources
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

from scripts import m3_pending_task_starts as pending
from tests.test_m3_history_members import observe, start, target

_POLL_REQUEST = "cdd582bb-1274-431a-bd2b-b8db302a10ab"
_INLINE_REQUEST = "request-from-RespondWorkflowTaskCompleted"


def original(
    kind: Any,
    workflow_id: str,
    run_id: str,
    namespace: str,
    worker: str,
    *,
    request: str = _POLL_REQUEST,
) -> tuple[dict[str, Any], bytes]:
    namespace_id = UUID(int=17)
    state = _state_type(kind)()
    state.scheduled, state.attempt, state.request = 2, 1, request
    meta = dict(
        kind=kind, namespace=namespace, workflow_id=workflow_id, native_run_id=run_id, worker=worker
    )
    key = None
    if kind == "workflow":
        state.started, state.namespace_id, state.workflow_id = 3, str(namespace_id), workflow_id
        meta["sdk_started_event_id"] = 3
    else:
        state.started, state.worker, state.activity_id = -124, worker, "step-1"
        meta.update(activity_id="step-1", attempt=1)
        key = 2
    return meta, json.dumps(
        [
            namespace,
            namespace_id.hex,
            workflow_id,
            UUID(run_id).hex,
            kind,
            key,
            "Proto3",
            base64.b64encode(state.SerializeToString()).decode(),
        ]
    ).encode()


@pytest.mark.parametrize("kind", ["workflow", "activity"])
def test_exact_pending_start_and_independent_scheduling_event(kind: str) -> None:
    meta, raw = original(kind, "owned", str(uuid4()), "namespace", "worker")
    receipt = persisted_task_start(meta, raw)
    start, schedule = HistoryEvent(event_id=3), HistoryEvent(event_id=2)
    attrs = getattr(start, f"{kind}_task_started_event_attributes")
    attrs.request_id, attrs.identity, attrs.scheduled_event_id = (
        "cdd582bb-1274-431a-bd2b-b8db302a10ab",
        "worker",
        2,
    )
    if kind == "workflow":
        schedule.workflow_task_scheduled_event_attributes.attempt = 1
    else:
        attrs.attempt = 1
        schedule.activity_task_scheduled_event_attributes.activity_id = "step-1"
    assert (
        matched_task_start(start, attrs.request_id, (receipt,), schedule) == receipt.source_checksum
    )
    assert matched_task_start(start, attrs.request_id, (), schedule) is None
    assert matched_task_start(start, attrs.request_id, (receipt, receipt), schedule) is None
    assert matched_task_start(start, str(uuid4()), (receipt,), schedule) is None
    attrs.identity = "other-worker"
    assert matched_task_start(start, attrs.request_id, (receipt,), schedule) is None
    attrs.identity = "worker"
    schedule.event_id = 1
    assert matched_task_start(start, attrs.request_id, (receipt,), schedule) is None
    schedule.event_id = 2
    if kind == "workflow":
        schedule.workflow_task_scheduled_event_attributes.attempt = 2
    else:
        attrs.attempt = 2
    assert matched_task_start(start, attrs.request_id, (receipt,), schedule) is None


@pytest.mark.parametrize(
    "kind,key,value",
    [
        ("workflow", "namespace", "another"),
        ("workflow", "workflow_id", "another"),
        ("workflow", "native_run_id", str(UUID(int=42))),
        ("workflow", "sdk_started_event_id", 4),
        ("activity", "attempt", 2),
        ("activity", "activity_id", "step-2"),
        ("activity", "worker", "other"),
    ],
)
def test_pending_database_row_cannot_move_to_another_context(
    kind: str, key: str, value: Any
) -> None:
    meta, raw = original(kind, "owned", str(uuid4()), "namespace", "worker")
    with pytest.raises(InvalidMutation):
        persisted_task_start({**meta, key: value}, raw)


@pytest.mark.parametrize("value", [b"[]", b"{}", b"bad", b"", b"x" * 1048577])
def test_incomplete_native_rows_supply_no_evidence(value: bytes) -> None:
    with pytest.raises(InvalidMutation):
        persisted_task_start({}, value)


@pytest.mark.parametrize(
    "change", [None, "run", "namespace", "workflow", "started", "activity", "missing"]
)
def test_speculative_start_needs_two_exact_server_submessages_and_the_worker(
    change: str | None,
) -> None:
    run, ns = uuid4(), UUID(int=17)
    meta, sql = original("workflow", "owned", str(run), "namespace", "worker")
    if change == "activity":
        meta["kind"] = "activity"
    if change == "started":
        meta["sdk_started_event_id"] = 5
    execution = _state_type("execution")(run_id=str(uuid4() if change == "run" else run))
    state = _state_type("mutable")(
        execution_info=base64.b64decode(json.loads(sql)[-1]),
        execution_state=execution.SerializeToString(),
    )
    response = _state_type("response")(
        cached_state=state.SerializeToString() if change != "missing" else b""
    )

    def read() -> Any:
        raw = cached_workflow_record(
            response.SerializeToString(),
            "namespace",
            uuid4() if change == "namespace" else ns,
            "other" if change == "workflow" else "owned",
            run,
        )
        return persisted_task_start(meta, raw)

    if change:
        with pytest.raises(InvalidMutation):
            read()
        return
    new, old = read(), persisted_task_start(meta, sql)
    assert new.origin == "server_cache" and "origin" not in old.model_dump()
    assert new.request_sha256 == old.request_sha256 and new.source_checksum != old.source_checksum


def test_child_requires_an_actual_parent_owned_child_record() -> None:
    ns, run = uuid4(), str(uuid4())
    row = _state_type("child")(workflow_id="approval", run_id=run, namespace_id=str(ns))
    raw = row.SerializeToString()
    assert pending_child(raw, "namespace", ns, "approval", run)
    assert not pending_child(raw, "namespace", ns, "approval", str(uuid4()))
    assert not pending_child(raw, "namespace", uuid4(), "approval", run)
    assert not pending_child(raw, "namespace", ns, "other", run)


async def test_worker_observer_keeps_reading_while_coordinator_is_busy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    owner_loop = asyncio.get_running_loop()
    received = threading.Event()
    closed = threading.Event()

    async def open_reader(*args: Any) -> Any:
        loop = asyncio.get_running_loop()
        assert loop is not owner_loop
        loop.call_later(0.05, received.set)

        async def close() -> None:
            assert asyncio.get_running_loop() is loop and not closed.is_set()
            closed.set()

        return SimpleNamespace(path=tmp_path, read_errors=Counter(), close=close)

    monkeypatch.setattr(pending, "_open_collector", open_reader)
    reader = await pending.open_task_start_collector(None, cast(Any, None), "owned", (), ())
    try:
        assert reader.path == tmp_path
        assert received.wait(1)  # Intentionally occupy the coordinator's event loop.
    finally:
        await asyncio.gather(reader.close(), reader.close())
    assert closed.is_set() and not reader.read_errors


async def test_observer_startup_failure_is_returned_before_business_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unavailable(*args: Any) -> Any:
        raise ValueError("Original native namespace is unavailable")

    monkeypatch.setattr(pending, "_open_collector", unavailable)
    with pytest.raises(ValueError, match="Original native namespace"):
        await pending.open_task_start_collector(None, cast(Any, None), "absent", (), ())


@pytest.mark.parametrize(
    ("kind", "request_id"),
    [("workflow", _POLL_REQUEST), ("workflow", _INLINE_REQUEST), ("activity", _POLL_REQUEST)],
)
def test_history_member_verifier_needs_the_pending_database_source(
    kind: str, request_id: str
) -> None:
    case = target().model_copy(update={"run_id": str(uuid4())})
    meta, raw = original(
        kind, case.workflow_id, case.run_id, case.namespace, "worker", request=request_id
    )
    receipt = persisted_task_start(meta, raw)
    scheduled = HistoryEvent(
        event_id=2, event_type=EventType.Value(f"EVENT_TYPE_{kind.upper()}_TASK_SCHEDULED")
    )
    started = HistoryEvent(
        event_id=3, event_type=EventType.Value(f"EVENT_TYPE_{kind.upper()}_TASK_STARTED")
    )
    attrs = getattr(started, f"{kind}_task_started_event_attributes")
    attrs.scheduled_event_id, attrs.identity = 2, "worker"
    attrs.request_id = request_id
    if kind == "workflow":
        scheduled.workflow_task_scheduled_event_attributes.attempt = 1
    else:
        scheduled.activity_task_scheduled_event_attributes.activity_id = "step-1"
        attrs.attempt = 1
    inventory = observe([start(), scheduled, started])
    member = next(
        item
        for item in inventory.members
        if item.kind == "scalar" and item.descriptor.endswith(".request_id")
    )
    run = cast(Any, SimpleNamespace(target=case, activities=()))
    context = HistoryRuntimeMemberSources(
        namespace=case.namespace,
        workflow_id=case.workflow_id,
        run_id=case.run_id,
        source_checksum="b" * 64,
        task_starts=(receipt,),
    )
    proof = _framework_semantic(
        member,
        run,
        inventory,
        context,
        wire=TemporalHistoryWire(),
    )
    assert proof is not None and proof[:2] == ("sdk_identity", "owned_runtime_identity")
    assert (
        _framework_semantic(
            member,
            run,
            inventory,
            None,
            wire=TemporalHistoryWire(),
        )
        is None
    )
    other = receipt.model_copy(update={"scheduled_event_id": 5, "started_event_id": 6})
    assert (
        _framework_semantic(
            member,
            run,
            inventory,
            context.model_copy(update={"task_starts": (other,)}),
            wire=TemporalHistoryWire(),
        )
        is None
    )


@pytest.mark.parametrize(
    ("kind", "request_id"),
    [
        ("activity", _INLINE_REQUEST),
        ("workflow", _INLINE_REQUEST.lower()),
        ("workflow", str(UUID(int=0))),
    ],
)
def test_start_rejects_unrelated_request_identifiers(kind: str, request_id: str) -> None:
    meta, raw = original(kind, "owned", str(uuid4()), "namespace", "worker", request=request_id)
    with pytest.raises(InvalidMutation):
        persisted_task_start(meta, raw)
