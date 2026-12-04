"""Validate human input facts with current typed contracts and source permissions.

This service does not materialize or execute a plan. Full parameter combinations,
release eligibility, risk, egress and budget still need a fresh checked decision.
"""

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValue,
    TaskAgentInputValues,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from pydantic import TypeAdapter, ValidationError

from gridcrew_application.agent_decisions import AgentCapabilityContract, _payload_references
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.platform import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    PlatformApplicationError,
)
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DependencyResolutionError, DeploymentCatalog

TASK_INPUT_VALIDATION_SECONDS = 10


@dataclass(frozen=True, slots=True)
class TaskInputValueTarget:
    scope: AssetScopeContract
    task_id: UUID
    employee_release_id: UUID
    baseline_input_digest: str
    request_id: UUID


@dataclass(frozen=True, slots=True)
class NormalizedTaskAgentInput:
    values: TaskAgentInputValues = field(repr=False)
    artifacts: tuple[PayloadReference, ...]


class TaskAgentInputValueValidator(Protocol):
    async def validate(
        self,
        subject: AuthorizationSubject,
        target: TaskInputValueTarget,
        schema: TaskAgentInputRequestSchema,
        values: TaskAgentInputValues,
    ) -> NormalizedTaskAgentInput: ...


class TaskInputValueSource(Protocol):
    async def verify(
        self, target: TaskInputValueTarget, schema: TaskAgentInputRequestSchema
    ) -> None:
        """Read the actual persisted request and Task's immutable assembled Release."""
        ...


class TaskInputValidationUnavailable(PlatformApplicationError):
    code = "GC-INPUT-SOURCES-UNAVAILABLE"
    status_code = 503


