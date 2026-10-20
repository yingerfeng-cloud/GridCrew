"""Deterministic publication orchestration in the existing Temporal execution kernel."""

from datetime import timedelta

from gridcrew_contracts.employee_publications import (
    PUBLICATION_COMMIT,
    PUBLICATION_QUEUE,
    PUBLICATION_WORKFLOW,
    EmployeePublicationReceipt,
    PublicationWorkflowReference,
)
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError


@workflow.defn(name=PUBLICATION_WORKFLOW)
class EmployeePublicationWorkflow:
    @workflow.run
    async def run(self, reference: PublicationWorkflowReference) -> EmployeePublicationReceipt:
        receipt: EmployeePublicationReceipt = await workflow.execute_activity(
            PUBLICATION_COMMIT,
            reference,
            result_type=EmployeePublicationReceipt,
            task_queue=PUBLICATION_QUEUE,
            activity_id="verify-and-publish",
            start_to_close_timeout=timedelta(seconds=10800),
            schedule_to_close_timeout=timedelta(seconds=32800),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        if receipt.reference != reference:
            raise ApplicationError(
                "Publication receipt has another original command", non_retryable=True
            )
        return receipt
