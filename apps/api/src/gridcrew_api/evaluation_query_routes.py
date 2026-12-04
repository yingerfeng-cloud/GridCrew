"""Authenticated evaluation read paths; no run creation, scoring or release writes."""

from collections.abc import Awaitable, Callable
from typing import Protocol, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request, Response
from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_comparison_inputs import ComparisonPriorInputsReader
from gridcrew_application.evaluation_comparisons import (
    CurrentEvaluationComparisonReader,
    EvaluationComparisonService,
)
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_queries import EvaluationQueryService
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_contracts import ErrorEnvelope
from gridcrew_contracts.evaluation_comparisons import EvaluationComparisonView
from gridcrew_contracts.evaluation_queries import (
    EvaluationCollectionView,
    EvaluationResultPage,
    EvaluationRunPage,
)
from gridcrew_contracts.evaluation_results import EvaluationResultView

from gridcrew_api.registry_routes import ERRORS


class EvaluationQueryRuntime(Protocol):
    evaluation_suites: EvaluationSuiteService
    evaluation_datasets: EvaluationDatasetService

    async def evaluation_read_queries(self) -> EvaluationQueryService: ...


def register_evaluation_query_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)
    errors = {**ERRORS, 503: {"model": ErrorEnvelope}}

    def private(response: Response) -> None:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"

    async def service(request: Request) -> EvaluationQueryService:
        return await cast(
            EvaluationQueryRuntime, request.app.state.runtime
        ).evaluation_read_queries()

    @app.get(
        "/api/v1/employee-releases/{release_id}/evaluation-runs",
        response_model=EvaluationRunPage,
        responses=errors,
        tags=["evaluation-runs"],
        operation_id="list_candidate_evaluation_runs",
    )
    async def runs(
        release_id: UUID,
        request: Request,
        response: Response,
        offset: int = Query(default=0, ge=0, le=100000),
        limit: int = Query(default=20, ge=1, le=20),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationRunPage:
        private(response)
        return await (await service(request)).runs(subject, release_id, offset=offset, limit=limit)

    @app.get(
        "/api/v1/evaluation-runs/{run_id}/collection",
        response_model=EvaluationCollectionView,
        responses=errors,
        tags=["evaluation-runs"],
        operation_id="get_evaluation_collection_observation",
    )
    async def collection(
        run_id: UUID, request: Request, response: Response, subject: AuthorizationSubject = marker
    ) -> EvaluationCollectionView:
        private(response)
        return await (await service(request)).collection(subject, run_id)

    @app.get(
        "/api/v1/evaluation-runs/{run_id}/results",
        response_model=EvaluationResultPage,
        responses=errors,
        tags=["evaluation-runs"],
        operation_id="list_evaluation_result_locators",
    )
    async def results(
        run_id: UUID,
        request: Request,
        response: Response,
        offset: int = Query(default=0, ge=0, le=100000),
        limit: int = Query(default=20, ge=1, le=20),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationResultPage:
        private(response)
        return await (await service(request)).result_locators(
            subject, run_id, offset=offset, limit=limit
        )

    @app.get(
        "/api/v1/evaluation-runs/{run_id}/results/{result_id}",
        response_model=EvaluationResultView,
        responses=errors,
        tags=["evaluation-runs"],
        operation_id="get_authorized_evaluation_result",
    )
    async def result(
        run_id: UUID,
        result_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> EvaluationResultView:
        private(response)
        return await (await service(request)).result(subject, run_id, result_id)

    @app.get(
        "/api/v1/evaluation-runs/{run_id}/comparison",
        response_model=EvaluationComparisonView,
        responses=errors,
        tags=["evaluation-runs"],
        operation_id="compare_authorized_evaluation_versions",
    )
    async def comparison(
        run_id: UUID,
        request: Request,
        response: Response,
        baseline_run_id: UUID,
        baseline_result_id: UUID,
        result_id: UUID,
        subject: AuthorizationSubject = marker,
    ) -> EvaluationComparisonView:
        private(response)
        runtime = cast(EvaluationQueryRuntime, request.app.state.runtime)
        reader = CurrentEvaluationComparisonReader(
            await service(request),
            runtime.evaluation_suites,
            runtime.evaluation_datasets,
            input_proofs=ComparisonPriorInputsReader(
                getattr(runtime, "artifacts", None),
                getattr(runtime, "prior_fault_observations", None),
            ),
        )
        return await EvaluationComparisonService(reader).compare(
            subject, baseline_run_id, baseline_result_id, run_id, result_id
        )
