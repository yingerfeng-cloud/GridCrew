"""Read-only native/SQL observation and finite local alerts, no task control."""

from __future__ import annotations

import asyncio
import math
from collections import Counter
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import timedelta
from time import monotonic
from typing import Any

from gridcrew_application.observation import (
    DISPATCH_KINDS,
    DISPATCH_STATUSES,
    ExecutionObservationReader,
    ObservationInputs,
    RunObservationTarget,
    ScheduleObservationTarget,
)
from gridcrew_contracts import ScheduleWorkflowInput
from gridcrew_observability import get_logger
from gridcrew_temporal_workflows import (
    SCHEDULE_WORKFLOW_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from opentelemetry.metrics import CallbackOptions, Meter, Observation
from temporalio.api.common.v1 import Payload
from temporalio.client import Client, ScheduleActionStartWorkflow

COMPONENTS = ("transport", "native", "projection", "schedule")
PHASES = (
    "initializing",
    "staging_result",
    "waiting_input",
    "waiting_approval",
    "committing_approved_result",
    "blocked_no_escalation",
    "blocked_escalation_expired",
    "compensating",
    "compensated",
    "recording_compensation_pending",
    "compensation_pending",
    "compensation_pending_projection_unknown",
    "continuing_as_new",
    "model_step",
    "loading_agent_plan",
    "executing_agent_capability",
    "delivering_agent_result",
    "restoring_agent",
    "previewing_agent_publication",
    "preparing_agent_approval",
    "waiting_agent_approval",
    "opening_agent_input",
    "opening_agent_handoff",
    "waiting_agent_handoff",
    "preparing_agent_revision",
    "preparing_agent_escalation",
    "blocked_escalation_unavailable",
    "recording_agent_review",
    "checkpointing_agent",
    "manual_handled",
)
RUN_STATUSES = (
    "running",
    "completed",
    "failed",
    "timed_out",
    "canceled",
    "terminated",
    "continued_as_new",
)
ALERT_CODES = (
    "observation_unavailable",
    "dispatch_pending_age",
    "dispatch_unknown",
    "dispatch_quarantined",
    "workflow_failure",
    "activity_retrying",
    "compensation_pending",
    "projection_lag",
    "schedule_delay",
    "schedule_overlap_skip",
    "schedule_missed_catchup",
)
LABEL_VALUES = {
    "transport_kind": frozenset(DISPATCH_KINDS),
    "status": frozenset((*DISPATCH_STATUSES, *RUN_STATUSES)),
    "phase": frozenset(PHASES),
    "component": frozenset(COMPONENTS),
    "alert_code": frozenset(ALERT_CODES),
}
METRICS = {
    "dispatch.count": ("transport", ""),
    "dispatch.oldest.age": ("transport", "s"),
    "workflow.runs": ("native", ""),
    "workflow.phase": ("native", ""),
    "activity.retrying": ("native", ""),
    "compensation.pending": ("native", ""),
    "projection.lag.runs": ("projection", ""),
    "projection.lag.close.age": ("projection", "s"),
    "projection.lag.sequence": ("projection", ""),
    "schedule.actions": ("schedule", ""),
    "schedule.overlap.skipped": ("schedule", ""),
    "schedule.catchup.missed": ("schedule", ""),
    "schedule.recent.delay": ("schedule", "s"),
}
logger = get_logger(__name__)
POINT_LABELS = {
    "dispatch.count": frozenset({"transport_kind", "status"}),
    "dispatch.oldest.age": frozenset({"transport_kind", "status"}),
    "workflow.runs": frozenset({"status"}),
    "workflow.phase": frozenset({"phase"}),
}


@dataclass(frozen=True, slots=True)
class MetricPoint:
    name: str
    value: float
    labels: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.name not in METRICS or not math.isfinite(self.value) or self.value < 0:
            raise ValueError("Invalid finite observation point")
        if (
            len(dict(self.labels)) != len(self.labels)
            or any(
                key not in LABEL_VALUES or value not in LABEL_VALUES[key]
                for key, value in self.labels
            )
            or set(dict(self.labels)) != POINT_LABELS.get(self.name, frozenset())
        ):
            raise ValueError("Observation labels must be registered finite values")
        if (
            self.name.startswith("dispatch.")
            and dict(self.labels)["status"] not in DISPATCH_STATUSES
        ):
            raise ValueError("Invalid dispatch status")
        if self.name == "workflow.runs" and dict(self.labels)["status"] not in RUN_STATUSES:
            raise ValueError("Invalid native status")


@dataclass(frozen=True, slots=True)
class ExecutionSnapshot:
    points: tuple[MetricPoint, ...]
    available: frozenset[str]

    def __post_init__(self) -> None:
        if not self.available <= set(COMPONENTS) or any(
            METRICS[point.name][0] not in self.available for point in self.points
        ):
            raise ValueError("Points require an available registered component")


@dataclass(frozen=True, slots=True)
class _Cache:
    snapshot: ExecutionSnapshot
    observed_at: float
    last_success: tuple[tuple[str, float], ...]
    alerts: frozenset[str]


@dataclass(frozen=True, slots=True)
class _RunResult:
    status: str
    phase: str | None
    retrying: int
    lagging: bool
    close_age: float | None
    sequence_lag: int
    projection_known: bool


async def _owned_results[T](requests: Sequence[Coroutine[Any, Any, T]]) -> list[T]:
    # TaskGroup cancels and joins siblings on failure, timeout or parent cancel.
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(request) for request in requests]
    return [task.result() for task in tasks]


