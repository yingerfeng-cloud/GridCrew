"""Load concrete execution/run facts and require an independent native Temporal proof."""

from datetime import UTC, datetime

from gridcrew_application import InvalidMutation
from gridcrew_application.model_execution import (
    NativeModelExecutionVerifier,
    NativeModelInputExecutionVerifier,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import Task, WorkflowExecutionChain, WorkflowExecutionRun


class SqlTaskExecutionProof:
    def __init__(self, native: NativeModelExecutionVerifier) -> None:
        self._native = native

    async def verify_current_execution(
        self,
        session: AsyncSession,
        task: Task,
        request: ModelCallRequest,
        stage: str,
    ) -> None:
        if stage not in {"register", "claim", "send", "retry", "reuse"}:
            raise InvalidMutation("Unknown funded model execution stage")
        binding = await _binding(session, task, request, stage)
        try:
            await self._native.verify(binding, request)
        except ModelExecutionProofRejected:
            raise InvalidMutation(
                "Native model Activity is not current or cannot be verified"
            ) from None


class SqlTaskInputExecutionProof:
    def __init__(self, native: NativeModelInputExecutionVerifier) -> None:
        self._native = native

    async def verify_current_inputs(
        self, session: AsyncSession, task: Task, inputs: ModelCallInputs
    ) -> ModelExecutionBinding:
        binding = await _binding(session, task, inputs, "prepare")
        try:
            await self._native.verify_inputs(binding, inputs)
        except ModelExecutionProofRejected:
            raise InvalidMutation(
                "Native model Activity is not current or cannot be verified"
            ) from None
        return binding


async def _binding(
    session: AsyncSession,
    task: Task,
    request: ModelCallInputs | ModelCallRequest,
    stage: str,
) -> ModelExecutionBinding:
    context = request.context
    if (
        stage not in {"prepare", "register", "claim", "send", "retry", "reuse"}
        or datetime.now(UTC) >= request.deadline
        or context.owner_type != "task"
        or (
            task.tenant_id,
            task.id,
            task.organization_id,
            task.workspace_id,
            task.employee_release_id,
        )
        != (
            context.scope.tenant_id,
            context.owner_id,
            context.scope.organization_id,
            context.scope.workspace_id,
            context.release.object_id,
        )
    ):
        raise InvalidMutation("Model execution requires its current concrete Task and deadline")
    chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
    if chain is None or chain.current_generation != context.run_generation:
        raise InvalidMutation(
            "Model execution chain is unavailable or belongs to another generation"
        )
    run = await session.get(WorkflowExecutionRun, (task.tenant_id, task.id, context.run_generation))
    if (
        run is None
        or run.run_id != chain.current_run_id
        or run.worker_build_id != chain.worker_build_id
        or run.closed_at is not None
        or run.close_status is not None
    ):
        raise InvalidMutation("Model execution requires the exact unclosed registered run")
    try:
        return ModelExecutionBinding(
            namespace=chain.namespace,
            workflow_id=chain.workflow_id,
            run_id=run.run_id,
            run_generation=chain.current_generation,
            workflow_type=chain.workflow_type,
            workflow_task_queue=chain.task_queue,
            workflow_build_id=run.worker_build_id,
        )
    except ValidationError:
        raise InvalidMutation(
            "Native model Activity is not current or cannot be verified"
        ) from None
