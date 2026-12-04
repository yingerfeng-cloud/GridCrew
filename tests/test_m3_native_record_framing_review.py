"""Independent synthetic framing attacks, not native provenance or live proof.

The chain header is an explicit memory port. Actual contract validation and
framing/reassembly algorithms run unchanged; SQL, M1 and services are not used.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application import evaluation_privacy_sealed_sources as m
from gridcrew_contracts.evaluation_privacy_runtime import (
    NATIVE_METADATA_CHUNK_BYTES,
    RuntimeNativeEvent,
    RuntimePrivacyBinding,
)
from gridcrew_domain.assembly import payload_checksum


def binding() -> RuntimePrivacyBinding:
    return RuntimePrivacyBinding.model_validate(
        {
            "scope": {
                "tenant_id": str(uuid4()),
                "organization_id": str(uuid4()),
                "workspace_id": str(uuid4()),
            },
            "run_id": str(uuid4()),
            "snapshot_checksum": "1" * 64,
            "source_plan_checksum": "2" * 64,
            "window_id": str(uuid4()),
        }
    )


def original() -> list[dict[str, Any]]:
    value = binding()
    owner, epoch = uuid4(), uuid4()
    rows = m._frame_native_original(
        value,
        owner,
        epoch,
        "synthetic_capacity",
        {"inventory": "x" * 200000},
        b"A" * 65536 + b"B" * 65536 + b"final",
        previous="0" * 64,
        sequence=1,
    )
    assert len(rows) > 3 and all(row.metadata_frame is not None for row in rows)
    return [row.model_dump(mode="json", exclude={"checksum"}) for row in rows]


def test_multifragment_record_hashes_each_whole_input_once(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = b"a" * 160_000
    payload = {"inventory": "x" * 200_000}
    metadata = m._native_metadata_bytes(payload)
    whole_input_reads = {"raw": 0, "metadata": 0}

    def measured_sha256(data: bytes) -> Any:
        if data == raw:
            whole_input_reads["raw"] += 1
        if data == metadata:
            whole_input_reads["metadata"] += 1
        return hashlib.sha256(data)

    monkeypatch.setattr(m, "hashlib", SimpleNamespace(sha256=measured_sha256))
    rows = m._frame_native_original(
        binding(), uuid4(), uuid4(), "inventory", payload, raw, previous="0" * 64, sequence=1
    )
    assert len(rows) > 1
    assert {row.full_raw_checksum for row in rows} == {hashlib.sha256(raw).hexdigest()}
    assert whole_input_reads == {"raw": 1, "metadata": 1}


def memory_snapshot(rows: list[dict[str, Any]]) -> Any:
    # Recompute the whole row chain so the independent byte/shape checks must
    # catch the attack rather than relying on an obsolete outer checksum.
    previous = "0" * 64
    checked = []
    for sequence, row in enumerate(rows, 1):
        body = {**row, "sequence": sequence, "previous_checksum": previous}
        value = RuntimeNativeEvent.model_validate({**body, "checksum": payload_checksum(body)})
        checked.append(value)
        previous = value.checksum
    return SimpleNamespace(
        binding=checked[0].binding,
        events=tuple(checked),
        archives=(),
        manifest=SimpleNamespace(
            producer_instances=(checked[0].producer_instance_id,),
            business_sequence=len(checked),
            business_checksum=previous,
        ),
    )


def replace_metadata(rows: list[dict[str, Any]], encoded: bytes) -> list[dict[str, Any]]:
    result = copy.deepcopy(rows)
    for index, row in enumerate(result):
        chunk = encoded[
            index * NATIVE_METADATA_CHUNK_BYTES : (index + 1) * NATIVE_METADATA_CHUNK_BYTES
        ]
        row["metadata_frame"].update(
            full_checksum=hashlib.sha256(encoded).hexdigest(),
            full_size_bytes=len(encoded),
            data_base64=base64.b64encode(chunk).decode(),
            checksum=hashlib.sha256(chunk).hexdigest(),
            size_bytes=len(chunk),
        )
    return result


def test_consistent_false_whole_metadata_digest_still_rejected_after_rechain() -> None:
    rows = original()
    for row in rows:
        row["metadata_frame"]["full_checksum"] = "f" * 64
    with pytest.raises(InvalidMutation, match="metadata is truncated, extended or differs"):
        m.reassemble_native_events(memory_snapshot(rows))


def test_strict_original_JSON_shape_even_when_all_fragment_and_chain_hashes_match() -> None:
    # Each variant has accurate complete/per-fragment digests; rejection must
    # come from JSON shape/canonicality rather than tamper detection alone.
    nested = b"{}"
    for _ in range(50):
        nested = b'{"nested":' + nested + b"}"
    for encoded in (
        b'{"x":0,"x":1}',
        b'["not-object"]',
        b'{"x": 1}',
        b"\xff\xff",
        nested,
        b'{"duration":0.5}',
    ):
        # Metadata is shorter than physical bytes, so original three raw
        # pieces (and empty metadata suffix pieces) remain independently bound.
        rows = replace_metadata(original(), encoded)[:3]
        for row in rows:
            row["parts"] = 3
        with pytest.raises((ValueError, InvalidMutation)):
            m.reassemble_native_events(memory_snapshot(rows))


def test_full_raw_digest_and_raw_suffix_cannot_borrow_valid_metadata_chain() -> None:
    initial = original()
    wrong_digest = copy.deepcopy(initial)
    for row in wrong_digest:
        row["full_raw_checksum"] = "e" * 64
    with pytest.raises(InvalidMutation, match="original bytes are truncated or differ"):
        m.reassemble_native_events(memory_snapshot(wrong_digest))
    raw_suffix = copy.deepcopy(initial)
    assert raw_suffix[-1]["raw_size_bytes"] == 0
    raw_suffix[-1].update(
        raw_base64=base64.b64encode(b"extra").decode(),
        raw_checksum=hashlib.sha256(b"extra").hexdigest(),
        raw_size_bytes=5,
    )
    with pytest.raises(InvalidMutation, match="metadata/raw fragment sizes differ"):
        m.reassemble_native_events(memory_snapshot(raw_suffix))


def test_explicit_none_preserves_legacy_v1_exact_JSON_and_checksum() -> None:
    row = m._frame_native_original(
        binding(),
        uuid4(),
        uuid4(),
        "legacy_v1",
        {"captured": ["same", 1]},
        b"original",
        previous="0" * 64,
        sequence=1,
    )[0]
    before = row.model_dump(mode="json")
    assert row.profile.endswith(".v1") and "metadata_frame" not in before
    explicit = RuntimeNativeEvent.model_validate({**before, "metadata_frame": None})
    assert explicit.model_dump(mode="json") == before
    assert json.dumps(explicit.model_dump(mode="json"), sort_keys=True) == json.dumps(
        before, sort_keys=True
    )
    body = {key: value for key, value in before.items() if key != "checksum"}
    assert explicit.checksum == before["checksum"] == payload_checksum(body)
