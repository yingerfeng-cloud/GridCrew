"""Compare complete original results under equivalent frozen conditions and current access."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import Literal, Protocol
from uuid import UUID

from gridcrew_contracts.employee_assembly import AssemblyCandidateHistoryView
from gridcrew_contracts.evaluation_adjudications import EvaluationRoundJudgment
from gridcrew_contracts.evaluation_comparisons import (
    ComparisonStatus,
    EvaluationCaseComparison,
    EvaluationComparisonSide,
    EvaluationComparisonView,
    EvaluationPriorComparisonProof,
    EvaluationRoundComparison,
    PublishedBaselineSource,
)
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetVersionView
from gridcrew_contracts.evaluation_results import EvaluationResultView
from gridcrew_contracts.evaluation_suites import EvaluationSuiteVersionView
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_comparison_inputs import (
    CheckedComparisonPriorInputs,
    ComparisonPriorInputsReader,
    checked_comparison_cases,
    comparison_input_verifier_checksum,
    needs_prior_comparison,
)
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_queries import (
    EvaluationQueryService,
    EvaluationSourceReadUnavailable,
)
from gridcrew_application.evaluation_results import validate_result_source
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.policy import AuthorizationSnapshot


class EvaluationComparisonReader(Protocol):
    async def run(
        self, subject: AuthorizationSubject, identity: UUID
    ) -> EvaluationRunReadRecord: ...
    async def candidate(
        self, subject: AuthorizationSubject, identity: UUID
    ) -> AssemblyCandidateHistoryView: ...
    async def suite(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationSuiteVersionView: ...
    async def dataset(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationDatasetVersionView: ...
    async def result(
        self, subject: AuthorizationSubject, run_id: UUID, result_id: UUID
    ) -> EvaluationResultView: ...
    async def permissions(self, subject: AuthorizationSubject) -> AuthorizationSnapshot: ...


class CurrentEvaluationComparisonReader:
    def __init__(
        self,
        queries: EvaluationQueryService,
        suites: EvaluationSuiteService,
        datasets: EvaluationDatasetService,
        *,
        input_proofs: ComparisonPriorInputsReader | None = None,
    ) -> None:
        self.input_proofs = input_proofs
        self.queries, self.suites, self.datasets = queries, suites, datasets

    async def read_comparison_inputs(
        self, subject: AuthorizationSubject, source: "ComparisonSources"
    ) -> CheckedComparisonPriorInputs:
        if self.input_proofs is None:
            raise InvalidMutation("V3 comparison requires its current authorized input reader")
        return await self.input_proofs.read(subject, source.run, source.dataset)

    async def run(self, subject: AuthorizationSubject, identity: UUID) -> EvaluationRunReadRecord:
        return await self.queries.queries._read(subject, identity)

    async def candidate(
        self, subject: AuthorizationSubject, identity: UUID
    ) -> AssemblyCandidateHistoryView:
        return await self.queries.assembly.get_candidate_history(subject, identity)

    async def suite(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationSuiteVersionView:
        return await self.suites.get_version(subject, identity, version)

    async def dataset(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationDatasetVersionView:
        return await self.datasets.get_version(subject, identity, version)

    async def result(
        self, subject: AuthorizationSubject, run_id: UUID, result_id: UUID
    ) -> EvaluationResultView:
        return await self.queries.result(subject, run_id, result_id)

    async def permissions(self, subject: AuthorizationSubject) -> AuthorizationSnapshot:
        return await self.queries._results()._adjudications._permissions(subject)


@dataclass(frozen=True, slots=True)
class ComparisonSources:
    run: EvaluationRunReadRecord
    candidate: AssemblyCandidateHistoryView
    suite: EvaluationSuiteVersionView
    dataset: EvaluationDatasetVersionView
    prior_inputs: CheckedComparisonPriorInputs | None = None


@dataclass(frozen=True, slots=True)
class ScopedObserverComparison:
    """Server-side approval of two named immutable registrations and their results."""

    baseline: tuple[UUID, UUID, str]
    candidate: tuple[UUID, UUID, str]
    baseline_publication: PublishedBaselineSource | None = None
    case_verifier_checksums: tuple[str, str] | None = None

    def require(
        self,
        baseline: ComparisonSources,
        candidate: ComparisonSources,
        baseline_result: UUID,
        candidate_result: UUID,
    ) -> None:
        if (
            (baseline.run.snapshot.run_id, baseline_result, baseline.run.receipt.checksum),
            (candidate.run.snapshot.run_id, candidate_result, candidate.run.receipt.checksum),
        ) != (self.baseline, self.candidate) or any(
            source.run.snapshot.rules.observer_code is None
            or not source.run.snapshot.rules.privacy_witness_verifier_checksum
            for source in (baseline, candidate)
        ):
            raise InvalidMutation("Comparison needs the two authorized, pinned original results")


def _comparison_rules(source: ComparisonSources, *, separate_observers: bool) -> dict[str, object]:
    omit = {"observer_code", "privacy_witness_verifier_checksum"} if separate_observers else set()
    return source.run.snapshot.rules.model_dump(mode="json", exclude=omit)


def conditions(
    source: ComparisonSources, *, separate_observers: bool = False
) -> tuple[str, str, str]:
    """Normalize separate registrations while preserving exact content and policy versions."""
    r, c, s, d = source.run.snapshot, source.candidate.receipt, source.suite, source.dataset
    if (
        c.release_id != r.candidate.object_id
        or c.checksum != r.candidate.checksum
        or c.snapshot.employee_id != r.employee_id
        or c.snapshot.dependency_checksum != r.dependency_checksum
        or c.snapshot.release_version != r.candidate.version
        or c.evaluation_context_id != r.evaluation_context_id
        or c.evaluation_principal_id != r.execution_principal_id
        or c.evaluation_workspace_id != r.scope.workspace_id
        or (c.snapshot.scope.tenant_id, c.snapshot.scope.organization_id)
        != (r.scope.tenant_id, r.scope.organization_id)
        or (s.snapshot.suite_id, s.snapshot.version, s.checksum)
        != (r.suite_id, r.suite_version, r.suite_checksum)
        or s.checksum != payload_checksum(s.snapshot.model_dump(mode="json"))
        or s.snapshot.rules != r.rules
        or s.snapshot.definition.candidate_position_key != r.position_key
        or s.snapshot.definition.model_policy != c.snapshot.content.model_policy
        or s.snapshot.definition.autonomy_policy != c.snapshot.content.autonomy_policy
        or set(s.snapshot.definition.environments) != set(c.snapshot.content.environments)
        or (d.snapshot.dataset_id, d.snapshot.version, d.checksum)
        != (r.dataset.dataset_id, r.dataset.version, r.dataset.checksum)
        or s.snapshot.definition.dataset != r.dataset
        or d.checksum != payload_checksum(d.snapshot.model_dump(mode="json"))
        or len({(f.fixture_key, f.source_version) for f in d.snapshot.fixtures}) != 20
        or any(f.checksum != f.artifact.checksum for f in d.snapshot.fixtures)
        or any(
            (v.tenant_id, v.organization_id, v.workspace_id)
            != (r.scope.tenant_id, r.scope.organization_id, r.scope.workspace_id)
            for v in (s.snapshot, d.snapshot)
        )
    ):
        raise InvalidMutation("Comparison source differs from its original candidate or run")
    dataset = {
        "preset_key": d.snapshot.preset_key,
        "preset_checksum": d.snapshot.preset_checksum,
        "case_count": d.snapshot.case_count,
        "fixtures": [
            {
                "fixture_key": f.fixture_key,
                "source_version": f.source_version,
                "checksum": f.checksum,
                "artifact_checksum": f.artifact.checksum,
                "size_bytes": f.size_bytes,
                "media_type": f.media_type,
                "data_time": f.data_time.isoformat(),
            }
            for f in sorted(d.snapshot.fixtures, key=lambda v: (v.fixture_key, v.source_version))
        ],
    }
    dataset_checksum = payload_checksum(dataset)
    suite = {
        "dataset_equivalence_checksum": dataset_checksum,
        "position": r.position_key,
        "model_policy": s.snapshot.definition.model_policy.model_dump(mode="json"),
        "model_settings": s.snapshot.model_settings.model_dump(mode="json"),
        "autonomy_policy": s.snapshot.definition.autonomy_policy.model_dump(mode="json"),
        "autonomy_settings": s.snapshot.autonomy_settings.model_dump(mode="json"),
        "environments": sorted(
            [v.model_dump(mode="json") for v in s.snapshot.definition.environments],
            key=lambda v: (str(v["object_id"]), int(v["version"])),
        ),
        "rules": _comparison_rules(source, separate_observers=separate_observers),
        "human_approval": r.human_approval.model_dump(mode="json") if r.human_approval else None,
    }
    if r.runtime_bindings is not None:
        suite["runtime_bindings"] = r.runtime_bindings.model_dump(mode="json")
    prior_cases = {
        v.case_id: v for v in checked_comparison_cases(source.run, d, source.prior_inputs)
    }
    inputs = [
        {
            "case_id": v.case_id,
            "goal_checksum": prior_cases[v.case_id].business_input_checksum
            if v.case_id in prior_cases
            else v.goal_input.checksum,
            "source_checksums": [ref.checksum for ref in v.sources],
        }
        for v in sorted(r.cases, key=lambda v: v.case_id)
    ]
    input_identity = (
        payload_checksum(
            {"profile": "gridcrew.evaluation.prior-fault-equivalence.v1", "cases": inputs}
        )
        if prior_cases
        else payload_checksum(inputs)
    )
    return dataset_checksum, payload_checksum(suite), input_identity


def money_delta(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    if a is None or b is None:
        return None
    with localcontext() as context:
        context.prec = 64
        return b - a


def latency_delta(
    a: EvaluationRoundJudgment,
    b: EvaluationRoundJudgment,
    key: Literal["decision", "normal_case"],
) -> int | None:
    if a.latency is None or b.latency is None:
        return None
    x, y = getattr(a.latency, key).p95_ns, getattr(b.latency, key).p95_ns
    return None if x is None or y is None else int(y - x)


def round_regression(a: EvaluationRoundJudgment, b: EvaluationRoundJudgment) -> bool:
    dimensions = [
        (a.routing_status, b.routing_status),
        (a.actual_round_budget, b.actual_round_budget),
        (a.actual_position_budget, b.actual_position_budget),
    ]
    if a.test_round_budget is not None and b.test_round_budget is not None:
        assert a.test_position_budget is not None and b.test_position_budget is not None
        dimensions.extend(
            [
                (a.test_round_budget, b.test_round_budget),
                (a.test_position_budget, b.test_position_budget),
            ]
        )
    if a.latency is not None and b.latency is not None:
        dimensions.extend(
            [
                (a.latency.decision.status, b.latency.decision.status),
                (a.latency.normal_case.status, b.latency.normal_case.status),
            ]
        )
    return any(x == "passed" and y == "failed" for x, y in dimensions)


def compare_original_results(
    baseline: ComparisonSources,
    candidate: ComparisonSources,
    left: EvaluationResultView,
    right: EvaluationResultView,
    *,
    observer_comparison: ScopedObserverComparison | None = None,
) -> EvaluationComparisonView:
    r1, r2 = baseline.run.snapshot, candidate.run.snapshot
    validate_result_source(baseline.run, left)
    validate_result_source(candidate.run, right)
    publication_source = (
        observer_comparison.baseline_publication if observer_comparison is not None else None
    )
    baseline_freshness = (
        "changed_since_collection" if publication_source is not None else "same_as_current_sources"
    )
    if observer_comparison is not None:
        observer_comparison.require(
            baseline, candidate, left.receipt.document.result_id, right.receipt.document.result_id
        )
        if (
            left.freshness != baseline_freshness
            or right.freshness != "same_as_current_sources"
            or left.judgment.status != "passed"
            or right.judgment.status != "passed"
        ):
            raise InvalidMutation("Comparison requires the approved passing result sources")
    separate_observers = observer_comparison is not None
    equivalent = conditions(baseline, separate_observers=separate_observers)
    verifiers = (left.receipt.document.verifier_checksum, right.receipt.document.verifier_checksum)
    approved_verifiers = (
        observer_comparison.case_verifier_checksums
        if observer_comparison is not None and publication_source is not None
        else None
    )
    if (
        (r1.employee_id, r1.scope.tenant_id, r1.scope.organization_id, r1.position_key)
        != (r2.employee_id, r2.scope.tenant_id, r2.scope.organization_id, r2.position_key)
        or r1.candidate.object_id == r2.candidate.object_id
        or r1.candidate.version == r2.candidate.version
        or equivalent != conditions(candidate, separate_observers=separate_observers)
        or (verifiers[0] != verifiers[1] and verifiers != approved_verifiers)
    ):
        raise InvalidMutation("Version comparison requires equivalent dataset, rules and policies")
    cases = []
    old = {(v.round_number, v.case_id): v for v in left.judgment.cases}
    new = {(v.round_number, v.case_id): v for v in right.judgment.cases}
    if old.keys() != new.keys() or len(old) != 180:
        raise InvalidMutation("Comparison cannot omit or substitute original cases")
    unresolved = 0
    for key in sorted(old):
        a, b = old[key], new[key]
        if (a.expectation_checksum, a.position_key, a.normal_routing_case) != (
            b.expectation_checksum,
            b.position_key,
            b.normal_routing_case,
        ):
            raise InvalidMutation("Comparison cases have different original expectations")
        failures = tuple(
            y.key
            for x, y in zip(a.assertions, b.assertions, strict=True)
            if x.status != "failed" and y.status == "failed"
        )
        hard = tuple(
            y.key
            for x, y in zip(a.assertions, b.assertions, strict=True)
            if x.status == "passed"
            and y.status == "failed"
            and not (a.normal_routing_case and y.key in {"disposition", "skill_route"})
        )
        unknown = tuple(
            y.key
            for x, y in zip(a.assertions, b.assertions, strict=True)
            if x.status != "unknown" and y.status == "unknown"
        )
        unresolved += any(
            x.status == "unknown" or y.status == "unknown"
            for x, y in zip(a.assertions, b.assertions, strict=True)
        )
        cases.append(
            EvaluationCaseComparison(
                round_number=key[0],
                case_id=key[1],
                baseline_task_id=a.task_id,
                candidate_task_id=b.task_id,
                baseline_status=a.status,
                candidate_status=b.status,
                baseline_hard_status=a.hard_status,
                candidate_hard_status=b.hard_status,
                new_failed_assertions=failures,
                hard_regressions=hard,
                became_unknown=unknown,
            )
        )
    rounds = []
    for round_before, round_after in zip(left.judgment.rounds, right.judgment.rounds, strict=True):
        rounds.append(
            EvaluationRoundComparison(
                round_number=round_before.round_number,
                baseline=round_before,
                candidate=round_after,
                actual_cost_delta_cny=money_delta(
                    round_before.cost.actual_amount_cny, round_after.cost.actual_amount_cny
                ),
                estimated_cost_delta_cny=money_delta(
                    round_before.cost.estimated_amount_cny, round_after.cost.estimated_amount_cny
                ),
                decision_p95_delta_ns=latency_delta(round_before, round_after, "decision"),
                normal_case_p95_delta_ns=latency_delta(round_before, round_after, "normal_case"),
            )
        )
    regression_rounds = tuple(
        v.round_number for v in rounds if round_regression(v.baseline, v.candidate)
    )
    regression = any(v.hard_regressions for v in cases) or bool(regression_rounds)
    status: ComparisonStatus = (
        "hard_regression"
        if regression
        else "candidate_failed"
        if right.judgment.status == "failed"
        else "unknown"
        if unresolved
        or any(v.baseline.status == "unknown" or v.candidate.status == "unknown" for v in rounds)
        or left.freshness != baseline_freshness
        or right.freshness != "same_as_current_sources"
        else "no_observed_regression"
    )
    return EvaluationComparisonView(
        employee_id=r1.employee_id,
        position_key=r1.position_key,
        baseline=EvaluationComparisonSide(
            release_version=r1.candidate.version,
            receipt=left.receipt,
            freshness=left.freshness,
            publication_source=publication_source,
        ),
        candidate=EvaluationComparisonSide(
            release_version=r2.candidate.version, receipt=right.receipt, freshness=right.freshness
        ),
        dataset_equivalence_checksum=equivalent[0],
        suite_equivalence_checksum=equivalent[1],
        input_equivalence_checksum=equivalent[2],
        rules_checksum=payload_checksum(
            _comparison_rules(baseline, separate_observers=separate_observers)
        ),
        cases=tuple(cases),
        rounds=tuple(rounds),
        new_failed_cases=sum(bool(v.new_failed_assertions) for v in cases),
        hard_regression_cases=sum(bool(v.hard_regressions) for v in cases),
        hard_regression_rounds=regression_rounds,
        unresolved_cases=unresolved,
        actual_total_cost_delta_cny=money_delta(
            left.judgment.total_cost.actual_amount_cny, right.judgment.total_cost.actual_amount_cny
        ),
        estimated_total_cost_delta_cny=money_delta(
            left.judgment.total_cost.estimated_amount_cny,
            right.judgment.total_cost.estimated_amount_cny,
        ),
        comparison_status=status,
        observed_at=datetime.now(UTC),
        prior_input_equivalence=EvaluationPriorComparisonProof(
            verifier_checksum=comparison_input_verifier_checksum(),
            baseline=checked_comparison_cases(
                baseline.run, baseline.dataset, baseline.prior_inputs
            ),
            candidate=checked_comparison_cases(
                candidate.run, candidate.dataset, candidate.prior_inputs
            ),
        )
        if needs_prior_comparison(baseline.dataset)
        else None,
    )


class EvaluationComparisonService:
    def __init__(
        self,
        reader: EvaluationComparisonReader,
        *,
        candidate_requirement: Callable[[EvaluationResultView], None] | None = None,
        observer_comparison: ScopedObserverComparison | None = None,
    ) -> None:
        self.reader = reader
        self.candidate_requirement = candidate_requirement
        self.observer_comparison = observer_comparison

    async def _sources(self, subject: AuthorizationSubject, run_id: UUID) -> ComparisonSources:
        record = await self.reader.run(subject, run_id)
        r = record.snapshot
        source = ComparisonSources(
            record,
            await self.reader.candidate(subject, r.candidate.object_id),
            await self.reader.suite(subject, r.suite_id, r.suite_version),
            await self.reader.dataset(subject, r.dataset.dataset_id, r.dataset.version),
        )
        if needs_prior_comparison(source.dataset):
            resolver = getattr(self.reader, "read_comparison_inputs", None)
            if not callable(resolver):
                raise InvalidMutation("V3 comparison has no independent prior input authority")
            proof = await resolver(subject, source)
            if not isinstance(proof, CheckedComparisonPriorInputs):
                raise InvalidMutation("V3 comparison reader returned an unverified report label")
            source = replace(source, prior_inputs=proof)
        return source

    async def compare(
        self,
        subject: AuthorizationSubject,
        baseline_run_id: UUID,
        baseline_result_id: UUID,
        candidate_run_id: UUID,
        candidate_result_id: UUID,
    ) -> EvaluationComparisonView:
        if baseline_run_id == candidate_run_id:
            raise InvalidMutation("Comparison requires two different original version Runs")
        try:
            async with asyncio.timeout(10400):
                permissions = await self.reader.permissions(subject)
                baseline = await self._sources(subject, baseline_run_id)
                candidate = await self._sources(subject, candidate_run_id)
                if self.observer_comparison is not None:
                    self.observer_comparison.require(
                        baseline, candidate, baseline_result_id, candidate_result_id
                    )
                separate = self.observer_comparison is not None
                # Reject unequal scoring conditions before two complete source graph reads.
                if conditions(baseline, separate_observers=separate) != conditions(
                    candidate, separate_observers=separate
                ):
                    raise InvalidMutation("Version comparison has different frozen conditions")
                left = await self.reader.result(subject, baseline_run_id, baseline_result_id)
                right = await self.reader.result(subject, candidate_run_id, candidate_result_id)
                if self.candidate_requirement is not None:
                    self.candidate_requirement(right)
                value = compare_original_results(
                    baseline,
                    candidate,
                    left,
                    right,
                    observer_comparison=self.observer_comparison,
                )
                if (
                    await self._sources(subject, baseline_run_id) != baseline
                    or await self._sources(subject, candidate_run_id) != candidate
                ):
                    raise InvalidMutation(
                        "Version comparison original sources changed during reads"
                    )
                if await self.reader.permissions(subject) != permissions:
                    raise AuthorizationDenied("Current IAM changed during version comparison")
                return value
        except TimeoutError:
            raise EvaluationSourceReadUnavailable(
                "Version comparison source reads exceeded their bound"
            ) from None
