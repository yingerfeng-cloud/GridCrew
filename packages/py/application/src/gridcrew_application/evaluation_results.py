"""Collect immutable derived results; never dispatch, advance Tasks, settle or publish."""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from operator import attrgetter
from typing import Protocol
from uuid import UUID, uuid5

from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.evaluation_adjudications import (
    EvaluationCaseJudgment,
    EvaluationRunJudgment,
)
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_results import (
    RESULT_KIND,
    RESULT_NAMESPACE,
    RESULT_SOURCE,
    ArchivedResultSegment,
    CaptureEvaluationResult,
    EvaluationResultDocument,
    EvaluationResultReceipt,
    EvaluationResultView,
    EvaluationSourceWindow,
    ResultRoundChecksums,
    ResultSegmentReferences,
)
from gridcrew_contracts.evaluation_runs import (
    EvaluationCaseSlot,
    EvaluationRunSnapshot,
    EvaluationSupplement,
)
from gridcrew_contracts.evaluation_workflow import (
    SCORE_ATTEMPT_SECONDS,
    SCORE_WRITE_RESERVE_SECONDS,
)
from gridcrew_contracts.model_first_business import FILE_RELEASE_SUPPLEMENTS
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application import evaluation_result_correction as correction
from gridcrew_application.artifacts import ArtifactService, EvidenceRecord
from gridcrew_application.evaluation_adjudications import (
    EvaluationAdjudicationService,
    EvaluationSourceTimeout,
    aggregate_case_judgments,
)
from gridcrew_application.evaluation_case_judgments import case_judgment_verifier_checksum
from gridcrew_application.evaluation_cohorts import (
    V58_FAILED_N03,
    V58_ORIGINAL_COLLECTOR,
    V58_SUPPLEMENT_SOURCES,
    compatible_source,
    is_v58_supplement_source,
    require_complete_cohort,
    require_v58_reused_cases,
    required_evaluation_tasks,
    source_case_verifier,
    supplement_source_checksum,
)
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_result_segments import (
    ObservedResultSegment,
    SavedRound,
    ScoredCase,
)
from gridcrew_application.evaluation_result_sources import EvaluationResultSources
from gridcrew_application.evaluation_run_queries import (
    EvaluationRunQueryService,
    EvaluationRunReadRecord,
)
from gridcrew_application.evaluation_runs import require_evaluation_action
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.policy import Action


@dataclass(frozen=True, slots=True)
class StoredEvaluationResult:
    receipt: EvaluationResultReceipt
    judgment: EvaluationRunJudgment
    request_hash: str


def result_request_hash(request: CaptureEvaluationResult) -> str:
    return payload_checksum(request.model_dump(mode="json"))


def result_id(subject: AuthorizationSubject, key: str) -> UUID:
    if not isinstance(key, str) or not key.strip() or key != key.strip() or len(key) > 128:
        raise InvalidMutation("A bounded exact evaluation result request key is required")
    return uuid5(RESULT_NAMESPACE, f"{subject.tenant_id}/{subject.principal_id}/{key}")


def result_source_read_seconds(document: EvaluationResultDocument) -> int:
    """A full segmented result reopens all original sources under the current reader's IAM."""
    if document.source_round_checksums is not None or document.source_windows is not None:
        return SCORE_ATTEMPT_SECONDS - SCORE_WRITE_RESERVE_SECONDS
    return 4800


def require_supplement_binding(
    record: EvaluationRunReadRecord, windows: tuple[EvaluationSourceWindow, ...] | None
) -> None:
    earlier = tuple(window for window in windows or () if window.run_id != record.snapshot.run_id)
    expected = supplement_source_checksum(earlier) if windows is not None else None
    plan = record.snapshot.supplement
    if record.snapshot.supplement_sources_checksum != expected or (
        plan is not None and plan.sources != earlier
    ):
        raise InvalidMutation("Supplement sources differ from the original pre-dispatch selection")
    if record.snapshot.run_id in FILE_RELEASE_SUPPLEMENTS and (
        plan is None or len(plan.pending) != 164 or expected != V58_SUPPLEMENT_SOURCES
    ):
        raise InvalidMutation("V58 supplement requires its exact authorized registration")


