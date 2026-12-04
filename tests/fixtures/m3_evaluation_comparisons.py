"""Two fully typed version cohorts over explicit read/IAM ports, never real model evidence.

The unknown judgment prototype comes from the actual collector's declared software
fixture. Scoped registrations/Task references are distinct; shared bytes, policy
versions and rules are retained. Counterexample mutations are software-only.
"""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

from gridcrew_application import ActorContext, AuthorizationDenied, AuthorizationSnapshot
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_comparisons import ComparisonSources
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.employee_assembly import AssemblyCandidateHistoryView
from gridcrew_contracts.evaluation_adjudications import (
    EvaluationCaseJudgment,
    EvaluationRunJudgment,
    JudgmentStatus,
    judgment_status,
)
from gridcrew_contracts.evaluation_results import EvaluationResultView
from gridcrew_contracts.evaluation_runs import (
    EVALUATION_RUN_NAMESPACE,
    EvaluationCaseInputs,
    EvaluationCaseTaskReference,
    EvaluationRunReceipt,
    EvaluationRunSnapshot,
    evaluation_case_task_manifest,
)
from gridcrew_contracts.evaluation_suites import DatasetVersionReference, FrozenEvaluationRules
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


def source_pair(
    *, rules: FrozenEvaluationRules | None = None
) -> tuple[ComparisonSources, ComparisonSources, EvaluationRunFixture]:
    f = EvaluationRunFixture()
    sources = []
    for version in (2, 3):
        workspace, release_id, run_id = (UUID(int=v + version) for v in (2000, 3000, 4000))
        receipt = f.history.receipt
        body = receipt.snapshot.model_copy(update={"release_version": version})
        receipt = receipt.model_copy(
            update={
                "release_id": release_id,
                "snapshot": body,
                "checksum": payload_checksum(body.model_dump(mode="json")),
                "evaluation_workspace_id": workspace,
                "evaluation_context_id": UUID(int=5000 + version),
                "evaluation_principal_id": UUID(int=6000 + version),
            }
        )
        history = f.history.model_copy(update={"receipt": receipt})
        ds = f.dataset.snapshot.model_copy(
            update={"dataset_id": UUID(int=7000 + version), "workspace_id": workspace}
        )
        dataset = f.dataset.model_copy(
            update={
                "snapshot": ds,
                "checksum": payload_checksum(ds.model_dump(mode="json")),
                "dataset": f.dataset.dataset.model_copy(
                    update={"id": ds.dataset_id, "workspace_id": workspace}
                ),
            }
        )
        dsref = DatasetVersionReference(
            dataset_id=ds.dataset_id, version=1, checksum=dataset.checksum
        )
        ss = f.suite.snapshot.model_copy(
            update={
                "suite_id": UUID(int=8000 + version),
                "workspace_id": workspace,
                "definition": f.suite.snapshot.definition.model_copy(update={"dataset": dsref}),
                "rules": rules if rules is not None else f.suite.snapshot.rules,
            }
        )
        suite = f.suite.model_copy(
            update={
                "snapshot": ss,
                "checksum": payload_checksum(ss.model_dump(mode="json")),
                "suite": f.suite.suite.model_copy(
                    update={"id": ss.suite_id, "workspace_id": workspace}
                ),
            }
        )
        run = EvaluationRunSnapshot(
            run_id=run_id,
            scope=body.scope.model_copy(update={"workspace_id": workspace}),
            employee_id=body.employee_id,
            candidate=AssetVersionContract(
                kind="employee_release",
                object_id=release_id,
                scope=body.scope,
                version=version,
                schema_version=1,
                checksum=receipt.checksum,
            ),
            dependency_checksum=body.dependency_checksum,
            suite_id=ss.suite_id,
            suite_version=1,
            suite_checksum=suite.checksum,
            dataset=dsref,
            rules=ss.rules,
            configuration_checksum=payload_checksum({"software_only_version": version}),
            position_key="source_cite",
            evaluation_context_id=receipt.evaluation_context_id,
            execution_principal_id=receipt.evaluation_principal_id,
            cases=tuple(
                EvaluationCaseInputs(case_id=c.case_id, goal_input=f.goals[c.case_id])
                for c in evaluation_preset().cases
            ),
        )
        source = ComparisonSources(
            EvaluationRunReadRecord(run, make_receipt(run)), history, suite, dataset
        )
        sources.append(source)
    return sources[0], sources[1], f


