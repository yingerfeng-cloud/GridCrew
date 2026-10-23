"""Current authorized case judgments, with complete three-round source fences.

This reads the original native/SQL/M1 sources. It neither dispatches Tasks nor writes
scores, settles budgets, publishes an employee or grants a release qualification.
"""

import asyncio
import json
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_adjudications import (
    EvaluationCaseJudgment,
    EvaluationRoundJudgment,
    EvaluationRunJudgment,
    JudgmentStatus,
    judgment_status,
)
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_journal_reconciliation import EvaluationJournalReconciliation
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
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
from gridcrew_application.evaluation_content_sources import EvaluationContentSourceReader
from gridcrew_application.evaluation_cost_sources import EvaluationCostReader, rollup_cost_cases
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_observers import EvaluationRuleReader
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.evaluation_timings import observe_round_latency
from gridcrew_application.policy import AuthorizationSnapshot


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
) -> EvaluationRunJudgment:
    assignments = {(v.round, v.case_id, v.task_id) for v in record.receipt.tasks}
    if (
        len(cases) != 180
        or len({v.task_id for v in cases}) != 180
        or {(v.round_number, v.case_id, v.task_id) for v in cases} != assignments
        or any(
            (v.run_id, v.run_checksum, v.position_key, v.verifier_checksum)
            != (
                record.snapshot.run_id,
                record.receipt.checksum,
                record.snapshot.position_key,
                case_judgment_verifier_checksum(),
            )
            for v in cases
        )
    ):
        raise InvalidMutation("Judgment aggregation requires every original case exactly once")
    rollup = rollup_cost_cases(record, costs)
    cost_map = {v.models.task_id: v for v in costs}
    specs = {v.case_id: v for v in evaluation_preset().cases}
    rounds = []
    for number in (1, 2, 3):
        group = [v for v in cases if v.round_number == number]
        for case in group:
            if case.cost_source_checksum != payload_checksum(
                cost_map[case.task_id].model_dump(mode="json")
            ):
                raise InvalidMutation("Judgment and aggregate cost sources differ")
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
        cost = next(v for v in rollup.rounds if v.round_number == number)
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
                latency=latency,
                status=judgment_status(
                    (hard, routing, round_budget, position_budget, latency.status)
                ),
            )
        )
    return EvaluationRunJudgment(
        run_id=record.snapshot.run_id,
        run_checksum=record.receipt.checksum,
        verifier_checksum=case_judgment_verifier_checksum(),
        cases=tuple(sorted(cases, key=lambda v: (v.round_number, v.case_id))),
        rounds=tuple(rounds),
        total_cost=rollup.total,
        status=judgment_status(tuple(v.status for v in rounds)),
    )


