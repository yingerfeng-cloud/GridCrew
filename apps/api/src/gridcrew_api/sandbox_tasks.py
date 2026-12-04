"""Compose isolated candidate testing from the original API services and Task store."""

from typing import Protocol, cast

from fastapi import Request
from gridcrew_application.sandbox_tasks import SandboxTaskService, SandboxTaskUnavailable
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_config import Settings
from gridcrew_persistence.sandbox_tasks import SqlSandboxTasks
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_api.runtime import ApiRuntime


class SandboxTaskRuntime(ApiRuntime, Protocol):
    engine: AsyncEngine
    settings: Settings


def sandbox_task_service(request: Request) -> SandboxTaskService:
    runtime = cast(SandboxTaskRuntime, request.app.state.runtime)
    if runtime.settings.runtime_profile != "m3":
        raise SandboxTaskUnavailable("Candidate tests require the complete M3 runtime")
    return SandboxTaskService(
        runtime.authorization,
        runtime.assembly_drafts,
        runtime.evaluation_datasets,
        runtime.execution,
        runtime.runtime_policies,
        runtime.artifacts,
        TaskHumanAssignmentValidator(runtime.authorization, runtime.identity),
        SqlSandboxTasks.from_engine(runtime.engine, runtime.authorization),
    )
