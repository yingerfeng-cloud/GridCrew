"""Deterministic M3 branch of the existing Task kernel. All I/O is in Activities."""

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.execution import InspectTaskArtifactResult
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent import (
    READ_EXECUTION_PROFILE,
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepAdmission,
    TaskAgentStepRequest,
    TaskCapabilityQueue,
    task_delivery_request_checksum,
    task_plan_request_checksum,
    task_step_request_checksum,
)
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from gridcrew_temporal_workflows.activity_policy import (
    ActivityCategory,
    ActivityOptions,
    activity_options,
)
from gridcrew_temporal_workflows.constants import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
)
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent_reads import (
    CAPABILITY_QUEUE_PATCH as CAPABILITY_QUEUE_PATCH,
)
from gridcrew_temporal_workflows.task_agent_reads import (
    EXECUTE_STEP as EXECUTE_STEP,
)
from gridcrew_temporal_workflows.task_agent_reads import (
    execute_steps,
)

LOAD_PLAN = "gridcrew.task.agent.load_plan.v1"
DELIVER = "gridcrew.task.agent.deliver.v1"
RECORD_RESULT = "gridcrew.task.agent.record_result.v1"
COMPENSATE = "gridcrew.task.agent.compensate.v1"
COMPENSATION_PENDING = "gridcrew.task.agent.compensation_pending.v1"
PLAN_ADMISSION_QUERY = "task_agent_plan_admission_v1"
STEP_ADMISSION_QUERY = "task_agent_step_admission_v1"
STEP_ADMISSION_QUERY_V2 = "task_agent_step_admission_v2"
PARALLEL_READ_PATCH = "m3-task-agent-parallel-read-capabilities-v1"
DELIVERY_ADMISSION_QUERY = "task_agent_delivery_admission_v1"
DELIVERY_QUEUE_PATCH = "m3-task-delivery-artifact-queue-proof-v1"
OPEN_INPUT = "gridcrew.task.agent.open_input.v1"
INPUT_OPEN_ADMISSION_QUERY = "task_agent_input_open_admission_v1"
INPUT_WAIT_PATCH = "m3-task-agent-human-input-v1"
HANDOFF_WAIT_PATCH = "m3-task-agent-human-handoff-replan-v1"
RESUME_INPUT = "gridcrew.task.agent.resume_input.v1"
RESUME_ADMISSION_QUERY = "task_agent_resume_admission_v1"
CHECKPOINT = "gridcrew.task.agent.checkpoint.v1"
RESTORE = "gridcrew.task.agent.restore.v1"
CHECKPOINT_ADMISSION_QUERY = "task_agent_checkpoint_admission_v1"
RESTORE_ADMISSION_QUERY = "task_agent_restore_admission_v1"
CONTINUE_PATCH = "m3-task-agent-continue-as-new-v1"
PREPARE_APPROVAL = "gridcrew.task.agent.prepare_approval.v1"
APPROVAL_OPEN_ADMISSION_QUERY = "task_agent_approval_prepare_admission_v1"
APPROVAL_WAIT_PATCH = "m3-task-agent-human-approval-v1"
APPROVAL_EXECUTION_QUERY = "task_agent_approval_execution_v1"
REVIEW_INPUT = "gridcrew.task.agent.review_input.v1"
REVIEW_ADMISSION_QUERY = "task_agent_review_admission_v1"
REVIEW_PATCH = "m3-task-agent-human-review-replan-v1"
ESCALATE_APPROVAL = "gridcrew.task.agent.escalate_approval.v1"
ESCALATION_ADMISSION_QUERY = "task_agent_escalation_admission_v1"
ESCALATION_PATCH = "m3-task-agent-fixed-approval-escalation-v1"
PUBLICATION_PREVIEW = "gridcrew.task.agent.publication_preview.v1"
PUBLICATION_PREVIEW_ADMISSION_QUERY = "task_publication_preview_admission_v1"
PUBLICATION_PREVIEW_PATCH = "m3-task-agent-publication-preview-v1"


