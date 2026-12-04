"""Real draft authoring and immutable candidate construction; evaluation stays gated."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from gridcrew_application import AuthorizationSubject
from gridcrew_application.employee_assembly import AssemblyDraftRecord, AssemblyDraftService
from gridcrew_contracts.employee_assembly import (
    AssemblyCandidateHistoryList,
    AssemblyCandidateHistoryView,
    AssemblyCandidateView,
    AssemblyDraftList,
    AssemblyDraftView,
    CreateAssemblyCandidateRequest,
    CreateAssemblyDraftRequest,
    UpdateAssemblyDraftRequest,
)

from gridcrew_api.registry_routes import ERRORS, _revision


def register_employee_assembly_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    subject_marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/digital-employees/{employee_id}/assembly-drafts",
        status_code=201,
        response_model=AssemblyDraftView,
        responses=ERRORS,
        tags=["employee-assembly"],
        operation_id="create_employee_assembly_draft",
    )
    async def create(
        employee_id: UUID,
        request: Request,
        response: Response,
        payload: CreateAssemblyDraftRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        subject: AuthorizationSubject = subject_marker,
    ) -> AssemblyDraftView:
        record = await _service(request).create_draft(
            subject, employee_id, payload, idempotency_key=idempotency_key
        )
        response.headers["ETag"] = f'"{record.current_revision}"'
        return _view(record)

    @app.get(
        "/api/v1/digital-employees/{employee_id}/assembly-drafts",
        response_model=AssemblyDraftList,
        responses=ERRORS,
        tags=["employee-assembly"],
        operation_id="list_employee_assembly_drafts",
    )
    async def list_drafts(
        employee_id: UUID,
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=1024)] = None,
        subject: AuthorizationSubject = subject_marker,
    ) -> AssemblyDraftList:
        page = await _service(request).list_drafts(subject, employee_id, limit=limit, cursor=cursor)
        return AssemblyDraftList(
            items=tuple(_view(record) for record in page.items),
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.get(
        "/api/v1/employee-assembly-drafts/{draft_id}",
        response_model=AssemblyDraftView,
        responses=ERRORS,
        tags=["employee-assembly"],
        operation_id="get_employee_assembly_draft",
    )
    async def get_draft(
        draft_id: UUID,
        request: Request,
        response: Response,
        subject: AuthorizationSubject = subject_marker,
    ) -> AssemblyDraftView:
        record = await _service(request).get_draft(subject, draft_id)
        response.headers["ETag"] = f'"{record.current_revision}"'
        return _view(record)

    @app.patch(
        "/api/v1/employee-assembly-drafts/{draft_id}",
        response_model=AssemblyDraftView,
        responses=ERRORS,
        tags=["employee-assembly"],
        operation_id="update_employee_assembly_draft",
    )
    async def update(
        draft_id: UUID,
        request: Request,
        response: Response,
        payload: UpdateAssemblyDraftRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        if_match: Annotated[str, Header(alias="If-Match")],
        subject: AuthorizationSubject = subject_marker,
    ) -> AssemblyDraftView:
        record = await _service(request).update_draft(
            subject,
            draft_id,
            payload,
            expected_revision=_revision(if_match),
            idempotency_key=idempotency_key,
        )
        response.headers["ETag"] = f'"{record.current_revision}"'
        return _view(record)

    @app.post(
        "/api/v1/employee-assembly-drafts/{draft_id}/candidates",
        status_code=201,
        response_model=AssemblyCandidateView,
        responses=ERRORS,
        tags=["employee-assembly"],
        operation_id="create_employee_assembly_candidate",
    )
    async def candidate(
        draft_id: UUID,
        request: Request,
        payload: CreateAssemblyCandidateRequest,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        if_match: Annotated[str, Header(alias="If-Match")],
        subject: AuthorizationSubject = subject_marker,
    ) -> AssemblyCandidateView:
        return await _service(request).create_candidate(
            subject,
            draft_id,
            payload,
            expected_revision=_revision(if_match),
            idempotency_key=idempotency_key,
        )

    @app.get(
        "/api/v1/digital-employees/{employee_id}/assembly-candidates",
        response_model=AssemblyCandidateHistoryList,
        responses=ERRORS,
        tags=["employee-assembly"],
        operation_id="list_employee_assembly_candidates",
    )
    async def candidate_history(
        employee_id: UUID,
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=1024)] = None,
        subject: AuthorizationSubject = subject_marker,
    ) -> AssemblyCandidateHistoryList:
        page = await _service(request).list_candidate_history(
            subject, employee_id, limit=limit, cursor=cursor
        )
        return AssemblyCandidateHistoryList(
            items=page.items, total=page.total, next_cursor=page.next_cursor
        )

    @app.get(
        "/api/v1/employee-releases/{release_id}/assembly-snapshot",
        response_model=AssemblyCandidateHistoryView,
        responses=ERRORS,
        tags=["employee-assembly"],
        operation_id="get_employee_assembly_candidate_history",
    )
    async def candidate_snapshot(
        release_id: UUID, request: Request, subject: AuthorizationSubject = subject_marker
    ) -> AssemblyCandidateHistoryView:
        return await _service(request).get_candidate_history(subject, release_id)


def _service(request: Request) -> AssemblyDraftService:
    return cast(AssemblyDraftService, request.app.state.runtime.assembly_drafts)


def _view(record: AssemblyDraftRecord) -> AssemblyDraftView:
    return AssemblyDraftView(
        snapshot=record.snapshot,
        checksum=record.checksum,
        current_revision=record.current_revision,
        current_owner_principal_id=record.current_owner_principal_id,
    )
