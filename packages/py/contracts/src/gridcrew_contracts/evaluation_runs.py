"""Immutable evaluation configuration and per-case Task references, never a run verdict."""

from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.evaluation import CaseId, PositionKey
from gridcrew_contracts.evaluation_suites import DatasetVersionReference, FrozenEvaluationRules

EVALUATION_RUN_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/evaluation-run/v1")


class StartEvaluationRun(FrozenContract):
    release_id: UUID
    candidate_checksum: Checksum
    suite_id: UUID
    suite_version: Annotated[int, Field(strict=True, ge=1)]
    suite_checksum: Checksum

    @model_validator(mode="after")
    def identities(self) -> Self:
        non_nil_uuid(self.release_id, "release_id")
        non_nil_uuid(self.suite_id, "suite_id")
        return self


class EvaluationCaseInputs(FrozenContract):
    case_id: CaseId
    goal_input: PayloadReference
    sources: tuple[PayloadReference, ...] = Field(default=(), max_length=31)

    @model_validator(mode="after")
    def unique_sources(self) -> Self:
        refs = (self.goal_input, *self.sources)
        if len({(r.artifact_id, r.artifact_version) for r in refs}) != len(refs):
            raise ValueError("evaluation case requires unique input Artifact versions")
        return self


class RegisterEvaluationCaseInputs(FrozenContract):
    """Explicit registration of the fixed corpus, without caller-provided inputs/answers."""


class EvaluationCaseInputRegistration(FrozenContract):
    dataset_id: UUID
    dataset_version: Annotated[int, Field(strict=True, ge=1)]
    cases: tuple[EvaluationCaseInputs, ...] = Field(min_length=60, max_length=60)

    @model_validator(mode="after")
    def complete_registration(self) -> Self:
        non_nil_uuid(self.dataset_id, "dataset_id")
        if len({c.case_id for c in self.cases}) != 60 or any(c.sources for c in self.cases):
            raise ValueError("registration requires all 60 unique goal inputs only")
        return self


class EvaluationRunSnapshot(FrozenContract):
    schema_version: Literal[1] = 1
    execution_model: Literal["temporal_task_per_case.v1"] = "temporal_task_per_case.v1"
    run_id: UUID
    scope: AssetScopeContract
    employee_id: UUID
    candidate: AssetVersionContract
    dependency_checksum: Checksum
    suite_id: UUID
    suite_version: Annotated[int, Field(strict=True, ge=1)]
    suite_checksum: Checksum
    dataset: DatasetVersionReference
    rules: FrozenEvaluationRules
    configuration_checksum: Checksum
    position_key: PositionKey
    evaluation_context_id: UUID
    execution_principal_id: UUID
    complete_rounds: Literal[3] = 3
    cases: tuple[EvaluationCaseInputs, ...] = Field(min_length=60, max_length=60)

    @model_validator(mode="after")
    def fixed_configuration(self) -> Self:
        for name in (
            "run_id",
            "employee_id",
            "suite_id",
            "evaluation_context_id",
            "execution_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if (
            self.scope.organization_id is None
            or self.scope.workspace_id is None
            or self.candidate.kind != "employee_release"
            or self.candidate.scope.tenant_id != self.scope.tenant_id
            or self.candidate.scope.organization_id not in {None, self.scope.organization_id}
            or self.candidate.scope.workspace_id not in {None, self.scope.workspace_id}
            or len({v.case_id for v in self.cases}) != 60
        ):
            raise ValueError(
                "evaluation run requires one fixed scoped candidate and all unique cases"
            )
        return self


class EvaluationCaseTaskReference(FrozenContract):
    round: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    input_digest: Checksum

    @model_validator(mode="after")
    def concrete_task(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        return self


class EvaluationRunReceipt(FrozenContract):
    run_id: UUID
    checksum: Checksum
    created_by: UUID
    created_at: AwareDatetime
    # Creation/dispatch intent is not execution, successful evaluation or publication.
    tasks: tuple[EvaluationCaseTaskReference, ...] = Field(min_length=180, max_length=180)

    @model_validator(mode="after")
    def complete_assignment(self) -> Self:
        non_nil_uuid(self.run_id, "run_id")
        non_nil_uuid(self.created_by, "created_by")
        if (
            len({t.task_id for t in self.tasks}) != 180
            or len({(t.round, t.case_id) for t in self.tasks}) != 180
        ):
            raise ValueError("evaluation receipt requires 180 distinct actual Task assignments")
        cases = [{t.case_id for t in self.tasks if t.round == r} for r in (1, 2, 3)]
        if len(cases[0]) != 60 or not cases[0] == cases[1] == cases[2]:
            raise ValueError("each of three evaluation rounds must include the same 60 cases")
        return self
