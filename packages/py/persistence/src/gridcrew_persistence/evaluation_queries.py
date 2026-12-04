"""Bounded tenant-specific discovery; no locks, writes, lifecycle or scoring inference."""

from typing import cast
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_queries import EvaluationCollectionRecord
from gridcrew_contracts.evaluation_queries import EvaluationTransportStatus
from gridcrew_contracts.evaluation_workflow import EVALUATION_DISPATCH_KIND, evaluation_dispatch_id
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_result_models import EvaluationResult
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.evaluation_workflow import original_evaluation_reference
from gridcrew_persistence.models import TemporalDispatchRecord


class SqlEvaluationReadCatalog:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> "SqlEvaluationReadCatalog":
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def run_ids(
        self, tenant: UUID, candidate: UUID, offset: int, limit: int
    ) -> tuple[UUID, ...]:
        async with self.sessions() as session:
            return tuple(
                (
                    await session.scalars(
                        select(EvaluationRun.id)
                        .where(
                            EvaluationRun.tenant_id == tenant, EvaluationRun.release_id == candidate
                        )
                        .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc())
                        .offset(offset)
                        .limit(limit)
                    )
                ).all()
            )

    async def result_ids(
        self, tenant: UUID, run_id: UUID, offset: int, limit: int
    ) -> tuple[UUID, ...]:
        async with self.sessions() as session:
            return tuple(
                (
                    await session.scalars(
                        select(EvaluationResult.id)
                        .where(
                            EvaluationResult.tenant_id == tenant, EvaluationResult.run_id == run_id
                        )
                        .order_by(EvaluationResult.created_at.desc(), EvaluationResult.id.desc())
                        .offset(offset)
                        .limit(limit)
                    )
                ).all()
            )

    async def collection(self, tenant: UUID, run_id: UUID) -> EvaluationCollectionRecord | None:
        async with self.sessions() as session:
            row = await session.scalar(
                select(TemporalDispatchRecord).where(
                    TemporalDispatchRecord.tenant_id == tenant,
                    TemporalDispatchRecord.id == evaluation_dispatch_id(run_id),
                    TemporalDispatchRecord.kind == EVALUATION_DISPATCH_KIND,
                )
            )
            if row is None:
                return None
            run = await session.scalar(
                select(EvaluationRun).where(
                    EvaluationRun.tenant_id == tenant, EvaluationRun.id == run_id
                )
            )
            reference = original_evaluation_reference(row, run)
            if row.status not in {
                "pending",
                "leased",
                "acknowledged",
                "rejected",
                "outcome_unknown",
                "quarantined",
            } or (
                row.acknowledged_run_id is not None and not 1 <= len(row.acknowledged_run_id) <= 64
            ):
                raise InvalidMutation("Evaluation transport read has invalid receipt facts")
            return EvaluationCollectionRecord(
                reference, cast(EvaluationTransportStatus, row.status), row.acknowledged_run_id
            )
