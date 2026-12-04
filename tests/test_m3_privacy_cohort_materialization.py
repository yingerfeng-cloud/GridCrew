"""Bounded whole-Run reads using actual archive/IAM/codec code and memory I/O.

No fixture here is a claim about live native process closure or M3 acceptance.
"""

import asyncio
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationService, InvalidMutation
from gridcrew_application.evaluation_privacy_sealed_sources import (
    SealedPrivacySupplementReader,
    SealedRuntimeSourceReader,
)
from gridcrew_application.evaluation_privacy_witness import ProtectedPrivacyArchiveReader
from gridcrew_observability.privacy_sealed_host import decode_sealed_host
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from pydantic import ValidationError

from tests.test_m3_privacy_sealed_sources import encode, prepare, reader


async def setup() -> Any:
    x = await prepare()
    token = await encode(x)
    existing, _ = await reader(x, token)
    x.source = SealedRuntimeSourceReader(
        existing._index, ProtectedPrivacyArchiveReader(x.artifacts)
    )
    authorization = AuthorizationService(x.iam, x.iam)

    async def permissions() -> Any:
        subject = x.x.f.subject
        value = await authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if value is None:
            raise AuthorizationDenied("Actual test IAM reader disabled")
        return value

    x.permissions = permissions
    return x


async def test_1080_case_window_reads_use_four_complete_source_passes() -> None:
    x = await setup()
    before = len(x.blobs.reads)
    async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
        snapshot = await x.source.read_run(x.x.f.subject, x.record)
        initial = len(x.blobs.reads)
        count = len(snapshot.archives)
        ref = snapshot.archives[0]
        first = await x.source._archives.read(x.x.f.subject, ref)
        for _ in range(1080):
            assert await x.source.read_run(x.x.f.subject, x.record) is snapshot
            assert await x.source._archives.read(x.x.f.subject, ref) is first
        assert len(x.blobs.reads) == initial
    assert len(x.blobs.reads) - before == 4 * count
    assert x.iam.loads > 1080  # Each reuse still consults the current real IAM port.
    await x.source.read_run(x.x.f.subject, x.record)
    assert len(x.blobs.reads) - before == 6 * count


@pytest.mark.parametrize("action", ["artifact:download", "evidence:read"])
async def test_current_revocation_rejects_before_cached_source_or_bytes(action: str) -> None:
    x = await setup()
    with pytest.raises(AuthorizationDenied):
        async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
            snapshot = await x.source.read_run(x.x.f.subject, x.record)
            before = len(x.blobs.reads)
            x.iam.denied.add(action)
            await x.source._archives.read(x.x.f.subject, snapshot.archives[0])
    assert len(x.blobs.reads) == before
    assert x.source._cohort.get() is None and x.source._archives._cohort.get() is None


async def test_source_metadata_change_is_rejected_by_final_complete_reread() -> None:
    x = await setup()
    with pytest.raises(InvalidMutation, match="M1 scope"):
        async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
            snapshot = await x.source.read_run(x.x.f.subject, x.record)
            identity = snapshot.archives[0].reference.artifact.artifact_id
            x.store.artifacts[identity] = replace(x.store.artifacts[identity], status="archived")
    assert x.source._cohort.get() is None and x.source._archives._cohort.get() is None


async def test_iam_change_after_last_case_prevents_result_escape() -> None:
    x = await setup()
    with pytest.raises(AuthorizationDenied):
        async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
            await x.source.read_run(x.x.f.subject, x.record)
            x.iam.denied.add("artifact:download")


@pytest.mark.parametrize("change", ["reader", "Run", "child_task"])
async def test_materialized_sources_cannot_cross_reader_Run_or_coroutine(change: str) -> None:
    x = await setup()
    async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
        with pytest.raises(InvalidMutation, match="another"):
            if change == "reader":
                await x.source.read_run(replace(x.x.f.subject, principal_id=uuid4()), x.record)
            elif change == "Run":
                await x.source.read_run(
                    x.x.f.subject,
                    replace(
                        x.record,
                        snapshot=x.record.snapshot.model_copy(update={"run_id": uuid4()}),
                    ),
                )
            else:
                await asyncio.create_task(x.source.read_run(x.x.f.subject, x.record))


