"""Temporal child approval Activities backed by durable facts."""

from __future__ import annotations

from gridcrew_application.agent_decisions import AgentDecisionError
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts import (
    ApprovalCommandMessage,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
)
from gridcrew_contracts.model_execution import (
    ModelExecutionProofRejected,
    NativeObservationUnavailable,
)
from gridcrew_contracts.task_agent_approval_round import HumanApprovalInput
from gridcrew_persistence import SqlApprovalActivityStore
from gridcrew_temporal_workflows import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    APPROVAL_DECIDE_ACTIVITY_NAME,
    APPROVAL_TIMEOUT_ACTIVITY_NAME,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError


class ApprovalControlActivities:
    def __init__(self, store: SqlApprovalActivityStore) -> None:
        self._store = store

    @activity.defn(name=APPROVAL_BEGIN_ACTIVITY_NAME)
    async def begin_approval(self, request: HumanApprovalInput) -> HumanApprovalInput:
        workflow_id, run_id = _child_identity()
        activity.heartbeat({"phase": "approval-begin", "approval_id": str(request.approval_id)})
        try:
            return await self._store.begin(request, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error, phase="begin") from None

    @activity.defn(name=APPROVAL_DECIDE_ACTIVITY_NAME)
    async def decide_approval(self, message: ApprovalCommandMessage) -> CommandProcessingResult:
        workflow_id, run_id = _child_identity()
        activity.heartbeat({"phase": "approval-decide", "command_id": str(message.command_id)})
        try:
            return await self._store.decide(message, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error, phase="decide") from None

    @activity.defn(name=APPROVAL_TIMEOUT_ACTIVITY_NAME)
    async def timeout_approval(self, request: HumanApprovalInput) -> ApprovalWorkflowOutcome:
        workflow_id, run_id = _child_identity()
        activity.heartbeat({"phase": "approval-timeout", "approval_id": str(request.approval_id)})
        try:
            return await self._store.timeout(request, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error, phase="timeout") from None


def _child_identity() -> tuple[str, str]:
    info = activity.info()
    if info.workflow_id is None or info.workflow_run_id is None:
        raise ApplicationError(
            "Approval Activity has no child Workflow identity",
            type="GridCrewInvalidTaskFact",
            non_retryable=True,
        )
    return info.workflow_id, info.workflow_run_id


_SAFE_REASONS = frozenset(
    {
        "agent.request_observations_unbound",
        "agent.request_observations_uncovered",
        "agent.context_mismatch",
        "agent.parameters_invalid",
        "agent.parameters_incomplete_or_extra",
        "agent.source_checksum_mismatch",
        "agent.source_scope_mismatch",
        "agent.source_version_unavailable",
        "approval.round.phase",
        "approval.round.native_unavailable",
        "approval.round.parent_frame",
        "approval.round.parent_execution",
        "approval.round.child_execution",
        "approval.round.child_not_pending",
        "approval.round.attempt_not_pending",
        "approval.round.time_unavailable",
        "approval.round.deadline",
        "approval.round.activity_required",
        "approval.round.activity_context",
    }
)
_SAFE_STAGES = {
    ("gridcrew_persistence.approval_activities", "begin"): "approval.begin",
    ("gridcrew_persistence.approval_activities", "decide"): "approval.decide",
    ("gridcrew_persistence.approval_activities", "timeout"): "approval.timeout",
    ("gridcrew_persistence.task_agent_approval_rounds", "read"): "approval.subject",
    ("gridcrew_persistence.task_agent_approval_rounds", "revalidate"): "approval.final_fence",
    ("gridcrew_persistence.task_agent_approval_rounds", "_authorize"): "approval.assignment",
    ("gridcrew_persistence.task_agent_approval_rounds", "_execution"): "approval.parent_run",
    ("gridcrew_persistence.task_agent_approval_rounds", "_sources"): "approval.sources",
    ("gridcrew_persistence.task_agent_approval_rounds", "_check_decision"): "approval.plan_sources",
    ("gridcrew_persistence.task_agent_approval_rounds", "_verify_round"): "approval.native",
    ("gridcrew_persistence.task_agent_approval_documents", "load_approval_document"): (
        "approval.document"
    ),
    ("gridcrew_temporal_workflows.agent_approval_execution", "verify"): "approval.native",
    ("gridcrew_temporal_workflows.agent_approval_execution", "_activity"): "approval.native",
    ("gridcrew_persistence.model_input_evidence", "input_document"): "approval.input_document",
    ("gridcrew_persistence.model_input_evidence", "_load"): "approval.input_bytes",
    ("gridcrew_persistence.model_task_usage", "_total"): "approval.usage",
    ("gridcrew_persistence.evaluation_request_inputs", "required_evaluation_observations"): (
        "approval.source_obligations"
    ),
    ("gridcrew_application.agent_decisions", "_check_sources"): "approval.plan_sources",
    ("gridcrew_application.task_agent_approvals", "prepare_task_agent_approval_subject"): (
        "approval.subject_rebuild"
    ),
    ("gridcrew_persistence.publication_preview_evidence", "read"): "approval.preview",
    ("gridcrew_persistence.publication_preview_evidence", "_facts"): "approval.preview",
    ("gridcrew_persistence.publication_preview_evidence", "_verified"): "approval.preview",
}


def _failure_details(error: Exception, phase: str) -> dict[str, str]:
    # Emit only closed local codes. Exception text, inputs, SQL and frame values
    # never enter History or logs, even for unexpected/Pydantic exceptions.
    phase = phase if phase in {"begin", "decide", "timeout"} else "unknown"
    stage, reason = "approval." + phase, "approval.failure_unknown"
    candidate = (
        error.reason_code
        if isinstance(error, AgentDecisionError)
        else error.args[0]
        if isinstance(error, ModelExecutionProofRejected) and len(error.args) == 1
        else None
    )
    if type(candidate) is str and candidate in _SAFE_REASONS:
        reason = candidate
    trace = error.__traceback__
    for _ in range(64):
        if trace is None:
            break
        module = trace.tb_frame.f_globals.get("__name__")
        if type(module) is str:
            stage = _SAFE_STAGES.get((module, trace.tb_frame.f_code.co_name), stage)
        trace = trace.tb_next
    return {
        "profile": "gridcrew.approval.failure.v1",
        "phase": phase,
        "stage": stage,
        "reason_code": reason,
    }


def _activity_error(error: Exception, *, phase: str = "unknown") -> ApplicationError:
    # Native read availability must not become a permanent business-fact failure.
    # The original Temporal retry/heartbeat/total budgets still bound this path;
    # no authority or durable decision is inferred from an unavailable observation.
    non_retryable = not isinstance(error, NativeObservationUnavailable) and isinstance(
        error, (ValueError, PlatformApplicationError)
    )
    return ApplicationError(
        "Approval Activity failed",
        _failure_details(error, phase),
        type="GridCrewInvalidTaskFact" if non_retryable else "GridCrewApprovalStoreUnavailable",
        non_retryable=non_retryable,
    )
