"""Memory source handoffs only; no Docker or opaque native capability is created."""

from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter
from dataclasses import replace
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application import evaluation_privacy_sealed_sources as sources
from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum
from gridcrew_contracts import evaluation_history_boundary as resources
from gridcrew_contracts.evaluation_privacy_runtime import RUNTIME_FACES
from gridcrew_observability.privacy_infrastructure_logs import IMAGE_PROFILES
from gridcrew_observability.privacy_infrastructure_replay import (
    _native_semantic_context,
    replay_infrastructure,
)
from gridcrew_observability.privacy_sealed_host import _Report, decode_sealed_host

from tests.test_m3_infrastructure_streams import raw, software_fixture
from tests.test_m3_privacy_sealed_sources import prepare


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def protected_memory_records(
    binding: dict[str, Any], *, temporal_stdout: bytes = b""
) -> list[tuple[str, dict[str, Any], bytes]]:
    data = software_fixture()
    proof = json.loads(data["resource_proof_raw"])
    rows: list[tuple[str, dict[str, Any], bytes]] = []
    files = {}
    for service, item in data["evidence"].items():
        if service in IMAGE_PROFILES:
            proof["containers"][service]["reference"] = IMAGE_PROFILES[service]
        item.report["source_kind"] = "pinned_docker_cli"
        if service in IMAGE_PROFILES:
            for stream in ("stdout", "stderr"):
                a = item.files[stream + ".prefix.bin"]
                suffix = (
                    b"2026-11-02T01:00:01Z 2026-11-02 01:00:01.000 UTC [1] LOG:  shutting down\n"
                    if (service, stream) == ("postgres", "stderr")
                    else b""
                )
                if (service, stream) == ("temporal", "stdout"):
                    suffix = temporal_stdout
                full = a + suffix
                item.files[stream + ".snapshot-B.bin"] = a
                item.files[stream + ".bin"] = full
                item.files[stream + ".run-suffix.bin"] = suffix
                item.report["streams"][stream].update(
                    bytes=len(full),
                    observed_bytes=len(full),
                    sha256=digest(full),
                    observed_sha256=digest(full),
                    attachment_prefix_bytes=len(a),
                    attachment_prefix_sha256=digest(a),
                    pre_follow_growth_bytes=0,
                    run_suffix_bytes=len(suffix),
                    run_suffix_sha256=digest(suffix),
                )
            for label in ("A", "B"):
                links = item.report["snapshot_files"][label]
                facts = json.loads(item.files[links["facts"]["file"]])
                facts.update(
                    source_kind="pinned_docker_cli",
                    socket=data["docker_socket"],
                    binary_sha256=data["docker_binary_sha256"],
                    command=[
                        data["docker_binary"],
                        "--host",
                        data["docker_socket"],
                        "logs",
                        "--timestamps",
                        proof["containers"][service]["id"],
                    ],
                    execution=dict(
                        pid=12345,
                        parent_pid=data["follower_parent_pid"],
                        uid=data["follower_uid"],
                        exit_code=0,
                        stdout_eof=True,
                        stderr_eof=True,
                        started_at="2026-11-02T00:40:00Z",
                        finished_at="2026-11-02T00:45:00Z",
                    ),
                )
                for stream, ref in links["streams"].items():
                    body = item.files[ref["file"]]
                    ref.update(bytes=len(body), sha256=digest(body))
                    facts["streams"][stream] = dict(bytes=len(body), sha256=digest(body))
                body = raw(facts)
                item.files[links["facts"]["file"]] = body
                links["facts"].update(bytes=len(body), sha256=digest(body))
        rows.append(("infrastructure_stream_report", {"service": service}, raw(item.report)))
        files["capture-" + service + "/result.json"] = raw(item.report)
        for name, body in item.files.items():
            rows.append(
                ("infrastructure_stream_original", {"service": service, "source_name": name}, body)
            )
            files["capture-" + service + "/" + name] = body
        if service in IMAGE_PROFILES:
            for stream in ("stdout", "stderr"):
                suffix = item.files[stream + ".run-suffix.bin"]
                rows.append(
                    (
                        "infrastructure_container_output",
                        dict(
                            service=service,
                            stream=stream,
                            raw_sha256=digest(suffix),
                            container_id=proof["containers"][service]["id"],
                            image=proof["containers"][service]["image_id"],
                            started_at=item.report["container_started_at"],
                            cut_at_A=len(item.files[stream + ".prefix.bin"]),
                        ),
                        suffix,
                    )
                )
    proof_raw = raw(proof)
    context = {
        k: data[k]
        for k in (
            "docker_binary",
            "docker_socket",
            "docker_binary_sha256",
            "follower_uid",
            "follower_parent_pid",
            "run_opened_at",
        )
    }
    context.update(
        binding=binding,
        resource_proof_sha256=digest(proof_raw),
        namespace="synthetic-test-namespace",
        temporal_task_queues=[],
    )
    header = raw({**context, "resources_sha256": digest(proof_raw)})
    files["source-binding.json"] = header
    rows.append(("infrastructure_byte_verification_basis", context, proof_raw))
    rows.append(
        ("infrastructure_restoration_original", {"source_name": "source-binding.json"}, header)
    )
    rows.append(
        (
            "infrastructure_restoration_basis",
            dict(
                profile="gridcrew.infrastructure-restoration.v1",
                binding=binding,
                original_checksums={k: digest(v) for k, v in files.items()},
            ),
            header,
        )
    )
    inventory = {}
    for face, service in dict(
        temporal="temporal", postgresql="postgres", oidc="keycloak", s3="seaweedfs"
    ).items():
        inventory[face] = dict(
            coverage="native_closed_container_output_v1",
            container_service=service,
            original_checksums=[
                digest(item[2])
                for item in rows
                if item[0] == "infrastructure_container_output" and item[1]["service"] == service
            ],
        )
    return [
        ("sealed_runtime_opening", dict(binding=binding, infrastructure_inventory=inventory), b""),
        *rows,
    ]


