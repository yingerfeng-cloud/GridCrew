"""Formal source-stage integration with explicit memory native/SQL/blob/network ports.

Infrastructure projections are explicit software fixtures. The real formal
encoder rejects inventory-only coverage before M1 mutation. These tests issue no
actual Popen/Temporal/foundation business window or live privacy acceptance.
"""

import base64
import copy
import hashlib
import io
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any, Literal, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability.privacy_native_http import NativeHTTPWindow
from gridcrew_observability.privacy_sealed_host import decode_sealed_http
from gridcrew_worker_agent import evaluation_privacy_sealing as m

from scripts.confirm_m3_first_business import require_clean_http_prefix
from tests import test_m3_api_public_health_sources as health
from tests import test_m3_privacy_http_producer as http
from tests.test_m3_privacy_sealed_sources import prepare


def owned(path: Path, raw: bytes) -> None:
    path.write_bytes(raw)
    path.chmod(0o600)


def journal(path: Path, rows: Any) -> None:
    owned(
        path,
        b"".join(
            json.dumps(
                {"kind": kind, "payload": meta, "raw_base64": base64.b64encode(raw).decode()},
                sort_keys=True,
            ).encode()
            + b"\n"
            for kind, meta, raw in rows
        ),
    )


async def test_continuation_checks_the_actual_open_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture, _, records, _ = http.fixture("/api/v1/me/authorization-scope")
    await http.exchange(capture)
    path = tmp_path / "business.jsonl"
    _, opening, raw = records[0]
    source = {"http_opening": opening, "inventory_raw_sha256": hashlib.sha256(raw).hexdigest()}
    journal(path, records)
    assert require_clean_http_prefix(path, source) == 1
    assert require_clean_http_prefix(path, source, require_complete_boundary=False) == 1

    journal(path, records[:-1])
    assert require_clean_http_prefix(path, source, require_complete_boundary=False) == 0
    with pytest.raises(InvalidMutation, match="complete live API response boundary"):
        require_clean_http_prefix(path, source)
    journal(path, [])
    with pytest.raises(InvalidMutation, match="missing its registered opening"):
        require_clean_http_prefix(path, source, require_complete_boundary=False)

    for missing in ("http_exchange_end", "http_response_eof_sent", "http_original_authorizations"):
        journal(path, [row for row in records if row[0] != missing])
        with pytest.raises(InvalidMutation):
            require_clean_http_prefix(path, source)
    for kind, reason in (
        ("http_response_chunk", "http_response_original_chunk_differs"),
        ("http_original_authorizations", "http_original_authorization_bytes_differ"),
    ):
        journal(
            path, [(k, row, b"x" * len(data) if k == kind else data) for k, row, data in records]
        )
        with pytest.raises(InvalidMutation, match=reason):
            require_clean_http_prefix(path, source)
    journal(path, records)
    with pytest.raises(InvalidMutation, match="registered opening"):
        require_clean_http_prefix(path, {**source, "inventory_raw_sha256": "0" * 64})
    with monkeypatch.context() as limits:
        limits.setattr("scripts.confirm_m3_first_business.MAX_WINDOW_BYTES", 0)
        with pytest.raises(InvalidMutation, match="registered capture limits"):
            require_clean_http_prefix(path, source)
    capture.close_window()
    journal(path, records)
    with pytest.raises(InvalidMutation, match="same open API capture"):
        require_clean_http_prefix(path, source)


async def test_continuation_stops_at_a_protected_identity_response(tmp_path: Path) -> None:
    capture, app, records, _ = http.fixture("/api/v1/me")
    app.messages[2]["body"] = b"test-only-body"
    assert await http.exchange(capture) == app.messages
    assert "test-only-body" not in repr(records)
    path = tmp_path / "business.jsonl"
    journal(path, records)
    _, opening, raw = records[0]
    source = {"http_opening": opening, "inventory_raw_sha256": hashlib.sha256(raw).hexdigest()}
    for require_boundary in (True, False):
        with pytest.raises(InvalidMutation, match="reported an evidence gap"):
            require_clean_http_prefix(path, source, require_complete_boundary=require_boundary)
    journal(path, [row for row in records if row[0] != "http_exchange_end"])
    with pytest.raises(InvalidMutation, match="reported an evidence gap"):
        require_clean_http_prefix(path, source, require_complete_boundary=False)


