"""Original archive/IAM algorithms + one real ASGI call; repetitions are capacity data.

SQL/blob/index/native closure are explicit memory ports, never live proof.
"""

import base64
import copy
import hashlib
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application import evaluation_privacy_sealed_sources as m
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_privacy_runtime import RuntimeNativeEvent
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.test_m3_api_public_health_sources import actual_app, capture, exchange
from tests.test_m3_privacy_sealed_sources import encode, prepare, reader

_CLOSING: dict[str, Any] | None = None


async def closing() -> dict[str, Any]:
    global _CLOSING
    if _CLOSING is None:
        source, rows = capture(actual_app())
        await exchange(source, "/health/live")
        _CLOSING = next(row[1] for row in rows if row[0] == "http_closing")
    return copy.deepcopy(_CLOSING)


async def large(x: Any, count: int = 180, body: bytes = b"original\x00bytes" * 20000) -> Any:
    meta = await closing()
    meta["exchanges"] = [copy.deepcopy(meta["exchanges"][0]) for _ in range(count)]
    producer, epoch = x.originals[0][:2]
    x.originals = (
        *x.originals[:-1],
        (producer, epoch, "capacity_http_closing", meta, body),
        x.originals[-1],
    )
    return meta


@pytest.mark.parametrize("count", [20, 180, 720])
async def test_large_actual_exchange_shape_M1_roundtrip_is_lossless_and_bounded(count: int) -> None:
    x = await prepare()
    expected = await large(x, count)
    token = await encode(x)
    service, _ = await reader(x, token)
    snapshot = await service.read_run(x.x.f.subject, x.record)
    decoded = m.reassemble_native_events(snapshot)
    assert [
        (e.producer_instance_id, e.epoch_id, e.kind, dict(e.payload), e.raw) for e in decoded
    ] == list(x.originals)
    output = next(e for e in decoded if e.kind == "capacity_http_closing")
    assert output.payload == expected and len(output.payload["exchanges"]) == count
    fragments = [e for e in snapshot.events if e.kind == output.kind]
    assert fragments and all(e.profile.endswith(".v2") for e in fragments)
    assert all(e.payload == {} and e.metadata_frame is not None for e in fragments)
    assert all(len(raw) <= 262144 for raw in x.blobs.data.values())


async def test_small_v1_serialization_and_original_checksum_have_no_new_field() -> None:
    x = await prepare()
    producer, epoch = uuid4(), uuid4()
    rows = m._frame_native_original(
        x.binding,
        producer,
        epoch,
        "small",
        {"value": "same"},
        b"abc",
        previous="0" * 64,
        sequence=1,
    )
    assert len(rows) == 1 and rows[0].profile.endswith(".v1")
    old = rows[0].model_dump(mode="json")
    assert "metadata_frame" not in old
    checksum = old.pop("checksum")
    assert checksum == payload_checksum(old)
    assert RuntimeNativeEvent.model_validate({**old, "checksum": checksum}).model_dump(
        mode="json"
    ) == {**old, "checksum": checksum}
    assembly_bytes({"event": rows[0].model_dump(mode="json")})


async def test_small_bytes_but_large_json_graph_uses_framing() -> None:
    x = await prepare()
    rows = m._frame_native_original(
        x.binding,
        uuid4(),
        uuid4(),
        "shape",
        {"values": [0] * 17000},
        b"",
        previous="0" * 64,
        sequence=1,
    )
    assert rows and all(row.profile.endswith(".v2") for row in rows)


async def snapshot_large() -> Any:
    x = await prepare()
    await large(x)
    token = await encode(x)
    service, _ = await reader(x, token)
    return await service.read_run(x.x.f.subject, x.record)


def rechain(snapshot: Any, rows: list[Any]) -> Any:
    previous = "0" * 64
    rebuilt = []
    for sequence, row in enumerate(rows, 1):
        body = (
            row.model_dump(mode="json", exclude={"checksum"})
            if isinstance(row, RuntimeNativeEvent)
            else row
        )
        body = {**body, "sequence": sequence, "previous_checksum": previous}
        event = RuntimeNativeEvent.model_validate({**body, "checksum": payload_checksum(body)})
        rebuilt.append(event)
        previous = event.checksum
    body = snapshot.manifest.model_dump(mode="json", exclude={"source_checksum"})
    body.update(business_checksum=previous, business_sequence=len(rebuilt))
    manifest = type(snapshot.manifest).model_validate(
        {**body, "source_checksum": payload_checksum(body)}
    )
    return snapshot.model_copy(update={"events": tuple(rebuilt), "manifest": manifest})


