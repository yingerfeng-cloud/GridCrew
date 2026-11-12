"""Run a bounded pure Skill inside the existing Temporal capability Activity."""

import asyncio

from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_persistence.delivery_review_skill_results import SqlDeliveryReviewSkillResults


class TaskDeliveryReviewSkillExecutor:
    def __init__(self, results: SqlDeliveryReviewSkillResults) -> None:
        self._results = results

    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        async with asyncio.timeout(await self._results.execution_timeout(request)):
            return await self._results.execute(request)
