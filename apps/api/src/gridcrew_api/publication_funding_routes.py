"""Publisher-scoped financial source checks; no publication request or money movement."""

from collections.abc import Awaitable, Callable
from typing import Protocol, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Request, Response
from gridcrew_application import AuthorizationService, AuthorizationSubject
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.publication_funding import PublicationFundingService
from gridcrew_contracts import ErrorEnvelope
from gridcrew_contracts.publication_funding import PublicationFundingView
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_api.registry_routes import ERRORS
from gridcrew_api.runtime_profile import uses_observed_usage


class PublicationFundingRuntime(Protocol):
    authorization: AuthorizationService
    assembly_drafts: AssemblyDraftService
    engine: AsyncEngine


def register_publication_funding_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.get(
        "/api/v1/employee-releases/{release_id}/publication-funding-check",
        response_model=PublicationFundingView,
        responses={**ERRORS, 503: {"model": ErrorEnvelope}},
        tags=["employee-publication"],
        operation_id="get_employee_publication_funding_check",
    )
    async def read(
        release_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> PublicationFundingView:
        runtime = cast(PublicationFundingRuntime, request.app.state.runtime)
        usage_based = uses_observed_usage(runtime)
        service = PublicationFundingService(
            runtime.authorization,
            runtime.assembly_drafts,
            SqlPublicationFundingReader.from_engine(runtime.engine, test_costs_enabled=True)
            if usage_based
            else SqlPublicationFundingReader.from_engine(runtime.engine),
            test_costs_enabled=usage_based,
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"
        return await service.read(subject, release_id)
