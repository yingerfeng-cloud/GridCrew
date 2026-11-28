"""Capacity and adversarial codec fixtures; no native acceptance or model calls."""

import base64
import copy
import fcntl
import gzip
import hashlib
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application import evaluation_privacy_sealed_sources as sealed
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_privacy_pages import (
    RuntimeArchiveAuthorizationChunk,
    RuntimeCompressedEventPage,
    decode_runtime_page,
    encode_runtime_pages,
)
from gridcrew_contracts.evaluation_privacy_runtime import RuntimeEventPage
from gridcrew_domain.assembly import payload_checksum
from gridcrew_worker_agent import evaluation_privacy_sealing as source

from tests.test_m3_privacy_sealed_sources import encode, prepare, reader


def write_owned(path: Path, raw: bytes) -> None:
    path.write_bytes(raw)
    path.chmod(0o600)


def test_streaming_journal_keeps_more_than_old_record_limit(tmp_path: Path) -> None:
    path = tmp_path / "original.jsonl"
    line = b'{"kind":"object_stream","payload":{"n":1},"raw_base64":"AP8="}\n'
    write_owned(path, line * 65537)
    count = 0
    for kind, metadata, raw in source.iter_native_journal(path):
        assert (kind, metadata, raw) == ("object_stream", {"n": 1}, b"\x00\xff")
        count += 1
    assert count == 65537


@pytest.mark.parametrize("damage", ["truncated", "duplicate", "mode", "symlink", "hardlink"])
def test_streaming_journal_rejects_incomplete_or_unowned_originals(
    tmp_path: Path, damage: str
) -> None:
    path = tmp_path / "original.jsonl"
    raw = b'{"kind":"event","payload":{},"raw_base64":""}\n'
    if damage == "truncated":
        raw = raw[:-1]
    elif damage == "duplicate":
        raw = b'{"kind":"event","kind":"changed","payload":{},"raw_base64":""}\n'
    write_owned(path, raw)
    if damage == "mode":
        path.chmod(0o644)
    elif damage == "symlink":
        other = tmp_path / "other"
        path.rename(other)
        path.symlink_to(other)
    elif damage == "hardlink":
        (tmp_path / "other").hardlink_to(path)
    with pytest.raises((ValueError, InvalidMutation, OSError)):
        source.read_native_journal(path)


@pytest.mark.parametrize("limit", ["row", "file", "count", "changed"])
def test_streaming_journal_fails_closed_at_each_independent_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    path = tmp_path / "original.jsonl"
    line = b'{"kind":"event","payload":{},"raw_base64":""}\n'
    write_owned(path, line * 2)
    if limit == "row":
        monkeypatch.setattr(source, "NATIVE_JOURNAL_RECORD_MAX_BYTES", len(line) - 1)
    elif limit == "file":
        monkeypatch.setattr(source, "NATIVE_JOURNAL_MAX_BYTES", len(line))
    elif limit == "count":
        monkeypatch.setattr(source, "NATIVE_WINDOW_MAX_EVENTS", 1)
    stream = source.iter_native_journal(path)
    with pytest.raises(InvalidMutation):
        if limit == "changed":
            next(stream)
            with path.open("ab") as output:
                output.write(line)
        tuple(stream)


def test_live_reader_stops_if_writer_retains_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "original.jsonl"
    write_owned(path, b'{"kind":"event","payload":{},"raw_base64":""}\n')
    monkeypatch.setattr(source, "_LIVE_JOURNAL_LOCK_WAIT_SECONDS", 0.02)
    with path.open("ab") as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        with pytest.raises(InvalidMutation, match="did not finish"):
            tuple(source.iter_native_journal(path, live=True))
    assert len(tuple(source.iter_native_journal(path, live=True))) == 1


@pytest.mark.parametrize("change", ["append", "replace"])
def test_live_reader_rejects_uncoordinated_changes(tmp_path: Path, change: str) -> None:
    path = tmp_path / "original.jsonl"
    line = b'{"kind":"event","payload":{},"raw_base64":""}\n'
    write_owned(path, line * 2)
    stream = source.iter_native_journal(path, live=True)
    next(stream)
    if change == "append":
        with path.open("ab") as rogue:
            rogue.write(line)
    else:
        path.rename(tmp_path / "previous.jsonl")
        write_owned(path, line * 2)
    with pytest.raises(InvalidMutation, match="changed during complete read"):
        tuple(stream)


