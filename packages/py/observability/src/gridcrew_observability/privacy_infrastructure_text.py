"""Finite public technical text templates for three pinned foundation images.

Input is one original line after the independently verified Docker timestamp.
No log-derived allowlist, arbitrary error text, free paths, or generic hostname
approval is used. The four optional Seaweed fields must be selected by the
protected reader from immutable configuration/native facts, never this output.
"""

from __future__ import annotations

import ipaddress
import json
import re
from datetime import UTC, datetime
from typing import Never, Protocol, cast

from gridcrew_observability.privacy_artifact_staging import MAX_ROWS as MAX_STAGING_KEYS
from gridcrew_observability.privacy_control_object_io import MAX_RECORDS as MAX_CONTROL_RECORDS

# Each physical inventory uses the privacy source member limit. One native SDK
# call can contribute two distinct keys for a copy. Staging and control I/O
# retain their own limits.
MAX_PHYSICAL_KEYS = 1_048_576
MAX_NATIVE_SDK_OPERATIONS = 65_536
MAX_LOG_OBJECT_KEYS = (
    2 * MAX_PHYSICAL_KEYS + 2 * MAX_NATIVE_SDK_OPERATIONS + MAX_CONTROL_RECORDS + MAX_STAGING_KEYS
)


class TextLogContext(Protocol):
    @property
    def image_reference(self) -> str: ...


_PINS = {
    "postgres": "postgres:18.4-bookworm@sha256:"
    "882236b897e39051d2368c5ccc6cda944904723506b2dfc97f2a8f5bc9afa382",
    "keycloak": "quay.io/keycloak/keycloak:26.7.4@sha256:"
    "82a77884f3af238beab1e7afd63b5f530e1b5c0590bd7aa60b40a40463e29b2c",
    "seaweedfs": "ghcr.io/chrislusf/seaweedfs:4.47@sha256:"
    "ce9e796f1fe6f06968f4c04bdaf8f678dad9c8acdfef3d244133d71bfa6bf882",
}

# Dependency versions are from Keycloak26.7.4 pom.xml and Quarkus3.33.3.2 BOM.
PUBLIC_SOURCES = (
    "https://github.com/postgres/postgres/blob/REL_18_4/src/backend/tcop/postgres.c",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/pb/server_address.go",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/cluster/master_client.go#L24",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/s3api/s3api_object_handlers_delete.go#L209",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/filer/empty_folder_cleanup/empty_folder_cleaner.go#L564",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/stats/metrics.go#L1243",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/s3api/auth_credentials_subscribe.go#L70",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/s3api/bucket_size_metrics.go#L23",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/filer/filer_conf.go#L26",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/topology/topology_vacuum.go#L358",
    "https://github.com/postgres/postgres/blob/REL_18_4/src/backend/utils/init/miscinit.c#L1198",
    "https://github.com/smallrye/smallrye-health/blob/4.3.0/implementation/src/main/java/"
    "io/smallrye/health/HealthLogging.java#L22",
    "https://github.com/jbosstm/narayana/blob/7.3.3.Final/ArjunaJTS/integration/src/main/java/"
    "com/arjuna/ats/jbossatx/logging/jbossatxI18NLogger.java#L79",
    "https://github.com/quarkusio/quarkus/blob/3.33.3.2/independent-projects/bootstrap/runner/"
    "src/main/java/io/quarkus/bootstrap/runner/Timing.java#L125",
    "https://github.com/quarkusio/quarkus/blob/3.33.3.2/extensions/smallrye-health/runtime/"
    "src/main/java/io/quarkus/smallrye/health/runtime/ShutdownReadinessCheck.java#L13",
    "https://github.com/eclipse-vertx/vert.x/blob/4.5.31/src/main/java/"
    "io/vertx/core/impl/VertxImpl.java#L201",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/glog/glog.go#L556",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/storage/volume_info.go#L143",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/filer/meta_aggregator.go#L482",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/server/filer_grpc_server_sub_meta.go#L1536",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/pb/filer_pb_tail.go#L99",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/filer/meta_aggregator.go#L378",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/command/server.go#L379",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/pb/grpc_client_server.go#L226",
)

