"""Software boundary doubles, not native business completion evidence."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application.observation import (
    DISPATCH_KINDS,
    DispatchObservation,
    ObservationInputs,
    RunObservationTarget,
    ScheduleObservationTarget,
)
from gridcrew_contracts import ScheduleWorkflowInput
from gridcrew_dispatcher.observation import (
    ALERT_CODES,
    COMPONENTS,
    METRICS,
    PHASES,
    ExecutionMetrics,
    ExecutionObserver,
    ExecutionSnapshot,
    MetricPoint,
    local_alerts,
    observe_execution,
)
from gridcrew_observability.privacy import safe_log_event
from gridcrew_observability.prometheus import M2_SAMPLE_LABELS, parse_gridcrew_metrics
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    SCHEDULE_WORKFLOW_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import Gauge, InMemoryMetricReader
from temporalio.client import Client, ScheduleActionStartWorkflow, WorkflowExecutionStatus


def _inputs() -> ObservationInputs:
    return ObservationInputs(datetime.now(UTC), (), (), (), True, True)


def _target() -> RunObservationTarget:
    return RunObservationTarget(
        uuid4(), uuid4(), "unit", "unit-workflow", str(uuid4()), 1, True, None, 1, 4
    )


def _native(target: RunObservationTarget) -> SimpleNamespace:
    return SimpleNamespace(
        namespace=target.namespace,
        id=target.workflow_id,
        run_id=target.run_id,
        workflow_type=TASK_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.RUNNING,
        close_time=None,
        memo=AsyncMock(
            return_value={
                "gridcrew_tenant_id": str(target.tenant_id),
                "gridcrew_task_id": str(target.task_id),
            }
        ),
        raw_description=SimpleNamespace(pending_activities=[SimpleNamespace(attempt=2)]),
    )


def _observer(inputs: ObservationInputs) -> tuple[ExecutionObserver, Mock, Mock]:
    reader = Mock(read=AsyncMock(return_value=inputs))
    client = Mock(namespace="unit", data_converter=DATA_CONVERTER)
    return ExecutionObserver(reader, cast(Client, client)), reader, client


def _value(snapshot: ExecutionSnapshot, name: str, **labels: str) -> float:
    return next(
        point.value
        for point in snapshot.points
        if point.name == name and dict(point.labels) == labels
    )


def _metrics(reader: InMemoryMetricReader) -> dict[str, Any]:
    data = reader.get_metrics_data()
    assert data is not None
    return {
        metric.name: metric
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }


async def test_complete_empty_snapshot_is_known_zero_but_has_no_invented_age() -> None:
    observer, reader, client = _observer(_inputs())
    snapshot = await observer.observe()
    assert snapshot.available == frozenset(COMPONENTS)
    assert all(point.value == 0 for point in snapshot.points)
    assert not any("age" in point.name or "delay" in point.name for point in snapshot.points)
    client.get_workflow_handle.assert_not_called()
    client.get_schedule_handle.assert_not_called()
    reader.read.assert_awaited_once_with("unit", max_runs=512, max_schedules=64)


@pytest.mark.parametrize(
    "dispatch",
    [
        DispatchObservation("unregistered", "pending", 1, 5),
        DispatchObservation("start", "running", 1, 5),
        DispatchObservation("start", "pending", -1, 5),
        DispatchObservation("start", "pending", True, 5),
        DispatchObservation("start", "pending", 1, float("nan")),
    ],
)
async def test_invalid_transport_fails_closed(dispatch: DispatchObservation) -> None:
    observer, _, _ = _observer(replace(_inputs(), dispatch=(dispatch,)))
    assert await observer.observe() == ExecutionSnapshot((), frozenset())


async def test_transport_failure_is_unknown_not_a_zero_business_count() -> None:
    observer, reader, _ = _observer(_inputs())
    reader.read.side_effect = ConnectionError("unit synthetic sensitive body")
    assert await observer.observe() == ExecutionSnapshot((), frozenset())


@pytest.mark.parametrize("kind", ["evaluation", "publication", "calibration"])
async def test_M3_transport_is_observed_without_erasing_existing_Task_metrics(kind: str) -> None:
    observer, _, _ = _observer(
        replace(_inputs(), dispatch=(DispatchObservation(kind, "acknowledged", 2, 5),))
    )
    snapshot = await observer.observe()
    assert snapshot.available == frozenset(COMPONENTS)
    assert _value(snapshot, "dispatch.count", transport_kind=kind, status="acknowledged") == 2


@pytest.mark.parametrize("phase", ["model_step", "waiting_agent_approval", "manual_handled"])
async def test_actual_M3_native_phase_keeps_its_registered_low_cardinality_value(
    phase: str,
) -> None:
    target = _target()
    observer, _, client = _observer(replace(_inputs(), runs=(target,)))
    client.get_workflow_handle.return_value = Mock(
        describe=AsyncMock(return_value=_native(target)),
        query=AsyncMock(
            return_value={"phase": phase, "run_generation": 1, "projection_sequence": 4}
        ),
    )
    assert _value(await observer.observe(), "workflow.phase", phase=phase) == 1


def test_registered_observation_labels_survive_export_and_read_back() -> None:
    from gridcrew_observability.metric_privacy import INSTRUMENTS
    from gridcrew_observability.prometheus import M2_LABEL_VALUES

    expected = frozenset(DISPATCH_KINDS)
    assert INSTRUMENTS["gridcrew.m2.dispatch.count"].labels["transport_kind"] == expected
    assert M2_LABEL_VALUES["transport_kind"] == expected
    assert INSTRUMENTS["gridcrew.m2.workflow.phase"].labels["phase"] == frozenset(PHASES)
    assert M2_LABEL_VALUES["phase"] == frozenset(PHASES)


async def test_native_wait_retry_and_issued_sequence_lag_are_actual_snapshot_gauges() -> None:
    target = _target()
    observer, _, client = _observer(replace(_inputs(), runs=(target,)))
    handle = Mock(
        describe=AsyncMock(return_value=_native(target)),
        query=AsyncMock(
            return_value={
                "phase": "waiting_approval",
                "run_generation": 1,
                "projection_sequence": 6,
            }
        ),
    )
    client.get_workflow_handle.return_value = handle
    snapshot = await observer.observe()
    assert _value(snapshot, "workflow.runs", status="running") == 1
    assert _value(snapshot, "workflow.phase", phase="waiting_approval") == 1
    assert _value(snapshot, "activity.retrying") == 1
    assert _value(snapshot, "projection.lag.runs") == 1
    assert _value(snapshot, "projection.lag.sequence") == 2
    assert not any(point.name == "projection.lag.close.age" for point in snapshot.points)
    assert {"activity_retrying", "projection_lag"} <= local_alerts(snapshot.points)
    handle.query.assert_awaited_once_with("state", rpc_timeout=timedelta(seconds=2))
    client.get_workflow_handle.assert_called_once_with(target.workflow_id, run_id=target.run_id)


async def test_legacy_query_preserves_native_facts_and_marks_projection_unknown() -> None:
    target = _target()
    observer, _, client = _observer(replace(_inputs(), runs=(target,)))
    client.get_workflow_handle.return_value = Mock(
        describe=AsyncMock(return_value=_native(target)),
        query=AsyncMock(return_value={"phase": "waiting_input", "run_generation": 1}),
    )
    snapshot = await observer.observe()
    assert snapshot.available == frozenset({"transport", "native", "schedule"})
    assert _value(snapshot, "workflow.phase", phase="waiting_input") == 1
    assert not any(point.name.startswith("projection.") for point in snapshot.points)


@pytest.mark.parametrize(
    "field,value",
    [
        ("namespace", "another"),
        ("id", "another"),
        ("run_id", "another"),
        ("workflow_type", "another"),
        ("task_queue", "another"),
    ],
)
async def test_native_identity_drift_is_unavailable(field: str, value: str) -> None:
    target = _target()
    observer, _, client = _observer(replace(_inputs(), runs=(target,)))
    native = _native(target)
    setattr(native, field, value)
    handle = Mock(describe=AsyncMock(return_value=native), query=AsyncMock())
    client.get_workflow_handle.return_value = handle
    snapshot = await observer.observe()
    assert snapshot.available == frozenset({"transport", "schedule"})
    handle.query.assert_not_awaited()


async def test_native_memo_cross_tenant_is_unavailable() -> None:
    target = _target()
    observer, _, client = _observer(replace(_inputs(), runs=(target,)))
    native = _native(target)
    native.memo.return_value["gridcrew_tenant_id"] = str(uuid4())
    client.get_workflow_handle.return_value = Mock(describe=AsyncMock(return_value=native))
    assert "native" not in (await observer.observe()).available


async def test_closed_mismatch_uses_real_age_even_when_exactly_zero() -> None:
    target = _target()
    inputs = replace(_inputs(), runs=(target,))
    native = _native(target)
    native.status, native.close_time = WorkflowExecutionStatus.FAILED, inputs.observed_at
    observer, _, client = _observer(inputs)
    handle = Mock(describe=AsyncMock(return_value=native), query=AsyncMock())
    client.get_workflow_handle.return_value = handle
    snapshot = await observer.observe()
    assert _value(snapshot, "projection.lag.runs") == 1
    assert _value(snapshot, "projection.lag.close.age") == 0
    assert "workflow_failure" in local_alerts(snapshot.points)
    handle.query.assert_not_awaited()


async def test_incomplete_bounds_do_not_read_partial_native_or_schedule_samples() -> None:
    inputs = replace(_inputs(), runs=(_target(),), runs_complete=False, schedules_complete=False)
    observer, _, client = _observer(inputs)
    snapshot = await observer.observe()
    assert snapshot.available == frozenset({"transport"})
    client.get_workflow_handle.assert_not_called()
    client.get_schedule_handle.assert_not_called()


async def test_failed_rpc_cancels_and_joins_inflight_sibling_reads() -> None:
    target, sibling = _target(), replace(_target(), workflow_id="sibling")
    observer, _, client = _observer(replace(_inputs(), runs=(target, sibling)))
    started, canceled = asyncio.Event(), asyncio.Event()

    async def fail(**_: object) -> None:
        await started.wait()
        raise TimeoutError("unit native RPC failure")

    async def block(**_: object) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            canceled.set()

    client.get_workflow_handle.side_effect = lambda workflow_id, **_: Mock(
        describe=AsyncMock(side_effect=block if workflow_id == "sibling" else fail)
    )
    snapshot = await asyncio.wait_for(observer.observe(), 1)
    assert canceled.is_set()
    assert "native" not in snapshot.available


async def test_parent_cancel_propagates_and_joins_active_native_read() -> None:
    target = _target()
    observer, _, client = _observer(replace(_inputs(), runs=(target,)))
    started, canceled = asyncio.Event(), asyncio.Event()

    async def block(**_: object) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            canceled.set()

    client.get_workflow_handle.return_value = Mock(describe=AsyncMock(side_effect=block))
    running = asyncio.create_task(observer.observe())
    await asyncio.wait_for(started.wait(), 1)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert canceled.is_set()


async def test_owned_schedule_uses_native_counters_and_real_recent_action_delay() -> None:
    target = ScheduleObservationTarget(uuid4(), uuid4(), "unit-schedule")
    observer, _, client = _observer(replace(_inputs(), schedules=(target,)))
    encoded = await DATA_CONVERTER.encode(
        [
            ScheduleWorkflowInput(
                tenant_id=target.tenant_id, schedule_id=target.schedule_id, revision=1
            )
        ]
    )
    now = datetime.now(UTC)
    native = SimpleNamespace(
        id=target.temporal_schedule_id,
        memo=AsyncMock(
            return_value={
                "gridcrew_tenant_id": str(target.tenant_id),
                "gridcrew_schedule_id": str(target.schedule_id),
            }
        ),
        schedule=SimpleNamespace(
            action=ScheduleActionStartWorkflow(
                SCHEDULE_WORKFLOW_NAME,
                args=encoded,
                id="unit-schedule-occurrence",
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
        ),
        info=SimpleNamespace(
            num_actions=7,
            num_actions_skipped_overlap=2,
            num_actions_missed_catchup_window=1,
            recent_actions=[
                SimpleNamespace(scheduled_at=now, started_at=now + timedelta(seconds=31))
            ],
        ),
    )
    client.get_schedule_handle.return_value = Mock(describe=AsyncMock(return_value=native))
    snapshot = await observer.observe()
    assert _value(snapshot, "schedule.actions") == 7
    assert _value(snapshot, "schedule.overlap.skipped") == 2
    assert _value(snapshot, "schedule.catchup.missed") == 1
    assert _value(snapshot, "schedule.recent.delay") == 31
    assert {"schedule_delay", "schedule_overlap_skip", "schedule_missed_catchup"} <= local_alerts(
        snapshot.points
    )
    native.schedule.action.id = "another"
    assert "schedule" not in (await observer.observe()).available


def test_meter_has_no_cumulative_snapshot_double_count_and_unknown_is_not_zero() -> None:
    clock = [10.0]
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    metrics = ExecutionMetrics(
        provider.get_meter("unit"), clock=lambda: clock[0], freshness_seconds=1
    )
    try:
        before = _metrics(reader)
        assert "gridcrew.m2.observation.age" not in before
        assert "gridcrew.m2.dispatch.count" not in before
        assert all(
            point.value == 0
            for point in before["gridcrew.m2.observation.available"].data.data_points
        )
        point = MetricPoint(
            "dispatch.count", 3, (("transport_kind", "start"), ("status", "pending"))
        )
        snapshot = ExecutionSnapshot((point,), frozenset(COMPONENTS))
        metrics.update(snapshot)
        metrics.update(snapshot)
        actual = _metrics(reader)["gridcrew.m2.dispatch.count"]
        assert isinstance(actual.data, Gauge)
        assert actual.data.data_points[0].value == 3
        clock[0] += 2
        stale = _metrics(reader)
        assert "gridcrew.m2.dispatch.count" not in stale
        assert all(
            point.value == 0
            for point in stale["gridcrew.m2.observation.available"].data.data_points
        )
        assert all(
            point.value == 2 for point in stale["gridcrew.m2.observation.age"].data.data_points
        )
        metrics.update(ExecutionSnapshot((), frozenset()))
        assert "gridcrew.m2.dispatch.count" not in _metrics(reader)
    finally:
        provider.shutdown()


@pytest.mark.parametrize(
    "name,value,labels",
    [
        ("dispatch.count", 1, (("task_id", "secret"),)),
        ("dispatch.count", 1, (("transport_kind", "secret"), ("status", "pending"))),
        ("dispatch.count", 1, (("transport_kind", "start"), ("status", "running"))),
        ("workflow.runs", 1, (("status", "pending"),)),
        ("compensation.pending", float("nan"), ()),
        ("compensation.pending", -1, ()),
        ("unregistered", 1, ()),
    ],
)
def test_instruments_reject_unbounded_labels_nonfinite_or_unregistered_points(
    name: str, value: float, labels: tuple[tuple[str, str], ...]
) -> None:
    with pytest.raises(ValueError):
        MetricPoint(name, value, labels)


def test_all_instrument_names_match_strict_prometheus_query_contract() -> None:
    names = {
        name.replace(".", "_") + ("_seconds" if unit == "s" else "")
        for name, (_, unit) in METRICS.items()
    }
    assert names == set(M2_SAMPLE_LABELS) - {
        "observation_available",
        "observation_age_seconds",
        "alert_active",
    }
    assert (
        parse_gridcrew_metrics('gridcrew_m2_workflow_phase{phase="waiting_input"} 1')[0].value == 1
    )


def test_alert_logs_are_fixed_body_free_and_allowlist_agrees() -> None:
    event = safe_log_event(
        {
            "event": "m2_observation_alert",
            "alert_code": "projection_lag",
            "active": True,
            "body": "secret",
        }
    )
    assert event == {
        "event": "m2_observation_alert",
        "alert_code": "projection_lag",
        "active": True,
    }
    assert "alert_code" not in safe_log_event(
        {"event": "m2_observation_alert", "alert_code": "secret"}
    )
    for code in ALERT_CODES:
        assert safe_log_event(
            {"event": "m2_observation_alert", "alert_code": code, "active": False}
        ) == {
            "event": "m2_observation_alert",
            "alert_code": code,
            "active": False,
        }


def test_alert_transitions_are_reported_once_and_clear_without_task_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_dispatcher import observation

    logger = Mock()
    monkeypatch.setattr(observation, "logger", logger)
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    metrics = ExecutionMetrics(provider.get_meter("unit"))
    try:
        pending = ExecutionSnapshot(
            (MetricPoint("compensation.pending", 1),), frozenset(COMPONENTS)
        )
        metrics.update(pending)
        metrics.update(pending)
        assert logger.warning.call_count == 1
        logger.warning.assert_called_with(
            "m2_observation_alert", alert_code="compensation_pending", active=True
        )
        metrics.update(ExecutionSnapshot((), frozenset(COMPONENTS)))
        assert logger.warning.call_count == 2
        logger.warning.assert_called_with(
            "m2_observation_alert", alert_code="compensation_pending", active=False
        )
    finally:
        provider.shutdown()


async def test_dispatcher_fatal_observer_is_not_hidden_by_concurrent_stop() -> None:
    from gridcrew_dispatcher.main import _stop_observation

    failure = RuntimeError("unit fatal observer")

    async def fail() -> None:
        raise failure

    task = asyncio.create_task(fail())
    await asyncio.sleep(0)
    with pytest.raises(RuntimeError) as result:
        await _stop_observation(task)
    assert result.value is failure


async def test_owned_loop_stop_marks_snapshot_unavailable() -> None:
    observer, _, _ = _observer(_inputs())
    metrics = Mock()
    stop = asyncio.Event()
    metrics.update.side_effect = lambda _: stop.set()
    await observe_execution(observer, metrics, stop, interval=1)
    assert metrics.update.call_args.args[0] == ExecutionSnapshot((), frozenset())