def test_verified_content_still_depends_on_all_eight_independent_EOF_sources() -> None:
    rows = protected_memory_records({"run_id": "memory-run"})
    report = _Report()
    replay_infrastructure(rows, report)
    assert not report.gaps and not report.violations
    assert len(report.members) == 8
    assert Counter(m.native_identity["service"] for m in report.members.values()) == {
        "postgres": 2,
        "keycloak": 2,
        "temporal": 2,
        "seaweedfs": 2,
    }


@pytest.mark.parametrize("source", ["original", "absent", "wrong_run", "too_late"])
def test_sealed_queue_deletion_requires_exact_opening_original(source: str) -> None:
    import base64
    from uuid import uuid4

    from gridcrew_observability.privacy_temporal_queue_rows import DIRECTORY_FILE, QueueInfo

    from tests.test_m3_temporal_server_logs import record

    run, ns = str(uuid4()), uuid4()
    name = f"gridcrew-m3-agent-usage-v2:{uuid4().hex}-{uuid4().hex}"
    deletion = record(
        "taskqueue deleted",
        "service/worker/scanner/taskqueue/handler.go:102",
        service="worker",
        **{
            "wf-namespace-id": str(ns),
            "wf-task-queue-type": "Workflow",
            "wf-task-queue-name": name,
        },
    )
    rows = protected_memory_records(
        {"run_id": run}, temporal_stdout=b"2026-11-02T01:00:01Z " + raw(deletion) + b"\n"
    )
    basis = next(i for i, r in enumerate(rows) if r[0] == "infrastructure_byte_verification_basis")
    restored = next(i for i, r in enumerate(rows) if r[0] == "infrastructure_restoration_basis")
    original = next(i for i, r in enumerate(rows) if r[0] == "infrastructure_restoration_original")
    kind, context, body = rows[basis]
    proof = json.loads(body)
    proof["network_id"] = "test-network"
    container = proof["containers"]
    rows[basis] = kind, context, raw(proof)
    context["resource_proof_sha256"] = digest(raw(proof))
    entry, basis_meta, binding = rows[restored]
    header = json.loads(binding) | {
        "resources_sha256": digest(raw(proof)),
        "restoration_armed_at": "2026-11-02T01:00:03Z",
    }
    rows[restored] = entry, basis_meta, raw(header)
    rows[original] = rows[original][0], rows[original][1], raw(header)
    checksums = basis_meta["original_checksums"]
    checksums["source-binding.json"] = digest(raw(header))
    files: dict[str, Any] = {
        "inventory-before.json": {
            "networks": {"test-network": {"containers": {r["id"]: {} for r in container.values()}}}
        }
    }
    native = QueueInfo(namespace_id=str(ns), name=name, task_type=1, kind=2)
    if source != "absent":
        files[DIRECTORY_FILE] = dict(
            profile="gridcrew.temporal.opening-queues.v1",
            run_id=str(uuid4()) if source == "wrong_run" else run,
            postgres_id=container["postgres"]["id"],
            temporal_id=container["temporal"]["id"],
            namespace_id=str(ns),
            captured_at="2026-11-02T01:00:02Z"
            if source == "too_late"
            else context["run_opened_at"],
            rows=[
                dict(
                    store=1,
                    key=base64.b64encode(ns.bytes + name.encode() + b"\x01").decode(),
                    data=base64.b64encode(native.SerializeToString()).decode(),
                )
            ],
        )
    for filename, document in files.items():
        rows.append(
            ("infrastructure_restoration_original", {"source_name": filename}, raw(document))
        )
        checksums[filename] = digest(raw(document))
    rows[0][1]["processes"] = [{"role": "agent", "identity": {"uid": 1, "pid": 2}}]
    rows.append(
        (
            "runtime_native_client",
            dict(
                namespace=context["namespace"],
                process_uid=1,
                process_pid=2,
                identity="gridcrew-m3-agent-usage-v2:" + uuid4().hex,
                namespace_directory={
                    "profile": "gridcrew.runtime.namespace-directory.v1",
                    "entries": [{"name": context["namespace"], "namespace_id": str(ns)}],
                },
            ),
            b"",
        )
    )
    report = _Report()
    replay_infrastructure(rows, report)
    assert not report.violations
    if source == "original":
        assert not report.gaps
    else:
        assert "temporal_queue_identity_not_native_bound" in report.gaps