def local_alerts(points: Sequence[MetricPoint]) -> frozenset[str]:
    """Local diagnostic thresholds, never production SLA or business decisions."""
    alerts: set[str] = set()
    for point in points:
        labels = dict(point.labels)
        if (
            point.name == "dispatch.oldest.age"
            and labels.get("status") in {"pending", "leased"}
            and point.value > 60
        ):
            alerts.add("dispatch_pending_age")
        if point.name == "dispatch.count" and point.value > 0:
            if labels.get("status") == "outcome_unknown":
                alerts.add("dispatch_unknown")
            if labels.get("status") == "quarantined":
                alerts.add("dispatch_quarantined")
        if (
            point.name == "workflow.runs"
            and labels.get("status") in {"failed", "timed_out", "terminated"}
            and point.value > 0
        ):
            alerts.add("workflow_failure")
        if point.name == "activity.retrying" and point.value > 0:
            alerts.add("activity_retrying")
        if point.name == "compensation.pending" and point.value > 0:
            alerts.add("compensation_pending")
        if point.name == "projection.lag.runs" and point.value > 0:
            alerts.add("projection_lag")
        if point.name == "schedule.recent.delay" and point.value > 30:
            alerts.add("schedule_delay")
        if point.name == "schedule.overlap.skipped" and point.value > 0:
            alerts.add("schedule_overlap_skip")
        if point.name == "schedule.catchup.missed" and point.value > 0:
            alerts.add("schedule_missed_catchup")
    return frozenset(alerts)


class ExecutionMetrics:
    def __init__(
        self, meter: Meter, *, freshness_seconds: float = 40, clock: Callable[[], float] = monotonic
    ) -> None:
        if not 0 < freshness_seconds <= 240:
            raise ValueError("Bounded observation freshness is required")
        self._clock, self._freshness = clock, freshness_seconds
        self._cache: _Cache | None = None
        for name, (_, unit) in METRICS.items():
            meter.create_observable_gauge(
                "gridcrew.m2." + name, unit=unit, callbacks=[self._callback(name)]
            )
        meter.create_observable_gauge(
            "gridcrew.m2.observation.available", callbacks=[self.availability]
        )
        meter.create_observable_gauge("gridcrew.m2.observation.age", unit="s", callbacks=[self.age])
        meter.create_observable_gauge("gridcrew.m2.alert.active", callbacks=[self.alerts])

    def update(self, snapshot: ExecutionSnapshot) -> None:
        previous, now = self._cache, self._clock()
        last_success = dict(previous.last_success) if previous else {}
        for component in snapshot.available:
            last_success[component] = now
        active = local_alerts(snapshot.points)
        if snapshot.available != frozenset(COMPONENTS):
            active |= {"observation_unavailable"}
        self._cache = _Cache(snapshot, now, tuple(last_success.items()), active)
        for code in sorted(active ^ (previous.alerts if previous else frozenset())):
            logger.warning("m2_observation_alert", alert_code=code, active=code in active)

    def _available(self, component: str, cache: _Cache | None) -> bool:
        return (
            cache is not None
            and component in cache.snapshot.available
            and self._clock() - cache.observed_at <= self._freshness
        )

    def _callback(self, name: str) -> Callable[[CallbackOptions], Sequence[Observation]]:
        def callback(_: CallbackOptions) -> Sequence[Observation]:
            cache = self._cache
            if cache is None or not self._available(METRICS[name][0], cache):
                return []
            return [
                Observation(point.value, dict(point.labels))
                for point in cache.snapshot.points
                if point.name == name
            ]

        return callback

    def availability(self, _: CallbackOptions) -> Sequence[Observation]:
        cache = self._cache
        return [
            Observation(int(self._available(component, cache)), {"component": component})
            for component in COMPONENTS
        ]

    def age(self, _: CallbackOptions) -> Sequence[Observation]:
        cache = self._cache
        return [
            Observation(max(0, self._clock() - timestamp), {"component": component})
            for component, timestamp in (cache.last_success if cache else ())
        ]

    def alerts(self, _: CallbackOptions) -> Sequence[Observation]:
        cache = self._cache
        active = cache.alerts if cache else frozenset()
        if not all(self._available(component, cache) for component in COMPONENTS):
            active |= {"observation_unavailable"}
        return [Observation(int(code in active), {"alert_code": code}) for code in ALERT_CODES]


