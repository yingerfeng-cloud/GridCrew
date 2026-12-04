"""Fail-closed telemetry export views, never business exception/history rewriting."""

from __future__ import annotations

import gc
import json
import logging
import math
import re
import sys
from collections.abc import Mapping, MutableMapping, Sequence
from datetime import UTC, datetime
from traceback import clear_frames
from types import TracebackType
from typing import Any

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import Link, SpanContext, Status
from opentelemetry.util.types import AttributeValue

from gridcrew_observability.http_routes import HTTP_ROUTES

_ERROR_TYPES = frozenset(
    {
        "Exception",
        "RuntimeError",
        "ValueError",
        "TypeError",
        "TimeoutError",
        "ConnectionError",
        "OSError",
        "CancelledError",
        "ApplicationError",
        "ActivityError",
        "ChildWorkflowError",
        "WorkflowFailureError",
        "WorkflowQueryFailedError",
        "WorkflowUpdateFailedError",
        "RPCError",
        "HTTPStatusError",
        "ConnectError",
        "WriteError",
        "ReadError",
        "ProxyError",
        "RemoteProtocolError",
        "ReadTimeout",
        "ClientError",
        "InvalidMutation",
        "PermissionDenied",
        "ArtifactStorageUnavailable",
        "OperationalError",
        "IntegrityError",
        "BrokenExecutor",
        "BrokenProcessPool",
        "BrokenThreadPool",
    }
)
_UUID = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")
_UUID_FIELDS = frozenset(
    {
        "tenant_id",
        "task_id",
        "command_id",
        "dispatch_id",
        "operation_id",
        "approval_id",
        "schedule_id",
        "original_operation_id",
        "compensation_operation_id",
        "source_artifact_id",
        "output_artifact_id",
        "evidence_id",
        "artifact_id",
        "event_id",
        "correlation_id",
        "request_id",
        "run_id",
        "execution_id",
        "call_id",
        "receipt_id",
        "result_id",
        "journal_collection_id",
        "release_id",
        "publication_id",
    }
)
_NATIVE_ID = re.compile(r"[a-zA-Z0-9_.:\-]{1,256}")
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
# These are deployment roles, not user-supplied names. A syntactically valid
# resource value can still contain a credential or business text.
SERVICE_NAMES = frozenset(
    {
        "gridcrew-api",
        "gridcrew-worker-agent",
        "gridcrew-worker-tool",
        "gridcrew-worker-artifact",
        "gridcrew-event-publisher",
        "gridcrew-dispatcher",
        "gridcrew-m3-api-preparation",
        "gridcrew-m3-calibration",
        "gridcrew-s6-fault-probe",
        "gridcrew-s6-fault-observer",
        "gridcrew-s6-owned-trace-resume",
    }
)
_ENUMS = {
    "component": frozenset({"transport", "native", "projection", "schedule"}),
    "alert_code": frozenset(
        {
            "observation_unavailable",
            "dispatch_pending_age",
            "dispatch_unknown",
            "dispatch_quarantined",
            "workflow_failure",
            "activity_retrying",
            "compensation_pending",
            "projection_lag",
            "schedule_delay",
            "schedule_overlap_skip",
            "schedule_missed_catchup",
        }
    ),
    "gridcrew.dispatch.outcome": frozenset(
        {"acknowledged", "failed_or_unknown", "accepted", "processing", "completed", "rejected"}
    ),
    "gridcrew.activity.outcome": frozenset({"completed", "failed", "cancelled"}),
    "gridcrew.model.provider": frozenset({"bailian", "ark", "openai"}),
    "gridcrew.model.connection.phase": frozenset(
        {"loopback_tcp", "proxy_tunnel", "provider_tls", "provider_http"}
    ),
    "gridcrew.model.connection.request_progress": frozenset(
        {"headers_started", "headers_written", "body_started", "body_written"}
    ),
    "gridcrew.model.timeout.kind": frozenset(
        {"connect", "pool", "read", "write", "overall", "other"}
    ),
    "gridcrew.model.timeout.phase": frozenset({"initializing", "request", "headers", "body"}),
    "gridcrew.model.budget.account_kind": frozenset({"total", "daily", "round", "task"}),
    "gridcrew.model.budget.settlement_kind": frozenset({"primary", "additional"}),
    "gridcrew.model.outcome": frozenset(
        {
            "received",
            "rate_limited",
            "http_error",
            "invalid_response",
            "unknown",
            "cancelled",
            "interrupted",
        }
    ),
    "gridcrew.trace.context": frozenset({"persisted", "legacy_or_invalid"}),
    "result": frozenset({"success", "failure", "client_error", "server_error"}),
}
_MODEL_TIMEOUT_SECONDS = {
    "gridcrew.model.timeout.window_seconds": 60,
    "gridcrew.model.timeout.connect_cap_seconds": 60,
    "gridcrew.model.timeout.elapsed_seconds": 1e12,
}
_COUNTS = frozenset(
    {
        "attempt",
        "duration_ms",
        "claimed",
        "delivered",
        "retried",
        "quarantined",
        "acknowledged",
        "outcome_unknown",
        "rejected",
        "closed",
        "previous_attempt_count",
        "http.response.status_code",
        "gridcrew.activity.attempt",
        "gridcrew.sql.count",
        "gridcrew.sql.duration_ms",
        "gridcrew.sql.max_duration_ms",
        "gridcrew.sql.failures",
        "gridcrew.model.attempt",
        "gridcrew.events.claimed",
        "gridcrew.events.delivered",
        "gridcrew.events.retried",
        "gridcrew.events.quarantined",
        *(
            f"{kind}_{field}"
            for kind in ("command", "schedule", "schedule_state")
            for field in ("claimed", "acknowledged", "outcome_unknown", "rejected", "quarantined")
        ),
    }
)
_EVENTS = frozenset(
    {
        "http_request_completed",
        "unhandled_api_error",
        "object_store_bucket_initialization_failed",
        "smoke_tool_retry_demonstration",
        "smoke_tool_probe_completed",
        "smoke_artifact_round_trip_completed",
        "activity_metric_observation_unavailable",
        "model_metric_observation_unavailable",
        "model_budget_observation_unavailable",
        "temporal_dispatcher_started",
        "temporal_dispatcher_stopped",
        "temporal_dispatch_batch_completed",
        "temporal_dispatch_batch_failed",
        "event_publisher_started",
        "event_publisher_stopped",
        "event_delivery_batch_completed",
        "event_delivery_batch_failed",
        "event_replay_accepted",
        "unhandled_process_error",
        "m2_observation_alert",
        "m2_observation_unavailable",
    }
)
_STANDARD_EVENTS = {
    "Exception in ASGI application\n": "uvicorn_application_failed",
    "Application startup failed. Exiting.": "uvicorn_startup_failed",
    "Application shutdown failed. Exiting.": "uvicorn_shutdown_failed",
    "Completing activity as failed": "temporal_activity_failed",
    "Worker failed, shutting down": "Worker failed, shutting down",
    "Worker cancelled, shutting down": "temporal_worker_cancelled",
    "unhandled_process_error": "unhandled_process_error",
    "Failed completing activity task": "temporal_activity_completion_failed",
    "artifact staging cleanup deferred": "artifact_staging_cleanup_deferred",
    "artifact reconciliation staging cleanup deferred": "artifact_reconciliation_cleanup_deferred",
}
ACTIVITY_OPERATIONS = frozenset(
    {
        "agent.cognition",
        "evaluation.observe",
        "evaluation.close",
        "evaluation.save",
        "employee.publish",
        "task.agent_plan",
        "task.capability",
        "task.agent_deliver",
        "task.agent_record",
        "task.agent_compensate",
        "task.agent_compensation_pending",
        "task.agent_input_open",
        "task.agent_input_resume",
        "task.agent_checkpoint",
        "task.agent_restore",
        "task.agent_approval_prepare",
        "task.agent_review",
        "task.agent_approval_escalate",
        "task.agent_publication_preview",
        "smoke.database",
        "smoke.object_store",
        "task.prepare",
        "artifact.inspect",
        "artifact.stage",
        "artifact.commit",
        "approval.begin",
        "approval.decide",
        "approval.timeout",
        "input.open",
        "input.accept",
        "input.timeout",
        "task.record",
        "task.compensate",
        "task.compensation_pending",
        "task.cancel",
        "task.recovery_accept",
        "task.recovery_complete",
        "task.register_run",
        "schedule.start",
        "schedule.check",
    }
)
_SDK_TYPES = frozenset(
    {
        "GridCrewPlatformSmokeWorkflow",
        "DigitalEmployeeTaskWorkflow",
        "HumanApprovalWorkflow",
        "ScheduledEmployeeWorkflow",
        "GridCrewEvaluationWorkflow",
        "GridCrewEmployeePublicationWorkflow",
        "gridcrew.agent.cognitive.model_step.v1",
        "gridcrew.evaluation.observe.v1",
        "gridcrew.evaluation.close_sources.v1",
        "gridcrew.evaluation.save_result.v1",
        "gridcrew.employee_publication.verify_and_commit.v1",
        *(
            f"gridcrew.task.agent.{name}.v1"
            for name in (
                "load_plan",
                "execute_step",
                "deliver",
                "record_result",
                "compensate",
                "compensation_pending",
                "open_input",
                "resume_input",
                "checkpoint",
                "restore",
                "prepare_approval",
                "review_input",
                "escalate_approval",
                "publication_preview",
            )
        ),
        "gridcrew.platform.smoke.probe_postgresql",
        "gridcrew.platform.smoke.round_trip_object",
        "view",
        "status",
        "query",
        "apply_command",
        "state",
        "notice",
        "decide",
        "provide_input",
        "request_cancel",
        "resume_compensation",
        *(
            f"gridcrew.execution.{name}.v1"
            for name in (
                "task.prepare",
                "artifact.inspect",
                "artifact.stage",
                "artifact.commit_approved",
                "approval.begin",
                "approval.decide",
                "approval.timeout",
                "input.open",
                "input.accept",
                "input.timeout",
                "task.record_result",
                "task.compensate_result",
                "task.compensation_pending",
                "task.request_cancel",
                "task.accept_recovery",
                "task.complete_recovery",
                "task.register_continued_run",
                "schedule.start_occurrence",
                "schedule.check_task",
            )
        ),
    }
)
_SDK_OPERATIONS = frozenset(
    {
        "StartWorkflow",
        "RunWorkflow",
        "CompleteWorkflow",
        "StartActivity",
        "RunActivity",
        "StartChildWorkflow",
        "SignalWorkflow",
        "QueryWorkflow",
        "UpdateWorkflow",
        "HandleSignal",
        "HandleQuery",
        "HandleUpdate",
        "HandleUpdateValidator",
        "StartUpdateWithStartWorkflow",
        "StartWorkflowUpdate",
        "SignalWithStartWorkflow",
        "ValidateUpdate",
    }
)


