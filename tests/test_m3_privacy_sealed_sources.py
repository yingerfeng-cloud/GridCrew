"""Real archive/IAM/codec algorithms with memory SQL/blob/native data ports only.

The native records/capability below are declared software fixtures. They are not
actual Popen/Temporal closure or live privacy evidence.
"""

import copy
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationService, InvalidMutation
from gridcrew_application import evaluation_privacy_sealed_sources as m
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_privacy_witness import (
    ProtectedPrivacyArchiveReader,
    ProtectedPrivacyIndexReader,
)
from gridcrew_contracts.evaluation_privacy_runtime import RuntimeArchiveIndex
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability.privacy_native_http import NativeHTTPWindow
from gridcrew_persistence.evaluation_run_queries import SqlEvaluationRunQueries

from tests import test_m3_privacy_index as f
from tests.fixtures.m3_evaluation_journals import opening_artifacts
from tests.fixtures.m3_observer_opening_metadata import with_registered_opening
from tests.test_m3_privacy_openings import OpeningIAM


async def prepare(*, registered_opening: bool = False) -> Any:
    x = await f.setup()
    record = await SqlEvaluationRunQueries.validated_record(x.sql, x.row)
    if registered_opening:
        record = with_registered_opening(record)
    iam = OpeningIAM(x.f, record.snapshot)
    artifacts, store, blobs = opening_artifacts(
        record.snapshot.scope, AuthorizationService(iam, iam)
    )
    binding = m.runtime_binding(record)
    identities, roster = [], []
    originals: list[tuple[UUID, UUID, str, dict[str, Any], bytes]] = []
    now = datetime.now(UTC).isoformat()
    for number, role in enumerate(("api", "agent", "tool", "artifact"), 1):
        producer, epoch = uuid4(), uuid4()
        identity = dict(
            pid=100 + number,
            ppid=42,
            uid=501,
            native_started="software-port",
            orig_argv=["software-port"],
            ps_sha256="1" * 64,
        )
        identities.append((producer, epoch, identity))
        roster.append(
            dict(
                producer_instance_id=str(producer),
                epoch_id=str(epoch),
                role=role,
                identity=identity,
                binding=dict(source_checksum="a" * 64, descriptor_checksum="b" * 64),
            )
        )
    producer, epoch, _ = identities[0]
    infrastructure = {
        kind: {"disposition": "captured", "original_checksums": ["2" * 64]}
        for kind in (
            "temporal",
            "postgresql",
            "s3",
            "oidc",
            "sources",
            "telemetry_receiver",
            "dispatchers",
        )
    }
    originals.append(
        (
            producer,
            epoch,
            "sealed_runtime_opening",
            {
                "binding": binding.model_dump(mode="json"),
                "processes": roster,
                "infrastructure_inventory": infrastructure,
            },
            b"",
        )
    )
    for number, (producer, epoch, identity) in enumerate(identities):
        if number:

            def emit_native(
                kind: str,
                row: dict[str, Any],
                raw: bytes,
                owner: UUID = producer,
                startup: UUID = epoch,
            ) -> None:
                originals.append((owner, startup, kind, copy.deepcopy(row), raw))

            outlet = NativeHTTPWindow(
                emit_native,
                epoch=str(epoch),
                source_checksum="a" * 64,
                descriptor_checksum="b" * 64,
                profile="worker_health",
            )
            outlet.open_window(
                str(binding.run_id),
                binding.source_plan_checksum,
                payload_checksum(binding.scope.model_dump(mode="json")),
            )
            outlet.close_window()
        # Exercise >64 KiB fragmentation and page rollover, without native claims.
        output = b'{"event":"application_log"}\n' * (4000 if number == 0 else 1)
        streams = {
            kind: dict(
                run_bytes=len(raw),
                run_sha256=hashlib.sha256(raw).hexdigest(),
                capture_eof_at=now,
                parent_eof_at=now,
                parent_tail_bytes=0,
                tail_included_bytes=0,
            )
            for kind, raw in (("stdout", output), ("stderr", b""))
        }
        seal = {
            "identity": identity,
            "private_originals_checksum": "3" * 64,
            "parent_waitpid": dict(
                pid=identity["pid"],
                parent_pid=identity["ppid"],
                wait_status=0,
                exit_code=0,
                signal=None,
                original_checksum="4" * 64,
                gaps=[],
            ),
            "streams": streams,
            "gaps": [],
        }
        originals.extend(
            [
                (producer, epoch, "process_seal", seal, b""),
                (producer, epoch, "process_run_stdout", {}, output),
                (producer, epoch, "process_run_stderr", {}, b""),
            ]
        )
    originals.append(
        (
            producer,
            epoch,
            "sealed_runtime_closing",
            {"roster_checksum": payload_checksum(roster)},
            b"",
        )
    )
    cap = m._issue_native_business_closure(
        record,
        "software-native-port",
        tuple(
            payload_checksum({"software_native_check": str(t.task_id)})
            for t in record.receipt.tasks
        ),
    )
    return SimpleNamespace(
        x=x,
        record=record,
        binding=binding,
        iam=iam,
        artifacts=artifacts,
        store=store,
        blobs=blobs,
        archives=EvaluationJournalArchives(artifacts),
        originals=tuple(originals),
        cap=cap,
    )


