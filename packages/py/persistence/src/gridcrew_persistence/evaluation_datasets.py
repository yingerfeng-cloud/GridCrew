"""Atomic dataset versions, concrete references and Audit/Outbox with actor-bound replay and CAS."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal, cast
from uuid import UUID

from gridcrew_application import (
    ActorContext,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.platform import VersionConflict
from gridcrew_contracts.evaluation_datasets import (
    CreateEvaluationDataset,
    EvaluationDatasetSnapshot,
    EvaluationDatasetVersionView,
    EvaluationDatasetView,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.evaluation_dataset_models import (
    DatasetFixture,
    DatasetVersion,
    EvaluationDataset,
)


class SqlEvaluationDatasetStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlEvaluationDatasetStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def get(self, tenant: UUID, identity: UUID) -> EvaluationDatasetView | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(EvaluationDataset).where(
                    EvaluationDataset.tenant_id == tenant, EvaluationDataset.id == identity
                )
            )
            return object_view(row) if row else None

    async def recent(self, tenant: UUID, limit: int) -> tuple[EvaluationDatasetView, ...]:
        if not 1 <= limit <= 51:
            raise InvalidMutation("Dataset query window is invalid")
        async with self._sessions() as session:
            rows = await session.scalars(
                select(EvaluationDataset)
                .where(EvaluationDataset.tenant_id == tenant)
                .order_by(EvaluationDataset.business_key, EvaluationDataset.id)
                .limit(limit)
            )
            return tuple(object_view(v) for v in rows)

    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> EvaluationDatasetVersionView | None:
        async with self._sessions() as session:
            parent = await session.scalar(
                select(EvaluationDataset).where(
                    EvaluationDataset.tenant_id == tenant, EvaluationDataset.id == identity
                )
            )
            row = await session.get(DatasetVersion, (tenant, identity, version))
            return version_view(parent, row) if parent and row else None

    async def save(
        self,
        context: ActorContext,
        snapshot: EvaluationDatasetSnapshot,
        metadata: MutationMetadata,
        creation: CreateEvaluationDataset | None,
        expected_version: int,
    ) -> EvaluationDatasetVersionView:
        if context.tenant_id != snapshot.tenant_id or snapshot.version != expected_version + 1:
            raise InvalidMutation("Dataset version identity does not match context")
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                prior = await replay_result(session, context, metadata, "evaluation_dataset")
                if prior is not None:
                    return EvaluationDatasetVersionView.model_validate(prior)
                parent = await session.scalar(
                    select(EvaluationDataset)
                    .where(
                        EvaluationDataset.tenant_id == context.tenant_id,
                        EvaluationDataset.id == snapshot.dataset_id,
                    )
                    .with_for_update()
                )
                if creation is not None:
                    if parent is not None or expected_version != 0:
                        raise VersionConflict("Dataset creation identity already exists")
                    parent = EvaluationDataset(
                        id=snapshot.dataset_id,
                        tenant_id=context.tenant_id,
                        organization_id=snapshot.organization_id,
                        workspace_id=snapshot.workspace_id,
                        owner_principal_id=context.principal_id,
                        business_key=creation.business_key,
                        name=creation.name,
                        status="active",
                        current_version=1,
                    )
                    session.add(parent)
                    await session.flush()
                elif parent is None:
                    raise ResourceNotFound("Dataset not found")
                elif (
                    parent.status != "active"
                    or parent.current_version != expected_version
                    or (parent.organization_id, parent.workspace_id)
                    != (snapshot.organization_id, snapshot.workspace_id)
                ):
                    raise VersionConflict("Dataset current version or scope changed")
                now = datetime.now(UTC)
                row = DatasetVersion(
                    tenant_id=context.tenant_id,
                    dataset_id=parent.id,
                    version=snapshot.version,
                    snapshot=snapshot.model_dump(mode="json"),
                    checksum=payload_checksum(snapshot.model_dump(mode="json")),
                    created_by=context.principal_id,
                    created_at=now,
                )
                session.add(row)
                await session.flush()
                for value in snapshot.fixtures:
                    session.add(
                        DatasetFixture(
                            tenant_id=context.tenant_id,
                            dataset_id=parent.id,
                            dataset_version=snapshot.version,
                            fixture_key=value.fixture_key,
                            source_version=value.source_version,
                            source_registration_id=value.source_registration_id,
                            artifact_id=value.artifact.artifact_id,
                            artifact_version=value.artifact.artifact_version,
                            evidence_id=value.evidence_id,
                        )
                    )
                parent.current_version = snapshot.version
                await session.flush()
                result = version_view(parent, row)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="evaluation_dataset",
                    object_id=parent.id,
                    object_version=snapshot.version,
                    result=result.model_dump(mode="json"),
                    before={"current_version": expected_version} if expected_version else None,
                    organization_id=parent.organization_id,
                    workspace_id=parent.workspace_id,
                )
                await session.flush()
                return result
        except IntegrityError as error:
            raise ResourceConflict(
                "Dataset version or source reference conflicts with persisted facts"
            ) from error


def object_view(row: EvaluationDataset) -> EvaluationDatasetView:
    return EvaluationDatasetView(
        id=row.id,
        tenant_id=row.tenant_id,
        organization_id=row.organization_id,
        workspace_id=row.workspace_id,
        owner_principal_id=row.owner_principal_id,
        business_key=row.business_key,
        name=row.name,
        current_version=row.current_version,
        status=cast(Literal["active", "disabled"], row.status),
    )


def version_view(parent: EvaluationDataset, row: DatasetVersion) -> EvaluationDatasetVersionView:
    snapshot = EvaluationDatasetSnapshot.model_validate(row.snapshot)
    if (
        snapshot.dataset_id,
        snapshot.tenant_id,
        snapshot.version,
        snapshot.organization_id,
        snapshot.workspace_id,
    ) != (
        parent.id,
        parent.tenant_id,
        row.version,
        parent.organization_id,
        parent.workspace_id,
    ) or row.checksum != payload_checksum(snapshot.model_dump(mode="json")):
        raise InvalidMutation("Dataset immutable snapshot identity or checksum is invalid")
    return EvaluationDatasetVersionView(
        dataset=object_view(parent),
        snapshot=snapshot,
        checksum=row.checksum,
        created_by=row.created_by,
        created_at=row.created_at,
    )
