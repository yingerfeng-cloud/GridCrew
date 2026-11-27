"""Replay protected infrastructure stream originals and finite log semantics.

The owned producer separately proves native provenance and restoration before
registration. This reader never turns a source label into either qualification.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from gridcrew_observability.privacy_artifact_staging import staging_history_keys
from gridcrew_observability.privacy_control_object_io import KIND as CONTROL_IO_KIND
from gridcrew_observability.privacy_control_object_io import control_object_keys
from gridcrew_observability.privacy_infrastructure_logs import (
    InfrastructureLogContext,
    InfrastructureService,
    inspect_infrastructure_logs,
)
from gridcrew_observability.privacy_infrastructure_streams import (
    INITIALIZERS,
    LONG,
    ContainerStreamEvidence,
    verify_infra_streams,
)
from gridcrew_observability.privacy_infrastructure_text import (
    MAX_NATIVE_SDK_OPERATIONS,
    MAX_PHYSICAL_KEYS,
)
from gridcrew_observability.privacy_temporal_queue_rows import DIRECTORY_FILE, opening_directory

type NativeRecord = tuple[str, Mapping[str, Any], bytes]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _need(value: Any) -> None:
    if not value:
        raise ValueError("infrastructure_original_source_unavailable")


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in items:
        _need(key not in result)
        result[key] = value
    return result


def _nonfinite(_value: str) -> None:
    raise ValueError("infrastructure_nonfinite_original")


def _json(raw: bytes) -> Any:
    _need(type(raw) is bytes and len(raw) <= 16777216)
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite)


def _namespace_directory(value: Any) -> dict[str, str]:
    """Independently decode the bounded native metadata wire format."""
    _need(
        type(value) is dict
        and set(value) == {"profile", "entries"}
        and value["profile"] == "gridcrew.runtime.namespace-directory.v1",
    )
    rows = value["entries"]
    _need(type(rows) is list and 1 <= len(rows) <= 64)
    names: set[str] = set()
    by_id: dict[str, str] = {}
    for row in rows:
        _need(type(row) is dict and set(row) == {"name", "namespace_id"})
        name, identity = row["name"], row["namespace_id"]
        _need(type(name) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,254}", name))
        _need(type(identity) is str)
        parsed = UUID(identity)
        _need(parsed.int and str(parsed) == identity)
        _need(name not in names and identity not in by_id)
        names.add(name)
        by_id[identity] = name
    return by_id


def _inventory_keys(pages: Sequence[Mapping[str, Any]], phase: str) -> set[str]:
    keys: set[str] = set()
    for page in pages:
        if page.get("inventory_phase") != phase:
            continue
        batch = page.get("keys", ())
        _need(isinstance(batch, (list, tuple)) and len(batch) <= 1000)
        prefix = page.get("prefix")
        for key in batch:
            _need(isinstance(key, str) and key not in keys)
            _need(prefix is None or (isinstance(prefix, str) and key.startswith(prefix)))
            keys.add(key)
        _need(len(keys) <= MAX_PHYSICAL_KEYS)
    return keys


def _native_semantic_context(
    proof: Any,
    files: Mapping[str, bytes],
    records: Sequence[NativeRecord],
    source_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive specific metadata from protected native originals, never log values."""
    inventory = _json(files["inventory-before.json"])
    endpoints = inventory["networks"][proof["network_id"]]["containers"]
    result: dict[str, Any] = {}
    clients = [meta for kind, meta, _raw in records if kind == "runtime_native_client"]
    if clients:
        openings = [meta for kind, meta, _raw in records if kind == "sealed_runtime_opening"]
        _need(source_context is not None and len(openings) == 1)
        assert source_context is not None
        processes = {
            (item["identity"]["pid"], item["identity"]["uid"]) for item in openings[0]["processes"]
        }
        _need(1 <= len(clients) <= 32)
        identities = set()
        directories = []
        for client in clients:
            _need(client["namespace"] == source_context["namespace"])
            _need((client["process_pid"], client["process_uid"]) in processes)
            identity = client["identity"]
            _need(type(identity) is str and re.fullmatch(r"[A-Za-z0-9._:@-]{1,512}", identity))
            identities.add(identity)
            if "namespace_directory" in client:
                # Only the actual Agent connect site captures the SDK directory.
                owners = [
                    item
                    for item in openings[0]["processes"]
                    if (item["identity"]["pid"], item["identity"]["uid"])
                    == (client["process_pid"], client["process_uid"])
                ]
                _need(len(owners) == 1 and owners[0].get("role") == "agent")
                directory = _namespace_directory(client["namespace_directory"])
                _need(client["namespace"] in directory.values())
                directories.append(directory)
        result["native_temporal_client_identities"] = tuple(sorted(identities))
        if directories:
            _need(len(directories) == 1)
            result["native_server_namespaces"] = tuple(sorted(directories[0].values()))
            result["native_namespace_ids"] = tuple(sorted(directories[0].items()))
    temporal_addresses: list[str] = []
    for service in ("temporal", "seaweedfs"):
        native = endpoints[proof["containers"][service]["id"]]
        candidates = []
        for field in ("IPv4Address", "IPv6Address"):
            address = native.get(field)
            if address:
                native_ip = ipaddress.ip_interface(address).ip
                candidates.append(
                    str(native_ip) if native_ip.version == 4 else "[" + str(native_ip) + "]"
                )
        if service == "temporal":
            temporal_addresses.extend(
                f"{ip}:{port}"
                for ip in candidates
                for port in (6933, 6934, 6935, 6939, 7233, 7234, 7235, 7239)
            )
        elif len(candidates) == 1:
            for role, port in (("master", 9333), ("filer", 8888), ("volume", 8080), ("s3", 8333)):
                result["seaweed_" + role + "_address"] = f"{candidates[0]}:{port}"
    result["native_endpoint_addresses"] = tuple(sorted(temporal_addresses))
    if source_context is not None and any(
        "configuration-" + role + ".json" in files for role in ("temporal", "seaweedfs")
    ):
        from gridcrew_observability.privacy_infrastructure_configuration import (
            read_configuration_originals,
        )

        for service in ("temporal", "seaweedfs"):
            name = "configuration-" + service + ".json"
            if name not in files:
                continue
            facts = read_configuration_originals(
                files[name],
                resource=proof["containers"][service],
                expected_epoch=_json(files["capture-" + service + "/opening.inspect.json"]),
                docker_binary=source_context["docker_binary"],
                docker_socket=source_context["docker_socket"],
                docker_binary_sha256=source_context["docker_binary_sha256"],
            )
            networks = [n for n in facts.networks if n.network_id == proof["network_id"]]
            _need(len(networks) == 1)
            network = networks[0]
            native = endpoints[facts.id]
            if native.get("IPv4Address"):
                _need(network.ipv4_address == str(ipaddress.ip_interface(native["IPv4Address"]).ip))
            else:
                _need(not network.ipv4_address)
            hosts = {facts.hostname, *network.aliases}
            for ip in (network.ipv4_address, network.global_ipv6_address):
                if ip:
                    hosts.add("[" + ip + "]" if ":" in ip else ip)
            if service == "temporal":
                env = dict(facts.environment)
                for key in ("BIND_ON_IP", "TEMPORAL_BROADCAST_ADDRESS"):
                    if env.get(key):
                        ip = env[key]
                        hosts.add("[" + ip + "]" if ":" in ip else ip)
                ports: set[int] = set()
                for role, grpc, membership in (
                    ("FRONTEND", 7233, 6933),
                    ("INTERNAL_FRONTEND", 7236, 6936),
                    ("MATCHING", 7235, 6935),
                    ("HISTORY", 7234, 6934),
                    ("WORKER", 7239, 6939),
                ):
                    for suffix, default in (("GRPC_PORT", grpc), ("MEMBERSHIP_PORT", membership)):
                        ports.add(int(env.get(role + "_" + suffix) or default))
                result["native_endpoint_addresses"] = tuple(
                    sorted(
                        {
                            *result["native_endpoint_addresses"],
                            *(f"{host}:{port}" for host in hosts for port in ports),
                        }
                    )
                )
            else:
                for role, port in (
                    ("master", 9333),
                    ("filer", 8888),
                    ("volume", 8080),
                    ("s3", 8333),
                ):
                    result["seaweed_" + role + "_addresses"] = tuple(
                        sorted(f"{host}:{port}" for host in hosts)
                    )
    pages = [meta for kind, meta, _raw in records if kind == "physical_inventory_page"]
    buckets = {p.get("bucket") for p in pages if isinstance(p.get("bucket"), str)}
    if len(buckets) == 1 and {p.get("inventory_phase") for p in pages} == {"opening", "closing"}:
        result["seaweed_collection"] = buckets.pop()
        _need(all(p.get("bucket") == result["seaweed_collection"] for p in pages))
        # Include deleted/transient objects from actual SDK calls, not only the
        # two inventories. Never infer a new path from the infrastructure log.
        keys = _inventory_keys(pages, "opening") | _inventory_keys(pages, "closing")
        before_raw, after_raw = (
            files.get("artifact-staging-before.json"),
            files.get("artifact-staging-after.json"),
        )
        if before_raw is not None or after_raw is not None:
            _need(before_raw is not None and after_raw is not None and source_context is not None)
            assert before_raw is not None and after_raw is not None and source_context is not None
            _need(before_raw == after_raw)
            scope = source_context["binding"]["scope"]
            prefixes = {p.get("prefix") for p in pages}
            _need(len(prefixes) == 1)
            prefix = prefixes.pop()
            _need(type(prefix) is str)
            assert isinstance(prefix, str)
            keys.update(
                staging_history_keys(
                    _json(before_raw),
                    tenant_id=scope["tenant_id"],
                    organization_id=scope["organization_id"],
                    prefix=prefix,
                )
            )
        if any(kind == CONTROL_IO_KIND for kind, _meta, _raw in records):
            openings = [meta for kind, meta, _raw in records if kind == "sealed_runtime_opening"]
            prefixes = {p.get("prefix") for p in pages}
            _need(source_context is not None and len(openings) == len(prefixes) == 1)
            prefix = prefixes.pop()
            _need(type(prefix) is str)
            assert source_context is not None and isinstance(prefix, str)
            keys.update(
                control_object_keys(
                    records,
                    source_context,
                    binding=openings[0]["binding"],
                    bucket=result["seaweed_collection"],
                    prefix=prefix,
                )
            )
        sdk_count = 0
        for kind, meta, _raw in records:
            if kind != "object_sdk_start":
                continue
            sdk_count += 1
            _need(sdk_count <= MAX_NATIVE_SDK_OPERATIONS)
            request = _json(str(meta["request_json"]).encode())
            if request.get("Bucket") == result["seaweed_collection"] and "Key" in request:
                keys.add(request["Key"])
            source = request.get("CopySource")
            if isinstance(source, dict) and source.get("Bucket") == result["seaweed_collection"]:
                keys.add(source["Key"])
        _need(
            all(
                isinstance(key, str)
                and 0 < len(key) <= 2048
                and not key.startswith("/")
                and all(part not in {"", ".", ".."} for part in key.split("/"))
                for key in keys
            )
        )
        result["seaweed_object_keys"] = tuple(sorted(keys))
    return result