def validate_result_source(
    record: EvaluationRunReadRecord, stored: StoredEvaluationResult | EvaluationResultView
) -> None:
    d = stored.receipt.document
    s = record.snapshot
    require_supplement_binding(record, d.source_windows)
    cases = stored.judgment.cases
    if s.run_id in FILE_RELEASE_SUPPLEMENTS:
        require_v58_reused_cases([v for v in cases if is_v58_supplement_source(s, v.run_id)])
    assigned = {(v.round, v.case_id): v.task_id for v in record.receipt.tasks}
    source_runs = (
        tuple((v.run_id, v.run_checksum) for v in stored.judgment.source_runs)
        if stored.judgment.source_runs is not None
        else None
    )
    windows = (
        tuple((v.run_id, v.run_checksum) for v in d.source_windows)
        if d.source_windows is not None
        else None
    )
    if (
        (
            d.run_id,
            d.run_checksum,
            d.scope,
            d.candidate,
            d.dependency_checksum,
            d.suite_id,
            d.suite_version,
            d.suite_checksum,
            d.dataset,
            d.rules_checksum,
            d.configuration_checksum,
        )
        != (
            s.run_id,
            record.receipt.checksum,
            s.scope,
            s.candidate,
            s.dependency_checksum,
            s.suite_id,
            s.suite_version,
            s.suite_checksum,
            s.dataset,
            payload_checksum(s.rules.model_dump(mode="json")),
            s.configuration_checksum,
        )
        or (d.correction is not None and not correction.matches_original(d, s.rules))
        or d.result_checksum != payload_checksum(stored.judgment.model_dump(mode="json"))
        or stored.receipt.evidence_checksum != payload_checksum(d.model_dump(mode="json"))
        or (
            stored.judgment.run_id,
            stored.judgment.run_checksum,
            stored.judgment.verifier_checksum,
            stored.judgment.status,
        )
        != (d.run_id, d.run_checksum, d.verifier_checksum, d.status)
        or source_runs != windows
        or {(v.round_number, v.case_id) for v in cases} != assigned.keys()
        or any(
            v.verifier_checksum != source_case_verifier(s, v.run_id, d.verifier_checksum)
            or (
                (v.run_id == s.run_id or windows is None)
                and assigned[v.round_number, v.case_id] != v.task_id
            )
            for v in cases
        )
        or (stored.judgment.profile == "gridcrew.evaluation.run-judgment.v2")
        != s.rules.uses_observed_usage
    ):
        raise InvalidMutation(
            "Stored evaluation result differs from its exact original Run and cohort"
        )
    for value in stored.judgment.rounds:
        group = tuple(c for c in stored.judgment.cases if c.round_number == value.round_number)
        normal = tuple(c for c in group if c.normal_routing_case)
        if (
            len(group) != 60
            or len(normal) != 10
            or (
                value.normal_correct,
                value.normal_incorrect,
                value.normal_unknown,
                value.failed_cases,
                value.unknown_cases,
            )
            != (
                sum(c.routing_correct is True for c in normal),
                sum(c.routing_correct is False for c in normal),
                sum(c.routing_correct is None for c in normal),
                sum(c.hard_status == "failed" for c in group),
                sum(c.hard_status == "unknown" for c in group),
            )
        ):
            raise InvalidMutation("Stored round summary differs from its full original case slice")


