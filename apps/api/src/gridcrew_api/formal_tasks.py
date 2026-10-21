"""Compose formal Task creation with the same runtime services and Task storage."""

from typing import Protocol, cast

from fastapi import Request
from gridcrew_application.formal_tasks import FormalTaskService
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_persistence.formal_tasks import SqlFormalTasks
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_api.runtime import ApiRuntime


class FormalTaskRuntime(ApiRuntime, Protocol):
    engine: AsyncEngine


def formal_task_service(request: Request) -> FormalTaskService:
    runtime = cast(FormalTaskRuntime, request.app.state.runtime)
    return FormalTaskService(
        runtime.authorization,
        runtime.tasks,
        runtime.execution,
        runtime.runtime_policies,
        runtime.artifacts,
        TaskHumanAssignmentValidator(runtime.authorization, runtime.identity),
        runtime.platform,
        SqlFormalTasks.from_engine(runtime.engine, runtime.authorization),
    )
