"""Attribute every archived entry to original dispatches; preserve all ambiguity and failures."""

import asyncio
import hashlib
from collections import defaultdict
from importlib.resources import files
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_journal_reconciliation import (
    EvaluationCaseJournalRequests,
    EvaluationJournalReconciliation,
    EvaluationPreparationJournalReconciliation,
    EvaluationPriorFaultJournalSources,
    HistoricalJournalRequest,
    JournalAttributionStatus,
    JournalEntryAttribution,
    JournalRequestAttribution,
    PreparationJournalEntryAttribution,
    PreparationJournalRequest,
    PreparationJournalRequestAttribution,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.service_journals import DocumentJournalEntry, PublicationJournalEntry
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.evaluation_journal_sources import (
    CapturedJournalSources,
    EvaluationJournalCapturedSourceService,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import AuthorizationSnapshot


class EvaluationJournalRequestReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseJournalRequests: ...


class EvaluationPriorFaultJournalReader(Protocol):
    async def read_prior_faults(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> EvaluationPriorFaultJournalSources | None:
        """Rebuild from controlled records, raw Artifact/Evidence and actual case bindings."""
        ...


def validate_prior_fault_sources(
    record: EvaluationRunReadRecord, sources: EvaluationPriorFaultJournalSources
) -> EvaluationPriorFaultJournalSources:
    sources = EvaluationPriorFaultJournalSources.model_validate(sources.model_dump(mode="json"))
    s, d = record.snapshot, record.snapshot.dataset
    if (
        sources.run_id,
        sources.run_checksum,
        sources.scope,
        sources.dataset_id,
        sources.dataset_version,
        sources.dataset_checksum,
    ) != (s.run_id, record.receipt.checksum, s.scope, d.dataset_id, d.version, d.checksum):
        raise InvalidMutation("Prior journal sources change their original Run/Dataset scope")
    cases = {case.case_id: case.goal_input for case in s.cases}
    if any(cases.get(b.case_id) != b.goal_input for b in sources.bindings):
        raise InvalidMutation("Prior journal binding changes its actual case goal Artifact")
    return sources


def _preparation_key(request: PreparationJournalRequest) -> tuple[object, ...]:
    return request.instance_id, request.request_key, request.document_key, request.document_version


def reconcile_preparation_journals(
    record: EvaluationRunReadRecord, sources: EvaluationPriorFaultJournalSources
) -> EvaluationPreparationJournalReconciliation:
    sources = validate_prior_fault_sources(record, sources)
    expected = {o.observation_id: o for o in sources.observations}
    by_key: dict[tuple[object, ...], list[UUID]] = defaultdict(list)
    for request in sources.observations:
        by_key[_preparation_key(request)].append(request.observation_id)
    seen: set[tuple[object, ...]] = set()
    entries: list[PreparationJournalEntryAttribution] = []
    per_observation: dict[UUID, list[int]] = defaultdict(list)
    for request in sources.observations:
        for page in request.window.pages:
            original_entries: tuple[DocumentJournalEntry | PublicationJournalEntry, ...] = (
                *page.document_entries,
                *page.publication_entries,
            )
            for entry in original_entries:
                physical = (
                    page.instance_id,
                    "document" if isinstance(entry, DocumentJournalEntry) else "publication",
                    entry.sequence,
                )
                if physical in seen:
                    raise InvalidMutation("Preparation windows duplicate a physical journal entry")
                seen.add(physical)
                candidates = (
                    tuple(
                        sorted(
                            by_key.get(
                                (
                                    page.instance_id,
                                    entry.request_key,
                                    entry.document_key,
                                    entry.document_version,
                                ),
                                (),
                            )
                        )
                    )
                    if isinstance(entry, DocumentJournalEntry)
                    else ()
                )
                for candidate in candidates:
                    per_observation[candidate].append(len(entries))
                entries.append(
                    PreparationJournalEntryAttribution(
                        window_observation_id=request.observation_id,
                        instance_id=page.instance_id,
                        entry=entry,
                        candidate_observation_ids=candidates,
                        verification="unattributed",
                    )
                )
    for index, attributed in enumerate(entries):
        candidates = attributed.candidate_observation_ids
        status: JournalAttributionStatus = "unattributed"
        if len(candidates) > 1:
            status = "ambiguous"
        elif candidates:
            identity = candidates[0]
            request = expected[identity]
            entry = attributed.entry
            status = (
                "duplicate_request"
                if len(per_observation[identity]) != 1
                else (
                    "response_status_match"
                    if (
                        isinstance(entry, DocumentJournalEntry)
                        and attributed.window_observation_id == identity
                        and entry.sequence == request.journal_sequence
                        and entry.status == request.response_status
                        and request.authorized_at
                        <= entry.observed_at
                        <= request.response_observed_at
                        and entry.receipt_id is None
                        and entry.receipt_sha256 is None
                    )
                    else "mismatch"
                )
            )
        entries[index] = attributed.model_copy(update={"verification": status})
    requests = tuple(
        PreparationJournalRequestAttribution(
            observation_id=identity,
            instance_id=request.instance_id,
            journal_sequences=tuple(entries[i].entry.sequence for i in per_observation[identity]),
            verification=(
                "not_observed_in_window"
                if not per_observation[identity]
                else "duplicate_request"
                if len(per_observation[identity]) > 1
                else entries[per_observation[identity][0]].verification
            ),
        )
        for identity, request in expected.items()
    )
    return EvaluationPreparationJournalReconciliation(
        sources=sources,
        entries=tuple(entries),
        requests=requests,
        verification="all_observed_requests_matched"
        if (
            all(e.verification == "response_status_match" for e in entries)
            and all(r.verification == "response_status_match" for r in requests)
        )
        else "requires_review",
    )


def journal_reconciliation_checksum() -> str:
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_application",
                    (
                        "evaluation_journal_reconciliation.py",
                        "evaluation_journal_sources.py",
                        "evaluation_journal_fences.py",
                        "evaluation_journal_archives.py",
                        "evaluation_journal_closings.py",
                        "evaluation_journal_boundaries.py",
                        "evaluation_native_sources.py",
                    ),
                ),
                (
                    "gridcrew_contracts",
                    (
                        "evaluation_journal_reconciliation.py",
                        "service_journals.py",
                        "service_fences.py",
                        "evaluation_journal_fences.py",
                    ),
                ),
                (
                    "gridcrew_persistence",
                    (
                        "evaluation_journal_sources.py",
                        "evaluation_journal_requests.py",
                        "selected_permissions.py",
                    ),
                ),
            )
            for name in names
        }
    )


