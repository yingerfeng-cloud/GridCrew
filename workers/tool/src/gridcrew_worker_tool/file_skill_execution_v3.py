"""Versioned File Skill execution over exact V3 nested Tool results and current authority."""

import asyncio

from gridcrew_application import InvalidMutation
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_persistence.file_skill_results_v3 import SqlFileSkillResultsV3
from gridcrew_persistence.file_tool_results_v3 import SqlFileToolResultsV3
from gridcrew_tool_gateway.file_inspection_v3 import TaskFileInspectionGatewayV3


class TaskFileSkillExecutorV3:
    def __init__(
        self,
        skills: SqlFileSkillResultsV3,
        gateway: TaskFileInspectionGatewayV3,
        tools: SqlFileToolResultsV3,
    ) -> None:
        self._skills, self._gateway, self._tools = skills, gateway, tools

    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        timeout = await self._skills.execution_timeout(request)
        async with asyncio.timeout(timeout):
            previous = await self._skills.reuse(request)
            if previous is not None:
                return previous
            nested = await self._skills.prepare(request)
            child = await self._gateway.execute_and_publish(nested, self._tools)
            await self._skills.capture(request, child)
            result = await self._skills.reuse(request)
            if result is None:
                raise InvalidMutation("V3 File Skill result is missing after publication")
            return result
