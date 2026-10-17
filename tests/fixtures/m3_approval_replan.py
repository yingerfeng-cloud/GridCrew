"""Actual review/input stores; SQL, IAM, model transport, blobs and native are doubles."""

import copy
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application import AuthorizationService, AuthorizationSubject
from gridcrew_application.agent_review_feedback import SYNTHETIC_REVIEW_FEEDBACK
from gridcrew_application.task_input_values import CheckedTaskAgentInputValues
from gridcrew_contracts import ApprovalCommandMessage
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_approval import Risk
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_contracts.task_agent_inputs import TaskAgentPreparationDocument
from gridcrew_contracts.task_agent_review import TaskAgentReviewRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import (
    ActivityOperation,
    Evidence,
    InputRequest,
    InputRevision,
    InputRevisionArtifact,
)
from gridcrew_persistence.task_agent_preparation_facts import preparation_operation_id
from gridcrew_persistence.task_agent_review_inputs import SqlTaskAgentReviewInputs
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from gridcrew_persistence.task_input_value_sources import SqlTaskInputValueSource
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_approval_cancellation import CancellationFixture
from tests.fixtures.m3_approval_round import RoundAuthorization


class ReviewNative:
    def __init__(self, f: "ReviewFixture") -> None:
        self.f = f
        self.calls = 0
        self.denied_at = 0

    async def verify(self, binding: ModelExecutionBinding, request: TaskAgentReviewRequest) -> None:
        self.calls += 1
        if self.calls == self.denied_at or (binding, request) != (
            self.f.frame.parent,
            self.f.review_request,
        ):
            raise ModelExecutionProofRejected("synthetic.review.not_current")


