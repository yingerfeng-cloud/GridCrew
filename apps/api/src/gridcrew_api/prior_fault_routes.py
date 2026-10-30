"""Protected server-side diagnostic collection; clients cannot provide receipt content."""

from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from gridcrew_application import AuthorizationSubject
from gridcrew_application.prior_fault_observations import PriorFaultObservationService
from gridcrew_contracts.prior_fault_records import CapturePriorFaultRequestV1, PriorFaultRecordV1

from gridcrew_api.registry_routes import ERRORS


def register_prior_fault_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/connector-prior-fault-observations",
        response_model=PriorFaultRecordV1,
        responses=ERRORS,
        tags=["connector-source-diagnostics"],
        operation_id="capture_prior_fault_observation",
    )
    async def capture(
        request: Request,
        payload: CapturePriorFaultRequestV1,
        subject: AuthorizationSubject = marker,
    ) -> PriorFaultRecordV1:
        service = cast(
            PriorFaultObservationService, request.app.state.runtime.prior_fault_observations
        )
        return await service.capture(subject, payload)

    @app.get(
        "/api/v1/connector-prior-fault-observations/{observation_id}",
        response_model=PriorFaultRecordV1,
        responses=ERRORS,
        tags=["connector-source-diagnostics"],
        operation_id="get_prior_fault_observation",
    )
    async def get_observation(
        request: Request,
        observation_id: UUID,
        subject: AuthorizationSubject = marker,
    ) -> PriorFaultRecordV1:
        service = cast(
            PriorFaultObservationService, request.app.state.runtime.prior_fault_observations
        )
        return await service.get(subject, observation_id)
