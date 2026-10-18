"""Original Task publication executor: current authority, actual Gateway and M1 result."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from gridcrew_application import ArtifactService, AuthorizationSubject
from gridcrew_application.document_publications import (
    PublicationCredentials,
    PublicationPermit,
    PublicationPhase,
)
from gridcrew_contracts.document_publications import DocumentPublicationIntent
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.publication_results import SqlPublicationResults
from gridcrew_persistence.task_publication_dispatches import (
    BoundPublicationWriteAuthority,
    SqlTaskPublicationDispatches,
)
from gridcrew_tool_gateway.document_publications import DocumentPublicationGateway


@dataclass(slots=True)
class _CaptureAuthority:
    bound: BoundPublicationWriteAuthority
    results: SqlPublicationResults

    async def require(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        phase: PublicationPhase,
    ) -> PublicationPermit:
        await self.results.preflight(self.bound.request)
        return await self.bound.require(subject, intent, phase)

    async def dispatch(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        request_phase: PublicationPhase,
    ) -> None:
        await self.results.preflight(self.bound.request)
        await self.bound.dispatch(subject, intent, permit, request_phase)

    async def observe(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        phase: Literal["lookup", "write"],
        status: int,
        raw_response: bytes,
        observed_at: datetime,
    ) -> None:
        await self.bound.observe(subject, intent, permit, phase, status, raw_response, observed_at)


class TaskPublicationExecutor:
    def __init__(
        self,
        store: SqlTaskPublicationDispatches,
        results: SqlPublicationResults,
        outputs: SqlTaskCapabilityOutputs,
        artifacts: ArtifactService,
        credentials: PublicationCredentials,
    ) -> None:
        self.store, self.results, self.outputs, self.artifacts, self.credentials = (
            store,
            results,
            outputs,
            artifacts,
            credentials,
        )

    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        await self.results.preflight(request)
        checked = await self.store.prepare(request)
        receipt = await self.results.existing(request)
        if receipt is None:
            observed = await self.store.captured(request)
            if observed is None:
                authority = _CaptureAuthority(
                    BoundPublicationWriteAuthority(self.store, request), self.results
                )
                observed = await DocumentPublicationGateway(
                    authority, self.artifacts, self.credentials
                ).publish(checked.approved.subject, checked.intent)
            receipt = await self.results.capture(request, observed)
        # A physical send/capture is not enough to return a Task result. The whole
        # original predecessor/result graph is checked under the still-current step.
        await self.outputs.read_result(request, receipt)
        await self.store.checks.native.verify(checked.approved.binding, request)
        return receipt