async def events() -> Any:
    fixture = await prepare()
    binding = fixture.binding
    frames = sealed._frame_native_original(
        binding,
        uuid4(),
        uuid4(),
        "object_stream",
        {"nested": {"complete": ["原件", "metadata"] * 10000}},
        b"\x00\xffnative-body\n" * 12000,
        previous="0" * 64,
        sequence=65536,
    )
    assert frames[-1].sequence > 65536
    return binding, frames


async def test_compressed_pages_reconstruct_every_metadata_and_binary_fragment() -> None:
    binding, frames = await events()
    pages = tuple(encode_runtime_pages(binding, frames))
    restored: list[Any] = []
    for page in pages:
        raw = assembly_bytes(page.model_dump(mode="json"))
        assert len(raw) <= 262144
        actual_binding, actual_events = decode_runtime_page(raw)
        assert actual_binding == binding
        restored.extend(actual_events)
    assert tuple(restored) == frames
    assert tuple(encode_runtime_pages(binding, frames)) == pages
    old = RuntimeEventPage(binding=binding, events=(frames[0],))
    assert decode_runtime_page(assembly_bytes(old.model_dump(mode="json"))) == (binding, old.events)


async def test_incompressible_binary_rolls_pages_without_omitting_fragments() -> None:
    fixture = await prepare()
    frames = sealed._frame_native_original(
        fixture.binding,
        uuid4(),
        uuid4(),
        "binary_source",
        {},
        os.urandom(1024 * 1024),
        previous="0" * 64,
        sequence=1,
    )
    pages = tuple(encode_runtime_pages(fixture.binding, frames))
    assert len(pages) > 1
    assert tuple(event for page in pages for event in page.original_events()) == frames
    assert all(len(assembly_bytes(page.model_dump(mode="json"))) <= 262144 for page in pages)


async def test_page_record_ceiling_rolls_complete_prefix() -> None:
    binding, frames = await events()
    rows = (frames[0],) * 513  # codec boundary fixture; not a valid native chain
    pages = tuple(encode_runtime_pages(binding, rows))
    assert len(pages) >= 2
    assert tuple(event for page in pages for event in page.original_events()) == rows


@pytest.mark.parametrize(
    "damage", ["truncated", "append", "checksum", "length", "count", "bomb", "scope"]
)
async def test_compressed_page_rejects_changed_and_unbounded_originals(damage: str) -> None:
    binding, frames = await events()
    page = next(encode_runtime_pages(binding, frames))
    body = page.model_dump(mode="json")
    compressed = base64.b64decode(page.data_base64)
    if damage == "truncated":
        body["data_base64"] = base64.b64encode(compressed[:-1]).decode()
    elif damage == "append":
        body["data_base64"] = base64.b64encode(compressed + gzip.compress(b"[]")).decode()
    elif damage == "checksum":
        body["expanded_checksum"] = "f" * 64
    elif damage == "length":
        body["expanded_size_bytes"] -= 1
    elif damage == "count":
        body["event_count"] += 1
    elif damage == "scope":
        body["binding"]["run_id"] = str(uuid4())
    else:
        bomb = b" " * (17 * 1024 * 1024)
        body["data_base64"] = base64.b64encode(gzip.compress(bomb)).decode()
        body["expanded_size_bytes"] = 16 * 1024 * 1024
        body["expanded_checksum"] = hashlib.sha256(bomb).hexdigest()
    with pytest.raises(ValueError):
        RuntimeCompressedEventPage.model_validate(body).original_events()


async def test_large_window_snapshot_keeps_legacy_canonical_digest() -> None:
    fixture = await prepare()
    token = await encode(fixture)
    service, _ = await reader(fixture, token)
    snapshot = await service.read_run(fixture.x.f.subject, fixture.record)
    values = {
        key: getattr(snapshot, key)
        for key in type(snapshot).model_fields
        if key != "source_checksum"
    }
    assert sealed._runtime_snapshot(values) == snapshot
    assert snapshot.source_checksum == payload_checksum(
        snapshot.model_dump(mode="json", exclude={"source_checksum"})
    )
    originals = sealed.reassemble_native_events(snapshot)
    assert [(e.kind, dict(e.payload), e.raw) for e in originals] == [
        (kind, dict(metadata), raw) for _, _, kind, metadata, raw in fixture.originals
    ]


