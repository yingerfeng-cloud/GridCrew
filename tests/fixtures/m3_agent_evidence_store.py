"""Input/send/observation/decision composition with explicit SQL, token and native doubles."""

import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSnapshot,
    PolicyGrant,
    policy_checksum,
)
from gridcrew_application.model_call_identity import model_operation_id
from gridcrew_application.model_execution import NativeModelExecutionVerifier
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelNativeSendWindow
from gridcrew_contracts.model_observations import ModelWireContext
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.transport_receipt import ModelCandidateDecoder
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_execution import SqlTaskExecutionProof
from gridcrew_persistence.models import (
    ActivityOperation,
    EmployeeRelease,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.operators import eq

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_model_input_store import InputStoreFixture
from tests.fixtures.m3_model_sending import software_native_window


class AgentEvidenceFixture(InputStoreFixture):
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, decision: DecisionFixture | None = None
    ) -> None:
        super().__init__(monkeypatch)
        self.d = decision or DecisionFixture()
        request = self.d.m.request
        c = request.context
        tenant = c.scope.tenant_id
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        self.prepared = replace(
            self.prepared,
            request=request,
            messages_json=self.d.m.compose(),
            token_count=self.prepared.token_count.model_copy(
                update={
                    "request_hash": request.request_hash,
                    "messages_checksum": hashlib.sha256(self.d.m.compose()).hexdigest(),
                }
            ),
        )
        self.counter_template = self.prepared.token_count
        send = self.context.send.model_copy(
            update={"tenant_id": tenant, "request_hash": request.request_hash}
        )
        self.context = self.context.model_copy(update={"request": request, "send": send})
        self.call.tenant_id = tenant
        self.call.operation_id = model_operation_id(request)
        self.call.call_key, self.call.request_hash = request.call_key, request.request_hash
        self.call.request_body = request.model_dump(mode="json")
        self.call.budget_reservation_id, self.call.deadline = (
            request.budget_reservation_id,
            request.deadline,
        )
        self.attempt.tenant_id = tenant
        self.attempt.owner_principal_id = c.actor_principal_id
        self.task.tenant_id, self.task.id = tenant, c.owner_id
        self.task.organization_id, self.task.workspace_id = (
            c.scope.organization_id,
            c.scope.workspace_id,
        )
        self.task.employee_release_id = c.release.object_id
        self.task.input_digest = c.input_digest
        self.reservation.tenant_id, self.reservation.id = tenant, request.budget_reservation_id
        self.reservation.operation_id, self.reservation.request_hash = (
            self.call.operation_id,
            request.request_hash,
        )
        for account in self.accounts:
            account.tenant_id = tenant
        self.actor = replace(self.actor, tenant_id=tenant)
        self.collector = replace(self.collector, tenant_id=tenant)
        self.inputs._collector = self.collector
        self.proof._collector = self.collector
        self.policy = replace(self.policy, workspace_scope=frozenset({self.task.workspace_id}))
        self.grants = (self.policy,)
        self.original_actor = replace(self.actor, principal_id=c.actor_principal_id)
        self.original_actions = ("evidence:read", "execution:read")
        self.original_policy = replace(
            self.policy,
            actions=self.original_actions,
            checksum=policy_checksum(
                effect="allow",
                actions=self.original_actions,
                conditions={},
            ),
        )
        self.original_grants: tuple[PolicyGrant, ...] = (self.original_policy,)
        self.grant = replace(
            self.grant,
            context=self.original_actor,
            organization_id=self.task.organization_id,
            workspace_id=self.task.workspace_id,
            native_send_window=software_native_window(request),
        )
        self.claim = replace(self.claim, tenant_id=tenant)
        self.release = EmployeeRelease(
            id=c.release.object_id,
            tenant_id=tenant,
            source_kind="assembly",
            status="executable",
            checksum=c.release.checksum,
            release_version=c.release.version,
            snapshot=self.d.m.release.model_dump(mode="json"),
        )
        self.operation = ActivityOperation(
            tenant_id=tenant,
            operation_id=self.call.operation_id,
            task_id=c.owner_id,
            request_hash=request.request_hash,
            operation_type="model_call",
            target_type="employee_release",
            target_id=c.release.object_id,
        )
        self.plan_reads: dict[UUID, ActivityOperation] = {}
        self.cognitions: dict[UUID, ActivityOperation] = {}
        # Explicit native-attempt facts used only by closed software composition.
        self.cognition_activity_id = "software-cognitive"
        self.cognition_activity_attempt = 1
        self.chain = WorkflowExecutionChain(
            tenant_id=tenant,
            task_id=c.owner_id,
            namespace="software",
            workflow_id="software",
            current_run_id="software",
            current_generation=c.run_generation,
            workflow_type="software",
            task_queue="software",
            worker_build_id="software",
        )
        self.run = WorkflowExecutionRun(
            tenant_id=tenant,
            task_id=c.owner_id,
            run_generation=c.run_generation,
            run_id="software",
            worker_build_id="software",
            closed_at=None,
            close_status=None,
        )
        self.execution = SqlTaskExecutionProof(
            cast(
                NativeModelExecutionVerifier,
                SimpleNamespace(
                    verify=self.native,
                    send_window=self.native_window,
                    repair_window=self.native_window,
                ),
            )
        )
        self.deny_original = False
        self.native_checks = 0
        self.cancel_on = 0
        self.producer = SqlAgentDecisionEvidence(
            cast(async_sessionmaker[AsyncSession], self),
            cast(SqlTaskModelBudgetAdmission, self),
            self.execution,
            self.authorization,
            self.collector,
            self.d.checker,
            self.proof,
            self.inputs,
            ModelCandidateDecoder(),
            self.blobs,
            environment="test",
        )

        async def audit(_: object, **kwargs: Any) -> None:
            self.audit.append(kwargs)

        monkeypatch.setattr("gridcrew_persistence.agent_decision_evidence.append_change", audit)

    async def load(self, **kwargs: object) -> AuthorizationSnapshot:
        if kwargs["principal_id"] == self.original_actor.principal_id:
            return AuthorizationSnapshot(self.original_actor, self.original_grants)
        return AuthorizationSnapshot(self.actor, self.grants)

    async def verify_operation(self, session: object, operation: object) -> BudgetGrant:
        if self.deny_original:
            raise AuthorizationDenied("software-original-revoked")
        return self.grant

    async def native(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        self.native_checks += 1
        if self.cancel_on == self.native_checks:
            from gridcrew_contracts.model_execution import ModelExecutionProofRejected

            raise ModelExecutionProofRejected("software-cancelled")
        await self.d.verify(binding, request)

    async def native_window(
        self, binding: ModelExecutionBinding, request: ModelCallRequest
    ) -> ModelNativeSendWindow:
        """Explicit software clock proof; live native tests replace this adapter."""
        await self.native(binding, request)
        return software_native_window(request, binding)

    async def scalar(self, query: Any) -> object:
        entity = query.column_descriptions[0].get("entity")
        if entity is EmployeeRelease:
            return self.release
        if entity is ActivityOperation:
            rows = [self.operation, *self.plan_reads.values(), *self.cognitions.values()]
            for clause in query._where_criteria:
                key = getattr(clause.left, "key", None)
                if clause.operator is not eq or key is None or not hasattr(clause.right, "value"):
                    raise AssertionError("Unsupported software ActivityOperation predicate")
                rows = [row for row in rows if getattr(row, key) == clause.right.value]
            if len(rows) > 1:
                raise AssertionError("Ambiguous software ActivityOperation query")
            return rows[0] if rows else None
        if entity is WorkflowExecutionChain:
            return self.chain
        if entity is WorkflowExecutionRun:
            return self.run
        return await super().scalar(query)

    def add(self, row: Any) -> None:
        if isinstance(row, ActivityOperation) and row.operation_type == "task_agent_plan_read":
            self.plan_reads[row.operation_id] = row
        elif isinstance(row, ActivityOperation) and row.operation_type == "task_agent_cognition":
            self.cognitions[row.operation_id] = row
        else:
            super().add(row)

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        before = self.plan_reads.copy()
        before_cognitions = self.cognitions.copy()
        try:
            yield self
        except BaseException:
            # The declared SQL port models rollback only for these new return rows.
            self.plan_reads = before
            self.cognitions = before_cognitions
            raise

    async def get(self, cls: type[Any], identity: object) -> object:
        if cls is ActivityOperation:
            return next(
                (
                    row
                    for row in [
                        self.operation,
                        *self.plan_reads.values(),
                        *self.cognitions.values(),
                    ]
                    if identity == (row.tenant_id, row.operation_id)
                ),
                None,
            )
        if cls is WorkflowExecutionChain:
            return self.chain
        if cls is WorkflowExecutionRun:
            return self.run
        return await super().get(cls, identity)

    async def capture_receipt(self, *, content: str | None = None) -> UUID:
        original_input = await self.capture()
        send = await self.journal.begin_send(
            self.claim,
            expected_target=self.prepared.target,
            expected_input=original_input,
        )
        assert send is not None
        now = datetime.now(UTC)
        self.context = ModelWireContext(
            request=self.prepared.request,
            send=send,
            observed_at=now,
            http_status=200,
            received_at=now,
            provider_request_id="software-request-id",
        )
        wire = json.loads(self.body)
        wire["model"] = self.prepared.target.model
        wire["choices"][0]["message"]["content"] = (
            content if content is not None else json.dumps(self.d.decision)
        )
        self.body = json.dumps(wire).encode()
        receipt = await self.record()
        receipt_id = await self.journal.append_receipt(send.tenant_id, send.call_id, receipt)
        assert self.receipts[-1].checksum == payload_checksum(receipt.model_dump(mode="json"))
        return receipt_id
