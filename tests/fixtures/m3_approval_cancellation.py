"""Real approval and Task cleanup stores; SQL/IAM/blob/native are explicit boundaries."""

import copy
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_contracts import TaskWorkflowInput
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_persistence.models import (
    ActivityOperation,
    ApprovalRound,
    AuditEvent,
    CompensationReceipt,
    DigitalEmployee,
    Evidence,
    InputRequest,
    OutboxEvent,
    TaskDeliverable,
    TenantMembership,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_approval_cancellation import SqlTaskAgentApprovalCancellation
from gridcrew_persistence.task_agent_control_facts import task_control_context
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_approval_round import ApprovalRoundFixture


class CancellationFixture(ApprovalRoundFixture):
    fail_on: type[object] | None = None

    async def scalar(self, query: Any) -> Any:
        cls = query.column_descriptions[0].get("entity")
        params = query.compile().params
        if cls is Evidence:
            return self.evidence.get(params.get("id_1"))
        if cls is TaskDeliverable:
            # No capability or Task delivery is created by this approval fixture.
            return None
        if cls is CompensationReceipt:
            return getattr(self, "cleanup_receipts", {}).get(
                params.get("compensation_operation_id_1")
            )
        if cls is WorkflowExecutionRun:
            return self.run
        if cls is ActivityOperation:
            identity = params.get("operation_id_1")
            if identity == self.operation.operation_id:
                return self.operation
            return self.subject_operations.get(identity)
        if cls is TenantMembership:
            return TenantMembership(
                id=self.original_actor.membership_id,
                tenant_id=self.task.tenant_id,
                principal_id=self.manifest.execution_principal_id,
                status="active",
            )
        if cls is DigitalEmployee and query.column_descriptions[0]["name"] == "DigitalEmployee":
            body = AssembledReleaseSnapshot.model_validate(self.release.snapshot)
            return DigitalEmployee(
                id=body.employee_id,
                tenant_id=self.task.tenant_id,
                principal_id=body.employee.principal_id,
                status="active",
            )
        return await super().scalar(query)

    async def scalars(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] is ActivityOperation:
            p = query.compile().params
            return SimpleNamespace(
                all=lambda: [
                    row
                    for row in self.subject_operations.values()
                    if row.tenant_id == p["tenant_id_1"]
                    and row.task_id == p["task_id_1"]
                    and row.operation_type == p["operation_type_1"]
                ]
            )
        if query.column_descriptions[0]["entity"] is InputRequest:
            # No input wait is opened in this approval-only fixture.
            assert query._limit_clause.value == 7
            return SimpleNamespace(all=lambda: [])
        if query.column_descriptions[0]["entity"] is not ApprovalRound:
            return await super().scalars(query)
        p = query.compile().params
        assert p["param_1"] == 65
        assert "approvals" in str(query.get_final_froms()[0])
        owned = {
            a.id
            for a in self.approvals.values()
            if (a.tenant_id, a.task_id, a.approval_type)
            == (p["tenant_id_2"], p["task_id_1"], p["approval_type_1"])
        }
        rows = [
            r
            for r in self.rounds.values()
            if r.approval_id in owned
            and r.tenant_id == p["tenant_id_1"]
            and r.target_action == p["target_action_1"]
            and r.status_view in p["status_view_1"]
        ]
        return SimpleNamespace(
            all=lambda: sorted(rows, key=lambda r: (r.approval_id, r.round))[:65]
        )

    async def get(self, cls: type[Any], identity: Any) -> Any:
        if cls in {AuditEvent, OutboxEvent}:
            key = "id" if cls is AuditEvent else "event_id"
            return next(
                (
                    r
                    for r in self.usage_events
                    if isinstance(r, cls) and getattr(r, key) == identity
                ),
                None,
            )
        return await super().get(cls, identity)

    def add(self, row: Any) -> None:
        if self.fail_on is not None and isinstance(row, self.fail_on):
            raise RuntimeError("synthetic.cancellation.transaction")
        if isinstance(row, CompensationReceipt):
            if not hasattr(self, "cleanup_receipts"):
                self.cleanup_receipts: dict[UUID, CompensationReceipt] = {}
            self.cleanup_receipts[row.compensation_operation_id] = row
        else:
            super().add(row)

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        receipts = copy.deepcopy(getattr(self, "cleanup_receipts", {}))
        try:
            async with super().begin():
                yield self
        except BaseException:
            self.cleanup_receipts = receipts
            raise

    @property
    def cleanup_request(self) -> TaskWorkflowInput:
        return TaskWorkflowInput(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            correlation_id="synthetic-cleanup",
            trace_id="a" * 32,
            projection_sequence=5,
        )

    async def close(self, native: "CancellationNative | None") -> None:
        request = self.cleanup_request
        async with self.begin():
            context = await task_control_context(
                cast(AsyncSession, self),
                request,
                namespace=self.chain.namespace,
                workflow_id=self.chain.workflow_id,
                run_id=self.chain.current_run_id,
            )
            await SqlTaskAgentApprovalCancellation(native).close(
                cast(AsyncSession, self),
                context,
                request,
                SqlTaskAgentControlStore._cleanup_context(context, request),
            )


class CancellationNative:
    def __init__(self, f: CancellationFixture) -> None:
        self.f = f
        self.time = datetime.now(UTC) - timedelta(milliseconds=1)
        self.denied = False
        self.calls = 0
        self.fail_after: int | None = None

    async def verify_task(self, binding: ModelExecutionBinding, request: TaskWorkflowInput) -> None:
        self.calls += 1
        assert request == self.f.cleanup_request
        if binding != self.f.frame.parent or self.denied or self.calls == self.fail_after:
            raise ModelExecutionProofRejected("synthetic.cleanup.native_unavailable")

    async def cancelled_at(
        self, frame: TaskAgentApprovalWorkflowInput, child_run_id: str
    ) -> datetime:
        assert frame == self.f.frame and child_run_id == "synthetic-child-run"
        if self.denied:
            raise ModelExecutionProofRejected("synthetic.cleanup.child_not_cancelled")
        return self.time


async def cancellation_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[CancellationFixture, CancellationNative]:
    f = cast(CancellationFixture, await CancellationFixture.create(monkeypatch))
    f.task.version = 1
    await f.open_round()
    # Align the actual assembled ownership columns used by the original control reader.
    body = AssembledReleaseSnapshot.model_validate(f.release.snapshot)
    f.release.digital_employee_id = body.employee_id
    return f, CancellationNative(f)
