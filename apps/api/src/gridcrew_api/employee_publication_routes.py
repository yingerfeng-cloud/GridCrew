"""Persist publication requests and read original native/business receipts under current IAM."""

from collections.abc import Awaitable, Callable
from functools import partial
from typing import Annotated, Protocol, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request, Response
from gridcrew_application import AuthorizationService, AuthorizationSubject, InvalidMutation
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.employee_publications import (
    EmployeePublicationService,
    StoredPublicationOperation,
)
from gridcrew_application.evaluation_comparison_inputs import ComparisonPriorInputsReader
from gridcrew_application.evaluation_comparisons import CurrentEvaluationComparisonReader
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_queries import EvaluationQueryService
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.publication_funding import PublicationFundingService
from gridcrew_contracts import ErrorEnvelope
from gridcrew_contracts.employee_publications import (
    EmployeePublicationOperation,
    EmployeePublicationOperationView,
    PublicationNativeObservation,
    RequestEmployeePublication,
)
from gridcrew_persistence.employee_publications import SqlEmployeePublications
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from gridcrew_temporal_workflows.employee_publication_observation import TemporalPublicationObserver
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_api.registry_routes import ERRORS
from gridcrew_api.runtime_profile import uses_observed_usage


class EmployeePublicationRuntime(Protocol):
    authorization: AuthorizationService
    assembly_drafts: AssemblyDraftService
    evaluation_datasets: EvaluationDatasetService
    evaluation_suites: EvaluationSuiteService
    engine: AsyncEngine
    temporal_client: Client | None

    async def evaluation_read_queries(self) -> EvaluationQueryService: ...


class PublicationReadObserver:
    def __init__(self, client: Client | None) -> None:
        self.client = client

    async def observe(self, stored: StoredPublicationOperation) -> PublicationNativeObservation:
        if self.client is None:
            return PublicationNativeObservation(reference=stored.reference, status="unavailable")
        try:
            return await TemporalPublicationObserver(self.client).observe(
                stored.reference, first_run_id=stored.first_run_id
            )
        except ValueError:
            raise InvalidMutation(
                "Publication native source differs from its original command"
            ) from None


async def publication_service(runtime: EmployeePublicationRuntime) -> EmployeePublicationService:
    usage_based = uses_observed_usage(runtime)
    rules = (
        partial(pinned_evaluation_rules, usage_based=True)
        if usage_based
        else pinned_evaluation_rules
    )
    return EmployeePublicationService(
        runtime.assembly_drafts,
        PublicationFundingService(
            runtime.authorization,
            runtime.assembly_drafts,
            SqlPublicationFundingReader.from_engine(runtime.engine, test_costs_enabled=True)
            if usage_based
            else SqlPublicationFundingReader.from_engine(runtime.engine),
            test_costs_enabled=usage_based,
        ),
        CurrentEvaluationComparisonReader(
            await runtime.evaluation_read_queries(),
            runtime.evaluation_suites,
            runtime.evaluation_datasets,
            input_proofs=ComparisonPriorInputsReader(
                getattr(runtime, "artifacts", None),
                getattr(runtime, "prior_fault_observations", None),
            ),
        ),
        SqlEmployeePublications.from_engine(
            runtime.engine,
            runtime.authorization,
            rules,
            allow_usage_based=usage_based,
        ),
        rules,
        allow_usage_based=usage_based,
    )


def register_employee_publication_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)
    errors = {**ERRORS, 503: {"model": ErrorEnvelope}}

    def private(response: Response) -> None:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"

    @app.post(
        "/api/v1/employee-releases/{release_id}/publication-requests",
        response_model=EmployeePublicationOperation,
        status_code=202,
        responses=errors,
        tags=["employee-publication"],
        operation_id="request_employee_release_publication",
    )
    async def request_publication(
        release_id: UUID,
        payload: RequestEmployeePublication,
        request: Request,
        response: Response,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
        subject: AuthorizationSubject = marker,
    ) -> EmployeePublicationOperation:
        runtime = cast(EmployeePublicationRuntime, request.app.state.runtime)
        operation = await (await publication_service(runtime)).request(
            subject, release_id, payload, idempotency_key
        )
        private(response)
        response.headers["Location"] = (
            f"/api/v1/employee-publication-operations/{operation.reference.operation_id}"
        )
        return operation

    @app.get(
        "/api/v1/employee-publication-operations/{operation_id}",
        response_model=EmployeePublicationOperationView,
        responses=errors,
        tags=["employee-publication"],
        operation_id="get_employee_publication_operation",
    )
    async def get_publication(
        operation_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> EmployeePublicationOperationView:
        runtime = cast(EmployeePublicationRuntime, request.app.state.runtime)
        service = await publication_service(runtime)
        private(response)
        return await service.read(
            subject, operation_id, PublicationReadObserver(runtime.temporal_client)
        )
