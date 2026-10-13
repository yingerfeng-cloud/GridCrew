"""Transactional M1 position and digital-employee persistence."""

from __future__ import annotations

from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    VersionConflict,
)
from gridcrew_application.workforce import (
    DigitalEmployeeRecord,
    PositionRecord,
    PositionTemplateRecord,
    PositionTemplateVersionRecord,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import (
    DigitalEmployee,
    Organization,
    Position,
    PositionTemplate,
    PositionTemplateVersion,
    Principal,
    TenantMembership,
)


class SqlWorkforceStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlWorkforceStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def list_templates(self, tenant_id: UUID) -> tuple[PositionTemplateRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(PositionTemplate)
                    .where(
                        PositionTemplate.tenant_id == tenant_id,
                        PositionTemplate.current_version.is_not(None),
                    )
                    .order_by(PositionTemplate.business_key, PositionTemplate.id)
                )
            ).all()
            return tuple(_template_record(model) for model in models)

    async def get_template(
        self, tenant_id: UUID, template_id: UUID
    ) -> PositionTemplateRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(PositionTemplate).where(
                    PositionTemplate.tenant_id == tenant_id,
                    PositionTemplate.id == template_id,
                    PositionTemplate.current_version.is_not(None),
                )
            )
            return _template_record(model) if model else None

    async def list_template_versions(
        self, tenant_id: UUID, template_id: UUID
    ) -> tuple[PositionTemplateVersionRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(PositionTemplateVersion)
                    .where(
                        PositionTemplateVersion.tenant_id == tenant_id,
                        PositionTemplateVersion.template_id == template_id,
                    )
                    .order_by(PositionTemplateVersion.version)
                )
            ).all()
            return tuple(_template_version_record(model) for model in models)

    async def get_template_version(
        self, tenant_id: UUID, template_id: UUID, version: int
    ) -> PositionTemplateVersionRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(PositionTemplateVersion).where(
                    PositionTemplateVersion.tenant_id == tenant_id,
                    PositionTemplateVersion.template_id == template_id,
                    PositionTemplateVersion.version == version,
                )
            )
            return _template_version_record(model) if model else None

    async def create_template(
        self,
        *,
        context: ActorContext,
        business_key: str,
        name: str,
        responsibilities: tuple[str, ...],
        schema_version: int,
        checksum: str,
        metadata: MutationMetadata,
    ) -> tuple[PositionTemplateRecord, PositionTemplateVersionRecord]:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "position_template")
                if replay is not None:
                    return _template_create_from_payload(replay)
                template = PositionTemplate(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    business_key=business_key,
                    current_version=None,
                    status="active",
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(template)
                await session.flush()
                version = PositionTemplateVersion(
                    tenant_id=context.tenant_id,
                    template_id=template.id,
                    version=1,
                    name=name,
                    responsibilities={"items": list(responsibilities)},
                    schema_version=schema_version,
                    checksum=checksum,
                    created_by=context.principal_id,
                )
                session.add(version)
                await session.flush()
                template.current_version = 1
                template.updated_by = context.principal_id
                await session.flush()
                template_record = _template_record(template)
                version_record = _template_version_record(version)
                result = _template_create_payload(template_record, version_record)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="position_template",
                    object_id=template.id,
                    object_version=1,
                    result=result,
                    before=None,
                    organization_id=None,
                    workspace_id=None,
                )
                return template_record, version_record
        except IntegrityError as error:
            raise ResourceConflict("position template conflicts with persisted facts") from error

    async def create_template_version(
        self,
        *,
        context: ActorContext,
        template_id: UUID,
        expected_current_version: int,
        name: str,
        responsibilities: tuple[str, ...],
        schema_version: int,
        checksum: str,
        metadata: MutationMetadata,
    ) -> PositionTemplateVersionRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "position_template")
                if replay is not None:
                    return _template_version_from_payload(replay)
                template = await session.scalar(
                    select(PositionTemplate)
                    .where(
                        PositionTemplate.tenant_id == context.tenant_id,
                        PositionTemplate.id == template_id,
                    )
                    .with_for_update()
                )
                if template is None or template.current_version is None:
                    raise ResourceNotFound("position template not found")
                if template.current_version != expected_current_version:
                    raise VersionConflict("position template current version does not match")
                before = _template_payload(_template_record(template))
                next_version = expected_current_version + 1
                version = PositionTemplateVersion(
                    tenant_id=context.tenant_id,
                    template_id=template.id,
                    version=next_version,
                    name=name,
                    responsibilities={"items": list(responsibilities)},
                    schema_version=schema_version,
                    checksum=checksum,
                    created_by=context.principal_id,
                )
                session.add(version)
                await session.flush()
                template.current_version = next_version
                template.updated_by = context.principal_id
                await session.flush()
                result = _template_version_record(version)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="position_template",
                    object_id=template.id,
                    object_version=next_version,
                    result=_template_version_payload(result),
                    before=before,
                    organization_id=None,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("position template current version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("position template conflicts with persisted facts") from error

    async def list_positions(self, tenant_id: UUID) -> tuple[PositionRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(Position)
                    .where(Position.tenant_id == tenant_id)
                    .order_by(Position.business_key, Position.id)
                )
            ).all()
            return tuple(_position_record(model) for model in models)

    async def get_position(self, tenant_id: UUID, position_id: UUID) -> PositionRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(Position).where(
                    Position.tenant_id == tenant_id,
                    Position.id == position_id,
                )
            )
            return _position_record(model) if model else None

    async def organization_exists(self, tenant_id: UUID, organization_id: UUID) -> bool:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(Organization.id).where(
                    Organization.tenant_id == tenant_id,
                    Organization.id == organization_id,
                )
            )
            return value is not None

    async def create_position(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        template_id: UUID,
        template_version: int,
        business_key: str,
        metadata: MutationMetadata,
    ) -> PositionRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "position")
                if replay is not None:
                    return _position_from_payload(replay)
                model = Position(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    organization_id=organization_id,
                    template_id=template_id,
                    template_version=template_version,
                    business_key=business_key,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                result = _position_record(model)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="position",
                    object_id=result.id,
                    object_version=result.version,
                    result=_position_payload(result),
                    before=None,
                    organization_id=organization_id,
                    workspace_id=None,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("position conflicts with persisted facts") from error

    async def update_position(
        self,
        *,
        context: ActorContext,
        position_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> PositionRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "position")
                if replay is not None:
                    return _position_from_payload(replay)
                model = await session.scalar(
                    select(Position)
                    .where(
                        Position.tenant_id == context.tenant_id,
                        Position.id == position_id,
                    )
                    .with_for_update()
                )
                if model is None:
                    raise ResourceNotFound("position not found")
                if model.version != expected_version:
                    raise VersionConflict("position version does not match")
                before = _position_payload(_position_record(model))
                model.status = status
                model.updated_by = context.principal_id
                await session.flush()
                result = _position_record(model)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="position",
                    object_id=result.id,
                    object_version=result.version,
                    result=_position_payload(result),
                    before=before,
                    organization_id=result.organization_id,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("position version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("position conflicts with persisted facts") from error

    async def list_digital_employees(self, tenant_id: UUID) -> tuple[DigitalEmployeeRecord, ...]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(DigitalEmployee, Principal, Position.organization_id)
                    .join(Principal, Principal.id == DigitalEmployee.principal_id)
                    .join(
                        Position,
                        (Position.tenant_id == DigitalEmployee.tenant_id)
                        & (Position.id == DigitalEmployee.position_id),
                    )
                    .where(DigitalEmployee.tenant_id == tenant_id)
                    .order_by(DigitalEmployee.business_key, DigitalEmployee.id)
                )
            ).all()
            return tuple(_employee_record(*row) for row in rows)

    async def get_digital_employee(
        self, tenant_id: UUID, employee_id: UUID
    ) -> DigitalEmployeeRecord | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(DigitalEmployee, Principal, Position.organization_id)
                    .join(Principal, Principal.id == DigitalEmployee.principal_id)
                    .join(
                        Position,
                        (Position.tenant_id == DigitalEmployee.tenant_id)
                        & (Position.id == DigitalEmployee.position_id),
                    )
                    .where(
                        DigitalEmployee.tenant_id == tenant_id,
                        DigitalEmployee.id == employee_id,
                    )
                )
            ).one_or_none()
            return _employee_record(*row) if row else None

    async def owner_is_active_human(self, tenant_id: UUID, principal_id: UUID) -> bool:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(Principal.id)
                .join(TenantMembership, TenantMembership.principal_id == Principal.id)
                .where(
                    TenantMembership.tenant_id == tenant_id,
                    TenantMembership.principal_id == principal_id,
                    TenantMembership.status == "active",
                    Principal.actor_type == "human",
                    Principal.status == "active",
                )
            )
            return value is not None

    async def create_digital_employee(
        self,
        *,
        context: ActorContext,
        business_key: str,
        display_name: str,
        owner_principal_id: UUID,
        position_id: UUID,
        metadata: MutationMetadata,
    ) -> DigitalEmployeeRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "digital_employee")
                if replay is not None:
                    return _employee_from_payload(replay)
                principal = Principal(
                    id=uuid4(),
                    actor_type="digital_employee",
                    status="active",
                    display_name=display_name,
                    version=1,
                )
                session.add(principal)
                await session.flush()
                membership = TenantMembership(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    principal_id=principal.id,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(membership)
                await session.flush()
                position = await session.scalar(
                    select(Position).where(
                        Position.tenant_id == context.tenant_id,
                        Position.id == position_id,
                    )
                )
                if position is None:
                    raise ResourceNotFound("position not found")
                employee = DigitalEmployee(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    principal_id=principal.id,
                    owner_principal_id=owner_principal_id,
                    position_id=position.id,
                    active_release_id=None,
                    business_key=business_key,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(employee)
                await session.flush()
                result = _employee_record(employee, principal, position.organization_id)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="digital_employee",
                    object_id=result.id,
                    object_version=result.version,
                    result=_employee_payload(result),
                    before=None,
                    organization_id=result.organization_id,
                    workspace_id=None,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("digital employee conflicts with persisted facts") from error

    async def update_digital_employee(
        self,
        *,
        context: ActorContext,
        employee_id: UUID,
        expected_version: int,
        owner_principal_id: UUID | None,
        position_id: UUID | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> DigitalEmployeeRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "digital_employee")
                if replay is not None:
                    return _employee_from_payload(replay)
                row = (
                    await session.execute(
                        select(DigitalEmployee, Principal, TenantMembership)
                        .join(Principal, Principal.id == DigitalEmployee.principal_id)
                        .join(
                            TenantMembership,
                            (TenantMembership.tenant_id == DigitalEmployee.tenant_id)
                            & (TenantMembership.principal_id == DigitalEmployee.principal_id),
                        )
                        .where(
                            DigitalEmployee.tenant_id == context.tenant_id,
                            DigitalEmployee.id == employee_id,
                        )
                        .with_for_update(of=(DigitalEmployee, TenantMembership))
                    )
                ).one_or_none()
                if row is None:
                    raise ResourceNotFound("digital employee not found")
                employee, principal, membership = row
                if employee.version != expected_version:
                    raise VersionConflict("digital employee version does not match")
                current_position = await session.scalar(
                    select(Position).where(
                        Position.tenant_id == context.tenant_id,
                        Position.id == employee.position_id,
                    )
                )
                if current_position is None:
                    raise ResourceConflict("digital employee position is missing")
                before = _employee_payload(
                    _employee_record(employee, principal, current_position.organization_id)
                )
                if owner_principal_id is not None:
                    employee.owner_principal_id = owner_principal_id
                next_position = current_position
                if position_id is not None:
                    resolved_position = await session.scalar(
                        select(Position).where(
                            Position.tenant_id == context.tenant_id,
                            Position.id == position_id,
                        )
                    )
                    if resolved_position is None:
                        raise ResourceNotFound("position not found")
                    next_position = resolved_position
                    employee.position_id = next_position.id
                if status is not None:
                    employee.status = status
                    membership.status = status
                    membership.updated_by = context.principal_id
                employee.updated_by = context.principal_id
                await session.flush()
                result = _employee_record(employee, principal, next_position.organization_id)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="digital_employee",
                    object_id=result.id,
                    object_version=result.version,
                    result=_employee_payload(result),
                    before=before,
                    organization_id=result.organization_id,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("digital employee version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("digital employee conflicts with persisted facts") from error


def _template_record(model: PositionTemplate) -> PositionTemplateRecord:
    if model.current_version is None:
        raise ResourceConflict("position template has no current version")
    return PositionTemplateRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        business_key=model.business_key,
        current_version=model.current_version,
        status=model.status,
    )


def _template_version_record(model: PositionTemplateVersion) -> PositionTemplateVersionRecord:
    from gridcrew_persistence.position_blueprints import read_blueprint

    raw_items = model.responsibilities.get("items")
    if not isinstance(raw_items, list) or any(not isinstance(item, str) for item in raw_items):
        raise ResourceConflict("position template responsibilities are invalid")
    return PositionTemplateVersionRecord(
        template_id=model.template_id,
        version=model.version,
        name=model.name,
        responsibilities=tuple(raw_items),
        schema_version=model.schema_version,
        checksum=model.checksum,
        blueprint=read_blueprint(model),
    )


def _position_record(model: Position) -> PositionRecord:
    return PositionRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        organization_id=model.organization_id,
        template_id=model.template_id,
        template_version=model.template_version,
        business_key=model.business_key,
        status=model.status,
        version=model.version,
    )


def _employee_record(
    employee: DigitalEmployee, principal: Principal, organization_id: UUID
) -> DigitalEmployeeRecord:
    return DigitalEmployeeRecord(
        id=employee.id,
        tenant_id=employee.tenant_id,
        principal_id=employee.principal_id,
        display_name=principal.display_name,
        owner_principal_id=employee.owner_principal_id,
        position_id=employee.position_id,
        organization_id=organization_id,
        active_release_id=employee.active_release_id,
        business_key=employee.business_key,
        status=employee.status,
        version=employee.version,
    )


def _template_payload(record: PositionTemplateRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "business_key": record.business_key,
        "current_version": record.current_version,
        "status": record.status,
    }


def _template_version_payload(record: PositionTemplateVersionRecord) -> dict[str, object]:
    return {
        "template_id": str(record.template_id),
        "version": record.version,
        "name": record.name,
        "responsibilities": list(record.responsibilities),
        "schema_version": record.schema_version,
        "checksum": record.checksum,
    }


def _template_create_payload(
    template: PositionTemplateRecord, version: PositionTemplateVersionRecord
) -> dict[str, object]:
    return {"template": _template_payload(template), "version": _template_version_payload(version)}


def _position_payload(record: PositionRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "organization_id": str(record.organization_id),
        "template_id": str(record.template_id),
        "template_version": record.template_version,
        "business_key": record.business_key,
        "status": record.status,
        "version": record.version,
    }


def _employee_payload(record: DigitalEmployeeRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "principal_id": str(record.principal_id),
        "display_name": record.display_name,
        "owner_principal_id": str(record.owner_principal_id),
        "position_id": str(record.position_id),
        "organization_id": str(record.organization_id),
        "active_release_id": None,
        "business_key": record.business_key,
        "status": record.status,
        "version": record.version,
    }


def _template_from_payload(payload: dict[str, object]) -> PositionTemplateRecord:
    return PositionTemplateRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        business_key=str(payload["business_key"]),
        current_version=int(cast(int, payload["current_version"])),
        status=str(payload["status"]),
    )


