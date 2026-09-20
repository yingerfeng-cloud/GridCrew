"""Driven ports implemented by adapters, never by the domain layer."""

from __future__ import annotations

from types import TracebackType
from typing import Protocol, TypeVar
from uuid import UUID

from gridcrew_domain import TenantScope

AggregateT = TypeVar("AggregateT")


class Repository(Protocol[AggregateT]):
    @property
    def scope(self) -> TenantScope: ...

    async def get(self, object_id: UUID) -> AggregateT | None: ...

    async def add(self, aggregate: AggregateT) -> None: ...


class UnitOfWork(Protocol):
    async def __aenter__(self) -> UnitOfWork: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...