async def test_cancellation_drops_window_and_does_not_trigger_another_full_scan() -> None:
    x = await setup()
    before = len(x.blobs.reads)
    with pytest.raises(asyncio.CancelledError):
        async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
            snapshot = await x.source.read_run(x.x.f.subject, x.record)
            count = len(snapshot.archives)
            raise asyncio.CancelledError
    assert len(x.blobs.reads) - before == 2 * count
    assert x.source._cohort.get() is None and x.source._archives._cohort.get() is None


async def test_nested_cohort_is_rejected_and_outer_remains_valid() -> None:
    x = await setup()
    async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
        with pytest.raises(InvalidMutation, match="Nested"):
            async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
                pytest.fail("nested source session must never enter")
        await x.source.read_run(x.x.f.subject, x.record)


async def test_reassembly_and_host_decoder_are_computed_once_in_this_cohort() -> None:
    x = await setup()
    calls = []

    def decode(events: Any) -> Any:
        calls.append(events)
        return tuple((kind, len(raw)) for kind, _, raw in events)

    async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
        snapshot = await x.source.read_run(x.x.f.subject, x.record)
        result = x.source.decoded_host(snapshot, decode)
        for _ in range(180):
            assert x.source.decoded_host(snapshot, decode) is result
        assert len(calls) == 1
    x.source.decoded_host(snapshot, decode)
    assert len(calls) == 2


async def test_complete_host_document_is_derived_once_and_is_deeply_immutable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup()
    source = SealedPrivacySupplementReader(
        x.source,
        None,
        None,
        None,
        x.artifacts,
        decode_sealed_host,
        environment="test",
        wire=TemporalHistoryWire(),
    )
    original = source._build_host_sources
    calls = []

    def build(*args: Any) -> Any:
        calls.append(True)
        return original(*args)

    monkeypatch.setattr(source, "_build_host_sources", build)
    async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
        snapshot = await x.source.read_run(x.x.f.subject, x.record)
        first = source._host_sources(snapshot, snapshot.binding)
        for _ in range(360):
            # Public source reads check current IAM before this pure derivation.
            assert await x.source.read_run(x.x.f.subject, x.record) is snapshot
            assert source._host_sources(snapshot, snapshot.binding) is first
        assert len(calls) == 1 and first.binding == snapshot.binding
        with pytest.raises(ValidationError, match="frozen"):
            first.source_checksum = "f" * 64
        with pytest.raises(ValidationError, match="frozen"):
            first.faces[0].status = "unavailable"
        assert first.faces[0].observed
        with pytest.raises(ValidationError, match="frozen"):
            first.faces[0].observed[0].source_checksum = "f" * 64
        changed = first.model_copy(update={"violations": ("software_port_change",)})
        assert changed.violations != source._host_sources(snapshot, snapshot.binding).violations
    assert x.source._cohort.get() is None
    source._host_sources(snapshot, snapshot.binding)
    source._host_sources(snapshot, snapshot.binding)
    assert len(calls) == 3  # Standalone derivations never reuse an earlier scope.


async def test_host_derivation_rejects_foreign_runtime_and_inherited_child_context() -> None:
    x = await setup()
    source = SealedPrivacySupplementReader(
        x.source,
        None,
        None,
        None,
        x.artifacts,
        decode_sealed_host,
        environment="test",
        wire=TemporalHistoryWire(),
    )
    async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
        snapshot = await x.source.read_run(x.x.f.subject, x.record)
        source._host_sources(snapshot, snapshot.binding)
        with pytest.raises(InvalidMutation, match="another runtime"):
            source._host_sources(snapshot, snapshot.binding.model_copy(update={"run_id": uuid4()}))

        async def child() -> Any:
            return source._host_sources(snapshot, snapshot.binding)

        with pytest.raises(InvalidMutation, match="another"):
            await asyncio.create_task(child())


async def test_complete_archive_batches_keep_original_bytes_and_current_iam_fences() -> None:
    x = await setup()
    async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
        snapshot = await x.source.read_run(x.x.f.subject, x.record)
        refs = snapshot.archives
        before = len(x.blobs.reads)
        first = await x.source._archives.read_many(x.x.f.subject, refs)
        assert first == await x.source._archives.read_many(x.x.f.subject, refs)
        assert len(first) == len(refs) and all(r.content for r in first)
        assert len(x.blobs.reads) == before
        x.iam.denied.add("artifact:download")
        with pytest.raises(AuthorizationDenied):
            await x.source._archives.read_many(x.x.f.subject, refs)
        x.iam.denied.clear()


