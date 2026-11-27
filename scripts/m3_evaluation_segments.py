"""Plan an ADR-016 supplement from independently verified evaluation sources."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from typing import Literal
from uuid import UUID

from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_case_judgments import case_judgment_verifier_checksum
from gridcrew_application.evaluation_cohorts import frozen_configuration as _configuration
from gridcrew_application.evaluation_privacy_sealed_sources import runtime_binding
from gridcrew_application.evaluation_results import EvaluationResultService
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_journal_closings import (
    EvaluationJournalNativePart,
    JournalArchiveReference,
)
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimeArchiveReference,
    RuntimeWindowManifest,
)
from gridcrew_contracts.evaluation_results import SegmentCaseResult
from gridcrew_contracts.evaluation_runs import EvaluationCaseTaskReference
from gridcrew_domain.assembly import payload_checksum
from pydantic import Field

type Slot = tuple[int, str]
type HoldReason = Literal["model_receipt_unverified", "case_failed", "case_unknown"]


class SegmentOpening(FrozenContract):
    run_id: UUID
    run_checksum: Checksum
    configuration: Checksum
    assignments: tuple[EvaluationCaseTaskReference, ...] = Field(min_length=1, max_length=60)
    anchor: RuntimeArchiveReference


class CaseReference(FrozenContract):
    task_id: UUID
    judgment_checksum: Checksum
    status: Literal["passed", "failed", "unknown"]


class SegmentCheckpoint(FrozenContract):
    opening: SegmentOpening
    manifest_checksum: Checksum
    boundary_checksum: Checksum
    cases: tuple[CaseReference, ...] = Field(min_length=1, max_length=60)


@dataclass(frozen=True)
class ArchivedSources:
    """Supplied by the independent archive reader after checking original bytes and IAM.

    The runtime index selects the original manifest. The case scorer rebuilds
    the host, object and access evidence from that window under current IAM.
    """

    record: EvaluationRunReadRecord
    manifest: RuntimeWindowManifest | None
    native: EvaluationJournalNativePart
    judgments: tuple[EvaluationCaseJudgment, ...]


def open_segment(
    record: EvaluationRunReadRecord,
    number: int,
    case_ids: Sequence[str],
    anchor: RuntimeArchiveReference,
) -> SegmentOpening:
    snapshot, receipt = record.snapshot, record.receipt
    configuration = _configuration(record)
    registered = snapshot.privacy_opening
    if (
        registered is None
        or registered.window_id is None
        or registered.run_id != receipt.run_id
        or registered.scope != snapshot.scope
        or registered.captured_by != receipt.created_by
        or registered.captured_at > receipt.created_at
        or anchor.scope != snapshot.scope
        or anchor.captured_at < receipt.created_at
        or anchor.reference.uploaded_by == snapshot.execution_principal_id
    ):
        raise ValueError(
            "Segment requires the registered physical opening and independent case selection"
        )
    requested = set(case_ids)
    assignments = tuple(
        sorted(
            (a for a in receipt.tasks if a.round == number and a.case_id in requested),
            key=lambda a: a.case_id,
        )
    )
    if not requested or len(assignments) != len(requested) or len(case_ids) != len(requested):
        raise ValueError("Segment must preselect distinct registered cases of one round")
    return SegmentOpening(
        run_id=receipt.run_id,
        run_checksum=receipt.checksum,
        configuration=configuration,
        anchor=anchor,
        assignments=assignments,
    )


def seal_segment(opening: SegmentOpening, sources: ArchivedSources) -> SegmentCheckpoint:
    assigned = opening.assignments
    if (
        not assigned
        or open_segment(
            sources.record, assigned[0].round, [a.case_id for a in assigned], opening.anchor
        )
        != opening
    ):
        raise ValueError("Original registration or preselected cases changed")
    manifest = sources.manifest
    if manifest is None:
        raise FileNotFoundError("Missing protected runtime manifest")
    snapshot = sources.record.snapshot
    binding = manifest.binding
    native = sources.native
    registered = snapshot.privacy_opening
    if (
        binding != runtime_binding(sources.record)
        or registered is None
        or (binding.window_id, binding.source_plan_checksum)
        != (registered.window_id, registered.plan_checksum)
        or (native.run_id, native.run_checksum) != (opening.run_id, opening.run_checksum)
        or native.round_number != assigned[0].round
        or manifest.opening.reference.uploaded_by == snapshot.execution_principal_id
        or manifest.closing.reference.uploaded_by != manifest.opening.reference.uploaded_by
        or manifest.opening.captured_at > manifest.closing.captured_at
    ):
        raise ValueError("Segment source window or native boundary belongs to another opening")
    boundaries = {b.task_id: b for b in native.cases}
    results = {j.task_id: j for j in sources.judgments}
    ids = {a.task_id for a in assigned}
    if set(boundaries) != ids or set(results) != ids or len(results) != len(sources.judgments):
        raise ValueError("Independent sources must cover exactly the preselected tasks")
    cases = []
    rules = snapshot.rules
    verifier = case_judgment_verifier_checksum(usage_based=rules.uses_observed_usage)
    for a in assigned:
        boundary, result = boundaries[a.task_id], results[a.task_id]
        if (
            (boundary.round_number, boundary.case_id) != (a.round, a.case_id)
            or boundary.workflow_id != task_workflow_id(snapshot.scope.tenant_id, a.task_id)
            or (result.run_id, result.run_checksum) != (opening.run_id, opening.run_checksum)
            or (result.round_number, result.case_id) != (a.round, a.case_id)
            or result.native_source_checksum != boundary.native_source_checksum
            or result.position_key != snapshot.position_key
            or result.verifier_checksum != verifier
            or (result.profile.endswith(".v2") != rules.uses_observed_usage)
            or not opening.anchor.captured_at <= boundary.closed_at <= manifest.closing.captured_at
        ):
            raise ValueError("Case judgment or native close differs from its source assignment")
        privacy = result.privacy_reference or result.privacy_witness
        if privacy is None:
            raise FileNotFoundError("Independent case privacy evidence is unavailable")
        if (
            privacy.binding.runtime != binding
            or privacy.binding.input_digest != a.input_digest
            or privacy.binding.candidate_checksum != snapshot.candidate.checksum
            or privacy.binding.suite_checksum != snapshot.suite_checksum
            or not rules.observer_code
            or privacy.binding.observer_checksum != rules.observer_code.checksum
            or privacy.binding.scorer_checksum != rules.scoring_code_checksum
            or privacy.verifier_checksum != rules.privacy_witness_verifier_checksum
            or privacy.observed_window_closed_at < boundary.closed_at
        ):
            raise ValueError("Privacy evidence belongs to different inputs, rules, or scope")
        status = result.status
        covered_ns = (
            (boundary.closed_at - opening.anchor.captured_at) // timedelta(microseconds=1)
        ) * 1000
        timing = result.timing
        if status == "passed" and (
            privacy.status != "passed"
            or boundary.unsettled_native_activities
            or result.retained_unknown_cost_calls
            or timing is None
            or timing.verification != "complete"
            or timing.wall_ns is None
            or timing.wall_ns > covered_ns
        ):
            status = "unknown"
        cases.append(
            CaseReference(
                task_id=a.task_id,
                judgment_checksum=payload_checksum(result.model_dump(mode="json")),
                status=status,
            )
        )
    return SegmentCheckpoint(
        opening=opening,
        manifest_checksum=manifest.source_checksum,
        boundary_checksum=payload_checksum(native.model_dump(mode="json")),
        cases=tuple(cases),
    )


@dataclass(frozen=True)
class RecoveredCaseSource:
    """Link a target assignment to the original judgment in its verified checkpoint."""

    target: EvaluationCaseTaskReference
    source_run_id: UUID
    source_case: CaseReference
    checkpoint_checksum: str


@dataclass(frozen=True)
class RecoveryPlan:
    """Source coverage only. The original gateway decides admission for the target Run."""

    reused: tuple[EvaluationCaseTaskReference, ...]
    missing: tuple[EvaluationCaseTaskReference, ...]
    held: tuple[EvaluationCaseTaskReference, ...]
    sources: tuple[RecoveredCaseSource, ...] = ()


class ProtectedResultRound(FrozenContract):
    run_id: UUID
    run_checksum: Checksum
    journal_collection_id: UUID
    round_number: int = Field(strict=True, ge=1, le=3)
    archive: JournalArchiveReference


class SupplementalCaseSource(FrozenContract):
    original: SegmentCaseResult
    run_id: UUID
    hold_reason: HoldReason | None = None


class SupplementPlan(FrozenContract):
    """Proposed scope based on the archived judgments of the same frozen configuration."""

    run_id: UUID
    run_checksum: Checksum
    configuration_checksum: Checksum
    rounds: tuple[ProtectedResultRound, ...]
    reused: tuple[SupplementalCaseSource, ...]
    missing: tuple[EvaluationCaseTaskReference, ...]
    held: tuple[SupplementalCaseSource, ...]


async def plan_supplement(
    reader: EvaluationResultService,
    subject: AuthorizationSubject,
    run_id: UUID,
    rounds: Sequence[ProtectedResultRound],
) -> SupplementPlan:
    """Preview coverage from protected judgment archives under current read permissions."""
    registered_sources = {(part.run_id, part.journal_collection_id) for part in rounds}
    if (
        not rounds
        or len(registered_sources) != len({part.run_id for part in rounds})
        or len(rounds) != 3 * len(registered_sources)
        or {(part.run_id, part.round_number) for part in rounds}
        != {(identity, number) for identity, _ in registered_sources for number in (1, 2, 3)}
    ):
        raise InvalidMutation("Supplement requires all three protected rounds of each source Run")
    queries = reader._access.queries
    permissions = await reader._adjudications._permissions(subject)
    target = await queries._read(subject, run_id)
    configuration = _configuration(target)
    remaining: dict[Slot, EvaluationCaseTaskReference] = {
        (a.round, a.case_id): a for a in target.receipt.tasks
    }
    reused: list[SupplementalCaseSource] = []
    held: list[SupplementalCaseSource] = []
    records = {run_id: target}
    sources = tuple(sorted(rounds, key=lambda part: (part.run_id, part.round_number)))
    for source in sources:
        record = records.get(source.run_id)
        if record is None:
            record = records[source.run_id] = await queries._read(subject, source.run_id)
        if record.receipt.checksum != source.run_checksum or (
            record != target and _configuration(record) != configuration
        ):
            raise InvalidMutation("Supplement differs from the frozen configuration or Run")
        segment, judgments = await reader._segment_sources(
            subject, record, source.journal_collection_id, source.round_number, source.archive
        )
        for original, judgment in zip(segment.cases, judgments, strict=True):
            a = original.assignment
            assignment = remaining.pop((a.round, a.case_id), None)
            if assignment is None or a.input_digest != assignment.input_digest:
                raise InvalidMutation("Conflicting source or input for the same supplemental case")
            reason: HoldReason | None = None
            if judgment.retained_unknown_cost_calls and any(
                a.key == "input_usage_verification" and a.status != "passed"
                for a in judgment.assertions
            ):
                reason = "model_receipt_unverified"
            elif judgment.status == "failed":
                reason = "case_failed"
            elif judgment.status == "unknown":
                reason = "case_unknown"
            value = SupplementalCaseSource(
                original=original, run_id=source.run_id, hold_reason=reason
            )
            (reused if reason is None else held).append(value)
    for identity, record in records.items():
        if await queries._read(subject, identity) != record:
            raise InvalidMutation("Original Run changed during supplemental source reads")
    if await reader._adjudications._permissions(subject) != permissions:
        raise AuthorizationDenied("Current IAM changed during supplemental source reads")
    return SupplementPlan(
        run_id=run_id,
        run_checksum=target.receipt.checksum,
        configuration_checksum=configuration,
        rounds=sources,
        reused=tuple(sorted(reused, key=_source_slot)),
        missing=tuple(remaining[key] for key in sorted(remaining)),
        held=tuple(sorted(held, key=_source_slot)),
    )


def _source_slot(source: SupplementalCaseSource) -> Slot:
    return source.original.assignment.round, source.original.assignment.case_id


def recover(
    target: EvaluationRunReadRecord,
    checkpoints: Mapping[str, bytes],
    read_original: Callable[[SegmentOpening], ArchivedSources],
    *,
    held: frozenset[Slot],
) -> RecoveryPlan:
    """Use original target Task IDs. This read-only plan cannot dispatch or issue a grade."""
    tasks = {(a.round, a.case_id): a for a in target.receipt.tasks}
    configuration = _configuration(target)
    if not held.issubset(tasks):
        raise ValueError("A held case is outside the target cohort")
    verified: dict[Slot, RecoveredCaseSource] = {}
    selected: set[Slot] = set()
    blocked = set(held)
    for digest, raw in sorted(checkpoints.items()):
        # The key is the digest held by the independent collector, outside the checkpoint.
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Checkpoint bytes differ from the collector receipt")
        original = SegmentCheckpoint.model_validate_json(raw)
        assigned = original.opening.assignments
        if not assigned or len(original.cases) != len(assigned):
            raise ValueError("Incomplete checkpoint")
        if configuration != original.opening.configuration or any(
            (a.round, a.case_id) not in tasks
            or tasks[a.round, a.case_id].input_digest != a.input_digest
            for a in assigned
        ):
            raise ValueError("Checkpoint is incompatible with target candidate, sources, or rules")
        for a, c in zip(assigned, original.cases, strict=True):
            slot = (a.round, a.case_id)
            if c.task_id != a.task_id or slot in selected:
                raise ValueError("Conflicting source selection for the same target case")
            selected.add(slot)
            if c.status != "passed":
                blocked.add(slot)
        try:
            current = seal_segment(original.opening, read_original(original.opening))
        except FileNotFoundError:
            continue
        if current != original:
            raise ValueError("Recomputed sources differ from the original checkpoint")
        for a, judgment in zip(assigned, current.cases, strict=True):
            slot = (a.round, a.case_id)
            verified[slot] = RecoveredCaseSource(
                tasks[slot], current.opening.run_id, judgment, digest
            )
    sources = tuple(verified[k] for k in sorted(verified.keys() - blocked))
    return RecoveryPlan(
        reused=tuple(item.target for item in sources),
        missing=tuple(tasks[k] for k in sorted(tasks.keys() - verified.keys() - blocked)),
        held=tuple(tasks[k] for k in sorted(blocked)),
        sources=sources,
    )
