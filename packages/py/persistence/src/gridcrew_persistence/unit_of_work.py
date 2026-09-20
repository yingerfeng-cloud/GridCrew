"""Explicit SQLAlchemy transaction boundary for application use cases."""

from __future__ import annotations

from types import TracebackType

from gridcrew_domain import TenantScope
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.repository import ScopedRepository, TenantScopedModel


class SqlAlchemyUnitOfWork:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None
        self._finished = False

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("unit of work has not been entered")
        return self._session

    async def __aenter__(self) -> SqlAlchemyUnitOfWork:
        if self._session is not None:
            raise RuntimeError("unit of work cannot be re-entered")
        self._session = self._session_factory()
        self._finished = False
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._session is None:
            return
        if exc_type is not None or not self._finished:
            await self._session.rollback()
        await self._session.close()
        self._session = None

    def repository[ModelT: TenantScopedModel](
        self, model: type[ModelT], scope: TenantScope
    ) -> ScopedRepository[ModelT]:
        return ScopedRepository(self.session, model, scope)

    async def commit(self) -> None:
        await self.session.commit()
        self._finished = True

    async def rollback(self) -> None:
        await self.session.rollback()
        self._finished = True
