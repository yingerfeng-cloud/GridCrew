"""PostgreSQL adapter for M2 release and execution facts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    EmployeeReleaseRecord,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import (
    DigitalEmployee,
    EmployeeRelease,
    EmployeeReleasePolicyReference,
    PermissionPolicyVersion,
    Position,
    Principal,
    TenantMembership,
)


class SqlExecutionFactStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlExecutionFactStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def list_employee_releases(self, tenant_id: UUID) -> tuple[EmployeeReleaseRecord, ...]:
        async with self._session_factory() as session:
            releases = (
                await session.scalars(
                    select(EmployeeRelease)
                    .where(EmployeeRelease.tenant_id == tenant_id)
                    .order_by(
                        EmployeeRelease.digital_employee_id,
                        EmployeeRelease.release_version,
                        EmployeeRelease.id,
                    )
                )
            ).all()
            return tuple([await _release_record(session, release) for release in releases])

    async def get_employee_release(
        self, tenant_id: UUID, release_id: UUID
    ) -> EmployeeReleaseRecord | None:
        async with self._session_factory() as session:
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == tenant_id,
                    EmployeeRelease.id == release_id,
                )
            )
            return await _release_record(session, release) if release is not None else None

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
    ) -> EmployeeReleaseRecord:
        parsed_policies = tuple(_parse_policy_reference(item) for item in policy_references)
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "employee_release")
                if replay is not None:
                    return _record_from_payload(replay)
                employee, position = await _validate_employee(
                    session, context.tenant_id, employee_id
                )
                await _validate_policies(session, context.tenant_id, parsed_policies)
                release = EmployeeRelease(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    digital_employee_id=employee_id,
                    release_version=release_version,
                    workflow_type=workflow_type,
                    workflow_build_id=workflow_build_id,
                    workflow_contract_version=workflow_contract_version,
                    input_schema=dict(input_schema),
                    output_schema=dict(output_schema),
                    dependency_manifest=dict(dependency_manifest),
                    snapshot=dict(snapshot),
                    checksum=checksum,
                    source_kind="acceptance_import",
                    status="executable",
                    imported_by=context.principal_id,
                )
                session.add(release)
                await session.flush()
                for policy_id, policy_version in parsed_policies:
                    session.add(
                        EmployeeReleasePolicyReference(
                            tenant_id=context.tenant_id,
                            employee_release_id=release.id,
                            policy_id=policy_id,
                            policy_version=policy_version,
                        )
                    )
                await session.flush()
                record = _record(
                    release,
                    policy_references,
                    organization_id=position.organization_id,
                    owner_principal_id=employee.owner_principal_id,
                )
                payload = _record_payload(record)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="employee_release",
                    object_id=release.id,
                    object_version=release_version,
                    result=payload,
                    before=None,
                    organization_id=None,
                    workspace_id=None,
                )
                return record
        except IntegrityError as error:
            raise ResourceConflict("employee release conflicts with persisted facts") from error


def _parse_policy_reference(value: str) -> tuple[UUID, int]:
    try:
        policy_id_text, version_text = value.rsplit(":", 1)
        policy_id = UUID(policy_id_text)
        version = int(version_text)
    except (TypeError, ValueError) as error:
        raise InvalidMutation("policy references must use '<uuid>:<version>'") from error
    if policy_id.int == 0 or version < 1:
        raise InvalidMutation("policy references require a real UUID and positive version")
    return policy_id, version


async def _validate_employee(
    session: AsyncSession, tenant_id: UUID, employee_id: UUID
) -> tuple[DigitalEmployee, Position]:
    employee = await session.scalar(
        select(DigitalEmployee).where(
            DigitalEmployee.tenant_id == tenant_id,
            DigitalEmployee.id == employee_id,
            DigitalEmployee.status == "active",
            DigitalEmployee.active_release_id.is_(None),
        )
    )
    if employee is None:
        raise ResourceNotFound("digital employee not found or is not executable")
    position = await session.scalar(
        select(Position).where(
            Position.tenant_id == tenant_id,
            Position.id == employee.position_id,
            Position.status == "active",
        )
    )
    owner = await session.scalar(
        select(Principal)
        .join(TenantMembership, TenantMembership.principal_id == Principal.id)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.principal_id == employee.owner_principal_id,
            TenantMembership.status == "active",
            Principal.actor_type == "human",
            Principal.status == "active",
        )
    )
    if position is None or owner is None:
        raise ResourceNotFound("employee position or owner is not executable")
    return employee, position


async def _validate_policies(
    session: AsyncSession, tenant_id: UUID, references: tuple[tuple[UUID, int], ...]
) -> None:
    for policy_id, version in references:
        policy = await session.scalar(
            select(PermissionPolicyVersion).where(
                PermissionPolicyVersion.tenant_id == tenant_id,
                PermissionPolicyVersion.policy_id == policy_id,
                PermissionPolicyVersion.version == version,
            )
        )
        if policy is None:
            raise ResourceNotFound("permission policy version not found")


async def _release_record(session: AsyncSession, release: EmployeeRelease) -> EmployeeReleaseRecord:
    employee = await session.scalar(
        select(DigitalEmployee).where(
            DigitalEmployee.tenant_id == release.tenant_id,
            DigitalEmployee.id == release.digital_employee_id,
        )
    )
    if employee is None:
        raise ResourceNotFound("employee release references a missing employee")
    position = await session.scalar(
        select(Position).where(
            Position.tenant_id == release.tenant_id,
            Position.id == employee.position_id,
        )
    )
    if position is None:
        raise ResourceNotFound("employee release references a missing position")
    references = (
        await session.scalars(
            select(EmployeeReleasePolicyReference)
            .where(
                EmployeeReleasePolicyReference.tenant_id == release.tenant_id,
                EmployeeReleasePolicyReference.employee_release_id == release.id,
            )
            .order_by(
                EmployeeReleasePolicyReference.policy_id,
                EmployeeReleasePolicyReference.policy_version,
            )
        )
    ).all()
    return _record(
        release,
        tuple(f"{item.policy_id}:{item.policy_version}" for item in references),
        organization_id=position.organization_id,
        owner_principal_id=employee.owner_principal_id,
    )


def _record(
    release: EmployeeRelease,
    policy_references: tuple[str, ...],
    *,
    organization_id: UUID,
    owner_principal_id: UUID,
) -> EmployeeReleaseRecord:
    return EmployeeReleaseRecord(
        id=release.id,
        tenant_id=release.tenant_id,
        employee_id=release.digital_employee_id,
        organization_id=organization_id,
        owner_principal_id=owner_principal_id,
        release_version=release.release_version,
        workflow_type=release.workflow_type,
        workflow_build_id=release.workflow_build_id,
        workflow_contract_version=release.workflow_contract_version,
        input_schema=release.input_schema,
        output_schema=release.output_schema,
        policy_references=policy_references,
        dependency_manifest=release.dependency_manifest,
        checksum=release.checksum,
        source_kind=release.source_kind,
        status=release.status,
    )


def _record_payload(record: EmployeeReleaseRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "employee_id": str(record.employee_id),
        "organization_id": str(record.organization_id),
        "owner_principal_id": str(record.owner_principal_id),
        "release_version": record.release_version,
        "workflow_type": record.workflow_type,
        "workflow_build_id": record.workflow_build_id,
        "workflow_contract_version": record.workflow_contract_version,
        "input_schema": dict(record.input_schema),
        "output_schema": dict(record.output_schema),
        "policy_references": list(record.policy_references),
        "dependency_manifest": dict(record.dependency_manifest),
        "checksum": record.checksum,
        "source_kind": record.source_kind,
        "status": record.status,
    }


def _record_from_payload(payload: dict[str, object]) -> EmployeeReleaseRecord:
    return EmployeeReleaseRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        employee_id=UUID(str(payload["employee_id"])),
        organization_id=UUID(str(payload["organization_id"])),
        owner_principal_id=UUID(str(payload["owner_principal_id"])),
        release_version=int(cast(int, payload["release_version"])),
        workflow_type=str(payload["workflow_type"]),
        workflow_build_id=str(payload["workflow_build_id"]),
        workflow_contract_version=int(cast(int, payload["workflow_contract_version"])),
        input_schema=cast(dict[str, object], payload["input_schema"]),
        output_schema=cast(dict[str, object], payload["output_schema"]),
        policy_references=tuple(cast(list[str], payload["policy_references"])),
        dependency_manifest=cast(dict[str, object], payload["dependency_manifest"]),
        checksum=str(payload["checksum"]),
        source_kind=str(payload["source_kind"]),
        status=str(payload["status"]),
    )
