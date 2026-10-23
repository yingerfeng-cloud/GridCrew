"""Production approval/preview/write checks; SQL, IAM identities/native/predecessor are ports.

The human round and command use the original stores. A test predecessor port is
explicit: these probes do not claim an actual earlier File Skill result graph.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation, PlatformService, WorkspaceRecord
from gridcrew_contracts import ApprovalCommandMessage
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import FileVerificationOutput
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentReceipt,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalReference,
)
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.approval_activities import SqlApprovalActivityStore
from gridcrew_persistence.approval_authorizations import SqlApprovalDecisionAuthorizations
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.publication_authorizations import SqlPublicationSendAuthorizations
from gridcrew_persistence.publication_write_checks import (
    PublicationNativeVerifier,
    SqlPublicationWriteChecks,
)
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects
from gridcrew_persistence.task_publication_dispatches import SqlTaskPublicationDispatches
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_round import ApprovalRoundFixture, RoundNative
from tests.fixtures.m3_publication_previews import PreviewFixture, PreviewRows


class PublicationStepNativeDouble:
    calls = 0
    attempt = 1
    denied = False
    on_call: Any = None

    async def verify(self, binding: ModelExecutionBinding, request: TaskAgentStepRequest) -> None:
        self.calls += 1
        if self.on_call is not None:
            self.on_call(self.calls)
        if self.denied:
            raise ModelExecutionProofRejected("synthetic.publication.write.cancelled")
        assert request.approval is not None
        assert binding.run_generation == request.decision.inputs.context.run_generation

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: TaskAgentStepRequest
    ) -> TaskAgentNativeAttempt:
        await self.verify(binding, request)
        return TaskAgentNativeAttempt(
            binding=binding,
            activity_id=f"synthetic-approved-{request.step.step_key}",
            attempt=self.attempt,
            request_checksum=task_step_request_checksum(request),
        )


class PredecessorProofDouble:
    """Result-provenance port; not an actual produced Skill receipt/Evidence graph."""

    def __init__(self, expected: TaskAgentReceipt, value: FileVerificationOutput) -> None:
        self.expected, self.value = expected, value
        self.denied, self.calls = False, 0

    async def read(self, request: TaskAgentStepRequest) -> dict[str, FileVerificationOutput]:
        self.calls += 1
        if self.denied or request.dependencies != (self.expected,):
            raise InvalidMutation("synthetic.publication.predecessor.proof_unavailable")
        return {self.expected.step_key: self.value}


class PublicationWriteFixture:
    p: PreviewFixture
    base: ApprovalRoundFixture
    request: TaskAgentStepRequest
    native: PublicationStepNativeDouble
    predecessor: PredecessorProofDouble
    workspace: WorkspaceRecord
    checks: SqlPublicationWriteChecks
    store: SqlTaskPublicationDispatches
    prior: TaskAgentReceipt

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        origin: str = "http://127.0.0.1:18391",
        *,
        row_type: type[PreviewRows] = PreviewRows,
    ) -> "PublicationWriteFixture":
        self = cls()
        self.p = await PreviewFixture.create(
            monkeypatch, origin, with_rounds=True, row_type=row_type
        )
        self.base = cast(ApprovalRoundFixture, self.p.base)
        self.base.producer._authorization = self.p.authorization
        sessions = cast(async_sessionmaker[AsyncSession], self.p.database)
        self.base.round_reader = SqlTaskAgentApprovalSubjects(
            self.base.producer, self.p.authorization, RoundNative(self.base), self.p.evidence
        )
        self.base.approval_store = SqlApprovalActivityStore(
            sessions,
            self.p.authorization,
            self.base.round_reader,
            SqlApprovalDecisionAuthorizations(
                sessions,
                self.p.authorization,
                self.base.collector,
                self.p.blobs,
                environment="test",
            ),
        )
        self.native = PublicationStepNativeDouble()
        c = self.base.decision_request.inputs.context
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        self.workspace = WorkspaceRecord(
            c.scope.workspace_id,
            c.scope.tenant_id,
            c.scope.organization_id,
            "isolated",
            "Isolated publication",
            "active",
            1,
        )
        return self

    def frame(self, reference: TaskAgentApprovalReference) -> None:
        document = TaskAgentApprovalDocument.model_validate(
            self.base.subject_operations[reference.operation_id].external_receipt
        )
        self.base.frame = agent_approval_workflow_input(document, reference)

    async def approve(
        self, *, condition_limit: int | None = None, decision: str = "approved"
    ) -> TaskAgentStepRequest:
        reference = await self.p.approvals.prepare(self.base.request)
        self.frame(reference)
        await self.base.approval_store.begin(
            self.base.frame,
            workflow_id=self.base.frame.child_workflow_id,
            run_id="synthetic-publication-human-child",
        )
        command = self.base.command(
            "conditionally_approved" if condition_limit else decision,
            conditions={"max_output_bytes": condition_limit} if condition_limit else None,
        )
        result = await self.base.approval_store.decide(
            ApprovalCommandMessage(
                tenant_id=self.base.task.tenant_id,
                task_id=self.base.task.id,
                approval_id=self.base.frame.approval_id,
                command_id=command.command_id,
                round=1,
            ),
            workflow_id=self.base.frame.child_workflow_id,
            run_id="synthetic-publication-human-child",
        )
        outcome = result.approval_outcome
        assert outcome is not None
        document = TaskAgentApprovalDocument.model_validate(
            self.base.subject_operations[reference.operation_id].external_receipt
        )
        paused, resumed = document.prepared_at + timedelta(microseconds=1), datetime.now(UTC)
        credit = (self.base.decision_request.inputs.deadline - paused) // timedelta(microseconds=1)
        approval = TaskAgentApprovalExecution(
            approval_id=reference.approval_id,
            round=1,
            subject_digest=reference.subject_checksum,
            preparation_operation_id=reference.operation_id,
            preparation_checksum=reference.document_checksum,
            plan_checksum=document.subject.plan_checksum,
            child_workflow_id=self.base.frame.child_workflow_id,
            child_run_id="synthetic-publication-human-child",
            outcome_checksum=payload_checksum(outcome.model_dump(mode="json")),
            original_deadline=self.base.decision_request.inputs.deadline,
            approval_deadline=self.base.frame.deadline_at,
            paused_at=paused,
            resumed_at=resumed,
            remaining_microseconds=credit,
            deadline=min(resumed + timedelta(microseconds=credit), self.base.frame.deadline_at),
            max_output_bytes=condition_limit,
        )
        plan = await self.base.plan_reader.read(self.base.decision_request)
        prior_step = plan.steps[0]
        self.prior = TaskAgentReceipt(
            execution_id=uuid4(),
            step_key=prior_step.step_key,
            capability=prior_step.capability,
            output=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="e" * 64),
            evidence_id=uuid4(),
            evidence_checksum="f" * 64,
            tool_operations=1,
        )
        request = TaskAgentStepRequest(
            decision=self.base.decision_request,
            step=plan.steps[1],
            dependencies=(self.prior,),
            approval=approval,
        )
        self.bind(request, self.prior)
        return request

    def bind(
        self,
        request: TaskAgentStepRequest,
        prior: TaskAgentReceipt,
        native: PublicationNativeVerifier | None = None,
    ) -> None:
        self.request, self.prior = request, prior
        loaded = self.base.d.m.sources[1]
        self.predecessor = PredecessorProofDouble(
            self.prior,
            FileVerificationOutput(
                artifact=self.base.decision_request.inputs.input_references[1],
                media_type="text/plain",
                size_bytes=loaded.size_bytes,
                line_count=1,
                checks=("version", "sha256", "size", "media_type", "utf8"),
            ),
        )

        async def workspace(*_: object) -> WorkspaceRecord:
            return self.workspace

        self.checks = SqlPublicationWriteChecks(
            self.base.producer,
            native or self.native,
            self.p.checks,
            self.p.evidence,
            cast(SqlTaskCapabilityOutputs, self.predecessor),
            cast(PlatformService, SimpleNamespace(get_workspace=workspace)),
        )
        self.store = SqlTaskPublicationDispatches(
            self.checks,
            authorizations=SqlPublicationSendAuthorizations(
                self.checks.sessions,
                self.p.authorization,
                self.base.collector,
                self.p.blobs,
                environment="test",
            ),
        )
