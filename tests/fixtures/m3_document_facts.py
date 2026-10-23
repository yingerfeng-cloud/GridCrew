"""Actual HTTP/fact Skill/M1/delivery algorithms; SQL/native/blob/scan remain explicit ports."""

from dataclasses import dataclass
from functools import partial
from typing import cast

import pytest
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentNestedToolRequest,
    TaskAgentPlan,
    TaskAgentStep,
    TaskAgentStepRequest,
)
from gridcrew_persistence.document_fact_skill_results import SqlDocumentFactSkillResults
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts, platform_agent_contracts
from gridcrew_tool_gateway.document_fact_bindings import document_fact_binding
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway
from gridcrew_worker_tool.document_fact_skill_execution import TaskDocumentFactSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_delivery import DeliveryFixture, attach_delivery
from tests.fixtures.m3_document_decision import citation_graph
from tests.fixtures.m3_document_results import document_result_fixture
from tests.fixtures.m3_file_results import FileResultFixture
from tests.fixtures.m3_task_delivery_publication import (
    attach_publication,
    install_delivery_input_sources,
)
from tests.integration.m3_document_service import Service


def install_fact_graph(monkeypatch: pytest.MonkeyPatch, locators: tuple[str, ...]) -> None:
    read = platform_agent_contracts()
    fact = next(c for c in deployed_agent_contracts() if c.binding == document_fact_binding())
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_decisions.platform_agent_contracts", lambda: (*read, fact)
    )
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_decisions.platform_bindings",
        lambda: (*platform_bindings(), document_fact_binding()),
    )
    monkeypatch.setattr(
        "tests.fixtures.m3_capability_calls.citation_graph",
        partial(citation_graph, fact_locators=locators),
    )


@dataclass
class FactSkillFixture:
    f: FileResultFixture
    request: TaskAgentStepRequest
    skills: SqlDocumentFactSkillResults
    tools: SqlDocumentToolResults
    gateway: TaskDocumentReadGateway

    @property
    def executor(self) -> TaskDocumentFactSkillExecutor:
        return TaskDocumentFactSkillExecutor(self.skills, self.gateway, self.tools)


async def fact_skill_fixture(
    monkeypatch: pytest.MonkeyPatch,
    service: Service,
    *,
    locators: tuple[str, ...] = ("$sha256", "$byte_length", "$record_count", "records.0.name"),
) -> FactSkillFixture:
    install_fact_graph(monkeypatch, locators)
    original = next(
        f for f in evaluation_preset().fixtures if (f.fixture_key, f.version) == ("file.records", 1)
    )
    service.content, service.document_key, service.media_type = (
        original.content_utf8.encode(),
        original.fixture_key,
        original.media_type,
    )
    f, tools, gateway = await document_result_fixture(
        monkeypatch,
        service.origin,
        original.checksum,
        nested=True,
        prepare_parent=False,
        document_key=original.fixture_key,
    )
    assert isinstance(f.request, TaskAgentNestedToolRequest)
    request = f.request.parent
    skills = SqlDocumentFactSkillResults(
        cast(async_sessionmaker[AsyncSession], f.f.f),
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        document_fact_binding(),
    )
    return FactSkillFixture(f, request, skills, tools, gateway)


async def document_fact_publication_fixture(
    monkeypatch: pytest.MonkeyPatch,
    service: Service,
    *,
    locators: tuple[str, ...] = ("$sha256", "$byte_length", "$record_count", "records.0.name"),
) -> tuple[DeliveryFixture, SqlTaskAgentDeliveryPublisher]:
    retain = install_delivery_input_sources(monkeypatch)
    x = await fact_skill_fixture(monkeypatch, service, locators=locators)
    f, request = x.f, x.request
    retain(f.f.f.f.task)
    receipt = await x.executor.execute(request)
    source = await f.f.f.writer._source.read(request)
    assert request.decision.cognition.decision is not None
    plan = TaskAgentPlan(
        decision=request.decision.cognition.decision,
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
    delivery = attach_delivery(
        f, TaskAgentDeliveryRequest(decision=request.decision, plan=plan, receipts=(receipt,))
    )
    return delivery, attach_publication(delivery)
