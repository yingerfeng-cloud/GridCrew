"""Actual Skill/result publication and complete delivery reader; SQL/native/blob are doubles."""

from dataclasses import dataclass
from typing import cast

import pytest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import FILE_SKILL_BINDING
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStep,
    TaskAgentStepRequest,
)
from gridcrew_persistence.file_skill_results import SqlFileSkillResults
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_worker_tool.file_skill_execution import TaskFileSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_file_results import FileResultFixture, file_result_fixture


class DeliveryNative:
    def __init__(self, expected: TaskAgentDeliveryRequest) -> None:
        self.expected = expected
        self.denied = False
        self.calls = 0

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDeliveryRequest
    ) -> None:
        self.calls += 1
        if self.denied or request != self.expected:
            raise ModelExecutionProofRejected("synthetic.delivery.closed_or_changed")


@dataclass
class DeliveryFixture:
    f: FileResultFixture
    request: TaskAgentDeliveryRequest
    native: DeliveryNative


def attach_delivery(f: FileResultFixture, request: TaskAgentDeliveryRequest) -> DeliveryFixture:
    native = DeliveryNative(request)
    f.outputs._delivery = SqlTaskAgentDeliveryReader(
        cast(async_sessionmaker[AsyncSession], f.f.f.f), f.f.f.f.producer, native
    )
    f.f.f.deny_native = True
    return DeliveryFixture(f, request, native)


async def delivery_fixture(
    monkeypatch: pytest.MonkeyPatch, *, multiple: bool = False, include_tool: bool = False
) -> DeliveryFixture:
    f = await file_result_fixture(
        monkeypatch, nested=not include_tool, dependent=multiple, prepare_parent=False
    )
    original = f.f.f.request
    source = await f.f.f.writer._source.read(original)
    assert original.decision.cognition.decision is not None
    plan = TaskAgentPlan(
        decision=original.decision.cognition.decision,
        disposition=source.decision.proposal.disposition,
        requires_approval=source.decision.requires_approval,
        steps=tuple(
            TaskAgentStep(
                step_key=s.proposal.step_key,
                capability=s.proposal.capability,
                depends_on=s.proposal.depends_on,
                tool_operations=s.contract.tool_operations,
            )
            for s in source.decision.steps
        ),
    )
    skills = SqlFileSkillResults(
        cast(async_sessionmaker[AsyncSession], f.f.f),
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        next(b for b in platform_bindings() if b.binding_id == FILE_SKILL_BINDING),
    )
    executor = TaskFileSkillExecutor(skills, f.gateway, f.publisher)
    remaining = {s.step_key: s for s in plan.steps}
    receipts: dict[str, TaskAgentReceipt] = {}
    while remaining:
        ready = sorted(k for k, s in remaining.items() if set(s.depends_on) <= receipts.keys())
        assert ready
        step = remaining.pop(ready[0])
        request = TaskAgentStepRequest(
            decision=original.decision,
            step=step,
            dependencies=tuple(receipts[k] for k in sorted(step.depends_on)),
        )
        f.f.f.request = request
        f.f.f.native_activity_id = "software-" + step.step_key
        receipts[step.step_key] = (
            await f.gateway.execute_and_publish(request, f.publisher)
            if step.capability.kind == "tool"
            else await executor.execute(request)
        )
    delivery = TaskAgentDeliveryRequest(
        decision=original.decision, plan=plan, receipts=tuple(receipts.values())
    )
    return attach_delivery(f, delivery)
