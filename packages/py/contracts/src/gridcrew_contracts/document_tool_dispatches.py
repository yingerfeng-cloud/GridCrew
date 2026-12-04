"""Formal document Tool dispatch facts; no caller endpoint or permission assertion."""

import hashlib
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetVersionContract,
    Checksum,
    DependencyContract,
    FrozenContract,
    non_nil_uuid,
)
from gridcrew_contracts.connector_environments import ProtectedConnectorTarget
from gridcrew_contracts.document_connector import DocumentReadInput, OperationKey
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt

DOCUMENT_TOOL_BINDING: Literal["gridcrew.m3.document.read.tool.v1"] = (
    "gridcrew.m3.document.read.tool.v1"
)


class DocumentToolDispatchDocument(FrozenContract):
    model_config = ConfigDict(hide_input_in_errors=True)
    registration_id: UUID
    operation_id: UUID
    attempt_id: UUID
    task_id: UUID
    capability: AssetVersionContract
    binding_id: Literal["gridcrew.m3.document.read.tool.v1"] = DOCUMENT_TOOL_BINDING
    request_checksum: Checksum
    release_checksum: Checksum
    parameter_checksum: Checksum
    implementation_digest: Checksum
    output_schema_checksum: Checksum
    parameters: DocumentReadInput = Field(repr=False)
    connector: DependencyContract
    environment: AssetVersionContract
    target: ProtectedConnectorTarget = Field(repr=False)
    target_checksum: Checksum
    operation_key: OperationKey
    native_attempt: TaskAgentNativeAttempt
    actor_principal_id: UUID
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=60)]
    dispatched_at: AwareDatetime
    send_authorization_protocol: Literal["gridcrew.document_tool.send.v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def exact_formal_target(self) -> Self:
        for name in (
            "registration_id",
            "operation_id",
            "attempt_id",
            "task_id",
            "actor_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if (
            self.capability.kind != "tool"
            or self.connector.reference.kind != "connector"
            or self.environment.kind != "connector_environment"
        ):
            raise ValueError(
                "Formal document dispatch requires concrete Tool/Connector/environment versions"
            )
        if self.connector.binding_id != self.target.binding_id or any(
            scope.tenant_id != self.capability.scope.tenant_id
            for scope in (self.connector.reference.scope, self.environment.scope, self.target.scope)
        ):
            raise ValueError("Formal document target profile or tenant differs")
        if self.operation_key != f"task-document:{self.operation_id}":
            raise ValueError("Formal document operation key must come from its stable operation")
        if (
            self.target_checksum
            != hashlib.sha256(assembly_bytes(self.target.model_dump(mode="json"))).hexdigest()
        ):
            raise ValueError("Formal document target checksum differs")
        if self.timeout_seconds > self.target.request_timeout_seconds:
            raise ValueError("Formal document timeout exceeds its enrolled target")
        return self
