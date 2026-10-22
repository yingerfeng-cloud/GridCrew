"""Private Document Tool send witnesses; historical observations never grant permission."""

import json
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetVersionContract, Checksum, FrozenContract
from gridcrew_contracts.connector_environments import StoredConnectorEnvironmentSnapshot
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot

TOOL_AUTHORIZATION_KIND = "tool_send_authorization_v1"
Text = Annotated[str, Field(min_length=1, max_length=256)]


class CapturedToolResource(FrozenContract):
    reference: AssetVersionContract
    owner_principal_id: UUID | None
    status: Text


class ToolAuthorizationEnvelope(FrozenContract):
    profile: Literal["gridcrew.document-tool.authorization-envelope.v1"] = (
        "gridcrew.document-tool.authorization-envelope.v1"
    )
    iam: ModelAuthorizationEnvelope = Field(repr=False)
    release: AssembledReleaseSnapshot = Field(repr=False)
    data_scope_policy: RuntimePolicySnapshot = Field(repr=False)
    environment: StoredConnectorEnvironmentSnapshot = Field(repr=False)
    task_owner_principal_id: UUID | None
    requester_principal_id: UUID
    workspace_status: Text
    release_status: Text
    data_scope_policy_owner_principal_id: UUID | None
    data_scope_policy_status: Text
    resources: tuple[CapturedToolResource, ...] = Field(min_length=1, max_length=128, repr=False)

    @model_validator(mode="after")
    def bounded_document_sources(self) -> Self:
        if self.iam.egress is not None:
            raise ValueError("Document Tool authorization cannot assert model egress")
        if self.data_scope_policy.kind != "data_scope_policy":
            raise ValueError("Document Tool authorization requires its data scope policy")
        if len(_bounded_bytes(self.iam)) > 524288:
            raise ValueError("Document Tool original IAM exceeds its capture bound")
        raw = _bounded_bytes(self)
        if len(raw) > 1048576:
            raise ValueError("Document Tool authorization exceeds the private witness bound")
        decode_json(raw, max_bytes=1048576, max_depth=40, max_nodes=131072)
        return self


def _bounded_bytes(value: FrozenContract) -> bytes:
    # Assembly's separate 256 KiB decoder limit is intentionally unchanged.
    return json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class ToolAuthorizationBinding(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum


class DocumentToolAuthorizationDocument(FrozenContract):
    profile: Literal["gridcrew.document-tool.send-authorization.v1"] = (
        "gridcrew.document-tool.send-authorization.v1"
    )
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    task_id: UUID
    dispatch_id: UUID
    dispatch_checksum: Checksum
    request_checksum: Checksum
    attempt_id: UUID
    actor_principal_id: UUID
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=1, le=2048)]
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=1048576)]


ToolAuthorizationViolation = Literal[
    "original_decision_differs",
    "original_action_denied",
    "required_action_missing",
    "original_actor_or_scope_differs",
    "original_source_differs",
]


class HistoricalToolAuthorization(FrozenContract):
    dispatch_id: UUID
    document_checksum: Checksum
    evidence_id: UUID
    evidence_checksum: Checksum
    body_checksum: Checksum
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    verifier_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=1, le=2048)]
    replayed_check_count: Annotated[int, Field(strict=True, ge=0, le=2048)]
    verification: Literal["original_checks_replayed", "unavailable_evaluator"]
    violations: tuple[ToolAuthorizationViolation, ...] = Field(max_length=5)
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def exact_replay_counts(self) -> Self:
        if (
            len(set(self.violations)) != len(self.violations)
            or (
                self.verification == "original_checks_replayed"
                and self.replayed_check_count != self.check_count
            )
            or (
                self.verification == "unavailable_evaluator"
                and (self.replayed_check_count or set(self.violations) - {"original_action_denied"})
            )
        ):
            raise ValueError("Historical Tool authorization must preserve unknowns and counts")
        return self


def tool_authorization_identity(dispatch_id: UUID) -> UUID:
    return uuid5(dispatch_id, "send-authorization")


def tool_authorization_key(environment: str, doc: DocumentToolAuthorizationDocument) -> str:
    if not environment or any(
        c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in environment
    ):
        raise ValueError("Invalid private Tool authorization environment")
    return (
        f"{environment}/tenants/{doc.tenant_id}/tool-authorizations/"
        f"{doc.dispatch_id}/{doc.body_checksum}.bin"
    )
