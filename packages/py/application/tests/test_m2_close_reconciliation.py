"""A missing Temporal History is unknown, not a fabricated close fact."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from gridcrew_application import (
    AuthorizationService,
    OpenWorkflowExecution,
    TemporalDispatchService,
    TemporalDispatchStore,
    TemporalStartClient,
    WorkerBuildObservation,
    WorkflowCloseReceipt,
    WorkflowHistoryUnavailable,
)


class _Store:
    def __init__(self, executions: tuple[OpenWorkflowExecution, ...]) -> None:
        self.executions = executions
        self.unknown: list[OpenWorkflowExecution] = []
        self.closed: list[tuple[OpenWorkflowExecution, WorkflowCloseReceipt]] = []

    async def open_executions(self, *, limit: int) -> tuple[OpenWorkflowExecution, ...]:
        return self.executions[:limit]

    async def mark_history_unavailable(self, execution: OpenWorkflowExecution) -> None:
        self.unknown.append(execution)

    async def record_close(
        self, execution: OpenWorkflowExecution, receipt: WorkflowCloseReceipt
    ) -> None:
        self.closed.append((execution, receipt))

    async def record_worker_builds(
        self, execution: OpenWorkflowExecution, observations: tuple[WorkerBuildObservation, ...]
    ) -> None:
        assert observations == ()


class _Client:
    def __init__(self, missing_run_id: str, receipt: WorkflowCloseReceipt) -> None:
        self.missing_run_id = missing_run_id
        self.receipt = receipt

    async def observe_worker_builds(
        self, execution: OpenWorkflowExecution
    ) -> tuple[WorkerBuildObservation, ...]:
        return ()

    async def describe_close(self, execution: OpenWorkflowExecution) -> WorkflowCloseReceipt | None:
        if execution.run_id == self.missing_run_id:
            raise WorkflowHistoryUnavailable("history is outside the test server")
        return self.receipt


async def test_missing_history_does_not_block_later_verified_close() -> None:
    tenant_id = uuid4()
    missing = OpenWorkflowExecution(tenant_id, uuid4(), "default", "missing", str(uuid4()))
    verified = OpenWorkflowExecution(tenant_id, uuid4(), "default", "verified", str(uuid4()))
    receipt = WorkflowCloseReceipt("completed", datetime.now(UTC), 17)
    store = _Store((missing, verified))
    client = _Client(missing.run_id, receipt)
    service = TemporalDispatchService(
        cast(AuthorizationService, object()),
        cast(TemporalDispatchStore, store),
        cast(TemporalStartClient, client),
        environment="test",
    )

    assert await service.reconcile_closed(limit=2) == 1
    assert store.unknown == [missing]
    assert store.closed == [(verified, receipt)]
