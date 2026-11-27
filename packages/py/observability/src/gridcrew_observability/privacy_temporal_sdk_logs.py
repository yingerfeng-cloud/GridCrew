"""Finite Go SDK 1.41.1 shutdown templates used by Temporal server 1.31.2.

No identity is learned from a log. The caller supplies exact native deployment
facts, and every unreviewed string/error retains a gap. This is log-content
inspection only, never a Task, source-completeness or privacy capability.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Protocol


class TemporalSDKContext(Protocol):
    @property
    def temporal_namespace(self) -> str | None: ...

    @property
    def temporal_task_queues(self) -> tuple[str, ...]: ...

    @property
    def container_id(self) -> str: ...

    @property
    def native_endpoint_addresses(self) -> tuple[str, ...]: ...

    @property
    def temporal_shutdown_window(self) -> tuple[str, str] | None: ...


PUBLIC_SOURCES = (
    "https://github.com/grpc/grpc-go/blob/v1.85.0-dev/internal/transport/http2_client.go",
    "https://github.com/grpc/grpc-go/blob/v1.85.0-dev/internal/transport/http2_server.go#L1177",
    "https://github.com/temporalio/sdk-go/blob/v1.41.1/internal/internal_worker.go#L1482",
    "https://github.com/temporalio/sdk-go/blob/v1.41.1/internal/internal_worker.go#L2177-L2180",
    "https://github.com/temporalio/sdk-go/blob/v1.41.1/internal/internal_worker_base.go#L43-L47",
    "https://github.com/temporalio/sdk-go/blob/v1.41.1/internal/internal_worker_base.go#L487",
    "https://github.com/temporalio/sdk-go/blob/v1.41.1/internal/internal_worker_base.go#L519-L550",
    "https://github.com/temporalio/sdk-go/blob/v1.41.1/internal/internal_worker_base.go#L671",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/log/sdk_logger.go#L21-L24",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/log/zap_logger.go#L90-L101",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/primitives/namespaces.go#L11",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/primitives/task_queues.go#L11-L17",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/worker/worker.go#L55-L88",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/worker/worker.go#L113",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/worker/pernamespaceworker.go#L479",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/worker/pernamespaceworker.go#L557",
    "https://github.com/temporalio/temporal/blob/v1.31.2/cmd/server/main.go#L243",
)
PUBLIC_SDK_SOURCE_SHA256 = dict(
    (
        (
            "internal/internal_worker.go",
            "bce10dc80d10bb71fed03eccc5ef25a11e257fe1fe4780d9d0681c686abf70f5",
        ),
        (
            "internal/internal_worker_base.go",
            "f96ad3ea31794300b976d964205289bfb7755340a2e7b0581c4e14717635d01e",
        ),
        (
            "internal/internal_logging_tags.go",
            "df69f7b27527fa4665946f5788140e67ce6b1b48906a8f389e2d4c527e435380",
        ),
    )
)
_BUILD_ROOT = "/home/runner/work/temporal/temporal/"
_SDK_BUILD_ROOT = "/home/runner/go/pkg/mod/go.temporal.io/sdk@v1.41.1/"
_SYSTEM_STOP_SITE = _BUILD_ROOT + "service/worker/worker.go:113"
_PER_NAMESPACE_STOP_SITE = _BUILD_ROOT + "service/worker/pernamespaceworker.go:557"
_POLL_SITE = _SDK_BUILD_ROOT + "internal/internal_worker_base.go:487"
_BASE = frozenset({"level", "msg", "ts", "logging-call-at"})
_SYSTEM_NAMESPACE = "temporal-system"
_SYSTEM_QUEUES = frozenset(
    {
        "default-worker-tq",
        "temporal-sys-migration-activity-tq",
        "temporal-sys-delete-namespace-activity-tq",
        "temporal-sys-dlq-activity-tq",
    }
)
_PER_NAMESPACE_QUEUE = "temporal-sys-per-ns-tq"
_SAFE_ERRORS = frozenset(
    {
        "worker stopping",
        "worker is now shutdown",
        # grpc-go's connectionError without the higher-level RPC status wrapper.
        # Only the public server GracefulStop and MaxConnectionAge literals;
        # no arbitrary GOAWAY debug data is approved.
        'closing transport due to: connection error: desc = "error reading from server: EOF", '
        'received prior goaway: code: NO_ERROR, debug data: "graceful_stop"',
        'closing transport due to: connection error: desc = "error reading from server: EOF", '
        'received prior goaway: code: NO_ERROR, debug data: "max_age"',
    }
)
_WORKER_TYPES = frozenset({"WorkflowWorker", "ActivityWorker"})


def _metadata(value: Mapping[str, object], fields: set[str], level: str, site: str) -> set[str]:
    gaps: set[str] = set()
    if set(value) != _BASE | fields:
        gaps.add("temporal_sdk_fields_unreviewed")
    if value.get("level") != level or value.get("logging-call-at") != site:
        gaps.add("temporal_sdk_logger_metadata_unreviewed")
    stamp = value.get("ts")
    if not isinstance(stamp, str) or len(stamp) > 40:
        gaps.add("temporal_sdk_timestamp_unreviewed")
    else:
        try:
            if datetime.fromisoformat(stamp.replace("Z", "+00:00")).tzinfo is None:
                raise ValueError
        except ValueError:
            gaps.add("temporal_sdk_timestamp_unreviewed")
    return gaps


def _native_address(address: str) -> bool:
    host, _, port = address.rpartition(":")
    if host.startswith("[") != host.endswith("]"):
        return False
    if (
        not port.isascii()
        or not port.isdigit()
        or not 1 <= len(port) <= 5
        or not 1 <= int(port) <= 65535
    ):
        return False
    try:
        ipaddress.ip_address(host.removeprefix("[").removesuffix("]"))
        return True
    except ValueError:
        return len(host) <= 253 and all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?", part)
            for part in host.split(".")
        )


def _bound_worker(value: Mapping[str, object], context: TemporalSDKContext) -> bool:
    namespace, queue, worker = (value.get(k) for k in ("Namespace", "TaskQueue", "WorkerID"))
    if not isinstance(namespace, str) or not isinstance(queue, str) or not isinstance(worker, str):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", context.container_id):
        return False
    if queue == _PER_NAMESPACE_QUEUE:
        return (
            namespace
            in {
                _SYSTEM_NAMESPACE,
                context.temporal_namespace,
                *getattr(context, "native_server_namespaces", ()),
            }
            and worker == "temporal-system@" + context.container_id[:12] + "@" + namespace
        )
    # These server workers explicitly override SDK defaults with HostInfo.Identity.
    # The endpoint set must come from independent native configuration/inventory.
    return (
        namespace == _SYSTEM_NAMESPACE
        and queue in _SYSTEM_QUEUES
        and (
            any(
                worker == "temporal-system@" + address
                for address in context.native_endpoint_addresses
                if _native_address(address)
            )
            or (
                worker == "temporal-system@" + context.container_id[:12]
                and any(
                    address.rpartition(":")[0] == context.container_id[:12]
                    for address in context.native_endpoint_addresses
                    if _native_address(address)
                )
            )
        )
    )


def _during_shutdown(window: tuple[str, str] | None, logged_at: str | None, stamp: object) -> bool:
    if window is None or logged_at is None or not isinstance(stamp, str):
        return False
    try:
        start, end = map(datetime.fromisoformat, window)
        sdk_time, stream_time = datetime.fromisoformat(stamp), datetime.fromisoformat(logged_at)
        times = (start, sdk_time, stream_time, end)
        return all(t.tzinfo is not None for t in times) and start <= sdk_time <= stream_time <= end
    except (ValueError, TypeError):
        return False


def inspect_sdk_record(
    value: Mapping[str, object], context: TemporalSDKContext, *, logged_at: str | None = None
) -> tuple[str, set[str]] | None:
    message = value.get("msg")
    if message == "Stopped Worker":
        site = (
            _PER_NAMESPACE_STOP_SITE
            if value.get("TaskQueue") == _PER_NAMESPACE_QUEUE
            else _SYSTEM_STOP_SITE
        )
        gaps = _metadata(value, {"Namespace", "TaskQueue", "WorkerID"}, "info", site)
        if not _bound_worker(value, context):
            gaps.add("temporal_sdk_worker_identity_not_native_bound")
        return "temporal_sdk.worker_stopped", gaps
    if message == "Failed to poll for task.":
        gaps = _metadata(value, {"Error", "WorkerType"}, "warn", _POLL_SITE)
        error, worker_type = value.get("Error"), value.get("WorkerType")
        if not isinstance(error, str) or error not in _SAFE_ERRORS:
            gaps.add("temporal_sdk_error_original_unclassified")
        if not isinstance(worker_type, str) or worker_type not in _WORKER_TYPES:
            gaps.add("temporal_sdk_worker_type_unreviewed")
        return "temporal_sdk.poll_shutdown", gaps
    if message == "Task processing failed with error":
        # The short-lived SDK goroutine can exhaust the server logger's caller stack.
        # An empty site needs both native stdout time and a verified same-container close.
        gaps = _metadata(value, {"Error", "WorkerType"}, "info", "")
        if value.get("Error") != "worker stopping":
            gaps.add("temporal_sdk_error_original_unclassified")
        worker_type = value.get("WorkerType")
        if not isinstance(worker_type, str) or worker_type not in _WORKER_TYPES:
            gaps.add("temporal_sdk_worker_type_unreviewed")
        if not _during_shutdown(context.temporal_shutdown_window, logged_at, value.get("ts")):
            gaps.add("temporal_sdk_shutdown_window_unverified")
        return "temporal_sdk.task_processing_shutdown", gaps
    return None


def inspect_sdk_stderr_line(text: str, context: TemporalSDKContext) -> tuple[str, set[str]] | None:
    """Only the server CLI's body-free stop literal, after outer timestamp validation.

    v1.31.2 cmd/server/main.go:243 returns cli.Exit with this exact constant and
    exit code zero. No process state, successful shutdown or completeness permit
    is inferred from the text; the native source/window proof remains separate.
    """
    if text != "All services are stopped.":
        return None
    gaps = set()
    if not re.fullmatch(r"[0-9a-f]{64}", context.container_id):
        gaps.add("temporal_sdk_container_identity_not_native_bound")
    return "temporal_sdk.server_stopped_stderr", gaps