def safe_span_name(name: str) -> str:
    if name in {
        "gridcrew.temporal.dispatch.start",
        "gridcrew.temporal.dispatch.update",
        "gridcrew outbox delivery batch",
        "gridcrew.model.exchange",
        "gridcrew.model.budget.refused",
        "gridcrew.model.budget.settled",
    }:
        return name
    if name.removeprefix("gridcrew.activity.") in ACTIVITY_OPERATIONS and name.startswith(
        "gridcrew.activity."
    ):
        return name
    prefix, separator, suffix = name.partition(":")
    if separator and prefix in _SDK_OPERATIONS:
        return name if suffix in _SDK_TYPES else "temporal.observation"
    method, separator, route = name.partition(" ")
    if separator and method in _METHODS and (route == "HTTP request" or route in HTTP_ROUTES):
        return name
    return "observation"


def safe_span_context(context: SpanContext | None) -> SpanContext | None:
    if context is None:
        return None
    return SpanContext(context.trace_id, context.span_id, context.is_remote, context.trace_flags)


def error_type(value: object) -> str:
    name = value if isinstance(value, str) else type(value).__name__
    if isinstance(value, str) and name.startswith("temporalio."):
        name = name.rsplit(".", 1)[-1]
    return name if name in _ERROR_TYPES else "unclassified_error"


