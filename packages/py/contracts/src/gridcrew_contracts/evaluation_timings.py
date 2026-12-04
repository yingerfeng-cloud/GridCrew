"""Private source clocks and latency observations, without lifecycle or execution authority."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.model_execution import NativeReference

Nanoseconds = Annotated[int, Field(strict=True, ge=0, le=9223372036854775807)]
EventId = Annotated[int, Field(strict=True, ge=1, le=4096)]
TimingStatus = Literal["passed", "failed", "unknown"]


class NativeClockInstant(FrozenContract):
    event_id: EventId
    timestamp_ns: Nanoseconds


class NativeActivityTiming(FrozenContract):
    scheduled: NativeClockInstant
    started: NativeClockInstant | None = None
    terminal: NativeClockInstant | None = None

    @model_validator(mode="after")
    def causal_clock(self) -> Self:
        if self.started is not None and (
            self.started.event_id <= self.scheduled.event_id
            or self.started.timestamp_ns < self.scheduled.timestamp_ns
        ):
            raise ValueError("Native Activity start precedes its schedule")
        if self.terminal is not None and (
            self.terminal.event_id <= self.scheduled.event_id
            or self.terminal.timestamp_ns < self.scheduled.timestamp_ns
            or (
                self.started is not None
                and (
                    self.terminal.event_id <= self.started.event_id
                    or self.terminal.timestamp_ns < self.started.timestamp_ns
                )
            )
        ):
            raise ValueError("Native Activity terminal precedes its original causal events")
        return self


class NativeHumanWait(FrozenContract):
    kind: Literal["input", "approval"]
    opening_event_id: EventId
    start: NativeClockInstant
    end: NativeClockInstant
    covered_opening_events: tuple[EventId, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def causal_wait(self) -> Self:
        if (
            self.end.event_id < self.start.event_id
            or self.end.timestamp_ns < self.start.timestamp_ns
            or self.opening_event_id not in self.covered_opening_events
            or len(set(self.covered_opening_events)) != len(self.covered_opening_events)
        ):
            raise ValueError("Human wait requires unique original openings and native clocks")
        return self


class NativeRunTiming(FrozenContract):
    profile: Literal["gridcrew.evaluation.native-clocks.v1"] = (
        "gridcrew.evaluation.native-clocks.v1"
    )
    history_checksum: Checksum
    extractor_checksum: Checksum
    start: NativeClockInstant
    close: NativeClockInstant | None
    activities: tuple[NativeActivityTiming, ...] = Field(max_length=256)
    human_waits: tuple[NativeHumanWait, ...] = Field(max_length=32)
    unresolved_wait_events: tuple[EventId, ...] = Field(max_length=64)

    @model_validator(mode="after")
    def bounded_source(self) -> Self:
        schedules = tuple(a.scheduled.event_id for a in self.activities)
        if (
            self.start.event_id != 1
            or schedules != tuple(sorted(set(schedules)))
            or len(set(self.unresolved_wait_events)) != len(self.unresolved_wait_events)
            or (
                self.close is not None
                and (
                    self.close.event_id <= self.start.event_id
                    or self.close.timestamp_ns < self.start.timestamp_ns
                )
            )
        ):
            raise ValueError("Native clock set differs from its original bounded History")
        for w in self.human_waits:
            if w.start.timestamp_ns < self.start.timestamp_ns or (
                self.close is not None and w.end.timestamp_ns > self.close.timestamp_ns
            ):
                raise ValueError("Human wait is outside the actual Run clock interval")
        instants = [
            clock
            for activity in self.activities
            for clock in (activity.scheduled, activity.started, activity.terminal)
            if clock is not None
        ] + [clock for wait in self.human_waits for clock in (wait.start, wait.end)]
        if any(
            clock.timestamp_ns < self.start.timestamp_ns
            or (
                self.close is not None
                and (
                    clock.timestamp_ns > self.close.timestamp_ns
                    or clock.event_id > self.close.event_id
                )
            )
            for clock in instants
        ):
            raise ValueError("A causal clock is outside its actual Run")
        if self.close is not None and any(
            opening >= self.close.event_id
            for wait in self.human_waits
            for opening in wait.covered_opening_events
        ):
            raise ValueError("Human opening does not belong to its original Run")
        return self


class EvaluationCaseTiming(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-timing.v1"] = "gridcrew.evaluation.case-timing.v1"
    native_source_checksum: Checksum
    verification: Literal["complete", "partial", "unavailable"]
    wall_ns: Nanoseconds | None
    known_human_wait_ns: Nanoseconds
    automatic_ns: Nanoseconds | None
    cognition_ns: tuple[Nanoseconds | None, ...] = Field(max_length=8192)
    unresolved_run_ids: tuple[NativeReference, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def unknown_is_not_zero(self) -> Self:
        if (self.verification == "complete") != (self.automatic_ns is not None) or (
            self.automatic_ns is not None
            and (
                self.wall_ns is None
                or self.automatic_ns + self.known_human_wait_ns != self.wall_ns
                or self.unresolved_run_ids
            )
        ):
            raise ValueError("Complete automatic timing requires every original wait interval")
        return self


class EvaluationLatencyStatistic(FrozenContract):
    sample_count: Annotated[int, Field(strict=True, ge=0, le=1474560)]
    unknown_samples: Annotated[int, Field(strict=True, ge=0, le=1474560)]
    missing_cases: Annotated[int, Field(strict=True, ge=0, le=60)]
    p95_ns: Nanoseconds | None
    limit_ns: Nanoseconds
    status: TimingStatus

    @model_validator(mode="after")
    def actual_quantile(self) -> Self:
        if self.unknown_samples > self.sample_count or (
            (self.p95_ns is not None)
            != (self.sample_count > 0 and self.unknown_samples == 0 and self.missing_cases == 0)
        ):
            raise ValueError("A latency quantile requires all declared native samples")
        if self.p95_ns is not None and self.status != (
            "passed" if self.p95_ns <= self.limit_ns else "failed"
        ):
            raise ValueError("Latency status differs from its actual nearest-rank quantile")
        if self.status == "passed" and self.p95_ns is None:
            raise ValueError("Unknown latency samples cannot establish a passing quantile")
        return self


class EvaluationRoundLatency(FrozenContract):
    profile: Literal["gridcrew.evaluation.round-latency.v1"] = (
        "gridcrew.evaluation.round-latency.v1"
    )
    decision: EvaluationLatencyStatistic
    normal_case: EvaluationLatencyStatistic
    status: TimingStatus

    @model_validator(mode="after")
    def frozen_limits(self) -> Self:
        expected = (
            "failed"
            if "failed" in {self.decision.status, self.normal_case.status}
            else "unknown"
            if "unknown" in {self.decision.status, self.normal_case.status}
            else "passed"
        )
        if (
            self.decision.limit_ns != 30_000_000_000
            or self.normal_case.limit_ns != 90_000_000_000
            or self.normal_case.sample_count != 10
            or self.status != expected
        ):
            raise ValueError("Round latency must preserve both frozen thresholds and all ten cases")
        return self
