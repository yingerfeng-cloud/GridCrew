"""Finite pinned-image log semantics; source completeness is always an upper-layer proof.

The context is constructed by the protected source reader from the source plan and
native inventory, never from a public request. There is deliberately no general
``allowed_strings`` argument. Matching a public message does not approve its tags,
errors, stack, or the completeness/authority of the supplied byte stream.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Never, cast

from gridcrew_observability.privacy_infrastructure_text import (
    PUBLIC_SOURCES as TEXT_METADATA_SOURCES,
)
from gridcrew_observability.privacy_infrastructure_text import inspect_text_line
from gridcrew_observability.privacy_temporal_queue_rows import OpeningQueueDirectory
from gridcrew_observability.privacy_temporal_sdk_logs import (
    PUBLIC_SOURCES as TEMPORAL_SDK_SOURCES,
)
from gridcrew_observability.privacy_temporal_sdk_logs import (
    inspect_sdk_record,
    inspect_sdk_stderr_line,
)
from gridcrew_observability.privacy_temporal_server_logs import (
    PUBLIC_SOURCES as TEMPORAL_METADATA_SOURCES,
)
from gridcrew_observability.privacy_temporal_server_logs import inspect_server_record

type InfrastructureService = Literal["postgres", "keycloak", "seaweedfs", "temporal"]
type LogStatus = Literal["verified", "unavailable", "violation"]

IMAGE_PROFILES: Mapping[str, str] = {
    "postgres": "postgres:18.4-bookworm@sha256:"
    "882236b897e39051d2368c5ccc6cda944904723506b2dfc97f2a8f5bc9afa382",
    "keycloak": "quay.io/keycloak/keycloak:26.7.4@sha256:"
    "82a77884f3af238beab1e7afd63b5f530e1b5c0590bd7aa60b40a40463e29b2c",
    "seaweedfs": "ghcr.io/chrislusf/seaweedfs:4.47@sha256:"
    "ce9e796f1fe6f06968f4c04bdaf8f678dad9c8acdfef3d244133d71bfa6bf882",
    "temporal": "temporalio/server:1.31.2@sha256:"
    "b5ecdb8282bededae2a10c36e8d862e27d0bc2d247fc73c5416025997ab4a1da",
}

# Reviewed public templates, not values learned from a log sample. Source paths
# and line numbers below refer to these exact public tags. Unreviewed templates
# intentionally remain unavailable, including SDK and external-library messages.
PUBLIC_SOURCES = (
    "https://github.com/postgres/postgres/blob/REL_18_4/src/backend/postmaster/postmaster.c",
    "https://github.com/postgres/postgres/blob/REL_18_4/src/backend/storage/ipc/procsignal.c#L745-L748",
    "https://github.com/postgres/postgres/blob/REL_18_4/src/backend/access/transam/xlog.c",
    "https://github.com/postgres/postgres/blob/REL_18_4/src/backend/replication/logical/launcher.c",
    "https://github.com/keycloak/keycloak/blob/26.7.4/quarkus/runtime/src/main/java/"
    "org/keycloak/quarkus/runtime/services/health/KeycloakReadyHealthCheck.java#L74",
    "https://github.com/keycloak/keycloak/blob/26.7.4/quarkus/runtime/src/main/java/"
    "org/keycloak/quarkus/runtime/services/health/BootstrapReadyHealthCheck.java#L62",
    "https://github.com/keycloak/keycloak/blob/26.7.4/quarkus/runtime/src/main/java/"
    "org/keycloak/quarkus/runtime/services/health/KeycloakClusterReadyHealthCheck.java#L42",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/server/volume_server.go",
    "https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/server/filer_server.go",
    "https://github.com/temporalio/temporal/tree/v1.31.2",
    "https://github.com/temporalio/temporal/blob/v1.31.2/.github/workflows/build-and-publish.yml",
    "https://github.com/temporalio/temporal/blob/v1.31.2/.github/actions/build-binaries/action.yml",
    "https://github.com/temporalio/temporal/blob/v1.31.2/.goreleaser.yml",
    "https://docs.github.com/en/actions/reference/workflows-and-actions/variables",
    *TEMPORAL_METADATA_SOURCES,
    *TEMPORAL_SDK_SOURCES,
    *TEXT_METADATA_SOURCES,
)


@dataclass(frozen=True)
class InfrastructureLogContext:
    """Server-selected deployment facts; these fields grant no source authority."""

    image_reference: str
    container_id: str
    container_started_at: str
    temporal_namespace: str | None = None
    temporal_task_queues: tuple[str, ...] = ()
    native_temporal_client_identities: tuple[str, ...] = ()
    native_server_namespaces: tuple[str, ...] = ()
    native_endpoint_addresses: tuple[str, ...] = ()
    seaweed_collection: str | None = None
    seaweed_master_address: str | None = None
    seaweed_filer_address: str | None = None
    seaweed_volume_address: str | None = None
    seaweed_s3_address: str | None = None
    seaweed_master_addresses: tuple[str, ...] = ()
    seaweed_filer_addresses: tuple[str, ...] = ()
    seaweed_volume_addresses: tuple[str, ...] = ()
    seaweed_s3_addresses: tuple[str, ...] = ()
    seaweed_object_keys: tuple[str, ...] = ()
    temporal_shutdown_window: tuple[str, str] | None = None
    native_namespace_ids: tuple[tuple[str, str], ...] = ()
    opening_workflow_queues: OpeningQueueDirectory | None = None


@dataclass(frozen=True)
class InfrastructureLogMember:
    ordinal: int
    source_checksum: str
    template_code: str
    status: LogStatus


@dataclass(frozen=True)
class InfrastructureLogReport:
    status: LogStatus
    unavailable_codes: tuple[str, ...]
    violation_codes: tuple[str, ...]
    members: tuple[InfrastructureLogMember, ...]
    source_checksum: str
    empty_stream: bool
    # Even "verified" means reviewed content only, never a complete/privacy face.
    source_completeness_proven: Literal[False] = False


_CREDENTIAL = re.compile(
    r"(?i)\bBearer\s+[a-z0-9._~+/=-]{8,}|\bsk-[a-z0-9_-]{12,}"
    r"|\b(?:password|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*[^\s,;}\]]+"
)
_FORBIDDEN_FIELDS = frozenset(
    {
        "body",
        "payload",
        "prompt",
        "messages",
        "sql",
        "statement",
        "authorization",
        "cookie",
        "password",
        "secret",
        "token",
        "access_token",
        "api_key",
    }
)
_DOCKER_LINE = re.compile(r"([^ ]+) (.*)")
_PG_LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} UTC) \[([1-9]\d{0,9})\] LOG:  (.*)")
_PG_FIXED = frozenset(
    {
        "received smart shutdown request",
        "received fast shutdown request",
        "received immediate shutdown request",
        "aborting any active transactions",
        "shutting down",
        "database system is ready to accept connections",
    }
)
_PG_CHECKPOINT_START = re.compile(
    r"checkpoint starting:(?: shutdown)?(?: end-of-recovery)?(?: immediate)?(?: force)?"
    r"(?: wait)?(?: wal)?(?: time)?(?: flush-all)?"
)
_PG_CANCEL_MISSING = re.compile(
    r"PID ([1-9][0-9]{0,9}) in cancel request did not match any process"
)
_N = r"[0-9]{1,12}"
_D = r"[0-9]{1,12}\.[0-9]{3}"
_LSN = r"[0-9A-F]{1,8}/[0-9A-F]{1,8}"
_PG_CHECKPOINT_END = re.compile(
    rf"checkpoint complete: wrote {_N} buffers \([0-9]{{1,3}}\.[0-9]%\), "
    rf"wrote {_N} SLRU buffers; {_N} WAL file\(s\) added, {_N} removed, {_N} recycled; "
    rf"write={_D} s, sync={_D} s, total={_D} s; sync files={_N}, "
    rf"longest={_D} s, average={_D} s; distance={_N} kB, estimate={_N} kB; "
    rf"lsn={_LSN}, redo lsn={_LSN}"
)
_PG_LAUNCHER_EXIT = re.compile(
    r'background worker "logical replication launcher" \(PID [1-9][0-9]{0,9}\) '
    r"exited with exit code [01]"
)
_SEAWEED_LINE = re.compile(
    r"I([0-9]{4}) ([0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}) "
    r"(?:[0-9]+ )?([a-z_]+\.go):([0-9]{1,5})\] (.*)"
)
_SEAWEED_FIXED = {
    ("volume_server.go", "172"): "Stopping volume server...",
    ("volume_server.go", "182"): "Shutting down volume server...",
    ("volume_server.go", "184"): "Shut down successfully!",
    ("filer_server.go", "355"): "Shutting down filer",
}
_HEALTH_NAMES = frozenset(
    {
        "Keycloak Initialized",
        "Keycloak database connections async health check",
        "Keycloak cluster health check",
    }
)
# service/* logs have precisely bounded service tags; no free dependency names.
_SERVICES = frozenset({"history", "frontend", "matching", "worker"})
_TEMPORAL_SIMPLE = {
    "RuntimeMetricsReporter stopped": ("common/metrics/runtime.go:127",),
    "worker service stopped": ("service/worker/service.go:302",),
    "frontend stopped": ("service/frontend/service.go:551",),
    "history stopped": ("service/history/service.go:164",),
    "matching stopped": ("service/matching/service.go:124",),
    "ShutdownHandler: Updating gRPC health status to ShuttingDown": (
        "service/frontend/service.go:512",
    ),
    "ShutdownHandler: Waiting for others to discover I am unhealthy": (
        "service/frontend/service.go:516",
        "service/matching/service.go:105",
    ),
    "ShutdownHandler: Draining traffic": ("service/frontend/service.go:525",),
    "ShutdownHandler: Drain time expired, stopping all traffic": (
        "service/frontend/service.go:532",
        "service/history/service.go:155",
        "service/matching/service.go:116",
    ),
    "ShutdownHandler: Evicting self from membership ring immediately": (
        "service/history/service.go:129",
        "service/matching/service.go:97",
    ),
    "ShutdownHandler: Waiting for drain": ("service/history/service.go:137",),
    "ShutdownHandler: Initiating shardController shutdown": ("service/history/service.go:150",),
    "StreamReceiverMonitor stopped.": (
        "service/history/replication/stream_receiver_monitor.go:109",
    ),
    "Replication task fetchers stopped.": ("service/history/replication/task_fetcher.go:136",),
    "sequential scheduler stopped": ("common/tasks/sequential_scheduler.go:104",),
    "interleaved weighted round robin task scheduler stopped": (
        "common/tasks/interleaved_weighted_round_robin.go:137",
    ),
    "execution queue scheduler stopped": ("common/tasks/execution_queue_scheduler.go:109",),
}
_BASE_TEMPORAL = frozenset({"level", "msg", "ts", "logging-call-at"})
# The pinned release checks out temporalio/temporal at the root of an Ubuntu
# GitHub-hosted runner, then builds without -trimpath. This fixed path follows
# that public build and GITHUB_WORKSPACE's documented repository directory.
# Do not infer a root from a log, strip a caller prefix, or accept other roots.
_TEMPORAL_PUBLIC_BUILD_ROOT = "/home/runner/work/temporal/temporal/"


def _temporal_source_site(value: object, sites: tuple[str, ...]) -> bool:
    if not isinstance(value, str):
        return False
    return value in {
        candidate
        for site in sites
        for candidate in ("/".join(site.split("/")[-2:]), _TEMPORAL_PUBLIC_BUILD_ROOT + site)
    }


def _timestamp(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _pairs(values: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in values:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def _json(text: str) -> object:
    def invalid_constant(_: str) -> Never:
        raise ValueError("nonfinite_JSON_number")

    return cast(object, json.loads(text, object_pairs_hook=_pairs, parse_constant=invalid_constant))


def _structured_carriers(text: str) -> tuple[set[str], set[str]]:
    """Only explicit forbidden fields/credential syntax, never a negative DLP pass."""
    try:
        value = _json(text)
    except (ValueError, RecursionError):
        return set(), set()
    pending = [(value, 0)]
    violations: set[str] = set()
    nodes = 0
    while pending:
        value, depth = pending.pop()
        nodes += 1
        if nodes > 4096 or depth > 16:
            return violations, {"infrastructure_structured_carrier_bound_exceeded"}
        if isinstance(value, dict):
            if any(isinstance(key, str) and key.lower() in _FORBIDDEN_FIELDS for key in value):
                violations.add("infrastructure_forbidden_content_field")
            pending.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            pending.extend((child, depth + 1) for child in value)
        elif isinstance(value, str) and _CREDENTIAL.search(value):
            violations.add("infrastructure_explicit_credential_carrier")
    return violations, set()


def _keycloak(body: str) -> tuple[str, set[str]]:
    try:
        value = _json(body)
    except (ValueError, RecursionError):
        return "keycloak.unreviewed_template", {"keycloak_technical_template_unreviewed"}
    if not isinstance(value, dict) or set(value) != {"status", "checks"}:
        return "keycloak.health", {"keycloak_health_schema_unreviewed"}
    checks = value["checks"]
    if (
        not isinstance(value["status"], str)
        or value["status"] not in {"UP", "DOWN"}
        or not isinstance(checks, list)
        or len(checks) > 3
    ):
        return "keycloak.health", {"keycloak_health_schema_unreviewed"}
    names: set[str] = set()
    for check in checks:
        if (
            not isinstance(check, dict)
            or set(check) != {"name", "status"}
            or not isinstance(check["name"], str)
            or check["name"] not in _HEALTH_NAMES
            or not isinstance(check["status"], str)
            or check["status"] not in {"UP", "DOWN"}
            or check["name"] in names
        ):
            return "keycloak.health", {"keycloak_health_schema_unreviewed"}
        names.add(check["name"])
    return "keycloak.health", set()


def _temporal(
    body: str, context: InfrastructureLogContext, *, logged_at: str | None = None
) -> tuple[str, set[str]]:
    try:
        value = _json(body)
    except (ValueError, RecursionError):
        return "temporal.unreviewed_template", {"temporal_original_not_strict_JSON"}
    if not isinstance(value, dict):
        return "temporal.unreviewed_template", {"temporal_original_not_object"}
    gaps: set[str] = set()
    if "stacktrace" in value:
        gaps.add("temporal_stacktrace_original_unclassified")
    if any(key in value for key in {"error", "Error", "connectErr"}):
        gaps.add("temporal_error_original_unclassified")
    message = value.get("msg")
    if not isinstance(message, str):
        return "temporal.unreviewed_template", gaps | {"temporal_message_template_unreviewed"}
    metadata = inspect_server_record(value, context)
    if metadata is not None:
        return metadata
    sdk = inspect_sdk_record(value, context, logged_at=logged_at)
    if sdk is not None:
        return sdk
    sites = _TEMPORAL_SIMPLE.get(message)
    if sites is None:
        return "temporal.unreviewed_template", gaps | {"temporal_message_template_unreviewed"}
    if not _BASE_TEMPORAL <= set(value) or not set(value) <= _BASE_TEMPORAL | {"service"}:
        gaps.add("temporal_template_fields_unreviewed")
    if (
        value.get("level") != "info"
        or not _timestamp(value.get("ts"))
        # caller() uses runtime.Caller, independently of zap's caller encoder.
        # Match the complete public site and fixed public build root; source
        # provenance remains the independent native stream verifier's job.
        or not _temporal_source_site(value.get("logging-call-at"), sites)
        or (
            "service" in value
            and (not isinstance(value["service"], str) or value["service"] not in _SERVICES)
        )
    ):
        gaps.add("temporal_template_scalar_or_source_binding_differs")
    return "temporal.lifecycle", gaps


def _line(
    service: InfrastructureService,
    text: str,
    context: InfrastructureLogContext,
    *,
    stream: Literal["stdout", "stderr"],
) -> tuple[str, set[str]]:
    match = _DOCKER_LINE.fullmatch(text)
    if not match or not _timestamp(match[1]):
        return "unreviewed", {"native_timestamped_line_unavailable"}
    body = match[2]
    if service == "temporal":
        if stream == "stderr":
            cli_stop = inspect_sdk_stderr_line(body, context)
            if cli_stop is not None:
                return cli_stop
        return _temporal(body, context, logged_at=match[1] if stream == "stdout" else None)
    if service == "keycloak":
        health = _keycloak(body)
        return health if not health[1] else inspect_text_line(service, body, context)
    if service == "postgres":
        pg = _PG_LINE.fullmatch(body)
        if pg and stream == "stderr" and _timestamp(pg[1].replace(" UTC", "+00:00")):
            cancel = _PG_CANCEL_MISSING.fullmatch(pg[3])
            if cancel and pg[2].isascii() and max(int(pg[2]), int(cancel[1])) <= 2147483647:
                return "postgres.cancel_unknown_pid", set()
        if (
            pg
            and _timestamp(pg[1].replace(" UTC", "+00:00"))
            and (
                pg[3] in _PG_FIXED
                or _PG_CHECKPOINT_START.fullmatch(pg[3])
                or _PG_CHECKPOINT_END.fullmatch(pg[3])
                or _PG_LAUNCHER_EXIT.fullmatch(pg[3])
            )
        ):
            return "postgres.lifecycle_or_checkpoint", set()
        return inspect_text_line(service, body, context)
    seaweed = _SEAWEED_LINE.fullmatch(body)
    if seaweed and _SEAWEED_FIXED.get((seaweed[3], seaweed[4])) == seaweed[5]:
        return "seaweedfs.lifecycle", set()
    return inspect_text_line(service, body, context)


def inspect_infrastructure_logs(
    service: InfrastructureService,
    stream: Literal["stdout", "stderr"],
    raw: bytes,
    context: InfrastructureLogContext,
) -> InfrastructureLogReport:
    """Check only reviewed content; never issue a source/privacy qualification."""
    gaps: set[str] = set()
    violations: set[str] = set()
    members: list[InfrastructureLogMember] = []
    checksum = hashlib.sha256(raw).hexdigest()
    if (
        context.image_reference != IMAGE_PROFILES.get(service)
        or not re.fullmatch(r"[0-9a-f]{64}", context.container_id)
        or not _timestamp(context.container_started_at)
        or stream not in {"stdout", "stderr"}
    ):
        gaps.add("fixed_image_or_native_context_unavailable")
    if len(raw) > 134217728:
        gaps.add("infrastructure_original_stream_bound_exceeded")
    if not raw:
        gaps.add("empty_stream_requires_independent_source_inventory")
    elif not raw.endswith(b"\n"):
        gaps.add("infrastructure_original_last_line_unterminated")
    if raw and len(raw) <= 134217728:
        for ordinal, original in enumerate(raw.splitlines(), 1):
            source = hashlib.sha256(original).hexdigest()
            try:
                text = original.decode("utf-8")
            except UnicodeError:
                gaps.add("infrastructure_original_not_UTF8")
                members.append(
                    InfrastructureLogMember(ordinal, source, "unreviewed", "unavailable")
                )
                continue
            if len(original) > 65536:
                gaps.add("infrastructure_original_line_bound_exceeded")
                members.append(
                    InfrastructureLogMember(ordinal, source, "unreviewed", "unavailable")
                )
                continue
            local_violations: set[str] = set()
            if _CREDENTIAL.search(text):
                local_violations.add("infrastructure_explicit_credential_carrier")
            if re.search(r'"(?:' + "|".join(sorted(_FORBIDDEN_FIELDS)) + r')"\s*:', text, re.I):
                local_violations.add("infrastructure_forbidden_content_field")
            if any(ord(char) < 32 and char != "\t" for char in text):
                local_violations.add("infrastructure_nontext_control_carrier")
            envelope = _DOCKER_LINE.fullmatch(text)
            if envelope:
                structured_violations, structured_gaps = _structured_carriers(envelope[2])
                local_violations.update(structured_violations)
                gaps.update(structured_gaps)
            violations.update(local_violations)
            template, local_gaps = _line(service, text, context, stream=stream)
            gaps.update(local_gaps)
            members.append(
                InfrastructureLogMember(
                    ordinal,
                    source,
                    template,
                    "violation"
                    if local_violations
                    else "unavailable"
                    if local_gaps
                    else "verified",
                )
            )
    status: LogStatus = "violation" if violations else "unavailable" if gaps else "verified"
    return InfrastructureLogReport(
        status, tuple(sorted(gaps)), tuple(sorted(violations)), tuple(members), checksum, not raw
    )
