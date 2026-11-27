"""Actual collector/store/service algorithms with explicit native-case, IAM and SQL ports.

The native Workflow tests replace only the existing source/SQL boundaries. The
closing port collects a legacy nonexclusive journal, deliberately retaining an
unknown result; this fixture proves neither real models nor exclusive fencing.
"""

import asyncio
from copy import copy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from gridcrew_application import AuthorizationSubject, task_workflow_id
from gridcrew_application.evaluation_journal_closings import EvaluationJournalClosingService
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_workflow import (
    EvaluationWorkflowAuthority,
    EvaluationWorkflowIntent,
    EvaluationWorkflowService,
    evaluation_collection_key,
)
from gridcrew_application.tasks import TaskProjectionRecord
from gridcrew_contracts.evaluation_journal_closings import EvaluationJournalClosingReceipt
from gridcrew_contracts.evaluation_workflow import evaluation_dispatch_id
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
from gridcrew_persistence.models import Principal, TemporalDispatchRecord
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_results import ResultFixture


class IntentTransaction:
    def __init__(self, port: "IntentSqlPort") -> None:
        self.port = port

    async def __aenter__(self) -> None:
        await self.port.lock.acquire()
        self.before = {k: [copy(row) for row in v] for k, v in self.port.f.x.f.rows.items()}

    async def __aexit__(self, error: object, *_: object) -> None:
        if error is not None:
            self.port.f.x.f.rows = self.before
        self.port.lock.release()


class IntentSqlPort:
    def __init__(self, f: ResultFixture) -> None:
        self.f = f
        self.lock = asyncio.Lock()
        self.queries: list[str] = []

    def __call__(self) -> "IntentSqlPort":
        return self

    async def __aenter__(self) -> "IntentSqlPort":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> IntentTransaction:
        return IntentTransaction(self)

    async def flush(self) -> None:
        await asyncio.sleep(0)

    async def scalar(self, query: Any) -> Any:
        self.queries.append(str(query))
        model = query.column_descriptions[0]["entity"]
        assert model in {TemporalDispatchRecord, EvaluationRun, Principal}
        params = query.compile().params
        rows = self.f.x.f.rows.get(model, [])
        for row in rows:
            if all(getattr(row, key.rsplit("_", 1)[0]) == value for key, value in params.items()):
                return row
        return None

    async def scalars(self, query: Any) -> Any:
        self.queries.append(str(query))
        assert query.column_descriptions[0]["entity"] is TemporalDispatchRecord
        p = query.compile().params
        assert p["kind_1"] == "evaluation" and "FOR UPDATE" in str(query)
        rows = [
            r
            for r in self.f.x.f.rows[TemporalDispatchRecord]
            if r.kind == "evaluation"
            and (
                (r.status in p["status_1"] and r.available_at <= p["available_at_1"])
                or (r.status == p["status_2"] and r.lease_expires_at <= p["lease_expires_at_1"])
            )
        ]
        rows.sort(key=lambda r: (r.available_at, r.id))
        from types import SimpleNamespace

        return SimpleNamespace(all=lambda: rows[: p["param_1"]])


class LegacyClosingPort:
    """A declared nonexclusive collector boundary; default composition never uses this."""

    def __init__(self, f: ResultFixture) -> None:
        self.f, self.calls = f, 0

    async def collect_quiescent(
        self, subject: AuthorizationSubject, run_id: UUID, key: str, *, interrupted: bool = False
    ) -> EvaluationJournalClosingReceipt:
        import hashlib

        self.calls += 1
        prefix = "interrupted-source-" if interrupted else "exclusive-source-"
        receipt = await self.f.x.f.closing.collect(
            subject, run_id, prefix + hashlib.sha256(key.encode()).hexdigest()
        )
        self.f.x.journal = self.f.x.journal.model_copy(update={"closing": receipt})
        return receipt


@dataclass
class WorkflowFixture:
    f: ResultFixture
    port: IntentSqlPort
    intents: SqlEvaluationWorkflowIntents
    intent: EvaluationWorkflowIntent
    service: EvaluationWorkflowService
    closing_port: LegacyClosingPort

    @classmethod
    async def create(cls, root: Path, *, segmented: bool = False) -> "WorkflowFixture":
        # Both profiles use the explicit journal port and retain unknown.
        rules = pinned_evaluation_rules(usage_based=True) if segmented else evaluation_rules()
        f = await ResultFixture.create(root, rules=rules, usage_based_enabled=segmented)
        port = IntentSqlPort(f)
        intents = SqlEvaluationWorkflowIntents(cast(async_sessionmaker[AsyncSession], port))
        row = next(r for r in f.x.f.rows[TemporalDispatchRecord] if r.kind == "evaluation")
        assert row.id == evaluation_dispatch_id(f.request.run_id)
        from gridcrew_contracts.evaluation_workflow import EvaluationWorkflowReference

        reference = EvaluationWorkflowReference.model_validate(row.payload["reference"])
        intent = await intents.load(reference)
        closing_port = LegacyClosingPort(f)
        service = EvaluationWorkflowService(
            EvaluationWorkflowAuthority(f.service._access, lambda: rules, environment="test"),
            f.x.f.boundaries._native,
            cast(EvaluationJournalClosingService, closing_port),
            f.service,
        )
        return cls(f, port, intents, intent, service, closing_port)

    def native_references_ready(self) -> None:
        f = self.f.x.f
        for assignment in self.f.x.cases.values():
            task = assignment.native.task_id
            f.projections[task] = TaskProjectionRecord(
                "succeeded",
                None,
                "fixture-native-boundary",
                task_workflow_id(f.subject.tenant_id, task),
                str(uuid4()),
                1,
                2,
                2,
                100,
                "temporal",
                datetime.now(UTC),
                datetime.now(UTC),
                "stale",
            )

    @property
    def key(self) -> str:
        return evaluation_collection_key(self.intent.reference)
