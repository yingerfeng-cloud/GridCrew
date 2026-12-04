"""Actual approval history reader with explicit SQL/native-metadata software ports.

The producer records the real private IAM envelope. The native port deliberately
has no parent-applied approval fact, so it cannot establish native decision or
whole-case privacy coverage. No service, database or model is contacted.
"""

from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationSubject, TaskRecord, TaskService, TaskStore
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactService,
    ArtifactStore,
    EvidenceRecord,
)
from gridcrew_contracts.approval_authorizations import HumanDecision
from gridcrew_contracts.evaluation_approval_authorizations import (
    HistoricalApprovalAuthorizationSources,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    EvaluationNativeTarget,
)
from gridcrew_persistence.evaluation_approval_authorizations import (
    SqlEvaluationApprovalAuthorizations,
)
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    ApprovalRound,
    CommandReceipt,
    Evidence,
    Task,
    TaskCommand,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_authorizations import approval_authorization_fixture


class RowsResult:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def __iter__(self) -> Iterator[Any]:
        return iter(self.rows)

    def all(self) -> list[Any]:
        return self.rows


class ApprovalHistoryRows:
    def __init__(self, producer: Any) -> None:
        self.producer, self.f = producer, producer.f
        self.queries = 0
        self.on_query: Callable[[Any, dict[str, Any]], None] | None = None
        self.created_at = self.f.task.created_at or datetime.now(UTC)

    def __call__(self) -> "ApprovalHistoryRows":
        return self

    async def __aenter__(self) -> "ApprovalHistoryRows":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def parameters(self, query: Any) -> tuple[Any, dict[str, Any]]:
        self.queries += 1
        model = query.column_descriptions[0]["entity"]
        values = query.compile().params
        if self.on_query is not None:
            self.on_query(model, values)
        return model, values

    async def scalar(self, query: Any) -> Any:
        model, params = self.parameters(query)
        assert model is Task, "Unexpected approval inventory scalar query"
        task = self.f.task
        return (
            task if (task.tenant_id, task.id) == (params["tenant_id_1"], params["id_1"]) else None
        )

    async def scalars(self, query: Any) -> RowsResult:
        model, params = self.parameters(query)
        if model is Evidence:
            assert params["verification_details_1"] == "task_id"
            rows = [
                row
                for row in self.f.evidence.values()
                if row.tenant_id == params["tenant_id_1"]
                and (
                    (
                        row.source_kind == params["source_kind_1"]
                        and row.verification_details.get("task_id") == params["param_1"]
                    )
                    or row.id in params["id_1"]
                )
            ]
            return RowsResult(rows[: params["param_2"]])
        candidates = {
            Approval: tuple(self.f.approvals.values()),
            ApprovalRound: tuple(self.f.rounds.values()),
            ApprovalDecision: tuple(self.f.decisions),
            TaskCommand: tuple(self.f.commands.values()),
            CommandReceipt: tuple(self.f.command_receipts),
        }
        assert model in candidates, "Unexpected approval inventory collection query"
        limit = params.pop("param_1")

        def matches(row: Any) -> bool:
            for key, value in params.items():
                actual = getattr(row, key.rsplit("_", 1)[0])
                if actual not in value if isinstance(value, list) else actual != value:
                    return False
            return True

        return RowsResult([row for row in candidates[model] if matches(row)][:limit])

    async def get_task(self, tenant_id: UUID, task_id: UUID) -> TaskRecord | None:
        task = self.f.task
        if (task.tenant_id, task.id) != (tenant_id, task_id):
            return None
        return TaskRecord(
            id=task.id,
            tenant_id=task.tenant_id,
            business_key="synthetic-approval-history",
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
            requester_principal_id=task.requester_principal_id,
            owner_principal_id=task.owner_principal_id,
            employee_release_id=task.employee_release_id,
            goal="Read original synthetic human decisions",
            risk_level=task.risk_level,
            input_manifest=deepcopy(task.input_manifest),
            input_digest=task.input_digest,
            version=task.version,
            created_at=self.created_at,
            dispatch_id=UUID(int=111),
            dispatch_status="acknowledged",
            inputs=(),
            deliverables=(),
            execution=None,
        )

    async def get_evidence(self, tenant_id: UUID, identity: UUID) -> EvidenceRecord | None:
        row = self.f.evidence.get(identity)
        if row is None or row.tenant_id != tenant_id:
            return None
        return EvidenceRecord(
            **{field.name: deepcopy(getattr(row, field.name)) for field in fields(EvidenceRecord)}
        )


@dataclass
class ApprovalAuthorizationReadFixture:
    producer: Any
    reader: SqlEvaluationApprovalAuthorizations
    native: EvaluationCaseNativeSources
    subject: AuthorizationSubject
    rows: ApprovalHistoryRows
    blobs: Any

    async def read(self) -> HistoricalApprovalAuthorizationSources:
        return await self.reader.read(self.subject, self.native)


async def approval_authorization_read_fixture(
    monkeypatch: pytest.MonkeyPatch, *, decision: HumanDecision = "approved", produce: bool = True
) -> ApprovalAuthorizationReadFixture:
    p = await approval_authorization_fixture(monkeypatch, decision=decision, produce=produce)
    f, rows = p.f, ApprovalHistoryRows(p)
    tasks = TaskService(p.authorization, cast(TaskStore, rows), environment="test")
    artifacts = ArtifactService(
        p.authorization,
        cast(ArtifactStore, rows),
        cast(ArtifactObjectStore, f.blobs),
        environment="test",
        max_upload_bytes=262144,
    )
    parent, now = f.frame.parent, datetime.now(UTC)
    target = EvaluationNativeTarget(
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        organization_id=f.task.organization_id,
        workspace_id=f.task.workspace_id,
        execution_principal_id=f.frame.execution_principal_id,
        namespace=parent.namespace,
        workflow_id=parent.workflow_id,
        run_id=parent.run_id,
        run_generation=parent.run_generation,
        workflow_build_id=parent.workflow_build_id,
        input_digest=f.task.input_digest,
        release_checksum=f.release.checksum,
    )
    native = EvaluationCaseNativeSources(
        run_id=uuid4(),
        run_checksum="a" * 64,
        round_number=1,
        case_id="delivery_review-N01",
        task_id=f.task.id,
        runs=(
            EvaluationNativeRun(
                target=target,
                status="failed",
                started_at=now - timedelta(seconds=1),
                closed_at=now,
                observed_at=now,
                next_run_id=None,
                first_run_id=parent.run_id,
                started_input_checksum="b" * 64,
                continued_input_checksum=None,
                memo_checksum="c" * 64,
                event_count=2,
                history_bytes=64,
                history_checksum="d" * 64,
                worker_build_ids=(),
                cancel_requested=False,
                activities=(),
                result=None,
                failure_code="synthetic.closed",
            ),
        ),
    )
    reader = SqlEvaluationApprovalAuthorizations(
        cast(async_sessionmaker[AsyncSession], rows),
        p.authorization,
        tasks,
        artifacts,
        f.blobs,
        environment="test",
    )
    return ApprovalAuthorizationReadFixture(p, reader, native, f.collector, rows, f.blobs)
