"""Transactional M1 access-role, policy, and assignment persistence."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    ScopeType,
    VersionConflict,
)
from gridcrew_application.access_control import (
    AccessRoleRecord,
    PermissionPolicyRecord,
    PolicyReferenceRecord,
    PolicyVersionRecord,
    RoleAssignmentRecord,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import (
    AccessRole,
    Organization,
    PermissionPolicy,
    PermissionPolicyVersion,
    RoleAssignment,
    RolePolicyBinding,
    TenantMembership,
    Workspace,
)


class SqlAccessControlStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlAccessControlStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def list_roles(self, tenant_id: UUID) -> tuple[AccessRoleRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(AccessRole)
                    .where(AccessRole.tenant_id == tenant_id)
                    .order_by(AccessRole.business_key, AccessRole.id)
                )
            ).all()
            return tuple([await _role_record(session, model) for model in models])

    async def get_role(self, tenant_id: UUID, role_id: UUID) -> AccessRoleRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(AccessRole).where(
                    AccessRole.tenant_id == tenant_id,
                    AccessRole.id == role_id,
                )
            )
            return await _role_record(session, model) if model else None

    async def resolve_policy_versions(
        self, tenant_id: UUID, references: tuple[PolicyReferenceRecord, ...]
    ) -> tuple[PolicyVersionRecord, ...] | None:
        async with self._session_factory() as session:
            resolved: list[PolicyVersionRecord] = []
            for reference in references:
                model = await session.scalar(
                    select(PermissionPolicyVersion).where(
                        PermissionPolicyVersion.tenant_id == tenant_id,
                        PermissionPolicyVersion.policy_id == reference.policy_id,
                        PermissionPolicyVersion.version == reference.policy_version,
                    )
                )
                if model is None:
                    return None
                resolved.append(_policy_version_record(model))
            return tuple(resolved)

    async def create_role(
        self,
        *,
        context: ActorContext,
        business_key: str,
        name: str,
        policy_bindings: tuple[PolicyReferenceRecord, ...],
        metadata: MutationMetadata,
    ) -> AccessRoleRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "access_role")
                if replay is not None:
                    return _role_from_payload(replay)
                model = AccessRole(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    business_key=business_key,
                    name=name,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                session.add_all(
                    [
                        RolePolicyBinding(
                            tenant_id=context.tenant_id,
                            role_id=model.id,
                            policy_id=reference.policy_id,
                            policy_version=reference.policy_version,
                            created_by=context.principal_id,
                        )
                        for reference in policy_bindings
                    ]
                )
                await session.flush()
                result = _role_model_record(model, policy_bindings)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="access_role",
                    object_id=result.id,
                    object_version=result.version,
                    result=_role_payload(result),
                    before=None,
                    organization_id=None,
                    workspace_id=None,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("access role conflicts with persisted facts") from error

    async def update_role(
        self,
        *,
        context: ActorContext,
        role_id: UUID,
        expected_version: int,
        name: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> AccessRoleRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "access_role")
                if replay is not None:
                    return _role_from_payload(replay)
                model = await session.scalar(
                    select(AccessRole)
                    .where(
                        AccessRole.tenant_id == context.tenant_id,
                        AccessRole.id == role_id,
                    )
                    .with_for_update()
                )
                if model is None:
                    raise ResourceNotFound("access role not found")
                bindings = await _role_policy_references(session, context.tenant_id, role_id)
                if model.version != expected_version:
                    raise VersionConflict("access role version does not match")
                before = _role_payload(_role_model_record(model, bindings))
                if name is not None:
                    model.name = name
                if status is not None:
                    model.status = status
                model.updated_by = context.principal_id
                await session.flush()
                result = _role_model_record(model, bindings)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="access_role",
                    object_id=result.id,
                    object_version=result.version,
                    result=_role_payload(result),
                    before=before,
                    organization_id=None,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("access role version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("access role conflicts with persisted facts") from error

    async def list_policies(self, tenant_id: UUID) -> tuple[PermissionPolicyRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(PermissionPolicy)
                    .where(
                        PermissionPolicy.tenant_id == tenant_id,
                        PermissionPolicy.current_version.is_not(None),
                    )
                    .order_by(PermissionPolicy.business_key, PermissionPolicy.id)
                )
            ).all()
            return tuple(_policy_record(model) for model in models)

    async def get_policy(self, tenant_id: UUID, policy_id: UUID) -> PermissionPolicyRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(PermissionPolicy).where(
                    PermissionPolicy.tenant_id == tenant_id,
                    PermissionPolicy.id == policy_id,
                    PermissionPolicy.current_version.is_not(None),
                )
            )
            return _policy_record(model) if model else None

    async def list_policy_versions(
        self, tenant_id: UUID, policy_id: UUID
    ) -> tuple[PolicyVersionRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(PermissionPolicyVersion)
                    .where(
                        PermissionPolicyVersion.tenant_id == tenant_id,
                        PermissionPolicyVersion.policy_id == policy_id,
                    )
                    .order_by(PermissionPolicyVersion.version)
                )
            ).all()
            return tuple(_policy_version_record(model) for model in models)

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
    ) -> tuple[PermissionPolicyRecord, PolicyVersionRecord]:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "permission_policy")
                if replay is not None:
                    return _policy_create_from_payload(replay)
                policy = PermissionPolicy(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    business_key=business_key,
                    current_version=None,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(policy)
                await session.flush()
                version = PermissionPolicyVersion(
                    tenant_id=context.tenant_id,
                    policy_id=policy.id,
                    version=1,
                    effect=effect,
                    actions=list(actions),
                    conditions=dict(conditions),
                    schema_version=schema_version,
                    checksum=checksum,
                    created_by=context.principal_id,
                )
                session.add(version)
                await session.flush()
                policy.current_version = 1
                policy.updated_by = context.principal_id
                await session.flush()
                policy_record = _policy_record(policy)
                version_record = _policy_version_record(version)
                result = _policy_create_payload(policy_record, version_record)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="permission_policy",
                    object_id=policy_record.id,
                    object_version=version_record.version,
                    result=result,
                    before=None,
                    organization_id=None,
                    workspace_id=None,
                )
                return policy_record, version_record
        except IntegrityError as error:
            raise ResourceConflict("permission policy conflicts with persisted facts") from error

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
    ) -> PolicyVersionRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "permission_policy")
                if replay is not None:
                    return _policy_version_from_payload(replay)
                policy = await session.scalar(
                    select(PermissionPolicy)
                    .where(
                        PermissionPolicy.tenant_id == context.tenant_id,
                        PermissionPolicy.id == policy_id,
                    )
                    .with_for_update()
                )
                if policy is None or policy.current_version is None:
                    raise ResourceNotFound("permission policy not found")
                if policy.current_version != expected_current_version:
                    raise VersionConflict("permission policy current version does not match")
                before = _policy_payload(_policy_record(policy))
                next_version = expected_current_version + 1
                version = PermissionPolicyVersion(
                    tenant_id=context.tenant_id,
                    policy_id=policy.id,
                    version=next_version,
                    effect=effect,
                    actions=list(actions),
                    conditions=dict(conditions),
                    schema_version=schema_version,
                    checksum=checksum,
                    created_by=context.principal_id,
                )
                session.add(version)
                await session.flush()
                policy.current_version = next_version
                policy.updated_by = context.principal_id
                await session.flush()
                result = _policy_version_record(version)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="permission_policy",
                    object_id=policy.id,
                    object_version=result.version,
                    result=_policy_version_payload(result),
                    before=before,
                    organization_id=None,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("permission policy current version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("permission policy conflicts with persisted facts") from error

    async def list_role_assignments(self, tenant_id: UUID) -> tuple[RoleAssignmentRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(RoleAssignment)
                    .where(RoleAssignment.tenant_id == tenant_id)
                    .order_by(RoleAssignment.principal_id, RoleAssignment.id)
                )
            ).all()
            return tuple(_assignment_record(model) for model in models)

    async def get_role_assignment(
        self, tenant_id: UUID, assignment_id: UUID
    ) -> RoleAssignmentRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(RoleAssignment).where(
                    RoleAssignment.tenant_id == tenant_id,
                    RoleAssignment.id == assignment_id,
                )
            )
            return _assignment_record(model) if model else None

    async def principal_is_active(self, tenant_id: UUID, principal_id: UUID) -> bool:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(TenantMembership.id).where(
                    TenantMembership.tenant_id == tenant_id,
                    TenantMembership.principal_id == principal_id,
                    TenantMembership.status == "active",
                )
            )
            return value is not None

    async def scope_exists(
        self,
        tenant_id: UUID,
        scope_type: ScopeType,
        organization_id: UUID | None,
        workspace_id: UUID | None,
    ) -> bool:
        if scope_type is ScopeType.TENANT:
            return True
        async with self._session_factory() as session:
            if scope_type is ScopeType.ORGANIZATION:
                value = await session.scalar(
                    select(Organization.id).where(
                        Organization.tenant_id == tenant_id,
                        Organization.id == organization_id,
                    )
                )
            else:
                value = await session.scalar(
                    select(Workspace.id).where(
                        Workspace.tenant_id == tenant_id,
                        Workspace.id == workspace_id,
                    )
                )
            return value is not None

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
    ) -> RoleAssignmentRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "role_assignment")
                if replay is not None:
                    return _assignment_from_payload(replay)
                model = RoleAssignment(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    principal_id=principal_id,
                    role_id=role_id,
                    scope_type=scope_type.value,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                result = _assignment_record(model)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="role_assignment",
                    object_id=result.id,
                    object_version=result.version,
                    result=_assignment_payload(result),
                    before=None,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("role assignment conflicts with persisted facts") from error

    async def update_role_assignment(
        self,
        *,
        context: ActorContext,
        assignment_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> RoleAssignmentRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "role_assignment")
                if replay is not None:
                    return _assignment_from_payload(replay)
                model = await session.scalar(
                    select(RoleAssignment)
                    .where(
                        RoleAssignment.tenant_id == context.tenant_id,
                        RoleAssignment.id == assignment_id,
                    )
                    .with_for_update()
                )
                if model is None:
                    raise ResourceNotFound("role assignment not found")
                if model.version != expected_version:
                    raise VersionConflict("role assignment version does not match")
                before = _assignment_payload(_assignment_record(model))
                model.status = status
                model.updated_by = context.principal_id
                await session.flush()
                result = _assignment_record(model)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="role_assignment",
                    object_id=result.id,
                    object_version=result.version,
                    result=_assignment_payload(result),
                    before=before,
                    organization_id=result.organization_id,
                    workspace_id=result.workspace_id,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("role assignment version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("role assignment conflicts with persisted facts") from error


async def _role_record(session: AsyncSession, model: AccessRole) -> AccessRoleRecord:
    return _role_model_record(
        model, await _role_policy_references(session, model.tenant_id, model.id)
    )


async def _role_policy_references(
    session: AsyncSession, tenant_id: UUID, role_id: UUID
) -> tuple[PolicyReferenceRecord, ...]:
    rows = (
        await session.execute(
            select(RolePolicyBinding.policy_id, RolePolicyBinding.policy_version)
            .where(
                RolePolicyBinding.tenant_id == tenant_id,
                RolePolicyBinding.role_id == role_id,
            )
            .order_by(RolePolicyBinding.policy_id, RolePolicyBinding.policy_version)
        )
    ).all()
    return tuple(PolicyReferenceRecord(row.policy_id, row.policy_version) for row in rows)


def _role_model_record(
    model: AccessRole, bindings: tuple[PolicyReferenceRecord, ...]
) -> AccessRoleRecord:
    return AccessRoleRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        business_key=model.business_key,
        name=model.name,
        status=model.status,
        version=model.version,
        policy_bindings=bindings,
    )


def _policy_record(model: PermissionPolicy) -> PermissionPolicyRecord:
    if model.current_version is None:
        raise ResourceConflict("permission policy has no current version")
    return PermissionPolicyRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        business_key=model.business_key,
        current_version=model.current_version,
    )


def _policy_version_record(model: PermissionPolicyVersion) -> PolicyVersionRecord:
    return PolicyVersionRecord(
        policy_id=model.policy_id,
        version=model.version,
        effect=model.effect,
        actions=tuple(action for action in model.actions if isinstance(action, str)),
        conditions=model.conditions,
        schema_version=model.schema_version,
        checksum=model.checksum,
    )


def _assignment_record(model: RoleAssignment) -> RoleAssignmentRecord:
    return RoleAssignmentRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        principal_id=model.principal_id,
        role_id=model.role_id,
        scope_type=model.scope_type,
        organization_id=model.organization_id,
        workspace_id=model.workspace_id,
        status=model.status,
        version=model.version,
    )


def _role_payload(record: AccessRoleRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "business_key": record.business_key,
        "name": record.name,
        "status": record.status,
        "version": record.version,
        "policy_bindings": [
            {"policy_id": str(item.policy_id), "policy_version": item.policy_version}
            for item in record.policy_bindings
        ],
    }


def _policy_payload(record: PermissionPolicyRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "business_key": record.business_key,
        "current_version": record.current_version,
    }


def _policy_version_payload(record: PolicyVersionRecord) -> dict[str, object]:
    return {
        "policy_id": str(record.policy_id),
        "version": record.version,
        "effect": record.effect,
        "actions": list(record.actions),
        "conditions": dict(record.conditions),
        "schema_version": record.schema_version,
        "checksum": record.checksum,
    }


def _policy_create_payload(
    policy: PermissionPolicyRecord, version: PolicyVersionRecord
) -> dict[str, object]:
    return {"policy": _policy_payload(policy), "version": _policy_version_payload(version)}


def _assignment_payload(record: RoleAssignmentRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "principal_id": str(record.principal_id),
        "role_id": str(record.role_id),
        "scope_type": record.scope_type,
        "organization_id": str(record.organization_id) if record.organization_id else None,
        "workspace_id": str(record.workspace_id) if record.workspace_id else None,
        "status": record.status,
        "version": record.version,
    }


def _role_from_payload(payload: dict[str, object]) -> AccessRoleRecord:
    raw_bindings = cast(list[dict[str, object]], payload["policy_bindings"])
    return AccessRoleRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        business_key=str(payload["business_key"]),
        name=str(payload["name"]),
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
        policy_bindings=tuple(
            PolicyReferenceRecord(
                UUID(str(item["policy_id"])), int(cast(int, item["policy_version"]))
            )
            for item in raw_bindings
        ),
    )


def _policy_from_payload(payload: dict[str, object]) -> PermissionPolicyRecord:
    return PermissionPolicyRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        business_key=str(payload["business_key"]),
        current_version=int(cast(int, payload["current_version"])),
    )


def _policy_version_from_payload(payload: dict[str, object]) -> PolicyVersionRecord:
    return PolicyVersionRecord(
        policy_id=UUID(str(payload["policy_id"])),
        version=int(cast(int, payload["version"])),
        effect=str(payload["effect"]),
        actions=tuple(cast(list[str], payload["actions"])),
        conditions=cast(dict[str, object], payload["conditions"]),
        schema_version=int(cast(int, payload["schema_version"])),
        checksum=str(payload["checksum"]),
    )


def _policy_create_from_payload(
    payload: dict[str, object],
) -> tuple[PermissionPolicyRecord, PolicyVersionRecord]:
    return (
        _policy_from_payload(cast(dict[str, object], payload["policy"])),
        _policy_version_from_payload(cast(dict[str, object], payload["version"])),
    )


def _assignment_from_payload(payload: dict[str, object]) -> RoleAssignmentRecord:
    organization_id = payload["organization_id"]
    workspace_id = payload["workspace_id"]
    return RoleAssignmentRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        principal_id=UUID(str(payload["principal_id"])),
        role_id=UUID(str(payload["role_id"])),
        scope_type=str(payload["scope_type"]),
        organization_id=UUID(str(organization_id)) if organization_id else None,
        workspace_id=UUID(str(workspace_id)) if workspace_id else None,
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
    )
