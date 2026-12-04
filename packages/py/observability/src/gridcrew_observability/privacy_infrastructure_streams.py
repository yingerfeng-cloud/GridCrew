"""Finite seven-container original-byte checks; this never establishes log privacy.

Inputs must come from the collector's protected native source (including S7's
opaque snapshot receipts before archival). A JSON label/hash is not provenance.
No Docker, filesystem, service, model or business-epoch operation occurs here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

LONG = frozenset({"postgres", "keycloak", "temporal", "seaweedfs"})
INITIALIZERS = frozenset({"keycloak-init", "temporal-schema", "temporal-namespace"})
STREAMS = ("stdout", "stderr")
EPOCH_FIELDS = frozenset(
    {
        "id",
        "image",
        "started_at",
        "finished_at",
        "running",
        "container_pid",
        "exit_code",
        "oom",
        "restart_count",
        "tty",
        "logging",
    }
)


@dataclass(frozen=True)
class ContainerStreamEvidence:
    report: Mapping[str, Any]
    files: Mapping[str, bytes]
    report_raw: bytes | None = None


@dataclass(frozen=True)
class ContainerSuffix:
    service: str
    container_id: str
    image_id: str
    container_started_at: str
    stream: str
    raw: bytes
    cut_at_A: int | None
    attachment_B_bytes: int


@dataclass(frozen=True)
class InfraStreamVerification:
    run_opened_at: str
    resource_proof_sha256: str
    suffixes: tuple[ContainerSuffix, ...]
    initializer_nonparticipants: tuple[str, ...]
    structural_unavailable: tuple[str, ...]
    provenance_unavailable: tuple[str, ...]
    semantic_unavailable: tuple[str, ...]
    record_checksums: tuple[tuple[str, str], ...]

    @property
    def unavailable_codes(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                set(
                    (
                        *self.structural_unavailable,
                        *self.provenance_unavailable,
                        *self.semantic_unavailable,
                    )
                )
            )
        )

    @property
    def privacy_status(self) -> Literal["unavailable"]:
        return "unavailable"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _need(value: Any, code: str) -> None:
    if not value:
        raise ValueError(code)


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        _need(key not in value, "duplicate_original_JSON_key")
        value[key] = item
    return value


def _nonfinite(_value: str) -> None:
    raise ValueError("nonfinite_original_JSON_value")


def _json(raw: bytes) -> Any:
    _need(type(raw) is bytes and len(raw) <= 131072, "bounded_original_JSON_required")
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite)


def _time(value: Any) -> datetime:
    _need(isinstance(value, str) and not value.startswith("0001-"), "native_time_unavailable")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _need(result.tzinfo is not None, "native_time_timezone_unavailable")
    return result


def _ref(files: Mapping[str, bytes], reference: Any, filename: str) -> bytes:
    _need(
        isinstance(reference, dict) and reference.get("file") == filename,
        "original_file_reference_differs",
    )
    raw = files[filename]
    _need(
        type(raw) is bytes
        and type(reference.get("bytes")) is int
        and reference.get("bytes") == len(raw)
        and reference.get("sha256") == _sha(raw),
        "original_file_bytes_or_hash_differs",
    )
    return raw


def _epoch(raw: bytes, resource: Mapping[str, Any], *, terminal: bool) -> dict[str, Any]:
    value = _json(raw)
    _need(
        isinstance(value, dict) and set(value) == EPOCH_FIELDS,
        "complete_native_inspect_projection_required",
    )
    _need(
        (value["id"], value["image"]) == (resource["id"], resource["image_id"]),
        "independent_container_identity_differs",
    )
    _need(
        re.fullmatch(r"[0-9a-f]{64}", value["id"])
        and re.fullmatch(r"sha256:[0-9a-f]{64}", value["image"]),
        "native_container_ID_image_unavailable",
    )
    _time(value["started_at"])
    _need(
        type(value["restart_count"]) is int
        and value["restart_count"] == 0
        and value["tty"] is False
        and value["oom"] is False,
        "native_restart_TTY_OOM_profile_differs",
    )
    _need(
        value["logging"]
        in ({"Type": "local", "Config": {}}, {"Type": "local", "Config": {"mode": "blocking"}}),
        "native_local_blocking_profile_unavailable",
    )
    _need(
        type(value["container_pid"]) is int and type(value["exit_code"]) is int,
        "native_PID_exit_type_differs",
    )
    if terminal:
        _need(
            value["running"] is False and value["container_pid"] == 0,
            "original_container_not_terminal",
        )
        _need(
            _time(value["finished_at"]) > _time(value["started_at"]),
            "native_terminal_time_unavailable",
        )
        _need(value["exit_code"] in (0, 143), "normal_container_exit_unavailable")
    else:
        _need(
            value["running"] is True and value["container_pid"] > 0,
            "original_container_not_running",
        )
    return cast(dict[str, Any], value)


def verify_infra_streams(
    resource_proof_raw: bytes,
    run_opened_at: str,
    evidence: Mapping[str, ContainerStreamEvidence],
    *,
    expected_resource_proof_sha256: str,
    docker_binary: str,
    docker_socket: str,
    docker_binary_sha256: str,
    follower_uid: int,
    follower_parent_pid: int,
) -> InfraStreamVerification:
    """Verify complete original bytes against the host's frozen resource selection.

    ``expected_resource_proof_sha256`` is selected before business dispatch by
    the owned host, bound to its same-Run restoration capability. It is never a
    caller's replacement inventory. This pure check alone proves no provenance,
    log-content privacy, or business-window opening.
    """
    errors: set[str] = set()
    provenance: set[str] = set()
    suffixes: list[ContainerSuffix] = []
    init: list[str] = []
    checksums: list[tuple[str, str]] = []
    proof_sha = _sha(resource_proof_raw)
    try:
        _need(
            isinstance(expected_resource_proof_sha256, str)
            and re.fullmatch(r"[0-9a-f]{64}", expected_resource_proof_sha256)
            and proof_sha == expected_resource_proof_sha256,
            "exact_independent_resource_proof_required",
        )
        proof = _json(resource_proof_raw)
        _need(
            proof["complete"] is True and set(proof["containers"]) == LONG | INITIALIZERS,
            "independent_seven_resource_roster_differs",
        )
        opening_time = _time(run_opened_at)
        _need(set(evidence) == LONG | INITIALIZERS, "seven_container_source_set_not_exact")
        _need(
            docker_binary.startswith("/")
            and docker_socket.startswith("unix:///")
            and re.fullmatch(r"[0-9a-f]{64}", docker_binary_sha256),
            "pinned_local_Docker_binding_required",
        )
        _need(
            type(follower_uid) is int
            and follower_uid >= 0
            and type(follower_parent_pid) is int
            and follower_parent_pid > 0,
            "owned_follower_parent_binding_required",
        )
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        return InfraStreamVerification(
            run_opened_at,
            proof_sha,
            (),
            (),
            ("independent_resource_or_opening_binding_unavailable",),
            (),
            ("infrastructure_log_semantics_unclassified",),
            (),
        )
    for service in sorted(LONG | INITIALIZERS):
        try:
            item = evidence[service]
            report, files = item.report, item.files
            if item.report_raw is not None:
                _need(
                    _json(item.report_raw) == report, "declared_report_differs_from_original_bytes"
                )
                if "result.json" not in files:
                    checksums.append((service + "/result.json", _sha(item.report_raw)))
                else:
                    _need(files["result.json"] == item.report_raw, "original_report_bytes_differ")
            elif report.get("source_kind") == "pinned_docker_cli":
                provenance.add(service + ":native_report_original_bytes_unavailable")
            for filename, raw in sorted(files.items()):
                _need(
                    isinstance(filename, str)
                    and "/" not in filename
                    and filename not in {".", ".."}
                    and type(raw) is bytes,
                    "controlled_original_file_set_required",
                )
                checksums.append((service + "/" + filename, _sha(raw)))
            resource = proof["containers"][service]
            observations = report["native_observations"]
            refs = report["native_inspect_files"]
            phases = (
                {"opening", "closing"}
                if service in INITIALIZERS
                else {"opening", "attached", "closing", "eof-stdout", "eof-stderr"}
            )
            _need(
                set(observations) == set(refs) == phases,
                "complete_native_inspect_phase_set_required",
            )
            parsed = {}
            for phase in sorted(phases):
                raw = _ref(files, refs[phase], phase + ".inspect.json")
                row = _epoch(
                    raw,
                    resource,
                    terminal=service in INITIALIZERS or phase not in {"opening", "attached"},
                )
                _need(row == observations[phase], "declared_inspect_differs_from_original_bytes")
                parsed[phase] = row
            start = parsed["opening"]["started_at"]
            _need(
                all(
                    row["started_at"] == start and row["logging"] == parsed["opening"]["logging"]
                    for row in parsed.values()
                ),
                "native_container_epoch_changed",
            )
            _need(
                (report["container_id"], report["container_started_at"]) == (resource["id"], start),
                "declared_container_epoch_differs",
            )
            _need(_time(start) < opening_time, "container_epoch_not_before_Run_opening")
            kind = report["source_kind"]
            _need(
                kind in {"pinned_docker_cli", "explicit_software_port"},
                "native_source_profile_unavailable",
            )
            if kind != "pinned_docker_cli":
                provenance.add(service + ":software_port_not_native_source_attestation")
            if service in INITIALIZERS:
                _need(
                    parsed["opening"] == parsed["closing"]
                    and parsed["closing"]["exit_code"] == 0
                    and _time(parsed["closing"]["finished_at"]) < opening_time,
                    "initializer_not_same_epoch_finished_before_Run",
                )
                init.append(service)
                continue
            _need(
                report["status"] == "closed_stream_evidence" and report["unavailable_codes"] == [],
                "producer_native_stream_unavailable",
            )
            _need(
                all(
                    parsed[p]["finished_at"] == parsed["closing"]["finished_at"]
                    for p in ("eof-stdout", "eof-stderr")
                ),
                "EOF_terminal_epoch_differs",
            )
            _need(
                _time(parsed["closing"]["finished_at"]) >= opening_time
                and _time(report["attached_at"]) <= opening_time,
                "Run_window_attachment_or_terminal_time_differs",
            )
            command = [
                docker_binary,
                "--host",
                docker_socket,
                "logs",
                "--follow",
                "--timestamps",
                resource["id"],
            ]
            identity = report["follower_identity"]
            _need(
                _json(files["command.json"]) == command
                and _json(files["follower-identity.json"]) == identity
                and identity["argv"] == command,
                "exact_native_follower_command_differs",
            )
            ps = bytes.fromhex(identity["ps_stdout_hex"])
            parts = ps.decode().strip().split(None, 7)
            _need(
                len(parts) == 8
                and _sha(ps) == identity["ps_sha256"]
                and type(identity["pid"]) is int
                and identity["pid"] > 0,
                "native_follower_ps_original_unavailable",
            )
            _need(
                int(parts[0]) == identity["uid"] == follower_uid
                and int(parts[1]) == identity["ppid"] == follower_parent_pid
                and " ".join(parts[2:7]) == identity["native_started"]
                and parts[7] == identity["native_command"] == " ".join(command),
                "native_follower_identity_binding_differs",
            )
            wait = report["native_wait"]
            _need(
                isinstance(wait, (list, tuple))
                and len(wait) == 2
                and wait[0] == identity["pid"]
                and type(wait[1]) is int
                and 0 <= wait[1] <= 65535
                and os.WIFEXITED(wait[1])
                and os.WEXITSTATUS(wait[1]) == 0,
                "native_follower_normal_wait_zero_unavailable",
            )
            snapshots: dict[str, dict[str, bytes]] = {}
            _need(
                set(report["snapshot_files"]) == {"A", "B"},
                "complete_native_A_B_snapshots_required",
            )
            for label in ("A", "B"):
                binding = report["snapshot_files"][label]
                fact_raw = _ref(files, binding["facts"], "snapshot-" + label + "-facts.json")
                facts = _json(fact_raw)
                _need(
                    facts["container_epoch"] == parsed["opening"] and facts["source_kind"] == kind,
                    "snapshot_native_epoch_or_source_differs",
                )
                for phase in ("before", "after"):
                    raw = _ref(
                        files,
                        binding["native_inspect_files"][phase],
                        "snapshot-" + label + "-" + phase + ".inspect.json",
                    )
                    _need(
                        _epoch(raw, resource, terminal=False) == parsed["opening"],
                        "snapshot_native_inspect_epoch_differs",
                    )
                if kind == "pinned_docker_cli":
                    execution = facts["execution"]
                    _need(
                        facts["command"]
                        == [
                            docker_binary,
                            "--host",
                            docker_socket,
                            "logs",
                            "--timestamps",
                            resource["id"],
                        ]
                        and facts["socket"] == docker_socket
                        and facts["binary_sha256"] == docker_binary_sha256,
                        "snapshot_command_must_be_complete_no_tail_since_until",
                    )
                    _need(
                        type(execution["pid"]) is int
                        and execution["pid"] > 0
                        and execution["parent_pid"] == follower_parent_pid
                        and execution["uid"] == follower_uid
                        and execution["exit_code"] == 0
                        and execution["stdout_eof"] is True
                        and execution["stderr_eof"] is True
                        and _time(execution["started_at"])
                        <= _time(execution["finished_at"])
                        <= _time(report["attached_at"]),
                        "native_snapshot_normal_exit_EOF_or_identity_unavailable",
                    )
                else:
                    provenance.add(service + ":snapshot_" + label + "_native_call_unavailable")
                streams = {}
                for stream in STREAMS:
                    file = stream + (".prefix.bin" if label == "A" else ".snapshot-B.bin")
                    raw = _ref(files, binding["streams"][stream], file)
                    _need(
                        facts["streams"][stream] == {"bytes": len(raw), "sha256": _sha(raw)},
                        "snapshot_split_bytes_or_hash_differs",
                    )
                    streams[stream] = raw
                snapshots[label] = streams
            _need(any(snapshots["A"].values()), "independent_nonempty_A_boundary_unavailable")
            _need(set(report["streams"]) == set(STREAMS), "two_original_follower_streams_required")
            pending = []
            for stream in STREAMS:
                a, b = snapshots["A"][stream], snapshots["B"][stream]
                full = files[stream + ".bin"]
                row = report["streams"][stream]
                suffix = files[stream + ".run-suffix.bin"]
                _need(
                    len(full) <= 134217728 and b.startswith(a) and full.startswith(b),
                    "A_B_or_follower_bytes_missing_reordered_or_rotated",
                )
                _need(
                    row["bytes"] == row["observed_bytes"] == len(full)
                    and row["sha256"] == row["observed_sha256"] == _sha(full),
                    "follower_original_stream_truncated_or_changed",
                )
                _need(
                    row["prefix_bytes"] == len(a)
                    and row["prefix_sha256"] == _sha(a)
                    and row["attachment_prefix_bytes"] == len(b)
                    and row["attachment_prefix_sha256"] == _sha(b)
                    and row["pre_follow_growth_bytes"] == len(b) - len(a)
                    and row["prefix_matched"] is True,
                    "independent_A_and_complete_B_attachment_differs",
                )
                _need(
                    _time(row["eof_at"]) >= _time(parsed["closing"]["finished_at"]),
                    "actual_stream_EOF_unavailable",
                )
                _need(
                    row["run_suffix_file"] == stream + ".run-suffix.bin"
                    and row["run_suffix_offset"] == len(a)
                    and suffix == full[len(a) :]
                    and row["run_suffix_bytes"] == len(suffix)
                    and row["run_suffix_sha256"] == _sha(suffix),
                    "A_boundary_suffix_discards_growth_or_changes_original_bytes",
                )
                pending.append(
                    ContainerSuffix(
                        service,
                        resource["id"],
                        resource["image_id"],
                        start,
                        stream,
                        suffix,
                        len(a),
                        len(b),
                    )
                )
            suffixes.extend(pending)
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            UnicodeError,
            RecursionError,
        ) as error:
            code = (
                str(error)
                if type(error) is ValueError and re.fullmatch(r"[A-Za-z0-9_]+", str(error))
                else "originals_missing_or_invalid"
            )
            errors.add(service + ":" + code)
            # Keep observable bytes for classification even when identity/wait
            # or A/B evidence is bad. Never guess an exclusion boundary then.
            entry = evidence.get(service)
            if entry is not None:
                for stream in STREAMS:
                    retained_bytes = entry.files.get(stream + ".bin")
                    if isinstance(retained_bytes, bytes):
                        suffixes.append(
                            ContainerSuffix(
                                service,
                                proof["containers"][service]["id"],
                                proof["containers"][service]["image_id"],
                                str(entry.report.get("container_started_at", "unavailable")),
                                stream,
                                retained_bytes,
                                None,
                                0,
                            )
                        )
    return InfraStreamVerification(
        run_opened_at,
        proof_sha,
        tuple(suffixes),
        tuple(init),
        tuple(sorted(errors)),
        tuple(sorted(provenance)),
        ("infrastructure_log_semantics_unclassified",),
        tuple(checksums),
    )
