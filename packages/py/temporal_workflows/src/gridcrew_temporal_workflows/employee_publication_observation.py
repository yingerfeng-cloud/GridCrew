"""Observe the exact native publication execution; never infer success from transport."""

from datetime import timedelta

from gridcrew_contracts.employee_publications import (
    EmployeePublicationReceipt,
    PublicationNativeObservation,
    PublicationNativeStatus,
    PublicationWorkflowReference,
    publication_workflow_id,
)
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from gridcrew_temporal_workflows.employee_publication_execution import (
    TemporalPublicationWorkflowVerifier,
)


class TemporalPublicationObserver:
    def __init__(self, client: Client) -> None:
        self.client, self.verifier = client, TemporalPublicationWorkflowVerifier(client)

    async def observe(
        self, reference: PublicationWorkflowReference, *, first_run_id: str | None
    ) -> PublicationNativeObservation:
        try:
            handle = self.client.get_workflow_handle(
                publication_workflow_id(reference.tenant_id, reference.operation_id),
                run_id=first_run_id,
            )
            description = await handle.describe(rpc_timeout=timedelta(seconds=10))
            await self.verifier.verify(
                reference, run_id=description.run_id, first_run_id=first_run_id
            )
            statuses: dict[WorkflowExecutionStatus, PublicationNativeStatus] = {
                WorkflowExecutionStatus.RUNNING: "running",
                WorkflowExecutionStatus.COMPLETED: "completed",
                WorkflowExecutionStatus.FAILED: "failed",
                WorkflowExecutionStatus.CANCELED: "canceled",
                WorkflowExecutionStatus.TERMINATED: "terminated",
                WorkflowExecutionStatus.TIMED_OUT: "timed_out",
            }
            status = (
                statuses.get(description.status, "unavailable")
                if description.status is not None
                else "unavailable"
            )
            result = None
            if status == "completed":
                exact = self.client.get_workflow_handle(
                    description.id,
                    run_id=description.run_id,
                    result_type=EmployeePublicationReceipt,
                )
                result = await exact.result(follow_runs=False, rpc_timeout=timedelta(seconds=10))
            return PublicationNativeObservation(reference=reference, status=status, receipt=result)
        except RPCError as error:
            status = (
                "not_started"
                if error.status == RPCStatusCode.NOT_FOUND and first_run_id is None
                else "unavailable"
            )
            return PublicationNativeObservation(reference=reference, status=status)
        except TimeoutError:
            return PublicationNativeObservation(reference=reference, status="unavailable")
