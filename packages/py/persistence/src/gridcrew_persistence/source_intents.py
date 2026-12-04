"""Immutable input journal with scoped joins to Artifact creation/upload/provenance facts."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from gridcrew_application import (
    ActorContext,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.artifacts import ARTIFACT_OPERATION_NAMESPACE
from gridcrew_application.source_intents import SourceIntentFacts
from gridcrew_contracts.source_intents import CreateSourceIntent, SourceIntentView
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.artifacts import _upload_record
from gridcrew_persistence.change_log import append_change, lock_idempotency
from gridcrew_persistence.models import ArtifactUpload, OutboxEvent
from gridcrew_persistence.source_intent_models import ConnectorSourceIntent
from gridcrew_persistence.source_read_models import ConnectorSourceRegistration


def bound_operation_key(tenant: UUID, actor: UUID, action: str, key: str) -> str:
    # Exact existing mutation_metadata identity; projection only, not a new operation allocator.
    return hashlib.sha256(f"{tenant}:{actor}:{action}:{key}".encode()).hexdigest()


class SqlSourceIntentStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlSourceIntentStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def get(self, tenant: UUID, actor: UUID, identity: UUID) -> SourceIntentView | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(ConnectorSourceIntent).where(
                    ConnectorSourceIntent.tenant_id == tenant,
                    ConnectorSourceIntent.actor_id == actor,
                    ConnectorSourceIntent.id == identity,
                )
            )
            return _view(row) if row is not None else None

    async def recent(self, tenant: UUID, actor: UUID, limit: int) -> tuple[SourceIntentView, ...]:
        if not 1 <= limit <= 51:
            raise InvalidMutation("Intent projection window is invalid")
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ConnectorSourceIntent)
                .where(
                    ConnectorSourceIntent.tenant_id == tenant,
                    ConnectorSourceIntent.actor_id == actor,
                )
                .order_by(ConnectorSourceIntent.created_at.desc(), ConnectorSourceIntent.id.desc())
                .limit(limit)
            )
            return tuple(_view(row) for row in rows)

    async def create(
        self, context: ActorContext, request: CreateSourceIntent, organization: UUID
    ) -> SourceIntentView:
        digest = payload_checksum(request.model_dump(mode="json"))
        metadata = MutationMetadata(
            "connector:source_intent",
            "source-intent:"
            + bound_operation_key(
                context.tenant_id, context.principal_id, "source-intent", request.operation_key
            ),
            digest,
            context.policy_versions,
        )
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            prior = await session.scalar(
                select(ConnectorSourceIntent).where(
                    ConnectorSourceIntent.tenant_id == context.tenant_id,
                    ConnectorSourceIntent.actor_id == context.principal_id,
                    ConnectorSourceIntent.operation_key == request.operation_key,
                )
            )
            if prior is not None:
                view = _view(prior)
                if (
                    view.model_dump(include=set(CreateSourceIntent.model_fields), mode="json")
                    != request.model_dump(mode="json")
                    or view.organization_id != organization
                ):
                    raise IdempotencyConflict("Source registration operation inputs cannot change")
                return view
            row = ConnectorSourceIntent(
                id=uuid4(),
                tenant_id=context.tenant_id,
                actor_id=context.principal_id,
                source_read_id=request.source_read_id,
                organization_id=organization,
                workspace_id=request.workspace_id,
                operation_key=request.operation_key,
                business_key=request.business_key,
                title=request.title,
                created_at=datetime.now(UTC),
            )
            session.add(row)
            view = _view(row)
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="connector_source_intent",
                object_id=row.id,
                object_version=1,
                result=view.model_dump(mode="json"),
                before=None,
                organization_id=organization,
                workspace_id=request.workspace_id,
            )
            await session.flush()
            return view

    async def facts(self, tenant: UUID, actor: UUID, intent: SourceIntentView) -> SourceIntentFacts:
        if (tenant, actor) != (intent.tenant_id, intent.actor_id):
            raise InvalidMutation("Intent projection belongs to another identity")
        create_key = bound_operation_key(
            tenant, actor, "artifact:create", intent.operation_key + ".artifact"
        )
        upload_key = bound_operation_key(
            tenant, actor, "artifact:create_version", intent.operation_key + ".version"
        )
        async with self._sessions() as session:
            creation = await session.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.tenant_id == tenant,
                    OutboxEvent.actor_id == actor,
                    OutboxEvent.idempotency_key == create_key,
                    OutboxEvent.aggregate_type == "artifact",
                )
            )
            if creation is None:
                return SourceIntentFacts()
            upload = await session.scalar(
                select(ArtifactUpload).where(
                    ArtifactUpload.tenant_id == tenant,
                    ArtifactUpload.actor_id == actor,
                    ArtifactUpload.artifact_id == creation.aggregate_id,
                    ArtifactUpload.operation_id == uuid5(ARTIFACT_OPERATION_NAMESPACE, upload_key),
                )
            )
            receipt = await _upload_record(session, upload) if upload is not None else None
            provenance = (
                await session.scalar(
                    select(ConnectorSourceRegistration).where(
                        ConnectorSourceRegistration.tenant_id == tenant,
                        ConnectorSourceRegistration.actor_id == actor,
                        ConnectorSourceRegistration.source_read_id == intent.source_read_id,
                        ConnectorSourceRegistration.artifact_id == creation.aggregate_id,
                        ConnectorSourceRegistration.artifact_version
                        == receipt.artifact_version.version,
                    )
                )
                if receipt is not None
                else None
            )
            return SourceIntentFacts(
                creation.aggregate_id, receipt, provenance.id if provenance is not None else None
            )


def _view(row: ConnectorSourceIntent) -> SourceIntentView:
    return SourceIntentView(
        id=row.id,
        tenant_id=row.tenant_id,
        actor_id=row.actor_id,
        source_read_id=row.source_read_id,
        organization_id=row.organization_id,
        workspace_id=row.workspace_id,
        operation_key=row.operation_key,
        business_key=row.business_key,
        title=row.title,
        created_at=row.created_at,
    )
