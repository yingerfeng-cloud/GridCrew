"""Controlled source copy in the same immutable PositionTemplateVersion table."""

from __future__ import annotations

import hashlib
from uuid import uuid4

from gridcrew_application import ActorContext, MutationMetadata, ResourceConflict
from gridcrew_application.position_blueprints import (
    PlatformTemplateNotReady,
    supported_platform_position_templates,
    template_blueprint,
    template_profile_document,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.position_blueprints import (
    PlatformPositionTemplate,
    PositionBlueprint,
    PositionTemplateImportReceipt,
)
from gridcrew_domain.assembly import AssetScope
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import PositionTemplate, PositionTemplateVersion
from gridcrew_persistence.registry import _guard


def read_blueprint(model: PositionTemplateVersion) -> PositionBlueprint | None:
    if model.schema_version == 1:
        if "assembly" in model.responsibilities:
            raise ResourceConflict("Legacy template cannot claim an assembly blueprint")
        return None
    if model.schema_version != 2 or set(model.responsibilities) != {"items", "assembly"}:
        raise ResourceConflict("Template format is not supported")
    try:
        blueprint = PositionBlueprint.model_validate(model.responsibilities["assembly"])
        if assembly_bytes(model.responsibilities["assembly"]) != assembly_bytes(
            blueprint.model_dump(mode="json")
        ):
            raise ValueError("noncanonical blueprint fields")
        source = next(
            (
                v
                for v in supported_platform_position_templates()
                if (v.key, v.version, v.checksum)
                == (
                    blueprint.platform_source.key,
                    blueprint.platform_source.version,
                    blueprint.platform_source.checksum,
                )
            ),
            None,
        )
        if (
            source is None
            or assembly_bytes(template_blueprint(source).model_dump(mode="json"))
            != assembly_bytes(blueprint.model_dump(mode="json"))
            or model.name != source.name
        ):
            raise ValueError("controlled template source")
        items = model.responsibilities["items"]
        if not isinstance(items, list) or any(not isinstance(v, str) for v in items):
            raise ValueError("template responsibilities")
        if tuple(items) != source.responsibilities:
            raise ValueError("controlled responsibilities")
        document = template_profile_document(model.name, tuple(items), blueprint)
        if hashlib.sha256(assembly_bytes(document)).hexdigest() != model.checksum:
            raise ValueError("template checksum")
        return blueprint
    except (TypeError, ValueError) as error:
        raise ResourceConflict("Stored template blueprint failed integrity checks") from error


class SqlPlatformPositionStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlPlatformPositionStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def import_template(
        self,
        *,
        context: ActorContext,
        source: PlatformPositionTemplate,
        business_key: str,
        metadata: MutationMetadata,
    ) -> PositionTemplateImportReceipt:
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                await _guard(session, context, AssetScope(context.tenant_id), context.principal_id)
                ready = await session.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_trigger "
                        "WHERE tgrelid = 'position_template_versions'::regclass "
                        "AND tgname = 'trg_position_blueprint_validate' AND tgenabled = 'O')"
                    )
                )
                if ready is not True:
                    raise PlatformTemplateNotReady("Controlled template migration is not installed")
                replay = await replay_result(
                    session, context, metadata, "platform_position_template_import"
                )
                if replay is not None:
                    receipt = PositionTemplateImportReceipt.model_validate(replay)
                    if receipt.tenant_id != context.tenant_id:
                        raise ResourceConflict("Template import receipt belongs to another tenant")
                    row = await session.scalar(
                        select(PositionTemplateVersion).where(
                            PositionTemplateVersion.tenant_id == context.tenant_id,
                            PositionTemplateVersion.template_id == receipt.template_id,
                            PositionTemplateVersion.version == receipt.version,
                        )
                    )
                    if row is None or row.checksum != receipt.checksum:
                        raise ResourceConflict("Template import receipt is damaged")
                    blueprint = read_blueprint(row)
                    if blueprint is None or blueprint.platform_source != receipt.platform_source:
                        raise ResourceConflict("Template import provenance is damaged")
                    return receipt
                blueprint = template_blueprint(source)
                document = template_profile_document(
                    source.name, source.responsibilities, blueprint
                )
                sha = hashlib.sha256(assembly_bytes(document)).hexdigest()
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
                session.add(
                    PositionTemplateVersion(
                        tenant_id=context.tenant_id,
                        template_id=template.id,
                        version=1,
                        name=source.name,
                        responsibilities={
                            "items": list(source.responsibilities),
                            "assembly": blueprint.model_dump(mode="json"),
                        },
                        schema_version=2,
                        checksum=sha,
                        created_by=context.principal_id,
                    )
                )
                await session.flush()
                template.current_version = 1
                await session.flush()
                receipt = PositionTemplateImportReceipt(
                    template_id=template.id,
                    tenant_id=context.tenant_id,
                    version=1,
                    checksum=sha,
                    platform_source=blueprint.platform_source,
                )
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="platform_position_template_import",
                    object_id=template.id,
                    object_version=1,
                    result=receipt.model_dump(mode="json"),
                    before=None,
                    organization_id=None,
                    workspace_id=None,
                )
                return receipt
        except IntegrityError as error:
            raise ResourceConflict(
                "Template source or identity conflicts with persisted facts"
            ) from error