class ExecutionObserver:
    def __init__(
        self,
        reader: ExecutionObservationReader,
        client: Client,
        *,
        max_runs: int = 512,
        max_schedules: int = 64,
    ) -> None:
        if not 1 <= max_runs <= 2048 or not 1 <= max_schedules <= 256:
            raise ValueError("Bounded observation scope is required")
        self._reader, self._client = reader, client
        self._max_runs, self._max_schedules = max_runs, max_schedules
        self._concurrency = asyncio.Semaphore(8)

    async def observe(self) -> ExecutionSnapshot:
        try:
            async with asyncio.timeout(3):
                inputs = await self._reader.read(
                    self._client.namespace,
                    max_runs=self._max_runs,
                    max_schedules=self._max_schedules,
                )
            if any(
                item.kind not in DISPATCH_KINDS
                or item.status not in DISPATCH_STATUSES
                or type(item.count) is not int
                or item.count < 0
                or (
                    item.oldest_age_seconds is not None
                    and (not math.isfinite(item.oldest_age_seconds) or item.oldest_age_seconds < 0)
                )
                for item in inputs.dispatch
            ) or len({(item.kind, item.status) for item in inputs.dispatch}) != len(
                inputs.dispatch
            ):
                raise ValueError("Unverified transport observation")
        except Exception:
            logger.exception("m2_observation_unavailable", component="transport")
            return ExecutionSnapshot((), frozenset())
        points: list[MetricPoint] = []
        available = {"transport"}
        buckets = {(item.kind, item.status): item for item in inputs.dispatch}
        for kind in DISPATCH_KINDS:
            for status in DISPATCH_STATUSES:
                item = buckets.get((kind, status))
                labels = (("transport_kind", kind), ("status", status))
                points.append(MetricPoint("dispatch.count", item.count if item else 0, labels))
                # Empty backlog has no oldest age; never invent a zero-age item.
                if item and item.count and item.oldest_age_seconds is not None:
                    points.append(
                        MetricPoint("dispatch.oldest.age", item.oldest_age_seconds, labels)
                    )
        if inputs.runs_complete and len(inputs.runs) <= self._max_runs:
            try:
                async with asyncio.timeout(12):
                    native = await _owned_results([self._run(inputs, item) for item in inputs.runs])
                outcomes = Counter(item.status for item in native)
                phases = Counter(item.phase for item in native if item.phase is not None)
                points.extend(
                    MetricPoint("workflow.runs", outcomes[status], (("status", status),))
                    for status in RUN_STATUSES
                )
                points.extend(
                    MetricPoint("workflow.phase", phases[phase], (("phase", phase),))
                    for phase in PHASES
                )
                points.extend(
                    (
                        MetricPoint("activity.retrying", sum(item.retrying for item in native)),
                        MetricPoint(
                            "compensation.pending",
                            sum(
                                phases[phase]
                                for phase in (
                                    "compensation_pending",
                                    "compensation_pending_projection_unknown",
                                )
                            ),
                        ),
                    )
                )
                available.add("native")
                if all(item.projection_known for item in native):
                    points.extend(
                        (
                            MetricPoint(
                                "projection.lag.runs", sum(item.lagging for item in native)
                            ),
                            MetricPoint(
                                "projection.lag.sequence",
                                max((item.sequence_lag for item in native), default=0),
                            ),
                        )
                    )
                    close_ages = [item.close_age for item in native if item.close_age is not None]
                    if close_ages:
                        points.append(MetricPoint("projection.lag.close.age", max(close_ages)))
                    available.add("projection")
            except Exception:
                logger.exception("m2_observation_unavailable", component="native")
        if inputs.schedules_complete and len(inputs.schedules) <= self._max_schedules:
            try:
                async with asyncio.timeout(8):
                    schedules = await _owned_results(
                        [self._schedule(item) for item in inputs.schedules]
                    )
                points.extend(
                    (
                        MetricPoint("schedule.actions", sum(item[0] for item in schedules)),
                        MetricPoint("schedule.overlap.skipped", sum(item[1] for item in schedules)),
                        MetricPoint("schedule.catchup.missed", sum(item[2] for item in schedules)),
                    )
                )
                delays = [item[3] for item in schedules if item[3] is not None]
                if delays:
                    points.append(MetricPoint("schedule.recent.delay", max(delays)))
                available.add("schedule")
            except Exception:
                logger.exception("m2_observation_unavailable", component="schedule")
        return ExecutionSnapshot(tuple(points), frozenset(available))

    async def _run(self, inputs: ObservationInputs, target: RunObservationTarget) -> _RunResult:
        async with self._concurrency:
            if target.namespace != self._client.namespace:
                raise ValueError("Another native namespace")
            handle = self._client.get_workflow_handle(target.workflow_id, run_id=target.run_id)
            native = await handle.describe(rpc_timeout=timedelta(seconds=2))
            memo = await native.memo()
            if (
                native.namespace != target.namespace
                or native.id != target.workflow_id
                or native.run_id != target.run_id
                or native.workflow_type != TASK_WORKFLOW_NAME
                or native.task_queue != TASK_WORKFLOW_TASK_QUEUE
                or memo.get("gridcrew_tenant_id") != str(target.tenant_id)
                or memo.get("gridcrew_task_id") != str(target.task_id)
            ):
                raise ValueError("Native Run does not match scoped business facts")
            if native.status is None or native.status.name.lower() not in RUN_STATUSES:
                raise ValueError("Unknown native status")
            status = native.status.name.lower()
            lag_age = None
            lag_sequence = 0
            lagging = False
            projection_known = True
            phase = None
            if native.close_time is not None:
                if target.close_status != status.replace("canceled", "cancelled"):
                    lagging = True
                    lag_age = max(0.0, (inputs.observed_at - native.close_time).total_seconds())
            elif target.current:
                view: Any = await handle.query("state", rpc_timeout=timedelta(seconds=2))
                if (
                    not isinstance(view, dict)
                    or view.get("phase") not in PHASES
                    or type(view.get("run_generation")) is not int
                    or view.get("run_generation") != target.generation
                ):
                    raise ValueError("Unverified native Query view")
                phase = view["phase"]
                sequence = view.get("projection_sequence")
                if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
                    projection_known = False
                elif target.projection_generation != target.generation:
                    lagging = True
                else:
                    lag_sequence = max(0, sequence - (target.projection_sequence or 0))
                    lagging = lag_sequence > 0
            else:
                # SQL's current pointer disagrees with a still-open prior Run.
                lagging = True
            retrying = sum(item.attempt > 1 for item in native.raw_description.pending_activities)
            return _RunResult(
                status, phase, retrying, lagging, lag_age, lag_sequence, projection_known
            )

    async def _schedule(
        self, target: ScheduleObservationTarget
    ) -> tuple[int, int, int, float | None]:
        async with self._concurrency:
            native = await self._client.get_schedule_handle(target.temporal_schedule_id).describe(
                rpc_timeout=timedelta(seconds=2)
            )
            memo = await native.memo()
            action = native.schedule.action
            if (
                native.id != target.temporal_schedule_id
                or memo.get("gridcrew_tenant_id") != str(target.tenant_id)
                or memo.get("gridcrew_schedule_id") != str(target.schedule_id)
                or not isinstance(action, ScheduleActionStartWorkflow)
                or action.workflow != SCHEDULE_WORKFLOW_NAME
                or action.id != f"{target.temporal_schedule_id}-occurrence"
                or action.task_queue != TASK_WORKFLOW_TASK_QUEUE
                or len(action.args) != 1
            ):
                raise ValueError("Native Schedule does not match owned binding")
            encoded = action.args[0]
            if not isinstance(encoded, Payload):
                raise ValueError("Native Schedule input is not encoded")
            decoded = await self._client.data_converter.decode([encoded], [ScheduleWorkflowInput])
            workflow_input = ScheduleWorkflowInput.model_validate(decoded[0])
            if (
                workflow_input.tenant_id != target.tenant_id
                or workflow_input.schedule_id != target.schedule_id
            ):
                raise ValueError("Native Schedule input belongs to another binding")
            info = native.info
            delays = [
                max(0, (item.started_at - item.scheduled_at).total_seconds())
                for item in info.recent_actions
            ]
            return (
                info.num_actions,
                info.num_actions_skipped_overlap,
                info.num_actions_missed_catchup_window,
                max(delays) if delays else None,
            )


async def observe_execution(
    observer: ExecutionObserver, metrics: ExecutionMetrics, stop: asyncio.Event, *, interval: float
) -> None:
    """Owned read-only loop; cancel joins RPC siblings and revokes availability."""
    if not 1 <= interval <= 60:
        raise ValueError("Bounded observation interval is required")
    try:
        while not stop.is_set():
            metrics.update(await observer.observe())
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
            except TimeoutError:
                continue
    finally:
        metrics.update(ExecutionSnapshot((), frozenset()))
