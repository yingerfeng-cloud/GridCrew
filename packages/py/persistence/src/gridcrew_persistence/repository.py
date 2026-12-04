"""Tenant-bound SQLAlchemy repository primitives."""

from __future__ import annotations

from typing import Any, Protocol, cast
from uuid import UUID

from gridcrew_domain import TenantScope
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


class TenantScopedModel(Protocol):
    id: UUID
    tenant_id: UUID


class ScopedRepository[ModelT: TenantScopedModel]:
    """Repository that cannot be constructed without an explicit tenant scope."""

    def __init__(self, session: AsyncSession, model: type[ModelT], scope: TenantScope) -> None:
        self._session = session
        self._model = model
        self._scope = scope

    @property
    def scope(self) -> TenantScope:
        return self._scope

    async def get(self, object_id: UUID) -> ModelT | None:
        model: Any = self._model
        statement = select(self._model).where(
            model.tenant_id == self._scope.tenant_id,
            model.id == object_id,
        )
        return cast(ModelT | None, await self._session.scalar(statement))

    async def add(self, aggregate: ModelT) -> None:
        if aggregate.tenant_id != self._scope.tenant_id:
            raise ValueError("aggregate tenant does not match repository scope")
        self._session.add(aggregate)
