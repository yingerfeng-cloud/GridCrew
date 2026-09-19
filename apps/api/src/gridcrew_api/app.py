"""FastAPI application factory for the GridCrew platform API."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Any, cast
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from gridcrew_config import Settings, load_settings
from gridcrew_contracts import (
    DependencyStatus,
    ErrorBody,
    ErrorEnvelope,
    EventEnvelope,
    HealthResponse,
    ServiceStatus,
    SmokeRequest,
    SmokeWorkflowResult,
    SystemInfo,
)
from gridcrew_observability import bind_context, clear_context, current_trace_id, get_logger
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint

from gridcrew_api.errors import GridCrewError
from gridcrew_api.runtime import ApiRuntime, create_runtime

VERSION = "0.0.0"
logger = get_logger(__name__)

ERROR_RESPONSE: dict[str, Any] = {"model": ErrorEnvelope}


def create_app(
    settings: Settings | None = None,
    *,
    runtime_override: ApiRuntime | None = None,
) -> FastAPI:
    resolved_settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        runtime = runtime_override or await create_runtime(resolved_settings)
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
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-Correlation-ID", "X-Request-ID", "Traceparent"],
    )
    _register_exception_handlers(app)
    _register_middleware(app)
    _register_routes(app)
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
        correlation_id = request.headers.get("x-correlation-id") or str(uuid4())
        request_id = request.headers.get("x-request-id") or str(uuid4())
        runtime: ApiRuntime = request.app.state.runtime
        with runtime.observability.tracer.start_as_current_span(
            f"{request.method} {request.url.path}"
        ):
            trace_id = current_trace_id(str(uuid4()).replace("-", ""))
            request.state.correlation_id = correlation_id
            request.state.request_id = request_id
            request.state.trace_id = trace_id
            bind_context(
                correlation_id=correlation_id,
                request_id=request_id,
                trace_id=trace_id,
            )
            try:
                response = await call_next(request)
                return response
            finally:
                duration_ms = (perf_counter() - started) * 1000
                attributes = {"http.method": request.method, "http.route": request.url.path}
                runtime.observability.request_counter.add(1, attributes)
                runtime.observability.request_duration_ms.record(duration_ms, attributes)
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
        return _error_response(
            request,
            status_code=error.status_code,
            code=error.code,
            message=error.message,
            details=error.details,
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
        "/api/v1/system/info",
        response_model=SystemInfo,
        responses={500: ERROR_RESPONSE},
        tags=["system"],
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
        responses={500: ERROR_RESPONSE},
        tags=["system"],
    )
    async def system_dependencies(request: Request) -> HealthResponse:
        dependencies = await _runtime(request).dependencies()
        return _health_response(
            request,
            status=_aggregate_status(dependencies),
            dependencies=dependencies,
        )

    @app.post(
        "/api/v1/system/smoke/temporal",
        response_model=SmokeWorkflowResult,
        responses={
            404: ERROR_RESPONSE,
            422: ERROR_RESPONSE,
            500: ERROR_RESPONSE,
            502: ERROR_RESPONSE,
            503: ERROR_RESPONSE,
            504: ERROR_RESPONSE,
        },
        tags=["system"],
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