async def encode(x: Any) -> Any:
    return await m.archive_sealed_runtime(
        x.x.f.subject, x.record, x.originals, x.archives, native_business_closure=x.cap
    )


async def reader(x: Any, token: Any) -> Any:
    manifest, proof = m.validate_sealed_registration(token)
    details = dict(
        binding=x.binding.model_dump(mode="json"),
        manifest=manifest.model_dump(mode="json"),
        archive_proof=proof,
    )
    source = next(iter(x.store.evidence.values()))
    index = replace(
        source,
        id=uuid4(),
        source_kind="evaluation_privacy_runtime_window_v1",
        source="gridcrew.m3.owned-privacy-producer.v1",
        verification_details=details,
        checksum=manifest.source_checksum,
    )
    # Explicit memory index port; cannot stand in for SQL producer registration.
    x.store.evidence[index.id] = index

    class Index:
        async def select(self, binding: Any, kind: str) -> Any:
            assert binding == x.binding
            return index

    class Sources(ProtectedPrivacyArchiveReader):
        count = 0
        revoke_at: int | None = None

        async def _read(self, subject: Any, reference: Any) -> Any:
            result = await super()._read(subject, reference)
            self.count += 1
            if self.count == self.revoke_at:
                x.iam.denied.add("evidence:read")
            return result

    sources = Sources(x.artifacts)
    return m.SealedRuntimeSourceReader(
        ProtectedPrivacyIndexReader(Index(), x.artifacts), cast(Any, sources)
    ), sources


async def test_actual_codec_M1_IAM_upload_read_pages_and_full_raw_reassembly() -> None:
    x = await prepare()
    token = await encode(x)
    service, source = await reader(x, token)
    snapshot = await service.read_run(x.x.f.subject, x.record)
    decoded = m.reassemble_native_events(snapshot)
    assert [
        (e.producer_instance_id, e.epoch_id, e.kind, dict(e.payload), e.raw) for e in decoded
    ] == list(x.originals)
    assert any(e.parts > 1 for e in snapshot.events)
    assert source.count == 2 * len(snapshot.archives)
    assert x.store.versions and x.blobs.reads and x.iam.loads > 0


async def test_bad_native_binding_is_rejected_before_any_real_M1_mutation() -> None:
    x = await prepare()
    rows = copy.deepcopy(list(x.originals))
    rows[0][3]["binding"]["run_id"] = str(uuid4())
    x.originals = tuple(rows)
    with pytest.raises(InvalidMutation):
        await encode(x)
    assert not x.store.artifacts and not x.store.evidence and not x.blobs.data


async def test_interrupted_archive_matches_the_drained_native_record_and_only_its_closed_case() -> (
    None
):
    x = await prepare(registered_opening=True)
    first, *rest = sorted(x.record.receipt.tasks, key=lambda a: (a.round, a.case_id))
    native = SimpleNamespace(task_id=first.task_id, model_dump=lambda **_: {"runs": []})
    digest = native_model_source_checksum(cast(Any, native))
    pending = tuple(sorted(t.task_id for t in rest))
    x.cap = m._issue_native_business_closure(
        x.record, "software-native-port", (digest,), unstarted=pending
    )
    with pytest.raises(InvalidMutation, match="drained native coverage"):
        await encode(x)
    assert not x.store.artifacts
    p, e = x.originals[0][:2]
    observation = {**x.cap.source_identity(), "global_running_ids": []}
    event = (
        p,
        e,
        "infrastructure_native_observation",
        {"phase": "native_closed"},
        json.dumps(observation).encode(),
    )
    x.originals = (*x.originals[:-1], event, x.originals[-1])
    token = await encode(x)
    manifest, proof = m.validate_sealed_registration(token)
    assert proof["unstarted_task_ids"] == list(map(str, pending))
    assert proof["native_business_source_checksum"] == payload_checksum(x.cap.source_identity())
    source, _ = await reader(x, token)
    snapshot = await source.read_run(x.x.f.subject, x.record)
    assert snapshot.manifest == manifest
    source.require_case(snapshot, x.record, native)
    native.task_id = rest[0].task_id
    with pytest.raises(InvalidMutation, match="no matching closed native source"):
        source.require_case(snapshot, x.record, native)
    native.task_id = first.task_id
    native.model_dump = lambda **_: {"runs": [], "changed": True}
    with pytest.raises(InvalidMutation, match="no matching closed native source"):
        source.require_case(snapshot, x.record, native)


