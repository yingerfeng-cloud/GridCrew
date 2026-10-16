"""In-process File Skill execution; Temporal remains the only lifecycle owner."""

import asyncio

from gridcrew_application import InvalidMutation
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_persistence.file_skill_results import SqlFileSkillResults
from gridcrew_persistence.file_tool_results import SqlFileToolResults
from gridcrew_tool_gateway.platform_tools import TaskFileInspectionGateway


class TaskFileSkillExecutor:
    def __init__(
        self,
        skills: SqlFileSkillResults,
        gateway: TaskFileInspectionGateway,
        tools: SqlFileToolResults,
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
                raise InvalidMutation("File Skill result is missing after publication")
            return result
