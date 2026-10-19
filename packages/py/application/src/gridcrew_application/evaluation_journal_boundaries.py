"""Read every original Task's native chain; no polling, lifecycle changes or scoring."""

import asyncio

from gridcrew_contracts.evaluation_journal_closings import (
    ClosedEvaluationCaseBoundary,
    EvaluationJournalNativeBoundary,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord


class EvaluationJournalNativeBoundaries:
    def __init__(self, native: EvaluationCaseNativeSourceService) -> None:
        self._native = native

    async def read(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> EvaluationJournalNativeBoundary:
        cases = []
        history_bytes = events = 0
        async with asyncio.timeout(600):
            for assignment in sorted(record.receipt.tasks, key=lambda t: (t.round, t.case_id)):
                source = await self._native.read_case(
                    subject, record.snapshot.run_id, assignment.round, assignment.case_id
                )
                if (
                    source.run_id,
                    source.run_checksum,
                    source.round_number,
                    source.case_id,
                    source.task_id,
                ) != (
                    record.snapshot.run_id,
                    record.receipt.checksum,
                    assignment.round,
                    assignment.case_id,
                    assignment.task_id,
                ):
                    raise InvalidMutation(
                        "Closing source differs from its original case assignment"
                    )
                final = source.runs[-1]
                if (
                    final.status == "running"
                    or final.status == "continued_as_new"
                    or final.closed_at is None
                ):
                    raise InvalidMutation(
                        "Journal closing requires all original native parents closed"
                    )
                history_bytes += sum(r.history_bytes for r in source.runs)
                events += sum(r.event_count for r in source.runs)
                if history_bytes > 134217728 or events > 131072:
                    raise InvalidMutation(
                        "Evaluation closing native cohort exceeds its source bound"
                    )
                cases.append(
                    ClosedEvaluationCaseBoundary(
                        round_number=assignment.round,
                        case_id=assignment.case_id,
                        task_id=assignment.task_id,
                        namespace=final.target.namespace,
                        workflow_id=final.target.workflow_id,
                        final_run_id=final.target.run_id,
                        run_ids=tuple(r.target.run_id for r in source.runs),
                        status=final.status,
                        closed_at=final.closed_at,
                        native_source_checksum=native_model_source_checksum(source),
                        unsettled_native_activities=sum(
                            a.state == "pending" for r in source.runs for a in r.activities
                        ),
                    )
                )
        return EvaluationJournalNativeBoundary(
            run_id=record.snapshot.run_id, run_checksum=record.receipt.checksum, cases=tuple(cases)
        )


def journal_native_boundary_checksum(boundary: EvaluationJournalNativeBoundary) -> str:
    return payload_checksum(boundary.model_dump(mode="json"))
