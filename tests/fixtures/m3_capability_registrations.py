"""Actual source/writer/IAM with explicit SQL/native/storage boundaries; no execution."""

import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_application import policy_checksum
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentStep,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetReservation
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.models import (
    ActivityOperation,
    ApprovalRound,
    ArtifactVersion,
    EmployeeRelease,
    Evidence,
    Principal,
    Task,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.operators import in_op

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_task_plan import plan_request


class Transaction:
    def __init__(self, store: "RegistrationFixture") -> None:
        self.store = store
        self.is_active = False

    async def __aenter__(self) -> None:
        self.snapshot = deepcopy(self.store.rows)
        self.previous = self.store.transaction
        self.is_active = True
        if self.previous is None:
            self.store.transaction = self

    async def __aexit__(self, error: object, *_: object) -> None:
        if error is not None:
            self.store.rows = self.snapshot
        self.is_active = False
        self.store.transaction = self.previous


class RegistrationFixture:
    def __init__(self, f: AgentEvidenceFixture, request: TaskAgentStepRequest) -> None:
        self.f, self.request = f, request
        self.rows: dict[type[Any], list[Any]] = {}
        self.transaction: Transaction | None = None
        self.locks: list[object] = []
        self.native_calls = 0
        self.deny_native = False
        self.fail_on: type[object] | None = None
        self.native_number = 1
        self.native_activity_id = "software-capability"
        self.attempt_calls = 0
        self.change_attempt_on: int | None = None
        self.actor = Principal(
            id=f.original_actor.principal_id, actor_type="service", status="active"
        )
        reader = SqlTaskAgentStepReader(cast(async_sessionmaker[AsyncSession], f), f.producer, self)
        self.writer = SqlCapabilityRegistrations(
            cast(async_sessionmaker[AsyncSession], self), reader, f.authorization
        )

    def __call__(self) -> "RegistrationFixture":
        return self

    async def __aenter__(self) -> "RegistrationFixture":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> Transaction:
        return Transaction(self)

    def get_transaction(self) -> Transaction | None:
        return self.transaction

    async def verify(self, binding: object, request: TaskAgentStepRequest) -> None:
        self.native_calls += 1
        assert request == self.request
        if self.deny_native:
            raise ModelExecutionProofRejected("synthetic.native.denied")

    async def scalar(self, query: Any) -> object:
        model = query.column_descriptions[0]["entity"]
        if model in {ModelCall, ModelCallStoredReceipt, ModelBudgetReservation}:
            return await self.f.scalar(query)
        if model is None:
            values = query.compile().params
            table = query.get_final_froms()[0].name
            if table == "activity_operations":
                assert values["attempt_count_1"] == 0
                return sum(
                    r.tenant_id == values["tenant_id_1"]
                    and r.task_id == values["task_id_1"]
                    and r.operation_type in values["operation_type_1"]
                    and r.attempt_count > 0
                    for r in self.rows.get(ActivityOperation, [])
                )
            assert table == "tool_call_attempts"
            return sum(
                all(getattr(r, k.rsplit("_", 1)[0]) == v for k, v in values.items())
                for r in self.rows.get(ToolCallAttempt, [])
            )
        records: list[Any] = (
            [self.f.task]
            if model is Task
            else [self.f.release]
            if model is EmployeeRelease
            else self.rows.get(model, [])
        )
        values = query.compile().params
        readable_scans = values.pop("scan_status_1", None)
        if readable_scans is not None:
            # Preserve the production SQL admission predicate rather than treating
            # its IN operand as an equality to a Python collection.
            assert model is ArtifactVersion
            assert tuple(readable_scans) == ("not_scanned", "clean")
            assert any(
                clause.operator is in_op
                and clause.left.key == "scan_status"
                and tuple(clause.right.value) == tuple(readable_scans)
                for clause in query._where_criteria
            )
        if query._limit_clause is not None:
            # Explicit result lookup boundary: honor its bounded deterministic order.
            assert model.__tablename__ in {
                "tool_call_results",
                "skill_run_results",
                "input_revisions",
            }
            assert values.pop("param_1") == query._limit_clause.value == 1
            records = (
                sorted(records, key=lambda r: (r.round, r.revision), reverse=True)
                if model.__tablename__ == "input_revisions"
                else sorted(records, key=lambda r: (r.created_at, r.id))
            )
        result = next(
            (
                r
                for r in records
                if (readable_scans is None or r.scan_status in readable_scans)
                and all(getattr(r, k.rsplit("_", 1)[0]) == v for k, v in values.items())
            ),
            None,
        )
        if result is None and model is ActivityOperation:
            return await self.f.scalar(query)
        return result

    async def get(self, model: type[Any], identity: object) -> object:
        if model is Evidence:
            return next(
                (r for r in self.rows.get(Evidence, []) if r.id == identity),
                await self.f.get(model, identity),
            )
        if model in {ModelCall, ModelCallAttempt, ModelCallSendBinding, ModelBudgetReservation}:
            return await self.f.get(model, identity)
        if model is Principal:
            assert identity == self.actor.id
            return self.actor
        if model is WorkflowExecutionChain:
            return self.f.chain
        assert model is WorkflowExecutionRun
        return self.f.run

    async def scalars(self, query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        if model in {ModelCallStoredReceipt, ModelBudgetAccount}:
            return await self.f.scalars(query)
        if model is ApprovalRound:
            # This capability-only fixture has no approval rows. The separate
            # cancellation fixture exercises actual owned approval graphs.
            assert not self.rows.get(ApprovalRound)
            assert query._limit_clause.value == 65
            return SimpleNamespace(all=lambda: [])
        values = query.compile().params
        limit = None
        if query._limit_clause is not None:
            assert model.__tablename__ == "input_requests"
            limit = values.pop("param_1")
            assert limit == 7
        rows = [
            r
            for r in self.rows.get(model, [])
            if all(getattr(r, k.rsplit("_", 1)[0]) == v for k, v in values.items())
        ]

        class Result:
            def all(self) -> list[Any]:
                if model.__tablename__ == "input_requests":
                    return sorted(
                        (r for r in rows if r.close_reason is None), key=lambda r: r.round
                    )[:limit]
                return sorted(rows, key=lambda r: r.number)

        return Result()

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: TaskAgentStepRequest
    ) -> TaskAgentNativeAttempt:
        self.attempt_calls += 1
        if self.change_attempt_on == self.attempt_calls:
            self.native_number = 2
        return TaskAgentNativeAttempt(
            binding=binding,
            activity_id=self.native_activity_id,
            attempt=self.native_number,
            request_checksum=task_step_request_checksum(request),
        )

    async def execute(self, query: object, parameters: object) -> None:
        self.locks.append(parameters)

    async def flush(self) -> None:
        pass

    def add(self, row: Any) -> None:
        if type(row) is self.fail_on:
            raise RuntimeError("synthetic.transaction.failure")
        self.rows.setdefault(type(row), []).append(row)


async def registration_fixture(
    monkeypatch: pytest.MonkeyPatch,
    *,
    tool: bool = False,
    decision: DecisionFixture | None = None,
) -> RegistrationFixture:
    f = AgentEvidenceFixture(monkeypatch, decision)
    if tool:
        original = deepcopy(f.d.decision["plan"][0])
        original["step_key"] = "selected.skill"
        f.d.decision["plan"][0]["capability"] = f.d.tool.model_dump(mode="json")
        arguments = json.loads(original["arguments_json"])
        if "document" in arguments:
            f.d.decision["plan"][0]["arguments_json"] = json.dumps(arguments["document"])
        f.d.decision["plan"].append(original)
    receipt = await f.capture_receipt()
    checked = await f.producer.record(f.prepared.request, f.call.id, receipt)
    assert checked.evidence.result == "checked_candidate"
    inputs = ModelCallInputs.model_validate(
        f.prepared.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    request = TaskAgentStepRequest(
        decision=plan_request(inputs, checked.evidence, f.call.request_hash),
        step=TaskAgentStep(
            step_key="verify", capability=f.d.tool if tool else f.d.skill, tool_operations=1
        ),
    )
    actions = (*f.original_actions, "execution:operate")
    f.original_grants = (
        replace(
            f.original_policy,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        ),
    )
    return RegistrationFixture(f, request)