@dataclass
class TaskAgentQueryState:
    publication_effect_possible: bool = False
    inputs: ModelCallInputs | None = None
    activity_id: str | None = None
    plan_request_checksum: str | None = None
    plan_activity_id: str | None = None
    plan_deadline: datetime | None = None
    plan_generation: int | None = None
    step_request_checksum: str | None = None
    step_activity_id: str | None = None
    step_deadline: datetime | None = None
    step_generation: int | None = None
    step_task_queue: TaskCapabilityQueue = TASK_CONTROL_TASK_QUEUE
    step_admissions: dict[str, TaskAgentStepAdmission] = field(default_factory=dict)
    delivery_request_checksum: str | None = None
    delivery_activity_id: str | None = None
    delivery_deadline: datetime | None = None
    delivery_generation: int | None = None
    input_open_checksum: str | None = None
    input_open_activity_id: str | None = None
    input_open_deadline: datetime | None = None
    input_open_generation: int | None = None
    resume_checksum: str | None = None
    resume_activity_id: str | None = None
    resume_deadline: datetime | None = None
    resume_generation: int | None = None
    checkpoint_checksum: str | None = None
    checkpoint_activity_id: str | None = None
    checkpoint_deadline: datetime | None = None
    checkpoint_generation: int | None = None
    restore_checksum: str | None = None
    restore_activity_id: str | None = None
    restore_deadline: datetime | None = None
    restore_generation: int | None = None
    approval_open_checksum: str | None = None
    approval_open_activity_id: str | None = None
    approval_open_deadline: datetime | None = None
    approval_open_generation: int | None = None
    approval_round: TaskAgentApprovalWorkflowInput | None = None
    approval_execution: TaskAgentApprovalExecution | None = None
    review_checksum: str | None = None
    review_activity_id: str | None = None
    review_deadline: datetime | None = None
    review_generation: int | None = None
    escalation_checksum: str | None = None
    escalation_activity_id: str | None = None
    escalation_deadline: datetime | None = None
    escalation_generation: int | None = None
    publication_preview_checksum: str | None = None
    publication_preview_activity_id: str | None = None
    publication_preview_deadline: datetime | None = None
    publication_preview_generation: int | None = None


def _reject(message: str, kind: str = "GridCrewInvalidTaskFact") -> ApplicationError:
    return ApplicationError(message, type=kind, non_retryable=True)


def _options(deadline: datetime, category: ActivityCategory) -> ActivityOptions:
    remaining = deadline - workflow.now()
    if remaining <= timedelta(0):
        raise _reject("Task automatic execution deadline expired", "GridCrewAgentLimit")
    options = activity_options(category, hardened=True, legacy_heartbeat=True)
    options["schedule_to_close_timeout"] = min(options["schedule_to_close_timeout"], remaining)
    options["start_to_close_timeout"] = min(options["start_to_close_timeout"], remaining)
    return options


def _step_options(deadline: datetime) -> ActivityOptions:
    options = _options(deadline, "artifact")
    if workflow.patched("m3-task-agent-readonly-budgets-v1"):
        # Frozen M3 read-only capability limits. Preserve earlier M3 software History
        # commands on Replay; these limits do not change M2 artifact Activity policy.
        options["schedule_to_close_timeout"] = min(
            options["schedule_to_close_timeout"], timedelta(seconds=180)
        )
        options["retry_policy"] = RetryPolicy(
            initial_interval=timedelta(seconds=1),
            backoff_coefficient=2,
            maximum_interval=timedelta(seconds=10),
            maximum_attempts=3,
            non_retryable_error_types=options["retry_policy"].non_retryable_error_types,
        )
    return options


