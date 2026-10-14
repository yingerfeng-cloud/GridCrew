"""Environment authoring returns version references, never protected target/credential bodies."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Path, Query, Request, Response
from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentRecord,
    ConnectorEnvironmentService,
)
from gridcrew_application.connector_targets import (
    DOCUMENT_CONNECTOR_BINDING,
    DOCUMENT_PROTOCOL_PROFILE,
)
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.connector_environments import (
    ConnectorEnvironmentList,
    ConnectorEnvironmentView,
    ConnectorTargetChoice,
    ConnectorTargetChoices,
    CreateConnectorEnvironmentRequest,
    ReviseConnectorEnvironmentRequest,
)
from gridcrew_domain.assembly import AssetScope

from gridcrew_api.registry_routes import ERRORS, _revision


def register_connector_environment_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)
    base = "/api/v1/connector-environment-bindings"

    @app.post(
        base,
        status_code=201,
        response_model=ConnectorEnvironmentView,
        responses=ERRORS,
        tags=["connector-environments"],
        operation_id="create_connector_environment",
    )
    async def create(
        request: Request,
        response: Response,
        payload: CreateConnectorEnvironmentRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        subject: AuthorizationSubject = marker,
    ) -> ConnectorEnvironmentView:
        record = await _service(request).create_environment(
            subject, payload, idempotency_key=idempotency_key
        )
        response.headers["ETag"] = f'"{record.object.revision}"'
        return _view(record)

    @app.get(
        base,
        response_model=ConnectorEnvironmentList,
        responses=ERRORS,
        tags=["connector-environments"],
        operation_id="list_connector_environments",
    )
    async def listing(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=1024)] = None,
        subject: AuthorizationSubject = marker,
    ) -> ConnectorEnvironmentList:
        page = await _service(request).list_environments(subject, limit=limit, cursor=cursor)
        return ConnectorEnvironmentList(
            items=tuple(_view(v) for v in page.items),
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.get(
        base + "/targets",
        response_model=ConnectorTargetChoices,
        responses=ERRORS,
        tags=["connector-environments"],
        operation_id="list_connector_environment_targets",
    )
    async def list_targets(
        request: Request,
        response: Response,
        organization_id: UUID | None = None,
        workspace_id: UUID | None = None,
        subject: AuthorizationSubject = marker,
    ) -> ConnectorTargetChoices:
        try:
            scope = AssetScope(subject.tenant_id, organization_id, workspace_id)
        except ValueError:
            raise InvalidMutation("Target scope is invalid") from None
        entries = await _service(request).authoring_targets(subject, scope)
        response.headers["Cache-Control"] = "no-store"
        return ConnectorTargetChoices(
            scope=AssetScopeContract.model_validate(scope.to_payload()),
            items=tuple(
                ConnectorTargetChoice.model_validate(
                    {
                        "target_key": entry.target_key,
                        "scope": entry.scope.to_payload(),
                        "target_checksum": entry.checksum,
                        "protocol_profile": DOCUMENT_PROTOCOL_PROFILE,
                        "binding_id": DOCUMENT_CONNECTOR_BINDING,
                        "credential_reference_configured": entry.credential_ref is not None,
                    }
                )
                for entry in entries
            ),
            total=len(entries),
        )

    @app.get(
        base + "/{identity}",
        response_model=ConnectorEnvironmentView,
        responses=ERRORS,
        tags=["connector-environments"],
        operation_id="get_connector_environment",
    )
    async def get(
        identity: UUID, request: Request, response: Response, subject: AuthorizationSubject = marker
    ) -> ConnectorEnvironmentView:
        record = await _service(request).get_environment(subject, identity)
        response.headers["ETag"] = f'"{record.object.revision}"'
        return _view(record)

    @app.get(
        base + "/{identity}/versions/{version}",
        response_model=ConnectorEnvironmentView,
        responses=ERRORS,
        tags=["connector-environments"],
        operation_id="get_connector_environment_version",
    )
    async def get_version(
        identity: UUID,
        version: Annotated[int, Path(ge=1, le=2147483647)],
        request: Request,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> ConnectorEnvironmentView:
        record = await _service(request).get_environment_version(subject, identity, version)
        response.headers["ETag"] = f'"{record.object.revision}"'
        return _view(record)

    @app.post(
        base + "/{identity}/revisions",
        status_code=201,
        response_model=ConnectorEnvironmentView,
        responses=ERRORS,
        tags=["connector-environments"],
        operation_id="revise_connector_environment",
    )
    async def revise(
        identity: UUID,
        request: Request,
        response: Response,
        payload: ReviseConnectorEnvironmentRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        if_match: Annotated[str, Header(alias="If-Match")],
        subject: AuthorizationSubject = marker,
    ) -> ConnectorEnvironmentView:
        record = await _service(request).revise_environment(
            subject,
            identity,
            payload,
            expected_revision=_revision(if_match),
            idempotency_key=idempotency_key,
        )
        response.headers["ETag"] = f'"{record.object.revision}"'
        return _view(record)


def _service(request: Request) -> ConnectorEnvironmentService:
    return cast(ConnectorEnvironmentService, request.app.state.runtime.connector_environments)


def _view(record: ConnectorEnvironmentRecord) -> ConnectorEnvironmentView:
    obj = record.object
    definition = record.snapshot.definition
    assert obj.current_version is not None
    return ConnectorEnvironmentView(
        id=obj.id,
        tenant_id=obj.tenant_id,
        organization_id=obj.organization_id,
        workspace_id=obj.workspace_id,
        owner_principal_id=obj.owner_principal_id,
        business_key=obj.business_key,
        name=obj.name,
        status=cast(Literal["active", "disabled"], obj.status),
        revision=obj.revision,
        current_version=obj.current_version,
        reference=record.reference,
        connector=definition.connector,
        target_key=definition.target.target_key,
        target_checksum=definition.target_checksum,
        protocol_profile=definition.target.protocol_profile,
        credential_reference_configured=definition.target.credential_ref is not None,
    )
