"""Authorized M2 release and execution-fact use cases."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from gridcrew_application.authorization import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.platform import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidCursor,
    InvalidMutation,
    MutationMetadata,
    Page,
    ResourceNotFound,
    mutation_metadata,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    ResourceAttributes,
    evaluate,
)

BUILTIN_TASK_WORKFLOW = "DigitalEmployeeTaskWorkflow"
BUILTIN_TASK_WORKFLOW_BUILD = "gridcrew-m2-file-verifier-v1"
BUILTIN_TASK_CONTRACT_VERSION = 1
ACCEPTANCE_IMPORT_ENVIRONMENTS = frozenset({"development", "test"})


@dataclass(frozen=True, slots=True)
class EmployeeReleaseRecord:
    id: UUID
    tenant_id: UUID
    employee_id: UUID
    organization_id: UUID
    owner_principal_id: UUID
    release_version: int
    workflow_type: str
    workflow_build_id: str
    workflow_contract_version: int
    input_schema: Mapping[str, object]
    output_schema: Mapping[str, object]
    policy_references: tuple[str, ...]
    dependency_manifest: Mapping[str, object]
    checksum: str
    source_kind: str
    status: str


class ExecutionFactStore(Protocol):
    async def list_employee_releases(
        self, tenant_id: UUID
    ) -> tuple[EmployeeReleaseRecord, ...]: ...

    async def get_employee_release(
        self, tenant_id: UUID, release_id: UUID
    ) -> EmployeeReleaseRecord | None: ...

    async def import_acceptance_release(
        self,
        *,
        context: ActorContext,
        employee_id: UUID,
        release_version: int,
        workflow_type: str,
        workflow_build_id: str,
        workflow_contract_version: int,
        input_schema: Mapping[str, object],
        output_schema: Mapping[str, object],
        policy_references: tuple[str, ...],
        dependency_manifest: Mapping[str, object],
        snapshot: Mapping[str, object],
        checksum: str,
        metadata: MutationMetadata,
    ) -> EmployeeReleaseRecord: ...


class ExecutionFactService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: ExecutionFactStore,
        *,
        environment: str,
    ) -> None:
        self._authorization = authorization
        self._store = store
        self._environment = environment

    async def list_employee_releases(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[EmployeeReleaseRecord]:
        snapshot = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None:
            raise AuthorizationDenied("the requested action is not allowed")
        records = await self._store.list_employee_releases(subject.tenant_id)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.EMPLOYEE_RELEASE_READ.value,
                    resource_type="employee_release",
                    resource_id=record.id,
                    scope=ResourceScope(
                        subject.tenant_id,
                        organization_id=record.organization_id,
                    ),
                ),
                ResourceAttributes(
                    owner_principal_id=record.owner_principal_id,
                    status=record.status,
                ),
            ).allowed
        )
        return _page(
            visible,
            limit=limit,
            cursor=cursor,
            key=lambda item: (f"{item.employee_id}:{item.release_version:010d}", item.id),
        )

    async def get_employee_release(
        self, subject: AuthorizationSubject, release_id: UUID
    ) -> EmployeeReleaseRecord:
        record = await self._store.get_employee_release(subject.tenant_id, release_id)
        if record is None:
            raise ResourceNotFound("employee release not found")
        await self._require(
            subject,
            Action.EMPLOYEE_RELEASE_READ,
            "employee_release",
            record.id,
            scope=ResourceScope(
                subject.tenant_id,
                organization_id=record.organization_id,
            ),
            resource=ResourceAttributes(
                owner_principal_id=record.owner_principal_id,
                status=record.status,
            ),
        )
        return record

    async def import_acceptance_release(
        self,
        subject: AuthorizationSubject,
        *,
        employee_id: UUID,
        release_version: int,
        policy_references: Sequence[str],
        reason: str,
        idempotency_key: str,
    ) -> EmployeeReleaseRecord:
        if self._environment not in ACCEPTANCE_IMPORT_ENVIRONMENTS:
            raise AuthorizationDenied("acceptance release import is disabled in this environment")
        if release_version < 1:
            raise InvalidMutation("release_version must be at least 1")
        normalized_reason = reason.strip()
        if not normalized_reason or len(normalized_reason) > 512:
            raise InvalidMutation("reason must be non-blank and at most 512 characters")
        normalized_policies = tuple(sorted({item.strip() for item in policy_references}))
        if (
            not normalized_policies
            or len(normalized_policies) > 32
            or any(not item or len(item) > 128 for item in normalized_policies)
        ):
            raise InvalidMutation("policy_references require 1-32 unique references")
        for reference in normalized_policies:
            _validate_policy_reference(reference)

        context, decision = await self._require(
            subject,
            Action.EMPLOYEE_RELEASE_IMPORT_ACCEPTANCE,
            "digital_employee",
            employee_id,
        )
        input_schema: Mapping[str, object] = {
            "schema_version": 1,
            "type": "object",
            "required": ["artifact_id", "artifact_version", "expected_checksum"],
            "properties": {
                "artifact_id": {"type": "string", "format": "uuid"},
                "artifact_version": {"type": "integer", "minimum": 1},
                "expected_checksum": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "require_approval": {"type": "boolean"},
            },
            "additionalProperties": False,
        }
        output_schema: Mapping[str, object] = {
            "schema_version": 1,
            "type": "object",
            "required": ["source_checksum", "byte_count", "content_summary"],
            "properties": {
                "source_checksum": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "byte_count": {"type": "integer", "minimum": 1},
                "content_summary": {"type": "object"},
            },
            "additionalProperties": False,
        }
        dependency_manifest: Mapping[str, object] = {
            "schema_version": 1,
            "skills": [],
            "models": [],
            "tools": [],
            "connectors": [],
            "status": "not_applicable",
        }
        snapshot: Mapping[str, object] = {
            "schema_version": 1,
            "employee_id": str(employee_id),
            "release_version": release_version,
            "workflow": {
                "type": BUILTIN_TASK_WORKFLOW,
                "build_id": BUILTIN_TASK_WORKFLOW_BUILD,
                "contract_version": BUILTIN_TASK_CONTRACT_VERSION,
            },
            "input_schema": input_schema,
            "output_schema": output_schema,
            "policy_references": normalized_policies,
            "dependency_manifest": dependency_manifest,
            "source_kind": "acceptance_import",
        }
        encoded = json.dumps(snapshot, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        checksum = hashlib.sha256(encoded.encode()).hexdigest()
        return await self._store.import_acceptance_release(
            context=context,
            employee_id=employee_id,
            release_version=release_version,
            workflow_type=BUILTIN_TASK_WORKFLOW,
            workflow_build_id=BUILTIN_TASK_WORKFLOW_BUILD,
            workflow_contract_version=BUILTIN_TASK_CONTRACT_VERSION,
            input_schema=input_schema,
            output_schema=output_schema,
            policy_references=normalized_policies,
            dependency_manifest=dependency_manifest,
            snapshot=snapshot,
            checksum=checksum,
            metadata=mutation_metadata(
                context,
                decision,
                Action.EMPLOYEE_RELEASE_IMPORT_ACCEPTANCE,
                idempotency_key,
                {
                    "employee_id": employee_id,
                    "release_version": release_version,
                    "policy_references": normalized_policies,
                    "checksum": checksum,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        resource_type: str,
        resource_id: UUID | None,
        scope: ResourceScope | None = None,
        resource: ResourceAttributes | None = None,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=action.value,
                resource_type=resource_type,
                resource_id=resource_id,
                scope=scope or ResourceScope(subject.tenant_id),
            ),
            resource=resource,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return context, decision


def _page[RecordT](
    records: tuple[RecordT, ...],
    *,
    limit: int,
    cursor: str | None,
    key: Callable[[RecordT], tuple[str, UUID]],
) -> Page[RecordT]:
    if limit < 1 or limit > 100:
        raise InvalidCursor("limit must be between 1 and 100")
    ordered = tuple(sorted(records, key=key))
    start = 0
    if cursor is not None:
        try:
            padding = "=" * (-len(cursor) % 4)
            cursor_id = UUID(bytes=base64.urlsafe_b64decode(cursor + padding))
        except (TypeError, ValueError) as error:
            raise InvalidCursor("cursor is invalid") from error
        for index, record in enumerate(ordered):
            if key(record)[1] == cursor_id:
                start = index + 1
                break
        else:
            raise InvalidCursor("cursor is invalid for the authorized result set")
    items = ordered[start : start + limit]
    next_cursor = None
    if start + limit < len(ordered) and items:
        next_cursor = base64.urlsafe_b64encode(key(items[-1])[1].bytes).rstrip(b"=").decode()
    return Page(items=items, total=len(ordered), next_cursor=next_cursor)


def _validate_policy_reference(value: str) -> None:
    try:
        policy_id_text, version_text = value.rsplit(":", 1)
        policy_id = UUID(policy_id_text)
        version = int(version_text)
    except (TypeError, ValueError) as error:
        raise InvalidMutation("policy references must use '<uuid>:<version>'") from error
    if policy_id.int == 0 or version < 1:
        raise InvalidMutation("policy references require a real UUID and positive version")
