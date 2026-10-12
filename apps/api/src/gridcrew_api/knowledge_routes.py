"""Frozen knowledge creation/list/detail routes with live per-source authorization."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from gridcrew_application import AuthorizationSubject
from gridcrew_application.knowledge import KnowledgeRecord, KnowledgeService
from gridcrew_contracts.knowledge import (
    CreateKnowledgeSnapshotRequest,
    KnowledgeSnapshotList,
    KnowledgeSnapshotView,
)

from gridcrew_api.registry_routes import ERRORS


def register_knowledge_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    subject_marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/knowledge-snapshots",
        response_model=KnowledgeSnapshotView,
        status_code=201,
        responses=ERRORS,
        tags=["knowledge-snapshots"],
        operation_id="create_knowledge_snapshot",
    )
    async def create(
        request: Request,
        response: Response,
        payload: CreateKnowledgeSnapshotRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        subject: AuthorizationSubject = subject_marker,
    ) -> KnowledgeSnapshotView:
        record = await _service(request).create_snapshot(
            subject, payload, idempotency_key=idempotency_key
        )
        response.headers["ETag"] = f'"{record.object.revision}"'
        return _view(record)

    @app.get(
        "/api/v1/knowledge-snapshots",
        response_model=KnowledgeSnapshotList,
        responses=ERRORS,
        tags=["knowledge-snapshots"],
        operation_id="list_knowledge_snapshots",
    )
    async def list_snapshots(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=1024)] = None,
        subject: AuthorizationSubject = subject_marker,
    ) -> KnowledgeSnapshotList:
        page = await _service(request).list_snapshots(subject, limit=limit, cursor=cursor)
        return KnowledgeSnapshotList(
            items=tuple(_view(record) for record in page.items),
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.get(
        "/api/v1/knowledge-snapshots/{object_id}",
        response_model=KnowledgeSnapshotView,
        responses=ERRORS,
        tags=["knowledge-snapshots"],
        operation_id="get_knowledge_snapshot",
    )
    async def get_snapshot(
        object_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = subject_marker,
    ) -> KnowledgeSnapshotView:
        record = await _service(request).get_snapshot(subject, object_id)
        response.headers["ETag"] = f'"{record.object.revision}"'
        return _view(record)


def _service(request: Request) -> KnowledgeService:
    return cast(KnowledgeService, request.app.state.runtime.knowledge)


def _view(record: KnowledgeRecord) -> KnowledgeSnapshotView:
    obj = record.object
    return KnowledgeSnapshotView(
        id=obj.id,
        tenant_id=obj.tenant_id,
        organization_id=obj.organization_id,
        workspace_id=obj.workspace_id,
        owner_principal_id=obj.owner_principal_id,
        business_key=obj.business_key,
        name=obj.name,
        status=cast(Literal["active", "disabled"], obj.status),
        revision=obj.revision,
        snapshot=record.snapshot,
        checksum=record.checksum,
    )
