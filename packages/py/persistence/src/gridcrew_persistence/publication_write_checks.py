"""Current completed human approval, preview, predecessor and scoped write authority."""

import base64
import hashlib
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol

from gridcrew_application import InvalidMutation, PlatformService
from gridcrew_application.document_publications import PublicationPermit, PublicationPhase
from gridcrew_application.model_execution import (
    NativeTaskAgentAttemptVerifier,
    NativeTaskAgentStepVerifier,
)
from gridcrew_contracts.document_publications import (
    DocumentPublicationInput,
    DocumentPublicationIntent,
    DocumentPublicationWrite,
    publication_checksum,
)
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.publication_preview_checks import SqlPublicationPreviewChecks
from gridcrew_persistence.publication_preview_evidence import SqlPublicationPreviewEvidence
from gridcrew_persistence.task_agent_approved_plans import (
    CheckedApprovedTaskPlan,
    SqlTaskAgentApprovedPlans,
)


class PublicationNativeVerifier(
    NativeTaskAgentStepVerifier, NativeTaskAgentAttemptVerifier, Protocol
):
    pass


@dataclass(frozen=True, slots=True)
class CheckedPublicationWrite:
    approved: CheckedApprovedTaskPlan = field(repr=False)
    permit: PublicationPermit = field(repr=False)
    intent: DocumentPublicationIntent
    write_checksum: str


class SqlPublicationWriteChecks:
    def __init__(
        self,
        decisions: SqlAgentDecisionEvidence,
        native: PublicationNativeVerifier,
        resources: SqlPublicationPreviewChecks,
        previews: SqlPublicationPreviewEvidence,
        outputs: SqlTaskCapabilityOutputs,
        platform: PlatformService,
    ) -> None:
        self.native, self.resources, self.previews, self.outputs = (
            native,
            resources,
            previews,
            outputs,
        )
        self.sessions = resources.sessions
        self.platform = platform
        self.approved = SqlTaskAgentApprovedPlans(self.sessions, decisions, previews)

    async def current(
        self, session: AsyncSession, request: TaskAgentStepRequest, phase: PublicationPhase
    ) -> CheckedPublicationWrite:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        if phase not in {"lookup", "write"} or request.approval is None:
            raise InvalidMutation("Publication requires its actual current approved continuation")

        async def verify(binding: ModelExecutionBinding) -> None:
            await self.native.verify(binding, request)

        authorized = await self.approved.read_authorization(request, verify)
        c = request.decision.inputs.context
        if c.scope.organization_id is None or c.scope.workspace_id is None:
            raise InvalidMutation("Publication requires its concrete Task workspace")
        workspace = await self.platform.get_workspace(authorized.subject, c.scope.workspace_id)
        if (workspace.tenant_id, workspace.organization_id, workspace.id, workspace.status) != (
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            "active",
        ):
            raise InvalidMutation("Publication Task workspace is unavailable")
        planned = next(
            (s for s in authorized.plan.steps if s.step_key == request.step.step_key), None
        )
        if planned != request.step:
            raise InvalidMutation("Publication differs from its exact original approved step")
        original = next(
            s for s in authorized.decision.steps if s.proposal.step_key == request.step.step_key
        )
        if original.contract.effect != "write" or original.missing_parameters:
            raise InvalidMutation("Publication is not a complete approved external write")
        # A serialized predecessor receipt is not a completed execution. The supplied
        # reader is the original protected result graph reader in production composition.
        prior = await self.outputs.read(request) if request.dependencies else {}
        parameters = authorized.decision.materialize(request.step.step_key, prior)
        if type(parameters) is not DocumentPublicationInput:
            raise InvalidMutation("Publication has no exact deployed parameter contract")
        if request.approval.require_source_checksum not in (None, parameters.source.checksum) or (
            request.approval.max_output_bytes is not None
            and request.approval.max_output_bytes < 8192
        ):
            raise InvalidMutation(
                "Actual approval conditions do not permit the publication protocol"
            )
        opening = authorized.document.request
        permit, intent = await self.resources.resources(
            session,
            opening,
            request.step.step_key,
            request.step.capability,
            parameters,
            authorized.subject,
        )
        reference, captured = await self.previews.read(
            opening, request.step.step_key, request.step.capability, parameters, authorized.subject
        )
        step = next(
            s for s in authorized.document.subject.steps if s.step_key == request.step.step_key
        )
        if step.preview != reference or captured.dispatch.intent != intent:
            raise InvalidMutation("Publication target differs from its original approved preview")
        source = await self.resources.artifacts.download_bounded(
            authorized.subject,
            parameters.source.artifact_id,
            parameters.source.artifact_version,
            max_bytes=65536,
        )
        if (
            source.checksum != parameters.source.checksum
            or hashlib.sha256(source.content).hexdigest() != source.checksum
            or (source.media_type, source.size_bytes, len(source.content))
            != (intent.media_type, intent.size_bytes, intent.size_bytes)
        ):
            raise InvalidMutation("Publication write bytes differ from the approved source")
        wire = DocumentPublicationWrite(
            intent=intent,
            preview_receipt_id=captured.preview.receipt_id,
            preview_checksum=publication_checksum(captured.preview),
            approval_id=request.approval.approval_id,
            approval_subject_digest=request.approval.subject_digest,
            content_base64=base64.b64encode(source.content).decode(),
        )
        if await self.approved.read_authorization(request, verify) != authorized:
            raise InvalidMutation("Publication approval changed during current resource reads")
        if request.dependencies and await self.outputs.read(request) != prior:
            raise InvalidMutation("Publication predecessor output changed during source reads")
        latest, latest_intent = await self.resources.resources(
            session,
            opening,
            request.step.step_key,
            request.step.capability,
            parameters,
            authorized.subject,
        )
        if (latest, latest_intent) != (permit, intent):
            raise InvalidMutation("Publication authority changed during source reads")
        if await self.platform.get_workspace(authorized.subject, c.scope.workspace_id) != workspace:
            raise InvalidMutation("Publication Task workspace changed during source reads")
        await self.native.verify(authorized.binding, request)
        if datetime.now(UTC) >= min(request.execution_deadline, intent.expires_at):
            raise InvalidMutation("Publication execution or preview validity expired")
        permit = replace(
            permit,
            phase=phase,
            preview=captured.preview,
            preview_reference=reference,
            approval_document=authorized.document,
            approval_execution=request.approval,
        )
        return CheckedPublicationWrite(authorized, permit, intent, publication_checksum(wire))