def safe_attributes(values: Mapping[str, AttributeValue] | None) -> dict[str, AttributeValue]:
    """Only typed execution references and bounded instrument metadata leave the process."""
    result: dict[str, AttributeValue] = {}
    for name, value in (values or {}).items():
        field = name.removeprefix("gridcrew.")
        if field in _UUID_FIELDS and isinstance(value, str) and _UUID.fullmatch(value):
            result[name] = value
        elif name == "trace_id" and isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value):
            result[name] = value
        elif name == "temporalRunID" and isinstance(value, str) and _UUID.fullmatch(value):
            result[name] = value
        elif name in {
            "temporalNamespace",
            "temporalWorkflowID",
            "temporalActivityID",
            "temporalUpdateID",
        }:
            if isinstance(value, str) and _NATIVE_ID.fullmatch(value):
                result[name] = value
        elif (
            name in {"http.method", "http.request.method"}
            and isinstance(value, str)
            and value in _METHODS
        ):
            result[name] = value
        elif name == "http.route" and isinstance(value, str) and value in HTTP_ROUTES:
            result[name] = value
        elif name in _ENUMS and isinstance(value, str) and value in _ENUMS[name]:
            result[name] = value
        elif name == "active" and type(value) is bool:
            result[name] = value
        elif name == "operation" and isinstance(value, str) and value in ACTIVITY_OPERATIONS:
            result[name] = value
        elif name in _MODEL_TIMEOUT_SECONDS and type(value) in {int, float}:
            if (
                isinstance(value, (int, float))
                and math.isfinite(value)
                and 0 <= value <= _MODEL_TIMEOUT_SECONDS[name]
                and (value > 0 or name.endswith("elapsed_seconds"))
            ):
                result[name] = value
        elif name in _COUNTS and type(value) in {int, float}:
            if isinstance(value, (int, float)) and 0 <= value <= 1e12 and math.isfinite(value):
                result[name] = value
    return result