async def run_task_agent(
    bootstrap: TaskAgentBootstrap,
    *,
    tenant_id: UUID,
    task_id: UUID,
    state: TaskAgentQueryState,
    phase: Callable[[str], None],
    input_wait: Callable[
        [TaskAgentBootstrap, TaskAgentDecisionRequest, TaskAgentPlan], Awaitable[TaskAgentBootstrap]
    ]
    | None = None,
    approval_wait: Callable[
        [TaskAgentBootstrap, TaskAgentDecisionRequest, TaskAgentPlan],
        Awaitable[TaskAgentApprovalExecution | TaskAgentBootstrap],
    ]
    | None = None,
) -> InspectTaskArtifactResult:
    try:
        while True:
            bootstrap = TaskAgentBootstrap.model_validate(bootstrap.model_dump())
            inputs = bootstrap.inputs
            deadline = inputs.deadline
            if deadline <= workflow.now() or deadline > workflow.now() + timedelta(
                seconds=bootstrap.max_automatic_seconds
            ):
                raise _reject("Task model deadline is outside its automatic execution budget")
            phase("model_step")
            state.inputs = inputs
            state.activity_id = (
                f"m3-cognition-{inputs.context.input_revision}-{inputs.context.logical_step}"
            )
            try:
                cognition = await workflow.execute_activity(
                    COGNITIVE_ACTIVITY_NAME,
                    inputs,
                    result_type=CognitiveStepResult,
                    activity_id=state.activity_id,
                    task_queue=COGNITIVE_TASK_QUEUE,
                    start_to_close_timeout=min(timedelta(seconds=90), deadline - workflow.now()),
                    schedule_to_close_timeout=min(
                        timedelta(seconds=180), deadline - workflow.now()
                    ),
                    heartbeat_timeout=timedelta(seconds=10),
                    retry_policy=RetryPolicy(maximum_attempts=2),
                    cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                )
            finally:
                state.inputs, state.activity_id = None, None
            cognition = CognitiveStepResult.model_validate(cognition.model_dump())
            if cognition.invocation.state != "candidate" or cognition.decision is None:
                raise _reject(
                    "Model call has no dispatchable decision", "GridCrewAgentOutcomeUnresolved"
                )
            if cognition.decision.result != "checked_candidate":
                raise _reject(
                    "Model decision failed its server validation", "GridCrewAgentDecisionRejected"
                )
            decision = TaskAgentDecisionRequest(
                tenant_id=tenant_id,
                task_id=task_id,
                inputs=inputs,
                cognition=cognition,
                read_execution_profile=READ_EXECUTION_PROFILE
                if workflow.patched(PARALLEL_READ_PATCH)
                else None,
            )
            phase("loading_agent_plan")
            state.plan_request_checksum = task_plan_request_checksum(decision)
            state.plan_activity_id = (
                f"m3-plan-{inputs.context.input_revision}-{inputs.context.logical_step}"
            )
            state.plan_deadline, state.plan_generation = deadline, inputs.context.run_generation
            try:
                plan = await workflow.execute_activity(
                    LOAD_PLAN,
                    decision,
                    result_type=TaskAgentPlan,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activity_id=state.plan_activity_id,
                    **_options(deadline, "verification"),
                    cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                )
            finally:
                state.plan_request_checksum, state.plan_activity_id = None, None
                state.plan_deadline, state.plan_generation = None, None
            plan = TaskAgentPlan.model_validate(plan.model_dump())
            if plan.decision != cognition.decision:
                raise _reject("Task plan belongs to another decision")
            if (
                plan.disposition == "request_input"
                and input_wait is not None
                and workflow.patched(INPUT_WAIT_PATCH)
            ):
                bootstrap = await input_wait(bootstrap, decision, plan)
                continue
            if (
                plan.disposition == "handoff"
                and input_wait is not None
                and workflow.patched(HANDOFF_WAIT_PATCH)
            ):
                bootstrap = await input_wait(bootstrap, decision, plan)
                continue
            approval = None
            if (
                plan.disposition in {"execute", "request_approval"}
                and (
                    plan.disposition == "request_approval"
                    or plan.requires_approval
                    or bootstrap.require_approval
                )
                and approval_wait is not None
                and workflow.patched(APPROVAL_WAIT_PATCH)
            ):
                continuation = await approval_wait(bootstrap, decision, plan)
                if isinstance(continuation, TaskAgentBootstrap):
                    bootstrap = continuation
                    continue
                approval = continuation
                if (
                    approval.plan_checksum
                    != hashlib.sha256(assembly_bytes(plan.model_dump(mode="json"))).hexdigest()
                ):
                    raise _reject("Approved execution differs from its original plan")
                deadline = approval.deadline
            elif (
                plan.disposition != "execute"
                or plan.requires_approval
                or bootstrap.require_approval
            ):
                raise _reject(
                    "Task requires controlled input, approval or handoff",
                    "GridCrewAgentInterventionRequired",
                )
            break
        if (
            len(plan.steps) > bootstrap.max_steps
            or sum(s.tool_operations for s in plan.steps) > bootstrap.max_tool_operations
            or any(s.capability not in bootstrap.capabilities for s in plan.steps)
        ):
            raise _reject(
                "Task plan exceeds its pinned capabilities or execution budget",
                "GridCrewAgentLimit",
            )
        receipts: dict[str, TaskAgentReceipt]
        if decision.read_execution_profile is not None:
            phase("executing_agent_capability")
            receipts = await execute_steps(
                decision,
                plan,
                approval,
                deadline,
                state,
                allow_parallel=approval is None and not bootstrap.require_approval,
                options=_step_options,
            )
        else:
            remaining = {s.step_key: s for s in plan.steps}
            receipts = {}
            while remaining:
                ready = sorted(
                    k for k, s in remaining.items() if set(s.depends_on) <= receipts.keys()
                )
                if not ready:
                    raise _reject("Task plan has no executable dependency order")
                step = remaining.pop(ready[0])
                if plan.preview_requirements and any(
                    r.step_key == step.step_key for r in plan.preview_requirements
                ):
                    state.publication_effect_possible = True
                phase("executing_agent_capability")
                step_request = TaskAgentStepRequest(
                    decision=decision,
                    step=step,
                    dependencies=tuple(receipts[k] for k in sorted(step.depends_on)),
                    approval=approval,
                )
                state.step_request_checksum = task_step_request_checksum(step_request)
                state.step_activity_id = (
                    f"m3-capability-{inputs.context.input_revision}-{step.step_key}"
                )
                state.step_deadline, state.step_generation = deadline, inputs.context.run_generation
                state.step_task_queue = (
                    TASK_TOOL_TASK_QUEUE
                    if workflow.patched(CAPABILITY_QUEUE_PATCH)
                    else TASK_CONTROL_TASK_QUEUE
                )
                try:
                    receipt = await workflow.execute_activity(
                        EXECUTE_STEP,
                        step_request,
                        result_type=TaskAgentReceipt,
                        task_queue=state.step_task_queue,
                        activity_id=state.step_activity_id,
                        **_step_options(deadline),
                        cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                    )
                finally:
                    state.step_request_checksum, state.step_activity_id = None, None
                    state.step_deadline, state.step_generation = None, None
                receipt = TaskAgentReceipt.model_validate(receipt.model_dump())
                if (receipt.step_key, receipt.capability, receipt.tool_operations) != (
                    step.step_key,
                    step.capability,
                    step.tool_operations,
                ):
                    raise _reject("Capability receipt differs from its exact planned step")
                receipts[step.step_key] = receipt
        phase("delivering_agent_result")
        delivery = TaskAgentDeliveryRequest(
            decision=decision,
            plan=plan,
            receipts=tuple(receipts.values()),
            approval=approval,
        )
        if workflow.patched(DELIVERY_QUEUE_PATCH):
            state.delivery_request_checksum = task_delivery_request_checksum(delivery)
            state.delivery_activity_id = (
                f"m3-delivery-{inputs.context.input_revision}-{inputs.context.logical_step}"
            )
            state.delivery_deadline, state.delivery_generation = (
                deadline,
                inputs.context.run_generation,
            )
            try:
                result = await workflow.execute_activity(
                    DELIVER,
                    delivery,
                    result_type=InspectTaskArtifactResult,
                    task_queue=TASK_ARTIFACT_TASK_QUEUE,
                    activity_id=state.delivery_activity_id,
                    **_options(deadline, "artifact"),
                    cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                )
            finally:
                state.delivery_request_checksum, state.delivery_activity_id = None, None
                state.delivery_deadline, state.delivery_generation = None, None
        else:
            result = await workflow.execute_activity(
                DELIVER,
                delivery,
                result_type=InspectTaskArtifactResult,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                **_options(deadline, "artifact"),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
        result = InspectTaskArtifactResult.model_validate(result.model_dump())
        if result.task_id != task_id or result.source_checksum not in {
            r.checksum for r in inputs.input_references
        }:
            raise _reject("Task deliverable differs from the original Task inputs")
        _options(deadline, "projection")
        return result
    except ValueError:
        raise _reject("Task cognition or capability facts are invalid") from None
