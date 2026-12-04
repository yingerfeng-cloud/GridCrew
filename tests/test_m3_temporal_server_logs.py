"""Public Temporal metadata templates with explicit memory native context."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_observability.privacy_infrastructure_logs import inspect_infrastructure_logs
from gridcrew_observability.privacy_temporal_server_logs import (
    _METRICS_TRAILER_STACK,
    _public_stack,
    inspect_server_record,
)

from tests.test_m3_infrastructure_log_semantics import context, line, temporal

ROOT = "/home/runner/work/temporal/temporal/"


def record(msg: str, site: str, **fields: object) -> dict[str, object]:
    return {
        "level": "info",
        "msg": msg,
        "ts": "2026-11-02T01:00:01Z",
        "logging-call-at": ROOT + site,
        **fields,
    }


@pytest.mark.parametrize(
    ("message", "site"),
    [
        ("Starting task queue scavenger", "workflow.go:147"),
        ("Taskqueue scavenger starting", "taskqueue/scavenger.go:106"),
        ("Taskqueue scavenger started", "taskqueue/scavenger.go:111"),
        ("Taskqueue scavenger stopping", "taskqueue/scavenger.go:120"),
        ("Taskqueue scavenger stopped", "taskqueue/scavenger.go:125"),
    ],
)
def test_queue_scanner_requires_exact_worker_site_and_fields(message: str, site: str) -> None:
    ctx = context("temporal")
    row = record(message, "service/worker/scanner/" + site, service="worker")
    assert inspect_server_record(row, ctx) == ("temporal.task_queue_scavenger", set())
    for change in ({"service": "frontend"}, {"logging-call-at": site}, {"extra": "value"}):
        result = inspect_server_record({**row, **change}, ctx)
        assert result is not None and result[1]
    del row["service"]
    result = inspect_server_record(row, ctx)
    assert result is not None and result[1]


def test_deleted_queue_requires_its_native_namespace_id_name_and_type() -> None:
    ctx = context("temporal")
    assert ctx.temporal_namespace is not None
    current_id, other_id = str(uuid4()), str(uuid4())
    ctx = replace(
        ctx,
        native_namespace_ids=((current_id, ctx.temporal_namespace), (other_id, "foreign")),
        native_server_namespaces=("foreign",),
    )
    fields = {
        "wf-namespace-id": current_id,
        "wf-task-queue-name": ctx.temporal_task_queues[0],
        "wf-task-queue-type": "Workflow",
        "service": "worker",
    }
    row = record("taskqueue deleted", "service/worker/scanner/taskqueue/handler.go:102", **fields)
    assert inspect_server_record(row, ctx) == ("temporal.task_queue_scavenger", set())
    changes: tuple[dict[str, object], ...] = (
        {"wf-namespace-id": other_id},
        {"wf-namespace-id": str(uuid4())},
        {"wf-namespace-id": []},
        {"wf-task-queue-name": "foreign"},
        {"wf-task-queue-type": []},
        {"service": "matching"},
        {"reason": "unreviewed"},
    )
    for change in changes:
        result = inspect_server_record({**row, **change}, ctx)
        assert result is not None and result[1]
    sticky = "a" * 12 + ":" + str(uuid4())
    host = replace(ctx, native_endpoint_addresses=("a" * 12 + ":7239",))
    assert inspect_server_record({**row, "wf-task-queue-name": sticky}, host) == (
        "temporal.task_queue_scavenger",
        set(),
    )
    result = inspect_server_record(
        {**row, "wf-task-queue-name": sticky, "wf-task-queue-type": "Activity"}, host
    )
    assert result is not None and result[1]


def test_metrics_trailer_requires_the_full_public_poll_stack_and_fixed_transport_error() -> None:
    # Independent digest of the single matching record in the sealed v58 native stdout.
    assert hashlib.sha256(_METRICS_TRAILER_STACK.encode()).hexdigest() == (
        "bb930ef626a21374a1ee3e76c41bb17857cf2a08aea792237c4803ca66fdfc17"
    )
    body = record(
        "unable to add metrics baggage to gRPC trailer",
        "common/metrics/grpc.go:118",
        level="error",
        error="rpc error: code = Internal desc = transport: SendHeader called multiple times",
        stacktrace=_METRICS_TRAILER_STACK,
    )

    def status(value: dict[str, object]) -> str:
        return inspect_infrastructure_logs(
            "temporal", "stdout", line(json.dumps(value)), context("temporal")
        ).status

    assert status(body) == "verified"
    frames = _METRICS_TRAILER_STACK.splitlines()
    for stack in (
        frames[:-2],
        frames[2:4] + frames[:2] + frames[4:],
        frames + frames[-2:],
        [s.replace("v1.79.3", "v1.79.4") for s in frames],
        [s.replace("PollActivityTaskQueue", "PollWorkflowTaskQueue") for s in frames],
    ):
        assert status({**body, "stacktrace": "\n".join(stack)}) == "unavailable"
    for change in (
        {"error": "transport timed out"},
        {"private": "unreviewed"},
        {"logging-call-at": ROOT + "common/metrics/grpc.go:119"},
    ):
        assert status({**body, **change}) == "unavailable"


def test_exact_public_build_root_is_verified_without_stripping_unknown_prefixes() -> None:
    known = temporal(**{"logging-call-at": ROOT + "service/frontend/service.go:551"})
    assert (
        inspect_infrastructure_logs("temporal", "stdout", known, context("temporal")).status
        == "verified"
    )
    for caller in (
        "/synthetic-foreign/service/frontend/service.go:551",
        ROOT + "private/service/frontend/service.go:551",
        ROOT + "../service/frontend/service.go:551",
        ROOT + "service/frontend/service.go:552",
    ):
        raw = temporal(**{"logging-call-at": caller})
        assert (
            inspect_infrastructure_logs("temporal", "stdout", raw, context("temporal")).status
            == "unavailable"
        )


def test_native_endpoint_is_required_for_worker_and_never_learned_from_log() -> None:
    body = record(
        "worker service stopped",
        "service/worker/service.go:302",
        component="worker",
        service="worker",
        address="172.18.0.2:7239",
    )
    native = replace(context("temporal"), native_endpoint_addresses=("172.18.0.2:7239",))
    assert inspect_server_record(body, native) == ("temporal.worker_service_stop", set())
    rejected = inspect_server_record(body, context("temporal"))
    assert rejected is not None and rejected[1]
    body["address"] = "172.18.0.99:7239"
    rejected = inspect_server_record(body, native)
    assert rejected is not None and rejected[1]


@pytest.mark.parametrize(
    "labels",
    [
        "",
        "[draining=true]",
        "[draining=false]",
        "[stopAt=1793620000][draining=true]",
        "[startAt=1793619000][stopAt=1793620000][draining=false]",
        "[draining=true][stopAt=1793620000][startAt=1793619000]",
    ],
)
@pytest.mark.parametrize("endpoint", ["172.18.0.2:7234", "[2001:db8::1]:7234"])
def test_ringpop_public_summary_labels_stay_bound_to_an_independent_native_endpoint(
    endpoint: str, labels: str
) -> None:
    native = replace(context("temporal"), native_endpoint_addresses=(endpoint,))
    body = record(
        "Current reachable members",
        "common/membership/ringpop/service_resolver.go:309",
        addresses=[endpoint + labels],
        service="history",
        component="service-resolver",
    )
    assert inspect_server_record(body, native) == ("temporal.membership_addresses", set())
    rejected = inspect_server_record(body, context("temporal"))
    assert rejected is not None and rejected[1]


@pytest.mark.parametrize(
    "suffix",
    [
        "[customer=synthetic-private-body]",
        "[serviceName=history]",
        "[servicePort=7234]",
        "[draining=True]",
        "[draining=1]",
        "[draining=true][draining=false]",
        "[stopAt=-1]",
        "[stopAt=01793620000]",
        "[stopAt=9223372036854775808]",
        "[stopAt=12345678901234567890]",
        "[stopAt=\uff11\uff12\uff13]",
        "[draining=true]private-suffix",
        "[draining=true][secret=example-value]",
        "[draining=true",
        "[draining=true]]",
    ],
)
def test_ringpop_summary_does_not_admit_unknown_labels_payload_or_noncanonical_values(
    suffix: str,
) -> None:
    endpoint = "172.18.0.2:7234"
    native = replace(context("temporal"), native_endpoint_addresses=(endpoint,))
    body = record(
        "Current reachable members",
        "common/membership/ringpop/service_resolver.go:309",
        addresses=[endpoint + suffix],
    )
    rejected = inspect_server_record(body, native)
    assert rejected is not None and rejected[1]


@pytest.mark.parametrize(
    "fields",
    [
        {"lifecycle": "Stopped", "component": "history-engine", "shard-id": 1},
        {"lifecycle": "Stopping", "component": "transfer-queue-processor", "shard-id": 1},
    ],
)
def test_empty_public_message_is_typed_lifecycle_metadata(fields: dict[str, object]) -> None:
    body = record("none", "service/history/history_engine.go:370", **fields)
    assert inspect_server_record(body, context("temporal")) == (
        "temporal.lifecycle_metadata",
        set(),
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("lifecycle", "private-content"),
        ("component", "private-content"),
        ("shard-id", True),
        ("shard-id", -1),
        ("number-processed", "payload"),
        ("other", "unexpected"),
    ],
)
def test_lifecycle_does_not_approve_free_tags_or_boolean_numeric_values(
    field: str, value: object
) -> None:
    body = record("none", "service/history/history_engine.go:370", lifecycle="Stopped")
    body[field] = value
    result = inspect_server_record(body, context("temporal"))
    assert result is not None and result[1]


def test_queue_stop_requires_public_enums_and_same_native_namespace_and_queue() -> None:
    native = context("temporal")
    body = record(
        "Stopped physicalTaskQueueManager",
        "service/matching/physical_task_queue_manager.go:329",
        component="matching-engine",
        lifecycle="Stopped",
        cause="ShuttingDown",
        backlog="classic",
        **{
            "worker-version": "_unversioned_",
            "wf-task-queue-type": "Workflow",
            "wf-namespace": native.temporal_namespace,
            "wf-task-queue-name": native.temporal_task_queues[0],
        },
    )
    assert inspect_server_record(body, native) == ("temporal.queue_stop", set())
    for key, value in (
        ("cause", "private body"),
        ("cause", {}),
        ("backlog", {}),
        ("worker-version", "private body"),
        ("wf-namespace", "other"),
        ("wf-task-queue-name", "other"),
        ("wf-task-queue-type", {}),
    ):
        changed = {**body, key: value}
        result = inspect_server_record(changed, native)
        assert result is not None and result[1]
    partitioned = {**body, "wf-task-queue-name": "/_sys/" + native.temporal_task_queues[0] + "/2"}
    assert inspect_server_record(partitioned, native) == ("temporal.queue_stop", set())
    for name in ("/_sys/other/2", "/_sys/" + native.temporal_task_queues[0] + "/02"):
        result = inspect_server_record({**body, "wf-task-queue-name": name}, native)
        assert result is not None and result[1]


@pytest.mark.parametrize(
    "message,site,backlog,code",
    [
        ("Starting draining", "408", "fairness-drain", "temporal.queue_drain_start"),
        ("Starting draining", "408", "priority-drain", "temporal.queue_drain_start"),
        (
            "Drain completed, unloaded draining backlog manager",
            "438",
            "priority",
            "temporal.queue_drain_complete",
        ),
        (
            "Drain completed, unloaded draining backlog manager",
            "438",
            "fairness",
            "temporal.queue_drain_complete",
        ),
    ],
)
def test_physical_queue_drain_only_accepts_the_matching_native_source_and_tags(
    message: str, site: str, backlog: str, code: str
) -> None:
    native = context("temporal")
    body = record(
        message,
        "service/matching/physical_task_queue_manager.go:" + site,
        component="matching-engine",
        backlog=backlog,
        **{
            "wf-namespace": native.temporal_namespace,
            "wf-task-queue-name": native.temporal_task_queues[0],
            "wf-task-queue-type": "Workflow",
            "worker-version": "_unversioned_",
        },
    )
    assert inspect_server_record(body, native) == (code, set())
    for field, value in (
        ("component", "history-engine"),
        ("wf-namespace", None),
        ("wf-task-queue-name", "other"),
        ("wf-task-queue-type", []),
        ("worker-version", "unknown"),
        ("backlog", "priority" if site == "408" else "priority-drain"),
        ("logging-call-at", "elsewhere.go:" + site),
        ("extra", "unreviewed"),
    ):
        rejected = inspect_server_record({**body, field: value}, native)
        assert rejected is not None and rejected[1]
    del body["worker-version"]
    rejected = inspect_server_record(body, native)
    assert rejected is not None and rejected[1]


def test_observed_sensitive_payload_is_still_violation_for_known_public_template() -> None:
    body = record(
        "queue reader stopped",
        "service/history/queues/reader.go:177",
        lifecycle="Stopped",
        component="transfer-queue-processor",
        **{"queue-reader-id": 1, "shard-id": 1, "prompt": "synthetic private input"},
    )
    result = inspect_infrastructure_logs(
        "temporal", "stdout", line(json.dumps(body)), context("temporal")
    )
    assert result.status == "violation"
    assert "infrastructure_forbidden_content_field" in result.violation_codes


def test_worker_pool_counts_and_membership_values_are_finite_public_fields() -> None:
    body = record(
        "Update worker pool size",
        "common/tasks/fifo_scheduler.go:138",
        component="task-scheduler",
        key="worker-pool-size",
        value=0,
    )
    assert inspect_server_record(body, context("temporal")) == ("temporal.worker_pool_size", set())
    body["value"] = "private-string"
    result = inspect_server_record(body, context("temporal"))
    assert result is not None and result[1]
    empty = record(
        "Current reachable members",
        "common/membership/ringpop/service_resolver.go:309",
        addresses=[],
        component="service-resolver",
    )
    assert inspect_server_record(empty, context("temporal")) == (
        "temporal.membership_addresses",
        set(),
    )


def test_public_stack_requires_the_exact_function_file_line_pair_for_every_frame() -> None:
    stack = (
        "go.temporal.io/server/common/log.(*zapLogger).Error\n\t"
        + ROOT
        + "common/log/zap_logger.go:158\n"
        "go.temporal.io/server/service/matching.(*userDataManagerImpl).fetchUserData.func1\n\t"
        + ROOT
        + "service/matching/user_data_manager.go:324"
    )
    assert _public_stack(stack)
    for corrupted in (
        stack + "\nsynthetic-private-tail",
        stack.replace(".Error", ".Private"),
        stack.replace("zap_logger.go:158", "zap_logger.go:159"),
        stack.replace(ROOT, "/synthetic-foreign/"),
        stack.replace("\n\t", "\n"),
    ):
        assert not _public_stack(corrupted)


def test_public_membership_error_cannot_approve_a_private_or_unbounded_error_string() -> None:
    body = record(
        "matching client encountered error",
        "client/matching/metric_client.go:198",
        error="Not enough hosts to serve the request",
        **{"service-error-type": "serviceerror.Unavailable", "service": "history"},
    )
    assert inspect_server_record(body, context("temporal")) == (
        "temporal.matching_membership_error",
        set(),
    )
    errors: tuple[object, ...] = ("synthetic private customer input", {}, "context canceled")
    for error in errors:
        result = inspect_server_record({**body, "error": error}, context("temporal"))
        assert result is not None and "temporal_error_original_unclassified" in result[1]


def test_native_dial_error_accepts_only_original_endpoint_fixed_error_and_numeric_duration() -> (
    None
):
    native = replace(context("temporal"), native_endpoint_addresses=("172.18.0.2:7234",))
    body = record(
        "network dial error",
        "common/rpc/dial_tracer.go:73",
        level="warn",
        address="172.18.0.2:7234",
        connectAddr="172.18.0.2:7234",
        connectDuration=0.001,
        totalDuration=0.002,
        error="dial tcp 172.18.0.2:7234: connect: connection refused",
        connectErr="dial tcp 172.18.0.2:7234: connect: connection refused",
        **{"error-type": "net.OpError"},
    )
    assert inspect_server_record(body, native) == ("temporal.native_dial_refused", set())
    changes: tuple[dict[str, object], ...] = (
        dict(error="private error"),
        dict(connectAddr="172.18.0.99:7234"),
        dict(connectDuration=True),
        dict(totalDuration=float("nan")),
    )
    for changed in changes:
        result = inspect_server_record({**body, **changed}, native)
        assert result is not None and result[1]
