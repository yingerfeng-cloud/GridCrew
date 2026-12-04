"""Explicit singleton acceptance funding enrollment, under the existing policy authority."""

from collections.abc import Awaitable, Callable
from typing import cast

from fastapi import Depends, FastAPI, Request, Response
from gridcrew_application import AuthorizationSubject
from gridcrew_application.model_budget_enrollment import ModelBudgetEnrollmentService
from gridcrew_contracts import ErrorEnvelope
from gridcrew_contracts.model_budget_enrollment import (
    EnrollModelBudgetPool,
    ModelBudgetPoolEnrollment,
)

from gridcrew_api.registry_routes import ERRORS


def register_model_budget_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.get(
        "/api/v1/model-budget-pools/m3-acceptance-v1/enrollment",
        response_model=ModelBudgetPoolEnrollment,
        responses={**ERRORS, 503: {"model": ErrorEnvelope}},
        tags=["model-budget"],
        operation_id="get_m3_model_budget_pool_enrollment",
    )
    async def read_enrollment(
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> ModelBudgetPoolEnrollment:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie, Authorization"
        return await cast(
            ModelBudgetEnrollmentService, request.app.state.runtime.model_budget_enrollment
        ).read(subject)

    @app.post(
        "/api/v1/model-budget-pools/m3-acceptance-v1/enrollments",
        response_model=ModelBudgetPoolEnrollment,
        responses=ERRORS,
        tags=["model-budget"],
        operation_id="enroll_m3_model_budget_pool",
    )
    async def enroll(
        request: Request,
        payload: EnrollModelBudgetPool,
        subject: AuthorizationSubject = marker,
    ) -> ModelBudgetPoolEnrollment:
        # The singleton profile supplies the stable server operation key. There is no
        # caller-selected pool, tenant, balance, reset or configurable approval body.
        return await cast(
            ModelBudgetEnrollmentService, request.app.state.runtime.model_budget_enrollment
        ).enroll(subject)
