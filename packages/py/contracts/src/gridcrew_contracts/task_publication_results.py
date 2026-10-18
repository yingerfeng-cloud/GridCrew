"""Independent publication result Evidence over actual ToolCall, wire and M1 facts."""

from datetime import timedelta
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PayloadReference, non_nil_uuid
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    DocumentPublicationReceipt,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent import TaskAgentReceipt
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalPreviewReference
from gridcrew_contracts.task_publication_dispatches import TaskPublicationSendDocument

PUBLICATION_RESULT_KIND = "task_publication_result_v1"
PUBLICATION_RESULT_SOURCE: Literal["gridcrew.tool-gateway.publication-result.v1"] = (
    "gridcrew.tool-gateway.publication-result.v1"
)


class TaskPublicationResultDocument(FrozenContract):
    profile: Literal["gridcrew.tool-gateway.publication-result.v1"] = PUBLICATION_RESULT_SOURCE
    registration_operation_id: UUID
    registration_id: UUID
    request_checksum: Checksum
    intent: DocumentPublicationIntent
    lookup: TaskPublicationSendDocument
    write: TaskPublicationSendDocument
    preview: TaskAgentApprovalPreviewReference
    receipt: DocumentPublicationReceipt
    raw: PayloadReference
    output: PayloadReference
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=8192)]
    collector_principal_id: UUID
    received_at: AwareDatetime

    @property
    def evidence_id(self) -> UUID:
        return uuid5(self.registration_id, "evidence")

    def task_receipt(self) -> TaskAgentReceipt:
        # The publication execution ID is the actual ToolCall PK, independently
        # tied to its committed result below. It is not a fabricated legacy result row.
        return TaskAgentReceipt(
            execution_id=self.registration_id,
            step_key=self.intent.step_key,
            capability=self.intent.tool,
            output=self.output,
            evidence_id=self.evidence_id,
            evidence_checksum=publication_checksum(self),
            tool_operations=3,
        )

    @model_validator(mode="after")
    def exact_physical_result(self) -> Self:
        for name in ("registration_operation_id", "registration_id", "collector_principal_id"):
            non_nil_uuid(getattr(self, name), name)
        i, lookup, w, p, r = self.intent, self.lookup, self.write, self.preview, self.receipt
        if (
            self.registration_id != uuid5(self.registration_operation_id, "registration")
            or lookup.phase != "lookup"
            or w.phase != "write"
            or lookup.sequence + 1 != w.sequence
            or lookup.native != w.native
            or lookup.actor_principal_id != w.actor_principal_id
            or lookup.preparation_checksum != w.preparation_checksum
            or lookup.actor_principal_id == self.collector_principal_id
            or lookup.authorized_at > w.authorized_at
            or w.authorized_at >= i.expires_at
            or not w.authorized_at <= self.received_at
            or self.raw.artifact_id == self.output.artifact_id
            or i.parameters.source.artifact_id in {self.raw.artifact_id, self.output.artifact_id}
            or (p.operation_id, p.tool, p.connector, p.environment, p.parameters_checksum)
            != (
                i.operation_id,
                i.tool,
                i.connector,
                i.environment,
                publication_checksum(i.parameters),
            )
            or (
                r.operation_id,
                r.intent_checksum,
                r.publication_key,
                r.version,
                r.checksum,
                r.media_type,
                r.size_bytes,
                r.preview_checksum,
            )
            != (
                i.operation_id,
                i.checksum,
                i.parameters.publication_key,
                i.parameters.expected_version + 1,
                i.parameters.source.checksum,
                i.media_type,
                i.size_bytes,
                p.evidence_checksum,
            )
            or not w.authorized_at - timedelta(seconds=1)
            <= r.committed_at
            <= self.received_at + timedelta(seconds=1)
            or self.output.checksum != publication_checksum(r)
            or len(assembly_bytes(self.model_dump(mode="json"))) > 32768
        ):
            raise ValueError("Publication result differs from its original actual physical graph")
        for sent in (lookup, w):
            if (
                sent.registration_operation_id,
                sent.publication_operation_id,
                sent.request_checksum,
                sent.intent_checksum,
                sent.approval_id,
                sent.approval_subject_digest,
            ) != (
                self.registration_operation_id,
                i.operation_id,
                self.request_checksum,
                i.checksum,
                r.approval_id,
                r.approval_subject_digest,
            ):
                raise ValueError(
                    "Publication result send does not match its exact original request"
                )
        return self
