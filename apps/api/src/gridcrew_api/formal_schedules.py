"""Formal Schedule configuration uses the same scoped formal Task input services."""

from typing import cast

from fastapi import Request
from gridcrew_application.formal_schedules import FormalScheduleService
from gridcrew_persistence.formal_schedules import SqlFormalSchedules
from sqlalchemy.ext.asyncio import async_sessionmaker

from gridcrew_api.formal_tasks import FormalTaskRuntime, formal_task_service


def formal_schedule_service(request: Request) -> FormalScheduleService:
    runtime = cast(FormalTaskRuntime, request.app.state.runtime)
    return FormalScheduleService(
        formal_task_service(request),
        SqlFormalSchedules(
            async_sessionmaker(runtime.engine, expire_on_commit=False), runtime.authorization
        ),
    )
