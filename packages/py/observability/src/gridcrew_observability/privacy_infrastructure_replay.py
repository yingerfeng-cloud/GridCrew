"""Replay protected infrastructure stream originals and finite log semantics.

The owned producer separately proves native provenance and restoration before
registration. This reader never turns a source label into either qualification.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, Literal, cast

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


def replay_infrastructure(records: Sequence[NativeRecord], report: Any) -> None:
    selected = [r for r in records if r[0].startswith("infrastructure_")]
    if not selected:
        return
    known = {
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
    complete = False
    try:
        basis = [r for r in selected if r[0] == "infrastructure_byte_verification_basis"]
        restored = [r for r in selected if r[0] == "infrastructure_restoration_basis"]
        openings = [r for r in records if r[0] == "sealed_runtime_opening"]
        _need(len(basis) == len(restored) == len(openings) == 1)
        context, proof_raw = basis[0][1], basis[0][2]
        resources = _json(proof_raw)["containers"]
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
            ),
        )
        report.violations.update(content.violation_codes)
        report.gaps.update(
            code
            for code in content.unavailable_codes
            if not (complete and code == "empty_stream_requires_independent_source_inventory")
        )
        report.member(
            "logs",
            {
                "family": "infrastructure_container_output",
                "service": service,
                "stream": stream,
                "container_id": str(meta.get("container_id", "")),
                "container_started_at": str(meta.get("started_at", "")),
            },
            raw,
        )
