"""Actual run writer, SQL query adapter and Task service; explicit SQL/IAM/projection doubles."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID

from gridcrew_application import AuthorizationService, AuthorizationSubject
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.tasks import TaskProjectionRecord, TaskRecord, TaskService, TaskStore
from gridcrew_persistence.evaluation_run_queries import SqlEvaluationRunQueries
from gridcrew_persistence.models import Task, TemporalDispatchRecord
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


class EvaluationQueryFixture(EvaluationRunSqlFixture):
    def __init__(self) -> None:
        super().__init__()
        self.task_reads = 0
        self.after_task_read: str | None = None
        self.projections: dict[UUID, TaskProjectionRecord] = {}
        self.task_service = TaskService(
            cast(AuthorizationService, self),
            cast(TaskStore, SimpleNamespace(get_task=self.task_record)),
            environment="test",
        )
        self.queries = SqlEvaluationRunQueries(cast(async_sessionmaker[AsyncSession], self))
        self.query_service = EvaluationRunQueryService(
            cast(AuthorizationService, self), self.task_service, self.queries
        )

    async def task_record(self, tenant: UUID, identity: UUID) -> TaskRecord | None:
        self.task_reads += 1
        row = next(
            (t for t in self.rows.get(Task, []) if (t.tenant_id, t.id) == (tenant, identity)), None
        )
        if row is None:
            return None
        dispatch = next(d for d in self.rows[TemporalDispatchRecord] if d.target_id == identity)
        return TaskRecord(
            id=row.id,
            tenant_id=row.tenant_id,
            business_key=row.business_key,
            organization_id=row.organization_id,
            workspace_id=row.workspace_id,
            requester_principal_id=row.requester_principal_id,
            owner_principal_id=row.owner_principal_id,
            employee_release_id=row.employee_release_id,
            goal=row.goal,
            risk_level=row.risk_level,
            input_manifest=row.input_manifest,
            input_digest=row.input_digest,
            version=row.version or 1,
            created_at=row.created_at or datetime.now(UTC),
            dispatch_id=dispatch.id,
            dispatch_status=dispatch.status,
            inputs=(),
            deliverables=(),
            execution=self.projections.get(row.id),
        )

    async def get_task(self, subject: AuthorizationSubject, identity: UUID) -> TaskRecord:
        result = await self.task_service.get_task(subject, identity)
        if self.after_task_read is not None:
            self.denied_actions.add(self.after_task_read)
        return result
