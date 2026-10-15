"""Actual source/writer/IAM with explicit SQL/native/storage boundaries; no execution."""

from copy import deepcopy
from dataclasses import replace
from typing import Any, cast

import pytest
from gridcrew_application import policy_checksum
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentStep, TaskAgentStepRequest
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.models import Principal, Task, WorkflowExecutionChain
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_task_plan import plan_request


class Transaction:
    def __init__(self, store: "RegistrationFixture") -> None:
        self.store = store

    async def __aenter__(self) -> None:
        self.snapshot = deepcopy(self.store.rows)

    async def __aexit__(self, error: object, *_: object) -> None:
        if error is not None:
            self.store.rows = self.snapshot


class RegistrationFixture:
    def __init__(self, f: AgentEvidenceFixture, request: TaskAgentStepRequest) -> None:
        self.f, self.request = f, request
        self.rows: dict[type[Any], list[Any]] = {}
        self.locks: list[object] = []
        self.native_calls = 0
        self.deny_native = False
        self.fail_on: type[object] | None = None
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

    async def verify(self, binding: object, request: TaskAgentStepRequest) -> None:
        self.native_calls += 1
        assert request == self.request
        if self.deny_native:
            raise ModelExecutionProofRejected("synthetic.native.denied")

    async def scalar(self, query: Any) -> object:
        model = query.column_descriptions[0]["entity"]
        records = [self.f.task] if model is Task else self.rows.get(model, [])
        values = query.compile().params
        return next(
            (
                r
                for r in records
                if all(getattr(r, k.rsplit("_", 1)[0]) == v for k, v in values.items())
            ),
            None,
        )

    async def get(self, model: type[Any], identity: object) -> object:
        if model is Principal:
            assert identity == self.actor.id
            return self.actor
        assert model is WorkflowExecutionChain
        return self.f.chain

    async def execute(self, query: object, parameters: object) -> None:
        self.locks.append(parameters)

    async def flush(self) -> None:
        pass

    def add(self, row: Any) -> None:
        if type(row) is self.fail_on:
            raise RuntimeError("synthetic.transaction.failure")
        self.rows.setdefault(type(row), []).append(row)


async def registration_fixture(
    monkeypatch: pytest.MonkeyPatch, *, tool: bool = False
) -> RegistrationFixture:
    f = AgentEvidenceFixture(monkeypatch)
    if tool:
        f.d.decision["plan"][0]["capability"] = f.d.tool.model_dump(mode="json")
        f.d.decision["plan"].append(f.d.step("selected.skill"))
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
