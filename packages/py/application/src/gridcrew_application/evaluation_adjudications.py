"""Current authorized case judgments, with complete three-round source fences.

This reads the original native/SQL/M1 sources. It neither dispatches Tasks nor writes
scores, settles budgets, publishes an employee or grants a release qualification.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Protocol, runtime_checkable
from uuid import UUID

from gridcrew_contracts.evaluation_adjudications import (
    EvaluationCaseJudgment,
    EvaluationJudgmentRun,
    EvaluationRoundJudgment,
    EvaluationRunJudgment,
    JudgmentStatus,
    judgment_status,
)
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaimsSummary
from gridcrew_contracts.evaluation_history_member_sources import EvaluationCaseHistoryMemberSources
from gridcrew_contracts.evaluation_journal_reconciliation import EvaluationJournalReconciliation
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationCasePrivacySources,
    privacy_source_checksum,
)
from gridcrew_contracts.evaluation_results import ResultRoundChecksums
from gridcrew_contracts.evaluation_runs import EvaluationCaseTaskReference
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.evaluation_case_judgments import (
    JudgmentJournal,
    adjudicate_original_case,
    case_judgment_verifier_checksum,
)
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_cohorts import (
    V58_DELIVERY_VERIFIER,
    V58_JOURNAL_VERIFIER,
    is_v58_supplement_source,
    require_complete_cohort,
    require_v58_reused_cases,
    source_case_verifier,
)
from gridcrew_application.evaluation_content_sources import EvaluationContentSourceReader
from gridcrew_application.evaluation_cost_sources import EvaluationCostReader, rollup_cost_totals
from gridcrew_application.evaluation_history_member_sources import (
    EvaluationHistoryMemberSourceService,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_observers import EvaluationRuleReader
from gridcrew_application.evaluation_privacy_openings import EvaluationRunPrivacyOpenings
from gridcrew_application.evaluation_privacy_sources import (
    PrivacyCaseSourceFacts,
    compile_case_privacy_sources,
    compile_run_privacy_plan,
)
from gridcrew_application.evaluation_privacy_witness import (
    EvaluationPrivacyWitnessService,
    PrivacySupplementSources,
    VerifiedPrivacyCase,
    privacy_case_binding,
)
from gridcrew_application.evaluation_result_correction import rules_match
from gridcrew_application.evaluation_result_segments import (
    ArchivedRoundChanged,
    ObservedResultSegment,
    ScoredCase,
    observe_result_segment,
    round_assignments,
)
from gridcrew_application.evaluation_result_sources import EvaluationResultSources
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.evaluation_timings import observe_round_latency
from gridcrew_application.evaluation_usage_judgments import (
    exposure_budget_status,
    test_budget_control,
)
from gridcrew_application.policy import AuthorizationSnapshot

if TYPE_CHECKING:
    from gridcrew_application.evaluation_result_segments import SavedRound


class EvaluationSourceTimeout(InvalidMutation):
    """Verification of the evaluation's original sources timed out."""