async def test_public_exchange_pre_dispatch_and_closed_checks_agree(tmp_path: Path) -> None:
    capture, records = health.capture(health.actual_app())
    await health.exchange(capture, "/health/ready")
    _, opening, raw = records[0]
    source = {"http_opening": opening, "inventory_raw_sha256": hashlib.sha256(raw).hexdigest()}
    path = tmp_path / "business.jsonl"

    def write_prefix(rows: Any) -> None:
        journal(path, [row for row in rows if row[0] != "http_closing"])

    write_prefix(records)
    assert require_clean_http_prefix(path, source) == 1
    assert not decode_sealed_http(records).unavailable_codes
    for missing, reason in (
        ("http_response_start", "http_response_start_end_or_sent_eof_missing"),
        ("http_authorization_observation", "http_original_authorization_source_missing"),
        ("http_public_response_headers", "http_public_fixed_response_original_differs"),
        ("http_public_fixed_response", "http_original_authorization_source_missing"),
    ):
        partial = [r for r in records if r[0] != missing]
        write_prefix(partial)
        with pytest.raises(InvalidMutation, match=reason):
            require_clean_http_prefix(path, source)
        assert reason in decode_sealed_http(partial).unavailable_codes
    damaged = [
        (kind, meta, data + b" " if kind == "http_public_response_headers" else data)
        for kind, meta, data in records
    ]
    write_prefix(damaged)
    with pytest.raises(InvalidMutation, match="http_public_fixed_response_original_differs"):
        require_clean_http_prefix(path, source)
    assert (
        "http_public_fixed_response_original_differs"
        in decode_sealed_http(damaged).unavailable_codes
    )


class MemoryOpening:
    pass


class MemoryParent:
    def __init__(self, originals: Any) -> None:
        self.originals = originals
        self.seals = 0
        self.task_starts: tuple[Any, ...] = ()

    def seal(self, rows: Any, *, timeout_seconds: float) -> Any:
        assert timeout_seconds == 30 and rows == ()
        self.seals += 1
        return self.originals

    def sealed_task_starts(self) -> tuple[Any, ...]:
        assert self.seals == 1
        return self.task_starts


class MemoryS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_objects_v2(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("list", request))
        return {"Contents": [{"Key": key} for key in sorted(self.objects)], "IsTruncated": False}

    def get_object(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("get", request))
        raw = self.objects[request["Key"]]
        return {"ContentLength": len(raw), "Body": io.BytesIO(raw)}


class MemoryNative:
    namespace = "software-native-port"
    running = False

    async def list_workflows(self, **request: Any) -> AsyncIterator[SimpleNamespace]:
        assert request == {"query": 'ExecutionStatus = "Running"', "page_size": 1}
        if self.running:
            yield SimpleNamespace(id="native-still-running-port")