_JAVA = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) INFO +"
    r"\[([a-zA-Z.]+)\] \((Shutdown thread|main|executor-thread-[0-9]{1,7}|"
    r"vert\.x-eventloop-thread-[0-9]{1,7})\) (.*)"
)
_PG = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} UTC) "
    r"\[([1-9][0-9]{0,9})\] LOG:  database system is shut down"
)
_PG_ADMIN_STOP = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} UTC) "
    r"\[([1-9][0-9]{0,9})\] FATAL:  terminating connection due to administrator command"
)
_HEALTH_NAMES = frozenset(
    {
        "Keycloak Initialized",
        "Keycloak database connections async health check",
        "Keycloak cluster health check",
        "Graceful Shutdown",
    }
)
_SW = re.compile(
    r"([IWEF])([0-9]{4}) ([0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}) "
    r"([a-z_][a-z0-9_]*\.go):([0-9]{1,5}) (.*)"
)
_FIXED = {
    ("filer.go", 498): "Gracefully stopping gRPC server",
    ("filer.go", 635): "Gracefully stopping all HTTP servers",
    ("filer_server.go", 355): "Shutting down filer",
    ("filer_deletion.go", 306): "deletion processor shutting down",
    ("volume.go", 481): "volume server has been killed",
    ("volume_server.go", 172): "Stopping volume server...",
    ("volume.go", 554): "graceful stop cluster http server ... ",
    ("volume.go", 559): "graceful stop gRPC ...",
    ("volume_server.go", 182): "Shutting down volume server...",
    ("volume_server.go", 184): "Shut down successfully!",
}
_NUMBER = r"[0-9]{1,19}"
_NUMERIC = {
    (
        "filer.go",
        508,
    ): r"gRPC server graceful stop timed out after [0-9]{1,4}(?:\.[0-9]{1,9})?s, forcing stop",
    (
        "filer_deletion.go",
        515,
    ): rf"retry processor shutting down, {_NUMBER} items remaining in queue",
    ("volume.go", 486): r"stop send heartbeat and wait [0-9]{1,4} seconds until shutdown \.\.\.",
    ("data_node.go", 150): r"Deleting volume id: [0-9]{1,10}",
    ("volume_layout.go", 914): r"Volume [0-9]{1,10} becomes unwritable",
    ("volume_layout.go", 397): r"volume [0-9]{1,10} does not have enough copies",
    ("metrics.go", 1243): r"delete inactive bucket metrics, : [0-9]{1,10}",
}
_VOLUME = re.compile(
    rf"removing volume info: Id:([0-9]{{1,10}}), Size:{_NUMBER}, "
    r"ReplicaPlacement:[0-9]{3}, Collection:([^,]*), Version:[123], "
    rf"Ttl:(?:[0-9]{{1,3}}[mhdwMy])?, FileCount:{_NUMBER}, DeleteCount:{_NUMBER}, "
    rf"DeletedByteCount:{_NUMBER}, ReadOnly:(?:true|false), ModifiedAtSecond:{_NUMBER} from (.+)"
)
_I32 = r"-?[0-9]{1,10}"
_GO_TIME = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.([0-9]{1,9}))? \+0000 UTC")
# Only closed, body-free shutdown errors. No %v/description wildcard is approved.
_ERRORS = frozenset(
    {
        "EOF",
        "context canceled",
        "context deadline exceeded",
        "http: Server closed",
        "grpc: the server has been stopped",
        "rpc error: code = Canceled desc = context canceled",
        "rpc error: code = DeadlineExceeded desc = context deadline exceeded",
        "rpc error: code = Unavailable desc = error reading from server: EOF",
        "rpc error: code = Unavailable desc = transport is closing",
    }
)
_GOAWAY_EOF = (
    "rpc error: code = Unavailable desc = closing transport due to: "
    'connection error: desc = "error reading from server: EOF", received prior goaway: '
    "code: NO_ERROR"
)


