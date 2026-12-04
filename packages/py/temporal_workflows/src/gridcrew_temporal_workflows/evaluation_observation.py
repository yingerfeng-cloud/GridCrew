"""Read scoped technical Workflow state; native completion is not a scoring verdict."""

from datetime import UTC, datetime, timedelta
from typing import cast

from gridcrew_contracts.evaluation_native import EvaluationNativeUnavailable
from gridcrew_contracts.evaluation_queries import EvaluationCollectionNative, NativeEvaluationStatus
from gridcrew_contracts.evaluation_workflow import (
    EvaluationWorkflowReference,
    EvaluationWorkflowResult,
    evaluation_workflow_id,
)
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from gridcrew_temporal_workflows.evaluation_execution import TemporalEvaluationWorkflowVerifier


class TemporalEvaluationCollectionObserver:
    def __init__(self, client: Client) -> None:
        self.client = client
        self.verifier = TemporalEvaluationWorkflowVerifier(client)

    async def observe(
        self, reference: EvaluationWorkflowReference, *, first_run_id: str | None
    ) -> EvaluationCollectionNative | None:
        workflow_id = evaluation_workflow_id(reference.tenant_id, reference.run_id)
        handle = self.client.get_workflow_handle(workflow_id)
        try:
            before = await handle.describe(rpc_timeout=timedelta(seconds=10))
        except RPCError as error:
            if error.status == RPCStatusCode.NOT_FOUND:
                return None
            raise EvaluationNativeUnavailable(
                "evaluation.native.collection_describe_unavailable"
            ) from None
        try:
            first = await self.verifier.verify(
                reference, run_id=before.run_id, first_run_id=first_run_id
            )
            result = None
            if before.status == WorkflowExecutionStatus.COMPLETED:
                # Already closed and exact Run-bound: never wait for an open Workflow here.
                result = await self.client.get_workflow_handle(
                    workflow_id, run_id=before.run_id, result_type=EvaluationWorkflowResult
                ).result(follow_runs=False, rpc_timeout=timedelta(seconds=10))
                if result.reference != reference:
                    raise ValueError("Native evaluation returned another original command")
            after = await handle.describe(rpc_timeout=timedelta(seconds=10))
        except RPCError:
            raise EvaluationNativeUnavailable(
                "evaluation.native.collection_history_unavailable"
            ) from None
        if (
            before.namespace,
            before.id,
            before.run_id,
            before.status,
            before.start_time,
            before.close_time,
        ) != (
            after.namespace,
            after.id,
            after.run_id,
            after.status,
            after.start_time,
            after.close_time,
        ):
            raise EvaluationNativeUnavailable("evaluation.native.collection_changed_during_read")
        names = {
            WorkflowExecutionStatus.RUNNING: "running",
            WorkflowExecutionStatus.COMPLETED: "completed",
            WorkflowExecutionStatus.FAILED: "failed",
            WorkflowExecutionStatus.CANCELED: "cancelled",
            WorkflowExecutionStatus.TERMINATED: "terminated",
            WorkflowExecutionStatus.CONTINUED_AS_NEW: "continued_as_new",
            WorkflowExecutionStatus.TIMED_OUT: "timed_out",
        }
        status = names.get(after.status) if after.status is not None else None
        if status is None:
            raise EvaluationNativeUnavailable("evaluation.native.collection_status_unavailable")
        return EvaluationCollectionNative(
            reference=reference,
            namespace=after.namespace,
            workflow_id=after.id,
            first_run_id=first,
            current_run_id=after.run_id,
            status=cast(NativeEvaluationStatus, status),
            started_at=after.start_time,
            closed_at=after.close_time,
            observed_at=datetime.now(UTC),
            result=result,
        )