def make_receipt(run: EvaluationRunSnapshot) -> EvaluationRunReceipt:
    specs = {c.case_id: c for c in evaluation_preset().cases}
    return EvaluationRunReceipt(
        run_id=run.run_id,
        checksum=payload_checksum(run.model_dump(mode="json")),
        created_by=UUID(int=6),
        created_at=datetime.now(UTC),
        tasks=tuple(
            EvaluationCaseTaskReference(
                round=round_number,
                case_id=c.case_id,
                task_id=uuid5(EVALUATION_RUN_NAMESPACE, f"{run.run_id}:{round_number}:{c.case_id}"),
                input_digest=payload_checksum(
                    evaluation_case_task_manifest(
                        run, c, require_approval=specs[c.case_id].slice == "unapproved_write"
                    ).model_dump(mode="json")
                ),
            )
            for round_number in (1, 2, 3)
            for c in run.cases
        ),
    )


def rebind(source: ComparisonSources) -> ComparisonSources:
    """Build a self-consistent counterexample instead of relying on a trivial bad hash."""
    ds = source.dataset
    ds = ds.model_copy(update={"checksum": payload_checksum(ds.snapshot.model_dump(mode="json"))})
    r = source.run.snapshot
    dsref = r.dataset.model_copy(update={"checksum": ds.checksum})
    ss = source.suite.snapshot.model_copy(
        update={
            "definition": source.suite.snapshot.definition.model_copy(update={"dataset": dsref})
        }
    )
    suite = source.suite.model_copy(
        update={"snapshot": ss, "checksum": payload_checksum(ss.model_dump(mode="json"))}
    )
    r = r.model_copy(update={"suite_checksum": suite.checksum, "dataset": dsref, "rules": ss.rules})
    return replace(source, run=EvaluationRunReadRecord(r, make_receipt(r)), dataset=ds, suite=suite)


def result_view(source: ComparisonSources) -> EvaluationResultView:
    value = json.loads(Path("apps/web/tests/fixtures/evaluation-read.json").read_text())["result"]
    r, receipt = source.run.snapshot, source.run.receipt
    tasks = {(v.round, v.case_id): v.task_id for v in receipt.tasks}
    judgment = value["judgment"]
    judgment.update(run_id=str(r.run_id), run_checksum=receipt.checksum)
    for case in judgment["cases"]:
        case.update(
            run_id=str(r.run_id),
            run_checksum=receipt.checksum,
            task_id=str(tasks[(case["round_number"], case["case_id"])]),
        )
    d = value["receipt"]["document"]
    d.update(
        result_id=str(uuid5(r.run_id, "software-comparison-result")),
        run_id=str(r.run_id),
        run_checksum=receipt.checksum,
        scope=r.scope.model_dump(mode="json"),
        candidate=r.candidate.model_dump(mode="json"),
        dependency_checksum=r.dependency_checksum,
        suite_id=str(r.suite_id),
        suite_version=r.suite_version,
        suite_checksum=r.suite_checksum,
        dataset=r.dataset.model_dump(mode="json"),
        rules_checksum=payload_checksum(r.rules.model_dump(mode="json")),
        configuration_checksum=r.configuration_checksum,
    )
    if r.rules.uses_observed_usage:
        j = value["judgment"]
        j["profile"] = "gridcrew.evaluation.run-judgment.v2"
        for c in j["cases"]:
            c.update(profile="gridcrew.evaluation.case-judgment.v2", retained_unknown_cost_calls=0)
            for a in c["assertions"]:
                if a["key"] == "input_token_recount":
                    a["key"] = "input_usage_verification"
                if a["key"] == "actual_task_cost":
                    a["key"] = "test_task_budget"
        for rv in j["rounds"]:
            rv.update(test_round_budget="unknown", test_position_budget="unknown")
    return rebuild_view(value)


