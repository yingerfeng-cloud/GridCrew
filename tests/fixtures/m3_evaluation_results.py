"""Actual collector/writer with explicit SQL transactions, IAM and original-source ports.

This exercises storage orchestration, not PostgreSQL locks/triggers or 180 real
model executions. One path also reuses the actual journal graph reader over its
SQLite source, M1 memory store and native SDK ports.
"""

import asyncio
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from gridcrew_application.artifacts import ArtifactUploadRecord, EvidenceRecord
from gridcrew_application.evaluation_results import EvaluationResultAccess, EvaluationResultService
from gridcrew_contracts.evaluation_results import CaptureEvaluationResult
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_persistence.artifacts import _evidence_record
from gridcrew_persistence.evaluation_result_models import (
    EvaluationCaseResult,
    EvaluationRoundResult,
)
from gridcrew_persistence.evaluation_results import SqlEvaluationResults
from gridcrew_persistence.models import Evidence, OutboxEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture


class ResultTransaction:
    def __init__(self, port: "ResultSqlPort") -> None:
        self.port = port

    async def __aenter__(self) -> None:
        await self.port.lock.acquire()
        self.before = {k: list(v) for k, v in self.port.f.rows.items()}

    async def __aexit__(self, error: object, *_: object) -> None:
        try:
            if error is None:
                await self.port.flush()
            else:
                self.port.f.rows = self.before
        except BaseException:
            self.port.f.rows = self.before
            raise
        finally:
            self.port.pending = []
            self.port.lock.release()


class ResultSqlPort:
    def __init__(self, x: JudgmentFixture) -> None:
        self.x, self.f = x, x.f
        self.pending: list[Any] = []
        self.lock = asyncio.Lock()
        self.flushes = 0
        self.fail_at_flush: int | None = None
        self.after_flush: Any = None

    def __call__(self) -> "ResultSqlPort":
        return self

    async def __aenter__(self) -> "ResultSqlPort":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> ResultTransaction:
        return ResultTransaction(self)

    async def execute(self, *_: object) -> None:
        pass

    async def get(self, model: type[Any], identity: Any) -> Any:
        return await self.f.get(model, identity)

    async def scalar(self, query: Any) -> Any:
        assert query.column_descriptions[0]["entity"] is OutboxEvent
        p = query.compile().params
        return next(
            (
                r
                for r in self.f.rows.get(OutboxEvent, [])
                if r.tenant_id == p["tenant_id_1"] and r.idempotency_key == p["idempotency_key_1"]
            ),
            None,
        )

    async def scalars(self, query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        assert model in (EvaluationCaseResult, EvaluationRoundResult)
        p = query.compile().params
        values = sorted(
            (
                r
                for r in self.f.rows.get(model, [])
                if r.tenant_id == p["tenant_id_1"] and r.result_id == p["result_id_1"]
            ),
            key=lambda r: (r.round_number, getattr(r, "case_id", "")),
        )
        return SimpleNamespace(all=lambda: values)

    def add(self, row: Any) -> None:
        self.pending.append(row)

    async def flush(self) -> None:
        # Yield at a storage boundary so concurrent writers actually contend for
        # this explicit transaction-port lock; this is not a PostgreSQL lock test.
        await asyncio.sleep(0)
        self.flushes += 1
        if self.flushes == self.fail_at_flush:
            raise RuntimeError("explicit SQL storage failure")
        for row in self.pending:
            self.f.rows.setdefault(type(row), []).append(copy(row))
        self.pending = []
        if self.after_flush:
            self.after_flush(self.flushes)


@dataclass
class ResultFixture:
    x: JudgmentFixture
    port: ResultSqlPort
    store: SqlEvaluationResults
    service: EvaluationResultService
    request: CaptureEvaluationResult

    @classmethod
    async def create(
        cls,
        root: Path,
        *,
        original_journal: bool = False,
        rules: FrozenEvaluationRules | None = None,
        usage_based_enabled: bool = False,
    ) -> "ResultFixture":
        x = await JudgmentFixture.create(
            root,
            original_journal=original_journal,
            rules=rules,
            usage_based_enabled=usage_based_enabled,
        )
        f = x.f
        if not original_journal:
            closing = await f.closing.collect(f.subject, f.identity, "result-source-closing")
            x.journal = x.journal.model_copy(update={"closing": closing})
        port = ResultSqlPort(x)
        store = SqlEvaluationResults(
            cast(async_sessionmaker[AsyncSession], port), f.actual_authorization
        )

        async def find_upload(
            tenant: UUID, collector: UUID, operation: UUID
        ) -> ArtifactUploadRecord | None:
            upload = f.m1.uploads.get(operation)
            if upload is None or (upload.artifact.tenant_id, upload.actor_id) != (
                tenant,
                collector,
            ):
                return None
            return upload

        store._round_upload = find_upload  # type: ignore[method-assign]
        original = f.m1.get_evidence

        async def evidence(tenant: UUID, identity: UUID) -> EvidenceRecord | None:
            row = next(
                (v for v in f.rows.get(Evidence, []) if (v.tenant_id, v.id) == (tenant, identity)),
                None,
            )
            return _evidence_record(row) if row is not None else await original(tenant, identity)

        f.m1.get_evidence = evidence  # type: ignore[method-assign]
        service = EvaluationResultService(
            x.service,
            EvaluationResultAccess(f.actual_authorization, f.query_service),
            f.artifacts,
            store,
        )
        return cls(
            x,
            port,
            store,
            service,
            CaptureEvaluationResult(
                run_id=f.identity, journal_collection_id=x.journal.closing.collection_id
            ),
        )
