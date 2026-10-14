"""Content-free model call and receipt history under current Task/execution permissions."""

from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request, Response
from gridcrew_application import AuthorizationSubject
from gridcrew_application.model_call_queries import TaskModelCallService
from gridcrew_contracts.model_call_views import TaskModelCallList, TaskModelReceiptList

from gridcrew_api.registry_routes import ERRORS


def register_model_call_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.get(
        "/api/v1/tasks/{task_id}/model-calls",
        response_model=TaskModelCallList,
        responses=ERRORS,
        operation_id="list_task_model_calls",
        tags=["tasks"],
    )
    async def calls(
        request: Request,
        response: Response,
        task_id: UUID,
        limit: int = Query(default=20, ge=1, le=50),
        cursor: UUID | None = None,
        subject: AuthorizationSubject = marker,
    ) -> TaskModelCallList:
        response.headers["Cache-Control"] = "no-store"
        return await cast(TaskModelCallService, request.app.state.runtime.model_calls).calls(
            subject, task_id, limit, cursor
        )

    @app.get(
        "/api/v1/tasks/{task_id}/model-calls/{call_id}/receipts",
        response_model=TaskModelReceiptList,
        responses=ERRORS,
        operation_id="list_task_model_call_receipts",
        tags=["tasks"],
    )
    async def receipts(
        request: Request,
        response: Response,
        task_id: UUID,
        call_id: UUID,
        limit: int = Query(default=20, ge=1, le=50),
        cursor: UUID | None = None,
        subject: AuthorizationSubject = marker,
    ) -> TaskModelReceiptList:
        response.headers["Cache-Control"] = "no-store"
        return await cast(TaskModelCallService, request.app.state.runtime.model_calls).receipts(
            subject, task_id, call_id, limit, cursor
        )