def test_infrastructure_member_faces_match_the_actual_host_reader_contract() -> None:
    rows = protected_memory_records({"run_id": "memory-run"})
    report = decode_sealed_host(rows)
    infrastructure = [
        member
        for member in report.members
        if member.native_identity.get("family") == "infrastructure_container_output"
    ]
    assert len(infrastructure) == 8
    assert {member.face for member in infrastructure} == {"process_outputs"}
    assert all(member.face in RUNTIME_FACES for member in report.members)


@pytest.mark.parametrize(
    "damage", ["missing_stream", "duplicate_file", "changed_original", "other_run"]
)
def test_original_byte_or_binding_damage_never_qualifies_empty_stream(damage: str) -> None:
    rows = protected_memory_records({"run_id": "memory-run"})
    if damage == "missing_stream":
        rows.remove(next(r for r in rows if r[0] == "infrastructure_container_output"))
    elif damage == "duplicate_file":
        rows.append(next(r for r in rows if r[0] == "infrastructure_stream_original"))
    elif damage == "changed_original":
        i = next(i for i, r in enumerate(rows) if r[0] == "infrastructure_stream_original")
        rows[i] = (rows[i][0], rows[i][1], b"changed original")
    else:
        rows[0][1]["binding"] = {"run_id": "other-run"}
    report = _Report()
    replay_infrastructure(rows, report)
    assert report.gaps
    assert "empty_stream_requires_independent_source_inventory" in report.gaps


def test_default_host_keeps_actual_credential_violation_when_native_proof_is_damaged() -> None:
    rows = protected_memory_records({"run_id": "memory-run"})
    rows = [r for r in rows if r[0] != "infrastructure_restoration_basis"]
    i = next(i for i, r in enumerate(rows) if r[0] == "infrastructure_container_output")
    rows[i] = (rows[i][0], rows[i][1], b"2026-11-02T01:00:01Z api_key=example-private-value\n")
    result = decode_sealed_host(rows)
    assert "infrastructure_explicit_credential_carrier" in result.violations
    assert "infrastructure_original_source_unavailable" in result.unavailable_codes
    assert all(
        "example-private-value" not in code
        for code in (*result.violations, *result.unavailable_codes)
    )


