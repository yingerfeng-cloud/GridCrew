"""Synthetic log content only; none of these tests grant native source coverage."""

from __future__ import annotations

from dataclasses import replace

import pytest
from gridcrew_observability.privacy_infrastructure_text import inspect_text_line
from gridcrew_observability.privacy_temporal_sdk_logs import inspect_sdk_record
from gridcrew_observability.privacy_temporal_server_logs import inspect_server_record

from tests.test_m3_infrastructure_log_semantics import context
from tests.test_m3_infrastructure_text_logs import sw
from tests.test_m3_temporal_sdk_logs import NativeMemoryContext, failed, stopped
from tests.test_m3_temporal_server_logs import record


def test_postgres_admin_stop_is_one_closed_fatal_literal() -> None:
    line = (
        "2026-11-03 01:02:03.123 UTC [12] FATAL:  "
        "terminating connection due to administrator command"
    )
    assert not inspect_text_line("postgres", line, context("postgres"))[1]
    for changed in (
        line + " secret",
        line.replace("FATAL", "ERROR"),
        line.replace("11-03", "19-03"),
    ):
        assert inspect_text_line("postgres", changed, context("postgres"))[1]


@pytest.mark.parametrize("prefix", ["filer", "master", "s3"])
def test_seaweed_explicit_grpc_address_is_bound_to_the_same_native_http_endpoint(
    prefix: str,
) -> None:
    port = {"filer": 8888, "master": 9333, "s3": 8333}[prefix]
    original = context("seaweedfs")
    address = f"192.0.2.7:{port}"
    native = replace(
        original,
        seaweed_filer_address=address if prefix == "filer" else original.seaweed_filer_address,
        seaweed_master_address=address if prefix == "master" else original.seaweed_master_address,
        seaweed_s3_address=address if prefix == "s3" else original.seaweed_s3_address,
    )
    body = f"- client .{prefix}@192.0.2.7:{port}.{port + 10000}"
    text = sw("master_grpc_server.go", 613, body)
    assert not inspect_text_line("seaweedfs", text, native)[1]
    for changed in (text + " secret", text.replace("192.0.2.7", "192.0.2.8"), text + "0"):
        assert inspect_text_line("seaweedfs", changed, native)[1]


@pytest.mark.parametrize("client", ["s3@@", "filer:192.0.2.7:8888.18888@@"])
def test_seaweed_unix_listener_has_a_finite_client_and_public_iam_prefix(client: str) -> None:
    native = replace(context("seaweedfs"), seaweed_filer_address="192.0.2.7:8888")
    text = sw(
        "filer_grpc_server_sub_meta.go",
        968,
        f"disconnect {client} local subscriber /etc/ clientId:1",
    )
    assert not inspect_text_line("seaweedfs", text, native)[1]
    for changed in (
        text.replace("/etc/", "/private/"),
        text.replace("@@", "@foreign@"),
        text + " secret",
    ):
        assert inspect_text_line("seaweedfs", changed, native)[1]


def test_s3_deletes_and_cleanup_use_exact_native_keys_and_their_ancestors() -> None:
    native = replace(
        context("seaweedfs"),
        seaweed_collection="synthetic-bucket",
        seaweed_object_keys=("tenant/_staging/version/contenthash",),
    )
    delete = sw(
        "s3api_object_handlers_delete.go",
        209,
        "DeleteObjectHandler synthetic-bucket tenant/_staging/version/contenthash",
    )
    cleanup = sw(
        "empty_folder_cleaner.go",
        564,
        "EmptyFolderCleaner: deleting empty folder "
        "/buckets/synthetic-bucket/tenant/_staging/version (triggered by contenthash)",
    )
    for text in (delete, cleanup):
        assert not inspect_text_line("seaweedfs", text, native)[1]
        assert inspect_text_line("seaweedfs", text, replace(native, seaweed_object_keys=()))[1]
        for changed in (
            text + " secret",
            text.replace("synthetic-bucket", "foreign-bucket"),
            text.replace("contenthash", "unknown"),
        ):
            assert inspect_text_line("seaweedfs", changed, native)[1]
    parent = cleanup.replace("/_staging/version", "/_staging")
    assert not inspect_text_line("seaweedfs", parent, native)[1]
    deleted_child = parent.replace("triggered by contenthash", "triggered by version")
    assert not inspect_text_line("seaweedfs", deleted_child, native)[1]
    for foreign in (
        deleted_child.replace("triggered by version", "triggered by unknown"),
        deleted_child.replace("triggered by version", "triggered by _staging"),
        cleanup.replace("triggered by contenthash", "triggered by version"),
    ):
        assert inspect_text_line("seaweedfs", foreign, native)[1]
    assert inspect_text_line(
        "seaweedfs",
        cleanup.replace("/tenant/_staging/version", "/tenantX/_staging/version"),
        native,
    )[1]