def _date(value: str, pattern: str) -> bool:
    try:
        datetime.strptime(value, pattern)
    except ValueError:
        return False
    return True


def _pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def _invalid_constant(_: str) -> Never:
    raise ValueError("nonfinite_number")


def _health(raw: str) -> bool:
    try:
        value = cast(
            object, json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
        )
    except (ValueError, RecursionError):
        return False
    if (
        not isinstance(value, dict)
        or set(value) != {"status", "checks"}
        or value["status"] != "DOWN"
    ):
        return False
    checks = value["checks"]
    if not isinstance(checks, list) or not 1 <= len(checks) <= 4:
        return False
    names: set[str] = set()
    down = False
    for check in checks:
        if (
            not isinstance(check, dict)
            or not {"name", "status"} <= set(check)
            or not set(check) <= {"name", "status", "data"}
            or not isinstance(check["name"], str)
            or check["name"] not in _HEALTH_NAMES
            or check["name"] in names
            or check["status"] not in ("UP", "DOWN")
        ):
            return False
        names.add(check["name"])
        down = down or check["status"] == "DOWN"
        if "data" in check:
            data = check["data"]
            if (
                check["name"]
                not in {
                    "Keycloak database connections async health check",
                    "Keycloak cluster health check",
                }
                or check["status"] != "DOWN"
                or not isinstance(data, dict)
                or set(data) != {"Failing since"}
                or not isinstance(data["Failing since"], str)
                or not _date(data["Failing since"], "%Y-%m-%d %H:%M:%S,%f")
            ):
                return False
    return down


def _keycloak(text: str) -> tuple[str, set[str]]:
    match = _JAVA.fullmatch(text)
    if not match or not _date(match[1], "%Y-%m-%d %H:%M:%S,%f"):
        return "keycloak.text", {"keycloak_text_header_unreviewed"}
    logger, thread, body = match[2], match[3], match[4]
    if (
        thread != "main"
        and logger == "io.smallrye.health"
        and body.startswith("SRHCK01001: Reporting health down status: ")
    ):
        if _health(body.removeprefix("SRHCK01001: Reporting health down status: ")):
            return "keycloak.health_down", set()
        return "keycloak.health_down", {"keycloak_health_down_fields_unreviewed"}
    if (
        logger == "com.arjuna.ats.jbossatx"
        and thread in {"Shutdown thread", "main"}
        and body == "ARJUNA032014: Stopping transaction recovery manager"
    ):
        return "keycloak.recovery_shutdown", set()
    if (
        logger == "io.quarkus"
        and thread in {"Shutdown thread", "main"}
        and re.fullmatch(r"Keycloak stopped in [0-9]{1,9}\.[0-9]{3}s", body)
    ):
        return "keycloak.application_shutdown", set()
    return "keycloak.text", {"keycloak_text_template_unreviewed"}


def _field(context: TextLogContext, name: str) -> str | None:
    value = getattr(context, name, None)
    return value if isinstance(value, str) else None


def _address(value: str) -> tuple[str, int] | None:
    match = re.fullmatch(r"(\[[0-9a-fA-F:]+\]|[a-zA-Z0-9_.-]+):([0-9]{1,5})", value)
    if not match or not 1 <= int(match[2]) <= 65535:
        return None
    host = match[1]
    if host.startswith("["):
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return None
    elif re.fullmatch(r"[0-9.]+", host):
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            return None
    elif not all(
        re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
        for part in host.split(".")
    ):
        return None
    return host, int(match[2])


