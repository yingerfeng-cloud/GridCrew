"""Authorized source intent inputs and actual upload/provenance projections."""

from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Literal, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request
from gridcrew_application import AuthorizationSubject
from gridcrew_application.source_intents import SourceIntentProjection, SourceIntentService
from gridcrew_contracts.artifacts import (
    ArtifactUploadView,
    ArtifactVersionView,
    ArtifactView,
    EvidenceView,
)
from gridcrew_contracts.platform import WorkspaceView
from gridcrew_contracts.source_intents import (
    CreateSourceIntent,
    SourceIntentList,
    SourceIntentProgress,
    SourceIntentView,
)

from gridcrew_api.registry_routes import ERRORS


def progress_view(value: SourceIntentProjection) -> SourceIntentProgress:
    upload = value.upload
    return SourceIntentProgress(
        intent=value.intent,
        source=value.source,
        workspace=WorkspaceView.model_validate(asdict(value.workspace)),
        artifact=ArtifactView.model_validate(asdict(value.artifact)) if value.artifact else None,
        upload=ArtifactUploadView(
            upload_id=upload.upload_id,
            operation_id=upload.operation_id,
            state=cast(Literal["pending_storage", "committed", "failed"], upload.state),
            artifact=ArtifactView.model_validate(asdict(upload.artifact)),
            artifact_version=ArtifactVersionView.model_validate(
                {
                    k: v
                    for k, v in asdict(upload.artifact_version).items()
                    if k in ArtifactVersionView.model_fields
                }
            ),
            evidence=EvidenceView.model_validate(asdict(upload.evidence)),
        )
        if upload
        else None,
        provenance=value.provenance,
    )


def register_source_intent_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/connector-source-intents",
        response_model=SourceIntentView,
        responses=ERRORS,
        operation_id="create_connector_source_intent",
        tags=["connector-source-diagnostics"],
    )
    async def create(
        request: Request, payload: CreateSourceIntent, subject: AuthorizationSubject = marker
    ) -> SourceIntentView:
        return await cast(SourceIntentService, request.app.state.runtime.source_intents).create(
            subject, payload
        )

    @app.get(
        "/api/v1/connector-source-intents",
        response_model=SourceIntentList,
        responses=ERRORS,
        operation_id="list_connector_source_intents",
        tags=["connector-source-diagnostics"],
    )
    async def recent(
        request: Request,
        limit: int = Query(default=20, ge=1, le=50),
        subject: AuthorizationSubject = marker,
    ) -> SourceIntentList:
        values, has_more = await cast(
            SourceIntentService, request.app.state.runtime.source_intents
        ).recent(subject, limit)
        return SourceIntentList(items=tuple(progress_view(v) for v in values), has_more=has_more)

    @app.get(
        "/api/v1/connector-source-intents/{intent_id}",
        response_model=SourceIntentProgress,
        responses=ERRORS,
        operation_id="get_connector_source_intent",
        tags=["connector-source-diagnostics"],
    )
    async def get(
        request: Request, intent_id: UUID, subject: AuthorizationSubject = marker
    ) -> SourceIntentProgress:
        return progress_view(
            await cast(SourceIntentService, request.app.state.runtime.source_intents).get(
                subject, intent_id
            )
        )
