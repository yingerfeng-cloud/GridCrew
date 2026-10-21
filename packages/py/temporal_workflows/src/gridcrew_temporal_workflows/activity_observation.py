"""Actual Activity attempts only; no Workflow code or execution decisions."""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Protocol
from uuid import UUID

from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.employee_publications import PUBLICATION_COMMIT
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_CLOSE,
    EVALUATION_OBSERVE,
    EVALUATION_SAVE,
)
from gridcrew_contracts.gateways import GatewayExecutionContext
from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from gridcrew_temporal_workflows import constants as names
from gridcrew_temporal_workflows import task_agent as agent
from gridcrew_temporal_workflows.model_execution import COGNITIVE_ACTIVITY_NAME

OPERATIONS = {
    COGNITIVE_ACTIVITY_NAME: "agent.cognition",
    EVALUATION_OBSERVE: "evaluation.observe",
    EVALUATION_CLOSE: "evaluation.close",
    EVALUATION_SAVE: "evaluation.save",
    PUBLICATION_COMMIT: "employee.publish",
    agent.LOAD_PLAN: "task.agent_plan",
    agent.EXECUTE_STEP: "task.capability",
    agent.DELIVER: "task.agent_deliver",
    agent.RECORD_RESULT: "task.agent_record",
    agent.COMPENSATE: "task.agent_compensate",
    agent.COMPENSATION_PENDING: "task.agent_compensation_pending",
    agent.OPEN_INPUT: "task.agent_input_open",
    agent.RESUME_INPUT: "task.agent_input_resume",
    agent.CHECKPOINT: "task.agent_checkpoint",
    agent.RESTORE: "task.agent_restore",
    agent.PREPARE_APPROVAL: "task.agent_approval_prepare",
    agent.REVIEW_INPUT: "task.agent_review",
    agent.ESCALATE_APPROVAL: "task.agent_approval_escalate",
    agent.PUBLICATION_PREVIEW: "task.agent_publication_preview",
    names.TOOL_ACTIVITY_NAME: "smoke.database",
    names.ARTIFACT_ACTIVITY_NAME: "smoke.object_store",
    names.TASK_PREPARE_ACTIVITY_NAME: "task.prepare",
    names.TASK_INSPECT_ARTIFACT_ACTIVITY_NAME: "artifact.inspect",
    names.TASK_STAGE_ARTIFACT_ACTIVITY_NAME: "artifact.stage",
    names.TASK_COMMIT_APPROVED_ACTIVITY_NAME: "artifact.commit",
    names.APPROVAL_BEGIN_ACTIVITY_NAME: "approval.begin",
    names.APPROVAL_DECIDE_ACTIVITY_NAME: "approval.decide",
    names.APPROVAL_TIMEOUT_ACTIVITY_NAME: "approval.timeout",
    names.TASK_OPEN_INPUT_ACTIVITY_NAME: "input.open",
    names.TASK_ACCEPT_INPUT_ACTIVITY_NAME: "input.accept",
    names.TASK_TIMEOUT_INPUT_ACTIVITY_NAME: "input.timeout",
    names.TASK_RECORD_RESULT_ACTIVITY_NAME: "task.record",
    names.TASK_COMPENSATE_ACTIVITY_NAME: "task.compensate",
    names.TASK_COMPENSATION_PENDING_ACTIVITY_NAME: "task.compensation_pending",
    names.TASK_CANCEL_ACTIVITY_NAME: "task.cancel",
    names.TASK_RECOVERY_ACCEPT_ACTIVITY_NAME: "task.recovery_accept",
    names.TASK_RECOVERY_COMPLETE_ACTIVITY_NAME: "task.recovery_complete",
    names.TASK_REGISTER_RUN_ACTIVITY_NAME: "task.register_run",
    names.SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME: "schedule.start",
    names.SCHEDULE_CHECK_TASK_ACTIVITY_NAME: "schedule.check",
}
_UUID_FIELDS = (
    "tenant_id",
    "task_id",
    "command_id",
    "approval_id",
    "schedule_id",
    "operation_id",
    "original_operation_id",
    "compensation_operation_id",
    "source_artifact_id",
    "output_artifact_id",
    "evidence_id",
    "execution_id",
    "call_id",
    "receipt_id",
    "run_id",
    "result_id",
    "journal_collection_id",
    "release_id",
    "publication_id",
)
_NESTED_FIELDS = (
    "request",
    "message",
    "result",
    "stage",
    "approval",
    "decision",
    "context",
    "scope",
    "inputs",
    "reference",
    "invocation",
    "cognition",
)


def uuid_references(*values: object, depth: int = 0) -> dict[str, str]:
    """Only typed UUID references, never model_dump, body text or dictionary values."""
    result: dict[str, str] = {}
    for value in values:
        if not isinstance(value, ContractModel):
            continue
        for field in _UUID_FIELDS:
            reference = getattr(value, field, None)
            if isinstance(reference, UUID):
                result[f"gridcrew.{field}"] = str(reference)
        if isinstance(value, GatewayExecutionContext) and value.owner_type == "task":
            result["gridcrew.task_id"] = str(value.owner_id)
        if depth < 4:
            nested = (getattr(value, field, None) for field in _NESTED_FIELDS)
            result.update(uuid_references(*nested, depth=depth + 1))
    return result


class ActivityObservation(Protocol):
    def references(self, references: dict[str, str]) -> None: ...


class ActivityTelemetry(Protocol):
    def observe(
        self, operation: str, references: dict[str, str], attempt: int
    ) -> AbstractContextManager[ActivityObservation]: ...


class ActivityObservationInterceptor(Interceptor):
    def __init__(self, telemetry: ActivityTelemetry) -> None:
        self._telemetry = telemetry

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _ActivityObservationInbound(next, self._telemetry)


class _ActivityObservationInbound(ActivityInboundInterceptor):
    def __init__(self, next: ActivityInboundInterceptor, telemetry: ActivityTelemetry) -> None:
        super().__init__(next)
        self._telemetry = telemetry

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        info = activity.info()
        operation = OPERATIONS.get(info.activity_type)
        if operation is None:
            return await super().execute_activity(input)
        native = {
            "temporalNamespace": info.workflow_namespace,
            "temporalWorkflowID": info.workflow_id,
            "temporalRunID": info.workflow_run_id,
            "temporalActivityID": info.activity_id,
        }
        references = {name: value for name, value in native.items() if value is not None}
        references.update(uuid_references(*input.args))
        with self._telemetry.observe(operation, references, info.attempt) as observation:
            result = await super().execute_activity(input)
            observation.references(uuid_references(result))
            return result