def _bound_address(
    value: str, context: TextLogContext, role: str | None = None, *, peer: bool = False
) -> bool:
    actual = _address(value)
    if actual is None:
        return False
    for name in (role,) if role else ("master", "filer", "volume"):
        expected = _field(context, "seaweed_" + name + "_address")
        aliases = getattr(context, "seaweed_" + name + "_addresses", ())
        if type(aliases) is not tuple or len(aliases) > 32:
            return False
        for endpoint in (expected, *aliases):
            native = _address(endpoint) if isinstance(endpoint, str) else None
            if (
                native
                and actual[0] == native[0]
                and (peer or actual[1] == native[1] or actual[1] == native[1] + 10000)
            ):
                return True
    return False


def _master_client(value: str, context: TextLogContext) -> bool:
    match = re.fullmatch(r"\.(master|filer|s3|volume)@(.+)", value)
    return bool(match and _bound_server_address(match[2], context, match[1]))


def _bound_server_address(value: str, context: TextLogContext, role: str) -> bool:
    """pb.ServerAddress is HTTP host:port with an optional explicit .gRPCport."""
    match = re.fullmatch(r"(.+:[0-9]{1,5})(?:\.([0-9]{1,5}))?", value)
    if not match or not _bound_address(match[1], context, role):
        return False
    address = _address(match[1])
    return bool(address and (match[2] is None or int(match[2]) == address[1] + 10000))


def _filer_client(value: str, context: TextLogContext) -> bool:
    # The in-process Unix gRPC peer has the Go UnixAddr literal "@".
    if value.endswith("@@"):
        client = value[:-2]
        if client == "s3":
            return _field(context, "seaweed_filer_address") is not None
        return client.startswith("filer:") and _bound_server_address(
            client.removeprefix("filer:"), context, "filer"
        )
    match = re.fullmatch(r"filer:([^@]+)@([^@]+)", value)
    return bool(
        match
        and _bound_server_address(match[1], context, "filer")
        and _bound_address(match[2], context, peer=True)
    )


def _closed_error(value: str) -> bool:
    # gRPC1.85.0-dev transport.go:696, http2_client.go:1083/1473-1475,
    # and server.go:1727. Debug bytes are not a free string field.
    return value in _ERRORS or value in {_GOAWAY_EOF, _GOAWAY_EOF + ', debug data: "graceful_stop"'}


def _error_gaps(value: str, context: TextLogContext) -> set[str]:
    if _closed_error(value):
        return set()
    local = re.fullmatch(
        r"rpc error: code = Unavailable desc = connection error: desc = "
        r'"transport: Error while dialing: dial unix /tmp/seaweedfs-filer-grpc-'
        r'([1-9][0-9]{0,4})\.sock: connect: no such file or directory"',
        value,
    )
    if local:
        endpoint = _field(context, "seaweed_filer_address")
        address = _address(endpoint) if endpoint is not None else None
        return (
            set()
            if address and int(local[1]) == address[1] + 10000
            else {"seaweed_filer_grpc_socket_not_native_bound"}
        )
    # Go1.26 net.OpError.Error + Linux ECONNREFUSED and the pinned gRPC
    # connectionError format. Only the original bound endpoint can vary.
    match = re.fullmatch(
        r"rpc error: code = Unavailable desc = connection error: desc = "
        r'"transport: Error while dialing: dial tcp(?:4|6)? (\S+): connect: connection refused"',
        value,
    )
    if match:
        return (
            set()
            if _bound_address(match[1], context)
            else {"seaweed_rpc_endpoint_not_native_bound"}
        )
    return {"seaweed_rpc_error_template_unreviewed"}