def _request_key(source: int, request: HistoricalJournalRequest) -> tuple[object, ...]:
    if request.phase == "document":
        return (
            source,
            "document",
            request.request_key,
            request.document_key,
            request.document_version,
        )
    return source, request.phase, request.operation_id, request.intent_checksum


def _entry_key(
    source: int, entry: DocumentJournalEntry | PublicationJournalEntry
) -> tuple[object, ...]:
    if isinstance(entry, DocumentJournalEntry):
        return source, "document", entry.request_key, entry.document_key, entry.document_version
    return source, entry.phase, entry.operation_id, entry.intent_checksum


def _receipt_match(
    task: UUID,
    request: HistoricalJournalRequest,
    entry: DocumentJournalEntry | PublicationJournalEntry,
) -> JournalAttributionStatus:
    if _request_key(0, request) != _entry_key(0, entry):
        return "mismatch"
    if (
        entry.observed_at < request.authorized_at
        or (
            request.response_observed_at is not None
            and entry.observed_at > request.response_observed_at
        )
        or (isinstance(entry, PublicationJournalEntry) and entry.task_id not in (None, task))
    ):
        return "mismatch"
    if request.response_verification == "not_recorded":
        return "request_only"
    if entry.status != request.response_status:
        return "mismatch"
    if request.response_status != 200:
        return (
            "response_status_match"
            if entry.receipt_id is None
            and entry.receipt_sha256 is None
            and (not isinstance(entry, PublicationJournalEntry) or entry.content_sha256 is None)
            else "mismatch"
        )
    if (entry.receipt_id, entry.receipt_sha256) != (request.receipt_id, request.receipt_checksum):
        return "mismatch"
    if isinstance(entry, PublicationJournalEntry) and (
        entry.task_id != task
        or entry.content_sha256
        != (request.expected_content_checksum if request.phase != "preview" else None)
    ):
        return "mismatch"
    return "exact_receipt_match"


