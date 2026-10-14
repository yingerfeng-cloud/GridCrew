"""Four concrete registry route families using the authenticated platform subject."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Path, Query, Request, Response
from gridcrew_application.platform import AuthorizationSubject, InvalidMutation
from gridcrew_application.registry import RegistryObjectRecord, RegistryService
from gridcrew_contracts import ErrorEnvelope
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.platform import ResourceStatus
from gridcrew_contracts.registry import (
    CreateRegistryObjectRequest,
    CreateRegistryVersionRequest,
    RegistryImplementationList,
    RegistryKind,
    RegistryObjectList,
    RegistryObjectView,
    RegistryOperationRequest,
    RegistrySnapshot,
    RegistryVersionList,
    RegistryVersionView,
    UpdateRegistryObjectRequest,
)
from gridcrew_domain.assembly import AssetKind, AssetScope
from gridcrew_domain.registry import RegistryVersion

from gridcrew_api.registry_catalog import describe_registry_implementation

FAMILIES = {
    AssetKind.SKILL: "skills",
    AssetKind.WORKFLOW: "workflow-definitions",
    AssetKind.TOOL: "tools",
    AssetKind.CONNECTOR: "connectors",
}
ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorEnvelope} for code in (401, 403, 404, 409, 422, 503)
}


def register_registry_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    for kind, route in FAMILIES.items():
        _register_family(app, kind, route, subject_dependency)


def _register_family(
    app: FastAPI,
    kind: AssetKind,
    route: str,
    subject_dependency: Callable[..., Awaitable[AuthorizationSubject]],
) -> None:
    subject_marker = Depends(subject_dependency)
    base = "/api/v1/" + route
    operation = route.replace("-", "_")

    @app.get(
        base,
        response_model=RegistryObjectList,
        responses=ERRORS,
        tags=[route],
        operation_id="list_" + operation,
    )
    async def list_objects(
        request: Request,
        subject: AuthorizationSubject = subject_marker,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=1024)] = None,
    ) -> RegistryObjectList:
        page = await _service(request).list_objects(subject, kind, limit=limit, cursor=cursor)
        return RegistryObjectList(
            items=[_view(item) for item in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        base,
        response_model=RegistryObjectView,
        status_code=201,
        responses=ERRORS,
        tags=[route],
        operation_id="create_" + operation,
    )
    async def create_object(
        request: Request,
        response: Response,
        payload: CreateRegistryObjectRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        subject: AuthorizationSubject = subject_marker,
    ) -> RegistryObjectView:
        record = await _service(request).create_object(
            subject, kind, payload, idempotency_key=idempotency_key
        )
        response.headers["ETag"] = f'"{record.revision}"'
        return _view(record)

    @app.get(
        base + "/implementations",
        response_model=RegistryImplementationList,
        responses=ERRORS,
        tags=[route],
        operation_id="list_" + operation + "_implementations",
    )
    async def list_implementations(
        request: Request,
        response: Response,
        organization_id: UUID | None = None,
        workspace_id: UUID | None = None,
        subject: AuthorizationSubject = subject_marker,
    ) -> RegistryImplementationList:
        if workspace_id is not None and organization_id is None:
            raise InvalidMutation("A workspace needs its organization")
        try:
            scope = AssetScope(subject.tenant_id, organization_id, workspace_id)
        except ValueError:
            raise InvalidMutation("Target scope is invalid") from None
        bindings = await _service(request).authoring_bindings(subject, kind, scope)
        response.headers["Cache-Control"] = "no-store"
        items = [describe_registry_implementation(binding) for binding in bindings]
        return RegistryImplementationList(
            scope=AssetScopeContract(
                tenant_id=scope.tenant_id,
                organization_id=scope.organization_id,
                workspace_id=scope.workspace_id,
            ),
            items=items,
            total=len(items),
        )

    @app.get(
        base + "/{object_id}",
        response_model=RegistryObjectView,
        responses=ERRORS,
        tags=[route],
        operation_id="get_" + operation,
    )
    async def get_object(
        object_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = subject_marker,
    ) -> RegistryObjectView:
        record = await _service(request).get_object(subject, kind, object_id)
        response.headers["ETag"] = f'"{record.revision}"'
        return _view(record)

    @app.patch(
        base + "/{object_id}",
        response_model=RegistryObjectView,
        responses=ERRORS,
        tags=[route],
        operation_id="update_" + operation,
    )
    async def update_object(
        object_id: UUID,
        request: Request,
        response: Response,
        payload: UpdateRegistryObjectRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        if_match: Annotated[str, Header(alias="If-Match")],
        subject: AuthorizationSubject = subject_marker,
    ) -> RegistryObjectView:
        record = await _service(request).update_object(
            subject,
            kind,
            object_id,
            payload,
            expected_revision=_revision(if_match),
            idempotency_key=idempotency_key,
        )
        response.headers["ETag"] = f'"{record.revision}"'
        return _view(record)

    @app.get(
        base + "/{object_id}/versions",
        response_model=RegistryVersionList,
        responses=ERRORS,
        tags=[route],
        operation_id="list_" + operation + "_versions",
    )
    async def list_versions(
        object_id: UUID,
        request: Request,
        subject: AuthorizationSubject = subject_marker,
    ) -> RegistryVersionList:
        versions = await _service(request).list_versions(subject, kind, object_id)
        return RegistryVersionList(
            items=[_version_view(value) for value in versions], total=len(versions)
        )

    @app.get(
        base + "/{object_id}/versions/{version}",
        response_model=RegistryVersionView,
        responses=ERRORS,
        tags=[route],
        operation_id="get_" + operation + "_version",
    )
    async def get_version(
        object_id: UUID,
        version: Annotated[int, Path(ge=1)],
        request: Request,
        subject: AuthorizationSubject = subject_marker,
    ) -> RegistryVersionView:
        return _version_view(await _service(request).get_version(subject, kind, object_id, version))

    @app.post(
        base + "/{object_id}/versions",
        response_model=RegistryVersionView,
        status_code=201,
        responses=ERRORS,
        tags=[route],
        operation_id="create_" + operation + "_version",
    )
    async def create_version(
        object_id: UUID,
        request: Request,
        payload: CreateRegistryVersionRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        if_match: Annotated[str, Header(alias="If-Match")],
        subject: AuthorizationSubject = subject_marker,
    ) -> RegistryVersionView:
        return _version_view(
            await _service(request).create_version(
                subject,
                kind,
                object_id,
                payload,
                expected_revision=_revision(if_match),
                idempotency_key=idempotency_key,
            )
        )

    @app.post(
        base + "/{object_id}/disable",
        response_model=RegistryObjectView,
        responses=ERRORS,
        tags=[route],
        operation_id="disable_" + operation,
    )
    async def disable(
        object_id: UUID,
        request: Request,
        response: Response,
        payload: RegistryOperationRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        if_match: Annotated[str, Header(alias="If-Match")],
        subject: AuthorizationSubject = subject_marker,
    ) -> RegistryObjectView:
        record = await _service(request).update_object(
            subject,
            kind,
            object_id,
            UpdateRegistryObjectRequest(status="disabled", reason=payload.reason),
            expected_revision=_revision(if_match),
            idempotency_key=idempotency_key,
            operation="disable",
        )
        response.headers["ETag"] = f'"{record.revision}"'
        return _view(record)

    @app.post(
        base + "/{object_id}/versions/{version}/tests",
        responses=ERRORS,
        tags=[route],
        operation_id="test_" + operation + "_version",
    )
    async def test_version(
        object_id: UUID,
        version: Annotated[int, Path(ge=1)],
        request: Request,
        payload: RegistryOperationRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        subject: AuthorizationSubject = subject_marker,
    ) -> None:
        _operation_inputs(payload, idempotency_key)
        await _service(request).reject_unready_operation(
            subject, kind, object_id, version, operation="test"
        )

    @app.post(
        base + "/{object_id}/versions/{version}/publications",
        responses=ERRORS,
        tags=[route],
        operation_id="publish_" + operation + "_version",
    )
    async def publish_version(
        object_id: UUID,
        version: Annotated[int, Path(ge=1)],
        request: Request,
        payload: RegistryOperationRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        subject: AuthorizationSubject = subject_marker,
    ) -> None:
        _operation_inputs(payload, idempotency_key)
        await _service(request).reject_unready_operation(
            subject, kind, object_id, version, operation="publish"
        )


def _service(request: Request) -> RegistryService:
    return cast(RegistryService, request.app.state.runtime.registry)


def _view(record: RegistryObjectRecord) -> RegistryObjectView:
    return RegistryObjectView(
        kind=cast(RegistryKind, record.kind.value),
        id=record.id,
        tenant_id=record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
        owner_principal_id=record.owner_principal_id,
        business_key=record.business_key,
        name=record.name,
        status=cast(ResourceStatus, record.status),
        revision=record.revision,
        current_version=record.current_version,
    )


def _version_view(value: RegistryVersion) -> RegistryVersionView:
    return RegistryVersionView(
        snapshot=RegistrySnapshot.model_validate(value.snapshot_payload()),
        checksum=value.reference.checksum,
    )


def _revision(value: str) -> int:
    text = value[1:-1] if value.startswith('"') and value.endswith('"') else value
    if (
        len(text) > 10
        or not text.isascii()
        or not text.isdecimal()
        or not 1 <= int(text) <= 2147483646
    ):
        raise InvalidMutation("If-Match must contain one positive revision")
    return int(text)


def _operation_inputs(payload: RegistryOperationRequest, key: str) -> None:
    if payload.reason != payload.reason.strip() or not key.strip() or len(key) > 128:
        raise InvalidMutation("A trimmed reason and bounded Idempotency-Key are required")
