"""Explicit synthetic records for fixed public templates, never native evidence."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

import pytest
from gridcrew_observability.privacy_infrastructure_text import _PINS, inspect_text_line


@dataclass(frozen=True)
class Context:
    image_reference: str = _PINS["seaweedfs"]
    seaweed_master_address: str | None = "192.0.2.10:9333"
    seaweed_filer_address: str | None = "192.0.2.10:8888"
    seaweed_volume_address: str | None = "192.0.2.10:8080"
    seaweed_collection: str | None = "synthetic-bucket"


def sw(file: str, number: int, body: str, severity: str = "I") -> str:
    return f"{severity}1102 01:02:03.123456 {file}:{number} {body}"


def test_seaweed_vacuum_warning_accepts_only_its_fixed_volume_id_message() -> None:
    message = "skip vacuuming: not enough copies for volume:"
    text = sw("topology_vacuum.go", 358, message + "42", "W")
    assert inspect_text_line("seaweedfs", text, Context()) == (
        "seaweedfs.vacuum_skipped_insufficient_copies",
        set(),
    )
    for unexpected in (
        text + " private value",
        sw("topology_vacuum.go", 358, message + "4294967296", "W"),
        sw("topology_vacuum.go", 359, message + "42", "W"),
        sw("topology_vacuum.go", 358, message + "42", "I"),
    ):
        assert inspect_text_line("seaweedfs", unexpected, Context())[1]


@pytest.mark.parametrize(
    ("file", "number", "body"),
    [
        ("filer.go", 498, "Gracefully stopping gRPC server"),
        ("filer.go", 508, "gRPC server graceful stop timed out after 10s, forcing stop"),
        ("filer.go", 635, "Gracefully stopping all HTTP servers"),
        ("filer_server.go", 355, "Shutting down filer"),
        ("filer_deletion.go", 306, "deletion processor shutting down"),
        ("filer_deletion.go", 515, "retry processor shutting down, 0 items remaining in queue"),
        ("volume.go", 481, "volume server has been killed"),
        ("volume.go", 486, "stop send heartbeat and wait 10 seconds until shutdown ..."),
        ("volume.go", 554, "graceful stop cluster http server ... "),
        ("volume.go", 559, "graceful stop gRPC ..."),
        ("volume_server.go", 172, "Stopping volume server..."),
        ("volume_server.go", 182, "Shutting down volume server..."),
        ("volume_server.go", 184, "Shut down successfully!"),
        ("data_node.go", 150, "Deleting volume id: 7"),
        ("volume_layout.go", 914, "Volume 7 becomes unwritable"),
        ("volume_layout.go", 397, "volume 7 does not have enough copies"),
    ],
)
def test_seaweed_source_site_and_all_fixed_or_numeric_fields(
    file: str, number: int, body: str
) -> None:
    text = sw(file, number, body)
    assert inspect_text_line("seaweedfs", text, Context())[1] == set()
    assert inspect_text_line("seaweedfs", text + " synthetic business data", Context())[1]
    assert inspect_text_line("seaweedfs", sw(file, 9999, body), Context())[1]


def volume(collection: str = "synthetic-bucket") -> str:
    return (
        "removing volume info: Id:7, Size:120, ReplicaPlacement:000, Collection:"
        + collection
        + ", Version:3, Ttl:, FileCount:1, DeleteCount:0, DeletedByteCount:0, "
        "ReadOnly:false, ModifiedAtSecond:1793581200 from 192.0.2.10:8080"
    )


def test_volume_full_field_inventory_collection_and_endpoint_current_native_binding() -> None:
    text = sw("topology.go", 569, volume())
    assert inspect_text_line("seaweedfs", text, Context())[1] == set()
    for bad in (
        volume("foreign-bucket"),
        volume() + ", RemoteStorageName:arbitrary",
        volume().replace("192.0.2.10:8080", "192.0.2.99:8080"),
        volume().replace("Size:120", "Size:private"),
        volume().replace("ReadOnly:false", "ReadOnly:customer"),
    ):
        assert inspect_text_line("seaweedfs", sw("topology.go", 569, bad), Context())[1]
    assert inspect_text_line("seaweedfs", text, replace(Context(), seaweed_collection=None))[1]
    assert inspect_text_line("seaweedfs", text, replace(Context(), seaweed_volume_address=None))[1]


@pytest.mark.parametrize(
    ("file", "number", "body"),
    [
        ("master_grpc_server.go", 131, "unregister disconnected volume server 192.0.2.10:8080"),
        (
            "master_grpc_server.go",
            84,
            "remove volume server 192.0.2.10:8080, online volume server: map[]",
        ),
        ("node.go", 543, "topo:DefaultDataCenter:DefaultRack removes 192.0.2.10:8080"),
        (
            "meta_aggregator.go",
            335,
            "loopSubscribeToOneFiler read 192.0.2.10:8888 start from "
            "1970-01-01 00:00:00.000000001 +0000 UTC 1",
        ),
        (
            "meta_aggregator.go",
            351,
            "subscribing remote 192.0.2.10:8888 meta change: rpc error: code = "
            "Canceled desc = context canceled",
        ),
        ("meta_aggregator.go", 517, "SubscribeLocalMetadata stream 192.0.2.10:8888: EOF"),
        (
            "filer_grpc_server_sub_meta.go",
            968,
            "disconnect filer:192.0.2.10:8888@192.0.2.10:45000 local subscriber / clientId:1",
        ),
        (
            "filer_grpc_server_sub_meta.go",
            1562,
            "- local listener filer:192.0.2.10:8888@192.0.2.10:45000 clientId 1 clientEpoch 2",
        ),
        ("master_grpc_server.go", 613, "- client .filer@192.0.2.10:8888"),
        ("master_grpc_server.go", 516, "=> client .filer@192.0.2.10:8888: EOF"),
        ("masterclient.go", 292, ".s3 masterClient failed to receive from 192.0.2.10:9333: EOF"),
    ],
)
def test_endpoint_client_and_cursor_templates_require_original_typed_bindings(
    file: str, number: int, body: str
) -> None:
    assert inspect_text_line("seaweedfs", sw(file, number, body), Context())[1] == set()
    assert inspect_text_line(
        "seaweedfs", sw(file, number, body.replace("192.0.2.10", "192.0.2.99")), Context()
    )[1]


def test_no_arbitrary_rpc_error_path_client_namespace_or_cursor_payload() -> None:
    for file, number, body in (
        (
            "meta_aggregator.go",
            517,
            "SubscribeLocalMetadata stream 192.0.2.10:8888: rpc error: code = "
            "Unknown desc = synthetic private body",
        ),
        (
            "filer_grpc_server_sub_meta.go",
            968,
            "disconnect filer:192.0.2.10:8888@192.0.2.10:45000 local "
            "subscriber /private clientId:1",
        ),
        (
            "filer_grpc_server_sub_meta.go",
            1562,
            "- local listener filer:192.0.2.10:8888@192.0.2.10:45000 clientId "
            "9999999999 clientEpoch 2",
        ),
        ("master_grpc_server.go", 613, "- client arbitrary@192.0.2.10:8888"),
        (
            "meta_aggregator.go",
            335,
            "loopSubscribeToOneFiler read 192.0.2.10:8888 start from "
            "1970-01-01 00:00:00.000000002 +0000 UTC 1",
        ),
        ("retry.go", 185, "retry arbitrary: err: EOF"),
    ):
        assert inspect_text_line("seaweedfs", sw(file, number, body), Context())[1]


def java(logger: str, body: str, thread: str = "Shutdown thread") -> str:
    return f"2026-11-02 01:02:03,123 INFO  [{logger}] ({thread}) {body}"


@pytest.mark.parametrize("thread", ["Shutdown thread", "main"])
def test_keycloak_public_shutdown_messages_and_bounded_numeric_duration(thread: str) -> None:
    context = Context(image_reference=_PINS["keycloak"])
    for text in (
        java(
            "com.arjuna.ats.jbossatx", "ARJUNA032014: Stopping transaction recovery manager", thread
        ),
        java("io.quarkus", "Keycloak stopped in 0.019s", thread),
    ):
        assert inspect_text_line("keycloak", text, context)[1] == set()
        assert inspect_text_line("keycloak", text + " password=synthetic", context)[1]
        assert inspect_text_line(
            "keycloak", text.replace(f"({thread})", "(arbitrary-body)"), context
        )[1]


def test_main_thread_is_not_a_generic_keycloak_header_allowance() -> None:
    context = Context(image_reference=_PINS["keycloak"])
    for logger, body in (
        ("io.quarkus", "Keycloak stopped in 0.019s synthetic private body"),
        ("io.quarkus", "ARJUNA032014: Stopping transaction recovery manager"),
        ("com.arjuna.ats.jbossatx", "Keycloak stopped in 0.019s"),
        (
            "io.smallrye.health",
            "SRHCK01001: Reporting health down status: "
            '{"status":"DOWN","checks":[{"name":"Keycloak Initialized","status":"DOWN"}]}',
        ),
    ):
        assert inspect_text_line("keycloak", java(logger, body, "main"), context)[1]


def health(checks: object) -> str:
    return java(
        "io.smallrye.health",
        "SRHCK01001: Reporting health down status: "
        + json.dumps({"status": "DOWN", "checks": checks}),
        "executor-thread-2",
    )


def test_health_json_full_structure_names_status_and_timestamp_only_data() -> None:
    context = Context(image_reference=_PINS["keycloak"])
    checks = [
        {"name": "Keycloak Initialized", "status": "DOWN"},
        {
            "name": "Keycloak database connections async health check",
            "status": "DOWN",
            "data": {"Failing since": "2026-11-02 01:02:03,123"},
        },
    ]
    assert inspect_text_line("keycloak", health(checks), context)[1] == set()
    for bad in (
        [{"name": "customer", "status": "DOWN"}],
        [
            {
                "name": "Keycloak Initialized",
                "status": "DOWN",
                "data": {"body": "synthetic private text"},
            }
        ],
        [{"name": "Keycloak Initialized", "status": "UP"}],
        [*checks, checks[0]],
    ):
        assert inspect_text_line("keycloak", health(bad), context)[1]
    assert inspect_text_line(
        "keycloak",
        health(checks).replace('"status": "DOWN"', '"status": "DOWN", "extra":"private"', 1),
        context,
    )[1]


def test_postgres_missing_fixed_shutdown_message_and_exact_header() -> None:
    context = Context(image_reference=_PINS["postgres"])
    text = "2026-11-02 01:02:03.123 UTC [1] LOG:  database system is shut down"
    assert inspect_text_line("postgres", text, context)[1] == set()
    for bad in (
        text + " private body",
        text.replace("11-02", "99-02"),
        text.replace("LOG:", "ERROR:"),
    ):
        assert inspect_text_line("postgres", bad, context)[1]


def test_no_generic_text_empty_control_or_wrong_image_qualification() -> None:
    for text in (
        "",
        "unknown synthetic text",
        "I1102 01:02:03.123456 volume_server.go:184] Shut down successfully!",
        "a\nb",
    ):
        assert inspect_text_line("seaweedfs", text, Context())[1]
    assert inspect_text_line(
        "seaweedfs",
        sw("volume_server.go", 184, "Shut down successfully!"),
        Context(image_reference="untrusted:latest"),
    )[1]


def test_public_vertx_health_thread_and_no_free_goaway_debug_bytes() -> None:
    context = Context(image_reference=_PINS["keycloak"])
    body = health([{"name": "Keycloak Initialized", "status": "DOWN"}])
    assert (
        inspect_text_line(
            "keycloak", body.replace("executor-thread-2", "vert.x-eventloop-thread-0"), context
        )[1]
        == set()
    )
    closed = (
        "SubscribeLocalMetadata stream 192.0.2.10:8888: rpc error: code = Unavailable "
        "desc = closing transport due to: connection error: "
        'desc = "error reading from server: EOF", '
        'received prior goaway: code: NO_ERROR, debug data: "graceful_stop"'
    )
    assert (
        inspect_text_line("seaweedfs", sw("meta_aggregator.go", 517, closed), Context())[1] == set()
    )
    assert inspect_text_line(
        "seaweedfs",
        sw("meta_aggregator.go", 517, closed.replace("graceful_stop", "private body")),
        Context(),
    )[1]
    empty_path = "disconnect filer:192.0.2.10:8888@192.0.2.10:45000 local subscriber  clientId:1"
    assert (
        inspect_text_line(
            "seaweedfs", sw("filer_grpc_server_sub_meta.go", 968, empty_path), Context()
        )[1]
        == set()
    )
    assert (
        inspect_text_line(
            "seaweedfs",
            sw("retry.go", 185, "retry followMetaUpdates: err: " + closed.split(": ", 1)[1]),
            Context(),
        )[1]
        == set()
    )


def test_graceful_shutdown_health_source_and_bound_refused_connection() -> None:
    context = Context(image_reference=_PINS["keycloak"])
    checks: list[dict[str, object]] = [{"name": "Graceful Shutdown", "status": "DOWN"}]
    assert inspect_text_line("keycloak", health(checks), context)[1] == set()
    checks[0]["data"] = {"Failing since": "2026-11-02 01:02:03,123"}
    assert inspect_text_line("keycloak", health(checks), context)[1]
    error = (
        "rpc error: code = Unavailable desc = connection error: desc = "
        '"transport: Error while dialing: dial tcp '
        '192.0.2.10:18888: connect: connection refused"'
    )
    text = sw("retry.go", 185, "retry followMetaUpdates: err: " + error)
    assert inspect_text_line("seaweedfs", text, Context())[1] == set()
    assert inspect_text_line("seaweedfs", text.replace("192.0.2.10", "localhost"), Context())[1]
    assert inspect_text_line("seaweedfs", text + " private body", Context())[1]
    prefix = "disconnect filer:192.0.2.10:8888@192.0.2.10:45000 local subscriber "
    assert (
        inspect_text_line(
            "seaweedfs",
            sw("filer_grpc_server_sub_meta.go", 968, prefix + "/buckets clientId:1"),
            Context(),
        )[1]
        == set()
    )


def test_exact_native_network_aliases_do_not_approve_arbitrary_role_endpoints() -> None:
    from gridcrew_observability.privacy_infrastructure_logs import (
        IMAGE_PROFILES,
        InfrastructureLogContext,
    )

    context = InfrastructureLogContext(
        IMAGE_PROFILES["seaweedfs"],
        "a" * 64,
        "2026-11-02T01:00:00Z",
        seaweed_collection="synthetic-bucket",
        seaweed_volume_addresses=("synthetic-seaweed:8080",),
    )
    text = sw("topology.go", 569, volume().replace("192.0.2.10:8080", "synthetic-seaweed:8080"))
    assert not inspect_text_line("seaweedfs", text, context)[1]
    assert inspect_text_line(
        "seaweedfs", text.replace("synthetic-seaweed", "other-seaweed"), context
    )[1]


def filer_socket_error(peer: str = "192.0.2.10:8888", socket_port: int = 18888) -> str:
    return (
        "connecting to peer filer "
        + peer
        + ": rpc error: code = Unavailable desc = connection error: desc = "
        '"transport: Error while dialing: dial unix /tmp/seaweedfs-filer-grpc-'
        + str(socket_port)
        + '.sock: connect: no such file or directory"'
    )


def peer_signature_failure(error: str) -> str:
    return sw("meta_aggregator.go", 351, "subscribing remote 192.0.2.10:8888 meta change: " + error)


def test_public_filer_signature_socket_error_requires_same_peer_and_native_http_port() -> None:
    # Synthetic composition of server.go:379-381, meta_aggregator.go:378,
    # grpc_client_server.go:226-229 and the fixed Go/gRPC ENOENT format.
    text = peer_signature_failure(filer_socket_error())
    assert inspect_text_line("seaweedfs", text, Context()) == (
        "seaweedfs.metadata_stream_closed",
        set(),
    )
    assert inspect_text_line("seaweedfs", text, replace(Context(), seaweed_filer_address=None))[
        1
    ] == {"seaweed_filer_address_not_native_bound"}
    # An already-offset gRPC endpoint does not prove the original HTTP port.
    assert inspect_text_line(
        "seaweedfs", text, replace(Context(), seaweed_filer_address="192.0.2.10:18888")
    )[1]


@pytest.mark.parametrize(
    "error",
    [
        filer_socket_error("192.0.2.99:8888"),
        filer_socket_error(socket_port=18889),
        filer_socket_error(socket_port=65536),
        filer_socket_error().replace(
            "dial unix /tmp/seaweedfs-filer-grpc-", "dial unix /private/synthetic-"
        ),
        filer_socket_error().replace("filer-grpc-", "master-grpc-"),
        filer_socket_error().replace("connecting to peer filer", "unreviewed wrapper"),
        filer_socket_error().replace("Unavailable", "Unknown"),
        filer_socket_error().replace("no such file or directory", "synthetic private body"),
        filer_socket_error() + " synthetic private body",
        filer_socket_error() + " password=example-forbidden-value",
    ],
)
def test_filer_signature_socket_error_does_not_approve_free_error_or_path(error: str) -> None:
    assert inspect_text_line("seaweedfs", peer_signature_failure(error), Context())[1]


def test_filer_socket_wrapper_is_not_a_generic_rpc_or_retry_allowlist() -> None:
    for file, number, body in (
        ("meta_aggregator.go", 517, "SubscribeLocalMetadata stream 192.0.2.10:8888: "),
        ("retry.go", 185, "retry followMetaUpdates: err: "),
    ):
        assert inspect_text_line(
            "seaweedfs", sw(file, number, body + filer_socket_error()), Context()
        )[1]