async def collector(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    infrastructure_inputs: Any = None,
    *,
    tool_workers: int = 1,
    registered_opening: bool = False,
) -> Any:
    f = await prepare(registered_opening=registered_opening)
    plan = compile_run_privacy_plan(f.record.snapshot)
    template = next(row[3] for row in f.originals if row[2] == "process_seal")
    roster, sources = [], []
    monkeypatch.setattr(m, "OwnedParentOpening", MemoryOpening)
    monkeypatch.setattr(m, "OwnedProcessParent", MemoryParent)
    for number, slot in enumerate(sorted(m.owned_source_slots(tool_workers))):
        producer, epoch = uuid4(), uuid4()
        role = m.owned_source_role(slot)
        seal = copy.deepcopy(template)
        seal["identity"]["pid"] = 100 + number
        seal["parent_waitpid"]["pid"] = 100 + number
        raw = b'{"event":"application_log"}\n'
        for name, body in (("stdout", raw), ("stderr", b"")):
            seal["streams"][name]["run_bytes"] = len(body)
            seal["streams"][name]["run_sha256"] = hashlib.sha256(body).hexdigest()
        parent: Any = MemoryParent(
            (
                ("process_seal", seal, b""),
                ("process_run_stdout", {}, raw),
                ("process_run_stderr", {}, b""),
            )
        )
        row = dict(
            producer_instance_id=str(producer),
            epoch_id=str(epoch),
            role=role,
            identity=seal["identity"],
            binding=dict(source_checksum="a" * 64, descriptor_checksum="b" * 64),
        )
        roster.append(row)
        directory = tmp_path / slot
        directory.mkdir(mode=0o700)
        rows: list[Any] = []
        if role in {"agent", "tool", "artifact", "source"}:
            window = NativeHTTPWindow(
                cast(
                    Any,
                    lambda kind, meta, body, target=rows: target.append(
                        (kind, copy.deepcopy(meta), body)
                    ),
                ),
                epoch=str(epoch),
                source_checksum="a" * 64,
                descriptor_checksum="b" * 64,
                profile=cast(
                    Literal["worker_health", "synthetic_documents", "synthetic_publication"],
                    "worker_health" if role != "source" else "synthetic_" + slot,
                ),
            )
            window.open_window(
                str(plan.run_id),
                plan.checksum,
                payload_checksum(plan.scope.model_dump(mode="json")),
            )
            window.close_window()
        if slot in m.TELEMETRY_SLOTS:
            rows.extend(
                (kind, {}, b"")
                for kind in ("otlp_opening", "otlp_closing", "metric_reader_closing")
            )
            rows.append(
                (
                    "otlp_receiver",
                    {},
                    json.dumps(
                        dict(
                            receiver_closed=True,
                            receiver_drained=True,
                            failed_requests=0,
                            rejected_requests=0,
                        )
                    ).encode(),
                )
            )
        if slot == "dispatcher":
            rows.append(
                ("runtime_native_client", {"identity": "declared-memory-native-client"}, b"")
            )
        if role == "source":
            page = directory / "source-closing.json"
            owned(page, b'{"software_source_journal_port":true}')
            owned(directory / "source-opening.json", b'{"software_source_opening_port":true}')
            owned(
                directory / "source-closing-index.json",
                json.dumps(
                    dict(
                        complete=True,
                        pages=[
                            dict(
                                path=str(page), sha256=hashlib.sha256(page.read_bytes()).hexdigest()
                            )
                        ],
                    )
                ).encode(),
            )
        journal(directory / "business.jsonl", rows)
        journal(directory / "process.jsonl", ())
        sources.append(m.OwnedProcessSource(slot, parent, producer, epoch, directory))
    monkeypatch.setattr(m, "verify_owned_opening", lambda opening, expected: (tuple(roster), ()))
    s3 = MemoryS3()
    monkeypatch.setattr(
        m, "S3ObjectStore", lambda settings: SimpleNamespace(_client=s3, bucket="software-bucket")
    )
    observation = dict(
        status="observed", original_resources={"software_infrastructure_port": "unchanged"}
    )
    monkeypatch.setattr(m, "prepare_infrastructure_restore", lambda *args: object())
    monkeypatch.setattr(m, "arm_after_business_closure", lambda *args: object())
    inputs = infrastructure_inputs or dict(
        resource_proof_raw=b"{}",
        run_opened_at="2026-11-02T01:00:00Z",
        docker_binary="/software/docker",
        docker_socket="unix:///software/docker.sock",
        docker_binary_sha256="a" * 64,
        follower_uid=501,
        follower_parent_pid=42,
    )
    c = m.OwnedSealedRunCollector(
        plan=plan,
        opening=cast(Any, MemoryOpening()),
        sources=tuple(sources),
        application=SimpleNamespace(resources=observation["original_resources"]),
        observe_infrastructure=lambda: copy.deepcopy(observation),
        captured_archives=f.archives,
        captured_index=SimpleNamespace(_sessions=f.x.sql),
        infrastructure_opening=m.InfrastructureSourceOpening(
            run_id=plan.run_id,
            source_plan_checksum=plan.checksum,
            source_sha256="a" * 64,
            schema_head="software_schema_head",
            namespace="software-native-port",
            **{
                key: value
                for key, value in inputs.items()
                if key not in {"evidence", "expected_resource_proof_sha256"}
            },
        ),
        settings=SimpleNamespace(
            env=SimpleNamespace(value="test"), temporal_namespace="software-native-port"
        ),
    )
    return SimpleNamespace(f=f, c=c, s3=s3, native=MemoryNative(), sources=sources, roster=roster)


async def collected(x: Any) -> Any:
    await x.c.capture_before_dispatch(x.f.record)
    return await x.c.collect_before_infrastructure_stop(x.f.record, x.f.cap, x.native)


