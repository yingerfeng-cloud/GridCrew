"""Actual subject/source/approval stores with explicit SQL, IAM, blob and native doubles."""

import copy
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationService
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval import Risk, TaskAgentApprovalDocument
from gridcrew_contracts.task_agent_approval_round import (
    ApprovalRoundPhase,
    TaskAgentApprovalWorkflowInput,
    agent_approval_workflow_input,
)
from gridcrew_persistence.approval_activities import SqlApprovalActivityStore
from gridcrew_persistence.approval_authorizations import SqlApprovalDecisionAuthorizations
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    ApprovalRound,
    CommandReceipt,
    DigitalEmployee,
    Principal,
    TaskCommand,
    WorkflowExecutionChain,
)
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture


class RoundAuthorization(AuthorizationService):
    def __init__(self, f: "ApprovalRoundFixture") -> None:
        super().__init__(f.control_authorization.iam, f.control_authorization.iam)


class RoundNative:
    def __init__(self, f: "ApprovalRoundFixture") -> None:
        self.f = f

    async def verify(
        self, request: TaskAgentApprovalWorkflowInput, phase: ApprovalRoundPhase
    ) -> None:
        self.f.round_native_calls += 1
        if self.f.round_native_denied or request != self.f.frame:
            raise ModelExecutionProofRejected("synthetic.round.not_current")
        assert phase in {"begin", "decide", "timeout"}