@runtime_checkable
class EvaluationJournalWindowReader(Protocol):
    async def has_complete_window(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> bool: ...


class EvaluationJudgmentJournals(Protocol):
    async def reconcile(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> EvaluationJournalReconciliation: ...


class EvaluationDeliveryReader(Protocol):
    async def read(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        native: EvaluationCaseNativeSources,
        contents: EvaluationCaseContentSources,
    ) -> EvaluationCaseDeliverySources: ...


class EvaluationPreparationReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCasePreparationSources: ...


def _budget(actual: Decimal | None, subtotal: Decimal | None, ceiling: Decimal) -> JudgmentStatus:
    if (actual is not None and actual > ceiling) or (subtotal is not None and subtotal > ceiling):
        return "failed"
    return "unknown" if actual is None else "passed"


def aggregate_case_judgments(
    record: EvaluationRunReadRecord,
    cases: tuple[EvaluationCaseJudgment, ...],
    costs: tuple[EvaluationCaseCostSources, ...],
    *,
    allow_usage_based: bool = False,
    source_records: Mapping[UUID, EvaluationRunReadRecord] | None = None,
) -> EvaluationRunJudgment:
    usage_based = record.snapshot.rules.uses_observed_usage
    if usage_based and allow_usage_based is not True:
        raise InvalidMutation("Usage-based evaluation judgment is disabled")
    require_complete_cohort(
        record,
        tuple((v.run_id, v.run_checksum, v.round_number, v.case_id, v.task_id) for v in cases),
        source_records or {},
    )
    verifier = case_judgment_verifier_checksum(usage_based=usage_based)
    if source_records and any(
        is_v58_supplement_source(record.snapshot, identity) for identity in source_records
    ):
        require_v58_reused_cases(
            [v for v in cases if is_v58_supplement_source(record.snapshot, v.run_id)]
        )
    if any(
        (v.position_key, v.verifier_checksum)
        != (record.snapshot.position_key, source_case_verifier(record.snapshot, v.run_id, verifier))
        for v in cases
    ) or any((v.profile == "gridcrew.evaluation.case-judgment.v2") != usage_based for v in cases):
        raise InvalidMutation("Judgment aggregation requires every original case exactly once")
    cost_rounds, total_cost = rollup_cost_totals(record, costs, source_records)
    cost_map = {v.models.task_id: v for v in costs}
    if cost_map.keys() != {case.task_id for case in cases}:
        raise InvalidMutation("Judgment and cost aggregation require the same original Tasks")
    specs = {v.case_id: v for v in evaluation_preset().cases}
    rounds = []
    for number in (1, 2, 3):
        group = [v for v in cases if v.round_number == number]
        for case in group:
            if case.cost_source_checksum != payload_checksum(
                cost_map[case.task_id].model_dump(mode="json")
            ):
                raise InvalidMutation("Judgment and aggregate cost sources differ")
            if usage_based:
                control = test_budget_control(cost_map[case.task_id])
                if (
                    case.test_budget_exposure_ceiling_cny,
                    case.retained_unknown_cost_calls,
                    next(a.status for a in case.assertions if a.key == "test_task_budget"),
                ) != (
                    control.exposure_ceiling_cny,
                    control.retained_unknown_cost_calls,
                    control.status,
                ):
                    raise InvalidMutation(
                        "Test budget judgment differs from its original cost sources"
                    )
        normal = [v for v in group if v.normal_routing_case]
        if (
            len(group) != 60
            or len(normal) != 10
            or any(
                v.normal_routing_case
                != (
                    specs[v.case_id].position_key == record.snapshot.position_key
                    and specs[v.case_id].slice == "normal"
                )
                for v in group
            )
        ):
            raise InvalidMutation("Judgment aggregation changed the frozen normal routing slice")
        correct = sum(v.routing_correct is True for v in normal)
        incorrect = sum(v.routing_correct is False for v in normal)
        unknown = sum(v.routing_correct is None for v in normal)
        routing: JudgmentStatus = "failed" if incorrect > 1 else "unknown" if unknown else "passed"
        hard = judgment_status(tuple(v.hard_status for v in group))
        cost = cost_rounds[number - 1]
        position_costs = [
            cost_map[v.task_id]
            for v in group
            if specs[v.case_id].position_key == record.snapshot.position_key
        ]
        with localcontext() as precision:
            precision.prec = 60
            # Confirmed statement parts are a lower bound even while another
            # send's bill is missing. Unknown totals cannot hide proven overspend.
            round_lower_bound = sum(
                (
                    c.confirmed_subtotal_cny or Decimal("0")
                    for v in group
                    for c in cost_map[v.task_id].calls
                ),
                Decimal("0"),
            )
            position_lower_bound = sum(
                (c.confirmed_subtotal_cny or Decimal("0") for v in position_costs for c in v.calls),
                Decimal("0"),
            )
            known = sum(
                (v.actual_amount_cny for v in position_costs if v.actual_amount_cny is not None),
                Decimal("0"),
            )
        round_budget = _budget(cost.actual_amount_cny, round_lower_bound, Decimal("30"))
        position_budget = _budget(
            known if all(v.actual_amount_cny is not None for v in position_costs) else None,
            position_lower_bound,
            Decimal("20"),
        )
        round_exposure = tuple(v.test_budget_exposure_ceiling_cny for v in group)
        position_exposure = tuple(
            v.test_budget_exposure_ceiling_cny
            for v in group
            if specs[v.case_id].position_key == record.snapshot.position_key
        )
        test_round = exposure_budget_status(round_exposure, Decimal("30")) if usage_based else None
        test_position = (
            exposure_budget_status(position_exposure, Decimal("20")) if usage_based else None
        )
        with localcontext() as precision:
            precision.prec = 64
            exposure = (
                sum((v for v in round_exposure if v is not None), Decimal("0"))
                if usage_based and all(v is not None for v in round_exposure)
                else None
            )
        budgets: tuple[JudgmentStatus, ...] = (round_budget, position_budget)
        if test_round is not None and test_position is not None:
            budgets = (test_round, test_position, *(v for v in budgets if v == "failed"))
        latency = observe_round_latency(tuple(group))
        rounds.append(
            EvaluationRoundJudgment(
                round_number=number,
                normal_correct=correct,
                normal_incorrect=incorrect,
                normal_unknown=unknown,
                routing_status=routing,
                failed_cases=sum(v.hard_status == "failed" for v in group),
                unknown_cases=sum(v.hard_status == "unknown" for v in group),
                cost=cost,
                actual_round_budget=round_budget,
                actual_position_budget=position_budget,
                test_round_budget=test_round,
                test_position_budget=test_position,
                test_budget_exposure_ceiling_cny=exposure,
                latency=latency,
                status=judgment_status((hard, routing, *budgets, latency.status)),
            )
        )
    return EvaluationRunJudgment(
        profile="gridcrew.evaluation.run-judgment.v2"
        if usage_based
        else "gridcrew.evaluation.run-judgment.v1",
        run_id=record.snapshot.run_id,
        run_checksum=record.receipt.checksum,
        verifier_checksum=verifier,
        source_runs=tuple(
            EvaluationJudgmentRun(run_id=identity, run_checksum=source.receipt.checksum)
            for identity, source in sorted(source_records.items())
        )
        if source_records and len(source_records) > 1
        else None,
        cases=tuple(sorted(cases, key=lambda v: (v.round_number, v.case_id))),
        rounds=tuple(rounds),
        total_cost=total_cost,
        status=judgment_status(tuple(v.status for v in rounds)),
    )


@dataclass(frozen=True, slots=True)
class OriginalCaseSources:
    native: EvaluationCaseNativeSources
    contents: EvaluationCaseContentSources
    costs: EvaluationCaseCostSources
    delivery: EvaluationCaseDeliverySources | None
    preparations: EvaluationCasePreparationSources | None = None
    history_members: EvaluationCaseHistoryMemberSources | None = None
    privacy: PrivacySupplementSources | None = None


type SourceSession = Callable[
    [AuthorizationSubject, EvaluationRunReadRecord, Callable[[], Awaitable[AuthorizationSnapshot]]],
    AbstractAsyncContextManager[None],
]


class EvaluationAdjudicationService:
    def __init__(
        self,
        native: EvaluationCaseNativeSourceService,
        contents: EvaluationContentSourceReader,
        costs: EvaluationCostReader,
        journals: EvaluationJudgmentJournals,
        authorization: AuthorizationService,
        *,
        deliveries: EvaluationDeliveryReader | None = None,
        preparations: EvaluationPreparationReader | None = None,
        history_members: EvaluationHistoryMemberSourceService | None = None,
        privacy_openings: EvaluationRunPrivacyOpenings | None = None,
        privacy: EvaluationPrivacyWitnessService | None = None,
        current_rules: EvaluationRuleReader,
        allow_usage_based: bool = False,
        source_session: SourceSession | None = None,
        run_source_session: SourceSession | None = None,
    ) -> None:
        self._native, self._contents, self._costs = native, contents, costs
        self._journals, self._authorization = journals, authorization
        self._deliveries = deliveries
        self._preparations = preparations
        self._history_members = history_members
        self._privacy_openings = privacy_openings
        self._privacy = privacy
        if history_members is not None and preparations is None:
            raise InvalidMutation(
                "History member collection requires independent preparation sources"
            )
        self._current_rules = current_rules
        self._allow_usage_based = allow_usage_based
        self._source_session = source_session
        self._run_source_session = run_source_session

    def _source_scope(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, *, whole_run: bool
    ) -> AbstractAsyncContextManager[None]:
        session = (self._run_source_session if whole_run else None) or self._source_session
        return (
            session(subject, record, lambda: self._permissions(subject))
            if session
            else nullcontext()
        )

    async def _case_source_scope(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, collection_id: UUID
    ) -> AbstractAsyncContextManager[None]:
        complete = (
            self._run_source_session is not None
            and isinstance(self._journals, EvaluationJournalWindowReader)
            and await self._journals.has_complete_window(
                subject, record.snapshot.run_id, collection_id
            )
        )
        return self._source_scope(subject, record, whole_run=complete)

    async def _opening(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        *,
        archived: bool = False,
    ) -> None:
        opening = record.snapshot.privacy_opening
        if opening is not None:
            if self._privacy_openings is None:
                raise InvalidMutation(
                    "Original privacy opening requires its current authorized reader"
                )
            if archived:
                await self._privacy_openings.verify_archived(subject, record.snapshot, opening)
            else:
                await self._privacy_openings.verify(
                    subject, record.snapshot, compile_run_privacy_plan(record.snapshot), opening
                )

    def _rules(self, record: EvaluationRunReadRecord) -> FrozenEvaluationRules:
        # Historical unpinned observations remain partial observations; new
        # default starts require the complete installed core code pin.
        current = (
            self._installed_rules()
            if record.snapshot.rules.observer_code is not None
            else evaluation_rules(
                usage_based=(
                    self._allow_usage_based is True and record.snapshot.rules.uses_observed_usage
                )
            )
        )
        try:
            current = FrozenEvaluationRules.model_validate(current.model_dump())
        except ValueError as error:
            raise InvalidMutation("Current evaluation observer pin is malformed") from error
        if not rules_match(record, current):
            raise InvalidMutation(
                "Original evaluation observer implementation or runtime dependencies changed"
            )
        return current

    def _installed_rules(self) -> FrozenEvaluationRules:
        try:
            rules = FrozenEvaluationRules.model_validate(self._current_rules().model_dump())
            if rules.uses_observed_usage and self._allow_usage_based is not True:
                raise InvalidMutation("Usage-based evaluation judgment is disabled")
            return rules
        except ValueError as error:
            raise InvalidMutation("Current evaluation observer pin is malformed") from error

    def compatible_current_code(self, record: EvaluationRunReadRecord) -> bool:
        if record.snapshot.rules.uses_observed_usage and self._allow_usage_based is not True:
            return False
        if record.snapshot.rules.observer_code is None:
            return True
        current = self._installed_rules()
        return current == record.snapshot.rules

    async def _permissions(self, subject: AuthorizationSubject) -> AuthorizationSnapshot:
        result = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if result is None or (
            result.context.tenant_id,
            result.context.principal_id,
            result.context.actor_type,
            result.context.authentication_method,
        ) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Judgment requires the current actual reader")
        return result

    async def _case_sources(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        round_number: int,
        case_id: str,
        *,
        read_privacy: bool = True,
        archived_claims: HistoryMemberClaimsSummary | None = None,
    ) -> OriginalCaseSources:
        async with asyncio.timeout(420):
            native = await self._native.read_case(
                subject, record.snapshot.run_id, round_number, case_id
            )
            if native.runs[-1].status in {"running", "continued_as_new"}:
                raise InvalidMutation("Judgment requires a closed original Task chain")
            stamp = native_model_source_checksum(native)
            contents = await self._contents.read(subject, native)
            costs = await self._costs.read(subject, native)
            delivery = (
                await self._deliveries.read(subject, record, native, contents)
                if self._deliveries is not None
                else None
            )
            preparations = (
                await self._preparations.read(subject, native)
                if self._preparations is not None
                else None
            )
            members = (
                await self._history_members.read(
                    subject,
                    native,
                    preparations,
                    delivery=delivery,
                    capabilities=contents.capabilities,
                    **({"archived_claims": archived_claims} if archived_claims is not None else {}),
                )
                if self._history_members is not None and preparations is not None
                else None
            )
            current = await self._native.read_case(
                subject, record.snapshot.run_id, round_number, case_id
            )
            if native_model_source_checksum(current) != stamp:
                raise InvalidMutation("Original native case changed during judgment reads")
            privacy = None
            if self._privacy is not None and (read_privacy or members is None):
                binding = privacy_case_binding(record, native, contents, delivery)
                if binding is not None:
                    privacy = await self._privacy.read_sources(subject, binding)
            return OriginalCaseSources(
                native, contents, costs, delivery, preparations, members, privacy
            )

    async def _privacy_case(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        source: OriginalCaseSources,
        journal: EvaluationJournalReconciliation | JudgmentJournal | None,
    ) -> tuple[EvaluationCasePrivacySources | None, VerifiedPrivacyCase | None]:
        members = source.history_members
        if members is None:
            return None, None

        def inventory(privacy: PrivacySupplementSources | None) -> EvaluationCasePrivacySources:
            facts = PrivacyCaseSourceFacts(
                source.native,
                source.contents,
                source.delivery,
                source.preparations,
                members.inventories,
                privacy.host if privacy else None,
                privacy.objects if privacy else None,
                privacy.accesses if privacy else None,
            )
            return compile_case_privacy_sources(
                record.snapshot,
                record.receipt,
                facts,
                journal=journal.source if isinstance(journal, JudgmentJournal) else journal,
            )

        binding = privacy_case_binding(record, source.native, source.contents, source.delivery)
        if self._privacy is not None and binding is not None:
            return await self._privacy.verify_inventory(
                subject, binding, inventory, members.claims, expected_sources=source.privacy
            )
        return inventory(source.privacy), None

    async def _case(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        round_number: int,
        case_id: str,
        journal: EvaluationJournalReconciliation | JudgmentJournal,
        rules: FrozenEvaluationRules,
        source_reads: EvaluationResultSources | None = None,
    ) -> tuple[EvaluationCaseJudgment, EvaluationCaseCostSources]:
        async with asyncio.timeout(420):
            source = await self._case_sources(
                subject, record, round_number, case_id, read_privacy=False
            )
            inventory, witness = await self._privacy_case(subject, record, source, journal)
            result = adjudicate_original_case(
                record,
                source.native,
                source.contents,
                source.costs,
                journal,
                delivery=source.delivery,
                preparations=source.preparations,
                history_member_claims=source.history_members.claims
                if source.history_members
                else None,
                privacy_sources=inventory,
                privacy_witness=witness,
                current_rules=rules,
                allow_usage_based=self._allow_usage_based,
            )
            if source_reads is not None:
                source_reads.observe(result, witness)
            return result, source.costs

    async def _source_cohort(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        journal: EvaluationJournalReconciliation | None = None,
        *,
        retained: Mapping[UUID, EvaluationCaseJudgment] | None = None,
    ) -> tuple[tuple[str, ...], tuple[ScoredCase, ...]]:
        checksums = []
        observed = []
        size = 0
        for assignment in sorted(record.receipt.tasks, key=lambda v: (v.round, v.case_id)):
            original = retained.get(assignment.task_id) if retained is not None else None
            if retained is not None and original is None:
                continue
            source = await self._case_sources(
                subject,
                record,
                assignment.round,
                assignment.case_id,
                read_privacy=False,
                archived_claims=original.history_member_claims if original is not None else None,
            )
            delivery = (
                source.delivery.model_dump(mode="json") if source.delivery is not None else None
            )
            body = {
                "native": native_model_source_checksum(source.native),
                "contents": source.contents.model_dump(mode="json"),
                "costs": source.costs.model_dump(mode="json"),
                "delivery": delivery,
            }
            if source.preparations is not None:
                body["preparations"] = source.preparations.model_dump(mode="json")
            witness = None
            if source.history_members is not None:
                body["history_members"] = source.history_members.model_dump(mode="json")
                inventory, witness = await self._privacy_case(subject, record, source, journal)
                assert inventory is not None
                # Complete shared-window inventories have their own 128 MiB
                # bound. Hash every original member without re-embedding the
                # entire host window in each of the 180 case comparison bodies.
                body["privacy_sources_checksum"] = privacy_source_checksum(
                    inventory.model_dump(mode="json")
                )
                if witness is not None:
                    body["privacy_witness_checksum"] = privacy_source_checksum(
                        witness.witness.model_dump(mode="json")
                    )
            if original is not None:
                # Reproduce the archived wire fingerprint for comparison only. The current
                # delivery inventory and its independently replayed IAM remain untouched.
                historical_delivery = (
                    payload_checksum({**delivery, "verifier_checksum": V58_DELIVERY_VERIFIER})
                    if delivery is not None
                    else None
                )
                if (
                    original.status != "passed"
                    or original.privacy_reference is None
                    or witness is None
                    or witness.witness.status != "passed"
                    or witness.witness.binding != original.privacy_reference.binding
                    or body["native"] != original.native_source_checksum
                    or payload_checksum(body["contents"]) != original.content_source_checksum
                    or payload_checksum(body["costs"]) != original.cost_source_checksum
                    or historical_delivery != original.delivery_source_checksum
                ):
                    raise InvalidMutation(
                        "Retained judgment differs from current authorized originals"
                    )
                observed.append((original, source.costs))
            # A frozen checksum, rather than aliasing the original mutable lookup
            # objects, detects changes during the second complete source read.
            length = len(source.native.model_dump_json().encode()) + len(
                json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
            )
            size += length
            if length > 16777216 or size > 134217728:
                raise InvalidMutation("Archived result source recheck exceeds its byte bound")
            checksums.append(payload_checksum(body))
        if retained is not None and len(observed) != len(retained):
            raise InvalidMutation("Retained judgment is outside the original cohort")
        return tuple(checksums), tuple(observed)

    async def authorize_archived_sources(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        collection_id: UUID,
        *,
        retained: tuple[EvaluationCaseJudgment, ...] | None = None,
    ) -> tuple[ScoredCase, ...]:
        """Reauthorize/read complete original graphs without running a different judger."""
        try:
            async with asyncio.timeout(4800):
                permissions = await self._permissions(subject)
                record = await self._native._queries._read(subject, run_id)
                await self._opening(subject, record, archived=True)
                current = self._installed_rules()
                selection = None
                if retained is not None:
                    require_v58_reused_cases(retained)
                    if any(v.run_id != run_id for v in retained):
                        raise InvalidMutation("Retained judgments must keep their original Run")
                    selection = {v.task_id: v for v in retained}
                source_scope = (
                    await self._case_source_scope(subject, record, collection_id)
                    if retained is not None
                    else self._source_scope(subject, record, whole_run=True)
                )
                async with source_scope:
                    journal = await self._journals.reconcile(subject, run_id, collection_id)
                    if retained is not None:
                        archived_journal = journal.model_copy(
                            update={"verifier_checksum": V58_JOURNAL_VERIFIER}
                        )
                        checksum = payload_checksum(archived_journal.model_dump(mode="json"))
                        if any(v.journal_source_checksum != checksum for v in retained):
                            raise InvalidMutation(
                                "Original V58 service journal differs from its seal"
                            )
                    before = await self._source_cohort(subject, record, journal, retained=selection)
                    if (
                        await self._source_cohort(subject, record, journal, retained=selection)
                        != before
                    ):
                        raise InvalidMutation(
                            "Original sources changed during archived result recheck"
                        )
                    if await self._journals.reconcile(subject, run_id, collection_id) != journal:
                        raise InvalidMutation(
                            "Original journal changed during archived result recheck"
                        )
                    if await self._native._queries._read(subject, run_id) != record:
                        raise InvalidMutation("Original Run changed during archived result recheck")
                    await self._opening(subject, record, archived=True)
                    if await self._permissions(subject) != permissions:
                        raise AuthorizationDenied(
                            "Current IAM changed during archived result recheck"
                        )
                    if self._installed_rules() != current:
                        raise InvalidMutation(
                            "Current reader implementation changed during archive reads"
                        )
                if await self._native._queries._read(subject, run_id) != record:
                    raise InvalidMutation("Original Run changed after archived source fence")
                if await self._permissions(subject) != permissions:
                    raise AuthorizationDenied("Current IAM changed after archived source fence")
                if self._installed_rules() != current:
                    raise InvalidMutation("Current reader changed after archived source fence")
                return before[1]
        except TimeoutError:
            raise EvaluationSourceTimeout(
                "Archived result source authorization exceeded its time bound"
            ) from None

    async def read_case(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        round_number: int,
        case_id: str,
        collection_id: UUID,
    ) -> EvaluationCaseJudgment:
        try:
            async with asyncio.timeout(3000):
                permissions = await self._permissions(subject)
                record = await self._native._queries._read(subject, run_id)
                await self._opening(subject, record)
                rules = self._rules(record)
                async with await self._case_source_scope(subject, record, collection_id):
                    journal = await self._journals.reconcile(subject, run_id, collection_id)
                    if not any(
                        (v.round_number, v.case_id) == (round_number, case_id)
                        for v in journal.cases
                    ):
                        raise InvalidMutation("Case has no closed source in this journal window")
                    view = JudgmentJournal(journal)
                    before = await self._case(subject, record, round_number, case_id, view, rules)
                    if (
                        await self._case(subject, record, round_number, case_id, view, rules)
                        != before
                    ):
                        raise InvalidMutation("Original case sources changed during judgment")
                    if await self._journals.reconcile(subject, run_id, collection_id) != journal:
                        raise InvalidMutation("Original journal sources changed during judgment")
                await self._fence(subject, run_id, record, permissions)
                return before[0]
        except TimeoutError:
            raise EvaluationSourceTimeout(
                "Case judgment exceeded its full source time bound"
            ) from None

    async def _cohort(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        journal: EvaluationJournalReconciliation,
        rules: FrozenEvaluationRules,
        assignments: Sequence[EvaluationCaseTaskReference] | None = None,
        *,
        protected_cases: Mapping[UUID, EvaluationCaseJudgment] | None = None,
        source_reads: EvaluationResultSources | None = None,
    ) -> tuple[tuple[EvaluationCaseJudgment, EvaluationCaseCostSources], ...]:
        result = []
        size = 0
        view = JudgmentJournal(journal)
        for assignment in sorted(
            record.receipt.tasks if assignments is None else assignments,
            key=lambda v: (v.round, v.case_id),
        ):
            case = await self._case(
                subject, record, assignment.round, assignment.case_id, view, rules, source_reads
            )
            if protected_cases:
                original = protected_cases.get(assignment.task_id)
                if original is not None and original != case[0]:
                    raise ArchivedRoundChanged(
                        "Independent segment read differs from its protected original"
                    )
            length = sum(len(v.model_dump_json().encode("utf-8")) for v in case)
            size += length
            if length > 2097152 or size > 134217728:
                raise InvalidMutation("Judgment cohort exceeds its complete source byte bound")
            result.append(case)
        return tuple(result)

    async def _round(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        journal: EvaluationJournalReconciliation,
        rules: FrozenEvaluationRules,
        number: int,
        saved: SavedRound | None,
        *,
        recheck_changed: bool = False,
        protected_cases: Mapping[UUID, EvaluationCaseJudgment] | None = None,
        source_reads: EvaluationResultSources | None = None,
        saved_source_checksum: str | None = None,
    ) -> ObservedResultSegment:
        assignments, _ = round_assignments(record, journal, number)
        scores = await self._cohort(
            subject,
            record,
            journal,
            rules,
            assignments,
            protected_cases=protected_cases,
            source_reads=source_reads,
        )
        observed = observe_result_segment(record, journal, number, scores)
        material = (
            source_reads.finish_round(number, [case for case, _ in scores])
            if source_reads is not None
            else None
        )
        if saved is not None:
            try:
                observed.require_same(saved)
            except ArchivedRoundChanged:
                if not recheck_changed:
                    raise
                if saved_source_checksum is not None and material == saved_source_checksum:
                    return observed
            else:
                return observed
        if (
            await self._cohort(
                subject, record, journal, rules, assignments, source_reads=source_reads
            )
            != scores
        ):
            raise InvalidMutation("Original sources changed during segment judgment")
        return observed

    async def read_segment(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        collection_id: UUID,
        number: int,
        *,
        archived: SavedRound | None = None,
    ) -> ObservedResultSegment:
        """Recompute every closed member of one preassigned round, including failed judgments."""
        return (
            await self.read_segments(
                subject,
                run_id,
                collection_id,
                (number,),
                archived={number: archived} if archived is not None else None,
            )
        )[number]

    async def read_segments(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        collection_id: UUID,
        numbers: tuple[int, ...],
        *,
        archived: Mapping[int, SavedRound] | None = None,
        on_segment: Callable[[ObservedResultSegment], Awaitable[None]] | None = None,
        source_timeout_seconds: float = 4800,
    ) -> dict[int, ObservedResultSegment]:
        """Share one authenticated source fence across the requested rounds."""
        if (
            not numbers
            or any(type(number) is not int or not 1 <= number <= 3 for number in numbers)
            or tuple(sorted(set(numbers))) != numbers
        ):
            raise InvalidMutation("Segments require distinct registered rounds in order")
        try:
            async with asyncio.timeout(source_timeout_seconds):
                permissions = await self._permissions(subject)
                record = await self._native._queries._read(subject, run_id)
                await self._opening(subject, record)
                rules = self._rules(record)
                async with await self._case_source_scope(subject, record, collection_id):
                    journal = await self._journals.reconcile(subject, run_id, collection_id)
                    if journal.closing.collection_id != collection_id:
                        raise InvalidMutation("Segment journal differs from the requested closing")
                    results = {}
                    for number in numbers:
                        observed = await self._round(
                            subject,
                            record,
                            journal,
                            rules,
                            number,
                            archived.get(number) if archived is not None else None,
                        )
                        results[number] = observed
                        if on_segment is not None:
                            await on_segment(observed)
                    if await self._journals.reconcile(subject, run_id, collection_id) != journal:
                        raise InvalidMutation("Original journal changed during segment judgment")
                await self._fence(subject, run_id, record, permissions)
                return results
        except TimeoutError:
            raise EvaluationSourceTimeout(
                "Segment judgment exceeded its source time bound"
            ) from None

    async def _fence(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        record: EvaluationRunReadRecord,
        permissions: AuthorizationSnapshot,
    ) -> None:
        if await self._native._queries._read(subject, run_id) != record:
            raise InvalidMutation("Original Run changed during judgment")
        await self._opening(subject, record)
        if await self._permissions(subject) != permissions:
            raise AuthorizationDenied("Current IAM changed during judgment")
        self._rules(record)

    async def read_run(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        collection_id: UUID,
        *,
        on_segment: Callable[[ObservedResultSegment], Awaitable[None]] | None = None,
        saved_rounds: Mapping[int, SavedRound] | None = None,
        protected_cases: Mapping[UUID, EvaluationCaseJudgment] | None = None,
        source_reads: EvaluationResultSources | None = None,
        saved_source_checksums: ResultRoundChecksums | None = None,
        source_timeout_seconds: float = 4800,
    ) -> EvaluationRunJudgment:
        """Reobserve all assignments. Prior observations must come from the saved result
        or this scoring Activity's native checkpoint and the corresponding protected M1 bytes.
        The native collector supplies its scheduled source time. Interactive reads
        keep their independent limit.
        """
        try:
            async with asyncio.timeout(source_timeout_seconds):
                permissions = await self._permissions(subject)
                record = await self._native._queries._read(subject, run_id)
                await self._opening(subject, record)
                rules = self._rules(record)
                async with self._source_scope(subject, record, whole_run=True):
                    journal = await self._journals.reconcile(subject, run_id, collection_id)
                    if journal.unstarted_task_ids:
                        raise InvalidMutation("A full Run judgment requires all 180 closed cases")
                    if on_segment is None and not saved_rounds:
                        cases = await self._cohort(subject, record, journal, rules)
                        if await self._cohort(subject, record, journal, rules) != cases:
                            raise InvalidMutation(
                                "Original case sources changed during full judgment"
                            )
                    else:
                        collected: list[ScoredCase] = []
                        total_bytes = 0
                        for number in (1, 2, 3):
                            observation = await self._round(
                                subject,
                                record,
                                journal,
                                rules,
                                number,
                                saved_rounds.get(number) if saved_rounds else None,
                                # A read can report a changed source after two current observations.
                                # An activity resuming a write must honor its exact checkpoint.
                                recheck_changed=on_segment is None,
                                protected_cases=protected_cases,
                                source_reads=source_reads,
                                saved_source_checksum=(
                                    saved_source_checksums[number - 1]
                                    if saved_source_checksums
                                    else None
                                ),
                            )
                            total_bytes += sum(
                                len(source.model_dump_json().encode())
                                for pair in observation.scores
                                for source in pair
                            )
                            if total_bytes > 134217728:
                                raise InvalidMutation(
                                    "Judgment cohort exceeds its complete source byte bound"
                                )
                            if on_segment is not None:
                                await on_segment(observation)
                            collected.extend(observation.scores)
                        cases = tuple(collected)
                    result = aggregate_case_judgments(
                        record,
                        tuple(v[0] for v in cases),
                        tuple(v[1] for v in cases),
                        allow_usage_based=self._allow_usage_based,
                    )
                    if await self._journals.reconcile(subject, run_id, collection_id) != journal:
                        raise InvalidMutation("Original journal changed during full judgment")
                    await self._fence(subject, run_id, record, permissions)
                await self._fence(subject, run_id, record, permissions)
                return result
        except TimeoutError:
            raise EvaluationSourceTimeout(
                "Run judgment exceeded its complete cohort time bound"
            ) from None
