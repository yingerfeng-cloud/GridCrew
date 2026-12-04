"""Reference-only native preview requests and protected physical preview facts."""

import hashlib
from datetime import timedelta
from typing import Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import FrozenContract, PayloadReference, non_nil_uuid
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    DocumentPublicationPreview,
    publication_operation_id,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt, TaskAgentPreviewRequirement
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalPreviewReference,
)

PREVIEW_OPERATION = "task_publication_preview"
PREVIEW_EVIDENCE_KIND = "task_publication_preview_v1"
PREVIEW_EVIDENCE_SOURCE = "gridcrew.tool-gateway.document-publication.preview.v1"


class TaskPublicationPreviewRequest(FrozenContract):
    opening: TaskAgentApprovalOpenRequest
    requirement: TaskAgentPreviewRequirement

    @property
    def publication_operation_id(self) -> UUID:
        c = self.opening.decision.inputs.context
        return publication_operation_id(
            c.scope.tenant_id, c.owner_id, c.release, c.input_revision, self.requirement.step_key
        )

    @property
    def operation_id(self) -> UUID:
        return uuid5(self.publication_operation_id, "preview")

    @property
    def checksum(self) -> str:
        return hashlib.sha256(assembly_bytes(self.model_dump(mode="json"))).hexdigest()

    @model_validator(mode="after")
    def bounded_request(self) -> Self:
        if len(assembly_bytes(self.model_dump(mode="json"))) > 18432:
            raise ValueError("Publication preview request exceeds its reference-only bound")
        return self


class TaskPublicationPreviewDispatch(FrozenContract):
    """Durable send authorization; a crash can leave the HTTP outcome unknown."""

    request: TaskPublicationPreviewRequest
    intent: DocumentPublicationIntent
    native: TaskAgentNativeAttempt
    dispatched_at: AwareDatetime
    send_authorization_protocol: Literal["gridcrew.publication.send.v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def exact_native_intent(self) -> Self:
        r, i = self.request, self.intent
        c = r.opening.decision.inputs.context
        if (
            self.native.request_checksum != r.checksum
            or self.native.binding.run_generation != c.run_generation
            or (i.scope, i.task_id, i.release, i.input_revision, i.input_digest)
            != (c.scope, c.owner_id, c.release, c.input_revision, c.input_digest)
            or (i.tool, i.step_key, i.expires_at)
            != (r.requirement.capability, r.requirement.step_key, r.opening.deadline_at)
            or i.operation_id != r.publication_operation_id
            or i.parameters.source not in r.opening.decision.inputs.input_references
            or not self.dispatched_at < min(i.expires_at, r.opening.decision.inputs.deadline)
            or i.expires_at - self.dispatched_at > timedelta(days=1)
        ):
            raise ValueError("Preview dispatch differs from its exact native plan and source")
        return self


class TaskPublicationPreviewTarget(FrozenContract):
    """Exportable target identity; contains no endpoint or credential reference."""

    profile: Literal["gridcrew.publication.preview-target.v1"] = (
        "gridcrew.publication.preview-target.v1"
    )
    intent: DocumentPublicationIntent


class TaskPublicationPreviewEvidence(FrozenContract):
    profile: Literal["gridcrew.task.publication-preview.evidence.v1"] = (
        "gridcrew.task.publication-preview.evidence.v1"
    )
    dispatch: TaskPublicationPreviewDispatch
    preview: DocumentPublicationPreview
    raw: PayloadReference
    target: PayloadReference
    parameters: PayloadReference
    collector_principal_id: UUID
    received_at: AwareDatetime
    body_bytes: int = Field(strict=True, ge=1, le=8192)

    @model_validator(mode="after")
    def exact_physical_preview(self) -> Self:
        non_nil_uuid(self.collector_principal_id, "collector_principal_id")
        intent, preview = self.dispatch.intent, self.preview
        if (
            (
                preview.operation_id,
                preview.intent_checksum,
                preview.publication_key,
                preview.current_version,
                preview.source_checksum,
                preview.size_bytes,
                preview.expires_at,
            )
            != (
                intent.operation_id,
                intent.checksum,
                intent.parameters.publication_key,
                intent.parameters.expected_version,
                intent.parameters.source.checksum,
                intent.size_bytes,
                intent.expires_at,
            )
            or self.collector_principal_id
            == self.dispatch.request.opening.decision.inputs.context.actor_principal_id
            or not self.dispatch.dispatched_at <= preview.observed_at <= self.received_at
            or self.target.checksum
            != hashlib.sha256(
                assembly_bytes(TaskPublicationPreviewTarget(intent=intent).model_dump(mode="json"))
            ).hexdigest()
            or self.parameters.checksum
            != hashlib.sha256(assembly_bytes(intent.parameters.model_dump(mode="json"))).hexdigest()
            or len({p.artifact_id for p in (self.raw, self.target, self.parameters)}) != 3
        ):
            raise ValueError("Preview Evidence must preserve actual dispatch, receipt and bytes")
        return self

    def reference(self, evidence_id: UUID) -> TaskAgentApprovalPreviewReference:
        return TaskAgentApprovalPreviewReference(
            operation_id=self.preview.operation_id,
            tool=self.dispatch.intent.tool,
            connector=self.dispatch.intent.connector,
            environment=self.dispatch.intent.environment,
            target=self.target,
            parameters=self.parameters,
            parameters_checksum=self.parameters.checksum,
            evidence_id=evidence_id,
            evidence_checksum=hashlib.sha256(
                assembly_bytes(self.preview.model_dump(mode="json"))
            ).hexdigest(),
            observed_at=self.preview.observed_at,
            expires_at=self.preview.expires_at,
        )
