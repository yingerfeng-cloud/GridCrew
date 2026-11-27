"""Bind a saved round to the complete preassigned cohort and its sealed service journal."""

from collections.abc import Sequence
from dataclasses import dataclass

from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_journal_reconciliation import EvaluationJournalReconciliation
from gridcrew_contracts.evaluation_results import EvaluationResultSegment, SegmentCaseResult
from gridcrew_contracts.evaluation_runs import EvaluationCaseTaskReference
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord

type ScoredCase = tuple[EvaluationCaseJudgment, EvaluationCaseCostSources]
type SavedRound = tuple[EvaluationResultSegment, tuple[EvaluationCaseJudgment, ...]]


class ArchivedRoundChanged(InvalidMutation):
    """The independently observed round differs from the protected judgments."""


@dataclass(frozen=True, slots=True)
class ObservedResultSegment:
    document: EvaluationResultSegment
    scores: tuple[ScoredCase, ...]

    def require_same(self, saved: SavedRound) -> None:
        document, cases = saved
        if self.document != document or tuple(judgment for judgment, _ in self.scores) != cases:
            raise ArchivedRoundChanged(
                "Independent segment read differs from its protected original"
            )


def round_assignments(
    record: EvaluationRunReadRecord, journal: EvaluationJournalReconciliation, number: int
) -> tuple[tuple[EvaluationCaseTaskReference, ...], tuple[EvaluationCaseTaskReference, ...]]:
    receipt = record.receipt
    assignments = {a.task_id: a for a in receipt.tasks}
    absent = set(journal.unstarted_task_ids)
    closed = {c.task_id for c in journal.cases}
    if (
        type(number) is not int
        or number not in (1, 2, 3)
        or (journal.closing.run_id, journal.closing.run_checksum)
        != (receipt.run_id, receipt.checksum)
        or closed | absent != assignments.keys()
        or closed & absent
        or any(
            (c.run_id, c.run_checksum, c.round_number, c.case_id)
            != (
                receipt.run_id,
                receipt.checksum,
                assignments[c.task_id].round,
                assignments[c.task_id].case_id,
            )
            for c in journal.cases
        )
    ):
        raise InvalidMutation("Segment requires the journal of the entire registered cohort")
    group = sorted((a for a in receipt.tasks if a.round == number), key=lambda a: a.case_id)
    return tuple(a for a in group if a.task_id in closed), tuple(
        a for a in group if a.task_id in absent
    )


def observe_result_segment(
    record: EvaluationRunReadRecord,
    journal: EvaluationJournalReconciliation,
    number: int,
    scores: Sequence[ScoredCase],
) -> ObservedResultSegment:
    closed, absent = round_assignments(record, journal, number)
    facts = {case.task_id: case for case in journal.cases}
    journal_checksum = payload_checksum(journal.model_dump(mode="json"))
    if len(scores) != len(closed):
        raise InvalidMutation("A segment must include every observed case of its original round")
    cases = []
    for assignment, (judgment, costs) in zip(closed, scores, strict=True):
        fact = facts[assignment.task_id]
        identity = (
            record.receipt.run_id,
            record.receipt.checksum,
            number,
            assignment.case_id,
            assignment.task_id,
        )
        model = costs.models
        if (
            (
                judgment.run_id,
                judgment.run_checksum,
                judgment.round_number,
                judgment.case_id,
                judgment.task_id,
            )
            != identity
            or (model.run_id, model.run_checksum, model.round_number, model.case_id, model.task_id)
            != identity
            or judgment.native_source_checksum != fact.native_source_checksum
            or judgment.content_source_checksum != fact.content_source_checksum
            or judgment.journal_source_checksum != journal_checksum
            or judgment.cost_source_checksum != payload_checksum(costs.model_dump(mode="json"))
        ):
            raise InvalidMutation("Segment judgment differs from its original case or cost sources")
        cases.append(
            SegmentCaseResult(
                assignment=assignment,
                judgment_checksum=payload_checksum(judgment.model_dump(mode="json")),
                status=judgment.status,
            )
        )
    document = EvaluationResultSegment(
        run_id=record.receipt.run_id,
        run_checksum=record.receipt.checksum,
        round_number=number,
        journal_collection_id=journal.closing.collection_id,
        journal_checksum=journal_checksum,
        cases=tuple(cases),
        unstarted=absent,
    )
    return ObservedResultSegment(document, tuple(scores))