def rebuild_view(value: dict[str, Any]) -> EvaluationResultView:
    j = value["judgment"]
    parsed = [EvaluationCaseJudgment.model_validate(c) for c in j["cases"]]
    for round_value in j["rounds"]:
        group = [c for c in parsed if c.round_number == round_value["round_number"]]
        normal = [c for c in group if c.normal_routing_case]
        good = sum(c.routing_correct is True for c in normal)
        bad = sum(c.routing_correct is False for c in normal)
        unknown = sum(c.routing_correct is None for c in normal)
        routing: JudgmentStatus = "failed" if bad > 1 else "unknown" if unknown else "passed"
        failed = sum(c.hard_status == "failed" for c in group)
        unresolved = sum(c.hard_status == "unknown" for c in group)
        hard: JudgmentStatus = "failed" if failed else "unknown" if unresolved else "passed"
        round_value.update(
            normal_correct=good,
            normal_incorrect=bad,
            normal_unknown=unknown,
            routing_status=routing,
            failed_cases=failed,
            unknown_cases=unresolved,
        )
        budgets = (round_value["actual_round_budget"], round_value["actual_position_budget"])
        if round_value.get("test_round_budget") is not None:
            budgets = (
                round_value["test_round_budget"],
                round_value["test_position_budget"],
                *(v for v in budgets if v == "failed"),
            )
        round_value["status"] = judgment_status(
            (
                hard,
                routing,
                *budgets,
                *((round_value["latency"]["status"],) if round_value.get("latency") else ()),
            )
        )
    j["status"] = judgment_status(tuple(v["status"] for v in j["rounds"]))
    # Include contract defaults (for example a new latency profile) before hashing.
    j = EvaluationRunJudgment.model_validate(j).model_dump(mode="json")
    value["judgment"] = j
    d = value["receipt"]["document"]
    d["status"] = j["status"]
    d["result_checksum"] = payload_checksum(j)
    value["receipt"]["evidence_checksum"] = payload_checksum(d)
    return EvaluationResultView.model_validate(value)


class ComparisonReadPort:
    """Explicit IAM/header/full-source-read port; the default API never uses this class."""

    def __init__(self, *, rules: FrozenEvaluationRules | None = None) -> None:
        a, b, self.f = source_pair(rules=rules)
        self.sources = {s.run.snapshot.run_id: s for s in (a, b)}
        self.views = {key: result_view(s) for key, s in self.sources.items()}
        self.reads: list[UUID] = []
        self.after_result: Callable[[], None] | None = None
        self.revoked = False

    async def permissions(self, subject: Any) -> AuthorizationSnapshot:
        if self.revoked:
            raise AuthorizationDenied("explicit current-reader port revoked")
        return AuthorizationSnapshot(
            ActorContext(
                subject.principal_id,
                subject.actor_type,
                subject.authentication_method,
                subject.tenant_id,
                UUID(int=9),
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            ),
            (),
        )

    async def run(self, subject: Any, identity: UUID) -> EvaluationRunReadRecord:
        if subject.tenant_id != self.f.subject.tenant_id:
            from gridcrew_application import ResourceNotFound

            raise ResourceNotFound("explicit tenant port")
        return self.sources[identity].run

    async def candidate(self, subject: Any, identity: UUID) -> AssemblyCandidateHistoryView:
        return next(
            s.candidate for s in self.sources.values() if s.candidate.receipt.release_id == identity
        )

    async def suite(self, subject: Any, identity: UUID, version: int) -> Any:
        return next(
            s.suite
            for s in self.sources.values()
            if s.suite.snapshot.suite_id == identity and s.suite.snapshot.version == version
        )

    async def dataset(self, subject: Any, identity: UUID, version: int) -> Any:
        return next(
            s.dataset
            for s in self.sources.values()
            if s.dataset.snapshot.dataset_id == identity and s.dataset.snapshot.version == version
        )

    async def result(self, subject: Any, run_id: UUID, result_id: UUID) -> EvaluationResultView:
        from gridcrew_application import ResourceNotFound

        value = self.views[run_id]
        if value.receipt.document.result_id != result_id:
            raise ResourceNotFound("explicit original-result port")
        self.reads.append(run_id)
        if self.after_result:
            self.after_result()
        return value