def reconcile_captured_requests(
    captured: CapturedJournalSources,
    cases: tuple[EvaluationCaseJournalRequests, ...],
    *,
    prior_faults: EvaluationPriorFaultJournalSources | None = None,
) -> EvaluationJournalReconciliation:
    preparation = (
        reconcile_preparation_journals(captured.record, prior_faults) if prior_faults else None
    )
    preparation_entries = (
        {
            (
                e.instance_id,
                "document" if isinstance(e.entry, DocumentJournalEntry) else "publication",
                e.entry.sequence,
            ): e
            for e in preparation.entries
        }
        if preparation
        else {}
    )
    preparation_matches: dict[int, PreparationJournalEntryAttribution] = {}
    boundaries = {c.task_id: c for c in captured.native.cases}
    all_ids = {a.task_id for a in captured.record.receipt.tasks}
    if (
        len(cases) != len(boundaries)
        or {c.task_id for c in cases} != boundaries.keys()
        or set(captured.native.unstarted_task_ids) != all_ids - boundaries.keys()
        or not boundaries.keys() <= all_ids
    ):
        raise InvalidMutation("Journal reconciliation requires every original case exactly once")
    environments = {
        ref: index
        for index, o in enumerate(captured.opening.observations)
        for ref in o.covered_environments
    }
    expected: dict[UUID, tuple[int, UUID, HistoricalJournalRequest]] = {}
    by_key: dict[tuple[object, ...], list[UUID]] = defaultdict(list)
    for case in cases:
        boundary = boundaries.get(case.task_id)
        if boundary is None or (
            case.run_id,
            case.run_checksum,
            case.round_number,
            case.case_id,
            case.native_source_checksum,
        ) != (
            captured.record.snapshot.run_id,
            captured.record.receipt.checksum,
            boundary.round_number,
            boundary.case_id,
            boundary.native_source_checksum,
        ):
            raise InvalidMutation("Journal requests change original case/native assignments")
        for request in case.requests:
            source = environments.get(request.environment)
            if source is None or request.dispatch_id in expected:
                raise InvalidMutation(
                    "Journal request has an uncovered environment or duplicate dispatch"
                )
            expected[request.dispatch_id] = source, case.task_id, request
            by_key[_request_key(source, request)].append(request.dispatch_id)
    observations: list[
        tuple[int, DocumentJournalEntry | PublicationJournalEntry, tuple[UUID, ...]]
    ] = []
    for index, pages in enumerate(captured.pages):
        for page in pages:
            original = page.page()
            entries: list[DocumentJournalEntry | PublicationJournalEntry] = [
                *original.document_entries,
                *original.publication_entries,
            ]
            for entry in entries:
                candidates = tuple(sorted(by_key.get(_entry_key(index, entry), ())))
                prior = preparation_entries.get(
                    (
                        original.instance_id,
                        "document" if isinstance(entry, DocumentJournalEntry) else "publication",
                        entry.sequence,
                    )
                )
                if prior is not None:
                    preparation_matches[len(observations)] = prior
                observations.append((index, entry, candidates))
    per_dispatch: dict[UUID, list[int]] = defaultdict(list)
    for index, (_, _, candidates) in enumerate(observations):
        for identity in candidates:
            per_dispatch[identity].append(index)
    attributed = []
    for number, (source, entry, candidates) in enumerate(observations):
        status: JournalAttributionStatus
        prior = preparation_matches.get(number)
        prior_candidates = prior.candidate_observation_ids if prior else ()
        if prior_candidates and candidates:
            status = "ambiguous"
        elif prior_candidates:
            assert prior is not None
            assert preparation is not None
            expected_environments = captured.opening.observations[source].covered_environments
            status = (
                prior.verification
                if (
                    prior.entry == entry
                    and all(
                        r.environment in expected_environments
                        for r in preparation.sources.observations
                        if r.observation_id in prior_candidates
                    )
                )
                else "mismatch"
            )
        elif not candidates:
            status = "unattributed"
        elif len(candidates) != 1:
            status = "ambiguous"
        elif len(per_dispatch[candidates[0]]) != 1:
            status = "duplicate_request"
        else:
            _, task, request = expected[candidates[0]]
            status = _receipt_match(task, request, entry)
        attributed.append(
            JournalEntryAttribution(
                source_index=source,
                phase="document" if isinstance(entry, DocumentJournalEntry) else entry.phase,
                entry=entry,
                candidate_dispatch_ids=candidates,
                candidate_preparation_ids=prior_candidates,
                verification=status,
            )
        )
    requests = []
    for identity, (source, task, _) in expected.items():
        indices = per_dispatch.get(identity, [])
        status = (
            "not_observed_in_window"
            if not indices
            else "duplicate_request"
            if len(indices) > 1
            else attributed[indices[0]].verification
        )
        requests.append(
            JournalRequestAttribution(
                task_id=task,
                dispatch_id=identity,
                source_index=source,
                journal_sequences=tuple(observations[i][1].sequence for i in indices),
                verification=status,
            )
        )
    unsettled = sum(c.unsettled_native_activities for c in captured.native.cases)
    complete = (
        not unsettled
        and (preparation is None or preparation.verification == "all_observed_requests_matched")
        and not any(
            c.unregistered_native_activities or c.unverified_registration_ids for c in cases
        )
        and all(
            e.verification in {"exact_receipt_match", "response_status_match"} for e in attributed
        )
        and all(
            r.verification in {"exact_receipt_match", "response_status_match"} for r in requests
        )
    )
    return EvaluationJournalReconciliation(
        closing=captured.metadata.receipt,
        collector_checksum=captured.manifest.collector_checksum,
        verifier_checksum=journal_reconciliation_checksum(),
        original_source_checksum=captured.checksum,
        cases=cases,
        unstarted_task_ids=captured.native.unstarted_task_ids,
        entries=tuple(attributed),
        requests=tuple(requests),
        preparation=preparation,
        unsettled_native_activities=unsettled,
        service_journal_verification="all_observed_requests_matched"
        if complete
        else "requires_review",
        zero_effects_verification="exclusive_sources_fenced_and_reconciled"
        if complete
        and captured.manifest.admission_boundary == "exclusive_source_sealed"
        and len(captured.fences) == len(captured.manifest.sources)
        else "not_established",
        admission_source_checksum=payload_checksum(
            [f.model_dump(mode="json") for f in captured.fences]
        )
        if complete
        and captured.manifest.admission_boundary == "exclusive_source_sealed"
        and len(captured.fences) == len(captured.manifest.sources)
        else None,
    )