@pytest.mark.parametrize("damage", ["bytes", "missing", "reorder", "mixed_checksum", "extra_empty"])
async def test_metadata_fragment_attacks_rejected_after_recomputed_chain(damage: str) -> None:
    snapshot = await snapshot_large()
    rows = list(snapshot.events)
    locations = [i for i, e in enumerate(rows) if e.kind == "capacity_http_closing"]
    first = locations[0]
    if damage == "missing":
        del rows[first + 1]
    elif damage == "reorder":
        rows[first], rows[first + 1] = rows[first + 1], rows[first]
    elif damage == "extra_empty":
        body = rows[first].model_dump(mode="json", exclude={"checksum"})
        body["parts"] += 1
        rows[first] = body
    else:
        body = rows[first].model_dump(mode="json", exclude={"checksum"})
        frame = body["metadata_frame"]
        if damage == "bytes":
            raw = base64.b64decode(frame["data_base64"])
            raw = b"!" + raw[1:]
            frame.update(
                data_base64=base64.b64encode(raw).decode(), checksum=hashlib.sha256(raw).hexdigest()
            )
        else:
            frame["full_checksum"] = "f" * 64
        rows[first] = body
    with pytest.raises((InvalidMutation, ValidationError, ValueError)):
        m.reassemble_native_events(rechain(snapshot, rows))


async def test_unbounded_metadata_shape_rejected_before_M1_write() -> None:
    x = await prepare()
    payload: dict[str, Any] = {}
    for _ in range(50):
        payload = {"nested": payload}
    producer, epoch = x.originals[0][:2]
    x.originals = (*x.originals[:-1], (producer, epoch, "too_deep", payload, b""), x.originals[-1])
    with pytest.raises(ValueError):
        await encode(x)
    assert not x.store.artifacts and not x.store.evidence and not x.blobs.data


async def test_v2_cannot_carry_inline_payload_or_v1_metadata_frame() -> None:
    snapshot = await snapshot_large()
    event = next(e for e in snapshot.events if e.metadata_frame is not None)
    for change in (
        {"payload": {"hidden": "value"}},
        {"profile": "gridcrew.evaluation.owned-native-event.v1"},
    ):
        body = {**event.model_dump(mode="json", exclude={"checksum"}), **change}
        with pytest.raises(ValidationError):
            RuntimeNativeEvent.model_validate({**body, "checksum": payload_checksum(body)})


async def test_framed_M1_current_evidence_read_revocation_still_blocks() -> None:
    x = await prepare()
    await large(x)
    token = await encode(x)
    service, _ = await reader(x, token)
    x.iam.denied.add("evidence:read")
    with pytest.raises(AuthorizationDenied):
        await service.read_run(x.x.f.subject, x.record)


async def test_original_M1_depth25_metadata_is_not_hidden_by_framing() -> None:
    x = await prepare()
    allowed: dict[str, Any] = {"leaf": 1}
    for _ in range(20):
        allowed = {"nested": allowed}
    # Original page nesting adds three levels: allowed metadata depth21 =>24.
    assembly_bytes({"events": [{"payload": allowed}]})
    accepted = m._frame_native_original(
        x.binding, uuid4(), uuid4(), "depth24", allowed, b"", previous="0" * 64, sequence=1
    )
    assert accepted[0].profile.endswith(".v1")
    too_deep = {"nested": allowed}
    with pytest.raises(ValueError, match="depth_limit"):
        assembly_bytes({"events": [{"payload": too_deep}]})
    with pytest.raises(ValueError, match="depth_limit"):
        m._frame_native_original(
            x.binding, uuid4(), uuid4(), "depth25", too_deep, b"", previous="0" * 64, sequence=1
        )