def replay_infrastructure(records: Sequence[NativeRecord], report: Any) -> None:
    selected = [r for r in records if r[0].startswith("infrastructure_")]
    if not selected:
        return
    known = {
        CONTROL_IO_KIND,
        "infrastructure_native_observation",
        "infrastructure_byte_verification_basis",
        "infrastructure_stream_report",
        "infrastructure_stream_original",
        "infrastructure_container_output",
        "infrastructure_restoration_original",
        "infrastructure_restoration_basis",
    }
    if any(kind not in known for kind, _, _ in selected):
        report.gaps.add("infrastructure_unknown_source_kind")
    outputs = [r for r in selected if r[0] == "infrastructure_container_output"]
    resources: Any = {}
    context: Any = {}
    native_context: dict[str, Any] = {}
    complete = False
    try:
        basis = [r for r in selected if r[0] == "infrastructure_byte_verification_basis"]
        restored = [r for r in selected if r[0] == "infrastructure_restoration_basis"]
        openings = [r for r in records if r[0] == "sealed_runtime_opening"]
        _need(len(basis) == len(restored) == len(openings) == 1)
        context, proof_raw = basis[0][1], basis[0][2]
        proof = _json(proof_raw)
        resources = proof["containers"]
        header = _json(restored[0][2])
        binding = openings[0][1]["binding"]
        _need(context["binding"] == restored[0][1]["binding"] == header["binding"] == binding)
        _need(restored[0][1]["profile"] == "gridcrew.infrastructure-restoration.v1")
        _need(header["resources_sha256"] == context["resource_proof_sha256"] == _sha(proof_raw))
        for key in (
            "docker_binary",
            "docker_socket",
            "docker_binary_sha256",
            "follower_uid",
            "follower_parent_pid",
            "namespace",
            "temporal_task_queues",
        ):
            _need(context[key] == header[key])
        files: dict[str, bytes] = {}
        reports = {}
        report_bytes = {}
        original_files: dict[str, dict[str, bytes]] = {}
        for kind, meta, raw in selected:
            name = None
            if kind == "infrastructure_stream_report":
                service = meta["service"]
                _need(service not in reports)
                reports[service] = _json(raw)
                report_bytes[service] = raw
                name = "capture-" + service + "/result.json"
            elif kind == "infrastructure_stream_original":
                service, source = meta["service"], meta["source_name"]
                _need(type(service) is str and type(source) is str and "/" not in source)
                _need(source not in original_files.setdefault(service, {}))
                original_files[service][source] = raw
                name = "capture-" + service + "/" + source
            elif kind == "infrastructure_restoration_original":
                name = meta["source_name"]
            if name is not None:
                _need(name not in files)
                files[name] = raw
        _need(set(reports) == set(original_files) == LONG | INITIALIZERS)
        _need(files["source-binding.json"] == restored[0][2])
        _need(restored[0][1]["original_checksums"] == {k: _sha(v) for k, v in files.items()})
        configuration = sorted(
            (name, _sha(raw))
            for name, raw in files.items()
            if name in {"configuration-temporal.json", "configuration-seaweedfs.json"}
        )
        checksum = header.get("semantic_configuration_checksum")
        _need(checksum == context.get("semantic_configuration_checksum"))
        if checksum is not None or configuration:
            _need(
                checksum
                == _sha(
                    json.dumps(
                        configuration,
                        sort_keys=True,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode()
                )
            )
        checked = verify_infra_streams(
            proof_raw,
            context["run_opened_at"],
            {
                s: ContainerStreamEvidence(reports[s], original_files[s], report_bytes[s])
                for s in reports
            },
            expected_resource_proof_sha256=header["resources_sha256"],
            **{
                k: context[k]
                for k in (
                    "docker_binary",
                    "docker_socket",
                    "docker_binary_sha256",
                    "follower_uid",
                    "follower_parent_pid",
                )
            },
        )
        report.gaps.update(checked.structural_unavailable)
        report.gaps.update(checked.provenance_unavailable)
        _need(len(checked.suffixes) == len(outputs) == 8)
        observed = {(meta["service"], meta["stream"]): (meta, raw) for _, meta, raw in outputs}
        _need(len(observed) == 8)
        for suffix in checked.suffixes:
            meta, raw = observed[suffix.service, suffix.stream]
            _need(raw == suffix.raw and meta["raw_sha256"] == _sha(raw))
            _need(
                (meta["container_id"], meta["image"], meta["started_at"], meta["cut_at_A"])
                == (
                    suffix.container_id,
                    suffix.image_id,
                    suffix.container_started_at,
                    suffix.cut_at_A,
                )
            )
        complete = not checked.structural_unavailable and not checked.provenance_unavailable
        try:
            native_context = _native_semantic_context(proof, files, records, context)
            armed_at = header.get("restoration_armed_at")
            if complete and isinstance(armed_at, str):
                if DIRECTORY_FILE in files:
                    (namespace_id,) = (
                        uid
                        for uid, name in native_context["native_namespace_ids"]
                        if name == context["namespace"]
                    )
                    directory = opening_directory(
                        _json(files[DIRECTORY_FILE]),
                        namespace_id=namespace_id,
                        run_id=binding["run_id"],
                        postgres_id=resources["postgres"]["id"],
                        temporal_id=resources["temporal"]["id"],
                        opened_at=context["run_opened_at"],
                    )
                    _need(directory.observed_at <= datetime.fromisoformat(armed_at))
                    native_context["opening_workflow_queues"] = directory
                closing = reports["temporal"]["native_observations"]["closing"]
                if closing["exit_code"] == 0:
                    native_context["temporal_shutdown_window"] = (armed_at, closing["finished_at"])
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeError, RecursionError):
            # Missing optional native facts cannot be filled from a logged value.
            # Templates needing them retain their specific semantic gap.
            native_context = {}
            if configuration:
                report.gaps.add("infrastructure_configuration_source_unavailable")
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError, RecursionError):
        report.gaps.add("infrastructure_original_source_unavailable")
    # Even damaged/foreign provenance must not hide an observed credential leak.
    for _, meta, raw in outputs:
        service, stream = meta.get("service"), meta.get("stream")
        if service not in LONG or stream not in {"stdout", "stderr"}:
            report.gaps.add("infrastructure_output_source_kind_unavailable")
            continue
        resource = resources.get(service, {}) if isinstance(resources, dict) else {}
        if not isinstance(resource, dict):
            resource = {}
        ns = context.get("namespace") if isinstance(context, Mapping) else None
        queues = context.get("temporal_task_queues", ()) if isinstance(context, Mapping) else ()
        if not isinstance(queues, (list, tuple)) or any(type(q) is not str for q in queues):
            queues = ()
            report.gaps.add("infrastructure_queue_binding_unavailable")
        content = inspect_infrastructure_logs(
            cast(InfrastructureService, service),
            cast(Literal["stdout", "stderr"], stream),
            raw,
            InfrastructureLogContext(
                image_reference=resource.get("reference", ""),
                container_id=str(meta.get("container_id", "")),
                container_started_at=str(meta.get("started_at", "")),
                temporal_namespace=ns,
                temporal_task_queues=tuple(queues),
                **native_context,
            ),
        )
        report.violations.update(content.violation_codes)
        if (
            complete
            and service == "temporal"
            and stream == "stdout"
            and content.status == "verified"
        ):
            # Only exact reviewed queue lifecycle records from the verified native
            # stream can corroborate an SDK-generated sticky queue in History.
            for member, line in zip(content.members, raw.splitlines(), strict=True):
                if member.template_code not in {"temporal.queue_start", "temporal.queue_stop"}:
                    continue
                row = _json(line.partition(b" ")[2])
                queue = row["wf-task-queue-name"]
                if (
                    row["wf-namespace"] == ns
                    and row["wf-task-queue-type"] == "Workflow"
                    and queue.rpartition("-")[0]
                    in native_context.get("native_temporal_client_identities", ())
                ):
                    report.identity(
                        {
                            "family": "workflow_sticky_queue",
                            "namespace": ns,
                            "queue": queue,
                            "source_checksum": member.source_checksum,
                        }
                    )
        report.gaps.update(
            code
            for code in content.unavailable_codes
            if not (complete and code == "empty_stream_requires_independent_source_inventory")
        )
        report.member(
            "process_outputs",
            {
                "family": "infrastructure_container_output",
                "service": service,
                "stream": stream,
                "container_id": str(meta.get("container_id", "")),
                "container_started_at": str(meta.get("started_at", "")),
            },
            raw,
        )
