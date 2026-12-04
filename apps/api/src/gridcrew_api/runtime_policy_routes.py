"""Five concrete configuration policy route families using the authenticated platform subject."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Path, Query, Request, Response
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.platform import AuthorizationSubject
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_contracts import ErrorEnvelope
from gridcrew_contracts.platform import ResourceStatus
from gridcrew_contracts.runtime_policies import (
    CreateRuntimePolicyObjectRequest,
    CreateRuntimePolicyVersionRequest,
    PolicyKind,
    RuntimePolicyObjectList,
    RuntimePolicyObjectView,
    RuntimePolicyVersionList,
    RuntimePolicyVersionView,
)
from gridcrew_domain.assembly import AssetKind

from gridcrew_api.registry_routes import _revision

FAMILIES = {
    AssetKind.MODEL_POLICY: "model-policies",
    AssetKind.AUTONOMY_POLICY: "autonomy-policies",
    AssetKind.MEMORY_POLICY: "memory-policies",
    AssetKind.DATA_SCOPE_POLICY: "data-scope-policies",
    AssetKind.PROMPT: "prompt-templates",
}
ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorEnvelope} for code in (401, 403, 404, 409, 422, 503)
}


def register_runtime_policy_routes(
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
        response_model=RuntimePolicyObjectList,
        responses=ERRORS,
        tags=[route],
        operation_id="list_" + operation,
    )
    async def list_objects(
        request: Request,
        subject: AuthorizationSubject = subject_marker,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=1024)] = None,
    ) -> RuntimePolicyObjectList:
        page = await _service(request).list_objects(subject, kind, limit=limit, cursor=cursor)
        return RuntimePolicyObjectList(
            items=[_view(item) for item in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        base,
        response_model=RuntimePolicyObjectView,
        status_code=201,
        responses=ERRORS,
        tags=[route],
        operation_id="create_" + operation,
    )
    async def create_object(
        request: Request,
        response: Response,
        payload: CreateRuntimePolicyObjectRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        subject: AuthorizationSubject = subject_marker,
    ) -> RuntimePolicyObjectView:
        record = await _service(request).create_object(
            subject, kind, payload, idempotency_key=idempotency_key
        )
        response.headers["ETag"] = f'"{record.revision}"'
        return _view(record)

    @app.get(
        base + "/{object_id}",
        response_model=RuntimePolicyObjectView,
        responses=ERRORS,
        tags=[route],
        operation_id="get_" + operation,
    )
    async def get_object(
        object_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = subject_marker,
    ) -> RuntimePolicyObjectView:
        record = await _service(request).get_object(subject, kind, object_id)
        response.headers["ETag"] = f'"{record.revision}"'
        return _view(record)

    @app.get(
        base + "/{object_id}/versions",
        response_model=RuntimePolicyVersionList,
        responses=ERRORS,
        tags=[route],
        operation_id="list_" + operation + "_versions",
    )
    async def list_versions(
        object_id: UUID,
        request: Request,
        subject: AuthorizationSubject = subject_marker,
    ) -> RuntimePolicyVersionList:
        versions = await _service(request).list_versions(subject, kind, object_id)
        return RuntimePolicyVersionList(
            items=[_version_view(value) for value in versions], total=len(versions)
        )

    @app.get(
        base + "/{object_id}/versions/{version}",
        response_model=RuntimePolicyVersionView,
        responses=ERRORS,
        tags=[route],
        operation_id="get_" + operation + "_version",
    )
    async def get_version(
        object_id: UUID,
        version: Annotated[int, Path(ge=1, le=2147483647)],
        request: Request,
        subject: AuthorizationSubject = subject_marker,
    ) -> RuntimePolicyVersionView:
        return _version_view(await _service(request).get_version(subject, kind, object_id, version))

    @app.post(
        base + "/{object_id}/versions",
        response_model=RuntimePolicyVersionView,
        status_code=201,
        responses=ERRORS,
        tags=[route],
        operation_id="create_" + operation + "_version",
    )
    async def create_version(
        object_id: UUID,
        request: Request,
        payload: CreateRuntimePolicyVersionRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        if_match: Annotated[str, Header(alias="If-Match")],
        subject: AuthorizationSubject = subject_marker,
    ) -> RuntimePolicyVersionView:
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


def _service(request: Request) -> RuntimePolicyService:
    return cast(RuntimePolicyService, request.app.state.runtime.runtime_policies)


def _view(record: VersionedObjectRecord) -> RuntimePolicyObjectView:
    return RuntimePolicyObjectView(
        kind=cast(PolicyKind, record.kind.value),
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


def _version_view(value: RuntimePolicyVersionRecord) -> RuntimePolicyVersionView:
    return RuntimePolicyVersionView(snapshot=value.snapshot, checksum=value.checksum)