class EvaluationResultAccess:
    def __init__(
        self, authorization: AuthorizationService, queries: EvaluationRunQueryService
    ) -> None:
        self.authorization, self.queries = authorization, queries

    async def require(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, *, write: bool
    ) -> ActorContext:
        current = await self.queries._read(subject, record.snapshot.run_id)
        if current != record:
            raise InvalidMutation("Evaluation result's original Run changed")
        s = record.snapshot
        context = await require_evaluation_action(
            self.authorization,
            subject,
            Action.EVALUATION_RUN if write else Action.EVALUATION_READ,
            ResourceScope(s.scope.tenant_id, s.scope.organization_id, s.scope.workspace_id),
            s.run_id,
            record.receipt.created_by,
        )
        if write:
            actor, decision = await self.authorization.authorize(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                request=AuthorizationRequest(
                    Action.EVIDENCE_CREATE.value,
                    "evidence",
                    None,
                    ResourceScope(s.scope.tenant_id, s.scope.organization_id, s.scope.workspace_id),
                ),
                resource=ResourceAttributes(subject.principal_id),
                source_fingerprint=subject.source_fingerprint,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if (
                actor is None
                or not decision.allowed
                or (
                    actor.tenant_id,
                    actor.principal_id,
                    actor.actor_type,
                    actor.authentication_method,
                )
                != (
                    subject.tenant_id,
                    subject.principal_id,
                    subject.actor_type,
                    subject.authentication_method,
                )
            ):
                raise AuthorizationDenied(
                    "Evaluation result capture requires current scoped Evidence creation"
                )
            context = replace(
                context,
                policy_versions=tuple(
                    sorted(set((*context.policy_versions, *decision.policy_versions)))
                ),
            )
        return context


class EvaluationResultStore(Protocol):
    async def find_round(
        self, scope: AssetScopeContract, collector: UUID, collection: UUID, node: str
    ) -> JournalArchiveReference | None: ...
    async def get(self, tenant: UUID, identity: UUID) -> StoredEvaluationResult | None: ...
    async def save(
        self,
        subject: AuthorizationSubject,
        request: CaptureEvaluationResult,
        key: str,
        record: EvaluationRunReadRecord,
        judgment: EvaluationRunJudgment,
        started_at: datetime,
        observed_at: datetime,
        *,
        segments: ResultSegmentReferences | None = None,
        source_round_checksums: ResultRoundChecksums | None = None,
    ) -> StoredEvaluationResult: ...


class EvaluationResultService:
    def __init__(
        self,
        adjudications: EvaluationAdjudicationService,
        access: EvaluationResultAccess,
        artifacts: ArtifactService,
        store: EvaluationResultStore,
        *,
        suites: EvaluationSuiteService | None = None,
    ) -> None:
        self._adjudications, self._access, self._artifacts, self._store = (
            adjudications,
            access,
            artifacts,
            store,
        )
        self._archives = EvaluationJournalArchives(artifacts)
        self._suites = suites

    async def capture_segment(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID, number: int
    ) -> JournalArchiveReference:
        record = await self._access.queries._read(subject, run_id)
        await self._access.require(subject, record, write=True)
        if subject.principal_id == record.snapshot.execution_principal_id:
            raise InvalidMutation("A business executor cannot seal its own assessment")
        observation = await self._adjudications.read_segment(subject, run_id, collection_id, number)
        await self._access.require(subject, record, write=True)
        return await self._archive_segment(subject, record, observation)

    async def _archive_segment(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        observation: ObservedResultSegment,
    ) -> JournalArchiveReference:
        document = observation.document
        if subject.principal_id == record.snapshot.execution_principal_id or (
            document.run_id,
            document.run_checksum,
        ) != (record.snapshot.run_id, record.receipt.checksum):
            raise InvalidMutation(
                "A segment requires its registered cohort and independent collector"
            )
        await self._access.require(subject, record, write=True)
        prefix = self._segment_prefix(subject, record, document.journal_collection_id)
        originals = []
        for judgment, _ in observation.scores:
            originals.append(
                await self._archives.upload(
                    subject,
                    record.snapshot.scope,
                    document.journal_collection_id,
                    f"{prefix}-case-{judgment.task_id.hex}",
                    judgment,
                    immutable=True,
                )
            )
        graph = ArchivedResultSegment(document=document, judgments=tuple(originals))
        return await self._archives.upload(
            subject,
            record.snapshot.scope,
            document.journal_collection_id,
            f"{prefix}-round-{document.round_number}",
            graph,
            immutable=True,
        )

    def _segment_prefix(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, collection_id: UUID
    ) -> str:
        if (
            record.snapshot.run_id == correction.RUN
            and correction.correction_for(record, self._adjudications._installed_rules())
            is not None
        ):
            if (subject.principal_id, collection_id) != (
                correction.REQUESTER,
                correction.CLOSING,
            ):
                raise InvalidMutation("Correction needs its original collector and closing")
            return "corrected-result"
        return "result"

    async def recognize_segment(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        collection_id: UUID,
        number: int,
        reference: JournalArchiveReference,
    ) -> ObservedResultSegment:
        await self._access.require(subject, record, write=False)
        saved = await self._segment_sources(subject, record, collection_id, number, reference)
        current = await self._adjudications.read_segment(
            subject, record.snapshot.run_id, collection_id, number
        )
        current.require_same(saved)
        await self._access.require(subject, record, write=False)
        return current

    async def _read_supplement_archives(
        self,
        subject: AuthorizationSubject,
        anchor: EvaluationRunReadRecord,
        windows: tuple[EvaluationSourceWindow, ...],
    ) -> tuple[
        dict[UUID, EvaluationRunReadRecord],
        list[tuple[EvaluationSourceWindow, int, SavedRound]],
    ]:
        run_id = anchor.snapshot.run_id
        if len(windows) < 2 or len({window.run_id for window in windows}) != len(windows):
            raise InvalidMutation("A supplement requires distinct original Run windows")
        if run_id not in {window.run_id for window in windows}:
            raise InvalidMutation("A supplement requires its original target Run window")
        require_supplement_binding(anchor, windows)
        sources = {run_id: anchor}
        archives: list[tuple[EvaluationSourceWindow, int, SavedRound]] = []
        for window in windows:
            record = sources.get(window.run_id)
            if record is None:
                record = await self._access.queries._read(subject, window.run_id)
            if record.receipt.checksum != window.run_checksum:
                raise InvalidMutation("Supplement window differs from its original registration")
            sources[window.run_id] = record
            for number, reference in enumerate(window.rounds, start=1):
                archived = await self._segment_sources(
                    subject, record, window.journal_collection_id, number, reference
                )
                archives.append((window, number, archived))
        return sources, archives

    async def read_supplement(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        windows: tuple[EvaluationSourceWindow, ...],
        *,
        captured_rounds: Mapping[int, ObservedResultSegment] | None = None,
    ) -> EvaluationRunJudgment:
        """Adjudicate the complete cohort from its protected physical windows."""
        permissions = await self._adjudications._permissions(subject)
        anchor = await self._access.queries._read(subject, run_id)
        sources, archives = await self._read_supplement_archives(subject, anchor, windows)
        retained = self._v58_retained_cases(anchor.snapshot, archives)
        identities = tuple(
            (v.run_id, v.run_checksum, v.round_number, v.case_id, v.task_id)
            for window, _, (_, cases) in archives
            if not is_v58_supplement_source(anchor.snapshot, window.run_id)
            for v in cases
        ) + tuple(
            (v.run_id, v.run_checksum, v.round_number, v.case_id, v.task_id) for v in retained
        )
        require_complete_cohort(anchor, identities, sources)
        if anchor.snapshot.supplement is not None and {
            task_id for source, _, _, _, task_id in identities if source == run_id
        } != required_evaluation_tasks(anchor):
            raise InvalidMutation(
                "Supplement observation differs from its pre-dispatch pending cases"
            )
        scores: list[ScoredCase] = []
        if retained:
            previous = next(
                w for w in windows if is_v58_supplement_source(anchor.snapshot, w.run_id)
            )
            scores.extend(
                await self._adjudications.authorize_archived_sources(
                    subject, previous.run_id, previous.journal_collection_id, retained=retained
                )
            )
        for window in windows:
            if is_v58_supplement_source(anchor.snapshot, window.run_id):
                continue
            saved = {number: value for source, number, value in archives if source == window}
            observed = dict(captured_rounds or {}) if window.run_id == run_id else {}
            missing = tuple(number for number in sorted(saved) if number not in observed)
            if missing:
                observed.update(
                    await self._adjudications.read_segments(
                        subject,
                        window.run_id,
                        window.journal_collection_id,
                        missing,
                        archived=saved,
                    )
                )
            for number, original in saved.items():
                observed[number].require_same(original)
                scores.extend(observed[number].scores)
        for record in sources.values():
            await self._access.require(subject, record, write=False)
        if permissions != await self._adjudications._permissions(subject):
            raise AuthorizationDenied("Current IAM changed during supplement adjudication")
        return aggregate_case_judgments(
            anchor,
            tuple(judgment for judgment, _ in scores),
            tuple(costs for _, costs in scores),
            allow_usage_based=anchor.snapshot.rules.uses_observed_usage,
            source_records=sources,
        )

    async def prepare_supplement(
        self,
        subject: AuthorizationSubject,
        target: EvaluationRunSnapshot,
        windows: tuple[EvaluationSourceWindow, ...],
    ) -> EvaluationSupplement:
        """Compute and verify the pending members before the creation transaction."""
        if target.run_id in FILE_RELEASE_SUPPLEMENTS and (
            subject.principal_id != V58_ORIGINAL_COLLECTOR
            or supplement_source_checksum(windows) != V58_SUPPLEMENT_SOURCES
        ):
            raise InvalidMutation(
                "V58 supplement must use its approved collector and three archives"
            )
        permissions = await self._adjudications._permissions(subject)
        pending = {(r, case.case_id) for r in (1, 2, 3) for case in target.cases}
        sources: dict[UUID, EvaluationRunReadRecord] = {}
        archives: list[tuple[EvaluationSourceWindow, int, SavedRound]] = []
        for window in windows:
            original = await self._access.queries._read(subject, window.run_id)
            try:
                compatible = compatible_source(target, original)
            except ValueError as error:
                raise InvalidMutation("Supplement uses an invalid original registration") from error
            if original.receipt.checksum != window.run_checksum or not compatible:
                raise InvalidMutation("Supplement differs from the frozen configuration or Run")
            sources[window.run_id] = original
            historical = is_v58_supplement_source(target, window.run_id)
            previous_count = len(pending)
            for number, reference in enumerate(window.rounds, start=1):
                archived = await self._segment_sources(
                    subject, original, window.journal_collection_id, number, reference
                )
                for judgment in () if historical else archived[1]:
                    slot = (judgment.round_number, judgment.case_id)
                    if slot not in pending:
                        raise InvalidMutation(
                            "Supplement sources conflict for the same frozen case"
                        )
                    if judgment.status != "passed":
                        raise InvalidMutation(
                            f"Original case {slot[0]}:{slot[1]} needs resolution before supplement"
                        )
                    pending.remove(slot)
                archives.append((window, number, archived))
            if not historical and len(pending) == previous_count:
                raise InvalidMutation("Supplement source contains no reusable case")
        retained = self._v58_retained_cases(target, archives)
        if retained:
            previous = next(w for w in windows if is_v58_supplement_source(target, w.run_id))
            await self._require_same_suite(subject, target, sources[previous.run_id].snapshot)
            pending.difference_update((v.round_number, v.case_id) for v in retained)
            if len(pending) != 164 or (1, "file_verify-N03") not in pending:
                raise InvalidMutation(
                    "V58 supplement must cover exactly the authorized missing cases"
                )
            await self._adjudications.authorize_archived_sources(
                subject, previous.run_id, previous.journal_collection_id, retained=retained
            )
        if not pending or len(pending) == 180:
            raise InvalidMutation("Supplement requires verified cases and a nonempty complement")
        for window, number, archived in archives:
            if archived[1] and not is_v58_supplement_source(target, window.run_id):
                await self._adjudications.read_segment(
                    subject, window.run_id, window.journal_collection_id, number, archived=archived
                )
        for original in sources.values():
            await self._access.require(subject, original, write=False)
        if permissions != await self._adjudications._permissions(subject):
            raise AuthorizationDenied("Current IAM changed during supplement preparation")
        return EvaluationSupplement(
            sources=windows,
            pending=tuple(EvaluationCaseSlot(round=r, case_id=c) for r, c in sorted(pending)),
        )

    @staticmethod
    def _v58_retained_cases(
        target: EvaluationRunSnapshot,
        archives: list[tuple[EvaluationSourceWindow, int, SavedRound]],
    ) -> tuple[EvaluationCaseJudgment, ...]:
        if target.run_id not in FILE_RELEASE_SUPPLEMENTS:
            return ()
        prior = [
            v
            for w, _, (_, cases) in archives
            if is_v58_supplement_source(target, w.run_id)
            for v in cases
        ]
        failed = [v for v in prior if v.status != "passed"]
        if (
            len(failed) != 1
            or payload_checksum(failed[0].model_dump(mode="json")) != V58_FAILED_N03
        ):
            raise InvalidMutation("V58 supplement must retain the original N03 failure separately")
        passed = tuple(v for v in prior if v.status == "passed")
        require_v58_reused_cases(passed)
        return passed

    async def _require_same_suite(
        self,
        subject: AuthorizationSubject,
        target: EvaluationRunSnapshot,
        original: EvaluationRunSnapshot,
    ) -> None:
        if self._suites is None:
            raise InvalidMutation("V58 supplement requires the original authorized suite reader")
        before = await self._suites.get_version(subject, original.suite_id, original.suite_version)
        after = await self._suites.get_version(subject, target.suite_id, target.suite_version)
        if (before.checksum, after.checksum) != (
            original.suite_checksum,
            target.suite_checksum,
        ) or after.snapshot.model_copy(
            update={"version": original.suite_version, "rules": original.rules}
        ) != before.snapshot:
            raise InvalidMutation("V58 supplement requires safety, policy and dataset equivalence")

    async def _target_supplement_window(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        collection_id: UUID,
        confirmed_rounds: tuple[JournalArchiveReference, ...],
        on_round_saved: Callable[[tuple[JournalArchiveReference, ...]], None] | None,
        source_timeout_seconds: float,
    ) -> tuple[EvaluationSourceWindow, dict[int, ObservedResultSegment]]:
        if len(confirmed_rounds) > 3:
            raise InvalidMutation("Native score checkpoint exceeds the registered three rounds")
        prefix = self._segment_prefix(subject, record, collection_id)
        references = {}
        archived = {}
        for number in (1, 2, 3):
            reference = await self._store.find_round(
                record.snapshot.scope,
                subject.principal_id,
                collection_id,
                f"{prefix}-round-{number}",
            )
            if number <= len(confirmed_rounds) and reference != confirmed_rounds[number - 1]:
                raise InvalidMutation(
                    "Native supplement checkpoint differs from its original upload"
                )
            if reference is not None:
                references[number] = reference
                archived[number] = await self._segment_sources(
                    subject, record, collection_id, number, reference
                )

        async def save_round(observed: ObservedResultSegment) -> None:
            number = observed.document.round_number
            if number not in references:
                references[number] = await self._archive_segment(subject, record, observed)
            if on_round_saved is not None:
                on_round_saved(tuple(references[i] for i in range(1, number + 1)))

        captured = await self._adjudications.read_segments(
            subject,
            record.snapshot.run_id,
            collection_id,
            (1, 2, 3),
            archived=archived,
            on_segment=save_round,
            source_timeout_seconds=source_timeout_seconds,
        )
        return EvaluationSourceWindow(
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            journal_collection_id=collection_id,
            rounds=(references[1], references[2], references[3]),
        ), captured

    async def _segment_sources(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        collection_id: UUID,
        number: int,
        reference: JournalArchiveReference,
    ) -> SavedRound:
        if reference.uploaded_by == record.snapshot.execution_principal_id:
            raise InvalidMutation("Segment must come from an independent collector")
        archive = await self._archives.read(
            subject, record.snapshot.scope, reference, ArchivedResultSegment
        )
        stored = archive.document
        if (
            stored.run_id,
            stored.run_checksum,
            stored.journal_collection_id,
            stored.round_number,
        ) != (record.snapshot.run_id, record.receipt.checksum, collection_id, number):
            raise InvalidMutation("Segment belongs to another registered source or round")
        assignments = tuple(case.assignment for case in stored.cases) + stored.unstarted
        if set(assignments) != {a for a in record.receipt.tasks if a.round == number}:
            raise InvalidMutation("Archived segment differs from its preassigned round")
        cases = []
        for case, ref in zip(stored.cases, archive.judgments, strict=True):
            original = await self._archives.read(
                subject, record.snapshot.scope, ref, EvaluationCaseJudgment
            )
            if ref.uploaded_by != reference.uploaded_by or (
                original.run_id,
                original.run_checksum,
                original.round_number,
                original.case_id,
                original.task_id,
                original.journal_source_checksum,
                original.status,
                payload_checksum(original.model_dump(mode="json")),
            ) != (
                stored.run_id,
                stored.run_checksum,
                number,
                case.assignment.case_id,
                case.assignment.task_id,
                stored.journal_checksum,
                case.status,
                case.judgment_checksum,
            ):
                raise InvalidMutation("Protected original differs from the saved case judgment")
            cases.append(original)
        return stored, tuple(cases)

    async def _evidence(
        self, subject: AuthorizationSubject, stored: StoredEvaluationResult
    ) -> EvidenceRecord:
        r = stored.receipt
        d = r.document
        evidence = await self._artifacts.get_evidence(subject, r.evidence_id)
        if (
            evidence.source_kind != RESULT_KIND
            or evidence.source != RESULT_SOURCE
            or evidence.schema_version != 1
            or evidence.verification_status != "verified"
            or evidence.checksum != r.evidence_checksum
            or evidence.verification_details != d.model_dump(mode="json")
            or (
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.actor_id,
            )
            != (d.scope.tenant_id, d.scope.organization_id, d.scope.workspace_id, d.created_by)
            or evidence.request_id != str(d.result_id)
            or evidence.data_time != d.created_at
            or evidence.created_at != d.created_at
            or evidence.service_or_model_version != d.verifier_checksum
        ):
            raise InvalidMutation("Evaluation result lacks its exact protected Evidence")
        return evidence

    async def _view(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        stored: StoredEvaluationResult,
        *,
        source_timeout_seconds: float = 4800,
    ) -> EvaluationResultView:
        await self._access.require(subject, record, write=False)
        validate_result_source(record, stored)
        before = await self._evidence(subject, stored)
        # Reuse complete source authorization; an archive does not launder revoked
        # Task, Artifact, Approval, model/cost or service-journal read permissions.
        document = stored.receipt.document
        if document.source_windows is not None:
            try:
                async with asyncio.timeout(source_timeout_seconds):
                    current = await self.read_supplement(
                        subject, document.run_id, document.source_windows
                    )
            except TimeoutError:
                raise EvaluationSourceTimeout(
                    "Supplement read exceeded its source time bound"
                ) from None
            if await self._evidence(subject, stored) != before:
                raise InvalidMutation(
                    "Evaluation result Evidence changed during current source reads"
                )
            await self._access.require(subject, record, write=False)
            return EvaluationResultView(
                receipt=stored.receipt,
                judgment=stored.judgment,
                freshness="same_as_current_sources"
                if current == stored.judgment
                else "changed_since_collection",
            )
        source_reads = EvaluationResultSources()
        saved_rounds: dict[int, SavedRound] = {}
        for number, ref in enumerate(document.segments or (), 1):
            segment, cases = await self._segment_sources(
                subject, record, document.journal_collection_id, number, ref
            )
            if segment.unstarted or cases != tuple(
                c for c in stored.judgment.cases if c.round_number == number
            ):
                raise InvalidMutation(
                    "Stored result does not match all three original round archives"
                )
            saved_rounds[number] = (segment, cases)
        if (
            document.correction is not None
            and correction.matches_current(document, self._adjudications._installed_rules())
        ) or self._adjudications.compatible_current_code(record):
            current = await self._adjudications.read_run(
                subject,
                record.snapshot.run_id,
                document.journal_collection_id,
                saved_rounds=saved_rounds,
                source_reads=source_reads,
                saved_source_checksums=document.source_round_checksums,
                source_timeout_seconds=source_timeout_seconds,
            )
            if document.source_round_checksums is None:
                same = payload_checksum(current.model_dump(mode="json")) == document.result_checksum
            else:
                same = (
                    source_reads.checksums == document.source_round_checksums
                    and current.model_dump(exclude={"cases"})
                    == stored.judgment.model_dump(exclude={"cases"})
                )
        else:
            await self._adjudications.authorize_archived_sources(
                subject, record.snapshot.run_id, stored.receipt.document.journal_collection_id
            )
            same = False
        if await self._evidence(subject, stored) != before:
            raise InvalidMutation("Evaluation result Evidence changed during current source reads")
        await self._access.require(subject, record, write=False)
        return EvaluationResultView(
            receipt=stored.receipt,
            judgment=stored.judgment,
            freshness="same_as_current_sources" if same else "changed_since_collection",
            reader_proof_checksum=source_reads.reader_proof_checksum,
        )

    async def get(self, subject: AuthorizationSubject, identity: UUID) -> EvaluationResultView:
        stored = await self._store.get(subject.tenant_id, identity)
        if stored is None or stored.receipt.document.scope.tenant_id != subject.tenant_id:
            raise ResourceNotFound("Evaluation result not found")
        record = await self._access.queries._read(subject, stored.receipt.document.run_id)
        return await self._view(
            subject,
            record,
            stored,
            source_timeout_seconds=result_source_read_seconds(stored.receipt.document),
        )

    async def read_published_supplement(
        self, subject: AuthorizationSubject, original: EvaluationResultReceipt
    ) -> EvaluationResultView:
        """Reauthorize the stored baseline; its caller verifies the original publication."""
        document = original.document
        windows = document.source_windows
        if document.status != "passed" or windows is None:
            raise InvalidMutation("Historical baseline requires a passing published supplement")
        permissions = await self._adjudications._permissions(subject)
        record = await self._access.queries._read(subject, document.run_id)
        stored = await self._store.get(subject.tenant_id, document.result_id)
        if stored is None or stored.receipt != original:
            raise InvalidMutation("Historical baseline no longer matches its published receipt")
        await self._access.require(subject, record, write=False)
        validate_result_source(record, stored)
        before = await self._evidence(subject, stored)
        sources, archives = await self._read_supplement_archives(subject, record, windows)
        judgments = [
            case
            for window, _, (_, cases) in archives
            if not is_v58_supplement_source(record.snapshot, window.run_id)
            for case in cases
        ]
        judgments.extend(self._v58_retained_cases(record.snapshot, archives))
        key = attrgetter("round_number", "case_id")
        if sorted(judgments, key=key) != sorted(stored.judgment.cases, key=key):
            raise InvalidMutation("Protected original judgments differ from the published baseline")
        for source in sources.values():
            await self._access.require(subject, source, write=False)
        for case in judgments:
            await self._access.queries._tasks.get_task(subject, case.task_id)
        if await self._evidence(subject, stored) != before or (
            await self._adjudications._permissions(subject) != permissions
        ):
            raise AuthorizationDenied("Historical baseline Evidence or current IAM changed")
        return EvaluationResultView(
            receipt=stored.receipt,
            judgment=stored.judgment,
            freshness="changed_since_collection",
        )

    async def capture(
        self,
        subject: AuthorizationSubject,
        request: CaptureEvaluationResult,
        key: str,
        *,
        confirmed_rounds: tuple[JournalArchiveReference, ...] = (),
        on_round_saved: Callable[[tuple[JournalArchiveReference, ...]], None] | None = None,
        source_timeout_seconds: float = 4800,
    ) -> EvaluationResultView:
        request = CaptureEvaluationResult.model_validate(request.model_dump())
        identity = result_id(subject, key)
        record = await self._access.queries._read(subject, request.run_id)
        await self._access.require(subject, record, write=True)
        started = datetime.now(UTC)
        deadline = asyncio.get_running_loop().time() + source_timeout_seconds
        captured_rounds: dict[int, ObservedResultSegment] = {}
        plan = record.snapshot.supplement
        if plan is not None and request.source_windows is None:
            try:
                async with asyncio.timeout_at(deadline):
                    own_window, captured_rounds = await self._target_supplement_window(
                        subject,
                        record,
                        request.journal_collection_id,
                        confirmed_rounds,
                        on_round_saved,
                        source_timeout_seconds,
                    )
            except TimeoutError:
                raise EvaluationSourceTimeout(
                    "Supplement round collection exceeded its source time bound"
                ) from None
            request = CaptureEvaluationResult(
                run_id=request.run_id,
                journal_collection_id=request.journal_collection_id,
                source_windows=tuple(
                    sorted((*plan.sources, own_window), key=lambda source: source.run_id)
                ),
            )
            confirmed_rounds, on_round_saved = (), None
        require_supplement_binding(record, request.source_windows)
        if request.run_id == correction.RUN and not self._adjudications.compatible_current_code(
            record
        ):
            if (identity, key, request.journal_collection_id) != (
                correction.RESULT,
                correction.KEY,
                correction.CLOSING,
            ):
                raise InvalidMutation("Correction needs the approved original request and closing")
        existing = await self._store.get(subject.tenant_id, identity)
        if existing is not None:
            if existing.request_hash != result_request_hash(request):
                raise IdempotencyConflict(
                    "Evaluation result key belongs to different original sources"
                )
            return await self._view(
                subject, record, existing, source_timeout_seconds=source_timeout_seconds
            )
        segments = None
        source_reads = EvaluationResultSources()
        if request.source_windows is not None:
            if confirmed_rounds or on_round_saved is not None:
                raise InvalidMutation(
                    "Supplement capture requires its own original round references"
                )
            try:
                async with asyncio.timeout_at(deadline):
                    current = await self.read_supplement(
                        subject,
                        request.run_id,
                        request.source_windows,
                        captured_rounds=captured_rounds,
                    )
            except TimeoutError:
                raise EvaluationSourceTimeout(
                    "Supplement capture exceeded its source time bound"
                ) from None
        elif (
            record.snapshot.rules.uses_observed_usage
            and record.snapshot.privacy_opening is not None
        ):
            references: dict[int, JournalArchiveReference] = {}
            archives: dict[int, SavedRound] = {}
            confirmed: dict[int, SavedRound] = {}
            if len(confirmed_rounds) > 3:
                raise InvalidMutation("Native score checkpoint exceeds the registered three rounds")
            prefix = self._segment_prefix(subject, record, request.journal_collection_id)
            for number in (1, 2, 3):
                ref = await self._store.find_round(
                    record.snapshot.scope,
                    subject.principal_id,
                    request.journal_collection_id,
                    f"{prefix}-round-{number}",
                )
                if number <= len(confirmed_rounds) and ref != confirmed_rounds[number - 1]:
                    raise InvalidMutation(
                        "Native score checkpoint differs from its original upload"
                    )
                if ref is not None:
                    archives[number] = await self._segment_sources(
                        subject, record, request.journal_collection_id, number, ref
                    )
                    references[number] = ref
                    if number <= len(confirmed_rounds):
                        confirmed[number] = archives[number]

            async def save_segment(observation: ObservedResultSegment) -> None:
                number = observation.document.round_number
                await self._access.require(subject, record, write=True)
                if number not in archives:
                    references[number] = await self._archive_segment(subject, record, observation)
                elif number not in confirmed:
                    # An ordinary upload identifies bytes, never a prior adjudication.
                    observation.require_same(archives[number])
                if on_round_saved is not None:
                    on_round_saved(tuple(references[i] for i in range(1, number + 1)))

            current = await self._adjudications.read_run(
                subject,
                request.run_id,
                request.journal_collection_id,
                on_segment=save_segment,
                saved_rounds=confirmed,
                source_reads=source_reads,
                # Older uploads can reject a conflicting item immediately. Only the native
                # checkpoints above authorize accepting a round after a single source read.
                protected_cases={
                    case.task_id: case for _, cases in archives.values() for case in cases
                },
                source_timeout_seconds=source_timeout_seconds,
            )
            segments = (references[1], references[2], references[3])
        else:
            current = await self._adjudications.read_run(
                subject,
                request.run_id,
                request.journal_collection_id,
                source_timeout_seconds=source_timeout_seconds,
            )
        judgment = EvaluationRunJudgment.model_validate(current.model_dump())
        if judgment.verifier_checksum != case_judgment_verifier_checksum(
            usage_based=record.snapshot.rules.uses_observed_usage
        ):
            raise InvalidMutation(
                "Evaluation capture requires the actual current trusted adjudicator"
            )
        observed = datetime.now(UTC)
        await self._access.require(subject, record, write=True)
        stored = await self._store.save(
            subject,
            request,
            key,
            record,
            judgment,
            started,
            observed,
            segments=segments,
            source_round_checksums=source_reads.checksums,
        )
        validate_result_source(record, stored)
        await self._evidence(subject, stored)
        await self._access.require(subject, record, write=False)
        return EvaluationResultView(
            receipt=stored.receipt,
            judgment=stored.judgment,
            freshness="same_as_current_sources"
            if stored.judgment == judgment
            else "changed_since_collection",
            reader_proof_checksum=source_reads.reader_proof_checksum,
        )
