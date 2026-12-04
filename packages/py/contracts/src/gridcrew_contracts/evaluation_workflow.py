"""Small immutable references for native evaluation orchestration; never scores or text."""

from typing import Literal, Self
from uuid import UUID, uuid5

from pydantic import model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.evaluation_runs import EVALUATION_RUN_NAMESPACE

EVALUATION_WORKFLOW = "GridCrewEvaluationWorkflow"
EVALUATION_QUEUE = "gridcrew.execution.evaluation.v1"
EVALUATION_WORKFLOW_QUEUE = "gridcrew.execution.workflow.v1"
EVALUATION_OBSERVE = "gridcrew.evaluation.observe.v1"
EVALUATION_CLOSE = "gridcrew.evaluation.close_sources.v1"
EVALUATION_SAVE = "gridcrew.evaluation.save_result.v1"
EVALUATION_DISPATCH_KIND = "evaluation"
# Keep earlier scheduling events replayable. Both versions use the same total
# schedule-to-close budget, including time spent waiting and retrying.
LEGACY_SCORE_ATTEMPT_SECONDS = 5400
SCORE_ATTEMPT_SECONDS = 10800
SCORE_SCHEDULE_SECONDS = 16400
SCORE_WRITE_RESERVE_SECONDS = 600


def evaluation_command_id(run_id: UUID) -> UUID:
    return uuid5(EVALUATION_RUN_NAMESPACE, f"{run_id}:evaluation-workflow-command:v1")


def evaluation_dispatch_id(run_id: UUID) -> UUID:
    return uuid5(EVALUATION_RUN_NAMESPACE, f"{run_id}:evaluation-workflow-dispatch:v1")


def evaluation_workflow_id(tenant_id: UUID, run_id: UUID) -> str:
    return f"gridcrew.evaluation.{tenant_id}.{run_id}"


class EvaluationWorkflowReference(FrozenContract):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    run_id: UUID
    run_checksum: Checksum
    command_id: UUID

    @model_validator(mode="after")
    def original_command(self) -> Self:
        for name in ("tenant_id", "run_id", "command_id"):
            non_nil_uuid(getattr(self, name), name)
        if self.command_id != evaluation_command_id(self.run_id):
            raise ValueError("evaluation workflow requires its original stable command")
        return self


class EvaluationWorkflowProgress(FrozenContract):
    reference: EvaluationWorkflowReference
    all_parents_closed: bool


class EvaluationWorkflowClosing(FrozenContract):
    reference: EvaluationWorkflowReference
    journal_collection_id: UUID

    @model_validator(mode="after")
    def concrete_collection(self) -> Self:
        non_nil_uuid(self.journal_collection_id, "journal_collection_id")
        return self


class EvaluationWorkflowResult(FrozenContract):
    reference: EvaluationWorkflowReference
    journal_collection_id: UUID
    result_id: UUID
    result_checksum: Checksum
    evidence_id: UUID
    publication_qualification: Literal["not_issued"] = "not_issued"

    @model_validator(mode="after")
    def concrete_result(self) -> Self:
        for name in ("journal_collection_id", "result_id", "evidence_id"):
            non_nil_uuid(getattr(self, name), name)
        return self
