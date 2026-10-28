"""Shared real input/journal components with explicit SQL, counter and preparation doubles."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_sending import (
    ModelAttemptClaim,
    ModelInputBinding,
    ModelInputTokenCount,
    PreparedModelExchange,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_input_evidence import SqlModelInputEnvelopes
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_observation_store import ObservationStoreFixture
from tests.fixtures.m3_model_sending import prepared_exchange, software_native_window


class InputStoreFixture(ObservationStoreFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        # A new-send fixture uses the actual Task budget of 300 seconds. The
        # legacy observation/wire fixture remains unchanged for old-byte tests.
        request = self.context.request.model_copy(
            update={"deadline": datetime.now(UTC) + timedelta(seconds=300)}
        )
        request = request.model_copy(
            update={
                "call_key": model_call_key(request),
                "request_hash": model_request_hash(request),
            }
        )
        self.context = self.context.model_copy(
            update={
                "request": request,
                "send": self.context.send.model_copy(update={"request_hash": request.request_hash}),
            }
        )
        self.call.operation_id = model_operation_id(request)
        self.call.call_key, self.call.request_hash = request.call_key, request.request_hash
        self.call.request_body = request.model_dump(mode="json")
        self.call.deadline = request.deadline
        self.reservation.operation_id = self.call.operation_id
        self.reservation.request_hash = request.request_hash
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
            native_send_window=software_native_window(request),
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
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages: bytes,
    ) -> ModelInputTokenCount:
        return self.counter_template.model_copy(
            update={
                "request_hash": model_request_hash(request),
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
