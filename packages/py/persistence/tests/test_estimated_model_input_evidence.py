"""Estimated inputs through the real recorder/journal/HTTP adapter with explicit I/O doubles."""

import asyncio
import base64
import hashlib
import json
from collections.abc import Awaitable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.model_sending import JournaledModelSender
from gridcrew_application.policy import policy_checksum
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_input_estimates import (
    EstimatedModelInputBinding,
    EstimatedModelInputEnvelopeDocument,
    ModelInputEvidenceBinding,
    PreparedEstimatedModelExchange,
)
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import (
    HttpModelTransport,
    ModelTransportInputError,
    encode_chat_payload,
)
from gridcrew_model_gateway.input_estimates import (
    VisibleChatInputEstimator,
    encode_estimated_chat_payload,
    estimate_chat_input,
)
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_input_evidence import SqlModelInputEnvelopes, _binding
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_input_store import InputStoreFixture as Fixture


@dataclass
class PreparationDouble:
    prepared: PreparedEstimatedModelExchange
    claim: ModelAttemptClaim

    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> PreparedEstimatedModelExchange:
        assert request == self.prepared.request and claim == self.claim
        return self.prepared


def select_estimated(f: Fixture, *, enabled: Any = True) -> PreparationDouble:
    p = f.prepared
    preparer = PreparationDouble(
        PreparedEstimatedModelExchange(
            p.request,
            p.target,
            p.messages_json,
            estimate_chat_input(p.request, p.target, p.messages_json),
            p.credential,
        ),
        f.claim,
    )
    f.inputs = SqlModelInputEnvelopes(
        cast(async_sessionmaker[AsyncSession], f),
        f,
        f.authorization,
        f.collector,
        preparer,
        f.blobs,
        encode_chat_payload,
        f,
        environment="test",
        estimated_inputs_enabled=enabled,
        estimated_encoder=partial(encode_estimated_chat_payload, enabled=True),
        input_estimator=VisibleChatInputEstimator(),
    )
    f.journal = SqlModelCallJournal(cast(async_sessionmaker[AsyncSession], f), f, inputs=f.inputs)
    return preparer


async def test_estimated_original_is_private_reused_and_verified_in_original_send_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)

    def forbidden(_: SecretStr) -> str:
        raise AssertionError("input originals must not read provider keys")

    monkeypatch.setattr(SecretStr, "get_secret_value", forbidden)
    binding = await f.inputs.record_input(p.prepared, f.claim)
    assert isinstance(binding, EstimatedModelInputBinding)
    row = f.evidence[binding.evidence_id]
    doc = EstimatedModelInputEnvelopeDocument.model_validate(row.verification_details)
    assert doc.input_estimate == p.prepared.estimate
    assert row.source_kind == "model_input_envelope_v2" and row.schema_version == 2
    assert "token_count" not in row.verification_details
    assert "token_count_checksum" not in binding.model_dump()
    assert "software-only-credential" not in json.dumps(row.verification_details)
    assert p.prepared.messages_json.decode() not in json.dumps(row.verification_details)
    bundle = json.loads(f.blobs.data[doc.object_key])
    assert base64.b64decode(bundle["messages_b64"]) == p.prepared.messages_json
    assert base64.b64decode(bundle["payload_b64"]) == encode_estimated_chat_payload(
        p.prepared.request,
        p.prepared.target,
        p.prepared.messages_json,
        p.prepared.estimate,
        enabled=True,
    )
    writes = f.blobs.writes
    assert await f.inputs.record_input(p.prepared, f.claim) == binding
    assert f.blobs.writes == writes and len(f.evidence) == len(f.audit) == 1
    assert (
        await f.inputs.read_messages(
            cast(AsyncSession, f), p.prepared.request, f.claim, p.prepared.target, binding
        )
        == p.prepared.messages_json
    )
    snapshot = await f.journal.begin_send(
        f.claim, expected_target=p.prepared.target, expected_input=binding
    )
    assert snapshot is not None and snapshot.sent_at >= doc.captured_at
    assert f.binding.input_evidence_id == binding.evidence_id
    assert f.binding.input_evidence_checksum == binding.evidence_checksum
    assert f.binding.input_payload_checksum == binding.payload_checksum
    assert f.send_checks == 2


