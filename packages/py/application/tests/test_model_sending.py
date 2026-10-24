"""Sender ordering with actual HTTP adapter and explicit journal/preparation/storage doubles."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.model_sending import JournaledModelSender
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_input_estimates import ModelInputEvidenceBinding, ModelPreparedInput
from gridcrew_contracts.model_observations import ModelSendSnapshot, ModelWireContext
from gridcrew_contracts.model_sending import (
    ModelAttemptClaim,
    ModelInputBinding,
    PreparedModelExchange,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import HttpModelTransport, ModelTransportInputError
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt

from tests.fixtures.m3_model_observations import wire_fixture
from tests.fixtures.m3_model_sending import prepared_exchange


class Harness:
    def __init__(self, mode: str = "success") -> None:
        self.prepared, self.snapshot = prepared_exchange()
        self.claim = ModelAttemptClaim(
            self.snapshot.tenant_id,
            self.snapshot.call_id,
            self.snapshot.attempt,
            self.snapshot.fence,
            uuid4(),
            datetime.now(UTC) + timedelta(seconds=30),
        )
        self.mode = mode
        self.order: list[str] = []
        self.observations: list[ModelWireContext] = []
        self.receipts: list[ModelCallReceipt] = []
        self.committed = False
        self.http_started = asyncio.Event()
        self.transport = HttpModelTransport(transport=httpx.MockTransport(self.handle))
        self.sender = JournaledModelSender(self, self, self.transport, self, self)

    async def record_input(
        self, prepared: ModelPreparedInput, claim: ModelAttemptClaim
    ) -> ModelInputBinding:
        assert isinstance(prepared, PreparedModelExchange)
        assert prepared == self.prepared and claim == self.claim
        self.order.append("input_evidence")
        if self.mode == "input_storage_failed":
            raise InvalidMutation("input evidence storage unavailable")
        assert prepared.input_binding is not None
        return prepared.input_binding

    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> PreparedModelExchange:
        assert request == self.prepared.request and claim == self.claim
        self.order.append("prepare")
        if self.mode == "prepare_denied":
            raise InvalidMutation("trusted input builder denied")
        return self.prepared

    async def begin_send(
        self,
        claim: ModelAttemptClaim,
        *,
        expected_target: ModelTargetDescriptor,
        expected_input: ModelInputEvidenceBinding,
    ) -> ModelSendSnapshot | None:
        assert claim == self.claim and expected_target == self.prepared.target
        assert expected_input == self.prepared.input_binding
        if self.mode == "send_denied":
            raise InvalidMutation("send authority denied")
        if self.mode == "stale" or self.committed:
            self.order.append("claim_unavailable")
            return None
        self.committed = True
        self.order.append("send_committed")
        return self.snapshot

    async def handle(self, _request: httpx.Request) -> httpx.Response:
        assert self.committed
        self.order.append("http")
        self.http_started.set()
        if self.mode == "cancel":
            await asyncio.Event().wait()
        if self.mode == "adapter_bug":
            raise RuntimeError("private-prompt software-only-credential")
        if self.mode == "timeout":
            raise httpx.ReadTimeout("private-prompt software-only-credential")
        _context, body = wire_fixture()
        return httpx.Response(200, stream=httpx.ByteStream(body))

    async def record(self, context: ModelWireContext, body: bytes) -> ModelCallReceipt:
        self.order.append("evidence")
        self.observations.append(context)
        if self.mode == "storage_failed":
            raise InvalidMutation("evidence storage unavailable")
        # An explicit replacement for durable Evidence, not a statement that SQL/S3 ran.
        return normalize_transport_receipt(context, body).model_copy(
            update={"evidence_ids": (uuid4(),)}
        )

    async def append_receipt(self, tenant: UUID, call_id: UUID, receipt: ModelCallReceipt) -> UUID:
        assert tenant == self.claim.tenant_id and call_id == self.claim.call_id
        self.order.append("receipt")
        self.receipts.append(receipt)
        return uuid4()

    async def run(self) -> ModelCallReceipt | None:
        return await self.sender.send(self.prepared.request, self.claim)


async def test_http_runs_between_committed_send_and_evidence_receipt() -> None:
    f = Harness()
    receipt = await f.run()
    assert f.order == ["prepare", "input_evidence", "send_committed", "http", "evidence", "receipt"]
    assert receipt is not None and receipt.outcome == "failed" and receipt.cost.status == "unknown"
    assert receipt.error and receipt.error.reason_code == "model.semantic_validation_required"
    assert receipt.evidence_ids and receipt.schema_validation == "not_checked"
    assert await f.run() is None
    assert f.order.count("http") == 1 and f.order.count("receipt") == 1


@pytest.mark.parametrize("mode", ["prepare_denied", "send_denied", "invalid_messages", "stale"])
async def test_pre_send_failures_and_lost_claim_make_no_request(mode: str) -> None:
    f = Harness(mode)
    if mode == "invalid_messages":
        f.prepared = replace(f.prepared, messages_json=b"private-prompt")
    if mode == "stale":
        assert await f.run() is None
    else:
        with pytest.raises((InvalidMutation, ModelTransportInputError)):
            await f.run()
    assert "http" not in f.order and not f.observations and not f.receipts


async def test_network_timeout_is_observed_unknown_without_automatic_fallback() -> None:
    f = Harness("timeout")
    receipt = await f.run()
    assert receipt is not None and receipt.outcome == "unknown"
    assert receipt.cost.status == "unknown" and receipt.usage.output_tokens is None
    assert f.order.count("http") == 1 and f.observations[0].transport_error == "timeout"
    assert await f.run() is None and f.order.count("http") == 1


async def test_actual_task_cancellation_captures_unknown_and_preserves_cancel_signal() -> None:
    f = Harness("cancel")
    operation = asyncio.create_task(f.run())
    await f.http_started.wait()
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert f.observations[0].transport_error == "cancelled_after_send"
    assert len(f.receipts) == 1 and f.receipts[0].outcome == "unknown"
    assert await f.run() is None and f.order.count("http") == 1


async def test_adapter_bug_records_unknown_before_returning_sanitized_failure() -> None:
    f = Harness("adapter_bug")
    with pytest.raises(InvalidMutation, match="persisted send") as caught:
        await f.run()
    assert "private-prompt" not in str(caught.value)
    assert "software-only-credential" not in str(caught.value)
    assert f.observations[0].transport_error == "process_interrupted"
    assert len(f.receipts) == 1 and f.receipts[0].outcome == "unknown"


async def test_evidence_failure_does_not_append_success_and_cannot_cause_resend() -> None:
    f = Harness("storage_failed")
    with pytest.raises(InvalidMutation, match="storage unavailable"):
        await f.run()
    assert f.committed and not f.receipts
    assert await f.run() is None and f.order.count("http") == 1


async def test_cross_tenant_claim_is_rejected_before_preparation() -> None:
    f = Harness()
    with pytest.raises(InvalidMutation, match="tenants differ"):
        await f.sender.send(f.prepared.request, replace(f.claim, tenant_id=uuid4()))
    assert not f.order


async def test_input_storage_failure_occurs_before_send_commit_and_http() -> None:
    f = Harness("input_storage_failed")
    with pytest.raises(InvalidMutation, match="input evidence storage"):
        await f.run()
    assert f.order == ["prepare", "input_evidence"] and not f.committed