class ApprovalRoundFixture(ApprovalSubjectFixture):
    approvals: dict[UUID, Approval]
    rounds: dict[tuple[UUID, int], ApprovalRound]
    commands: dict[UUID, TaskCommand]
    decisions: list[ApprovalDecision]
    command_receipts: list[CommandReceipt]
    frame: TaskAgentApprovalWorkflowInput
    round_reader: SqlTaskAgentApprovalSubjects
    approval_store: SqlApprovalActivityStore
    round_native_calls: int
    round_native_denied: bool
    timeout_actor: UUID

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        dependency_risk: Risk | None = None,
        *,
        prepare_subject: bool = True,
        automatic_seconds: int | None = None,
        with_escalation: bool = True,
    ) -> "ApprovalRoundFixture":
        self = cast(
            ApprovalRoundFixture,
            await super().create(
                monkeypatch,
                dependency_risk,
                automatic_seconds=automatic_seconds,
                with_escalation=with_escalation,
            ),
        )
        self.approvals, self.rounds, self.commands = {}, {}, {}
        # Software SQL ports do not run the table's INSERT defaults.
        self.task.version = 1
        self.decisions, self.command_receipts = [], []
        self.round_native_calls, self.round_native_denied = 0, False
        self.timeout_actor = uuid4()
        self.principals[self.timeout_actor] = Principal(
            id=self.timeout_actor, actor_type="digital_employee", status="active"
        )
        if prepare_subject:
            reference = await self.subject_preparer.prepare(self.request)
            document = TaskAgentApprovalDocument.model_validate(
                self.subject_operations[reference.operation_id].external_receipt
            )
            self.frame = agent_approval_workflow_input(document, reference)
        authorization = cast(AuthorizationService, RoundAuthorization(self))
        self.round_reader = SqlTaskAgentApprovalSubjects(
            self.producer, authorization, RoundNative(self)
        )
        self.approval_store = SqlApprovalActivityStore(
            cast(async_sessionmaker[AsyncSession], self),
            authorization,
            self.round_reader,
            SqlApprovalDecisionAuthorizations(
                cast(async_sessionmaker[AsyncSession], self),
                authorization,
                self.collector,
                self.blobs,
                environment="test",
            ),
        )
        return self

    async def open_round(self) -> TaskAgentApprovalWorkflowInput:
        opened = await self.approval_store.begin(
            self.frame, workflow_id=self.frame.child_workflow_id, run_id="synthetic-child-run"
        )
        assert isinstance(opened, TaskAgentApprovalWorkflowInput)
        return opened

    def command(
        self,
        decision: str = "approved",
        *,
        conditions: dict[str, object] | None = None,
        reason: str = "Synthetic protected subject review",
    ) -> TaskCommand:
        now = datetime.now(UTC)
        row = TaskCommand(
            tenant_id=self.task.tenant_id,
            command_id=uuid4(),
            schema_version=1,
            task_id=self.task.id,
            command_type="approval_decide",
            target_input_round=None,
            target_approval_round=self.frame.round,
            expected_task_version=self.task.version,
            actor_id=self.frame.approver_principal_id,
            organization_id=self.task.organization_id,
            workspace_id=self.task.workspace_id,
            payload={
                "approval_id": str(self.frame.approval_id),
                "subject_digest": self.frame.subject_digest,
                "decision": decision,
                "conditions": conditions
                if conditions is not None
                else {
                    "require_source_checksum": self.decision_request.inputs.input_references[
                        0
                    ].checksum
                }
                if decision == "conditionally_approved"
                else None,
                "reason": reason,
            },
            payload_hash="a" * 64,
            correlation_id="synthetic-round-command",
            trace_id="a" * 32,
            expires_at=now + timedelta(hours=1),
        )
        row.payload_hash = hashlib.sha256(
            json.dumps(
                {
                    "task_id": str(row.task_id),
                    "organization_id": str(row.organization_id),
                    "workspace_id": str(row.workspace_id),
                    "approval_id": row.payload["approval_id"],
                    "round": row.target_approval_round,
                    "command_id": str(row.command_id),
                    "actor_id": str(row.actor_id),
                    "payload": row.payload,
                },
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode()
        ).hexdigest()
        self.commands[row.command_id] = row
        return row

    async def scalar(self, query: Any) -> Any:
        cls = query.column_descriptions[0].get("entity")
        params = query.compile().params
        if cls is Approval:
            return getattr(self, "approvals", {}).get(params.get("id_1"))
        if cls is ApprovalRound:
            return getattr(self, "rounds", {}).get(
                (params.get("approval_id_1"), params.get("round_1"))
            )
        if cls is TaskCommand:
            return self.commands.get(params.get("command_id_1"))
        if cls is ApprovalDecision:
            rows = [
                r
                for r in self.decisions
                if ("approval_id_1" not in params or r.approval_id == params["approval_id_1"])
                and ("command_id_1" not in params or r.command_id == params["command_id_1"])
                and ("round_1" not in params or r.round == params["round_1"])
            ]
            if not rows:
                return None
            return rows[0].id if query.column_descriptions[0]["name"] == "id" else rows[0]
        if cls is CommandReceipt:
            command_rows = [
                r for r in self.command_receipts if r.command_id == params.get("command_id_1")
            ]
            if "phase_1" in params:
                command_rows = [r for r in command_rows if r.phase in params["phase_1"]]
            row = max(command_rows, key=lambda r: r.receipt_sequence) if command_rows else None
            if query.column_descriptions[0]["name"] == "receipt_sequence":
                return row.receipt_sequence if row else None
            return row
        if cls is WorkflowExecutionChain:
            return (
                self.chain.current_generation
                if query.column_descriptions[0]["name"] == "current_generation"
                else self.chain
            )
        if cls is DigitalEmployee:
            return self.timeout_actor
        return await super().scalar(query)

    async def get(self, cls: type[Any], identity: Any) -> Any:
        if cls is Principal:
            return self.principals.get(identity)
        return await super().get(cls, identity)

    def add(self, row: Any) -> None:
        if isinstance(row, Approval):
            self.approvals[row.id] = row
        elif isinstance(row, ApprovalRound):
            self.rounds[row.approval_id, row.round] = row
        elif isinstance(row, ApprovalDecision):
            self.decisions.append(row)
        elif isinstance(row, CommandReceipt):
            self.command_receipts.append(row)
        elif isinstance(row, TaskCommand):
            self.commands[row.command_id] = row
        else:
            super().add(row)

    def add_all(self, rows: Any) -> None:
        for row in rows:
            self.add(row)

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        names = ("approvals", "rounds", "commands", "decisions", "command_receipts", "evidence")
        before = {name: copy.deepcopy(getattr(self, name, None)) for name in names}
        try:
            async with super().begin():
                yield self
        except BaseException:
            for name, value in before.items():
                if value is not None:
                    setattr(self, name, value)
            raise
