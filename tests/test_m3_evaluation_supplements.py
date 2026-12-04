"""Store and read a complete cohort across two synthetic protected source windows."""

from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_adjudications import aggregate_case_judgments
from gridcrew_application.evaluation_cohorts import required_evaluation_tasks
from gridcrew_application.evaluation_result_segments import (
    ObservedResultSegment,
    SavedRound,
    ScoredCase,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_results import (
    CaptureEvaluationResult,
    EvaluationResultSegment,
    EvaluationSourceWindow,
    SegmentCaseResult,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_result_models import EvaluationCaseResult, EvaluationResult
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.models import Evidence

from tests.fixtures.m3_evaluation_results import ResultFixture


async def test_supplement_saves_and_rereads_original_tasks_with_the_same_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = await ResultFixture.create(tmp_path)
    x, service = fixture.x, fixture.service
    actor, initial = x.f.subject, fixture.request
    old = await x.f.query_service._read(actor, initial.run_id)
    legacy = await x.service.read_run(actor, initial.run_id, initial.journal_collection_id)
    costs = {task: source.costs for task, source in x.cases.items()}
    grades = {(grade.round_number, grade.case_id): grade for grade in legacy.cases}
    observed: dict[tuple[UUID, UUID, int], ObservedResultSegment] = {}

    def observe_window(
        record: EvaluationRunReadRecord, collection: UUID, choose: Callable[[int, str], bool]
    ) -> None:
        for number in (1, 2, 3):
            scores: list[ScoredCase] = []
            reported = []
            unstarted = []
            for a in sorted(record.receipt.tasks, key=lambda a: a.case_id):
                if a.round != number:
                    continue
                if not choose(a.round, a.case_id):
                    unstarted.append(a)
                    continue
                grade = grades[a.round, a.case_id]
                cost = costs[grade.task_id]
                # The explicit observation port below supplies synthetic source envelopes.
                # There are no real model calls or new business executions in this test.
                identity = {
                    "run_id": record.snapshot.run_id,
                    "run_checksum": record.receipt.checksum,
                    "task_id": a.task_id,
                }
                cost = cost.model_copy(update={"models": cost.models.model_copy(update=identity)})
                grade = grade.model_copy(
                    update={
                        **identity,
                        "cost_source_checksum": payload_checksum(cost.model_dump(mode="json")),
                    }
                )
                scores.append((grade, cost))
                reported.append(
                    SegmentCaseResult(
                        assignment=a,
                        judgment_checksum=payload_checksum(grade.model_dump(mode="json")),
                        status=grade.status,
                    )
                )
            segment = ObservedResultSegment(
                document=EvaluationResultSegment(
                    run_id=record.snapshot.run_id,
                    run_checksum=record.receipt.checksum,
                    journal_collection_id=collection,
                    journal_checksum=legacy.cases[0].journal_source_checksum,
                    round_number=number,
                    cases=tuple(reported),
                    unstarted=tuple(unstarted),
                ),
                scores=tuple(scores),
            )
            observed[record.snapshot.run_id, collection, number] = segment

    async def archive_window(
        record: EvaluationRunReadRecord, collection: UUID, choose: Callable[[int, str], bool]
    ) -> EvaluationSourceWindow:
        observe_window(record, collection, choose)
        first, second, third = [
            await service._archive_segment(
                actor, record, observed[record.snapshot.run_id, collection, number]
            )
            for number in (1, 2, 3)
        ]
        return EvaluationSourceWindow(
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            journal_collection_id=collection,
            rounds=(first, second, third),
        )

    def keep(number: int, case: str) -> bool:
        return number == 1 and case == "file_verify-N02"

    blocked = await archive_window(old, initial.journal_collection_id, keep)
    proposed = old.snapshot.model_copy(
        update={
            "run_id": uuid4(),
            "journal_opening": None,
            "privacy_opening": None,
        }
    )
    with pytest.raises(InvalidMutation, match="needs resolution"):
        await service.prepare_supplement(actor, proposed, (blocked,))

    grade = grades[1, "file_verify-N02"]
    grades[1, "file_verify-N02"] = grade.model_copy(
        update={
            "assertions": tuple(
                a.model_copy(update={"status": "passed"}) for a in grade.assertions
            ),
            "routing_correct": True,
            "status": "passed",
        }
    )
    previous = await archive_window(old, uuid4(), keep)
    expected = aggregate_case_judgments(old, tuple(grades.values()), tuple(costs.values()))

    async def read_segment(
        subject: AuthorizationSubject,
        run_id: UUID,
        collection_id: UUID,
        number: int,
        *,
        archived: SavedRound | None = None,
    ) -> ObservedResultSegment:
        assert subject == actor
        segment = observed[run_id, collection_id, number]
        if archived is not None:
            segment.require_same(archived)
        return segment

    async def read_segments(
        subject: AuthorizationSubject,
        run_id: UUID,
        collection_id: UUID,
        numbers: tuple[int, ...],
        *,
        archived: dict[int, SavedRound] | None = None,
        on_segment: Callable[[ObservedResultSegment], Awaitable[None]] | None = None,
        source_timeout_seconds: float = 4800,
    ) -> dict[int, ObservedResultSegment]:
        assert source_timeout_seconds > 0
        result = {}
        for number in numbers:
            segment = await read_segment(
                subject, run_id, collection_id, number, archived=(archived or {}).get(number)
            )
            result[number] = segment
            if on_segment is not None:
                await on_segment(segment)
        return result

    monkeypatch.setattr(x.service, "read_segment", read_segment)
    monkeypatch.setattr(x.service, "read_segments", read_segments)
    monkeypatch.setattr(x.f.writer, "_supplement_verifier", service.prepare_supplement)
    start = x.f.request_run.model_copy(update={"supplement_sources": (previous,)})
    receipt = await x.f.writer.create(actor, start, "supplement-original-run")
    assert await x.f.writer.create(actor, start, "supplement-original-run") == receipt
    new = await x.f.query_service._read(actor, receipt.run_id)
    assert new.snapshot.supplement is not None and new.snapshot.supplement.sources == (previous,)
    assert required_evaluation_tasks(new) == {
        a.task_id for a in receipt.tasks if not keep(a.round, a.case_id)
    }
    assert {
        assignment.task_id
        for assignment in x.f.rows[EvaluationCaseTask]
        if assignment.run_id == receipt.run_id and assignment.start_required
    } == required_evaluation_tasks(new)

    collection = uuid4()
    original_evidence = await x.f.get(Evidence, uuid5(initial.journal_collection_id, "evidence"))
    closing = {key: getattr(original_evidence, key) for key in Evidence.__table__.columns.keys()}
    closing.update(
        id=uuid5(collection, "evidence"),
        request_id=str(collection),
        verification_details={
            "receipt": {
                "collection_id": str(collection),
                "run_id": str(new.snapshot.run_id),
                "run_checksum": new.receipt.checksum,
            }
        },
    )
    x.f.rows[Evidence].append(Evidence(**closing))
    partial = await archive_window(new, uuid4(), lambda number, case: False)
    observe_window(new, collection, lambda number, case: not keep(number, case))

    incomplete = tuple(sorted((previous, partial), key=lambda w: w.run_id))
    with pytest.raises(InvalidMutation, match="every original case"):
        await service.read_supplement(actor, new.snapshot.run_id, incomplete)
    request = CaptureEvaluationResult(run_id=new.snapshot.run_id, journal_collection_id=collection)
    checkpoint: list[tuple[JournalArchiveReference, ...]] = []
    result = await service.capture(
        actor, request, "original-supplement", on_round_saved=checkpoint.append
    )
    assert result.judgment.rounds == expected.rounds and result.judgment.status == expected.status
    assert result.judgment.total_cost == expected.total_cost
    windows = result.receipt.document.source_windows
    assert windows is not None and len(windows) == 2 and previous in windows
    current = next(window for window in windows if window.run_id == new.snapshot.run_id)
    assert [len(rounds) for rounds in checkpoint] == [1, 2, 3]
    assert checkpoint[-1] == current.rounds
    assert len(x.f.rows[EvaluationResult]) == 1
    assert sum(c.run_id == old.snapshot.run_id for c in x.f.rows[EvaluationCaseResult]) == 1
    case = next(c for c in result.judgment.cases if keep(c.round_number, c.case_id))
    assert case == grades[1, "file_verify-N02"]
    assert result == await service.get(actor, result.receipt.document.result_id)
    assert result == await service.capture(
        actor, request, "original-supplement", confirmed_rounds=current.rounds
    )
    with pytest.raises(InvalidMutation, match="checkpoint differs"):
        await service.capture(
            actor, request, "original-supplement", confirmed_rounds=previous.rounds
        )
    with pytest.raises(InvalidMutation, match="original Task"):
        aggregate_case_judgments(new, result.judgment.cases, tuple(costs.values()))
    x.f.denied_actions.add("evaluation:read")
    with pytest.raises(AuthorizationDenied):
        await service.get(actor, result.receipt.document.result_id)