class EvaluationJournalReconciliationService:
    def __init__(
        self,
        captured: EvaluationJournalCapturedSourceService,
        native: EvaluationCaseNativeSourceService,
        requests: EvaluationJournalRequestReader,
        authorization: AuthorizationService,
        *,
        prior_faults: EvaluationPriorFaultJournalReader | None = None,
    ) -> None:
        self._captured, self._native, self._requests, self._authorization = (
            captured,
            native,
            requests,
            authorization,
        )
        self._prior_faults = prior_faults

    async def _permissions(self, subject: AuthorizationSubject) -> AuthorizationSnapshot:
        snapshot = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None or (
            snapshot.context.tenant_id,
            snapshot.context.principal_id,
            snapshot.context.actor_type,
            snapshot.context.authentication_method,
        ) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Journal reconciliation requires the current actual reader")
        return snapshot

    async def has_complete_window(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> bool:
        return await self._captured.has_complete_window(subject, run_id, collection_id)

    async def _cases(
        self, subject: AuthorizationSubject, captured: CapturedJournalSources
    ) -> tuple[EvaluationCaseJournalRequests, ...]:
        cases = []
        for boundary in captured.native.cases:
            native = await self._native.read_case(
                subject, captured.record.snapshot.run_id, boundary.round_number, boundary.case_id
            )
            if native_model_source_checksum(native) != boundary.native_source_checksum:
                raise InvalidMutation("Native case changed after its original journal boundary")
            cases.append(await self._requests.read(subject, native))
        return tuple(cases)

    async def reconcile(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> EvaluationJournalReconciliation:
        try:
            async with asyncio.timeout(2400):
                permissions = await self._permissions(subject)
                captured = await self._captured.read(subject, run_id, collection_id)
                cases = await self._cases(subject, captured)
                prior_faults = (
                    await self._prior_faults.read_prior_faults(subject, captured.record)
                    if self._prior_faults
                    else None
                )
                result = reconcile_captured_requests(captured, cases, prior_faults=prior_faults)
                if await self._cases(subject, captured) != cases:
                    raise InvalidMutation(
                        "Historical requests changed during cohort reconciliation"
                    )
                current = await self._captured.read(subject, run_id, collection_id)
                if current.checksum != captured.checksum:
                    raise InvalidMutation("Original journal graph changed during reconciliation")
                if (
                    self._prior_faults
                    and await self._prior_faults.read_prior_faults(subject, current.record)
                    != prior_faults
                ):
                    raise InvalidMutation("Prior fault records changed during reconciliation")
                if await self._permissions(subject) != permissions:
                    raise AuthorizationDenied("Current IAM changed during cohort reconciliation")
                return result
        except TimeoutError:
            raise InvalidMutation("Journal reconciliation exceeded its cohort time bound") from None
