"""Read evaluation assignments/progress without enabling creation, scoring or publishing."""

from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request, Response
from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.evaluation_runs import EvaluationRunAuthorizer
from gridcrew_contracts.evaluation_run_views import EvaluationCaseProgressPage, EvaluationRunView
from gridcrew_contracts.task_agent_assignments import (
    CheckedEvaluationHumanAssignment,
    CheckEvaluationHumanAssignment,
)

from gridcrew_api.registry_routes import ERRORS


def register_evaluation_run_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/employee-releases/{release_id}/approval-assignments/check",
        response_model=CheckedEvaluationHumanAssignment,
        responses=ERRORS,
        tags=["evaluation-runs"],
        operation_id="check_evaluation_human_assignment",
    )
    async def check_assignment(
        release_id: UUID,
        payload: CheckEvaluationHumanAssignment,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> CheckedEvaluationHumanAssignment:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"
        return await cast(
            EvaluationRunAuthorizer, request.app.state.runtime.evaluation_run_authority
        ).check_human_assignment(subject, release_id, payload)

    @app.get(
        "/api/v1/evaluation-runs/{run_id}",
        response_model=EvaluationRunView,
        responses=ERRORS,
        tags=["evaluation-runs"],
        operation_id="get_evaluation_run_assignments",
    )
    async def get(
        run_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> EvaluationRunView:
        response.headers["Cache-Control"] = "no-store"
        return await cast(
            EvaluationRunQueryService, request.app.state.runtime.evaluation_run_queries
        ).get(subject, run_id)

    @app.get(
        "/api/v1/evaluation-runs/{run_id}/cases",
        response_model=EvaluationCaseProgressPage,
        responses=ERRORS,
        tags=["evaluation-runs"],
        operation_id="list_evaluation_case_progress",
    )
    async def cases(
        run_id: UUID,
        request: Request,
        response: Response,
        round_number: int | None = Query(default=None, ge=1, le=3),
        offset: int = Query(default=0, ge=0, le=179),
        limit: int = Query(default=20, ge=1, le=60),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationCaseProgressPage:
        response.headers["Cache-Control"] = "no-store"
        return await cast(
            EvaluationRunQueryService, request.app.state.runtime.evaluation_run_queries
        ).cases(subject, run_id, round_number=round_number, offset=offset, limit=limit)
