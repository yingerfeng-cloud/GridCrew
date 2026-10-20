"""Causal native clocks. Collector time and payload clock claims are never substitutes."""

from datetime import UTC, datetime, timedelta

from gridcrew_contracts.evaluation_native import EvaluationNativeUnavailable
from gridcrew_contracts.evaluation_timings import NativeActivityTiming, NativeClockInstant
from temporalio.api.history.v1 import HistoryEvent


def reject_clock() -> EvaluationNativeUnavailable:
    return EvaluationNativeUnavailable("evaluation.native.clock_causality")


class NativeClocks:
    def __init__(self, events: list[HistoryEvent]) -> None:
        self.events = {e.event_id: e for e in events}
        self.completed_tasks: dict[int, NativeClockInstant] = {}
        self.legacy_command_clocks: dict[int, NativeClockInstant] = {}
        self.schedules: dict[int, HistoryEvent] = {}
        self.terminals: dict[int, HistoryEvent] = {}
        self.starts: dict[int, HistoryEvent] = {}
        failed_tasks = {
            getattr(x, field).started_event_id
            for x in events
            for field in (
                "workflow_task_failed_event_attributes",
                "workflow_task_timed_out_event_attributes",
            )
            if x.WhichOneof("attributes") == field
        }
        for e in events:
            if e.HasField("workflow_task_completed_event_attributes"):
                a = e.workflow_task_completed_event_attributes
                started = self.events.get(a.started_event_id)
                if a.started_event_id == 0:
                    candidates = [
                        x
                        for x in events
                        if a.scheduled_event_id < x.event_id < e.event_id
                        and x.HasField("workflow_task_started_event_attributes")
                        and x.workflow_task_started_event_attributes.scheduled_event_id
                        == a.scheduled_event_id
                        and x.event_id not in failed_tasks
                    ]
                    started = candidates[0] if len(candidates) == 1 else None
                if (
                    started is None
                    or not started.HasField("workflow_task_started_event_attributes")
                    or started.event_id >= e.event_id
                    or started.workflow_task_started_event_attributes.scheduled_event_id
                    != a.scheduled_event_id
                ):
                    raise reject_clock()
                self.completed_tasks[e.event_id] = self.instant(started)
                if a.started_event_id == 0:
                    # The archived SDK test server used Started IDs in command
                    # references and omitted Completed.started_event_id. Accept
                    # only this unique native pair, never a positional fallback.
                    self.legacy_command_clocks[started.event_id] = self.instant(started)
            if e.HasField("activity_task_scheduled_event_attributes"):
                self.schedules[e.event_id] = e
            if e.HasField("activity_task_started_event_attributes"):
                self.starts[e.activity_task_started_event_attributes.scheduled_event_id] = e
            for field in (
                "activity_task_completed_event_attributes",
                "activity_task_failed_event_attributes",
                "activity_task_canceled_event_attributes",
                "activity_task_timed_out_event_attributes",
            ):
                if e.HasField(field):
                    key = getattr(e, field).scheduled_event_id
                    if key in self.terminals:
                        raise reject_clock()
                    self.terminals[key] = e

    @staticmethod
    def instant(event: HistoryEvent) -> NativeClockInstant:
        t = event.event_time
        if not event.HasField("event_time") or t.seconds < 0 or not 0 <= t.nanos < 1_000_000_000:
            raise reject_clock()
        return NativeClockInstant(
            event_id=event.event_id, timestamp_ns=t.seconds * 1_000_000_000 + t.nanos
        )

    def command_clock(self, completed_id: int) -> NativeClockInstant:
        result = self.completed_tasks.get(completed_id)
        if result is None:
            result = self.legacy_command_clocks.get(completed_id)
        if result is None:
            raise reject_clock()
        return result

    def scheduled_clock(self, event: HistoryEvent) -> NativeClockInstant:
        return self.command_clock(
            event.activity_task_scheduled_event_attributes.workflow_task_completed_event_id
        )

    def handled_after(self, event_id: int) -> NativeClockInstant | None:
        return next(
            (clock for clock in self.completed_tasks.values() if clock.event_id > event_id), None
        )

    @staticmethod
    def matches(clock: NativeClockInstant, claim: datetime) -> bool:
        # Workflow.now() is microsecond precision; native timestamps retain nanoseconds.
        return clock.timestamp_ns // 1000 == NativeClocks.datetime_microseconds(claim)

    @staticmethod
    def datetime_microseconds(value: datetime) -> int:
        return (value - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)

    def activities(self) -> tuple[NativeActivityTiming, ...]:
        return tuple(
            NativeActivityTiming(
                scheduled=self.instant(e),
                started=self.instant(self.starts[key]) if key in self.starts else None,
                terminal=self.instant(self.terminals[key]) if key in self.terminals else None,
            )
            for key, e in self.schedules.items()
        )
