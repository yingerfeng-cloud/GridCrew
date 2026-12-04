"""Atomic suite versions, concrete references and Audit/Outbox with actor-bound replay and CAS."""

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
from gridcrew_contracts.evaluation_suites import (
    CreateEvaluationSuite,
    EvaluationSuiteSnapshot,
    EvaluationSuiteVersionView,
    EvaluationSuiteView,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.evaluation_suite_models import (
    EvaluationSuite,
    SuiteEnvironment,
    SuiteVersion,
)


class SqlEvaluationSuiteStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlEvaluationSuiteStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def get(self, tenant: UUID, identity: UUID) -> EvaluationSuiteView | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(EvaluationSuite).where(
                    EvaluationSuite.tenant_id == tenant, EvaluationSuite.id == identity
                )
            )
            return object_view(row) if row else None

    async def recent(
        self, tenant: UUID, limit: int, workspace_id: UUID | None = None
    ) -> tuple[EvaluationSuiteView, ...]:
        if not 1 <= limit <= 51:
            raise InvalidMutation("Suite query window is invalid")
        query = select(EvaluationSuite).where(EvaluationSuite.tenant_id == tenant)
        if workspace_id is not None:
            query = query.where(EvaluationSuite.workspace_id == workspace_id)
        async with self._sessions() as session:
            rows = await session.scalars(
                query.order_by(EvaluationSuite.business_key, EvaluationSuite.id).limit(limit)
            )
            return tuple(object_view(v) for v in rows)

    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> EvaluationSuiteVersionView | None:
        async with self._sessions() as session:
            parent = await session.scalar(
                select(EvaluationSuite).where(
                    EvaluationSuite.tenant_id == tenant, EvaluationSuite.id == identity
                )
            )
            row = await session.get(SuiteVersion, (tenant, identity, version))
            return version_view(parent, row) if parent and row else None

    async def save(
        self,
        context: ActorContext,
        snapshot: EvaluationSuiteSnapshot,
        metadata: MutationMetadata,
        creation: CreateEvaluationSuite | None,
        expected_version: int,
    ) -> EvaluationSuiteVersionView:
        if context.tenant_id != snapshot.tenant_id or snapshot.version != expected_version + 1:
            raise InvalidMutation("Suite version identity does not match context")
        try:
            async with self._sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                prior = await replay_result(session, context, metadata, "evaluation_suite")
                if prior is not None:
                    return EvaluationSuiteVersionView.model_validate(prior)
                parent = await session.scalar(
                    select(EvaluationSuite)
                    .where(
                        EvaluationSuite.tenant_id == context.tenant_id,
                        EvaluationSuite.id == snapshot.suite_id,
                    )
                    .with_for_update()
                )
                if creation is not None:
                    if parent is not None or expected_version != 0:
                        raise VersionConflict("Suite creation identity already exists")
                    parent = EvaluationSuite(
                        id=snapshot.suite_id,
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
                    raise ResourceNotFound("Suite not found")
                elif (
                    parent.status != "active"
                    or parent.current_version != expected_version
                    or (parent.organization_id, parent.workspace_id)
                    != (snapshot.organization_id, snapshot.workspace_id)
                ):
                    raise VersionConflict("Suite current version or scope changed")
                now = datetime.now(UTC)
                row = SuiteVersion(
                    tenant_id=context.tenant_id,
                    suite_id=parent.id,
                    version=snapshot.version,
                    dataset_id=snapshot.definition.dataset.dataset_id,
                    dataset_version=snapshot.definition.dataset.version,
                    model_policy_id=snapshot.definition.model_policy.object_id,
                    model_policy_version=snapshot.definition.model_policy.version,
                    autonomy_policy_id=snapshot.definition.autonomy_policy.object_id,
                    autonomy_policy_version=snapshot.definition.autonomy_policy.version,
                    snapshot=snapshot.model_dump(mode="json"),
                    checksum=payload_checksum(snapshot.model_dump(mode="json")),
                    created_by=context.principal_id,
                    created_at=now,
                )
                session.add(row)
                await session.flush()
                for reference in snapshot.definition.environments:
                    session.add(
                        SuiteEnvironment(
                            tenant_id=context.tenant_id,
                            suite_id=parent.id,
                            suite_version=snapshot.version,
                            environment_id=reference.object_id,
                            environment_version=reference.version,
                        )
                    )
                parent.current_version = snapshot.version
                await session.flush()
                result = version_view(parent, row)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="evaluation_suite",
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
                "Suite version or source reference conflicts with persisted facts"
            ) from error


def object_view(row: EvaluationSuite) -> EvaluationSuiteView:
    return EvaluationSuiteView(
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


def version_view(parent: EvaluationSuite, row: SuiteVersion) -> EvaluationSuiteVersionView:
    snapshot = EvaluationSuiteSnapshot.model_validate(row.snapshot)
    if (
        snapshot.suite_id,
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
        raise InvalidMutation("Suite immutable snapshot identity or checksum is invalid")
    definition = snapshot.definition
    if (
        row.tenant_id,
        row.suite_id,
        row.dataset_id,
        row.dataset_version,
        row.model_policy_id,
        row.model_policy_version,
        row.autonomy_policy_id,
        row.autonomy_policy_version,
    ) != (
        snapshot.tenant_id,
        snapshot.suite_id,
        definition.dataset.dataset_id,
        definition.dataset.version,
        definition.model_policy.object_id,
        definition.model_policy.version,
        definition.autonomy_policy.object_id,
        definition.autonomy_policy.version,
    ):
        raise InvalidMutation("Suite relational references differ from immutable snapshot")
    return EvaluationSuiteVersionView(
        suite=object_view(parent),
        snapshot=snapshot,
        checksum=row.checksum,
        created_by=row.created_by,
        created_at=row.created_at,
    )