class ReviewFixture(CancellationFixture):
    input_rows: dict[type[Any], list[Any]]
    bootstrap: TaskAgentBootstrap
    review_request: TaskAgentReviewRequest
    review_native: ReviewNative
    review_inputs: SqlTaskAgentReviewInputs
    revision_reader: SqlTaskInputRevisionReader
    exports: list[UUID]
    model_delegate: AgentEvidenceFixture | None = None

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        dependency_risk: Risk | None = None,
        *,
        prepare_subject: bool = True,
        automatic_seconds: int | None = None,
        with_escalation: bool = True,
    ) -> "ReviewFixture":
        self = cast(
            ReviewFixture,
            await super().create(
                monkeypatch,
                dependency_risk,
                prepare_subject=prepare_subject,
                automatic_seconds=automatic_seconds,
                with_escalation=with_escalation,
            ),
        )
        self.input_rows = {InputRequest: [], InputRevision: [], InputRevisionArtifact: []}
        self.exports = []
        assert self.manifest.approver_principal_id is not None
        self.bootstrap = TaskAgentBootstrap(
            inputs=self.decision_request.inputs,
            capabilities=(self.d.skill, self.d.tool),
            require_approval=True,
            max_automatic_seconds=automatic_seconds or 300,
            human_approval=TaskAgentHumanAssignment(
                approver_principal_id=self.manifest.approver_principal_id,
                escalation_principal_id=self.manifest.escalation_principal_id,
            ),
        )
        self.persist_bootstrap(self.bootstrap)
        self.review_native = ReviewNative(self)
        self.review_inputs = SqlTaskAgentReviewInputs(
            cast(async_sessionmaker[AsyncSession], self), self.round_reader, self.review_native
        )
        validator = CheckedTaskAgentInputValues(
            self.d.checker._registry,
            self.d.checker._artifacts,
            self.d.contracts,
            self.d.checker._deployment,
            source=SqlTaskInputValueSource(cast(async_sessionmaker[AsyncSession], self)),
        )
        self.revision_reader = SqlTaskInputRevisionReader(
            cast(AuthorizationService, RoundAuthorization(self)), validator, self
        )
        return self

    def persist_bootstrap(self, bootstrap: TaskAgentBootstrap) -> None:
        # Explicit initial Task preparation boundary, consistent with its immutable wire.
        document = TaskAgentPreparationDocument(
            tenant_id=self.task.tenant_id,
            task_id=self.task.id,
            namespace=self.chain.namespace,
            workflow_id=self.chain.workflow_id,
            first_run_id=self.chain.current_run_id,
            workflow_build_id=self.chain.worker_build_id,
            prepared_at=bootstrap.inputs.deadline
            - timedelta(seconds=bootstrap.max_automatic_seconds),
            bootstrap=bootstrap,
        )
        self.subject_operations[preparation_operation_id(self.task)] = ActivityOperation(
            tenant_id=self.task.tenant_id,
            operation_id=preparation_operation_id(self.task),
            task_id=self.task.id,
            operation_type="task_agent_prepare",
            target_type="employee_release",
            target_id=self.task.employee_release_id,
            state="applied",
            request_hash=self.task.input_digest,
            result_digest=payload_checksum(document.model_dump(mode="json")),
            external_receipt=document.model_dump(mode="json"),
            first_run_id=self.chain.current_run_id,
            completed_run_id=self.chain.current_run_id,
        )

    async def returned(self, reason: str = SYNTHETIC_REVIEW_FEEDBACK[0]) -> TaskAgentReviewRequest:
        await self.open_round()
        paused = datetime.now(UTC)
        command = self.command("changes_requested")
        command.payload["reason"] = reason
        accepted = await self.approval_store.decide(
            ApprovalCommandMessage(
                tenant_id=self.task.tenant_id,
                task_id=self.task.id,
                approval_id=self.frame.approval_id,
                command_id=command.command_id,
                round=1,
            ),
            workflow_id=self.frame.child_workflow_id,
            run_id="synthetic-child-run",
        )
        assert accepted.approval_outcome is not None
        resumed = datetime.now(UTC)
        credit = (self.bootstrap.inputs.deadline - paused) // timedelta(microseconds=1)
        self.review_request = TaskAgentReviewRequest(
            previous=self.bootstrap,
            frame=self.frame,
            outcome=accepted.approval_outcome,
            child_run_id="synthetic-child-run",
            paused_at=paused,
            resumed_at=resumed,
            remaining_microseconds=credit,
            deadline=resumed + timedelta(microseconds=credit),
        )
        return self.review_request

    async def revised_inputs(self) -> ModelCallInputs:
        revision = await self.review_inputs.open(self.review_request)
        old = self.bootstrap.inputs
        return ModelCallInputs.model_validate(
            {
                **old.model_dump(),
                "context": {
                    **old.context.model_dump(),
                    "input_revision": 2,
                    "input_digest": revision.input_digest,
                    "logical_step": "input-plan-2",
                },
                "deadline": self.review_request.deadline,
            }
        )

    async def verify_revision_export(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        revision_id: UUID,
    ) -> None:
        assert subject.principal_id == self.manifest.execution_principal_id
        assert session is cast(AsyncSession, self) and request.context.input_revision > 1
        self.exports.append(revision_id)

    async def scalar(self, query: Any) -> Any:
        cls = query.column_descriptions[0].get("entity")
        if self.model_delegate is not None and (
            cls.__module__
            in {
                "gridcrew_persistence.model_call_models",
                "gridcrew_persistence.model_budget_models",
            }
        ):
            return await self.model_delegate.scalar(query)
        if cls in {InputRequest, InputRevision}:
            rows = getattr(self, "input_rows", {}).get(cls, [])
            p = query.compile().params
            rows = [
                r
                for r in rows
                if all(
                    getattr(r, key[:-2]) == val
                    for key, val in p.items()
                    if key in {"id_1", "request_id_1", "round_1", "task_id_1", "tenant_id_1"}
                )
            ]
            return max(rows, key=lambda r: r.round) if rows else None
        return await super().scalar(query)

    async def scalars(self, query: Any) -> Any:
        cls = query.column_descriptions[0].get("entity")
        if self.model_delegate is not None and cls.__module__ in {
            "gridcrew_persistence.model_call_models",
            "gridcrew_persistence.model_budget_models",
        }:
            return await self.model_delegate.scalars(query)
        if cls in {InputRequest, InputRevision, InputRevisionArtifact}:
            rows = self.input_rows.get(cls, [])
            if cls is InputRequest and "input_requests.close_reason IS NULL" in str(query):
                rows = [r for r in rows if r.close_reason is None]
            return SimpleNamespace(all=lambda: sorted(rows, key=lambda r: getattr(r, "round", 0)))
        return await super().scalars(query)

    async def get(self, cls: type[Any], identity: Any) -> Any:
        if self.model_delegate is not None and (
            cls is Evidence
            or cls.__module__
            in {
                "gridcrew_persistence.model_call_models",
                "gridcrew_persistence.model_budget_models",
            }
            or (
                cls is ActivityOperation
                and identity[1] == self.model_delegate.operation.operation_id
            )
        ):
            return await self.model_delegate.get(cls, identity)
        if cls in {InputRequest, InputRevision}:
            return next((r for r in self.input_rows[cls] if r.id == identity), None)
        return await super().get(cls, identity)

    def add(self, row: Any) -> None:
        if type(row) in {InputRequest, InputRevision, InputRevisionArtifact}:
            if self.fail_on is type(row):
                raise RuntimeError("synthetic.review.transaction")
            self.input_rows[type(row)].append(row)
        else:
            super().add(row)

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        before = copy.deepcopy(getattr(self, "input_rows", {}))
        try:
            async with super().begin():
                yield self
        except BaseException:
            self.input_rows = before
            raise

    async def model_replan(self, monkeypatch: pytest.MonkeyPatch, inputs: ModelCallInputs) -> None:
        """Synthetic provider/SQL/funding boundary; real new messages, capture and decision checks.

        No real account, funded call or provider request is claimed by this harness.
        Current Task/approval proofs continue to use the real native server.
        """
        from uuid import uuid4

        from gridcrew_application.agent_decisions import decision_identity
        from gridcrew_application.model_call_identity import model_call_key, model_request_hash

        from tests.fixtures.m3_task_plan import plan_request

        facts = await self.revision_reader.read(cast(AsyncSession, self), self.d.subject, inputs)
        assert facts is not None
        raw = self.d.m.composer.compose(
            inputs, self.d.m.release, self.d.m.prompt, self.d.m.sources, revisions=facts
        )
        self.d.m.request = ModelCallRequest(
            **inputs.model_dump(),
            call_key=model_call_key(inputs),
            request_hash=model_request_hash(inputs),
            budget_reservation_id=uuid4(),
        )
        self.d.decision["identity"] = decision_identity(inputs).model_dump(mode="json")
        monkeypatch.setattr(self.d.m, "compose", lambda: raw)
        model = AgentEvidenceFixture(monkeypatch, self.d)
        model.task, model.release, model.chain, model.run = (
            self.task,
            self.release,
            self.chain,
            self.run,
        )
        model.producer._authorization = cast(AuthorizationService, RoundAuthorization(self))
        receipt = await model.capture_receipt()
        candidate = await model.producer.record(model.prepared.request, model.call.id, receipt)
        self.model_delegate = model
        self.decision_request = plan_request(inputs, candidate.evidence, model.call.request_hash)
        self.producer = model.producer
        self.plan_reader._decisions = model.producer
        self.round_reader.decisions = model.producer
        self.blobs, self.evidence = model.blobs, model.evidence