@pytest.mark.parametrize("started_during_drain", [False, True])
async def test_interrupted_window_rechecks_held_tasks_after_all_original_dispatchers_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started_during_drain: bool,
) -> None:
    from gridcrew_application.evaluation_privacy_sealed_sources import (
        _issue_native_business_closure,
    )
    from temporalio.service import RPCError, RPCStatusCode

    x = await collector(tmp_path, monkeypatch, registered_opening=True)
    held = (x.f.record.receipt.tasks[-1].task_id,)
    x.f.cap = _issue_native_business_closure(
        x.f.record, x.native.namespace, x.f.cap.native_case_checksums[:-1], unstarted=held
    )
    observations = []

    def handle(workflow_id: str) -> Any:
        async def describe(**kwargs: Any) -> Any:
            assert all(s.parent.seals == 1 for s in x.sources)
            observations.append(workflow_id)
            if started_during_drain:
                return object()
            raise RPCError("unstarted", RPCStatusCode.NOT_FOUND, b"")

        return SimpleNamespace(describe=describe)

    x.native.get_workflow_handle = handle
    if started_during_drain:
        with pytest.raises(InvalidMutation, match="supposedly unstarted"):
            await collected(x)
        assert x.c._collected is None
    else:
        result = await collected(x)
        native = next(
            json.loads(raw)
            for _, _, kind, meta, raw in encoder_rows(result.originals)
            if kind == "infrastructure_native_observation" and meta["phase"] == "native_closed"
        )
        assert native["unstarted_task_ids"] == [str(held[0])]
    assert len(observations) == 1


def encoder_rows(rows: Any) -> Any:
    return tuple((p, e, k, json.loads(meta), raw) for p, e, k, meta, raw in rows)


