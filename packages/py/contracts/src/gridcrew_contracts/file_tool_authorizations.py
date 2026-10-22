"""Private File Tool read authorization, bound to the actual Artifact I/O source."""

import json
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PositiveInteger
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot
from gridcrew_contracts.tool_authorizations import CapturedToolResource

FILE_TOOL_AUTHORIZATION_KIND = "file_tool_read_authorization_v1"
Text = Annotated[str, Field(min_length=1, max_length=256)]


class CapturedFileArtifact(FrozenContract):
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    status: Text


class CapturedFileArtifactVersion(FrozenContract):
    artifact_id: UUID
    version: PositiveInteger
    object_key: Annotated[str, Field(min_length=1, max_length=1024)] = Field(repr=False)
    checksum: Checksum
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=262144)]
    media_type: Annotated[str, Field(min_length=1, max_length=128)]
    storage_status: Text
    scan_status: Text
    created_by: UUID


class FileToolAuthorizationEnvelope(FrozenContract):
    profile: Literal["gridcrew.file-tool.authorization-envelope.v1"] = (
        "gridcrew.file-tool.authorization-envelope.v1"
    )
    iam: ModelAuthorizationEnvelope = Field(repr=False)
    read_check_index: Annotated[int, Field(strict=True, ge=0, le=2047)]
    release: AssembledReleaseSnapshot = Field(repr=False)
    data_scope_policy: RuntimePolicySnapshot = Field(repr=False)
    task_owner_principal_id: UUID | None
    requester_principal_id: UUID
    workspace_status: Text
    release_status: Text
    data_scope_policy_owner_principal_id: UUID | None
    data_scope_policy_status: Text
    resources: tuple[CapturedToolResource, ...] = Field(min_length=1, max_length=128, repr=False)
    artifact: CapturedFileArtifact = Field(repr=False)
    version: CapturedFileArtifactVersion = Field(repr=False)

    @model_validator(mode="after")
    def bounded_file_sources(self) -> Self:
        if self.iam.egress is not None:
            raise ValueError("File Tool authorization cannot assert model egress")
        if self.data_scope_policy.kind != "data_scope_policy":
            raise ValueError("File Tool authorization requires its data scope policy")
        if len(_bytes(self.iam)) > 1048576:
            raise ValueError("File Tool original IAM exceeds its capture bound")
        raw = _bytes(self)
        if len(raw) > 2097152:
            raise ValueError("File Tool authorization exceeds the private witness bound")
        decode_json(raw, max_bytes=2097152, max_depth=40, max_nodes=262144)
        return self


def _bytes(value: FrozenContract) -> bytes:
    return json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class FileToolAuthorizationDocument(FrozenContract):
    profile: Literal["gridcrew.file-tool.read-authorization.v1"] = (
        "gridcrew.file-tool.read-authorization.v1"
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
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=2097152)]


def file_tool_authorization_identity(dispatch_id: UUID) -> UUID:
    return uuid5(dispatch_id, "send-authorization")


def file_tool_authorization_key(environment: str, doc: FileToolAuthorizationDocument) -> str:
    if not environment or any(
        c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in environment
    ):
        raise ValueError("Invalid private File Tool authorization environment")
    return (
        f"{environment}/tenants/{doc.tenant_id}/file-tool-authorizations/"
        f"{doc.dispatch_id}/{doc.body_checksum}.bin"
    )
