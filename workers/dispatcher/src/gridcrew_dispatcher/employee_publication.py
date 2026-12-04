"""Transport an immutable evaluation command into the existing native kernel."""

from datetime import timedelta

from gridcrew_application.employee_publication_dispatch import PublicationWorkflowStart
from gridcrew_application.employee_publications import StoredPublicationOperation
from gridcrew_contracts.employee_publications import (
    PUBLICATION_WORKFLOW,
    PUBLICATION_WORKFLOW_QUEUE,
    publication_workflow_id,
)
from gridcrew_temporal_workflows.employee_publication_execution import (
    TemporalPublicationWorkflowVerifier,
    publication_memo,
)
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode


class TemporalPublicationWorkflowClient:
    def __init__(self, client: Client) -> None:
        self.client = client
        self.verifier = TemporalPublicationWorkflowVerifier(client)

    async def start_or_find(self, intent: StoredPublicationOperation) -> PublicationWorkflowStart:
        reference = intent.reference
        try:
            await self.client.start_workflow(
                PUBLICATION_WORKFLOW,
                reference,
                id=publication_workflow_id(reference.tenant_id, reference.operation_id),
                task_queue=PUBLICATION_WORKFLOW_QUEUE,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
                execution_timeout=timedelta(days=1),
                run_timeout=timedelta(days=1),
                task_timeout=timedelta(seconds=10),
                memo=publication_memo(reference),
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
                raise TimeoutError("Publication native start outcome is unknown") from None
            raise
        first = await self.verifier.verify(reference, first_run_id=intent.acknowledged_run_id)
        return PublicationWorkflowStart(first)
