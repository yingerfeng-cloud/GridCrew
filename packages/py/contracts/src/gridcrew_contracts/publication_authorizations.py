"""Private original publication authorization; never a reusable send permit."""

import json
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.connector_environments import StoredConnectorEnvironmentSnapshot
from gridcrew_contracts.document_publications import DocumentPublicationIntent
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.file_tool_authorizations import (
    CapturedFileArtifact,
    CapturedFileArtifactVersion,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_authorizations import (
    CapturedAuthorizationCheck,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_publication_previews import (
    TaskPublicationPreviewEvidence,
    TaskPublicationPreviewRequest,
)
from gridcrew_contracts.tool_authorizations import (
    CapturedToolResource,
    HistoricalToolAuthorization,
)

PUBLICATION_AUTHORIZATION_KIND = "publication_send_authorization_v1"
PublicationAuthorizationPhase = Literal["preview", "lookup", "write"]
Text = Annotated[str, Field(min_length=1, max_length=256)]


class PublicationAuthorizationInputs(ModelAuthorizationEnvelope):
    """Complete publication checks; other consumers retain their original 2048 bound."""

    checks: tuple[CapturedAuthorizationCheck, ...] = Field(
        min_length=1, max_length=4096, repr=False
    )


class PublicationAuthorizationEnvelope(FrozenContract):
    profile: Literal["gridcrew.publication.authorization-envelope.v1"] = (
        "gridcrew.publication.authorization-envelope.v1"
    )
    iam: PublicationAuthorizationInputs = Field(repr=False)
    request: TaskPublicationPreviewRequest | TaskAgentStepRequest = Field(repr=False)
    intent: DocumentPublicationIntent = Field(repr=False)
    authority_phase: PublicationAuthorizationPhase
    release: AssembledReleaseSnapshot = Field(repr=False)
    data_scope_policy: RuntimePolicySnapshot = Field(repr=False)
    environment: StoredConnectorEnvironmentSnapshot = Field(repr=False)
    task_owner_principal_id: UUID | None
    requester_principal_id: UUID
    task_input_manifest: TaskAgentInputManifest = Field(repr=False)
    task_input_digest: Checksum
    workspace_status: Text
    release_status: Text
    data_scope_policy_owner_principal_id: UUID | None
    data_scope_policy_status: Text
    resources: tuple[CapturedToolResource, ...] = Field(min_length=1, max_length=128, repr=False)
    artifact: CapturedFileArtifact = Field(repr=False)
    version: CapturedFileArtifactVersion = Field(repr=False)
    approval_document: TaskAgentApprovalDocument | None = Field(default=None, repr=False)
    approval_execution: TaskAgentApprovalExecution | None = Field(default=None, repr=False)
    preview_evidence: TaskPublicationPreviewEvidence | None = Field(default=None, repr=False)
    write_checksum: Checksum | None = None

    @model_validator(mode="after")
    def bounded_original_sources(self) -> Self:
        if self.iam.egress is not None:
            raise ValueError("Publication authorization cannot assert model egress")
        if self.data_scope_policy.kind != "data_scope_policy":
            raise ValueError("Publication authorization requires its original data scope policy")
        if len(_bytes(self.iam)) > 2097152:
            raise ValueError("Publication original IAM exceeds its capture bound")
        raw = _bytes(self)
        if len(raw) > 4194304:
            raise ValueError("Publication authorization exceeds the private witness bound")
        decode_json(raw, max_bytes=4194304, max_depth=40, max_nodes=524288)
        return self


def _bytes(value: FrozenContract) -> bytes:
    return json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class PublicationAuthorizationDocument(FrozenContract):
    profile: Literal["gridcrew.publication.send-authorization.v1"] = (
        "gridcrew.publication.send-authorization.v1"
    )
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    task_id: UUID
    dispatch_id: UUID
    dispatch_checksum: Checksum
    request_checksum: Checksum
    native_checksum: Checksum
    actor_principal_id: UUID
    physical_phase: PublicationAuthorizationPhase
    authority_phase: PublicationAuthorizationPhase
    intent_checksum: Checksum
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=1, le=4096)]
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=4194304)]


class HistoricalPublicationAuthorization(HistoricalToolAuthorization):
    check_count: Annotated[int, Field(strict=True, ge=1, le=4096)]
    replayed_check_count: Annotated[int, Field(strict=True, ge=0, le=4096)]


def publication_authorization_identity(dispatch_id: UUID) -> UUID:
    return uuid5(dispatch_id, "send-authorization")


def publication_authorization_key(environment: str, doc: PublicationAuthorizationDocument) -> str:
    if not environment or any(
        c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in environment
    ):
        raise ValueError("Invalid private publication authorization environment")
    return (
        f"{environment}/tenants/{doc.tenant_id}/publication-authorizations/"
        f"{doc.dispatch_id}/{doc.body_checksum}.bin"
    )
