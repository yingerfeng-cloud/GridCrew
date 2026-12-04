"""Read immutable assignments; never derive an evaluation verdict or schedule from DB state."""

from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.evaluation_runs import SqlEvaluationRunStore


class SqlEvaluationRunQueries:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> "SqlEvaluationRunQueries":
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def get(self, tenant: UUID, identity: UUID) -> EvaluationRunReadRecord | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(EvaluationRun).where(
                    EvaluationRun.tenant_id == tenant, EvaluationRun.id == identity
                )
            )
            if row is None or row.tenant_id != tenant:
                return None
            return await self.validated_record(session, row)

    @staticmethod
    async def validated_record(
        session: AsyncSession, row: EvaluationRun
    ) -> EvaluationRunReadRecord:
        """Reuse the complete immutable row/receipt check inside another transaction."""
        try:
            snapshot = EvaluationRunSnapshot.model_validate(row.snapshot)
        except ValidationError:
            raise InvalidMutation("Original evaluation snapshot is invalid") from None
        if row.checksum != payload_checksum(snapshot.model_dump(mode="json")) or (
            snapshot.run_id,
            snapshot.scope.tenant_id,
            snapshot.scope.organization_id,
            snapshot.scope.workspace_id,
            snapshot.employee_id,
            snapshot.candidate.object_id,
            snapshot.evaluation_context_id,
            snapshot.suite_id,
            snapshot.suite_version,
            snapshot.dataset.dataset_id,
            snapshot.dataset.version,
        ) != (
            row.id,
            row.tenant_id,
            row.organization_id,
            row.workspace_id,
            row.employee_id,
            row.release_id,
            row.evaluation_context_id,
            row.suite_id,
            row.suite_version,
            row.dataset_id,
            row.dataset_version,
        ):
            raise InvalidMutation("Evaluation run row differs from its original snapshot")
        # Reuse the creation receipt's exact 180-assignment shape checks.
        try:
            receipt = await SqlEvaluationRunStore._receipt(session, row)
        except ValidationError:
            raise InvalidMutation("Original evaluation assignments are incomplete") from None
        return EvaluationRunReadRecord(snapshot, receipt)