def _peer_signature_error_gaps(value: str, peer: str, context: TextLogContext) -> set[str]:
    # Only meta_aggregator.go:378's readFilerStoreSignature failure wrapper.
    # command/server.go:379-381 fixes this in-process filer socket's name and
    # default gRPC port. Custom ports/paths are not inferred from a log record.
    match = re.fullmatch(
        r"connecting to peer filer (\S+): rpc error: code = Unavailable desc = "
        r'connection error: desc = "transport: Error while dialing: dial unix '
        r"/tmp/seaweedfs-filer-grpc-([1-9][0-9]{0,4})\.sock: "
        r'connect: no such file or directory"',
        value,
    )
    if not match:
        return _error_gaps(value, context)
    gaps = set()
    if match[1] != peer:
        gaps.add("seaweed_filer_error_peer_mismatch")
    actual = _address(peer)
    aliases = getattr(context, "seaweed_filer_addresses", ())
    expected = _field(context, "seaweed_filer_address")
    if type(aliases) is not tuple or len(aliases) > 32:
        aliases = ()
        expected = None
    bound = actual is not None and any(
        isinstance(endpoint, str) and _address(endpoint) == actual
        for endpoint in (expected, *aliases)
    )
    if not bound:
        gaps.add("seaweed_filer_address_not_native_bound")
    if actual is None or not 1 <= int(match[2]) <= 65535 or int(match[2]) != actual[1] + 10000:
        gaps.add("seaweed_filer_grpc_socket_not_native_bound")
    return gaps


def _subscription_prefix(value: str, context: TextLogContext) -> bool:
    collection = _field(context, "seaweed_collection")
    return value in {"", "/", "/buckets", "/etc/"} or (
        collection is not None and "/" not in collection and value == "/buckets/" + collection
    )


def _object_keys(context: TextLogContext) -> tuple[str, ...]:
    keys = getattr(context, "seaweed_object_keys", ())
    return keys if type(keys) is tuple and len(keys) <= MAX_LOG_OBJECT_KEYS else ()


def _cleanup_path(folder: str, trigger: str, context: TextLogContext) -> bool:
    bucket = _field(context, "seaweed_collection")
    if not bucket or "/" in bucket:
        return False
    prefix = "/buckets/" + bucket + "/"
    return any(
        isinstance(key, str)
        and (prefix + key).startswith(folder + "/")
        and folder.startswith(prefix)
        # A directory deletion can enqueue its parent with that directory's
        # name. Both that direct child and the original file remain bound to
        # this same independently observed key; no log-derived name is added.
        and trigger in {key.rsplit("/", 1)[-1], (prefix + key)[len(folder) + 1 :].split("/", 1)[0]}
        for key in _object_keys(context)
    )


