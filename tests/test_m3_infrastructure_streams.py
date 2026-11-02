"""Memory-only originals exercise lossless boundaries, never native provenance.

No private harness, local resource inventory, Docker or filesystem is read.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from gridcrew_observability import privacy_infrastructure_streams as m


def raw(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True).encode()


def software_fixture() -> dict[str, Any]:
    # Software originals are deliberately independent of this machine's Docker
    # inventory and of the private acceptance harness.
    proof = raw(
        {
            "complete": True,
            "containers": {
                name: {"id": f"{index:064x}", "image_id": "sha256:" + f"{index + 20:064x}"}
                for index, name in enumerate(sorted(m.LONG | m.INITIALIZERS), 1)
            },
        }
    )
    resources = json.loads(proof)["containers"]
    values: dict[str, Any] = dict(
        resource_proof_raw=proof,
        expected_resource_proof_sha256=hashlib.sha256(proof).hexdigest(),
        run_opened_at="2026-11-02T01:00:00Z",
        evidence={},
        docker_binary="/synthetic-owned/docker",
        docker_socket="unix:///synthetic-owned/docker.sock",
        docker_binary_sha256="a" * 64,
        follower_uid=501,
        follower_parent_pid=666,
    )
    for number, service in enumerate(sorted(resources)):
        resource = resources[service]
        opening = dict(
            id=resource["id"],
            image=resource["image_id"],
            started_at="2026-11-02T00:00:00Z",
            finished_at="0001-01-01T00:00:00Z",
            running=True,
            container_pid=444,
            exit_code=0,
            oom=False,
            restart_count=0,
            tty=False,
            logging={"Type": "local", "Config": {}},
        )
        closing = {
            **opening,
            "finished_at": "2026-11-02T02:00:00Z",
            "running": False,
            "container_pid": 0,
        }
        files: dict[str, bytes] = {}

        def ref(file: str, content: bytes, destination: dict[str, bytes] = files) -> dict[str, Any]:
            destination[file] = content
            return dict(file=file, bytes=len(content), sha256=m._sha(content))

        report: dict[str, Any] = dict(
            container_id=resource["id"],
            container_started_at=opening["started_at"],
            source_kind="explicit_software_port",
            native_observations={},
            native_inspect_files={},
        )
        if service in m.INITIALIZERS:
            closing["finished_at"] = "2026-11-02T00:01:00Z"
            for phase in ("opening", "closing"):
                report["native_observations"][phase] = copy.deepcopy(closing)
                report["native_inspect_files"][phase] = ref(phase + ".inspect.json", raw(closing))
        else:
            for phase in ("opening", "attached", "closing", "eof-stdout", "eof-stderr"):
                value = opening if phase in {"opening", "attached"} else closing
                report["native_observations"][phase] = copy.deepcopy(value)
                report["native_inspect_files"][phase] = ref(phase + ".inspect.json", raw(value))
            command = [
                values["docker_binary"],
                "--host",
                values["docker_socket"],
                "logs",
                "--follow",
                "--timestamps",
                resource["id"],
            ]
            ps = ("501 666 Mon Nov 2 00:30:00 2026 " + " ".join(command) + "\n").encode()
            identity = dict(
                pid=10000 + number,
                ppid=666,
                uid=501,
                native_started="Mon Nov 2 00:30:00 2026",
                native_command=" ".join(command),
                argv=command,
                ps_sha256=m._sha(ps),
                ps_stdout_hex=ps.hex(),
            )
            files["command.json"], files["follower-identity.json"] = raw(command), raw(identity)
            report.update(
                status="closed_stream_evidence",
                follower_identity=identity,
                native_wait=[identity["pid"], 0],
                attached_at="2026-11-02T00:50:00Z",
                unavailable_codes=[],
                streams={},
                snapshot_files={},
            )
            a = {s: ("synthetic A " + s + "\n").encode() for s in m.STREAMS}
            b = {s: a[s] + ("A-to-B growth " + s + "\n").encode() for s in m.STREAMS}
            full = {s: b[s] + b"post-B binary\x00\xff\n" for s in m.STREAMS}
            for label, streams in (("A", a), ("B", b)):
                facts = dict(
                    source_kind="explicit_software_port",
                    command=None,
                    binary_sha256=None,
                    socket=None,
                    container_epoch=opening,
                    execution=None,
                    streams={s: dict(bytes=len(v), sha256=m._sha(v)) for s, v in streams.items()},
                )
                links = dict(
                    facts=ref("snapshot-" + label + "-facts.json", raw(facts)),
                    streams={},
                    native_inspect_files={},
                )
                for s, v in streams.items():
                    links["streams"][s] = ref(
                        s + (".prefix.bin" if label == "A" else ".snapshot-B.bin"), v
                    )
                for phase in ("before", "after"):
                    links["native_inspect_files"][phase] = ref(
                        "snapshot-" + label + "-" + phase + ".inspect.json", raw(opening)
                    )
                report["snapshot_files"][label] = links
            for s in m.STREAMS:
                files[s + ".bin"], files[s + ".run-suffix.bin"] = full[s], full[s][len(a[s]) :]
                suffix = files[s + ".run-suffix.bin"]
                report["streams"][s] = dict(
                    bytes=len(full[s]),
                    observed_bytes=len(full[s]),
                    sha256=m._sha(full[s]),
                    observed_sha256=m._sha(full[s]),
                    prefix_bytes=len(a[s]),
                    prefix_sha256=m._sha(a[s]),
                    attachment_prefix_bytes=len(b[s]),
                    attachment_prefix_sha256=m._sha(b[s]),
                    pre_follow_growth_bytes=len(b[s]) - len(a[s]),
                    prefix_matched=True,
                    eof_at="2026-11-02T02:00:00.1Z",
                    run_suffix_file=s + ".run-suffix.bin",
                    run_suffix_offset=len(a[s]),
                    run_suffix_bytes=len(suffix),
                    run_suffix_sha256=m._sha(suffix),
                )
        values["evidence"][service] = m.ContainerStreamEvidence(report, files)
    return values


def alter_inspect(evidence: Any, phase: str, **changes: Any) -> None:
    value = evidence.report["native_observations"][phase]
    value.update(changes)
    body = raw(value)
    evidence.files[phase + ".inspect.json"] = body
    evidence.report["native_inspect_files"][phase].update(bytes=len(body), sha256=m._sha(body))


def test_complete_bytes_keep_A_B_growth_and_binary_suffix_but_never_privacy_pass() -> None:
    result = m.verify_infra_streams(**software_fixture())
    assert result.structural_unavailable == ()
    assert len(result.suffixes) == 8 and len(result.initializer_nonparticipants) == 3
    assert all(
        row.raw.startswith(b"A-to-B growth ") and b"\x00\xff" in row.raw for row in result.suffixes
    )
    assert result.provenance_unavailable and result.semantic_unavailable
    assert result.privacy_status == "unavailable" and result.unavailable_codes


def test_missing_one_independent_container_cannot_be_silent_NA() -> None:
    data = software_fixture()
    del data["evidence"]["postgres"]
    assert m.verify_infra_streams(**data).structural_unavailable


def test_changed_stream_original_is_rejected() -> None:
    data = software_fixture()
    data["evidence"]["postgres"].files["stdout.bin"] += b"changed"
    result = m.verify_infra_streams(**data)
    assert result.structural_unavailable
    kept = next(
        row for row in result.suffixes if row.service == "postgres" and row.stream == "stdout"
    )
    assert kept.cut_at_A is None and kept.raw == data["evidence"]["postgres"].files["stdout.bin"]


def test_CLI_nonzero_wait_never_proves_normal_stream_close() -> None:
    data = software_fixture()
    data["evidence"]["postgres"].report["native_wait"][1] = 256
    assert any("wait_zero" in s for s in m.verify_infra_streams(**data).structural_unavailable)


def test_container_still_running_at_stream_EOF_is_unavailable() -> None:
    data = software_fixture()
    alter_inspect(data["evidence"]["postgres"], "eof-stdout", running=True, container_pid=444)
    assert m.verify_infra_streams(**data).structural_unavailable


def test_restart_same_ID_is_not_same_original_epoch() -> None:
    data = software_fixture()
    alter_inspect(data["evidence"]["postgres"], "closing", restart_count=1)
    assert m.verify_infra_streams(**data).structural_unavailable


def test_A_B_growth_cannot_be_discarded_even_with_new_full_and_suffix_hashes() -> None:
    data = software_fixture()
    e = data["evidence"]["postgres"]
    a = e.files["stdout.prefix.bin"]
    full = a + b"post-B binary\x00\xff\n"
    e.files["stdout.bin"] = full
    e.files["stdout.run-suffix.bin"] = full[len(a) :]
    e.report["streams"]["stdout"].update(
        bytes=len(full),
        observed_bytes=len(full),
        sha256=m._sha(full),
        observed_sha256=m._sha(full),
        run_suffix_bytes=len(full) - len(a),
        run_suffix_sha256=m._sha(full[len(a) :]),
    )
    assert m.verify_infra_streams(**data).structural_unavailable


def test_initializer_finished_after_Run_opening_cannot_be_NA() -> None:
    data = software_fixture()
    e = data["evidence"]["temporal-schema"]
    for phase in ("opening", "closing"):
        alter_inspect(e, phase, finished_at="2026-11-02T01:01:00Z")
    result = m.verify_infra_streams(**data)
    assert (
        result.structural_unavailable
        and "temporal-schema" not in result.initializer_nonparticipants
    )


def test_initializer_epoch_change_cannot_be_NA() -> None:
    data = software_fixture()
    alter_inspect(data["evidence"]["keycloak-init"], "closing", started_at="2026-11-01T00:00:00Z")
    assert m.verify_infra_streams(**data).structural_unavailable


def test_inspect_declared_object_must_match_complete_original_bytes() -> None:
    data = software_fixture()
    data["evidence"]["postgres"].report["native_observations"]["opening"]["tty"] = True
    assert m.verify_infra_streams(**data).structural_unavailable


def test_missing_second_EOF_and_foreign_native_ps_identity_are_not_accepted() -> None:
    data = software_fixture()
    data["evidence"]["postgres"].report["streams"]["stderr"]["eof_at"] = None
    assert m.verify_infra_streams(**data).structural_unavailable
    data = software_fixture()
    data["follower_uid"] = 123
    assert m.verify_infra_streams(**data).structural_unavailable


def test_changed_independent_resource_proof_cannot_supply_new_container_IDs() -> None:
    data = software_fixture()
    value = json.loads(data["resource_proof_raw"])
    value["containers"]["postgres"]["id"] = "a" * 64
    data["resource_proof_raw"] = raw(value)
    assert m.verify_infra_streams(**data).structural_unavailable


def test_expected_resource_selection_is_not_a_project_specific_constant() -> None:
    data = software_fixture()
    first = m.verify_infra_streams(**data)
    proof = json.loads(data["resource_proof_raw"])
    proof["deployment_reference"] = "another-controlled-local-deployment"
    data["resource_proof_raw"] = raw(proof)
    data["expected_resource_proof_sha256"] = hashlib.sha256(data["resource_proof_raw"]).hexdigest()
    second = m.verify_infra_streams(**data)
    assert not first.structural_unavailable and not second.structural_unavailable
    assert first.resource_proof_sha256 != second.resource_proof_sha256
    assert second.privacy_status == "unavailable"


def test_duplicate_JSON_or_nonfinite_original_cannot_supply_native_projection() -> None:
    for body in (b'{"complete":true,"complete":true}', b'{"complete":NaN}'):
        data = software_fixture()
        data["resource_proof_raw"] = body
        data["expected_resource_proof_sha256"] = hashlib.sha256(body).hexdigest()
        assert m.verify_infra_streams(**data).structural_unavailable


def test_unreadable_original_is_retained_without_inventing_a_cut_boundary() -> None:
    data = software_fixture()
    item = data["evidence"]["postgres"]
    item.files["opening.inspect.json"] = b"broken original"
    result = m.verify_infra_streams(**data)
    kept = [s for s in result.suffixes if s.service == "postgres"]
    assert result.structural_unavailable and len(kept) == 2
    assert all(s.cut_at_A is None for s in kept)
    assert {s.raw for s in kept} == {item.files[stream + ".bin"] for stream in m.STREAMS}


def test_report_original_keeps_whitespace_and_rejects_a_different_declared_object() -> None:
    data = software_fixture()
    item = data["evidence"]["postgres"]
    original = json.dumps(item.report, indent=2).encode() + b"\n"
    data["evidence"]["postgres"] = m.ContainerStreamEvidence(item.report, item.files, original)
    result = m.verify_infra_streams(**data)
    assert not result.structural_unavailable
    assert ("postgres/result.json", hashlib.sha256(original).hexdigest()) in result.record_checksums
    item.report["source_kind"] = "another-declared-source"
    assert m.verify_infra_streams(**data).structural_unavailable