def safe_resource(resource: Resource) -> Resource:
    """Project existing metadata without rerunning environment/resource detectors."""
    values = resource.attributes
    service = values.get("service.name")
    attributes: dict[str, AttributeValue] = {
        "service.name": (
            service
            if isinstance(service, str) and service in SERVICE_NAMES
            else "gridcrew-unclassified-service"
        )
    }
    environment = values.get("deployment.environment.name")
    if isinstance(environment, str) and environment in {"development", "test", "production"}:
        attributes["deployment.environment.name"] = environment
    instance = values.get("service.instance.id")
    if isinstance(instance, str) and re.fullmatch(
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", instance
    ):
        attributes["service.instance.id"] = instance
    # Resource.create would merge OTEL_RESOURCE_ATTRIBUTES/detectors again.
    # schema_url is another arbitrary string carrier at the OTLP envelope.
    return Resource(attributes)


def safe_instrumentation_scope(
    scope: InstrumentationScope | None,
) -> InstrumentationScope | None:
    """Keep a registered instrumentation identity, never free-form version/schema/attrs."""
    if scope is None:
        return None
    name = scope.name if scope.name in {"gridcrew", "gridcrew-noop"} else "observation"
    return InstrumentationScope(name)


class _ExportEvent(Event):
    def __init__(self, recorded: Event, attributes: Mapping[str, AttributeValue]) -> None:
        super().__init__("exception", attributes, timestamp=recorded.timestamp)
        self._recorded = recorded

    @property
    def dropped_attributes(self) -> int:
        return self._recorded.dropped_attributes


class _ExportLink(Link):
    def __init__(self, recorded: Link) -> None:
        context = recorded.context
        super().__init__(
            SpanContext(context.trace_id, context.span_id, context.is_remote, context.trace_flags),
            safe_attributes(recorded.attributes),
        )
        self._recorded = recorded

    @property
    def dropped_attributes(self) -> int:
        return self._recorded.dropped_attributes


class _ExportView(ReadableSpan):
    """Immutable view of the SAME recorded span, not a new span or execution fact."""

    def __init__(self, recorded: ReadableSpan) -> None:
        events = []
        for event in recorded.events:
            if event.name == "exception":
                attributes: dict[str, AttributeValue] = {
                    "exception.type": error_type((event.attributes or {}).get("exception.type")),
                }
                escaped = (event.attributes or {}).get("exception.escaped")
                if isinstance(escaped, bool):
                    attributes["exception.escaped"] = escaped
                elif isinstance(escaped, str) and escaped in {"True", "False"}:
                    attributes["exception.escaped"] = escaped == "True"
                events.append(_ExportEvent(event, attributes))
            # Unknown event names/contents have no approved body-free contract.
        super().__init__(
            name=safe_span_name(recorded.name),
            context=safe_span_context(recorded.get_span_context()),
            parent=safe_span_context(recorded.parent),
            resource=safe_resource(recorded.resource),
            attributes=safe_attributes(recorded.attributes),
            events=events,
            links=[_ExportLink(link) for link in recorded.links],
            kind=recorded.kind,
            status=Status(recorded.status.status_code),
            start_time=recorded.start_time,
            end_time=recorded.end_time,
            instrumentation_scope=safe_instrumentation_scope(recorded.instrumentation_scope),
        )
        self._recorded = recorded

    @property
    def dropped_attributes(self) -> int:
        return self._recorded.dropped_attributes

    @property
    def dropped_events(self) -> int:
        return self._recorded.dropped_events

    @property
    def dropped_links(self) -> int:
        return self._recorded.dropped_links


