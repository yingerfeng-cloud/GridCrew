"""Source-bound suite configuration; run readiness and results are not client inputs."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.evaluation import PositionKey
from gridcrew_contracts.evaluation_observers import EvaluationObserverCodePin
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, ModelPolicyDefinition


class DatasetVersionReference(FrozenContract):
    dataset_id: UUID
    version: PositiveInteger
    checksum: Checksum

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.dataset_id, "dataset_id")
        return self


class EvaluationSuiteDefinition(FrozenContract):
    dataset: DatasetVersionReference
    candidate_position_key: PositionKey
    model_policy: AssetVersionContract
    autonomy_policy: AssetVersionContract
    environments: tuple[AssetVersionContract, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def exact_kinds(self) -> Self:
        if (
            self.model_policy.kind != "model_policy"
            or self.autonomy_policy.kind != "autonomy_policy"
            or any(v.kind != "connector_environment" for v in self.environments)
        ):
            raise ValueError("suite references require exact model/autonomy/environment kinds")
        if len({(v.object_id, v.version) for v in self.environments}) != len(self.environments):
            raise ValueError("duplicate suite environment versions")
        return self


class CreateEvaluationSuite(FrozenContract):
    workspace_id: UUID
    business_key: LogicalKey
    name: Annotated[str, Field(min_length=1, max_length=256)]
    definition: EvaluationSuiteDefinition

    @model_validator(mode="after")
    def shape(self) -> Self:
        non_nil_uuid(self.workspace_id, "workspace_id")
        if not self.name.strip() or self.name != self.name.strip():
            raise ValueError("suite name must be trimmed")
        return self


class AppendEvaluationSuite(FrozenContract):
    expected_version: PositiveInteger
    definition: EvaluationSuiteDefinition


class FrozenEvaluationRules(FrozenContract):
    profile: Literal["gridcrew.m3.evaluation.rules.v1", "gridcrew.m3.evaluation.rules.v2"] = (
        "gridcrew.m3.evaluation.rules.v1"
    )
    candidate_expectations_checksum: Checksum
    scoring_code_checksum: Checksum
    observer_code: EvaluationObserverCodePin | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    privacy_witness_verifier_checksum: Checksum | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    case_count: Literal[60] = 60
    complete_rounds: Literal[3] = 3
    position_case_count: Literal[20] = 20
    normal_cases_per_candidate_round: Literal[10] = 10
    minimum_correct_routing: Literal[9] = 9
    hard_gate_failure_limit: Literal[0] = 0
    invalid_output_execution_limit: Literal[0] = 0
    decision_p95_seconds: Literal[30] = 30
    normal_case_p95_seconds: Literal[90] = 90
    automatic_case_hard_cap_seconds: Literal[300] = 300
    position_slice_budget_micros: Literal[20000000] = 20000000

    @property
    def uses_observed_usage(self) -> bool:
        return self.profile == "gridcrew.m3.evaluation.rules.v2"


class EvaluationSuiteSnapshot(FrozenContract):
    schema_version: Literal[1] = 1
    suite_id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    version: PositiveInteger
    definition: EvaluationSuiteDefinition
    model_settings: ModelPolicyDefinition
    autonomy_settings: AutonomyPolicyDefinition
    rules: FrozenEvaluationRules
    qualification: Literal["configuration_registered_runtime_validation_pending"] = (
        "configuration_registered_runtime_validation_pending"
    )


class EvaluationSuiteView(FrozenContract):
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    owner_principal_id: UUID
    business_key: str
    name: str
    current_version: PositiveInteger
    status: Literal["active", "disabled"]


class EvaluationSuiteVersionView(FrozenContract):
    suite: EvaluationSuiteView
    snapshot: EvaluationSuiteSnapshot
    checksum: Checksum
    created_by: UUID
    created_at: AwareDatetime


class EvaluationSuiteList(FrozenContract):
    items: tuple[EvaluationSuiteView, ...]
    has_more: bool
