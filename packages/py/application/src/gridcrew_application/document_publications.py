"""Server-only publication authority ports; approval facts must be independently verified."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_PROFILE,
    DocumentPublicationIntent,
    DocumentPublicationPreview,
    DocumentPublicationReceipt,
)
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalPreviewReference,
)
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_domain.assembly import AssetVersionReference, DependencyDescriptor

from gridcrew_application import ActorContext, AuthorizationSubject
from gridcrew_application.connector_targets import ConnectorTarget

PublicationPhase = Literal["preview", "lookup", "write"]


@dataclass(frozen=True, slots=True)
class PublicationTarget(ConnectorTarget):
    def __post_init__(self) -> None:
        super(PublicationTarget, self).__post_init__()
        if (
            self.request_timeout_seconds > 30
            or self.credential_ref != "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
            or self.scope.organization_id is None
        ):
            raise ValueError(
                "Publication target requires its admitted credential and at most 30 seconds"
            )

    def payload(self) -> dict[str, object]:
        return {
            **super(PublicationTarget, self).payload(),
            "binding_id": PUBLICATION_CONNECTOR_BINDING,
            "protocol_profile": PUBLICATION_PROFILE,
        }


@dataclass(frozen=True, slots=True)
class PublicationPermit:
    context: ActorContext
    intent_checksum: str
    phase: PublicationPhase
    tool: DependencyDescriptor
    connector: DependencyDescriptor
    environment: AssetVersionReference
    target: PublicationTarget = field(repr=False)
    preview: DocumentPublicationPreview | None = None
    approval_document: TaskAgentApprovalDocument | None = field(default=None, repr=False)
    approval_execution: TaskAgentApprovalExecution | None = None
    preview_reference: TaskAgentApprovalPreviewReference | None = None


class PublicationAuthority(Protocol):
    async def require(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        phase: PublicationPhase,
    ) -> PublicationPermit:
        """Read current Task/native attempt, source/egress, Registry/target and IAM facts.

        For write, verify the real preview Evidence, exact original approval document,
        actual completed independent human command and original execution continuation.
        A serialized caller document, approval ID or success boolean cannot do this.
        """
        ...

    async def dispatch(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        request_phase: PublicationPhase,
    ) -> None:
        """Fence and persist this physical request's native identity and bounded budget slot."""
        ...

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
        """Persist bounded physical bytes under the original send, including late responses.

        An actual checked absence response is required before a write dispatch. This
        records physical facts only; current authority is required again to apply them.
        """
        ...


class PublicationCredentials(Protocol):
    async def resolve(self, permit: PublicationPermit) -> str | None: ...


@dataclass(frozen=True, slots=True)
class PublicationObservation:
    intent: DocumentPublicationIntent
    value: DocumentPublicationPreview | DocumentPublicationReceipt
    raw_response: bytes = field(repr=False)
    observed_at: datetime
