"""Actual archived clocks and explicit aggregation ports, never real model evaluations."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_timings import observe_case_timing, observe_round_latency
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    EvaluationNativeUnavailable,
    NativeCognitionFact,
)
from gridcrew_contracts.evaluation_timings import (
    EvaluationCaseTiming,
    NativeClockInstant,
    NativeRunTiming,
)
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.evaluation_clock_events import NativeClocks
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from temporalio.api.common.v1 import Payloads
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client

from tests.fixtures.m3_evaluation_approvals import ApprovalHistoryFixture
from tests.fixtures.m3_evaluation_history import HistoryFixture

NS = 1_000_000_000


def case_source(run: EvaluationNativeRun) -> EvaluationCaseNativeSources:
    return EvaluationCaseNativeSources(
        run_id=uuid4(),
        run_checksum="a" * 64,
        round_number=1,
        case_id="file_verify-N01",
        task_id=run.target.task_id,
        runs=(run,),
    )


async def test_original_archived_clocks_include_activity_queue_and_preserve_nanoseconds() -> None:
    f = await HistoryFixture.create()
    f.events[0].event_time.nanos += 1
    run = await f.reader.read_run(f.target)
    t = run.timing
    assert t is not None and not t.human_waits and not t.unresolved_wait_events
    assert t.start.timestamp_ns % 1000 == 1
    result = observe_case_timing(case_source(run))
    assert result.verification == "complete"
    assert t.close is not None
    assert result.automatic_ns == t.close.timestamp_ns - t.start.timestamp_ns
    cognition = next(a for a in run.activities if isinstance(a.fact, NativeCognitionFact))
    scheduled = f.events[cognition.scheduled_event_id - 1]
    terminal = next(
        e
        for e in f.events
        if e.HasField("activity_task_completed_event_attributes")
        and e.activity_task_completed_event_attributes.scheduled_event_id == scheduled.event_id
    )
    assert result.cognition_ns == (
        (terminal.event_time.seconds - scheduled.event_time.seconds) * NS
        + terminal.event_time.nanos
        - scheduled.event_time.nanos,
    )
    assert result.known_human_wait_ns == 0
    later = run.model_copy(update={"observed_at": run.observed_at + timedelta(days=30)})
    source = case_source(run)
    assert observe_case_timing(source.model_copy(update={"runs": (later,)})) == observe_case_timing(
        source
    )


async def test_actual_approval_archive_excludes_only_its_verified_native_wait() -> None:
    f = await ApprovalHistoryFixture.create()
    source = await TemporalEvaluationHistoryReader(cast(Client, f)).read_run(f.native.target)
    t = source.timing
    assert t is not None and len(t.human_waits) == 1 and not t.unresolved_wait_events
    wait = t.human_waits[0]
    assert f.request.approval is not None
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    assert wait.start.timestamp_ns // 1000 == (f.request.approval.paused_at - epoch) // timedelta(
        microseconds=1
    )
    assert wait.end.timestamp_ns // 1000 == (f.request.approval.resumed_at - epoch) // timedelta(
        microseconds=1
    )
    result = observe_case_timing(case_source(source))
    assert result.known_human_wait_ns > 0 and result.wall_ns is not None
    assert result.automatic_ns == result.wall_ns - result.known_human_wait_ns
    assert source.assessment == "not_scored"


@pytest.mark.parametrize("change", ["missing_clock", "reversed_activity", "other_workflow_task"])
async def test_missing_or_noncausal_native_clocks_are_not_collector_time(change: str) -> None:
    f = await HistoryFixture.create()
    if change == "missing_clock":
        f.events[0].ClearField("event_time")
        f.description.start_time = f.events[0].event_time.ToDatetime(tzinfo=UTC)
    elif change == "reversed_activity":
        terminal = next(
            e for e in f.events if e.HasField("activity_task_completed_event_attributes")
        )
        terminal.event_time.seconds = 1
    else:
        completed = next(
            e for e in f.events if e.HasField("workflow_task_completed_event_attributes")
        )
        completed.workflow_task_completed_event_attributes.started_event_id = 1
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(f.target)


async def test_old_wire_without_timing_stays_unknown_and_serializes_without_new_field() -> None:
    f = await HistoryFixture.create()
    run = await f.reader.read_run(f.target)
    run = run.model_copy(update={"timing": None})
    assert "timing" not in run.model_dump(mode="json")
    result = observe_case_timing(case_source(run))
    assert result.verification == "unavailable" and result.automatic_ns is None
    assert result.cognition_ns == (None,)


def round_cases(
    *,
    normal: tuple[int | None, ...] = (90 * NS,) * 10,
    decisions: tuple[int | None, ...] = (30 * NS,),
) -> tuple[EvaluationCaseJudgment, ...]:
    # Explicit consumer envelopes test aggregation only; no original Task or
    # complete case status is manufactured by these timing-only ports.
    return tuple(
        EvaluationCaseJudgment.model_construct(
            task_id=uuid4(),
            round_number=1,
            normal_routing_case=i < 10,
            timing=EvaluationCaseTiming(
                native_source_checksum="a" * 64,
                verification="complete" if i >= 10 or normal[i] is not None else "partial",
                wall_ns=normal[i] if i < 10 else NS,
                known_human_wait_ns=0,
                automatic_ns=normal[i] if i < 10 else NS,
                cognition_ns=decisions if i == 0 else (),
                unresolved_run_ids=()
                if i >= 10 or normal[i] is not None
                else ("unknown-native-run",),
            ),
        )
        for i in range(60)
    )


def test_normal_ten_case_p95_is_max_and_threshold_is_inclusive() -> None:
    result = observe_round_latency(round_cases())
    assert result.status == "passed" and result.normal_case.p95_ns == 90 * NS
    assert result.decision.p95_ns == 30 * NS
    slow = observe_round_latency(round_cases(normal=(NS,) * 9 + (90 * NS + 1,)))
    assert slow.status == "failed" and slow.normal_case.p95_ns == 90 * NS + 1


@pytest.mark.parametrize("slow,status", [(1, "passed"), (2, "failed")])
def test_cognition_p95_keeps_outlier_without_turning_thirty_seconds_into_each_call_cap(
    slow: int, status: str
) -> None:
    result = observe_round_latency(round_cases(decisions=(NS,) * (20 - slow) + (31 * NS,) * slow))
    assert result.decision.sample_count == 20
    assert result.decision.status == status
    assert result.decision.p95_ns == (NS if slow == 1 else 31 * NS)


@pytest.mark.parametrize(
    "normal,expected", [((None,) * 10, "unknown"), ((None,) * 9 + (91 * NS,), "failed")]
)
def test_unknown_normal_samples_do_not_hide_proven_failure_or_become_zero(
    normal: tuple[int | None, ...], expected: str
) -> None:
    result = observe_round_latency(round_cases(normal=normal))
    assert result.normal_case.status == expected and result.normal_case.p95_ns is None
    assert result.normal_case.sample_count == 10


def test_unknown_cognition_samples_preserve_known_order_statistic_failure() -> None:
    result = observe_round_latency(round_cases(decisions=(None,) * 56 + (31 * NS,) * 4))
    assert result.decision.status == "failed" and result.decision.p95_ns is None
    unknown = observe_round_latency(round_cases(decisions=(None,) * 57 + (31 * NS,) * 3))
    assert unknown.decision.status == "unknown"


def test_missing_case_inventory_never_establishes_decision_quantile() -> None:
    cases = round_cases()
    cases = (cases[0].model_copy(update={"timing": None}), *cases[1:])
    result = observe_round_latency(cases)
    assert result.decision.status == "unknown" and result.decision.missing_cases == 1
    assert result.normal_case.unknown_samples == 1
    with pytest.raises(InvalidMutation):
        observe_round_latency(cases[:-1])


async def test_unresolved_wait_is_partial_even_with_known_run_wall_time() -> None:
    f = await HistoryFixture.create()
    run = await f.reader.read_run(f.target)
    assert run.timing is not None
    run = run.model_copy(
        update={"timing": run.timing.model_copy(update={"unresolved_wait_events": (15,)})}
    )
    result = observe_case_timing(case_source(run))
    assert result.wall_ns is not None and result.automatic_ns is None
    assert result.cognition_ns[0] is not None


async def test_physical_run_gap_is_automatic_and_missing_run_clock_is_unknown() -> None:
    f = await HistoryFixture.create()
    run = await f.reader.read_run(f.target)
    assert run.timing is not None and run.timing.close is not None
    close = run.timing.close.timestamp_ns
    # This timing-only envelope synthesizes two physical Runs. It has no raw
    # History source for either synthesized Run and must not inherit an observation
    # or the original completed result/input of another physical Run.
    run = run.model_copy(
        update={
            "history_boundary": None,
            "descendant_histories": None,
            "original_result": None,
            "original_start_input": None,
            "original_continued_input": None,
        }
    )
    second = run.model_copy(
        update={
            "target": run.target.model_copy(
                update={
                    "run_id": "physical-second",
                    "parent_run_id": run.target.run_id,
                    "run_generation": 2,
                }
            ),
            "activities": (),
            "event_count": 2,
            "started_at": datetime.fromtimestamp((close + 5 * NS) // NS, UTC),
            "closed_at": datetime.fromtimestamp((close + 7 * NS) // NS, UTC),
            "timing": NativeRunTiming(
                history_checksum=run.history_checksum,
                extractor_checksum="a" * 64,
                start=NativeClockInstant(event_id=1, timestamp_ns=((close + 5 * NS) // NS) * NS),
                close=NativeClockInstant(event_id=2, timestamp_ns=((close + 7 * NS) // NS) * NS),
                activities=(),
                human_waits=(),
                unresolved_wait_events=(),
            ),
        }
    )
    run = run.model_copy(
        update={
            "status": "continued_as_new",
            "result": None,
            "next_run_id": "physical-second",
            "continued_input_checksum": "a" * 64,
        }
    )
    source = case_source(run).model_copy(update={"runs": (run, second)})
    observed = observe_case_timing(source)
    assert second.timing is not None and second.timing.close is not None
    assert run.timing is not None
    assert observed.automatic_ns == second.timing.close.timestamp_ns - run.timing.start.timestamp_ns
    partial = observe_case_timing(
        source.model_copy(update={"runs": (run, second.model_copy(update={"timing": None}))})
    )
    assert partial.automatic_ns is None


@pytest.mark.parametrize("change", ["claim", "child_link"])
async def test_rehashed_approval_payload_clock_claim_does_not_override_native_causality(
    change: str,
) -> None:
    f = await ApprovalHistoryFixture.create()
    if change == "child_link":
        done = next(
            e
            for e in f.parent.events
            if e.HasField("child_workflow_execution_completed_event_attributes")
        )
        done.child_workflow_execution_completed_event_attributes.started_event_id = 1
    else:
        scheduled = next(
            e
            for e in f.parent.events
            if e.HasField("activity_task_scheduled_event_attributes")
            and e.activity_task_scheduled_event_attributes.activity_type.name
            == "gridcrew.task.agent.execute_step.v1"
        )
        attr = scheduled.activity_task_scheduled_event_attributes
        request = (await DATA_CONVERTER.decode(attr.input.payloads, [TaskAgentStepRequest]))[0]
        approval = request.approval
        assert approval is not None
        approval = approval.model_copy(
            update={
                "paused_at": approval.paused_at + timedelta(microseconds=1),
                "remaining_microseconds": approval.remaining_microseconds - 1,
                "deadline": approval.deadline - timedelta(microseconds=1),
            }
        )
        attr.input.CopyFrom(
            Payloads(
                payloads=await DATA_CONVERTER.encode(
                    [request.model_copy(update={"approval": approval})]
                )
            )
        )
    with pytest.raises(EvaluationNativeUnavailable):
        await TemporalEvaluationHistoryReader(cast(Client, f)).read_run(f.native.target)


async def test_legacy_workflow_task_pair_must_be_unique_in_native_history() -> None:
    f = await HistoryFixture.create()
    duplicate = HistoryEvent()
    duplicate.CopyFrom(f.events[2])
    duplicate.event_id = 4
    completion = HistoryEvent()
    completion.CopyFrom(f.events[3])
    completion.event_id = 5
    with pytest.raises(EvaluationNativeUnavailable):
        NativeClocks([*f.events[:3], duplicate, completion])


async def test_case_hard_cap_keeps_ninety_seconds_as_a_round_metric(tmp_path: Path) -> None:
    from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
    from tests.test_m3_evaluation_case_judgments import judge, pin, status

    f = await JudgmentFixture.create(tmp_path)
    p = next(iter(f.cases.values()))
    run = p.native.runs[0]
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    start = (run.started_at - epoch) // timedelta(microseconds=1) * 1000
    for duration, expected in (
        (90 * NS + 1, "passed"),
        (300 * NS, "passed"),
        (300 * NS + 1, "failed"),
    ):
        p.native = p.native.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={
                            "event_count": 2,
                            "closed_at": epoch + timedelta(microseconds=(start + duration) // 1000),
                            "timing": NativeRunTiming(
                                history_checksum=run.history_checksum,
                                extractor_checksum="e" * 64,
                                start=NativeClockInstant(event_id=1, timestamp_ns=start),
                                close=NativeClockInstant(event_id=2, timestamp_ns=start + duration),
                                activities=(),
                                human_waits=(),
                                unresolved_wait_events=(),
                            ),
                        }
                    ),
                )
            }
        )
        pin(f, p)
        result = await judge(f, p)
        assert status(result, "automatic_latency") == expected
        assert result.timing is not None and result.timing.automatic_ns == duration
        assert result.publication_qualification == "not_issued"
