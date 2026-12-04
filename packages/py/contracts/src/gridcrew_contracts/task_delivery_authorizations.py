"""Original final delivery acceptance; earlier M1 creation/upload is a separate boundary."""

import hashlib
import json
import re
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.connector_environments import StoredConnectorEnvironmentSnapshot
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
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_delivery import TaskAgentDeliveryEvidence
from gridcrew_contracts.task_publication_results import TaskPublicationResultDocument
from gridcrew_contracts.tool_authorizations import CapturedToolResource

TASK_DELIVERY_AUTHORIZATION_KIND = "task_delivery_authorization_v1"
Text = Annotated[str, Field(min_length=1, max_length=256)]


class TaskDeliveryAuthorizationInputs(ModelAuthorizationEnvelope):
    checks: tuple[CapturedAuthorizationCheck, ...] = Field(
        min_length=1, max_length=8192, repr=False
    )


class CapturedDeliveryArtifactVersion(FrozenContract):
    artifact: CapturedFileArtifact
    version: CapturedFileArtifactVersion


class CapturedDeliveryResult(FrozenContract):
    result_id: UUID
    evidence_id: UUID
    evidence_checksum: Checksum
    document: CapabilityResultDocument | TaskPublicationResultDocument = Field(repr=False)


class TaskDeliveryAuthorizationEnvelope(FrozenContract):
    profile: Literal["gridcrew.task.delivery.authorization-envelope.v1"] = (
        "gridcrew.task.delivery.authorization-envelope.v1"
    )
    stage: Literal["temporal_delivery_acceptance"] = "temporal_delivery_acceptance"
    iam: TaskDeliveryAuthorizationInputs = Field(repr=False)
    request: TaskAgentDeliveryRequest = Field(repr=False)
    delivery: TaskAgentDeliveryEvidence = Field(repr=False)
    task_input_manifest: TaskAgentInputManifest = Field(repr=False)
    task_input_digest: Checksum
    task_owner_principal_id: UUID | None
    requester_principal_id: UUID
    task_version: Annotated[int, Field(strict=True, ge=1)]
    release: AssembledReleaseSnapshot = Field(repr=False)
    release_status: Text
    workspace_status: Text
    data_scope_policy: RuntimePolicySnapshot = Field(repr=False)
    data_scope_policy_owner_principal_id: UUID | None
    data_scope_policy_status: Text
    resources: tuple[CapturedToolResource, ...] = Field(min_length=1, max_length=128, repr=False)
    environments: tuple[StoredConnectorEnvironmentSnapshot, ...] = Field(max_length=32, repr=False)
    artifacts: tuple[CapturedDeliveryArtifactVersion, ...] = Field(
        min_length=2, max_length=128, repr=False
    )
    results: tuple[CapturedDeliveryResult, ...] = Field(min_length=1, max_length=64, repr=False)

    @model_validator(mode="after")
    def bounded_acceptance(self) -> Self:
        if self.iam.egress is not None or self.delivery.original_authorization is not None:
            raise ValueError("Delivery capture must contain only its original unbound publication")
        if self.data_scope_policy.kind != "data_scope_policy":
            raise ValueError("Delivery requires its fixed data-scope policy")
        if len(task_delivery_authorization_bytes(self.iam)) > 4194304:
            raise ValueError("Delivery original IAM exceeds its 4 MiB bound")
        decode_json(
            task_delivery_authorization_bytes(self),
            max_bytes=8388608,
            max_depth=48,
            max_nodes=1048576,
        )
        return self


class TaskDeliveryAuthorizationDocument(FrozenContract):
    profile: Literal["gridcrew.task.delivery.authorization.v1"] = (
        "gridcrew.task.delivery.authorization.v1"
    )
    stage: Literal["temporal_delivery_acceptance"] = "temporal_delivery_acceptance"
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    task_id: UUID
    operation_id: UUID
    request_checksum: Checksum
    delivery_checksum: Checksum
    binding_checksum: Checksum
    actor_principal_id: UUID
    collector_principal_id: UUID
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=1, le=8192)]
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=8388608)]


def task_delivery_authorization_bytes(value: BaseModel) -> bytes:
    return json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()


def task_delivery_authorization_checksum(value: BaseModel) -> str:
    return hashlib.sha256(task_delivery_authorization_bytes(value)).hexdigest()


def task_delivery_authorization_identity(operation_id: UUID) -> UUID:
    return uuid5(operation_id, "delivery-authorization")


def task_delivery_authorization_key(
    environment: str, document: TaskDeliveryAuthorizationDocument
) -> str:
    if re.fullmatch(r"[a-z0-9_-]+", environment) is None:
        raise ValueError("Explicit delivery authorization environment is required")
    return (
        f"{environment}/tenants/{document.tenant_id}/delivery-authorizations/"
        f"{document.operation_id}/{document.body_checksum}.bin"
    )
