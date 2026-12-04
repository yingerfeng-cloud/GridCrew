"""Read-only evaluation assignments and Task projections, never scoring/publishing proof."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
)
from gridcrew_contracts.evaluation import PositionKey
from gridcrew_contracts.evaluation_runs import (
    EvaluationCaseTaskReference,
    EvaluationRuntimeBindingPin,
)
from gridcrew_contracts.evaluation_suites import DatasetVersionReference, FrozenEvaluationRules
from gridcrew_contracts.execution import ExecutionProjectionView
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment


class EvaluationRunView(FrozenContract):
    run_id: UUID
    scope: AssetScopeContract
    candidate: AssetVersionContract
    suite_id: UUID
    suite_version: Annotated[int, Field(strict=True, ge=1)]
    suite_checksum: Checksum
    dataset: DatasetVersionReference
    rules: FrozenEvaluationRules
    configuration_checksum: Checksum
    position_key: PositionKey
    human_approval: TaskAgentHumanAssignment | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    runtime_bindings: EvaluationRuntimeBindingPin | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    complete_rounds: Literal[3] = 3
    checksum: Checksum
    assigned_task_count: Literal[180] = 180
    assessment: Literal["not_scored"] = "not_scored"
    created_by: UUID
    created_at: AwareDatetime


class EvaluationCaseProgress(FrozenContract):
    assignment: EvaluationCaseTaskReference
    current_input_digest: Checksum
    input_matches_assignment: bool
    task_version: Annotated[int, Field(strict=True, ge=1)]
    dispatch_status: Annotated[str, Field(min_length=1, max_length=32)]
    execution_projection: ExecutionProjectionView | None


class EvaluationCaseProgressPage(FrozenContract):
    run_checksum: Checksum
    observed_at: AwareDatetime
    items: tuple[EvaluationCaseProgress, ...] = Field(max_length=60)
    next_offset: Annotated[int, Field(strict=True, ge=1, le=179)] | None
    source: Literal["task_query_projections"] = "task_query_projections"
    assessment: Literal["not_scored"] = "not_scored"