@pytest.mark.parametrize("estimated", [False, True])
@pytest.mark.parametrize("messages", [False, True])
async def test_existing_input_requires_its_own_evidence_permission_before_storage(
    monkeypatch: pytest.MonkeyPatch, estimated: bool, messages: bool
) -> None:
    f = Fixture(monkeypatch)
    prepared = select_estimated(f).prepared if estimated else f.prepared
    binding = await f.inputs.record_input(prepared, f.claim)
    args = (cast(AsyncSession, f), prepared.request, f.claim, prepared.target, binding)
    read = f.inputs.read_messages if messages else f.inputs.verify_input

    with observe_authorizations() as observed:
        head = f.blobs.head

        def checked_head(key: str) -> Any:
            envelope = observed.envelope()
            assert envelope is not None
            check = envelope.checks[-1]
            actor = envelope.snapshots[check.snapshot_checksum].actor
            assert actor.principal_id == f.collector.principal_id
            assert check.allowed and check.origin == "iam"
            assert (check.action, check.resource_type, check.resource_id) == (
                "evidence:read",
                "evidence",
                binding.evidence_id,
            )
            assert (check.tenant_id, check.organization_id, check.workspace_id) == (
                f.task.tenant_id,
                f.task.organization_id,
                f.task.workspace_id,
            )
            return head(key)

        monkeypatch.setattr(f.blobs, "head", checked_head)
        assert await read(*args) == (prepared.messages_json if messages else None)

    actions = tuple(a for a in f.policy.actions if a != "evidence:read")
    f.grants = (
        replace(
            f.policy,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        ),
    )

    def unexpected_read(*_: object) -> Any:
        pytest.fail("Denied Evidence must never reach object storage")

    monkeypatch.setattr(f.blobs, "head", unexpected_read)
    monkeypatch.setattr(f.blobs, "get_bytes_bounded", unexpected_read)
    with pytest.raises(AuthorizationDenied):
        await read(*args)


async def test_estimated_message_read_uses_one_fresh_download_and_rejects_later_tampering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    binding = await f.inputs.record_input(p.prepared, f.claim)
    arguments = (cast(AsyncSession, f), p.prepared.request, f.claim, p.prepared.target, binding)
    before = f.blobs.reads
    assert await f.inputs.read_messages(*arguments) == p.prepared.messages_json
    assert f.blobs.reads == before + 1
    doc = EstimatedModelInputEnvelopeDocument.model_validate(
        f.evidence[binding.evidence_id].verification_details
    )
    raw = f.blobs.data[doc.object_key]
    f.blobs.data[doc.object_key] = raw[:-1] + bytes([raw[-1] ^ 1])
    with pytest.raises(InvalidMutation):
        await f.inputs.read_messages(*arguments)