def forbid_online(x: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("post-stop native/network/journal access attempted")

    x.c._observe_infrastructure = forbidden
    monkeypatch.setattr(m, "physical_prefix_inventory", forbidden)
    monkeypatch.setattr(m, "capture_physical_closing", forbidden)
    monkeypatch.setattr(m, "read_native_journal", forbidden)
    monkeypatch.setattr(m, "_owned_bytes", forbidden)
    monkeypatch.setattr(x.native, "list_workflows", forbidden)
    for source in x.sources:
        monkeypatch.setattr(source.parent, "seal", forbidden)
    monkeypatch.setattr(x.s3, "list_objects_v2", forbidden)
    monkeypatch.setattr(x.s3, "get_object", forbidden)


@pytest.mark.asyncio
async def test_online_collect_closes_all_reads_and_keeps_inventory_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x = await collector(tmp_path, monkeypatch)
    events: list[str] = []
    observe = x.c._observe_infrastructure
    closing = cast(Any, m).capture_physical_closing

    def observed(*args: Any) -> Any:
        events.append("observe")
        return observe(*args)

    def closed(*args: Any, **kwargs: Any) -> Any:
        events.append("S3-closing")
        return closing(*args, **kwargs)

    x.c._observe_infrastructure = observed
    monkeypatch.setattr(m, "capture_physical_closing", closed)
    result = await collected(x)
    assert events == ["observe", "S3-closing", "observe"]
    assert all(source.parent.seals == 1 for source in x.sources)
    assert x.c._store is x.c.application is x.c.settings is None
    assert x.c._stage == "online_closed" and result.checksum == m._rows_checksum(result.originals)
    forbid_online(x, monkeypatch)
    with pytest.raises(InvalidMutation, match="precede sealing"):
        await x.c.collect_before_infrastructure_stop(x.f.record, x.f.cap, x.native)
    with pytest.raises(InvalidMutation, match="opening inventory"):
        await x.c.capture_before_dispatch(x.f.record)
    from gridcrew_application.evaluation_privacy_sealed_sources import archive_sealed_runtime

    before = copy.deepcopy(x.f.blobs.data)
    with pytest.raises(InvalidMutation, match="resource inventory alone"):
        await archive_sealed_runtime(
            x.f.x.f.subject,
            x.f.record,
            encoder_rows(result.originals),
            x.f.archives,
            native_business_closure=x.f.cap,
        )
    assert x.f.blobs.data == before and x.f.x.sql.locks == 0


@pytest.mark.asyncio
async def test_wrong_run_closure_rejects_before_any_online_closing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x = await collector(tmp_path, monkeypatch)
    other = await prepare()
    await x.c.capture_before_dispatch(x.f.record)
    s3_calls = copy.deepcopy(x.s3.calls)
    with pytest.raises(InvalidMutation):
        await x.c.collect_before_infrastructure_stop(x.f.record, other.cap, x.native)
    assert all(source.parent.seals == 0 for source in x.sources)
    assert x.s3.calls == s3_calls


@pytest.mark.asyncio
async def test_running_workflow_blocks_and_failed_online_attempt_cannot_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x = await collector(tmp_path, monkeypatch)
    await x.c.capture_before_dispatch(x.f.record)
    x.native.running = True
    with pytest.raises(InvalidMutation, match="Every native Workflow"):
        await x.c.collect_before_infrastructure_stop(x.f.record, x.f.cap, x.native)
    assert all(source.parent.seals == 0 for source in x.sources)
    x.native.running = False
    forbid_online(x, monkeypatch)
    with pytest.raises(InvalidMutation, match="precede sealing"):
        await x.c.collect_before_infrastructure_stop(x.f.record, x.f.cap, x.native)


@pytest.mark.asyncio
async def test_worker_cannot_supply_the_collectors_database_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x = await collector(tmp_path, monkeypatch)
    await x.c.capture_before_dispatch(x.f.record)
    source = next(s for s in x.sources if s.slot == "agent")
    path = source.directory / "business.jsonl"
    journal(path, (*m.read_native_journal(path), ("runtime_native_task_start", {}, b"forged")))
    with pytest.raises(InvalidMutation, match="originate in its collector"):
        await x.c.collect_before_infrastructure_stop(x.f.record, x.f.cap, x.native)
    assert not x.f.blobs.data


async def test_source_mutation_before_collect_rejects_without_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x = await collector(tmp_path, monkeypatch)
    await x.c.capture_before_dispatch(x.f.record)
    source = next(source for source in x.sources if source.slot == "documents")
    owned(source.directory / "source-closing.json", b"changed-page")
    with pytest.raises(InvalidMutation, match="source journal page changed"):
        await x.c.collect_before_infrastructure_stop(x.f.record, x.f.cap, x.native)
    assert not x.f.blobs.data and x.f.x.sql.locks == 0


def ports(*, old: Any = None, reuse: str | None = None, trace: Any = None) -> Any:
    client, sql = object(), object()
    obj = SimpleNamespace(_client=client)
    store = SimpleNamespace(_sessions=sql)
    artifacts = SimpleNamespace(_object_store=obj, _store=store, _privacy_operations=trace)
    archive = SimpleNamespace(_artifacts=artifacts)
    index = SimpleNamespace(_sessions=sql)
    if old is not None:
        old_archive, old_index = old
        if reuse == "archive":
            archive = old_archive
        elif reuse == "store":
            artifacts._store = old_archive._artifacts._store
        elif reuse == "client":
            obj._client = old_archive._artifacts._object_store._client
        elif reuse == "sql":
            index._sessions = old_index._sessions
    return archive, index


@pytest.mark.parametrize("reuse", ["archive", "store", "client", "sql"])
def test_fresh_m1_helper_rejects_fixed_captured_chain_reuse(reuse: str | None) -> None:
    old = ports()
    new = ports(old=old, reuse=reuse)
    with pytest.raises(InvalidMutation, match="cannot reuse captured"):
        m._fresh_archive_ports(lambda: new, m._port_chain(*old))


def test_fresh_m1_helper_rejects_old_trace_and_allows_distinct_controlled_capture() -> None:
    trace = object()
    old = ports(trace=trace)
    with pytest.raises(InvalidMutation, match="cannot reuse captured"):
        m._fresh_archive_ports(lambda: ports(trace=trace), m._port_chain(*old))
    fresh = ports(trace=object())
    assert m._fresh_archive_ports(lambda: fresh, m._port_chain(*old)) == fresh


@pytest.mark.asyncio
async def test_online_physical_closing_reads_full_object_before_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x = await collector(tmp_path, monkeypatch)
    await x.c.capture_before_dispatch(x.f.record)
    key = x.c._prefix + "owned-written-object"
    payload = b"full-original-object\x00\xff"
    x.s3.objects[key] = payload
    api = next(source for source in x.sources if source.slot == "api")
    rows = m.read_native_journal(api.directory / "business.jsonl")
    journal(
        api.directory / "business.jsonl",
        (
            *rows,
            (
                "object_sdk_start",
                {"operation": "put_object", "request_json": json.dumps({"Key": key})},
                payload,
            ),
        ),
    )
    result = await x.c.collect_before_infrastructure_stop(x.f.record, x.f.cap, x.native)
    bodies = [
        raw for _p, _e, kind, _meta, raw in result.originals if kind == "physical_inventory_object"
    ]
    assert bodies == [payload]
    assert any(operation == "get" and request["Key"] == key for operation, request in x.s3.calls)
    for source in x.sources:
        owned(source.directory / "business.jsonl", b"mutated after sealed read\n")
    assert result.checksum == m._rows_checksum(result.originals)
    assert payload in [row[-1] for row in result.originals]


def infrastructure_inputs() -> Any:
    # Explicit software-projection fixtures; real byte verifier retains provenance
    # and semantic unavailable. They are never represented as actual Docker proof.
    from tests.test_m3_infrastructure_streams import software_fixture

    return software_fixture()


@pytest.mark.asyncio
async def test_native_producer_readonly_mappings_keep_exact_report_originals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gridcrew_observability.privacy_infrastructure_streams import ContainerStreamEvidence

    data = infrastructure_inputs()
    x = await collector(tmp_path, monkeypatch, data)
    business = await collected(x)
    evidence = {}
    for service, item in data["evidence"].items():
        # Formal native readers expose readonly mappings. The report bytes must
        # retain their actual formatting rather than being replaced by a dump.
        raw = json.dumps(dict(item.report), indent=3).encode()
        evidence[service] = ContainerStreamEvidence(
            MappingProxyType(dict(item.report)), MappingProxyType(dict(item.files)), raw
        )
    forbid_online(x, monkeypatch)
    sealed = x.c.seal_offline(
        record=x.f.record, collected=business, infrastructure=MappingProxyType(evidence)
    )
    reports = {
        json.loads(meta)["service"]: raw
        for _producer, _epoch, kind, meta, raw in sealed.originals
        if kind == "infrastructure_stream_report"
    }
    assert reports == {service: item.report_raw for service, item in evidence.items()}
    assert sealed.verification_status == "not_verified" and sealed.infrastructure_unavailable


@pytest.mark.asyncio
async def test_offline_keeps_all_bytes_and_unavailable_without_online_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = infrastructure_inputs()
    x = await collector(tmp_path, monkeypatch, data)
    business = await collected(x)
    for source in x.sources:
        owned(source.directory / "business.jsonl", b"mutation after online closure\n")
    forbid_online(x, monkeypatch)
    clone = m.CollectedBusinessSources(business.binding_json, business.originals, business.checksum)
    with pytest.raises(InvalidMutation, match="immutable online collection"):
        x.c.seal_offline(record=x.f.record, collected=clone, infrastructure=data["evidence"])
    sealed = x.c.seal_offline(
        record=x.f.record, collected=business, infrastructure=data["evidence"]
    )
    assert sealed.infrastructure_unavailable and sealed.verification_status == "not_verified"
    assert "infrastructure_log_semantics_unclassified" in sealed.infrastructure_unavailable
    suffixes = [row for row in sealed.originals if row[2] == "infrastructure_container_output"]
    assert len(suffixes) == 8
    basis = next(
        row for row in sealed.originals if row[2] == "infrastructure_byte_verification_basis"
    )
    assert json.loads(basis[3])["binding"] == json.loads(business.binding_json)
    assert basis[-1] == data["resource_proof_raw"]
    original_files = [
        row[-1] for row in sealed.originals if row[2] == "infrastructure_stream_original"
    ]
    for item in data["evidence"].values():
        assert all(raw in original_files for raw in item.files.values())
        if item.files:
            item.files[next(iter(item.files))] = b"mutated caller bytes"
    assert sealed.checksum == m._rows_checksum(sealed.originals)
    opening = json.loads(sealed.originals[0][3])
    for face in ("postgresql", "oidc"):
        assert opening["infrastructure_inventory"][face]["coverage"].endswith("inventory_only")
    from gridcrew_application.evaluation_privacy_sealed_sources import archive_sealed_runtime

    with pytest.raises(InvalidMutation, match="resource inventory alone"):
        await archive_sealed_runtime(
            x.f.x.f.subject,
            x.f.record,
            encoder_rows(sealed.originals),
            x.f.archives,
            native_business_closure=x.f.cap,
        )
    assert not x.f.blobs.data and x.f.x.sql.locks == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["missing", "raw_mutation"])
