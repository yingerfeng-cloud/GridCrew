"""Read closed native chains for registered evaluation Tasks."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from uuid import UUID

from gridcrew_contracts.evaluation_journal_closings import (
    ClosedEvaluationCaseBoundary,
    EvaluationJournalNativeBoundary,
    EvaluationJournalNativePart,
    JournalArchiveReference,
)
from gridcrew_contracts.evaluation_runs import EvaluationCaseTaskReference
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_cohorts import required_evaluation_tasks
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord


class EvaluationJournalNativeBoundaries:
    def __init__(
        self,
        native: EvaluationCaseNativeSourceService,
        *,
        interrupted_cases: Callable[
            [AuthorizationSubject, EvaluationRunReadRecord], Awaitable[Mapping[UUID, str]]
        ]
        | None = None,
    ) -> None:
        self._native = native
        self._interrupted = interrupted_cases

    async def read(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        *,
        interrupted: bool = False,
    ) -> EvaluationJournalNativeBoundary:
        assignments = sorted(record.receipt.tasks, key=lambda t: (t.round, t.case_id))
        unstarted: tuple[UUID, ...] = ()
        covered = None
        if interrupted:
            if self._interrupted is None:
                raise InvalidMutation(
                    "Interrupted journal requires the protected original runtime reader"
                )
            covered = dict(await self._interrupted(subject, record))
            all_ids = {a.task_id for a in assignments}
            if not 0 < len(covered) < len(all_ids) or not covered.keys() <= all_ids:
                raise InvalidMutation(
                    "Interrupted runtime does not cover original registered Tasks"
                )
            if record.snapshot.supplement is not None and not (
                covered.keys() <= required_evaluation_tasks(record)
            ):
                raise InvalidMutation("Native window includes a case outside its supplement plan")
            unstarted = tuple(sorted(all_ids - covered.keys()))
            assignments = [a for a in assignments if a.task_id in covered]
        cases = await self._closed_cases(subject, record, assignments)
        if covered is not None and covered != {c.task_id: c.native_source_checksum for c in cases}:
            raise InvalidMutation(
                "Current native sources differ from the protected interrupted window"
            )
        return EvaluationJournalNativeBoundary(
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            cases=cases,
            unstarted_task_ids=unstarted,
        )

    async def read_part(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        round_number: int,
        case_ids: Sequence[str],
    ) -> EvaluationJournalNativePart:
        if type(round_number) is not int or round_number not in (1, 2, 3):
            raise InvalidMutation("Native source part requires one registered round")
        if isinstance(case_ids, str) or not 1 <= len(case_ids) <= 60:
            raise InvalidMutation("Native source part requires 1 to 60 distinct registered cases")
        requested = set(case_ids)
        assignments = sorted(
            (t for t in record.receipt.tasks if t.round == round_number and t.case_id in requested),
            key=lambda t: t.case_id,
        )
        if len(assignments) != len(requested) or len(requested) != len(case_ids):
            raise InvalidMutation("Native source part requires distinct original assignments")
        cases = await self._closed_cases(subject, record, assignments)
        return EvaluationJournalNativePart(
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            round_number=round_number,
            cases=cases,
        )

    async def _closed_cases(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        assignments: Sequence[EvaluationCaseTaskReference],
    ) -> tuple[ClosedEvaluationCaseBoundary, ...]:
        cases = []
        history_bytes = events = 0
        async with asyncio.timeout(600):
            for assignment in assignments:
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
        return tuple(cases)

    async def read_archived_case(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        round_number: int,
        case_id: str,
        archives: EvaluationJournalArchives,
        reference: JournalArchiveReference,
    ) -> EvaluationJournalNativePart:
        if reference.uploaded_by == record.snapshot.execution_principal_id:
            raise InvalidMutation("A business executor cannot supply its own collection")
        original = await archives.read(
            subject, record.snapshot.scope, reference, EvaluationJournalNativePart
        )
        current = await self.read_part(subject, record, round_number, (case_id,))
        if (original.run_id, original.run_checksum, original.round_number) != (
            current.run_id,
            current.run_checksum,
            current.round_number,
        ) or tuple(c for c in original.cases if c.case_id == case_id) != current.cases:
            raise InvalidMutation("Archived native case differs from its original registered Task")
        if (
            await archives.read(subject, record.snapshot.scope, reference, type(original))
            != original
        ):
            raise InvalidMutation("The protected native case changed during source verification")
        return current


def journal_native_boundary_checksum(boundary: EvaluationJournalNativeBoundary) -> str:
    return payload_checksum(boundary.model_dump(mode="json"))
