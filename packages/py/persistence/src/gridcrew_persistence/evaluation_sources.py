"""Tenant-bound server lineage lookup; application performs every current source authorization."""

from __future__ import annotations

from uuid import UUID

from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.source_registrations import SourceRegistrationView
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.source_read_models import ConnectorSourceRead, ConnectorSourceRegistration
from gridcrew_persistence.source_reads import _view as source_view
from gridcrew_persistence.source_registrations import _view as registration_view


class SqlEvaluationSourceProofStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlEvaluationSourceProofStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def get(
        self, tenant: UUID, identity: UUID
    ) -> tuple[SourceRegistrationView, SourceReadView] | None:
        async with self._sessions() as session:
            registration = await session.scalar(
                select(ConnectorSourceRegistration).where(
                    ConnectorSourceRegistration.tenant_id == tenant,
                    ConnectorSourceRegistration.id == identity,
                )
            )
            if registration is None:
                return None
            source = await session.scalar(
                select(ConnectorSourceRead).where(
                    ConnectorSourceRead.tenant_id == tenant,
                    ConnectorSourceRead.id == registration.source_read_id,
                )
            )
            if source is None:
                return None
            return await registration_view(session, registration), source_view(source)