class PrivacySpanExporter(SpanExporter):
    """Sanitize at the one export boundary, including SDK-created fault spans."""

    def __init__(self, exporter: SpanExporter) -> None:
        self._exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._exporter.export(tuple(_ExportView(span) for span in spans))

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._exporter.force_flush(timeout_millis)


def safe_log_event(event_dict: Mapping[str, object]) -> dict[str, object]:
    event = event_dict.get("event")
    result: dict[str, object] = {
        "event": event if isinstance(event, str) and event in _EVENTS else "application_log"
    }
    attributes = {
        name: value
        for name, value in event_dict.items()
        if isinstance(value, (str, bool, int, float))
    }
    result.update(safe_attributes(attributes))
    for field in ("level", "timestamp"):
        value = event_dict.get(field)
        if (
            field == "level"
            and isinstance(value, str)
            and value
            in {
                "debug",
                "info",
                "warning",
                "error",
                "critical",
                "exception",
            }
        ):
            result[field] = value
        elif (
            field == "timestamp"
            and isinstance(value, str)
            and re.fullmatch(r"[0-9T:+.Z\-]{20,40}", value)
        ):
            result[field] = value
    info = event_dict.get("exc_info")
    error = (
        sys.exc_info()[1]
        if info is True
        else info[1]
        if isinstance(info, tuple) and len(info) == 3
        else info
    )
    if error or event_dict.get("error_type"):
        result["error_type"] = error_type(error if error else event_dict["error_type"])
        result["exception_observed"] = bool(error)
    return result


def redact_log_event(
    logger: object, method_name: str, event_dict: MutableMapping[str, Any]
) -> dict[str, object]:
    return safe_log_event(event_dict)


class PrivacyLogFormatter(logging.Formatter):
    """Never format raw dependency messages/args, exceptions or arbitrary extra fields."""

    def format(self, record: logging.LogRecord) -> str:
        message = record.msg if isinstance(record.msg, str) else ""
        event = _STANDARD_EVENTS.get(message, "dependency_log")
        if getattr(record, "__temporal_error_identifier", None) == "ActivityFailure":
            event = "temporal_activity_failed"
        if message.startswith("Beginning worker shutdown, will wait "):
            event = "Beginning worker shutdown"
        elif message.startswith("Failed activation on workflow "):
            event = "temporal_workflow_activation_failed"
        source = record.name.split(".", 1)[0]
        result: dict[str, object] = {
            "event": event,
            "source": source
            if source
            in {
                "temporalio",
                "httpx",
                "httpx2",
                "httpcore",
                "sqlalchemy",
                "asyncio",
                "opentelemetry",
                "uvicorn",
                "gridcrew_application",
            }
            else "dependency",
            "level": record.levelname.lower()
            if record.levelname in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
            else "unknown",
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
        }
        if record.exc_info:
            result["error_type"] = error_type(record.exc_info[1])
            result["exception_observed"] = True
        elif hasattr(record, "error_type"):
            result["error_type"] = error_type(record.error_type)
        for field in ("temporal_activity", "temporal_workflow"):
            detail = getattr(record, field, None)
            if isinstance(detail, dict):
                renamed = {
                    "temporalWorkflowID": detail.get("workflow_id"),
                    "temporalRunID": detail.get("run_id"),
                    "temporalActivityID": detail.get("activity_id"),
                    "temporalNamespace": detail.get("namespace"),
                }
                result.update(
                    safe_attributes(
                        {key: value for key, value in renamed.items() if isinstance(value, str)}
                    )
                )
        return json.dumps(result, separators=(",", ":"))


def safe_process_exception(
    error_class: type[BaseException], error: BaseException, traceback: TracebackType | None
) -> None:
    logging.getLogger("gridcrew.runtime").error(
        "unhandled_process_error", exc_info=(error_class, error, traceback)
    )
    # Only the uncaught, already-fatal process boundary uses this hook. Python
    # retains the last traceback until teardown, which can retain uninitialized
    # native Workers/Core log-forwarding threads in finished frames. Release
    # those locals while Python is operational, without suppressing/forcing exit.
    # Identity/messages/causes/native History are unchanged; handled/propagated
    # business exceptions never pass through this process-only cleanup.
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        clear_frames(current.__traceback__)
        current = current.__cause__ or current.__context__
    gc.collect()
