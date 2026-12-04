"""Authorized M2 Task creation and query use cases."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gridcrew_application.authorization import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.dispatch import WorkerBuildObservation
from gridcrew_application.execution import (
    BUILTIN_TASK_CONTRACT_VERSION,
    BUILTIN_TASK_WORKFLOW,
    BUILTIN_TASK_WORKFLOW_BUILD,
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

TASK_WORKFLOW_TASK_QUEUE = "gridcrew.execution.workflow.v1"
TASK_WORKFLOW_ID_PREFIX = "gc-task-v1"
TASK_DISPATCH_EXPIRY_SECONDS = 3600
TASK_RISK_LEVELS = frozenset({"low", "medium", "high", "critical"})


@dataclass(frozen=True, slots=True)
class TaskCreationSource:
    release_id: UUID
    employee_id: UUID
    organization_id: UUID
    workspace_id: UUID
    owner_principal_id: UUID
    release_checksum: str
    release_status: str
    release_source_kind: str
    workflow_type: str
    workflow_build_id: str
    workflow_contract_version: int
    artifact_id: UUID
    artifact_version: int
    artifact_checksum: str
    artifact_size_bytes: int
    artifact_media_type: str


@dataclass(frozen=True, slots=True)
class TaskInputRecord:
    artifact_id: UUID
    artifact_version: int
    input_role: str


@dataclass(frozen=True, slots=True)
class TaskDeliverableRecord:
    artifact_id: UUID
    artifact_version: int
    relation_type: str
    checksum: str
    evidence_id: UUID
    delivery_status: str = "delivered"
    compensation_operation_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class TaskProjectionRecord:
    state: str
    detail_code: str | None
    namespace: str
    workflow_id: str
    run_id: str
    run_generation: int
    run_sequence: int
    chain_sequence: int
    progress: int
    source: str
    observed_at: datetime
    synchronized_at: datetime
    sync_status: str


@dataclass(frozen=True, slots=True)
class TaskTimelineRecord:
    id: UUID
    task_id: UUID
    chain_sequence: int
    run_id: str
    run_generation: int
    run_sequence: int
    event_type: str
    source: str
    occurred_at: datetime
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class TaskRecord:
    id: UUID
    tenant_id: UUID
    business_key: str
    organization_id: UUID
    workspace_id: UUID
    requester_principal_id: UUID
    owner_principal_id: UUID
    employee_release_id: UUID
    goal: str
    risk_level: str
    input_manifest: dict[str, object]
    input_digest: str
    version: int
    created_at: datetime
    dispatch_id: UUID
    dispatch_status: str
    inputs: tuple[TaskInputRecord, ...]
    deliverables: tuple[TaskDeliverableRecord, ...]
    execution: TaskProjectionRecord | None


@dataclass(frozen=True, slots=True)
class WorkflowExecutionRunRecord:
    run_generation: int
    run_id: str
    parent_run_id: str | None
    worker_build_id: str
    started_at: datetime
    closed_at: datetime | None
    close_status: str | None
    worker_build_observations: tuple[WorkerBuildObservation, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkflowExecutionRecord:
    task_id: UUID
    namespace: str
    workflow_id: str
    workflow_type: str
    task_queue: str
    first_run_id: str
    current_run_id: str
    current_generation: int
    worker_build_id: str
    runs: tuple[WorkflowExecutionRunRecord, ...]
    workflow_build_id: str | None = None


class TaskStore(Protocol):
    async def resolve_creation_source(
        self,
        *,
        tenant_id: UUID,
        workspace_id: UUID,
        employee_release_id: UUID,
        artifact_id: UUID,
        artifact_version: int,
    ) -> TaskCreationSource | None: ...

    async def list_tasks(self, tenant_id: UUID) -> tuple[TaskRecord, ...]: ...

    async def get_task(self, tenant_id: UUID, task_id: UUID) -> TaskRecord | None: ...

    async def list_timeline(
        self, tenant_id: UUID, task_id: UUID, *, limit: int, cursor: str | None
    ) -> Page[TaskTimelineRecord]: ...

    async def get_execution(
        self, tenant_id: UUID, task_id: UUID
    ) -> WorkflowExecutionRecord | None: ...

    async def create_task(
        self,
        *,
        context: ActorContext,
        source: TaskCreationSource,
        business_key: str,
        goal: str,
        risk_level: str,
        input_manifest: dict[str, object],
        input_digest: str,
        metadata: MutationMetadata,
    ) -> TaskRecord: ...


class TaskService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: TaskStore,
        *,
        environment: str,
    ) -> None:
        self._authorization = authorization
        self._store = store
        self._environment = environment

    async def create_task(
        self,
        subject: AuthorizationSubject,
        *,
        business_key: str,
        workspace_id: UUID,
        employee_release_id: UUID,
        goal: str,
        risk_level: str,
        artifact_id: UUID,
        artifact_version: int,
        expected_checksum: str,
        require_approval: bool,
        approver_principal_id: UUID | None = None,
        escalation_principal_id: UUID | None = None,
        reason: str,
        idempotency_key: str,
    ) -> TaskRecord:
        normalized_business_key = _business_key(business_key)
        normalized_goal = _bounded_text(goal, "goal", 2000)
        normalized_reason = _bounded_text(reason, "reason", 512)
        if risk_level not in TASK_RISK_LEVELS:
            raise InvalidMutation("risk_level is invalid")
        if artifact_version < 1:
            raise InvalidMutation("artifact_version must be at least 1")
        checksum = _checksum(expected_checksum)
        if risk_level in {"high", "critical"} and not require_approval:
            raise InvalidMutation("high-risk tasks require approval before delivery")
        if require_approval and approver_principal_id is None:
            raise InvalidMutation("approval-gated tasks require an explicit approver")
        if not require_approval and (
            approver_principal_id is not None or escalation_principal_id is not None
        ):
            raise InvalidMutation("approval principals require an approval-gated task")
        if approver_principal_id == subject.principal_id:
            raise AuthorizationDenied("the requester cannot approve their own task")
        if escalation_principal_id is not None and escalation_principal_id in {
            subject.principal_id,
            approver_principal_id,
        }:
            raise AuthorizationDenied("the escalation principal must be independent")
        source = await self._store.resolve_creation_source(
            tenant_id=subject.tenant_id,
            workspace_id=workspace_id,
            employee_release_id=employee_release_id,
            artifact_id=artifact_id,
            artifact_version=artifact_version,
        )
        if source is None:
            raise ResourceNotFound("task input or employee release not found")
        _validate_source(source, environment=self._environment, expected_checksum=checksum)
        context, decision = await self._require(
            subject,
            Action.TASK_CREATE,
            "task",
            source.release_id,
            ResourceScope(
                subject.tenant_id,
                organization_id=source.organization_id,
                workspace_id=source.workspace_id,
            ),
            ResourceAttributes(
                owner_principal_id=source.owner_principal_id,
                status=source.release_status,
            ),
        )
        input_manifest: dict[str, object] = {
            "schema_version": 1,
            "artifact": {
                "id": str(source.artifact_id),
                "version": source.artifact_version,
                "expected_checksum": checksum,
                "size_bytes": source.artifact_size_bytes,
                "media_type": source.artifact_media_type,
            },
            "require_approval": require_approval,
        }
        if require_approval:
            input_manifest["approver_principal_id"] = str(approver_principal_id)
            if escalation_principal_id is not None:
                input_manifest["escalation_principal_id"] = str(escalation_principal_id)
        input_digest = _digest(input_manifest)
        return await self._store.create_task(
            context=context,
            source=source,
            business_key=normalized_business_key,
            goal=normalized_goal,
            risk_level=risk_level,
            input_manifest=input_manifest,
            input_digest=input_digest,
            metadata=mutation_metadata(
                context,
                decision,
                Action.TASK_CREATE,
                idempotency_key,
                {
                    "business_key": normalized_business_key,
                    "workspace_id": workspace_id,
                    "employee_release_id": employee_release_id,
                    "goal": normalized_goal,
                    "risk_level": risk_level,
                    "input_manifest": input_manifest,
                    "input_digest": input_digest,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def list_tasks(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[TaskRecord]:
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
        records = await self._store.list_tasks(subject.tenant_id)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.TASK_READ.value,
                    resource_type="task",
                    resource_id=record.id,
                    scope=_task_scope(record),
                ),
                ResourceAttributes(
                    owner_principal_id=record.owner_principal_id,
                    status=record.execution.state if record.execution else "pending",
                ),
            ).allowed
        )
        return _page(
            visible,
            limit=limit,
            cursor=cursor,
            key=lambda item: (item.business_key, item.id),
        )

    async def get_task(self, subject: AuthorizationSubject, task_id: UUID) -> TaskRecord:
        record = await self._task(subject, task_id)
        await self._require_task_read(subject, record)
        return record

    async def get_execution(
        self, subject: AuthorizationSubject, task_id: UUID
    ) -> WorkflowExecutionRecord:
        record = await self._task(subject, task_id)
        await self._require_task_read(subject, record)
        await self._require(
            subject,
            Action.EXECUTION_READ,
            "workflow_execution",
            task_id,
            _task_scope(record),
            ResourceAttributes(
                owner_principal_id=record.owner_principal_id,
                status=record.execution.state if record.execution else "pending",
            ),
        )
        execution = await self._store.get_execution(subject.tenant_id, task_id)
        if execution is None:
            raise ResourceNotFound("workflow execution has not been acknowledged")
        return execution

    async def list_timeline(
        self,
        subject: AuthorizationSubject,
        task_id: UUID,
        *,
        limit: int,
        cursor: str | None,
    ) -> Page[TaskTimelineRecord]:
        record = await self._task(subject, task_id)
        await self._require_task_read(subject, record)
        await self._require(
            subject,
            Action.EXECUTION_READ,
            "workflow_execution",
            task_id,
            _task_scope(record),
            ResourceAttributes(
                owner_principal_id=record.owner_principal_id,
                status=record.execution.state if record.execution else "pending",
            ),
        )
        return await self._store.list_timeline(
            subject.tenant_id, task_id, limit=limit, cursor=cursor
        )

    async def _task(self, subject: AuthorizationSubject, task_id: UUID) -> TaskRecord:
        record = await self._store.get_task(subject.tenant_id, task_id)
        if record is None:
            raise ResourceNotFound("task not found")
        return record

    async def _require_task_read(
        self, subject: AuthorizationSubject, record: TaskRecord
    ) -> tuple[ActorContext, AuthorizationDecision]:
        return await self._require(
            subject,
            Action.TASK_READ,
            "task",
            record.id,
            _task_scope(record),
            ResourceAttributes(
                owner_principal_id=record.owner_principal_id,
                status=record.execution.state if record.execution else "pending",
            ),
        )

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        resource_type: str,
        resource_id: UUID | None,
        scope: ResourceScope,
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
                scope=scope,
            ),
            resource=resource,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision


def task_workflow_id(tenant_id: UUID, task_id: UUID) -> str:
    return f"{TASK_WORKFLOW_ID_PREFIX}-{tenant_id.hex}-{task_id.hex}"


def _validate_source(
    source: TaskCreationSource, *, environment: str, expected_checksum: str
) -> None:
    if source.release_status != "executable":
        raise InvalidMutation("employee release is not executable")
    if source.release_source_kind != "acceptance_import":
        raise AuthorizationDenied(
            "assembly releases require an explicit qualified execution purpose"
        )
    if environment == "production" and source.release_source_kind == "acceptance_import":
        raise AuthorizationDenied("acceptance releases cannot start production tasks")
    if (
        source.workflow_type != BUILTIN_TASK_WORKFLOW
        or source.workflow_build_id != BUILTIN_TASK_WORKFLOW_BUILD
        or source.workflow_contract_version != BUILTIN_TASK_CONTRACT_VERSION
    ):
        raise InvalidMutation("employee release workflow is not compatible")
    if source.artifact_checksum != expected_checksum:
        raise InvalidMutation("expected checksum does not match the persisted artifact version")


def _business_key(value: str) -> str:
    if (
        not value
        or value != value.strip()
        or len(value) > 128
        or not value[0].isalnum()
        or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789-" for character in value)
    ):
        raise InvalidMutation("business_key must use lowercase letters, digits, and hyphens")
    return value


def _bounded_text(value: str, field: str, maximum: int) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > maximum or "\x00" in normalized:
        raise InvalidMutation(f"{field} must be non-blank and at most {maximum} characters")
    return normalized


def _checksum(value: str) -> str:
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(
        character not in "0123456789abcdef" for character in normalized
    ):
        raise InvalidMutation("expected_checksum must be a lowercase SHA-256 digest")
    return normalized


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _task_scope(record: TaskRecord) -> ResourceScope:
    return ResourceScope(
        record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
    )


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