async def test_legacy_original_remains_readable_when_estimated_mode_is_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    original = await f.capture()
    row = f.evidence[original.evidence_id]
    before = json.dumps(row.verification_details, sort_keys=True)
    select_estimated(f)
    assert (
        await f.inputs.read_messages(
            cast(AsyncSession, f), f.prepared.request, f.claim, f.prepared.target, original
        )
        == f.prepared.messages_json
    )
    assert row.schema_version == 1 and row.source_kind == "model_input_envelope_v1"
    assert json.dumps(row.verification_details, sort_keys=True) == before
    assert len(f.evidence) == len(f.audit) == 1


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_unselected_estimated_archive_cannot_read_or_write(
    monkeypatch: pytest.MonkeyPatch, enabled: Any
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    binding = await f.inputs.record_input(p.prepared, f.claim)
    writes = f.blobs.writes
    f.inputs._estimated_inputs_enabled = enabled
    for operation in (
        f.inputs.record_input(p.prepared, f.claim),
        f.inputs.verify_input(
            cast(AsyncSession, f), p.prepared.request, f.claim, p.prepared.target, binding
        ),
    ):
        with pytest.raises(InvalidMutation, match="disabled"):
            await operation
    assert f.blobs.writes == writes and f.call.state == "claimed"


@pytest.mark.parametrize("which", ["encoder", "estimator"])
async def test_mode_requires_both_injected_components(
    monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    if which == "encoder":
        f.inputs._estimated_encoder = None
    else:
        f.inputs._input_estimator = None
    with pytest.raises(InvalidMutation, match="disabled"):
        await f.inputs.record_input(p.prepared, f.claim)
    assert not f.evidence and not f.blobs.writes


@pytest.mark.parametrize("estimated_first", [False, True])
async def test_mode_switch_cannot_overwrite_or_duplicate_an_attempt_original(
    monkeypatch: pytest.MonkeyPatch, estimated_first: bool
) -> None:
    f = Fixture(monkeypatch)
    first: ModelInputEvidenceBinding
    second: Awaitable[ModelInputEvidenceBinding]
    if estimated_first:
        p = select_estimated(f)
        first = await f.inputs.record_input(p.prepared, f.claim)
        f.inputs._preparer = f
        second = f.inputs.record_input(f.prepared, f.claim)
    else:
        first = await f.capture()
        p = select_estimated(f)
        second = f.inputs.record_input(p.prepared, f.claim)
    writes = f.blobs.writes
    with pytest.raises(IdempotencyConflict):
        await second
    assert f.blobs.writes == writes and len(f.evidence) == len(f.audit) == 1
    assert f.evidence[first.evidence_id].checksum == first.evidence_checksum


@pytest.mark.parametrize("mode", ["messages", "credential", "estimate", "target"])
async def test_untrusted_prepared_estimate_cannot_capture_original(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    changes: dict[str, dict[str, Any]] = {
        "messages": {"messages_json": b"forged-private-input"},
        "credential": {"credential": SecretStr("forged-private-key")},
        "target": {
            "target": p.prepared.target.model_copy(update={"credential_binding_id": uuid4()})
        },
        "estimate": {
            "estimate": p.prepared.estimate.model_copy(update={"estimated_input_tokens": 1})
        },
    }
    with pytest.raises(InvalidMutation, match="actual scoped preparation"):
        await f.inputs.record_input(replace(p.prepared, **changes[mode]), f.claim)
    assert not f.evidence and not f.blobs.writes


@pytest.mark.parametrize("mode", ["collector", "authority", "expired", "readback", "same_actor"])
async def test_same_original_scope_and_storage_failures_prevent_estimated_capture(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    if mode == "collector":
        f.grants = ()
    elif mode == "authority":
        f.deny_authority = True
    elif mode == "expired":
        f.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    elif mode == "same_actor":
        f.inputs._collector = replace(
            f.collector, principal_id=f.context.request.context.actor_principal_id
        )
    else:
        f.blobs.corrupt = True
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.inputs.record_input(p.prepared, f.claim)
    assert not f.evidence and not f.audit and f.call.state == "claimed"


@pytest.mark.parametrize(
    "mode",
    [
        "estimate",
        "estimator_source",
        "messages",
        "scope",
        "kind",
        "version",
        "body",
        "payload",
        "count_disguise",
    ],
)
async def test_rehashed_originals_still_require_exact_estimate_source_and_wire(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    binding = await f.inputs.record_input(p.prepared, f.claim)
    row = f.evidence[binding.evidence_id]
    doc = EstimatedModelInputEnvelopeDocument.model_validate(row.verification_details)
    estimate = doc.input_estimate
    if mode in {"estimate", "estimator_source", "messages"}:
        changes: dict[str, dict[str, Any]] = {
            "estimate": {"estimated_input_tokens": 1},
            "estimator_source": {"estimator_checksum": "f" * 64},
            "messages": {"messages_checksum": "f" * 64},
        }
        doc = doc.model_copy(update={"input_estimate": estimate.model_copy(update=changes[mode])})
    elif mode == "scope":
        row.workspace_id = uuid4()
    elif mode == "kind":
        row.source_kind = "model_input_envelope_v1"
    elif mode == "version":
        row.schema_version = 1
    elif mode == "body":
        f.blobs.data[doc.object_key] = b"X" + f.blobs.data[doc.object_key][1:]
    elif mode == "payload":
        doc = doc.model_copy(update={"payload_checksum": "f" * 64})
    else:
        row.verification_status = "unverified"
    row.verification_details = doc.model_dump(mode="json")
    row.checksum = payload_checksum(row.verification_details)
    binding = _binding(doc, binding.evidence_id)
    with pytest.raises(InvalidMutation):
        await f.journal.begin_send(
            f.claim, expected_target=p.prepared.target, expected_input=binding
        )
    assert f.call.state == "claimed" and f.reservation.sent_at is None


async def test_current_permission_is_checked_after_estimated_original_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    binding = await f.inputs.record_input(p.prepared, f.claim)
    f.revoke_after_proof = True
    with pytest.raises(AuthorizationDenied):
        await f.journal.begin_send(
            f.claim, expected_target=p.prepared.target, expected_input=binding
        )
    assert f.send_checks == 2 and f.call.state == "claimed" and f.reservation.sent_at is None


@pytest.mark.parametrize("mode", ["response", "timeout", "cancel"])
async def test_full_sender_archives_estimate_before_one_post_and_keeps_unknown_held(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    calls = 0
    started = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert f.call.state == "sending" and len(f.evidence) == 1
        assert f.binding.input_evidence_id is not None
        row = f.evidence[f.binding.input_evidence_id]
        doc = EstimatedModelInputEnvelopeDocument.model_validate(row.verification_details)
        assert doc.input_estimate.payload_checksum == hashlib.sha256(request.content).hexdigest()
        started.set()
        if mode == "cancel":
            await asyncio.Event().wait()
        if mode == "timeout":
            raise httpx.ReadTimeout("private data must not enter receipt")
        return httpx.Response(200, stream=httpx.ByteStream(f.body))

    sender = JournaledModelSender(
        p,
        f.journal,
        HttpModelTransport(transport=httpx.MockTransport(respond), estimated_inputs_enabled=True),
        f.proof,
        f.inputs,
    )
    running = asyncio.create_task(sender.send(p.prepared.request, f.claim))
    await asyncio.wait_for(started.wait(), timeout=5)
    if mode == "cancel":
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    else:
        receipt = await running
        assert receipt is not None and receipt.outcome == (
            "unknown" if mode == "timeout" else "failed"
        )
    assert calls == 1 and len(f.evidence) == 2 and len(f.receipts) == 1
    assert f.reservation.state == "pending"
    cost = f.receipts[0].body["cost"]
    assert isinstance(cost, dict) and cost["status"] == "unknown"
    with pytest.raises(InvalidMutation):
        await sender.send(p.prepared.request, f.claim)
    assert calls == 1


async def test_default_transport_refuses_estimated_sender_before_archiving(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    p = select_estimated(f)
    sender = JournaledModelSender(p, f.journal, HttpModelTransport(), f.proof, f.inputs)
    with pytest.raises(ModelTransportInputError, match="disabled"):
        await sender.send(p.prepared.request, f.claim)
    assert not f.evidence and not f.blobs.writes and f.call.state == "claimed"


async def test_generic_evidence_api_cannot_mint_estimated_original_kind() -> None:
    with pytest.raises(InvalidMutation, match="controlled runtime producer"):
        await ArtifactService.create_evidence(
            ArtifactService(
                cast(Any, None),
                cast(Any, None),
                cast(Any, None),
                environment="test",
                max_upload_bytes=1,
            ),
            cast(Any, None),
            workspace_id=None,
            source_kind="model_input_envelope_v2",
            source="caller",
            request_id=None,
            service_or_model_version=None,
            data_time=None,
            checksum="a" * 64,
            idempotency_key="software-only",
        )
