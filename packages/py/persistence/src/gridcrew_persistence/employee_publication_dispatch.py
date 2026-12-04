"""Publication transport leases in the existing dispatch table, never an execution scheduler."""

from datetime import UTC, datetime, timedelta

from gridcrew_application import (
    AuthorizationDenied,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.employee_publication_dispatch import PublicationWorkflowStart
from gridcrew_application.employee_publications import StoredPublicationOperation
from gridcrew_contracts.employee_publications import (
    PUBLICATION_DISPATCH_KIND,
    PublicationWorkflowReference,
    publication_dispatch_id,
    publication_workflow_id,
)
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.employee_publications import SqlEmployeePublications
from gridcrew_persistence.models import TemporalDispatchRecord


class SqlPublicationWorkflowIntents:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], publications: SqlEmployeePublications
    ) -> None:
        self.sessions, self.publications = sessions, publications

    async def _intent(
        self, session: AsyncSession, row: TemporalDispatchRecord
    ) -> StoredPublicationOperation:
        stored = await self.publications._get(session, row.tenant_id, row.target_id)
        if stored is None:
            raise InvalidMutation("Original publication operation is unavailable")
        return stored

    async def load(self, reference: PublicationWorkflowReference) -> StoredPublicationOperation:
        async with self.sessions() as session:
            stored = await self.publications._get(
                session, reference.tenant_id, reference.operation_id
            )
            if stored is None:
                raise ResourceNotFound("Original publication command not found")
            if stored.reference != reference:
                raise InvalidMutation("Publication input differs from original immutable command")
            return stored

    async def claim(
        self, worker_id: str, now: datetime, lease: timedelta, limit: int
    ) -> tuple[StoredPublicationOperation, ...]:
        if (
            not worker_id
            or not 1 <= limit <= 20
            or not timedelta(seconds=20) <= lease <= timedelta(minutes=5)
        ):
            raise InvalidMutation("Publication transport lease exceeds its bound")
        async with self.sessions() as session, session.begin():
            rows = (
                await session.scalars(
                    select(TemporalDispatchRecord)
                    .where(
                        TemporalDispatchRecord.kind == PUBLICATION_DISPATCH_KIND,
                        or_(
                            and_(
                                TemporalDispatchRecord.status.in_(("pending", "outcome_unknown")),
                                TemporalDispatchRecord.available_at <= now,
                            ),
                            and_(
                                TemporalDispatchRecord.status == "leased",
                                TemporalDispatchRecord.lease_expires_at <= now,
                            ),
                        ),
                    )
                    .order_by(TemporalDispatchRecord.available_at, TemporalDispatchRecord.id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            result = []
            for row in rows:
                try:
                    intent = await self._intent(session, row)
                except (InvalidMutation, AuthorizationDenied):
                    row.status = "quarantined"
                    row.last_error_code = "publication_command_invalid_or_inactive"
                    row.lease_owner = row.lease_expires_at = None
                    continue
                row.status, row.lease_owner = "leased", worker_id
                row.lease_expires_at = now + lease
                row.attempt_count += 1
                result.append(intent)
            await session.flush()
            return tuple(result)

    async def _leased(
        self, session: AsyncSession, intent: StoredPublicationOperation, worker_id: str
    ) -> TemporalDispatchRecord:
        row = await session.scalar(
            select(TemporalDispatchRecord)
            .where(
                TemporalDispatchRecord.id == publication_dispatch_id(intent.reference.operation_id),
                TemporalDispatchRecord.tenant_id == intent.reference.tenant_id,
                TemporalDispatchRecord.kind == PUBLICATION_DISPATCH_KIND,
                TemporalDispatchRecord.status == "leased",
                TemporalDispatchRecord.lease_owner == worker_id,
            )
            .with_for_update()
        )
        if row is None:
            raise ResourceConflict("Publication transport lease lost")
        if (await self._intent(session, row)).reference != intent.reference:
            raise InvalidMutation("Leased publication command changed")
        return row

    async def acknowledge(
        self, intent: StoredPublicationOperation, worker_id: str, receipt: PublicationWorkflowStart
    ) -> None:
        if not receipt.first_run_id or len(receipt.first_run_id) > 64:
            raise InvalidMutation("Publication start has no concrete native first Run")
        async with self.sessions() as session, session.begin():
            row = await self._leased(session, intent, worker_id)
            if row.acknowledged_run_id not in {None, receipt.first_run_id}:
                raise InvalidMutation("Publication start receipt changed native chain")
            row.acknowledged_run_id = receipt.first_run_id
            row.temporal_request_id = publication_workflow_id(
                intent.reference.tenant_id, intent.reference.operation_id
            )
            row.status, row.last_error_code = "acknowledged", None
            row.lease_owner = row.lease_expires_at = None
            await session.flush()

    async def fail(self, intent: StoredPublicationOperation, worker_id: str, code: str) -> None:
        if code not in {"rejected", "outcome_unknown", "retry"}:
            raise InvalidMutation("Unexpected publication transport failure")
        async with self.sessions() as session, session.begin():
            # Recording a rejected/currently revoked command must not reauthorize it.
            row = await session.scalar(
                select(TemporalDispatchRecord)
                .where(
                    TemporalDispatchRecord.id
                    == publication_dispatch_id(intent.reference.operation_id),
                    TemporalDispatchRecord.tenant_id == intent.reference.tenant_id,
                    TemporalDispatchRecord.kind == PUBLICATION_DISPATCH_KIND,
                    TemporalDispatchRecord.status == "leased",
                    TemporalDispatchRecord.lease_owner == worker_id,
                )
                .with_for_update()
            )
            if row is None:
                return
            row.status = (
                code if code != "retry" else "quarantined" if row.attempt_count >= 5 else "pending"
            )
            row.last_error_code = "publication_transport_" + code
            row.available_at = datetime.now(UTC) + timedelta(seconds=min(2**row.attempt_count, 30))
            row.lease_owner = row.lease_expires_at = None
            await session.flush()
