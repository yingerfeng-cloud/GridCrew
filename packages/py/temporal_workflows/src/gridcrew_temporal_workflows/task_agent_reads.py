"""Bounded native Task DAG scheduling; read eligibility comes from the checked source."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepAdmission,
    TaskAgentStepRequest,
    TaskCapabilityQueue,
    task_step_request_checksum,
)
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from temporalio import workflow
from temporalio.exceptions import ApplicationError

from gridcrew_temporal_workflows.activity_policy import ActivityOptions
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_BUILD,
)

if TYPE_CHECKING:
    from gridcrew_temporal_workflows.task_agent import TaskAgentQueryState

EXECUTE_STEP = "gridcrew.task.agent.execute_step.v1"
CAPABILITY_QUEUE_PATCH = "m3-capability-isolated-tool-queue-v1"


def _invalid(message: str) -> ApplicationError:
    return ApplicationError(message, type="GridCrewInvalidTaskFact", non_retryable=True)


async def execute_steps(
    decision: TaskAgentDecisionRequest,
    plan: TaskAgentPlan,
    approval: TaskAgentApprovalExecution | None,
    deadline: datetime,
    state: TaskAgentQueryState,
    *,
    allow_parallel: bool,
    options: Callable[[datetime], ActivityOptions],
) -> dict[str, TaskAgentReceipt]:
    """Every physical Activity keeps its own exact admission, timeout and cancellation."""
    if decision.read_execution_profile is None or (
        plan.read_execution_profile is not None
        and plan.read_execution_profile != decision.read_execution_profile
    ):
        raise _invalid("Task read execution projection differs from its native protocol")
    limit = (
        4
        if (
            allow_parallel
            and approval is None
            and plan.read_execution_profile
            and plan.disposition == "execute"
            and not plan.requires_approval
            and not plan.preview_requirements
        )
        else 1
    )
    remaining = {step.step_key: step for step in plan.steps}
    receipts: dict[str, TaskAgentReceipt] = {}
    queue: TaskCapabilityQueue = (
        TASK_TOOL_TASK_QUEUE
        if workflow.patched(CAPABILITY_QUEUE_PATCH)
        else TASK_CONTROL_TASK_QUEUE
    )
    while remaining:
        ready = sorted(k for k, s in remaining.items() if set(s.depends_on) <= receipts.keys())
        if not ready or state.step_admissions:
            raise _invalid("Task plan has no clean executable dependency boundary")
        selected = [remaining[k] for k in ready[:limit]]
        handles: list[workflow.ActivityHandle[TaskAgentReceipt]] = []
        try:
            for step in selected:
                if plan.preview_requirements and any(
                    r.step_key == step.step_key for r in plan.preview_requirements
                ):
                    state.publication_effect_possible = True
                request = TaskAgentStepRequest(
                    decision=decision,
                    step=step,
                    dependencies=tuple(receipts[k] for k in sorted(step.depends_on)),
                    approval=approval,
                )
                activity_id = (
                    f"m3-capability-{decision.inputs.context.input_revision}-{step.step_key}"
                )
                state.step_admissions[activity_id] = TaskAgentStepAdmission(
                    request_checksum=task_step_request_checksum(request),
                    activity_id=activity_id,
                    workflow_build_id=TASK_WORKFLOW_BUILD,
                    run_generation=decision.inputs.context.run_generation,
                    deadline=deadline,
                    cancel_requested=False,
                    task_queue=queue,
                )
                handles.append(
                    workflow.start_activity(
                        EXECUTE_STEP,
                        request,
                        result_type=TaskAgentReceipt,
                        activity_id=activity_id,
                        task_queue=queue,
                        **options(deadline),
                        cancellation_type=(
                            workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED
                        ),
                    )
                )
            results = await asyncio.gather(*handles)
        except BaseException:
            # A failed/cancelled branch cannot leave a sibling running into delivery.
            for handle in handles:
                if not handle.done():
                    handle.cancel()
            await asyncio.gather(*handles, return_exceptions=True)
            raise
        finally:
            state.step_admissions.clear()
        for step, result in zip(selected, results, strict=True):
            receipt = TaskAgentReceipt.model_validate(result.model_dump())
            if (receipt.step_key, receipt.capability, receipt.tool_operations) != (
                step.step_key,
                step.capability,
                step.tool_operations,
            ):
                raise _invalid("Capability receipt differs from its exact planned step")
            receipts[step.step_key] = receipt
            del remaining[step.step_key]
    # Keep the original serial topological receipt order, independently of completion order.
    ordered: dict[str, TaskAgentReceipt] = {}
    pending = {step.step_key: step for step in plan.steps}
    while pending:
        ready = sorted(k for k, s in pending.items() if set(s.depends_on) <= ordered.keys())
        if not ready:
            raise _invalid("Task receipt plan has no executable dependency order")
        key = ready[0]
        ordered[key] = receipts[key]
        del pending[key]
    return ordered