def _go_time(text: str, ns: str) -> bool:
    match = _GO_TIME.fullmatch(text)
    if not match or not re.fullmatch(r"[0-9]{1,19}", ns):
        return False
    number = int(ns)
    try:
        expected = datetime.fromtimestamp(number // 1000000000, UTC).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return False
    return match[1] == expected and (match[2] or "") == f"{number % 1000000000:09d}".rstrip("0")


def _seaweed(text: str, context: TextLogContext) -> tuple[str, set[str]]:
    header = _SW.fullmatch(text)
    if not header or not _date("2000" + header[2] + " " + header[3], "%Y%m%d %H:%M:%S.%f"):
        return "seaweedfs.text", {"seaweed_text_header_unreviewed"}
    severity, site, body = header[1], (header[4], int(header[5])), header[6]
    if severity == "W" and site == ("topology_vacuum.go", 358):
        volume = re.fullmatch(r"skip vacuuming: not enough copies for volume:([0-9]{1,10})", body)
        if volume and int(volume[1]) <= 4_294_967_295:
            return "seaweedfs.vacuum_skipped_insufficient_copies", set()
    if severity == "I" and _FIXED.get(site) == body:
        return "seaweedfs.shutdown_literal", set()
    if severity == "I" and site in _NUMERIC and re.fullmatch(_NUMERIC[site], body):
        return "seaweedfs.shutdown_numeric", set()
    if (
        site == ("filer.go", 623)
        and severity == "E"
        and body == "Filer Fail to serve: http: Server closed"
    ):
        return "seaweedfs.http_closed", set()
    if severity != "I":
        return "seaweedfs.text", {"seaweed_text_level_or_template_unreviewed"}
    if site == ("master_client.go", 24) and re.fullmatch(
        r"the cluster has [0-9]{1,10} filers?", body
    ):
        return "seaweedfs.cluster_filer_count", set()
    if site == ("lock_client.go", 227):
        value = re.fullmatch(r"Lost lock s3\.leader: (.+)", body)
        if value:
            return "seaweedfs.s3_metrics_lock_closed", _error_gaps(value[1], context)
    if site == ("s3api_object_handlers_delete.go", 209):
        value = re.fullmatch(r"DeleteObjectHandler (\S+) (\S+)", body)
        if value:
            gaps = set()
            if value[1] != _field(context, "seaweed_collection"):
                gaps.add("seaweed_collection_not_native_bound")
            if value[2] not in _object_keys(context):
                gaps.add("seaweed_object_key_not_native_bound")
            return "seaweedfs.object_delete", gaps
    if site == ("empty_folder_cleaner.go", 564):
        value = re.fullmatch(
            r"EmptyFolderCleaner: deleting empty folder (\S+) \(triggered by (\S+)\)", body
        )
        if value:
            return "seaweedfs.empty_folder_delete", set() if _cleanup_path(
                value[1], value[2], context
            ) else {"seaweed_cleanup_path_not_native_bound"}
    if site == ("metrics.go", 1243):
        value = re.fullmatch(r"delete inactive bucket metrics, (\S+): [0-9]{1,10}", body)
        if value:
            return "seaweedfs.inactive_bucket_metrics", set() if value[1] == _field(
                context, "seaweed_collection"
            ) else {"seaweed_collection_not_native_bound"}
    if site == ("topology.go", 569):
        value = _VOLUME.fullmatch(body)
        if value:
            gaps = set()
            if value[2] and value[2] != _field(context, "seaweed_collection"):
                gaps.add("seaweed_collection_not_native_bound")
            if not _bound_address(value[3], context, "volume"):
                gaps.add("seaweed_volume_address_not_native_bound")
            return "seaweedfs.volume_info", gaps
        return "seaweedfs.volume_info", {"seaweed_volume_info_fields_unreviewed"}
    if site == ("master_grpc_server.go", 131):
        value = re.fullmatch(r"unregister disconnected volume server (.+)", body)
        if value:
            return "seaweedfs.volume_disconnect", set() if _bound_address(
                value[1], context, "volume"
            ) else {"seaweed_volume_address_not_native_bound"}
    if site == ("master_grpc_server.go", 84):
        value = re.fullmatch(r"remove volume server (.+), online volume server: map\[\]", body)
        if value:
            return "seaweedfs.volume_disconnect", set() if _bound_address(
                value[1], context, "volume"
            ) else {"seaweed_volume_address_not_native_bound"}
    if site == ("node.go", 543):
        value = re.fullmatch(r"topo:DefaultDataCenter:DefaultRack removes (.+)", body)
        if value:
            return "seaweedfs.node_remove", set() if _bound_address(
                value[1], context, "volume"
            ) else {"seaweed_volume_address_not_native_bound"}
    if site == ("meta_aggregator.go", 335):
        value = re.fullmatch(
            r"loopSubscribeToOneFiler read (.+) start from (.+) ([0-9]{1,19})", body
        )
        if value and _go_time(value[2], value[3]):
            return "seaweedfs.metadata_cursor", set() if _bound_address(
                value[1], context, "filer"
            ) else {"seaweed_filer_address_not_native_bound"}
    if site in {("meta_aggregator.go", 351), ("meta_aggregator.go", 517)}:
        pattern = (
            r"subscribing remote (.+) meta change: (.+)"
            if site[1] == 351
            else r"SubscribeLocalMetadata stream (\S+): (.+)"
        )
        value = re.fullmatch(pattern, body)
        if value:
            gaps = set()
            if not _bound_address(value[1], context, "filer"):
                gaps.add("seaweed_filer_address_not_native_bound")
            gaps.update(
                _peer_signature_error_gaps(value[2], value[1], context)
                if site[1] == 351
                else _error_gaps(value[2], context)
            )
            return "seaweedfs.metadata_stream_closed", gaps
    if site in {("filer_grpc_server_sub_meta.go", 968), ("filer_grpc_server_sub_meta.go", 1562)}:
        pattern = (
            rf"disconnect (\S+) local subscriber (\S*) clientId:({_I32})"
            if site[1] == 968
            else rf"- local listener (.+) clientId ({_I32}) clientEpoch ({_I32})"
        )
        value = re.fullmatch(pattern, body)
        if value:
            numeric = value.groups()[2:] if site[1] == 968 else value.groups()[1:]
            if not all(-2147483648 <= int(part) <= 2147483647 for part in numeric):
                return "seaweedfs.local_listener_closed", {"seaweed_listener_integer_out_of_bounds"}
            gaps = set()
            if not _filer_client(value[1], context):
                gaps.add("seaweed_listener_identity_not_native_bound")
            if site[1] == 968 and not _subscription_prefix(value[2], context):
                gaps.add("seaweed_subscription_prefix_not_native_bound")
            return "seaweedfs.local_listener_closed", gaps
    if site == ("master_grpc_server.go", 613):
        value = re.fullmatch(r"- client (.+)", body)
        if value:
            return "seaweedfs.master_client_closed", set() if _master_client(
                value[1], context
            ) else {"seaweed_client_identity_not_native_bound"}
    if site == ("master_grpc_server.go", 516):
        value = re.fullmatch(r"=> client (\S+): (.+)", body)
        if value:
            gaps = set()
            if not _master_client(value[1], context):
                gaps.add("seaweed_client_identity_not_native_bound")
            gaps.update(_error_gaps(value[2], context))
            return "seaweedfs.master_client_closed", gaps
    if site == ("masterclient.go", 292):
        value = re.fullmatch(
            r"\.(master|filer|s3|volume) masterClient failed to receive from (\S+): (.+)", body
        )
        if value:
            gaps = set()
            if not _bound_address(value[2], context, "master"):
                gaps.add("seaweed_master_address_not_native_bound")
            gaps.update(_error_gaps(value[3], context))
            return "seaweedfs.master_receive_closed", gaps
    if site == ("retry.go", 185):
        # weed/pb/filer_pb_tail.go:99 supplies this fixed name to RetryUntil.
        value = re.fullmatch(r"retry followMetaUpdates: err: (.+)", body)
        if value:
            return "seaweedfs.metadata_retry_closed", _error_gaps(value[1], context)
        value = re.fullmatch(
            r"retry followIamChanges: err: subscribing filer meta change: "
            r"(?:all filers failed, last error: subscribe: )?(.+)",
            body,
        )
        if value:
            return "seaweedfs.iam_subscription_closed", _error_gaps(value[1], context)
        return "seaweedfs.metadata_retry_closed", {
            "seaweed_retry_name_and_error_template_unreviewed"
        }
    return "seaweedfs.text", {"seaweed_text_template_unreviewed"}


def inspect_text_line(service: str, text: str, context: TextLogContext) -> tuple[str, set[str]]:
    """Content-template checks only. No source/window/privacy permit is returned."""
    if context.image_reference != _PINS.get(service) or not text or len(text.encode()) > 65536:
        return "infrastructure.text", {"infrastructure_text_profile_unavailable"}
    if any(ord(char) < 32 for char in text):
        return "infrastructure.text", {"infrastructure_text_control_or_multiline_unreviewed"}
    if service == "postgres":
        value = _PG.fullmatch(text)
        if value and _date(value[1], "%Y-%m-%d %H:%M:%S.%f UTC"):
            return "postgres.shutdown_complete", set()
        value = _PG_ADMIN_STOP.fullmatch(text)
        if value and _date(value[1], "%Y-%m-%d %H:%M:%S.%f UTC"):
            return "postgres.admin_connection_stop", set()
        return "postgres.text", {"postgres_text_template_unreviewed"}
    if service == "keycloak":
        return _keycloak(text)
    if service == "seaweedfs":
        return _seaweed(text, context)
    return "infrastructure.text", {"infrastructure_text_profile_unavailable"}
