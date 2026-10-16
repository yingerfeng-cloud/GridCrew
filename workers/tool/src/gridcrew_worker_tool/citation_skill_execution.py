"""In-process citation execution through the formal document Gateway and result proof."""

import asyncio

from gridcrew_application import InvalidMutation
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_persistence.citation_skill_results import SqlCitationSkillResults
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway


class TaskCitationSkillExecutor:
    def __init__(
        self,
        skills: SqlCitationSkillResults,
        gateway: TaskDocumentReadGateway,
        tools: SqlDocumentToolResults,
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
                raise InvalidMutation("Citation Skill result is missing after publication")
            return result