def test_native_endpoint_and_collection_context_cannot_be_learned_from_log_values() -> None:
    proof = {
        "network_id": "owned-network",
        "containers": {
            "temporal": {"id": "temporal-id"},
            "seaweedfs": {"id": "seaweed-id"},
        },
    }
    inventory = {
        "networks": {
            "owned-network": {
                "containers": {
                    "temporal-id": {"IPv4Address": "172.18.0.2/16", "IPv6Address": ""},
                    "seaweed-id": {"IPv4Address": "172.18.0.3/16", "IPv6Address": ""},
                    "foreign-id": {"IPv4Address": "172.18.0.99/16", "IPv6Address": ""},
                }
            }
        }
    }
    records = [
        (
            "physical_inventory_page",
            {"inventory_phase": phase, "bucket": "synthetic-owned-bucket"},
            b"",
        )
        for phase in ("opening", "closing")
    ]
    records.append(("infrastructure_container_output", {"address": "172.18.0.99:7239"}, b"foreign"))
    native = _native_semantic_context(proof, {"inventory-before.json": raw(inventory)}, records)
    assert "172.18.0.2:7239" in native["native_endpoint_addresses"]
    assert "172.18.0.99:7239" not in native["native_endpoint_addresses"]
    assert native["seaweed_collection"] == "synthetic-owned-bucket"
    assert native["seaweed_master_address"] == "172.18.0.3:9333"
    assert native["seaweed_s3_address"] == "172.18.0.3:8333"
    transient = "synthetic/_staging/version/contenthash"
    records.append(
        (
            "object_sdk_start",
            {
                "request_json": json.dumps(
                    {
                        "Bucket": "synthetic-owned-bucket",
                        "Key": transient,
                        "CopySource": {
                            "Bucket": "synthetic-owned-bucket",
                            "Key": "synthetic/prior/hash",
                        },
                    }
                )
            },
            b"",
        )
    )
    records.append(
        (
            "object_sdk_start",
            {
                "request_json": json.dumps(
                    {
                        "Bucket": "foreign-bucket",
                        "Key": "foreign/body",
                    }
                )
            },
            b"",
        )
    )
    native = _native_semantic_context(proof, {"inventory-before.json": raw(inventory)}, records)
    assert native["seaweed_object_keys"] == (transient, "synthetic/prior/hash")
    invalid = (
        "object_sdk_start",
        {
            "request_json": json.dumps(
                {
                    "Bucket": "synthetic-owned-bucket",
                    "Key": "synthetic/../foreign/body",
                }
            )
        },
        b"",
    )
    with pytest.raises(ValueError, match="infrastructure_original_source_unavailable"):
        _native_semantic_context(
            proof, {"inventory-before.json": raw(inventory)}, [*records, invalid]
        )
    records.append(
        ("physical_inventory_page", {"inventory_phase": "closing", "bucket": "different"}, b"")
    )
    unbound = _native_semantic_context(proof, {"inventory-before.json": raw(inventory)}, records)
    assert "seaweed_collection" not in unbound


@pytest.mark.asyncio
async def test_formal_encoder_checks_original_coverage_on_write_and_protected_read() -> None:
    f = await prepare()
    rows = protected_memory_records(f.binding.model_dump(mode="json"))
    original = f.originals[0]
    events = tuple(
        sources.SealedNativeEvent(k, "source_collection", p, b, original[0], original[1], n, ())
        for n, (k, p, b) in enumerate(rows, 1)
    )
    inventory = rows[0][1]["infrastructure_inventory"]
    sources._verify_closed_infrastructure_originals(f.binding, events, inventory)
    bad = copy.deepcopy(inventory)
    bad["oidc"]["coverage"] = "renamed_inventory_only"
    with pytest.raises(InvalidMutation, match="cannot substitute"):
        sources._verify_closed_infrastructure_originals(f.binding, events, bad)
    changed = list(events)
    i = next(i for i, e in enumerate(events) if e.kind == "infrastructure_restoration_original")
    changed[i] = replace(changed[i], raw=b"changed source binding")
    with pytest.raises(InvalidMutation, match="source inventory differs"):
        sources._verify_closed_infrastructure_originals(f.binding, tuple(changed), inventory)


