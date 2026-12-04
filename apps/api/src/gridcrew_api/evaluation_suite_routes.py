"""Evaluation suite authoring/read routes without execution or publication outcomes."""

from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Query, Request
from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_contracts.evaluation_suites import (
    AppendEvaluationSuite,
    CreateEvaluationSuite,
    EvaluationSuiteList,
    EvaluationSuiteVersionView,
)

from gridcrew_api.registry_routes import ERRORS


def register_evaluation_suite_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/evaluation-suites",
        response_model=EvaluationSuiteVersionView,
        status_code=201,
        responses=ERRORS,
        tags=["evaluation-suites"],
        operation_id="create_evaluation_suite",
    )
    async def create(
        request: Request,
        payload: CreateEvaluationSuite,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationSuiteVersionView:
        return await cast(
            EvaluationSuiteService, request.app.state.runtime.evaluation_suites
        ).create(subject, payload, idempotency_key)

    @app.get(
        "/api/v1/evaluation-suites",
        response_model=EvaluationSuiteList,
        responses=ERRORS,
        tags=["evaluation-suites"],
        operation_id="list_evaluation_suites",
    )
    async def recent(
        request: Request,
        limit: int = Query(default=20, ge=1, le=50),
        workspace_id: UUID | None = None,
        subject: AuthorizationSubject = marker,
    ) -> EvaluationSuiteList:
        values, has_more = await cast(
            EvaluationSuiteService, request.app.state.runtime.evaluation_suites
        ).recent(subject, limit, workspace_id)
        return EvaluationSuiteList(items=values, has_more=has_more)

    @app.get(
        "/api/v1/evaluation-suites/{suite_id}",
        response_model=EvaluationSuiteVersionView,
        responses=ERRORS,
        tags=["evaluation-suites"],
        operation_id="get_evaluation_suite",
    )
    async def get(
        request: Request, suite_id: UUID, subject: AuthorizationSubject = marker
    ) -> EvaluationSuiteVersionView:
        return await cast(EvaluationSuiteService, request.app.state.runtime.evaluation_suites).get(
            subject, suite_id
        )

    @app.get(
        "/api/v1/evaluation-suites/{suite_id}/versions/{version}",
        response_model=EvaluationSuiteVersionView,
        responses=ERRORS,
        tags=["evaluation-suites"],
        operation_id="get_evaluation_suite_version",
    )
    async def get_version(
        request: Request, suite_id: UUID, version: int, subject: AuthorizationSubject = marker
    ) -> EvaluationSuiteVersionView:
        return await cast(
            EvaluationSuiteService, request.app.state.runtime.evaluation_suites
        ).get_version(subject, suite_id, version)

    @app.post(
        "/api/v1/evaluation-suites/{suite_id}/versions",
        response_model=EvaluationSuiteVersionView,
        status_code=201,
        responses=ERRORS,
        tags=["evaluation-suites"],
        operation_id="append_evaluation_suite",
    )
    async def append(
        request: Request,
        suite_id: UUID,
        payload: AppendEvaluationSuite,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationSuiteVersionView:
        return await cast(
            EvaluationSuiteService, request.app.state.runtime.evaluation_suites
        ).append(subject, suite_id, payload, idempotency_key)
