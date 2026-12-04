"""Closed native fences around historical costs and complete, original-run rollups."""

import asyncio
import hashlib
from collections.abc import Mapping
from decimal import Decimal, localcontext
from importlib.resources import files
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_costs import (
    EvaluationCaseCostSources,
    EvaluationCostRollup,
    EvaluationRunCostSources,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.evaluation_cohorts import require_complete_cohort
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import AuthorizationSnapshot


class EvaluationCostReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseCostSources: ...


def _sum(values: tuple[Decimal | None, ...]) -> Decimal | None:
    if not values or any(v is None for v in values):
        return None
    with localcontext() as precision:
        precision.prec = 60
        return sum((v for v in values if v is not None), Decimal("0"))


def rollup_cost_cases(
    record: EvaluationRunReadRecord, cases: tuple[EvaluationCaseCostSources, ...]
) -> EvaluationRunCostSources:
    rounds, total = rollup_cost_totals(record, cases)
    verifier = payload_checksum(
        {
            "reader": hashlib.sha256(
                files("gridcrew_application").joinpath("evaluation_cost_sources.py").read_bytes()
            ).hexdigest(),
            "sources": sorted({c.verifier_checksum for c in cases}),
        }
    )
    return EvaluationRunCostSources(
        run_id=record.snapshot.run_id,
        run_checksum=record.receipt.checksum,
        cases=cases,
        rounds=rounds,
        total=total,
        verifier_checksum=verifier,
    )


def rollup_cost_totals(
    record: EvaluationRunReadRecord,
    cases: tuple[EvaluationCaseCostSources, ...],
    sources: Mapping[UUID, EvaluationRunReadRecord] | None = None,
) -> tuple[tuple[EvaluationCostRollup, ...], EvaluationCostRollup]:
    require_complete_cohort(
        record,
        tuple(
            (m.run_id, m.run_checksum, m.round_number, m.case_id, m.task_id)
            for m in (case.models for case in cases)
        ),
        sources or {},
    )
    entry_keys: set[str] = set()
    identities: set[tuple[str, UUID]] = set()
    for case in cases:
        m = case.models
        for call in case.calls:
            model = next(c for c in case.models.calls if c.call_id == call.call_id)
            context = model.inputs.context
            if (
                context.owner_id != m.task_id
                or context.scope != record.snapshot.scope
                or (context.release != record.snapshot.candidate or context.purpose != "evaluation")
                or (call.operation_id, call.reservation_id)
                != (model.operation_id, model.budget_reservation_id)
            ):
                raise InvalidMutation("Cost call changes its original Task/operation/reservation")
            for identity in (
                ("call", call.call_id),
                ("operation", call.operation_id),
                ("reservation", call.reservation_id),
            ):
                if identity in identities:
                    raise InvalidMutation("A logical model call cannot fund multiple cost cases")
                identities.add(identity)
            calculation = call.test_calculation
            if calculation is not None:
                for identity in (
                    ("settlement", calculation.settlement_id),
                    ("charge_evidence", calculation.evidence_id),
                ):
                    if identity in identities:
                        raise InvalidMutation(
                            "A test calculation source cannot be reused across cases"
                        )
                    identities.add(identity)
            for charge in call.charges:
                for identity in (
                    ("settlement", charge.settlement_id),
                    ("charge_evidence", charge.evidence_id),
                ):
                    if identity in identities:
                        raise InvalidMutation("A settlement source cannot be reused across cases")
                    identities.add(identity)
                for entry in charge.entries:
                    if entry.entry_key in entry_keys:
                        raise InvalidMutation(
                            "A billing entry cannot be counted across multiple cases"
                        )
                    entry_keys.add(entry.entry_key)

    def bucket(number: int | None) -> EvaluationCostRollup:
        group = tuple(c for c in cases if number is None or c.models.round_number == number)
        actual = tuple(c.actual_amount_cny for c in group)
        return EvaluationCostRollup(
            round_number=number,
            known_actual_cases=sum(v is not None for v in actual),
            unknown_actual_cases=sum(v is None for v in actual),
            confirmed_case_subtotal_cny=_sum(tuple(v for v in actual if v is not None)),
            actual_amount_cny=_sum(actual),
            estimated_amount_cny=_sum(tuple(c.estimated_amount_cny for c in group)),
            test_calculated_amount_cny=_sum(tuple(c.test_calculated_amount_cny for c in group)),
        )

    return tuple(bucket(r) for r in (1, 2, 3)), bucket(None)


class EvaluationCostSourceService:
    def __init__(
        self,
        native: EvaluationCaseNativeSourceService,
        costs: EvaluationCostReader,
        authorization: AuthorizationService,
    ) -> None:
        self._native, self._costs, self._authorization = native, costs, authorization

    async def read_case(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> EvaluationCaseCostSources:
        try:
            async with asyncio.timeout(240):
                source = await self._native.read_case(subject, run_id, round_number, case_id)
                if (
                    source.runs[-1].status in {"running", "continued_as_new"}
                    or source.runs[-1].closed_at is None
                ):
                    raise InvalidMutation("Historical costs require a closed native Task chain")
                fingerprint = native_model_source_checksum(source)
                result = await self._costs.read(subject, source)
                m = result.models
                if (
                    m.run_id,
                    m.run_checksum,
                    m.round_number,
                    m.case_id,
                    m.task_id,
                    m.native_source_checksum,
                ) != (
                    source.run_id,
                    source.run_checksum,
                    source.round_number,
                    source.case_id,
                    source.task_id,
                    fingerprint,
                ):
                    raise InvalidMutation("Historical cost belongs to another native case")
                current = await self._native.read_case(subject, run_id, round_number, case_id)
                if native_model_source_checksum(current) != fingerprint:
                    raise InvalidMutation("Native source changed during historical cost reads")
                return result
        except TimeoutError:
            raise InvalidMutation("Historical cost collection exceeded its time bound") from None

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
            raise AuthorizationDenied("Cost collection requires the current actual reader")
        return snapshot

    async def _cases(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> tuple[EvaluationCaseCostSources, ...]:
        result = []
        size = 0
        for assignment in sorted(record.receipt.tasks, key=lambda t: (t.round, t.case_id)):
            case = await self.read_case(
                subject, record.snapshot.run_id, assignment.round, assignment.case_id
            )
            length = len(case.model_dump_json().encode("utf-8"))
            size += length
            if length > 1048576 or size > 67108864:
                raise InvalidMutation("Cost cohort exceeds its full source byte bound")
            result.append(case)
        return tuple(result)

    async def read_run(
        self, subject: AuthorizationSubject, run_id: UUID
    ) -> EvaluationRunCostSources:
        try:
            async with asyncio.timeout(2400):
                before = await self._permissions(subject)
                record = await self._native._queries._read(subject, run_id)
                cases = await self._cases(subject, record)
                result = rollup_cost_cases(record, cases)
                if await self._cases(subject, record) != cases:
                    raise InvalidMutation("Historical costs changed during full cohort reads")
                if await self._native._queries._read(subject, run_id) != record:
                    raise InvalidMutation("Original Run changed during cost aggregation")
                if await self._permissions(subject) != before:
                    raise AuthorizationDenied("Current IAM changed during cost aggregation")
                return result
        except TimeoutError:
            raise InvalidMutation("Historical cost cohort exceeded its time bound") from None
