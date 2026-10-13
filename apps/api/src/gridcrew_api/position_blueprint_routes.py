"""Authorized controlled catalogue and explicit copies into tenant template versions."""

from collections.abc import Awaitable, Callable
from typing import Annotated, cast

from fastapi import Depends, FastAPI, Header, Request
from gridcrew_application import AuthorizationSubject
from gridcrew_application.position_blueprints import PlatformPositionService
from gridcrew_contracts.position_blueprints import (
    ImportPlatformPositionTemplateRequest,
    PlatformPositionTemplateList,
    PositionTemplateImportReceipt,
)

from gridcrew_api.registry_routes import ERRORS


def register_position_blueprint_routes(
    app: FastAPI,
    subject_dependency: Callable[..., Awaitable[AuthorizationSubject]],
) -> None:
    subject_marker = Depends(subject_dependency)

    @app.get(
        "/api/v1/platform-position-templates",
        response_model=PlatformPositionTemplateList,
        responses=ERRORS,
        tags=["position-templates"],
        operation_id="list_platform_position_templates",
    )
    async def catalogue(
        request: Request, subject: AuthorizationSubject = subject_marker
    ) -> PlatformPositionTemplateList:
        service = cast(PlatformPositionService, request.app.state.runtime.position_blueprints)
        return PlatformPositionTemplateList(items=await service.list_templates(subject))

    @app.post(
        "/api/v1/position-templates/platform-imports",
        response_model=PositionTemplateImportReceipt,
        status_code=201,
        responses=ERRORS,
        tags=["position-templates"],
        operation_id="import_platform_position_template",
    )
    async def import_template(
        request: Request,
        payload: ImportPlatformPositionTemplateRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        subject: AuthorizationSubject = subject_marker,
    ) -> PositionTemplateImportReceipt:
        service = cast(PlatformPositionService, request.app.state.runtime.position_blueprints)
        return await service.import_template(subject, payload, idempotency_key=idempotency_key)