async def test_offline_missing_or_changed_infra_rejects_before_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    data = infrastructure_inputs()
    x = await collector(tmp_path, monkeypatch, data)
    business = await collected(x)
    if damage == "missing":
        del data["evidence"][next(iter(data["evidence"]))]
    else:
        item = next(value for value in data["evidence"].values() if value.files)
        item.files[next(iter(item.files))] = b"replaced original"
    forbid_online(x, monkeypatch)
    with pytest.raises(InvalidMutation, match="complete byte evidence is unavailable"):
        x.c.seal_offline(record=x.f.record, collected=business, infrastructure=data["evidence"])
    assert not x.f.blobs.data and x.f.x.sql.locks == 0


@pytest.mark.asyncio
async def test_no_restore_boolean_can_open_fresh_factory_or_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = infrastructure_inputs()
    x = await collector(tmp_path, monkeypatch, data)
    business = await collected(x)
    sealed = x.c.seal_offline(
        record=x.f.record, collected=business, infrastructure=data["evidence"]
    )
    forbid_online(x, monkeypatch)
    calls: list[str] = []

    def factory() -> Any:
        calls.append("fresh-M1-factory")
        return ports()

    for false_cap in (None, True, {"restored": True, "complete": True}):
        with pytest.raises(InvalidMutation, match="restoration capability required"):
            await x.c.archive_after_restore(
                subject=x.f.x.f.subject,
                record=x.f.record,
                native_business_closure=x.f.cap,
                sealed=sealed,
                restoration_capability=false_cap,
                build_fresh_ports=factory,
            )
    assert calls == [] and not x.f.blobs.data and x.f.x.sql.locks == 0


