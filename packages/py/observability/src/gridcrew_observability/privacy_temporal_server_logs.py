"""Finite Temporal 1.31.2 metadata templates from its pinned public Go sources.

No log-derived names, build roots, endpoint allowlists, errors or stack strings.
The protected reader supplies endpoint and queue facts from native originals.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Protocol


class TemporalServerContext(Protocol):
    @property
    def temporal_namespace(self) -> str | None: ...

    @property
    def temporal_task_queues(self) -> tuple[str, ...]: ...

    @property
    def native_endpoint_addresses(self) -> tuple[str, ...]: ...


PUBLIC_SOURCES = (
    "https://github.com/temporalio/sdk-python/tree/1.30.0/temporalio/bridge",
    "https://github.com/temporalio/sdk-rust/blob/9f83b7e307dc032b31ff3bd3811ef3438106f77a/crates/sdk-core/src/lib.rs",
    "https://github.com/temporalio/sdk-go/blob/v1.41.1/internal/internal_utils.go#L151",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/primitives/task_queues.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/worker/scanner/workflow.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/worker/scanner/taskqueue/scavenger.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/worker/scanner/taskqueue/handler.go#L102",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/worker/parentclosepolicy/workflow.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/matching/loadcause_string_gen.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/log/tag/values.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/log/tag/tags.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/log/zap_logger.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/metrics/grpc.go#L118",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/fx.go#L159-L160",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/rpc/interceptor/service_error_interceptor.go#L19",
    "https://github.com/temporalio/temporal/blob/v1.31.2/api/matchingservice/v1/service_grpc.pb.go#L976",
    "https://github.com/grpc/grpc-go/blob/v1.79.3/server.go",
    "https://github.com/grpc/grpc-go/blob/v1.79.3/internal/transport/http2_server.go#L63",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/matching/unloadcause_string_gen.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/history/queues/reader.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/history/queues/rescheduler.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/tqid/task_queue_id.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/membership/interfaces.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/matching/user_data_manager.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/backoff/retry.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/goro/group.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/persistence/sql/task_queues.go#L81",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/persistence/sql/common.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/persistence/persistence_metric_clients.go#L1461",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/persistence/persistence_retryable_clients.go#L690-L694",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/matching/db.go#L296-L303",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/matching/pri_backlog_manager.go#L231",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/matching/physical_task_queue_manager.go#L366-L438",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/util/error_type.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/rpc/dial_tracer.go",
    "https://github.com/temporalio/temporal/blob/v1.31.2/service/matching/matching_engine.go#L2724-L2734",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/membership/ringpop/hostinfo.go#L49-L60",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/membership/ringpop/monitor.go#L159-L175",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/membership/ringpop/monitor.go#L408-L445",
    "https://github.com/temporalio/temporal/blob/v1.31.2/common/membership/ringpop/service_resolver.go#L28-L46",
    "https://github.com/golang/go/blob/go1.26.4/src/net/net.go",
)
_BUILD_ROOT = "/home/runner/work/temporal/temporal/"
_SCAVENGER_SITES = {
    "Starting task queue scavenger": "service/worker/scanner/workflow.go:147",
    "Taskqueue scavenger starting": "service/worker/scanner/taskqueue/scavenger.go:106",
    "Taskqueue scavenger started": "service/worker/scanner/taskqueue/scavenger.go:111",
    "Taskqueue scavenger stopping": "service/worker/scanner/taskqueue/scavenger.go:120",
    "Taskqueue scavenger stopped": "service/worker/scanner/taskqueue/scavenger.go:125",
}
_GRPC_BUILD_ROOT = "/home/runner/go/pkg/mod/google.golang.org/grpc@v1.79.3/"
_GRPC = "google.golang.org/grpc."
_SERVER = "go.temporal.io/server/"
_INTERCEPTORS = _SERVER + "service.GrpcServerOptionsProvider.getUnaryInterceptors."
_METRICS_TRAILER_STACK = "\n".join(
    line
    for function, site in (
        (_SERVER + "common/log.(*zapLogger).Error", "common/log/zap_logger.go:158"),
        (
            _INTERCEPTORS + "NewServerMetricsTrailerPropagatorInterceptor.func5",
            "common/metrics/grpc.go:118",
        ),
        (_GRPC + "getChainUnaryHandler.func1.getChainUnaryHandler.1", "server.go:1242"),
        (
            _INTERCEPTORS + "NewServerMetricsContextInjectorInterceptor.func4",
            "common/metrics/grpc.go:41",
        ),
        (_GRPC + "getChainUnaryHandler.func1", "server.go:1242"),
        (
            _SERVER + "common/rpc/interceptor.ServiceErrorInterceptor",
            "common/rpc/interceptor/service_error_interceptor.go:19",
        ),
        (
            _GRPC + "NewServer.chainUnaryServerInterceptors.chainUnaryInterceptors.func1",
            "server.go:1233",
        ),
        (
            _SERVER + "api/matchingservice/v1._MatchingService_PollActivityTaskQueue_Handler",
            "api/matchingservice/v1/service_grpc.pb.go:976",
        ),
        (_GRPC + "(*Server).processUnaryRPC", "server.go:1429"),
        (_GRPC + "(*Server).handleStream", "server.go:1855"),
        (_GRPC + "(*Server).serveStreams.func2.1", "server.go:1064"),
    )
    for line in (
        function,
        "\t" + (_GRPC_BUILD_ROOT if function.startswith(_GRPC) else _BUILD_ROOT) + site,
    )
)
_BASE = frozenset({"level", "msg", "ts", "logging-call-at"})
_PHYSICAL_QUEUE_FIELDS = frozenset(
    {
        "component",
        "backlog",
        "wf-namespace",
        "wf-task-queue-name",
        "wf-task-queue-type",
        "worker-version",
    }
)
_SERVICES = frozenset({"history", "frontend", "matching", "worker"})
_COMPONENTS = frozenset(
    {
        "fx",
        "taskqueue",
        "history-engine",
        "history-cache",
        "events-cache",
        "transfer-queue-processor",
        "outbound-queue-processor",
        "visibility-queue-processor",
        "archival-queue-processor",
        "timer-queue-processor",
        "memory-scheduled-queue-processor",
        "replicator-queue-processor",
        "shard-controller",
        "shard-context",
        "shard-engine",
        "worker",
        "worker-manager",
        "perns-worker-manager",
        "service-resolver",
        "task-scheduler",
        "matching-engine",
    }
)
# Defers are reported by runtime.Caller at the function return/closing line.
# Those exact public sites are included with their actual defer statement sites.
_LIFECYCLE_SITES = (
    "service/history/history_engine.go:370",
    "service/history/history_engine.go:379",
    "service/history/queues/memory_scheduled_queue.go:91",
    "service/history/queues/memory_scheduled_queue.go:99",
    "service/history/queues/queue_immediate.go:105",
    "service/history/queues/queue_immediate.go:115",
    "service/history/queues/queue_scheduled.go:146",
    "service/history/queues/queue_scheduled.go:157",
    "service/history/shard/context_impl.go:1510",
    "service/history/shard/context_impl.go:1512",
    "service/history/shard/context_impl.go:1656",
    "service/history/shard/controller_impl.go:134",
    "service/history/shard/controller_impl.go:537",
    "service/history/shard/ownership.go:92",
    "service/worker/pernamespaceworker.go:172",
    "service/worker/pernamespaceworker.go:191",
    "service/worker/worker.go:115",
)
_METADATA = frozenset({"service", "component", "address", "shard-id", "lifecycle"})
_NO_HOSTS = "Not enough hosts to serve the request"
_SYSTEM_QUEUES = frozenset(
    {
        "default-worker-tq",
        "temporal-sys-migration-activity-tq",
        "temporal-sys-add-search-attributes-activity-tq",
        "temporal-sys-delete-namespace-activity-tq",
        "temporal-sys-dlq-activity-tq",
        "temporal-sys-processor-parent-close-policy",
        "temporal-sys-history-scanner-taskqueue-0",
        "temporal-sys-tq-scanner-taskqueue-0",
        "temporal-sys-executions-scanner-taskqueue-0",
    }
)
_LOAD_CAUSES = frozenset(
    {
        "Unspecified",
        "Task",
        "Query",
        "Describe",
        "UserData",
        "NexusTask",
        "Poll",
        "OtherRead",
        "OtherWrite",
        "Force",
    }
)
_MATCHING_PACKAGE = "go.temporal.io/server/service/matching."
_STACK_FRAMES = {
    "go.temporal.io/server/common/log.(*zapLogger).Error": "common/log/zap_logger.go:158",
    _MATCHING_PACKAGE + "(*matchingEngineImpl).notifyNexusEndpointsOwnershipChange": (
        "service/matching/matching_engine.go:2734"
    ),
    _MATCHING_PACKAGE
    + "(*matchingEngineImpl).watchMembership": "service/matching/matching_engine.go:383",
    _MATCHING_PACKAGE
    + "(*userDataManagerImpl).fetchUserData.func1": "service/matching/user_data_manager.go:324",
    "go.temporal.io/server/common/backoff.ThrottleRetryContext": "common/backoff/retry.go:68",
    _MATCHING_PACKAGE
    + "(*userDataManagerImpl).fetchUserData": "service/matching/user_data_manager.go:360",
    "go.temporal.io/server/common/goro.(*Group).Go.func1": "common/goro/group.go:34",
}


def _queue_cancel_stack(
    operation: str,
    metrics: tuple[int, int],
    retry: tuple[int, int],
    db_method: str,
    db_call: int,
    sync_call: int,
) -> tuple[str, ...]:
    """Pinned Temporal call sites for the two persistence paths used by SyncState."""
    metrics_file = "common/persistence/persistence_metric_clients.go"
    retry_file = "common/persistence/persistence_retryable_clients.go"
    db_file = "service/matching/db.go"
    client = "common/persistence.(*taskPersistenceClient)." + operation
    retry_client = "common/persistence.(*taskRetryablePersistenceClient)." + operation
    frames = (
        ("common/log.(*zapLogger).Error", "common/log/zap_logger.go", 158),
        ("common/persistence.updateErrorMetric", metrics_file, 1461),
        ("common/persistence.(*metricEmitter).recordRequestMetrics", metrics_file, 1423),
        (client + ".func1", metrics_file, metrics[0]),
        (client, metrics_file, metrics[1]),
        (retry_client + ".func1", retry_file, retry[0]),
        ("common/backoff.ThrottleRetryContext", "common/backoff/retry.go", 68),
        (retry_client, retry_file, retry[1]),
        ("service/matching.(*taskQueueDB)." + db_method, db_file, db_call),
        ("service/matching.(*taskQueueDB).SyncState", db_file, sync_call),
        (
            "service/matching.(*priBacklogManagerImpl).periodicSync",
            "service/matching/pri_backlog_manager.go",
            231,
        ),
    )
    return tuple(
        line
        for function, source, number in frames
        for line in (_SERVER + function, f"\t{_BUILD_ROOT}{source}:{number}")
    )


_QUEUE_CANCEL_STACKS = {
    "GetTaskQueue": _queue_cancel_stack(
        "GetTaskQueue", (675, 678), (690, 694), "verifyOwnershipLocked", 303, 296
    ),
    "UpdateTaskQueue": _queue_cancel_stack(
        "UpdateTaskQueue", (661, 664), (675, 679), "updateTaskQueueLocked", 241, 299
    ),
}


def _public_stack(value: object) -> bool:
    if not isinstance(value, str) or not value or len(value) > 16384:
        return False
    lines = value.splitlines()
    if not 2 <= len(lines) <= 64 or len(lines) % 2:
        return False
    return all(
        function in _STACK_FRAMES and location == "\t" + _BUILD_ROOT + _STACK_FRAMES[function]
        for function, location in zip(lines[::2], lines[1::2], strict=True)
    )


def _native_queue(
    value: object, context: TemporalServerContext, namespace: object = None, *, sticky: bool = True
) -> bool:
    namespace = context.temporal_namespace if namespace is None else namespace
    if (
        not context.temporal_namespace
        or not isinstance(value, str)
        or not isinstance(namespace, str)
        or namespace
        not in {
            "temporal-system",
            context.temporal_namespace,
            *getattr(context, "native_server_namespaces", ()),
        }
    ):
        return False
    queues = (
        _SYSTEM_QUEUES
        if namespace == "temporal-system"
        else frozenset(context.temporal_task_queues)
        if namespace == context.temporal_namespace
        else frozenset()
    ) | {"temporal-sys-per-ns-tq"}
    if value in queues:
        return True
    # The locked Python bridge's Core generates <actual-client>-<UUIDv4.simple()>.
    # The complete client identity must come from this window's native process
    # roster and SDK connect observation; a matching log prefix supplies nothing.
    if (
        sticky
        and namespace == context.temporal_namespace
        and any(
            re.fullmatch(
                re.escape(identity) + r"-[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}", value
            )
            for identity in getattr(context, "native_temporal_client_identities", ())
        )
    ):
        return True
    # sdk-go1.41.1 internal_utils.go:151 binds a generated sticky UUID to the
    # native container hostname. It is not an arbitrary business queue name.
    container = getattr(context, "container_id", "")
    if (
        sticky
        and isinstance(container, str)
        and re.fullmatch(r"[0-9a-f]{64}", container)
        and re.fullmatch(
            re.escape(container[:12]) + r":[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}",
            value,
        )
        and any(
            address.rpartition(":")[0] == container[:12]
            for address in context.native_endpoint_addresses
        )
    ):
        return True
    # RpcName encodes a non-root normal partition, not a new queue grant.
    if not value.startswith("/_sys/"):
        return False
    base, separator, partition = value[len("/_sys/") :].rpartition("/")
    return bool(
        separator
        and base in queues
        and partition.isascii()
        and partition.isdigit()
        and 1 <= len(partition) <= 10
        and not partition.startswith("0")
        and 1 <= int(partition) <= 2147483647
    )


def _time(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
    except ValueError:
        return False


def _site(value: object, sites: tuple[str, ...]) -> bool:
    return isinstance(value, str) and value in {_BUILD_ROOT + site for site in sites}


def _integer(value: object) -> bool:
    return type(value) is int and 0 <= value <= 2147483647


def _native_member_summary(value: object, context: TemporalServerContext) -> bool:
    """Public hostInfo.summary with only monitor-generated labels on a bound address.

    The role/port labels are omitted by the public formatter. No label is learned
    from a source log, and labels cannot grant another endpoint or content field.
    Go map iteration makes label order unspecified.
    """
    if not isinstance(value, str) or len(value) > 1024:
        return False
    for endpoint in context.native_endpoint_addresses:
        if value == endpoint:
            return True
        if not value.startswith(endpoint + "["):
            continue
        suffix = value[len(endpoint) :]
        labels = re.findall(r"\[(draining|startAt|stopAt)=([^\[\]]{1,24})\]", suffix)
        if (
            not 1 <= len(labels) <= 3
            or len({name for name, _ in labels}) != len(labels)
            or "".join(f"[{name}={item}]" for name, item in labels) != suffix
        ):
            continue
        if all(
            item in {"true", "false"}
            if name == "draining"
            else (
                item.isascii()
                and item.isdigit()
                and (item == "0" or not item.startswith("0"))
                and len(item) <= 19
                and int(item) <= 9223372036854775807
            )
            for name, item in labels
        ):
            return True
    return False


def _metadata(
    value: Mapping[str, object],
    context: TemporalServerContext,
    *,
    fields: frozenset[str],
    sites: tuple[str, ...],
    required: frozenset[str] = frozenset(),
    level: str = "info",
    service_names: frozenset[str] = _SERVICES,
    lifecycles: frozenset[str] = frozenset({"Stopping", "Stopped"}),
) -> set[str]:
    gaps: set[str] = set()
    if not _BASE | required <= set(value) or not set(value) <= _BASE | fields:
        gaps.add("temporal_template_fields_unreviewed")
    if (
        value.get("level") != level
        or not _time(value.get("ts"))
        or not _site(value.get("logging-call-at"), sites)
    ):
        gaps.add("temporal_template_scalar_or_source_binding_differs")
    for key in set(value) & fields:
        item = value[key]
        if key == "service":
            valid = isinstance(item, str) and item in service_names
        elif key == "component":
            valid = isinstance(item, str) and item in _COMPONENTS
        elif key == "address":
            valid = isinstance(item, str) and item in context.native_endpoint_addresses
        elif key == "lifecycle":
            valid = isinstance(item, str) and item in lifecycles
        elif key in {
            "shard-id",
            "queue-reader-id",
            "number-changed",
            "number-deleted",
            "number-processed",
        }:
            valid = _integer(item)
        else:
            continue  # Additional specific fields are checked by their handler.
        if not valid:
            gaps.add("temporal_metadata_value_not_native_or_public_bound")
    return gaps


def inspect_server_record(
    value: Mapping[str, object],
    context: TemporalServerContext,
) -> tuple[str, set[str]] | None:
    """Return None for unreviewed templates, never a generic JSON approval."""
    msg = value.get("msg")
    if not isinstance(msg, str):
        return None
    if msg in _SCAVENGER_SITES or msg == "taskqueue deleted":
        fields = frozenset({"service"})
        site = _SCAVENGER_SITES.get(msg, "service/worker/scanner/taskqueue/handler.go:102")
        if msg == "taskqueue deleted":
            fields |= {"wf-namespace-id", "wf-task-queue-name", "wf-task-queue-type"}
        gaps = _metadata(
            value,
            context,
            fields=fields,
            required=fields,
            sites=(site,),
            service_names=frozenset({"worker"}),
        )
        if msg == "taskqueue deleted":
            namespace_id = value.get("wf-namespace-id")
            names = dict(getattr(context, "native_namespace_ids", ()))
            namespace = names.get(namespace_id) if isinstance(namespace_id, str) else None
            queue = value.get("wf-task-queue-name")
            workflow_queue = value.get("wf-task-queue-type") == "Workflow"
            opening = getattr(context, "opening_workflow_queues", None)
            registered = (
                workflow_queue
                and namespace == context.temporal_namespace
                and opening is not None
                and opening.precedes_deletion(namespace_id, queue, value.get("ts"))
            )
            if namespace is None or not (
                registered or _native_queue(queue, context, namespace, sticky=workflow_queue)
            ):
                gaps.add("temporal_queue_identity_not_native_bound")
            if value.get("wf-task-queue-type") not in ("Workflow", "Activity"):
                gaps.add("temporal_task_queue_type_unreviewed")
        return "temporal.task_queue_scavenger", gaps
    if msg == "unable to add metrics baggage to gRPC trailer":
        fields = frozenset({"error", "stacktrace"})
        gaps = _metadata(
            value,
            context,
            fields=fields,
            required=fields,
            level="error",
            sites=("common/metrics/grpc.go:118",),
        )
        if (
            value.get("error")
            != "rpc error: code = Internal desc = transport: SendHeader called multiple times"
        ):
            gaps.add("temporal_error_original_unclassified")
        if value.get("stacktrace") != _METRICS_TRAILER_STACK:
            gaps.add("temporal_stacktrace_original_unclassified")
        return "temporal.metrics_trailer_already_sent", gaps
    if msg == "Operation failed with internal error.":
        fields = frozenset({"error", "error-type", "operation", "stacktrace"})
        gaps = _metadata(
            value,
            context,
            fields=fields,
            sites=("common/persistence/persistence_metric_clients.go:1461",),
            required=fields,
            level="error",
        )
        error = value.get("error")
        operation = value.get("operation")
        if operation == "GetTaskQueue" and isinstance(error, str):
            match = re.fullmatch(
                r"GetTaskQueue operation failed\. Failed to check if task queue "
                r"([^\s]{1,512}) of type (?:Activity|Workflow) existed\. Error: context canceled",
                error,
            )
            if match is None:
                gaps.add("temporal_error_original_unclassified")
            # SQL omits the namespace. System queues require the original SDK directory.
            elif not (
                _native_queue(match[1], context)
                or (
                    "temporal-system" in getattr(context, "native_server_namespaces", ())
                    and _native_queue(match[1], context, "temporal-system")
                )
            ):
                gaps.add("temporal_queue_identity_not_native_bound")
        elif not (
            operation == "UpdateTaskQueue"
            and error
            == "UpdateTaskQueue failed. Failed to start transaction. Error: context canceled"
        ):
            gaps.add("temporal_error_original_unclassified")
        if value.get("error-type") != "serviceerror.Unavailable":
            gaps.add("temporal_error_original_unclassified")
        stack = value.get("stacktrace")
        if (
            not isinstance(stack, str)
            or len(stack) > 16384
            or not isinstance(operation, str)
            or tuple(stack.splitlines()) != _QUEUE_CANCEL_STACKS.get(operation)
        ):
            gaps.add("temporal_stacktrace_original_unclassified")
        return "temporal.persistence_task_queue_cancel", gaps
    if msg == "none":
        extra = frozenset({"number-changed", "number-deleted", "number-processed", "shard-update"})
        gaps = _metadata(value, context, fields=_METADATA | extra, sites=_LIFECYCLE_SITES)
        if "shard-update" in value and value["shard-update"] != "RingMembershipChangedEvent":
            gaps.add("temporal_membership_event_value_unreviewed")
        if not ({"lifecycle", "shard-update"} & set(value)):
            gaps.add("temporal_lifecycle_or_membership_tag_missing")
        return "temporal.lifecycle_metadata", gaps
    if msg in {"queue reader stopped", "Task rescheduler stopped."}:
        reader = msg == "queue reader stopped"
        fields = _METADATA | (frozenset({"queue-reader-id"}) if reader else frozenset())
        sites = (
            ("service/history/queues/reader.go:177",)
            if reader
            else ("service/history/queues/rescheduler.go:117",)
        )
        gaps = _metadata(
            value, context, fields=fields, sites=sites, required=frozenset({"lifecycle"})
        )
        if value.get("lifecycle") != "Stopped":
            gaps.add("temporal_stopped_lifecycle_value_differs")
        return "temporal.queue_metadata_stop", gaps
    if msg == "fifo scheduler stopped":
        return "temporal.fifo_stop", _metadata(
            value,
            context,
            fields=frozenset({"component", "service"}),
            sites=("common/tasks/fifo_scheduler.go:89",),
        )
    if msg == "Update worker pool size":
        gaps = _metadata(
            value,
            context,
            fields=frozenset({"component", "service", "key", "value"}),
            sites=(
                "common/tasks/fifo_scheduler.go:138",
                "common/tasks/sequential_scheduler.go:228",
            ),
            required=frozenset({"key", "value"}),
        )
        if value.get("key") != "worker-pool-size" or not _integer(value.get("value")):
            gaps.add("temporal_worker_pool_fixed_key_or_integer_unreviewed")
        return "temporal.worker_pool_size", gaps
    if msg == "worker service stopped":
        gaps = _metadata(
            value,
            context,
            fields=frozenset({"component", "service", "address"}),
            sites=("service/worker/service.go:302",),
            required=frozenset({"component", "address"}),
        )
        if value.get("component") != "worker":
            gaps.add("temporal_worker_component_differs")
        return "temporal.worker_service_stop", gaps
    if msg == "Received interrupt signal, stopping the server.":
        gaps = _metadata(
            value,
            context,
            fields=frozenset({"value"}),
            sites=("temporal/fx.go:327",),
            required=frozenset({"value"}),
        )
        if value.get("value") not in ("terminated", "interrupt"):
            gaps.add("temporal_os_signal_value_unreviewed")
        return "temporal.signal_stop", gaps
    if msg == "Current reachable members":
        gaps = _metadata(
            value,
            context,
            fields=frozenset({"component", "service", "addresses"}),
            sites=("common/membership/ringpop/service_resolver.go:309",),
            required=frozenset({"addresses"}),
        )
        addresses = value.get("addresses")
        if (
            not isinstance(addresses, list)
            or len(addresses) > 32
            or any(not _native_member_summary(a, context) for a in addresses)
        ):
            gaps.add("temporal_member_endpoints_or_labels_not_native_bound")
        return "temporal.membership_addresses", gaps
    if msg in {"Starting draining", "Drain completed, unloaded draining backlog manager"}:
        starting = msg == "Starting draining"
        gaps = _metadata(
            value,
            context,
            fields=_PHYSICAL_QUEUE_FIELDS,
            required=_PHYSICAL_QUEUE_FIELDS,
            sites=(
                "service/matching/physical_task_queue_manager.go:" + ("408" if starting else "438"),
            ),
        )
        if (
            value.get("component") != "matching-engine"
            or value.get("worker-version") != "_unversioned_"
            or value.get("wf-task-queue-type") not in ("Activity", "Workflow")
            or value.get("backlog")
            not in (("priority-drain", "fairness-drain") if starting else ("priority", "fairness"))
        ):
            gaps.add("temporal_queue_inherited_tags_unreviewed")
        namespace = value.get("wf-namespace")
        if not isinstance(namespace, str) or not _native_queue(
            value.get("wf-task-queue-name"), context, namespace
        ):
            gaps.add("temporal_queue_identity_not_native_bound")
        return "temporal.queue_drain_start" if starting else "temporal.queue_drain_complete", gaps
    if msg in {"Stopped physicalTaskQueueManager", "Started physicalTaskQueueManager"}:
        started = msg == "Started physicalTaskQueueManager"
        specific = _PHYSICAL_QUEUE_FIELDS | {"cause"}
        gaps = _metadata(
            value,
            context,
            fields=_METADATA | specific,
            sites=(
                "service/matching/physical_task_queue_manager.go:" + ("300" if started else "329"),
            ),
            required=specific | frozenset({"component", "lifecycle"}),
            lifecycles=frozenset({"Started" if started else "Stopped"}),
        )
        if (
            value.get("component") != "matching-engine"
            or value.get("lifecycle") != ("Started" if started else "Stopped")
            or not isinstance(value.get("backlog"), str)
            or value.get("backlog")
            not in {"classic", "priority", "fairness", "priority-drain", "fairness-drain"}
            or not isinstance(value.get("cause"), str)
            or value.get("cause")
            not in (
                _LOAD_CAUSES
                if started
                else {
                    "Unspecified",
                    "InitError",
                    "Idle",
                    "Membership",
                    "Conflict",
                    "ShuttingDown",
                    "Force",
                    "ConfigChange",
                    "OtherError",
                }
            )
            or not isinstance(value.get("wf-task-queue-type"), str)
            or value.get("wf-task-queue-type") not in {"Workflow", "Activity"}
            or value.get("worker-version") != "_unversioned_"
        ):
            gaps.add("temporal_queue_inherited_tags_unreviewed")
        if not context.temporal_namespace or not _native_queue(
            value.get("wf-task-queue-name"), context, value.get("wf-namespace")
        ):
            gaps.add("temporal_queue_identity_not_native_bound")
        return "temporal.queue_start" if started else "temporal.queue_stop", gaps
    if msg in {"loaded user data from db", "fetched user data from parent"}:
        fields = frozenset(
            {
                "component",
                "wf-namespace",
                "wf-task-queue-name",
                "wf-task-queue-type",
                "user-data-version",
                "timestamp",
            }
        )
        gaps = _metadata(
            value,
            context,
            fields=fields,
            sites=("service/matching/user_data_manager.go:844",),
            required=fields,
        )
        version = value.get("user-data-version")
        if (
            value.get("component") != "matching-engine"
            or not isinstance(value.get("wf-task-queue-type"), str)
            or value.get("wf-task-queue-type") not in {"Workflow", "Activity"}
            or type(version) is not int
            or not 0 <= version <= 9223372036854775807
            or not _time(value.get("timestamp"))
        ):
            gaps.add("temporal_user_data_metadata_unreviewed")
        if not _native_queue(value.get("wf-task-queue-name"), context, value.get("wf-namespace")):
            gaps.add("temporal_queue_identity_not_native_bound")
        return "temporal.user_data_version", gaps
    if msg == "matching client encountered error":
        gaps = _metadata(
            value,
            context,
            fields=frozenset({"service", "error", "service-error-type"}),
            sites=("client/matching/metric_client.go:198",),
            required=frozenset({"error", "service-error-type"}),
        )
        if (
            value.get("error") != _NO_HOSTS
            or value.get("service-error-type") != "serviceerror.Unavailable"
        ):
            gaps.add("temporal_error_original_unclassified")
        return "temporal.matching_membership_error", gaps
    if msg == "Failed to check Nexus endpoints ownership":
        fields = frozenset({"component", "error", "stacktrace"})
        gaps = _metadata(
            value,
            context,
            fields=fields,
            sites=("service/matching/matching_engine.go:2734",),
            required=fields,
            level="error",
        )
        # The public %w wrapper is instantiated only with this public constant.
        # No arbitrary wrapped exception is accepted by a printf-shaped rule.
        if value.get("error") != "cannot resolve Nexus endpoints partition owner: " + _NO_HOSTS:
            gaps.add("temporal_error_original_unclassified")
        if value.get("component") != "matching-engine":
            gaps.add("temporal_queue_inherited_tags_unreviewed")
        if not _public_stack(value.get("stacktrace")):
            gaps.add("temporal_stacktrace_original_unclassified")
        return "temporal.nexus_membership_error", gaps
    if msg == "error fetching user data from parent":
        fields = frozenset(
            {
                "component",
                "error",
                "stacktrace",
                "wf-namespace",
                "wf-task-queue-name",
                "wf-task-queue-type",
            }
        )
        gaps = _metadata(
            value,
            context,
            fields=fields,
            sites=("service/matching/user_data_manager.go:324",),
            required=fields,
            level="error",
        )
        if value.get("error") != _NO_HOSTS:
            gaps.add("temporal_error_original_unclassified")
        if not _public_stack(value.get("stacktrace")):
            gaps.add("temporal_stacktrace_original_unclassified")
        if value.get("component") != "matching-engine" or value.get("wf-task-queue-type") not in (
            "Workflow",
            "Activity",
        ):
            gaps.add("temporal_queue_inherited_tags_unreviewed")
        if not context.temporal_namespace or not _native_queue(
            value.get("wf-task-queue-name"), context, value.get("wf-namespace")
        ):
            gaps.add("temporal_queue_identity_not_native_bound")
        return "temporal.queue_membership_error", gaps
    if msg == "network dial error":
        fields = frozenset(
            {
                "address",
                "service",
                "connectAddr",
                "connectDuration",
                "totalDuration",
                "error",
                "error-type",
                "connectErr",
            }
        )
        gaps = _metadata(
            value,
            context,
            fields=fields,
            sites=("common/rpc/dial_tracer.go:73",),
            required=fields - frozenset({"service"}),
            level="warn",
            service_names=frozenset({"client"}),
        )
        address = value.get("connectAddr")
        if not isinstance(address, str) or address not in context.native_endpoint_addresses:
            gaps.add("temporal_dial_endpoint_not_native_bound")
        elif (
            value.get("error") != f"dial tcp {address}: connect: connection refused"
            or value.get("connectErr") != f"dial tcp {address}: connect: connection refused"
            or value.get("error-type") != "net.OpError"
        ):
            gaps.add("temporal_error_original_unclassified")
        for key in ("connectDuration", "totalDuration"):
            duration = value.get(key)
            if (
                type(duration) not in (int, float)
                or not isinstance(duration, (int, float))
                or not math.isfinite(duration)
                or not 0 <= duration <= 3600
            ):
                gaps.add("temporal_dial_duration_unreviewed")
        return "temporal.native_dial_refused", gaps
    return None
