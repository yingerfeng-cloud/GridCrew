"""One real Task in candidate isolation, with no evaluation or publication verdict."""

from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request, Response
from gridcrew_application import AuthorizationSubject, TaskRecord
from gridcrew_contracts import TaskView
from gridcrew_contracts.sandbox_tasks import CreateSandboxTaskRequest, SandboxTaskResult

from gridcrew_api.registry_routes import ERRORS
from gridcrew_api.sandbox_tasks import sandbox_task_service


def register_sandbox_task_routes(
    app: FastAPI,
    subject_dependency: Callable[..., Awaitable[AuthorizationSubject]],
    task_view: Callable[[TaskRecord], TaskView],
) -> None:
    marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/employee-releases/{release_id}/sandbox-tasks",
        response_model=SandboxTaskResult,
        status_code=202,
        responses=ERRORS,
        tags=["employee-sandbox"],
        operation_id="start_candidate_sandbox_task",
    )
    async def create(
        release_id: UUID,
        payload: CreateSandboxTaskRequest,
        request: Request,
        response: Response,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
        subject: AuthorizationSubject = marker,
    ) -> SandboxTaskResult:
        record = await sandbox_task_service(request).create(
            subject, release_id, payload, idempotency_key
        )
        response.headers["Location"] = f"/api/v1/tasks/{record.id}"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"
        return SandboxTaskResult(task=task_view(record))
