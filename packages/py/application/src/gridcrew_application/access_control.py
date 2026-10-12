"""Authorized M1 role, policy, and role-assignment use cases."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import NoReturn, Protocol
from uuid import UUID

from gridcrew_application.authorization import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
    ScopeType,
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
    ACTION_CATALOG,
    M3_AUTHORING_ACTIONS,
    Action,
    AuthorizationService,
    AuthorizationSnapshot,
    evaluate,
    policy_checksum,
    validate_policy_document,
)

SYSTEM_ROLE_KEYS = frozenset({"tenant_admin", "member", "audit_reader", "service_subject"})
SYSTEM_POLICY_KEYS = frozenset(f"{key}-baseline" for key in SYSTEM_ROLE_KEYS)
BASELINE_ROLE_ACTIONS = {
    "tenant_admin": tuple(sorted(ACTION_CATALOG - M3_AUTHORING_ACTIONS)),
    "member": tuple(
        sorted(
            {
                Action.TENANT_READ.value,
                Action.ORGANIZATION_READ.value,
                Action.WORKSPACE_READ.value,
                Action.POSITION_TEMPLATE_READ.value,
                Action.POSITION_READ.value,
                Action.DIGITAL_EMPLOYEE_READ.value,
                Action.EMPLOYEE_RELEASE_READ.value,
                Action.TASK_CREATE.value,
                Action.TASK_READ.value,
                Action.TASK_CANCEL.value,
                Action.EXECUTION_READ.value,
                Action.ARTIFACT_READ.value,
                Action.ARTIFACT_CREATE.value,
                Action.ARTIFACT_CREATE_VERSION.value,
                Action.ARTIFACT_DOWNLOAD.value,
                Action.EVIDENCE_READ.value,
                Action.EVIDENCE_CREATE.value,
                Action.ARTIFACT_EVIDENCE_LINK.value,
                Action.ARTIFACT_EVIDENCE_UNLINK.value,
            }
        )
    ),
    "audit_reader": tuple(
        sorted(
            {
                Action.TENANT_READ.value,
                Action.ORGANIZATION_READ.value,
                Action.WORKSPACE_READ.value,
                Action.EVIDENCE_READ.value,
                Action.AUDIT_READ.value,
            }
        )
    ),
    "service_subject": tuple(
        sorted(
            {
                Action.SYSTEM_DIAGNOSE.value,
                Action.ARTIFACT_READ.value,
                Action.ARTIFACT_CREATE.value,
                Action.ARTIFACT_CREATE_VERSION.value,
                Action.ARTIFACT_DOWNLOAD.value,
                Action.EVIDENCE_READ.value,
                Action.EVIDENCE_CREATE.value,
            }
        )
    ),
}
NON_DELEGABLE_ACTIONS = frozenset(
    {
        Action.ROLE_MANAGE.value,
        Action.POLICY_MANAGE.value,
        Action.ROLE_ASSIGNMENT_MANAGE.value,
    }
)


@dataclass(frozen=True, slots=True)
class PolicyReferenceRecord:
    policy_id: UUID
    policy_version: int


@dataclass(frozen=True, slots=True)
class PolicyVersionRecord:
    policy_id: UUID
    version: int
    effect: str
    actions: tuple[str, ...]
    conditions: Mapping[str, object]
    schema_version: int
    checksum: str


@dataclass(frozen=True, slots=True)
class PermissionPolicyRecord:
    id: UUID
    tenant_id: UUID
    business_key: str
    current_version: int


@dataclass(frozen=True, slots=True)
class AccessRoleRecord:
    id: UUID
    tenant_id: UUID
    business_key: str
    name: str
    status: str
    version: int
    policy_bindings: tuple[PolicyReferenceRecord, ...]


@dataclass(frozen=True, slots=True)
class RoleAssignmentRecord:
    id: UUID
    tenant_id: UUID
    principal_id: UUID
    role_id: UUID
    scope_type: str
    organization_id: UUID | None
    workspace_id: UUID | None
    status: str
    version: int


class AccessControlStore(Protocol):
    async def list_roles(self, tenant_id: UUID) -> tuple[AccessRoleRecord, ...]: ...

    async def get_role(self, tenant_id: UUID, role_id: UUID) -> AccessRoleRecord | None: ...

    async def resolve_policy_versions(
        self, tenant_id: UUID, references: tuple[PolicyReferenceRecord, ...]
    ) -> tuple[PolicyVersionRecord, ...] | None: ...

    async def create_role(
        self,
        *,
        context: ActorContext,
        business_key: str,
        name: str,
        policy_bindings: tuple[PolicyReferenceRecord, ...],
        metadata: MutationMetadata,
    ) -> AccessRoleRecord: ...

    async def update_role(
        self,
        *,
        context: ActorContext,
        role_id: UUID,
        expected_version: int,
        name: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> AccessRoleRecord: ...

    async def list_policies(self, tenant_id: UUID) -> tuple[PermissionPolicyRecord, ...]: ...

    async def get_policy(
        self, tenant_id: UUID, policy_id: UUID
    ) -> PermissionPolicyRecord | None: ...

    async def list_policy_versions(
        self, tenant_id: UUID, policy_id: UUID
    ) -> tuple[PolicyVersionRecord, ...]: ...

    async def create_policy(
        self,
        *,
        context: ActorContext,
        business_key: str,
        effect: str,
        actions: tuple[str, ...],
        conditions: Mapping[str, object],
        schema_version: int,
        checksum: str,
        metadata: MutationMetadata,
    ) -> tuple[PermissionPolicyRecord, PolicyVersionRecord]: ...

    async def create_policy_version(
        self,
        *,
        context: ActorContext,
        policy_id: UUID,
        expected_current_version: int,
        effect: str,
        actions: tuple[str, ...],
        conditions: Mapping[str, object],
        schema_version: int,
        checksum: str,
        metadata: MutationMetadata,
    ) -> PolicyVersionRecord: ...

    async def list_role_assignments(self, tenant_id: UUID) -> tuple[RoleAssignmentRecord, ...]: ...

    async def get_role_assignment(
        self, tenant_id: UUID, assignment_id: UUID
    ) -> RoleAssignmentRecord | None: ...

    async def principal_is_active(self, tenant_id: UUID, principal_id: UUID) -> bool: ...

    async def scope_exists(
        self,
        tenant_id: UUID,
        scope_type: ScopeType,
        organization_id: UUID | None,
        workspace_id: UUID | None,
    ) -> bool: ...

    async def create_role_assignment(
        self,
        *,
        context: ActorContext,
        principal_id: UUID,
        role_id: UUID,
        scope_type: ScopeType,
        organization_id: UUID | None,
        workspace_id: UUID | None,
        metadata: MutationMetadata,
    ) -> RoleAssignmentRecord: ...

    async def update_role_assignment(
        self,
        *,
        context: ActorContext,
        assignment_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> RoleAssignmentRecord: ...


class AccessControlService:
    def __init__(self, authorization: AuthorizationService, store: AccessControlStore) -> None:
        self._authorization = authorization
        self._store = store

    async def list_roles(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[AccessRoleRecord]:
        await self._require(
            subject,
            Action.ROLE_READ,
            "access_role",
            subject.tenant_id,
            _tenant_scope(subject),
        )
        records = await self._store.list_roles(subject.tenant_id)
        return _page(
            records, limit=limit, cursor=cursor, key=lambda item: (item.business_key, item.id)
        )

    async def get_role(self, subject: AuthorizationSubject, role_id: UUID) -> AccessRoleRecord:
        record = await self._role(subject, role_id)
        await self._require(
            subject, Action.ROLE_READ, "access_role", record.id, _tenant_scope(subject)
        )
        return record

    async def create_role(
        self,
        subject: AuthorizationSubject,
        *,
        business_key: str,
        name: str,
        policy_bindings: Sequence[PolicyReferenceRecord],
        reason: str,
        idempotency_key: str,
    ) -> AccessRoleRecord:
        _validate_key_name(business_key, name)
        normalized_reason = _reason(reason)
        references = tuple(policy_bindings)
        if not references or len(references) != len(set(references)):
            raise InvalidMutation("policy_bindings must be non-empty and unique")
        if business_key in SYSTEM_ROLE_KEYS:
            raise InvalidMutation("system role keys are reserved")
        context, decision = await self._require(
            subject,
            Action.ROLE_MANAGE,
            "access_role",
            subject.tenant_id,
            _tenant_scope(subject),
        )
        versions = await self._store.resolve_policy_versions(subject.tenant_id, references)
        if versions is None:
            raise ResourceNotFound("policy version not found")
        await self._assert_grant_subset(subject, context, versions, _tenant_scope(subject))
        return await self._store.create_role(
            context=context,
            business_key=business_key,
            name=name,
            policy_bindings=references,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ROLE_MANAGE,
                idempotency_key,
                {
                    "business_key": business_key,
                    "name": name,
                    "policy_bindings": [
                        {"policy_id": item.policy_id, "policy_version": item.policy_version}
                        for item in references
                    ],
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def update_role(
        self,
        subject: AuthorizationSubject,
        role_id: UUID,
        *,
        expected_version: int,
        name: str | None,
        status: str | None,
        reason: str,
        idempotency_key: str,
    ) -> AccessRoleRecord:
        _validate_update(expected_version, name, status)
        normalized_reason = _reason(reason)
        role = await self._role(subject, role_id)
        context, decision = await self._require(
            subject, Action.ROLE_MANAGE, "access_role", role.id, _tenant_scope(subject)
        )
        if role.business_key in SYSTEM_ROLE_KEYS:
            await self._reject(subject, context, "authorization:system_role_mutation_closed")
        return await self._store.update_role(
            context=context,
            role_id=role.id,
            expected_version=expected_version,
            name=name,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ROLE_MANAGE,
                idempotency_key,
                {
                    "role_id": role.id,
                    "expected_version": expected_version,
                    "name": name,
                    "status": status,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def list_policies(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[PermissionPolicyRecord]:
        await self._require(
            subject,
            Action.POLICY_READ,
            "permission_policy",
            subject.tenant_id,
            _tenant_scope(subject),
        )
        records = await self._store.list_policies(subject.tenant_id)
        return _page(
            records, limit=limit, cursor=cursor, key=lambda item: (item.business_key, item.id)
        )

    async def get_policy(
        self, subject: AuthorizationSubject, policy_id: UUID
    ) -> PermissionPolicyRecord:
        record = await self._policy(subject, policy_id)
        await self._require(
            subject, Action.POLICY_READ, "permission_policy", record.id, _tenant_scope(subject)
        )
        return record

    async def list_policy_versions(
        self, subject: AuthorizationSubject, policy_id: UUID
    ) -> tuple[PolicyVersionRecord, ...]:
        policy = await self._policy(subject, policy_id)
        await self._require(
            subject, Action.POLICY_READ, "permission_policy", policy.id, _tenant_scope(subject)
        )
        return await self._store.list_policy_versions(subject.tenant_id, policy.id)

    async def create_policy(
        self,
        subject: AuthorizationSubject,
        *,
        business_key: str,
        effect: str,
        actions: Sequence[str],
        conditions: Mapping[str, object],
        schema_version: int,
        reason: str,
        idempotency_key: str,
    ) -> tuple[PermissionPolicyRecord, PolicyVersionRecord]:
        _validate_business_key(business_key)
        normalized_reason = _reason(reason)
        if business_key in SYSTEM_POLICY_KEYS:
            raise InvalidMutation("system policy keys are reserved")
        normalized_actions, checksum = _policy_document(effect, actions, conditions, schema_version)
        context, decision = await self._require(
            subject,
            Action.POLICY_MANAGE,
            "permission_policy",
            subject.tenant_id,
            _tenant_scope(subject),
        )
        await self._assert_grant_subset(
            subject,
            context,
            (
                PolicyVersionRecord(
                    policy_id=UUID(int=0),
                    version=1,
                    effect=effect,
                    actions=normalized_actions,
                    conditions=dict(conditions),
                    schema_version=schema_version,
                    checksum=checksum,
                ),
            ),
            _tenant_scope(subject),
        )
        return await self._store.create_policy(
            context=context,
            business_key=business_key,
            effect=effect,
            actions=normalized_actions,
            conditions=dict(conditions),
            schema_version=schema_version,
            checksum=checksum,
            metadata=mutation_metadata(
                context,
                decision,
                Action.POLICY_MANAGE,
                idempotency_key,
                {
                    "business_key": business_key,
                    "effect": effect,
                    "actions": normalized_actions,
                    "conditions": dict(conditions),
                    "schema_version": schema_version,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def create_policy_version(
        self,
        subject: AuthorizationSubject,
        policy_id: UUID,
        *,
        expected_current_version: int,
        effect: str,
        actions: Sequence[str],
        conditions: Mapping[str, object],
        schema_version: int,
        reason: str,
        idempotency_key: str,
    ) -> PolicyVersionRecord:
        if expected_current_version < 1:
            raise InvalidMutation("expected_current_version must be at least 1")
        normalized_reason = _reason(reason)
        policy = await self._policy(subject, policy_id)
        normalized_actions, checksum = _policy_document(effect, actions, conditions, schema_version)
        context, decision = await self._require(
            subject,
            Action.POLICY_MANAGE,
            "permission_policy",
            policy.id,
            _tenant_scope(subject),
        )
        if policy.business_key in SYSTEM_POLICY_KEYS:
            await self._reject(subject, context, "authorization:system_policy_mutation_closed")
        await self._assert_grant_subset(
            subject,
            context,
            (
                PolicyVersionRecord(
                    policy_id=policy.id,
                    version=expected_current_version + 1,
                    effect=effect,
                    actions=normalized_actions,
                    conditions=dict(conditions),
                    schema_version=schema_version,
                    checksum=checksum,
                ),
            ),
            _tenant_scope(subject),
        )
        return await self._store.create_policy_version(
            context=context,
            policy_id=policy.id,
            expected_current_version=expected_current_version,
            effect=effect,
            actions=normalized_actions,
            conditions=dict(conditions),
            schema_version=schema_version,
            checksum=checksum,
            metadata=mutation_metadata(
                context,
                decision,
                Action.POLICY_MANAGE,
                idempotency_key,
                {
                    "policy_id": policy.id,
                    "expected_current_version": expected_current_version,
                    "effect": effect,
                    "actions": normalized_actions,
                    "conditions": dict(conditions),
                    "schema_version": schema_version,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def list_role_assignments(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[RoleAssignmentRecord]:
        snapshot = await self._list_snapshot(subject, Action.ROLE_ASSIGNMENT_READ)
        records = await self._store.list_role_assignments(subject.tenant_id)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.ROLE_ASSIGNMENT_READ.value,
                    resource_type="role_assignment",
                    resource_id=record.id,
                    scope=_assignment_scope(record),
                ),
            ).allowed
        )
        return _page(
            visible,
            limit=limit,
            cursor=cursor,
            key=lambda item: (str(item.principal_id), item.id),
        )

    async def get_role_assignment(
        self, subject: AuthorizationSubject, assignment_id: UUID
    ) -> RoleAssignmentRecord:
        record = await self._assignment(subject, assignment_id)
        await self._require(
            subject,
            Action.ROLE_ASSIGNMENT_READ,
            "role_assignment",
            record.id,
            _assignment_scope(record),
        )
        return record

    async def create_role_assignment(
        self,
        subject: AuthorizationSubject,
        *,
        principal_id: UUID,
        role_id: UUID,
        scope_type: str,
        organization_id: UUID | None,
        workspace_id: UUID | None,
        reason: str,
        idempotency_key: str,
    ) -> RoleAssignmentRecord:
        normalized_reason = _reason(reason)
        scope_kind, scope = _requested_scope(
            subject.tenant_id, scope_type, organization_id, workspace_id
        )
        if not await self._store.principal_is_active(subject.tenant_id, principal_id):
            raise ResourceNotFound("principal not found")
        if not await self._store.scope_exists(
            subject.tenant_id, scope_kind, organization_id, workspace_id
        ):
            raise ResourceNotFound("assignment scope not found")
        role = await self._role(subject, role_id)
        context, decision = await self._require(
            subject,
            Action.ROLE_ASSIGNMENT_MANAGE,
            "role_assignment",
            _scope_resource_id(scope),
            scope,
        )
        if principal_id == subject.principal_id:
            await self._reject(subject, context, "authorization:self_assignment_closed")
        if role.business_key == "tenant_admin":
            await self._reject(subject, context, "authorization:peer_admin_assignment_closed")
        versions = await self._store.resolve_policy_versions(
            subject.tenant_id, role.policy_bindings
        )
        if versions is None:
            await self._reject(subject, context, "authorization:role_policy_invalid")
        await self._assert_grant_subset(subject, context, versions, scope)
        return await self._store.create_role_assignment(
            context=context,
            principal_id=principal_id,
            role_id=role.id,
            scope_type=scope_kind,
            organization_id=organization_id,
            workspace_id=workspace_id,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ROLE_ASSIGNMENT_MANAGE,
                idempotency_key,
                {
                    "principal_id": principal_id,
                    "role_id": role.id,
                    "scope_type": scope_kind.value,
                    "organization_id": organization_id,
                    "workspace_id": workspace_id,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def update_role_assignment(
        self,
        subject: AuthorizationSubject,
        assignment_id: UUID,
        *,
        expected_version: int,
        status: str,
        reason: str,
        idempotency_key: str,
    ) -> RoleAssignmentRecord:
        if expected_version < 1 or status not in {"active", "disabled"}:
            raise InvalidMutation("expected_version and a valid status are required")
        normalized_reason = _reason(reason)
        assignment = await self._assignment(subject, assignment_id)
        role = await self._role(subject, assignment.role_id)
        scope = _assignment_scope(assignment)
        context, decision = await self._require(
            subject,
            Action.ROLE_ASSIGNMENT_MANAGE,
            "role_assignment",
            assignment.id,
            scope,
        )
        if assignment.principal_id == subject.principal_id:
            await self._reject(subject, context, "authorization:self_assignment_mutation_closed")
        if role.business_key == "tenant_admin":
            await self._reject(subject, context, "authorization:peer_admin_mutation_closed")
        if status == "active":
            versions = await self._store.resolve_policy_versions(
                subject.tenant_id, role.policy_bindings
            )
            if versions is None:
                await self._reject(subject, context, "authorization:role_policy_invalid")
            await self._assert_grant_subset(subject, context, versions, scope)
        return await self._store.update_role_assignment(
            context=context,
            assignment_id=assignment.id,
            expected_version=expected_version,
            status=status,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ROLE_ASSIGNMENT_MANAGE,
                idempotency_key,
                {
                    "assignment_id": assignment.id,
                    "expected_version": expected_version,
                    "status": status,
                    "reason": normalized_reason,
                },
                reason=normalized_reason,
            ),
        )

    async def _role(self, subject: AuthorizationSubject, role_id: UUID) -> AccessRoleRecord:
        record = await self._store.get_role(subject.tenant_id, role_id)
        if record is None:
            raise ResourceNotFound("access role not found")
        return record

    async def _policy(
        self, subject: AuthorizationSubject, policy_id: UUID
    ) -> PermissionPolicyRecord:
        record = await self._store.get_policy(subject.tenant_id, policy_id)
        if record is None:
            raise ResourceNotFound("permission policy not found")
        return record

    async def _assignment(
        self, subject: AuthorizationSubject, assignment_id: UUID
    ) -> RoleAssignmentRecord:
        record = await self._store.get_role_assignment(subject.tenant_id, assignment_id)
        if record is None:
            raise ResourceNotFound("role assignment not found")
        return record

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        resource_type: str,
        resource_id: UUID | None,
        scope: ResourceScope,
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
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return context, decision

    async def _list_snapshot(
        self, subject: AuthorizationSubject, action: Action
    ) -> AuthorizationSnapshot:
        snapshot, decision = await self._authorization.authorize_with_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=action.value,
                resource_type="role_assignment",
                resource_id=None,
                scope=_tenant_scope(subject),
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return snapshot

    async def _assert_grant_subset(
        self,
        subject: AuthorizationSubject,
        context: ActorContext,
        versions: tuple[PolicyVersionRecord, ...],
        scope: ResourceScope,
    ) -> None:
        actions = sorted(
            {
                action
                for version in versions
                if version.effect == "allow"
                for action in version.actions
            }
        )
        if NON_DELEGABLE_ACTIONS.intersection(actions):
            await self._reject(subject, context, "authorization:non_delegable_action")
        for action_value in actions:
            grant_context, decision = await self._authorization.authorize(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                request=AuthorizationRequest(
                    action=action_value,
                    resource_type="delegated_permission",
                    resource_id=_scope_resource_id(scope),
                    scope=scope,
                ),
                source_fingerprint=subject.source_fingerprint,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if grant_context is None or not decision.allowed:
                raise AuthorizationDenied("cannot grant an action or scope the actor does not hold")

    async def _reject(
        self, subject: AuthorizationSubject, context: ActorContext | None, category: str
    ) -> NoReturn:
        await self._authorization.record_denial(
            context=context,
            category=category,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        raise AuthorizationDenied("the requested permission change is closed")


def _policy_document(
    effect: str,
    actions: Sequence[str],
    conditions: Mapping[str, object],
    schema_version: int,
) -> tuple[tuple[str, ...], str]:
    normalized_actions = tuple(actions)
    try:
        validate_policy_document(
            effect=effect,
            actions=normalized_actions,
            conditions=conditions,
            schema_version=schema_version,
        )
        checksum = policy_checksum(
            effect=effect,
            actions=normalized_actions,
            conditions=conditions,
            schema_version=schema_version,
        )
    except (TypeError, ValueError) as error:
        raise InvalidMutation(str(error)) from error
    return normalized_actions, checksum


def _tenant_scope(subject: AuthorizationSubject) -> ResourceScope:
    return ResourceScope(subject.tenant_id)


def _assignment_scope(record: RoleAssignmentRecord) -> ResourceScope:
    return ResourceScope(
        record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
    )


def _requested_scope(
    tenant_id: UUID,
    scope_type: str,
    organization_id: UUID | None,
    workspace_id: UUID | None,
) -> tuple[ScopeType, ResourceScope]:
    try:
        kind = ScopeType(scope_type)
    except ValueError as error:
        raise InvalidMutation("scope_type is invalid") from error
    valid = (
        (kind is ScopeType.TENANT and organization_id is None and workspace_id is None)
        or (kind is ScopeType.ORGANIZATION and organization_id is not None and workspace_id is None)
        or (kind is ScopeType.WORKSPACE and organization_id is None and workspace_id is not None)
    )
    if not valid:
        raise InvalidMutation("scope fields do not match scope_type")
    return kind, ResourceScope(
        tenant_id, organization_id=organization_id, workspace_id=workspace_id
    )


def _scope_resource_id(scope: ResourceScope) -> UUID | None:
    return scope.workspace_id or scope.organization_id or scope.tenant_id


def _validate_business_key(value: str) -> None:
    if not value or value != value.strip() or len(value) > 128:
        raise InvalidMutation("business_key must be trimmed and at most 128 characters")


def _validate_key_name(business_key: str, name: str) -> None:
    _validate_business_key(business_key)
    if not name.strip() or len(name) > 256:
        raise InvalidMutation("name must be non-blank and at most 256 characters")


def _validate_update(expected_version: int, name: str | None, status: str | None) -> None:
    if expected_version < 1 or (name is None and status is None):
        raise InvalidMutation("expected_version and at least one mutable field are required")
    if name is not None and (not name.strip() or len(name) > 256):
        raise InvalidMutation("name must be non-blank and at most 256 characters")
    if status is not None and status not in {"active", "disabled"}:
        raise InvalidMutation("status must be active or disabled")


def _reason(value: str) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > 512:
        raise InvalidMutation("reason must be non-blank and at most 512 characters")
    return normalized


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
        cursor_id = _decode_cursor(cursor)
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


def _decode_cursor(value: str) -> UUID:
    try:
        padding = "=" * (-len(value) % 4)
        raw = base64.b64decode(value + padding, altchars=b"-_", validate=True)
        if len(raw) != 16:
            raise ValueError("wrong cursor length")
        return UUID(bytes=raw)
    except (TypeError, ValueError) as error:
        raise InvalidCursor("cursor is invalid") from error