def test_iam_retry_only_accepts_exact_wrapper_and_native_unix_socket() -> None:
    native = replace(context("seaweedfs"), seaweed_filer_address="192.0.2.7:8888")
    error = (
        'rpc error: code = Unavailable desc = connection error: desc = "transport: '
        "Error while dialing: dial unix /tmp/seaweedfs-filer-grpc-18888.sock: "
        'connect: no such file or directory"'
    )
    text = sw(
        "retry.go",
        185,
        "retry followIamChanges: err: subscribing filer meta change: "
        "all filers failed, last error: subscribe: " + error,
    )
    assert not inspect_text_line("seaweedfs", text, native)[1]
    for changed in (
        text.replace("18888.sock", "18889.sock"),
        text.replace("followIamChanges", "unreviewed"),
        text + " secret",
    ):
        assert inspect_text_line("seaweedfs", changed, native)[1]
    lock = sw("lock_client.go", 227, "Lost lock s3.leader: " + error)
    assert not inspect_text_line("seaweedfs", lock, native)[1]
    assert inspect_text_line("seaweedfs", lock.replace("s3.leader", "private-lock"), native)[1]


def test_system_sdk_hostname_identity_still_needs_independent_native_hostname() -> None:
    native = replace(NativeMemoryContext(), native_endpoint_addresses=("aaaaaaaaaaaa:7239",))
    value = stopped(WorkerID="temporal-system@aaaaaaaaaaaa")
    assert inspect_sdk_record(value, native) == ("temporal_sdk.worker_stopped", set())
    assert inspect_sdk_record(value, NativeMemoryContext())[1]  # type: ignore[index]


def test_graceful_goaway_debug_bytes_are_one_public_literal() -> None:
    error = (
        'closing transport due to: connection error: desc = "error reading from server: EOF", '
        'received prior goaway: code: NO_ERROR, debug data: "graceful_stop"'
    )
    assert inspect_sdk_record(failed(Error=error), NativeMemoryContext()) == (
        "temporal_sdk.poll_shutdown",
        set(),
    )
    for changed in (error + " secret", error.replace("graceful_stop", "private body")):
        result = inspect_sdk_record(failed(Error=changed), NativeMemoryContext())
        assert result is not None and result[1]


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize(
    "queue",
    [
        "temporal-sys-history-scanner-taskqueue-0",
        "/_sys/default-worker-tq/3",
        "aaaaaaaaaaaa:12345678-1234-4123-8123-123456789012",
    ],
)
def test_matching_system_queues_and_native_go_sticky_queue_are_separate_from_business(
    started: bool,
    queue: str,
) -> None:
    native = replace(context("temporal"), native_endpoint_addresses=("aaaaaaaaaaaa:7239",))
    value = record(
        ("Started" if started else "Stopped") + " physicalTaskQueueManager",
        "service/matching/physical_task_queue_manager.go:" + ("300" if started else "329"),
        component="matching-engine",
        lifecycle="Started" if started else "Stopped",
        backlog="priority",
        cause="Describe" if started else "ShuttingDown",
        **{
            "wf-namespace": "temporal-system",
            "wf-task-queue-name": queue,
            "wf-task-queue-type": "Workflow",
            "worker-version": "_unversioned_",
        },
    )
    result = inspect_server_record(value, native)
    assert result is not None and not result[1]
    for field, changed in (
        ("wf-namespace", "foreign"),
        ("wf-task-queue-name", queue + " secret"),
        ("cause", "private"),
        ("lifecycle", "private"),
    ):
        result = inspect_server_record({**value, field: changed}, native)
        assert result is not None and result[1]


def test_user_data_log_checks_version_timestamp_scope_and_every_field() -> None:
    native = context("temporal")
    value = record(
        "loaded user data from db",
        "service/matching/user_data_manager.go:844",
        component="matching-engine",
        timestamp="1970-01-01T00:00:00.000Z",
        **{
            "user-data-version": 0,
            "wf-namespace": native.temporal_namespace,
            "wf-task-queue-name": native.temporal_task_queues[0],
            "wf-task-queue-type": "Workflow",
        },
    )
    assert inspect_server_record(value, native) == ("temporal.user_data_version", set())
    for field, changed in (
        ("user-data-version", True),
        ("timestamp", "private"),
        ("wf-task-queue-type", {}),
        ("extra", "private"),
        ("wf-namespace", {}),
    ):
        result = inspect_server_record({**value, field: changed}, native)
        assert result is not None and result[1]
    result = inspect_server_record(value, replace(native, temporal_namespace=None))
    assert result is not None and result[1]
