"""Transport an immutable evaluation command into the existing native kernel."""

from datetime import timedelta

from gridcrew_application.evaluation_workflow import (
    EvaluationWorkflowIntent,
    EvaluationWorkflowStart,
)
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_WORKFLOW,
    EVALUATION_WORKFLOW_QUEUE,
    evaluation_workflow_id,
)
from gridcrew_temporal_workflows.evaluation_execution import (
    TemporalEvaluationWorkflowVerifier,
    evaluation_memo,
)
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode


class TemporalEvaluationWorkflowClient:
    def __init__(self, client: Client) -> None:
        self.client = client
        self.verifier = TemporalEvaluationWorkflowVerifier(client)

    async def start_or_find(self, intent: EvaluationWorkflowIntent) -> EvaluationWorkflowStart:
        reference = intent.reference
        try:
            await self.client.start_workflow(
                EVALUATION_WORKFLOW,
                reference,
                id=evaluation_workflow_id(reference.tenant_id, reference.run_id),
                task_queue=EVALUATION_WORKFLOW_QUEUE,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
                execution_timeout=timedelta(days=7),
                run_timeout=timedelta(days=1),
                task_timeout=timedelta(seconds=10),
                memo=evaluation_memo(reference),
                rpc_timeout=timedelta(seconds=20),
            )
        except WorkflowAlreadyStartedError:
            pass
        except RPCError as error:
            if error.status in {
                RPCStatusCode.DEADLINE_EXCEEDED,
                RPCStatusCode.CANCELLED,
                RPCStatusCode.UNAVAILABLE,
            }:
                raise TimeoutError("Evaluation native start outcome is unknown") from None
            raise
        first = await self.verifier.verify(reference, first_run_id=intent.acknowledged_run_id)
        return EvaluationWorkflowStart(first)