@pytest.mark.parametrize("service", ["postgresql", "oidc"])
@pytest.mark.parametrize(
    "coverage", ["inventory_only", "native_resources_schema_identity_inventory_only"]
)
async def test_inventory_only_cannot_close_infrastructure_output_boundary(
    service: str, coverage: str
) -> None:
    x = await prepare()
    rows = copy.deepcopy(list(x.originals))
    inventory = rows[0][3]["infrastructure_inventory"]
    assert inventory[service]["original_checksums"]
    inventory[service]["coverage"] = coverage
    x.originals = tuple(rows)
    with pytest.raises(InvalidMutation, match="Infrastructure output boundary"):
        await encode(x)
    assert not x.store.artifacts and not x.store.evidence and not x.blobs.data


@pytest.mark.parametrize(
    "damage",
    [
        "whole_ledger",
        "profile",
        "epoch",
        "source_checksum",
        "descriptor_checksum",
        "plan_checksum",
        "scope_checksum",
    ],
)
async def test_parent_roster_fences_native_outlet_omission_and_substitution(damage: str) -> None:
    x = await prepare()
    rows = copy.deepcopy(list(x.originals))
    opening = next(row for row in rows if row[2] == "native_http_opening")
    if damage == "whole_ledger":
        rows = [
            row
            for row in rows
            if not (row[:2] == opening[:2] and row[2].startswith("native_http_"))
        ]
    else:
        opening[3][damage] = (
            "synthetic_documents"
            if damage == "profile"
            else str(uuid4())
            if damage == "epoch"
            else "f" * 64
        )
    x.originals = tuple(rows)
    with pytest.raises(InvalidMutation, match=r"native HTTP|Native HTTP"):
        await encode(x)
    assert not x.store.artifacts and not x.store.evidence and not x.blobs.data


@pytest.mark.parametrize("damage", ["shell", "issuer", "run_checksum", "checks", "namespace"])
async def test_shared_native_closure_validation_rejects_before_any_effect(damage: str) -> None:
    x = await prepare()
    assert m.validate_native_business_closure(x.record, x.cap) is x.cap
    if damage == "shell":
        candidate = object.__new__(m.NativeBusinessClosure)
        candidate.run_id = x.cap.run_id
        candidate.source_plan_checksum = x.cap.source_plan_checksum
    else:
        candidate = x.cap
        if damage == "issuer":
            candidate._issuer = object()
        elif damage == "run_checksum":
            candidate.run_checksum = "f" * 64
        elif damage == "checks":
            candidate.native_case_checksums = ()
        else:
            candidate.namespace = ""
    with pytest.raises(InvalidMutation, match="native"):
        m.validate_native_business_closure(x.record, candidate)
    x.cap = candidate
    with pytest.raises(InvalidMutation, match="native"):
        await encode(x)
    assert not x.store.artifacts and not x.store.evidence and not x.blobs.data


async def test_current_IAM_revocation_after_last_second_pass_page_is_fenced() -> None:
    x = await prepare()
    token = await encode(x)
    manifest, _ = m.validate_sealed_registration(token)
    index = await x.archives.read(
        x.x.f.subject, x.binding.scope, manifest.indexes[0].reference, RuntimeArchiveIndex
    )
    service, source = await reader(x, token)
    source.revoke_at = 2 * (len(manifest.indexes) + len(index.pages))
    with pytest.raises(AuthorizationDenied):
        await service.read_run(x.x.f.subject, x.record)


async def test_180_native_checks_and_namespace_are_in_source_fingerprint() -> None:
    x = await prepare()
    first = await encode(x)
    _, before = m.validate_sealed_registration(first)
    x.cap.namespace = "different-software-native-port"
    with pytest.raises(InvalidMutation, match="native"):
        await encode(x)
    x.cap = m._issue_native_business_closure(
        x.record, "different-software-native-port", ("5" * 64,) * 180
    )
    second = await encode(x)
    _, after = m.validate_sealed_registration(second)
    assert before["native_business_source_checksum"] != after["native_business_source_checksum"]


@pytest.mark.parametrize("fake", [None, True, {}, {"count": 180}])
async def test_serialized_180_claim_never_creates_opaque_native_capability(fake: Any) -> None:
    x = await prepare()
    with pytest.raises(InvalidMutation):
        await m.archive_sealed_runtime(
            x.x.f.subject, x.record, x.originals, x.archives, native_business_closure=fake
        )
    assert not x.store.artifacts


@pytest.mark.parametrize("damage", ["reorder", "omit", "corrupt_raw"])
async def test_native_chain_fragments_cannot_be_reordered_omitted_or_mutated(damage: str) -> None:
    x = await prepare()
    token = await encode(x)
    service, _ = await reader(x, token)
    snapshot = await service.read_run(x.x.f.subject, x.record)
    events = list(snapshot.events)
    if damage == "reorder":
        events[1], events[2] = events[2], events[1]
    elif damage == "omit":
        events.pop(1)
    else:
        event = next(e for e in events if e.raw_size_bytes > 0)
        events[events.index(event)] = event.model_copy(update={"raw_base64": "YQ=="})
    with pytest.raises((ValueError, InvalidMutation)):
        m.reassemble_native_events(snapshot.model_copy(update={"events": tuple(events)}))
