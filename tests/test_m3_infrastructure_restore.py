"""Same-Run restore algorithms with declared memory native/SQL/blob ports only.

No Docker, process, database, service or model is started. Native inspect/log
fields below are software inputs, not real infrastructure restoration evidence.
Only the native `_live` port is replaced; both capability verifiers run unchanged.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import pickle
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from gridcrew_api.privacy_http_inventory import route_inventory
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_sealed_sources import NativeBusinessClosure
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability.privacy_infrastructure_streams import verify_infra_streams
from gridcrew_worker_agent import evaluation_infrastructure_restore as m
from gridcrew_worker_agent import evaluation_privacy_parent as parent

from tests.test_m3_privacy_sealed_sources import prepare

SOFTWARE_TIME = datetime.now(UTC)


def stamp(delta: timedelta) -> str:
    return (SOFTWARE_TIME + delta).isoformat()


def raw(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def epoch(name: str, *, terminal: bool = False, restored: bool = False) -> dict[str, Any]:
    initializer = name in m.INIT
    return dict(
        id=sha(name.encode()),
        image="sha256:" + sha(("image:" + name).encode()),
        started_at=stamp(timedelta(days=-300))
        if initializer
        else stamp(timedelta(hours=2) if restored else timedelta(hours=-2)),
        finished_at=stamp(timedelta(days=-300, minutes=1))
        if initializer
        else (stamp(timedelta(hours=1)) if terminal else "0001-01-01T00:00:00Z"),
        running=not (terminal or initializer),
        container_pid=0 if terminal or initializer else os.getpid(),
        exit_code=0,
        oom=False,
        restart_count=0,
        tty=False,
        logging={"Type": "local", "Config": {}},
    )


def inventory(
    resources: dict[str, Any], *, restored: bool, restored_at: str | None = None
) -> dict[str, Any]:
    containers, endpoints = {}, {}
    for name, resource in resources["containers"].items():
        native = epoch(name, restored=restored)
        if restored and name in m.LONG and restored_at is not None:
            native["started_at"] = restored_at
        containers[resource["id"]] = {
            "id": native["id"],
            "image": native["image"],
            "name": name,
            "started": native["started_at"],
            "running": native["running"],
            "paused": False,
            "restarts": 0,
            "project": "explicit-memory-restore-port",
        }
        endpoints[resource["id"]] = {
            "Name": name,
            "EndpointID": sha(
                (name + ("restored" if restored and name in m.LONG else "old")).encode()
            ),
            "MacAddress": "02:42:ac:10:00:01",
            "IPv4Address": "172.16.0.2/16",
            "IPv6Address": "",
        }
    return {
        "containers": containers,
        "volumes": {"preserved-volume": {"name": "preserved-volume", "driver": "local"}},
        "networks": {
            resources["network_id"]: {
                "id": resources["network_id"],
                "name": "explicit-memory-network",
                "containers": endpoints,
                "driver": "bridge",
            }
        },
    }


def restoration_files(f: Any) -> dict[str, bytes]:
    """Full synthetic v3 reports/referenced originals for real parser checks."""
    files: dict[str, bytes] = {}
    files["source-binding.json"] = m.infrastructure_restore_source_binding(f.source.record, f.armed)
    db = dict(
        functions={"fixed": "original-function-body"},
        head=f.context.schema_head,
        identity={"database": "explicit-memory-database"},
        protected_13={str(n): "preserved" for n in range(13)},
        tables={str(n): "preserved" for n in range(141)},
        triggers={"fixed": "original-trigger"},
        unknown={"original-hold": "preserved"},
    )
    for phase in ("before", "after"):
        files[f"database-{phase}.json"] = raw(db)
        files[f"inventory-{phase}.json"] = raw(
            inventory(f.resources, restored=phase == "after", restored_at=f.restored_at)
        )
        files[f"initializers-{phase}.json"] = raw({name: epoch(name) for name in m.INIT})
    for name in m.INIT:
        folder, native = "capture-" + name, epoch(name)
        refs = {}
        for phase in ("opening", "closing"):
            filename, body = phase + ".inspect.json", raw(native)
            files[folder + "/" + filename] = body
            refs[phase] = dict(file=filename, bytes=len(body), sha256=sha(body))
        files[folder + "/result.json"] = raw(
            dict(
                container_id=native["id"],
                container_started_at=native["started_at"],
                source_kind="pinned_docker_cli",
                native_observations={phase: native for phase in ("opening", "closing")},
                native_inspect_files=refs,
            )
        )
    command = [f.context.docker_binary, "--host", f.context.docker_socket]
    for number, name in enumerate(sorted(m.LONG), 1):
        folder, old, end = "capture-" + name, epoch(name), epoch(name, terminal=True)
        end["finished_at"] = f.terminal_at

        def ref(filename: str, body: bytes, directory: str = folder) -> dict[str, Any]:
            files[directory + "/" + filename] = body
            return dict(file=filename, bytes=len(body), sha256=sha(body))

        native = {
            "opening": old,
            "attached": old,
            "closing": end,
            "eof-stdout": end,
            "eof-stderr": end,
        }
        inspect_refs = {
            phase: ref(phase + ".inspect.json", raw(value)) for phase, value in native.items()
        }
        streams, snapshot_refs = {}, {}
        prefix = {stream: (stream + "-old\n").encode() for stream in ("stdout", "stderr")}
        attachment = {stream: value + b"attachment\n" for stream, value in prefix.items()}
        for phase, source in (("A", prefix), ("B", attachment)):
            facts = dict(
                source_kind="pinned_docker_cli",
                command=[*command, "logs", "--timestamps", old["id"]],
                binary_sha256=f.context.docker_binary_sha256,
                socket=f.context.docker_socket,
                container_epoch=old,
                execution=dict(
                    pid=6000 + number * 2 + (phase == "B"),
                    parent_pid=f.context.follower_parent_pid,
                    uid=f.context.follower_uid,
                    started_at=(
                        datetime.fromisoformat(f.context.opened_at)
                        - timedelta(seconds=4 if phase == "A" else 2)
                    ).isoformat(),
                    finished_at=(
                        datetime.fromisoformat(f.context.opened_at)
                        - timedelta(seconds=3 if phase == "A" else 1)
                    ).isoformat(),
                    exit_code=0,
                    stdout_eof=True,
                    stderr_eof=True,
                ),
                streams={s: dict(bytes=len(body), sha256=sha(body)) for s, body in source.items()},
            )
            snapshot_refs[phase] = dict(
                facts=ref(f"snapshot-{phase}-facts.json", raw(facts)),
                native_inspect_files={
                    position: ref(f"snapshot-{phase}-{position}.inspect.json", raw(old))
                    for position in ("before", "after")
                },
                streams={
                    stream: ref(
                        stream + (".prefix.bin" if phase == "A" else ".snapshot-B.bin"), body
                    )
                    for stream, body in source.items()
                },
            )
        for stream in ("stdout", "stderr"):
            full = attachment[stream] + b"terminal-output\n"
            suffix = full[len(prefix[stream]) :]
            ref(stream + ".bin", full)
            ref(stream + ".run-suffix.bin", suffix)
            streams[stream] = dict(
                bytes=len(full),
                sha256=sha(full),
                observed_bytes=len(full),
                observed_sha256=sha(full),
                prefix_bytes=len(prefix[stream]),
                prefix_sha256=sha(prefix[stream]),
                attachment_prefix_bytes=len(attachment[stream]),
                attachment_prefix_sha256=sha(attachment[stream]),
                prefix_matched=True,
                run_suffix_file=stream + ".run-suffix.bin",
                run_suffix_bytes=len(suffix),
                run_suffix_sha256=sha(suffix),
                run_suffix_offset=len(prefix[stream]),
                pre_follow_growth_bytes=len(attachment[stream]) - len(prefix[stream]),
                eof_at=(datetime.fromisoformat(f.terminal_at) + timedelta(seconds=1)).isoformat(),
            )
        follower_id = 5000 + number
        follower_command = [*command, "logs", "--follow", "--timestamps", old["id"]]
        native_started = "Mon Nov 2 00:30:00 2026"
        ps = (
            f"{f.context.follower_uid} {f.context.follower_parent_pid} "
            + native_started
            + " "
            + " ".join(follower_command)
            + "\n"
        ).encode()
        identity = dict(
            pid=follower_id,
            uid=f.context.follower_uid,
            ppid=f.context.follower_parent_pid,
            argv=follower_command,
            native_started=native_started,
            native_command=" ".join(follower_command),
            ps_sha256=sha(ps),
            ps_stdout_hex=ps.hex(),
        )
        files[folder + "/command.json"] = raw(follower_command)
        files[folder + "/follower-identity.json"] = raw(identity)
        report = dict(
            status="closed_stream_evidence",
            source_kind="pinned_docker_cli",
            container_id=old["id"],
            container_started_at=old["started_at"],
            follower_identity=identity,
            native_wait=[follower_id, 0],
            attached_at=f.context.opened_at,
            streams=streams,
            native_observations=native,
            native_inspect_files=inspect_refs,
            snapshot_files=snapshot_refs,
            unavailable_codes=[],
            privacy_claim="not_established",
        )
        files[folder + "/result.json"] = raw(report)
        restored = epoch(name, restored=True)
        restored["started_at"] = f.restored_at
        files[name + "-restored.inspect.json"] = raw(dict(restored, health={"Status": "healthy"}))
        for verb in ("stop", "start"):
            expected = [*command, "container", verb]
            if verb == "stop":
                expected.extend(("--time", "30"))
            stdout, stderr = (f"{name}-native-action\n".encode(), b"")
            files[f"{verb}-{name}.stdout.bin"] = stdout
            files[f"{verb}-{name}.stderr.bin"] = stderr
            files[f"{verb}-{name}.result.json"] = raw(
                dict(
                    command=[*expected, old["id"]],
                    exit_code=0,
                    stdout_sha256=sha(stdout),
                    stderr_sha256=sha(stderr),
                )
            )
    return files


@pytest.fixture(params=(1, 4))
async def restoration(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Any:
    # Collection can precede this fixture by hours during the complete gate.
    # Keep synthetic stop/restore times relative to this execution's actual arm.
    monkeypatch.setattr(__name__ + ".SOFTWARE_TIME", datetime.now(UTC))
    source = await prepare()
    plan = compile_run_privacy_plan(source.record.snapshot)
    parents, live_calls = [], []

    def memory_live(process: Any) -> None:
        assert process.child.explicit_memory_native_port is True
        live_calls.append(process.producer)

    monkeypatch.setattr(parent, "_live", memory_live)
    for number, role in enumerate(
        (
            "api",
            "agent",
            *("tool" for _ in range(request.param)),
            "artifact",
            "dispatcher",
            "source",
            "source",
        )
    ):
        producer, startup = uuid4(), uuid4()
        cap = parent.OwnedProcessParent(parent._ISSUER)
        value = parent._Process(
            cast(Any, SimpleNamespace(explicit_memory_native_port=True)),
            dict(
                epoch=str(startup),
                identity=dict(pid=1000 + number, ppid=os.getpid(), uid=os.getuid()),
                binding=dict(role=role, source_checksum="b" * 64, descriptor_checksum="c" * 64),
            ),
            producer,
            {},
            os.getpid(),
        )
        parent._PROCESSES[cap] = value
        parents.append(cap)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.get("/software-only", operation_id="software_only")
    def endpoint() -> dict[str, str]:
        return {"source": "software-port"}

    actual_inventory, _ = route_inventory(app)
    api_epoch = parent._PROCESSES[parents[0]].opening["epoch"]
    opening = parent.bind_owned_opening(
        plan,
        parents,
        (
            (
                "http_opening",
                dict(
                    epoch=api_epoch,
                    run_id=str(plan.run_id),
                    plan_checksum=plan.checksum,
                    scope_checksum=payload_checksum(plan.scope.model_dump(mode="json")),
                    route_inventory=actual_inventory,
                ),
                raw(actual_inventory),
            ),
        ),
    )
    roster, _ = parent.verify_owned_opening(opening, plan)
    resources = dict(
        complete=True,
        containers={
            name: dict(
                id=epoch(name)["id"],
                image_id=epoch(name)["image"],
                reference="explicit-memory:" + name,
            )
            for name in m.LONG | m.INIT
        },
        network_id=sha(b"dedicated-software-network"),
        volumes={"preserved-volume": {"name": "preserved-volume", "driver": "local"}},
    )
    context = m.InfrastructureRestoreContext(
        raw(resources),
        "b" * 64,
        "software_schema_head",
        source.cap.namespace,
        stamp(timedelta(hours=-1)),
        "/software-not-executed/docker",
        "d" * 64,
        "unix:///software-not-opened/docker.sock",
        os.getuid(),
        os.getpid(),
        temporal_task_queues=("software-agent", "software-tool", "software-artifact"),
    )
    owned = m.prepare_infrastructure_restore(source.record, opening, context)
    armed = m.arm_after_business_closure(source.record, owned, source.cap)
    fixture = SimpleNamespace(
        source=source,
        plan=plan,
        parent_opening=opening,
        opening=owned,
        armed=armed,
        parents=parents,
        context=context,
        roster=roster,
        resources=resources,
        live_calls=live_calls,
        binding=raw(source.binding.model_dump(mode="json")),
        terminal_at=stamp(timedelta(hours=1)),
        restored_at=stamp(timedelta(hours=2)),
    )
    fixture.files = restoration_files(fixture)
    yield fixture
    for cap in parents:
        parent._PROCESSES.pop(cap, None)


def originals(f: Any, files: dict[str, bytes] | None = None) -> Any:
    return m.InfrastructureRestoreOriginals(f.binding, tuple((files or f.files).items()))


def verify(f: Any, files: dict[str, bytes] | None = None) -> Any:
    return m.verify_infrastructure_restore(
        f.source.record, f.armed, f.source.cap, originals(f, files)
    )


def test_same_run_opening_and_full_originals_issue_only_opaque_restore_cap(
    restoration: Any,
) -> None:
    f = restoration
    before = copy.deepcopy(f.files)
    header = json.loads(f.files["source-binding.json"])
    assert len(f.roster) in {7, 10}
    assert header["roster_checksum"] == payload_checksum(list(f.roster))
    assert header["temporal_task_queues"] == list(f.context.temporal_task_queues)
    assert header["docker_binary"] == f.context.docker_binary
    assert header["docker_socket"] == f.context.docker_socket
    assert header["docker_binary_sha256"] == f.context.docker_binary_sha256
    assert (header["follower_uid"], header["follower_parent_pid"]) == (
        f.context.follower_uid,
        f.context.follower_parent_pid,
    )
    restored = verify(f)
    assert (
        m.require_infrastructure_restored(
            restored, f.binding, run_checksum=f.source.record.receipt.checksum
        )
        is restored
    )
    assert f.files == before and len(f.live_calls) >= 14
    for cap in (f.opening, f.armed, restored):
        with pytest.raises(TypeError):
            pickle.dumps(cap)


@pytest.mark.parametrize(
    "bad", ["no_tool", "five_tools", "missing_api", "extra_agent", "extra_source"]
)
def test_restore_never_omits_core_roles_or_allows_unbounded_replicas(
    restoration: Any, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    f = restoration
    roster = list(copy.deepcopy(f.roster))
    if bad == "no_tool":
        roster = [row for row in roster if row["role"] != "tool"]
    elif bad == "missing_api":
        roster = [row for row in roster if row["role"] != "api"]
    elif bad == "five_tools":
        roster = [row for row in roster if row["role"] != "tool"]
        roster.extend({"role": "tool"} for _ in range(5))
    else:
        roster.append({"role": "agent" if bad == "extra_agent" else "source"})
    # Explicit native-port counterexample; no process/restore capability is issued.
    monkeypatch.setattr(m, "verify_owned_opening", lambda *args: (tuple(roster), ()))
    with pytest.raises(InvalidMutation, match="complete application parents"):
        m.prepare_infrastructure_restore(f.source.record, f.parent_opening, f.context)


@pytest.mark.parametrize("bad", [False, {}, None])
def test_booleans_or_uploaded_json_never_satisfy_collector_gate(restoration: Any, bad: Any) -> None:
    with pytest.raises(InvalidMutation):
        m.require_infrastructure_restored(
            bad, restoration.binding, run_checksum=restoration.source.record.receipt.checksum
        )


def test_same_type_unissued_opening_and_closure_shells_are_rejected(restoration: Any) -> None:
    f = restoration
    with pytest.raises(InvalidMutation):
        m.arm_after_business_closure(
            f.source.record, object.__new__(m.InfrastructureRestoreOpening), f.source.cap
        )
    with pytest.raises(InvalidMutation):
        m.verify_infrastructure_restore(
            f.source.record, f.armed, object.__new__(NativeBusinessClosure), originals(f)
        )
    with pytest.raises(InvalidMutation):
        m.verify_infrastructure_restore(
            f.source.record,
            object.__new__(m.InfrastructureRestoreArmed),
            f.source.cap,
            originals(f),
        )


def test_another_run_binding_cannot_consume_valid_restore_cap(restoration: Any) -> None:
    f = restoration
    restored = verify(f)
    changed = json.loads(f.binding)
    changed["run_id"] = str(uuid4())
    with pytest.raises(InvalidMutation):
        m.require_infrastructure_restored(
            restored, raw(changed), run_checksum=f.source.record.receipt.checksum
        )


@pytest.mark.parametrize(
    "defect",
    ["database", "volume", "initializer", "suffix", "snapshot", "health", "action", "header"],
)
def test_missing_or_changed_actual_originals_cannot_issue_restore_cap(
    restoration: Any, defect: str
) -> None:
    f, files = restoration, dict(restoration.files)
    if defect == "database":
        value = json.loads(files["database-after.json"])
        value["unknown"] = {}
        files["database-after.json"] = raw(value)
    elif defect == "volume":
        value = json.loads(files["inventory-after.json"])
        value["volumes"] = {}
        files["inventory-after.json"] = raw(value)
    elif defect == "initializer":
        value = json.loads(files["initializers-after.json"])
        value["keycloak-init"]["started_at"] = "2026-01-01T00:00:01Z"
        files["initializers-after.json"] = raw(value)
    elif defect == "suffix":
        files["capture-temporal/stdout.run-suffix.bin"] += b"hidden-tail"
    elif defect == "snapshot":
        files["capture-temporal/snapshot-A-before.inspect.json"] += b" "
    elif defect == "health":
        value = json.loads(files["temporal-restored.inspect.json"])
        value["health"]["Status"] = "unhealthy"
        files["temporal-restored.inspect.json"] = raw(value)
    elif defect == "action":
        value = json.loads(files["stop-temporal.result.json"])
        value["command"][-1] = "foreign-container-id"
        files["stop-temporal.result.json"] = raw(value)
    else:
        value = json.loads(files["source-binding.json"])
        value["native_business_source_checksum"] = "0" * 64
        files["source-binding.json"] = raw(value)
    with pytest.raises(InvalidMutation):
        verify(f, files)


def test_old_component_probe_terminal_times_cannot_qualify_after_fresh_binding(
    restoration: Any,
) -> None:
    f = restoration
    f.terminal_at, f.restored_at = stamp(timedelta(minutes=-30)), stamp(timedelta(minutes=-29))
    files = restoration_files(f)
    # Every report/ref/hash/header is self-consistent with the new real arm;
    # only the original native time precedes that server-owned actual clock.
    assert json.loads(files["source-binding.json"])["restoration_armed_at"]
    with pytest.raises(InvalidMutation, match="closure arm"):
        verify(f, files)


def test_incomplete_180_read_closure_is_rejected_by_real_arm_and_final_verifier(
    restoration: Any,
) -> None:
    f = restoration
    f.source.cap.native_case_checksums = f.source.cap.native_case_checksums[:-1]
    with pytest.raises(InvalidMutation, match="180"):
        m.arm_after_business_closure(f.source.record, f.opening, f.source.cap)
    with pytest.raises(InvalidMutation, match="180"):
        verify(f)


@pytest.mark.parametrize("queues", [["software-agent"], ("same", "same"), ("control\x7f",)])
def test_frozen_task_queues_reject_list_duplicate_or_control_shape(
    restoration: Any, queues: Any
) -> None:
    f = restoration
    with pytest.raises(InvalidMutation, match="Task Queue identities"):
        m.prepare_infrastructure_restore(
            f.source.record,
            f.parent_opening,
            replace(f.context, temporal_task_queues=queues),
        )


def test_noncanonical_capture_report_bytes_reach_real_stream_verifier_unchanged(
    restoration: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    f, files = restoration, dict(restoration.files)
    for name in m.LONG | m.INIT:
        filename = "capture-" + name + "/result.json"
        files[filename] = json.dumps(json.loads(files[filename]), indent=2).encode() + b"\n"
    actual_verifier = verify_infra_streams
    observed: dict[str, bytes] = {}

    def observe_real_verifier(*args: Any, **kwargs: Any) -> Any:
        for name, evidence in args[2].items():
            expected = files["capture-" + name + "/result.json"]
            assert evidence.report_raw == expected and "result.json" not in evidence.files
            assert evidence.report_raw != raw(evidence.report)
            observed[name] = evidence.report_raw
        return actual_verifier(*args, **kwargs)

    monkeypatch.setattr(m, "verify_infra_streams", observe_real_verifier)
    restored = verify(f, files)
    assert set(observed) == m.LONG | m.INIT
    assert (
        m.require_infrastructure_restored(
            restored, f.binding, run_checksum=f.source.record.receipt.checksum
        )
        is restored
    )
