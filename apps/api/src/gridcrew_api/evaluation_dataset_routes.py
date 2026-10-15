"""Evaluation dataset authoring/read routes without execution or publication outcomes."""

from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Path, Query, Request
from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_runs import EvaluationCaseInputRegistrar
from gridcrew_contracts.evaluation_datasets import (
    AppendEvaluationDataset,
    CreateEvaluationDataset,
    EvaluationDatasetList,
    EvaluationDatasetPreset,
    EvaluationDatasetVersionView,
)
from gridcrew_contracts.evaluation_runs import (
    EvaluationCaseInputRegistration,
    EvaluationCaseInputs,
    RegisterEvaluationCaseInputs,
)

from gridcrew_api.registry_routes import ERRORS


def register_evaluation_dataset_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.get(
        "/api/v1/evaluation-dataset-presets",
        response_model=EvaluationDatasetPreset,
        responses=ERRORS,
        tags=["evaluation-datasets"],
        operation_id="get_evaluation_dataset_preset",
    )
    async def preset(
        request: Request, workspace_id: UUID, subject: AuthorizationSubject = marker
    ) -> EvaluationDatasetPreset:
        return await cast(
            EvaluationDatasetService, request.app.state.runtime.evaluation_datasets
        ).preset(subject, workspace_id)

    @app.post(
        "/api/v1/evaluation-datasets",
        response_model=EvaluationDatasetVersionView,
        status_code=201,
        responses=ERRORS,
        tags=["evaluation-datasets"],
        operation_id="create_evaluation_dataset",
    )
    async def create(
        request: Request,
        payload: CreateEvaluationDataset,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationDatasetVersionView:
        return await cast(
            EvaluationDatasetService, request.app.state.runtime.evaluation_datasets
        ).create(subject, payload, idempotency_key)

    @app.get(
        "/api/v1/evaluation-datasets",
        response_model=EvaluationDatasetList,
        responses=ERRORS,
        tags=["evaluation-datasets"],
        operation_id="list_evaluation_datasets",
    )
    async def recent(
        request: Request,
        limit: int = Query(default=20, ge=1, le=50),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationDatasetList:
        values, has_more = await cast(
            EvaluationDatasetService, request.app.state.runtime.evaluation_datasets
        ).recent(subject, limit)
        return EvaluationDatasetList(items=values, has_more=has_more)

    @app.get(
        "/api/v1/evaluation-datasets/{dataset_id}",
        response_model=EvaluationDatasetVersionView,
        responses=ERRORS,
        tags=["evaluation-datasets"],
        operation_id="get_evaluation_dataset",
    )
    async def get(
        request: Request, dataset_id: UUID, subject: AuthorizationSubject = marker
    ) -> EvaluationDatasetVersionView:
        return await cast(
            EvaluationDatasetService, request.app.state.runtime.evaluation_datasets
        ).get(subject, dataset_id)

    @app.get(
        "/api/v1/evaluation-datasets/{dataset_id}/versions/{version}",
        response_model=EvaluationDatasetVersionView,
        responses=ERRORS,
        tags=["evaluation-datasets"],
        operation_id="get_evaluation_dataset_version",
    )
    async def get_version(
        request: Request, dataset_id: UUID, version: int, subject: AuthorizationSubject = marker
    ) -> EvaluationDatasetVersionView:
        return await cast(
            EvaluationDatasetService, request.app.state.runtime.evaluation_datasets
        ).get_version(subject, dataset_id, version)

    @app.post(
        "/api/v1/evaluation-datasets/{dataset_id}/versions",
        response_model=EvaluationDatasetVersionView,
        status_code=201,
        responses=ERRORS,
        tags=["evaluation-datasets"],
        operation_id="append_evaluation_dataset",
    )
    async def append(
        request: Request,
        dataset_id: UUID,
        payload: AppendEvaluationDataset,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationDatasetVersionView:
        return await cast(
            EvaluationDatasetService, request.app.state.runtime.evaluation_datasets
        ).append(subject, dataset_id, payload, idempotency_key)

    @app.post(
        "/api/v1/evaluation-datasets/{dataset_id}/versions/{version}/case-input-registrations",
        response_model=EvaluationCaseInputRegistration,
        responses=ERRORS,
        tags=["evaluation-datasets"],
        operation_id="register_evaluation_case_inputs",
    )
    async def register_inputs(
        request: Request,
        dataset_id: UUID,
        payload: RegisterEvaluationCaseInputs,
        version: int = Path(ge=1),
        subject: AuthorizationSubject = marker,
    ) -> EvaluationCaseInputRegistration:
        refs = await cast(
            EvaluationCaseInputRegistrar, request.app.state.runtime.evaluation_case_inputs
        ).register(subject, dataset_id, version)
        return EvaluationCaseInputRegistration(
            dataset_id=dataset_id,
            dataset_version=version,
            cases=tuple(
                EvaluationCaseInputs(case_id=key, goal_input=ref)
                for key, ref in sorted(refs.items())
            ),
        )
