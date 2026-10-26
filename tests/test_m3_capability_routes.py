"""Actual production binding routing and File publication; native/SQL/blob are doubles."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.file_inspection_v2 import FILE_SKILL_BINDING_V2, FILE_TOOL_BINDING_V2
from gridcrew_contracts.platform_skills import FILE_SKILL_BINDING
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.file_skill_results import SqlFileSkillResults
from gridcrew_tool_gateway.file_inspection_v2 import file_inspection_v2_bindings
from gridcrew_tool_gateway.platform_tools import platform_bindings
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway
from gridcrew_worker_tool.capability_execution import TaskCapabilityExecutor
from gridcrew_worker_tool.file_skill_execution import TaskFileSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_file_results import file_result_fixture


@pytest.mark.parametrize("skill", [False, True])
async def test_router_uses_actual_file_tool_or_skill_and_complete_published_result(
    monkeypatch: pytest.MonkeyPatch, skill: bool
) -> None:
    f = await file_result_fixture(monkeypatch, nested=skill)
    request = f.request.parent if isinstance(f.request, TaskAgentNestedToolRequest) else f.request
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
    unused = Mock(spec=TaskDocumentReadGateway)
    executor = TaskCapabilityExecutor(
        f.f.checks,
        f.gateway,
        f.publisher,
        unused,
        Mock(),
        TaskFileSkillExecutor(skills, f.gateway, f.publisher),
        Mock(),
    )
    receipt = await executor.execute(request)
    assert await f.outputs.read_result(request, receipt) is not None
    assert len(f.f.f.rows[ToolCallResult]) == 1
    assert len(f.f.f.rows.get(SkillRunResult, [])) == int(skill)
    unused.execute_and_publish.assert_not_awaited()


@pytest.mark.parametrize("skill", [False, True])
@pytest.mark.parametrize("wired", [False, True])
async def test_new_file_bindings_require_and_use_their_own_explicit_v2_ports(
    monkeypatch: pytest.MonkeyPatch, skill: bool, wired: bool
) -> None:
    f = await file_result_fixture(monkeypatch, nested=skill)
    request = f.request.parent if isinstance(f.request, TaskAgentNestedToolRequest) else f.request
    selected = FILE_SKILL_BINDING_V2 if skill else FILE_TOOL_BINDING_V2
    binding = next(b for b in file_inspection_v2_bindings() if b.binding_id == selected)
    checked = SimpleNamespace(subject=object(), capability=request.step.capability)
    checks = Mock(
        check=AsyncMock(return_value=checked),
        _registry=Mock(
            get_version=AsyncMock(
                return_value=SimpleNamespace(definition=SimpleNamespace(binding=binding))
            )
        ),
    )
    receipt = object()
    new_gateway = Mock(execute_and_publish=AsyncMock(return_value=receipt))
    new_results = Mock()
    new_skill = Mock(execute=AsyncMock(return_value=receipt))
    old_gateway = Mock(execute_and_publish=AsyncMock())
    old_skill = Mock(execute=AsyncMock())
    executor = TaskCapabilityExecutor(
        checks,
        old_gateway,
        Mock(),
        Mock(),
        Mock(),
        old_skill,
        Mock(),
        file_gateway_v2=new_gateway if wired else None,
        file_results_v2=new_results if wired else None,
        file_skill_v2=new_skill if wired else None,
    )
    if wired:
        assert await executor.execute(request) is receipt
        if skill:
            new_skill.execute.assert_awaited_once_with(request)
            new_gateway.execute_and_publish.assert_not_awaited()
        else:
            new_gateway.execute_and_publish.assert_awaited_once_with(request, new_results)
            new_skill.execute.assert_not_awaited()
    else:
        with pytest.raises(InvalidMutation, match="exact binding"):
            await executor.execute(request)
        new_gateway.execute_and_publish.assert_not_awaited()
        new_skill.execute.assert_not_awaited()
    old_gateway.execute_and_publish.assert_not_awaited()
    old_skill.execute.assert_not_awaited()