def _template_version_from_payload(payload: dict[str, object]) -> PositionTemplateVersionRecord:
    return PositionTemplateVersionRecord(
        template_id=UUID(str(payload["template_id"])),
        version=int(cast(int, payload["version"])),
        name=str(payload["name"]),
        responsibilities=tuple(cast(list[str], payload["responsibilities"])),
        schema_version=int(cast(int, payload["schema_version"])),
        checksum=str(payload["checksum"]),
    )


def _template_create_from_payload(
    payload: dict[str, object],
) -> tuple[PositionTemplateRecord, PositionTemplateVersionRecord]:
    return (
        _template_from_payload(cast(dict[str, object], payload["template"])),
        _template_version_from_payload(cast(dict[str, object], payload["version"])),
    )


def _position_from_payload(payload: dict[str, object]) -> PositionRecord:
    return PositionRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        organization_id=UUID(str(payload["organization_id"])),
        template_id=UUID(str(payload["template_id"])),
        template_version=int(cast(int, payload["template_version"])),
        business_key=str(payload["business_key"]),
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
    )


def _employee_from_payload(payload: dict[str, object]) -> DigitalEmployeeRecord:
    return DigitalEmployeeRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        principal_id=UUID(str(payload["principal_id"])),
        display_name=str(payload["display_name"]),
        owner_principal_id=UUID(str(payload["owner_principal_id"])),
        position_id=UUID(str(payload["position_id"])),
        organization_id=UUID(str(payload["organization_id"])),
        active_release_id=None,
        business_key=str(payload["business_key"]),
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
    )
