"""Pinned public SDK literals with explicit synthetic native identity context.

No actual service/log/network is read; names never become trusted from log text.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

import pytest
from gridcrew_observability.privacy_infrastructure_logs import (
    IMAGE_PROFILES,
    InfrastructureLogContext,
    inspect_infrastructure_logs,
)
from gridcrew_observability.privacy_temporal_sdk_logs import (
    inspect_sdk_record,
    inspect_sdk_stderr_line,
)

ADAPTER = "/home/runner/work/temporal/temporal/common/log/sdk_logger.go:"
STOP_SYSTEM = "/home/runner/work/temporal/temporal/service/worker/worker.go:113"
STOP_PER_NAMESPACE = "/home/runner/work/temporal/temporal/service/worker/pernamespaceworker.go:557"
POLL_CALLER = (
    "/home/runner/go/pkg/mod/go.temporal.io/sdk@v1.41.1/internal/internal_worker_base.go:487"
)
SYSTEM_QUEUES = (
    "default-worker-tq",
    "temporal-sys-migration-activity-tq",
    "temporal-sys-delete-namespace-activity-tq",
    "temporal-sys-dlq-activity-tq",
)


@dataclass(frozen=True)
class NativeMemoryContext:
    temporal_namespace: str | None = "synthetic-registered-namespace"
    temporal_task_queues: tuple[str, ...] = ("synthetic-business-task-queue",)
    container_id: str = "a" * 64
    native_endpoint_addresses: tuple[str, ...] = ("172.18.0.2:7239",)
    temporal_shutdown_window: tuple[str, str] | None = None


def stopped(**changes: object) -> dict[str, object]:
    return {
        "level": "info",
        "ts": "2026-11-02T01:00:01Z",
        "msg": "Stopped Worker",
        "logging-call-at": STOP_SYSTEM,
        "Namespace": "temporal-system",
        "TaskQueue": SYSTEM_QUEUES[0],
        "WorkerID": "temporal-system@172.18.0.2:7239",
        **changes,
    }


def failed(**changes: object) -> dict[str, object]:
    return {
        "msg": "Failed to poll for task.",
        "level": "warn",
        "ts": "2026-11-02T01:00:01Z",
        "logging-call-at": POLL_CALLER,
        "Error": "worker stopping",
        "WorkerType": "ActivityWorker",
        **changes,
    }


def assert_unclassified(value: dict[str, object], context: NativeMemoryContext) -> None:
    result = inspect_sdk_record(value, context)
    assert result is None or result[1]


@pytest.mark.parametrize("queue", SYSTEM_QUEUES)
def test_public_system_worker_template_needs_independent_native_endpoint(queue: str) -> None:
    context = NativeMemoryContext()
    result = inspect_sdk_record(stopped(TaskQueue=queue), context)
    assert result is not None and result[1] == set()
    assert_unclassified(stopped(TaskQueue=queue), replace(context, native_endpoint_addresses=()))


@pytest.mark.parametrize("namespace", ["temporal-system", "synthetic-registered-namespace"])
def test_public_per_namespace_worker_uses_frozen_container_prefix_and_namespace(
    namespace: str,
) -> None:
    context = NativeMemoryContext()
    value = stopped(
        Namespace=namespace,
        TaskQueue="temporal-sys-per-ns-tq",
        WorkerID=f"temporal-system@{context.container_id[:12]}@{namespace}",
        **{"logging-call-at": STOP_PER_NAMESPACE},
    )
    result = inspect_sdk_record(value, context)
    assert result is not None and result[1] == set()
    unknown = "synthetic-not-registered-namespace"
    assert_unclassified(
        {
            **value,
            "Namespace": unknown,
            "WorkerID": f"temporal-system@{context.container_id[:12]}@{unknown}",
        },
        context,
    )


@pytest.mark.parametrize("error", ["worker stopping", "worker is now shutdown"])
@pytest.mark.parametrize("worker_type", ["ActivityWorker", "WorkflowWorker"])
def test_only_two_public_sdk_shutdown_errors_and_two_worker_types_are_classified(
    error: str, worker_type: str
) -> None:
    value = failed(Error=error, WorkerType=worker_type)
    result = inspect_sdk_record(value, NativeMemoryContext())
    assert result is not None and result[1] == set()


@pytest.mark.parametrize("reason", ["graceful_stop", "max_age"])
@pytest.mark.parametrize("worker_type", ["ActivityWorker", "WorkflowWorker"])
def test_public_grpc_goaway_requires_exact_reason_error_and_sdk_callsite(
    reason: str, worker_type: str
) -> None:
    error = (
        'closing transport due to: connection error: desc = "error reading from server: EOF", '
        f'received prior goaway: code: NO_ERROR, debug data: "{reason}"'
    )
    value = failed(Error=error, WorkerType=worker_type)
    result = inspect_sdk_record(value, NativeMemoryContext())
    assert result is not None and not result[1]
    for changed in (
        {"Error": error + " synthetic private body"},
        {"Error": error.replace(reason, "private body")},
        {"Error": error.replace("NO_ERROR", "INTERNAL_ERROR")},
        {"logging-call-at": POLL_CALLER.replace(":487", ":488")},
        {"WorkerType": "UnknownWorker"},
        {"extra": "synthetic private body"},
    ):
        assert_unclassified({**value, **changed}, NativeMemoryContext())


@pytest.mark.parametrize(
    "key,value",
    [
        ("Namespace", "log-derived-namespace"),
        ("TaskQueue", "synthetic-business-task-queue"),
        ("WorkerID", "temporal-system@172.18.0.99:7239"),
        ("logging-call-at", "/private/foreign/common/log/sdk_logger.go:62"),
        ("logging-call-at", ADAPTER + "63"),
        ("level", "warn"),
        ("ts", "2026-11-02T01:00:01"),
        ("ts", True),
        ("extra", {"synthetic": "unreviewed"}),
    ],
)
def test_known_stop_message_does_not_approve_unknown_identity_field_path_or_scalar(
    key: str, value: object
) -> None:
    assert_unclassified(stopped(**{key: value}), NativeMemoryContext())


@pytest.mark.parametrize(
    "key,value",
    [
        ("Error", "context canceled"),
        ("Error", "synthetic-private-error-content"),
        ("Error", {"code": "worker stopping"}),
        ("WorkerType", "UnknownWorker"),
        ("WorkerType", True),
        ("logging-call-at", ADAPTER + "62"),
        ("level", "info"),
    ],
)
def test_poll_failure_does_not_generalize_public_error_or_worker_type(
    key: str, value: object
) -> None:
    assert_unclassified(failed(**{key: value}), NativeMemoryContext())


def test_unreviewed_message_and_missing_public_field_never_become_approved() -> None:
    assert inspect_sdk_record(stopped(msg="Unreviewed SDK message"), NativeMemoryContext()) is None
    value = stopped()
    del value["WorkerID"]
    assert_unclassified(value, NativeMemoryContext())


def test_sdk_task_stop_needs_exact_fields_and_both_clocks_in_native_close() -> None:
    armed, logged, ended = (f"2026-11-02T01:00:0{i}Z" for i in (1, 2, 3))
    context = InfrastructureLogContext(
        IMAGE_PROFILES["temporal"],
        "a" * 64,
        "2026-11-02T00:00:00Z",
        temporal_shutdown_window=(armed, ended),
    )
    record = failed(
        level="info", msg="Task processing failed with error", ts=logged, **{"logging-call-at": ""}
    )
    original = (logged + " " + json.dumps(record) + "\n").encode()
    result = inspect_infrastructure_logs("temporal", "stdout", original, context)
    assert result.status == "verified"
    assert result.members[0].template_code == "temporal_sdk.task_processing_shutdown"
    for window in (None, (ended, logged), (armed, armed), ("invalid", ended), (armed[:-1], ended)):
        other = replace(context, temporal_shutdown_window=window)
        assert (
            inspect_infrastructure_logs("temporal", "stdout", original, other).status
            == "unavailable"
        )
    assert (
        inspect_infrastructure_logs("temporal", "stderr", original, context).status == "unavailable"
    )
    for changes in (
        {"Error": "worker stopping: unrelated detail"},
        {"Error": {"reason": "worker stopping"}},
        {"WorkerType": "unknown"},
        {"logging-call-at": POLL_CALLER},
        {"level": "warn"},
        {"extra": "unreviewed"},
        {"ts": "2026-11-02T01:00:00Z"},
        {"ts": ended},
    ):
        altered = (logged + " " + json.dumps({**record, **changes}) + "\n").encode()
        assert (
            inspect_infrastructure_logs("temporal", "stdout", altered, context).status
            == "unavailable"
        )
    report = inspect_infrastructure_logs(
        "temporal",
        "stdout",
        (
            logged + " " + json.dumps({**record, "Error": "Bearer synthetic-test-value"}) + "\n"
        ).encode(),
        context,
    )
    assert report.status == "violation"


@pytest.mark.parametrize("poll", [False, True])
def test_sdk_adapter_logger_site_is_not_the_skip_one_actual_caller(poll: bool) -> None:
    value = (
        failed(**{"logging-call-at": ADAPTER + "66"})
        if poll
        else stopped(**{"logging-call-at": ADAPTER + "62"})
    )
    assert_unclassified(value, NativeMemoryContext())


@pytest.mark.parametrize(
    "endpoint", ["synthetic-temporal:17539", "synthetic_temporal:17539", "[2001:db8::1]:17539"]
)
def test_worker_identity_can_use_exact_native_configuration_alias_or_custom_port(
    endpoint: str,
) -> None:
    context = replace(NativeMemoryContext(), native_endpoint_addresses=(endpoint,))
    value = stopped(WorkerID="temporal-system@" + endpoint)
    result = inspect_sdk_record(value, context)
    assert result is not None and not result[1]
    assert_unclassified(value, NativeMemoryContext())


def test_native_configuration_alias_does_not_allow_url_or_unbalanced_brackets() -> None:
    for endpoint in ("https://synthetic:7239", "[2001:db8::1:7239", "synthetic:0"):
        context = replace(NativeMemoryContext(), native_endpoint_addresses=(endpoint,))
        assert_unclassified(stopped(WorkerID="temporal-system@" + endpoint), context)


def test_public_server_stop_stderr_literal_requires_native_context_and_has_no_echo() -> None:
    result = inspect_sdk_stderr_line("All services are stopped.", NativeMemoryContext())
    assert result == ("temporal_sdk.server_stopped_stderr", set())
    assert "All services are stopped." not in repr(result)
    unbound = inspect_sdk_stderr_line(
        "All services are stopped.", replace(NativeMemoryContext(), container_id="not-native")
    )
    assert unbound is not None and unbound[1]


@pytest.mark.parametrize(
    "text",
    [
        " All services are stopped.",
        "All services are stopped.\n",
        "All services are stopped. synthetic-private-body",
        "All services are stopped. authorization=synthetic-forbidden-value",
        "Unreviewed SDK error",
    ],
)
def test_stop_stderr_literal_does_not_trim_or_allow_suffix_payload(text: str) -> None:
    assert inspect_sdk_stderr_line(text, NativeMemoryContext()) is None