async def test_record_references_point_to_every_original_fragment_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await prepare()
    producer, epoch = fixture.originals[0][:2]
    item = (producer, epoch, "capacity_sample", {"number": 1}, os.urandom(900_000))
    fixture.originals = (*fixture.originals[:-1], item, fixture.originals[-1])
    service, archive = await reader(fixture, await encode(fixture))
    snapshot = await service.read_run(fixture.x.f.subject, fixture.record)
    actual = {}
    for ref in snapshot.archives:
        if ref in snapshot.manifest.indexes:
            continue
        body = (await archive.read(fixture.x.f.subject, ref)).content
        _, rows = decode_runtime_page(body)
        for row in rows:
            assert row.sequence not in actual
            actual[row.sequence] = ref
    records = sealed.reassemble_native_events(snapshot)
    for record in records:
        parts = snapshot.events[record.sequence - 1].parts
        expected = tuple(
            dict.fromkeys(actual[seq] for seq in range(record.sequence, record.sequence + parts))
        )
        assert record.archives == expected
    assert any(len(record.archives) > 1 for record in records)
    missing_page = snapshot.model_copy(update={"page_ends": snapshot.page_ends[:-1]})
    with pytest.raises(InvalidMutation, match="page ranges"):
        sealed.reassemble_native_events(missing_page)
    # The original byte digest is stable across reader upgrades. Page offsets have
    # their own before/after check because both reads derive them from the M1 pages.
    assert "page_ends" not in snapshot.model_dump()
    assert missing_page.source_checksum == snapshot.source_checksum
    reads = iter((snapshot, missing_page))

    async def observed(*_: object) -> sealed.SealedRuntimeSnapshot:
        value = next(reads)
        assert isinstance(value, sealed.SealedRuntimeSnapshot)
        return value

    monkeypatch.setattr(service, "_read", observed)
    with pytest.raises(InvalidMutation, match="complete reread"):
        await service.read_run(fixture.x.f.subject, fixture.record)


async def test_many_M1_nodes_retain_all_authorizations_in_bounded_segments() -> None:
    fixture = await prepare()
    producer, epoch = fixture.originals[0][:2]
    binary = os.urandom(65536)
    extra = tuple(
        (producer, epoch, "capacity_sample", {"number": number}, binary) for number in range(240)
    )
    fixture.originals = (*fixture.originals[:-1], *extra, fixture.originals[-1])
    token = await encode(fixture)
    manifest, proof = sealed.validate_sealed_registration(token)
    chunks = proof["archive_authorization_chunks"]
    archived = proof["archived_originals"]
    assert isinstance(chunks, (list, tuple)) and isinstance(archived, (list, tuple))
    segments = tuple(
        segment
        for chunk in chunks
        for segment in RuntimeArchiveAuthorizationChunk.model_validate(chunk).original_segments()
    )
    assert len(segments) == len(archived)
    assert len(segments) > 64
    assert sum(len(segment["authorizations"]["checks"]) for segment in segments) > 2048
    assert manifest.business_sequence > len(fixture.originals)
    service, _ = await reader(fixture, token)
    snapshot = await service.read_run(fixture.x.f.subject, fixture.record)
    restored = sealed.reassemble_native_events(snapshot)
    assert [(e.kind, dict(e.payload), e.raw) for e in restored] == [
        (kind, dict(metadata), raw) for _, _, kind, metadata, raw in fixture.originals
    ]


@pytest.mark.parametrize("damage", ["omit_chunk", "corrupt_chunk", "substitute_reference"])
async def test_archive_registration_rejects_incomplete_authority_originals(damage: str) -> None:
    fixture = await prepare()
    token = await encode(fixture)
    proof = copy.deepcopy(token._proof)
    if damage == "omit_chunk":
        proof["archive_authorization_chunks"] = []
    elif damage == "corrupt_chunk":
        proof["archive_authorization_chunks"][0]["expanded_checksum"] = "f" * 64
    else:
        proof["archived_originals"][0]["producer_instance_id"] = str(uuid4())
    body = {key: value for key, value in proof.items() if key != "checksum"}
    proof["checksum"] = payload_checksum(body)  # exercise inner proof, not just outer digest
    token._proof = proof
    with pytest.raises((ValueError, InvalidMutation)):
        sealed.validate_sealed_registration(token)