async def test_parallel_originals_keep_input_order_and_reject_inherited_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup()
    who = x.x.f.subject
    snapshot = await x.source.read_run(who, x.record)
    archives = x.source._archives
    refs = (snapshot.archives * 6)[:9]
    sequential = tuple([await archives.read(who, ref) for ref in refs])
    original = archives._read
    active = peak = 0

    async def observed(*args: Any) -> Any:
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            await asyncio.sleep(0)
            return await original(*args)
        finally:
            active -= 1

    monkeypatch.setattr(archives, "_read", observed)
    with archives.cohort_archives(who, x.permissions) as frame:
        with pytest.raises(InvalidMutation, match="another"):
            await asyncio.create_task(archives.read_many(who, refs))
        assert not frame.values
        assert await archives.read_many(who, refs) == sequential
        assert peak == 4 and active == 0
        assert len(frame.values) == len({row.proof.artifact_id for row in sequential})


async def test_failed_parallel_read_drains_siblings_and_publishes_no_partial_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup()
    who = x.x.f.subject
    refs = (await x.source.read_run(who, x.record)).archives
    archives = x.source._archives
    original = archives._read
    calls = finished = 0

    async def failing(*args: Any) -> Any:
        nonlocal calls, finished
        calls += 1
        current = calls
        try:
            await asyncio.sleep(0)
            if current == 5:
                raise AuthorizationDenied("original access revoked")
            return await original(*args)
        finally:
            finished += 1

    monkeypatch.setattr(archives, "_read", failing)
    with archives.cohort_archives(who, x.permissions) as frame:
        with pytest.raises(AuthorizationDenied, match="revoked"):
            await archives.read_many(who, (refs * 6)[:9])
        assert calls == finished == 8
        assert not frame.values


async def test_index_rejects_a_batch_reader_returning_an_unrequested_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await setup()
    archives = x.source._archives
    original = archives.read_many

    async def substituted(*args: Any) -> Any:
        first, *rest = await original(*args)
        changed = first.reference.model_copy(update={"producer_instance_id": uuid4()})
        return (replace(first, reference=changed), *rest)

    monkeypatch.setattr(archives, "read_many", substituted)
    with pytest.raises(InvalidMutation, match="different archive page"):
        await x.source.read_run(x.x.f.subject, x.record)


async def test_complete_operation_indices_are_built_once_per_owned_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application import evaluation_privacy_operations_replay as replay

    x = await setup()
    supplement = SealedPrivacySupplementReader(
        x.source,
        None,
        None,
        None,
        x.artifacts,
        decode_sealed_host,
        environment="test",
        wire=TemporalHistoryWire(),
    )
    original = replay.build_operation_ledger
    calls = []

    def build(*args: Any) -> Any:
        calls.append(True)
        return original(*args)

    monkeypatch.setattr(replay, "build_operation_ledger", build)
    tasks = frozenset(a.task_id for a in x.record.receipt.tasks)
    async with x.source.cohort(x.x.f.subject, x.record, x.permissions):
        snapshot = await x.source.read_run(x.x.f.subject, x.record)
        first = supplement._operation_ledger(snapshot, snapshot.binding, tasks)
        for _ in range(360):
            assert await x.source.read_run(x.x.f.subject, x.record) is snapshot
            assert supplement._operation_ledger(snapshot, snapshot.binding, tasks) is first
        assert len(calls) == 1
        with pytest.raises(TypeError):
            first.physical["closing"] = frozenset()
        with pytest.raises(InvalidMutation, match="assignment set"):
            supplement._operation_ledger(snapshot, snapshot.binding, frozenset({uuid4()}))

        async def child() -> Any:
            return supplement._operation_ledger(snapshot, snapshot.binding, tasks)

        with pytest.raises(InvalidMutation, match="another"):
            await asyncio.create_task(child())
    supplement._operation_ledger(snapshot, snapshot.binding, tasks)
    supplement._operation_ledger(snapshot, snapshot.binding, tasks)
    assert len(calls) == 3  # Standalone reads never acquire the previous scope's cache.
