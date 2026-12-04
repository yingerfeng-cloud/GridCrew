"""Governed creation and private assignment reads, never a scoring/publication claim."""

from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.evaluation_runs import (
    EvaluationRunAuthorizer,
    EvaluationRunCreator,
    EvaluationRunUnavailable,
)
from gridcrew_contracts.evaluation_run_views import EvaluationCaseProgressPage, EvaluationRunView
from gridcrew_contracts.evaluation_runs import CreateEvaluationRunRequest, EvaluationRunReceipt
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
        "/api/v1/employee-releases/{release_id}/evaluation-runs",
        response_model=EvaluationRunReceipt,
        status_code=202,
        responses=ERRORS,
        tags=["evaluation-runs"],
        operation_id="start_candidate_evaluation_run",
    )
    async def start(
        release_id: UUID,
        payload: CreateEvaluationRunRequest,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ) -> EvaluationRunReceipt:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"
        if release_id != payload.release_id:
            raise InvalidMutation("Evaluation path differs from its exact candidate request")
        creator = cast(
            EvaluationRunCreator | None,
            getattr(request.app.state.runtime, "evaluation_runs", None),
        )
        if creator is None:
            raise EvaluationRunUnavailable("Governed evaluation creation is unavailable")
        result = await creator.create(subject, payload, idempotency_key)
        response.headers["Location"] = f"/api/v1/evaluation-runs/{result.run_id}"
        return result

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