@pytest.mark.asyncio
async def test_encoder_retains_private_proof_purpose_and_only_suffix_is_business_output() -> None:
    f = await prepare()
    producer, epoch = f.originals[0][:2]
    for kind, purpose in (
        ("infrastructure_stream_original", "source_collection"),
        ("infrastructure_restoration_original", "source_collection"),
        ("infrastructure_restoration_basis", "source_collection"),
        ("infrastructure_container_output", "business"),
    ):
        framed = sources._frame_native_original(
            f.binding,
            producer,
            epoch,
            kind,
            {},
            b"synthetic-original",
            previous="0" * 64,
            sequence=1,
        )
        assert framed and all(row.purpose == purpose for row in framed)


@pytest.mark.parametrize(
    "changed",
    [
        ("gridcrew_observability", "privacy_infrastructure_streams.py"),
        ("gridcrew_observability", "privacy_infrastructure_logs.py"),
        ("gridcrew_observability", "privacy_infrastructure_replay.py"),
        ("gridcrew_observability", "privacy_artifact_staging.py"),
        ("gridcrew_worker_agent", "evaluation_infrastructure_restore.py"),
        ("gridcrew_worker_agent", "evaluation_privacy_sealing.py"),
        ("gridcrew_observability", "privacy_infrastructure_text.py"),
        ("gridcrew_observability", "privacy_temporal_server_logs.py"),
        ("gridcrew_observability", "privacy_temporal_sdk_logs.py"),
        ("gridcrew_observability", "privacy_infrastructure_configuration.py"),
        ("scripts", "m3_infrastructure_capture.py"),
        ("scripts", "m3_infrastructure_semantic_configuration.py"),
        ("scripts", "m3_artifact_staging_history.py"),
    ],
)
def test_infrastructure_verifier_change_invalidates_the_frozen_witness_pin(
    monkeypatch: pytest.MonkeyPatch, changed: tuple[str, str]
) -> None:
    before = privacy_witness_verifier_checksum()
    original = resources._resource_bytes

    def modified(package: str, name: str) -> bytes:
        body = original(package, name)
        return body + b"\n# different installed verifier\n" if (package, name) == changed else body

    monkeypatch.setattr(resources, "_resource_bytes", modified)
    assert privacy_witness_verifier_checksum() != before


def test_independent_configuration_supplies_only_owned_aliases_and_ports_to_log_context() -> None:
    from gridcrew_observability.privacy_infrastructure_configuration import (
        encode_configuration_originals,
    )

    from tests.test_m3_infrastructure_configuration import BINARY, BINARY_SHA, SOCKET, capture

    selected = capture()
    epoch = json.loads(selected.before_inspect_raw)
    proof = {
        "network_id": "d" * 64,
        "containers": {
            "temporal": {"id": epoch["id"], "image_id": epoch["image"]},
            "seaweedfs": {"id": "f" * 64, "image_id": "sha256:" + "1" * 64},
        },
    }
    inventory = {
        "networks": {
            "d" * 64: {
                "containers": {
                    epoch["id"]: {"IPv4Address": "172.18.0.2/16", "IPv6Address": ""},
                    "f" * 64: {"IPv4Address": "172.18.0.3/16", "IPv6Address": ""},
                }
            }
        }
    }
    files = {
        "configuration-temporal.json": encode_configuration_originals(selected),
        "capture-temporal/opening.inspect.json": selected.before_inspect_raw,
        "inventory-before.json": raw(inventory),
    }
    context = {"docker_binary": BINARY, "docker_socket": SOCKET, "docker_binary_sha256": BINARY_SHA}
    native = _native_semantic_context(proof, files, (), context)
    assert "synthetic-temporal:6939" in native["native_endpoint_addresses"]
    assert "172.18.0.2:6939" in native["native_endpoint_addresses"]
    assert "[fd00::2]:6939" not in native["native_endpoint_addresses"]
    with pytest.raises(ValueError):
        _native_semantic_context(proof, files, (), {**context, "docker_binary_sha256": "9" * 64})