@pytest.mark.asyncio
async def test_offline_retains_original_report_bytes_and_rejects_reserved_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = infrastructure_inputs()
    x = await collector(tmp_path, monkeypatch, data)
    business = await collected(x)
    item = data["evidence"]["postgres"]
    body = json.dumps(item.report, indent=2).encode() + b"\n"
    item.files["result.json"] = body
    with pytest.raises(InvalidMutation, match="separate from stream"):
        x.c.seal_offline(record=x.f.record, collected=business, infrastructure=data["evidence"])
    del item.files["result.json"]
    data["evidence"]["postgres"] = cast(Any, m).ContainerStreamEvidence(
        item.report, item.files, body
    )
    sealed = x.c.seal_offline(
        record=x.f.record, collected=business, infrastructure=data["evidence"]
    )
    recorded = next(
        row
        for row in sealed.originals
        if row[2] == "infrastructure_stream_report" and json.loads(row[3])["service"] == "postgres"
    )
    assert recorded[-1] == body
    assert dict(x.c._infrastructure_originals)["capture-postgres/result.json"] == body


@pytest.mark.asyncio
async def test_restore_verifier_precedes_fresh_factory_and_retains_source_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit memory restore/archive ports test wiring, never native qualification."""
    data = infrastructure_inputs()
    x = await collector(tmp_path, monkeypatch, data)
    business = await collected(x)
    sealed = x.c.seal_offline(
        record=x.f.record, collected=business, infrastructure=data["evidence"]
    )
    events: list[str] = []
    cap = object()
    header = m._raw({"binding": json.loads(sealed.binding_json)})
    originals = cast(Any, m).InfrastructureRestoreOriginals(
        sealed.binding_json, (*x.c._infrastructure_originals, ("source-binding.json", header))
    )

    def verify(record: Any, armed: Any, closure: Any, actual: Any) -> object:
        assert record is x.f.record and closure is x.f.cap and actual is originals
        events.append("native-restore-verifier")
        return cap

    def require(actual: Any, binding: Any, *, run_checksum: str) -> None:
        assert actual is cap and binding == sealed.binding_json
        assert run_checksum == x.f.record.receipt.checksum
        events.append("same-run-capability-check")

    monkeypatch.setattr(m, "verify_infrastructure_restore", verify)
    monkeypatch.setattr(m, "require_infrastructure_restored", require)
    wrong = cast(Any, m).InfrastructureRestoreOriginals(
        sealed.binding_json,
        tuple(
            (name, b"changed" if i == 0 else raw) for i, (name, raw) in enumerate(originals.files)
        ),
    )
    with pytest.raises(InvalidMutation, match="substituted the sealed"):
        x.c.verify_restoration(x.f.record, x.f.cap, wrong)
    assert events == []
    assert x.c.verify_restoration(x.f.record, x.f.cap, originals) is cap
    with pytest.raises(InvalidMutation, match="One restoration verification"):
        x.c.verify_restoration(x.f.record, x.f.cap, originals)

    async def archive(
        subject: Any, record: Any, rows: Any, archives: Any, *, native_business_closure: Any
    ) -> str:
        assert record is x.f.record and native_business_closure is x.f.cap
        events.append("M1-archive")
        proof = next(row for row in rows if row[2] == "infrastructure_restoration_basis")
        assert proof[-1] == header
        for face in ("temporal", "postgresql", "oidc", "s3"):
            assert (
                rows[0][3]["infrastructure_inventory"][face]["coverage"]
                == "native_closed_container_output_v1"
            )
        return "software-registration"

    monkeypatch.setattr(m, "archive_sealed_runtime", archive)
    fresh = ports()

    async def index(subject: Any, registration: Any, *, source_kind: str) -> str:
        assert registration == "software-registration"
        assert source_kind == "evaluation_privacy_runtime_window_v1"
        events.append("normal-index")
        return "software-index"

    fresh[1].record = index

    def factory() -> Any:
        events.append("fresh-controlled-M1-factory")
        return fresh

    forbid_online(x, monkeypatch)
    result = await x.c.archive_after_restore(
        subject=x.f.x.f.subject,
        record=x.f.record,
        native_business_closure=x.f.cap,
        sealed=sealed,
        restoration_capability=cap,
        build_fresh_ports=factory,
    )
    assert result == "software-index"
    assert events == [
        "native-restore-verifier",
        "same-run-capability-check",
        "fresh-controlled-M1-factory",
        "M1-archive",
        "normal-index",
    ]
    assert x.c._stage == "archive_attempted"


@pytest.mark.asyncio
async def test_configuration_selection_is_frozen_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    data = infrastructure_inputs()
    x = await collector(tmp_path, monkeypatch, data)
    business = await collected(x)
    x.c.infrastructure_opening = replace(
        x.c.infrastructure_opening,
        semantic_configuration_files=(("configuration-temporal.json", b"changed-after-opening"),),
    )
    with pytest.raises(InvalidMutation, match="selection changed after original opening"):
        x.c.seal_offline(record=x.f.record, collected=business, infrastructure=data["evidence"])
    assert not x.f.blobs.data and x.f.x.sql.locks == 0


@pytest.mark.asyncio
async def test_original_configuration_is_verified_and_retained_in_the_same_offline_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from gridcrew_observability.privacy_infrastructure_configuration import (
        encode_configuration_originals,
    )

    from tests.test_m3_infrastructure_configuration import FORMAT, capture, projection, raw

    data = infrastructure_inputs()
    epoch = data["evidence"]["temporal"].report["native_observations"]["opening"]
    config = projection()
    config.update({k: epoch[k] for k in ("id", "image", "started_at", "running")})
    original = capture()
    selected = replace(
        original,
        before_inspect_raw=raw(epoch),
        after_inspect_raw=raw(epoch),
        projection_stdout=raw(config),
        binary_sha256=data["docker_binary_sha256"],
        socket=data["docker_socket"],
        command=(
            data["docker_binary"],
            "--host",
            data["docker_socket"],
            "inspect",
            "--format",
            FORMAT,
            epoch["id"],
        ),
    )
    blob = encode_configuration_originals(selected)
    data["semantic_configuration_files"] = (("configuration-temporal.json", blob),)
    x = await collector(tmp_path, monkeypatch, data)
    business = await collected(x)
    sealed = x.c.seal_offline(
        record=x.f.record, collected=business, infrastructure=data["evidence"]
    )
    assert dict(x.c._infrastructure_originals)["configuration-temporal.json"] == blob
    row = next(row for row in sealed.originals if row[2] == "infrastructure_restoration_original")
    assert json.loads(row[3]) == {"source_name": "configuration-temporal.json"} and row[4] == blob
