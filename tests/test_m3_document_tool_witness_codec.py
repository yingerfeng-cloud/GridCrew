"""Lossless Tool-only wire repair; synthetic original checks, no live I/O."""

import json
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import AuthorizationCapture
from gridcrew_application.historical_tool_authorization import (
    original_document_tool_authorization_violations,
)
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.tool_authorizations import (
    DocumentToolIAMV2,
    ToolAuthorizationEnvelope,
    ToolAuthorizationEnvelopeV2,
    decode_document_tool_envelope,
    document_tool_iam,
    encode_document_tool_envelope,
    pack_document_tool_iam,
)
from gridcrew_persistence import document_tool_dispatches
from gridcrew_persistence.tool_authorizations import (
    document_tool_authorization_capture,
    tool_authorization_capture_envelope,
)

from tests.fixtures.m3_tool_authorizations import tool_authorization_fixture
from tests.test_m3_tool_authorization_reads import read as historical_read
from tests.test_m3_tool_authorization_replay import captured


def repeated(iam: ModelAuthorizationEnvelope) -> ModelAuthorizationEnvelope:
    # Exercise the current shared 512 KiB bound, retaining all logical positions.
    for factor in range(2, 2048 // len(iam.checks) + 1):
        logical = ModelAuthorizationEnvelope(
            evaluator_checksum=iam.evaluator_checksum,
            snapshots=dict(iam.snapshots),
            checks=iam.checks * factor,
        )
        if len(logical.model_dump_json().encode()) > 524288:
            return logical
    raise AssertionError("Synthetic repeated capture must exceed the unchanged byte bound")


def v2(old: ToolAuthorizationEnvelope, iam: DocumentToolIAMV2) -> ToolAuthorizationEnvelopeV2:
    return ToolAuthorizationEnvelopeV2.model_validate(
        {
            **old.model_dump(),
            "profile": "gridcrew.document-tool.authorization-envelope.v2",
            "iam": iam.model_dump(),
        }
    )


async def test_v1_bytes_and_shared_default_remain_v1_but_doc_overflow_is_lossless_v2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, dispatch = await captured(monkeypatch, nested=True)
    capture = AuthorizationCapture(snapshots=dict(old.iam.snapshots), checks=list(old.iam.checks))
    assert document_tool_authorization_capture(capture) == old.iam
    raw = old.model_dump_json().encode()
    assert encode_document_tool_envelope(old) == raw
    assert decode_document_tool_envelope(raw) == old
    assert decode_document_tool_envelope(json.dumps(old.model_dump(mode="json")).encode()) == old
    legacy_without_profile = old.model_dump(mode="json")
    legacy_without_profile.pop("profile")
    assert decode_document_tool_envelope(json.dumps(legacy_without_profile).encode()) == old
    with pytest.raises(ValueError):
        decode_document_tool_envelope(
            json.dumps({**legacy_without_profile, "profile": None}).encode()
        )
    logical = repeated(old.iam)
    capture.checks = list(logical.checks)
    with pytest.raises(InvalidMutation):
        tool_authorization_capture_envelope(capture)
    packed = document_tool_authorization_capture(capture)
    assert isinstance(packed, DocumentToolIAMV2)
    assert packed.logical() == logical and packed.snapshots == old.iam.snapshots
    envelope = v2(old, packed)
    assert (
        original_document_tool_authorization_violations(
            envelope, dispatch.document, dispatch.request
        )
        == ()
    )
    raw = encode_document_tool_envelope(envelope)
    assert len(raw) <= 1048576 and decode_document_tool_envelope(raw) == envelope
    assert document_tool_iam(envelope).checks == logical.checks


@pytest.fixture
async def packed_case(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, ...]:
    old, dispatch = await captured(monkeypatch, nested=True)
    logical = repeated(old.iam)
    packed = document_tool_authorization_capture(
        AuthorizationCapture(snapshots=dict(logical.snapshots), checks=list(logical.checks))
    )
    assert isinstance(packed, DocumentToolIAMV2)
    return old, dispatch, logical, packed


@pytest.mark.parametrize(
    "change",
    [
        "bool",
        "float",
        "negative",
        "range",
        "order",
        "duplicate",
        "orphan",
        "snapshot",
        "check_ref",
        "extra",
        "positions",
        "profile",
    ],
)
async def test_dictionary_and_positions_fail_closed(
    packed_case: tuple[Any, ...], change: str
) -> None:
    _, _, _, packed = packed_case
    body = packed.model_dump(mode="json")
    if change in {"bool", "float", "negative", "range"}:
        body["check_order"][0] = {
            "bool": True,
            "float": 0.0,
            "negative": -1,
            "range": len(body["check_table"]),
        }[change]
    elif change == "order":
        body["check_table"][0], body["check_table"][1] = (
            body["check_table"][1],
            body["check_table"][0],
        )
        body["check_order"] = [1 if i == 0 else 0 if i == 1 else i for i in body["check_order"]]
    elif change == "duplicate":
        body["check_order"].append(len(body["check_table"]))
        body["check_table"].append(body["check_table"][0])
    elif change == "orphan":
        extra = {**body["check_table"][0], "resource_id": str(uuid4())}
        body["check_table"].append(extra)
    elif change == "snapshot":
        body["snapshots"]["0" * 64] = next(iter(body["snapshots"].values()))
    elif change == "check_ref":
        body["check_table"][0]["snapshot_checksum"] = "0" * 64
    elif change == "extra":
        body["unknown"] = "not admitted"
    elif change == "positions":
        body["check_order"] = [0] * 2049
    else:
        body["profile"] = "unknown"
    with pytest.raises(ValueError):
        DocumentToolIAMV2.model_validate(body)


@pytest.mark.parametrize("change", ["whitespace", "unknown", "bytes", "depth", "nodes"])
async def test_wire_version_canonical_and_shape_limits(
    packed_case: tuple[Any, ...], change: str
) -> None:
    old, _, _, packed = packed_case
    raw = encode_document_tool_envelope(v2(old, packed))
    if change == "whitespace":
        raw = b" " + raw
    elif change == "unknown":
        raw = b'{"profile":"unknown"}'
    elif change == "bytes":
        raw = b" " * 1048577
    elif change == "depth":
        raw = b"[" * 41 + b"0" + b"]" * 41
    else:
        raw = json.dumps([None] * 131072, separators=(",", ":")).encode()
    with pytest.raises(ValueError):
        decode_document_tool_envelope(raw)


async def test_large_logical_repetition_never_materializes_expanded_json(
    packed_case: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, _, _, _ = packed_case
    check = old.iam.checks[0].model_copy(update={"policy_versions": ("x" * 256,) * 1024})
    logical = ModelAuthorizationEnvelope(
        evaluator_checksum=old.iam.evaluator_checksum,
        snapshots={check.snapshot_checksum: old.iam.snapshots[check.snapshot_checksum]},
        checks=(check,) * 2048,
    )

    def forbidden(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("Expanded logical JSON must never be materialized")

    monkeypatch.setattr(ModelAuthorizationEnvelope, "model_dump_json", forbidden)
    packed = document_tool_authorization_capture(
        AuthorizationCapture(snapshots=dict(logical.snapshots), checks=list(logical.checks))
    )
    assert isinstance(packed, DocumentToolIAMV2)
    rebuilt = packed.logical()
    assert len(rebuilt.checks) == 2048 and rebuilt.checks[0] is rebuilt.checks[-1]
    raw = encode_document_tool_envelope(v2(old, packed))
    assert len(raw) < 524288 and decode_document_tool_envelope(raw) == v2(old, packed)
    other = check.model_copy(update={"resource_id": uuid4()})
    oversized = ModelAuthorizationEnvelope(
        evaluator_checksum=logical.evaluator_checksum,
        snapshots=dict(logical.snapshots),
        checks=(check, other),
    )
    with pytest.raises(ValueError, match="byte bound"):
        pack_document_tool_iam(oversized)


async def test_current_write_readback_and_historical_replay_preserve_all_logical_positions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await tool_authorization_fixture(monkeypatch, nested=True, authorize=False)
    original = document_tool_authorization_capture
    from gridcrew_application.authorization_capture import authorization_evaluator_checksum

    old_evaluator_checksum = authorization_evaluator_checksum()

    def synthetic_repeats(capture: AuthorizationCapture) -> Any:
        # Explicit synthetic repeated observations; the actual source/current
        # checks and both first/final captures still execute normally.
        checks = list(
            repeated(
                ModelAuthorizationEnvelope(
                    evaluator_checksum=old_evaluator_checksum,
                    snapshots=dict(capture.snapshots),
                    checks=tuple(capture.checks),
                )
            ).checks
        )
        assert len(checks) <= 2048
        return original(AuthorizationCapture(snapshots=dict(capture.snapshots), checks=checks))

    monkeypatch.setattr(
        document_tool_dispatches, "document_tool_authorization_capture", synthetic_repeats
    )
    await f.authority.authorize_send(f.dispatch)
    raw = f.f.f.f.blobs.data[f.document.object_key]
    envelope = decode_document_tool_envelope(raw)
    assert isinstance(envelope, ToolAuthorizationEnvelopeV2)
    logical = document_tool_iam(envelope)
    assert f.document.check_count == len(logical.checks) > len(envelope.iam.check_table)
    f.f.f.f.original_grants = ()
    result = await cast(Any, historical_read)(f)
    assert result.verification == "original_checks_replayed" and not result.violations
    assert result.replayed_check_count == f.document.check_count


async def test_encoded_denial_is_replayed_at_every_original_position(
    packed_case: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application import historical_tool_authorization as replay
    from gridcrew_application.policy import evaluate

    old, dispatch, logical, packed = packed_case
    calls = []

    def checked(*args: Any) -> Any:
        calls.append(True)
        return evaluate(*args)

    monkeypatch.setattr(replay, "evaluate", checked)
    assert (
        original_document_tool_authorization_violations(
            v2(old, packed), dispatch.document, dispatch.request
        )
        == ()
    )
    assert len(calls) == len(logical.checks)
    body = packed.model_dump(mode="json")
    body["check_table"][0]["allowed"] = False
    damaged = DocumentToolIAMV2.model_validate(body)
    violations = original_document_tool_authorization_violations(
        v2(old, damaged), dispatch.document, dispatch.request
    )
    assert violations and "original_action_denied" in violations
