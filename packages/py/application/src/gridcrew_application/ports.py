"""Driven ports implemented by adapters, never by the domain layer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Protocol, TypeVar
from uuid import UUID

from gridcrew_domain import TenantScope, WorkflowExecutionReference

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


@dataclass(frozen=True, slots=True)
class TrustedExecutionFact:
    """Execution fact verified by a trusted Temporal Activity adapter."""

    tenant_id: UUID
    task_id: UUID
    task_version: int
    state: str
    execution: WorkflowExecutionReference
    observed_at: datetime

    def __post_init__(self) -> None:
        TenantScope(self.tenant_id)
        if self.task_id.int == 0:
            raise ValueError("task_id must not be the nil UUID")
        if self.task_version < 1:
            raise ValueError("task_version must be at least 1")
        if not self.state.strip():
            raise ValueError("execution state must not be blank")
        if self.observed_at.utcoffset() is None:
            raise ValueError("execution observed_at must include a timezone")


class ExecutionProjectionPort(Protocol):
    """M2 adapter port; M1 deliberately provides no Task projection implementation."""

    async def project(self, fact: TrustedExecutionFact) -> None: ...
