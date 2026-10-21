"""Formal Schedule inputs and immutable revision/native-occurrence source facts."""

import hashlib
from typing import Annotated, Literal, Self
from uuid import UUID

from gridcrew_domain.assembly import payload_checksum
from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.formal_tasks import CreateFormalTaskRequest
from gridcrew_contracts.schedules import ScheduleSpecInput


class CreateFormalScheduleRequest(FrozenContract):
    schema_version: Literal[2] = 2
    service_principal_id: UUID
    spec: ScheduleSpecInput
    task: CreateFormalTaskRequest

    @model_validator(mode="after")
    def actual_service(self) -> Self:
        non_nil_uuid(self.service_principal_id, "schedule service principal")
        return self


class ReviseFormalScheduleRequest(FrozenContract):
    schema_version: Literal[2] = 2
    expected_version: Annotated[int, Field(strict=True, ge=1)]
    spec: ScheduleSpecInput
    task: CreateFormalTaskRequest


def formal_schedule_request_checksum(
    request: CreateFormalScheduleRequest | ReviseFormalScheduleRequest,
    schedule_id: UUID | None,
) -> str:
    if isinstance(request, CreateFormalScheduleRequest):
        if schedule_id is not None:
            raise ValueError("A new Schedule has no pre-existing identity")
        return payload_checksum(request.model_dump(mode="json"))
    if schedule_id is None:
        raise ValueError("A revision must identify its actual existing Schedule")
    return payload_checksum(
        {"schedule_id": str(schedule_id), "request": request.model_dump(mode="json")}
    )


class FormalScheduleRevisionDocument(FrozenContract):
    schema_version: Literal[1] = 1
    scope: AssetScopeContract
    schedule_id: UUID
    revision: Annotated[int, Field(strict=True, ge=1)]
    operation: Literal["create", "revise"]
    expected_version: Annotated[int, Field(strict=True, ge=1)] | None
    request: CreateFormalTaskRequest
    spec: ScheduleSpecInput
    service_principal_id: UUID
    requested_by: UUID
    idempotency_key_checksum: Checksum
    request_checksum: Checksum
    command_id: UUID
    employee_id: UUID
    employee_version: Annotated[int, Field(strict=True, ge=1)]
    execution_principal_id: UUID
    owner_principal_id: UUID
    release_version: Annotated[int, Field(strict=True, ge=1)]
    dependency_checksum: Checksum
    publication_id: UUID
    activation_event_id: UUID
    activation_operation_id: UUID
    created_at: AwareDatetime

    @model_validator(mode="after")
    def original_selection(self) -> Self:
        for name in (
            "schedule_id",
            "service_principal_id",
            "requested_by",
            "command_id",
            "employee_id",
            "execution_principal_id",
            "owner_principal_id",
            "publication_id",
            "activation_event_id",
            "activation_operation_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if (
            self.scope.organization_id is None
            or self.scope.workspace_id != self.request.workspace_id
        ):
            raise ValueError("Formal Schedule must preserve its actual original business scope")
        if self.employee_id != self.request.employee_id or (
            (self.operation == "create") != (self.revision == 1 and self.expected_version is None)
        ):
            raise ValueError("Formal Schedule has another original employee or revision operation")
        if self.operation == "revise" and (self.revision <= 1 or self.expected_version is None):
            raise ValueError("Formal Schedule revision requires its explicit original version")
        return self


class FormalScheduleOccurrenceOrigin(FrozenContract):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    schedule_id: UUID
    revision: Annotated[int, Field(strict=True, ge=1)]
    occurrence_key: Annotated[str, Field(min_length=1, max_length=256)]
    scheduled_at: AwareDatetime
    trigger_kind: Literal["scheduled", "manual", "backfill"]
    workflow_id: Annotated[str, Field(min_length=1, max_length=256)]
    run_id: Annotated[str, Field(min_length=1, max_length=64)]
    native_start_checksum: Checksum

    @model_validator(mode="after")
    def actual_occurrence(self) -> Self:
        non_nil_uuid(self.tenant_id, "tenant")
        non_nil_uuid(self.schedule_id, "schedule")
        if self.scheduled_at.microsecond or "\x00" in self.occurrence_key:
            raise ValueError("Formal Schedule origin requires an exact whole-second occurrence")
        return self


class NativeScheduleStart(FrozenContract):
    """Fields observed from the exact original native Schedule wrapper start."""

    tenant_id: UUID
    schedule_id: UUID
    revision: Annotated[int, Field(strict=True, ge=1)]
    scheduled_at: AwareDatetime
    workflow_id: Annotated[str, Field(min_length=1, max_length=256)]
    run_id: Annotated[str, Field(min_length=1, max_length=64)]
    native_start_checksum: Checksum

    @model_validator(mode="after")
    def actual_start(self) -> Self:
        non_nil_uuid(self.tenant_id, "tenant")
        non_nil_uuid(self.schedule_id, "schedule")
        if self.scheduled_at.microsecond:
            raise ValueError("Native Schedule start must identify a whole-second occurrence")
        return self


def occurrence_identity(tenant: UUID, schedule: UUID, key: str) -> tuple[str, str]:
    digest = hashlib.sha256(f"{tenant}:{schedule}:{key}".encode()).hexdigest()
    return f"schedule-{schedule.hex}-{digest[:32]}", f"schedule-occurrence-{digest}"


def occurrence_task_request(
    revision: FormalScheduleRevisionDocument, origin: FormalScheduleOccurrenceOrigin
) -> CreateFormalTaskRequest:
    if (revision.scope.tenant_id, revision.schedule_id, revision.revision) != (
        origin.tenant_id,
        origin.schedule_id,
        origin.revision,
    ):
        raise ValueError("Native occurrence has another original Schedule revision")
    business_key, _ = occurrence_identity(
        origin.tenant_id, origin.schedule_id, origin.occurrence_key
    )
    return CreateFormalTaskRequest.model_validate(
        {
            **revision.request.model_dump(),
            "business_key": business_key,
            "reason": "Scheduled employee occurrence",
        }
    )
