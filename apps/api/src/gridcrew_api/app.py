"""FastAPI application factory for the GridCrew platform API."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Awaitable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from time import perf_counter
from typing import Annotated, Any, Protocol, cast
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from gridcrew_application import (
    AccessRoleRecord,
    Action,
    ApprovalDetailRecord,
    ArtifactEvidenceLinkRecord,
    ArtifactRecord,
    ArtifactUploadRecord,
    ArtifactVersionRecord,
    AuditEventRecord,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationSubject,
    CommandReceiptRecord,
    DigitalEmployeeRecord,
    EmployeeReleaseRecord,
    EvidenceRecord,
    InputRequestDetailRecord,
    OrganizationRecord,
    PermissionPolicyRecord,
    PlatformApplicationError,
    PolicyReferenceRecord,
    PolicyVersionRecord,
    PositionRecord,
    PositionTemplateRecord,
    PositionTemplateVersionRecord,
    PrincipalRecord,
    ResourceScope,
    RoleAssignmentRecord,
    ScheduleControlReceiptRecord,
    ScheduleOccurrenceRecord,
    ScheduleRecord,
    ScopedMembershipRecord,
    ServiceIdentityRecord,
    TaskRecord,
    TenantRecord,
    WorkflowExecutionRecord,
    WorkspaceRecord,
)
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_config import Settings, load_settings
from gridcrew_contracts import (
    AccessRoleList,
    AccessRoleView,
    ApprovalList,
    ApprovalRoundView,
    ApprovalView,
    ArtifactEvidenceLinkView,
    ArtifactList,
    ArtifactUploadView,
    ArtifactVersionList,
    ArtifactVersionView,
    ArtifactView,
    AuditEventList,
    AuditEventView,
    CommandReceiptView,
    CreateAccessRoleRequest,
    CreateArtifactEvidenceLinkRequest,
    CreateArtifactRequest,
    CreateDigitalEmployeeRequest,
    CreateEvidenceRequest,
    CreateMembershipRequest,
    CreateOrganizationRequest,
    CreatePermissionPolicyRequest,
    CreatePermissionPolicyVersionRequest,
    CreatePositionRequest,
    CreatePositionTemplateRequest,
    CreatePositionTemplateVersionRequest,
    CreateRoleAssignmentRequest,
    CreateScheduleRequest,
    CreateScheduleRevisionRequest,
    CreateServiceIdentityRequest,
    CreateTaskRequest,
    CreateWorkspaceRequest,
    CurrentAuthorizationScope,
    CurrentPrincipal,
    DependencyStatus,
    DigitalEmployeeList,
    DigitalEmployeeView,
    EmployeeReleaseList,
    EmployeeReleaseView,
    ErrorBody,
    ErrorEnvelope,
    EventEnvelope,
    EvidenceList,
    EvidenceView,
    ExecutionProjectionView,
    HealthResponse,
    ImportAcceptanceEmployeeReleaseRequest,
    InputRequestList,
    InputRequestView,
    InputRevisionView,
    LogoutResult,
    MetricSampleView,
    ObservabilitySnapshot,
    OrganizationList,
    OrganizationView,
    PermissionPolicyDetail,
    PermissionPolicyList,
    PermissionPolicyView,
    PolicyReference,
    PolicyVersionList,
    PolicyVersionView,
    PositionList,
    PositionTemplateDetail,
    PositionTemplateList,
    PositionTemplateVersionList,
    PositionTemplateVersionView,
    PositionTemplateView,
    PositionView,
    PrincipalList,
    PrincipalView,
    RequestTaskCancelRequest,
    ResourceStatus,
    ReviewContextValues,
    RevokeArtifactEvidenceLinkRequest,
    RoleAssignmentList,
    RoleAssignmentView,
    ScheduleBackfillRequest,
    ScheduleControlReceiptView,
    ScheduleList,
    ScheduleOccurrenceList,
    ScheduleOccurrenceView,
    ScheduleRevisionView,
    ScheduleSyncView,
    ScheduleVersionCommand,
    ScheduleView,
    ScopedMembershipList,
    ScopedMembershipView,
    SelectTenantRequest,
    ServiceIdentityList,
    ServiceIdentityView,
    ServiceStatus,
    SmokeRequest,
    SmokeWorkflowResult,
    SubmitApprovalDecisionRequest,
    SubmitInputRevisionRequest,
    SystemInfo,
    TaskDeliverableView,
    TaskInputArtifactView,
    TaskList,
    TaskRecoveryCommandRequest,
    TaskTimelineEventView,
    TaskTimelineList,
    TaskView,
    TenantAccess,
    TenantList,
    TenantView,
    UpdateAccessRoleRequest,
    UpdateDigitalEmployeeRequest,
    UpdateMembershipRequest,
    UpdateOrganizationRequest,
    UpdatePositionRequest,
    UpdatePrincipalMembershipRequest,
    UpdateRoleAssignmentRequest,
    UpdateServiceIdentityRequest,
    UpdateTenantRequest,
    UpdateWorkspaceRequest,
    WorkerBuildObservationView,
    WorkflowExecutionRunView,
    WorkflowExecutionView,
    WorkspaceList,
    WorkspaceView,
)
from gridcrew_contracts.formal_schedules import (
    CreateFormalScheduleRequest,
    ReviseFormalScheduleRequest,
)
from gridcrew_contracts.formal_tasks import CreateFormalTaskRequest, FormalTaskTargetList
from gridcrew_contracts.task_agent_approval_review import TaskAgentApprovalReview
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValues
from gridcrew_contracts.task_publication_recovery import TaskPublicationRecoveryView
from gridcrew_domain import ActorType
from gridcrew_observability import bind_context, clear_context, current_trace_id, get_logger
from gridcrew_observability.tracing import current_trace_parent, trace_parent_context
from pydantic import TypeAdapter
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint

from gridcrew_api.authentication import authenticate_request, validate_browser_mutation
from gridcrew_api.connector_environment_routes import register_connector_environment_routes
from gridcrew_api.document_source_routes import register_document_source_routes
from gridcrew_api.employee_activation_routes import register_employee_activation_routes
from gridcrew_api.employee_assembly_routes import register_employee_assembly_routes
from gridcrew_api.employee_publication_routes import register_employee_publication_routes
from gridcrew_api.errors import GridCrewError
from gridcrew_api.evaluation_candidate_plan_routes import register_evaluation_candidate_plan_routes
from gridcrew_api.evaluation_dataset_routes import register_evaluation_dataset_routes
from gridcrew_api.evaluation_query_routes import register_evaluation_query_routes
from gridcrew_api.evaluation_run_routes import register_evaluation_run_routes
from gridcrew_api.evaluation_suite_routes import register_evaluation_suite_routes
from gridcrew_api.formal_schedules import formal_schedule_service
from gridcrew_api.formal_tasks import formal_task_service
from gridcrew_api.knowledge_routes import register_knowledge_routes
from gridcrew_api.model_budget_routes import register_model_budget_routes
from gridcrew_api.model_call_routes import register_model_call_routes
from gridcrew_api.position_blueprint_routes import register_position_blueprint_routes
from gridcrew_api.prior_fault_routes import register_prior_fault_routes
from gridcrew_api.publication_funding_routes import register_publication_funding_routes
from gridcrew_api.registry_routes import register_registry_routes
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime, create_runtime
from gridcrew_api.runtime_policy_routes import register_runtime_policy_routes
from gridcrew_api.sandbox_task_routes import register_sandbox_task_routes
from gridcrew_api.source_intent_routes import register_source_intent_routes

VERSION = "0.0.0"
logger = get_logger(__name__)

ERROR_RESPONSE: dict[str, Any] = {"model": ErrorEnvelope}


class RuntimeFactory(Protocol):
    def __call__(
        self, settings: Settings, *, historical_counters: HistoricalChatCounters | None = None
    ) -> Awaitable[InfrastructureRuntime]: ...


def create_app(
    settings: Settings | None = None,
    *,
    runtime_override: ApiRuntime | None = None,
    historical_counters: HistoricalChatCounters | None = None,
) -> FastAPI:
    return _create_app(
        settings, runtime_override=runtime_override, historical_counters=historical_counters
    )


def _create_app(
    settings: Settings | None = None,
    *,
    runtime_override: ApiRuntime | None = None,
    historical_counters: HistoricalChatCounters | None = None,
    runtime_factory: RuntimeFactory | None = None,
) -> FastAPI:
    if runtime_override is not None and runtime_factory is not None:
        raise ValueError("Provide one runtime composition")
    if runtime_override is not None and historical_counters is not None:
        raise ValueError("Provide historical counters through one runtime composition")
    resolved_settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        factory = runtime_factory if runtime_factory is not None else create_runtime
        runtime = runtime_override or await factory(
            resolved_settings, historical_counters=historical_counters
        )
        app.state.runtime = runtime
        try:
            yield
        finally:
            if runtime_override is None:
                await runtime.close()

    app = FastAPI(
        title="GridCrew API",
        version=VERSION,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "If-Match",
            "Traceparent",
            "X-Correlation-ID",
            "X-CSRF-Token",
            "X-GridCrew-Tenant-ID",
            "X-Request-ID",
        ],
        expose_headers=[
            "Content-Disposition",
            "ETag",
            "Location",
            "X-Checksum-SHA256",
            "X-Correlation-ID",
            "X-Request-ID",
            "X-Trace-ID",
            "X-GridCrew-Source-Read-ID",
        ],
    )
    _register_exception_handlers(app)
    _register_middleware(app)
    _register_routes(app)
    register_registry_routes(app, _platform_subject)
    register_employee_assembly_routes(app, _platform_subject)
    register_position_blueprint_routes(app, _platform_subject)
    register_knowledge_routes(app, _platform_subject)
    register_connector_environment_routes(app, _platform_subject)
    register_document_source_routes(app, _platform_subject)
    register_prior_fault_routes(app, _platform_subject)
    register_source_intent_routes(app, _platform_subject)
    register_evaluation_dataset_routes(app, _platform_subject)
    register_evaluation_suite_routes(app, _platform_subject)
    register_evaluation_candidate_plan_routes(app, _platform_subject)
    register_evaluation_run_routes(app, _platform_subject)
    register_sandbox_task_routes(app, _platform_subject, _task_view)
    register_evaluation_query_routes(app, _platform_subject)
    register_publication_funding_routes(app, _platform_subject)
    register_employee_publication_routes(app, _platform_subject)
    register_employee_activation_routes(app, _platform_subject)
    register_runtime_policy_routes(app, _platform_subject)
    register_model_call_routes(app, _platform_subject)
    register_model_budget_routes(app, _platform_subject)
    _register_contract_schemas(app)
    return app


def _register_contract_schemas(app: FastAPI) -> None:
    """Expose versioned non-route contracts in the canonical API OpenAPI document."""

    default_openapi = app.openapi

    def openapi_with_platform_contracts() -> dict[str, Any]:
        schema = default_openapi()
        schemas = schema.setdefault("components", {}).setdefault("schemas", {})
        schemas["EventEnvelope"] = EventEnvelope.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )
        return schema

    app.openapi = openapi_with_platform_contracts  # type: ignore[method-assign]


def _register_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context(request: Request, call_next: RequestResponseEndpoint) -> Response:
        started = perf_counter()
        response_status = 500
        correlation_id = request.headers.get("x-correlation-id") or str(uuid4())
        request_id = request.headers.get("x-request-id") or str(uuid4())
        runtime: ApiRuntime = request.app.state.runtime
        with runtime.observability.tracer.start_as_current_span(
            f"{request.method} HTTP request",
            context=trace_parent_context(request.headers.get("traceparent")),
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            trace_id = current_trace_id(str(uuid4()).replace("-", ""))
            request.state.correlation_id = correlation_id
            request.state.request_id = request_id
            request.state.trace_id = trace_id
            request.state.trace_parent = current_trace_parent()
            bind_context(
                correlation_id=correlation_id,
                request_id=request_id,
                trace_id=trace_id,
            )
            try:
                response: Response
                # An operator configuration, never a client-controlled header or
                # a business lifecycle state. Stop every API mutation and every
                # authentication transaction before draining the other writers.
                if request.app.state.settings.api_maintenance_mode and (
                    request.url.path.startswith("/auth/")
                    or request.method not in {"GET", "HEAD", "OPTIONS"}
                ):
                    response = _error_response(
                        request,
                        status_code=503,
                        code="GC-MAINTENANCE-MODE",
                        message="New writes are disabled during coordinated maintenance",
                    )
                    response.headers["Retry-After"] = "60"
                else:
                    response = await call_next(request)
                if (
                    request.url.path.startswith(
                        (
                            "/api/v1/evaluation-runs/",
                            "/api/v1/employee-publication-operations/",
                            "/api/v1/employee-activation-operations/",
                            "/api/v1/tasks",
                        )
                    )
                    or (
                        request.url.path.startswith("/api/v1/employee-releases/")
                        and request.url.path.endswith(
                            (
                                "/evaluation-runs",
                                "/publication-funding-check",
                                "/publication-requests",
                                "/revocations",
                            )
                        )
                    )
                    or (
                        request.url.path.startswith("/api/v1/workspaces/")
                        and request.url.path.endswith("/formal-task-targets")
                    )
                    or (
                        request.url.path.startswith("/api/v1/digital-employees/")
                        and request.url.path.endswith(
                            (
                                "/workspace-activations",
                                "/rollouts",
                                "/rollbacks",
                                "/disable-requests",
                            )
                        )
                    )
                ):
                    response.headers["Cache-Control"] = "no-store"
                    if "cookie" not in {
                        value.strip().lower()
                        for value in response.headers.get("Vary", "").split(",")
                    }:
                        response.headers.add_vary_header("Cookie")
                response_status = response.status_code
                return response
            finally:
                duration_ms = (perf_counter() - started) * 1000
                route = request.scope.get("route")
                route_template = getattr(route, "path", None) or "unmatched"
                span.update_name(f"{request.method} {route_template}")
                result = _http_result(response_status)
                attributes = {
                    "http.method": request.method,
                    "http.route": route_template,
                    "http.response.status_code": response_status,
                    "result": result,
                }
                span.set_attribute("http.request.method", request.method)
                span.set_attribute("http.route", route_template)
                span.set_attribute("http.response.status_code", response_status)
                runtime.observability.request_counter.add(1, attributes)
                runtime.observability.request_duration_ms.record(duration_ms, attributes)
                actor = getattr(request.state, "actor", None)
                if response_status in {401, 403}:
                    runtime.observability.authorization_counter.add(
                        1,
                        {
                            "result": "denied",
                            "actor_type": str(getattr(actor, "actor_type", "unknown")),
                        },
                    )
                elif actor is not None and route_template.startswith("/api/v1/"):
                    runtime.observability.authorization_counter.add(
                        1,
                        {
                            "result": "allowed",
                            "actor_type": str(getattr(actor, "actor_type", "unknown")),
                        },
                    )
                artifact_operation = _artifact_operation(request.method, route_template)
                if artifact_operation is not None:
                    artifact_attributes = {
                        "operation": artifact_operation,
                        "result": result,
                    }
                    runtime.observability.artifact_operation_counter.add(1, artifact_attributes)
                    runtime.observability.artifact_operation_duration_ms.record(
                        duration_ms, artifact_attributes
                    )
                logger.info(
                    "http_request_completed", **attributes, duration_ms=round(duration_ms, 3)
                )
                clear_context()

    @app.middleware("http")
    async def response_identifiers(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = _request_value(request, "correlation_id")
        response.headers["X-Request-ID"] = _request_value(request, "request_id")
        response.headers["X-Trace-ID"] = _request_value(request, "trace_id")
        return response


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(GridCrewError)
    async def gridcrew_error(request: Request, error: GridCrewError) -> JSONResponse:
        response = _error_response(
            request,
            status_code=error.status_code,
            code=error.code,
            message=error.message,
            details=error.details,
        )
        if error.status_code == 401:
            response.headers["WWW-Authenticate"] = "Bearer"
        return response

    @app.exception_handler(PlatformApplicationError)
    async def platform_error(request: Request, error: PlatformApplicationError) -> JSONResponse:
        return _error_response(
            request,
            status_code=error.status_code,
            code=error.code,
            message=str(error),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        details = {
            "validation": [
                {"location": list(item["loc"]), "message": item["msg"], "type": item["type"]}
                for item in error.errors()
            ]
        }
        return _error_response(
            request,
            status_code=422,
            code="GC-API-VALIDATION",
            message="Request validation failed",
            details=details,
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        response = _error_response(
            request,
            status_code=error.status_code,
            code="GC-API-HTTP",
            message=str(error.detail),
        )
        if error.headers:
            response.headers.update(error.headers)
        return response

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        logger.exception("unhandled_api_error", error_type=type(error).__name__)
        return _error_response(
            request,
            status_code=500,
            code="GC-API-INTERNAL",
            message="An unexpected server error occurred",
        )


def _register_routes(app: FastAPI) -> None:
    @app.get(
        "/health/live",
        response_model=HealthResponse,
        responses={500: ERROR_RESPONSE},
        tags=["health"],
    )
    async def live(request: Request) -> HealthResponse:
        return _health_response(request, status=ServiceStatus.OK)

    @app.get(
        "/health/ready",
        response_model=HealthResponse,
        responses={500: ERROR_RESPONSE, 503: {"model": HealthResponse}},
        tags=["health"],
    )
    async def ready(request: Request, response: Response) -> HealthResponse:
        dependencies = await _runtime(request).dependencies()
        status = _aggregate_status(dependencies)
        if status is ServiceStatus.UNAVAILABLE:
            response.status_code = 503
        return _health_response(request, status=status, dependencies=dependencies)

    @app.get(
        "/auth/login",
        responses={302: {"description": "Redirect to the configured identity provider"}},
        tags=["authentication"],
    )
    async def login(request: Request) -> RedirectResponse:
        start = await _runtime(request).authentication.begin_login()
        settings: Settings = request.app.state.settings
        response = RedirectResponse(start.authorization_url, status_code=302)
        response.set_cookie(
            settings.login_binding_cookie_name,
            start.browser_binding,
            max_age=settings.login_transaction_ttl_seconds,
            httponly=True,
            secure=settings.secure_cookies,
            samesite="lax",
            path="/auth",
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get(
        "/auth/callback",
        responses={302: {"description": "Login completed"}, 401: ERROR_RESPONSE},
        tags=["authentication"],
    )
    async def callback(request: Request, code: str, state: str) -> RedirectResponse:
        settings: Settings = request.app.state.settings
        session = await _runtime(request).authentication.complete_login(
            code=code,
            state=state,
            browser_binding=request.cookies.get(settings.login_binding_cookie_name),
        )
        response = RedirectResponse(settings.web_base_url, status_code=302)
        response.set_cookie(
            settings.session_cookie_name,
            session.session_token,
            max_age=settings.session_absolute_ttl_seconds,
            httponly=True,
            secure=settings.secure_cookies,
            samesite="lax",
            path="/",
        )
        response.delete_cookie(settings.login_binding_cookie_name, path="/auth")
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post(
        "/auth/logout",
        response_model=LogoutResult,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE},
        tags=["authentication"],
    )
    async def logout(request: Request, response: Response) -> LogoutResult:
        validate_browser_mutation(request)
        settings: Settings = request.app.state.settings
        session_token = request.cookies.get(settings.session_cookie_name)
        if not session_token:
            raise GridCrewError("GC-AUTH-REQUIRED", "Authentication is required", status_code=401)
        await _runtime(request).authentication.logout(
            session_token=session_token,
            csrf_token=request.headers.get("x-csrf-token"),
        )
        response.delete_cookie(settings.session_cookie_name, path="/")
        response.headers["Cache-Control"] = "no-store"
        idp_logout_url = None
        if settings.oidc_end_session_endpoint:
            query = urlencode(
                {
                    "client_id": settings.oidc_client_id,
                    "post_logout_redirect_uri": settings.web_base_url,
                }
            )
            idp_logout_url = f"{settings.oidc_end_session_endpoint}?{query}"
        return LogoutResult(idp_logout_url=idp_logout_url)

    @app.get(
        "/api/v1/me",
        response_model=CurrentPrincipal,
        responses={401: ERROR_RESPONSE},
        tags=["authentication"],
    )
    async def current_principal(request: Request, response: Response) -> CurrentPrincipal:
        settings: Settings = request.app.state.settings
        session_token = request.cookies.get(settings.session_cookie_name)
        identity = await _runtime(request).authentication.authenticate_browser(
            session_token=session_token
        )
        if session_token is None:  # guarded by authenticate_browser; narrows the type.
            raise AssertionError("session token missing after successful authentication")
        csrf_token = await _runtime(request).authentication.rotate_csrf(session_token=session_token)
        response.headers["Cache-Control"] = "no-store"
        return _current_principal(identity, csrf_token=csrf_token)

    @app.get(
        "/api/v1/me/tenants",
        response_model=TenantList,
        responses={401: ERROR_RESPONSE},
        tags=["authentication"],
    )
    async def current_tenants(request: Request, response: Response) -> TenantList:
        settings: Settings = request.app.state.settings
        identity = await _runtime(request).authentication.authenticate_browser(
            session_token=request.cookies.get(settings.session_cookie_name)
        )
        response.headers["Cache-Control"] = "no-store"
        return TenantList(tenants=_tenant_access(identity))

    @app.get(
        "/api/v1/me/authorization-scope",
        response_model=CurrentAuthorizationScope,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE},
        tags=["authentication"],
    )
    async def current_authorization_scope(
        request: Request,
        response: Response,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> CurrentAuthorizationScope:
        snapshot = await _runtime(request).authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None:
            raise GridCrewError(
                "GC-AUTHZ-DENIED",
                "The requested action is not allowed",
                status_code=403,
            )
        denied_actions = {
            action
            for grant in snapshot.grants
            if grant.effect == "deny"
            for action in grant.actions
        }
        action_candidates = sorted(
            {
                action
                for grant in snapshot.grants
                if grant.effect == "allow"
                for action in grant.actions
                if action not in denied_actions
            }
        )
        response.headers["Cache-Control"] = "no-store"
        return CurrentAuthorizationScope(
            tenant_id=snapshot.context.tenant_id,
            action_candidates=action_candidates,
            organization_ids=sorted(snapshot.context.organization_scope, key=str),
            workspace_ids=sorted(snapshot.context.workspace_scope, key=str),
            policy_versions=list(snapshot.context.policy_versions),
        )

    @app.put(
        "/api/v1/me/selected-tenant",
        response_model=CurrentPrincipal,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE},
        tags=["authentication"],
    )
    async def select_tenant(
        request: Request, response: Response, payload: SelectTenantRequest
    ) -> CurrentPrincipal:
        validate_browser_mutation(request)
        settings: Settings = request.app.state.settings
        session_token = request.cookies.get(settings.session_cookie_name)
        if session_token is None:
            raise GridCrewError("GC-AUTH-REQUIRED", "Authentication is required", status_code=401)
        identity = await _runtime(request).authentication.select_tenant(
            session_token=session_token,
            csrf_token=request.headers.get("x-csrf-token"),
            tenant_id=payload.tenant_id,
        )
        csrf_token = await _runtime(request).authentication.rotate_csrf(session_token=session_token)
        response.headers["Cache-Control"] = "no-store"
        return _current_principal(identity, csrf_token=csrf_token)

    @app.get(
        "/api/v1/tenants/{tenant_id}",
        response_model=TenantView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["tenants"],
    )
    async def get_tenant(
        tenant_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> TenantView:
        record = await _runtime(request).platform.get_tenant(subject, tenant_id)
        return _tenant_view(record)

    @app.patch(
        "/api/v1/tenants/{tenant_id}",
        response_model=TenantView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["tenants"],
    )
    async def update_tenant(
        tenant_id: UUID,
        request: Request,
        payload: UpdateTenantRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> TenantView:
        record = await _runtime(request).platform.update_tenant(
            subject,
            tenant_id,
            expected_version=payload.expected_version,
            name=payload.name,
            status=payload.status,
            idempotency_key=idempotency_key,
        )
        return _tenant_view(record)

    @app.get(
        "/api/v1/organizations",
        response_model=OrganizationList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["organizations"],
    )
    async def list_organizations(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> OrganizationList:
        page = await _runtime(request).platform.list_organizations(
            subject, limit=limit, cursor=cursor
        )
        return OrganizationList(
            items=[_organization_view(record) for record in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        "/api/v1/organizations",
        response_model=OrganizationView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["organizations"],
    )
    async def create_organization(
        request: Request,
        payload: CreateOrganizationRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> OrganizationView:
        record = await _runtime(request).platform.create_organization(
            subject,
            business_key=payload.business_key,
            name=payload.name,
            parent_id=payload.parent_id,
            idempotency_key=idempotency_key,
        )
        return _organization_view(record)

    @app.get(
        "/api/v1/organizations/{organization_id}",
        response_model=OrganizationView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["organizations"],
    )
    async def get_organization(
        organization_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> OrganizationView:
        record = await _runtime(request).platform.get_organization(subject, organization_id)
        return _organization_view(record)

    @app.patch(
        "/api/v1/organizations/{organization_id}",
        response_model=OrganizationView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["organizations"],
    )
    async def update_organization(
        organization_id: UUID,
        request: Request,
        payload: UpdateOrganizationRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> OrganizationView:
        record = await _runtime(request).platform.update_organization(
            subject,
            organization_id,
            expected_version=payload.expected_version,
            name=payload.name,
            status=payload.status,
            idempotency_key=idempotency_key,
        )
        return _organization_view(record)

    @app.get(
        "/api/v1/workspaces",
        response_model=WorkspaceList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["workspaces"],
    )
    async def list_workspaces(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> WorkspaceList:
        page = await _runtime(request).platform.list_workspaces(subject, limit=limit, cursor=cursor)
        return WorkspaceList(
            items=[_workspace_view(record) for record in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        "/api/v1/workspaces",
        response_model=WorkspaceView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["workspaces"],
    )
    async def create_workspace(
        request: Request,
        payload: CreateWorkspaceRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> WorkspaceView:
        record = await _runtime(request).platform.create_workspace(
            subject,
            organization_id=payload.organization_id,
            business_key=payload.business_key,
            name=payload.name,
            idempotency_key=idempotency_key,
        )
        return _workspace_view(record)

    @app.get(
        "/api/v1/workspaces/{workspace_id}",
        response_model=WorkspaceView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["workspaces"],
    )
    async def get_workspace(
        workspace_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> WorkspaceView:
        record = await _runtime(request).platform.get_workspace(subject, workspace_id)
        return _workspace_view(record)

    @app.patch(
        "/api/v1/workspaces/{workspace_id}",
        response_model=WorkspaceView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["workspaces"],
    )
    async def update_workspace(
        workspace_id: UUID,
        request: Request,
        payload: UpdateWorkspaceRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> WorkspaceView:
        record = await _runtime(request).platform.update_workspace(
            subject,
            workspace_id,
            expected_version=payload.expected_version,
            name=payload.name,
            status=payload.status,
            idempotency_key=idempotency_key,
        )
        return _workspace_view(record)

    @app.get(
        "/api/v1/principals",
        response_model=PrincipalList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["identities"],
    )
    async def list_principals(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        actor_type: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> PrincipalList:
        page = await _runtime(request).identity.list_principals(
            subject, actor_type=actor_type, limit=limit, cursor=cursor
        )
        return _principal_list(page.items, page.total, page.next_cursor)

    @app.get(
        "/api/v1/users",
        response_model=PrincipalList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["identities"],
    )
    async def list_users(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> PrincipalList:
        page = await _runtime(request).identity.list_principals(
            subject, actor_type="human", limit=limit, cursor=cursor
        )
        return _principal_list(page.items, page.total, page.next_cursor)

    @app.get(
        "/api/v1/principals/{principal_id}",
        response_model=PrincipalView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["identities"],
    )
    @app.get(
        "/api/v1/users/{principal_id}",
        response_model=PrincipalView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["identities"],
    )
    async def get_principal(
        principal_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> PrincipalView:
        record = await _runtime(request).identity.get_principal(subject, principal_id)
        return _principal_view(record)

    @app.patch(
        "/api/v1/principals/{principal_id}",
        response_model=PrincipalView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["identities"],
    )
    @app.patch(
        "/api/v1/users/{principal_id}",
        response_model=PrincipalView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["identities"],
    )
    async def update_principal_membership(
        principal_id: UUID,
        request: Request,
        payload: UpdatePrincipalMembershipRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> PrincipalView:
        record = await _runtime(request).identity.update_principal_membership(
            subject,
            principal_id,
            expected_version=payload.expected_version,
            status=payload.status,
            idempotency_key=idempotency_key,
        )
        return _principal_view(record)

    @app.get(
        "/api/v1/organizations/{organization_id}/members",
        response_model=ScopedMembershipList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["organization-memberships"],
    )
    async def list_organization_memberships(
        organization_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> ScopedMembershipList:
        page = await _runtime(request).identity.list_organization_memberships(
            subject, organization_id, limit=limit, cursor=cursor
        )
        return _membership_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/organizations/{organization_id}/members",
        response_model=ScopedMembershipView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["organization-memberships"],
    )
    async def create_organization_membership(
        organization_id: UUID,
        request: Request,
        payload: CreateMembershipRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScopedMembershipView:
        record = await _runtime(request).identity.create_organization_membership(
            subject,
            organization_id,
            principal_id=payload.principal_id,
            idempotency_key=idempotency_key,
        )
        return _membership_view(record)

    @app.patch(
        "/api/v1/organizations/{organization_id}/members/{principal_id}",
        response_model=ScopedMembershipView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["organization-memberships"],
    )
    async def update_organization_membership(
        organization_id: UUID,
        principal_id: UUID,
        request: Request,
        payload: UpdateMembershipRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScopedMembershipView:
        record = await _runtime(request).identity.update_organization_membership(
            subject,
            organization_id,
            principal_id,
            expected_version=payload.expected_version,
            status=payload.status,
            idempotency_key=idempotency_key,
        )
        return _membership_view(record)

    @app.get(
        "/api/v1/workspaces/{workspace_id}/members",
        response_model=ScopedMembershipList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["workspace-memberships"],
    )
    async def list_workspace_memberships(
        workspace_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> ScopedMembershipList:
        page = await _runtime(request).identity.list_workspace_memberships(
            subject, workspace_id, limit=limit, cursor=cursor
        )
        return _membership_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/workspaces/{workspace_id}/members",
        response_model=ScopedMembershipView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["workspace-memberships"],
    )
    async def create_workspace_membership(
        workspace_id: UUID,
        request: Request,
        payload: CreateMembershipRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScopedMembershipView:
        record = await _runtime(request).identity.create_workspace_membership(
            subject,
            workspace_id,
            principal_id=payload.principal_id,
            idempotency_key=idempotency_key,
        )
        return _membership_view(record)

    @app.patch(
        "/api/v1/workspaces/{workspace_id}/members/{principal_id}",
        response_model=ScopedMembershipView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["workspace-memberships"],
    )
    async def update_workspace_membership(
        workspace_id: UUID,
        principal_id: UUID,
        request: Request,
        payload: UpdateMembershipRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScopedMembershipView:
        record = await _runtime(request).identity.update_workspace_membership(
            subject,
            workspace_id,
            principal_id,
            expected_version=payload.expected_version,
            status=payload.status,
            idempotency_key=idempotency_key,
        )
        return _membership_view(record)

    @app.get(
        "/api/v1/service-identities",
        response_model=ServiceIdentityList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["service-identities"],
    )
    async def list_service_identities(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> ServiceIdentityList:
        page = await _runtime(request).identity.list_service_identities(
            subject, limit=limit, cursor=cursor
        )
        return _service_identity_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/service-identities",
        response_model=ServiceIdentityView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["service-identities"],
    )
    async def create_service_identity(
        request: Request,
        payload: CreateServiceIdentityRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ServiceIdentityView:
        settings: Settings = request.app.state.settings
        record = await _runtime(request).identity.create_service_identity(
            subject,
            issuer=settings.oidc_issuer,
            external_subject=payload.external_subject,
            business_key=payload.business_key,
            display_name=payload.display_name,
            credential_ref=payload.credential_ref,
            purpose=payload.purpose,
            idempotency_key=idempotency_key,
        )
        return _service_identity_view(record)

    @app.get(
        "/api/v1/service-identities/{service_identity_id}",
        response_model=ServiceIdentityView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["service-identities"],
    )
    async def get_service_identity(
        service_identity_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> ServiceIdentityView:
        record = await _runtime(request).identity.get_service_identity(subject, service_identity_id)
        return _service_identity_view(record)

    @app.patch(
        "/api/v1/service-identities/{service_identity_id}",
        response_model=ServiceIdentityView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["service-identities"],
    )
    async def update_service_identity(
        service_identity_id: UUID,
        request: Request,
        payload: UpdateServiceIdentityRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ServiceIdentityView:
        record = await _runtime(request).identity.update_service_identity(
            subject,
            service_identity_id,
            expected_version=payload.expected_version,
            purpose=payload.purpose,
            status=payload.status,
            idempotency_key=idempotency_key,
        )
        return _service_identity_view(record)

    @app.get(
        "/api/v1/access-roles",
        response_model=AccessRoleList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["access-roles"],
    )
    async def list_access_roles(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> AccessRoleList:
        page = await _runtime(request).access_control.list_roles(
            subject, limit=limit, cursor=cursor
        )
        return _access_role_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/access-roles",
        response_model=AccessRoleView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["access-roles"],
    )
    async def create_access_role(
        request: Request,
        payload: CreateAccessRoleRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> AccessRoleView:
        record = await _runtime(request).access_control.create_role(
            subject,
            business_key=payload.business_key,
            name=payload.name,
            policy_bindings=tuple(
                PolicyReferenceRecord(item.policy_id, item.policy_version)
                for item in payload.policy_bindings
            ),
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _access_role_view(record)

    @app.get(
        "/api/v1/access-roles/{role_id}",
        response_model=AccessRoleView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["access-roles"],
    )
    async def get_access_role(
        role_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> AccessRoleView:
        record = await _runtime(request).access_control.get_role(subject, role_id)
        return _access_role_view(record)

    @app.patch(
        "/api/v1/access-roles/{role_id}",
        response_model=AccessRoleView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["access-roles"],
    )
    async def update_access_role(
        role_id: UUID,
        request: Request,
        payload: UpdateAccessRoleRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> AccessRoleView:
        record = await _runtime(request).access_control.update_role(
            subject,
            role_id,
            expected_version=payload.expected_version,
            name=payload.name,
            status=payload.status,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _access_role_view(record)

    @app.get(
        "/api/v1/permission-policies",
        response_model=PermissionPolicyList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["permission-policies"],
    )
    async def list_permission_policies(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> PermissionPolicyList:
        page = await _runtime(request).access_control.list_policies(
            subject, limit=limit, cursor=cursor
        )
        return _permission_policy_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/permission-policies",
        response_model=PermissionPolicyDetail,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["permission-policies"],
    )
    async def create_permission_policy(
        request: Request,
        payload: CreatePermissionPolicyRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> PermissionPolicyDetail:
        policy, version = await _runtime(request).access_control.create_policy(
            subject,
            business_key=payload.business_key,
            effect=payload.effect,
            actions=payload.actions,
            conditions=payload.conditions,
            schema_version=payload.schema_version,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return PermissionPolicyDetail(
            policy=_permission_policy_view(policy),
            version=_policy_version_view(version),
        )

    @app.get(
        "/api/v1/permission-policies/{policy_id}",
        response_model=PermissionPolicyView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["permission-policies"],
    )
    async def get_permission_policy(
        policy_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> PermissionPolicyView:
        record = await _runtime(request).access_control.get_policy(subject, policy_id)
        return _permission_policy_view(record)

    @app.get(
        "/api/v1/permission-policies/{policy_id}/versions",
        response_model=PolicyVersionList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["permission-policies"],
    )
    async def list_permission_policy_versions(
        policy_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> PolicyVersionList:
        records = await _runtime(request).access_control.list_policy_versions(subject, policy_id)
        return PolicyVersionList(
            items=[_policy_version_view(record) for record in records], total=len(records)
        )

    @app.post(
        "/api/v1/permission-policies/{policy_id}/versions",
        response_model=PolicyVersionView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["permission-policies"],
    )
    async def create_permission_policy_version(
        policy_id: UUID,
        request: Request,
        payload: CreatePermissionPolicyVersionRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> PolicyVersionView:
        record = await _runtime(request).access_control.create_policy_version(
            subject,
            policy_id,
            expected_current_version=payload.expected_current_version,
            effect=payload.effect,
            actions=payload.actions,
            conditions=payload.conditions,
            schema_version=payload.schema_version,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _policy_version_view(record)

    @app.get(
        "/api/v1/role-assignments",
        response_model=RoleAssignmentList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["role-assignments"],
    )
    async def list_role_assignments(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> RoleAssignmentList:
        page = await _runtime(request).access_control.list_role_assignments(
            subject, limit=limit, cursor=cursor
        )
        return _role_assignment_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/role-assignments",
        response_model=RoleAssignmentView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["role-assignments"],
    )
    async def create_role_assignment(
        request: Request,
        payload: CreateRoleAssignmentRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> RoleAssignmentView:
        record = await _runtime(request).access_control.create_role_assignment(
            subject,
            principal_id=payload.principal_id,
            role_id=payload.role_id,
            scope_type=payload.scope_type,
            organization_id=payload.organization_id,
            workspace_id=payload.workspace_id,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _role_assignment_view(record)

    @app.get(
        "/api/v1/role-assignments/{assignment_id}",
        response_model=RoleAssignmentView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["role-assignments"],
    )
    async def get_role_assignment(
        assignment_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> RoleAssignmentView:
        record = await _runtime(request).access_control.get_role_assignment(subject, assignment_id)
        return _role_assignment_view(record)

    @app.patch(
        "/api/v1/role-assignments/{assignment_id}",
        response_model=RoleAssignmentView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["role-assignments"],
    )
    async def update_role_assignment(
        assignment_id: UUID,
        request: Request,
        payload: UpdateRoleAssignmentRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> RoleAssignmentView:
        record = await _runtime(request).access_control.update_role_assignment(
            subject,
            assignment_id,
            expected_version=payload.expected_version,
            status=payload.status,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _role_assignment_view(record)

    @app.get(
        "/api/v1/position-templates",
        response_model=PositionTemplateList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["position-templates"],
    )
    async def list_position_templates(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> PositionTemplateList:
        page = await _runtime(request).workforce.list_templates(subject, limit=limit, cursor=cursor)
        return _position_template_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/position-templates",
        response_model=PositionTemplateDetail,
        response_model_exclude_none=True,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["position-templates"],
    )
    async def create_position_template(
        request: Request,
        payload: CreatePositionTemplateRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> PositionTemplateDetail:
        template, version = await _runtime(request).workforce.create_template(
            subject,
            business_key=payload.business_key,
            name=payload.name,
            responsibilities=payload.responsibilities,
            schema_version=payload.schema_version,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return PositionTemplateDetail(
            template=_position_template_view(template),
            version=_position_template_version_view(version),
        )

    @app.get(
        "/api/v1/position-templates/{template_id}",
        response_model=PositionTemplateView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["position-templates"],
    )
    async def get_position_template(
        template_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> PositionTemplateView:
        record = await _runtime(request).workforce.get_template(subject, template_id)
        return _position_template_view(record)

    @app.get(
        "/api/v1/position-templates/{template_id}/versions",
        response_model=PositionTemplateVersionList,
        response_model_exclude_none=True,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["position-templates"],
    )
    async def list_position_template_versions(
        template_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> PositionTemplateVersionList:
        records = await _runtime(request).workforce.list_template_versions(subject, template_id)
        return PositionTemplateVersionList(
            items=[_position_template_version_view(record) for record in records],
            total=len(records),
        )

    @app.post(
        "/api/v1/position-templates/{template_id}/versions",
        response_model=PositionTemplateVersionView,
        response_model_exclude_none=True,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["position-templates"],
    )
    async def create_position_template_version(
        template_id: UUID,
        request: Request,
        payload: CreatePositionTemplateVersionRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> PositionTemplateVersionView:
        record = await _runtime(request).workforce.create_template_version(
            subject,
            template_id,
            expected_current_version=payload.expected_current_version,
            name=payload.name,
            responsibilities=payload.responsibilities,
            schema_version=payload.schema_version,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _position_template_version_view(record)

    @app.get(
        "/api/v1/positions",
        response_model=PositionList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["positions"],
    )
    async def list_positions(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> PositionList:
        page = await _runtime(request).workforce.list_positions(subject, limit=limit, cursor=cursor)
        return _position_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/positions",
        response_model=PositionView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["positions"],
    )
    async def create_position(
        request: Request,
        payload: CreatePositionRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> PositionView:
        record = await _runtime(request).workforce.create_position(
            subject,
            organization_id=payload.organization_id,
            template_id=payload.template_id,
            template_version=payload.template_version,
            business_key=payload.business_key,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _position_view(record)

    @app.get(
        "/api/v1/positions/{position_id}",
        response_model=PositionView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["positions"],
    )
    async def get_position(
        position_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> PositionView:
        record = await _runtime(request).workforce.get_position(subject, position_id)
        return _position_view(record)

    @app.patch(
        "/api/v1/positions/{position_id}",
        response_model=PositionView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["positions"],
    )
    async def update_position(
        position_id: UUID,
        request: Request,
        payload: UpdatePositionRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> PositionView:
        record = await _runtime(request).workforce.update_position(
            subject,
            position_id,
            expected_version=payload.expected_version,
            status=payload.status,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _position_view(record)

    @app.get(
        "/api/v1/digital-employees",
        response_model=DigitalEmployeeList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["digital-employees"],
    )
    async def list_digital_employees(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> DigitalEmployeeList:
        page = await _runtime(request).workforce.list_digital_employees(
            subject, limit=limit, cursor=cursor
        )
        return _digital_employee_list(page.items, page.total, page.next_cursor)

    @app.post(
        "/api/v1/digital-employees",
        response_model=DigitalEmployeeView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["digital-employees"],
    )
    async def create_digital_employee(
        request: Request,
        payload: CreateDigitalEmployeeRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> DigitalEmployeeView:
        record = await _runtime(request).workforce.create_digital_employee(
            subject,
            business_key=payload.business_key,
            display_name=payload.display_name,
            owner_principal_id=payload.owner_principal_id,
            position_id=payload.position_id,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _digital_employee_view(record)

    @app.get(
        "/api/v1/digital-employees/{employee_id}",
        response_model=DigitalEmployeeView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["digital-employees"],
    )
    async def get_digital_employee(
        employee_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> DigitalEmployeeView:
        record = await _runtime(request).workforce.get_digital_employee(subject, employee_id)
        return _digital_employee_view(record)

    @app.patch(
        "/api/v1/digital-employees/{employee_id}",
        response_model=DigitalEmployeeView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["digital-employees"],
    )
    async def update_digital_employee(
        employee_id: UUID,
        request: Request,
        payload: UpdateDigitalEmployeeRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> DigitalEmployeeView:
        record = await _runtime(request).workforce.update_digital_employee(
            subject,
            employee_id,
            expected_version=payload.expected_version,
            owner_principal_id=payload.owner_principal_id,
            position_id=payload.position_id,
            status=payload.status,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _digital_employee_view(record)

    @app.get(
        "/api/v1/employee-releases",
        response_model=EmployeeReleaseList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["employee-releases"],
    )
    async def list_employee_releases(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> EmployeeReleaseList:
        page = await _runtime(request).execution.list_employee_releases(
            subject, limit=limit, cursor=cursor
        )
        return EmployeeReleaseList(
            items=[_employee_release_view(record) for record in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        "/api/v1/employee-releases/acceptance-imports",
        response_model=EmployeeReleaseView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["employee-releases"],
    )
    async def import_acceptance_employee_release(
        request: Request,
        payload: ImportAcceptanceEmployeeReleaseRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> EmployeeReleaseView:
        record = await _runtime(request).execution.import_acceptance_release(
            subject,
            employee_id=payload.employee_id,
            release_version=payload.release_version,
            policy_references=payload.policy_references,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _employee_release_view(record)

    @app.get(
        "/api/v1/employee-releases/{release_id}",
        response_model=EmployeeReleaseView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["employee-releases"],
    )
    async def get_employee_release(
        release_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> EmployeeReleaseView:
        record = await _runtime(request).execution.get_employee_release(subject, release_id)
        return _employee_release_view(record)

    @app.get(
        "/api/v1/schedules",
        response_model=ScheduleList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["schedules"],
    )
    async def list_schedules(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> ScheduleList:
        page = await _runtime(request).schedules.list_schedules(subject, limit=limit, cursor=cursor)
        return ScheduleList(
            items=[_schedule_view(record) for record in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        "/api/v1/schedules",
        response_model=ScheduleView | ScheduleControlReceiptView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def create_schedule(
        request: Request,
        response: Response,
        payload: CreateScheduleRequest | CreateFormalScheduleRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScheduleView | ScheduleControlReceiptView:
        if isinstance(payload, CreateFormalScheduleRequest):
            result = await formal_schedule_service(request).create(
                subject, payload, idempotency_key
            )
            response.headers["Location"] = f"/api/v1/schedules/{result.document.schedule_id}"
            return _schedule_control_receipt_view(result.control)
        record = await _runtime(request).schedules.create_schedule(
            subject,
            business_key=payload.business_key,
            workspace_id=payload.workspace_id,
            employee_release_id=payload.employee_release_id,
            service_principal_id=payload.service_principal_id,
            spec=payload.spec,
            task_template=payload.task_template,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _schedule_view(record)

    @app.get(
        "/api/v1/schedules/{schedule_id}",
        response_model=ScheduleView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["schedules"],
    )
    async def get_schedule(
        schedule_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> ScheduleView:
        return _schedule_view(await _runtime(request).schedules.get_schedule(subject, schedule_id))

    @app.get(
        "/api/v1/schedules/{schedule_id}/sync",
        response_model=ScheduleSyncView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["schedules"],
    )
    async def get_schedule_sync(
        schedule_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> ScheduleSyncView:
        record = await _runtime(request).schedules.get_schedule(subject, schedule_id)
        return await _runtime(request).inspect_schedule(record)

    @app.get(
        "/api/v1/schedules/{schedule_id}/runs",
        response_model=ScheduleOccurrenceList,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def list_schedule_runs(
        schedule_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> ScheduleOccurrenceList:
        page = await _runtime(request).schedules.list_runs(
            subject, schedule_id, limit=limit, cursor=cursor
        )
        return ScheduleOccurrenceList(
            items=[_schedule_occurrence_view(record) for record in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        "/api/v1/schedules/{schedule_id}/revisions",
        response_model=ScheduleControlReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def create_schedule_revision(
        schedule_id: UUID,
        request: Request,
        payload: CreateScheduleRevisionRequest | ReviseFormalScheduleRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScheduleControlReceiptView:
        if isinstance(payload, ReviseFormalScheduleRequest):
            result = await formal_schedule_service(request).revise(
                subject, schedule_id, payload, idempotency_key
            )
            return _schedule_control_receipt_view(result.control)
        record = await _runtime(request).schedules.request_revision(
            subject,
            schedule_id,
            expected_version=payload.expected_version,
            spec=payload.spec,
            task_template=payload.task_template,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _schedule_control_receipt_view(record)

    @app.post(
        "/api/v1/schedules/{schedule_id}/enable",
        response_model=ScheduleControlReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def enable_schedule(
        schedule_id: UUID,
        request: Request,
        payload: ScheduleVersionCommand,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScheduleControlReceiptView:
        return await _request_schedule_control(
            request, subject, schedule_id, payload, idempotency_key, "enable"
        )

    @app.post(
        "/api/v1/schedules/{schedule_id}/pause",
        response_model=ScheduleControlReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def pause_schedule(
        schedule_id: UUID,
        request: Request,
        payload: ScheduleVersionCommand,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScheduleControlReceiptView:
        return await _request_schedule_control(
            request, subject, schedule_id, payload, idempotency_key, "pause"
        )

    @app.post(
        "/api/v1/schedules/{schedule_id}/resume",
        response_model=ScheduleControlReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def resume_schedule(
        schedule_id: UUID,
        request: Request,
        payload: ScheduleVersionCommand,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScheduleControlReceiptView:
        return await _request_schedule_control(
            request, subject, schedule_id, payload, idempotency_key, "resume"
        )

    @app.post(
        "/api/v1/schedules/{schedule_id}/trigger",
        response_model=ScheduleControlReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def trigger_schedule(
        schedule_id: UUID,
        request: Request,
        payload: ScheduleVersionCommand,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScheduleControlReceiptView:
        record = await _runtime(request).schedules.request_trigger(
            subject,
            schedule_id,
            expected_version=payload.expected_version,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _schedule_control_receipt_view(record)

    @app.post(
        "/api/v1/schedules/{schedule_id}/backfills",
        response_model=ScheduleControlReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def backfill_schedule(
        schedule_id: UUID,
        request: Request,
        payload: ScheduleBackfillRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScheduleControlReceiptView:
        record = await _runtime(request).schedules.request_backfill(
            subject,
            schedule_id,
            expected_version=payload.expected_version,
            start_at=payload.start_at,
            end_at=payload.end_at,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _schedule_control_receipt_view(record)

    @app.delete(
        "/api/v1/schedules/{schedule_id}",
        response_model=ScheduleControlReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["schedules"],
    )
    async def delete_schedule(
        schedule_id: UUID,
        request: Request,
        payload: ScheduleVersionCommand,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ScheduleControlReceiptView:
        return await _request_schedule_control(
            request, subject, schedule_id, payload, idempotency_key, "delete"
        )

    @app.get(
        "/api/v1/schedules/{schedule_id}/control-receipts/{command_id}",
        response_model=ScheduleControlReceiptView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["schedules"],
    )
    async def get_schedule_control_receipt(
        schedule_id: UUID,
        command_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> ScheduleControlReceiptView:
        record = await _runtime(request).schedules.get_control_receipt(
            subject, schedule_id, command_id
        )
        return _schedule_control_receipt_view(record)

    @app.get(
        "/api/v1/tasks",
        response_model=TaskList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["tasks"],
    )
    async def list_tasks(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> TaskList:
        page = await _runtime(request).tasks.list_tasks(subject, limit=limit, cursor=cursor)
        return TaskList(
            items=[_task_view(record) for record in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.get(
        "/api/v1/workspaces/{workspace_id}/formal-task-targets",
        response_model=FormalTaskTargetList,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["tasks"],
        operation_id="list_workspace_formal_task_targets",
    )
    async def list_formal_task_targets(
        workspace_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        cursor: UUID | None = None,
    ) -> FormalTaskTargetList:
        return await formal_task_service(request).targets(
            subject,
            workspace_id,
            limit=limit,
            cursor=cursor,
        )

    @app.get(
        "/api/v1/workspaces/{workspace_id}/formal-schedule-targets",
        response_model=FormalTaskTargetList,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["schedules"],
        operation_id="list_workspace_formal_schedule_targets",
    )
    async def list_formal_schedule_targets(
        workspace_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        cursor: UUID | None = None,
    ) -> FormalTaskTargetList:
        return await formal_task_service(request).targets(
            subject,
            workspace_id,
            limit=limit,
            cursor=cursor,
            selection_action=Action.SCHEDULE_MANAGE,
        )

    @app.post(
        "/api/v1/tasks",
        response_model=TaskView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
            503: ERROR_RESPONSE,
        },
        tags=["tasks"],
    )
    async def create_task(
        request: Request,
        payload: CreateTaskRequest | CreateFormalTaskRequest,
        response: Response,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> TaskView:
        if isinstance(payload, CreateFormalTaskRequest):
            record = await formal_task_service(request).create(subject, payload, idempotency_key)
            response.headers["Location"] = f"/api/v1/tasks/{record.id}"
            return _task_view(record)
        record = await _runtime(request).tasks.create_task(
            subject,
            business_key=payload.business_key,
            workspace_id=payload.workspace_id,
            employee_release_id=payload.employee_release_id,
            goal=payload.goal,
            risk_level=payload.risk_level,
            artifact_id=payload.artifact_id,
            artifact_version=payload.artifact_version,
            expected_checksum=payload.expected_checksum,
            require_approval=payload.require_approval,
            approver_principal_id=payload.approver_principal_id,
            escalation_principal_id=payload.escalation_principal_id,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _task_view(record)

    @app.get(
        "/api/v1/tasks/{task_id}",
        response_model=TaskView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["tasks"],
    )
    async def get_task(
        task_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> TaskView:
        return _task_view(await _runtime(request).tasks.get_task(subject, task_id))

    @app.get(
        "/api/v1/tasks/{task_id}/execution",
        response_model=WorkflowExecutionView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["tasks"],
    )
    async def get_task_execution(
        task_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> WorkflowExecutionView:
        runtime = _runtime(request)
        # Scope/permission checks must precede any Temporal query.
        record = await runtime.tasks.get_execution(subject, task_id)
        observation = await runtime.inspect_execution(record)
        return _workflow_execution_view(record).model_copy(
            update={
                "query_status": observation.status,
                "live_phase": observation.phase,
                "query_observed_at": observation.observed_at,
            }
        )

    @app.get(
        "/api/v1/tasks/{task_id}/timeline",
        response_model=TaskTimelineList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["tasks"],
    )
    async def list_task_timeline(
        task_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=64)] = None,
    ) -> TaskTimelineList:
        page = await _runtime(request).tasks.list_timeline(
            subject, task_id, limit=limit, cursor=cursor
        )
        return TaskTimelineList(
            items=[
                TaskTimelineEventView(
                    id=item.id,
                    task_id=item.task_id,
                    chain_sequence=item.chain_sequence,
                    run_id=item.run_id,
                    run_generation=item.run_generation,
                    run_sequence=item.run_sequence,
                    event_type=item.event_type,
                    source=item.source,
                    occurred_at=item.occurred_at,
                    observed_at=item.observed_at,
                )
                for item in page.items
            ],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.get(
        "/api/v1/tasks/{task_id}/input-requests",
        response_model=InputRequestList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["tasks"],
    )
    async def list_task_input_requests(
        task_id: UUID,
        request: Request,
        response: Response,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> InputRequestList:
        records = await _runtime(request).task_commands.list_input_requests(subject, task_id)
        response.headers["Cache-Control"] = "no-store"
        return InputRequestList(items=[_input_request_view(item) for item in records])

    @app.get(
        "/api/v1/approvals",
        response_model=ApprovalList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE},
        tags=["approvals"],
    )
    async def list_approvals(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> ApprovalList:
        records = await _runtime(request).task_commands.list_approvals(subject)
        return ApprovalList(items=[_approval_view(item) for item in records])

    @app.get(
        "/api/v1/approvals/{approval_id}",
        response_model=ApprovalView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["approvals"],
    )
    async def get_approval(
        approval_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> ApprovalView:
        return _approval_view(
            await _runtime(request).task_commands.get_approval(subject, approval_id)
        )

    @app.get(
        "/api/v1/approvals/{approval_id}/rounds/{round}/agent-subject",
        response_model=TaskAgentApprovalReview,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["approvals"],
    )
    async def get_agent_approval_subject(
        approval_id: UUID,
        round: int,
        request: Request,
        response: Response,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> TaskAgentApprovalReview:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"
        return await _runtime(request).task_commands.get_approval_subject(
            subject, approval_id, round
        )

    @app.post(
        "/api/v1/tasks/{task_id}/input-requests/{round}/revisions",
        response_model=CommandReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["tasks"],
    )
    async def submit_input_revision(
        task_id: UUID,
        round: int,
        request: Request,
        response: Response,
        payload: SubmitInputRevisionRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> CommandReceiptView:
        if isinstance(payload.values, ReviewContextValues):
            record = await _runtime(request).task_commands.submit_input_revision(
                subject,
                task_id=task_id,
                round=round,
                command_id=payload.command_id,
                review_context=payload.values.review_context,
                reason=payload.reason,
            )
        else:
            record = await _runtime(request).task_commands.submit_input_revision(
                subject,
                task_id=task_id,
                round=round,
                command_id=payload.command_id,
                agent_values=payload.values,
                reason=payload.reason,
            )
        response.headers["Cache-Control"] = "no-store"
        return _command_receipt_view(record)

    @app.post(
        "/api/v1/tasks/{task_id}/cancel-requests",
        response_model=CommandReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["tasks"],
    )
    async def request_task_cancel(
        task_id: UUID,
        request: Request,
        payload: RequestTaskCancelRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> CommandReceiptView:
        return _command_receipt_view(
            await _runtime(request).task_commands.request_cancel(
                subject,
                task_id=task_id,
                command_id=payload.command_id,
                expected_projection_version=payload.expected_projection_version,
                reason=payload.reason,
            )
        )

    @app.post(
        "/api/v1/tasks/{task_id}/recovery-commands",
        response_model=CommandReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["tasks"],
    )
    async def request_task_recovery(
        task_id: UUID,
        request: Request,
        payload: TaskRecoveryCommandRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> CommandReceiptView:
        return _command_receipt_view(
            await _runtime(request).task_commands.resume_compensation(
                subject,
                task_id=task_id,
                command_id=payload.command_id,
                expected_projection_version=payload.expected_projection_version,
                reason=payload.reason,
                **(
                    {"publication_resolution": payload.publication_resolution}
                    if payload.publication_resolution is not None
                    else {}
                ),
            )
        )

    @app.get(
        "/api/v1/tasks/{task_id}/publication-recovery",
        response_model=TaskPublicationRecoveryView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
        },
        tags=["tasks"],
    )
    async def get_task_publication_recovery(
        task_id: UUID,
        request: Request,
        response: Response,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> TaskPublicationRecoveryView:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"
        return await _runtime(request).task_commands.get_publication_recovery(subject, task_id)

    @app.post(
        "/api/v1/approvals/{approval_id}/rounds/{round}/decisions",
        response_model=CommandReceiptView,
        status_code=202,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["approvals"],
    )
    async def submit_approval_decision(
        approval_id: UUID,
        round: int,
        request: Request,
        payload: SubmitApprovalDecisionRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> CommandReceiptView:
        record = await _runtime(request).task_commands.submit_approval_decision(
            subject,
            approval_id=approval_id,
            round=round,
            command_id=payload.command_id,
            decision_kind=payload.decision,
            conditions=payload.conditions.model_dump(exclude_none=True)
            if payload.conditions is not None
            else None,
            reason=payload.reason,
            expected_subject_digest=payload.expected_subject_digest,
        )
        return _command_receipt_view(record)

    @app.get(
        "/api/v1/tasks/{task_id}/commands/{command_id}/receipt",
        response_model=CommandReceiptView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["tasks"],
    )
    async def get_task_command_receipt(
        task_id: UUID,
        command_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> CommandReceiptView:
        return _command_receipt_view(
            await _runtime(request).task_commands.get_receipt(
                subject, task_id=task_id, command_id=command_id
            )
        )

    @app.get(
        "/api/v1/artifacts",
        response_model=ArtifactList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["artifacts"],
    )
    async def list_artifacts(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
        workspace_id: UUID | None = None,
    ) -> ArtifactList:
        page = await _runtime(request).artifacts.list_artifacts(
            subject, limit=limit, cursor=cursor, workspace_id=workspace_id
        )
        return ArtifactList(
            items=[_artifact_view(record) for record in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        "/api/v1/artifacts",
        response_model=ArtifactView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["artifacts"],
    )
    async def create_artifact(
        request: Request,
        payload: CreateArtifactRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ArtifactView:
        record = await _runtime(request).artifacts.create_artifact(
            subject,
            workspace_id=payload.workspace_id,
            business_key=payload.business_key,
            title=payload.title,
            idempotency_key=idempotency_key,
        )
        return _artifact_view(record)

    @app.get(
        "/api/v1/artifacts/{artifact_id}",
        response_model=ArtifactView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["artifacts"],
    )
    async def get_artifact(
        artifact_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> ArtifactView:
        return _artifact_view(await _runtime(request).artifacts.get_artifact(subject, artifact_id))

    @app.get(
        "/api/v1/artifacts/{artifact_id}/versions",
        response_model=ArtifactVersionList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["artifacts"],
    )
    async def list_artifact_versions(
        artifact_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> ArtifactVersionList:
        records = await _runtime(request).artifacts.list_versions(subject, artifact_id)
        return ArtifactVersionList(
            items=[_artifact_version_view(record) for record in records], total=len(records)
        )

    @app.post(
        "/api/v1/artifacts/{artifact_id}/versions",
        response_model=ArtifactUploadView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            413: ERROR_RESPONSE,
            415: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
            503: ERROR_RESPONSE,
        },
        tags=["artifacts"],
    )
    async def upload_artifact_version(
        artifact_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
        file: Annotated[UploadFile, File()],
        expected_checksum: Annotated[str | None, Form()] = None,
    ) -> ArtifactUploadView:
        async def chunks() -> AsyncIterator[bytes]:
            while chunk := await file.read(64 * 1024):
                yield chunk

        try:
            record = await _runtime(request).artifacts.upload_version(
                subject,
                artifact_id,
                filename=file.filename or "",
                media_type=file.content_type or "",
                chunks=chunks(),
                expected_checksum=expected_checksum,
                idempotency_key=idempotency_key,
            )
        finally:
            await file.close()
        return _artifact_upload_view(record)

    @app.get(
        "/api/v1/artifacts/{artifact_id}/versions/{version}/content",
        responses={
            200: {
                "content": {"application/octet-stream": {}},
                "description": "Authorized attachment download",
            },
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
            503: ERROR_RESPONSE,
        },
        tags=["artifacts"],
    )
    async def download_artifact_version(
        artifact_id: UUID,
        version: int,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> StreamingResponse:
        download = await _runtime(request).artifacts.download(subject, artifact_id, version)

        async def body() -> AsyncIterator[bytes]:
            yield download.content

        return StreamingResponse(
            body(),
            media_type=download.media_type,
            headers={
                "Cache-Control": "no-store, private",
                "Content-Disposition": f'attachment; filename="{download.filename}"',
                "Content-Length": str(download.size_bytes),
                "X-Content-Type-Options": "nosniff",
                "X-Checksum-SHA256": download.checksum,
            },
        )

    @app.get(
        "/api/v1/evidence",
        response_model=EvidenceList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["evidence"],
    )
    async def list_evidence(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> EvidenceList:
        page = await _runtime(request).artifacts.list_evidence(subject, limit=limit, cursor=cursor)
        return EvidenceList(
            items=[_evidence_view(record) for record in page.items],
            total=page.total,
            next_cursor=page.next_cursor,
        )

    @app.post(
        "/api/v1/evidence",
        response_model=EvidenceView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["evidence"],
    )
    async def create_evidence(
        request: Request,
        payload: CreateEvidenceRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> EvidenceView:
        record = await _runtime(request).artifacts.create_evidence(
            subject,
            workspace_id=payload.workspace_id,
            source_kind=payload.source_kind,
            source=payload.source,
            request_id=payload.request_id,
            service_or_model_version=payload.service_or_model_version,
            data_time=payload.data_time,
            checksum=payload.checksum,
            idempotency_key=idempotency_key,
        )
        return _evidence_view(record)

    @app.get(
        "/api/v1/evidence/{evidence_id}",
        response_model=EvidenceView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["evidence"],
    )
    async def get_evidence(
        evidence_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> EvidenceView:
        return _evidence_view(await _runtime(request).artifacts.get_evidence(subject, evidence_id))

    @app.post(
        "/api/v1/artifact-evidence-links",
        response_model=ArtifactEvidenceLinkView,
        status_code=201,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["artifact-evidence-links"],
    )
    async def create_artifact_evidence_link(
        request: Request,
        payload: CreateArtifactEvidenceLinkRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ArtifactEvidenceLinkView:
        record = await _runtime(request).artifacts.create_evidence_link(
            subject,
            artifact_id=payload.artifact_id,
            artifact_version=payload.artifact_version,
            evidence_id=payload.evidence_id,
            relation_type=payload.relation_type,
            idempotency_key=idempotency_key,
        )
        return _artifact_evidence_link_view(record)

    @app.patch(
        "/api/v1/artifact-evidence-links/{link_id}",
        response_model=ArtifactEvidenceLinkView,
        responses={
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            404: ERROR_RESPONSE,
            409: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
        },
        tags=["artifact-evidence-links"],
    )
    async def revoke_artifact_evidence_link(
        link_id: UUID,
        request: Request,
        payload: RevokeArtifactEvidenceLinkRequest,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    ) -> ArtifactEvidenceLinkView:
        record = await _runtime(request).artifacts.revoke_evidence_link(
            subject,
            link_id,
            reason=payload.reason,
            idempotency_key=idempotency_key,
        )
        return _artifact_evidence_link_view(record)

    @app.get(
        "/api/v1/audit-events",
        response_model=AuditEventList,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 422: ERROR_RESPONSE},
        tags=["audit-events"],
    )
    async def list_audit_events(
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
        actor_id: UUID | None = None,
        action: Annotated[str | None, Query(max_length=256)] = None,
        object_type: Annotated[str | None, Query(max_length=128)] = None,
        organization_id: UUID | None = None,
        workspace_id: UUID | None = None,
        occurred_from: datetime | None = None,
        occurred_to: datetime | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> AuditEventList:
        page = await _runtime(request).audit.list_events(
            subject,
            actor_id=actor_id,
            action=action,
            object_type=object_type,
            organization_id=organization_id,
            workspace_id=workspace_id,
            occurred_from=occurred_from,
            occurred_to=occurred_to,
            limit=limit,
            cursor=cursor,
        )
        return _audit_event_list(page.items, page.total, page.next_cursor)

    @app.get(
        "/api/v1/audit-events/{audit_event_id}",
        response_model=AuditEventView,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 404: ERROR_RESPONSE},
        tags=["audit-events"],
    )
    async def get_audit_event(
        audit_event_id: UUID,
        request: Request,
        subject: Annotated[AuthorizationSubject, Depends(_platform_subject)],
    ) -> AuditEventView:
        record = await _runtime(request).audit.get_event(subject, audit_event_id)
        return _audit_event_view(record)

    @app.get(
        "/api/v1/system/info",
        response_model=SystemInfo,
        responses={401: ERROR_RESPONSE, 500: ERROR_RESPONSE},
        tags=["system"],
        dependencies=[Depends(_authorize_system_request)],
    )
    async def system_info(request: Request) -> SystemInfo:
        settings: Settings = request.app.state.settings
        return SystemInfo(
            release=VERSION,
            environment=settings.env.value,
            service=settings.service_name,
            smoke_endpoint_enabled=settings.smoke_endpoint_enabled,
        )

    @app.get(
        "/api/v1/system/dependencies",
        response_model=HealthResponse,
        responses={401: ERROR_RESPONSE, 500: ERROR_RESPONSE},
        tags=["system"],
        dependencies=[Depends(_authorize_system_request)],
    )
    async def system_dependencies(request: Request) -> HealthResponse:
        dependencies = await _runtime(request).dependencies()
        return _health_response(
            request,
            status=_aggregate_status(dependencies),
            dependencies=dependencies,
        )

    @app.get(
        "/api/v1/system/observability/metrics",
        response_model=ObservabilitySnapshot,
        responses={401: ERROR_RESPONSE, 403: ERROR_RESPONSE, 503: ERROR_RESPONSE},
        tags=["system"],
        dependencies=[Depends(_authorize_system_request)],
    )
    async def system_observability_metrics(request: Request) -> ObservabilitySnapshot:
        samples = await _runtime(request).query_observability_metrics()
        return ObservabilitySnapshot(
            collected_at=datetime.now(UTC),
            samples=[
                MetricSampleView(name=sample.name, labels=sample.labels, value=sample.value)
                for sample in samples
            ],
        )

    @app.post(
        "/api/v1/system/smoke/temporal",
        response_model=SmokeWorkflowResult,
        responses={
            404: ERROR_RESPONSE,
            401: ERROR_RESPONSE,
            403: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
            500: ERROR_RESPONSE,
            502: ERROR_RESPONSE,
            503: ERROR_RESPONSE,
            504: ERROR_RESPONSE,
        },
        tags=["system"],
        dependencies=[Depends(_authorize_system_request)],
    )
    async def temporal_smoke(request: Request, payload: SmokeRequest) -> SmokeWorkflowResult:
        settings: Settings = request.app.state.settings
        if not settings.smoke_endpoint_enabled:
            raise GridCrewError(
                "GC-API-SMOKE-DISABLED",
                "Platform smoke endpoint is disabled",
                status_code=404,
            )
        return await _runtime(request).execute_smoke(
            payload,
            correlation_id=_request_value(request, "correlation_id"),
            trace_id=_request_value(request, "trace_id"),
        )


def _runtime(request: Request) -> ApiRuntime:
    return cast(ApiRuntime, request.app.state.runtime)


async def _platform_subject(
    request: Request,
    identity: Any = Depends(authenticate_request),  # noqa: B008 - FastAPI dependency marker
) -> AuthorizationSubject:
    tenant_id = identity.selected_tenant_id
    if tenant_id is None:
        raise GridCrewError(
            "GC-AUTHZ-TENANT-REQUIRED",
            "An active tenant must be selected",
            status_code=403,
        )
    try:
        actor_type = ActorType(identity.actor_type)
        authentication_method = AuthenticationMethod(request.state.authentication_method)
    except ValueError as error:
        raise GridCrewError(
            "GC-AUTHZ-CONTEXT-INVALID",
            "The authorization context is invalid",
            status_code=403,
        ) from error
    return AuthorizationSubject(
        principal_id=identity.principal_id,
        actor_type=actor_type,
        authentication_method=authentication_method,
        tenant_id=tenant_id,
        source_fingerprint=_source_fingerprint(request),
        correlation_id=_request_value(request, "correlation_id"),
        trace_id=_request_value(request, "trace_id"),
        trace_parent=getattr(request.state, "trace_parent", None),
    )


async def _authorize_system_request(
    request: Request,
    identity: Any = Depends(authenticate_request),  # noqa: B008 - FastAPI dependency marker
) -> Any:
    tenant_id = identity.selected_tenant_id
    if tenant_id is None:
        raise GridCrewError(
            "GC-AUTHZ-TENANT-REQUIRED",
            "An active tenant must be selected",
            status_code=403,
        )
    try:
        actor_type = ActorType(identity.actor_type)
        authentication_method = AuthenticationMethod(request.state.authentication_method)
    except ValueError as error:
        raise GridCrewError(
            "GC-AUTHZ-CONTEXT-INVALID",
            "The authorization context is invalid",
            status_code=403,
        ) from error
    context, decision = await _runtime(request).authorization.authorize(
        principal_id=identity.principal_id,
        actor_type=actor_type,
        authentication_method=authentication_method,
        tenant_id=tenant_id,
        request=AuthorizationRequest(
            action=Action.SYSTEM_DIAGNOSE.value,
            resource_type="system",
            resource_id=None,
            scope=ResourceScope(tenant_id=tenant_id),
        ),
        source_fingerprint=_source_fingerprint(request),
        correlation_id=_request_value(request, "correlation_id"),
        trace_id=_request_value(request, "trace_id"),
    )
    if not decision.allowed or context is None:
        raise GridCrewError(
            "GC-AUTHZ-DENIED",
            "The requested action is not allowed",
            status_code=403,
        )
    request.state.actor_context = context
    return context


def _source_fingerprint(request: Request) -> str:
    client_host = request.client.host if request.client else "unknown"
    user_agent = request.headers.get("user-agent", "")[:256]
    return hashlib.sha256(f"{client_host}|{user_agent}".encode()).hexdigest()


def _tenant_access(identity: Any) -> list[TenantAccess]:
    return [
        TenantAccess(
            tenant_id=tenant.tenant_id,
            business_key=tenant.business_key,
            name=tenant.name,
        )
        for tenant in identity.tenants
    ]


def _current_principal(identity: Any, *, csrf_token: str) -> CurrentPrincipal:
    return CurrentPrincipal(
        principal_id=identity.principal_id,
        actor_type=identity.actor_type,
        display_name=identity.display_name,
        selected_tenant_id=identity.selected_tenant_id,
        tenants=_tenant_access(identity),
        csrf_token=csrf_token,
    )


def _tenant_view(record: TenantRecord) -> TenantView:
    return TenantView(
        id=record.id,
        business_key=record.business_key,
        name=record.name,
        status=cast(ResourceStatus, record.status),
        version=record.version,
    )


def _organization_view(record: OrganizationRecord) -> OrganizationView:
    return OrganizationView(
        id=record.id,
        tenant_id=record.tenant_id,
        business_key=record.business_key,
        name=record.name,
        parent_id=record.parent_id,
        status=cast(ResourceStatus, record.status),
        version=record.version,
    )


def _workspace_view(record: WorkspaceRecord) -> WorkspaceView:
    return WorkspaceView(
        id=record.id,
        tenant_id=record.tenant_id,
        organization_id=record.organization_id,
        business_key=record.business_key,
        name=record.name,
        status=cast(ResourceStatus, record.status),
        version=record.version,
    )


def _principal_view(record: PrincipalRecord) -> PrincipalView:
    return PrincipalView(
        id=record.id,
        actor_type=record.actor_type,
        display_name=record.display_name,
        status=cast(ResourceStatus, record.status),
        version=record.version,
        membership_status=cast(ResourceStatus, record.membership_status),
        membership_version=record.membership_version,
    )


def _principal_list(
    records: tuple[PrincipalRecord, ...], total: int, next_cursor: str | None
) -> PrincipalList:
    return PrincipalList(
        items=[_principal_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _membership_view(record: ScopedMembershipRecord) -> ScopedMembershipView:
    return ScopedMembershipView(
        id=record.id,
        tenant_id=record.tenant_id,
        scope_id=record.scope_id,
        principal_id=record.principal_id,
        status=cast(ResourceStatus, record.status),
        version=record.version,
    )


def _membership_list(
    records: tuple[ScopedMembershipRecord, ...], total: int, next_cursor: str | None
) -> ScopedMembershipList:
    return ScopedMembershipList(
        items=[_membership_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _service_identity_view(record: ServiceIdentityRecord) -> ServiceIdentityView:
    return ServiceIdentityView(
        id=record.id,
        tenant_id=record.tenant_id,
        principal_id=record.principal_id,
        business_key=record.business_key,
        display_name=record.display_name,
        purpose=record.purpose,
        status=cast(ResourceStatus, record.status),
        version=record.version,
    )


def _service_identity_list(
    records: tuple[ServiceIdentityRecord, ...], total: int, next_cursor: str | None
) -> ServiceIdentityList:
    return ServiceIdentityList(
        items=[_service_identity_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _access_role_view(record: AccessRoleRecord) -> AccessRoleView:
    return AccessRoleView(
        id=record.id,
        tenant_id=record.tenant_id,
        business_key=record.business_key,
        name=record.name,
        status=cast(ResourceStatus, record.status),
        version=record.version,
        policy_bindings=[
            PolicyReference(
                policy_id=reference.policy_id,
                policy_version=reference.policy_version,
            )
            for reference in record.policy_bindings
        ],
    )


def _access_role_list(
    records: tuple[AccessRoleRecord, ...], total: int, next_cursor: str | None
) -> AccessRoleList:
    return AccessRoleList(
        items=[_access_role_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _permission_policy_view(record: PermissionPolicyRecord) -> PermissionPolicyView:
    return PermissionPolicyView(
        id=record.id,
        tenant_id=record.tenant_id,
        business_key=record.business_key,
        current_version=record.current_version,
    )


def _permission_policy_list(
    records: tuple[PermissionPolicyRecord, ...], total: int, next_cursor: str | None
) -> PermissionPolicyList:
    return PermissionPolicyList(
        items=[_permission_policy_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _policy_version_view(record: PolicyVersionRecord) -> PolicyVersionView:
    return PolicyVersionView(
        policy_id=record.policy_id,
        version=record.version,
        effect=cast(Any, record.effect),
        actions=list(record.actions),
        conditions=dict(record.conditions),
        schema_version=record.schema_version,
        checksum=record.checksum,
    )


def _role_assignment_view(record: RoleAssignmentRecord) -> RoleAssignmentView:
    return RoleAssignmentView(
        id=record.id,
        tenant_id=record.tenant_id,
        principal_id=record.principal_id,
        role_id=record.role_id,
        scope_type=cast(Any, record.scope_type),
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
        status=cast(ResourceStatus, record.status),
        version=record.version,
    )


def _role_assignment_list(
    records: tuple[RoleAssignmentRecord, ...], total: int, next_cursor: str | None
) -> RoleAssignmentList:
    return RoleAssignmentList(
        items=[_role_assignment_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _position_template_view(record: PositionTemplateRecord) -> PositionTemplateView:
    return PositionTemplateView(
        id=record.id,
        tenant_id=record.tenant_id,
        business_key=record.business_key,
        current_version=record.current_version,
        status=cast(ResourceStatus, record.status),
    )


def _position_template_version_view(
    record: PositionTemplateVersionRecord,
) -> PositionTemplateVersionView:
    return PositionTemplateVersionView(
        template_id=record.template_id,
        version=record.version,
        name=record.name,
        responsibilities=list(record.responsibilities),
        schema_version=record.schema_version,
        checksum=record.checksum,
        blueprint=record.blueprint,
    )


def _position_template_list(
    records: tuple[PositionTemplateRecord, ...], total: int, next_cursor: str | None
) -> PositionTemplateList:
    return PositionTemplateList(
        items=[_position_template_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _position_view(record: PositionRecord) -> PositionView:
    return PositionView(
        id=record.id,
        tenant_id=record.tenant_id,
        organization_id=record.organization_id,
        template_id=record.template_id,
        template_version=record.template_version,
        business_key=record.business_key,
        status=cast(ResourceStatus, record.status),
        version=record.version,
    )


def _position_list(
    records: tuple[PositionRecord, ...], total: int, next_cursor: str | None
) -> PositionList:
    return PositionList(
        items=[_position_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _digital_employee_view(record: DigitalEmployeeRecord) -> DigitalEmployeeView:
    return DigitalEmployeeView(
        id=record.id,
        tenant_id=record.tenant_id,
        principal_id=record.principal_id,
        display_name=record.display_name,
        owner_principal_id=record.owner_principal_id,
        position_id=record.position_id,
        organization_id=record.organization_id,
        active_release_id=record.active_release_id,
        business_key=record.business_key,
        status=cast(ResourceStatus, record.status),
        version=record.version,
    )


def _digital_employee_list(
    records: tuple[DigitalEmployeeRecord, ...], total: int, next_cursor: str | None
) -> DigitalEmployeeList:
    return DigitalEmployeeList(
        items=[_digital_employee_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _employee_release_view(record: EmployeeReleaseRecord) -> EmployeeReleaseView:
    return EmployeeReleaseView(
        id=record.id,
        tenant_id=record.tenant_id,
        employee_id=record.employee_id,
        release_version=record.release_version,
        workflow_type=cast(Any, record.workflow_type),
        workflow_build_id=record.workflow_build_id,
        workflow_contract_version=record.workflow_contract_version,
        input_schema=dict(record.input_schema),
        output_schema=dict(record.output_schema),
        policy_references=list(record.policy_references),
        dependency_manifest=dict(record.dependency_manifest),
        checksum=record.checksum,
        source_kind=cast(Any, record.source_kind),
        status=cast(Any, record.status),
    )


def _task_view(record: TaskRecord) -> TaskView:
    return TaskView(
        id=record.id,
        tenant_id=record.tenant_id,
        business_key=record.business_key,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
        requester_principal_id=record.requester_principal_id,
        owner_principal_id=record.owner_principal_id,
        employee_release_id=record.employee_release_id,
        goal=record.goal,
        risk_level=cast(Any, record.risk_level),
        input_manifest=record.input_manifest,
        input_digest=record.input_digest,
        version=record.version,
        created_at=record.created_at,
        dispatch_id=record.dispatch_id,
        dispatch_status=cast(Any, record.dispatch_status),
        inputs=[
            TaskInputArtifactView(
                artifact_id=item.artifact_id,
                artifact_version=item.artifact_version,
                input_role=cast(Any, item.input_role),
            )
            for item in record.inputs
        ],
        deliverables=[
            TaskDeliverableView(
                artifact_id=item.artifact_id,
                artifact_version=item.artifact_version,
                relation_type=cast(Any, item.relation_type),
                checksum=item.checksum,
                evidence_id=item.evidence_id,
                delivery_status=cast(Any, item.delivery_status),
                compensation_operation_id=item.compensation_operation_id,
            )
            for item in record.deliverables
        ],
        execution=(
            ExecutionProjectionView(
                state=record.execution.state,
                detail_code=record.execution.detail_code,
                namespace=record.execution.namespace,
                workflow_id=record.execution.workflow_id,
                run_id=record.execution.run_id,
                run_generation=record.execution.run_generation,
                run_sequence=record.execution.run_sequence,
                chain_sequence=record.execution.chain_sequence,
                progress=record.execution.progress,
                source=record.execution.source,
                observed_at=record.execution.observed_at,
                synchronized_at=record.execution.synchronized_at,
                sync_status=cast(Any, record.execution.sync_status),
            )
            if record.execution is not None
            else None
        ),
    )


def _schedule_view(record: ScheduleRecord) -> ScheduleView:
    return ScheduleView(
        id=record.id,
        tenant_id=record.tenant_id,
        business_key=record.business_key,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
        temporal_schedule_id=record.temporal_schedule_id,
        employee_release_id=record.employee_release_id,
        service_principal_id=record.service_principal_id,
        status=cast(Any, record.status),
        current_revision=ScheduleRevisionView(
            revision=record.current_revision,
            spec=record.spec,
            task_template=record.task_template,
            input_digest=record.input_digest,
            created_by=record.revision_created_by,
            created_at=record.revision_created_at,
        ),
        version=record.version,
        created_at=record.created_at,
        temporal_sync_status=cast(Any, record.temporal_sync_status),
    )


async def _request_schedule_control(
    request: Request,
    subject: AuthorizationSubject,
    schedule_id: UUID,
    payload: ScheduleVersionCommand,
    idempotency_key: str,
    operation: str,
) -> ScheduleControlReceiptView:
    record = await _runtime(request).schedules.request_state_control(
        subject,
        schedule_id,
        operation=operation,
        expected_version=payload.expected_version,
        reason=payload.reason,
        idempotency_key=idempotency_key,
    )
    return _schedule_control_receipt_view(record)


def _schedule_control_receipt_view(
    record: ScheduleControlReceiptRecord,
) -> ScheduleControlReceiptView:
    return ScheduleControlReceiptView(
        schedule_id=record.schedule_id,
        command_id=record.command_id,
        operation=cast(Any, record.operation),
        status=cast(Any, record.status),
        requested_version=record.requested_version,
        temporal_request_id=record.temporal_request_id,
        error_code=record.error_code,
    )


def _schedule_occurrence_view(record: ScheduleOccurrenceRecord) -> ScheduleOccurrenceView:
    return ScheduleOccurrenceView(
        schedule_id=record.schedule_id,
        occurrence_key=record.occurrence_key,
        scheduled_at=record.scheduled_at,
        trigger_kind=cast(Any, record.trigger_kind),
        task_id=record.task_id,
        workflow_id=record.workflow_id,
        run_id=record.run_id,
        result=record.result,
        created_at=record.created_at,
    )


def _input_request_view(record: InputRequestDetailRecord) -> InputRequestView:
    request = record.request
    return InputRequestView.model_validate(
        {
            "id": request.id,
            "task_id": request.task_id,
            "round": request.round,
            "schema": request.schema,
            "assignee_principal_id": request.assignee_principal_id,
            "deadline_at": request.deadline_at,
            "close_reason": request.close_reason,
            "closed_at": request.closed_at,
            "revisions": [
                InputRevisionView(
                    id=item.id,
                    request_id=item.request_id,
                    round=item.round,
                    revision=item.revision,
                    submitted_by=item.submitted_by,
                    values=TypeAdapter(ReviewContextValues | TaskAgentInputValues).validate_python(
                        item.values
                    ),
                    input_digest=item.input_digest,
                    created_at=item.created_at,
                )
                for item in record.revisions
            ],
        }
    )


def _approval_view(record: ApprovalDetailRecord) -> ApprovalView:
    return ApprovalView(
        id=record.id,
        task_id=record.task_id,
        approval_type=record.approval_type,
        rounds=[
            ApprovalRoundView(
                round=item.round,
                target_action=item.target_action,
                subject_digest=item.subject_digest,
                risk_level=cast(Any, item.risk_level),
                approver_principal_id=item.approver_principal_id,
                escalation_principal_id=item.escalation_principal_id,
                deadline_at=item.deadline_at,
                status_view=item.status_view,
                decision=cast(Any, item.decision),
            )
            for item in record.rounds
        ],
    )


def _command_receipt_view(record: CommandReceiptRecord) -> CommandReceiptView:
    return CommandReceiptView(
        tenant_id=record.tenant_id,
        task_id=record.task_id,
        command_id=record.command_id,
        command_type=cast(Any, record.command_type),
        target_input_round=record.target_input_round,
        target_approval_round=record.target_approval_round,
        phase=cast(Any, record.phase),
        result_code=record.result_code,
        result_summary=record.result_summary,
        run_id=record.run_id,
        run_generation=record.run_generation,
        accepted_at=record.accepted_at,
        completed_at=record.completed_at,
        receipt_sequence=record.receipt_sequence,
    )


def _workflow_execution_view(record: WorkflowExecutionRecord) -> WorkflowExecutionView:
    return WorkflowExecutionView(
        task_id=record.task_id,
        namespace=record.namespace,
        workflow_id=record.workflow_id,
        workflow_type=cast(Any, record.workflow_type),
        task_queue=record.task_queue,
        first_run_id=record.first_run_id,
        current_run_id=record.current_run_id,
        current_generation=record.current_generation,
        worker_build_id=record.worker_build_id,
        workflow_build_id=record.workflow_build_id,
        runs=[
            WorkflowExecutionRunView(
                run_generation=item.run_generation,
                run_id=item.run_id,
                parent_run_id=item.parent_run_id,
                worker_build_id=item.worker_build_id,
                started_at=item.started_at,
                closed_at=item.closed_at,
                close_status=item.close_status,
                worker_build_observations=[
                    WorkerBuildObservationView(
                        event_id=observation.event_id,
                        build_id=observation.build_id,
                        observed_at=observation.observed_at,
                    )
                    for observation in item.worker_build_observations
                ],
            )
            for item in record.runs
        ],
    )


def _artifact_view(record: ArtifactRecord) -> ArtifactView:
    return ArtifactView(
        id=record.id,
        tenant_id=record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
        business_key=record.business_key,
        title=record.title,
        status=record.status,
        current_version=record.current_version,
        version=record.version,
    )


def _artifact_version_view(record: ArtifactVersionRecord) -> ArtifactVersionView:
    return ArtifactVersionView(
        artifact_id=record.artifact_id,
        version=record.version,
        checksum=record.checksum,
        size_bytes=record.size_bytes,
        media_type=record.media_type,
        storage_status=cast(Any, record.storage_status),
        scan_status=cast(Any, record.scan_status),
        created_by=record.created_by,
    )


def _evidence_view(record: EvidenceRecord) -> EvidenceView:
    from gridcrew_api.private_evidence import public_evidence_details

    return EvidenceView(
        id=record.id,
        tenant_id=record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
        source_kind=record.source_kind,
        source=record.source,
        request_id=record.request_id,
        service_or_model_version=record.service_or_model_version,
        data_time=record.data_time,
        checksum=record.checksum,
        verification_status=cast(Any, record.verification_status),
        verification_details=public_evidence_details(record),
        schema_version=record.schema_version,
        actor_id=record.actor_id,
        correlation_id=record.correlation_id,
        trace_id=record.trace_id,
        created_at=record.created_at,
    )


def _artifact_upload_view(record: ArtifactUploadRecord) -> ArtifactUploadView:
    return ArtifactUploadView(
        upload_id=record.upload_id,
        operation_id=record.operation_id,
        state=cast(Any, record.state),
        artifact=_artifact_view(record.artifact),
        artifact_version=_artifact_version_view(record.artifact_version),
        evidence=_evidence_view(record.evidence),
    )


def _artifact_evidence_link_view(
    record: ArtifactEvidenceLinkRecord,
) -> ArtifactEvidenceLinkView:
    return ArtifactEvidenceLinkView(
        id=record.id,
        tenant_id=record.tenant_id,
        artifact_id=record.artifact_id,
        artifact_version=record.artifact_version,
        evidence_id=record.evidence_id,
        relation_type=record.relation_type,
        status=cast(Any, record.status),
        created_by=record.created_by,
        revoked_by=record.revoked_by,
        revoked_at=record.revoked_at,
        created_at=record.created_at,
    )


def _audit_event_view(record: AuditEventRecord) -> AuditEventView:
    return AuditEventView(
        id=record.id,
        tenant_id=record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
        actor_id=record.actor_id,
        actor_type=record.actor_type,
        action=record.action,
        object_type=record.object_type,
        object_id=record.object_id,
        before_summary=record.before_summary,
        after_summary=record.after_summary,
        reason=record.reason,
        result=record.result,
        policy_versions=list(record.policy_versions),
        schema_version=record.schema_version,
        correlation_id=record.correlation_id,
        trace_id=record.trace_id,
        occurred_at=record.occurred_at,
    )


def _audit_event_list(
    records: tuple[AuditEventRecord, ...], total: int, next_cursor: str | None
) -> AuditEventList:
    return AuditEventList(
        items=[_audit_event_view(record) for record in records],
        total=total,
        next_cursor=next_cursor,
    )


def _health_response(
    request: Request,
    *,
    status: ServiceStatus,
    dependencies: Sequence[DependencyStatus] = (),
) -> HealthResponse:
    settings: Settings = request.app.state.settings
    return HealthResponse(
        status=status,
        service=settings.service_name,
        version=VERSION,
        dependencies=list(dependencies),
        correlation_id=_request_value(request, "correlation_id"),
        trace_id=_request_value(request, "trace_id"),
        request_id=_request_value(request, "request_id"),
    )


def _aggregate_status(dependencies: Sequence[DependencyStatus]) -> ServiceStatus:
    required_statuses = {
        dependency.status
        for dependency in dependencies
        if dependency.name.value in {"postgresql", "temporal", "s3"}
    }
    if ServiceStatus.UNAVAILABLE in required_statuses:
        return ServiceStatus.UNAVAILABLE
    if any(dependency.status is not ServiceStatus.OK for dependency in dependencies):
        return ServiceStatus.DEGRADED
    return ServiceStatus.OK


def _request_value(request: Request, name: str) -> str:
    return str(getattr(request.state, name, "unknown"))


def _http_result(status_code: int) -> str:
    if status_code < 400:
        return "success"
    if status_code < 500:
        return "client_error"
    return "server_error"


def _artifact_operation(method: str, route_template: str) -> str | None:
    if route_template == "/api/v1/artifacts/{artifact_id}/versions" and method == "POST":
        return "upload"
    if route_template == "/api/v1/artifacts/{artifact_id}/versions/{version}/content":
        return "download"
    if route_template.startswith("/api/v1/artifacts"):
        return "write" if method in {"POST", "PUT", "PATCH"} else "read"
    if route_template.startswith("/api/v1/evidence"):
        return "evidence_write" if method in {"POST", "PUT", "PATCH"} else "evidence_read"
    return None


def _error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    envelope = ErrorEnvelope(
        error=ErrorBody(
            code=code,
            message=message,
            details=details or {},
            correlation_id=_request_value(request, "correlation_id"),
            trace_id=_request_value(request, "trace_id"),
        )
    )
    return JSONResponse(status_code=status_code, content=envelope.model_dump(mode="json"))
