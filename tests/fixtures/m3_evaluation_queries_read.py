"""Actual evaluation reader/store algorithms with explicit SQL/IAM/native-case ports."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_queries import EvaluationQueryService
from gridcrew_contracts.evaluation_queries import EvaluationCollectionNative
from gridcrew_persistence.evaluation_queries import SqlEvaluationReadCatalog
from gridcrew_persistence.evaluation_result_models import EvaluationResult
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_workflow import IntentSqlPort, WorkflowFixture


class ReadCatalogPort(IntentSqlPort):
    async def scalars(self, query: Any) -> Any:
        self.queries.append(str(query))
        model = query.column_descriptions[0]["entity"]
        assert model in {EvaluationRun, EvaluationResult}
        p = query.compile().params
        assert "tenant_id_1" in p and "LIMIT" in str(query) and "OFFSET" in str(query)
        rows = self.f.x.f.rows.get(model, [])
        rows = [
            row
            for row in rows
            if row.tenant_id == p["tenant_id_1"]
            and (
                row.release_id == p["release_id_1"]
                if model is EvaluationRun
                else row.run_id == p["run_id_1"]
            )
        ]
        rows = sorted(rows, key=lambda r: (r.created_at, r.id), reverse=True)
        offset = query._offset_clause.value
        limit = query._limit_clause.value
        assert 1 <= limit <= 21
        return SimpleNamespace(all=lambda: [row.id for row in rows[offset : offset + limit]])


class NativeObservationPort:
    """Explicit native observation envelope; real SDK behavior has separate native tests."""

    def __init__(self, w: WorkflowFixture) -> None:
        self.w = w
        self.value: EvaluationCollectionNative | None = None
        self.error: Exception | None = None
        self.after: Any = None
        self.calls = 0

    async def observe(self, *_: Any, **__: Any) -> EvaluationCollectionNative | None:
        self.calls += 1
        if self.after:
            self.after()
        if self.error:
            raise self.error
        return self.value

    def running(self) -> None:
        from gridcrew_contracts.evaluation_workflow import evaluation_workflow_id

        r = self.w.intent.reference
        self.value = EvaluationCollectionNative(
            reference=r,
            namespace="explicit-native-port",
            workflow_id=evaluation_workflow_id(r.tenant_id, r.run_id),
            first_run_id="native-first",
            current_run_id="native-current",
            status="running",
            started_at=datetime.now(UTC),
            closed_at=None,
            observed_at=datetime.now(UTC),
        )


@dataclass
class QueryFixture:
    w: WorkflowFixture
    port: ReadCatalogPort
    catalog: SqlEvaluationReadCatalog
    observer: NativeObservationPort
    service: EvaluationQueryService

    @classmethod
    async def create(cls, root: Path) -> "QueryFixture":
        w = await WorkflowFixture.create(root)
        port = ReadCatalogPort(w.f)
        catalog = SqlEvaluationReadCatalog(cast(async_sessionmaker[AsyncSession], port))
        observer = NativeObservationPort(w)

        async def candidate(subject: Any, identity: UUID) -> Any:
            assert identity == w.f.x.f.history.receipt.release_id
            await w.f.x.f.query_service._read(subject, w.intent.reference.run_id)
            return w.f.x.f.history

        assembly = cast(AssemblyDraftService, SimpleNamespace(get_candidate_history=candidate))
        service = EvaluationQueryService(
            w.f.x.f.query_service, assembly, w.f.service, catalog, observer
        )
        return cls(w, port, catalog, observer, service)
