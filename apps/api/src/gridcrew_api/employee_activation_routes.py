"""Short atomic configuration commands with committed receipts, under existing browser security."""

from collections.abc import Awaitable, Callable
from typing import Annotated, Protocol, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request, Response
from gridcrew_application import AuthorizationService, AuthorizationSubject, ResourceNotFound
from gridcrew_application.employee_activations import EmployeeActivationService, PositiveAction
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.workforce import WorkforceService
from gridcrew_contracts import ErrorEnvelope
from gridcrew_contracts.employee_activations import (
    ChangeEmployeeWorkspaceActivations,
    DisableEmployeeRequest,
    EmployeeActivationReceipt,
    EmployeeWorkspaceActivations,
    RevokeEmployeeReleaseRequest,
)
from gridcrew_persistence.employee_activations import SqlEmployeeActivations
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_api.registry_routes import ERRORS, _revision


class EmployeeActivationRuntime(Protocol):
    authorization: AuthorizationService
    assembly_drafts: AssemblyDraftService
    workforce: WorkforceService
    engine: AsyncEngine


def activation_service(request: Request) -> EmployeeActivationService:
    runtime = cast(EmployeeActivationRuntime, request.app.state.runtime)
    return EmployeeActivationService(
        runtime.authorization,
        runtime.assembly_drafts,
        runtime.workforce,
        SqlEmployeeActivations.from_engine(runtime.engine, runtime.authorization),
    )


def committed(response: Response, value: EmployeeActivationReceipt) -> EmployeeActivationReceipt:
    response.headers["ETag"] = f'"{value.employee_version}"'
    response.headers["Location"] = f"/api/v1/employee-activation-operations/{value.operation_id}"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Cookie"
    return value


def register_employee_activation_routes(
    app: FastAPI,
    subject_dependency: Callable[..., Awaitable[AuthorizationSubject]],
) -> None:
    marker = Depends(subject_dependency)
    errors = {**ERRORS, 503: {"model": ErrorEnvelope}}

    @app.get(
        "/api/v1/digital-employees/{employee_id}/workspace-activations",
        response_model=EmployeeWorkspaceActivations,
        responses=errors,
        tags=["employee-activation"],
        operation_id="list_employee_workspace_activations",
    )
    async def list_activations(
        employee_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> EmployeeWorkspaceActivations:
        value = await activation_service(request).list(subject, employee_id)
        response.headers["ETag"] = f'"{value.employee_version}"'
        return value

    def positive(suffix: str, action: PositiveAction) -> None:
        @app.post(
            f"/api/v1/digital-employees/{{employee_id}}/{suffix}",
            response_model=EmployeeActivationReceipt,
            responses=errors,
            tags=["employee-activation"],
            operation_id=f"{action}_employee_workspace_releases",
        )
        async def change(
            employee_id: UUID,
            payload: ChangeEmployeeWorkspaceActivations,
            request: Request,
            response: Response,
            if_match: Annotated[str, Header(alias="If-Match")],
            idempotency_key: Annotated[
                str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
            ],
            subject: AuthorizationSubject = marker,
        ) -> EmployeeActivationReceipt:
            return committed(
                response,
                await activation_service(request).change(
                    subject,
                    employee_id,
                    action,
                    payload,
                    expected_version=_revision(if_match),
                    key=idempotency_key,
                ),
            )

    positive("workspace-activations", "activate")
    positive("rollouts", "rollout")
    positive("rollbacks", "rollback")

    @app.post(
        "/api/v1/digital-employees/{employee_id}/disable-requests",
        response_model=EmployeeActivationReceipt,
        responses=errors,
        tags=["employee-activation"],
        operation_id="disable_employee_new_usage",
    )
    async def disable(
        employee_id: UUID,
        payload: DisableEmployeeRequest,
        request: Request,
        response: Response,
        if_match: Annotated[str, Header(alias="If-Match")],
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
        subject: AuthorizationSubject = marker,
    ) -> EmployeeActivationReceipt:
        return committed(
            response,
            await activation_service(request).change(
                subject,
                employee_id,
                "disable",
                payload,
                expected_version=_revision(if_match),
                key=idempotency_key,
            ),
        )

    @app.post(
        "/api/v1/employee-releases/{release_id}/revocations",
        response_model=EmployeeActivationReceipt,
        responses=errors,
        tags=["employee-activation"],
        operation_id="revoke_assembled_employee_release",
    )
    async def revoke(
        release_id: UUID,
        payload: RevokeEmployeeReleaseRequest,
        request: Request,
        response: Response,
        if_match: Annotated[str, Header(alias="If-Match")],
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
        subject: AuthorizationSubject = marker,
    ) -> EmployeeActivationReceipt:
        service = activation_service(request)
        release = await service.store.release(subject.tenant_id, release_id)
        if release is None:
            raise ResourceNotFound("Employee release not found")
        return committed(
            response,
            await service.change(
                subject,
                release.employee_id,
                "revoke",
                payload,
                expected_version=_revision(if_match),
                key=idempotency_key,
                release=release_id,
            ),
        )

    @app.get(
        "/api/v1/employee-activation-operations/{operation_id}",
        response_model=EmployeeActivationReceipt,
        responses=errors,
        tags=["employee-activation"],
        operation_id="get_employee_activation_receipt",
    )
    async def receipt(
        operation_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> EmployeeActivationReceipt:
        return committed(
            response, await activation_service(request).get_receipt(subject, operation_id)
        )
