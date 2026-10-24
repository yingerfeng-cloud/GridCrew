"""One persisted send, one exchange, independent evidence capture; no implicit retry or fallback."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_input_estimates import (
    EstimatedModelInputBinding,
    ModelInputEvidenceBinding,
    ModelPreparedInput,
    PreparedEstimatedModelExchange,
)
from gridcrew_contracts.model_observations import ModelSendSnapshot, ModelWireContext
from gridcrew_contracts.model_sending import (
    CapturedModelExchange,
    ModelAttemptClaim,
    ModelInputBinding,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor

from gridcrew_application import InvalidMutation


class ModelSendPreparer(Protocol):
    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> ModelPreparedInput:
        """Build pinned authorized bytes with explicitly typed measurement and credential."""
        ...


class ModelSendJournal(Protocol):
    async def begin_send(
        self,
        claim: ModelAttemptClaim,
        *,
        expected_target: ModelTargetDescriptor,
        expected_input: ModelInputEvidenceBinding,
    ) -> ModelSendSnapshot | None: ...

    async def append_receipt(
        self, tenant: UUID, call_id: UUID, receipt: ModelCallReceipt
    ) -> UUID: ...


class ModelTransport(Protocol):
    def validate(self, prepared: ModelPreparedInput) -> None: ...

    async def exchange(
        self, prepared: ModelPreparedInput, send: ModelSendSnapshot
    ) -> CapturedModelExchange: ...


class ModelObservationRecorder(Protocol):
    async def record(self, context: ModelWireContext, body: bytes) -> ModelCallReceipt: ...


class ModelInputRecorder(Protocol):
    async def record_input(
        self, prepared: ModelPreparedInput, claim: ModelAttemptClaim
    ) -> ModelInputEvidenceBinding: ...


class JournaledModelSender:
    def __init__(
        self,
        preparer: ModelSendPreparer,
        journal: ModelSendJournal,
        transport: ModelTransport,
        observations: ModelObservationRecorder,
        inputs: ModelInputRecorder,
    ) -> None:
        self._preparer, self._journal = preparer, journal
        self._transport, self._observations = transport, observations
        self._inputs = inputs

    async def _record(self, captured: CapturedModelExchange) -> ModelCallReceipt:
        receipt = await self._observations.record(captured.context, captured.body)
        send = captured.context.send
        await self._journal.append_receipt(send.tenant_id, send.call_id, receipt)
        return receipt

    async def send(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> ModelCallReceipt | None:
        if claim.tenant_id != request.context.scope.tenant_id:
            raise InvalidMutation("Send claim and request tenants differ")
        prepared = await self._preparer.prepare(request, claim)
        if prepared.request != request:
            raise InvalidMutation("Prepared send differs from its exact request")
        self._transport.validate(prepared)
        binding = await self._inputs.record_input(prepared, claim)
        if isinstance(prepared, PreparedEstimatedModelExchange):
            if not isinstance(binding, EstimatedModelInputBinding):
                raise InvalidMutation("Estimated send requires its estimated input binding")
            prepared = replace(prepared, input_binding=binding)
        else:
            if not isinstance(binding, ModelInputBinding):
                raise InvalidMutation("Counted send requires its complete-count input binding")
            prepared = replace(prepared, input_binding=binding)
        # begin_send returns only after its transaction committed the original reservation,
        # exact descriptor, fence and send snapshot. An expired/lost claim never reaches HTTP.
        send = await self._journal.begin_send(
            claim, expected_target=prepared.target, expected_input=binding
        )
        if send is None:
            return None
        if (
            (send.tenant_id, send.call_id, send.attempt, send.fence)
            != (claim.tenant_id, claim.call_id, claim.number, claim.fence)
            or send.request_hash != request.request_hash
            or send.target != prepared.target
        ):
            raise InvalidMutation("Persisted send differs from its exact prepared claim")
        interrupted = False
        try:
            captured = await self._transport.exchange(prepared, send)
        except asyncio.CancelledError:
            interrupted = True
            captured = CapturedModelExchange(
                ModelWireContext(
                    request=request,
                    send=send,
                    observed_at=datetime.now(UTC),
                    transport_error="cancelled_after_send",
                ),
                b"",
            )
        except Exception:
            captured = CapturedModelExchange(
                ModelWireContext(
                    request=request,
                    send=send,
                    observed_at=datetime.now(UTC),
                    transport_error="process_interrupted",
                ),
                b"",
            )
            # Persist the already committed send as unknown before reporting an adapter failure.
            await asyncio.shield(self._record(captured))
            raise InvalidMutation("Model transport failed after its persisted send") from None
        if captured.context.request != request or captured.context.send != send:
            raise InvalidMutation("Transport observation differs from its persisted send")
        receipt = await asyncio.shield(self._record(captured))
        if interrupted:
            raise asyncio.CancelledError
        return receipt
