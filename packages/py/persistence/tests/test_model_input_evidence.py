"""Real policy and input/journal composition with explicit storage/preparation doubles."""

import asyncio
import base64
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.model_sending import JournaledModelSender
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_sending import (
    ModelAttemptClaim,
    ModelInputBinding,
    ModelInputEnvelopeDocument,
    ModelInputTokenCount,
    PreparedModelExchange,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import HttpModelTransport, encode_chat_payload
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_input_evidence import SqlModelInputEnvelopes, _binding
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_observation_store import ObservationStoreFixture
from tests.fixtures.m3_model_sending import prepared_exchange


class Fixture(ObservationStoreFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        template, _send = prepared_exchange()
        target = template.target
        self.context = self.context.model_copy(
            update={"send": self.context.send.model_copy(update={"target": target})}
        )
        self.prepared = replace(
            template,
            request=self.context.request,
            input_binding=None,
            token_count=template.token_count.model_copy(
                update={"request_hash": self.call.request_hash}
            ),
        )
        self.counter_template = self.prepared.token_count
        monkeypatch.setattr(self, "binding", None)
        self.call.state = self.attempt.state = "claimed"
        self.attempt.sent_at = None
        self.attempt.lease_until = datetime.now(UTC) + timedelta(seconds=45)
        self.reservation.sent_at = None
        self.claim = ModelAttemptClaim(
            self.call.tenant_id,
            self.call.id,
            1,
            1,
            self.attempt.claim_handle,
            self.attempt.lease_until,
        )
        self.grant = BudgetGrant(
            replace(self.actor, principal_id=self.context.request.context.actor_principal_id),
            tuple(a.id for a in self.accounts),
            self.task.organization_id,
            self.task.workspace_id,
            (),
            allowed_model_targets=(target.target_key,),
            verified_targets=(target,),
        )
        self.deny_authority = False
        self.send_checks = 0
        self.revoke_after_proof = False
        self.expire_after_proof = False
        self.inputs = SqlModelInputEnvelopes(
            cast(async_sessionmaker[AsyncSession], self),
            self,
            self.authorization,
            self.collector,
            self,
            self.blobs,
            encode_chat_payload,
            self,
            environment="test",
        )
        self.journal = SqlModelCallJournal(
            cast(async_sessionmaker[AsyncSession], self), self, inputs=self.inputs
        )

        async def audit(_: object, **kwargs: Any) -> None:
            self.audit.append(kwargs)

        monkeypatch.setattr("gridcrew_persistence.model_input_evidence.append_change", audit)

    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> PreparedModelExchange:
        assert request == self.prepared.request and claim == self.claim
        return self.prepared

    def count(
        self, request: ModelCallRequest, target: ModelTargetDescriptor, messages: bytes
    ) -> ModelInputTokenCount:
        return self.counter_template.model_copy(
            update={
                "request_hash": request.request_hash,
                "target": target,
                "messages_checksum": hashlib.sha256(messages).hexdigest(),
            }
        )

    async def authorize(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        stage: str,
        receipt: ModelCallReceipt | None = None,
    ) -> BudgetGrant:
        if stage == "receipt":
            assert receipt is not None
            return await self.proof.verify_observation(session, request, receipt)
        if stage == "send":
            self.send_checks += 1
            if self.expire_after_proof and self.send_checks == 2:
                self.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        if self.deny_authority or (self.revoke_after_proof and self.send_checks == 2):
            raise AuthorizationDenied("current execution/egress/target/budget proof denied")
        return self.grant

    async def capture(self) -> ModelInputBinding:
        return await self.inputs.record_input(self.prepared, self.claim)


async def test_input_bytes_are_private_retrievable_and_bound_in_same_send_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)

    def forbidden(_: SecretStr) -> str:
        raise AssertionError("input capture must not read provider key values")

    monkeypatch.setattr(SecretStr, "get_secret_value", forbidden)
    binding = await f.capture()
    row = f.evidence[binding.evidence_id]
    assert row.verification_status == "verified" and row.actor_id == f.collector.principal_id
    assert len(f.audit) == 1 and "software-only-credential" not in json.dumps(f.audit, default=str)
    assert f.prepared.messages_json.decode() not in json.dumps(row.verification_details)
    doc = ModelInputEnvelopeDocument.model_validate(row.verification_details)
    bundle = json.loads(f.blobs.data[doc.object_key])
    assert base64.b64decode(bundle["messages_b64"]) == f.prepared.messages_json
    assert base64.b64decode(bundle["payload_b64"]) == encode_chat_payload(
        f.prepared.request, f.prepared.target, f.prepared.messages_json, f.prepared.token_count
    )
    assert f.call.state == "claimed" and f.reservation.sent_at is None
    assert await f.capture() == binding and len(f.evidence) == 1 and len(f.audit) == 1
    snapshot = await f.journal.begin_send(
        f.claim, expected_target=f.prepared.target, expected_input=binding
    )
    assert snapshot is not None and snapshot.sent_at >= doc.captured_at
    assert f.binding.input_evidence_id == binding.evidence_id
    assert f.binding.input_evidence_checksum == binding.evidence_checksum
    assert f.binding.input_payload_checksum == binding.payload_checksum and f.send_checks == 2


@pytest.mark.parametrize("mode", ["messages", "credential", "target", "count"])
async def test_private_caller_cannot_capture_a_different_prepared_input(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    f = Fixture(monkeypatch)
    changes: dict[str, dict[str, Any]] = {
        "messages": {"messages_json": b"private forged message"},
        "credential": {"credential": SecretStr("other-software-key")},
        "target": {
            "target": f.prepared.target.model_copy(update={"credential_binding_id": uuid4()})
        },
        "count": {
            "token_count": f.prepared.token_count.model_copy(update={"input_token_upper_bound": 1})
        },
    }
    change = changes[mode]
    with pytest.raises(InvalidMutation, match="actual scoped preparation"):
        await f.inputs.record_input(replace(f.prepared, **change), f.claim)
    assert not f.evidence and f.blobs.writes == 0


@pytest.mark.parametrize(
    "mode", ["collector_revoked", "same_actor", "authority_revoked", "expired_claim", "readback"]
)
async def test_capture_denial_never_registers_sent_or_verified_evidence(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    f = Fixture(monkeypatch)
    if mode == "collector_revoked":
        f.grants = ()
    elif mode == "same_actor":
        f.inputs._collector = replace(
            f.collector, principal_id=f.context.request.context.actor_principal_id
        )
    elif mode == "authority_revoked":
        f.deny_authority = True
    elif mode == "expired_claim":
        f.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    else:
        f.blobs.corrupt = True
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.capture()
    assert not f.evidence and not f.audit and f.call.state == "claimed"
    assert f.reservation.sent_at is None


@pytest.mark.parametrize(
    "mode",
    [
        "unverified",
        "scope",
        "target",
        "request",
        "count",
        "path",
        "bytes",
        "payload",
        "future_time",
    ],
)
async def test_rehashed_or_replaced_input_facts_cannot_qualify_for_sending(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    f = Fixture(monkeypatch)
    binding = await f.capture()
    row = f.evidence[binding.evidence_id]
    data = row.verification_details
    if mode == "unverified":
        row.verification_status = "unverified"
    elif mode == "scope":
        row.workspace_id = uuid4()
    elif mode == "target":
        data["token_count"]["target"]["credential_binding_id"] = str(uuid4())  # type: ignore[index]
    elif mode == "request":
        data["request_hash"] = "f" * 64
    elif mode == "count":
        data["token_count"]["input_token_upper_bound"] = 1  # type: ignore[index]
    elif mode == "path":
        data["object_key"] = str(data["object_key"]).replace("/model-inputs/", "/other/")
    elif mode == "bytes":
        key = str(data["object_key"])
        f.blobs.data[key] = b"X" + f.blobs.data[key][1:]
    elif mode == "future_time":
        row.data_time = f.prepared.request.deadline + timedelta(seconds=1)
        data["captured_at"] = row.data_time.isoformat()
    else:
        data["payload_checksum"] = "f" * 64
    doc = ModelInputEnvelopeDocument.model_validate(data)
    row.checksum = payload_checksum(doc.model_dump(mode="json"))
    binding = _binding(doc, binding.evidence_id)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.journal.begin_send(
            f.claim, expected_target=f.prepared.target, expected_input=binding
        )
    assert f.call.state == "claimed" and f.reservation.sent_at is None


async def test_changed_valid_count_cannot_overwrite_first_input_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    binding = await f.capture()
    f.prepared = replace(
        f.prepared,
        token_count=f.prepared.token_count.model_copy(
            update={"tokenizer_profile_checksum": "d" * 64}
        ),
    )
    with pytest.raises(IdempotencyConflict):
        await f.capture()
    assert (
        len(f.evidence) == 1
        and f.evidence[binding.evidence_id].checksum == binding.evidence_checksum
    )


async def test_original_authority_is_checked_again_after_input_storage_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    binding = await f.capture()
    f.revoke_after_proof = True
    with pytest.raises(AuthorizationDenied):
        await f.journal.begin_send(
            f.claim, expected_target=f.prepared.target, expected_input=binding
        )
    assert f.send_checks == 2 and f.call.state == "claimed" and f.reservation.sent_at is None


async def test_new_sender_cannot_use_legacy_journal_without_input_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    binding = await f.capture()
    legacy = SqlModelCallJournal(cast(async_sessionmaker[AsyncSession], f), f)
    with pytest.raises(InvalidMutation, match="input Evidence proof"):
        await legacy.begin_send(f.claim, expected_target=f.prepared.target, expected_input=binding)


async def test_expired_lease_after_input_read_does_not_commit_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture(monkeypatch)
    binding = await f.capture()
    f.expire_after_proof = True
    assert (
        await f.journal.begin_send(
            f.claim, expected_target=f.prepared.target, expected_input=binding
        )
        is None
    )
    assert f.call.state == "claimed" and f.reservation.sent_at is None


@pytest.mark.parametrize("cancel", [False, True])
async def test_full_sender_persists_input_then_wire_and_receipt_without_duplicate_post(
    monkeypatch: pytest.MonkeyPatch,
    cancel: bool,
) -> None:
    f = Fixture(monkeypatch)
    calls = 0
    started = asyncio.Event()

    async def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert len(f.evidence) == 1 and f.binding.input_evidence_id in f.evidence
        assert f.call.state == "sending"
        started.set()
        if cancel:
            await asyncio.Event().wait()
        return httpx.Response(200, stream=httpx.ByteStream(f.body))

    sender = JournaledModelSender(
        f, f.journal, HttpModelTransport(transport=httpx.MockTransport(handle)), f.proof, f.inputs
    )
    running = asyncio.create_task(sender.send(f.prepared.request, f.claim))
    await started.wait()
    if cancel:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    else:
        receipt = await running
        assert receipt is not None and receipt.outcome == "failed"
    assert calls == 1 and len(f.evidence) == 2 and len(f.receipts) == 1
    assert f.reservation.state == "pending"
    assert f.receipts[0].body["outcome"] == ("unknown" if cancel else "failed")
    with pytest.raises(InvalidMutation):
        await sender.send(f.prepared.request, f.claim)
    assert calls == 1
