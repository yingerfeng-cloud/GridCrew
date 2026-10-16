"""Actual binding routing over an owned HTTP service; native/SQL/blob are test boundaries."""

from typing import cast
from unittest.mock import Mock

import pytest
from gridcrew_contracts.platform_skills import CITATION_SKILL_BINDING
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.citation_skill_results import SqlCitationSkillResults
from gridcrew_tool_gateway.platform_tools import TaskFileInspectionGateway, platform_bindings
from gridcrew_worker_tool.capability_execution import TaskCapabilityExecutor
from gridcrew_worker_tool.citation_skill_execution import TaskCitationSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_document_results import document_result_fixture
from tests.integration.m3_document_service import SHA, Service
from tests.integration.m3_document_service import service as service

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("skill", [False, True])
async def test_router_uses_actual_document_tool_or_skill_and_reuses_verified_http_result(
    monkeypatch: pytest.MonkeyPatch, service: Service, skill: bool
) -> None:
    f, tools, gateway = await document_result_fixture(
        monkeypatch, service.origin, SHA, nested=skill, prepare_parent=False
    )
    request = f.request.parent if isinstance(f.request, TaskAgentNestedToolRequest) else f.request
    skills = SqlCitationSkillResults(
        cast(async_sessionmaker[AsyncSession], f.f.f),
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        next(b for b in platform_bindings() if b.binding_id == CITATION_SKILL_BINDING),
    )
    unused = Mock(spec=TaskFileInspectionGateway)
    executor = TaskCapabilityExecutor(
        f.f.checks,
        unused,
        Mock(),
        gateway,
        tools,
        Mock(),
        TaskCitationSkillExecutor(skills, gateway, tools),
    )
    receipt = await executor.execute(request)
    assert await f.outputs.read_result(request, receipt) is not None
    assert await executor.execute(request) == receipt
    assert len(f.f.f.rows[ToolCallResult]) == len(service.journal) == 1
    assert len(f.f.f.rows.get(SkillRunResult, [])) == int(skill)
    unused.execute_and_publish.assert_not_awaited()