@dataclass(frozen=True, slots=True)
class OriginalCaseSources:
    native: EvaluationCaseNativeSources
    contents: EvaluationCaseContentSources
    costs: EvaluationCaseCostSources
    delivery: EvaluationCaseDeliverySources | None
    preparations: EvaluationCasePreparationSources | None = None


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
        current_rules: EvaluationRuleReader,
    ) -> None:
        self._native, self._contents, self._costs = native, contents, costs
        self._journals, self._authorization = journals, authorization
        self._deliveries = deliveries
        self._preparations = preparations
        self._current_rules = current_rules

    def _rules(self, record: EvaluationRunReadRecord) -> FrozenEvaluationRules:
        # Historical unpinned observations remain partial observations; new
        # default starts require the complete installed core code pin.
        current = (
            self._installed_rules()
            if record.snapshot.rules.observer_code is not None
            else evaluation_rules()
        )
        try:
            current = FrozenEvaluationRules.model_validate(current.model_dump())
        except ValueError as error:
            raise InvalidMutation("Current evaluation observer pin is malformed") from error
        if current != record.snapshot.rules:
            raise InvalidMutation(
                "Original evaluation observer implementation or runtime dependencies changed"
            )
        return current

    def _installed_rules(self) -> FrozenEvaluationRules:
        try:
            return FrozenEvaluationRules.model_validate(self._current_rules().model_dump())
        except ValueError as error:
            raise InvalidMutation("Current evaluation observer pin is malformed") from error

    def compatible_current_code(self, record: EvaluationRunReadRecord) -> bool:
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
    ) -> "OriginalCaseSources":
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
            current = await self._native.read_case(
                subject, record.snapshot.run_id, round_number, case_id
            )
            if native_model_source_checksum(current) != stamp:
                raise InvalidMutation("Original native case changed during judgment reads")
            return OriginalCaseSources(native, contents, costs, delivery, preparations)

    async def _case(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        round_number: int,
        case_id: str,
        journal: EvaluationJournalReconciliation | JudgmentJournal,
        rules: FrozenEvaluationRules,
    ) -> tuple[EvaluationCaseJudgment, EvaluationCaseCostSources]:
        async with asyncio.timeout(420):
            source = await self._case_sources(subject, record, round_number, case_id)
            result = adjudicate_original_case(
                record,
                source.native,
                source.contents,
                source.costs,
                journal,
                delivery=source.delivery,
                preparations=source.preparations,
                current_rules=rules,
            )
            return result, source.costs

    async def _source_cohort(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> tuple[str, ...]:
        checksums = []
        size = 0
        for assignment in sorted(record.receipt.tasks, key=lambda v: (v.round, v.case_id)):
            source = await self._case_sources(subject, record, assignment.round, assignment.case_id)
            body = {
                "native": native_model_source_checksum(source.native),
                "contents": source.contents.model_dump(mode="json"),
                "costs": source.costs.model_dump(mode="json"),
                "delivery": source.delivery.model_dump(mode="json")
                if source.delivery is not None
                else None,
            }
            if source.preparations is not None:
                body["preparations"] = source.preparations.model_dump(mode="json")
            # A frozen checksum, rather than aliasing the original mutable lookup
            # objects, detects changes during the second complete source read.
            length = len(source.native.model_dump_json().encode()) + len(
                json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
            )
            size += length
            if length > 16777216 or size > 134217728:
                raise InvalidMutation("Archived result source recheck exceeds its byte bound")
            checksums.append(payload_checksum(body))
        return tuple(checksums)

    async def authorize_archived_sources(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> None:
        """Reauthorize/read complete original graphs without running a different judger."""
        try:
            async with asyncio.timeout(4800):
                permissions = await self._permissions(subject)
                record = await self._native._queries._read(subject, run_id)
                current = self._installed_rules()
                journal = await self._journals.reconcile(subject, run_id, collection_id)
                before = await self._source_cohort(subject, record)
                if await self._source_cohort(subject, record) != before:
                    raise InvalidMutation("Original sources changed during archived result recheck")
                if await self._journals.reconcile(subject, run_id, collection_id) != journal:
                    raise InvalidMutation("Original journal changed during archived result recheck")
                if await self._native._queries._read(subject, run_id) != record:
                    raise InvalidMutation("Original Run changed during archived result recheck")
                if await self._permissions(subject) != permissions:
                    raise AuthorizationDenied("Current IAM changed during archived result recheck")
                if self._installed_rules() != current:
                    raise InvalidMutation(
                        "Current reader implementation changed during archive reads"
                    )
        except TimeoutError:
            raise InvalidMutation(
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
                rules = self._rules(record)
                journal = await self._journals.reconcile(subject, run_id, collection_id)
                view = JudgmentJournal(journal)
                before = await self._case(subject, record, round_number, case_id, view, rules)
                if await self._case(subject, record, round_number, case_id, view, rules) != before:
                    raise InvalidMutation("Original case sources changed during judgment")
                if await self._journals.reconcile(subject, run_id, collection_id) != journal:
                    raise InvalidMutation("Original journal sources changed during judgment")
                await self._fence(subject, run_id, record, permissions)
                return before[0]
        except TimeoutError:
            raise InvalidMutation("Case judgment exceeded its full source time bound") from None

    async def _cohort(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        journal: EvaluationJournalReconciliation,
        rules: FrozenEvaluationRules,
    ) -> tuple[tuple[EvaluationCaseJudgment, EvaluationCaseCostSources], ...]:
        result = []
        size = 0
        view = JudgmentJournal(journal)
        for assignment in sorted(record.receipt.tasks, key=lambda v: (v.round, v.case_id)):
            case = await self._case(
                subject, record, assignment.round, assignment.case_id, view, rules
            )
            length = sum(len(v.model_dump_json().encode("utf-8")) for v in case)
            size += length
            if length > 2097152 or size > 134217728:
                raise InvalidMutation("Judgment cohort exceeds its complete source byte bound")
            result.append(case)
        return tuple(result)

    async def _fence(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        record: EvaluationRunReadRecord,
        permissions: AuthorizationSnapshot,
    ) -> None:
        if await self._native._queries._read(subject, run_id) != record:
            raise InvalidMutation("Original Run changed during judgment")
        if await self._permissions(subject) != permissions:
            raise AuthorizationDenied("Current IAM changed during judgment")
        self._rules(record)

    async def read_run(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        collection_id: UUID,
    ) -> EvaluationRunJudgment:
        try:
            async with asyncio.timeout(4800):
                permissions = await self._permissions(subject)
                record = await self._native._queries._read(subject, run_id)
                rules = self._rules(record)
                journal = await self._journals.reconcile(subject, run_id, collection_id)
                cases = await self._cohort(subject, record, journal, rules)
                result = aggregate_case_judgments(
                    record, tuple(v[0] for v in cases), tuple(v[1] for v in cases)
                )
                if await self._cohort(subject, record, journal, rules) != cases:
                    raise InvalidMutation("Original case sources changed during full judgment")
                if await self._journals.reconcile(subject, run_id, collection_id) != journal:
                    raise InvalidMutation("Original journal changed during full judgment")
                await self._fence(subject, run_id, record, permissions)
                return result
        except TimeoutError:
            raise InvalidMutation("Run judgment exceeded its complete cohort time bound") from None
