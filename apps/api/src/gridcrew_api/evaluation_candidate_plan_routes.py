"""Read-only configuration comparison; no EvaluationRun dispatch or passed inputs."""

from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, FastAPI, Request, Response
from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_candidate_plans import CandidateEvaluationPlanService
from gridcrew_contracts.evaluation_candidate_plans import (
    CandidateEvaluationPlanView,
    PreviewCandidateEvaluation,
)

from gridcrew_api.registry_routes import ERRORS


def register_evaluation_candidate_plan_routes(
    app: FastAPI,
    subject_dependency: Callable[..., Awaitable[AuthorizationSubject]],
) -> None:
    marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/employee-releases/{release_id}/evaluation-previews",
        response_model=CandidateEvaluationPlanView,
        responses=ERRORS,
        tags=["evaluation-suites"],
        operation_id="preview_candidate_evaluation_configuration",
    )
    async def preview(
        release_id: UUID,
        payload: PreviewCandidateEvaluation,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> CandidateEvaluationPlanView:
        response.headers["Cache-Control"] = "no-store"
        return await cast(
            CandidateEvaluationPlanService, request.app.state.runtime.evaluation_candidate_plans
        ).preview(
            subject,
            release_id,
            payload,
        )