class CheckedTaskAgentInputValues:
    def __init__(
        self,
        registry: RegistryService,
        artifacts: ArtifactService,
        capabilities: tuple[AgentCapabilityContract, ...],
        deployment: DeploymentCatalog,
        *,
        source: TaskInputValueSource,
    ) -> None:
        self._registry, self._artifacts, self._deployment = registry, artifacts, deployment
        self._source = source
        self._contracts = {(c.binding.kind, c.binding.binding_id): c for c in capabilities}
        if len(self._contracts) != len(capabilities) or not capabilities:
            raise ValueError("Unique deployed input contracts required")

    async def validate(
        self,
        subject: AuthorizationSubject,
        target: TaskInputValueTarget,
        schema: TaskAgentInputRequestSchema,
        values: TaskAgentInputValues,
    ) -> NormalizedTaskAgentInput:
        if subject.actor_type is not ActorType.HUMAN:
            raise AuthorizationDenied("Task inputs require a human in the current Task tenant")
        return await self._bounded_validate(subject, target, schema, values)

    async def validate_for_cognition(
        self,
        subject: AuthorizationSubject,
        target: TaskInputValueTarget,
        schema: TaskAgentInputRequestSchema,
        values: TaskAgentInputValues,
    ) -> NormalizedTaskAgentInput:
        if subject.actor_type not in {ActorType.DIGITAL_EMPLOYEE, ActorType.SERVICE}:
            raise AuthorizationDenied("Cognition requires its current execution identity")
        return await self._bounded_validate(subject, target, schema, values)

    async def _bounded_validate(
        self,
        subject: AuthorizationSubject,
        target: TaskInputValueTarget,
        schema: TaskAgentInputRequestSchema,
        values: TaskAgentInputValues,
    ) -> NormalizedTaskAgentInput:
        try:
            async with asyncio.timeout(TASK_INPUT_VALIDATION_SECONDS):
                return await self._validate(subject, target, schema, values)
        except TimeoutError:
            raise TaskInputValidationUnavailable(
                "Current Task input sources could not be verified"
            ) from None

    async def _validate(
        self,
        subject: AuthorizationSubject,
        target: TaskInputValueTarget,
        schema: TaskAgentInputRequestSchema,
        values: TaskAgentInputValues,
    ) -> NormalizedTaskAgentInput:
        try:
            schema = TaskAgentInputRequestSchema.model_validate(schema.model_dump())
            values = TaskAgentInputValues.model_validate(values.model_dump())
        except ValueError:
            raise InvalidMutation("Task input descriptor or values are invalid") from None
        if subject.tenant_id != target.scope.tenant_id:
            raise AuthorizationDenied("Task inputs require an identity in the current Task tenant")
        if (
            schema.scope != target.scope
            or schema.task_id != target.task_id
            or schema.release.object_id != target.employee_release_id
            or schema.baseline_input_digest != target.baseline_input_digest
        ):
            raise InvalidMutation("Task input descriptor belongs to another Task or baseline")
        required = {(r.step_key, r.parameter): r for r in schema.requirements}
        if {(v.step_key, v.parameter) for v in values.fields} != required.keys():
            raise InvalidMutation("Task input values must fill exactly the requested fields")
        await self._source.verify(target, schema)
        typed: list[TaskAgentInputValue] = []
        references: set[PayloadReference] = set()
        for value in values.fields:
            requirement = required[(value.step_key, value.parameter)]
            contract = await self._contract(subject, requirement.capability)
            model_field = contract.input_type.model_fields.get(value.parameter)
            if (
                model_field is None
                or requirement.input_schema_checksum != contract.binding.input_schema_checksum
                or payload_checksum(contract.input_type.model_json_schema())
                != requirement.input_schema_checksum
            ):
                raise InvalidMutation("Task input contract is unavailable or changed")
            adapter = TypeAdapter(model_field.rebuild_annotation())
            if payload_checksum(adapter.json_schema()) != requirement.parameter_schema_checksum:
                raise InvalidMutation("Task input field schema differs from the requested version")
            try:
                parsed = adapter.validate_json(value.value_json, strict=True)
            except ValidationError:
                raise InvalidMutation("Task input value violates its current typed field") from None
            typed.append(
                TaskAgentInputValue(
                    step_key=value.step_key,
                    parameter=value.parameter,
                    value_json=adapter.dump_json(parsed).decode(),
                )
            )
            references |= _payload_references(parsed)
        if len(references) > 32:
            raise InvalidMutation("Task input Artifact reference limit exceeded")
        for reference in sorted(references, key=_reference_key):
            await self._artifact(subject, target, reference, read=True)
        # These checks happen after source I/O; old read permission cannot be retained.
        for requirement in schema.requirements:
            await self._contract(subject, requirement.capability)
        for reference in sorted(references, key=_reference_key):
            await self._artifact(subject, target, reference, read=False)
        await self._source.verify(target, schema)
        return NormalizedTaskAgentInput(
            TaskAgentInputValues(fields=tuple(typed)), tuple(sorted(references, key=_reference_key))
        )

    async def _contract(
        self, subject: AuthorizationSubject, reference: AssetVersionContract
    ) -> AgentCapabilityContract:
        kind = AssetKind(reference.kind)
        record = await self._registry.get_object(subject, kind, reference.object_id)
        version = await self._registry.get_version(
            subject, kind, reference.object_id, reference.version
        )
        binding = version.definition.binding
        contract = self._contracts.get((kind, binding.binding_id))
        try:
            deployed = self._deployment.lookup(kind, binding.binding_id)
        except DependencyResolutionError:
            raise InvalidMutation("Task input handler is unavailable") from None
        if (
            record.status != "active"
            or version.reference != asset_reference_from_contract(reference)
            or payload_checksum(version.snapshot_payload()) != reference.checksum
            or contract is None
            or contract.binding != binding
            or deployed != binding
        ):
            raise InvalidMutation("Task input capability is not the exact active deployed version")
        return contract

    async def _artifact(
        self,
        subject: AuthorizationSubject,
        target: TaskInputValueTarget,
        reference: PayloadReference,
        *,
        read: bool,
    ) -> None:
        artifact = await self._artifacts.get_artifact(subject, reference.artifact_id)
        if artifact.status != "active" or (
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
        ) != (
            target.scope.tenant_id,
            target.scope.organization_id,
            target.scope.workspace_id,
        ):
            raise InvalidMutation("Task input Artifact is not active in the exact Task scope")
        versions = await self._artifacts.list_versions(subject, reference.artifact_id)
        if not any(
            v.version == reference.artifact_version
            and v.checksum == reference.checksum
            and v.storage_status == "available"
            and v.scan_status in {"not_scanned", "clean"}
            and 0 < v.size_bytes <= 65536
            for v in versions
        ):
            raise InvalidMutation("Task input Artifact version is unavailable or not readable")
        if read:
            value = await self._artifacts.download(
                subject, reference.artifact_id, reference.artifact_version
            )
            if (
                value.size_bytes > 65536
                or value.size_bytes != len(value.content)
                or value.checksum != reference.checksum
                or hashlib.sha256(value.content).hexdigest() != reference.checksum
            ):
                raise InvalidMutation("Task input Artifact bytes differ from the fixed reference")


def _reference_key(reference: PayloadReference) -> tuple[str, int, str]:
    return str(reference.artifact_id), reference.artifact_version, reference.checksum
