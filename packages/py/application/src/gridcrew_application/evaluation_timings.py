"""Original native wall time minus proven human waits, and complete nearest-rank P95."""

from gridcrew_contracts.evaluation_adjudications import (
    EvaluationCaseJudgment,
    JudgmentStatus,
    judgment_status,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeCognitionFact
from gridcrew_contracts.evaluation_timings import (
    EvaluationCaseTiming,
    EvaluationLatencyStatistic,
    EvaluationRoundLatency,
)

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum

NANOSECONDS = 1_000_000_000


def observe_case_timing(source: EvaluationCaseNativeSources) -> EvaluationCaseTiming:
    source = EvaluationCaseNativeSources.model_validate(source.model_dump())
    first = source.runs[0].target
    previous = None
    for number, run in enumerate(source.runs, 1):
        target = run.target
        if (
            target.task_id != source.task_id
            or target.run_generation != number
            or (target.namespace, target.workflow_id) != (first.namespace, first.workflow_id)
            or (number == 1 and target.parent_run_id is not None)
            or (
                previous is not None
                and (
                    previous.status != "continued_as_new"
                    or previous.next_run_id != target.run_id
                    or target.parent_run_id != previous.target.run_id
                )
            )
        ):
            raise InvalidMutation("Native timing requires the complete original physical Run chain")
        previous = run
    unresolved: list[str] = []
    cognition: list[int | None] = []
    intervals: list[tuple[int, int]] = []
    first_start: int | None = None
    last_close: int | None = None
    previous_close: int | None = None
    clocks = 0
    for run in source.runs:
        t = run.timing
        if t is None:
            unresolved.append(run.target.run_id)
            previous_close = None
            cognition.extend(
                None for a in run.activities if isinstance(a.fact, NativeCognitionFact)
            )
            continue
        clocks += 1
        if previous_close is not None and t.start.timestamp_ns < previous_close:
            raise InvalidMutation("Native physical Run clock intervals overlap")
        if run is source.runs[0]:
            first_start = t.start.timestamp_ns
        last_close = t.close.timestamp_ns if t.close is not None else None
        previous_close = last_close
        if t.unresolved_wait_events or t.close is None:
            unresolved.append(run.target.run_id)
        for wait in t.human_waits:
            intervals.append((wait.start.timestamp_ns, wait.end.timestamp_ns))
        for activity, clock in zip(run.activities, t.activities, strict=True):
            if not isinstance(activity.fact, NativeCognitionFact):
                continue
            end = clock.terminal
            if end is not None and any(
                max(clock.scheduled.timestamp_ns, w.start.timestamp_ns)
                < min(end.timestamp_ns, w.end.timestamp_ns)
                for w in t.human_waits
            ):
                raise InvalidMutation("Native cognition overlaps a claimed paused human wait")
            cognition.append(end.timestamp_ns - clock.scheduled.timestamp_ns if end else None)
    # Merge intervals before subtraction. Waiting on two related human subjects is
    # never a license to subtract the same wall-clock duration twice.
    union: list[tuple[int, int]] = []
    for interval_start, interval_end in sorted(intervals):
        if union and interval_start <= union[-1][1]:
            union[-1] = (union[-1][0], max(union[-1][1], interval_end))
        else:
            union.append((interval_start, interval_end))
    human = sum(end - start for start, end in union)
    wall = last_close - first_start if first_start is not None and last_close is not None else None
    if wall is not None and (wall < 0 or human > wall):
        raise InvalidMutation("Native human intervals exceed the complete Task wall clock")
    complete = (
        not unresolved
        and wall is not None
        and source.runs[-1].status not in {"running", "continued_as_new"}
    )
    if not complete and not unresolved:
        unresolved.append(source.runs[-1].target.run_id)
    return EvaluationCaseTiming(
        native_source_checksum=native_model_source_checksum(source),
        verification="complete" if complete else "partial" if clocks else "unavailable",
        wall_ns=wall,
        known_human_wait_ns=human,
        automatic_ns=wall - human if complete and wall is not None else None,
        cognition_ns=tuple(cognition),
        unresolved_run_ids=tuple(unresolved),
    )


def _p95(samples: tuple[int | None, ...], missing: int, limit: int) -> EvaluationLatencyStatistic:
    unknown = sum(v is None for v in samples)
    known = sorted(v for v in samples if v is not None)
    rank = (95 * len(samples) + 99) // 100
    quantile = known[rank - 1] if known and not unknown and not missing else None
    # Known violations can prove a failing order statistic even when other samples
    # are unknown. Missing case inventories can add arbitrarily many decisions.
    definitely_failed = not missing and sum(v > limit for v in known) > len(samples) - rank
    status: JudgmentStatus = (
        "failed" if definitely_failed else "unknown" if quantile is None else "passed"
    )
    return EvaluationLatencyStatistic(
        sample_count=len(samples),
        unknown_samples=unknown,
        missing_cases=missing,
        p95_ns=quantile,
        limit_ns=limit,
        status=status,
    )


def observe_round_latency(cases: tuple[EvaluationCaseJudgment, ...]) -> EvaluationRoundLatency:
    if (
        len(cases) != 60
        or len({v.task_id for v in cases}) != 60
        or len({v.round_number for v in cases}) != 1
    ):
        raise InvalidMutation("Latency requires one complete original sixty-case candidate round")
    normal = tuple(v for v in cases if v.normal_routing_case)
    if len(normal) != 10:
        raise InvalidMutation("Normal latency requires all ten original own-position cases")
    decision = _p95(
        tuple(v for c in cases if c.timing is not None for v in c.timing.cognition_ns),
        sum(c.timing is None for c in cases),
        30 * NANOSECONDS,
    )
    normal_stat = _p95(
        tuple(c.timing.automatic_ns if c.timing is not None else None for c in normal),
        0,
        90 * NANOSECONDS,
    )
    return EvaluationRoundLatency(
        decision=decision,
        normal_case=normal_stat,
        status=judgment_status((decision.status, normal_stat.status)),
    )
